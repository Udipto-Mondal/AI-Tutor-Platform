"""
Regression tests for the problems found in the December 2026 user-QA review.
Run offline (no Gemini key) so they test the fallback paths a key-less deploy would use.
"""

import io
import sys
import base64
from pathlib import Path

backend_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_dir))

from app.core.config import settings
settings.GEMINI_API_KEY = ""

from PIL import Image, ImageDraw

from app.models.schemas import (
    QuizGenerationRequest, DifficultyLevel, QuizQuestion, QuestionType, SocraticTutorRequest
)
from app.services.rag.ingestion import chunk_text
from app.services.rag.vector_store import vector_store
from app.services.rag.quiz_agent import create_quiz
from app.services.vision.ocr_grader import grade_handwritten_submission, grade_mcq_or_short_answer
from app.services.agent.socratic_tutor import run_socratic_tutor
from app.db.storage import storage

PHOTO_NOTES = """# Photosynthesis

Photosynthesis is the process by which green plants use light energy to make glucose from carbon dioxide and water.
It takes place in the chloroplasts, which contain the green pigment chlorophyll.

--- Page 12 ---
10 | P a g e

## Light reactions

The light reactions happen in the thylakoid membranes of the chloroplast.
Chlorophyll absorbs light energy, which splits water molecules and releases oxygen as a by-product.
The energy captured is stored in the molecules ATP and NADPH.

## Calvin cycle

The Calvin cycle takes place in the stroma of the chloroplast.
It uses ATP and NADPH from the light reactions to fix carbon dioxide into glucose.
The enzyme rubisco catalyses the first step, attaching carbon dioxide to a five-carbon sugar.

## Limiting factors

The rate of photosynthesis is limited by light intensity, carbon dioxide concentration and temperature.
Above about 40 degrees Celsius enzymes denature and the rate of photosynthesis falls sharply.
"""

OTHER_NOTES = """# Humanitarian identity

Humanitarian identity oversight requires that digital identity systems protect refugees and displaced people.
Oversight boards review how biometric data is collected, stored and shared across agencies.
"""


def _png(draw_fn=None, size=(400, 200), bg=(255, 255, 255)) -> str:
    img = Image.new("RGB", size, bg)
    if draw_fn:
        draw_fn(ImageDraw.Draw(img))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _hw_question():
    return QuizQuestion(
        id="q_hw", question_type=QuestionType.HANDWRITTEN_DERIVATION, topic="Calvin cycle",
        difficulty=DifficultyLevel.MEDIUM, question_text="Explain where the Calvin cycle happens and what it does.",
        expected_answer="The Calvin cycle takes place in the stroma of the chloroplast. It uses ATP and NADPH "
                        "from the light reactions to fix carbon dioxide into glucose.",
        explanation="",
    )


def _index(doc_id, name, text):
    chunks = chunk_text(text, doc_id=doc_id, doc_name=name, chunk_size=60, chunk_overlap=5)
    vector_store.add_chunks(chunks)
    for c in chunks:
        storage.chunks[c.id] = c
    return chunks


# 1. Handwriting grading must not invent a transcription
def test_blank_handwriting_scores_zero():
    res = grade_handwritten_submission(_png(), _hw_question())
    assert res.score == 0.0 and not res.is_correct
    assert res.extracted_text == ""


def test_unreadable_handwriting_without_vision_is_not_passed():
    scribble = _png(lambda d: [d.line((20 + i * 30, 50, 40 + i * 30, 150), fill=(0, 0, 0), width=4) for i in range(10)])
    res = grade_handwritten_submission(scribble, _hw_question())
    assert res.score == 0.0
    assert "dL/dw" not in (res.extracted_text or "")


def test_handwriting_correction_text_is_marked_against_reference():
    good = grade_handwritten_submission(_png(), _hw_question(),
                                        fallback_text="It happens in the stroma and uses ATP and NADPH to fix carbon dioxide into glucose")
    bad = grade_handwritten_submission(_png(), _hw_question(), fallback_text="I like bananas and cats")
    assert good.score >= 0.65 and good.is_correct
    assert bad.score < 0.2 and not bad.is_correct


# 3. Typed answers marked against the real passage, not placeholder text
def test_correct_typed_answer_gets_credit():
    q = _hw_question().model_copy(update={"question_type": QuestionType.SHORT_ANSWER})
    good = grade_mcq_or_short_answer(q, None, "The Calvin cycle happens in the stroma; it uses ATP and NADPH to turn carbon dioxide into glucose.")
    empty = grade_mcq_or_short_answer(q, None, "")
    assert good.score >= 0.65
    assert empty.score == 0.0


