# 返回字段 & 权限 & 文件布局（KB 设计细节）

> 状态：**讨论稿 v1.2**（2026-12-18）；配套 [ARCHITECTURE.md](ARCHITECTURE.md)、[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)。

- 回答：① 检索结果要不要给原始文件链接 ② 按 key 控制「能不能拿链接」 ③ 按 key 控制「能不能写」 ④ **读写是否分离、能否「读产品文档 + 只写某一个文档」** ⑤ 有没有查日志/做操作的 admin API ⑥ 上传 PDF 时原件与派生 md 怎么放
- v1.2 新增：**按 scope 的资源白名单**（读/写/文件各自限定 collection 或 doc）、**文档级写权限**（`write_docs`）、**admin API**（日志/审计/任务/建 key 等）。

---

## 1. 结论先行

| 问题 | 设计 |
|---|---|
| 返回要不要原始文件链接？ | **要**，但只在有 `files.read` 且有该 collection 权限的 key 的响应里出现；否则**服务端不下发 links 字段**，下载端点同样 403 |
| 有的 key 能返回链接、有的不能？ | **能**。读（`search`）、文件（`files.read`）、写（`write`）、管理（`admin.read/write`）**分开授权**；每类各自限定 collection / doc |
| 有的 key 能写、有的不能？ | **能**。`write` + 资源白名单（`write_collections` / `write_docs` / `write_prefixes`）；没有 → 403 |
| 读写分离？能否读产品文档、但只写某一个文档？ | **能**。权限按 scope 独立；同一个 key 可以「`search` 产品文档 + `write` 一个 `doc_key`」。例见 §2.4 `supervisor-progress` |
| 有没有系统日志/操作的 API？ | **有**：`/api/v1/admin/*`（状态、审计、日志、任务、用量、建 key、重建、删文档…），用 `admin.read` / `admin.write` 的 key；首次由 bootstrap admin key 签发 |
| 原始 PDF vs 生成 md 怎么放？ | **`sources/` 只放原件；`derived/<sha256>/<parser版本>/` 放派生物；`index/` 放索引**；三处分开，派生可删可重建 |

---

## 2. API Key 与权限模型（v1.2）

### 2.1 数据模型

```sql
api_keys(
  key_id TEXT PK,
  name TEXT,
  prefix TEXT,               -- 前 8 位，列表显示用；不存明文
  secret_hash TEXT,          -- argon2id / bcrypt
  scopes TEXT,               -- JSON: ["search","files.read","write"] / ["admin.read"] …
  search_collections TEXT,   -- JSON: ["products-docs","datasheets","progress"]
  files_collections TEXT,    -- JSON
  write_collections TEXT,    -- JSON: 整 collection 可写（可选）
  write_docs TEXT,           -- JSON: 精确 doc_key 白名单（如 ["progress:team-progress"]）
  write_prefixes TEXT,       -- JSON: 路径前缀白名单（可选，如 ["progress/"]）
  qps_limit INTEGER,
  daily_deep_limit INTEGER,
  expires_at TEXT,
  revoked_at TEXT,
  created_by TEXT,
  last_used_at TEXT
)
```

- 创建时**只返回一次**明文 `kb_<prefix>_<random>`；库里只存 hash。
- 请求头：`Authorization: Bearer kb_…`；**Web 端走登录 session**，不拿 API key。
- 每次请求写 `audit_log(key_id, route, collection, doc_id?, query_hash, status, bytes, ts, ip)`。
- **不再用「一个全局 collections 列表」**——读/文件/写各有自己的资源白名单，否则做不到「能读产品文档 + 只写一个 progress 文档」。

### 2.2 权限单元（scope）与资源白名单

| scope | 允许 | 资源白名单 |
|---|---|---|
| `search` | `POST /search`；`GET /collections`；`GET /doc` 元数据；`read`（**已抽取文本**，chars 上限分页） | `search_collections` |
| `files.read` | 响应带 `links.original/markdown/web`；`GET /files` 目录树；下载原件 | `files_collections` |
| `write` | `POST/PUT` 上传/更新（upsert by doc_key）；`POST /docs/{id}/reindex` | `write_collections` ∪ `write_docs` ∪ `write_prefixes` |
| `admin.read` | 看状态 / 审计 / 日志 / 任务 / 用量 / key 列表（**只读**） | 无（全局） |
| `admin.write` | 建/吊销/轮换 key、重建索引、删文档、改 collection 配置 | 无（全局） |

