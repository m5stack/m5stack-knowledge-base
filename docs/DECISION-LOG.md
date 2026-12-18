# 讨论与决策记录（2026-12-15 ~ 12-18）

> 快速回放「讨论过什么、决定了什么、为什么」。详细设计看各文档；未定项看 [OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)。

## 0. 终态决策速查

| # | 议题 | 决定 | 文档 |
|---|---|---|---|
| D1 | 知识库底座 | **自建**；本地原件唯一真源、中央文件系统；不用商业托管 / 不用 WeKnora | [ARCHITECTURE](ARCHITECTURE.md), [ALTERNATIVES](ALTERNATIVES.md) |
| D2 | 语义召回 | **不做全文 chunk embedding**；小向量层 = 文档标题 ~4.8k + heading ~76k + 属性标签千级（约 8 万短文本，换模型分钟级重建） | [ARCHITECTURE §2](ARCHITECTURE.md), [EVALUATION §4](EVALUATION.md) |
| D3 | 索引 | BM25 FTS5 + 结构化事实 `spec_facts` + 代码（tree-sitter） + 图纸（refdes/part/net） | [ARCHITECTURE](ARCHITECTURE.md) |
| D4 | 多源 | **collection 各自独立**（products-docs / datasheets / schematic-desc / uiflow2-docs / code:repo / rules…），不混 | [ARCHITECTURE §3](ARCHITECTURE.md) |
| D5 | 文件 | `sources/` 原件；`derived/<sha256>/<parser>` 派生；`index/` 索引；派生可删可重建 | [ACCESS-AND-FILES §5](ACCESS-AND-FILES.md) |
| D6 | 更新/防脏 | `doc_key` 唯一 → upsert；同 doc_key 改内容 → 同事务删旧插新 → `revision+1`；旧版留档不索引；同 sha 去重、近似重复告警 + `supersede` | [METADATA-VERSIONS-RULES](METADATA-VERSIONS-RULES.md) |
| D7 | 精确过滤 | `product` / `version`（v0.1 vs v0.2）/ `doc_date` / `author` 都是**结构化字段 + hard filter**（先过滤再排序，不回退全量） | 同上 |
| D8 | 日报 | `doc_key = report:{author_id}:{report_date}`，一人一天一条；强制 `author + doc_date` filter | 同上 |
| D9 | 约束内容 | **Rules** 是一等文档类型；`applicable_rules(repo, path, action)` 确定性查询；skill/hook 软约束 + CI 硬校验 | 同上 §3 |
| D10 | 权限 | scopes（`search` / `files.read` / `write` / `admin.read` / `admin.write`）**按 scope 的资源白名单**；**文档级写 `write_docs`**；admin API/日志 | [ACCESS-AND-FILES](ACCESS-AND-FILES.md) |
| D11 | 代码 | 不 embedding；符号 + refs + 代码 FTS + commit 历史；LLM planner 把口语转标识符 | [CODE-REPO](CODE-REPO.md) |
| D12 | 并发/成本 | T0 零模型；T1/T2 JEV/LLM；缓存 + 预算 + 降级；只读多进程 + 索引版本原子切换 | [ARCHITECTURE §8-9](ARCHITECTURE.md) |
| D13 | 界面 | 自建轻量 Web UI（collections → 文件树 → 预览 → 搜索 → 任务 → admin）；HTTP API + MCP | [ARCHITECTURE §5](ARCHITECTURE.md), [ACCESS-AND-FILES](ACCESS-AND-FILES.md) |

---

## 1. 时间线

### 2026-12-15 — 需求起点

- 诉求：现有**火山知识库 RAG 解决不了多跳**；95% 的准确率其实来自 agent 用本地文档 skill；本地 skill 无法无限扩展，且**没有放 PDF 数据手册**；公司大量数据手册理论上该进知识库。
- 结论方向：要做一个**可扩展、能收 PDF 的自建知识库**。

### 2026-12-16 — 部署 SAG-Wiki + 基线评测 + 纠错

- 在内部测试机（20.38）部署 SAG-Wiki 1.0.1：4,399 md → 建库 23s；**不做 embedding、不调 LLM 建索引**（FTS5 + JEV）。
- 13 题三路对比：SAG-Wiki、火山知识库 MCP、本地 lookup。首轮 SAG 10/13 = 火山 10/13，但**语料不对等**（SAG 只有 1 份测试 PDF）。
- 用户指出不公平 → 核实：火山 registry 有 **469 份 PDF**；下载成功 459 份（10 个源 URL 失效）；SAG 补 PDF 后重跑（索引未全部完成）：9/13。
- **撤回**：「PDF 正文不在火山检索层」「SAG 赢 PDF 手册题」的结论。
- 同义探针（7 条）：SAG deep 2✅2△3❌ vs 火山 5✅2△ → **纯 BM25 同义词弱**。
- 尝试「标题 embedding」是否可行 → 后续定案见 12-18。
- 同候选上 JEV vs 火山 rerank：JEV 排序更好（NDCG@5 0.951 vs 0.873），**¥0.0022/题** vs ¥0.0083/题。
- 后补：FTS5 并发 8 线程 2,594 QPS；属性/标题 embedding 探针。

### 2026-12-18 — 架构定稿讨论

