import uuid
import datetime
import hashlib
import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    ReportingProject, Document, DocumentChunk, AuditLog, User,
)
from app.schemas import DocumentIntegrityResponse
from app.auth import get_current_user
from app.services.ingestion import IngestionService
from app.services.storage import get_storage_backend
from app.limiter import limiter
from app.tasks import batch_ingest_documents_task

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["documents"])


def _persist_chunks_and_finalize(
    db: Session,
    db_doc: Document,
    content: bytes,
    file_ext: str,
) -> None:
    """Parse uploaded bytes into DocumentChunks and mark the document Completed (or roll back and mark Failed)."""
    try:
        pages_content = IngestionService.process_document_bytes(content, file_ext)
        chunks = IngestionService.chunk_document_data(pages_content)

        for chk in chunks:
            text_hash = hashlib.md5(chk["chunk_text"].encode("utf-8")).hexdigest()
            db.add(
                DocumentChunk(
                    id=str(uuid.uuid4()),
                    document_id=db_doc.id,
                    page_no=chk["page_no"],
                    section_title=chk["section_title"],
                    chunk_text=chk["chunk_text"],
                    metadata_json=chk["metadata"],
                    chunk_hash=text_hash,
                    embedding_metadata={"char_count": len(chk["chunk_text"])},
                )
            )

        db_doc.parsed_status = "Completed"
        db.commit()
    except Exception:
        db.rollback()
        db_doc.parsed_status = "Failed"
        db.commit()
        raise


def _record_upload_audit(db: Session, doc_id: str, project_id: str, actor_id: str, file_name: str) -> None:
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            entity_type="document",
            entity_id=doc_id,
            action="upload",
            actor_id=actor_id,
            project_id=project_id,
            payload={"file_name": file_name},
        )
    )
    db.commit()


