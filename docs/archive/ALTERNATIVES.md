# 候选方案对比与适用边界

> v1.3 · 2026-12-18。以下平台数据沿用早期方案调研，星标只作历史参考。首版优先验收原件入库、精确查找、授权下载和版本追溯。v2 已在指定公开资料上启用[短标题向量与 JEV](../RETRIEVAL-V2.md)。
> 配套：[ARCHITECTURE.md](../ARCHITECTURE.md) / [EVALUATION.md](../EVALUATION.md)。

## 0. 我们的硬约束

1. **本地原件是唯一真源**（以后要放原理图等资产，做中央文件系统）——商业托管、拿不到原件的方案直接出局。
2. **不做全文 chunk embedding**（换模型=重建库；多模态/代码不适合）。
3. 高并发、低成本；多源不混；精确过滤（型号/版本/日期）。
4. 权限（按 key 控制链接/写入/文档级写）、约束 Rules、代码仓库、增量更新要能做到。

## 1. 排除了什么，为什么

| 方案 | 时间点 | 结论 / 原因 |
|---|---|---|
| **火山方舟知识库**（现用商业） | 一直 | **排除**。数据在云、拿不到原始文件，做不了「中央文件系统」；且无法放原理图等原始资产。它作为评测基线：0.92s/查询、13 题 top-5 10/13 |
| **WeKnora**（v0.9.1，39.7k★，自定义许可） | 12-03 部署，12-15 卸载 | **排除**。5 个容器太重，体验不好；已卸载（备份在内部） |
| **SAG-Wiki**（v1.0.1，2.2k★，MIT） | 12-16 部署 | **保留为基线/参照**。轻量（Rust + SQLite FTS5 + JEV，无 embedding，1.1 GB/213k chunks），13 题 top-5 与火山打平（10/13 vs 10/13）；但**同义检索弱**（7 题 2✅2△3❌）、无 RBAC / 多源 / 文档级权限。作为词法核的参考实现 |
| **RAGFlow**（v1.1.0，95.7k★，Apache-2.0） | 12-18 调研 | **最接近的现成替代，可做试点，不默认选**。DeepDoc 版面/表格/OCR 最强；默认混合检索（关键词+向量，可选 rerank）；有 HTTP API + MCP。但重（ES/MySQL/MinIO/Redis，16GB+），且是另一套完整 ingestion，和「本地原件 + 小向量 + 结构化事实」的路线要二选一 |
| FastGPT（v4.18.3，30.2k★，Apache+附加条款） | 12-18 调研 | 知识库问答 + 工作流，中等重量；偏产品平台，不适合当「中央文件库」 |
| MaxKB（v3.0.0，23.4k★，GPL-3.0） | 12-18 调研 | 轻量企业问答；**GPL-3.0** |
| Dify（1.21.0，163k★，Apache+附加条款） | 12-18 调研 | LLM 应用/工作流平台，**知识库不是主线**；不是被选来当 KB |
| AnythingLLM（v1.21.0，69.4k★，MIT） | 12-18 调研 | 轻量自托管文档聊天；不是企业级知识库 |
| Onyx（v5.2.9，33.9k★，社区版+企业版） | 12-18 调研 | 企业搜索，连接器最全，但 Vespa 等很重；不适合当「中央文件库」 |
| LightRAG（v1.5.9rc2，41.2k★，MIT） | 12-18 调研 | 图检索库，需要 LLM 抽实体；不满足「建索引不依赖模型」 |
| OpenViking（v0.5.9，43.8k★，AGPL-3.0） | 已部署（记忆层） | 是 agent 上下文/记忆库，不是文档知识库；职责不重合 |
| Khoj（AGPL-3.0，38.5k★） | — | 个人 second brain；最后一个 release 是 2026-03 的 beta，不合适 |

**解析器**（可单独用）：MinerU（85.4k★，v2.5 VLM）、Docling（72.1k★，MIT）、markitdown（202k★，MIT）。

## 2. 为什么先建文件目录和轻量检索服务

- 文件目录要能交付原始文件，区分工程与导出件，并将授权绑定到具体修订。现有评估没有证明上述候选平台可直接满足这些要求。
- 首版可复用现有产品目录、文档、生成的原理图描述与手册清单，但仍须逐项确认原件和对应版本。文件查询直接查清单，独立于 PDF 转换与语义模型。
- 代价是自行维护授权、版本、备份、文件交付和检索。先验收 18 项合成文件用例与真实文件回读，只有发现可量化缺口再引入外部组件。

## 3. 什么时候值得回头再考虑 RAGFlow 等

- 团队想要**现成 GUI / 可视化运营**、不想写检索层；且接受多 4–5 个容器、16GB+、重新 ingestion → 可在 16C/62G 的测试机上单独试点，用同一套 13 题 + 7 同义题做 A/B，再决定。
- 如果「文档解析」是绝对主战场（复杂扫描表格），RAGFlow 的 DeepDoc 值得单独拿来对比；也可以**只用它的解析**、检索仍走自建。
- 如果只需要「小团队文档问答」、不要求多源/权限：AnythingLLM / FastGPT 更快。

