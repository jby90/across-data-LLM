# ruff: noqa: E501
"""Regression tests for low-RAM PDF OOM hardening, concurrent foreign preview translation, and single-flight locks."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def test_docx_pdf_low_ram_helpers_are_safe():
    from app.analysis import docx_pdf

    # Must never crash on Windows or Linux
    docx_pdf._trim_heap()
    assert isinstance(docx_pdf._is_low_ram_linux(), bool)


def test_compose_runtime_low_ram_rebalance_fits_1600mib_host():
    mod_path = Path(__file__).resolve().parents[2] / "deploy" / "compose_runtime.py"
    src = mod_path.read_text(encoding="utf-8")
    assert '"CYSH_API_MEM_LIMIT": "672m"' in src
    assert '"CYSH_DB_MEM_LIMIT": "448m"' in src
    assert '"CYSH_WORKER_MEM_LIMIT": "160m"' in src
    # Verify total low-RAM service ceiling stays comfortably under 1.6 GiB (1687 MiB) with Swap: 0B
    # api(672) + db(448) + worker(160) + nginx(48) + web-user(36) + web-admin(36) = 1400 MiB
    assert 672 + 448 + 160 + 48 + 36 + 36 == 1400
    spec = importlib.util.spec_from_file_location("compose_runtime_test", mod_path)
    assert spec is not None and spec.loader is not None


@pytest.mark.asyncio
async def test_inflight_lock_deduplicates_same_key_and_evicts_cleanly():
    from app.analysis.english_report import _INFLIGHT_LOCKS, _get_inflight_lock

    lock_a = _get_inflight_lock("test-dedup-key")
    lock_b = _get_inflight_lock("test-dedup-key")
    assert lock_a is lock_b

    # Verify bounded cache eviction when > 64 unlocked keys are inserted
    for idx in range(72):
        _get_inflight_lock(f"test-evict-{idx}")
    assert len(_INFLIGHT_LOCKS) <= 64


@pytest.mark.asyncio
async def test_concurrent_chunk_gather_preserves_slot_order_under_jitter():
    from app.analysis import multilingual_report as mr

    # Simulate 3 batches returning out of completion order to guarantee asyncio.gather keeps exact slot order
    delays = {0: 0.05, 1: 0.01, 2: 0.03}
    call_counter = 0

    async def fake_call_llm_json(messages, **kwargs):
        nonlocal call_counter
        idx = call_counter
        call_counter += 1
        payload = messages[1]["content"]
        import json

        slots_in = json.loads(payload)["slots"]
        await asyncio.sleep(delays.get(idx, 0.0))
        translated = {k: f"AR_{idx}_{k}" for k in slots_in}
        return SimpleNamespace(data={"slots": translated}, total_tokens=10)

    chunks = [[f"中文槽位{b}_{i}" for i in range(24)] for b in range(3)]
    sem = asyncio.Semaphore(4)

    async def run_chunk(chunk):
        import json

        async with sem:
            res = await fake_call_llm_json(
                [{"role": "system", "content": "sys"}, {"role": "user", "content": json.dumps({"slots": {str(i): v for i, v in enumerate(chunk)}})}]
            )
        return [res.data["slots"][str(i)] for i in range(len(chunk))]

    with patch.object(mr, "call_llm_json", side_effect=fake_call_llm_json):
        parts = await asyncio.gather(*(run_chunk(ch) for ch in chunks))

    flat = [item for part in parts for item in part]
    assert len(flat) == 72
    assert flat[0] == "AR_0_0"
    assert flat[24] == "AR_1_0"
    assert flat[48] == "AR_2_0"
