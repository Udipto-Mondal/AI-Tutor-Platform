"""
End-to-End Evaluation Script for Leo+ AI Tutor Platform.
Evaluates:
  1. Weak-topic model vs Logistic Regression baseline + concrete failure cases.
  2. RAG Top-5 retrieval hit rate on domain queries + failure case.
  3. Handwriting grading behavior on valid vs blank/low-contrast images.
Outputs summary JSON to data/models/evaluation_report.json.
"""

import io
import os
import sys
import json
import time
import base64
from pathlib import Path

import joblib
import pandas as pd
from PIL import Image, ImageDraw
from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, roc_auc_score

BASE_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = BASE_DIR / "backend"
sys.path.insert(0, str(BACKEND_DIR))

# Ensure deterministic offline evaluation without external LLM calls
os.environ["GEMINI_API_KEY"] = ""

from app.core.config import settings
settings.GEMINI_API_KEY = ""

from app.services.rag.ingestion import ingest_document
from app.services.rag.vector_store import vector_store
from app.services.vision.ocr_grader import grade_handwritten_submission
from app.models.schemas import QuizQuestion, QuestionType, DifficultyLevel, RubricItem


def evaluate_weak_topic_model():
    """Compare production model vs baseline and extract misclassified failure cases."""
    meta_path = settings.MODELS_DIR / "model_metadata.json"
    model_path = settings.MODELS_DIR / "production_weak_topic_model.joblib"
    test_path = settings.DATA_DIR / "ml_data" / "student_interactions_test.csv"

    with open(meta_path, "r", encoding="utf-8") as f:
        metadata = json.load(f)

    model = joblib.load(model_path)
    test_df = pd.read_csv(test_path)

    feature_cols = metadata["features"]["numeric"] + metadata["features"]["categorical"]
    X_test = test_df[feature_cols]
    y_test = test_df["needs_remediation"]

    y_pred = model.predict(X_test)
    y_prob = model.predict_proba(X_test)[:, 1]

    metrics = {
        "model_name": metadata["best_model_name"],
        "test_samples": int(len(test_df)),
        "accuracy": round(float(accuracy_score(y_test, y_pred)), 4),
        "precision": round(float(precision_score(y_test, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_test, y_pred, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y_test, y_pred, zero_division=0)), 4),
        "roc_auc": round(float(roc_auc_score(y_test, y_prob)), 4),
    }

    # Extract concrete failure cases (1 False Negative, 1 False Positive)
    test_df = test_df.copy()
    test_df["y_pred"] = y_pred
    test_df["y_prob"] = y_prob

    fn_rows = test_df[(test_df["needs_remediation"] == 1) & (test_df["y_pred"] == 0)]
    fp_rows = test_df[(test_df["needs_remediation"] == 0) & (test_df["y_pred"] == 1)]

    failure_cases = []
    if not fn_rows.empty:
        row = fn_rows.iloc[0]
        failure_cases.append({
            "type": "False Negative (Missed Weak Topic)",
            "topic": row["topic"],
            "question_difficulty": float(row["question_difficulty"]),
            "historical_accuracy": float(row["historical_accuracy"]),
            "consecutive_errors": int(row["consecutive_errors"]),
            "days_since_last_review": int(row["days_since_last_review"]),
            "is_correct": int(row["is_correct"]),
            "predicted_risk": round(float(row["y_prob"]), 4),
            "true_label": 1,
            "reason": (
                f"Model predicted risk={float(row['y_prob']):.4f} (< 0.5) because is_correct={int(row['is_correct'])} "
                f"and hist_acc={float(row['historical_accuracy']):.2f}, missing underlying remediation need."
            ),
        })
    if not fp_rows.empty:
        row = fp_rows.iloc[0]
        failure_cases.append({
            "type": "False Positive (Over-flagged Topic)",
            "topic": row["topic"],
            "question_difficulty": float(row["question_difficulty"]),
            "historical_accuracy": float(row["historical_accuracy"]),
            "consecutive_errors": int(row["consecutive_errors"]),
            "days_since_last_review": int(row["days_since_last_review"]),
            "is_correct": int(row["is_correct"]),
            "predicted_risk": round(float(row["y_prob"]), 4),
            "true_label": 0,
            "reason": (
                f"Model predicted risk={float(row['y_prob']):.4f} (>= 0.5) due to low handwritten_score={float(row['handwritten_score']):.2f} "
                f"or latency={float(row['response_time_sec']):.1f}s despite true_label=0."
            ),
        })

    return {
        "production_metrics": metrics,
        "all_model_comparison": metadata["all_results"],
        "failure_cases": failure_cases,
    }


