"""Regression tests for 2026-12-19 QA audit fixes:
1. Admin knowledge countries cache (_ADMIN_COUNTRIES_CACHE) hit & instant invalidation.
2. Scoped active_edge_filters(country_code=..., version_id=..., version_ids=...) exact parity
   with unscoped active_edge_filters() across user regulation detail & reader_relations.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.ingestion.models import Clause, Document, DocumentVersion
from app.knowledge import cache_sync
from app.knowledge import router as k_router
from app.knowledge.graph_evidence import active_edge_filters
from app.knowledge.models import KgEdge, KgNode
from app.knowledge.user_relations import reader_relations
from app.sources.models import SourceSite
from tests.conftest import bearer, login


async def test_admin_knowledge_countries_uses_cache_and_clears_on_invalidation(
    client, seed, monkeypatch
):
    tok = await login(client, "admin", "admin@example.com")
    calls = 0
    real_build = k_router._build_admin_knowledge_countries

    async def counted_build(session):
        nonlocal calls
        calls += 1
        return await real_build(session)

    k_router._ADMIN_COUNTRIES_CACHE.clear()
    monkeypatch.setattr(k_router, "_build_admin_knowledge_countries", counted_build)
    monkeypatch.setattr(cache_sync, "keeper_active", True)

    r1 = await client.get("/api/admin/knowledge/countries", headers=bearer(tok))
    assert r1.status_code == 200, r1.text
    assert calls == 1

    # Second call with keeper_active=True must hit _ADMIN_COUNTRIES_CACHE without rebuilding
    r2 = await client.get("/api/admin/knowledge/countries", headers=bearer(tok))
    assert r2.status_code == 200, r2.text
    assert r2.json() == r1.json()
    assert calls == 1

    # Cache invalidation via clear_user_caches() must force a fresh rebuild immediately
    cache_sync.clear_user_caches()
    assert k_router._ADMIN_COUNTRIES_CACHE == {}
    r3 = await client.get("/api/admin/knowledge/countries", headers=bearer(tok))
    assert r3.status_code == 200, r3.text
    assert calls == 2


async def test_scoped_active_edge_filters_match_unscoped_for_version_and_reader(
    session_factory, seed
):
    from app.core.rls import system_scope

    with system_scope("test-perf-1219"):
        async with session_factory() as db_session:
            site = SourceSite(
                country_code="SG",
                publisher="SG Test Agency",
                language="en",
                document_type="LAW",
                entry_url="https://example.gov.sg/perf-qa",
            )
            db_session.add(site)
            await db_session.flush()

            doc = Document(
                site_id=site.id,
                country_code="SG",
                title="Test Automotive Data Act",
                title_zh="测试汽车数据法",
                document_type="LAW",
                language="en",
                source_url="https://example.gov.sg/perf-qa/act",
                relevance="relevant",
            )
            db_session.add(doc)
            await db_session.flush()

            ver = DocumentVersion(
                document_id=doc.id,
                version_no=1,
                content_hash=uuid.uuid4().hex * 2,
                archive_path="test/perf_qa.pdf",
                size_bytes=1024,
                mime_type="application/pdf",
                final_url="https://example.gov.sg/perf-qa/act",
                state="parsed",
                legal_status="in_force",
                review_status="approved",
            )
            db_session.add(ver)
            await db_session.flush()

            quote = "An organization shall protect connected vehicle telemetry data."
            clause = Clause(
                version_id=ver.id,
                ordinal=1,
                clause_number="Section 1",
                original_text=f"Section 1. {quote}",
                text_hash=uuid.uuid4().hex * 2,
                language="en",
                page_start=1,
                page_end=1,
                needs_review=False,
            )
            db_session.add(clause)
            await db_session.flush()

            n_law = KgNode(
                country_code="SG",
                node_type="INSTRUMENT",
                node_key="inst-perf-qa",
                name_zh="测试汽车数据法",
                name_orig="Test Automotive Data Act",
                document_id=doc.id,
                evidence_clause_id=clause.id,
                review_status="approved",
            )
            n_obl = KgNode(
                country_code="SG",
                node_type="OBLIGATION",
                node_key="obl-perf-qa",
                name_zh="保护网联汽车遥测数据安全",
                name_orig="Protect connected vehicle telemetry data",
                evidence_clause_id=clause.id,
                review_status="approved",
            )
            db_session.add_all([n_law, n_obl])
            await db_session.flush()

            edge = KgEdge(
                country_code="SG",
                source_node_id=n_law.id,
                target_node_id=n_obl.id,
                relation_type="REQUIRES",
                evidence_clause_id=clause.id,
                evidence_quote=quote,
                is_structural=False,
                judge_verdict="yes",
                extractor_model="deepseek-chat",
                review_status="approved",
            )
            db_session.add(edge)
            await db_session.commit()

            unscoped_ids = set(
                (await db_session.scalars(select(KgEdge.id).where(*active_edge_filters()))).all()
            )
            scoped_cc_ids = set(
                (
                    await db_session.scalars(
                        select(KgEdge.id).where(*active_edge_filters(country_code="SG"))
                    )
                ).all()
            )
            scoped_ver_ids = set(
                (
                    await db_session.scalars(
                        select(KgEdge.id).where(
                            *active_edge_filters(country_code="SG", version_id=ver.id)
                        )
                    )
                ).all()
            )
            scoped_list_ids = set(
                (
                    await db_session.scalars(
                        select(KgEdge.id).where(*active_edge_filters(version_ids=[ver.id]))
                    )
                ).all()
            )

            assert edge.id in unscoped_ids
            assert edge.id in scoped_cc_ids
            assert scoped_ver_ids == {edge.id}
            assert scoped_list_ids == {edge.id}

            rels = await reader_relations(db_session, doc.id, ver.id, 0, 10)
            assert rels.total == 1
            assert len(rels.relations) == 1
            assert rels.relations[0].id == edge.id
