"""S7：验收与评估（离线规则回归 + 在线黄金路径冒烟）。

本包只做「验收/评估」，不参与生产装配：
- ``fakes``：离线模式使用的确定性端口替身（不连 Neo4j / Milvus / BGE-M3 / DeepSeek / Redis）；
- ``cases``：36 条评估用例（18 类固定意图 × 2 条）；
- ``smoke_checks``：横向 smoke（容错 / 安全 / 体验类验收项）；
- ``evaluator``：规则打分与报告生成；
- ``acc_matrix.yaml`` + ``check_acc``：ACC-001~035 可执行验收矩阵与校验。

依赖方向：``eval`` 可以依赖 ``contexts``（评估需要真实装配与领域枚举），
但 ``contexts`` / ``scripts`` 不得反向 import ``eval``（由分层守护测试锁定）。
"""

from __future__ import annotations

__all__: list[str] = []
