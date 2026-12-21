"""Regression tests for the 2026-12-21 admin UX upgrades:
1. Admin clause list returns current Chinese translation (`translated_text` / `translation_passed`).
2. Whitepaper change detail endpoint (`/changes`) and super-admin confirm-current endpoint (`/confirm-current`).
3. Updates discovery status filter (`?status=pending`) and dismiss endpoint (`/discoveries/{id}/dismiss`).
4. Admin inbox endpoint (`/api/admin/updates/inbox`) with zero jargon and proper RBAC.
"""

from __future__ import annotations

import uuid

from app.core.jargon import contains_engineering_jargon
from app.iam import service as iam_service
from app.iam.models import Role
from app.ingestion.models import Clause, Document, DocumentVersion
from app.knowledge.models import ClauseTranslation
from app.knowledge.whitepaper import CountryWhitepaper
from app.sources.models import SourceSite, Strategy
from app.updates.models import RegulatoryDiscovery
from app.updates.service import now_utc
from tests.conftest import PASSWORD, bearer, login


async def _seed_admin_ux_fixture(session_factory):
    async with session_factory() as s:
        ops = await iam_service.create_user(
            s,
            email="ops-ux@example.com",
            display_name="ops-ux",
            password=PASSWORD,
            role=Role.OPS_ADMIN,
            org_id=None,
        )
        site = SourceSite(
            id=uuid.uuid4(),
            country_code="SG",
            publisher="PDPC Singapore",
            entry_url=f"https://www.pdpc.gov.sg/test-{uuid.uuid4().hex[:8]}",
            language="en",
            document_type="regulation",
            strategy=Strategy.INDEX_PAGE.value,
            enabled=True,
            terms_status="approved",
        )
        s.add(site)
        await s.flush()

        doc = Document(
            id=uuid.uuid4(),
            site_id=site.id,
            country_code="SG",
            source_url=f"https://www.pdpc.gov.sg/law-{uuid.uuid4().hex[:8]}.pdf",
            title="Personal Data Protection Notification 2026",
            title_zh="新加坡个人数据保护通知（2026）",
            language="en",
            document_type="regulation",
            business_topic="personal_data",
            relevance="relevant",
        )
        s.add(doc)
        await s.flush()

        ver = DocumentVersion(
            id=uuid.uuid4(),
            document_id=doc.id,
            version_no=1,
            content_hash=uuid.uuid4().hex * 2,
            archive_path=f"test/{uuid.uuid4().hex}.pdf",
            size_bytes=1234,
            mime_type="application/pdf",
            final_url=doc.source_url,
            state="parsed",
            legal_status="in_force",
            review_status="approved",
            parsed_at=now_utc(),
        )
        s.add(ver)
        await s.flush()

        clause = Clause(
            id=uuid.uuid4(),
            version_id=ver.id,
            ordinal=1,
            clause_number="1",
            original_text="Section 1. This Notification applies to personal data controllers in Singapore.",
            text_hash=uuid.uuid4().hex * 2,
            language="en",
        )
        s.add(clause)
        await s.flush()

        tr = ClauseTranslation(
            id=uuid.uuid4(),
            clause_id=clause.id,
            translated_text="第 1 条 本通知适用于新加坡境内的个人数据控制者。",
            is_current=True,
            quality_check_passed=True,
            review_status="machine_translated",
            engine="deepseek",
            model_name="deepseek-chat",
            prompt_version="v1",
            glossary_hits=[],
            unmatched_terms=[],
            quality_issues=[],
        )
        s.add(tr)

        wp_row = CountryWhitepaper(
            id=uuid.uuid4(),
            country_code="SG",
            version_no=1,
            blocks=[{"type": "title", "text": "新加坡汽车数据合规洞察简报"}],
            source_hash="stale-hash-000",
            tokens=100,
            report={"lib_stamp": "old|old|0:old|0:old|0:old"},
        )
        s.add(wp_row)

        disc = RegulatoryDiscovery(
            id=uuid.uuid4(),
            site_id=site.id,
            country_code="SG",
            source_url=f"https://www.pdpc.gov.sg/pending-{uuid.uuid4().hex[:8]}.pdf",
            title="Unparsed Advisory Notice",
            discovered_at=now_utc(),
            last_seen_at=now_utc(),
        )
        s.add(disc)
        await s.commit()
        return ops.email, ver.id, disc.id


