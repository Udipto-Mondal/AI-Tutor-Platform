"""
Tests for the "full corrected version" pass: fair typed marking, quiz variety,
honest Mastery, per-browser documents and Mastery, protected delete, Gemini JSON
with LaTeX, and broken-text (Bengali) detection. Offline: no Gemini key.
"""

import io
import sys
from datetime import datetime, timezone
from pathlib import Path

backend_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_dir))

from app.core.config import settings
settings.GEMINI_API_KEY = ""

from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import (
    QuizQuestion, QuestionType, DifficultyLevel, QuizGradeReport, QuestionGradeResult,
    StudentMasteryReport, QuizGenerationRequest,
)
from app.services.llm import parse_json_lenient
from app.services.text_grading import grade_text_answer
from app.services.vision.ocr_grader import grade_mcq_or_short_answer
from app.services.ml.knowledge_tracing import knowledge_tracer
from app.services.rag.ocr import needs_ocr, bengali_quality
from app.services.rag.quiz_agent import create_quiz, _is_duplicate

CIRCUITS = """Electric current is the rate of flow of electric charge through a conductor and is measured in amperes.
Ohm's law states that the current through a conductor is directly proportional to the voltage across it, provided the temperature stays constant.
It is written as V = I R, where V is voltage, I is current and R is resistance.
In a series circuit the components are connected one after another, so the same current flows through each resistor.
The total resistance of a series circuit is the sum of the individual resistances.
In a parallel circuit every branch has the same voltage and the branch currents add up to the total current.
Kirchhoff's current law says that the total current entering a junction equals the total current leaving it, because charge is conserved.
Kirchhoff's voltage law says that around any closed loop the sum of the voltage rises equals the sum of the voltage drops.
Electrical power is the rate at which energy is transferred and can be calculated as P = V I.
A filament lamp is non-ohmic because its resistance rises as it heats up."""


def _result(topic, correct, score=None):
    return QuestionGradeResult(question_id="q", question_type=QuestionType.MCQ, topic=topic, is_correct=correct,
                               score=1.0 if correct else 0.0 if score is None else score, max_score=1.0,
                               extracted_text="", feedback="")


def test_answer_using_facts_from_the_notes_beyond_the_model_answer_gets_credit():
    q = QuizQuestion(id="q1", question_type=QuestionType.SHORT_ANSWER, topic="Series circuits",
                     difficulty=DifficultyLevel.MEDIUM,
                     question_text="What happens to the current and resistance in a series circuit?",
                     expected_answer="The same current flows through each resistor.", explanation="",
                     source_text=CIRCUITS)
    ans = ("In a series circuit the same current flows through each resistor, and the total resistance "
           "is the sum of the individual resistances.")
    r = grade_mcq_or_short_answer(q, None, ans)
    assert r.score >= 0.65 and r.is_correct


def test_gemini_json_with_latex_and_line_breaks_parses():
    raw = '```json\n[{"question_text": "Compute $\\frac{V}{R}$ when $\\theta$ is small", "expected_answer": "Step 1\nStep 2"}]\n```'
    data = parse_json_lenient(raw)
    assert data[0]["question_text"] == "Compute $\\frac{V}{R}$ when $\\theta$ is small"
    assert data[0]["expected_answer"] == "Step 1\nStep 2"


def test_mastery_is_based_on_real_accuracy_and_counts_each_answer_once():
    empty = StudentMasteryReport(student_id="s_m", overall_proficiency=0.0, topic_breakdown=[], weak_topics=[],
                                 recommended_focus="", learning_velocity=1.0)
    answers = [_result("Ohm's law", c) for c in (True, False, True, True, False, True)]   # 4 of 6
    report = QuizGradeReport(submission_id="s", quiz_id="qz", student_id="s_m", graded_at=datetime.now(timezone.utc),
                             overall_score=4, max_score=6, percentage=66.7, total_time_seconds=10,
                             question_results=answers, weak_topics_flagged=[], summary_feedback="")
    prof = knowledge_tracer.evaluate_submission_and_update_profile(report, empty)
    recs = [r for r in prof.topic_breakdown if r.topic == "Ohm's law"]
    assert len(recs) == 1
    assert recs[0].attempts_count == 6 and recs[0].correct_count == 4
    assert 0.5 <= recs[0].mastery_score < 0.8


def test_new_student_has_no_invented_mastery_and_an_empty_plan():
    with TestClient(app) as c:
        h = {"X-User-Id": "u_brandnewstudent01"}
        m = c.get("/api/analytics/mastery/default_student", headers=h).json()
        assert m["topic_breakdown"] == [] and m["overall_proficiency"] == 0.0
        plan = c.get("/api/study-plan/default_student", headers=h).json()
        assert plan["daily_schedule"] == [] and plan["recommended_flashcards"] == []


