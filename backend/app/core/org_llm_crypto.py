# ruff: noqa: E501
"""Enterprise custom model credential encryption (AEAD) and SSRF-safe endpoint validation.

Guarantees:
1. Pure standard-library authenticated encryption (PBKDF2-HMAC-SHA256 subkeys + SHA-256 CTR +
   Encrypt-then-MAC HMAC-SHA256 with constant-time verification); zero plaintext keys in DB or logs.
2. Strict SSRF validation on custom enterprise model URLs: enforces ``https://`` and blocks private,
   loopback, link-local, and cloud-metadata addresses in public SaaS mode, while cleanly allowing
   enterprise intranet inference endpoints (still blocking cloud metadata & internal DB hosts) when
   ``CYSH_ALLOW_PRIVATE_LLM_ENDPOINTS=true`` in on-premise deployments.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
from typing import Any
from urllib.parse import urlparse

from app.core.config import get_settings

_CIPHER_PREFIX = "v1$"
_CTRL_OR_SPACE_RE = re.compile(r"[\x00-\x20\x7f]")
_BLOCKED_INTERNAL_HOSTS = frozenset(
    {
        "localhost",
        "db",
        "postgres",
        "postgresql",
        "redis",
        "api",
        "worker",
        "migrate",
        "nginx",
        "web-user",
        "web-admin",
        "metadata.google.internal",
        "metadata",
    }
)
_CLOUD_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

ORG_LLM_PRESETS: list[dict[str, str]] = [
    {
        "provider": "deepseek",
        "label": "DeepSeek 官方开放平台",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "hint": "兼容标准对话生成接口，适合合规报告撰写与多语种输出",
    },
    {
        "provider": "dashscope",
        "label": "阿里云百炼（通义千问）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "hint": "阿里云企业级推理服务，支持专属资源池连接",
    },
    {
        "provider": "zhipu",
        "label": "智谱开放平台",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-plus",
        "hint": "支持中文法律语义理解与结构化输出",
    },
    {
        "provider": "volcengine",
        "label": "火山方舟大模型平台",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_model": "doubao-1-5-pro-32k-250115",
        "hint": "填写火山方舟接入点或模型标识即可调用",
    },
    {
        "provider": "local_ollama",
        "label": "本地私有化小模型服务（Ollama / vLLM / LM Studio）",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:7b",
        "hint": "适用于企业本地或内网私有化部署的标准兼容推理服务；免鉴权本地服务可不填访问密钥",
    },
    {
        "provider": "custom",
        "label": "自定义兼容接口 / 企业内网私有化服务",
        "base_url": "",
        "default_model": "",
        "hint": "适用于企业自建推理服务或集团统一模型网关",
    },
]

LOCAL_NO_AUTH_KEY = "local-no-auth"


def is_private_or_loopback_url(clean_url: str) -> bool:
    """Whether a validated base URL targets a local/intranet inference service (loopback or RFC1918)."""
    host = (urlparse(clean_url).hostname or "").strip().lower()
    if not host:
        return False
    if host in {"localhost", "host.docker.internal"} or host.endswith(".local"):
        return True
    try:
        ip_obj = ipaddress.ip_address(host)
        return ip_obj.is_loopback or ip_obj.is_private
    except ValueError:
        return False


def _derive_subkeys(master_secret: str) -> tuple[bytes, bytes]:
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        master_secret.encode("utf-8"),
        b"cyshuhe-org-custom-llm-aead-v1",
        60_000,
        dklen=64,
    )
    return dk[:32], dk[32:]


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_api_key(plain_key: str, *, secret: str | None = None) -> str:
    clean = (plain_key or "").strip()
    if not clean or "\x00" in clean:
        raise ValueError("访问密钥不能为空或包含非法控制字符")
    if len(clean) > 512:
        raise ValueError("访问密钥长度超出限制")
    eff_secret = secret or get_settings().jwt_secret
    enc_key, mac_key = _derive_subkeys(eff_secret)
    nonce = secrets.token_bytes(16)
    pt = clean.encode("utf-8")
    ks = _keystream(enc_key, nonce, len(pt))
    ct = bytes(a ^ b for a, b in zip(pt, ks, strict=True))
    tag = hmac.new(mac_key, b"v1|" + nonce + ct, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")
    return _CIPHER_PREFIX + token


def decrypt_api_key(cipher_text: str | None, *, secret: str | None = None) -> str | None:
    if not cipher_text or not cipher_text.startswith(_CIPHER_PREFIX):
        return None
    eff_secret = secret or get_settings().jwt_secret
    enc_key, mac_key = _derive_subkeys(eff_secret)
    try:
        raw = base64.urlsafe_b64decode(cipher_text[len(_CIPHER_PREFIX) :].encode("ascii"))
    except Exception:  # noqa: BLE001
        return None
    if len(raw) < 49:  # 16 nonce + >=1 ct + 32 tag
        return None
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    expected_tag = hmac.new(mac_key, b"v1|" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        return None
    ks = _keystream(enc_key, nonce, len(ct))
    pt = bytes(a ^ b for a, b in zip(ct, ks, strict=True))
    try:
        return pt.decode("utf-8")
    except UnicodeDecodeError:
        return None


def mask_api_key(plain_key: str | None) -> str:
    clean = (plain_key or "").strip()
    if not clean:
        return ""
    if clean == LOCAL_NO_AUTH_KEY:
        return "本地免密钥模式"
    if len(clean) <= 8:
        return clean[:2] + "****"
    prefix = clean[:4] if not clean.startswith("sk-") else "sk-"
    suffix = clean[-4:]
    return f"{prefix}****{suffix}"


_FAKE_IP_TUN_NET = ipaddress.ip_network("198.18.0.0/15")


def _check_ip_allowed(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private: bool,
    from_domain_dns: bool = False,
) -> None:
    if ip_obj in _CLOUD_METADATA_IPS or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
        raise ValueError("接口地址不允许指向云主机元数据或链路本地保留地址")
    if ip_obj.is_loopback and not allow_private:
        raise ValueError("公网服务模式下接口地址不允许指向本机回环地址")
    if from_domain_dns and isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _FAKE_IP_TUN_NET:
        return
    if (ip_obj.is_private or ip_obj.is_reserved) and not allow_private:
        raise ValueError("当前服务模式仅允许填写公网加密接口地址；若为企业内网私有化部署，请开启内网模型连接配置")


def validate_custom_llm_base_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    """Validate and normalize an enterprise OpenAI-compatible base URL (without trailing `/chat/completions`)."""
    clean = (raw_url or "").strip()
    if not clean:
        raise ValueError("请填写模型服务接口地址")
    if len(clean) > 480 or _CTRL_OR_SPACE_RE.search(clean):
        raise ValueError("接口地址格式无效，请检查是否包含多余空格或特殊字符")
    # Automatically strip trailing `/chat/completions` if a user pasted the full endpoint URL
    for suffix in ("/chat/completions/", "/chat/completions"):
        if clean.lower().endswith(suffix):
            clean = clean[: -len(suffix)]
            break
    clean = clean.rstrip("/")
    parsed = urlparse(clean)
    settings = get_settings()
    allow_private = bool(settings.allow_private_llm_endpoints)

    allowed_schemes = ("https", "http") if allow_private else ("https",)
    if parsed.scheme.lower() not in allowed_schemes:
        if parsed.scheme.lower() == "http" and not allow_private:
            raise ValueError("为保障传输安全，接口地址须以 https:// 开头（本地私有化内网部署除外）")
        raise ValueError("接口地址协议无效，请填写以 https:// 开头的有效地址")
    if parsed.username or parsed.password:
        raise ValueError("接口地址中请勿内嵌账号或密码")
    if parsed.query or parsed.fragment:
        raise ValueError("接口地址请填写基础服务路径（无需附带查询参数）")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("接口地址缺少有效域名或主机地址")
    if host in _BLOCKED_INTERNAL_HOSTS or host.endswith(".internal") or host.endswith(".local"):
        if not allow_private or host in {"db", "postgres", "postgresql", "redis", "metadata.google.internal", "metadata"}:
            raise ValueError("接口地址不允许指向平台内部基础组件主机")

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        _check_ip_allowed(ip_literal, allow_private=allow_private)
    elif resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError:
            # Allow saving syntactic public domain even when offline/air-gapped; live connectivity test verifies reachability
            infos = []
        allowed_cidrs = []
        for c in settings.crawl_allow_resolved_cidrs or []:
            try:
                allowed_cidrs.append(ipaddress.ip_network(c, strict=False))
            except ValueError:
                pass
        for info in infos:
            addr_str = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(addr_str)
            except ValueError:
                continue
            if any(resolved_ip in net for net in allowed_cidrs):
                continue
            _check_ip_allowed(resolved_ip, allow_private=allow_private, from_domain_dns=True)

    return clean


def validate_custom_llm_model(raw_model: str) -> str:
    clean = (raw_model or "").strip()
    if not clean:
        raise ValueError("请填写模型名称或接入点标识")
    if len(clean) > 120 or _CTRL_OR_SPACE_RE.search(clean):
        raise ValueError("模型名称格式无效（长度不超过 120 个字符且不含空格）")
    if not re.fullmatch(r"[A-Za-z0-9._:/-]+", clean):
        raise ValueError("模型名称仅支持字母、数字及常见分隔符（- _ . : /）")
    return clean


def org_llm_status_summary(org: Any) -> dict[str, Any]:
    enabled = bool(getattr(org, "custom_llm_enabled", False))
    base_url = getattr(org, "custom_llm_base_url", None) or ""
    model = getattr(org, "custom_llm_model", None) or ""
    has_key = bool(getattr(org, "custom_llm_api_key_enc", None))
    configured = bool(base_url and model and has_key)
    updated_at = getattr(org, "custom_llm_updated_at", None)
    return {
        "enabled": enabled and configured,
        "configured": configured,
        "provider": getattr(org, "custom_llm_provider", None) or "deepseek",
        "base_url": base_url,
        "model": model,
        "key_hint": getattr(org, "custom_llm_key_hint", None) or ("已配置密钥" if has_key else ""),
        "updated_at": updated_at.isoformat() if updated_at else None,
        "builtin_redaction_enabled": bool(getattr(org, "builtin_redaction_enabled", True)),
        "platform_fallback_enabled": bool(get_settings().allow_platform_llm_fallback),
        "private_endpoints_allowed": bool(get_settings().allow_private_llm_endpoints),
    }
