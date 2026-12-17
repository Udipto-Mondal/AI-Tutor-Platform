"""
Quiz Generation Agent.
Builds quizzes from the selected document's own chunks.

  * With GEMINI_API_KEY set on the server: Gemini writes the questions from
    labelled passages, each question cites the passage it came from, and a
    check step drops malformed questions.
  * Without a key: a template generator builds fill-in-the-blank MCQs and
    "explain from your notes" questions from cleaned sentences, with the real
    source passage stored as the expected answer.

Every question records the chunk ids it came from in `source_chunks`.
"""

import re
import uuid
import random
from collections import Counter
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timezone

from app.models.schemas import (
    Quiz, QuizQuestion, QuestionOption, RubricItem,
    QuestionType, DifficultyLevel, QuizGenerationRequest, DocumentChunk
)
from app.services.rag.vector_store import vector_store
from app.services.llm import generate_json, llm_available
from app.services.text_grading import content_words

ALL_TOPICS_LABELS = {"all chapters & topics", "সকল অধ্যায় ও সামগ্রিক বিষয়বস্তু"}


# ───────────────────────── text cleaning ─────────────────────────

def _clean_text(text: str) -> str:
    """Strip page markers, LaTeX, markdown and spaced-out headers for clean display."""
    if not text:
        return text
    text = re.sub(r"-{2,}\s*Page\s*\d+\s*-{2,}", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d+\s*\|\s*(?:[A-Za-z]\s){3,}[A-Za-z]?\b", " ", text)   # "10 | P a g e"
    text = re.sub(r"\$\$[^$]+\$\$", "", text)
    text = re.sub(r"\$[^$\n]+\$", "", text)
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"`+([^`]+)`+", r"\1", text)
    text = re.sub(r"[-_=]{2,}", " ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def _headings(text: str) -> List[str]:
    return [h.strip() for h in re.findall(r"^#{1,4}\s+(.+)$", text or "", flags=re.MULTILINE)]


def _looks_like_sentence(s: str) -> bool:
    words = s.split()
    if not (6 <= len(words) <= 45):
        return False
    letters = sum(ch.isalpha() for ch in s)
    if letters < 0.6 * len(s.replace(" ", "")):
        return False                        # mostly digits/symbols: page numbers, tables, formulas
    if not re.search(r"[.!?।]$", s) and len(words) < 10:
        return False                        # short line without an ending: a heading
    if sum(1 for w in words if len(w) == 1) > len(words) * 0.4:
        return False                        # "P a g e" style spaced letters
    return True


def _sentences_with_source(chunks: List[DocumentChunk]) -> List[Tuple[str, DocumentChunk]]:
    out, seen = [], set()
    for c in chunks:
        # Headings and page markers sit on their own lines in the source; split on them first.
        for block in re.split(r"\n+|(?<=[.!?।])\s+", c.content):
            s = _clean_text(block)
            if s and s not in seen and _looks_like_sentence(s):
                seen.add(s)
                out.append((s, c))
    return out


def _topic_for(chunk: DocumentChunk, request_topic: Optional[str]) -> str:
    if request_topic and request_topic.strip().lower() not in ALL_TOPICS_LABELS:
        return request_topic.strip()[:80]
    hs = _headings(chunk.content)
    if hs:
        return _clean_text(hs[0])[:80]
    name = re.sub(r"\.(pdf|md|txt|docx?)$", "", chunk.doc_name or "Study notes", flags=re.IGNORECASE)
    return name.replace("_", " ").strip()[:80] or "Study notes"


# ───────────────────────── LLM path ─────────────────────────

_QUESTION_BOILERPLATE = set(content_words(
    "explain what your notes say about in your own words according to which word completes this sentence "
    "write answer step by step hand describe"))


def _norm_words(text: str) -> set:
    return set(content_words(text or "")) - _QUESTION_BOILERPLATE


def _is_duplicate(q: QuizQuestion, existing: List[QuizQuestion]) -> bool:
    """Same question asked twice (in other words), or two MCQs with the same right answer."""
    words = _norm_words(q.question_text)
    for e in existing:
        other = _norm_words(e.question_text)
        if words and other and len(words & other) / max(1, len(words | other)) >= 0.6:
            return True
        if q.options and e.options and q.correct_option and e.correct_option:
            a = next((o.text for o in q.options if o.key == q.correct_option), "")
            b = next((o.text for o in e.options if o.key == e.correct_option), "")
            if a and b and a.strip().lower() == b.strip().lower() and len(a.split()) >= 2:
                return True
    return False


def _llm_questions(chunks: List[DocumentChunk], request: QuizGenerationRequest, count: int,
                   avoid: List[QuizQuestion], want_hw: bool) -> List[QuizQuestion]:
    labelled = {f"P{i+1}": c for i, c in enumerate(chunks)}
    context = "\n\n".join(f"[{label}] {_clean_text(c.content)[:1800]}" for label, c in labelled.items())
    hw_rule = ("Make exactly one question of type handwritten_derivation: a worked, step-by-step answer "
               "(a calculation, derivation or multi-step explanation) the student writes by hand."
               if want_hw else "Do not use handwritten_derivation.")
    topic_hint = (request.topics or [""])[0]
    if topic_hint.strip().lower() in ALL_TOPICS_LABELS:
        topic_hint = ""
    weak = getattr(request, "_weak_focus", []) or []
    weak_rule = (f' The student is weak on: {", ".join(chr(34) + w + chr(34) for w in weak)}. '
                 "Make about half of the questions about those topics." if weak and not topic_hint else "")
    avoid_text = "\n".join(f"- {q.question_text}" for q in avoid) or "(none)"
    level = {"easy": "recall of key facts and definitions",
             "medium": "understanding: explain why/how, compare, apply a rule to a simple case",
             "hard": "application and analysis: multi-step problems, predicting outcomes, spotting misconceptions"}
    data = generate_json(f"""You are an expert teacher writing an exam strictly from the student's notes below.
Write {count} questions. Difficulty: {request.difficulty.value} ({level.get(request.difficulty.value, "")}).
{hw_rule}
Mix "mcq" and "short_answer" (about half each).{f' Focus on: "{topic_hint}".' if topic_hint else ' Cover different parts of the notes.'}{weak_rule}

Rules:
- Each question tests a DIFFERENT idea. Never ask the same thing twice in other words.
- Prefer questions that check understanding (why, how, what happens if, calculate) over copying a sentence.
- No fill-in-the-blank and no "which word completes this sentence".
- MCQ: exactly 4 options A-D, one clearly correct. Wrong options must be plausible for this subject
  (common misconceptions, related quantities or rules), similar in length and style to the right one.
- Every question must be answerable from the notes; give the passage label it relies on in "source".
- "expected_answer": a complete model answer in plain sentences, covering every point the question asks for.
- "topic": a specific concept name from the notes, 2 to 5 words (for example "Series circuits", not "Key findings").
- Write maths in LaTeX inside $...$ and double every backslash for JSON (for example \\\\frac{{V}}{{R}}).
- Write in the same language as the notes. Never use page numbers or headers as answers.

Questions already used (do not repeat these ideas):
{avoid_text}

Notes:
{context[:14000]}

Reply ONLY with a JSON array of objects:
{{"question_type": "mcq"|"short_answer"|"handwritten_derivation", "topic": "...", "question_text": "...",
 "options": [{{"key":"A","text":"..."}}, ...], "correct_option": "A", "expected_answer": "...",
 "explanation": "...", "source": "P1",
 "rubric": [{{"criterion":"...","points":0.5,"description":"..."}}]}}""", timeout=50, attempts=3)

    if not isinstance(data, list):
        return []
    all_text = "\n\n".join(_clean_text(c.content) for c in chunks)
    out: List[QuizQuestion] = []
    for item in data:
        try:
            if not isinstance(item, dict):
                continue
            q_type = QuestionType(item.get("question_type", "mcq"))
            text = str(item.get("question_text", "")).strip()
            expected = str(item.get("expected_answer", "")).strip()
            src = labelled.get(str(item.get("source", "")).strip().strip("[]"))
            options = None
            correct = None
            if q_type == QuestionType.MCQ:
                raw_opts = item.get("options", [])
                if raw_opts and isinstance(raw_opts[0], str):        # ["...", "..."] form
                    raw_opts = [{"key": "ABCD"[i], "text": t} for i, t in enumerate(raw_opts[:4])]
                options = [QuestionOption(key=str(o["key"]).strip().upper()[:1], text=str(o["text"]).strip())
                           for o in raw_opts]
                correct = str(item.get("correct_option", "")).strip().upper()[:1]
                if len(options) != 4 or correct not in {o.key for o in options} or \
                        len({o.text.lower() for o in options}) != 4:
                    continue
            if len(text) < 10 or len(expected) < 3:
                continue
            rubric = None
            if item.get("rubric") and q_type != QuestionType.MCQ:
                rubric = [RubricItem(criterion=str(r.get("criterion", "Criterion")),
                                     points=float(r.get("points", 0.5)),
                                     description=str(r.get("description", ""))) for r in item["rubric"]
                          if isinstance(r, dict)] or None
            q = QuizQuestion(
                id=f"q_{uuid.uuid4().hex[:6]}",
                question_type=q_type,
                topic=str(item.get("topic") or (src and _topic_for(src, topic_hint)) or "Study notes")[:80],
                difficulty=request.difficulty,
                question_text=text,
                options=options,
                correct_option=correct,
                expected_answer=expected,
                explanation=str(item.get("explanation", "")).strip() or expected,
                rubric=rubric,
                source_chunks=[src.id] if src else [],
                source_text=(_clean_text(src.content) if src else all_text)[:3000],
            )
            if _is_duplicate(q, avoid + out):
                continue
            out.append(q)
        except Exception as e:
            print(f"[QuizAgent] Skipping malformed LLM question: {e}")
    return out


def weak_topics_for(student_id: Optional[str], doc_ids: Optional[List[str]], limit: int = 3) -> List[str]:
    """The student's weakest topics that were quizzed from these documents (the agent's Plan step)."""
    if not student_id or not doc_ids:
        return []
    from app.db.storage import storage as _storage
    recs = _storage.student_mastery.get(student_id, {}).values()
    weak = [r for r in recs
            if set(r.doc_ids or []) & set(doc_ids) and r.attempts_count > 0
            and (r.status == "Needs Remediation" or r.mastery_score < 0.6)]
    weak.sort(key=lambda r: r.mastery_score)
    return [r.topic for r in weak[:limit]]


def _grounded(q: QuizQuestion) -> bool:
    """The agent's Check step: the model answer must come from the passage it cites."""
    if not q.source_text or q.question_type == QuestionType.MCQ and not q.expected_answer:
        return True
    answer = q.expected_answer or ""
    if q.question_type == QuestionType.MCQ and q.options:
        answer = next((o.text for o in q.options if o.key == q.correct_option), answer)
    want = set(content_words(answer))
    if len(want) < 3:
        return True                      # too short to judge (a number, a name)
    have = set(content_words(q.source_text))
    return len(want & have) / len(want) >= 0.2


def check_grounding(questions: List[QuizQuestion]) -> List[QuizQuestion]:
    """Drop questions whose answers are not in the notes, unless that would remove most of the quiz."""
    kept = [q for q in questions if _grounded(q)]
    dropped = len(questions) - len(kept)
    if dropped:
        print(f"[QuizAgent] Check step: {dropped} question(s) not supported by their notes passage")
    return kept if len(kept) >= max(1, len(questions) // 2) else questions


def generate_quiz_with_llm(chunks: List[DocumentChunk], request: QuizGenerationRequest) -> Optional[List[QuizQuestion]]:
    if not llm_available() or not chunks:
        return None
    questions = check_grounding(_llm_questions(chunks, request, request.num_questions, [], request.include_handwritten))
    if questions and len(questions) < request.num_questions:
        # Ask once more for the missing ones, listing what we already have so nothing repeats.
        has_hw = any(q.question_type == QuestionType.HANDWRITTEN_DERIVATION for q in questions)
        more = _llm_questions(chunks, request, request.num_questions - len(questions), questions,
                              request.include_handwritten and not has_hw)
        questions += check_grounding(more)
    if not questions:
        return None
    if len(questions) < request.num_questions:
        print(f"[QuizAgent] LLM gave {len(questions)}/{request.num_questions} usable questions; topping up from templates.")
        for q in _generate_from_chunks(chunks, request):
            if len(questions) >= request.num_questions:
                break
            if not _is_duplicate(q, questions):
                questions.append(q)
    return questions[: request.num_questions]


# ───────────────────────── template path ─────────────────────────

_COMMON = set("""
about above across after again against along already also although always among another answer around because become before
being below between beyond both called cannot could different during early either enough every example first following found
further given great however important include including instead large later least level little local makes making many might
model more most much must never number often order other others over part place point possible present process rather really
result same second several should show shown since small some something still such system take taken than that their them
then there therefore these they thing things think this those though three through under until upon used using various very
what when where whether which while whole within without world would years""".split())


def _key_terms(sentences: List[str]) -> List[str]:
    """Distinctive terms in the notes (used as blanks and MCQ options): technical words first."""
    counts = Counter()
    for s in sentences:
        for w in set(re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}|[\u0980-\u09FF]{3,}", s)):
            if w.lower() in _COMMON or w.lower() in {"the", "and", "with", "from", "into", "have", "were", "been"}:
                continue
            counts[w] += 1

    def weight(w: str) -> float:
        technical = (any(ch.isupper() for ch in w[1:]) or any(ch.isdigit() for ch in w) or "-" in w
                     or len(w) >= 8 or any("\u0980" <= ch <= "\u09FF" for ch in w))
        return counts[w] * (2.0 if technical else 1.0) + (0.5 if len(w) >= 6 else 0.0)

    return sorted(counts, key=weight, reverse=True)[:60]


def _sections(chunks: List[DocumentChunk]) -> List[Tuple[str, str, DocumentChunk]]:
    """(heading, body, chunk) for every markdown-style section with real sentences in it."""
    out = []
    for c in chunks:
        parts = re.split(r"(?m)^#{1,4}\s+(.+)$", c.content)
        for i in range(1, len(parts) - 1, 2):
            heading = _clean_text(parts[i])[:80]
            body_sents = [_clean_text(x) for x in re.split(r"\n+|(?<=[.!?।])\s+", parts[i + 1])]
            body = " ".join(x for x in body_sents if x and _looks_like_sentence(x))
            if heading and len(body.split()) >= 12:
                out.append((heading, body, c))
    return out


def generate_heuristic_quiz(context_text: str, request: QuizGenerationRequest) -> List[QuizQuestion]:
    """Kept for backward compatibility: builds a quiz from plain text."""
    if context_text and len(context_text.strip()) > 200:
        fake = DocumentChunk(id="ctx_chunk_000", doc_id="ctx", doc_name="notes", chunk_index=0,
                             content=context_text, metadata={})
        qs = _generate_from_chunks([fake], request)
        if qs:
            return qs
    return _generate_default_dl_quiz(request)


def _word_kind(w: str) -> str:
    """Rough word type, so the wrong options are the same kind of word as the right one."""
    lw = w.lower()
    if any("\u0980" <= ch <= "\u09FF" for ch in lw):
        return "noun"
    if lw.endswith("ly"):
        return "adverb"
    if lw.endswith(("ing", "ed", "ise", "ize", "ate", "ates", "ises", "izes")):
        return "verb"
    if lw.endswith(("ous", "ive", "ible", "able", "al", "ic", "ful", "less", "ent", "ant")):
        return "adjective"
    return "noun"


def _generate_from_chunks(chunks: List[DocumentChunk], request: QuizGenerationRequest) -> List[QuizQuestion]:
    pairs = _sentences_with_source(chunks)
    if len(pairs) < 3:
        return []
    sentences = [s for s, _ in pairs]
    is_bangla = any("ঀ" <= ch <= "৿" for ch in " ".join(sentences[:20]))
    terms = _key_terms(sentences)
    request_topic = (request.topics or [None])[0]

    random.shuffle(pairs)
    sections = _sections(chunks)
    random.shuffle(sections)
    questions: List[QuizQuestion] = []
    used = set()
    needed = max(1, request.num_questions)
    hw_done = not request.include_handwritten

    def passage_around(chunk: DocumentChunk, sentence: str) -> str:
        """The sentence plus its neighbours from the same chunk: the reference answer."""
        same = [s for s, c in pairs if c.id == chunk.id]
        same_sorted = sorted(same, key=lambda s: _clean_text(chunk.content).find(s))
        i = same_sorted.index(sentence) if sentence in same_sorted else 0
        return " ".join(same_sorted[max(0, i - 1): i + 2])

    used_sentences, used_terms = set(), set()
    for sentence, chunk in pairs:
        if len(questions) >= needed:
            break
        if sentence in used_sentences:
            continue                                  # one question per sentence: no near-repeats
        sent_terms = [t for t in terms if re.search(rf"(?<!\w){re.escape(t)}(?!\w)", sentence)]
        term = next((t for t in sent_terms if t.lower() not in used_terms and _word_kind(t) == "noun"), None) \
            or next((t for t in sent_terms if t.lower() not in used_terms), None)
        topic = _topic_for(chunk, request_topic)
        n = len(questions)

        # Every third question (and one handwritten if asked) asks for an explanation.
        if term and (not hw_done or n % 3 == 2):
            reference = passage_around(chunk, sentence)
            if sections:
                heading, reference, chunk = sections.pop(0)
                term, topic = heading, (request_topic if request_topic and request_topic.strip().lower() not in ALL_TOPICS_LABELS else heading)
            q_type = QuestionType.HANDWRITTEN_DERIVATION if not hw_done else QuestionType.SHORT_ANSWER
            hw_done = True
            q_text = (f"আপনার নোট অনুযায়ী \"{term}\" সম্পর্কে কী বলা হয়েছে? নিজের ভাষায় ব্যাখ্যা করুন।" if is_bangla else
                      f"In your own words, explain what your notes say about \"{term}\"."
                      + (" Write your answer step by step by hand." if q_type == QuestionType.HANDWRITTEN_DERIVATION else ""))
            questions.append(QuizQuestion(
                id=f"q_{uuid.uuid4().hex[:6]}", question_type=q_type, topic=topic, difficulty=request.difficulty,
                question_text=q_text, expected_answer=reference,
                explanation=f"From your notes: \"{reference[:300]}\"",
                rubric=[RubricItem(criterion="Key ideas from the notes", points=0.6, description="Covers the main points of the passage"),
                        RubricItem(criterion="Accuracy", points=0.4, description="Nothing contradicts the notes")],
                source_chunks=[chunk.id],
                source_text=_clean_text(chunk.content)[:3000],
            ))
            used.add((sentence, term))
            used_sentences.add(sentence)
            used_terms.add(str(term).lower())
            continue

        # Fill-in-the-blank MCQ: the blanked word plus three other terms from the same notes.
        if term:
            kind = _word_kind(term)
            distractors = [t for t in terms if t.lower() != term.lower() and t not in sent_terms
                           and _word_kind(t) == kind and t.lower().rstrip("s") != term.lower().rstrip("s")]
            # Prefer distractors that look like the answer (same word type, similar length).
            distractors.sort(key=lambda t: abs(len(t) - len(term)) + random.random() * 3)
            if len(distractors) < 3:
                continue
            opts_text = [term] + distractors[:3]
            random.shuffle(opts_text)
            keys = ["A", "B", "C", "D"]
            correct = keys[opts_text.index(term)]
            blanked = re.sub(rf"(?<!\w){re.escape(term)}(?!\w)", "_____", sentence, count=1)
            q_text = (f"আপনার নোট অনুযায়ী শূন্যস্থান পূরণ করুন:\n\n\"{blanked}\"" if is_bangla else
                      f"According to your notes, which word completes this sentence?\n\n\"{blanked}\"")
            questions.append(QuizQuestion(
                id=f"q_{uuid.uuid4().hex[:6]}", question_type=QuestionType.MCQ, topic=topic,
                difficulty=request.difficulty, question_text=q_text,
                options=[QuestionOption(key=keys[i], text=opts_text[i]) for i in range(4)],
                correct_option=correct, expected_answer=f"{correct}: {term}",
                explanation=f"From your notes: \"{sentence}\"",
                source_chunks=[chunk.id],
                source_text=_clean_text(chunk.content)[:3000],
            ))
            used.add((sentence, term))
            used_sentences.add(sentence)
            used_terms.add(term.lower())

    unique: List[QuizQuestion] = []
    for q in questions:
        if not _is_duplicate(q, unique):
            unique.append(q)
    return unique[:needed]


def _generate_from_context(context_text: str, request: QuizGenerationRequest) -> List[QuizQuestion]:
    return generate_heuristic_quiz(context_text, request)


def _generate_default_dl_quiz(request: QuizGenerationRequest) -> List[QuizQuestion]:
    """Rich, diverse CS & Deep Learning quiz pool supporting 5, 10, 15, 20+ questions with dynamic randomization."""
    raw_pool = [
        # 1. Backprop Derivation
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.HANDWRITTEN_DERIVATION,
            topic="Backpropagation & Gradients",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Derive the gradient of the loss $\\mathcal{L}$ with respect to the weight $w_{ij}^{(l)}$ in layer $l$ using the chain rule. Write down the step-by-step equations for $\\frac{\\partial \\mathcal{L}}{\\partial z_j^{(l)}}$ and the weight update.",
            expected_answer="Step 1: By chain rule, dL/dw_ij^(l) = (dL/dz_j^(l)) * (dz_j^(l)/dw_ij^(l)). Step 2: Since z_j^(l) = sum(w_jk a_k) + b, dz_j/dw_ij = a_i^(l-1). Step 3: Let error term delta_j^(l) = dL/dz_j^(l). Then dL/dw_ij = delta_j^(l) * a_i^(l-1).",
            explanation="The chain rule decomposes the loss derivative into the error term delta of the current neuron multiplied by the activation output of the previous layer.",
            rubric=[
                RubricItem(criterion="Application of Chain Rule", points=0.35, description="Correctly states dL/dw = (dL/dz) * (dz/dw)"),
                RubricItem(criterion="Identification of dz/dw = a^(l-1)", points=0.35, description="Correctly computes partial derivative with respect to weight"),
                RubricItem(criterion="Final Error Propagation Formula", points=0.30, description="Accurately defines delta term and final gradient product")
            ],
            source_chunks=[]
        ),
        # 2. Vanishing Gradient MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Activation Functions",
            difficulty=DifficultyLevel.EASY,
            question_text="Which activation function is most susceptible to the 'Vanishing Gradient' problem when neuron activations become very large in magnitude?",
            options=[
                QuestionOption(key="A", text="Sigmoid / Logistic"),
                QuestionOption(key="B", text="ReLU (Rectified Linear Unit)"),
                QuestionOption(key="C", text="Leaky ReLU"),
                QuestionOption(key="D", text="Linear Activation")
            ],
            correct_option="A",
            expected_answer="A: Sigmoid / Logistic",
            explanation="The derivative of the Sigmoid function is sigma(z)*(1 - sigma(z)), which approaches 0 for large positive or negative values of z, causing gradients to vanish during backpropagation.",
            source_chunks=[]
        ),
        # 3. CNN Dimension Calculation Derivation
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.HANDWRITTEN_DERIVATION,
            topic="Convolutional Neural Networks",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Given an input image of size $32 \\times 32$, a filter/kernel of size $5 \\times 5$, padding $P = 2$, and stride $S = 1$, calculate the output spatial dimension $O$. Show your formula and calculation.",
            expected_answer="Formula: O = ((W - K + 2P) / S) + 1. Calculation: O = ((32 - 5 + 2*2) / 1) + 1 = 32. Output dimension is 32x32.",
            explanation="Same padding preserves spatial dimensions.",
            rubric=[
                RubricItem(criterion="Formula Recall", points=0.30, description="Correctly states O = (W - K + 2P)/S + 1"),
                RubricItem(criterion="Substitution of Values", points=0.40, description="Substitutes W=32, K=5, P=2, S=1 accurately"),
                RubricItem(criterion="Final Correct Dimension", points=0.30, description="Arrives at 32x32")
            ],
            source_chunks=[]
        ),
        # 4. Adam Optimizer Short Answer
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.SHORT_ANSWER,
            topic="Loss Functions & Optimization",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="How does the Adam optimizer combine the principles of Momentum and RMSprop?",
            expected_answer="Adam combines Momentum (first moment: exponentially weighted avg of gradients) with RMSprop (second moment: exponentially weighted avg of squared gradients), plus bias correction.",
            explanation="Adam tracks directional velocity and per-parameter scale for adaptive learning rates.",
            rubric=[
                RubricItem(criterion="Momentum Explanation", points=0.5, description="Mentions first moment"),
                RubricItem(criterion="RMSprop Explanation", points=0.5, description="Mentions second moment")
            ],
            source_chunks=[]
        ),
        # 5. Dropout MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Regularization & Dropout",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="How does Dropout operate during the training phase versus the test/evaluation phase?",
            options=[
                QuestionOption(key="A", text="Neurons are randomly dropped during training; at test time all neurons are active and weights are scaled"),
                QuestionOption(key="B", text="Neurons are randomly dropped in both training and testing with rate p"),
                QuestionOption(key="C", text="Neurons are only dropped during test time to introduce stochastic ensemble behavior"),
                QuestionOption(key="D", text="Dropout only zeroes out the bias parameters during training")
            ],
            correct_option="A",
            expected_answer="A: Neurons are randomly dropped during training; at test time all neurons are active and weights are scaled",
            explanation="During training, activations are randomly masked with probability p. At test time, the full network is used with weights scaled by (1-p).",
            source_chunks=[]
        ),
        # 6. QuickSort Partitioning MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Data Structures & Big-O Complexity",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Under what conditions does standard QuickSort exhibit its worst-case runtime of O(n^2)?",
            options=[
                QuestionOption(key="A", text="When pivots consistently partition the array into 0 and n-1 subproblems (e.g. sorted array with first element as pivot)"),
                QuestionOption(key="B", text="When the recursion stack exceeds heap memory allocation limits"),
                QuestionOption(key="C", text="When all array elements are distinct prime numbers"),
                QuestionOption(key="D", text="When partitioning is executed concurrently across multiple threads")
            ],
            correct_option="A",
            expected_answer="A: When pivots consistently partition the array into 0 and n-1 subproblems",
            explanation="Highly unbalanced partitions create recursion trees of depth n with O(n) work per level, producing O(n^2) total operations.",
            source_chunks=[]
        ),
        # 7. Hash Table Collisions Short Answer
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.SHORT_ANSWER,
            topic="Data Structures & Big-O Complexity",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Compare the memory and traversal characteristics of Separate Chaining versus Open Addressing (Linear Probing) in Hash Tables.",
            expected_answer="Chaining uses auxiliary linked lists or trees per bucket, avoiding primary clustering but incurring pointer overhead. Open addressing stores all entries within the contiguous array, improving cache locality but suffering from primary clustering when load factors are high.",
            explanation="Separate chaining trades pointer space for graceful degradation; open addressing optimizes cache efficiency at the cost of clustering risk.",
            rubric=[
                RubricItem(criterion="Separate Chaining Analysis", points=0.50, description="Explains auxiliary lists/pointers and lack of table overflow"),
                RubricItem(criterion="Open Addressing Analysis", points=0.50, description="Explains contiguous array storage, cache locality, and clustering")
            ],
            source_chunks=[]
        ),
        # 8. Master Theorem Derivation
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.HANDWRITTEN_DERIVATION,
            topic="Algorithm Design & Edge Cases",
            difficulty=DifficultyLevel.HARD,
            question_text="Using the Master Theorem, derive the asymptotic runtime complexity of the recurrence relation: $T(n) = 2T(n/2) + O(n)$. Write down the values of $a, b, f(n)$, the critical exponent $\\log_b a$, and explain which case applies.",
            expected_answer="Parameters: a=2, b=2, f(n)=O(n). Critical exponent log_2(2) = 1. Since f(n) = Theta(n^1), this is Case 2: T(n) = Theta(n^(log_b a) * log n) = Theta(n log n).",
            explanation="Equal work across all log2(n) levels of the recursion tree yields Theta(n log n).",
            rubric=[
                RubricItem(criterion="Parameter Identification", points=0.35, description="Correctly states a=2, b=2, f(n)=O(n)"),
                RubricItem(criterion="Critical Exponent", points=0.35, description="Computes log_2(2) = 1 and compares with f(n)"),
                RubricItem(criterion="Case Conclusion", points=0.30, description="Concludes with Theta(n log n)")
            ],
            source_chunks=[]
        ),
        # 9. Softmax Invariance MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Activation Functions",
            difficulty=DifficultyLevel.HARD,
            question_text="Why is subtracting the maximum logit (c = max(z)) from all logits before computing Softmax mathematically invariant and numerically beneficial?",
            options=[
                QuestionOption(key="A", text="Softmax is shift-invariant (multiplying top & bottom by exp(-c)), and subtracting max(z) prevents floating-point overflow"),
                QuestionOption(key="B", text="It forces all probabilities to sum to 2.0 instead of 1.0 for higher precision"),
                QuestionOption(key="C", text="It inverts the matrix rank so the Hessian becomes strictly diagonal"),
                QuestionOption(key="D", text="It eliminates the need to compute derivatives during backpropagation")
            ],
            correct_option="A",
            expected_answer="A: Softmax is shift-invariant, and subtracting max(z) prevents floating-point overflow",
            explanation="exp(z_i - c) / sum(exp(z_j - c)) = (exp(z_i)/exp(c)) / (sum(exp(z_j))/exp(c)) = Softmax(z_i). The maximum exponent becomes exp(0) = 1, eliminating overflow.",
            source_chunks=[]
        ),
        # 10. Cross Entropy vs MSE MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Loss Functions & Optimization",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Why is Categorical Cross-Entropy preferred over Mean Squared Error (MSE) for multi-class classification networks with Softmax output?",
            options=[
                QuestionOption(key="A", text="Cross-Entropy gradient simplifies to (p_i - y_i), preventing vanishing gradients when predictions are confident but wrong"),
                QuestionOption(key="B", text="MSE requires calculating square roots which cannot be parallelized on GPUs"),
                QuestionOption(key="C", text="Cross-Entropy ensures the loss function is strictly non-convex for better exploration"),
                QuestionOption(key="D", text="MSE cannot accept one-hot encoded ground truth vectors")
            ],
            correct_option="A",
            expected_answer="A: Cross-Entropy gradient simplifies to (p_i - y_i), preventing vanishing gradients",
            explanation="Combining Softmax with Cross-Entropy cancels out the sigmoid/softmax derivative denominator, maintaining strong gradient signals even when predictions are far off.",
            source_chunks=[]
        ),
        # 11. Self-Attention Complexity MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Recurrent Neural Networks & Attention",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="What is the computational and memory time complexity of standard Scaled Dot-Product Attention with sequence length N and embedding dimension d?",
            options=[
                QuestionOption(key="A", text="O(N^2 * d) computation and O(N^2) memory for the attention matrix"),
                QuestionOption(key="B", text="O(N * d^2) computation and O(N) memory"),
                QuestionOption(key="C", text="O(N * log N * d) computation and O(d) memory"),
                QuestionOption(key="D", text="O(N^3 * d) computation and O(N * d) memory")
            ],
            correct_option="A",
            expected_answer="A: O(N^2 * d) computation and O(N^2) memory for the attention matrix",
            explanation="Computing Q * K^T requires multiplying (N x d) by (d x N), resulting in an (N x N) attention score matrix taking O(N^2) memory and O(N^2 * d) FLOPs.",
            source_chunks=[]
        ),
        # 12. Batch Normalization Short Answer
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.SHORT_ANSWER,
            topic="Regularization & Dropout",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Explain how Batch Normalization transforms activations during training, and how running statistics (mean and variance) are used during test time.",
            expected_answer="During training, activations are zero-centered and scaled by mini-batch mean and variance, then shifted/scaled by learnable gamma and beta. Running exponential moving averages of mean and variance are tracked. During inference, these fixed population running statistics are applied to normalize each sample deterministically.",
            explanation="Batch Normalization stabilizes internal covariate shift during training and acts as a deterministic linear transform during inference.",
            rubric=[
                RubricItem(criterion="Training Normalization", points=0.50, description="Explains mini-batch mean, variance, and learnable gamma/beta parameters"),
                RubricItem(criterion="Inference Normalization", points=0.50, description="Explains usage of running moving averages for deterministic evaluation")
            ],
            source_chunks=[]
        ),
        # 13. Deadlock Conditions MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Computer Systems & Concurrency",
            difficulty=DifficultyLevel.MEDIUM,
            question_text="Which of the following is NOT one of Coffman's four necessary conditions for deadlock in concurrent systems?",
            options=[
                QuestionOption(key="A", text="Preemptive resource reclamation by the OS scheduler"),
                QuestionOption(key="B", text="Mutual Exclusion"),
                QuestionOption(key="C", text="Hold and Wait"),
                QuestionOption(key="D", text="Circular Wait")
            ],
            correct_option="A",
            expected_answer="A: Preemptive resource reclamation by the OS scheduler",
            explanation="The four Coffman conditions are: Mutual Exclusion, Hold and Wait, No Preemption, and Circular Wait. Preemption breaks deadlock!",
            source_chunks=[]
        ),
        # 14. Two Pointers Algorithm Short Answer
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.SHORT_ANSWER,
            topic="Algorithm Design & Edge Cases",
            difficulty=DifficultyLevel.EASY,
            question_text="Describe how the Two-Pointer technique finds a pair of numbers with target sum T in a sorted array in O(n) time and O(1) space.",
            expected_answer="Initialize left pointer at index 0 and right pointer at index n-1. While left < right, calculate sum = arr[left] + arr[right]. If sum == T, return indices. If sum < T, increment left to increase total. If sum > T, decrement right to decrease total.",
            explanation="Monotonicity of sorted arrays allows two pointers to eliminate unviable pairs in linear time without additional memory.",
            rubric=[
                RubricItem(criterion="Pointer Setup & Loop Condition", points=0.40, description="Starts at opposing ends with left < right"),
                RubricItem(criterion="Directional Adjustments", points=0.60, description="Accurately increases left or decreases right based on comparison with T")
            ],
            source_chunks=[]
        ),
        # 15. B-Tree vs Binary Search Tree MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Database Systems & Transactions",
            difficulty=DifficultyLevel.HARD,
            question_text="Why do modern database storage engines (e.g. InnoDB, Postgres) utilize B+ Trees instead of balanced Binary Search Trees (like AVL or Red-Black trees) for on-disk indexing?",
            options=[
                QuestionOption(key="A", text="B+ Trees have massive fan-out (thousands of keys per node), keeping tree depth small (3-4 levels) to minimize disk I/O seeks"),
                QuestionOption(key="B", text="Binary search trees cannot store string-based primary keys"),
                QuestionOption(key="C", text="B+ Trees completely eliminate the need for ACID transaction write-ahead logs"),
                QuestionOption(key="D", text="Binary search trees require O(n^2) space on solid-state drives")
            ],
            correct_option="A",
            expected_answer="A: B+ Trees have massive fan-out, minimizing disk I/O seeks",
            explanation="Disk and block storage reads pages (4KB-16KB). High fan-out B+ trees fit hundreds of keys in a single disk page, keeping tree height extremely shallow (3-4 seeks for millions of records).",
            source_chunks=[]
        ),
        # 16. Skip Connections / ResNet Derivation
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.HANDWRITTEN_DERIVATION,
            topic="Convolutional Neural Networks",
            difficulty=DifficultyLevel.HARD,
            question_text="In a Residual Network (ResNet), the layer mapping is formulated as $y = \\mathcal{F}(x, \\{W_i\\}) + x$. Differentiate the loss $\\mathcal{L}$ with respect to layer input $x$ using the chain rule, and explain why gradients flow unimpeded to early layers.",
            expected_answer="dL/dx = (dL/dy) * (d(F + x)/dx) = (dL/dy) * ((dF/dx) + 1) = (dL/dy)*(dF/dx) + (dL/dy). The '+ 1' term ensures that even if the weight pathway gradient (dF/dx) approaches zero, the gradient dL/dy propagates directly backward without decaying.",
            explanation="The residual identity shortcut provides a clean gradient highway that completely prevents vanishing gradients throughout very deep networks.",
            rubric=[
                RubricItem(criterion="Chain Rule Application", points=0.40, description="Differentiates F(x) + x with respect to x"),
                RubricItem(criterion="Additive Identity Term (+1)", points=0.35, description="Identifies that derivative includes +1 term"),
                RubricItem(criterion="Vanishing Gradient Resolution", points=0.25, description="Explains why error signal passes cleanly without multiplying by small weights")
            ],
            source_chunks=[]
        ),
        # 17. Learning Rate Decay MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Loss Functions & Optimization",
            difficulty=DifficultyLevel.EASY,
            question_text="What is the primary benefit of applying Cosine Annealing learning rate schedules compared to a static fixed learning rate?",
            options=[
                QuestionOption(key="A", text="Starts with high learning rate for rapid initial exploration, then smoothly decays to near zero to settle precisely into sharp or flat local minima"),
                QuestionOption(key="B", text="It converts non-convex loss surfaces into convex quadratic parabolas"),
                QuestionOption(key="C", text="It eliminates the need to compute gradients using backpropagation"),
                QuestionOption(key="D", text="It guarantees zero validation error on any dataset")
            ],
            correct_option="A",
            expected_answer="A: Starts with high learning rate for rapid initial exploration, then smoothly decays to near zero",
            explanation="Cosine annealing allows large exploratory updates early on and fine-grained convergence near training completion.",
            source_chunks=[]
        ),
        # 18. ACID Properties Short Answer
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.SHORT_ANSWER,
            topic="Database Systems & Transactions",
            difficulty=DifficultyLevel.EASY,
            question_text="Define the four ACID properties in database transaction management and give a brief 1-sentence explanation for each.",
            expected_answer="Atomicity: All operations in a transaction succeed or all roll back (all-or-nothing). Consistency: Database transitions between valid states preserving schema constraints. Isolation: Concurrent transactions execute without interfering with one another. Durability: Committed updates are permanently preserved on non-volatile storage even across crashes.",
            explanation="ACID guarantees reliable processing of database transactions under concurrency and hardware failure.",
            rubric=[
                RubricItem(criterion="Atomicity & Consistency", points=0.50, description="Defines all-or-nothing execution and invariant integrity"),
                RubricItem(criterion="Isolation & Durability", points=0.50, description="Defines concurrency isolation levels and crash persistence")
            ],
            source_chunks=[]
        ),
        # 19. He vs Xavier Initialization MCQ
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.MCQ,
            topic="Backpropagation & Gradients",
            difficulty=DifficultyLevel.HARD,
            question_text="Why is He (Kaiming) weight initialization (variance = 2 / n_in) preferred over Xavier/Glorot initialization (variance = 2 / (n_in + n_out)) when training networks with ReLU activations?",
            options=[
                QuestionOption(key="A", text="ReLU sets negative inputs to zero, nullifying half the neuron activations. He initialization doubles the variance (factor of 2) to maintain constant activation variance across layers"),
                QuestionOption(key="B", text="He initialization forces all initial weights to strictly positive integer values"),
                QuestionOption(key="C", text="Xavier initialization causes floating-point subnormal numbers under IEEE 754"),
                QuestionOption(key="D", text="He initialization computes inverse square roots at runtime using fast bit-shift approximations")
            ],
            correct_option="A",
            expected_answer="A: ReLU sets negative inputs to zero, so doubling variance maintains constant variance",
            explanation="Because ReLU zeroes out approximately 50% of activations, the variance of the output drops by half. Multiplying variance by 2 compensates for this reduction.",
            source_chunks=[]
        ),
        # 20. Dynamic Programming Knapsack Derivation
        QuizQuestion(
            id=f"q_{uuid.uuid4().hex[:6]}",
            question_type=QuestionType.HANDWRITTEN_DERIVATION,
            topic="Algorithm Design & Edge Cases",
            difficulty=DifficultyLevel.HARD,
            question_text="State the optimal substructure and write down the complete Dynamic Programming recurrence relation for the 0/1 Knapsack problem with weights $w_i$, values $v_i$, and capacity $W$. State time and space complexity.",
            expected_answer="DP[i][w] = max value using subset of first i items with capacity w. Recurrence: if w_i > w: DP[i][w] = DP[i-1][w]. Else: DP[i][w] = max(DP[i-1][w], DP[i-1][w - w_i] + v_i). Base case: DP[0][w] = 0, DP[i][0] = 0. Time complexity: O(N*W), Space complexity: O(W) with 1D rolling array optimization.",
            explanation="The decision to include or exclude item i gives the optimal substructure of 0/1 knapsack.",
            rubric=[
                RubricItem(criterion="Subproblem Definition", points=0.35, description="Defines DP state parameters clearly"),
                RubricItem(criterion="Recurrence Relation", points=0.40, description="Formulates max(exclude, include) transition correctly"),
                RubricItem(criterion="Complexity Analysis", points=0.25, description="States O(N*W) time and O(W) space")
            ],
            source_chunks=[]
        )
    ]

    # Filter by handwriting if requested
    if not request.include_handwritten:
        filtered = []
        for q in raw_pool:
            if q.question_type == QuestionType.HANDWRITTEN_DERIVATION:
                filtered.append(QuizQuestion(
                    id=q.id,
                    question_type=QuestionType.SHORT_ANSWER,
                    topic=q.topic,
                    difficulty=q.difficulty,
                    question_text=q.question_text,
                    expected_answer=q.expected_answer,
                    explanation=q.explanation,
                    rubric=q.rubric,
                    source_chunks=[]
                ))
            else:
                filtered.append(q)
        raw_pool = filtered

    # Randomly shuffle the pool so every call produces different question ordering and selections
    pool_copy = list(raw_pool)
    random.shuffle(pool_copy)

    # For MCQs, also randomly shuffle options so correct option is varied among A, B, C, D
    for q in pool_copy:
        if q.question_type == QuestionType.MCQ and q.options:
            correct_opt = next((o for o in q.options if o.key == q.correct_option), None)
            correct_text = correct_opt.text if correct_opt else q.options[0].text
            opts_texts = [o.text for o in q.options]
            random.shuffle(opts_texts)
            keys = ["A", "B", "C", "D"]
            new_options = [QuestionOption(key=keys[i], text=opts_texts[i]) for i in range(len(opts_texts))]
            new_correct_key = keys[opts_texts.index(correct_text)]
            q.options = new_options
            q.correct_option = new_correct_key
            q.expected_answer = f"{new_correct_key}: {correct_text}"

    # If requested more than available, cycle with unique IDs
    result = []
    needed = max(1, request.num_questions)
    while len(result) < needed:
        for q in pool_copy:
            if len(result) >= needed:
                break
            # Assign unique ID
            new_q = QuizQuestion(
                id=f"q_{uuid.uuid4().hex[:6]}",
                question_type=q.question_type,
                topic=q.topic,
                difficulty=q.difficulty,
                question_text=q.question_text,
                options=q.options,
                correct_option=q.correct_option,
                expected_answer=q.expected_answer,
                explanation=q.explanation,
                rubric=q.rubric,
                source_chunks=q.source_chunks
            )
            result.append(new_q)

    return result[:needed]


