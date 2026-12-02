"""
Regression tests for NUL-byte sanitization during document ingestion and clean
session rollback on chunk persistence failure.
"""

import datetime
from unittest.mock import patch

from app.models import AuditLog, Document, DocumentChunk, Organization, ReportingProject
from app.services.ingestion import IngestionService


def test_extract_text_from_txt_bytes_strips_nul_bytes():
    raw = b"Scope 1\x00 emissions: 1200\x00 tCO2e\x00"
    pages = IngestionService.process_document_bytes(raw, "txt")
    assert len(pages) == 1
    assert "\x00" not in pages[0]["text"]
    assert pages[0]["text"] == "Scope 1 emissions: 1200 tCO2e"


def test_extract_text_from_utf16_bytes_decodes_cleanly():
    raw = "Scope 2 emissions: 450 tCO2e".encode("utf-16")
    pages = IngestionService.process_document_bytes(raw, "txt")
    assert len(pages) == 1
    assert "\x00" not in pages[0]["text"]
    assert "Scope 2 emissions: 450 tCO2e" in pages[0]["text"]


def test_chunk_document_data_strips_nul_from_text_and_section():
    pages = [
        {
            "page_no": 1,
            "section_title": "GHG\x00 SECTION",
            "text": "Carbon\x00 footprint was 48.6\x00 tCO2e/EURm.",
        }
    ]
    chunks = IngestionService.chunk_document_data(pages)
    assert len(chunks) == 1
    assert "\x00" not in chunks[0]["chunk_text"]
    assert "\x00" not in chunks[0]["section_title"]
    assert "\x00" not in chunks[0]["metadata"]["section_title"]


def test_upload_document_strips_nul_and_sets_user_actor(client, db_session, auth_headers):
    if not db_session.query(Organization).filter(Organization.id == "default_org").first():
        db_session.add(Organization(id="default_org", name="Default Org", type="Asset Manager"))
    project = ReportingProject(
        id="proj_nul_test",
        organization_id="default_org",
        name="NUL Sanitization Project",
        disclosure_type="entity_pai",
        reporting_period_start=datetime.date(2025, 1, 1),
        reporting_period_end=datetime.date(2025, 12, 31),
        status="Draft",
    )
    db_session.add(project)
    db_session.commit()

    payload = b"Annual\x00 ESG\x00 report content with\x00 embedded NUL bytes."
    resp = client.post(
        "/api/projects/proj_nul_test/documents",
        headers=auth_headers,
        files={"file": ("report\x00.txt", payload, "text/plain")},
        data={"source_type": "sustainability_report"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "Completed"
    assert "\x00" not in body["file_name"]

    chunks = db_session.query(DocumentChunk).filter(DocumentChunk.document_id == body["id"]).all()
    assert len(chunks) == 1
    assert "\x00" not in chunks[0].chunk_text

    audit = db_session.query(AuditLog).filter(AuditLog.entity_id == body["id"]).first()
    assert audit is not None
    assert audit.actor_id != "system"


def test_upload_document_rolls_back_cleanly_on_chunk_commit_error(client, db_session, auth_headers):
    if not db_session.query(Organization).filter(Organization.id == "default_org").first():
        db_session.add(Organization(id="default_org", name="Default Org", type="Asset Manager"))
    project = ReportingProject(
        id="proj_rollback_test",
        organization_id="default_org",
        name="Rollback Project",
        disclosure_type="entity_pai",
        reporting_period_start=datetime.date(2025, 1, 1),
        reporting_period_end=datetime.date(2025, 12, 31),
        status="Draft",
    )
    db_session.add(project)
    db_session.commit()

    with patch.object(
        IngestionService,
        "chunk_document_data",
        side_effect=RuntimeError("simulated chunking failure"),
    ):
        resp = client.post(
            "/api/projects/proj_rollback_test/documents",
            headers=auth_headers,
            files={"file": ("broken.txt", b"hello world", "text/plain")},
            data={"source_type": "sustainability_report"},
        )

    assert resp.status_code == 500
    assert "Parsing error:" in resp.json()["detail"]

    doc = db_session.query(Document).filter(Document.project_id == "proj_rollback_test").first()
    assert doc is not None
    assert doc.parsed_status == "Failed"


def test_upload_document_recovers_from_flush_error_without_pending_rollback(client, db_session, auth_headers):
    if not db_session.query(Organization).filter(Organization.id == "default_org").first():
        db_session.add(Organization(id="default_org", name="Default Org", type="Asset Manager"))
    project = ReportingProject(
        id="proj_flush_err_test",
        organization_id="default_org",
        name="Flush Error Project",
        disclosure_type="entity_pai",
        reporting_period_start=datetime.date(2025, 1, 1),
        reporting_period_end=datetime.date(2025, 12, 31),
        status="Draft",
    )
    db_session.add(project)
    db_session.commit()

    from sqlalchemy.orm import Session as SASession

    orig_flush = SASession.flush

    def _fail_on_chunk_flush(self, objects=None):
        if any(isinstance(obj, DocumentChunk) for obj in self.new):
            raise ValueError("A string literal cannot contain NUL (0x00) characters.")
        return orig_flush(self, objects)

    with patch.object(SASession, "flush", _fail_on_chunk_flush):
        resp = client.post(
            "/api/projects/proj_flush_err_test/documents",
            headers=auth_headers,
            files={"file": ("dup.txt", b"hello world", "text/plain")},
            data={"source_type": "sustainability_report"},
        )

    assert resp.status_code == 500
    assert "Parsing error:" in resp.json()["detail"]

    doc = db_session.query(Document).filter(Document.project_id == "proj_flush_err_test").first()
    assert doc is not None
    assert doc.parsed_status == "Failed"
