#!/usr/bin/env python
"""
Seed rich, idempotent showcase data for Clarix demos.

Populates:
  - Reference data (default_org, Article 8 & 9 products, 36 regulation fields)
  - Demo user accounts (unless --skip-users is passed)
  - 3 ReportingProjects (SFDR Entity PAI 2024, Art. 9 Periodic 2024, CSRD 2025)
  - Documents & DocumentChunks with SHA-256 hashes
  - FieldEvidence & FieldAnswers (Approved & Draft)
  - ValidationResults with legal consequence metadata
  - WhatIfScenarios
  - GreenwashingAudit & GreenwashingFindings
  - DoubleMaterialityAssessments across all 10 ESRS topics
  - Multi-year MetricSnapshots (2022-2024) for analytics trends
  - AuditorLedgerEntry, MerkleAuditCheckpoint, DataIntakeRequest & InvesteeSubmission
  - AuditLog entries

Usage:
    python scripts/seed_showcase.py
    python scripts/seed_showcase.py --org-id <custom_org_id>
"""

import argparse
import datetime
import hashlib
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from app.auth import get_password_hash
from app.database import Base, SessionLocal, engine
import app.models  # noqa: F401
from app.models import (
    AnswerStatus,
    AuditLog,
    AuditorLedgerEntry,
    DataIntakeRequest,
    DisclosureType,
    Document,
    DocumentChunk,
    DoubleMaterialityAssessment,
    ESRS_TOPICS,
    FieldAnswer,
    FieldEvidence,
    GreenwashingAudit,
    GreenwashingFinding,
    InvesteeSubmission,
    MerkleAuditCheckpoint,
    MetricSnapshot,
    Organization,
    PenaltyTier,
    Product,
    ProjectStatus,
    RegulationField,
    ReportingProject,
    Severity,
    User,
    ValidationResult,
    WhatIfScenario,
)
from app.seed_regulations import DEMO_SEED_PASSWORD, DEMO_USERS, seed_reference_data
from app.services.what_if_engine import WhatIfEngine


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _get_or_create(db, model, id_val: str, **kwargs):
    obj = db.query(model).filter(model.id == id_val).first()
    if obj:
        return obj, False
    obj = model(id=id_val, **kwargs)
    db.add(obj)
    return obj, True


def seed_showcase_users(db, org_id: str) -> int:
    created = 0
    for u in DEMO_USERS:
        existing = (
            db.query(User)
            .filter((User.id == u["id"]) | (User.username == u["username"]) | (User.email == u["email"]))
            .first()
        )
        if not existing:
            db.add(
                User(
                    id=u["id"],
                    organization_id=org_id,
                    username=u["username"],
                    email=u["email"],
                    hashed_password=get_password_hash(DEMO_SEED_PASSWORD),
                    role=u["role"],
                    active=True,
                )
            )
            created += 1
    db.commit()
    return created