@router.post("/projects/{project_id}/documents")
@limiter.limit("10/minute")
async def upload_document(
    request: Request,
    project_id: str,
    file: UploadFile = File(...),
    source_type: str = Form(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload an ESG/sustainability report, parse pages, split chunks, and save to DB."""
    project = db.query(ReportingProject).filter(
        ReportingProject.id == project_id,
        ReportingProject.organization_id == (current_user.organization_id or "default_org"),
    ).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    doc_id = str(uuid.uuid4())
    safe_filename = (file.filename or "untitled").replace("\x00", "")
    file_ext = safe_filename.split(".")[-1].lower() if "." in safe_filename else "txt"
    try:
        content = await file.read()
        file_hash = hashlib.sha256(content).hexdigest()

        storage = get_storage_backend()
        storage_path = storage.save(content, f"{doc_id}.{file_ext}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {e}")

    db_doc = Document(
        id=doc_id,
        project_id=project_id,
        file_name=safe_filename,
        file_type=file_ext,
        source_type=source_type,
        storage_url=storage_path,
        parsed_status="Parsing",
        file_hash=file_hash,
        hash_algorithm="sha256",
        hashed_at=datetime.datetime.utcnow(),
    )
    db.add(db_doc)
    db.commit()

    try:
        _persist_chunks_and_finalize(db, db_doc, content, file_ext)
    except Exception as e:
        logger.error("Error parsing document: %s", e)
        raise HTTPException(status_code=500, detail=f"Parsing error: {e}")

    _record_upload_audit(db, doc_id, project_id, current_user.id, safe_filename)

    return {"id": doc_id, "file_name": safe_filename, "status": "Completed"}


@router.post("/projects/{project_id}/documents/batch")
@limiter.limit("5/minute")
async def upload_documents_batch(
    request: Request,
    project_id: str,
    files: List[UploadFile] = File(...),
    source_type: str = Form(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload multiple ESG/sustainability reports, parse pages, split chunks, and save to DB."""
    project = db.query(ReportingProject).filter(
        ReportingProject.id == project_id,
        ReportingProject.organization_id == (current_user.organization_id or "default_org"),
    ).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    uploaded_docs = []
    storage = get_storage_backend()

    for file in files:
        doc_id = str(uuid.uuid4())
        safe_filename = (file.filename or "untitled").replace("\x00", "")
        file_ext = safe_filename.split(".")[-1].lower() if "." in safe_filename else "txt"

        try:
            content = await file.read()
            file_hash = hashlib.sha256(content).hexdigest()
            storage_path = storage.save(content, f"{doc_id}.{file_ext}")
        except Exception as e:
            logger.error("Failed to save file %s: %s", safe_filename, e)
            continue

        db_doc = Document(
            id=doc_id,
            project_id=project_id,
            file_name=safe_filename,
            file_type=file_ext,
            source_type=source_type,
            storage_url=storage_path,
            parsed_status="Parsing",
            file_hash=file_hash,
            hash_algorithm="sha256",
            hashed_at=datetime.datetime.utcnow(),
        )
        db.add(db_doc)
        db.commit()

        try:
            _persist_chunks_and_finalize(db, db_doc, content, file_ext)
            uploaded_docs.append({"id": doc_id, "file_name": safe_filename, "status": "Completed"})
        except Exception as e:
            logger.error("Error parsing document %s: %s", safe_filename, e)
            uploaded_docs.append({"id": doc_id, "file_name": safe_filename, "status": "Failed", "error": str(e)})

        _record_upload_audit(db, doc_id, project_id, current_user.id, safe_filename)

    return uploaded_docs


@router.get("/projects/{project_id}/documents")
def get_project_documents(project_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Retrieve all uploaded documents for a project with organization boundary check."""
    project = db.query(ReportingProject).filter(
        ReportingProject.id == project_id,
        ReportingProject.organization_id == (current_user.organization_id or "default_org"),
    ).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    return db.query(Document).filter(Document.project_id == project_id).all()


@router.post("/projects/{project_id}/documents/batch-process")
def batch_process_documents(
    project_id: str,
    framework: str = "SFDR",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Enqueue all pending (unparsed) documents in a project for asynchronous batch
    processing via Celery. When no broker is configured, the task runs
    synchronously in-process (dev/test mode).
    """
    project = db.query(ReportingProject).filter(
        ReportingProject.id == project_id,
        ReportingProject.organization_id == (current_user.organization_id or "default_org"),
    ).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    pending_docs = db.query(Document).filter(
        Document.project_id == project_id,
        Document.parsed_status.in_(["Pending", "Parsing", "Failed"]),
    ).all()
    doc_ids = [d.id for d in pending_docs]
    if not doc_ids:
        return {"message": "No pending documents to process.", "document_ids": []}

    if batch_ingest_documents_task is None:
        raise HTTPException(status_code=503, detail="Celery is not available.")

    async_result = batch_ingest_documents_task.delay(
        project_id=project_id,
        document_ids=doc_ids,
        actor_id=current_user.id,
        framework=framework,
    )

    # In eager (no-broker) mode 'delay' executes synchronously and has a result.
    if getattr(async_result, "successful", lambda: False)():
        try:
            return {
                "message": "Batch processing completed.",
                "mode": "synchronous",
                "result": async_result.result,
                "enqueued_documents": doc_ids,
            }
        except Exception:
            pass

    return {
        "message": "Batch processing enqueued asynchronously.",
        "mode": "async",
        "task_id": str(async_result.id) if async_result else None,
        "enqueued_documents": doc_ids,
    }


@router.get("/documents/{document_id}/integrity", response_model=DocumentIntegrityResponse)
def check_document_integrity(
    document_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        result = IngestionService.verify_document_integrity(document_id, db)
        return DocumentIntegrityResponse(
            document_id=result["document_id"],
            stored_hash=result["stored_hash"],
            current_hash=result["current_hash"],
            integrity_status=result["integrity_status"],
            hashed_at=result["hashed_at"],
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
