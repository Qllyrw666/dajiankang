"""S5 单测：``RedisCacheAdapter``（CachePort 的 Redis 实现）。

验收：
- ``Answer`` ↔ JSON 往返无损（含证据、枚举、提示、降级标记）；
- fakeredis 测试替身下：命中 / 未命中 / TTL / 覆盖写 / 脏数据降级；
- 12.4 缓存故障：get/set/ping 全部吞异常，绝不阻断问答；
- 生产实现为真实 redis-py 协议、构造不触发连接、口令不出现在 repr；
- FR-029 并发去重**仅接口占位**：本批不实现 SETNX / 锁，
  ``CachePort`` 契约仍只有 get/set/ping（签名不变）；
- domain 层零 redis 依赖（分层守护）。

不连真实 Redis、不加载模型、不连 Neo4j、不动正式库与 .env。
"""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import MagicMock

import fakeredis
import pytest

from config.settings import PROJECT_ROOT, get_settings
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    DegradeReason,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.ports import CachePort
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle
from contexts.medical_qa.infrastructure.redis_cache import (
    RedisCacheAdapter,
    decode_answer,
    encode_answer,
)

pytestmark = pytest.mark.unit


def _rich_answer() -> Answer:
    bundle = EvidenceBundle()
    bundle.add(Evidence(
        content="难产的常见症状包括宫缩乏力",
        source_type=SourceType.KNOWLEDGE_GRAPH,
        source_name="知识图谱/Disease",
        locator="Disease.name=难产",
        score=1.0,
        metadata={"query_type": "disease_symptoms", "entity": "难产"},
    ))
    bundle.add(Evidence(
        content="高血压指南建议低盐饮食",
        source_type=SourceType.MEDICAL_DOCUMENT,
        source_name="指南.pdf",
        locator="第3页/块2",
        score=0.42,
        metadata={"kb_version": "abc123", "page": 3},
    ))
    a = Answer.success("这是回答正文。", evidence=bundle, query_type=QueryType.DISEASE_SYMPTOMS)
    a.add_notice("信息依据不足，请核实")
    a.degraded = True
    a.degrade_reason = DegradeReason.DOCUMENT_UNAVAILABLE
    return a


# ---------------- 编解码 ----------------

def test_answer_roundtrip_is_lossless():
    src = _rich_answer()
    out = decode_answer(encode_answer(src))
    assert out is not None
    assert out.text == src.text
    assert out.status is src.status
    assert out.reliability is src.reliability
    assert out.notices == src.notices
    assert out.disclaimer == src.disclaimer
    assert out.degraded is src.degraded
    assert out.degrade_reason is src.degrade_reason
    assert out.query_type is src.query_type
    assert len(out.evidence) == 2
    assert out.evidence.items[0].content == src.evidence.items[0].content
    assert out.evidence.items[0].source_type is SourceType.KNOWLEDGE_GRAPH
    assert out.evidence.items[0].metadata["entity"] == "难产"
    assert out.evidence.items[1].score == 0.42
    assert out.evidence.items[1].metadata["kb_version"] == "abc123"
    assert out.to_public_dict() == src.to_public_dict()


def test_encode_is_json_and_contains_no_secret():
    raw = encode_answer(_rich_answer())
    assert raw.lstrip().startswith("{")
    assert "password" not in raw.lower()


@pytest.mark.parametrize("bad", [
    "not-json", "{}", "[]", '{"text": 123}',
    '{"text": "x", "status": "NO_SUCH_STATUS"}',
    "",
])
def test_decode_bad_payload_returns_none(bad):
    assert decode_answer(bad) is None


def test_decode_skips_dirty_evidence_rows_instead_of_failing():
    """单条脏证据不应让整个缓存值失效：跳过该行，其余照常返回（12.4）。"""
    out = decode_answer(
        '{"text":"x","status":"ok","evidence":[{"content":1},'
        '{"content":"有效依据","source_type":"knowledge_graph"}]}'
    )
    assert out is not None
    assert len(out.evidence) == 1
    assert out.evidence.items[0].content == "有效依据"


def test_decode_tolerates_empty_evidence_and_missing_optional_fields():
    out = decode_answer('{"text":"ok","status":"ok","evidence":[]}')
    assert out is not None
    assert out.text == "ok"
    assert out.status is AnswerStatus.OK
    assert out.evidence.is_empty
    assert out.reliability is ReliabilityLevel.UNKNOWN


# ---------------- CachePort 契约（FR-029 仅接口占位） ----------------

def test_adapter_satisfies_cache_port_protocol():
    a = RedisCacheAdapter(client=fakeredis.FakeRedis(decode_responses=True))
    assert isinstance(a, CachePort)


