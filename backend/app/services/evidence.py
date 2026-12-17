"""
Where in the notes an answer comes from.

Every generated question keeps the passage it was written from (QuizQuestion.source_text and
source_chunks). After marking, the student is shown the few sentences of that passage that
best match the question and its model answer, with the document and section they come from,
so they can always check the source (proposal sections 4 and 5.1).
"""

import re
from typing import Dict, List, Optional

from app.models.schemas import QuizQuestion
from app.services.text_grading import content_words

_SENT_SPLIT = re.compile(r"(?<=[.!?।])\s+|\n+")


def _sentences(text: str) -> List[str]:
    text = re.sub(r"--- Page \d+ ---", " ", text or "")
    out = []
    for s in _SENT_SPLIT.split(text):
        s = re.sub(r"^#{1,6}\s+", "", s.strip())
        if len(s) > 3:
            out.append(s if s[-1] in ".!?।:" else s + ":" if len(s.split()) <= 6 else s)
    return out


def best_passage(source_text: str, question: str, answer: str, max_chars: int = 420) -> str:
    """The window of up to three consecutive sentences that shares the most words with the Q and A."""
    sents = _sentences(source_text)
    if not sents:
        return ""
    want = set(content_words(f"{question} {answer}"))
    best, best_score = 0, -1.0
    for i in range(len(sents)):
        window = " ".join(sents[i:i + 3])
        words = set(content_words(window))
        score = len(want & words) / (1 + 0.02 * len(window.split()))
        if score > best_score:
            best, best_score = i, score
    out = ""
    for s in sents[best:best + 3]:
        if out and len(out) + len(s) + 1 > max_chars:
            break
        out = f"{out} {s}".strip()
    return out[:max_chars].rstrip() + ("…" if len(out) > max_chars else "")


def section_at(content: str, passage: str, default: Optional[str]) -> Optional[str]:
    """The heading in force where `passage` appears in `content` (a chunk can span several sections)."""
    if not content or not passage:
        return default
    pos, probe = -1, ""
    for probe in (passage[:40].rstrip("…").strip(), re.split(r"[:.!?]", passage, maxsplit=1)[0][:40].strip()):
        pos = content.find(probe) if probe else -1
        if pos >= 0:
            break
    if pos < 0:
        return default
    heads = [m.group(1).strip() for m in re.finditer(r"(?m)^#{1,6}\s+(.+)$", content[:pos + len(probe)])]
    return heads[-1] if heads else default


def evidence_for(question: QuizQuestion, storage=None) -> Dict[str, Optional[str]]:
    """{'passage', 'doc_name', 'section'} for a question; empty passage when it has no source."""
    doc_name = section = None
    if storage is not None and question.source_chunks:
        chunk = storage.chunks.get(question.source_chunks[0])
        if chunk:
            doc_name = chunk.doc_name
            section = (chunk.metadata or {}).get("section")
            if section == "Contents":
                section = None
    passage = ""
    if question.source_text:
        passage = best_passage(question.source_text, question.question_text, question.expected_answer or "")
    if storage is not None and question.source_chunks and passage:
        chunk = storage.chunks.get(question.source_chunks[0])
        if chunk:
            section = section_at(chunk.content, passage, section)
    return {"passage": passage or None, "doc_name": doc_name, "section": section}
