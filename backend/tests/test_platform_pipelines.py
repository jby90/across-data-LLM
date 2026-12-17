# ruff: noqa: E501
"""Regression tests for GET /api/admin/agent-studio/pipelines (5 core platform workflows)."""

from __future__ import annotations

import re
from datetime import date

from app.iam import service as iam_service
from app.iam.models import Role
from app.knowledge.whitepaper import CountryWhitepaper
from app.opinion.models import OpinionItem

from .conftest import PASSWORD, bearer, login

ENDPOINT = "/api/admin/agent-studio/pipelines"
JARGON_RE = re.compile(
    r"\b(?:LLM|JSON|UUID|OCR|RAG|Pydantic|SQLAlchemy|Traceback|MCP|SSE|API|Token|Swap|Docker)\b",
    re.IGNORECASE,
)


def _collect_visible_strings(payload: dict) -> list[str]:
    texts: list[str] = []
    for pipe in payload.get("pipelines") or []:
        for k in ("name", "short_name", "badge", "description", "summary_line", "jump_label"):
            v = pipe.get(k)
            if isinstance(v, str) and v:
                texts.append(v)
        for node in pipe.get("nodes") or []:
            for k in (
                "title",
                "subtitle",
                "category_label",
                "responsibility_desc",
                "status_label",
                "metric_text",
                "lock_reason",
            ):
                v = node.get(k)
                if isinstance(v, str) and v:
                    texts.append(v)
            for io_list in (node.get("input_variables") or [], node.get("output_variables") or []):
                for item in io_list:
                    if isinstance(item, dict) and isinstance(item.get("desc"), str):
                        texts.append(item["desc"])
        for edge in pipe.get("edges") or []:
            for k in ("label", "condition_desc"):
                v = edge.get(k)
                if isinstance(v, str) and v:
                    texts.append(v)
        for run in pipe.get("recent_runs") or []:
            for k in ("title", "status", "summary"):
                v = run.get(k)
                if isinstance(v, str) and v:
                    texts.append(v)
    return texts


async def test_platform_pipelines_cold_start_topology_rbac_and_zero_jargon(
    client, seed, session_factory
):
    # Create an ops_admin user to verify strict platform_admin-only RBAC
    async with session_factory() as s:
        await iam_service.create_user(
            s,
            email="ops-pipes@example.com",
            display_name="运维管理员",
            password=PASSWORD,
            role=Role.OPS_ADMIN,
            org_id=None,
        )
        await s.commit()

    # 1. RBAC: unauth -> 401; enterprise user-portal token -> 401; ops_admin -> 403
    assert (await client.get(ENDPOINT)).status_code == 401
    user_hdr = bearer(await login(client, "user", "a-member@example.com"))
    ops_hdr = bearer(await login(client, "admin", "ops-pipes@example.com"))
    sup_hdr = bearer(await login(client, "admin", "admin@example.com"))
    assert (await client.get(ENDPOINT, headers=user_hdr)).status_code == 401
    assert (await client.get(ENDPOINT, headers=ops_hdr)).status_code == 403

    # 2. Empty DB cold-start -> 200 with all 5 workflows and valid topology
    r = await client.get(ENDPOINT, headers=sup_hdr)
    assert r.status_code == 200
    data = r.json()
    assert data["total_pipelines"] == 5
    keys = [p["key"] for p in data["pipelines"]]
    assert keys == [
        "compliance_assessment",
        "regulation_ingestion",
        "translation_kg",
        "briefing_documents",
        "monitoring_opinion",
    ]

    valid_routes = {"/sites", "/knowledge-graph", "/whitepapers", "/opinion"}
    for pipe in data["pipelines"]:
        if pipe["key"] == "compliance_assessment":
            assert pipe["is_interactive_assessment"] is True
            continue
        assert pipe["is_interactive_assessment"] is False
        assert pipe["jump_route"] in valid_routes
        assert len(pipe["nodes"]) >= 5
        assert len(pipe["edges"]) >= 5
        node_ids = {n["node_id"] for n in pipe["nodes"]}
        assert len(node_ids) == len(pipe["nodes"])
        for edge in pipe["edges"]:
            assert edge["source_node_id"] in node_ids
            assert edge["target_node_id"] in node_ids
            assert edge["source_node_id"] != edge["target_node_id"]

    # 3. Zero engineering jargon across every visible string
    for txt in _collect_visible_strings(data):
        assert not JARGON_RE.search(txt), f"Engineering jargon leaked in pipeline text: {txt}"

    # 4. Live DB reflection + resilience to empty CountryWhitepaper.report JSONB
    async with session_factory() as s:
        s.add(
            OpinionItem(
                title="某部门发布车联网数据安全执法通报",
                url="https://example.gov.cn/notice-1",
                publisher="国家互联网信息办公室",
                kind="regulator",
                published_on=date(2026, 12, 16),
                body="依法依规开展汽车数据安全评估，涉及重要数据合规红线。",
                level="high",
                content_hash="pipes_test_hash_001",
            )
        )
        s.add(
            CountryWhitepaper(
                country_code="CL",
                version_no=1,
                blocks=[{"type": "p", "text": "智利汽车数据合规简报测试段落"}],
                source_hash="a" * 64,
                tokens=0,
                report={},
            )
        )
        await s.commit()

    r2 = await client.get(ENDPOINT, headers=sup_hdr)
    assert r2.status_code == 200
    data2 = r2.json()
    by_key = {p["key"]: p for p in data2["pipelines"]}
    assert by_key["monitoring_opinion"]["badge"] == "1 条舆情"
    assert len(by_key["monitoring_opinion"]["recent_runs"]) == 1
    assert by_key["monitoring_opinion"]["recent_runs"][0]["status"] == "高风险"
    assert by_key["briefing_documents"]["badge"] == "1 份简报"
    assert len(by_key["briefing_documents"]["recent_runs"]) == 1
    assert "智利" in by_key["briefing_documents"]["recent_runs"][0]["title"]
    for txt in _collect_visible_strings(data2):
        assert not JARGON_RE.search(txt), f"Engineering jargon leaked in live text: {txt}"
