"""S2-4 集成测试：DeepSeek API 真实连通性验证（仅发起一次真实调用）。

- 首次运行发起一条极短消息，记录成功与耗时；结果缓存到系统临时目录（24h 有效），
  后续全量回归直接复用，避免重复计费与重复联网（清单要求"只调用一次"）。
- API 不可用 / 未配置密钥时 SKIP 而非 FAIL，保证离线环境 pytest -q 仍能跑通。
  本次 S2 验收在当前环境要求该用例实际 PASS，报告中区分 PASS / SKIP。
"""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import pytest

from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.infrastructure.llm import (
    _PING_SYSTEM,
    _PING_USER,
    OpenAILlmAdapter,
)

pytestmark = pytest.mark.integration

_CACHE_PATH = Path(tempfile.gettempdir()) / "s2_deepseek_real_call.json"
_CACHE_TTL_SECONDS = 24 * 3600


def test_real_call_once():
    if _CACHE_PATH.is_file():
        data = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
        if time.time() - data.get("ts", 0) < _CACHE_TTL_SECONDS:
            # 缓存命中：复用首次真实调用结果，不再发起网络请求
            assert data["ok"] is True
            assert data["text"].strip()
            assert 0 < data["elapsed"] < 60
            print(
                f"[S2-4] 复用首次真实调用结果：耗时 {data['elapsed']:.2f}s，"
                f"返回={data['text'][:30]!r}"
            )
            return

    adapter = OpenAILlmAdapter()
    settings = adapter._settings
    secret = settings.llm_api_key.get_secret_value()
    if not secret:
        pytest.skip("未配置 LLM_API_KEY（离线环境跳过真实调用）")

    started = time.perf_counter()
    try:
        text = adapter.chat(_PING_SYSTEM, _PING_USER)
    except ServiceUnavailableError as exc:
        pytest.skip(f"DeepSeek API 不可用（离线环境跳过真实调用）: {exc}")
    elapsed = time.perf_counter() - started

    assert isinstance(text, str) and text.strip()
    assert elapsed < 60, f"调用超时: {elapsed:.2f}s"
    assert secret not in repr(adapter), "适配器 repr 不得包含密钥"

    _CACHE_PATH.write_text(
        json.dumps(
            {"ok": True, "text": text, "elapsed": elapsed, "ts": time.time()},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"[S2-4] 真实调用成功：耗时 {elapsed:.2f}s，返回={text[:30]!r}")
