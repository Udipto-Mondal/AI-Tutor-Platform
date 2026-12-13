"""
Re-chunk every stored document whose source file is still on disk, keeping its doc id.

Run once after the chunker change (paragraph breaks are now kept, so headings and
page markers no longer get glued onto sentences):

    venv\\Scripts\\python.exe backend\\scripts\\rechunk_documents.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings
from app.db.storage import storage
from app.services.rag.ingestion import ingest_document


def main():
    for doc in list(storage.get_all_documents()):
        candidates = [Path(doc.filepath), settings.UPLOAD_DIR / doc.filename, settings.SAMPLE_MATERIALS_DIR / doc.filename]
        src = next((p for p in candidates if p.exists()), None)
        if not src:
            print(f"skip  {doc.filename}: source file not found")
            continue
        new_info, new_chunks = ingest_document(src, filename=doc.filename, doc_id=doc.id)
        for cid in [cid for cid, c in storage.chunks.items() if c.doc_id == doc.id]:
            del storage.chunks[cid]
        new_info.uploaded_at = doc.uploaded_at
        new_info.filepath = f"uploads/{doc.filename}" if (settings.UPLOAD_DIR / doc.filename).exists() else f"sample_materials/{doc.filename}"
        storage.save_document(new_info, new_chunks)
        print(f"done  {doc.filename}: {doc.num_chunks} -> {len(new_chunks)} chunks")


if __name__ == "__main__":
    main()
