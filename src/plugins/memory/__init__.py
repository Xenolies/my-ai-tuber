"""长期记忆插件。

提供 ``memory`` kind 抽象基类与具体实现：
  - BaseMemory：定义 store/recall/list_recent/clear 与消息路由
  - MilvusMemory：Milvus Lite + BGE-small 向量化 + 小 LLM 总结（可选）
"""