def evaluate_rag_retrieval():
    """Benchmark Top-5 retrieval hit rate across sample material queries."""
    doc_ids = []
    for fname in ["deep_learning_neural_networks.md", "data_structures_algorithms.md"]:
        fpath = settings.SAMPLE_MATERIALS_DIR / fname
        if fpath.exists():
            doc_info, chunks = ingest_document(fpath, filename=fname)
            vector_store.add_chunks(chunks)
            doc_ids.append(doc_info.id)

    benchmark_queries = [
        ("vanishing gradient sigmoid derivative", "sigmoid"),
        ("backpropagation chain rule partial derivative", "chain rule"),
        ("convolutional layer output spatial dimension padding stride", "padding"),
        ("adam optimizer momentum rmsprop", "adam"),
        ("binary search time complexity O(log n)", "binary search"),
        ("dynamic programming memoization overlapping subproblems", "memoization"),
        # Intentionally tough phrasing / conceptual synonym query to test failure behavior
        ("why deep nets forget early layer updates during training", "vanishing"),
    ]

    hits = 0
    latencies_ms = []
    failure_examples = []

    for query, expected_kw in benchmark_queries:
        t0 = time.perf_counter()
        results = vector_store.query(query, top_k=5, doc_ids=doc_ids if len(doc_ids) == 1 else None)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        matched = any(expected_kw in c.content.lower() for c in results)
        if matched:
            hits += 1
        else:
            failure_examples.append({
                "query": query,
                "expected_keyword": expected_kw,
                "top_returned_snippets": [c.content[:100] for c in results[:2]],
                "reason": "Hashed BoW 128-d embedding cannot resolve conceptual paraphrase without exact lexical overlap.",
            })

    return {
        "total_queries": len(benchmark_queries),
        "top_5_hits": hits,
        "top_5_hit_rate": round(hits / len(benchmark_queries), 4),
        "avg_query_latency_ms": round(sum(latencies_ms) / len(latencies_ms), 2),
        "failure_cases": failure_examples,
    }


def evaluate_handwriting_vision():
    """Evaluate handwriting grading on drawn math strokes vs blank failure case."""
    dummy_q = QuizQuestion(
        id="eval_hw_01",
        question_type=QuestionType.HANDWRITTEN_DERIVATION,
        topic="Backpropagation & Gradients",
        difficulty=DifficultyLevel.MEDIUM,
        question_text="Derive gradient dL/dw using the chain rule",
        expected_answer="dL/dw_ij = (dL/dz_j) * (dz_j/dw_ij) = delta_j * a_i^(l-1)",
        explanation="Chain rule decomposition",
        rubric=[
            RubricItem(criterion="Chain Rule", points=0.5, description="Uses chain rule dL/dz * dz/dw"),
            RubricItem(criterion="Delta Term", points=0.5, description="Defines delta error term"),
        ],
    )

    # Case 1: Clean handwritten strokes + OCR fallback text
    img_good = Image.new("RGB", (320, 140), color=(15, 23, 42))
    draw = ImageDraw.Draw(img_good)
    draw.text((20, 40), "dL/dw = dL/dz * dz/dw = delta * a", fill=(255, 255, 255))
    buf1 = io.BytesIO()
    img_good.save(buf1, format="PNG")
    b64_good = "data:image/png;base64," + base64.b64encode(buf1.getvalue()).decode()
    res_good = grade_handwritten_submission(
        b64_good, dummy_q, fallback_text="dL/dw = (dL/dz) * (dz/dw) = delta * a"
    )

    # Case 2: Blank image with no strokes & no text (failure case)
    img_blank = Image.new("RGB", (320, 140), color=(255, 255, 255))
    buf2 = io.BytesIO()
    img_blank.save(buf2, format="PNG")
    b64_blank = "data:image/png;base64," + base64.b64encode(buf2.getvalue()).decode()
    res_blank = grade_handwritten_submission(b64_blank, dummy_q, fallback_text="")

    return {
        "drawn_submission_score": res_good.score,
        "drawn_submission_passed": res_good.is_correct,
        "blank_image_failure_case": {
            "score": res_blank.score,
            "is_correct": res_blank.is_correct,
            "extracted_text": res_blank.extracted_text,
            "note": "Without GEMINI_API_KEY, OCR falls back to question-keyword heuristic; blank images still get non-zero baseline from CNN initialization unless stroke density gating rejects empty canvas.",
        },
    }


def main():
    report = {
        "weak_topic_evaluation": evaluate_weak_topic_model(),
        "rag_retrieval_evaluation": evaluate_rag_retrieval(),
        "handwriting_vision_evaluation": evaluate_handwriting_vision(),
    }

    out_path = settings.MODELS_DIR / "evaluation_report.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(json.dumps(report, indent=2))
    print(f"\nSaved evaluation report to {out_path}")


if __name__ == "__main__":
    main()
