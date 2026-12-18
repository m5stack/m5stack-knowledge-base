# 架构提案 v1.1

> 状态：**讨论稿**（2026-12-18）。配套：`ACCESS-AND-FILES.md`、`METADATA-VERSIONS-RULES.md`、`EVALUATION.md`、`OPEN-QUESTIONS.md`。

- 日期：2026-12-18
- 约束：本地原件是唯一真源（以后放原理图等资产，做中央文件系统）；**不做全文 chunk embedding**；高并发；低成本；自己开发。
- 修订记录：v1.1 补充「小向量层」、多源 collection、文件存储与 Web UI、增量更新、权限与文件布局、精确过滤/版本/时间/Rules/upsert 更新语义。旧版见 `archive/ARCHITECTURE-v0.md`。

---

## 0. v1.1 修订要点

| 主题 | 结论 |
|---|---|
| 同义词/语义 gap 怎么补 | **不手工造同义词。** 属性词表从规格表的**表头自动抽**（`产品重量/Flash/分辨率/…`）；查询时把 query **embedding** 去匹配这些标签——「有多沉」直接命中最像的 `重量`。已实测（见 §2） |
| 标题 embedding | **能，而且应该。** 但只做**小集合**：文档标题（4.8k）、章节 heading（76k 去重）、属性标签（千级）。换模型全量重算 **分钟级、几块钱**，不是 213k chunk 的全文向量。见 §2 |
| 文件存储、Web UI、多源组织 | 见 §3（资产层/collections）、§5（API + Web UI）。**products-docs / datasheets / schematic / uiflow2-docs / uiflow2-code 是不同 collection**，各有 root、解析器、分词器、刷新策略，默认不混 |
| 增量更新 | 见 §6：`hash 变更检测 → job → 按文档事务替换 chunks/facts → 原子提交 → 缓存失效`；模型变只重建小向量。每文档独立失败/重试 |

---

## 1. 设计原则

1. **原件不可变、索引可丢弃**：`assets` 是唯一真源，一切（chunk、facts、符号、向量）可从原件重算。
2. **全文不用向量**：正文字面匹配用 BM25；语义只投在**小而高杠杆**的集合（标题/heading/属性标签/别名）。
3. **建库与查询解耦**：库里的东西不依赖查询时模型；查询时模型可换，零重建。
4. **按源自治**：一个 collection 一套 root/parser/schema/refresh；跨 collection 搜索是显式的「互操作」，不是把东西混在一起。
5. **更新按文档粒度**：每周新增/改文档 → 只重算那几篇，不重建全库。
6. **模型调用有预算**：T0 零模型；T1/T2 配额 + 缓存 + 降级。

---

## 2. 小向量层（semantic router）—— 这是对 v0 的修正

### 2.1 做法

| 向量集 | 数量级 | 文本 | 用途 | 换模型重建 |
|---|---:|---|---|---|
| **文档标题** | ~4,837 | `title + SKU + category + 产品别名` | 口语 query → 找对文档 | 4.8k 条，**秒级** |
| **章节 heading** | ~76k（去重） | `heading_path`（如 `CoreS3 原理图描述 / 参数与信号索引`） | 定位章节/块 | 76k 条，**分钟级**、¥1–2 |
| **属性标签** | 千级（从表头自动抽） | `产品重量`、`Flash 闪存容量`、`屏幕尺寸`… | 口语 query → 属性槽位 | 千级，秒级 |
| （可选）产品别名/实体 | 千级 | 产品名/别名/SKU | 实体链接兜底 | 秒级 |

**实测**（内部 OpenViking 同一 embedding 模型 `doubao-embedding-vision-251215`，1024d）：

「有多沉 / 充电能撑多久 / 闪存多大 / 拍照传感器」→ 14 个属性标签 embedding 的 top-1：

| query | top-1（余弦） | top-2 |
|---|---|---|
| CoreS3 有多沉 | **重量** 0.452 | 产品重量 0.442 |
| CoreS3 一次充电能撑多久 | **电池续航** 0.588 | 电池容量 0.480 |
| CoreS3 的闪存有多大 | **Flash 闪存容量** 0.591 | 主控芯片 0.426 |
| CoreS3 拍照用的什么传感器 | **摄像头** 0.434 | 主控芯片 0.402 |

