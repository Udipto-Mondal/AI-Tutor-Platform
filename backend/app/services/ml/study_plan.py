"""
Personalized Adaptive Study Plan & Remediation Generator.
Creates tailored 7-day learning schedules and revision flashcards for flagged weak topics.
"""

import re
import uuid
from typing import Dict, List, Optional
from datetime import datetime, timezone

from app.models.schemas import (
    PersonalizedStudyPlan, StudyTask, Flashcard, StudentMasteryReport
)

def generate_flashcards_for_topic(topic: str) -> List[Flashcard]:
    topic_lower = topic.lower()
    
    if "backprop" in topic_lower or "gradient" in topic_lower:
        return [
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="What is the Chain Rule formula used to compute $\\frac{\\partial \\mathcal{L}}{\\partial w_{ij}}$?",
                back_solution="$\\frac{\\partial \\mathcal{L}}{\\partial w_{ij}} = \\frac{\\partial \\mathcal{L}}{\\partial z_j} \\cdot \\frac{\\partial z_j}{\\partial w_{ij}} = \\delta_j \\cdot a_i^{(l-1)}$",
                difficulty="Medium"
            ),
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="Define the error term $\\delta_j^{(l)}$ in backpropagation.",
                back_solution="$\\delta_j^{(l)} = \\frac{\\partial \\mathcal{L}}{\\partial z_j^{(l)}} = \\left(\\sum_k \\delta_k^{(l+1)} w_{jk}^{(l+1)}\\right) \\sigma'(z_j^{(l)})$",
                difficulty="Hard"
            )
        ]
    elif "convolution" in topic_lower or "cnn" in topic_lower:
        return [
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="What is the formula for the spatial output size $O$ of a convolutional layer?",
                back_solution="$O = \\left\\lfloor \\frac{W - K + 2P}{S} \\right\\rfloor + 1$, where $W$ is input size, $K$ is kernel size, $P$ is padding, and $S$ is stride.",
                difficulty="Medium"
            ),
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="Why do we use Max Pooling layers in CNNs?",
                back_solution="To reduce spatial dimensions (downsampling), extract translation-invariant dominant features, and decrease computational complexity.",
                difficulty="Easy"
            )
        ]
    elif "activation" in topic_lower:
        return [
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="Why does the Sigmoid activation suffer from the vanishing gradient problem?",
                back_solution="Because its derivative $\\sigma'(z) = \\sigma(z)(1-\\sigma(z))$ has a maximum value of 0.25, and approaches 0 as $|z| \\to \\infty$, causing backpropagated gradients to vanish in deep networks.",
                difficulty="Medium"
            ),
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="How does Leaky ReLU resolve the 'Dying ReLU' problem?",
                back_solution="By allowing a small, non-zero gradient $\\alpha z$ (with $\\alpha \\approx 0.01$) when $z < 0$, keeping the neuron active.",
                difficulty="Easy"
            )
        ]
    elif "optimization" in topic_lower or "loss" in topic_lower:
        return [
            Flashcard(
                id=f"fc_{uuid.uuid4().hex[:6]}",
                topic=topic,
                front_prompt="What two mechanisms does the Adam optimizer combine?",
                back_solution="1. Momentum (exponential moving average of gradients, 1st moment)\n2. RMSprop (exponential moving average of squared gradients, 2nd moment) with bias correction.",
                difficulty="Hard"
            )
        ]
    return []


def _first_sentences(text: str, n: int = 2) -> str:
    sents = [x.strip() for x in re.split(r"(?<=[.!?।])\s+", re.sub(r"\s+", " ", text or "")) if len(x.split()) >= 5]
    return " ".join(sents[:n])[:400]


def _topic_sources(topic: str) -> List[str]:
    """Documents a topic was quizzed from, found in the stored quizzes (for records made before
    mastery remembered its documents)."""
    try:
        from app.db.storage import storage
        found: List[str] = []
        for quiz in storage.quizzes.values():
            if quiz.doc_ids and (topic in (quiz.topics or []) or any(q.topic == topic for q in quiz.questions)):
                found.extend(d for d in quiz.doc_ids if d not in found)
        return found
    except Exception:
        return []


def _topic_quiz_passages(topic: str) -> str:
    """The note passages that this topic's quiz questions were written from. Used when the
    notes themselves are only in the student's browser (the server has no chunks for them)."""
    try:
        from app.db.storage import storage
        texts: List[str] = []
        for quiz in storage.quizzes.values():
            for q in quiz.questions:
                if q.topic == topic and q.source_text and q.source_text not in texts:
                    texts.append(q.source_text)
        return "\n".join(texts)[:2400]
    except Exception:
        return ""


