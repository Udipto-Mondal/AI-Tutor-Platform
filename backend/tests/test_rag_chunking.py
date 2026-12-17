"""
Retrieval and chunking tests (December 2026 RAG review).
Run offline (no Gemini key).
"""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings
settings.GEMINI_API_KEY = ""

from app.models.schemas import DocumentInfo, StudentMasteryReport, TopicMasteryRecord
from app.services.rag.ingestion import chunk_text, text_from_chunks, CHUNKER_VERSION
from app.services.rag.vector_store import VectorStore, terms
from app.services.ml.study_plan import notes_flashcards, build_personalized_study_plan
from app.db.storage import storage

DL_NOTES = """# Deep Learning Notes

## 1. Fundamentals of ANNs

An artificial neural network is built from layers of neurons. Each neuron computes a weighted sum of its inputs,
adds a bias and applies an activation function.

## 2. Backpropagation

Backpropagation applies the chain rule to compute the gradient of the loss with respect to every weight:
dL/dw = delta * a. Gradient descent then updates each weight against its gradient.
"""

WHITE_PAPER = """1. Vision & Problem Statement
Humanitarian relief needs fundamentals of identity. Fundamentals of trust are missing in the field.
Duplicate claims happen when there is no shared registry.

2. Technical Details
A decentralized identifier anchors the beneficiary identity and a zero-knowledge proof prevents duplicate claims.
"""

LONG_PARAGRAPH = " ".join(f"Sentence number {i} explains one small idea about convolution kernels." for i in range(120))


def _save(doc_id, name, text, owner=None):
    chunks = chunk_text(text, doc_id=doc_id, doc_name=name)
    storage.save_document(DocumentInfo(id=doc_id, filename=name, filepath="x", file_type="md", size_bytes=len(text),
                                       uploaded_at=datetime.now(timezone.utc), num_chunks=len(chunks),
                                       owner_id=owner), chunks)
    return chunks


def _cleanup(*doc_ids):
    for d in doc_ids:
        storage.delete_document_by_id(d)


# ---- chunking -------------------------------------------------------------

def test_long_paragraph_is_split_at_sentences():
    chunks = chunk_text(LONG_PARAGRAPH, doc_id="doc_long0001", doc_name="long.md", chunk_size=120, chunk_overlap=20)
    assert len(chunks) > 5
    for c in chunks:
        assert c.metadata["word_count"] <= 150
        assert c.content.rstrip().endswith(".")          # never cut mid-sentence
        assert c.metadata["chunker_version"] == CHUNKER_VERSION


def test_chunks_follow_sections_and_record_them():
    text = "\n\n".join(f"## Topic {n}\n\n" + " ".join(f"Topic {n} fact {i} is stated here." for i in range(30))
                       for n in ("Alpha", "Beta", "Gamma"))
    chunks = chunk_text(text, doc_id="doc_sec00001", doc_name="s.md", chunk_size=250, chunk_overlap=30)
    sections = [c.metadata.get("section") for c in chunks]
    assert sections == ["Topic Alpha", "Topic Beta", "Topic Gamma"]   # 213 words each: one chunk per section
    assert all(c.content.startswith("## Topic") for c in chunks)


def test_page_footers_are_not_headings():
    text = "--- Page 3 ---\n1 | P a g e\n\nSome text on the page about relief logistics and supply chains."
    chunks = chunk_text(text, doc_id="doc_foot0001", doc_name="f.pdf")
    assert all(c.metadata.get("section") is None for c in chunks)


def test_text_can_be_rebuilt_from_overlapping_chunks():
    chunks = chunk_text(LONG_PARAGRAPH, doc_id="doc_long0002", doc_name="long.md", chunk_size=100, chunk_overlap=30)
    rebuilt = text_from_chunks(chunks)
    assert rebuilt.split() == LONG_PARAGRAPH.split()


# ---- retrieval ------------------------------------------------------------

def _store(*docs):
    vs = VectorStore()
    vs.collection = None
    vs._hydrated = True
    for doc_id, name, text in docs:
        vs.add_chunks(chunk_text(text, doc_id=doc_id, doc_name=name, chunk_size=60, chunk_overlap=10))
    return vs