def test_cache_port_signature_unchanged_and_no_lock_methods():
    """FR-029 仅接口占位：端口签名不变，且适配器不实现任何并发去重/锁逻辑。"""
    members = {name: fn for name, fn in CachePort.__dict__.items()
               if callable(fn) and not name.startswith("_")}
    assert set(members) == {"get", "set", "ping"}

    # 只比较参数名 / 默认值 / 个数，不受 `from __future__ import annotations`
    # 把注解变成字符串形式的影响
    def shape(fn):
        return [(p.name, p.default is not inspect.Parameter.empty)
                for p in inspect.signature(fn).parameters.values()]

    assert shape(members["get"]) == [("self", False), ("key", False)]
    assert shape(members["set"]) == [("self", False), ("key", False), ("value", False)]
    assert shape(members["ping"]) == [("self", False)]
    assert inspect.signature(members["get"]).parameters["key"].annotation in ("str", "'str'")

    a = RedisCacheAdapter(client=fakeredis.FakeRedis(decode_responses=True))
    for forbidden in ("setnx", "lock", "acquire", "dedupe", "inflight"):
        assert not hasattr(a, forbidden), f"本批不应实现并发去重: {forbidden}"


# ---------------- fakeredis 测试替身 ----------------

def test_hit_and_miss_with_fakeredis():
    c = fakeredis.FakeRedis(decode_responses=True)
    a = RedisCacheAdapter(client=c, ttl_seconds=60)
    key = "medical_qa:answer:v1:hash"
    assert a.get(key) is None
    a.set(key, _rich_answer())
    got = a.get(key)
    assert got is not None
    assert got.text == _rich_answer().text
    assert len(got.evidence) == 2
    assert c.ttl(key) == 60


def test_ttl_comes_from_settings_by_default():
    c = fakeredis.FakeRedis(decode_responses=True)
    a = RedisCacheAdapter(settings=get_settings(), client=c)
    a.set("k", Answer.success("t"))
    assert c.ttl("k") == get_settings().cache_ttl_seconds


def test_set_overwrites_and_ping():
    c = fakeredis.FakeRedis(decode_responses=True)
    a = RedisCacheAdapter(client=c)
    a.set("k", Answer.success("first"))
    a.set("k", Answer.success("second"))
    cached = a.get("k")
    assert cached is not None
    assert cached.text == "second"
    assert a.ping() is True


def test_corrupted_cached_value_is_treated_as_miss():
    c = fakeredis.FakeRedis(decode_responses=True)
    c.set("k", "{broken json")
    a = RedisCacheAdapter(client=c)
    assert a.get("k") is None


def test_key_prefix_exposed_for_cache_key_composition():
    a = RedisCacheAdapter(key_prefix="custom:")
    assert a.key_prefix == "custom:"
    assert RedisCacheAdapter().key_prefix == get_settings().redis_key_prefix


# ---------------- 12.4 缓存故障不影响问答 ----------------

def _broken_client() -> MagicMock:
    c = MagicMock()
    c.get.side_effect = ConnectionError("no redis")
    c.set.side_effect = ConnectionError("no redis")
    c.ping.side_effect = ConnectionError("no redis")
    return c


def test_get_failure_returns_none_not_raise():
    a = RedisCacheAdapter(client=_broken_client())
    assert a.get("k") is None


def test_set_failure_is_silent():
    a = RedisCacheAdapter(client=_broken_client())
    a.set("k", _rich_answer())  # 不得抛


def test_ping_failure_returns_false():
    a = RedisCacheAdapter(client=_broken_client())
    assert a.ping() is False


def test_encode_failure_is_silent():
    """Answer 里塞入不可序列化的 metadata 时，set 只记日志不抛。"""
    c = fakeredis.FakeRedis(decode_responses=True)
    a = RedisCacheAdapter(client=c)
    bundle = EvidenceBundle()
    bundle.add(Evidence("x", SourceType.TEMPLATE, metadata={"obj": object()}))
    a.set("k", Answer.success("t", evidence=bundle))
    assert c.get("k") is not None  # default=str 兜底，仍可写


def test_real_redis_client_is_lazy_and_repr_has_no_secret():
    """生产路径：未注入 client 时构造不发起连接，repr 不含口令。"""
    a = RedisCacheAdapter()
    assert a._client is None
    r = repr(a)
    assert "password" not in r.lower()
    assert "SecretStr" not in r
    assert "127.0.0.1" in r


def test_real_redis_client_disables_default_retry_for_fail_fast():
    """redis-py 8 默认 retries=10 + 指数退避：无服务时单次操作阻塞约 15s。

    缓存是可选能力（12.4），连续两次操作就能撑爆 30s 接口超时，因此适配器
    必须显式关闭重试；此处锁定构造参数，避免默认值回归。
    """
    a = RedisCacheAdapter()
    retry = a._get_client().get_retry()
    assert retry is not None
    assert retry.get_retries() == 0


# ---------------- 分层守护 ----------------

def test_domain_layer_has_no_redis_or_langgraph_dependency():
    """domain 层保持纯净：不得 import redis / fakeredis / langgraph。"""
    domain_dir = PROJECT_ROOT / "contexts" / "medical_qa" / "domain"
    forbidden = ("import redis", "from redis", "fakeredis", "langgraph")
    for path in sorted(domain_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in source, f"{path.name} 出现对 {token} 的依赖"


def test_redis_adapter_lives_in_infrastructure():
    module = Path(RedisCacheAdapter.__module__.replace(".", "/"))
    assert "infrastructure" in module.parts