**判定顺序（服务端，每请求）**

```
1. authenticate(key)                        → 无效/过期/revoked → 401
2. scope 是否具备                           → 没有 → 403 {"error":"insufficient_scope","required":"files.read"}
3. 资源是否在白名单：
     search: collection ∈ search_collections
     files:  collection ∈ files_collections
     write:  doc_key ∈ write_docs  OR  path 以某个 write_prefixes 开头  OR  collection ∈ write_collections
                                                                       → 否则 403 {"error":"forbidden_resource", ...}
4. 响应投影：links 只在 doc 的 collection ∈ files_collections 且 key 有 files.read 时才出现
```

> 两个维度都要过：**scope**（动作） + **资源白名单**（哪些 collection / doc）。
> 往白名单外的 collection 传 / 改 → **403 `forbidden_resource`**，不是静默忽略。

### 2.3 读写是分开的（但同一个 key 可同时有）

- **读写是两个独立的 scope 单元**；`search` / `files.read` 给读，`write` 给写。
- 可以发**纯读 key**（只 `search` / `files.read`），也可以发**纯写 key**（只 `write`），也可以**同一个 key 都有、但各自限定资源**。
- `write` 不会自动给 `search` 的权利；反过来 `search` 也不会给写。
- **默认约定**：`write_docs` 里的 doc，**隐含允许该 doc 的 read**（写后要能回读/校验）——可用 `write_implies_read=false` 关。写其他 collection 仍要 `search` 白名单里有它。
- 删除、重建、key 管理 → **`admin.write`**，不是 `write`。

### 2.4 典型 key（含「读产品文档 + 只写一个文档」）

| 名字 | scopes | 读：search_collections | 文件 files_collections | 写：write_docs / write_collections | 说明 |
|---|---|---|---|---|---|
| `chatbot-prod` | `search` | products-docs, datasheets, schematic-desc | — | — | 只读检索、不给链接 |
| `dsh-agent` | `search`, `files.read` | 全部 | 全部 | — | 同事 agent 可看原始文件 |
| `weekly-sync` | `write` | — | — | write_collections: [products-docs, datasheets] | 每周同步 |
| **`supervisor-progress`** | `search`, `files.read`, `write` | **products-docs, datasheets, progress** | products-docs, datasheets, progress | **write_docs: ["progress:team-progress"]** | 能查产品文档（**原理图等不在白名单 → 看不到**）；只能写「团队进度」这一篇 |
| `monitor` | `admin.read` | — | — | — | 看日志/审计/任务，不能操作 |
| `admin` | `search`, `files.read`, `write`, `admin.read`, `admin.write` | `*` | `*` | `*` | 根管理员 |

`supervisor-progress` 的 JSON：

```json
{
  "name": "supervisor-progress",
  "scopes": ["search", "files.read", "write"],
  "search_collections": ["products-docs", "datasheets", "progress"],
  "files_collections": ["products-docs", "datasheets", "progress"],
  "write_collections": [],
  "write_docs": ["progress:team-progress"],
  "write_prefixes": []
}
```

- 「产品相关」= `products-docs`（+ `datasheets` 可选）；**原理图 `schematic-desc` 不在列表里 → 搜不到、也拿不到链接**。
- 「只能写一个文档」= `write_docs: ["progress:team-progress"]`；写其它任何 doc_key → 403。
- 同一个 key 也能写 `progress` collection 里的其他文档？**不行**——`write_collections` 为空，只有 `write_docs` 那一个。
- 读者（比如其他 key）想「随时看进度」→ 把 `progress` 放进它们的 `search_collections`（或给 `files.read` 看原文件）。
- 纯读变体：去掉 `write` → 只读；纯写变体：只留 `write` + `write_docs`。

**写 `progress:team-progress` 的 API 流程**（就是普通的 upsert）：

