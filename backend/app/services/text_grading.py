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


def grade_text_answer(question_text: str, answer: str, reference: str) -> Dict:
    """
    Returns {"score": 0..1, "feedback": str, "missing": [str], "method": "llm"|"overlap"}.
    """
    answer = (answer or "").strip()
    if not answer:
        return {"score": 0.0, "feedback": "No answer was given.", "missing": [], "method": "none"}

    if llm_available():
        data = generate_json(f"""You are a fair examiner. Mark the student's answer against the reference material.
Question: {question_text}
Reference (from the student's own notes): {reference[:2500]}
Student answer: {answer[:2500]}

Give credit for correct ideas in the student's own words. Do not require the exact wording.
Reply ONLY with JSON: {{"score": <number 0 to 1>, "feedback": "<one or two sentences to the student>", "missing": ["<key idea missed>", ...]}}""")
        if isinstance(data, dict) and "score" in data:
            try:
                s = max(0.0, min(1.0, float(data["score"])))
                return {"score": round(s, 2), "feedback": str(data.get("feedback", "")),
                        "missing": [str(m) for m in data.get("missing", [])][:4], "method": "llm"}
            except (TypeError, ValueError):
                pass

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