def _is_toc(chunk: DocumentChunk) -> bool:
    """Table-of-contents chunks are mostly dot leaders and page numbers: useless for questions."""
    return chunk.content.count("....") >= 5


def _section_chunks(topic: str, doc_chunks: List[DocumentChunk], limit: int = 6) -> List[DocumentChunk]:
    """When the topic is a heading in the notes, return the chunks of that section, in reading order.

    BM25 alone ranks chunks by shared words, so a topic like "Privacy, Security, and Threat Analysis"
    can pull in later sections that merely mention security. Starting from the heading keeps the
    quiz on the section the student picked.
    """
    want = re.sub(r"\s+", " ", topic.strip().lower())
    if len(want) < 4:
        return []
    ordered = sorted(doc_chunks, key=lambda c: (c.doc_id, c.chunk_index))
    for i, c in enumerate(ordered):
        if _is_toc(c):
            continue
        text = re.sub(r"\s+", " ", c.content.lower())
        section = str(c.metadata.get("section") or "").lower()
        pos = text.find(want)
        if pos < 0 and want not in section:
            continue
        num = None
        if pos >= 0:
            m = re.search(r"(\d+)\.\s*$", text[max(0, pos - 8):pos])
            num = int(m.group(1)) if m else None
        start = c
        if pos > 0:
            # Drop the end of the previous section that shares this chunk.
            m2 = re.search(re.escape(topic.strip()).replace(r"\ ", r"\s+"), c.content, flags=re.IGNORECASE)
            if m2:
                cut = m2.start()
                head = re.search(r"\d+\.\s*$", c.content[max(0, cut - 8):cut])
                if head:
                    cut -= len(head.group(0))
                start = c.model_copy(update={"content": c.content[cut:].strip()})
        picked = [start]
        for nxt in ordered[i + 1:]:
            if nxt.doc_id != c.doc_id or len(picked) >= limit:
                break
            picked.append(nxt)
            if num is not None and re.search(rf"(^|\s){num + 1}\.\s+[A-Z\u0980-\u09FF]", nxt.content):
                break                         # the next numbered section starts in this chunk
        return picked
    return []