def _find_topic_notes(t: str, doc_ids: Optional[List[str]], topic_docs: Optional[Dict[str, List[str]]] = None):
    """(chunks, quoted_text) for a topic, looked up only in the document(s) it was quizzed from.

    Searching every document by topic name is what produced cards about an unrelated PDF (a topic
    called "Fundamentals of ANNs" matched the word "fundamentals" in a white paper)."""
    from app.services.rag.vector_store import vector_store
    visible = set(doc_ids or [])
    known = (topic_docs or {}).get(t) or _topic_sources(t)
    sources = [d for d in known if not visible or d in visible]
    try:
        if known and not sources:
            found = []      # its notes are only in the student's browser: never borrow another document
        elif sources:
            found = vector_store.query(t, top_k=2, doc_ids=sources)
            if not found:   # topic name not in the text (e.g. a generated name): use the document's start
                from app.db.storage import storage
                found = [c for c in storage.get_document_chunks(sources[0])
                         if (c.metadata or {}).get("section") != "Contents"][:2]
        elif doc_ids:
            # Source unknown: accept only a passage that contains most of the topic's words
            found = vector_store.query(t, top_k=2, doc_ids=doc_ids, min_coverage=0.75)
            if len({c.doc_id for c in found}) > 1:
                found = [c for c in found if c.doc_id == found[0].doc_id]
        else:
            found = []
    except Exception:
        found = []
    quoted = "" if found or not known else _topic_quiz_passages(t)
    return found, quoted


def _recent_results(student_id: str, topic: str, last: int = 4):
    """(wrong, total) over the student's last few answers on this topic."""
    try:
        from app.db.storage import storage
        subs = sorted((r for r in storage.submissions.values() if r.student_id == student_id),
                      key=lambda r: r.graded_at, reverse=True)
        outcomes = []
        for r in subs:
            for q in r.question_results:
                if q.topic == topic:
                    outcomes.append(bool(q.is_correct))
                    if len(outcomes) >= last:
                        return outcomes.count(False), len(outcomes)
        return outcomes.count(False), len(outcomes)
    except Exception:
        return 0, 0


def topic_reason(student_id: str, rec) -> str:
    """Why this topic is in the plan, in plain words."""
    wrong, total = _recent_results(student_id, rec.topic)
    pct = round(rec.mastery_score * 100)
    if total:
        lead = f"You got {wrong} of your last {total} question{'s' if total != 1 else ''} on this wrong"
    elif rec.attempts_count:
        lead = (f"You got {rec.attempts_count - rec.correct_count} of {rec.attempts_count} "
                f"question{'s' if rec.attempts_count != 1 else ''} on this wrong")
    else:
        lead = "This is one of your least-practised topics"
    return f"{lead}; mastery is {pct}%."


