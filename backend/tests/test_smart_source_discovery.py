"""智能发现官方来源、联网探活试采预览与四大板块覆盖矩阵回归与安全测试。"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from app.analysis.llm import LlmResult
from app.core.jargon import contains_engineering_jargon
from app.iam import service as iam_service
from app.iam.models import Role
from app.ingestion.discovery import extract_links
from app.ingestion.models import Document
from app.sources import discover as discover_mod
from app.sources.models import SourceSite

from .conftest import PASSWORD, bearer, login
from .helpers import make_fetcher


async def _admin_headers(client):
    return bearer(await login(client, "admin", "admin@example.com"))


def test_extract_links_supports_extensionless_html_when_enabled():
    html = """
    <html><body>
      <main id="laws">
        <a href="/acts/telecom-act-2024">Telecommunications Act 2024</a>
        <a href="/files/road-rules.pdf">Road Traffic Rules</a>
        <a href="/static/app.js">Script</a>
        <a href="/">Home</a>
      </main>
    </body></html>
    """
    # 默认行为保持向后兼容：仅匹配 .pdf
    default_links = extract_links(html, "https://regulator.gov.example/laws")
    assert [c.url for c in default_links] == ["https://regulator.gov.example/files/road-rules.pdf"]

    # 开启 allow_extensionless_html 后支持无扩展名官方法规详情页，同时过滤根路径与静态资源
    extless_links = extract_links(
        html,
        "https://regulator.gov.example/laws",
        selector="#laws a[href]",
        extensions=[".pdf", ".html"],
        allow_extensionless_html=True,
    )
    assert [c.url for c in extless_links] == [
        "https://regulator.gov.example/acts/telecom-act-2024",
        "https://regulator.gov.example/files/road-rules.pdf",
    ]


async def test_coverage_matrix_empty_db_and_invalid_code(client, seed):
    h = await _admin_headers(client)
    r = await client.get("/api/admin/sites/coverage-matrix", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["total_countries"] == 0
    assert body["fully_covered_countries"] == 0
    assert body["gap_countries"] == 0
    assert body["rows"] == []

    bad = await client.get("/api/admin/sites/coverage-matrix?country_code=123", headers=h)
    assert bad.status_code == 422


async def test_coverage_matrix_identifies_domain_gaps_accurately(client, seed, session_factory):
    h = await _admin_headers(client)
    # 模拟某国只有网络安全站点 + 个人数据法规，缺电信与道路交通
    async with session_factory() as db_session:
        site = SourceSite(
            country_code="SA",
            publisher="沙特国家网络安全局（NCA）",
            language="ar",
            document_type="REGULATION",
            entry_url="https://nca.gov.sa/legislation",
            strategy="INDEX_PAGE",
            config={"regulatory_domains": ["cybersecurity"]},
            enabled=True,
            terms_status="approved",
            terms_approval_scope="production",
        )
        db_session.add(site)
        await db_session.flush()
        db_session.add_all(
            [
                Document(
                    site_id=site.id,
                    country_code="SA",
                    title="Personal Data Protection Law",
                    title_zh="沙特个人数据保护法",
                    document_type="LAW",
                    language="ar",
                    source_url="https://sdaia.gov.sa/pdpl.pdf",
                    business_topic="personal_data",
                    business_weight="core",
                ),
                Document(
                    site_id=site.id,
                    country_code="SA",
                    title="Essential Cybersecurity Controls",
                    title_zh="关键网络安全控制规范",
                    document_type="REGULATION",
                    language="ar",
                    source_url="https://nca.gov.sa/ecc.pdf",
                    business_topic="cybersecurity",
                    business_weight="core",
                ),
            ]
        )
        await db_session.commit()

    r = await client.get("/api/admin/sites/coverage-matrix?country_code=SA", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["total_countries"] == 1
    assert body["gap_countries"] == 1
    row = body["rows"][0]
    assert row["country_code"] == "SA"
    assert row["domains"]["cybersecurity"]["status"] == "covered"
    assert row["domains"]["personal_data"]["status"] == "docs_only"
    assert row["domains"]["telecom"]["status"] == "missing"
    assert row["domains"]["vehicle"]["status"] == "missing"
    assert set(row["missing_domains"]) == {"telecom", "vehicle"}


async def test_smart_discovery_rbac_and_ssrf_guards(client, seed, session_factory):
    async with session_factory() as s:
        await iam_service.create_user(
            s,
            email="a-viewer@example.com",
            display_name="viewer",
            password=PASSWORD,
            role=Role.VIEWER,
            org_id=seed["org_a"].id,
        )
    member_h = bearer(await login(client, "user", "a-member@example.com"))
    viewer_h = bearer(await login(client, "user", "a-viewer@example.com"))

    for headers in ({}, member_h, viewer_h):
        allowed_codes = (401,) if not headers else (401, 403)
        r1 = await client.get("/api/admin/sites/coverage-matrix", headers=headers)
        r2 = await client.post(
            "/api/admin/sites/probe-preview",
            headers=headers,
            json={"entry_url": "https://example.gov/laws"},
        )
        r3 = await client.post(
            "/api/admin/sites/smart-discover",
            headers=headers,
            json={"country": "CL", "probe_live": False},
        )
        r4 = await client.post(
            "/api/admin/sites/smart-apply",
            headers=headers,
            json={
                "country_code": "CL",
                "terms_confirmed": True,
                "terms_note": "确认",
                "items": [
                    {
                        "publisher": "Test",
                        "language": "es",
                        "document_type": "LAW",
                        "entry_url": "https://www.bcn.cl/leychile",
                    }
                ],
            },
        )
        assert r1.status_code in allowed_codes
        assert r2.status_code in allowed_codes
        assert r3.status_code in allowed_codes
        assert r4.status_code in allowed_codes

    admin_h = await _admin_headers(client)
    # SSRF / NUL / 非法国名必须返回 422，零 500
    for bad_url in ("http://127.0.0.1/admin", "http://169.254.169.254/latest", "ftp://gov.example/a"):
        r = await client.post(
            "/api/admin/sites/probe-preview",
            headers=admin_h,
            json={"entry_url": bad_url},
        )
        assert r.status_code == 422

    r_nul = await client.post(
        "/api/admin/sites/smart-discover",
        headers=admin_h,
        json={"country": "CL\x00", "probe_live": False},
    )
    assert r_nul.status_code == 422


async def test_probe_preview_handles_index_robots_and_waf_cleanly():
    # 1. 可连通目录页 + 无扩展名法规详情页
    def handler_ok(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="""
            <html><head><title>National Telecom Laws</title></head>
            <body>
              <main>
                <a href="/laws/telecom-act-2025">Telecommunications Act 2025</a>
                <a href="/docs/radio-regulation.pdf">Radio Equipment Regulation</a>
              </main>
            </body></html>
            """,
        )

    fetcher_ok = make_fetcher(handler_ok)
    out_ok, raw = await discover_mod.probe_and_preview_url(
        fetcher_ok,
        "https://telecom.gov.example/legislation",
        auto_suggest=True,
    )
    assert out_ok.probe_status == "reachable_index"
    assert out_ok.recommended_manual_mode is False
    assert out_ok.total_matched_links >= 1
    assert raw is not None
    assert not contains_engineering_jargon(out_ok.probe_summary)

    # 2. robots.txt 禁止抓取 -> 自动建议 30 天人工核查，绝不绕过
    def handler_robots_disallow(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        pytest.fail("不应在 robots 禁止后继续抓取正文")

    fetcher_disallow = make_fetcher(handler_robots_disallow)
    out_rob, _ = await discover_mod.probe_and_preview_url(
        fetcher_disallow,
        "https://restricted.gov.example/laws",
        auto_suggest=True,
    )
    assert out_rob.probe_status == "manual_recommended"
    assert out_rob.recommended_manual_mode is True
    assert not contains_engineering_jargon(out_rob.probe_summary)

    # 3. 遭遇防爬人机验证页 -> 自动建议 30 天人工核查
    def handler_waf(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><head><title>Just a moment...</title></head><body>cf-browser-verification</body></html>",
        )

    fetcher_waf = make_fetcher(handler_waf)
    out_waf, _ = await discover_mod.probe_and_preview_url(
        fetcher_waf,
        "https://waf.gov.example/laws",
        auto_suggest=True,
    )
    assert out_waf.probe_status == "manual_recommended"
    assert out_waf.recommended_manual_mode is True
    assert not contains_engineering_jargon(out_waf.probe_summary)


async def test_smart_discover_and_apply_end_to_end_new_country_and_manual_fallback(
    client, seed, session_factory, monkeypatch
):
    admin_h = await _admin_headers(client)

    async def fake_llm(messages, **kwargs):
        purpose = kwargs.get("purpose", "")
        if purpose == "source_discovery":
            return LlmResult(
                data={
                    "sources": [
                        {
                            "domain": "telecom",
                            "regulatory_domains": ["telecom"],
                            "publisher_zh": "智利电信副部（SUBTEL）",
                            "publisher_orig": "Subsecretaría de Telecomunicaciones",
                            "entry_url": "https://www.subtel.gob.cl/normativa",
                            "language": "es",
                            "document_type": "LAW",
                            "keywords": ["telecomunicaciones", "ley"],
                            "expected_core_laws": ["一般电信法（Ley General de Telecomunicaciones）"],
                            "rationale_zh": "主管智利车联网通信与无线电设备准入",
                        },
                        {
                            "domain": "personal_data",
                            "regulatory_domains": ["personal_data"],
                            "publisher_zh": "第三方律所指南",
                            "entry_url": "https://www.dlapiperdataprotection.com/chile",
                            "language": "en",
                            "document_type": "GUIDANCE",
                            "keywords": ["privacy"],
                            "rationale_zh": "商业第三方汇总，应被拦截",
                        },
                    ],
                    "expected_laws": [
                        {
                            "domain": "telecom",
                            "law_name_zh": "智利一般电信法",
                            "law_name_orig": "Ley General de Telecomunicaciones",
                            "authority_zh": "智利电信副部（SUBTEL）",
                        }
                    ],
                },
                prompt_tokens=200,
                completion_tokens=180,
                duration_ms=120,
                model="mock",
            )
        return LlmResult(
            data={
                "configs": [
                    {
                        "index": 0,
                        "strategy": "INDEX_PAGE",
                        "recommend_manual": False,
                        "link_selector": "#normas a[href]",
                        "extensions": [".pdf"],
                        "allow_extensionless_html": False,
                        "keywords": ["ley"],
                        "reason_zh": "页面直接提供官方 PDF 法规文件列表",
                    }
                ]
            },
            prompt_tokens=150,
            completion_tokens=90,
            duration_ms=80,
            model="mock",
        )

    def fake_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="""
            <html><head><title>SUBTEL Normativa</title></head>
            <body><div id="normas">
              <a href="/docs/ley-18168-telecomunicaciones.pdf">Ley 18.168 General de Telecomunicaciones</a>
              <a href="/docs/decreto-homologacion.pdf">Decreto Homologación Radio</a>
            </div></body></html>
            """,
        )

    monkeypatch.setattr(discover_mod, "call_llm_json", fake_llm)
    monkeypatch.setattr(
        discover_mod,
        "build_probe_fetcher",
        lambda client, fallback=None: make_fetcher(fake_handler),
    )

    # 1. 对尚未建档的新国家“智利”（第 47+ 国泛化验证）执行智能发现：零写库
    r_disc = await client.post(
        "/api/admin/sites/smart-discover",
        headers=admin_h,
        json={"country": "智利", "probe_live": True},
    )
    assert r_disc.status_code == 200, r_disc.text
    disc = r_disc.json()
    assert disc["country_code"] == "CL"
    assert disc["country_name_zh"] == "智利"
    assert not contains_engineering_jargon(disc["notice"])

    by_url = {c["entry_url"]: c for c in disc["candidates"]}
    subtel = by_url["https://www.subtel.gob.cl/normativa"]
    assert subtel["probe_status"] == "reachable_index"
    assert subtel["selected_by_default"] is True
    assert subtel["config"]["link_selector"] == "#normas a[href]"
    assert len(subtel["preview_links"]) == 1
    assert "ley-18168" in subtel["preview_links"][0]["url"]
    assert not contains_engineering_jargon(subtel["probe_summary"])

    blocked = by_url["https://www.dlapiperdataprotection.com/chile"]
    assert blocked["probe_status"] == "rejected_non_official"
    assert blocked["selected_by_default"] is False

    # 确认 smart-discover 阶段零写库
    async with session_factory() as db_session:
        cnt_before = len((await db_session.scalars(select(SourceSite))).all())
    assert cnt_before == 0

    # 2. 未勾选条款确认却尝试立即启用 -> 409 阻断
    r_block = await client.post(
        "/api/admin/sites/smart-apply",
        headers=admin_h,
        json={
            "country_code": "CL",
            "country_name_zh": "智利",
            "terms_confirmed": False,
            "enable_immediately": True,
            "items": [
                {
                    "publisher": subtel["publisher"],
                    "language": "es",
                    "document_type": "LAW",
                    "entry_url": subtel["entry_url"],
                    "strategy": "INDEX_PAGE",
                    "config": subtel["config"],
                }
            ],
        },
    )
    assert r_block.status_code == 409

    # 3. 管理员确认条款后批量入库（同时混入非官方域名，验证二次兜底拦截）
    r_apply = await client.post(
        "/api/admin/sites/smart-apply",
        headers=admin_h,
        json={
            "country_code": "CL",
            "country_name_zh": "智利",
            "country_name_orig": "Republic of Chile",
            "terms_confirmed": True,
            "terms_note": "管理员复核 SUBTEL 官网并确认条款合规",
            "enable_immediately": True,
            "items": [
                {
                    "publisher": subtel["publisher"],
                    "language": "es",
                    "document_type": "LAW",
                    "entry_url": subtel["entry_url"],
                    "strategy": "INDEX_PAGE",
                    "config": subtel["config"],
                    "manual_check_mode": False,
                },
                {
                    "publisher": "第三方律所",
                    "language": "en",
                    "document_type": "GUIDANCE",
                    "entry_url": "https://www.dlapiperdataprotection.com/chile",
                    "strategy": "DIRECT",
                },
            ],
        },
    )
    assert r_apply.status_code == 201, r_apply.text
    applied = r_apply.json()
    assert len(applied["created"]) == 1
    assert len(applied["skipped"]) == 1
    created_site = applied["created"][0]
    assert created_site["country_code"] == "CL"
    assert created_site["terms_status"] == "approved"
    assert created_site["terms_approval_scope"] == "production"
    assert created_site["enabled"] is True
    assert created_site["can_crawl"] is True

    # 4. 重复提交同一官方入口保持幂等跳过，零 500
    r_dup = await client.post(
        "/api/admin/sites/smart-apply",
        headers=admin_h,
        json={
            "country_code": "CL",
            "terms_confirmed": True,
            "terms_note": "重复测试",
            "enable_immediately": True,
            "items": [
                {
                    "publisher": subtel["publisher"],
                    "language": "es",
                    "document_type": "LAW",
                    "entry_url": subtel["entry_url"],
                    "strategy": "INDEX_PAGE",
                    "config": subtel["config"],
                }
            ],
        },
    )
    assert r_dup.status_code == 201
    assert len(r_dup.json()["created"]) == 0
    assert len(r_dup.json()["skipped"]) == 1

    # 5. 验证传统手动新增官方站点兜底渠道依然 100% 正常工作
    r_manual = await client.post(
        "/api/admin/sites",
        headers=admin_h,
        json={
            "country_code": "CL",
            "publisher": "智利交通与电信部（MTT）",
            "language": "es",
            "document_type": "REGULATION",
            "entry_url": "https://www.mtt.gob.cl/normativa",
            "strategy": "INDEX_PAGE",
            "config": {"regulatory_domains": ["vehicle"], "extensions": [".pdf"]},
        },
    )
    assert r_manual.status_code == 201


async def test_smart_discover_downgrades_noisy_homepage_to_manual_mode(
    client, seed, monkeypatch
):
    """当真实网页仅含首页导航或维护页链接时，二阶段精修判定 recommend_manual=True 须覆盖启发式误判。"""
    admin_h = await _admin_headers(client)

    async def fake_llm(messages, **kwargs):
        if kwargs.get("purpose") == "source_discovery":
            return LlmResult(
                data={
                    "sources": [
                        {
                            "domain": "vehicle",
                            "regulatory_domains": ["vehicle"],
                            "publisher_zh": "某国标准局",
                            "entry_url": "https://std.gov.example/index",
                            "language": "en",
                            "document_type": "STANDARD",
                            "keywords": ["regulation"],
                        }
                    ],
                    "expected_laws": [],
                },
                prompt_tokens=80,
                completion_tokens=60,
                duration_ms=40,
                model="mock",
            )
        return LlmResult(
            data={
                "configs": [
                    {
                        "index": 0,
                        "strategy": "DIRECT",
                        "recommend_manual": True,
                        "reason_zh": "页面链接均为首页导航与维护通知，无直接法规下载列表",
                    }
                ]
            },
            prompt_tokens=80,
            completion_tokens=50,
            duration_ms=40,
            model="mock",
        )

    def fake_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="""
            <html><head><title>Agency Home</title></head>
            <body>
              <a href="/maintenance.html?page=vision">Our Vision and Regulations Overview</a>
              <a href="/news/student-traffic-day.html">Traffic Education News</a>
            </body></html>
            """,
        )

    monkeypatch.setattr(discover_mod, "call_llm_json", fake_llm)
    monkeypatch.setattr(
        discover_mod,
        "build_probe_fetcher",
        lambda client, fallback=None: make_fetcher(fake_handler),
    )

    r = await client.post(
        "/api/admin/sites/smart-discover",
        headers=admin_h,
        json={"country": "NO", "probe_live": True},
    )
    assert r.status_code == 200, r.text
    cand = r.json()["candidates"][0]
    assert cand["probe_status"] == "manual_recommended"
    assert cand["recommended_manual_mode"] is True
    assert cand["preview_links"] == []
    assert not contains_engineering_jargon(cand["probe_summary"])


async def test_probe_preview_rejects_nonexistent_domain_and_404_dead_page():
    """连接失败（不存在域名）与 404 改版失效页必须标为 unreachable 且不得自动推荐人工核查。"""

    def handler_dead_domain(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("All connection attempts failed", request=req)

    fetcher_dead = make_fetcher(handler_dead_domain)
    out_dead, _ = await discover_mod.probe_and_preview_url(
        fetcher_dead,
        "https://nonexistent.gov.example/laws",
        auto_suggest=True,
    )
    assert out_dead.probe_status == "unreachable"
    assert out_dead.recommended_manual_mode is False
    assert "域名" in out_dead.probe_summary
    assert not contains_engineering_jargon(out_dead.probe_summary)

    def handler_404(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(404, text="<html><title>404 Not Found</title></html>")

    fetcher_404 = make_fetcher(handler_404)
    out_404, _ = await discover_mod.probe_and_preview_url(
        fetcher_404,
        "https://portal.gov.example/old-section-404",
        auto_suggest=True,
    )
    assert out_404.probe_status == "unreachable"
    assert out_404.recommended_manual_mode is False
    assert "404" in out_404.probe_summary
    assert not contains_engineering_jargon(out_404.probe_summary)


async def test_smart_discover_auto_merges_multidomain_ministry_tags(
    client, seed, monkeypatch
):
    """跨交通与电信的合署部委（如交通与电信部）仅标单一板块时，系统须自动补全双板块标签。"""
    admin_h = await _admin_headers(client)

    async def fake_llm(messages, **kwargs):
        return LlmResult(
            data={
                "country_code": "CL",
                "country_name_zh": "智利",
                "country_name_orig": "Republic of Chile",
                "expected_laws": [],
                "sources": [
                    {
                        "domain": "telecom",
                        "regulatory_domains": ["telecom"],
                        "publisher_zh": "智利交通与电信部（MTT）",
                        "publisher_orig": "Ministerio de Transportes y Telecomunicaciones",
                        "entry_url": "https://www.mtt.gob.cl/",
                        "language": "es",
                        "document_type": "REGULATION",
                        "rationale": "主管道路交通、车辆型式核准与电信事务",
                    }
                ],
            },
            prompt_tokens=60,
            completion_tokens=40,
            duration_ms=30,
            model="mock",
        )

    monkeypatch.setattr(discover_mod, "call_llm_json", fake_llm)
    r = await client.post(
        "/api/admin/sites/smart-discover",
        headers=admin_h,
        json={"country": "智利", "probe_live": False},
    )
    assert r.status_code == 200, r.text
    cand = r.json()["candidates"][0]
    assert "telecom" in cand["regulatory_domains"]
    assert "vehicle" in cand["regulatory_domains"]
    assert "vehicle" in cand["config"]["regulatory_domains"]


async def test_manual_upload_metadata_and_patch_endpoint(client, seed, session_factory):
    """管理员手工上传新国家法规时可直接填写中文名、业务板块与现行有效状态，并支持事后补录修订。"""
    import base64

    admin_h = await _admin_headers(client)
    async with session_factory() as db_session:
        site = SourceSite(
            country_code="CL",
            publisher="智利国家议会图书馆（BCN）",
            language="es",
            document_type="LAW",
            entry_url="https://www.bcn.cl/leychile/",
            strategy="INDEX_PAGE",
            config={"regulatory_domains": ["personal_data"]},
            enabled=True,
            terms_status="approved",
            terms_approval_scope="production",
        )
        db_session.add(site)
        await db_session.commit()
        site_id = str(site.id)

    sample_text = (
        "Artículo 1°.- El tratamiento de datos personales se regirá por esta ley.\n"
        "Artículo 2°.- El titular de los datos podrá solicitar acceso y eliminación.\n"
    ).encode()
    r = await client.post(
        "/api/admin/documents/upload",
        headers=admin_h,
        json={
            "site_id": site_id,
            "source_url": "https://www.bcn.cl/leychile/navegar?idNorma=141599",
            "title": "Ley N° 19.628 sobre Protección de la Vida Privada",
            "title_zh": "智利个人数据与隐私保护法（第19.628号法）",
            "official_number": "Ley N° 19.628",
            "business_topic": "personal_data",
            "business_weight": "core",
            "legal_status": "in_force",
            "published_date": "1999-08-28",
            "mime_type": "text/plain",
            "content_base64": base64.b64encode(sample_text).decode("ascii"),
        },
    )
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["title_zh"] == "智利个人数据与隐私保护法（第19.628号法）"
    assert doc["business_topic"] == "personal_data"
    assert doc["business_weight"] == "core"
    assert doc["latest_version"]["legal_status"] == "in_force"
    assert doc["latest_version"]["review_status"] == "approved"
    assert doc["latest_version"]["official_number"] == "Ley N° 19.628"

    # 验证覆盖矩阵立即计入 personal_data 已覆盖
    cm = await client.get("/api/admin/sites/coverage-matrix?country_code=CL", headers=admin_h)
    assert cm.status_code == 200
    assert cm.json()["rows"][0]["domains"]["personal_data"]["status"] == "covered"

    # 验证事后 PATCH 元数据修订接口
    pr = await client.patch(
        f"/api/admin/documents/{doc['id']}/metadata",
        headers=admin_h,
        json={
            "title_zh": "智利个人数据保护法（第19.628号法）",
            "effective_date": "1999-10-28",
            "business_weight": "core",
        },
    )
    assert pr.status_code == 200, pr.text
    patched = pr.json()
    assert patched["title_zh"] == "智利个人数据保护法（第19.628号法）"
    assert patched["latest_version"]["effective_date"] == "1999-10-28"

    # 验证非管理员无法调用（403）且不存在文档返回中文 404
    user_h = bearer(await login(client, "user", seed["a_admin"].email))
    forbid = await client.patch(
        f"/api/admin/documents/{doc['id']}/metadata",
        headers=user_h,
        json={"title_zh": "越权修改"},
    )
    assert forbid.status_code in (401, 403)
    miss = await client.patch(
        "/api/admin/documents/00000000-0000-0000-0000-000000000099/metadata",
        headers=admin_h,
        json={"title_zh": "不存在"},
    )
    assert miss.status_code == 404
    assert not contains_engineering_jargon(miss.text)
