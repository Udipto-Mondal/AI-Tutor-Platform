"""
Document Management & RAG Ingestion API Routes.
"""

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.models.schemas import DocumentInfo, DocumentChunk, IngestionResponse
from app.services.rag.ingestion import ingest_document
from app.services.rag.ocr import maybe_start_ocr, ocr_status
from app.services.rag.vector_store import vector_store
from app.db.storage import storage
from app.core.config import settings
from app.core.logging_config import get_logger
from app.core.user import current_user, is_admin, can_read, can_delete

logger = get_logger(__name__)
router = APIRouter(prefix="/documents", tags=["Documents & RAG Vault"])

ALLOWED_EXTENSIONS = {".pdf", ".md", ".markdown", ".txt", ".docx", ".pptx"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

@router.post("/upload", response_model=IngestionResponse)
async def upload_document(request: Request, file: UploadFile = File(...), doc_id: Optional[str] = Form(default=None)):
    """Upload, validate, chunk, and index a study document into ChromaDB.

    `doc_id` lets the browser re-send a document the server lost (free hosting wipes
    the disk on restart) under its old id, so its quizzes and links keep working."""
    user = current_user(request)
    if doc_id and not re.fullmatch(r"doc_[0-9a-f]{8}", doc_id):
        doc_id = None
    if doc_id:
        existing = storage.get_document(doc_id)
        if existing and existing.owner_id != user:
            doc_id = None                       # never overwrite someone else's document
    if not file.filename:
        raise HTTPException(status_code=400, detail="Uploaded file must have a valid filename.")

    safe_name = Path(file.filename).name
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    try:
        doc_id = doc_id or f"doc_{uuid.uuid4().hex[:8]}"
        dest_path = settings.UPLOAD_DIR / f"{doc_id}_{safe_name}"   # per-document name: users may share filenames
        total_bytes = 0
        with open(dest_path, "wb") as buffer:
            while chunk := await file.read(1024 * 1024):
                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    buffer.close()
                    dest_path.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail="File exceeds 20 MB size limit.")
                buffer.write(chunk)

        if total_bytes == 0:
            dest_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        # PDF parsing can take seconds: run it off the event loop so /health keeps answering
        doc_info, chunks = await run_in_threadpool(ingest_document, dest_path, filename=safe_name, doc_id=doc_id)
        doc_info.owner_id = user if user != "default_student" else None
        if storage.get_document(doc_id):
            storage.delete_document_by_id(doc_id)     # re-upload: replace the old copy
            vector_store.remove_chunks(doc_id)

        # Save to storage & index in vector DB
        storage.save_document(doc_info, chunks)
        ocr_reason = maybe_start_ocr(doc_info, dest_path)   # garbled/no text layer: Gemini reads the pages
        vector_store.add_chunks(chunks)
        logger.info("Ingested document '%s' (%d bytes, %d chunks)", safe_name, total_bytes, doc_info.num_chunks)
        
        return IngestionResponse(
            success=True,
            document=doc_info,
            message=f"Successfully ingested and indexed {doc_info.filename} ({doc_info.num_chunks} chunks).",
            ocr_started=bool(ocr_reason),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to ingest document '%s'", safe_name)
        raise HTTPException(status_code=500, detail=f"Failed to ingest document: {str(e)}")

@router.get("/list", response_model=List[DocumentInfo])
async def list_documents(request: Request):
    user = current_user(request)
    docs = storage.get_all_documents()
    # Auto-load sample materials ONLY on initial fresh database where user has not deleted anything
    if not docs and not storage.deleted_filenames:
        await load_sample_materials()
        docs = storage.get_all_documents()

    # Your own documents plus shared samples (shared samples an admin deleted stay hidden)
    active_docs = [d for d in docs if can_read(d, user)
                   and not (d.owner_id is None and storage.is_filename_deleted(d.filename))]

    # Deduplicate: keep the entry with the most chunks for each unique filename and owner
    seen: dict = {}
    for doc in active_docs:
        key = (doc.owner_id, doc.filename)
        if key not in seen or doc.num_chunks > seen[key].num_chunks:
            seen[key] = doc
    # Your own documents first, newest first
    return sorted(seen.values(), key=lambda d: (d.owner_id is None, -d.uploaded_at.timestamp()))

@router.get("/{doc_id}/status")
async def document_status(doc_id: str, request: Request):
    doc = storage.get_document(doc_id)
    if not doc or not can_read(doc, current_user(request)):
        raise HTTPException(status_code=404, detail="Document not found")
    return {"id": doc.id, "num_chunks": doc.num_chunks, "topics_covered": doc.topics_covered,
            "text_source": doc.text_source, "ocr": ocr_status(doc.id)}

@router.get("/{doc_id}/chunks", response_model=List[DocumentChunk])
async def get_document_chunks(doc_id: str, request: Request):
    doc = storage.get_document(doc_id)
    if doc and not can_read(doc, current_user(request)):
        raise HTTPException(status_code=404, detail="Document not found")
    return storage.get_document_chunks(doc_id)

@router.delete("/{doc_id}")
async def delete_document(doc_id: str, request: Request):
    """Delete a document you uploaded. Shared sample documents can only be removed by the admin."""
    user = current_user(request)
    admin = is_admin(request)
    doc = storage.documents.get(doc_id)
    if not doc:
        doc = next((d for d in storage.documents.values() if d.filename == doc_id and can_read(d, user)), None)
    if not doc or not can_read(doc, user) and not admin:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found")
    if not can_delete(doc, user, admin):
        raise HTTPException(status_code=403, detail="This is a shared sample document. Only documents you uploaded can be deleted.")

    vector_store.remove_chunks(doc.id)
    if doc.owner_id is None:
        # Shared sample removed by the admin: hide it everywhere, including from auto re-seeding
        storage.delete_document(doc.id)
        storage.mark_filename_deleted(doc.filename)
    else:
        storage.delete_document_by_id(doc.id)

    for path in (settings.UPLOAD_DIR / f"{doc.id}_{doc.filename}", settings.UPLOAD_DIR / doc.filename):
        try:
            if path.exists() and (doc.owner_id is not None or path.name == doc.filename):
                path.unlink()
        except Exception:
            pass
    return {"success": True, "message": f"Document '{doc.filename}' permanently deleted.", "doc_id": doc.id}

@router.post("/load-sample", response_model=List[DocumentInfo])
async def load_sample_materials():
    """Ingests sample notes located in data/sample_materials/ if not deleted by user."""
    results = []
    if settings.SAMPLE_MATERIALS_DIR.exists():
        for sample_file in settings.SAMPLE_MATERIALS_DIR.glob("*.*"):
            if sample_file.suffix.lower() in [".md", ".txt", ".pdf"]:
                # If user explicitly deleted this sample material, NEVER re-ingest it!
                if storage.is_filename_deleted(sample_file.name):
                    continue
                    
                # Check if already ingested AND chunks exist in storage
                doc_matches = [d for d in storage.documents.values() if d.filename == sample_file.name]
                has_chunks = bool(doc_matches and any(c.doc_id == doc_matches[0].id for c in storage.chunks.values()))
                
                if not doc_matches or not has_chunks:
                    doc_info, chunks = ingest_document(sample_file, filename=sample_file.name)
                    storage.save_document(doc_info, chunks)
                    vector_store.add_chunks(chunks)
                    results.append(doc_info)
                else:
                    for d in doc_matches:
                        c_list = storage.get_document_chunks(d.id)
                        if c_list:
                            vector_store.add_chunks(c_list)
    return storage.get_all_documents()