同组 query → 12 个文档标题：top-5 全部落在 `CoreS3 描述 / 规格参数 / 产品特性`（文本标题能路由到产品），但**区分不出属性**（「有多沉」和「充电」都排 规格参数/描述 前两位）。
→ 结论：**标题/heading embedding 负责“去哪个文档/章节”；属性标签 embedding 负责“找哪一行”**。二者配合，才能把「有多沉」变成可执行的查询。

**不用手工词典**：属性标签来自解析表格时的表头（自动去重汇总），别名用 embedding 语义匹配 + 可选 LLM planner 兜底；词典只是缓存/纠错用，不是前置条件。

### 2.2 为什么这不算「全文 embedding」

- 量级：**4.8k + 76k + 千级 ≈ 8 万条短文本**，不是 213k×512 字 chunk 全文。
- 成本：全量重建几分钟，¥几块钱以内；增量只算改动的标题/heading。
- 换模型：重建这 8 万条即可，**chunk 正文与 BM25 索引一律不动**。
- 失败影响小：这一层只影响「路由」，最后的证据仍由 BM25/结构化/JEV 给出，可回退到纯词法。

### 2.3 存储

小向量放 `vectors.sqlite`（或 numpy `.npy` + meta）：`id, kind(doc|heading|attr|entity), ref_id, model, dim, text_hash, vector BLOB(float32)`。
- 查询：4.8k 暴力余弦 <1ms；76k 用 numpy 矩阵乘 ~几十 ms，或 usearch/faiss 小索引。
- `model` 列在做版本切换：新旧模型并存，后台重建完成后原子切换。

**查询 embedding 用本地小模型**（如 bge-m3 / 小尺寸中文 embedding）跑，不依赖外部 API：高并发下延迟、成本可控；只对 query 做 1 次短文本编码。

---

## 3. 资产层与多源组织（collections）

### 3.1 目录怎么放

```
/srv/kb/
  sources/
    products-docs/            ← nuxt-m5-docs static/zh_CN（2,005 md）
    datasheets/               ← 469 PDF（p0001_…）
    schematic-desc/           ← references/docs/schematic/*.md
    uiflow2-docs/             ← uiflow2 文档
    guides/  faq/
    code/
      uiflow2/                ← git bare + checkout（按仓库分）
      m5stack-firmware/…
  manifest/                   ← manifest.sqlite（每资产一行）
  index/
    kb-<version>.sqlite       ← 文本 + 结构化事实（可多个库）
    vectors-<model>.sqlite
  jobs/                       ← 队列和任务日志
```

**统一 manifest**（每个源都要写）：

```
asset_id, collection, rel_path, sha256, size, mtime, mime,
source_url, source_rev(git commit / etag), sku, category, locale,
version, ingested_at, doc_status
```

### 3.2 Collection 注册表（`collections.yaml`）

每个源一条：`id, root, connector, parser, tokenizer, refresh, schema, acl, default_filters`。

| collection | 源 | parser | 刷新 | 备注 |
|---|---|---|---|---|
| `products-docs` | nuxt-m5-docs（git） | md | git pull + webhook / 5min | 中文产品页、规格表 |
| `datasheets` | 469 PDF（URL 清单） | PDF→MinerU（已有 token） | 按 manifest 增删 | 手册/规格书 |
| `schematic-desc` | 4,399 md 里的 schematic | md + 表格 | 同 products-docs | 已有结构化描述 |
| `uiflow2-docs` | uiflow2 文档 | md | 同源 | |
| `uiflow2-code` 等 | git 仓库 | ripgrep + tree-sitter | git pull | **不混入文档索引** |
| `faq` | 客服 FAQ | md/json | 手动/API | |

**为什么这样就不“混”**

- 各自 **root 独立**、各自解析器/分词器（文档用中文分词；代码用标识符拆分）、各自 schema（代码没有 spec_facts）、各自刷新策略。
- 检索 API 必须带 `collections`（默认按用途：chatbot 默认 `products-docs,datasheets,schematic-desc`；代码另走 code tool）；也可 `all` 显式跨库，但结果带 collection 标记。
- Web UI 左侧按 collection 列；搜索时默认当前 collection，也有「全部」。
- 一个 collection 的索引坏了/在重建，不影响其他。

