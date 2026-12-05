"""时延优化批次（2026-12-04）单测：关思考 / 字数硬约束 / 意图瘦身 / 预热 / 观测。

覆盖 ``docs/时延优化方案评审与修订_20261204.md`` 的 P0 项，全部使用替身，
不联网、不加载模型、不连 Neo4j / Milvus：

- P0-1：主链路 / 意图 / ping 三套客户端都关思考（``extra_body.thinking.type``）；
- P0-2：``answer_max_chars`` 落地——超长按句截断，``finish_reason=length`` 不静默；
- P0-3：doc/open 信号前置后**不再调 LLM 兜底**；意图结果正/负缓存；
- P0-4：预热步新增实体名称表与主客户端 warm，默认关闭、失败不影响；
- P0-5：``stage_ms`` 累计到 trace。
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from config.settings import Settings
from contexts.medical_qa.application.answer_generator import (
    GroundedAnswerGenerator,
    _strip_dangling_markup,
)
from contexts.medical_qa.domain.enums import EntityType, QueryType, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    EvidenceBundle,
    HealthEntity,
    Intent,
    Question,
)
from contexts.medical_qa.infrastructure import llm as llm_module
from contexts.medical_qa.infrastructure.document_store import DocumentStore
from contexts.medical_qa.infrastructure.llm import OpenAILlmAdapter
from contexts.medical_qa.infrastructure.llm_intent import LlmIntentRecognizer
from contexts.medical_qa.warmup import warm_service

pytestmark = pytest.mark.unit

DISEASE = EntityType.DISEASE


# ---------------- 通用替身 ----------------


class _FakeChatOpenAI:
    created: list[dict] = []
    reply = "  回答  "
    finish_reason = "stop"

    def __init__(self, **kwargs):
        _FakeChatOpenAI.created.append(kwargs)

    def invoke(self, messages):
        return SimpleNamespace(
            content=_FakeChatOpenAI.reply,
            response_metadata={
                "finish_reason": _FakeChatOpenAI.finish_reason,
                "token_usage": {"completion_tokens": 42},
            },
        )


@pytest.fixture
def fake_openai(monkeypatch):
    _FakeChatOpenAI.created = []
    _FakeChatOpenAI.reply = "  回答  "
    _FakeChatOpenAI.finish_reason = "stop"
    monkeypatch.setattr(llm_module, "ChatOpenAI", _FakeChatOpenAI)
    return _FakeChatOpenAI


def _settings(**kwargs) -> Settings:
    base = dict(_env_file=None, LLM_API_KEY=SecretStr("test-key"))
    base.update(kwargs)
    return Settings(**base)


def _intent() -> Intent:
    return Intent(
        query_type=QueryType.DISEASE_SYMPTOMS,
        subject=HealthEntity("难产", DISEASE),
    )


def _bundle(n: int = 3) -> EvidenceBundle:
    bundle = EvidenceBundle()
    for index in range(n):
        bundle.add(
            Evidence(f"难产的常见症状包括宫缩乏力{index}", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease")
        )
    return bundle


# ---------------- P0-1 关思考 ----------------


def test_main_client_disables_thinking_by_default(fake_openai):
    adapter = OpenAILlmAdapter(_settings())
    adapter.chat("sys", "user")
    kwargs = fake_openai.created[0]
    assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    # 字数上限下调后 max_tokens 同步收紧
    assert kwargs["max_completion_tokens"] == 512


def test_main_client_keeps_thinking_when_enabled(fake_openai):
    adapter = OpenAILlmAdapter(_settings(LLM_ENABLE_THINKING=True))
    adapter.chat("sys", "user")
    assert "extra_body" not in fake_openai.created[0]


def test_intent_client_uses_dedicated_budget_and_disables_thinking(fake_openai):
    adapter = OpenAILlmAdapter(_settings())
    adapter.chat_intent("sys", "user")
    kwargs = fake_openai.created[0]
    assert kwargs["max_completion_tokens"] == 64
    assert kwargs["timeout"] == 2.0
    assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}


def test_chat_records_finish_reason_and_usage(fake_openai):
    adapter = OpenAILlmAdapter(_settings())
    adapter.chat("sys", "user")
    assert adapter.last_finish_reason == "stop"
    assert adapter.last_usage.get("completion_tokens") == 42


def test_warm_uses_main_client_not_ping_client(fake_openai):
    adapter = OpenAILlmAdapter(_settings())
    assert adapter.warm() is True
    # 只构造了主客户端一套（ping 客户端延迟构造），因此不存在"预热错对象"
    assert len(fake_openai.created) == 1
    assert fake_openai.created[0]["max_completion_tokens"] == 512


# ---------------- P0-2 字数硬约束 ----------------


class _LlmStub:
    def __init__(self, text: str, finish_reason: str = "") -> None:
        self._text = text
        self.last_finish_reason = finish_reason
        self.calls: list[tuple[str, str]] = []

    def chat(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self._text


def test_long_answer_is_truncated_at_sentence_boundary():
    llm = _LlmStub("这是一句完整的回答。" * 60)
    gen = GroundedAnswerGenerator(llm, max_chars=200)
    out = gen.generate("难产有哪些症状", _intent(), _bundle())
    assert gen.last_truncated is True
    assert 0 < len(out) <= 201
    assert out.endswith("。"), "应在句末截断，不能在句子中间断开"


def test_length_finish_reason_triggers_truncation(caplog):
    llm = _LlmStub("甲" * 1000, finish_reason="length")
    gen = GroundedAnswerGenerator(llm, max_chars=150)
    out = gen.generate("难产有哪些症状", _intent(), _bundle())
    assert gen.last_truncated is True
    assert len(out) <= 151
    assert out.endswith("…"), "整段无标点时应加省略号提示不完整"


def test_truncation_strips_dangling_markdown_marker():
    """截断点落在 ``**`` 上时必须剥掉，否则页面出现"半截加粗"。"""
    assert _strip_dangling_markup("正文结束。**") == "正文结束。"
    assert _strip_dangling_markup("**要点**：内容结束。**") == "**要点**：内容结束。"
    assert _strip_dangling_markup("完整加粗**要点**") == "完整加粗**要点**"


def test_short_answer_is_untouched():
    llm = _LlmStub("简短回答。")
    gen = GroundedAnswerGenerator(llm, max_chars=450)
    assert gen.generate("难产有哪些症状", _intent(), _bundle()) == "简短回答。"
    assert gen.last_truncated is False


def test_fact_block_counts_against_evidence_budget():
    """fact_block 与证据共用预算：长事实块要挤掉后面的证据，而不是绕过预算。"""
    llm = _LlmStub("回答。")
    gen = GroundedAnswerGenerator(llm, evidence_char_budget=600, max_item_chars=400)
    bundle = _bundle(8)
    gen.generate("难产有哪些症状", _intent(), bundle, fact_block="事实" * 350)
    user = llm.calls[0][1]
    assert len(user) < 1200, "fact_block 必须计入同一预算"
    assert "8." not in user


# ---------------- P0-3 意图瘦身 ----------------


class _IntentLlm:
    """带 chat_intent 专用通道的替身（模拟真实适配器）。"""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    def chat_intent(self, system: str, user: str) -> str:
        self.calls += 1
        return self.reply

    def chat(self, system: str, user: str) -> str:  # pragma: no cover - 不应被调用
        self.calls += 1
        return self.reply


def test_intent_success_is_cached():
    llm = _IntentLlm('{"query_type":"disease_desc","entity":"高血压","entity_type":"disease"}')
    recognizer = LlmIntentRecognizer(llm)
    first = recognizer.recognize(Question.of("高血压日常注意什么？"))
    second = recognizer.recognize(Question.of("高血压日常注意什么？"))
    assert first is not None and second is not None
    assert llm.calls == 1, "同一问法第二次必须命中进程内缓存"


def test_intent_negative_result_is_cached():
    llm = _IntentLlm("这不是 JSON")
    recognizer = LlmIntentRecognizer(llm)
    assert recognizer.recognize(Question.of("胃胀气怎么办")) is None
    assert recognizer.recognize(Question.of("胃胀气怎么办")) is None
    assert llm.calls == 1, "负结果也必须缓存，避免模型不可用时每题都等超时"


def test_intent_recognizer_prefers_chat_intent_channel():
    llm = _IntentLlm('{"query_type":"disease_desc","entity":"高血压","entity_type":"disease"}')
    LlmIntentRecognizer(llm).recognize(Question.of("高血压是什么"))
    assert llm.calls == 1


def test_magicmock_llm_falls_back_to_chat():
    """替身（MagicMock）没有 chat_intent，必须自动回落 chat，不能抛。"""
    llm = MagicMock()
    llm.chat.return_value = '{"query_type":"disease_desc","entity":"高血压","entity_type":"disease"}'
    intent = LlmIntentRecognizer(llm).recognize(Question.of("高血压是什么"))
    assert intent is not None
    llm.chat.assert_called_once()


# ---------------- P0-3 / P0-5 编排 ----------------


def _service(*, hints=(), fallback: MagicMock | None = None):
    from contexts.medical_qa.composition import build_service

    order: list[str] = []
    kg = MagicMock()
    kg.query.return_value = [
        Evidence("难产的常见症状包括宫缩乏力", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease")
    ]
    docs = MagicMock()
    docs.search.return_value = []
    llm = MagicMock()
    llm.chat.return_value = "难产可能出现宫缩乏力，应及时就医。"
    cache = MagicMock()
    cache.get.side_effect = lambda _key: order.append("cache") or None
    cache.set.return_value = None
    rel = MagicMock()
    rel.check.return_value = ReliabilityLevel.SUPPORTED
    fb = fallback or MagicMock()
    fb.recognize.return_value = None
    entity_hints = MagicMock()
    entity_hints.resolve.side_effect = lambda _q: order.append("hints") or tuple(hints)
    entity_hints.known_names.return_value = ()
    svc = build_service(
        overrides={
            "kg": kg,
            "documents": docs,
            "llm": llm,
            "cache": cache,
            "reliability": rel,
            "intent_fallback": fb,
            "entity_hints": entity_hints,
            "kb_version_provider": lambda: "testkb",
        }
    )
    return svc, fb, entity_hints, order, docs


def test_doc_signal_skips_llm_intent_fallback():
    """「研究进展」必然改判 open_question，不必再花一次意图兜底。"""
    svc, fb, _hints, _order, _docs = _service(hints=(HealthEntity("高血压", DISEASE),))
    svc.ask("高血压的研究进展有哪些？")
    assert fb.recognize.call_count == 0


def test_non_signal_question_still_uses_llm_intent_fallback():
    """对照组：没有 doc/open 信号的低置信度问题仍要兜底改判（不能误伤）。"""
    svc, fb, _hints, _order, _docs = _service(hints=(HealthEntity("高血压", DISEASE),))
    svc.ask("高血压日常注意什么？")
    assert fb.recognize.call_count == 1


def test_cache_lookup_runs_before_entity_resolution():
    """缓存前移：命中不付实体识别（冷进程首次 5.16s）。"""
    svc, _fb, _hints, order, _docs = _service(hints=(HealthEntity("难产", DISEASE),))
    svc.ask("难产有哪些症状？")
    assert "cache" in order and "hints" in order
    assert order.index("cache") < order.index("hints")


def test_stage_timings_are_exposed_in_trace():
    svc, _fb, _hints, _order, _docs = _service(hints=(HealthEntity("难产", DISEASE),))
    _answer, trace = svc.ask_traced("难产有哪些症状？")
    stages = trace.get("stage_ms") or {}
    assert stages, "必须产生分段耗时"
    assert stages.get("retrieve", 0) >= 0
    assert "generate" in stages and "cache_lookup" in stages


def test_documents_skipped_while_warmup_running():
    """预热未完成时只答图谱：不与 BGE-M3 冷加载抢权重（首问 9.7s → 秒级）。"""
    svc, _fb, _hints, _order, docs = _service(hints=(HealthEntity("高血压", DISEASE),))
    svc.dependencies.warmup_done = lambda: False
    svc.ask("高血压的研究进展有哪些？")
    assert docs.search.call_count == 0


def test_documents_resume_after_warmup_done():
    """预热结束后恢复完整链路（跳过只是启动窗口内的一次性降级）。"""
    svc, _fb, _hints, _order, docs = _service(hints=(HealthEntity("高血压", DISEASE),))
    svc.dependencies.warmup_done = lambda: True
    svc.ask("高血压的研究进展有哪些？")
    assert docs.search.call_count == 1


# ---------------- P0-4 预热 ----------------


def test_warmup_adds_entity_names_and_llm_warm_steps():
    order: list[str] = []

    def _rec(name: str, result):
        def _fn(*_a, **_kw):
            order.append(name)
            return result

        return _fn

    deps = SimpleNamespace(
        cache=SimpleNamespace(ping=_rec("cache", True)),
        kg=SimpleNamespace(ping=_rec("graph", True)),
        entity_hints=SimpleNamespace(resolve=_rec("entity_names", (HealthEntity("高血压", DISEASE),))),
        documents=SimpleNamespace(ping=_rec("documents_ping", True), search=_rec("search", [])),
        llm=SimpleNamespace(ping=_rec("llm_ping", True), warm=_rec("llm_generate", True)),
    )
    report = warm_service(
        SimpleNamespace(dependencies=deps),
        include_entity_names=True,
        include_llm_warm=True,
    )
    assert [s.name for s in report.steps] == [
        "cache",
        "graph",
        "entity_names",
        "llm_generate",
        "documents",
    ]
    assert order == ["cache", "graph", "entity_names", "llm_generate", "documents_ping", "search"]


def test_warmup_new_steps_are_off_by_default():
    deps = SimpleNamespace(
        cache=SimpleNamespace(ping=lambda: True),
        kg=SimpleNamespace(ping=lambda: True),
        entity_hints=SimpleNamespace(resolve=lambda _q: ()),
        documents=SimpleNamespace(ping=lambda: True, search=lambda *_a, **_k: []),
        llm=SimpleNamespace(ping=lambda: True, warm=lambda: pytest.fail("默认不得烧 token")),
    )
    report = warm_service(SimpleNamespace(dependencies=deps))
    assert [s.name for s in report.steps] == ["cache", "graph", "documents"]


def test_warmup_entity_names_failure_does_not_break_other_steps():
    def _boom(_q):
        raise RuntimeError("neo4j down")

    deps = SimpleNamespace(
        cache=SimpleNamespace(ping=lambda: True),
        kg=SimpleNamespace(ping=lambda: True),
        entity_hints=SimpleNamespace(resolve=_boom),
        documents=SimpleNamespace(ping=lambda: True, search=lambda *_a, **_k: []),
        llm=SimpleNamespace(ping=lambda: True, warm=lambda: True),
    )
    report = warm_service(
        SimpleNamespace(dependencies=deps),
        include_entity_names=True,
        include_llm_warm=True,
    )
    step = next(s for s in report.steps if s.name == "entity_names")
    assert step.ok is False
    assert "llm_generate" in [s.name for s in report.steps], "单点失败不影响后续预热"


# ---------------- P1 BM25 加锁 ----------------


class _Bm25StoreStub:
    def __init__(self) -> None:
        self.fetches = 0

    def fetch_all(self, _fields):
        self.fetches += 1
        threading.Event().wait(0.02)  # 放大竞态窗口
        return [
            {
                "id": f"c{index}",
                "content": f"高血压 症状 头痛 {index}",
                "source_name": "文献A",
                "page": 1,
                "chunk_id": index,
            }
            for index in range(5)
        ]


def test_bm25_builds_only_once_under_concurrency():
    stub = _Bm25StoreStub()
    store = DocumentStore(
        store=stub,  # type: ignore[arg-type]
        embeddings=MagicMock(),
        settings=_settings(),
    )
    threads = [threading.Thread(target=store._ensure_bm25) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert stub.fetches == 1, "并发首调只能构建一份 BM25（预热 + 首问）"
    assert store.bm25_rebuilds == 1
