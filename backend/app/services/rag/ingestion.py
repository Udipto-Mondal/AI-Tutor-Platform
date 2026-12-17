"""
Document Ingestion & Semantic Chunking Engine.
Supports PDF, Markdown, Plain Text, and DOCX files.
Extracts semantic metadata and produces overlap-controlled chunks.
"""

import os
import re
import uuid
from pathlib import Path
from typing import List, Tuple, Dict, Any, Optional
from datetime import datetime, timezone

from app.models.schemas import DocumentInfo, DocumentChunk
from app.core.config import settings

def extract_text_from_file(filepath: Path) -> str:
    ext = filepath.suffix.lower()
    text = ""
    
    if ext in [".txt", ".md", ".markdown"]:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
            
    elif ext == ".pdf":
        try:
            import pypdf
            reader = pypdf.PdfReader(str(filepath))
            pages = []
            for i, page in enumerate(reader.pages):
                page_text = page.extract_text()
                if page_text:
                    pages.append(f"--- Page {i+1} ---\n{page_text}")
            text = "\n\n".join(pages)
        except Exception as e:
            print(f"Error reading PDF {filepath}: {e}")
            
    elif ext == ".docx":
        try:
            import docx
            doc = docx.Document(str(filepath))
            paragraphs = []
            for p in doc.paragraphs:
                t = p.text.strip()
                if not t:
                    continue
                style = (p.style.name if p.style is not None else "") or ""
                if style.lower().startswith(("heading", "title")):
                    t = f"# {t}"            # keep Word headings so chunks get their section
                paragraphs.append(t)
            for table in doc.tables:        # tables hold real content in many notes
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        paragraphs.append(" | ".join(dict.fromkeys(cells)))
            text = "\n\n".join(paragraphs)
        except Exception as e:
            print(f"Error reading Word document {filepath}: {e}")

    elif ext == ".pptx":
        try:
            from pptx import Presentation
            prs = Presentation(str(filepath))
            slides = []
            for i, slide in enumerate(prs.slides, start=1):
                title = ""
                if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
                    title = slide.shapes.title.text_frame.text.strip()
                lines = []
                for shape in slide.shapes:
                    if shape == slide.shapes.title:
                        continue
                    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                        for para in shape.text_frame.paragraphs:
                            t = "".join(r.text for r in para.runs).strip()
                            if t:
                                lines.append(t if t.endswith((".", "?", "!", ":")) else t + ".")
                    elif getattr(shape, "has_table", False) and shape.has_table:
                        for row in shape.table.rows:
                            cells = [c.text.strip() for c in row.cells if c.text.strip()]
                            if cells:
                                lines.append(" | ".join(cells))
                if slide.has_notes_slide:       # speaker notes often explain the slide
                    notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ""
                    if notes:
                        lines.append(notes)
                if title or lines:
                    head = f"# {title}" if title else f"# Slide {i}"
                    slides.append(f"--- Page {i} ---\n{head}\n\n" + "\n".join(lines))
            text = "\n\n".join(slides)
        except Exception as e:
            print(f"Error reading PowerPoint file {filepath}: {e}")
            
    else:
        # Fallback raw text attempt
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
        except Exception as e:
            print(f"Unsupported file format: {ext} ({e})")
            
    return text