```
PUT /api/v1/collections/progress/docs/progress:team-progress
Authorization: Bearer <supervisor-progress>
If-Match: "7"            # 可选，expected_revision
{"title":"团队进度","markdown":"…"}
→ 200 {"doc_id":"d_…","revision":8,"action":"replaced"}
```
→ 该 key 只有这一个 `write_docs`，别的 doc_key 都 403；`DELETE` 需要 `admin.write`（它没有）。

### 2.5 拦截点（必须服务端做）

```
API middleware:
  authenticate(key)  → 无效/过期/revoked → 401
  authorize(scope, resource)  → 403 insufficient_scope / forbidden_resource
  handler → 按 scope 投影响应字段
```

- **响应投影**：没有 `files.read` 或该 doc 的 collection 不在 `files_collections` → `results[*].links` **不出现**（不是空字符串/不可点）。
- **端点再校验**：`GET /api/v1/files/{asset_id}/original`、`/files` 目录树也要求 `files.read` 且 collection 合法 → 手工拼 URL 也 403。
- **链接**：`links.original` 用**短时签名 URL**（HMAC：key_id + asset_id + exp，默认 15min），URL 里不带长期 key；也可带 Bearer 走原生端点。
- **MCP 同一套**：无 `files.read` 的 key，初始化时就**不暴露** `get_original_file` 之类的工具。
- **审计**：所有下载也记；**限流**：`qps_limit`、`daily_deep_limit`，每 key 单独计，超限 429。
- **admin 动作**也全部进审计（谁、什么时候、对谁、改了什么）；审计本身只读。

### 2.6 `search` 返回长什么样

**有 `files.read` 的 key：**

```json
{
  "index_generation": 42,
  "mode": "fast",
  "results": [{
    "chunk_id": "c_9f3a…",
    "doc_id": "d_01H…",
    "collection": "datasheets",
    "title": "MSM1261D4030HCPM",
    "heading": "ACOUSTIC & ELECTRICAL SPECIFICATIONS",
    "snippet": "Sensitivity … -26 … dBFS",
    "score": 0.81,
    "citation": {"path": "datasheets/p0001_MSM1261D4030HCPM.pdf",
                 "line_start": 12, "line_end": 18, "page": 3},
    "links": {
      "web": "/c/datasheets/doc/d_01H…?line=12",
      "original": "/api/v1/files/a_7b2c…/original?exp=…&sig=…",
      "markdown": "/api/v1/files/a_7b2c…/derived?exp=…&sig=…"
    }
  }]
}
```

**没有 `files.read`（或该 collection 不在 `files_collections`）的 key：**

```json
{
  "results": [{
    "chunk_id": "c_9f3a…", "doc_id": "d_01H…", "collection": "datasheets",
    "title": "MSM1261D4030HCPM", "heading": "ACOUSTIC & ELECTRICAL SPECIFICATIONS",
    "snippet": "…", "score": 0.81,
    "citation": {"path": "datasheets/p0001_MSM1261D4030HCPM.pdf", "line_start": 12, "line_end": 18, "page": 3}
  }]
}
```

- `citation`（path/line/page）**永远给**——引用与可追溯性；**links（可点击/可下载）要看 `files.read` + `files_collections`**。
- 若连 path 都不想暴露：可配置只给 `doc_id`（默认给 path；见 OPEN-QUESTIONS）。
- `read(doc_id, offset, limit)`（文本，`search` 也能调）→ 派生文本的有界片段；`GET original` 才需要 `files.read`。
- MCP 工具映射同一套权限；无权限的工具不出现。

---

## 3. 写入（上传）

```
POST /api/v1/collections/{collection}/files
Authorization: Bearer <key with write + 资源白名单>
multipart/form-data: file=<PDF/…>, path=<相对路径，可选>, doc_key=<可选>, note=<…>, expected_revision=<可选>
  → 202 {"job_id":"j_…","asset_id":"a_…","doc_id":"d_…","status":"queued"}
  → 403 insufficient_scope / forbidden_resource
  → 413 超大小 / 415 不支持类型 / 409 路径冲突（不同 sha 且未给 expected_revision）
```