def test_stemming_matches_word_forms():
    assert terms("gradients")[0] == terms("gradient")[0]
    assert terms("neurons")[0] == terms("neuron")[0]


def test_bm25_prefers_the_specific_passage():
    vs = _store(("doc_dl000001", "dl.md", DL_NOTES), ("doc_wp000001", "wp.pdf", WHITE_PAPER))
    hits = vs.query("how is the gradient of the loss computed with the chain rule", top_k=2)
    assert hits and hits[0].doc_id == "doc_dl000001" and "chain rule" in hits[0].content


def test_unrelated_query_returns_nothing():
    vs = _store(("doc_dl000002", "dl.md", DL_NOTES))
    assert vs.query("photosynthesis chlorophyll thylakoid") == []


def test_doc_filter_is_respected():
    vs = _store(("doc_dl000003", "dl.md", DL_NOTES), ("doc_wp000003", "wp.pdf", WHITE_PAPER))
    hits = vs.query("fundamentals", doc_ids=["doc_dl000003"])
    assert hits and all(h.doc_id == "doc_dl000003" for h in hits)


# ---- flashcards stay on the quiz's document --------------------------------

def test_flashcards_use_the_document_the_topic_came_from():
    from app.services.rag.vector_store import vector_store
    _save("doc_dlfc0001", "dl_notes.md", DL_NOTES)
    _save("doc_wpfc0001", "WhitePaper.pdf", WHITE_PAPER)
    vector_store.add_chunks(storage.get_document_chunks("doc_dlfc0001"))
    vector_store.add_chunks(storage.get_document_chunks("doc_wpfc0001"))
    try:
        cards = notes_flashcards(["Fundamentals of ANNs"], ["doc_dlfc0001", "doc_wpfc0001"],
                                 {"Fundamentals of ANNs": ["doc_dlfc0001"]})
        text = " ".join(c.front_prompt + " " + c.back_solution for c in cards).lower()
        assert "humanitarian" not in text and "duplicate" not in text
        assert "neuron" in text
    finally:
        _cleanup("doc_dlfc0001", "doc_wpfc0001")
        vector_store.remove_chunks("doc_dlfc0001")
        vector_store.remove_chunks("doc_wpfc0001")


def test_topic_from_a_browser_only_document_never_borrows_another_document():
    from app.services.rag.vector_store import vector_store
    _save("doc_wpfc0002", "WhitePaper.pdf", WHITE_PAPER)
    vector_store.add_chunks(storage.get_document_chunks("doc_wpfc0002"))
    try:
        cards = notes_flashcards(["Fundamentals of trust"], ["doc_wpfc0002"],
                                 {"Fundamentals of trust": ["doc_not_on_server"]})
        assert not any("humanitarian" in (c.back_solution or "").lower() for c in cards)
    finally:
        _cleanup("doc_wpfc0002")
        vector_store.remove_chunks("doc_wpfc0002")


def test_study_plan_passes_topic_documents():
    from app.services.rag.vector_store import vector_store
    _save("doc_dlfc0003", "dl_notes.md", DL_NOTES)
    _save("doc_wpfc0003", "WhitePaper.pdf", WHITE_PAPER)
    vector_store.add_chunks(storage.get_document_chunks("doc_dlfc0003"))
    vector_store.add_chunks(storage.get_document_chunks("doc_wpfc0003"))
    try:
        rec = TopicMasteryRecord(topic="Fundamentals of ANNs", mastery_score=0.3, attempts_count=2, correct_count=0,
                                 predicted_weak_risk=0.7, status="Needs Remediation", doc_ids=["doc_dlfc0003"])
        profile = StudentMasteryReport(student_id="s", overall_proficiency=0.3, topic_breakdown=[rec],
                                       weak_topics=["Fundamentals of ANNs"], recommended_focus="", learning_velocity=1)
        plan = build_personalized_study_plan(profile, doc_ids=["doc_dlfc0003", "doc_wpfc0003"])
        text = " ".join(c.back_solution for c in plan.recommended_flashcards).lower()
        assert plan.recommended_flashcards and "humanitarian" not in text
    finally:
        _cleanup("doc_dlfc0003", "doc_wpfc0003")
        vector_store.remove_chunks("doc_dlfc0003")
        vector_store.remove_chunks("doc_wpfc0003")


