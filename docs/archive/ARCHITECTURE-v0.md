# 公司知识库架构提案 v0（讨论稿）

- 日期：2026-12-18
- 约束（用户确认）：**本地原件是唯一真源**（以后要放原理图等资产，做中央文件系统）；**不做全文 embedding**（换模型就要重建库，多模态/代码也不适合）；**高并发**；**低成本**；**自己开发**。
- 参考现状：20.38 上 SAG-Wiki 1.0.1（4,399 md + 459 PDF 的 213k chunks / FTS5 + JEV，1.1 GB）；本轮 13 题 + 7 条同义探针的评测结果（`~/Documents/DSH/sag-eval-20261216/`）。

---

## 0. 核心判断

1. **「检索」不是一件事。** 词面查找、规格事实、代码、图纸各用各的索引；一个向量空间解决不了全部。
2. **语义放在查询时解决，不放在建库时解决。**
   - 建库只做**确定性**的事：切块、抽词、抽表格、抽符号。
   - 「沉→重量」「续航→电池容量」靠 **实体/属性词典 + 查询规划（LLM 兜底）+ JEV/重排** 在查询时补。
   - 换模型只改查询层配置，**不重建索引**。
3. **索引是可丢弃的派生品。** 重建成本目标：全量 < 5 分钟（文本），单文件增量 < 1 秒，不依赖任何模型。
4. **模型调用要有预算和分层。** 不是所有查询都配 LLM/JEV：能用规则/结构化解决的走 fast 路径（零模型成本）。
5. **原始文件只增不改。** 所有派生数据（chunk、fact、符號、描述）都能从原件重算。

---

## 1. 总体架构

```
┌──────────────────────────── 资产层（唯一真源）────────────────────────────┐
│  /srv/kb/assets/                                                          │
│    products/  datasheets/  schematic/  guides/  faq/  code/ ...            │
│  manifest.jsonl: asset_id, path, sha256, mime, sku, category, locale,      │
│                  source_url, version, mtime, size                           │
│  浏览/下载：SMB / WebDAV / HTTP（只读）  ·  备份：restic 或 git             │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │  watch / scan（按 sha256 去重，增量）
┌───────────────────────────────▼────────────────────────────────────────────┐
│  解析 / 抽取（确定性为主，模型只做辅助，产物可重建）                        │
│   md/txt → 直读        pdf → MinerU / Docling（已有）                      │
│   表格 → spec_facts (product, attr, value, unit, evidence)                 │
│   原理图 → refdes/part/net/page/bbox + OCR 文字                           │
│   code → ripgrep 文本 + tree-sitter 符号（不做向量）                       │
│   图片 → OCR / VLM 描述（可选，文本化后入 FTS）                            │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ 产出：documents / chunks / facts / symbols
┌───────────────────────────────▼────────────────────────────────────────────┐
│  索引层（全部可从原件重建；版本化，原子切换）                              │
│  ① 文本索引 FTS5 / BM25   title+path+heading+body（中文分词）              │
│  ② 事实索引 SQLite        entities / spec_facts / attr_dict / documents    │
│  ③ 代码索引               rg 文本 + symbols + 路径                        │
│  ④ 图纸索引                refdes / part / net / page / bbox / OCR text    │
│  （可选、可无）小 embedding：产品/别名/标题 ~5k 条，秒级重建，仅作路由提示  │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │
┌───────────────────────────────▼────────────────────────────────────────────┐
│  查询层（查询规划 + 多路召回 + 重排 + 引用）                                 │
│   normalize → 实体链接(词典) → 意图/属性(词典) → 路由到 tool 并行          │
│   tools: search_fts | query_facts | search_code | search_schematic         │
│   merge → rerank(JEV，或本地 cross-encoder) → top-k + 引用(path/line/page)  │
│   fast 路径：规则命中 → 不调模型；deep 路径：LLM planner + JEV             │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │  HTTP / MCP (API key) / SSO 网关
                     DSH · chatbot · 内部网页 · 自动化脚本
```