def extract_topics_from_text(text: str) -> List[str]:
    # 1. Extract markdown headers
    headers = re.findall(r"^#{1,3}\s+(.+)$", text, flags=re.MULTILINE)
    cleaned_topics = []
    
    for h in headers:
        clean_h = re.sub(r"^\d+[\.\)]\s*", "", h).strip()
        clean_h = re.sub(r"[:#]", "", clean_h).strip()
        if len(clean_h) > 3 and clean_h not in cleaned_topics:
            cleaned_topics.append(clean_h)
            
    # 1b. Numbered section headings on their own line (typical of PDFs): "4.2 AI Pipeline"
    if not cleaned_topics:
        for line in text.splitlines():
            m = re.match(r"^\s*\d{1,2}(?:\.\d{1,2})?\.?\s+([A-Z][A-Za-z ,&/()\-]{3,50})\s*$", line)
            if m:
                t = m.group(1).strip()
                if t not in cleaned_topics and len(t.split()) <= 7:
                    cleaned_topics.append(t)
        # prefer top-level sections when there are many
        if len(cleaned_topics) > 8:
            top = [l for l in text.splitlines() if re.match(r"^\s*\d{1,2}\.\s+[A-Z]", l)]
            tops = [re.sub(r"^\s*\d{1,2}\.\s+", "", l).strip() for l in top]
            cleaned_topics = [t for t in cleaned_topics if t in tops] or cleaned_topics

    # 2. Look for chapter or section headings (English and Bengali: অধ্যায়, পরিচ্ছেদ, পর্ব, সূচি)
    if not cleaned_topics:
        sec_matches = re.findall(r"(?:অধ্যায়|পরিচ্ছেদ|পর্ব|সূচিপত্র|Chapter|Section|Part)\s*[:\-\—]?\s*([^\n\r]+)", text, flags=re.IGNORECASE)
        for m in sec_matches:
            clean_m = m.strip()[:40]
            if len(clean_m) > 2 and clean_m not in cleaned_topics:
                cleaned_topics.append(clean_m)

    # 3. Look for numbered list headings (e.g. ১. বিষয়, 1. Topic)
    if not cleaned_topics:
        num_matches = re.findall(r"(?:^|\n)(?:[0-9০-৯]+[\.\)]\s*)([^\n\r]+)", text)
        for m in num_matches:
            clean_m = m.strip()[:45]
            if len(clean_m) > 3 and clean_m not in cleaned_topics:
                cleaned_topics.append(clean_m)

    # 4. No headings: name the main concepts (Gemini if available, else frequent key phrases)
    if not cleaned_topics:
        cleaned_topics = _concept_topics(text)

    # 5. Still nothing usable: one honest topic for the whole document
    if not cleaned_topics:
        is_bangla = bool(re.search(r"[\u0980-\u09FF]", text[:2000]))
        cleaned_topics = ["সম্পূর্ণ নোট" if is_bangla else "Whole document"]

    # Drop junk captured from PDFs (dot leaders, cut-off fragments, citation markers)
    def _is_good(t: str) -> bool:
        t = t.strip()
        letters = sum(ch.isalpha() or "\u0980" <= ch <= "\u09FF" for ch in t)
        first = t[:1]
        starts_ok = first.isupper() or "\u0980" <= first <= "\u09FF"
        return (len(t) >= 4 and starts_ok and len(t.split()) <= 7 and len(t) < 45
                and letters >= 0.7 * len(t.replace(" ", "")) and "...." not in t
                and not re.search(r"[(\[,]\s*$", t))
    good = [t.strip(" .,:;-") for t in cleaned_topics if _is_good(t)]
    if not good:
        good = _concept_topics(text) or ["Whole document"]
    return good[:8]


_TOPIC_STOP = set("""the and for with from that this these those into onto over under about between through each every
which when where while there their they them then than also such only very more most much many some what will would
could should have has had been being were was are is its it as at by be or an a of to in on not can may used using
use one two three first second third other another same total given gives give called measured""".split())


def _concept_topics(text: str) -> List[str]:
    """Topic names for a document without headings."""
    sample = re.sub(r"\s+", " ", text or "")[:8000]
    if len(sample.split()) < 30:
        return []
    try:
        from app.services.llm import generate_json, llm_available
        if llm_available():
            data = generate_json(f"""List the 3 to 6 main topics of this text as short topic names: the concepts it teaches,
or for a story or novel its main characters, themes and events (never a sentence copied from the text). Topic names
(2 to 5 words each, sentence case like "Ohm's law" or "Series circuits", in the notes' own language), in the order they appear.
Reply ONLY with a JSON array of strings.

Notes:
{sample}""", timeout=20)
            if isinstance(data, list):
                names = [re.sub(r"\s+", " ", str(x)).strip(" .,:;-") for x in data if isinstance(x, str)]
                names = [n for n in names if 2 < len(n) < 45
                         and n.lower() not in {"সূচিপত্র", "contents", "table of contents", "index", "preface", "ভূমিকা"}]
                if names:
                    return names[:6]
    except Exception as e:
        print(f"[Ingestion] Concept topics via LLM failed: {e}")

    # Heuristic: named laws/rules, then repeated two-word phrases, then repeated words
    from collections import Counter
    named = Counter(m.strip() for m in re.findall(
        r"\b([A-Z][a-z]+'s(?:\s+[a-z]+){0,2}\s+(?:law|rule|theorem|principle|equation|effect))", sample))
    words = re.findall(r"[A-Za-z][A-Za-z\-]+|[\u0980-\u09FF]+", sample)
    low = [w.lower() for w in words]
    bigrams = Counter(f"{a} {b}" for a, b in zip(low, low[1:])
                      if a not in _TOPIC_STOP and b not in _TOPIC_STOP and len(a) > 3 and len(b) > 3)
    singles = Counter(w for w in low if w not in _TOPIC_STOP and len(w) > 5)
    picks: List[str] = []

    def add(phrase: str):
        key = phrase.lower()
        if any(key in p.lower() or p.lower() in key for p in picks):
            return
        picks.append(phrase[:1].upper() + phrase[1:])

    for p, _ in named.most_common(3):
        add(p)
    for p, n in bigrams.most_common(10):
        if n >= 2 and len(picks) < 6:
            add(p)
    for p, n in singles.most_common(10):
        if n >= 3 and len(picks) < 4:
            add(p)
    return picks[:6]

