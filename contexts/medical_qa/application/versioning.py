"""管线版本：回答 / 意图 / 检索 / 守卫四处任一改动都要让旧缓存失效。

背景：缓存键里的 ``answer_pipeline_version`` 过去取的是 prompt 哈希（``PROMPT_VERSION``），
只改提示词时能自动失效，但**改意图识别、检索策略或证据守卫时它不变**——部署后
用户仍会命中 TTL 内的旧错误答案（例如「低钙血症看什么科」答成内分泌科）。

做法：把四段版本拼起来取哈希。段落常量的 bump 责任写在各常量旁边，
提示词本身由调用方传入原文，因此改一个字也会变。

分层：本模块是纯常量 + 纯函数，不 import 任何 infrastructure。
``PIPELINE_VERSION`` 需要同时读 prompt 与意图 prompt，因此由组合根计算（组合根
是唯一允许同时 import application 与 infrastructure 的位置）。
"""

from __future__ import annotations

import hashlib

__all__ = ["RETRIEVAL_VERSION", "GUARD_VERSION", "pipeline_version"]

#: 检索策略版本：定向 facet 检索、关系可达性判定、反向查询等改动时 bump。
#: r2（2026-12-05）：多症状改为严格交集（hit == 症状数）、口语症状同义词扩展、
#: 相关依据闸门改按"证据是否指向主体"。检索语义变化，旧缓存必须失效。
RETRIEVAL_VERSION = "r2"

#: 证据守卫版本：面向闸门、数值守卫、定向名称守卫、句子剪除等改动时 bump。
GUARD_VERSION = "g1"

_SEPARATOR = "\x00"


def pipeline_version(*fragments: str) -> str:
    """按顺序把若干版本片段哈希成 8 位短版本号。"""
    payload = _SEPARATOR.join(str(fragment or "") for fragment in fragments)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