def seed_showcase(org_id: str = "default_org", skip_users: bool = False) -> dict:
    Base.metadata.create_all(bind=engine)
    seed_reference_data()

    db = SessionLocal()
    counts = {}
    try:
        org = db.query(Organization).filter(Organization.id == org_id).first()
        if not org:
            raise ValueError(f"Organization '{org_id}' does not exist.")

        if not skip_users:
            counts["users_created"] = seed_showcase_users(db, org_id)

        # Pick an existing user in the org for attribution, or fall back to user_officer / None
        officer = (
            db.query(User).filter(User.organization_id == org_id).first()
            or db.query(User).filter(User.id == "user_officer").first()
        )
        officer_id = officer.id if officer else None

        # Ensure at least one product exists for the target org
        prod8 = db.query(Product).filter(Product.organization_id == org_id).first()
        if not prod8:
            prod8, _ = _get_or_create(
                db,
                Product,
                f"prod_{org_id}_art8",
                organization_id=org_id,
                name="Sustainable Climate Leaders Fund (Art 8)",
                sfdr_article="Article 8",
                strategy="Low-carbon transition equities and green infrastructure.",
                benchmark="MSCI World Climate Change Index",
            )
            db.flush()

        prod9 = (
            db.query(Product)
            .filter(Product.organization_id == org_id, Product.sfdr_article == "Article 9")
            .first()
        ) or prod8

        # Ensure BRSR Core regulation fields required by Predictive Trends exist
        brsr_trend_fields = [
            ("field_brsr_ghg_scope1", "BRSR_GHG_SCOPE1", "Scope 1 GHG Emissions", "tCO2e", "SEBI BRSR Core Attribute 1 (Scope 1)"),
            ("field_brsr_ghg_scope2", "BRSR_GHG_SCOPE2", "Scope 2 GHG Emissions", "tCO2e", "SEBI BRSR Core Attribute 1 (Scope 2)"),
            ("field_brsr_ghg_scope3", "BRSR_GHG_SCOPE3", "Scope 3 GHG Emissions", "tCO2e", "SEBI BRSR Principle 6 (Scope 3 Value Chain)"),
            ("field_brsr_energy", "BRSR_ENERGY_CONSUMPTION", "Energy Consumption", "kWh", "SEBI BRSR Core Attribute 2 (Energy Footprint)"),
            ("field_brsr_water", "BRSR_WATER_WITHDRAWAL", "Water Withdrawal", "kL", "SEBI BRSR Core Attribute 3 (Water Footprint)"),
            ("field_brsr_waste", "BRSR_WASTE_GENERATED", "Waste Generated", "tonnes", "SEBI BRSR Core Attribute 4 (Circularity & Waste)"),
        ]
        for rf_id, code, label, unit, basis in brsr_trend_fields:
            if not db.query(RegulationField).filter(RegulationField.field_code == code).first():
                db.add(
                    RegulationField(
                        id=rf_id,
                        framework="BRSR",
                        disclosure_type="brsr_core",
                        annex_code="BRSR Core",
                        field_code=code,
                        field_label=label,
                        field_kind="numeric",
                        mandatory=True,
                        regulation_version="SEBI-BRSR-2023",
                        legal_basis=basis,
                        penalty_tier="High",
                        enforcement_body="SEBI / MCA",
                        guidance={"description": f"Annual {label.lower()} intensity and total.", "unit": unit},
                    )
                )
        db.commit()

        # Map regulation fields by field_code
        fields_by_code = {f.field_code: f for f in db.query(RegulationField).all()}

        # ------------------------------------------------------------------
        # 1. Reporting Projects
        # ------------------------------------------------------------------
        suffix = "" if org_id == "default_org" else f"_{org_id}"
        p1_id = f"proj_showcase_pai_2024{suffix}"
        p2_id = f"proj_showcase_art9_2024{suffix}"
        p3_id = f"proj_showcase_csrd_2025{suffix}"

        projects_spec = [
            (
                p1_id,
                {
                    "organization_id": org_id,
                    "product_id": prod8.id,
                    "name": "FY 2024 Entity-Level PAI Statement (SFDR)",
                    "disclosure_type": DisclosureType.ENTITY_PAI.value,
                    "reporting_period_start": datetime.date(2024, 1, 1),
                    "reporting_period_end": datetime.date(2024, 12, 31),
                    "status": ProjectStatus.REVIEWED.value,
                    "reporting_year": 2024,
                    "industry_sector": "Asset Management",
                },
            ),
            (
                p2_id,
                {
                    "organization_id": org_id,
                    "product_id": prod9.id,
                    "name": "Net Zero Transition Fund — Periodic Disclosure (Art. 9)",
                    "disclosure_type": DisclosureType.PERIODIC.value,
                    "reporting_period_start": datetime.date(2024, 1, 1),
                    "reporting_period_end": datetime.date(2024, 12, 31),
                    "status": ProjectStatus.COMPLETED.value,
                    "reporting_year": 2024,
                    "industry_sector": "Clean Energy",
                },
            ),
            (
                p3_id,
                {
                    "organization_id": org_id,
                    "product_id": prod8.id,
                    "name": "FY 2025 CSRD & Multi-Framework Readiness",
                    "disclosure_type": DisclosureType.ENTITY_PAI.value,
                    "reporting_period_start": datetime.date(2025, 1, 1),
                    "reporting_period_end": datetime.date(2025, 12, 31),
                    "status": ProjectStatus.VALIDATING.value,
                    "reporting_year": 2025,
                    "industry_sector": "Financial Services",
                },
            ),
        ]
        proj_created = 0
        for pid, pdata in projects_spec:
            _, is_new = _get_or_create(db, ReportingProject, pid, **pdata)
            if is_new:
                proj_created += 1
        db.commit()
        counts["projects_created"] = proj_created

        # ------------------------------------------------------------------
        # 2. Documents & Chunks
        # ------------------------------------------------------------------
        doc1_id = f"doc_showcase_sust_2024{suffix}"
        doc2_id = f"doc_showcase_mkt_2024{suffix}"
        _get_or_create(
            db,
            Document,
            doc1_id,
            project_id=p1_id,
            file_name="Greenfield_Sustainability_Report_2024.pdf",
            file_type="pdf",
            source_type="sustainability_report",
            storage_url="data/uploads/Greenfield_Sustainability_Report_2024.pdf",
            parsed_status="Completed",
            file_hash=_sha256("Greenfield_Sustainability_Report_2024.pdf"),
            hashed_at=datetime.datetime.utcnow(),
        )
        _get_or_create(
            db,
            Document,
            doc2_id,
            project_id=p1_id,
            file_name="Greenfield_Climate_Fund_Factsheet_Q4_2024.pdf",
            file_type="pdf",
            source_type="factsheet",
            storage_url="data/uploads/Greenfield_Climate_Fund_Factsheet_Q4_2024.pdf",
            parsed_status="Completed",
            file_hash=_sha256("Greenfield_Climate_Fund_Factsheet_Q4_2024.pdf"),
            hashed_at=datetime.datetime.utcnow(),
        )

        chunks_spec = [
            (
                f"chunk_ghg_1{suffix}",
                doc1_id,
                14,
                "GHG Emissions Inventory",
                "For FY 2024, portfolio-weighted Scope 1 GHG emissions totaled 18,420 tCO2e, Scope 2 market-based emissions were 9,150 tCO2e, and estimated Scope 3 value-chain emissions reached 142,800 tCO2e.",
            ),
            (
                f"chunk_carb_1{suffix}",
                doc1_id,
                16,
                "Carbon Footprint & Fossil Exposure",
                "The portfolio carbon footprint declined 11.4% YoY to 48.6 tCO2e/EURm invested. Exposure to companies active in the fossil fuel sector stood at 4.2% of total NAV as of 31 December 2024.",
            ),
            (
                f"chunk_gov_1{suffix}",
                doc1_id,
                29,
                "Governance & Board Diversity",
                "Across investee companies, average female representation on boards of directors reached 36.8% in 2024, exceeding the 30% governance threshold.",
            ),
            (
                f"chunk_mkt_1{suffix}",
                doc2_id,
                2,
                "Fund Strategy Highlights",
                "Greenfield Climate Impact Fund maintains a 100% fossil-free portfolio and has already achieved net-zero operations across all underlying holdings.",
            ),
        ]
        for cid, did, page_no, title, text in chunks_spec:
            _get_or_create(
                db,
                DocumentChunk,
                cid,
                document_id=did,
                page_no=page_no,
                section_title=title,
                chunk_text=text,
                chunk_hash=_sha256(text),
            )
        db.commit()

        # ------------------------------------------------------------------
        # 3. FieldEvidence & FieldAnswers
        # ------------------------------------------------------------------
        answers_spec = [
            (
                "PAI_GHG_SCOPE1",
                f"chunk_ghg_1{suffix}",
                14,
                {"value": 18420, "unit": "tCO2e"},
                "18,420 tCO2e (portfolio-weighted Scope 1 emissions for FY 2024, verified against investee disclosures).",
                AnswerStatus.APPROVED.value,
                0.96,
            ),
            (
                "PAI_GHG_SCOPE2",
                f"chunk_ghg_1{suffix}",
                14,
                {"value": 9150, "unit": "tCO2e"},
                "9,150 tCO2e (market-based Scope 2 emissions across portfolio holdings in FY 2024).",
                AnswerStatus.APPROVED.value,
                0.95,
            ),
            (
                "PAI_GHG_SCOPE3",
                f"chunk_ghg_1{suffix}",
                14,
                {"value": 142800, "unit": "tCO2e"},
                "142,800 tCO2e (estimated Scope 3 upstream and downstream emissions using PCAF methodology).",
                AnswerStatus.DRAFT.value,
                0.84,
            ),
            (
                "PAI_CARBON_FOOTPRINT",
                f"chunk_carb_1{suffix}",
                16,
                {"value": 48.6, "unit": "tCO2e/EURm"},
                "48.6 tCO2e/EURm invested, representing an 11.4% year-on-year intensity reduction.",
                AnswerStatus.APPROVED.value,
                0.94,
            ),
            (
                "PAI_FOSSIL_FUEL",
                f"chunk_carb_1{suffix}",
                16,
                {"value": 4.2, "unit": "%"},
                "4.2% of portfolio NAV exposed to investee companies active in the fossil fuel sector.",
                AnswerStatus.APPROVED.value,
                0.97,
            ),
            (
                "PAI_BOARD_GENDER_DIVERSITY",
                f"chunk_gov_1{suffix}",
                29,
                {"value": 36.8, "unit": "%"},
                "36.8% average female board representation across investee companies in FY 2024.",
                AnswerStatus.APPROVED.value,
                0.93,
            ),
        ]

        evidence_ids = {}
        answer_ids = {}
        for code, chunk_id, page_no, val_json, narrative, status, conf in answers_spec:
            rf = fields_by_code.get(code)
            if not rf:
                continue
            ev_id = f"ev_showcase_{code.lower()}{suffix}"
            ans_id = f"ans_showcase_{code.lower()}{suffix}"
            _get_or_create(
                db,
                FieldEvidence,
                ev_id,
                project_id=p1_id,
                regulation_field_id=rf.id,
                document_chunk_id=chunk_id,
                source_locator={"file": "Greenfield_Sustainability_Report_2024.pdf", "page": page_no},
                extracted_value=val_json,
                confidence=conf,
                extraction_method="hybrid_retrieval",
                regulation_version=rf.regulation_version,
                prompt_version="v2.1",
            )
            _get_or_create(
                db,
                FieldAnswer,
                ans_id,
                project_id=p1_id,
                regulation_field_id=rf.id,
                answer_json=val_json,
                answer_text=narrative,
                status=status,
                model_name="openai/gpt-oss-120b",
                version_no=1,
                is_latest=True,
                regulation_version=rf.regulation_version,
                prompt_version="v2.1",
                approved_by=officer_id if status == AnswerStatus.APPROVED.value else None,
            )
            evidence_ids[code] = ev_id
            answer_ids[code] = ans_id
        db.commit()

        # ------------------------------------------------------------------
        # 4. Validation Results
        # ------------------------------------------------------------------
        if "PAI_GHG_SCOPE1" in fields_by_code:
            _get_or_create(
                db,
                ValidationResult,
                f"val_showcase_scope1{suffix}",
                project_id=p1_id,
                regulation_field_id=fields_by_code["PAI_GHG_SCOPE1"].id,
                rule_name="rule_answer_must_have_evidence",
                severity=Severity.INFO.value,
                passed=True,
                details={"message": "Scope 1 GHG answer matches extracted evidence with 96% confidence."},
                regulation_ref="SFDR RTS Annex I, Table 1, Indicator 1",
                escalation_required=False,
            )
        if "PAI_GHG_SCOPE3" in fields_by_code:
            _get_or_create(
                db,
                ValidationResult,
                f"val_showcase_scope3{suffix}",
                project_id=p1_id,
                regulation_field_id=fields_by_code["PAI_GHG_SCOPE3"].id,
                rule_name="rule_approval_required_before_filing",
                severity=Severity.WARNING.value,
                passed=False,
                details={"message": "Scope 3 GHG disclosure is still in Draft status and awaits Compliance Officer sign-off."},
                regulation_ref="SFDR Art. 7(1)(a), RTS Annex I Table 1 Indicator 3",
                legal_consequence="Incomplete mandatory PAI statement may trigger supervisory inquiry.",
                penalty_range="Up to EUR 500k administrative fine or public censure",
                remediation="Verify PCAF estimation methodology and approve Scope 3 draft.",
                escalation_required=True,
            )
        if "PAI_FOSSIL_FUEL" in fields_by_code:
            _get_or_create(
                db,
                ValidationResult,
                f"val_showcase_fossil{suffix}",
                project_id=p1_id,
                regulation_field_id=fields_by_code["PAI_FOSSIL_FUEL"].id,
                rule_name="rule_marketing_consistency_check",
                severity=Severity.ERROR.value,
                passed=False,
                details={"message": "Factsheet claims '100% fossil-free portfolio' while audited PAI disclosure reports 4.2% fossil fuel exposure."},
                regulation_ref="SFDR Art. 13, ESMA Fund Names Guidelines (2024)",
                legal_consequence="Misleading sustainability marketing claim under ESMA supervisory convergence rules.",
                penalty_range="Up to EUR 5M or 10% annual turnover",
                remediation="Remove '100% fossil-free' claim from Q4 factsheet or divest remaining 4.2% exposure.",
                escalation_required=True,
            )
        db.commit()

        # ------------------------------------------------------------------
        # 5. What-If Scenarios
        # ------------------------------------------------------------------
        scope3_params = {"action": "remove_field", "field_code": "PAI_GHG_SCOPE3"}
        scope3_res = WhatIfEngine._handle_field_removal(db, p1_id, scope3_params)
        s1, s1_new = _get_or_create(
            db,
            WhatIfScenario,
            f"whatif_showcase_scope3{suffix}",
            project_id=p1_id,
            scenario_name="Non-disclosure of Scope 3 Emissions",
            scenario_description="Simulate omitting Scope 3 GHG emissions due to investee data gaps.",
            parameters=scope3_params,
            triggered_obligations=scope3_res["triggered_obligations"],
            legal_consequences=scope3_res["legal_consequences"],
            risk_score=scope3_res["risk_score"],
            created_by=officer_id,
        )
        if not s1_new:
            s1.triggered_obligations = scope3_res["triggered_obligations"]
            s1.legal_consequences = scope3_res["legal_consequences"]
            s1.risk_score = scope3_res["risk_score"]

        reclass_params = {"action": "reclassify_article", "from_article": "Article 8", "to_article": "Article 6"}
        reclass_res = WhatIfEngine._handle_reclassification(db, p1_id, reclass_params)
        s2, s2_new = _get_or_create(
            db,
            WhatIfScenario,
            f"whatif_showcase_art8_art6{suffix}",
            project_id=p1_id,
            scenario_name="Fund Reclassification: Article 8 -> Article 6",
            scenario_description="Evaluate compliance impact of downgrading fund from Article 8 to Article 6.",
            parameters=reclass_params,
            triggered_obligations=reclass_res["triggered_obligations"],
            legal_consequences=reclass_res["legal_consequences"],
            risk_score=reclass_res["risk_score"],
            created_by=officer_id,
        )
        if not s2_new:
            s2.triggered_obligations = reclass_res["triggered_obligations"]
            s2.legal_consequences = reclass_res["legal_consequences"]
            s2.risk_score = reclass_res["risk_score"]
        db.commit()

        # ------------------------------------------------------------------
        # 6. Greenwashing Audit & Findings
        # ------------------------------------------------------------------
        gw_audit_id = f"gw_audit_showcase_2024{suffix}"
        _get_or_create(
            db,
            GreenwashingAudit,
            gw_audit_id,
            project_id=p1_id,
            document_id=doc2_id,
            audit_status="Completed",
            total_claims_extracted=6,
            total_findings=2,
            risk_score=68.0,
            risk_level="High",
            summary="Detected 2 material contradictions between Q4 marketing factsheet claims and audited FY 2024 PAI disclosures.",
            created_by=officer_id,
        )
        _get_or_create(
            db,
            GreenwashingFinding,
            f"gw_find_1{suffix}",
            audit_id=gw_audit_id,
            claim_quote="Greenfield Climate Impact Fund maintains a 100% fossil-free portfolio",
            claim_source={"document_id": doc2_id, "page": 2, "section": "Fund Strategy Highlights"},
            contradicting_field_code="PAI_FOSSIL_FUEL",
            contradicting_value={"value": 4.2, "unit": "%"},
            discrepancy_category="fossil_exposure",
            severity=Severity.ERROR.value,
            legal_citation="SFDR Art. 13(1); ESMA Guidelines on Funds' Names (ESMA34-472-440)",
            penalty_tier=PenaltyTier.CRITICAL.value,
            enforcement_body="National Competent Authority / ESMA",
            remediation="Amend factsheet wording to reflect actual 4.2% transitional fossil exposure.",
        )
        _get_or_create(
            db,
            GreenwashingFinding,
            f"gw_find_2{suffix}",
            audit_id=gw_audit_id,
            claim_quote="has already achieved net-zero operations across all underlying holdings",
            claim_source={"document_id": doc2_id, "page": 2, "section": "Fund Strategy Highlights"},
            contradicting_field_code="PAI_GHG_SCOPE1",
            contradicting_value={"value": 18420, "unit": "tCO2e"},
            discrepancy_category="absolute_claim_vs_measured",
            severity=Severity.WARNING.value,
            legal_citation="EU Empowering Consumers Directive (2024/825); SFDR Art. 10(2)",
            penalty_tier=PenaltyTier.HIGH.value,
            enforcement_body="National Competent Authority",
            remediation="Replace absolute net-zero claim with interim 2030 decarbonization target.",
        )
        db.commit()

        # ------------------------------------------------------------------
        # 7. Double Materiality Assessments (10 ESRS Topics)
        # ------------------------------------------------------------------
        dma_scores = {
            "E1": (92.0, 95.0, "Material", "High transition risk and financed Scope 1-3 emissions across portfolio."),
            "E2": (44.0, 58.0, "Material", "Indirect industrial pollution exposure in materials holdings."),
            "E3": (35.0, 42.0, "NotMaterial", "Limited water-intensive sector allocation (<3% NAV)."),
            "E4": (52.0, 66.0, "Material", "Biodiversity-sensitive real estate and land-use investments."),
            "E5": (41.0, 46.0, "NotMaterial", "Low direct circular-economy materiality in current holdings."),
            "S1": (68.0, 74.0, "Material", "Workforce diversity, pay equity, and talent retention."),
            "S2": (55.0, 62.0, "Material", "Supply-chain labor standards in clean-tech manufacturing."),
            "S3": (28.0, 34.0, "NotMaterial", "Minimal direct community-displacement footprint."),
            "S4": (61.0, 54.0, "Material", "Retail investor transparency and SFDR product disclosures."),
            "G1": (85.0, 78.0, "Material", "Anti-bribery, ESG governance, and lobbying transparency."),
        }
        for code, topic_name in ESRS_TOPICS:
            fin, imp, verdict, rationale = dma_scores[code]
            existing_dma = (
                db.query(DoubleMaterialityAssessment)
                .filter(
                    DoubleMaterialityAssessment.organization_id == org_id,
                    DoubleMaterialityAssessment.project_id == p3_id,
                    DoubleMaterialityAssessment.esrs_topic == code,
                )
                .first()
            )
            if not existing_dma:
                db.add(
                    DoubleMaterialityAssessment(
                        id=f"dma_{code.lower()}{suffix}",
                        organization_id=org_id,
                        project_id=p3_id,
                        esrs_topic=code,
                        topic_name=topic_name,
                        financial_materiality=fin,
                        impact_materiality=imp,
                        material_threshold=50.0,
                        combined_verdict=verdict,
                        rationale=rationale,
                        assessment_status="Approved",
                        assessed_by=officer_id,
                        assessed_at=datetime.datetime.utcnow(),
                    )
                )
        db.commit()

        # ------------------------------------------------------------------
        # 8. Multi-Year MetricSnapshots (2021-2025 for Predictive Trends + PAI)
        # ------------------------------------------------------------------
        snapshots_spec = [
            # SFDR PAI metrics
            ("PAI_GHG_SCOPE1", 2022, 24100.0, "tCO2e"),
            ("PAI_GHG_SCOPE1", 2023, 21350.0, "tCO2e"),
            ("PAI_GHG_SCOPE1", 2024, 18420.0, "tCO2e"),
            ("PAI_GHG_SCOPE2", 2022, 12400.0, "tCO2e"),
            ("PAI_GHG_SCOPE2", 2023, 10800.0, "tCO2e"),
            ("PAI_GHG_SCOPE2", 2024, 9150.0, "tCO2e"),
            ("PAI_CARBON_FOOTPRINT", 2022, 62.1, "tCO2e/EURm"),
            ("PAI_CARBON_FOOTPRINT", 2023, 54.9, "tCO2e/EURm"),
            ("PAI_CARBON_FOOTPRINT", 2024, 48.6, "tCO2e/EURm"),
            # BRSR Core Predictive Trends metrics (used by TrendDashboard)
            ("BRSR_GHG_SCOPE1", 2021, 27800.0, "tCO2e"),
            ("BRSR_GHG_SCOPE1", 2022, 24950.0, "tCO2e"),
            ("BRSR_GHG_SCOPE1", 2023, 21600.0, "tCO2e"),
            ("BRSR_GHG_SCOPE1", 2024, 18420.0, "tCO2e"),
            ("BRSR_GHG_SCOPE1", 2025, 15900.0, "tCO2e"),
            ("BRSR_GHG_SCOPE2", 2021, 14800.0, "tCO2e"),
            ("BRSR_GHG_SCOPE2", 2022, 12900.0, "tCO2e"),
            ("BRSR_GHG_SCOPE2", 2023, 10850.0, "tCO2e"),
            ("BRSR_GHG_SCOPE2", 2024, 9150.0, "tCO2e"),
            ("BRSR_GHG_SCOPE2", 2025, 7400.0, "tCO2e"),
            ("BRSR_GHG_SCOPE3", 2021, 162000.0, "tCO2e"),
            ("BRSR_GHG_SCOPE3", 2022, 154500.0, "tCO2e"),
            ("BRSR_GHG_SCOPE3", 2023, 149200.0, "tCO2e"),
            ("BRSR_GHG_SCOPE3", 2024, 142800.0, "tCO2e"),
            ("BRSR_GHG_SCOPE3", 2025, 136400.0, "tCO2e"),
            ("BRSR_ENERGY_CONSUMPTION", 2021, 4850000.0, "kWh"),
            ("BRSR_ENERGY_CONSUMPTION", 2022, 4520000.0, "kWh"),
            ("BRSR_ENERGY_CONSUMPTION", 2023, 4290000.0, "kWh"),
            ("BRSR_ENERGY_CONSUMPTION", 2024, 3980000.0, "kWh"),
            ("BRSR_ENERGY_CONSUMPTION", 2025, 3710000.0, "kWh"),
            ("BRSR_WATER_WITHDRAWAL", 2021, 98400.0, "kL"),
            ("BRSR_WATER_WITHDRAWAL", 2022, 91200.0, "kL"),
            ("BRSR_WATER_WITHDRAWAL", 2023, 85600.0, "kL"),
            ("BRSR_WATER_WITHDRAWAL", 2024, 79300.0, "kL"),
            ("BRSR_WATER_WITHDRAWAL", 2025, 74100.0, "kL"),
            ("BRSR_WASTE_GENERATED", 2021, 1420.0, "tonnes"),
            ("BRSR_WASTE_GENERATED", 2022, 1295.0, "tonnes"),
            ("BRSR_WASTE_GENERATED", 2023, 1180.0, "tonnes"),
            ("BRSR_WASTE_GENERATED", 2024, 1040.0, "tonnes"),
            ("BRSR_WASTE_GENERATED", 2025, 935.0, "tonnes"),
        ]
        for code, year, val, unit in snapshots_spec:
            rf = fields_by_code.get(code)
            if not rf:
                continue
            exists = (
                db.query(MetricSnapshot)
                .filter(
                    MetricSnapshot.organization_id == org_id,
                    MetricSnapshot.regulation_field_id == rf.id,
                    MetricSnapshot.reporting_year == year,
                )
                .first()
            )
            if not exists:
                db.add(
                    MetricSnapshot(
                        id=f"snap_{code.lower()}_{year}{suffix}",
                        organization_id=org_id,
                        regulation_field_id=rf.id,
                        reporting_year=year,
                        value_numeric=val,
                        value_unit=unit,
                        source_project_id=p1_id,
                    )
                )
        db.commit()

        # ------------------------------------------------------------------
        # 9. Auditor Ledger, Merkle Checkpoint, Data Intake & Audit Logs
        # ------------------------------------------------------------------
        if "PAI_GHG_SCOPE1" in fields_by_code:
            _get_or_create(
                db,
                AuditorLedgerEntry,
                f"ledger_scope1{suffix}",
                project_id=p1_id,
                regulation_field_id=fields_by_code["PAI_GHG_SCOPE1"].id,
                field_answer_id=answer_ids.get("PAI_GHG_SCOPE1"),
                evidence_id=evidence_ids.get("PAI_GHG_SCOPE1"),
                document_id=doc1_id,
                document_hash=_sha256("Greenfield_Sustainability_Report_2024.pdf"),
                source_passage="Scope 1 GHG emissions totaled 18,420 tCO2e in FY 2024.",
                source_page=14,
                extraction_model="openai/gpt-oss-120b",
                extraction_timestamp=datetime.datetime.utcnow(),
                approved_by_user_id=officer_id,
                approval_timestamp=datetime.datetime.utcnow(),
                final_value="18,420 tCO2e",
                integrity_verified=True,
            )

        _get_or_create(
            db,
            MerkleAuditCheckpoint,
            f"merkle_showcase_2024{suffix}",
            project_id=p1_id,
            merkle_root=_sha256(f"clarix-merkle-root-{p1_id}"),
            leaf_count=5,
            tree_depth=3,
            checkpoint_type="AuditSignOff",
            sealed_by_user_id=officer_id,
            summary_metadata={"approved_fields": 5, "total_fields": 6, "framework": "SFDR"},
        )

        intake_id = f"intake_showcase_1{suffix}"
        _get_or_create(
            db,
            DataIntakeRequest,
            intake_id,
            project_id=p1_id,
            organization_id=org_id,
            token=f"intake-tok-showcase{suffix}",
            target_company_name="Nordic Wind Power GmbH",
            target_company_email="esg@nordicwind.example.com",
            requested_framework="SFDR",
            requested_field_codes=["PAI_GHG_SCOPE1", "PAI_GHG_SCOPE2", "PAI_BOARD_GENDER_DIVERSITY"],
            status="Submitted",
            expires_at=datetime.datetime.utcnow() + datetime.timedelta(days=30),
            created_by_user_id=officer_id,
        )
        _get_or_create(
            db,
            InvesteeSubmission,
            f"sub_showcase_1{suffix}",
            request_id=intake_id,
            company_name="Nordic Wind Power GmbH",
            contact_name="Lukas Lindqvist",
            contact_email="esg@nordicwind.example.com",
            submitted_values={"PAI_GHG_SCOPE1": 420.5, "PAI_GHG_SCOPE2": 180.0, "unit": "tCO2e"},
            status="Reviewed",
        )

        _get_or_create(
            db,
            AuditLog,
            f"audit_showcase_1{suffix}",
            entity_type="project",
            entity_id=p1_id,
            action="approve",
            actor_id=officer_id,
            project_id=p1_id,
            payload={"summary": "Approved 5 of 6 SFDR PAI disclosures for FY 2024"},
        )
        db.commit()

        counts["summary"] = {
            m.__tablename__: db.query(m).count()
            for m in [
                Organization,
                User,
                Product,
                RegulationField,
                ReportingProject,
                Document,
                DocumentChunk,
                FieldEvidence,
                FieldAnswer,
                ValidationResult,
                WhatIfScenario,
                GreenwashingAudit,
                GreenwashingFinding,
                DoubleMaterialityAssessment,
                MetricSnapshot,
                AuditorLedgerEntry,
                MerkleAuditCheckpoint,
                DataIntakeRequest,
                InvesteeSubmission,
                AuditLog,
            ]
        }
        return counts
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description="Seed rich Clarix showcase data.")
    parser.add_argument("--org-id", default="default_org", help="Target organization ID (default: default_org)")
    parser.add_argument("--skip-users", action="store_true", help="Do not create demo user accounts")
    args = parser.parse_args()

    result = seed_showcase(org_id=args.org_id, skip_users=args.skip_users)
    print("Showcase seeding complete:")
    for table, cnt in result["summary"].items():
        print(f"  {table}: {cnt}")


if __name__ == "__main__":
    main()