---

## 2. 索引层：四类索引，各自独立

| 索引 | 载体 | 关键字段 | 解决 | 不用于 |
|---|---|---|---|---|
| **文本** | SQLite FTS5（BM25；可换 Tantivy） | path、title、heading（层级）、body、sku | 任意关键词/短语/引用定位 | 语义同义、聚合统计 |
| **事实** | SQLite 表 | entities（产品/别名/SKU/系列/品类）、spec_facts（product, attr, value, unit, evidence_chunk, confidence）、attr_dict（attr 的中文别名/单位/类型） | 属性精确查（重量、分辨率…）、比较、枚举、过滤 | 自由文本问答 |
| **代码** | ripgrep + tree-sitter（大仓可换 zoekt） | repo, commit, path, symbol, kind, line, signature | 符号/字符串/正则/路径查找、调用点定位 | 语义「这函数干啥」 |
| **图纸** | SQLite 结构化 + OCR 文本 | asset, page, refdes, part, net, bbox, text | 元件/位号/网络/页级定位 | 版图美观度/向量相似 |

**入索引的文本都先经过统一分词**（中文 jieba-like 或现有 SAG tokenizer；英文保留大小写折叠 + 连字符拆分，重写 `ESP32-S3` 为可查词项）。同义词不塞进索引，而是作为 `attr_dict.aliases` / `entity.aliases` 的**查询时数据**。

**Schema（最小集）**

```sql
assets(asset_id PK, sha256 UNIQUE, path, mime, size, mtime, source_url, version)
documents(doc_id PK, asset_id, title, sku, category, locale, series, status)
chunks(chunk_id PK, doc_id, heading_path, text, start_line, end_line, page)
chunk_fts  -- FTS5(contentless): path, title, heading, body
entities(product_id PK, name, sku, series, category, release_date, aliases_json)
spec_facts(product_id, attr_key, value_raw, value_num, unit, evidence_chunk_id, confidence)
attr_dict(attr_key PK, label_zh, aliases_json, unit, value_type)
schematics(schematic_id PK, asset_id, page, refdes, part, net, bbox, ocr_text)
code_symbols(repo, commit, name, kind, path, line, signature)
```

**可重建性**：`documents/chunks/spec_facts/schematics/code_symbols` 全部由 assets 计算得到；`manifest` 记 hash。任何模型变化只影响「抽取质量」，不改索引结构、不需要重新 embedding。

---

## 3. 查询流程：三层路由，成本随难度走

### 3.1 一次请求

```
q
 → normalize（大小写、标点、单位、全半角）
 → 实体链接：Aho-Corasick 命中 products/sku/alias 词典 → filters{product=CoreS3}
 → 意图/槽位：
     命中 attr_dict 别名（沉→weight、能撑多久→battery_life、闪存→flash）
       → 结构化查询：query_facts(product, attr)
     否则 → 文本查询：search_fts(q + 扩展词, filters)
     否则 → code / schematic 工具（按词面触发）
 → 候选合并去重 → 重排 → top-k + 引用
```

### 3.2 三层

| 层 | 触发 | 调用 | 目标时延 | 成本 |
|---|---|---|---|---:|
| **T0 fast** | 词典/规则命中（型号、属性、代码符号、位号） | SQL / FTS / rg，**不调模型** | p50<50ms、p99<200ms | ≈0 |
| **T1 mid** | T0 置信度低、召回少 | + 本地 cross-encoder 重排 top-30；或 JEV | p99<1s | 本地 CPU / JEV ¥0.002 级 |
| **T2 deep** | 对比、枚举、跨文档、口语提问 | LLM planner（拆 query+扩词）+ JEV（打分+按需扩词再查）+ 多轮 | 1–3s | 每次约 ¥0.005–0.01；限流 |

### 3.3 具体例子

