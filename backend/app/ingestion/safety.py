"""Source integrity holds are append-only proposals, never edits to source/approval records."""

from sqlalchemy import select

from app.ingestion.models import Clause, Document, DocumentVersion
from app.knowledge.models import KnowledgeChangeProposal


def document_available(document_id=Document.id):
    return (
        ~select(KnowledgeChangeProposal.id)
        .where(
            KnowledgeChangeProposal.target_type == "documents",
            KnowledgeChangeProposal.target_id == document_id,
            KnowledgeChangeProposal.status.in_(("pending_review", "approved")),
            KnowledgeChangeProposal.payload["safety_hold"].as_boolean().is_(True),
        )
        .correlate(Document)
        .exists()
    )


async def document_is_held(session, document_id):
    return bool(
        await session.scalar(
            select(KnowledgeChangeProposal.id)
            .where(
                KnowledgeChangeProposal.target_type == "documents",
                KnowledgeChangeProposal.target_id == document_id,
                KnowledgeChangeProposal.status.in_(("pending_review", "approved")),
                KnowledgeChangeProposal.payload["safety_hold"].as_boolean().is_(True),
            )
            .limit(1)
        )
    )


async def holds_for_documents(session, document_ids):
    rows = (
        (
            await session.scalars(
                select(KnowledgeChangeProposal).where(
                    KnowledgeChangeProposal.target_type == "documents",
                    KnowledgeChangeProposal.target_id.in_(document_ids),
                    KnowledgeChangeProposal.status.in_(("pending_review", "approved")),
                    KnowledgeChangeProposal.payload["safety_hold"].as_boolean().is_(True),
                )
            )
        ).all()
        if document_ids
        else []
    )
    return {row.target_id: row.payload for row in rows}


async def held_citation_ids(session, clause_ids):
    if not clause_ids:
        return []
    from app.ingestion.layout_safety import layout_held_clause_ids

    source_held = list(
        (
            await session.scalars(
                select(Clause.id)
                .join(DocumentVersion, Clause.version_id == DocumentVersion.id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(Clause.id.in_(clause_ids), ~document_available())
            )
        ).all()
    )
    return sorted(
        set(source_held) | set(await layout_held_clause_ids(session, clause_ids)), key=str
    )


async def report_held_citation_ids(session, report):
    import json
    import re
    import uuid

    raw = json.dumps(report.dimensions_json or [], ensure_ascii=False)
    ids = {
        uuid.UUID(value)
        for value in re.findall(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", raw)
    }
    return await held_citation_ids(session, ids)


async def cascade_retire_for_inactive_document(
    session,
    document_id,
    *,
    reason: str = "所属法规已调整为范围外或已废止",
) -> dict[str, int]:
    """Cascade-retire active KG edges and admission entries when a document leaves active scope.

    Guarantees zero active KG edges or user-visible admission entries remain anchored to an
    out-of-scope, irrelevant, or repealed document (never deletes immutable audit rows or
    user projects).
    """
    from sqlalchemy import or_, update

    from app.admission.models import AdmissionEntry
    from app.ingestion.quality_card import clear_cards_cache
    from app.knowledge.models import KgEdge, KgNode

    clause_ids = list(
        (
            await session.scalars(
                select(Clause.id)
                .join(DocumentVersion, Clause.version_id == DocumentVersion.id)
                .where(DocumentVersion.document_id == document_id)
            )
        ).all()
    )
    node_ids = list(
        (
            await session.scalars(
                select(KgNode.id).where(KgNode.document_id == document_id)
            )
        ).all()
    )

    edge_conds = []
    if clause_ids:
        edge_conds.append(KgEdge.evidence_clause_id.in_(clause_ids))
    if node_ids:
        edge_conds.append(KgEdge.source_node_id.in_(node_ids))
        edge_conds.append(KgEdge.target_node_id.in_(node_ids))

    retired_edge_ids: list = []
    if edge_conds:
        res_e = await session.execute(
            update(KgEdge)
            .where(
                KgEdge.review_status.in_(("approved", "pending_review")),
                or_(*edge_conds),
            )
            .values(review_status="superseded")
            .returning(KgEdge.id)
        )
        retired_edge_ids = list(res_e.scalars().all())
    retired_edges = len(retired_edge_ids)

    adm_conds = []
    if clause_ids:
        adm_conds.append(AdmissionEntry.evidence_clause_id.in_(clause_ids))
    if retired_edge_ids:
        adm_conds.append(AdmissionEntry.edge_id.in_(retired_edge_ids))

    retired_adm = 0
    if adm_conds:
        res_a = await session.execute(
            update(AdmissionEntry)
            .where(
                or_(*adm_conds),
                AdmissionEntry.review_status != "out_of_scope",
            )
            .values(review_status="out_of_scope")
        )
        retired_adm = int(res_a.rowcount or 0)

    if retired_edges or retired_adm:
        clear_cards_cache()
    return {"retired_edges": retired_edges, "retired_admission": retired_adm}