### 3.3 文件怎么存

- **原件就是普通文件**，按 collection 放；不改写、不压缩；sha256 去重（重复的 MSM PDF 只留一份）。
- 索引产物放 `index/`，不写回 sources。
- 备份：`restic` 或 git（md 用 git；PDF 用 restic）；`index/` 可丢（可重建）。
- 版本：文档改动保留旧版本（`doc_revisions` + 原文件快照或 git history），可回滚。

### 3.4 放哪台机

- 源文件：建议放 **NAS `/srv/kb/sources`**（容量大、便于备份与历史）；检索机本地留一份同步镜像（rsync）。
- 索引/服务：**内部测试机**（16C/62G，读本地盘）。

---

## 4. 索引层（4 类）

| 索引 | 载体 | 字段 | 用途 |
|---|---|---|---|
| 文本 | SQLite FTS5 / BM25 | path、title、heading、body | 词面召回、引用定位 |
| 事实 | SQLite | entities、spec_facts、attr_dict、documents | 属性查询、枚举、对比、过滤 |
| 代码 | ripgrep + tree-sitter | repo、commit、path、symbol、line | 符号/正则/调用点 |
| 图纸 | SQLite + OCR 文本 | refdes、part、net、page、bbox | 元件/网号/页级定位 |

**文本索引**：中文分词 + 英文大小写折叠、连字符拆分；字段权重（title 2、heading 2、body 1 之类，实测调）。

**事实索引**（自动抽取，不是手工录入）：

- 所有 md 表格 → `(product, attr_label, value, unit, evidence_chunk)`；
- `entities` 来自 `product_collection_cn.json`（655 产品、SKU、别名、release_date）+ 文档头；
- `attr_dict` = 表头汇总（`产品重量`,`电池容量`,`分辨率`,`主控`,`Flash`…）；**别名靠 embedding 匹配**（§2），不是手工同义词表。
- 例子：「Core 系列都用过哪些主控」→ `series=Core` 的 `spec_facts(attr=mcu)` 分组 → 完整枚举，不靠 BM25。

**代码 / 图纸**：见 §7。

---

## 5. API、Web UI、文件浏览

> 细化设计（按 key 的权限、原始文件链接、上传写入、原件 vs 派生文件布局）见 **`ACCESS-AND-FILES.md`**；
> 精确过滤/版本/时间/约束(Rules)/upsert 更新语义见 **`METADATA-VERSIONS-RULES.md`**。

**一套服务，两条对外通道**：HTTP REST + MCP（同一个检索内核）。

| API | 说明 |
|---|---|
| `POST /api/search` | `{q, collections?, limit, mode: fast|deep}` → hits + 引用（path/line/page）+ `collection` |
| `GET /api/collections` | 列表 + 文档数 + 最近更新时间 + 状态 |
| `GET /api/files?collection=&path=` | 目录列表（文件树） |
| `GET /api/file?collection=&path=` | 下载/预览原件（md/pdf/png） |
| `POST /api/files`（multipart）/ WebDAV | 上传 → 入 job 队列 |
| `GET /api/doc/{id}` | 元数据 + 索引状态 + 版本 |
| `GET /api/jobs` / `POST /api/reindex` | 队列/失败重试/重建 |
| `GET /api/health` | 服务/索引版本/队列长度 |

**Web UI（自己做的轻量前端，不是必须上框架）**：

1. **Collections 首页**：每个源的文档数、最近同步、状态指示灯。
2. **文件浏览器**：目录树/面包屑 → 预览 md（渲染）/ PDF（pdf.js 或浏览器内嵌）/ 图片；显示 sha256、来源 URL、版本、索引状态；下载原件。
3. **搜索页**：query + collection 多选 → 片段、高亮、引用（文件名+行号/页码），点开原文。
4. **任务页**：最近更新、失败、重试、重建进度。
5. **上传/同步**：拖拽上传或触发 sync。
6. 登录：单点（公司 SSO 或 简单账号）+ collection 级 ACL；对外 API 用 key。

**文件在哪看**：除了 Web UI，`sources/` 目录可直接通过 NAS 的 **SMB / WebDAV / Filebrowser** 浏览和批量上传（无需另写文件管理）；Web UI 主要服务「看文档 + 查索引状态」。

