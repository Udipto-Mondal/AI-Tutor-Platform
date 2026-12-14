"""
Answer-vs-reference text scoring used by typed and handwritten grading.

With a Gemini key, an LLM marks the answer against the reference passage.
Without one, a content-word overlap score is used. Either way the reference
is the real model answer / source passage, never placeholder text.
"""

import re
from typing import Dict, List, Optional

from app.services.llm import generate_json, llm_available

_STOPWORDS = set("""
a an the and or but if then than so of to in on at by for with from into onto over under as is are was were be been being
it its this that these those there their they them he she his her we our you your i me my not no do does did done have has had
can could will would should may might must also such which who whom whose what when where why how all any each both more most
other some only own same very just about above below after before between during through again further once here out up down off
""".split())

_TOKEN_RE = re.compile(r"[A-Za-z0-9ঀ-৿]+")


def content_words(text: str) -> List[str]:
    words = []
    for w in _TOKEN_RE.findall((text or "").lower()):
        is_bangla = any("ঀ" <= ch <= "৿" for ch in w)
        if (len(w) >= 2 if is_bangla else len(w) >= 3) and w not in _STOPWORDS:
            words.append(_stem(w) if not is_bangla else w)
    return words


def _stem(w: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "es", "ed", "ly", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def overlap_score(answer: str, reference: str) -> Dict[str, float]:
    """Recall of the reference's key terms plus precision of the answer's terms."""
    ans = content_words(answer)
    ref = set(content_words(reference))
    if not ans or not ref:
        return {"score": 0.0, "recall": 0.0, "precision": 0.0, "answer_terms": float(len(ans))}
    ans_set = set(ans)
    hit = ans_set & ref
    recall = len(hit) / len(ref)
    precision = len(hit) / len(ans_set)
    # A good short answer covers ~40% of a passage's key terms; scale so that counts as full recall.
    recall_scaled = min(1.0, recall / 0.4)
    score = 0.6 * recall_scaled + 0.4 * precision
    if len(ans_set) < 4:  # one or two words is not an explanation
        score *= 0.5
    return {"score": round(min(1.0, score), 2), "recall": round(recall, 2), "precision": round(precision, 2),
            "answer_terms": float(len(ans_set))}


def grade_text_answer(question_text: str, answer: str, reference: str, source_text: Optional[str] = None) -> Dict:
    """
    Returns {"score": 0..1, "feedback": str, "missing": [str], "method": "llm"|"overlap"}.

    `reference` is the model answer; `source_text` is the passage of the student's
    notes the question came from. The marker sees both, so a correct fact that is in
    the notes but not in the short model answer is never called "not in the notes".
    """
    answer = (answer or "").strip()
    if not answer:
        return {"score": 0.0, "feedback": "No answer was given.", "missing": [], "method": "none"}
    source_text = (source_text or "").strip()

    if llm_available():
        data = generate_json(f"""You are a fair, generous examiner marking one short answer.

QUESTION: {question_text}

MODEL ANSWER (a guide, not a checklist of exact words): {reference[:2000]}

THE STUDENT'S NOTES FOR THIS QUESTION: {(source_text or "(same as the model answer)")[:3500]}

STUDENT ANSWER: {answer[:2500]}

How to mark:
1. Work out the key ideas the QUESTION actually asks for (usually 1 to 4).
2. For each one, decide whether the student stated it, in any wording, symbols or formula
   (for example "V = IR" states Ohm's law). Read the whole answer before deciding.
3. Extra correct facts never lose marks, even if they are not in the model answer.
   Only a statement that is wrong or contradicts the notes loses marks.
4. score = share of the key ideas stated correctly: 1.0 when all are there, even if brief.
5. "missing" lists ONLY key ideas the question asks for that the student truly did not state.
   Never list something the student wrote. Empty list when the answer is complete.
6. Feedback: one or two sentences to the student. Never claim something is absent from the notes
   unless it is absent from BOTH the model answer and the notes above.

Reply ONLY with JSON: {{"key_ideas": ["..."], "stated": [true/false for each], "score": <0 to 1>, "feedback": "...", "missing": ["..."]}}""", timeout=30)
        if isinstance(data, dict) and ("score" in data or "stated" in data):
            try:
                stated = data.get("stated")
                if isinstance(stated, list) and stated and all(isinstance(x, bool) for x in stated):
                    s = sum(stated) / len(stated)       # the score follows the idea-by-idea decision
                else:
                    s = float(data["score"])
                s = max(0.0, min(1.0, s))
                missing = [str(m) for m in (data.get("missing") or []) if str(m).strip()][:4]
                if s >= 0.999:
                    missing = []
                return {"score": round(s, 2), "feedback": str(data.get("feedback", "")),
                        "missing": missing, "method": "llm"}
            except (TypeError, ValueError, KeyError):
                pass

    if source_text and len(content_words(source_text)) > len(content_words(reference)):
        # Without an LLM, also accept terms from the source passage (credit the better match).
        a, b = overlap_score(answer, reference), overlap_score(answer, source_text)
        reference = reference if a["score"] >= b["score"] else source_text
    o = overlap_score(answer, reference)
    ref_terms = list(dict.fromkeys(content_words(reference)))
    ans_terms = set(content_words(answer))
    missing = [t for t in ref_terms if t not in ans_terms][:5]
    if o["score"] >= 0.65:
        fb = "Good answer: it covers the key ideas from your notes."
    elif o["score"] >= 0.35:
        fb = "Partly right. Your answer touches on the notes but leaves out some key ideas."
    else:
        fb = "This answer does not match the key ideas in your notes yet."
    return {"score": o["score"], "feedback": fb, "missing": missing, "method": "overlap"}
