"""Regression suite for 2026-12-02 client requirements:
1. Enterprise self-configured custom LLM API (AEAD storage, SSRF guard, dual-track isolation vs Admin);
2. Built-in automotive sensitive terms, high-precision GPS coordinate & credential redaction;
3. Switchable Enterprise Compliance Policy Vault with RBAC & cross-tenant isolation.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.analysis.llm import (
    LlmUnavailableError,
    effective_llm_endpoint,
    has_effective_llm_key,
    post_model,
)
from app.core.config import get_settings
from app.core.org_llm_crypto import (
    decrypt_api_key,
    encrypt_api_key,
    mask_api_key,
    validate_custom_llm_base_url,
    validate_custom_llm_model,
)
from app.core.redaction import Redactor, bind_egress, llm_scope, org_redaction_aliases
from app.iam import service
from app.iam.models import Organization, Role
from tests.conftest import PASSWORD, bearer, login


def test_org_api_key_aead_roundtrip_and_tamper_rejection():
    raw_key = "sk-live-enterprise-automotive-key-9876543210"

    token = encrypt_api_key(raw_key, secret="secret-org-a")
    assert raw_key not in token
    assert token.startswith("v1$")
    assert decrypt_api_key(token, secret="secret-org-a") == raw_key

    # Wrong key / secret must return None (authentication tag mismatch)
    assert decrypt_api_key(token, secret="secret-org-b") is None

    # Any tampered character in MAC or ciphertext must fail authentication and return None
    flipped = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    assert decrypt_api_key(flipped, secret="secret-org-a") is None

    hint = mask_api_key(raw_key)
    assert hint.startswith("sk-") and hint.endswith("3210")
    assert "987654" not in hint


def test_custom_llm_ssrf_guard_saas_vs_private_deployment(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "allow_private_llm_endpoints", False)

    # Public HTTPS endpoint succeeds and strips trailing /chat/completions
    clean = validate_custom_llm_base_url(
        "https://api.deepseek.com/v1/chat/completions", resolve_dns=False
    )
    assert clean == "https://api.deepseek.com/v1"

    # SaaS mode blocks plain HTTP, loopback, RFC1918 intranet, cloud metadata & internal service names
    for bad_url in [
        "http://api.deepseek.com/v1",
        "https://127.0.0.1:8000/v1",
        "https://localhost:11434/v1",
        "https://192.168.1.25:8000/v1",
        "https://10.10.5.8/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://100.100.100.200/latest/meta-data",
        "https://db:5432/v1",
    ]:
        with pytest.raises(ValueError):
            validate_custom_llm_base_url(bad_url, resolve_dns=False)

    # On-premise private mode allows enterprise intranet HTTP/HTTPS vLLM/Ollama endpoints,
    # while STILL blocking cloud metadata & internal DB hosts.
    monkeypatch.setattr(settings, "allow_private_llm_endpoints", True)
    intranet = validate_custom_llm_base_url("http://10.24.8.15:8000/v1/", resolve_dns=False)
    assert intranet == "http://10.24.8.15:8000/v1"
    with pytest.raises(ValueError):
        validate_custom_llm_base_url("http://169.254.169.254/v1", resolve_dns=False)
    with pytest.raises(ValueError):
        validate_custom_llm_base_url("http://db:5432/v1", resolve_dns=False)

    assert validate_custom_llm_model("deepseek-chat") == "deepseek-chat"
    with pytest.raises(ValueError):
        validate_custom_llm_model("bad model with spaces")


def test_automotive_builtin_redaction_dictionary_and_coordinates():
    sample = (
        "甲车企在路测点 31.284926, 121.168493 采集数据，使用 车端根密钥 "
        "与访问凭证 sk-AbCdEfGhIjKlMnOp1234567890 上传智驾数据。"
    )
    fake_org = SimpleNamespace(
        name="甲车企",
        builtin_redaction_enabled=True,
        llm_redaction_terms=["内部代号X9"],
    )
    aliases = org_redaction_aliases(fake_org)
    assert "车端根密钥" in aliases and "甲车企" in aliases and "内部代号X9" in aliases
    red = Redactor(aliases)
    masked = red.redact(sample)
    assert "甲车企" not in masked
    assert "31.284926" not in masked
    assert "121.168493" not in masked
    assert "车端根密钥" not in masked
    assert "sk-AbCdEfGhIjKlMnOp1234567890" not in masked
    assert red.counts["COORD"] >= 1
    assert red.counts["CREDENTIAL"] >= 1
    assert red.restore(masked) == sample

    # When builtin automotive pack is switched off, org_name & custom terms still redact
    fake_org_min = SimpleNamespace(
        name="甲车企",
        builtin_redaction_enabled=False,
        llm_redaction_terms=["内部代号X9"],
    )
    aliases_min = org_redaction_aliases(fake_org_min)
    assert "车端根密钥" not in aliases_min
    red_min = Redactor(aliases_min)
    masked_min = red_min.redact("甲车企项目内部代号X9测试说明")
    assert "甲车企" not in masked_min and "内部代号X9" not in masked_min
    assert red_min.restore(masked_min) == "甲车企项目内部代号X9测试说明"


@pytest.mark.asyncio
async def test_enterprise_custom_llm_dual_track_isolation_and_rbac(client, seed, session_factory, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "https://platform-admin-default.example.com/v1")
    monkeypatch.setattr(settings, "llm_api_key", "sk-platform-admin-master-key-0000")
    monkeypatch.setattr(settings, "llm_model", "platform-default-model")

    # Create a read-only viewer in org_a
    async with session_factory() as s:
        await service.create_user(
            s,
            email="a-viewer@example.com",
            display_name="只读查看员",
            password=PASSWORD,
            role=Role.VIEWER,
            org_id=seed["org_a"].id,
        )

    member_tok = await login(client, "user", "a-member@example.com")
    viewer_tok = await login(client, "user", "a-viewer@example.com")
    admin_tok = await login(client, "admin", "admin@example.com")

    # Viewer can view org-settings (read-only) but gets 403 on all write/test endpoints
    r_view = await client.get("/api/user/org-settings", headers=bearer(viewer_tok))
    assert r_view.status_code == 200
    assert r_view.json()["can_manage"] is False

    for method, url, payload in [
        (
            "PUT",
            "/api/user/org-settings/llm",
            {
                "enabled": True,
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-viewer-forbidden-12345678",
            },
        ),
        (
            "POST",
            "/api/user/org-settings/llm/test",
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": "sk-viewer-forbidden-12345678",
            },
        ),
        ("DELETE", "/api/user/org-settings/llm", None),
        ("PUT", "/api/user/org-settings/redaction", {"terms": ["车型代号A1"], "builtin_redaction_enabled": True}),
    ]:
        resp = await client.request(method, url, json=payload, headers=bearer(viewer_tok))
        assert resp.status_code == 403, f"{method} {url} -> {resp.status_code}"

    # SSRF attempt by member is rejected with pure-Chinese 422 (zero engineering jargon)
    r_ssrf = await client.put(
        "/api/user/org-settings/llm",
        json={
            "enabled": True,
            "provider": "custom",
            "base_url": "http://169.254.169.254/latest/meta-data",
            "model": "qwen-plus",
            "api_key": "sk-enterprise-secret-key-99887766",
        },
        headers=bearer(member_tok),
    )
    assert r_ssrf.status_code == 422
    assert "HTTPS" in r_ssrf.json()["detail"] or "内网" in r_ssrf.json()["detail"]

    # Member saves valid enterprise custom LLM configuration
    ent_secret = "sk-enterprise-secret-key-99887766"
    r_save = await client.put(
        "/api/user/org-settings/llm",
        json={
            "enabled": True,
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": ent_secret,
        },
        headers=bearer(member_tok),
    )
    assert r_save.status_code == 200, r_save.text
    llm_out = r_save.json()["llm"]
    assert llm_out["enabled"] is True
    assert llm_out["configured"] is True
    assert llm_out["model"] == "deepseek-chat"
    assert ent_secret not in r_save.text
    assert llm_out["key_hint"].endswith("7766")

    # Admin org list shows custom_llm_enabled status badge without leaking key or ciphertext
    r_orgs = await client.get("/api/admin/orgs", headers=bearer(admin_tok))
    assert r_orgs.status_code == 200
    assert ent_secret not in r_orgs.text
    org_a_row = next(x for x in r_orgs.json() if x["id"] == str(seed["org_a"].id))
    assert org_a_row["custom_llm_enabled"] is True
    assert org_a_row["custom_llm_model"] == "deepseek-chat"

    # Verify strict dual-track runtime isolation:
    # Track 1: Enterprise context (org_a bound) -> uses org_a's custom endpoint & key!
    async with session_factory() as s:
        org_a_db = await s.get(Organization, seed["org_a"].id)
        org_b_db = await s.get(Organization, seed["org_b"].id)
        with llm_scope(session_factory=session_factory):
            bind_egress(s, org_a_db)
            b_url, mdl, key, is_custom = effective_llm_endpoint("some-default-model")
            assert is_custom is True
            assert b_url == "https://api.deepseek.com/v1"
            assert key == ent_secret
            assert mdl == "deepseek-chat"
            assert has_effective_llm_key() is True

        # Track 2: Admin / background worker context (no org bound) -> strictly uses platform settings!
        with llm_scope(session_factory=session_factory):
            b_url_adm, mdl_adm, key_adm, is_custom_adm = effective_llm_endpoint("platform-translator-model")
            assert is_custom_adm is False
            assert b_url_adm == "https://platform-admin-default.example.com/v1"
            assert key_adm == "sk-platform-admin-master-key-0000"
            assert mdl_adm == "platform-translator-model"

        # Track 3: SaaS strict mode (allow_platform_llm_fallback=False) for unconfigured org_b
        monkeypatch.setattr(settings, "allow_platform_llm_fallback", False)
        with llm_scope(session_factory=session_factory):
            bind_egress(s, org_b_db)
            assert has_effective_llm_key() is False
            with pytest.raises(LlmUnavailableError, match="本企业模型接口"):
                await post_model(
                    {"messages": [{"role": "user", "content": "测试"}]},
                    timeout=5,
                    purpose="test_saas_strict",
                )


@pytest.mark.asyncio
async def test_enterprise_policy_vault_crud_rls_and_chat_attach(client, seed, session_factory, monkeypatch):
    async with session_factory() as s:
        await service.create_user(
            s,
            email="a-viewer2@example.com",
            display_name="查看者二",
            password=PASSWORD,
            role=Role.VIEWER,
            org_id=seed["org_a"].id,
        )

    a_member_tok = await login(client, "user", "a-member@example.com")
    a_viewer_tok = await login(client, "user", "a-viewer2@example.com")
    b_member_tok = await login(client, "user", "b-admin@example.com")

    policy_bytes = (
        "《甲车企车联网数据分类分级与出境安全管理制度（2026版）》\n"
        "第一条 车辆识别代号、座舱语音与车外视频在出境前须履行安全评估或标准合同备案。\n"
        "第二条 车载终端日志默认保存于境内数据中心，跨境远程诊断须经双因子审批。"
    ).encode()

    # Viewer cannot upload to vault
    r_v_up = await client.post(
        "/api/user/policy-docs?filename=policy.txt&category=数据安全制度",
        content=policy_bytes,
        headers={**bearer(a_viewer_tok), "Content-Type": "application/octet-stream"},
    )
    assert r_v_up.status_code == 403

    # Member uploads policy doc into vault
    r_up = await client.post(
        "/api/user/policy-docs?filename=车联网出境管理制度.txt&category=数据安全制度",
        content=policy_bytes,
        headers={**bearer(a_member_tok), "Content-Type": "application/octet-stream"},
    )
    assert r_up.status_code == 201, r_up.text
    doc = r_up.json()
    doc_id = doc["id"]
    assert doc["chars"] > 40
    assert doc["category"] == "数据安全制度"

    # Same-org viewer CAN list vault docs; cross-org b_member sees EMPTY list (RLS isolation!)
    r_list_viewer = await client.get("/api/user/policy-docs", headers=bearer(a_viewer_tok))
    assert r_list_viewer.status_code == 200
    assert len(r_list_viewer.json()) == 1

    r_list_b = await client.get("/api/user/policy-docs", headers=bearer(b_member_tok))
    assert r_list_b.status_code == 200
    assert r_list_b.json() == []

    # Cross-org b_member cannot patch or delete org_a's vault doc (404)
    r_cross_del = await client.delete(f"/api/user/policy-docs/{doc_id}", headers=bearer(b_member_tok))
    assert r_cross_del.status_code == 404

    # a_member creates a consultation chat and attaches the vault doc in 1 click!
    r_chat = await client.post("/api/analysis/chats?advice=true", json={}, headers=bearer(a_member_tok))
    assert r_chat.status_code in (200, 201), r_chat.text
    task_id = r_chat.json()["id"]

    r_pick = await client.post(
        f"/api/analysis/tasks/{task_id}/attachments/from-vault/{doc_id}",
        json={},
        headers=bearer(a_member_tok),
    )
    assert r_pick.status_code == 201, r_pick.text
    att = r_pick.json()
    assert att["readable"] is True
    assert att["chars"] == doc["chars"]

    # Feature toggle CYSH_ENTERPRISE_DOC_VAULT_ENABLED=false disables vault cleanly for public SaaS
    monkeypatch.setattr(get_settings(), "enterprise_doc_vault_enabled", False)
    r_disabled = await client.get("/api/user/policy-docs", headers=bearer(a_member_tok))
    assert r_disabled.status_code in (403, 404)


def test_redaction_wildcard_rules_bounded_and_lossless_restore():
    from app.core.redaction import preview_redaction

    text = (
        "本项目涉及车型 QH-S9-2026 与研发代号 PRJ-2026-AD08，以及文件《电池方案-绝密》。"
        "路测车辆 VIN 为 LSVFA49J2P2012345，坐标 31.284926, 121.168493，"
        "联系人 13812345678（ad@example-oem.cn）。正常句子不应被吃掉。"
    )
    aliases = ["QH-*", "PRJ-2026-＊", "*-绝密", "*"]  # bare "*" must be safely ignored
    red = Redactor(aliases)
    masked = red.redact(text)

    assert "QH-S9-2026" not in masked
    assert "PRJ-2026-AD08" not in masked
    assert "电池方案-绝密" not in masked
    assert "LSVFA49J2P2012345" not in masked
    assert "31.284926" not in masked
    assert "13812345678" not in masked
    assert "ad@example-oem.cn" not in masked
    # Bounded matching must NOT eat neighboring punctuation or unrelated Chinese prose
    assert "正常句子不应被吃掉。" in masked
    assert "本项目涉及车型 " in masked
    assert red.restore(masked) == text

    prev = preview_redaction(text, aliases)
    assert prev["restored_verified"] is True
    assert prev["total"] >= 6
    assert "__CYSH_SECRET_" not in prev["redacted_preview"]
    assert "【已脱敏·" in prev["redacted_preview"]
    assert "QH-S9-2026" not in prev["redacted_preview"]
    assert "PRJ-2026-AD08" not in prev["redacted_preview"]
    assert "正常句子不应被吃掉。" in prev["redacted_preview"]


@pytest.mark.asyncio
async def test_phase1_redaction_preview_wildcards_and_usage_guide(client, seed, session_factory):
    async with session_factory() as s:
        await service.create_user(
            s,
            email="a-viewer-p1@example.com",
            display_name="只读查看三",
            password=PASSWORD,
            role=Role.VIEWER,
            org_id=seed["org_a"].id,
        )

    member_tok = await login(client, "user", "a-member@example.com")
    viewer_tok = await login(client, "user", "a-viewer-p1@example.com")

    # Org settings returns usage_guide, demo_sample & local_ollama preset
    r_cfg = await client.get("/api/user/org-settings", headers=bearer(member_tok))
    assert r_cfg.status_code == 200
    cfg = r_cfg.json()
    assert len(cfg["redaction"]["usage_guide"]) >= 3
    assert cfg["redaction"]["demo_sample"]
    preset_ids = {p["provider"] for p in cfg["llm_presets"]}
    assert "local_ollama" in preset_ids

    # Reject overly broad wildcards (< 2 non-* chars)
    for bad_term in ["*", "**", "A*", "*1"]:
        r_bad = await client.put(
            "/api/user/org-settings/redaction",
            json={"terms": [bad_term], "builtin_redaction_enabled": True},
            headers=bearer(member_tok),
        )
        assert r_bad.status_code == 422, f"{bad_term} should be 422, got {r_bad.status_code}"

    # Full-width wildcard is normalized to half-width "*" and persisted cleanly
    r_save = await client.put(
        "/api/user/org-settings/redaction",
        json={"terms": ["QH-＊", "PRJ-2026-*", "*-绝密"], "builtin_redaction_enabled": True},
        headers=bearer(member_tok),
    )
    assert r_save.status_code == 200
    assert r_save.json()["redaction"]["custom_terms"] == ["QH-*", "PRJ-2026-*", "*-绝密"]

    # Local preview sandbox works without external LLM calls & restores cleanly
    r_prev = await client.post(
        "/api/user/org-settings/redaction/preview",
        json={
            "text": "测试车型 QH-S9-008（项目 PRJ-2026-AD08，文件 方案-绝密）手机号 13900001111。",
            "terms": ["QH-*", "PRJ-2026-*", "*-绝密"],
            "builtin_redaction_enabled": True,
        },
        headers=bearer(member_tok),
    )
    assert r_prev.status_code == 200, r_prev.text
    pv = r_prev.json()
    assert pv["restored_verified"] is True
    assert pv["total"] >= 4
    assert "__CYSH_SECRET_" not in pv["redacted_preview"]
    assert "QH-S9-008" not in pv["redacted_preview"]
    assert "13900001111" not in pv["redacted_preview"]

    # NUL byte rejected cleanly with 422 (never 500)
    r_nul = await client.post(
        "/api/user/org-settings/redaction/preview",
        json={"text": "bad\x00text"},
        headers=bearer(member_tok),
    )
    assert r_nul.status_code == 422

    # Viewer gets 403 on preview POST
    r_v = await client.post(
        "/api/user/org-settings/redaction/preview",
        json={"text": "测试脱敏"},
        headers=bearer(viewer_tok),
    )
    assert r_v.status_code == 403


@pytest.mark.asyncio
async def test_phase1_policy_vault_folders_crud_isolation_and_rbac(client, seed, session_factory):
    async with session_factory() as s:
        await service.create_user(
            s,
            email="a-viewer-vault@example.com",
            display_name="制度只读员",
            password=PASSWORD,
            role=Role.VIEWER,
            org_id=seed["org_a"].id,
        )

    a_tok = await login(client, "user", "a-member@example.com")
    v_tok = await login(client, "user", "a-viewer-vault@example.com")
    b_tok = await login(client, "user", "b-admin@example.com")

    # Default 6 folders are visible to both member and viewer
    r_f0 = await client.get("/api/user/policy-folders", headers=bearer(v_tok))
    assert r_f0.status_code == 200
    names0 = [f["name"] for f in r_f0.json()]
    assert len(names0) >= 6
    assert "数据安全管理制度" in names0 and "其他内部资料" in names0

    # Viewer cannot create/rename/delete folders
    assert (
        await client.post("/api/user/policy-folders", json={"name": "研发目录"}, headers=bearer(v_tok))
    ).status_code == 403

    # Member creates custom folder
    r_create = await client.post(
        "/api/user/policy-folders",
        json={"name": "欧洲出口专项制度"},
        headers=bearer(a_tok),
    )
    assert r_create.status_code == 201, r_create.text
    assert any(f["name"] == "欧洲出口专项制度" and not f["is_default"] for f in r_create.json())

    # Cross-tenant org_b MUST NOT see org_a's custom folder
    r_fb = await client.get("/api/user/policy-folders", headers=bearer(b_tok))
    assert r_fb.status_code == 200
    assert all(f["name"] != "欧洲出口专项制度" for f in r_fb.json())

    # Upload doc into custom folder & filter by ?category=
    doc_bytes = "《欧盟车型车联网数据出境专项规范》\n第一条 欧洲市场车端遥测数据需完成合规留痕。".encode()
    r_up = await client.post(
        "/api/user/policy-docs?filename=欧盟专项规范.txt&category=欧洲出口专项制度",
        content=doc_bytes,
        headers={**bearer(a_tok), "Content-Type": "application/octet-stream"},
    )
    assert r_up.status_code == 201, r_up.text
    doc_id = r_up.json()["id"]

    r_filtered = await client.get(
        "/api/user/policy-docs?category=欧洲出口专项制度", headers=bearer(a_tok)
    )
    assert r_filtered.status_code == 200
    assert [d["id"] for d in r_filtered.json()] == [doc_id]

    # NUL byte in category query returns 422 (zero HTTP 500)
    r_nul_cat = await client.get("/api/user/policy-docs?category=%00", headers=bearer(a_tok))
    assert r_nul_cat.status_code == 422

    # Rename custom folder atomically moves its docs
    r_ren = await client.patch(
        "/api/user/policy-folders/欧洲出口专项制度",
        json={"new_name": "欧盟与英国出口制度"},
        headers=bearer(a_tok),
    )
    assert r_ren.status_code == 200, r_ren.text
    assert any(
        f["name"] == "欧盟与英国出口制度" and f["doc_count"] == 1 for f in r_ren.json()
    )
    r_after_ren = await client.get(
        "/api/user/policy-docs?category=欧盟与英国出口制度", headers=bearer(a_tok)
    )
    assert len(r_after_ren.json()) == 1

    # Default folders cannot be renamed or deleted (409)
    assert (
        await client.patch(
            "/api/user/policy-folders/数据安全管理制度",
            json={"new_name": "改名测试"},
            headers=bearer(a_tok),
        )
    ).status_code == 409
    assert (
        await client.delete("/api/user/policy-folders/数据安全管理制度", headers=bearer(a_tok))
    ).status_code == 409

    # Delete custom folder safely moves docs to 其他内部资料 without deleting docs
    r_del = await client.delete("/api/user/policy-folders/欧盟与英国出口制度", headers=bearer(a_tok))
    assert r_del.status_code == 200, r_del.text
    assert all(f["name"] != "欧盟与英国出口制度" for f in r_del.json())
    r_fallback = await client.get(
        "/api/user/policy-docs?category=其他内部资料", headers=bearer(a_tok)
    )
    assert any(d["id"] == doc_id for d in r_fallback.json())


@pytest.mark.asyncio
async def test_phase1_local_private_small_model_optional_key_vs_saas_guard(
    client, seed, session_factory, monkeypatch
):
    settings = get_settings()
    a_tok = await login(client, "user", "a-member@example.com")

    # 1) Public SaaS mode: loopback local_ollama URL MUST be blocked with 422
    monkeypatch.setattr(settings, "allow_private_llm_endpoints", False)
    r_saas_block = await client.put(
        "/api/user/org-settings/llm",
        json={
            "enabled": True,
            "provider": "local_ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "qwen2.5:7b",
            "api_key": "",
        },
        headers=bearer(a_tok),
    )
    assert r_saas_block.status_code == 422

    # 2) On-premise private mode: loopback local_ollama URL with blank key saves as 本地免密钥模式
    monkeypatch.setattr(settings, "allow_private_llm_endpoints", True)
    r_local_ok = await client.put(
        "/api/user/org-settings/llm",
        json={
            "enabled": True,
            "provider": "local_ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "qwen2.5:7b",
            "api_key": "",
        },
        headers=bearer(a_tok),
    )
    assert r_local_ok.status_code == 200, r_local_ok.text
    llm_cfg = r_local_ok.json()["llm"]
    assert llm_cfg["enabled"] is True
    assert llm_cfg["provider"] == "local_ollama"
    assert llm_cfg["key_hint"] == "本地免密钥模式"
    assert llm_cfg["private_endpoints_allowed"] is True

    # 3) Even in private mode, public HTTPS endpoints STILL require a real API key (blank rejected!)
    await client.delete("/api/user/org-settings/llm", headers=bearer(a_tok))
    r_pub_nokey = await client.put(
        "/api/user/org-settings/llm",
        json={
            "enabled": True,
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
        },
        headers=bearer(a_tok),
    )
    assert r_pub_nokey.status_code == 422


def test_parse_model_json_local_small_model_think_and_prose_tolerance():
    from app.analysis.llm import parse_model_json

    assert parse_model_json('<think>先分析一下意图</think>\n{"intents":["ask_law"],"law_country":"新加坡"}') == {
        "intents": ["ask_law"],
        "law_country": "新加坡",
    }
    assert parse_model_json('好的，以下为结构化结果：\n```json\n{"reply":"正常"}\n```') == {"reply": "正常"}
    assert parse_model_json('分析如下：{"paragraphs":[{"text":"符合规定","cites":[1]}]} 以上。') == {
        "paragraphs": [{"text": "符合规定", "cites": [1]}]
    }