def notes_flashcards(topics: List[str], doc_ids: Optional[List[str]],
                     topic_docs: Optional[Dict[str, List[str]]] = None) -> List[Flashcard]:
    """Flashcards for weak topics, written from the student's own notes.

    Each topic is looked up only in the document(s) it was quizzed from. Searching every
    document by topic name is what produced cards about an unrelated PDF (a topic called
    "Fundamentals of ANNs" matched the word "fundamentals" in a white paper)."""
    from app.services.rag.vector_store import vector_store
    from app.services.llm import generate_json, llm_available

    passages = {}
    for t in topics[:3]:
        found, quoted = _find_topic_notes(t, doc_ids, topic_docs)
        if found:
            passages[t] = "\n".join(c.content[:1200] for c in found)
        elif quoted:
            passages[t] = quoted

    cards: List[Flashcard] = []
    if passages and llm_available():
        notes = "\n\n".join(f"[{t}]\n{p}" for t, p in passages.items())
        data = generate_json(f"""Write revision flashcards from the student's notes below: 2 cards per topic.
Front: a short question that checks understanding. Back: a short, correct answer taken from the notes.
Write maths in LaTeX inside $...$ and double every backslash for JSON. Use the notes' language.

{notes[:9000]}

Reply ONLY with a JSON array: [{{"topic": "...", "front": "...", "back": "..."}}]""", timeout=30)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("front") and item.get("back"):
                    cards.append(Flashcard(id=f"fc_{uuid.uuid4().hex[:6]}", topic=str(item.get("topic") or topics[0])[:80],
                                           front_prompt=str(item["front"])[:500], back_solution=str(item["back"])[:800],
                                           difficulty="Medium"))
    if not cards:
        for t, p in passages.items():
            back = _first_sentences(p)
            if back:
                cards.append(Flashcard(id=f"fc_{uuid.uuid4().hex[:6]}", topic=t,
                                       front_prompt=f"What do your notes say about {t}?",
                                       back_solution=back, difficulty="Medium"))
    for t in topics:
        if t not in passages:
            cards.extend(generate_flashcards_for_topic(t))   # built-in cards for the sample topics
    unique: List[Flashcard] = []
    seen = set()
    for c in cards:                                         # two topics can map to the same built-in cards
        key = re.sub(r"\W+", " ", c.front_prompt.lower()).strip()
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def build_personalized_study_plan(student_profile: StudentMasteryReport,
                                  doc_ids: Optional[List[str]] = None) -> PersonalizedStudyPlan:
    weak_topics = list(student_profile.weak_topics)
    if not weak_topics:
        # No weak topics: work on the lowest-mastery ones
        sorted_topics = sorted(student_profile.topic_breakdown, key=lambda x: x.mastery_score)
        weak_topics = [t.topic for t in sorted_topics[:2]]
    if not weak_topics:
        return PersonalizedStudyPlan(
            plan_id=f"plan_{uuid.uuid4().hex[:8]}",
            student_id=student_profile.student_id,
            generated_at=datetime.now(timezone.utc),
            weak_topics=[],
            daily_schedule=[],
            recommended_flashcards=[],
            encouragement_note="Take a quiz in Quiz Studio first. Your plan is built from the topics you find hardest.",
        )

    from app.services.evidence import best_passage, section_at
    records = {r.topic: r for r in student_profile.topic_breakdown}
    topic_docs = {r.topic: list(r.doc_ids or []) for r in student_profile.topic_breakdown}
    notes = {}
    for topic in weak_topics[:3]:
        found, quoted = _find_topic_notes(topic, doc_ids, topic_docs)
        if found:
            c = found[0]
            sec = (c.metadata or {}).get("section")
            passage = best_passage(c.content, topic, "") or None
            sec = section_at(c.content, passage or "", None if sec == "Contents" else sec)
            notes[topic] = {"source_doc_id": c.doc_id, "source_doc": c.doc_name,
                            "source_section": sec, "source_passage": passage}
        elif quoted:
            notes[topic] = {"source_passage": best_passage(quoted, topic, "") or None}

    tasks = []
    day = 1
    
    plan_days = 7
    for topic in weak_topics:
        if day > plan_days:
            break
        tasks.append(StudyTask(
            id=f"task_{uuid.uuid4().hex[:6]}",
            day_number=day,
            topic=topic,
            task_type="concept_review",
            title=f"Master Core Concept: {topic}",
            description=f"Read course notes on {topic}. Pay special attention to definitions, assumptions, and derivation steps.",
            duration_minutes=25,
            completed=False,
            reason=topic_reason(student_profile.student_id, records[topic]) if topic in records else None,
            **notes.get(topic, {}),
        ))
        
        tasks.append(StudyTask(
            id=f"task_{uuid.uuid4().hex[:6]}",
            day_number=day + 1,
            topic=topic,
            task_type="handwritten_practice",
            title=f"Handwritten Derivation Practice: {topic}",
            description=f"Write out complete step-by-step mathematical proofs or architecture diagrams by hand on the canvas.",
            duration_minutes=20,
            completed=False
        ))
        
        tasks.append(StudyTask(
            id=f"task_{uuid.uuid4().hex[:6]}",
            day_number=day + 2,
            topic=topic,
            task_type="quiz",
            title=f"Targeted Retention Assessment: {topic}",
            description=f"Take a 5-question adaptive quiz to verify your mastery score improvement.",
            duration_minutes=15,
            completed=False
        ))
        day += 3
    tasks = [t for t in tasks if t.day_number <= plan_days]   # the plan is a 7-day sprint

    # Compile recommended flashcards
    flashcards = notes_flashcards(weak_topics, doc_ids, topic_docs)
        
    plan = PersonalizedStudyPlan(
        plan_id=f"plan_{uuid.uuid4().hex[:8]}",
        student_id=student_profile.student_id,
        generated_at=datetime.now(timezone.utc),
        weak_topics=weak_topics,
        daily_schedule=tasks,
        recommended_flashcards=flashcards,
        encouragement_note=f"You are making steady progress! Focusing 20-30 minutes daily on {weak_topics[0]} will bring your mastery above 85%."
    )
    
    return plan