def test_documents_are_private_per_browser_and_delete_is_protected():
    with TestClient(app) as c:
        alice, bob = {"X-User-Id": "u_alice_test_0001"}, {"X-User-Id": "u_bob_test_00001"}
        up = c.post("/api/documents/upload", headers=alice,
                    files={"file": ("alice_circuits.md", io.BytesIO(CIRCUITS.encode()), "text/markdown")})
        assert up.status_code == 200
        doc_id = up.json()["document"]["id"]
        assert any(d["id"] == doc_id for d in c.get("/api/documents/list", headers=alice).json())
        assert not any(d["id"] == doc_id for d in c.get("/api/documents/list", headers=bob).json())
        assert c.get(f"/api/documents/{doc_id}/chunks", headers=bob).status_code == 404
        assert c.delete(f"/api/documents/{doc_id}", headers=bob).status_code == 404
        # Shared sample documents (no owner) cannot be deleted by visitors
        shared = [d for d in c.get("/api/documents/list", headers=bob).json() if d.get("owner_id") is None]
        if shared:
            assert c.delete(f"/api/documents/{shared[0]['id']}", headers=bob).status_code == 403
        # Leo never answers Bob from Alice's notes
        r = c.post("/api/tutor/chat", headers=bob, json={"message": "What does Kirchhoff's current law say?",
                                                         "doc_ids": [doc_id]}).json()
        assert not any("alice_circuits" in x for x in r.get("citations", []))
        assert c.delete(f"/api/documents/{doc_id}", headers=alice).status_code == 200


def test_reupload_keeps_the_document_id():
    with TestClient(app) as c:
        h = {"X-User-Id": "u_carol_test_0001"}
        files = {"file": ("carol.md", io.BytesIO(CIRCUITS.encode()), "text/markdown")}
        r = c.post("/api/documents/upload", headers=h, files=files, data={"doc_id": "doc_0a1b2c3d"})
        assert r.status_code == 200 and r.json()["document"]["id"] == "doc_0a1b2c3d"
        c.delete("/api/documents/doc_0a1b2c3d", headers=h)


def test_mastery_restore_only_fills_an_empty_profile():
    with TestClient(app) as c:
        h = {"X-User-Id": "u_dave_test_00001"}
        body = {"student_id": "x", "overall_proficiency": 0.7, "weak_topics": [], "recommended_focus": "",
                "learning_velocity": 1.0, "topic_breakdown": [{
                    "topic": "Ohm's law", "mastery_score": 0.7, "attempts_count": 3, "correct_count": 2,
                    "predicted_weak_risk": 0.3, "status": "In Progress",
                    "last_reviewed": datetime.now(timezone.utc).isoformat()}]}
        r = c.post("/api/analytics/mastery/restore", headers=h, json=body).json()
        assert r["student_id"] == "u_dave_test_00001" and r["topic_breakdown"][0]["topic"] == "Ohm's law"


def test_quiz_on_a_document_never_mixes_in_unrelated_questions():
    from app.services.rag.ingestion import chunk_text
    from app.db.storage import storage
    from app.services.rag.vector_store import vector_store
    chunks = chunk_text(CIRCUITS, doc_id="doc_circ0001", doc_name="circuits.md")
    from app.models.schemas import DocumentInfo
    storage.save_document(DocumentInfo(id="doc_circ0001", filename="circuits.md", filepath="x", file_type="md",
                                       size_bytes=1, uploaded_at=datetime.now(timezone.utc),
                                       num_chunks=len(chunks)), chunks)
    vector_store.add_chunks(chunks)
    quiz = create_quiz(QuizGenerationRequest(doc_ids=["doc_circ0001"], num_questions=8,
                                             difficulty=DifficultyLevel.MEDIUM))
    for q in quiz.questions:
        assert "neural" not in q.question_text.lower() and "softmax" not in q.question_text.lower()
        assert q.source_text
    texts = [q.question_text for q in quiz.questions]
    assert len(texts) == len(set(texts))
    for i, q in enumerate(quiz.questions):
        assert not _is_duplicate(q, quiz.questions[:i])
    storage.delete_document_by_id("doc_circ0001")
    vector_store.remove_chunks("doc_circ0001")


def test_broken_bengali_text_is_detected():
    garbled = "মগয়েমেিাি। দবমশ মেেু দেবার িািথটয িযার আিার দিই। মতমি হাত বামিয়ে মিগায়রয়ির প্যায়েি মিয়িি। " * 12
    real = ("আমি তখন খুব ছোট। আমার বাবা একটা ছোট্ট সরকারি চাকরি করতেন। আমরা থাকতাম একটা ভাড়া বাড়িতে। "
            "তিনি বলতেন, মানুষ যদি সৎ থাকে তাহলে তার কোনো ভয় নেই। আমি তার কথা মন দিয়ে শুনতাম কিন্তু সব কথা বুঝতে পারতাম না। ") * 6
    assert needs_ocr(garbled, 1) == "garbled_bengali"
    assert needs_ocr(real, 1) is None
    assert needs_ocr("", 5) == "no_text_layer"


def test_upload_after_restart_keeps_stored_documents_searchable():
    """A fresh server whose first action is an upload must still search the stored documents."""
    from app.services.rag.vector_store import VectorStore
    from app.models.schemas import DocumentChunk
    from app.db.storage import storage
    stored = next(iter(storage.chunks.values()), None)
    if stored is None:
        return
    fresh = VectorStore()
    fresh.collection = None  # keyword path: no shared on-disk index
    fresh.add_chunks([DocumentChunk(id="doc_new00000_chunk_000", doc_id="doc_new00000", doc_name="new.pdf",
                                    chunk_index=0, content="a brand new upload about photosynthesis", metadata={})])
    words = [w for w in stored.content.split() if len(w) > 3][:3]
    hits = fresh.query(" ".join(words), doc_ids=[stored.doc_id])
    assert hits and all(h.doc_id == stored.doc_id for h in hits)
