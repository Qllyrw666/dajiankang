"""S5：``CachePort`` 的 Redis 实现（FR-028 / 12.4 / 13.3 / 决策表第 4 项）。

设计约束：
- 实现 ``domain.ports.CachePort`` 的 ``get`` / ``set`` / ``ping``，**签名不变**；
- **domain 层不依赖 redis**：``redis`` 只在本模块（infrastructure）导入；
- 生产使用真实 redis-py 客户端，连接参数全部来自 ``config.Settings``
  （口令为 ``SecretStr``，不进代码 / 日志）；构造不触发连接，首次调用才懒连接；
- **12.4 缓存故障不得影响问答**：``get`` 失败返回 ``None``、``set`` 失败静默、
  ``ping`` 失败返回 ``False``，任何异常都不向上传播；
- 值序列化为 JSON（``Answer`` 往返），脏数据 / 反序列化失败一律视为「未命中」；
- **FR-029 并发同问去重：本批按用户裁决「仅接口占位」，不实现 SETNX / 锁逻辑**，
  逻辑留待后续批次（见 ``docs/开发计划.md``）。本模块只提供 ``CachePort`` 契约实现。

测试替身：单测注入 ``fakeredis.FakeRedis``（与 redis-py 同协议）验证真实行为；
生产实现始终是真实 redis-py，``fakeredis`` 不是生产实现、也不是「进程内 TTL」方案。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    DegradeReason,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle

logger = get_logger(__name__)

__all__ = ["RedisCacheAdapter", "encode_answer", "decode_answer"]


# ---------------- Answer <-> JSON（缓存值编解码） ----------------

def encode_answer(answer: Answer) -> str:
    """把 ``Answer`` 无损编码为 JSON 字符串（枚举取 value，证据逐条展开）。"""
    payload: dict[str, Any] = {
        "text": answer.text,
        "status": answer.status.value,
        "reliability": answer.reliability.value,
        "notices": list(answer.notices),
        "disclaimer": answer.disclaimer,
        "degraded": bool(answer.degraded),
        "degrade_reason": answer.degrade_reason.value,
        "query_type": answer.query_type.value if answer.query_type else None,
        "evidence": [
            {
                "content": e.content,
                "source_type": e.source_type.value,
                "source_name": e.source_name,
                "locator": e.locator,
                "score": float(e.score),
                "metadata": dict(e.metadata),
            }
            for e in answer.evidence.items
        ],
    }
    # default=str 兜底 metadata 里可能出现的非 JSON 原生类型；不泄露任何敏感信息
    return json.dumps(payload, ensure_ascii=False, default=str)


def decode_answer(raw: str) -> Answer | None:
    """JSON → ``Answer``；任何缺字段 / 类型异常 / 脏数据都返回 ``None``（视为未命中）。"""
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            return None
        # L-7：空文本不是有效回答（脏缓存会导致 200 + 空 answer）
        if not data["text"].strip():
            return None

        bundle = EvidenceBundle()
        for item in data.get("evidence") or []:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            meta = item.get("metadata")
            bundle.add(
                Evidence(
                    content=content,
                    source_type=SourceType(str(item.get("source_type") or SourceType.TEMPLATE.value)),
                    source_name=str(item.get("source_name") or ""),
                    locator=str(item.get("locator") or ""),
                    score=float(item.get("score") or 0.0),
                    metadata=meta if isinstance(meta, dict) else {},
                )
            )

        return Answer(
            text=data["text"],
            status=AnswerStatus(str(data.get("status") or AnswerStatus.OK.value)),
            evidence=bundle,
            reliability=ReliabilityLevel(
                str(data.get("reliability") or ReliabilityLevel.UNKNOWN.value)
            ),
            notices=[str(n) for n in (data.get("notices") or [])],
            disclaimer=str(data.get("disclaimer") or ""),
            degraded=bool(data.get("degraded", False)),
            degrade_reason=DegradeReason(
                str(data.get("degrade_reason") or DegradeReason.NONE.value)
            ),
            query_type=(
                QueryType(str(data["query_type"])) if data.get("query_type") else None
            ),
        )
    except Exception as exc:
        # 只记类型，绝不把缓存内容写入日志
        logger.debug("缓存值解码失败，视为未命中: %s", type(exc).__name__)
        return None


# ---------------- CachePort 实现 ----------------

class RedisCacheAdapter:
    """真实 redis-py 客户端实现的 ``CachePort``；构造不发起任何网络请求。

    ``client`` 可注入（供单测使用 ``fakeredis.FakeRedis`` 或 mock）；
    未注入时按 ``Settings`` 的 ``REDIS_*`` 配置懒构造真实客户端。
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any | None = None,
        ttl_seconds: int | None = None,
        key_prefix: str | None = None,
        breaker_cooldown_seconds: float | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._client = client
        self._ttl = max(1, int(ttl_seconds if ttl_seconds is not None else self._settings.cache_ttl_seconds))
        self._key_prefix = (
            self._settings.redis_key_prefix if key_prefix is None else str(key_prefix)
        )
        # 熔断状态：一次失败即在冷却期内短路，避免「每次问答白等 connect_timeout」
        cooldown = (
            self._settings.redis_breaker_cooldown_seconds
            if breaker_cooldown_seconds is None
            else breaker_cooldown_seconds
        )
        self._breaker_cooldown = max(0.0, float(cooldown))
        self._breaker_lock = threading.Lock()
        self._breaker_until = 0.0
        self.trip_count = 0
        # 懒建客户端需要与并发首调竞争：接口层用 asyncio.to_thread 并发执行问答，
        # 无锁时每个线程都会新建一个连接池，只有一个能被回收。
        self._client_lock = threading.Lock()
        self._closed = False

    def __repr__(self) -> str:
        # 不含口令 / 连接串 / 内部客户端对象
        return (
            f"RedisCacheAdapter(host={self._settings.redis_host!r}, "
            f"port={self._settings.redis_port}, db={self._settings.redis_db}, "
            f"ttl={self._ttl})"
        )

    @property
    def key_prefix(self) -> str:
        return self._key_prefix

    def _get_client(self) -> Any:
        client = self._client
        if client is not None:
            return client
        with self._client_lock:
            # 双检锁：并发首调只能建一个客户端（一套连接池）
            if self._client is None:
                if self._closed:
                    return None  # 已关闭：缓存按不可用处理，绝不重建连接池
                password = self._settings.redis_password.get_secret_value()
                self._client = redis.Redis(
                    host=self._settings.redis_host,
                    port=self._settings.redis_port,
                    db=self._settings.redis_db,
                    password=password or None,
                    socket_timeout=self._settings.redis_socket_timeout_seconds,
                    socket_connect_timeout=self._settings.redis_socket_connect_timeout_seconds,
                    # redis-py 8 默认 Retry(ExponentialWithJitterBackoff, retries=10)：
                    # 无服务时单次 ping/get 会阻塞约 15s，问答链两次即超过 30s 接口超时。
                    # 缓存是可选能力（12.4），必须快速失败 → 默认不重试。
                    retry=Retry(NoBackoff(), max(0, int(self._settings.redis_max_retries))),
                    decode_responses=True,
                )
            return self._client

    def get(self, key: str) -> Answer | None:
        """读缓存；任何故障（含无 Redis 服务）返回 ``None``，绝不阻断问答（12.4）。"""
        if self._closed or self._breaker_open():
            return None
        client = self._get_client()
        if client is None:  # 与 close() 竞态：按未命中处理
            return None
        try:
            raw = client.get(key)
        except Exception as exc:
            self._trip_breaker(exc)
            return None
        self._reset_breaker()
        if raw is None:
            return None
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except Exception:
                return None
        return decode_answer(raw) if isinstance(raw, str) else None

    def set(self, key: str, value: Answer) -> None:
        """写缓存；故障一律静默（缓存是性能优化能力，不影响问答）。"""
        if self._closed or self._breaker_open():
            return
        try:
            payload = encode_answer(value)
        except Exception as exc:
            logger.warning("缓存值编码失败，跳过写入: %s", type(exc).__name__)
            return
        client = self._get_client()
        if client is None:
            return
        try:
            client.set(key, payload, ex=self._ttl)
        except Exception as exc:
            self._trip_breaker(exc)

    def ping(self) -> bool:
        """健康检查（FR-030）；任何异常返回 ``False``，不抛。

        熔断打开时直接返回 ``False``（已知不可用），不再消耗一次连接超时。
        """
        if self._closed or self._breaker_open():
            return False
        client = self._get_client()
        if client is None:
            return False
        try:
            ok = bool(client.ping())
        except Exception as exc:
            self._trip_breaker(exc)
            return False
        if ok:
            self._reset_breaker()
        return ok

    def close(self) -> None:
        """释放连接池；幂等、异常静默，关闭后不再重建客户端（缓存按不可用处理）。

        生命周期由组合根 / 服务 ``close()`` 负责；适配器自身不做进程级清理。
        """
        with self._client_lock:
            self._closed = True
            client, self._client = self._client, None
        if client is None:
            return
        for method in ("close", "disconnect"):  # 注入的替身可能只实现其中之一
            fn = getattr(client, method, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
                break

    @property
    def is_closed(self) -> bool:
        return self._closed

    # ---------------- 熔断（12.4：故障快速失败，不拖慢问答） ----------------

    def _breaker_open(self) -> bool:
        """冷却期内视为「已知不可用」，远端调用直接跳过。"""
        if self._breaker_cooldown <= 0:
            return False
        with self._breaker_lock:
            return time.monotonic() < self._breaker_until

    def _trip_breaker(self, exc: BaseException) -> None:
        """一次失败即打开熔断；冷却期结束后放行一次探测。"""
        with self._breaker_lock:
            self._breaker_until = time.monotonic() + self._breaker_cooldown
            self.trip_count += 1
            trips = self.trip_count
        logger.warning(
            "缓存不可用（%s），%.0fs 内跳过缓存调用（第 %s 次）",
            type(exc).__name__,
            self._breaker_cooldown,
            trips,
        )

    def _reset_breaker(self) -> None:
        with self._breaker_lock:
            self._breaker_until = 0.0

    @property
    def breaker_is_open(self) -> bool:
        """供健康检查 / 运维观测：当前是否处于熔断冷却期。"""
        return self._breaker_open()