- 权限：`write` + （`write_collections` 命中该 collection，或 `write_docs` 命中该 doc_key，或 `write_prefixes` 命中该 path）。
- **更新已有文档**：`PUT /api/v1/collections/{c}/docs/{doc_key}`（upsert → revision+1；见 [METADATA-VERSIONS-RULES.md](METADATA-VERSIONS-RULES.md)）。
- 上传 → 先落 `sources/` → job（parse → derive → chunk → index）→ `documents.status=indexed`；202 立即返回 job id。
- `write` 只能新增/更新；**删文档、全库重建、建/吊销 key 要 `admin.write`**。
- 拒绝路径穿越（`..`、绝对路径、symlink 出白名单）；只能写 `sources/<collection>/` 下。
- 并发：同 path 两个上传 → sha 去重 / 409 / 后 revision+1（视 `expected_revision`）；不静默覆盖。
- WebDAV/SMB 默认**只读**；要写走 API（或 WebDAV 映射到 write key + 审计）。
- 审计：谁、何时、哪个 path、sha、大小、job。

---

## 4. 管理 API：日志、审计、操作

**系统有 admin API 和 admin key**：`/api/v1/admin/*`，要求 `admin.read` 或 `admin.write`。

### 4.1 查询类（`admin.read`）

| API | 说明 |
|---|---|
| `GET /api/v1/admin/status` | 服务状态、版本、index_generation、doc 数、队列长度、uptime |
| `GET /api/v1/admin/audit` | **访问审计**：`from,to,key_id,route,collection,status,limit,cursor`；每条含 key、route、collection、doc、query_hash、status、bytes、ts、ip |
| `GET /api/v1/admin/logs` | **应用日志**：`level,since,until,limit`（结构化 JSON；默认脱敏，不返回 secret/全文） |
| `GET /api/v1/admin/jobs` | ingest 任务：状态、doc、error、耗时 |
| `GET /api/v1/admin/usage` | 按 key / 按天：请求数、deep 次数、token 估算、成本估算、字节 |
| `GET /api/v1/admin/keys` | key 列表（只 prefix/name/scopes/last_used，**不返回 secret**） |
| `GET /api/v1/admin/collections` | collection 配置、文档数、最近同步时间、状态 |

### 4.2 操作类（`admin.write`）

| API | 说明 |
|---|---|
| `POST /api/v1/admin/keys` | 建 key：`{name, scopes, search_collections, files_collections, write_*, expires_at}` → **明文只返回一次** |
| `POST /api/v1/admin/keys/{id}/revoke` | 吊销 |
| `POST /api/v1/admin/keys/{id}/rotate` | 轮换（旧 key 立即失效，新明文一次） |
| `POST /api/v1/admin/reindex` | `{scope:"doc|collection|all", target?}` → job |
| `DELETE /api/v1/admin/docs/{doc_id}` | 软删（tombstone），需要 `admin.write` |
| `POST /api/v1/admin/collections` / `PATCH /api/v1/admin/collections/{id}` | 增改 collection 配置（root/parser/refresh） |
| `POST /api/v1/admin/reload` | 重载配置（不改数据） |

- 所有 admin 操作写审计（谁、何时、对谁、什么参数、结果）。
- admin API 走 HTTP（+ Web 管理页）；**默认不通过 MCP 暴露**（避免普通 agent 拿错 key 做删库）。若需要，可另开只读 `admin.read` 的 MCP 只读工具。
- Web 管理页：**Keys**（建/吊销/scope 展示）、**Jobs**（队列/失败重试）、**Logs / Audit**（筛选）、**Usage**（用量）、**Collections**。

### 4.3 引导：第一个 key 从哪来

- 部署/初始化时生成一个 **bootstrap admin key**（`kb_admin_…`）：打印一次 / 写到只读的 `secrets/`；库里只存 hash。
- 之后用它调 `POST /api/v1/admin/keys` 签发**更小的 key**（如 `supervisor-progress`、`weekly-sync`）；建议 bootstrap key 仅存密码管理器，不日常使用。
- 设 `KB_BOOTSTRAP_ADMIN_KEY` 可指定初始值；**没有默认/写死的万能 key**；丢了用宿主机上的 `kb admin reset`（要主机访问权限，不是远程 API）。
- 监控/审计可发**只读 `admin.read`** 的 key，不能改任何东西。

---

## 5. 文件布局：原件 vs 派生

