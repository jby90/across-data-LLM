"""官网嗅探强化回归与安全测试：DNS 重试与错因分类、迁址自动识别、404 主站回退、站内法规栏目 1 层深探。"""

from __future__ import annotations

import socket

import httpx
import pytest

from app.core.jargon import contains_engineering_jargon
from app.ingestion.fetcher import PoliteFetcher
from app.sources import discover as discover_mod

from .helpers import make_fetcher


async def _noop_sleep(_seconds: float) -> None:
    return None


async def test_transient_dns_retries_once_and_recovers():
    """跨境域名解析偶发临时超时(EAI_AGAIN)时自动重试 1 次并成功恢复，不误判官网不存在。"""
    calls = {"n": 0}

    async def flaky_resolver(host: str) -> list[str]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise socket.gaierror(getattr(socket, "EAI_AGAIN", -3), "Temporary failure in name resolution")
        return ["93.184.216.34"]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text='<html><body><a href="/docs/data-law.pdf">Data Protection Law</a></body></html>',
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = PoliteFetcher(
        client,
        user_agent="CheyanShuheBot/0.1",
        delay_seconds=0,
        resolver=flaky_resolver,
        sleep=_noop_sleep,
    )
    out, _ = await discover_mod.probe_and_preview_url(
        fetcher, "https://authority.gov.example/laws", auto_suggest=True
    )
    assert calls["n"] >= 2
    assert out.probe_status == "reachable_index"
    assert out.total_matched_links == 1
    assert not contains_engineering_jargon(out.probe_summary)


async def test_dns_nxdomain_vs_persistent_timeout_classified_accurately():
    """区分明确不存在的域名(NXDOMAIN -> unreachable)与持续跨境超时(EAI_AGAIN -> manual_recommended)。"""
    nx_calls = {"n": 0}

    async def nx_resolver(host: str) -> list[str]:
        nx_calls["n"] += 1
        raise socket.gaierror(getattr(socket, "EAI_NONAME", -2), "Name or service not known")

    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200)))
    fetcher_nx = PoliteFetcher(
        client,
        user_agent="CheyanShuheBot/0.1",
        delay_seconds=0,
        resolver=nx_resolver,
        sleep=_noop_sleep,
    )
    out_nx, _ = await discover_mod.probe_and_preview_url(
        fetcher_nx, "https://www.uaedataoffice.gov.ae/", auto_suggest=True
    )
    assert nx_calls["n"] == 1  # NXDOMAIN 不做无效重试
    assert out_nx.probe_status == "unreachable"
    assert out_nx.recommended_manual_mode is False
    assert "不存在" in out_nx.probe_summary
    assert not contains_engineering_jargon(out_nx.probe_summary)

    to_calls = {"n": 0}

    async def timeout_resolver(host: str) -> list[str]:
        to_calls["n"] += 1
        raise TimeoutError("DNS query timed out")

    fetcher_to = PoliteFetcher(
        client,
        user_agent="CheyanShuheBot/0.1",
        delay_seconds=0,
        resolver=timeout_resolver,
        sleep=_noop_sleep,
    )
    out_to, _ = await discover_mod.probe_and_preview_url(
        fetcher_to, "https://slow-overseas.gov.example/laws", auto_suggest=True
    )
    assert to_calls["n"] == 2  # 初次 + 自动重试 1 次
    assert out_to.probe_status == "manual_recommended"
    assert out_to.recommended_manual_mode is True
    assert "超时" in out_to.probe_summary
    assert not contains_engineering_jargon(out_to.probe_summary)


