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
            
    elif ext in [".docx", ".doc"]:
        try:
            import docx
            doc = docx.Document(str(filepath))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            text = "\n\n".join(paragraphs)
        except Exception as e:
            print(f"Error reading Word document {filepath}: {e}")
            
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

CHUNKER_VERSION = 2
PARA_MARK = "\u2063"  # invisible separator, turned into a newline when the chunk is joined

def _join_words(words: List[str]) -> str:
    text = " ".join(words)
    text = text.replace(" " + PARA_MARK, "\n").replace(PARA_MARK, "")
    return text.strip()

def chunk_text(text: str, doc_id: str, doc_name: str, chunk_size: int = 450, chunk_overlap: int = 60) -> List[DocumentChunk]:
    # Split on double newlines / markdown sections first
    raw_paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    
    chunks = []
    current_chunk_words = []
    current_len = 0
    chunk_idx = 0
    
    for para in raw_paragraphs:
        words = para.split()
        if not words:
            continue
        # Mark paragraph starts so headings and page markers stay on their own line in the chunk
        words[0] = PARA_MARK + words[0]
            
        if current_len + len(words) > chunk_size and current_chunk_words:
            # Emit current chunk
            chunk_content = _join_words(current_chunk_words)
            chunk_id = f"{doc_id}_chunk_{chunk_idx:03d}"
            chunks.append(DocumentChunk(
                id=chunk_id,
                doc_id=doc_id,
                doc_name=doc_name,
                chunk_index=chunk_idx,
                content=chunk_content,
                metadata={
                    "doc_id": doc_id,
                    "doc_name": doc_name,
                    "chunk_index": chunk_idx,
                    "word_count": len(current_chunk_words),
                    "chunker_version": CHUNKER_VERSION
                }
            ))
            chunk_idx += 1
            # Retain overlap words
            overlap_words = current_chunk_words[-chunk_overlap:] if len(current_chunk_words) > chunk_overlap else []
            current_chunk_words = overlap_words + words
            current_len = len(current_chunk_words)
        else:
            current_chunk_words.extend(words)
            current_len += len(words)
            
    if current_chunk_words:
        chunk_content = _join_words(current_chunk_words)
        chunk_id = f"{doc_id}_chunk_{chunk_idx:03d}"
        chunks.append(DocumentChunk(
            id=chunk_id,
            doc_id=doc_id,
            doc_name=doc_name,
            chunk_index=chunk_idx,
            content=chunk_content,
            metadata={
                "doc_id": doc_id,
                "doc_name": doc_name,
                "chunk_index": chunk_idx,
                "word_count": len(current_chunk_words),
                "chunker_version": CHUNKER_VERSION
            }
        ))
        
    return chunks

def ingest_document(filepath: Path, filename: Optional[str] = None, doc_id: Optional[str] = None) -> Tuple[DocumentInfo, List[DocumentChunk]]:
    fname = filename or filepath.name
    doc_id = doc_id or f"doc_{uuid.uuid4().hex[:8]}"
    text = extract_text_from_file(filepath)
    topics = extract_topics_from_text(text)
    chunks = chunk_text(text, doc_id=doc_id, doc_name=fname)
    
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
