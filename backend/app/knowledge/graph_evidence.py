"""Shared active-edge eligibility and evidence-backed display attributes."""

from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import aliased

from app.ingestion.models import NOT_CITABLE_STATUSES, Clause, Document, DocumentVersion
from app.ingestion.safety import document_available
from app.knowledge.models import KgEdge, KnowledgeChangeProposal
from app.updates.source_state import latest_observations_query


def active_edge_filters(
    *,
    country_code: str | None = None,
    country_codes: list[str] | tuple[str, ...] | None = None,
    version_id=None,
    version_ids=None,
    check_quote_in_sql: bool = True,
):
    """Set-based active-edge filters using MATERIALIZED CTEs (5x–130x faster)."""
    latest_obs = latest_observations_query().cte("ge_latest_obs").prefix_with("MATERIALIZED")
    latest_parsed = (
        select(
            DocumentVersion.document_id.label("document_id"),
            func.max(DocumentVersion.version_no).label("max_vno"),
        )
        .where(
            DocumentVersion.state == "parsed",
            DocumentVersion.legal_status != "draft",
            DocumentVersion.review_status != "rejected",
        )
        .group_by(DocumentVersion.document_id)
        .cte("ge_latest_parsed")
        .prefix_with("MATERIALIZED")
    )
    if country_code:
        doc_scope = [Document.country_code == country_code]
    elif country_codes:
        doc_scope = [Document.country_code.in_(country_codes)]
    else:
        doc_scope = []
    if version_id is not None:
        doc_scope.append(DocumentVersion.id == version_id)
    elif version_ids:
        doc_scope.append(DocumentVersion.id.in_(version_ids))
    eligible_versions = (
        select(
            DocumentVersion.id.label("version_id"),
            Document.relevance.label("relevance"),
        )
        .join(Document, Document.id == DocumentVersion.document_id)
        .outerjoin(latest_obs, latest_obs.c.document_id == Document.id)
        .outerjoin(latest_parsed, latest_parsed.c.document_id == Document.id)
        .where(
            *doc_scope,
            document_available(),
            DocumentVersion.state == "parsed",
            DocumentVersion.legal_status.notin_(NOT_CITABLE_STATUSES),
            DocumentVersion.review_status != "rejected",
            Document.relevance != "irrelevant",
            or_(
                DocumentVersion.id == latest_obs.c.version_id,
                and_(
                    latest_obs.c.version_id.is_(None),
                    DocumentVersion.version_no == latest_parsed.c.max_vno,
                ),
            ),
        )
        .cte("ge_eligible_versions")
        .prefix_with("MATERIALIZED")
    )
    rev = KnowledgeChangeProposal.payload["source_parse_revision"]
    held_pages = (
        select(
            KnowledgeChangeProposal.target_id.label("target_id"),
            rev["version_id"].as_string().label("ver_id_txt"),
            rev["page_number"].as_integer().label("page_no"),
        )
        .where(
            KnowledgeChangeProposal.target_type == "clauses",
            KnowledgeChangeProposal.status.in_(("pending_review", "approved")),
            rev["scope"].as_string() == "whole_source_page",
        )
        .cte("ge_held_pages")
        .prefix_with("MATERIALIZED")
    )
    page_not_held = (
        ~select(held_pages.c.target_id)
        .where(
            or_(
                held_pages.c.target_id == Clause.id,
                and_(
                    held_pages.c.ver_id_txt == cast(Clause.version_id, String),
                    held_pages.c.page_no >= Clause.page_start,
                    held_pages.c.page_no <= Clause.page_end,
                ),
            )
        )
        .correlate(Clause)
        .exists()
    )

    e2 = aliased(KgEdge)
    e2_conds = [
        e2.review_status.in_(("approved", "pending_review")),
        func.coalesce(e2.verify_state, "") != "retired",
        e2.extractor_model != "kg-rule-extractor-v1",
        or_(e2.is_structural.is_(True), e2.judge_verdict == "yes"),
        page_not_held,
        or_(
            e2.is_structural.is_(True),
            eligible_versions.c.relevance.in_(("relevant", "related")),
        ),
    ]
    if country_code:
        e2_conds.append(e2.country_code == country_code)
    elif country_codes:
        e2_conds.append(e2.country_code.in_(country_codes))
    if version_id is not None:
        e2_conds.append(Clause.version_id == version_id)
    elif version_ids:
        e2_conds.append(Clause.version_id.in_(version_ids))
    if check_quote_in_sql:
        e2_conds.append(
            or_(
                e2.is_structural.is_(True),
                and_(
                    e2.evidence_quote != "",
                    func.strpos(Clause.original_text, e2.evidence_quote) > 0,
                ),
            )
        )
    else:
        e2_conds.append(or_(e2.is_structural.is_(True), e2.evidence_quote != ""))

    valid_edge_ids = (
        select(e2.id)
        .join(Clause, Clause.id == e2.evidence_clause_id)
        .join(eligible_versions, eligible_versions.c.version_id == Clause.version_id)
        .where(*e2_conds)
    )
    return (
        KgEdge.review_status.in_(("approved", "pending_review")),
        func.coalesce(KgEdge.verify_state, "") != "retired",
        KgEdge.extractor_model != "kg-rule-extractor-v1",
        or_(KgEdge.is_structural.is_(True), KgEdge.judge_verdict == "yes"),
        or_(
            and_(KgEdge.evidence_clause_id.is_(None), KgEdge.is_structural.is_(True)),
            KgEdge.id.in_(valid_edge_ids),
        ),
    )


