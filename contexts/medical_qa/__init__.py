"""medical_qa：大健康智能问答限界上下文。

分层依赖方向（严格单向）：
    interfaces -> application -> domain
    infrastructure -> domain（实现领域层定义的端口）
    fallback -> application / domain
domain 层不得 import 任何框架或外部服务客户端。
"""
