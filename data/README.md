# data/ 目录说明（语料不随仓库发布）

本目录存放**第三方文献语料**，因版权原因**不入库**（见根目录 `.gitignore`）：

| 文件 | 说明 | 是否入库 |
|---|---|---|
| `*.pdf` | 期刊/出版社版权论文，用于文献检索（S3） | ❌ 不入库 |
| `知识库_chunks.jsonl` | 由上述论文切分出的全文切片（617 条 / 25 篇），属同源派生数据 | ❌ 不入库 |

## 为什么不入库

1. **版权**：论文 PDF 的复制与再分发需要授权，公开仓库传播属侵权风险；
   由其切分得到的 JSONL 仍是论文正文，风险等同。
2. **体积**：26 个 PDF 约 31 MB，且已在早期提交中出现过，故一并从版本库与历史中移除。

## 如何自备语料并复现

1. 将**你有权使用**的 PDF 放入本目录（文件名不限，`.pdf` 后缀）；
2. 入库到 Milvus Lite（写 `config/manifest.json`）：

   ```bash
   py -3.12 scripts/ingest.py --all
   ```

3. 若使用外部清洗过的切片（`chunk_id/doc_id/text/...` 字段），按既有 schema 重建库：

   ```bash
   py -3.12 scripts/import_to_milvus_lite.py data/知识库_chunks.jsonl milvus_medical.db --dry-run
   py -3.12 scripts/import_to_milvus_lite.py data/知识库_chunks.jsonl milvus_medical.db --reset
   ```

> 说明：Milvus 库（`milvus_*.db`）同样是本地生成物，不入库；缺失时向量检索会降级，
> 图谱问答（Neo4j）不受影响。