def evidence_attributes(edges, node_by_id, clause_map, *, node_id=None):
    """Only show actual current target labels; no guessed amounts, periods or legal conclusions.

    clause_map is id -> (number, document title, original). Callers must fetch actual source text.
    Returned provenance is suitable for a reviewer to navigate back to the original.
    """
    values, provenance = {}, {}
    dimensions = {
        "RESTRICTS_CROSS_BORDER": "cross_border_condition",
        "REQUIRES_ADMISSION": "admission_checklist",
        "PENALIZES": "penalty_amount",
        "APPLIES_TO_SCENARIO": "applicable_industry",
    }
    for edge in edges:
        if edge.is_structural or edge.judge_verdict != "yes":
            continue
        if edge.review_status not in ("approved", "pending_review"):
            continue
        if node_id is not None and node_id not in (edge.source_node_id, edge.target_node_id):
            continue
        target = node_by_id.get(edge.target_node_id)
        source = node_by_id.get(edge.source_node_id)
        clause = clause_map.get(edge.evidence_clause_id)
        if (
            not target
            or not source
            or not clause
            or not edge.evidence_quote
            or edge.evidence_quote not in clause[2]
        ):
            continue
        keys = []
        if target.node_type == "DATA_CATEGORY":
            keys.append("data_scope")
        if edge.relation_type in dimensions:
            key = dimensions[edge.relation_type]
            # “适用场景”边的目标可能是数据类型（个人数据），那是数据范围，不是适用行业
            if not (key == "applicable_industry" and target.node_type == "DATA_CATEGORY"):
                keys.append(key)
        if edge.relation_type == "REQUIRES_ADMISSION":
            keys.append("authorization_requirement")
        if edge.relation_type == "REQUIRES" and any(
            word in target.name_zh for word in ("留存", "保留期限")
        ):
            keys.append("retention_period")
        for key in keys:
            label = "已复核关联：" if edge.review_status == "approved" else "待人工复核关联："
            values.setdefault(key, []).append(label + target.name_zh)
            provenance.setdefault(key, []).append(
                {
                    "edge_id": str(edge.id),
                    "clause_id": str(edge.evidence_clause_id),
                    "clause_number": clause[0],
                    "document_title": clause[1],
                    "evidence_quote": edge.evidence_quote,
                    "review_status": edge.review_status,
                }
            )
    return {key: "；".join(dict.fromkeys(texts)) for key, texts in values.items()}, provenance


_ONTOLOGY_KEY = {"admission_materials": "admission_checklist"}


def ontology_attributes(
    node_attributes: dict | None, clause_info: tuple | None
) -> tuple[dict, dict]:
    """Attributes read from the node's own evidence clause (``attributes.ontology``).

    Each carries the sentence of the clause it rests on; one is shown only when that sentence is
    found in the clause text we hold, so a stale or edited value cannot be displayed as if
    it were in the source. ``clause_info`` is ``(number, document title, original text)``."""
    stored = (node_attributes or {}).get("ontology")
    if not isinstance(stored, dict) or not clause_info:
        return {}, {}
    source = " ".join((clause_info[2] or "").split())
    values: dict[str, str] = {}
    provenance: dict[str, list[dict]] = {}
    for name, item in stored.items():
        quote = " ".join(str((item or {}).get("quote", "")).split())
        value = str((item or {}).get("value", "")).strip()
        if not value or not quote or quote not in source:
            continue
        key = _ONTOLOGY_KEY.get(name, name)
        values[key] = value
        provenance[key] = [
            {
                "clause_number": clause_info[0],
                "document_title": clause_info[1],
                "evidence_quote": quote,
                "review_status": "text_extract",
            }
        ]
    return values, provenance
