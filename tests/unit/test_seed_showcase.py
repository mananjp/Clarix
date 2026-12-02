"""
End-to-end verification that every API endpoint serving showcase data serializes
cleanly (no ResponseValidationError / 500s) after running scripts/seed_showcase.py.
"""

from unittest.mock import patch
from sqlalchemy.orm import sessionmaker

from app.models import Organization
from scripts.seed_showcase import seed_showcase


def test_showcase_endpoints_return_200(client, db_engine, db_session, auth_headers):
    if not db_session.query(Organization).filter(Organization.id == "default_org").first():
        db_session.add(Organization(id="default_org", name="Default Org", type="Asset Manager"))
        db_session.commit()

    test_session_local = sessionmaker(autocommit=False, autoflush=False, bind=db_engine)
    with (
        patch("scripts.seed_showcase.SessionLocal", test_session_local),
        patch("scripts.seed_showcase.engine", db_engine),
        patch("app.seed_regulations.SessionLocal", test_session_local),
    ):
        seed_showcase(org_id="default_org", skip_users=False)

    endpoints = [
        "/api/projects",
        "/api/products",
        "/api/projects/proj_showcase_pai_2024/what-if",
        "/api/projects/proj_showcase_pai_2024/documents",
        "/api/projects/proj_showcase_pai_2024/audit-logs",
        "/api/projects/proj_showcase_pai_2024/auditor-ledger",
        "/api/projects/proj_showcase_pai_2024/greenwashing/report",
        "/api/projects/proj_showcase_pai_2024/merkle-checkpoints",
        "/api/projects/proj_showcase_pai_2024/merkle-tree",
        "/api/projects/proj_showcase_pai_2024/merkle-root",
        "/api/projects/proj_showcase_pai_2024/merkle-certificate",
        "/api/projects/proj_showcase_pai_2024/intake-requests",
        "/api/projects/proj_showcase_pai_2024/matrix",
        "/api/projects/proj_showcase_pai_2024/cross-framework/summary",
        "/api/projects/proj_showcase_pai_2024/evidence-trail",
        "/api/projects/proj_showcase_pai_2024/document-integrity",
        "/api/projects/proj_showcase_pai_2024/audit-activity",
        "/api/projects/proj_showcase_pai_2024/assurance-pack",
        "/api/projects/proj_showcase_pai_2024/export/markdown",
        "/api/projects/proj_showcase_pai_2024/export/html",
        "/api/projects/proj_showcase_pai_2024/export/xbrl",
        "/api/projects/proj_showcase_pai_2024/export/ixbrl",
        "/api/benchmarking/projects/proj_showcase_pai_2024/summary?reporting_year=2024",
        "/api/double-materiality/organizations/default_org/summary?project_id=proj_showcase_csrd_2025",
        "/api/organizations/default_org/trends/PAI_GHG_SCOPE1",
        "/api/companies/default_org/trends/PAI_GHG_SCOPE1",
    ]
    for url in endpoints:
        resp = client.get(url, headers=auth_headers)
        assert resp.status_code == 200, f"{url} returned {resp.status_code}: {resp.text}"

    projects_rows = client.get("/api/projects", headers=auth_headers).json()
    assert len(projects_rows) >= 3
    assert all(p.get("organization_id") == "default_org" for p in projects_rows)

    what_if_rows = client.get("/api/projects/proj_showcase_pai_2024/what-if", headers=auth_headers).json()
    assert len(what_if_rows) == 2
    for row in what_if_rows:
        assert all(isinstance(ob, dict) and "regulation_article" in ob for ob in row["triggered_obligations"])
        assert all(isinstance(con, dict) and "severity" in con for con in row["legal_consequences"])

    for code in [
        "BRSR_GHG_SCOPE1",
        "BRSR_GHG_SCOPE2",
        "BRSR_GHG_SCOPE3",
        "BRSR_ENERGY_CONSUMPTION",
        "BRSR_WATER_WITHDRAWAL",
        "BRSR_WASTE_GENERATED",
    ]:
        t_resp = client.get(f"/api/organizations/default_org/trends/{code}?horizon=1", headers=auth_headers)
        assert t_resp.status_code == 200, t_resp.text
        t_data = t_resp.json()
        assert len(t_data["history"]) == 5
        assert t_data["forecast"]["status"] == "ok"
        assert t_data["forecast"]["target_year"] == 2026

    scen_resp = client.post(
        "/api/organizations/default_org/scenarios",
        headers=auth_headers,
        json={
            "field_code": "BRSR_GHG_SCOPE1",
            "effect_type": "relative_reduction",
            "effect_magnitude": 0.2,
            "applicable_from_year": 2026,
        },
    )
    assert scen_resp.status_code == 200, scen_resp.text
    assert scen_resp.json()["scenario_forecast"]["scenario_forecast_value"] >= 0