1. **用户否定「全文 embedding / chunk 向量 hybrid」**：换模型要重建库、多模态（原理图）与代码都不适合。 → 改为**小向量层**（标题/heading/属性标签）；建库不依赖模型。
2. **「手工属性词典维护不完」** → 不手工造同义词：属性标签从**规格表表头自动抽**，查询时对标签做 embedding（4/4 top-1 命中）。
3. 明确**多源 collections**、**文件存储 / Web UI / 文件浏览**、**增量更新**（每周新品、文档修改）→ 写进 v1.1。
4. **权限细节**：按 key 能否拿到原始文件链接、能否写入；上传 PDF 后原件 vs 派生 md 的存放 → [ACCESS-AND-FILES](ACCESS-AND-FILES.md)。
5. **精确过滤 / 版本 / 时间 / 日报 / 约束 Rules / upsert 更新语义** → [METADATA-VERSIONS-RULES](METADATA-VERSIONS-RULES.md)。
6. **权限 v1.2**：读写分离（按 scope）；**同一 key 可「读产品文档 + 只写某一个 doc」**（`write_docs`）；admin API / 系统日志 / 建 key。→ [ACCESS-AND-FILES](ACCESS-AND-FILES.md) 更新。
7. **代码仓库**：初始化（tree-sitter 符号 + refs + commit 历史）、四类查询、自然语言→符号链路、增量 sync → [CODE-REPO](CODE-REPO.md)。
8. 方案对比 / 为什么不自研外选择 → [ALTERNATIVES](ALTERNATIVES.md)。

### 仓库

- 初始文档 → `7d3b761`（v1.1）
- 权限 v1.2 → `8c938b6`
- 代码仓库 → `f13f3ab`
- 候选方案对比、决策记录 → 后续 commit（见 git log）

---

## 2. 被撤回 / 被否定的想法（避免以后重踩）

| 想法 | 为什么否 |
|---|---|
| 用火山知识库当底座 + 加 JEV | 数据在云、拿不到原文件；后续还要放原理图等资产 → 做不了中央文件系统 |
| 「SAG 的 PDF 手册题更强」 | 当年 SAG 只有 1 份 PDF vs 火山 469 份，语料不对等；补齐后并未更强 |
| 全文 chunk embedding + BM25 hybrid（如 hybrid RAG） | 换 embedding 模型 = 213k chunks 重算重建；原理图/代码不适合；用户明确否 |
| 只对**标题**做 embedding | 实测标题向量只能路由到文档，区分不了属性（「有多沉」top1 是 `CoreS3 描述` 而非 `规格参数`）→ 还需**属性标签 embedding**；两层配合 |
| 手工维护同义词/属性词典 | 覆盖不全，维护不了 → 改为表头自动抽标签 + embedding 匹配 + LLM planner 兜底 |
| 再上 WeKnora / Dify / Onyx 当中央库 | 要么重，要么不是为「原件为源」设计；没有同时满足约束的现成平台 |
| 「先 DELETE 再 POST 新增」当更新 | 中间空窗 + 容易重复 → 改为 `doc_key` upsert、同事务替换 |
| 用 20.38 当源文件存储/长期仓库 | 磁盘紧张、是服务机；源放 NAS，检索机读本地镜像 |
| 对代码行做 embedding | 代码语义少、标识符精确匹配更可靠；改用 symbol/AST/grep/commit + LLM planner |

---

## 3. 需求 → 设计 对照（traceability）

| 用户提出的要求 | 落在哪 |
|---|---|
| 本地原件、中央文件系统、以后放原理图 | ARCHITECTURE §1/§3、ACCESS-AND-FILES §5 |
| 多跳检索 | ARCHITECTURE §4（JEV 多轮扩词）；EVALUATION |
| PDF 数据手册 | ARCHITECTURE §3.2 datasheets collection（MinerU） |
| 同义词 / 口语 → 小向量层（标题/heading/属性标签） | ARCHITECTURE §2、EVALUATION §4 |
| 高并发、低成本 | ARCHITECTURE §8-9、EVALUATION §5-6 |
| 多源不混 | ARCHITECTURE §3 collections |
| 文件怎么存、API/网页、谁给链接 | ACCESS-AND-FILES |
| 按 key 控制链接 / 写入；文档级写；admin API | ACCESS-AND-FILES v1.2 |
| 型号 / v0.1 v0.2 / 日期精确过滤；日报 | METADATA-VERSIONS-RULES §1-2 |
| 约束性内容（提交规范等）约束 agent | METADATA-VERSIONS-RULES §3 |
| 文档修改/新增不能越堆越脏 | METADATA-VERSIONS-RULES §4 |
| 代码仓库怎么初始化、怎么检索 | CODE-REPO |
| 有更好的项目吗 / 为什么自建 | ALTERNATIVES |
| 所有未定默认值 | OPEN-QUESTIONS |

---

## 4. 可能还会被问到的「为什么」

- **为什么不做向量数据库？** 不是永远不做；是不做**全文 chunk** 向量。小向量层（8 万短文本）用内存/numpy 就够了，不需要独立向量库。
- **为什么 FTS5 而不是 Elasticsearch？** 当前 213k chunks / 1.1GB，8 线程 2,594 QPS 足够；单文件、零运维。真到了瓶颈再换 Tantivy/ES（接口隔离）。
- **JEV 会不会太贵？** 实测 ¥0.0022/题（不是论文的 ¥0.031）；只有 T1/T2 才调用，T0 零模型。
- **为什么不直接用 RAGFlow？** 见 ALTERNATIVES §2-3：重、要另一套 ingestion、难满足原件/无全文向量/多源/文档级权限。
- **为什么不做 RBAC？** 当前权限是 API key + scope + 资源白名单；Web 登录会做 role→scope 映射（Q26）。组织级 RBAC/SSO 未定。
