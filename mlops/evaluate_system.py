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
        "leakage_check": leakage_ablation(metadata),
        "failure_cases": failure_cases,
    }


def leakage_ablation(metadata):
    """Retrain the best model type without `is_correct`.

    The synthetic label (needs_remediation) is partly defined from the current answer's
    correctness, so the headline AUC is optimistic. This reports how much of it is left when
    the model cannot see that answer: a fairer estimate of predicting weakness before it shows.
    """
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler

    train = pd.read_csv(settings.DATA_DIR / "ml_data" / "student_interactions_train.csv")
    test = pd.read_csv(settings.DATA_DIR / "ml_data" / "student_interactions_test.csv")
    numeric = [c for c in metadata["features"]["numeric"] if c != "is_correct"]
    cat = metadata["features"]["categorical"]
    pipe = Pipeline([
        ("prep", ColumnTransformer([("num", StandardScaler(), numeric),
                                    ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), cat)])),
        ("clf", HistGradientBoostingClassifier(max_iter=150, learning_rate=0.08, max_depth=6, random_state=42)),
    ])
    pipe.fit(train[numeric + cat], train["needs_remediation"])
    prob = pipe.predict_proba(test[numeric + cat])[:, 1]
    return {
        "features_removed": ["is_correct"],
        "roc_auc_without_is_correct": round(float(roc_auc_score(test["needs_remediation"], prob)), 4),
        "f1_without_is_correct": round(float(f1_score(test["needs_remediation"], (prob >= 0.5).astype(int))), 4),
        "data_note": "Training data is synthetic (mlops/generate_student_data.py), not ASSISTments.",
    }


def evaluate_rag_retrieval():
    """Top-5 retrieval hit rate of the live retriever (BM25 over section-aware chunks).

    Each query is asked against ONE document, as the app does (the student picks a document),
    and counts as a hit when a top-5 chunk contains the expected phrase. Queries are written in
    the student's own words, not copied from the notes; the last few are deliberate paraphrases
    with no shared keywords, to show where lexical retrieval fails.
    """
    from app.db.storage import storage

    def load(fname):
        fpath = settings.SAMPLE_MATERIALS_DIR / fname
        doc_info, chunks = ingest_document(fpath, filename=fname)
        vector_store.add_chunks(chunks)
        return doc_info.id

    dl, dsa = load("deep_learning_neural_networks.md"), load("data_structures_algorithms.md")
    white = next((d.id for d in storage.documents.values() if d.filename == "WhitePaper.pdf"), None)

    benchmark = [
        (dl, "why does sigmoid make gradients vanish", "sigmoid"),
        (dl, "chain rule for the weight gradient in backprop", "chain rule"),
        (dl, "output size of a conv layer with padding and stride", "padding"),
        (dl, "adam optimizer momentum and rmsprop", "adam"),
        (dl, "what does dropout do during training", "dropout"),
        (dl, "relu activation advantages", "relu"),
        (dsa, "binary search running time", "binary search"),
        (dsa, "memoization and overlapping subproblems", "memoization"),
        (dsa, "big o notation of an algorithm", "big-o"),
        (dsa, "graph traversal breadth first", "bfs"),
    ]
    if white:
        benchmark += [
            (white, "how are fake duplicate identities (sybil attacks) stopped", "sybil"),
            (white, "zero knowledge proof of uniqueness", "zero-knowledge"),
            (white, "where is the face embedding computed", "edge"),
            (white, "threat model for a compromised phone", "device compromise"),
            (white, "rollout phases of deployment", "phase 1"),
            (white, "how the project earns money", "revenue"),
        ]
    paraphrases = [
        (dl, "why deep nets forget early layer updates during training", "vanishing"),
        (dsa, "splitting a sorted list in half repeatedly to find an item", "binary search"),
    ]

    top1 = {"hits": 0}

    def run(items):
        hits, lat, fails = 0, [], []
        for doc_id, query, kw in items:
            t0 = time.perf_counter()
            results = vector_store.query(query, top_k=5, doc_ids=[doc_id])
            lat.append((time.perf_counter() - t0) * 1000.0)
            if results and kw in results[0].content.lower() and items is benchmark:
                top1["hits"] += 1
            if any(kw in c.content.lower() for c in results):
                hits += 1
            else:
                fails.append({"query": query, "expected_keyword": kw,
                              "top_returned_snippets": [c.content[:100] for c in results[:2]]})
        return hits, lat, fails

    hits, lat, fails = run(benchmark)
    p_hits, p_lat, p_fails = run(paraphrases)
    for f in fails + p_fails:
        f["reason"] = ("BM25 matches words, not meaning: a question phrased with none of the notes' "
                       "words cannot find the passage. Dense embeddings (sentence-transformers) would help here.")
    return {
        "retriever": "Okapi BM25 (k1=1.4, b=0.75), stemmed terms, section-aware chunks (chunker v3)",
        "total_queries": len(benchmark),
        "top_5_hits": hits,
        "top_5_hit_rate": round(hits / len(benchmark), 4),
        "top_1_hit_rate": round(top1["hits"] / len(benchmark), 4),
        "chunks_per_document": {name: len(storage.get_document_chunks(d)) if storage.get_document(d) else
                                len([c for c in vector_store.in_memory_chunks.values() if c.doc_id == d])
                                for name, d in (("deep_learning", dl), ("dsa", dsa), ("white_paper", white)) if d},
        "paraphrase_queries": len(paraphrases),
        "paraphrase_top_5_hits": p_hits,
        "avg_query_latency_ms": round(sum(lat + p_lat) / len(lat + p_lat), 2),
        "failure_cases": fails + p_fails,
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
            "note": "Blank pages are rejected by an ink-ratio check and score 0. The drawn case is marked from the "
                    "student's typed transcription here (no GEMINI_API_KEY in the evaluation run); on the live site "
                    "Gemini's vision model reads the photo. The PyTorch CNN is not trained, so it is not used for reading.",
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