async def test_admin_clauses_include_translation(client, seed, session_factory):
    _, ver_id, _ = await _seed_admin_ux_fixture(session_factory)
    adm_h = bearer(await login(client, "admin", "admin@example.com"))
    res = await client.get(f"/api/admin/versions/{ver_id}/clauses", headers=adm_h)
    assert res.status_code == 200
    rows = res.json()
    assert len(rows) == 1
    assert rows[0]["translated_text"] == "第 1 条 本通知适用于新加坡境内的个人数据控制者。"
    assert rows[0]["translation_passed"] is True


async def test_whitepaper_changes_and_confirm_current_rbac(client, seed, session_factory):
    ops_email, _, _ = await _seed_admin_ux_fixture(session_factory)
    adm_h = bearer(await login(client, "admin", "admin@example.com"))
    ops_h = bearer(await login(client, "admin", ops_email))

    r_diff = await client.get("/api/admin/knowledge/whitepapers/SG/changes", headers=adm_h)
    assert r_diff.status_code == 200
    body = r_diff.json()
    assert body["country_code"] == "SG"
    assert isinstance(body["summary"], str) and body["summary"]
    assert not contains_engineering_jargon(body["summary"])
    assert body["recommended_dims"]

    # Ops admin can read changes, but cannot confirm-current (super admin only)
    r_ops_diff = await client.get("/api/admin/knowledge/whitepapers/SG/changes", headers=ops_h)
    assert r_ops_diff.status_code == 200
    r_ops_confirm = await client.post(
        "/api/admin/knowledge/whitepapers/SG/confirm-current", headers=ops_h
    )
    assert r_ops_confirm.status_code == 403

    r_confirm = await client.post(
        "/api/admin/knowledge/whitepapers/SG/confirm-current", headers=adm_h
    )
    assert r_confirm.status_code == 200
    assert r_confirm.json()["outdated"] is False


async def test_discoveries_filter_dismiss_and_admin_inbox(client, seed, session_factory):
    ops_email, _, disc_id = await _seed_admin_ux_fixture(session_factory)
    adm_h = bearer(await login(client, "admin", "admin@example.com"))
    ops_h = bearer(await login(client, "admin", ops_email))
    usr_h = bearer(await login(client, "user", "a-admin@example.com"))

    # Filter pending works & invalid status returns 422
    r_bad = await client.get("/api/admin/updates/discoveries?status=bogus", headers=adm_h)
    assert r_bad.status_code == 422

    r_pend = await client.get("/api/admin/updates/discoveries?status=pending", headers=adm_h)
    assert r_pend.status_code == 200
    assert str(disc_id) in [x["id"] for x in r_pend.json()["items"]]

    # Admin inbox accessible to platform_admin & ops_admin, blocked for user-side accounts
    r_inbox = await client.get("/api/admin/updates/inbox", headers=adm_h)
    assert r_inbox.status_code == 200
    inbox = r_inbox.json()
    assert inbox["todo_count"] >= 1
    assert any(it["category"] == "intake_pending" for it in inbox["items"])
    for it in inbox["items"]:
        assert not contains_engineering_jargon(it["title"])
        assert not contains_engineering_jargon(it["detail"])

    r_ops_inbox = await client.get("/api/admin/updates/inbox", headers=ops_h)
    assert r_ops_inbox.status_code == 200

    r_usr_inbox = await client.get("/api/admin/updates/inbox", headers=usr_h)
    assert r_usr_inbox.status_code in (401, 403)

    # Dismiss pending discovery -> disappears from pending list cleanly
    r_dis = await client.post(
        f"/api/admin/updates/discoveries/{disc_id}/dismiss",
        json={"reason": "非汽车数据合规相关文件"},
        headers=adm_h,
    )
    assert r_dis.status_code == 200
    assert r_dis.json()["ok"] is True

    r_pend2 = await client.get("/api/admin/updates/discoveries?status=pending", headers=adm_h)
    assert r_pend2.status_code == 200
    assert str(disc_id) not in [x["id"] for x in r_pend2.json()["items"]]