CHUNKER_VERSION = 3
PARA_MARK = "\u2063"  # kept for older imports; chunks now store real newlines

_SENT_SPLIT = re.compile(r"(?<=[.!?\u0964\u0965])\s+")
_PAGE_RE = re.compile(r"^-{2,}\s*Page\s+\d+\s*-{2,}$", re.IGNORECASE)


def _heading_text(block: str) -> Optional[str]:
    """The heading a paragraph block starts with (markdown #, numbered section, chapter line), else None."""
    first = block.strip().splitlines()[0].strip() if block.strip() else ""
    if "|" in first or re.search(r"(?:\b\w\s){3,}", first + " "):
        return None                                   # page footers like "1 | P a g e"
    m = re.match(r"^#{1,6}\s+(.+)$", first)
    if m:
        return re.sub(r"[#*_`]", "", m.group(1)).strip()[:80] or None
    lines = [l.strip() for l in block.strip().splitlines() if l.strip()]
    numbered = r"^[0-9\u09E6-\u09EF]{1,2}(?:\.[0-9\u09E6-\u09EF]{1,2})*[.)]?\s+\S"
    if (len(lines) >= 3 and len(first.split()) <= 8 and re.match(numbered, first)
            and not re.match(numbered, lines[1]) and not re.search(r"[.!?:,;\u0964]$", first)):
        return first[:80]                             # PDF section heading on the first line of a page block
    if len(lines) == 1 and len(first.split()) <= 8 and not re.search(r"[.!?\u0964]$", first):
        if re.match(r"^[0-9\u09E6-\u09EF]{1,2}(?:\.[0-9\u09E6-\u09EF]{1,2})*\.?\s+\S", first) or re.match(
                r"^(?:Chapter|Section|Part|অধ্যায়|পরিচ্ছেদ|পর্ব)\b", first, flags=re.IGNORECASE):
            return first[:80]
    return None


def _split_long(block: str, limit: int) -> List[str]:
    """Split a paragraph longer than `limit` words at sentence ends (and, for run-on text, at word counts)."""
    if len(block.split()) <= limit:
        return [block]
    pieces: List[str] = []
    cur: List[str] = []
    for sent in _SENT_SPLIT.split(block):
        words = sent.split()
        while len(words) > limit:               # one sentence longer than a whole chunk
            if cur:
                pieces.append(" ".join(cur)); cur = []
            pieces.append(" ".join(words[:limit])); words = words[limit:]
        if cur and len(cur) + len(words) > limit:
            pieces.append(" ".join(cur)); cur = []
        cur.extend(words)
    if cur:
        pieces.append(" ".join(cur))
    return pieces


def _make_chunk(units, doc_id: str, doc_name: str, idx: int, section: Optional[str]) -> DocumentChunk:
    content = "\n\n".join(u[0] for u in units).strip()
    words = sum(u[1] for u in units)
    meta = {"doc_id": doc_id, "doc_name": doc_name, "chunk_index": idx,
            "word_count": words, "chunker_version": CHUNKER_VERSION}
    first_heading = next((u[3] for u in units if u[2]), None)
    if first_heading or section:
        meta["section"] = first_heading or section
    return DocumentChunk(id=f"{doc_id}_chunk_{idx:03d}", doc_id=doc_id, doc_name=doc_name,
                         chunk_index=idx, content=content, metadata=meta)