async def test_cross_domain_migration_captured_during_robots_preflight_and_blocks_ssrf():
    """旧域名迁址(如 difc.ae -> difc.com)即使新站防护返回 HTML 页，也应自动识别现行域名且严守 robots 与 SSRF。"""

    def handler_migrated(req: httpx.Request) -> httpx.Response:
        if req.url.host == "www.difc.ae" and req.url.path == "/robots.txt":
            return httpx.Response(301, headers={"location": "https://www.difc.com/robots.txt"})
        if req.url.host == "www.difc.com" and req.url.path == "/robots.txt":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><body>Access verification</body></html>",
            )
        pytest.fail("robots 无法确认时绝不应继续抓取正文页面")

    fetcher = make_fetcher(handler_migrated)
    out, _ = await discover_mod.probe_and_preview_url(
        fetcher,
        "https://www.difc.ae/business/operating/data-protection",
        auto_suggest=True,
    )
    assert out.probe_status == "manual_recommended"
    assert out.recommended_manual_mode is True
    assert out.final_url == "https://www.difc.com/business/operating/data-protection"
    assert "www.difc.com" in out.probe_summary
    assert not contains_engineering_jargon(out.probe_summary)

    # SSRF 安全门禁：robots.txt 若恶意重定向到内网地址，绝不可记录为 migrated_origin
    def handler_ssrf(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/robots.txt"})
        return httpx.Response(200)

    fetcher_ssrf = make_fetcher(handler_ssrf)
    pre_ssrf = await fetcher_ssrf.preflight("https://evil.gov.example/laws")
    assert pre_ssrf["migrated_origin"] == ""
    assert pre_ssrf["robots"] == "不允许/无法确认"

    # 非官方域名安全门禁：重定向到维基百科等非官方站时，绝不可采用其作为 migrated final_url
    assert (
        discover_mod._rebuild_migrated_url(
            "https://old.gov.example/laws", "https://en.wikipedia.org"
        )
        is None
    )


async def test_404_subpath_falls_back_to_root_and_drills_into_legislation_hub():
    """推荐子路径 404 但主站正常时，自动回退主站并沿站内法规栏目深探 1 层定位真实法规列表。"""

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/old-2019/laws":
            return httpx.Response(404, text="Not Found")
        if req.url.path == "/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="""
                <html><head><title>Ministry of Transport</title></head>
                <body>
                  <nav>
                    <a href="/about-us">About Us</a>
                    <a href="/news/latest">Latest News</a>
                    <a href="/legislation">Laws and Regulations</a>
                    <a href="/contact">Contact</a>
                  </nav>
                </body></html>
                """,
            )
        if req.url.path == "/legislation":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="""
                <html><head><title>Transport Legislation</title></head>
                <body>
                  <main>
                    <a href="/files/road-traffic-act-2024.pdf">Road Traffic Act 2024</a>
                    <a href="/files/autonomous-vehicles-rules.pdf">Autonomous Vehicles Rules 2025</a>
                  </main>
                </body></html>
                """,
            )
        return httpx.Response(404)

    fetcher = make_fetcher(handler)
    out, raw = await discover_mod.probe_and_preview_url(
        fetcher,
        "https://transport.gov.example/old-2019/laws",
        auto_suggest=True,
    )
    assert out.probe_status == "reachable_index"
    assert out.recommended_manual_mode is False
    assert out.entry_url == "https://transport.gov.example/old-2019/laws"
    assert out.final_url == "https://transport.gov.example/legislation"
    assert out.total_matched_links == 2
    assert raw is not None and b"road-traffic-act-2024.pdf" in raw
    assert "自动回退官网主站" in out.probe_summary
    assert not contains_engineering_jargon(out.probe_summary)


async def test_homepage_depth1_hub_drill_respects_multilingual_sections_and_robots():
    """多语种部委首页(如西语 Normativa)自动深探 1 层发现法规文件，且严格遵守 robots 禁止项。"""

    def handler_es(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="""
                <html><head><title>Ministerio de Telecomunicaciones</title></head>
                <body>
                  <a href="/normativa">Normativa y Leyes</a>
                  <a href="/noticias/evento-2026">Noticias</a>
                </body></html>
                """,
            )
        if req.url.path == "/normativa":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="""
                <html><head><title>Normativa Oficial</title></head>
                <body>
                  <a href="/docs/ley-telecom.pdf">Ley General de Telecomunicaciones</a>
                  <a href="/docs/reglamento-espectro.pdf">Reglamento de Espectro</a>
                </body></html>
                """,
            )
        return httpx.Response(404)

    out_es, _ = await discover_mod.probe_and_preview_url(
        make_fetcher(handler_es), "https://telecom.gob.example/", auto_suggest=True
    )
    assert out_es.probe_status == "reachable_index"
    assert out_es.final_url == "https://telecom.gob.example/normativa"
    assert out_es.total_matched_links == 2
    assert "Normativa y Leyes" in out_es.probe_summary
    assert not contains_engineering_jargon(out_es.probe_summary)

    # robots.txt 明确禁止 /restricted-laws 时，深探绝不发起请求
    def handler_robots_block_sub(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /legislation\n")
        if req.url.path == "/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text='<html><body><a href="/legislation">Legislation</a></body></html>',
            )
        pytest.fail("深探不得绕过 robots.txt 禁止路径")

    out_blk, _ = await discover_mod.probe_and_preview_url(
        make_fetcher(handler_robots_block_sub),
        "https://guarded.gov.example/",
        auto_suggest=True,
    )
    assert out_blk.final_url == "https://guarded.gov.example/"
    assert not contains_engineering_jargon(out_blk.probe_summary)