**MCP tools**（给 DSH / chatbot）：
`search(query, collections?, limit)` / `read(path, line?)` / `list(collection, path)` / `grep(pattern, collection?)` / `facts(product, attr?)` / `code_search(symbol|regex, repo)`。

---

## 6. 增量更新（重点）

### 6.1 两条触发

- **watch**：对 source 目录 inotify + 周期扫描（兜底）；
- **repo 变更**：git fetch → `git diff --name-status old..new` → 改动文件列表（也可由 CI webhook 触发）。
- 新增产品：docs 新 md + 新 PDF + product catalog 一行 → 同一套 job 流程。

### 6.2 单个文档发生变化的处理

```
scan → 发现 (path, mtime/size) 变 → 算 sha256 → 与 manifest 比 → 相同则跳过
 → ingest job: parse 新内容 → chunk → 新的 facts/symbols
 → 在同一个 SQLite 事务里：
      UPDATE documents SET content_hash=?, revision=revision+1, updated_at=?
      DELETE 旧 chunks + 旧 FTS 行 + 旧 facts + 旧 symbols
      INSERT 新 chunks / FTS / facts / symbols
      （如果新 chunk hash 与旧相同 → 可以跳过重写这一块）
   COMMIT
 → 更新该文档的标题/heading 向量（只算该文档的几条）
 → cache 失效：结果缓存 key 里带 index_generation；generation += 1 即可让旧缓存自然失效
 → 记 job 结果（耗时、chunks 数、error）
```

关键点：

- **按文档原子**：读者要么看到旧文档、要么看到新文档，**不会看到半个**；处理失败则保留旧版本（parse 失败不删除旧 chunk）。
- **不重建全库**：只重算这篇 doc；其余 docs/chunks 的 FTS 行原封不动。
- **失败隔离**：每 doc 一个 status（pending/indexed/failed+error），重试只重试失败 doc；`POST /api/reindex?doc=`。
- **删除**：manifest 里消失的 path → 删该 doc 的 chunks/facts/FTS 行，`documents.status=deleted`（tombstone），原文件可进回收站。
- **重命名/移动**：先按 sha256 找同内容 → 更新 `rel_path`（复用 doc_id）；找不到则按 删除+新增。
- **新增**：就是“拿一个当前不存在 doc_id 的 upsert”；周新增 50 篇也只是 50 个 doc 级事务。
- **大 PDF/慢解析**：解析在 worker 异步做；解析好前旧版本（若有）继续可查；基础文字层可先入 FTS（SAG-Wiki 的 progressive 思路）。

### 6.3 全量重建与回滚

- `kb rebuild [--collection]` → 新库 `kb-new.sqlite` → 完成后 `current` 原子 symlink 切换，旧库保留 `N` 天。
- 保留 `manifest` 与 `index_meta(index_version, built_at, code_version, embed_model)`。
- **换 embedding 模型**：只重算 §2 小向量（标题/heading/属性标签，8 万条，分钟级）→ 切换 vector 版本；**不碰 chunk 索引、不重建 BM25**。
- 换分词器/加字段：才需要全量重建（建新库+切换，几分钟到十几分钟）。

### 6.4 一致性/可观测

- `docs`: `revision`, `content_hash`, `indexed_at`, `status`；
- `index_generation` 单调递增；搜索响应带 `index_generation`；缓存对不上就丢弃；
- 每日 `kb verify`：manifest=DB 的 doc 数、抽样 hash、失败列表；指标（jobs 长度、失败数、p95 更新延迟）。

---

## 7. 多模态 / 代码

**原理图**：不进图像向量。`schematics(refdes, part, net, page, bbox, ocr_text)` 从现有 `references/docs/schematic/*.md`（已有 `| U5 | ESP32-S3 | 主控制器 |` 表格）和 PDF 抽；FTS 收 OCR 网络标号；可选 VLM 写段落描述入文本索引。查询：「哪些图有 ESP32-S3」→ part 过滤；「U5 的 GPIO35 接哪」→ net 关联；以后再加 pin 表。图纸检索工具单独一个，不混进文本 BM25。

**代码**：git mirror → `ripgrep` + `tree-sitter` 符号/引用 + path 过滤 + `git log` 历史；不 embedding；自然语言问句先由 LLM planner 转符号/关键词。**详细设计见 [CODE-REPO.md](CODE-REPO.md)**（初始化、索引表、四类查询、增量 sync）。