def test_a_section_longer_than_a_chunk_keeps_its_name():
    text = "## Alpha\n\n" + " ".join(f"Alpha fact {i} is stated here." for i in range(60)) + "\n\n## Beta\n\nBeta is short."
    chunks = chunk_text(text, doc_id="doc_sec00002", doc_name="s.md", chunk_size=250, chunk_overlap=30)
    assert [c.metadata.get("section") for c in chunks] == ["Alpha", "Alpha", "Beta"]


def test_study_plan_fits_in_seven_days_and_has_no_duplicate_cards():
    recs = [TopicMasteryRecord(topic=t, mastery_score=0.2, attempts_count=1, correct_count=0, predicted_weak_risk=0.8,
                               status="Needs Remediation") for t in ("Backpropagation chain rule",
                                                                     "Backpropagation gradients", "Activation functions")]
    profile = StudentMasteryReport(student_id="s", overall_proficiency=0.2, topic_breakdown=recs,
                                   weak_topics=[r.topic for r in recs], recommended_focus="", learning_velocity=1)
    plan = build_personalized_study_plan(profile, doc_ids=[])
    assert max(t.day_number for t in plan.daily_schedule) <= 7
    fronts = [c.front_prompt for c in plan.recommended_flashcards]
    assert len(fronts) == len(set(fronts))


def test_flashcards_fall_back_to_the_quiz_passages_for_browser_only_notes():
    from app.models.schemas import Quiz, QuizQuestion, QuestionType, DifficultyLevel
    q = QuizQuestion(id="q1", question_type=QuestionType.SHORT_ANSWER, topic="Forward pass basics",
                     difficulty=DifficultyLevel.MEDIUM, question_text="What does the forward pass do?",
                     expected_answer="", explanation="",
                     source_text="The forward pass sends the input through every layer to produce the prediction.")
    storage.quizzes["quiz_fc_test1"] = Quiz(id="quiz_fc_test1", title="t", created_at=datetime.now(timezone.utc),
                                            doc_ids=["doc_browser_only"], topics=["Forward pass basics"], questions=[q])
    try:
        cards = notes_flashcards(["Forward pass basics"], [], {"Forward pass basics": ["doc_browser_only"]})
        assert cards and "forward pass" in cards[0].back_solution.lower()
    finally:
        storage.quizzes.pop("quiz_fc_test1", None)


# ---- Ask Leo with a chosen document --------------------------------------

def test_leo_answers_from_the_chosen_document_even_when_no_words_match():
    from app.models.schemas import SocraticTutorRequest
    from app.services.agent.socratic_tutor import run_socratic_tutor
    from app.services.rag.vector_store import vector_store
    _save("doc_leo00001", "qa photosynthesis note.md", "# Photosynthesis\n\nPlants make glucose from light in chloroplasts.")
    vector_store.add_chunks(storage.get_document_chunks("doc_leo00001"))
    try:
        r = run_socratic_tutor(SocraticTutorRequest(message="tell me what this file says", doc_ids=["doc_leo00001"]),
                               allowed_doc_ids=["doc_leo00001"])
        assert r.citations and "qa photosynthesis note.md" in r.citations[0]
    finally:
        _cleanup("doc_leo00001")
        vector_store.remove_chunks("doc_leo00001")


def test_leo_says_when_the_chosen_document_is_gone_from_the_server():
    from app.models.schemas import SocraticTutorRequest
    from app.services.agent.socratic_tutor import run_socratic_tutor
    r = run_socratic_tutor(SocraticTutorRequest(message="give me info about this note", doc_ids=["doc_gone0001"],
                                                doc_name="lost note.md"), allowed_doc_ids=[])
    assert "Knowledge Vault" in r.reply and not r.citations


def test_leo_uses_browser_passages_for_a_document_the_server_lost():
    from app.models.schemas import SocraticTutorRequest
    from app.services.agent.socratic_tutor import run_socratic_tutor
    r = run_socratic_tutor(SocraticTutorRequest(message="what is in it", doc_ids=["doc_gone0002"], doc_name="n.md",
                                                context_chunks=["Chlorophyll absorbs light in the thylakoids."]),
                           allowed_doc_ids=[])
    assert r.citations and r.citations[0].startswith("n.md")