```
/srv/kb/
├── sources/                           # 原件，唯一真源，人可读目录（SMB/WebDAV 可浏览）
│   ├── products-docs/
│   │   ├── core/CoreS3.md
│   │   └── ...
│   ├── datasheets/
│   │   ├── p0001_MSM1261D4030HCPM.pdf
│   │   └── ...
│   ├── schematic-desc/ ...
│   ├── progress/                      # 工作进度 / 客户交流（人工写入）
│   ├── uiflow2-docs/ ...
│   └── code/uiflow2/ ...              # git 仓库
│
├── derived/                           # 派生物：可删、可重建，不进备份重点
│   └── <sha256>/                      # 按原件内容寻址（同一 PDF 只一份）
│       ├── meta.json                  # sha, mime, pages, parser, model, created_at, page_map
│       └── mineru-v2.5-vlm/
│           ├── full.md                # 解析后的 Markdown（检索/展示用）
│           └── images/
│
├── index/
│   ├── kb-<generation>.sqlite         # chunks / FTS5 / facts / entities / documents
│   └── vectors-<model>.sqlite         # 小向量层（标题/heading/属性标签）
│
├── manifest.sqlite                    # 每个 asset 一行：sha, 路径, 来源, mtime, revision, 状态
├── history/                           # 被改/被删版本的原始文件（或 git 管 md）
├── jobs/                              # 任务队列（SQLite）与日志
└── versions/                          # 旧索引快照（回滚用）
```

### 5.1 三条规则

1. **`sources/` 永远只有原件**（PDF、md、图纸、代码）；处理后的 md **绝不**写回 `sources/`。
2. **`derived/` 以 `sha256` 寻址**：同一 PDF 重复上传 → sha 相同 → 复用已有 derived（去重）；parser/模型升级 → 新目录，**不影响旧结果**，切换原子。
3. **`documents` 只存指针**：`doc_id → asset_id(sha) → source rel_path + derived_prefix + parser_version + page_map`；引用行号：md 原件指向源 md，PDF 指向 `derived/…/full.md`（并带 `page`）。

### 5.2 上传一篇 PDF 的完整旅程

```
用户/API 上传 foo.pdf (POST 或 Web UI 或 WebDAV)
  1. 落临时文件 → sha256=a3f...
  2. sources/<collection>/<path>.pdf 写入（同 sha 已存在→去重；同名不同 sha→旧版进 history/…@oldsha）
  3. manifest 增加 asset；documents 挂 doc_id（status=parsing）
  4. job: MinerU → derived/a3f…/mineru-v2.5-vlm/full.md + images + meta(page_map)
  5. chunk → 写 index（FTS5 + facts）→ documents.status=indexed, revision=1
  6. 返回 202 + job_id；web 任务页看到进度
```

- 上传到「可浏览的位置」？**`sources/<collection>/<path>`**；例如 `datasheets/p0412_foo.pdf`。
  上传 API 的 `path` 可选：默认 `{collection}/<原文件名>`；也可以指定 `datasheets/unit/foo.pdf`（目录自动建）。
- 文件名冲突/改内容：旧文件不直接覆盖 → `history/<collection>/<path>@<sha8>`；`revision` 记录；可撤销回上一版。
- 派生清理：被索引引用的 `derived/<sha>/<ver>` 保留；GC 按引用计数；`derived` 丢了可重解析。

### 5.3 链接语义

| link | 指向 | 需要 |
|---|---|---|
| `citation.path` | 人读的源路径（datasheets/…pdf） | `search` 就有 |
| `links.web` | Web UI 的文档详情页（md 渲染 / pdf.js 预览） | `files.read` + `files_collections` |
| `links.original` | **原始 PDF / 原 md**（Content-Disposition 原文件名） | `files.read` + `files_collections` |
| `links.markdown` | 派生的 `derived/…/full.md`（纯文本视图） | `files.read` + `files_collections` |

- 下载端点：`GET /api/v1/files/{asset_id}/original`（Bearer 或签名）；`GET /api/v1/files/{asset_id}/derived`。
- 同事 agent 的流程：`search` → 拿 `links.original` → 下载 PDF；无 files.read 的 key 只能拿 `snippet` + `read`（已抽取文本，chars 上限分页）。

---

## 6. 待确认的默认值

见 [OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)（Q10–Q25 中与权限相关的条目）。