| 查询 | 走法 | 命中 |
|---|---|---|
| 「CoreS3 机身有多沉」 | attr_dict `沉→weight` + entity CoreS3 → `spec_facts` → 72.7g | **不调模型** |
| 「CoreS3 一次充电能撑多久」 | `续航→battery_life/capacity` → facts；无则 BM25 扩 `电池容量` | 部分 |
| 「ESP32-S3 支持 Wi-Fi 6 吗」 | entity ESP32-S3 + BM25 PDF；JEV 判定 | deep |
| 「Core 系列都用到哪些主控」 | `series=Core` → SQL `GROUP BY attr_key='mcu'` | **结构化枚举** |
| 「CoreS3 和 Core2 屏幕区别」 | 两次 `query_facts(attr=lcd)` + 对比模板 | 结构化比较 |
| 「UIFlow2 怎么读 IMU 加速度」 | BM25 → 代码块；JEV | fast/deep |
| 「U5 的 GPIO35 接到哪」 | `schematics where refdes=U5 and net~GPIO35` | structured |
| 「uart_init 在哪被调用」 | code index: symbol + callers；rg | code |
| 「哪些原理图里有 ESP32-S3」 | `schematics where part like '%ESP32-S3%'` | structured |

**查询时语义的来源**（全部可热更新、不重索引）：
- `attr_dict` / `entities.aliases` / 同义词典（人工维护 + 从中文/英文/日文多语言文档对齐挖）
- LLM planner（只生成「选哪个 attr / 扩哪几个词 / 拆几个子查询」，不让它凭空回答）
- JEV（逐条判断证据是否回答问题；SAG2 已有）+ 可选 cross-encoder（query-time，无索引）
- **历史查询日志**：高频搜不到的词补进 alias；命中好的查询缓存

---

## 4. 高并发设计

### 4.1 读路径

- **只读索引 + 多进程**：每个 worker 打开同一份 `kb.sqlite` 的只读连接（WAL/mmap）；读不互锁。
- **无状态 API workers**（例如 4–8 个）挂 nginx / HTTP LB；worker 间不共享内存态；会话外置。
- **T0 零外呼**：不含模型的路径是纯本地 SQL/FTS，可横向扩（加 worker/加机器）。
- **外部调用隔舱**：T2 的 LLM/JEV 走独立的并发信号量 + 队列 + 预算；打满时自动返回 T0 结果（带 `degraded` 标志）。
- **缓存**：
  - exact query cache：`hash(normalized_query + filters + index_version)` → 结果，TTL；
  - `facts` 查询结果缓存（按 product/attr）；
  - 同一索引版本的 query plan / 扩展词缓存。
- **索引版本原子切换**：`kb-<version>.sqlite` 构建完成后 `current → kb-<version>.sqlite` 符号链接原子替换；新版本暖好再切，旧版本延迟删除 → 读写不阻塞、可回滚。

**实测（20.38，现有 SAG FTS5，Python 多线程只读 + bm25 排序 top5，13 条查询循环）**

| 线程 | QPS | p50 | p95 | p99 |
|---:|---:|---:|---:|---:|
| 1 | 641 | 0.6 ms | 6.5 ms | 7.4 ms |
| 4 | 1,986 | 1.0 ms | 7.5 ms | 10.4 ms |
| 8 | **2,594** | 1.8 ms | 10.0 ms | 15.7 ms |
| 16 | 1,900 | 6.5 ms | 23.7 ms | 30.4 ms |

→ **词法检索核在 20.38 上能扛千级 QPS**；真正瓶颈是模型调用和慢查询，不是 FTS。（这是裸 FTS 基准，不是完整 SAG 检索，需在正式服务上复测。）

### 4.2 写路径

- **单写者**（ingest worker）：扫描/监听 → 变更检测（sha256/mtime）→ 解析 → 写入新版本索引（临时库）→ 原子切换。
- 读请求永远只读 current；`sag add` 那种「一边写一边查」导致的锁竞争/状态卡住**不会发生**。
- 大 PDF / MinerU 的解析异步化，后台慢慢补，不阻塞基础文本入库（SAG-Wiki 的 progressive 思路）。

