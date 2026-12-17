"""
Reading PDFs whose text layer is broken.

Many Bengali PDFs are made with legacy fonts whose text layer maps to the wrong
Unicode letters, so text extraction returns gibberish such as "মগয়েমেিাি".
Scanned PDFs have no text layer at all. For both, the pages are rendered to
images and Gemini (the server's existing key) transcribes them. This runs in a
background thread after upload; the document is usable at once and its chunks
are replaced when the transcription finishes.
"""

import re
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

# Very common Bengali words. Real Bengali prose is full of them; text from a
# broken font layer almost never forms them.
_BN_COMMON = set("""
আমি আমার আমাকে আমরা তুমি তোমার তোমাকে আপনি আপনার সে তার তাকে তারা তাদের তিনি তাঁর এই এটা এটি ওই সেই
এবং ও আর কিন্তু তবে যদি তাহলে কারণ না নয় নেই হয় হয়ে হল হলো হবে ছিল ছিলেন আছে আছেন করে করা করতে করেন
করেছে করল করলেন বলে বলল বললেন বলেন কথা কী কি কে কেন কোথায় কখন কেমন যে যা যার যখন তখন এখন এক একটা একটি
দিয়ে থেকে জন্য মধ্যে সঙ্গে সাথে পর আগে উপর নিচে মতো মত খুব অনেক সব সবাই কোনো কিছু আবার শুধু তো ই
""".split())


def bengali_quality(text: str) -> Optional[float]:
    """Share of Bengali words that are common real words; None if there is little Bengali."""
    words = re.findall(r"[ঀ-৿]+", text or "")
    if len(words) < 80:
        return None
    hits = sum(1 for w in words if w in _BN_COMMON)
    return hits / len(words)


def needs_ocr(text: str, num_pages: int) -> Optional[str]:
    """Why this PDF's text should be re-read from page images, or None if it is fine."""
    body = re.sub(r"-{2,}\s*Page\s*\d+\s*-{2,}", " ", text or "")
    if num_pages and len(body.strip()) < 60 * num_pages:
        return "no_text_layer"
    q = bengali_quality(body)
    if q is not None and q < 0.15:     # real prose ~0.3-0.45, broken font layers ~0.05
        return "garbled_bengali"
    return None


# doc_id -> {"state": "running"|"done"|"failed", "done": int, "total": int, "reason": str}
_status: Dict[str, Dict] = {}
_lock = threading.Lock()


def ocr_status(doc_id: str) -> Optional[Dict]:
    with _lock:
        s = _status.get(doc_id)
        return dict(s) if s else None


def _page_count(path: Path) -> int:
    try:
        import pypdf
        return len(pypdf.PdfReader(str(path)).pages)
    except Exception:
        return 0


def transcribe_pdf(path: Path, max_pages: int = 80, on_page=None, pause: float = 4.0) -> List[str]:
    """Render each page and ask Gemini to transcribe it. Returns one string per page ('' if unreadable)."""
    import pypdfium2 as pdfium
    from app.services.llm import generate_text

    pdf = pdfium.PdfDocument(str(path))
    n = min(len(pdf), max_pages)
    pages: List[str] = []
    for i in range(n):
        text = ""
        try:
            image = pdf[i].render(scale=1.7).to_pil().convert("RGB")
            text = generate_text(
                "Transcribe all the text on this page exactly as written, in proper Unicode, keeping the "
                "original language (do not translate). Keep paragraph breaks. Skip page numbers and running "
                "headers. Output only the transcribed text, nothing else.",
                image=image, timeout=60, attempts=3) or ""
        except Exception as e:
            print(f"[OCR] Page {i + 1} failed: {e}")
        pages.append(text.strip())
        if on_page:
            on_page(i + 1, n)
        if i < n - 1:
            time.sleep(pause)          # stay under the free tier's requests-per-minute limit
    return pages


def ocr_document(doc_id: str, path: Path, reason: str = "") -> bool:
    """Transcribe a stored PDF and replace its chunks and topics. Returns True on success."""
    from app.db.storage import storage
    from app.services.rag.ingestion import chunk_text, extract_topics_from_text, _concept_topics
    from app.services.rag.vector_store import vector_store

    doc = storage.get_document(doc_id)
    if not doc:
        return False

    def progress(done: int, total: int):
        with _lock:
            _status[doc_id] = {"state": "running", "done": done, "total": total, "reason": reason}

    progress(0, _page_count(path))
    pages = transcribe_pdf(path, on_page=progress)
    readable = [p for p in pages if len(p) > 20]
    if not readable or len(readable) < max(1, len(pages) // 3):
        with _lock:
            _status[doc_id] = {"state": "failed", "done": len(pages), "total": len(pages), "reason": reason}
        print(f"[OCR] {doc.filename}: too few pages could be read ({len(readable)}/{len(pages)})")
        return False

    text = "\n\n".join(f"--- Page {i + 1} ---\n{p}" for i, p in enumerate(pages) if p)
    chunks = chunk_text(text, doc_id=doc_id, doc_name=doc.filename)
    doc = storage.get_document(doc_id)     # may have been deleted meanwhile
    if not doc:
        return False
    vector_store.remove_chunks(doc_id)
    storage.replace_chunks(doc_id, chunks)
    doc.topics_covered = _concept_topics(text) or extract_topics_from_text(text)
    from app.services.rag.ingestion import label_sections
    if label_sections(chunks, doc.topics_covered):
        storage.replace_chunks(doc_id, chunks)
    doc.text_source = "ocr"
    storage.save_document(doc, [])
    vector_store.add_chunks(chunks)
    with _lock:
        _status[doc_id] = {"state": "done", "done": len(pages), "total": len(pages), "reason": reason}
    print(f"[OCR] {doc.filename}: replaced text with {len(chunks)} chunks read from {len(readable)} pages")
    return True


def maybe_start_ocr(doc, path: Path) -> Optional[str]:
    """Start background transcription if this upload's text layer is broken. Returns the reason, if any."""
    from app.db.storage import storage
    from app.services.llm import llm_available

    if Path(path).suffix.lower() != ".pdf" or not llm_available():
        return None
    text = "\n".join(c.content for c in storage.get_document_chunks(doc.id))
    reason = needs_ocr(text, _page_count(Path(path)))
    if not reason:
        return None
    with _lock:
        if (_status.get(doc.id) or {}).get("state") == "running":
            return reason
        _status[doc.id] = {"state": "running", "done": 0, "total": 0, "reason": reason}
    threading.Thread(target=ocr_document, args=(doc.id, Path(path), reason), daemon=True).start()
    return reason
