"""组合能力评测基础设施（W1）。

**本包只服务评测，不进入生产装配**：
- ``rubric``：声明词表 + 一票否决 + `RUBRIC_VERSION`（测量工具，不是产品语义）；
- ``memory``：`InMemoryMemory`（离线跑多轮，不碰 sqlite）；
- ``recorder``：真机录制 / 离线重判（改 rubric 不用重跑模型）；
- ``cases``：`combo_cases.jsonl` 的用例模型与校验。

为什么 rubric 不放 `config/`、不放 `domain/`：
- 放配置 = 允许"调配置改过线率"，门禁失效（配置不发版、没有 diff）；
- 放领域 = 诱导生产代码去凑评测词表（反向拟合）。
"""

from __future__ import annotations

__all__ = ["rubric", "memory", "recorder", "cases"]