# 2/4. Quizzes come from the notes, cite their source, and never use page headers as answers
def test_quiz_from_notes_has_sources_and_clean_options():
    _index("doc_qa_photo", "photosynthesis.md", PHOTO_NOTES)
    quiz = create_quiz(QuizGenerationRequest(doc_ids=["doc_qa_photo"], num_questions=6,
                                             difficulty=DifficultyLevel.MEDIUM, include_handwritten=True))
    assert len(quiz.questions) == 6
    for q in quiz.questions:
        assert q.source_chunks and all(cid.startswith("doc_qa_photo") for cid in q.source_chunks)
        assert "Synthesize the primary thesis" not in q.expected_answer
        blob = q.question_text + " ".join(o.text for o in (q.options or []))
        assert "Page" not in blob and "P a g e" not in blob and "##" not in blob
        assert "lock contention" not in blob
        if q.question_type == QuestionType.MCQ:
            assert len({o.text for o in q.options}) == 4
            assert q.correct_option in {o.key for o in q.options}


# 5. Ask Leo answers from the selected document
def test_tutor_retrieves_from_selected_document():
    _index("doc_qa_photo", "photosynthesis.md", PHOTO_NOTES)
    _index("doc_qa_other", "WhitePaperQA.md", OTHER_NOTES)
    from app.models.schemas import DocumentInfo
    from datetime import datetime, timezone
    for did, name in [("doc_qa_photo", "photosynthesis.md"), ("doc_qa_other", "WhitePaperQA.md")]:
        storage.documents[did] = DocumentInfo(id=did, filename=name, filepath=name, file_type="md", size_bytes=1,
                                              uploaded_at=datetime.now(timezone.utc), num_chunks=1, topics_covered=[])
    res = run_socratic_tutor(SocraticTutorRequest(message="Where does the Calvin cycle happen?", doc_ids=["doc_qa_photo"]))
    assert res.citations and all("photosynthesis.md" in c for c in res.citations)
    assert "Humanitarian" not in res.reply

    off = run_socratic_tutor(SocraticTutorRequest(message="What is backpropagation?", doc_ids=["doc_qa_photo"]))
    assert not off.citations  # nothing relevant in these notes: say so rather than quote something random
    for did in ("doc_qa_photo", "doc_qa_other"):
        storage.documents.pop(did, None)


# Documents that live only in the browser (too big for the server, or wiped by a restart)
def test_quiz_uses_browser_text_for_unknown_document():
    quiz = create_quiz(QuizGenerationRequest(doc_ids=["doc_browser_only_1"], num_questions=4,
                                             difficulty=DifficultyLevel.MEDIUM, include_handwritten=False,
                                             context_text=PHOTO_NOTES, doc_name="photosynthesis notes.md"))
    assert len(quiz.questions) == 4
    text = " ".join(q.question_text + " " + q.expected_answer for q in quiz.questions).lower()
    assert any(w in text for w in ("chloroplast", "calvin", "chlorophyll", "photosynthesis", "stroma", "nadph"))
    assert "backpropagation" not in text


def test_tutor_uses_browser_passages_and_never_other_documents():
    _index("doc_qa_other", "WhitePaperQA.md", OTHER_NOTES)
    res = run_socratic_tutor(SocraticTutorRequest(
        message="Where does the Calvin cycle happen?", doc_ids=["doc_browser_only_2"],
        doc_name="Cracking the Coding Interview.pdf",
        context_chunks=["The Calvin cycle takes place in the stroma of the chloroplast."]))
    assert res.citations and all("Cracking the Coding Interview.pdf" in c for c in res.citations)
    assert "Humanitarian" not in res.reply


def test_grading_works_after_server_lost_the_quiz():
    from fastapi.testclient import TestClient
    from app.main import app
    q = _hw_question().model_copy(update={"id": "q_lost_1", "question_type": QuestionType.SHORT_ANSWER})
    with TestClient(app) as client:
        r = client.post("/api/grading/submit", json={
            "quiz_id": "quiz_wiped_by_restart", "student_id": "qa_tester",
            "answers": [{"question_id": "q_lost_1", "text_answer": "It happens in the stroma and uses ATP and NADPH to make glucose from carbon dioxide."}],
            "questions": [q.model_dump(mode="json")],
        })
    assert r.status_code == 200, r.text
    assert r.json()["question_results"][0]["score"] >= 0.65


def test_tutor_reply_never_shows_raw_json():
    from app.services.agent.socratic_tutor import _parse_tutor_reply
    ok = _parse_tutor_reply('```json\n{"reply": "Line one\nline two", "hint": "h"}\n```')
    assert ok["reply"].startswith("Line one") and ok["hint"] == "h"
    cut = _parse_tutor_reply('{"reply": "AegisDID reframes identity \\"trust\\".", "hint": "Think about where the sens')
    assert cut["reply"] == 'AegisDID reframes identity "trust".'
    assert _parse_tutor_reply("Plain answer.")["reply"] == "Plain answer."