### 4.3 容量估算

- 当前：4,837 docs / 213k chunks / 1.1 GB（含 SAG 自带 chunk 结构）。
- 若到 10×：~2.1M chunks / ~11 GB；FTS5 仍单机可扛；查询 QPS 略降，可加只读副本或换 Tantivy。
- 外接模型只在 T1/T2：JEV 实测平均 **7.5k in + 108 out tokens/题 = ¥0.0022/题**（13 题实测，价格 $42/Btok）；T2 再加 planner 约 ¥0.001–0.003。**1 万次 deep 约 ¥50–100**；是固定月费 ¥816 的零头。

### 4.4 高并发下的成本闸门

- 每租户/每 Key 的 QPS + 每日 deep 次数配额；
- deep 结果按 query 文本缓存（同一问题重复问只算一次）；
- 低于置信度的 fast 结果标注「只做了词法检索」，不硬撑；
- 默认关闭「所有查询都 deep」。

---

## 5. 多模态（原理图）

**核心：不要试图用图像 embedding 做工程图检索**（符号、网络名、位号是结构化数据）。

- 原件：PDF/PNG/SVG 进 assets，保留页/裁片（bbox）。
- 派生：
  - `schematics(refdes, part, net, page, bbox, ocr_text)` → 从原理图 Markdown（现有 `references/docs/schematic/*.md` 已有 `| U5 | ESP32-S3 | 主控制器 |` 这种表）与 PDF 抽取。
  - OCR 文字（网络标号/芯片丝印）入 `ocr_text` FTS。
  - 可选：VLM 给整页写一段「这页是什么」自然语言 → 入文本索引。
- 查询路由：`"U5 是什么"` → refdes 查询；`"哪些图有 ESP32-S3"` → part 过滤；`"GPIO35 接到哪里"` → net 关联；`"找带以太网的图"` → 文本/描述；`"CoreS3 的 ILI9342C 是哪个脚"` → 需要 pin 表/网表，另建 pin 表。
- 后续可做：**图纸问答**（VLM 读图 + 引用 bbox）作为 T2 的独立 tool，不走向量召回。

## 6. 代码仓库

- 原样 git mirror（保留 commit/path）。**不 embedding**。
- 索引：`ripgrep` 文本（快、正则）；`tree-sitter` 符号（def/class/function/字段）+ 引用查询（树查询）+ 路径过滤；可加 `git log -S` 查历史。
- 查询：标识符精确搜索（`uart_init`）→ 定义 → 该函数体 → 调用点；自然语言问题用 LLM 转成符号/英文关键词再查。
- 规模大：换 **zoekt**（trigram 倒排，Google 的 code search）或建只读副本；设计里把「code search」作为一个独立 tool，不污染文本索引。
- 代码问答（「这块逻辑干嘛的」）→ 取到文件后由 Agent 读，属于生成层，不是检索层。

---

## 7. 评测与验收

- 现成基线：`sag-eval-20261216/queries.json` 13 题 + `synonym_probe.json` 7 题；已有火山、SAG、本地三套结果。
- 新增题类：枚举（q9）、对比（q8）——**用结构化检索验证**而非 BM25；代码类 3–5 题；原理图类 3–5 题。
- 指标：top-5 命中率、Top-1 命中、MRR/NDCG@5（gold 规则可沿用 `gold_rules.py`）、p50/p99 延迟、每秒可承载查询、**每题成本**、模型调用次数、缓存命中率。
- 验收线建议（讨论）：T0 语法题 100% 命中且 <100ms；语义同义词从 2✅2△3❌ 提升到 ≥5✅；同 13 题 top-5 ≥ 火山 10/13；deep 成本 ≤ ¥0.01/题。

---

## 8. 落地阶段（建议）