# ── quiz retrieval follows the chosen section; MCQ answers are spread over A-D ──

def test_quiz_topic_retrieval_starts_at_section_heading():
    from app.models.schemas import DocumentChunk
    from app.services.rag.quiz_agent import _section_chunks

    def ch(i, text):
        return DocumentChunk(id=f"c{i}", doc_id="d1", doc_name="paper.pdf", chunk_index=i, content=text)

    chunks = [
        ch(0, "Contents 5. Deployment ........ 6 6. Privacy, Security, and Threat Analysis ........ 7 "
              "7. Scalability ........ 9 ...."),
        ch(1, "5. Deployment The system runs on edge devices with security patches applied nightly."),
        ch(2, "end of deployment. 6. Privacy, Security, and Threat Analysis Biometric templates never leave the phone."),
        ch(3, "Sybil attacks are blocked by zero-knowledge uniqueness proofs."),
        ch(4, "Threat model ends here. 7. Scalability Sharding lets the ledger grow with security in mind."),
        ch(5, "More scalability text about throughput and security."),
    ]
    picked = _section_chunks("Privacy, Security, and Threat Analysis", chunks)
    assert [c.chunk_index for c in picked] == [2, 3, 4]   # skips the contents page, stops where section 7 starts
    assert picked[0].content.startswith("6. Privacy, Security")  # the end of section 5 is trimmed off
    assert chunks[2].content.startswith("end of deployment")     # stored chunk untouched


def test_mcq_correct_answers_are_spread_over_letters():
    from app.models.schemas import QuizQuestion, QuestionOption, QuestionType, DifficultyLevel
    from app.services.rag.quiz_agent import _shuffle_mcq_options

    qs = [QuizQuestion(id=f"q{i}", question_type=QuestionType.MCQ, topic="t", question_text="?",
                       difficulty=list(DifficultyLevel)[0], explanation="Option A is right.",
                       options=[QuestionOption(key=k, text=f"{k}{i}") for k in "ABCD"],
                       correct_option="A", expected_answer=f"A: A{i}") for i in range(40)]
    _shuffle_mcq_options(qs)
    letters = {q.correct_option for q in qs}
    assert len(letters) >= 3
    for i, q in enumerate(qs):
        right = next(o.text for o in q.options if o.key == q.correct_option)
        assert right == f"A{i}"
        assert q.expected_answer == f"{q.correct_option}: A{i}"


# ── data survives a restart when DATABASE_URL is set ──

def test_remote_store_disabled_without_url(tmp_path):
    from app.db.remote_store import RemoteStore
    rs = RemoteStore(url="")
    assert not rs.enabled
    rs.save("x.json", "{}")            # no-op, no thread, no error
    assert rs.restore_into(tmp_path) == 0
    assert rs.flush()


def test_remote_store_round_trip(tmp_path):
    import os, pytest
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_DATABASE_URL to a scratch Postgres database to run this")
    from app.db.remote_store import RemoteStore
    rs = RemoteStore(url=url)
    rs.save("mastery.json", '{"u_1": {}}')
    rs.save("mastery.json", '{"u_1": {"Topic": 1}}')   # latest write wins
    assert rs.flush()
    out = tmp_path / "store"
    assert RemoteStore(url=url).restore_into(out) >= 1
    assert (out / "mastery.json").read_text(encoding="utf-8") == '{"u_1": {"Topic": 1}}'


def test_label_sections_from_document_headings():
    from app.models.schemas import DocumentChunk
    from app.services.rag.ingestion import label_sections

    def ch(i, text):
        return DocumentChunk(id=f"s{i}", doc_id="d", doc_name="p.pdf", chunk_index=i, content=text)

    chunks = [
        ch(0, "Contents 1. Vision ........ 2 2. Technical Details ........ 4 3. Team Member Section ........ 9 ...."),
        ch(1, "Title page and abstract of the paper."),
        ch(2, "1. Vision We want fair aid. The technical details come later."),
        ch(3, "More about the vision and why fair distribution matters to every family. 2. Technical Details Edge AI."),
        ch(4, "Pipeline continues with proofs."),
        ch(5, "3. Team Member Section Alice, Bob."),
    ]
    label_sections(chunks, ["Vision", "Technical Details", "Team Member Section"])
    got = [c.metadata.get("section") for c in chunks]
    assert got == ["Contents", None, "Vision", "Vision", "Technical Details", "Team Member Section"]