def _retrieve_chunks(request: QuizGenerationRequest, allowed_doc_ids: Optional[List[str]] = None,
                     weak_focus: Optional[List[str]] = None) -> List[DocumentChunk]:
    """Chunks from the selected document(s), ranked by the chosen topic when there is one."""
    topic = (request.topics or [None])[0]
    specific_topic = topic and topic.strip().lower() not in ALL_TOPICS_LABELS

    if request.doc_ids:
        from app.db.storage import storage as _storage
        doc_chunks: List[DocumentChunk] = []
        for doc_id in request.doc_ids:
            if allowed_doc_ids is not None and _storage.get_document(doc_id) and doc_id not in allowed_doc_ids:
                continue                      # someone else's document
            doc_chunks.extend(_storage.get_document_chunks(doc_id))
        if not doc_chunks and request.context_text:
            from app.services.rag.ingestion import chunk_text
            doc_chunks = chunk_text(request.context_text, doc_id=request.doc_ids[0],
                                    doc_name=request.doc_name or "Your notes", chunk_size=300, chunk_overlap=30)
            if specific_topic:
                section = _section_chunks(topic, doc_chunks)
                if section:
                    return section
                terms = set(content_words(topic))
                ranked = sorted(doc_chunks, key=lambda c: -len(terms & set(content_words(c.content))))
                if ranked and terms & set(content_words(ranked[0].content)):
                    return ranked[:6]
        elif doc_chunks:
            vector_store.add_chunks(doc_chunks)
        if specific_topic:
            section = _section_chunks(topic, doc_chunks)
            ranked = [c for c in vector_store.query(topic, top_k=6, doc_ids=request.doc_ids) if not _is_toc(c)]
            if len(section) >= 2:
                return section
            if section or ranked:
                seen = {c.id for c in section}
                return (section + [c for c in ranked if c.id not in seen])[:6]
        body = [c for c in doc_chunks if not _is_toc(c)] or doc_chunks
        focus: List[DocumentChunk] = []
        for w in weak_focus or []:            # Plan step: extra passages for the student's weak topics
            for c in vector_store.query(w, top_k=2, doc_ids=request.doc_ids):
                if not _is_toc(c) and c.id not in {f.id for f in focus}:
                    focus.append(c)
        if len(body) <= 8:
            rest = body
        else:
            step = len(body) / 8.0            # spread across the whole document
            rest = [body[int(i * step)] for i in range(8)]
        seen = {c.id for c in focus}
        return (focus + [c for c in rest if c.id not in seen])[:10]

    if specific_topic:
        return vector_store.query(topic, top_k=6, doc_ids=allowed_doc_ids) if allowed_doc_ids != [] else []
    return []