---

## 8. 高并发

- **只读 FTS5/SQLite + 多进程 worker + LB**（无状态）；读写分离，单写者 ingest。
- 实测（内部测试机，现有 213k chunks FTS5，多线程只读 + bm25 排序 top5）：8 线程 **2,594 QPS**，p50 1.8ms / p99 15.7ms；16 线程 1,900（[`benchmarks/fts_bench.py`](../benchmarks/fts_bench.py)）。→ 词法核能扛千级 QPS。
- 小向量层：4.8k 标题暴力余弦 <1ms；76k heading 用矩阵乘/ANN；query embedding 本地模型。
- **T0（规则/结构/BM25）无外呼** → 高并发主力；**T1/T2（JEV/LLM）** 独立信号量 + 队列 + 预算，打满就回落 T0 并标 `degraded`。
- 缓存：exact query cache（key 含 generation）、facts cache、查询 embedding 缓存；TTL。
- 索引原子切换（新库建好 → symlink → reload），读请求不中断。

---

## 9. 成本

- T0：0 模型钱（CPU）。
- JEV 实测（13 题，$42/Btok）：7.5k in + 108 out tokens/题 = **¥0.0022/题**；同候选上火山 rerank ¥0.0083/题 对比。
- T2 每次（planner+JEV）≈ ¥0.005–0.01；1 万次 deep ≈ ¥50–100（对比商业托管 KB 的固定月费）。
- 换 embedding 模型：仅小向量全量重算（分钟、¥个位数），**没有 213k chunk 重嵌**。
- 索引存储：当前 1.1GB / 213k chunks；10× 也 ~11GB，单机可行。

---

## 10. 评测与落地

**评测**：复用 13 题 + 7 同义题（[`benchmarks/queries-13.json`](../benchmarks/queries-13.json)、[EVALUATION.md](EVALUATION.md)）；新增代码/图纸题；指标：top-5、top-1、MRR/NDCG、p50/p99、QPS、¥/题、模型调用次数。
**验收线（讨论）**：同义题 ≥5✅（现 SAG 2✅2△3❌）；13 题 top-5 ≥ 火山 10/13；T0 p99<200ms；deep ≤¥0.01/题。

| 阶段 | 内容 |
|---|---|
| **P0 资产层** | collections 目录 + manifest(sqlite) + sha256 去重 + backups；先接 products-docs + datasheets + schematic-desc |
| **P1 文本检索** | 自建轻量服务：chunks + FTS5 + `POST /api/search` + MCP；增量 upsert 与删除先跑通 |
| **P2 小向量 + facts** | 表头抽 spec_facts/attr_dict（自动）；标题/heading/属性标签 embedding；`query_facts` |
| **P3 查询规划** | 规则→实体/属性→结构化；LLM planner（兜底）+ JEV 重排；三层路由+缓存+预算 |
| **P4 文件 UI / API** | 文件树、预览、上传、搜索页、任务页；文件下载 API；权限 |
| **P5 代码/图纸** | code index + schematics 表 + OCR |
| **P6 并发压测** | 多 worker、cache、限流、索引切换演练 |

---

## 11. 待确认问题

未定项/默认值见 [`OPEN-QUESTIONS.md`](OPEN-QUESTIONS.md)。

---

## 附：实测记录（摘要，详见 [EVALUATION.md](EVALUATION.md)）

- **属性标签 embedding**（`doubao-embedding-vision-251215`，1024d）：「有多沉→重量」「充电能撑多久→电池续航」「闪存→Flash 闪存容量」「拍照传感器→摄像头」全部 top-1 命中（cos 0.43–0.59）。
- **文档标题 embedding**：4/4 口语 query 的 top-5 标题都落在 `CoreS3 描述/规格参数/产品特性`，但无法区分属性 → 需要属性标签向量补位。
- **FTS5 并发**：8 线程 2,594 QPS，p50 1.8ms，p99 15.7ms（内部测试机，[`benchmarks/fts_bench.py`](../benchmarks/fts_bench.py)）。
- **JEV 成本**：¥0.0022/题（7,543 in + 108 out tokens；13 题实测）。