# ── proposal gaps: source passage, weak-topic focus, "why" lines, Word/PowerPoint ──

def test_best_passage_picks_the_matching_sentences():
    from app.services.evidence import best_passage
    text = ("Plants need water. Chlorophyll absorbs red and blue light. "
            "This energy splits water molecules. Roots anchor the plant. Leaves are green.")
    got = best_passage(text, "Which colours of light does chlorophyll absorb?", "Red and blue light")
    assert "Chlorophyll absorbs red and blue light" in got
    assert "Roots anchor" not in got


def test_check_step_drops_answers_not_in_notes():
    from app.models.schemas import QuizQuestion, QuestionType, DifficultyLevel
    from app.services.rag.quiz_agent import check_grounding

    def q(i, ans):
        return QuizQuestion(id=f"g{i}", question_type=QuestionType.SHORT_ANSWER, topic="t",
                            difficulty=DifficultyLevel.MEDIUM, question_text="?", expected_answer=ans,
                            explanation="", source_text="Ohm's law says voltage equals current times resistance in a circuit.")
    good = [q(i, "Voltage equals current times resistance.") for i in range(3)]
    bad = q(9, "Photosynthesis converts sunlight into glucose inside chloroplasts.")
    kept = check_grounding(good + [bad])
    assert bad not in kept and len(kept) == 3


def test_weak_topics_for_quiz_plan(monkeypatch):
    from app.db.storage import storage
    from app.models.schemas import TopicMasteryRecord
    from app.services.rag.quiz_agent import weak_topics_for
    monkeypatch.setitem(storage.student_mastery, "u_weak", {
        "Ohm's law": TopicMasteryRecord(topic="Ohm's law", mastery_score=0.2, attempts_count=3, correct_count=0,
                                        predicted_weak_risk=0.8, status="Needs Remediation", doc_ids=["d1"]),
        "Series": TopicMasteryRecord(topic="Series", mastery_score=0.9, attempts_count=3, correct_count=3,
                                     predicted_weak_risk=0.1, status="Mastered", doc_ids=["d1"]),
        "Other doc": TopicMasteryRecord(topic="Other doc", mastery_score=0.1, attempts_count=2, correct_count=0,
                                        predicted_weak_risk=0.9, status="Needs Remediation", doc_ids=["d2"]),
    })
    assert weak_topics_for("u_weak", ["d1"]) == ["Ohm's law"]
    assert weak_topics_for(None, ["d1"]) == []


def test_study_plan_reason_counts_recent_answers():
    from app.models.schemas import TopicMasteryRecord
    from app.services.ml.study_plan import topic_reason
    rec = TopicMasteryRecord(topic="Nothing yet", mastery_score=0.25, attempts_count=4, correct_count=1,
                             predicted_weak_risk=0.75, status="Needs Remediation")
    assert topic_reason("u_nobody", rec) == "You got 3 of 4 questions on this wrong; mastery is 25%."


def test_pptx_and_docx_are_read(tmp_path):
    import pytest
    pptx = pytest.importorskip("pptx")
    import docx
    from app.services.rag.ingestion import ingest_document
    prs = pptx.Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Ohm's Law"
    s.placeholders[1].text = "Voltage equals current times resistance"
    prs.save(tmp_path / "c.pptx")
    d = docx.Document()
    d.add_heading("Respiration", 1)
    d.add_paragraph("Cells release energy from glucose using oxygen.")
    d.save(tmp_path / "b.docx")
    info, chunks = ingest_document(tmp_path / "c.pptx")
    assert "Ohm's Law" in info.topics_covered and "Voltage equals current" in chunks[0].content
    info, chunks = ingest_document(tmp_path / "b.docx")
    assert chunks[0].metadata.get("section") == "Respiration"