| 阶段 | 内容 | 产出 |
|---|---|---|
| **P0 资产层** | 目录整理（products/datasheets/schematic/guides/faq）、`manifest.jsonl`（sha256、sku、source_url、version）、去重（旧单份 MSM）、restic/git 快照、SMB/WebDAV | 中央文件库 v1（可先跑在当前 20.38 corpus 上） |
| **P1 文本检索 v1** | 重写轻量检索服务：自建 `chunks/chunk_fts`（BM25, 中文分词）+ `search_fts` API + MCP；分页/引用 | 可替代 SAG-Wiki 的 T0 |
| **P2 结构化事实** | 从规格表/原理图 md 抽 `spec_facts`；`entities` 来自 `product_collection_cn.json`；`attr_dict` 初版（30–50 常用属性 + 同义词）；`query_facts` API + 枚举/对比 | 解决同义+枚举+对比 |
| **P3 规划器** | 规则 planner（词典触发）+ LLM planner（兜底）+ JEV 重排；三层路由；缓存；预算 | 完整检索 API |
| **P4 多模态/代码** | `schematics` 表 + OCR；code rg/symbol 工具 | 覆盖原理图/代码 |
| **P5 并发与治理** | 多 worker、索引原子切换、压测、QPS/成本配额、访问日志、API key/RBAC | 可上内网服务 |

---

## 9. 需要拍板的问题

1. **目标并发**：峰值 QPS？同时在线用户？p99 目标？
2. **「不用全文 embedding」是否绝对**：是否允许**只**对 ~5k 产品/别名做小向量（秒级重建、仅做路由提示），还是完全零向量？（默认：不做，纯 BM25+词典+规划器）
3. 谁维护 `attr_dict` / 同义词（初始可自动候选+人工审 1 遍）
4. 中央库放 **NAS（3.6T 空闲、但 15.6GB 内存）** 还是 **20.38（16C/62G、磁盘 ~70G）**；检索服务建议 20.38（读本地盘）
5. 检索层是**新写轻量服务**（建议，Python/FastAPI + SQLite）还是 fork SAG-Wiki 的 Rust
6. 先用哪批数据做 P1/P2（建议：Core 系列 + 现有 13 题涉及的文档，1 天出结果）

---

## 附：为什么不做全文 embedding（决策记录）

- 换嵌入模型 = 全量 213k chunks 重算 + 建向量；`bge-m3` 与 `qwen3-embedding`、`doubao` 各不兼容 ⇒ 每换一次都要付一次钱、停一次服。
- 多模态：图/原理图进不了「文本向量」；CLIP 类向量对工程图符号、网络名检索很差。
- 代码：dense 检索对标识符、参数名、报错信息普遍不如 grep；代码语料还随 commit 快速变化，向量一致性问题更大。
- 语义 gap 不是只能靠 dense 补：**实体/属性词典 + 路由 + 结构化事实**能覆盖「有多沉」「哪个主控」这类；剩下的用 LLM planner 生成扩词 + JEV 重排，且**只在查询时**付费。
- 备选：如果将来确实要 dense，也应是**可选旁路**（对少量 catalog/FAQ 做），不进入主索引，不阻塞增量。

## 附：实测数字

- FTS5 并发（20.38，裸 FTS5 读 + BM25 排序 top5，`fts_bench.py`）：8 线程 **2,594 QPS**，p50 1.8ms / p99 15.7ms；16 线程 1,900 QPS。
- JEV 费用（13 题实测，$42/Btok）：平均 7,543 in + 108 out tokens/题 = **¥0.0022/题**；同候选上火山 rerank ¥0.0083/题。
- 火山 KB 固定月费 ¥816/月；SAG-Wiki deep 实测 1.4–2.7s/查询，fast ~0.2s；13 题 SAG 9/13 vs 火山 10/13；7 条同义探针 SAG deep 2✅2△3❌ vs 火山 5✅2△。