## 4. 复评方式

文件场景使用[文件用例](../../benchmarks/file-queries.json)与同一批授权原件，比较选对文件、下载完整性、权限和回滚。问答用同一来源快照、评分依据与返回预算。小向量对照使用真实属性集合，服务吞吐包含授权和过滤，调用费用以核对后的实际计价单位计入。历史数据与适用边界见[评估计划](../EVALUATION.md)。

---

## 5. 2026-12-21 新发现（3 天增量；行业扫描，供后续评估）

**值得看 / 可借鉴**

| 项目 | ★ | 许可 / 版本 | 是什么 | 与我们的关系 |
|---|---:|---|---|---|
| [xerj-org/xerj](https://github.com/xerj-org/xerj) | 27.9k | Apache-2.0 · v1.0.0-rc.107（12-13） | 单 Rust 二进制的 AI 搜索引擎：autoindex 目录 → BM25 + kNN + hybrid + 代码搜索 + agent memory + MCP + Elasticsearch 兼容 API | 形态最像我们 T0 检索层；但 README 明说「one user on a dev machine」，**没有权限/多用户**；默认神经 embedding（可选 lexical）。可借鉴 autoindex/MCP 工具面与单二进制部署；不适合直接当公司多用户 KB |
| [MinishLab/semble](https://github.com/MinishLab/semble) | 6.6k | MIT · v0.9.2（12-15） | 面向 agent 的代码搜索：tree-sitter 分块 + 静态 Model2Vec 向量 + 词法融合，索引 ~500ms、查询 ~1ms，NDCG@10 0.856，MCP | **代码检索直接可抄的排序信号**：定义位加权、identifier stem、文件内多块 coherence、测试/legacy 降权；但它给代码块加静态 embedding（与我们「代码不 embedding」冲突），可作为可选实验/基准对比 |
| [run-llama/liteparse](https://github.com/run-llama/liteparse) | 13.8k | Apache-2.0 · v2.26（12-17） | 快而轻的 PDF 解析器：PDFium 文本+bbox（2–5ms/页）、Tesseract / 可选 OCR、md/json/text、Rust+Py+JS | 可当 **基础文字层**（比 MinerU 快很多）→ 表格/扫描复杂页再走 MinerU；给 `derived` 加一个 fast parser 选项 |
| [VectifyAI/OpenKB](https://github.com/VectifyAI/OpenKB) | 5.1k | Apache-2.0 · 7 月后未更新 | 用 LLM 把原始资料编译成 wiki（概念页/实体页/交叉链接）+ PageIndex 的 vectorless 推理检索；多模态；CLI + Web UI | 「把知识编译成 wiki 累积」的思路值得借鉴（比如约束/Rules、概念页）；但 LLM 建库成本高、5 个月没更新，不做主线 |

**Agent memory 继续是热点（另一层，不改变我们文档知识库路线）**

- [hindsightai/hindsight](https://github.com/hindsightai/hindsight) 75.5k★ MIT（12-19）— agent memory that learns；LongMemEval SOTA
- [TencentCloud/TencentDB-Agent-Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) 31.6k★ MIT — 团队级 memory hub（把会话/任务变成团队记忆；支持 Hermes/DSH 等）
- [topoteretes/cognee](https://github.com/topoteretes/cognee) 34.1k★ Apache-2.0 — docs/code→知识图谱 memory SDK
- [nashsu/llm_wiki](https://github.com/nashsu/llm_wiki) 22.4k★（10-21 后没动）、[SamurAIGPT/llm-wiki-agent](https://github.com/SamurAIGPT/llm-wiki-agent) 3.8k★ MIT — Karpathy LLM-Wiki 模式的文档→wiki 工具

**已有项目的更新**

- OpenViking **v0.5.10（12-21）**：统一元数据存储、ROOT 备份恢复、**精简开源 MCP 工具集**（`rule_search`/`get_acl` 等被移除、`forget`→`rm`、新增 `mv`）等 → 若升级到 0.5.10，要留意我们 MCP 工具集/技能的变化
- SAG-Wiki **v1.0.4（12-18）**：桌面端文件夹重命名、带图提问中断修复等小修（Linux 服务端无感）
- RAGFlow v1.1.0（12-07）不变；MinerU 4.4.6（12-13）；Docling v2.159.1（12-16）

**没找到的**：原理图/PCB 解析仍没有成熟开源项目（GitHub 上都是零散小仓库/YOLO+OCR 实验）→ 继续走我们自己的设计（先从 schematic-desc 的表格 + OCR 抽结构化）。

**结论**：不改变当前 v2 路线（首版以文件目录、精确查找、授权与版本追溯为主；v2 已在指定公开资料上启用短标题向量与 JEV）。值得吸收：`semble` 的代码排序信号（将来做代码符号索引时）、`liteparse` 的快速文字层、`xerj` 的 autoindex/MCP 形态；`xerj` / `RAGFlow` / `semble` 如前提出可作为对比或试点。