def _shuffle_mcq_options(questions: List[QuizQuestion]) -> None:
    """Spread the right answer over A-D. Gemini (and the templates) put it first far too often."""
    keys = ["A", "B", "C", "D"]
    for q in questions:
        if q.question_type != QuestionType.MCQ or not q.options or len(q.options) > 4:
            continue
        correct = next((o.text for o in q.options if o.key == q.correct_option), None)
        if correct is None:
            continue
        old_key = q.correct_option
        texts = [o.text for o in q.options]
        random.shuffle(texts)
        new_key = keys[texts.index(correct)]
        q.options = [QuestionOption(key=keys[i], text=t) for i, t in enumerate(texts)]
        q.correct_option = new_key
        exp = (q.expected_answer or "").strip()
        if not exp or re.match(rf"^{old_key}\s*[:.)]", exp):
            q.expected_answer = f"{new_key}: {correct}"
        if q.explanation:
            q.explanation = re.sub(rf"\b(option|answer)\s+{old_key}\b", rf"\g<1> {new_key}", q.explanation,
                                   flags=re.IGNORECASE)


def create_quiz(request: QuizGenerationRequest, allowed_doc_ids: Optional[List[str]] = None,
                student_id: Optional[str] = None) -> Quiz:
    topic = (request.topics or [None])[0]
    all_topics = not topic or topic.strip().lower() in ALL_TOPICS_LABELS
    weak_focus = weak_topics_for(student_id, request.doc_ids) if all_topics else []
    chunks = _retrieve_chunks(request, allowed_doc_ids, weak_focus)
    object.__setattr__(request, "_weak_focus", weak_focus)
    print(f"[QuizAgent] Retrieved {len(chunks)} chunks for doc_ids={request.doc_ids}, topics={request.topics}, "
          f"llm={'on' if llm_available() else 'off'}")

    generated_questions = generate_quiz_with_llm(chunks, request)
    if not generated_questions:
        generated_questions = _generate_from_chunks(chunks, request)
    if request.doc_ids and not chunks:
        raise ValueError("This document is not on the server any more and no text was sent with the request. "
                         "Open it in the Knowledge Vault again so it can be re-sent.")
    if len(generated_questions) < request.num_questions and not request.doc_ids:
        # No document chosen: top up from the built-in sample pool. With a document chosen we never
        # mix in unrelated questions; a short document simply gives a shorter quiz.
        pool = _generate_default_dl_quiz(request.model_copy(update={"num_questions": max(12, request.num_questions)}))
        by_type = {}
        for q in pool:
            by_type.setdefault(q.question_type, []).append(q)
        mixed = []  # interleave MCQ / short / handwritten so a small quiz still mixes formats
        while any(by_type.values()):
            for t in list(by_type):
                if by_type[t]:
                    mixed.append(by_type[t].pop(0))
        generated_questions += mixed[: request.num_questions - len(generated_questions)]

    _shuffle_mcq_options(generated_questions)
    topics_list = list(dict.fromkeys(_clean_text(q.topic) for q in generated_questions if q.topic))
    if chunks and request.doc_ids:
        raw_name = chunks[0].doc_name or "Uploaded Document"
        title_suffix = re.sub(r"\.(pdf|md|txt|docx?)$", "", raw_name, flags=re.IGNORECASE).replace("_", " ").strip()
    else:
        title_suffix = topics_list[0] if topics_list else "Core Concepts"
    title_suffix = _clean_text(title_suffix)[:60] or "Study Session"

    return Quiz(
        id=f"quiz_{uuid.uuid4().hex[:8]}",
        title=f"Quiz — {title_suffix}",
        created_at=datetime.now(timezone.utc),
        doc_ids=request.doc_ids or [],
        topics=topics_list,
        questions=generated_questions,
        time_limit_minutes=max(5, len(generated_questions) * 3),
        weak_focus=weak_focus,
    )
