# m5stack-knowledge-base

M5Stack 自建的企业级知识库：**本地原始文件为唯一真源**，为 Agent（HTTP / MCP）与内部网页提供可引用的检索。

> **状态：规划阶段（2026-12-18）** — 本仓库目前只有设计文档与少量基准脚本，**代码尚未开始**。欢迎在 issue / PR 里讨论设计。

## 目标与约束

- **本地原件、随时可取**：原始 md / PDF / 原理图 / 代码都在本地文件库，索引只是可丢弃的派生品
- **不建全文 chunk embedding**：换 embedding 模型不需要重建库；语义靠「标题 / heading / 属性标签」小向量层 + 结构化过滤 + 查询时 LLM/JEV
- **多源不混**：产品文档、PDF 数据手册、原理图、uiflow2 文档、代码仓库各为 collection，各自 root / 解析器 / 刷新策略
- **高并发、低成本**：词法核可横向扩；T0 零模型成本；模型调用分层 + 缓存 + 预算
- **增量更新**：每周新增产品、文档改内容，只重算改动的那几篇；任何更新都可回滚
- **精确过滤**：型号、`v0.1`/`v0.2` 版本、日期、作者都是结构化字段，硬过滤先于排序
- **约束性内容（Rules）**：提交规范等约束可被 agent 按 scope 查出、在动手前遵守

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | **总架构 v1.1**：资产层 → 小向量层 → 四类索引 → 查询路由 → 高并发 / 成本 → 落地阶段 |
| [docs/ACCESS-AND-FILES.md](docs/ACCESS-AND-FILES.md) | **权限与文件**：API Key scopes + 按 scope 的资源白名单（含**文档级写** `write_docs`）、返回字段与原始文件链接、上传写入、admin API（日志/审计/建 key）、原件 vs 派生文件布局 |
| [docs/METADATA-VERSIONS-RULES.md](docs/METADATA-VERSIONS-RULES.md) | **精确过滤**：型号 / 版本 / 日期 / 作者、日报、约束 Rules、`doc_key` upsert 更新语义 |
| [docs/CODE-REPO.md](docs/CODE-REPO.md) | **代码仓库**：初始化 / 索引（tree-sitter 符号 + refs + commit 历史）、四类查询、自然语言→符号链路、增量 sync |
| [docs/ALTERNATIVES.md](docs/ALTERNATIVES.md) | **候选方案对比**：火山 / WeKnora / SAG-Wiki / RAGFlow / FastGPT / MaxKB / Dify / Onyx / LightRAG… 为什么最后是自建 + 小向量层 |
| [docs/DECISION-LOG.md](docs/DECISION-LOG.md) | **讨论与决策记录**：时间线、终态决策速查、被撤回的想法、需求→设计对照 |
| [docs/EVALUATION.md](docs/EVALUATION.md) | **基线与实测**：SAG-Wiki vs 官方 MCP RAG vs 本地检索；同义探针；embedding 探针；FTS 并发；JEV 成本 |
| [docs/OPEN-QUESTIONS.md](docs/OPEN-QUESTIONS.md) | **待确认**的默认值 / 决策点（实现前请先看） |
| [docs/archive/ARCHITECTURE-v0.md](docs/archive/ARCHITECTURE-v0.md) | v0 草稿（已被 v1.1 取代，留作历史） |
| [benchmarks/fts_bench.py](benchmarks/fts_bench.py) | FTS5 并发基准脚本（复核 QPS 数字） |
| [benchmarks/queries-13.json](benchmarks/queries-13.json) | 13 题评测集（SAG-Wiki / 火山 / 本地 三路对比用） |

## 一图速览

```
sources/ (原件, 唯一真源) ── 确定性解析/抽取 ──▶ documents / chunks / spec_facts / schematics / code symbols
        │                                           │
        │                                    ┌──────▼──────────────────────────┐
        │                                    │ 4 类索引                         │
        │                                    │  ① FTS5 文本 (BM25)             │
        │                                    │  ② 结构化事实 (SQLite)          │
        │                                    │  ③ 代码 (rg + tree-sitter)      │
        │                                    │  ④ 图纸 (refdes/part/net)       │
        │                                    │  + 小向量层: 标题/heading/属性标签 │
        │                                    └──────┬──────────────────────────┘
        │                                           ▼
        │                     查询规划（词典/规则 → 结构化 → BM25 → LLM planner）→ 重排(JEV) → 引用
        │                                           ▼
        │                                   HTTP API  ·  MCP  ·  Web UI
```

三条最容易被问到的设计决定：

1. **为什么不做全文 embedding？** 换模型=重建全库；多模态/代码不适合。改用「小向量层（约 8 万条短文本，换模型分钟级重建）+ BM25 + 结构化事实 + JEV 重排」。
2. **同义词（“有多沉”→“重量”）怎么解？** 属性标签从规格表表头自动抽，对标签做 embedding；2026-12-18 的实测 4/4 top-1 命中（见 EVALUATION）。
3. **更新/防脏？** `doc_key` 唯一；同 doc_key 改内容 = revision+1，**同一事务里删旧 chunks/FTS 插新**；旧版只留档不索引；同 sha 去重，近似重复告警 + `supersede`。

## 规划阶段（P0–P6）

详见 [ARCHITECTURE.md §10](docs/ARCHITECTURE.md#10-评测与落地)。

| 阶段 | 内容 |
|---|---|
| P0 | 资产层：collections 目录 + manifest + sha256 去重 + 备份 |
| P1 | 文本检索：chunks + FTS5 + `POST /api/search` + MCP + 增量 upsert/删除 |
| P2 | 小向量 + spec_facts（表头抽属性）；query_facts |
| P3 | 查询规划：规则/实体/属性 → 结构化；LLM planner 兜底 + JEV 重排；三层路由 + 缓存 + 预算 |
| P4 | 文件 API + Web UI：文件树、预览、上传、搜索页、任务页 |
| P5 | 代码索引 + 原理图结构化索引 |
| P6 | 并发压测、索引原子切换演练 |

## 仓库结构（当前）

```
README.md
docs/
  ARCHITECTURE.md
  ACCESS-AND-FILES.md
  METADATA-VERSIONS-RULES.md
  CODE-REPO.md
  ALTERNATIVES.md
  DECISION-LOG.md
  EVALUATION.md
  OPEN-QUESTIONS.md
  archive/ARCHITECTURE-v0.md
benchmarks/
  fts_bench.py
  queries-13.json
```

## 参与开发

- 先读 [docs/OPEN-QUESTIONS.md](docs/OPEN-QUESTIONS.md) 与对应章节；有异议直接在 issue/PR 里提。
- 设计文档是当前唯一交付物；实现开始后，PR 请附上对应的设计章节链接与验证结果。
- 开发环境（内部）：检索机 16 vCPU / 62GB、NAS 存源文件；具体部署参数待 Q1/Q3 确认。

## License

尚未选定（待定）。
