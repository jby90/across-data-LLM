# ruff: noqa: E501
"""多智能体分析使用的大模型调用(OpenAI 兼容接口)。

密钥只从环境变量 CYSH_LLM_API_KEY 读取,不写入代码、配置文件或数据库。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.redaction import Redactor, egress_context

MAX_ATTEMPTS = 2
# JSON 里合法的转义只有 \" \\ \/ \b \f \n \r \t \uXXXX;模型偶尔会输出裸反斜杠
_BAD_ESCAPE = re.compile(r'\\(?!["\\/bfnrt]|u[0-9a-fA-F]{4})')


class LlmUnavailableError(RuntimeError):
    """未配置密钥或接口调用失败。"""

    def __init__(self, message: str, *, kind="model_unavailable", tokens=0, failures=None):
        super().__init__(message)
        self.kind = kind
        self.tokens = tokens
        self.failures = failures or []


def effective_llm_endpoint(requested_model: str | None = None) -> tuple[str, str, str | None, bool]:
    """Resolve ``(base_url, model, api_key, is_org_custom)`` with strict dual-track isolation:

    - Admin / background tasks (``ctx.has_org_context == False``): ALWAYS use platform backend settings;
      enterprise keys are never touched or billed for platform maintenance.
    - Enterprise user tasks (``ctx.has_org_context == True``): use the enterprise's own encrypted custom
      model endpoint when enabled; otherwise fall back to platform settings only when
      ``allow_platform_llm_fallback`` is true.
    """
    settings = get_settings()
    ctx = egress_context.get()
    if ctx.has_org_context and ctx.custom_llm_api_key and ctx.custom_llm_base_url:
        return (
            ctx.custom_llm_base_url.rstrip("/"),
            ctx.custom_llm_model or requested_model or settings.llm_model,
            ctx.custom_llm_api_key,
            True,
        )
    if ctx.has_org_context and not settings.allow_platform_llm_fallback:
        return settings.llm_base_url.rstrip("/"), requested_model or settings.llm_model, None, False
    return (
        settings.llm_base_url.rstrip("/"),
        requested_model or settings.llm_model,
        settings.llm_api_key,
        False,
    )


def has_effective_llm_key() -> bool:
    return bool((effective_llm_endpoint()[2] or "").strip())


async def post_model(payload, *, timeout, purpose, protected=None):
    """The only model HTTP boundary. Audit must commit before transmitting.

    Restore only the response of this call, locally and before existing exact
    evidence/number validators. Restored response bodies are never audit metadata.
    """
    from app.core.db import get_sessionmaker
    from app.core.egress_models import LlmCallAudit

    settings = get_settings()
    ctx = egress_context.get()
    eff_base_url, eff_model, eff_api_key, is_org_custom = effective_llm_endpoint(
        str(payload.get("model") or "") or None
    )
    if not eff_api_key and ctx.has_org_context and not settings.allow_platform_llm_fallback:
        raise LlmUnavailableError(
            "请在右上角「账号与企业设置 → 本企业模型接口」中配置贵司自有模型密钥后再发起生成或问答",
            kind="missing_api_key",
        )
    factory = ctx.session_factory or get_sessionmaker()
    redactor = Redactor(ctx.aliases)
    safe_payload = dict(payload)
    if is_org_custom and eff_model:
        safe_payload["model"] = eff_model
    if settings.llm_redaction == "on":
        safe_payload["messages"] = []
        for original in payload.get("messages", []):
            message = dict(original)
            content = message.get("content", "")
            try:
                parsed = json.loads(content)
            except (ValueError, TypeError):
                message["content"] = redactor.tree(content)
            else:
                message["content"] = json.dumps(redactor.tree(parsed), ensure_ascii=False)
            safe_payload["messages"].append(message)
    fingerprint = hmac.new(
        settings.jwt_secret.encode(),
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode(),
        hashlib.sha256,
    ).hexdigest()
    hits = dict(redactor.counts)
    if protected:
        hits["PREPROTECTED"] = len(protected)
    meta = dict(
        call_id=uuid.uuid4(),
        org_id=ctx.org_id,
        purpose=purpose,
        model=str(safe_payload.get("model", ""))[:200],
        input_hash=fingerprint,
        redaction_mode=settings.llm_redaction,
        redaction_hits=hits,
    )

    async def audit(stage, usage=None, duration=0):
        usage = usage or {}
        async with factory() as session:
            session.add(
                LlmCallAudit(
                    **meta,
                    stage=stage,
                    tokens_in=max(0, int(usage.get("prompt_tokens") or 0)),
                    tokens_out=max(0, int(usage.get("completion_tokens") or 0)),
                    duration_ms=duration,
                )
            )
            await session.commit()

    try:
        await audit("started")
    except Exception:
        logging.getLogger(__name__).warning("出站审计写入失败", exc_info=True)
        raise LlmUnavailableError(
            "模型出站审计不可用，未发送请求", kind="egress_audit_error"
        ) from None
    if not eff_api_key:
        raise LlmUnavailableError("智能分析服务尚未配置可用密钥", kind="missing_api_key")
    started = time.perf_counter()
    usage, stage = {}, "transport_error"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                eff_base_url + "/chat/completions",
                headers={"Authorization": f"Bearer {eff_api_key}"},
                json=safe_payload,
            )
        stage = "http_error"
        if response.is_success:
            body = response.json()
            if not isinstance(body, dict):  # 偶尔返回 200 但正文是 null：当作空回复，走重试
                body = {}
            raw_usage = body.get("usage")
            usage = raw_usage if isinstance(raw_usage, dict) else {}
            raw_choices = body.get("choices")
            if isinstance(raw_choices, list):
                for choice in raw_choices:
                    if not isinstance(choice, dict):
                        raise ValueError("模型返回项结构异常")
                    message = choice.get("message")
                    if not isinstance(message, dict):
                        continue
                    content = message.get("content")
                    if not isinstance(content, str):
                        continue
                    try:
                        parsed = parse_model_json(content)
                    except ValueError:
                        message["content"] = redactor.restore(content)
                    else:
                        restored_obj = redactor.restore(parsed)
                        message["content"] = json.dumps(restored_obj, ensure_ascii=False)
            response = httpx.Response(response.status_code, json=body, request=response.request)
            stage = "success"
        return response
    except (ValueError, KeyError, TypeError, AttributeError):
        stage = "response_format_error"
        raise
    finally:
        # A failed completion audit leaves a durable started record for investigation;
        # it cannot make an unaudited response usable by the pipeline.
        try:
            await audit(stage, usage, int((time.perf_counter() - started) * 1000))
        except Exception:
            raise LlmUnavailableError("模型出站结果审计不可用", kind="egress_audit_error") from None


@dataclass
class LlmResult:
    data: dict[str, Any]
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    model: str
    request_attempts: int = 1
    failures: list[dict] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


def parse_model_json(content: str) -> dict[str, Any]:
    """解析模型返回的 JSON;容忍思考块、代码围栏、前后说明文字与非法反斜杠转义(只修格式,不改内容)。"""
    text = _THINK_BLOCK_RE.sub("", content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
    elif "```" in text:
        m_fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
        if m_fence:
            text = m_fence.group(1).strip()

    def _loads(raw: str) -> Any:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return json.loads(_BAD_ESCAPE.sub(r"\\\\", raw))

    try:
        data = _loads(text)
    except json.JSONDecodeError:
        first, last = text.find("{"), text.rfind("}")
        if first >= 0 and last > first:
            data = _loads(text[first : last + 1])
        else:
            raise
    if not isinstance(data, dict):
        raise ValueError("模型未返回 JSON 对象")
    return data


async def call_llm_json(
    messages: list[dict[str, str]],
    *,
    temperature: float = 0.1,
    max_tokens: int = 6000,
    model: str | None = None,
    timeout: float | None = None,
    purpose: str = "analysis_json",
) -> LlmResult:
    """调用大模型并要求返回 JSON;格式异常或网络错误时重试一次,仍失败抛出 LlmUnavailableError。"""
    settings = get_settings()
    eff_base_url, eff_model, eff_api_key, is_org_custom = effective_llm_endpoint(model)
    if not eff_api_key:
        raise LlmUnavailableError("智能分析服务尚未配置可用密钥，请在账号与企业设置中配置本企业模型接口或联系管理员")
    requested_model = eff_model
    request_timeout = timeout if timeout is not None else settings.llm_analysis_timeout_seconds
    last_error = ""
    last_error_zh = "服务响应异常"
    error_kind = "model_unavailable"
    started = time.perf_counter()
    prompt_tokens = completion_tokens = 0
    failures = []
    for _attempt in range(MAX_ATTEMPTS):
        try:
            payload: dict[str, Any] = {
                "model": requested_model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
            }
            model_lower = (requested_model or "").lower()
            if _attempt == 0 and (not is_org_custom or any(k in model_lower for k in ("deepseek", "o1", "o3", "o4", "gpt-5"))):
                # 推理型模型默认会耗尽 max_tokens 而返回空内容,分析任务只需低强度推理；若第三方兼容网关拒绝扩展参数，第2次重试自动剥离
                payload["reasoning_effort"] = "low"
            if _attempt == 0 and "deepseek" in model_lower:
                payload["thinking"] = {"type": "disabled"}
            resp = await post_model(
                payload,
                timeout=request_timeout,
                purpose=purpose,
            )
            resp.raise_for_status()
            body = resp.json()
            if not isinstance(body, dict):
                raise ValueError("模型返回结构为空")
            usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
            prompt_tokens += int(usage.get("prompt_tokens") or 0)
            completion_tokens += int(usage.get("completion_tokens") or 0)
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError("模型未返回有效候选内容")
            choice = choices[0]
            if choice.get("finish_reason") == "length":
                raise ValueError("模型输出被长度上限截断")
            msg_obj = choice.get("message")
            raw_content = msg_obj.get("content") if isinstance(msg_obj, dict) else None
            if not isinstance(raw_content, str) or not raw_content.strip():
                raise ValueError("模型返回内容为空")
            data = parse_model_json(raw_content)
        except (httpx.HTTPError, LookupError, ValueError, TypeError, AttributeError) as exc:
            error_kind = (
                "model_unavailable" if isinstance(exc, httpx.HTTPError) else "model_format_error"
            )
            # Do not retain provider URLs, request headers or arbitrary response bodies.
            if isinstance(exc, httpx.HTTPStatusError):
                last_error = f"HTTP {exc.response.status_code}"
                if exc.response.status_code in (401, 402, 403):
                    last_error_zh = f"模型接口鉴权失败或账户余额不足（状态码 {exc.response.status_code}）"
                    failures.append({"attempt": _attempt + 1, "kind": error_kind, "reason": last_error})
                    break
                last_error_zh = f"上游服务繁忙（状态码 {exc.response.status_code}）"
            elif isinstance(exc, httpx.TimeoutException):
                last_error = "timeout"
                last_error_zh = "网络请求超时"
            elif isinstance(exc, httpx.HTTPError):
                last_error = "network_error"
                last_error_zh = "网络连接异常"
            elif isinstance(exc, ValueError) and str(exc) == "模型输出被长度上限截断":
                last_error = "output_truncated"
                last_error_zh = "生成篇幅达到单次长度上限截断"
            else:
                last_error = type(exc).__name__
                last_error_zh = "返回结构格式未通过核验"
            failures.append({"attempt": _attempt + 1, "kind": error_kind, "reason": last_error})
            continue
        return LlmResult(
            data=data,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            duration_ms=int((time.perf_counter() - started) * 1000),
            model=str(body.get("model") or requested_model),
            request_attempts=_attempt + 1,
            failures=failures,
        )
    raise LlmUnavailableError(
        f"智能分析服务暂时繁忙（已重试 {MAX_ATTEMPTS} 次：{last_error_zh}）",
        kind=error_kind,
        tokens=prompt_tokens + completion_tokens,
        failures=failures,
    )