def chunk_text(text: str, doc_id: str, doc_name: str, chunk_size: int = 300, chunk_overlap: int = 50) -> List[DocumentChunk]:
    """Section-aware chunking.

    * Paragraphs are never glued across a heading once a chunk is reasonably full, so a chunk
      normally covers one section and records it in metadata["section"].
    * A paragraph longer than a chunk is split at sentence ends instead of becoming one huge chunk.
    * The overlap carried into the next chunk is whole sentences (about `chunk_overlap` words),
      never half a sentence.
    """
    chunk_size = max(10, chunk_size)
    chunk_overlap = max(0, min(chunk_overlap, chunk_size // 2))
    # page markers always stand alone, even when the text was rebuilt with them inline
    text = re.sub(r"[ \t]*(-{2,}\s*Page\s+\d+\s*-{2,})[ \t]*\n?", r"\n\n\1\n\n", text or "", flags=re.IGNORECASE)
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]

    # Units: (text, word_count, is_heading, section_in_force)
    units = []
    section: Optional[str] = None
    for b in blocks:
        if _PAGE_RE.match(b.splitlines()[0].strip()):
            lines = b.splitlines()
            units.append((lines[0].strip(), 0, False, section))   # page marker: kept, costs nothing
            b = "\n".join(lines[1:]).strip()
            if not b:
                continue
        h = _heading_text(b)
        if h:
            section = h
        for i, piece in enumerate(_split_long(b, chunk_size)):
            units.append((piece, len(piece.split()), bool(h) and i == 0, section))

    chunks: List[DocumentChunk] = []
    cur: list = []
    cur_words = 0
    cur_section: Optional[str] = None
    for u in units:
        text_u, n, is_heading, sec = u
        starts_section = is_heading and cur_words >= chunk_size * 0.15
        overflow = cur_words + n > chunk_size and cur_words >= chunk_size * 0.25
        if cur and (overflow or starts_section):
            chunks.append(_make_chunk(cur, doc_id, doc_name, len(chunks), cur_section))
            carry: list = []
            if chunk_overlap and not starts_section:
                # whole trailing sentences of the last paragraph, up to the overlap budget
                tail = _SENT_SPLIT.split(cur[-1][0])
                kept: List[str] = []
                for sent in reversed(tail):
                    if sum(len(x.split()) for x in kept) + len(sent.split()) > chunk_overlap:
                        break
                    kept.insert(0, sent)
                if kept and len(kept) < len(tail):
                    t = " ".join(kept)
                    carry = [(t, len(t.split()), False, cur[-1][3])]
            cur = carry
            cur_words = sum(x[1] for x in cur)
            cur_section = sec
        if not cur:
            cur_section = sec
        cur.append(u)
        cur_words += n
    if cur and any(x[1] for x in cur):
        chunks.append(_make_chunk(cur, doc_id, doc_name, len(chunks), cur_section))
    return chunks


def text_from_chunks(chunks: List[DocumentChunk]) -> str:
    """Rebuild a document's text from its stored chunks, removing the overlap between neighbours.

    Used to re-chunk documents whose source file is gone (the server disk is wiped on restart, and
    OCR'd documents only exist as chunks)."""
    ordered = sorted(chunks, key=lambda c: c.chunk_index)
    out_tokens: List[str] = []
    prev_words: List[str] = []
    for c in ordered:
        tokens = re.findall(r"\n+|[^\s]+", c.content.replace(PARA_MARK, ""))
        words = [t for t in tokens if not t.startswith("\n")]
        skip = 0
        for k in range(min(len(prev_words), len(words), 400), 0, -1):
            if prev_words[-k:] == words[:k]:
                skip = k
                break
        seen = 0
        kept: List[str] = []
        for t in tokens:
            if seen < skip:
                if not t.startswith("\n"):
                    seen += 1
                continue
            kept.append(t)
        if out_tokens and kept and not kept[0].startswith("\n"):
            out_tokens.append("\n\n" if skip == 0 else " ")
        out_tokens.extend(kept)
        prev_words = (prev_words + words[skip:])[-400:]
    text = ""
    for t in out_tokens:
        if t.startswith("\n"):
            text = text.rstrip(" ") + "\n\n"
        else:
            text += ("" if (not text or text.endswith("\n") or text.endswith(" ")) else " ") + t
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def rechunk_outdated_documents(storage) -> int:
    """Re-chunk stored documents made by an older chunker, keeping their doc ids. Returns how many changed."""
    by_doc: Dict[str, List[DocumentChunk]] = {}
    for c in storage.chunks.values():
        by_doc.setdefault(c.doc_id, []).append(c)
    changed = 0
    for doc_id, chunks in by_doc.items():
        if all((c.metadata or {}).get("chunker_version", 0) >= CHUNKER_VERSION for c in chunks):
            continue
        try:
            text = text_from_chunks(chunks)
            new_chunks = chunk_text(text, doc_id=doc_id, doc_name=chunks[0].doc_name) if text else []
        except Exception as e:
            print(f"[Ingestion] Re-chunking {doc_id} failed: {e}")
            continue
        if new_chunks:
            storage.replace_chunks(doc_id, new_chunks)
            changed += 1
    return changed


def _is_contents_chunk(text: str) -> bool:
    return text.count("....") >= 5


def label_sections(chunks: List[DocumentChunk], topics: List[str]) -> int:
    """Give chunks with no section label the document heading they fall under.

    PDF text often loses its line breaks, so the chunker cannot see headings; the document's
    topic list (its headings) can still be found in the text. Numbered headings ("6. Privacy ...")
    are preferred so a heading word used in a sentence does not start a new section, and the
    contents page is labelled "Contents" instead of taking the last heading it lists.
    Returns how many chunks were labelled.
    """
    topics = [t.strip() for t in (topics or []) if t and len(t.strip()) >= 4]
    if not topics or not chunks:
        return 0
    patterns = {t: re.compile(r"\s+".join(re.escape(w) for w in t.split()), re.IGNORECASE) for t in topics}
    ordered = sorted(chunks, key=lambda c: c.chunk_index)
    body = [c for c in ordered if not _is_contents_chunk(c.content)]
    numbered = lambda text, m: re.search(r"(^|\s)[0-9\u09E6-\u09EF]+\.\s*$", text[max(0, m.start() - 6):m.start()])
    need_number = any(numbered(c.content, m) for c in body for t in topics for m in patterns[t].finditer(c.content))
    current, labelled = None, 0
    for c in ordered:
        if (c.metadata or {}).get("section"):
            current = c.metadata["section"]
            continue
        if _is_contents_chunk(c.content):
            c.metadata = {**(c.metadata or {}), "section": "Contents"}
            labelled += 1
            continue
        hits = []
        for t, pat in patterns.items():
            for m in pat.finditer(c.content):
                if not need_number or numbered(c.content, m):
                    hits.append((m.start(), t))
        hits.sort()
        start_section = current
        if hits:
            if hits[0][0] < len(c.content) * 0.4:
                start_section = hits[0][1]
            current = hits[-1][1]
        if start_section:
            c.metadata = {**(c.metadata or {}), "section": start_section}
            labelled += 1
    return labelled


def backfill_sections(storage) -> int:
    """Label stored documents whose chunks have no sections at all. Returns how many documents changed."""
    by_doc: Dict[str, List[DocumentChunk]] = {}
    for c in storage.chunks.values():
        by_doc.setdefault(c.doc_id, []).append(c)
    changed = 0
    for doc_id, chunks in by_doc.items():
        doc = storage.get_document(doc_id)
        if not doc or any((c.metadata or {}).get("section") for c in chunks):
            continue
        copies = [c.model_copy(deep=True) for c in chunks]
        if label_sections(copies, doc.topics_covered):
            storage.replace_chunks(doc_id, copies)
            changed += 1
    return changed


def ingest_document(filepath: Path, filename: Optional[str] = None, doc_id: Optional[str] = None) -> Tuple[DocumentInfo, List[DocumentChunk]]:
    fname = filename or filepath.name
    doc_id = doc_id or f"doc_{uuid.uuid4().hex[:8]}"
    text = extract_text_from_file(filepath)
    topics = extract_topics_from_text(text)
    chunks = chunk_text(text, doc_id=doc_id, doc_name=fname)
    label_sections(chunks, topics)

    file_size = filepath.stat().st_size if filepath.exists() else len(text.encode("utf-8"))
    
    doc_info = DocumentInfo(
        id=doc_id,
        filename=fname,
        filepath=f"{filepath.parent.name}/{filepath.name}",  # no absolute server path in API responses
        file_type=filepath.suffix.lstrip(".").lower() or "txt",
        size_bytes=file_size,
        uploaded_at=datetime.now(timezone.utc),
        num_chunks=len(chunks),
        topics_covered=topics
    )
    
    return doc_info, chunks
