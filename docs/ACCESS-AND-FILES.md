# 返回字段 & 权限 & 文件布局（KB 设计细节）

> 状态：**讨论稿**（2026-12-18）；配套 [ARCHITECTURE.md](ARCHITECTURE.md)、[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)。

- 日期：2026-12-18
- 配套：`ARCHITECTURE.md`（v1.1）
- 回答：① 检索结果要不要给原始文件链接 ② 按 key 控制「能不能拿链接」 ③ 按 key 控制「能不能写」 ④ 上传 PDF 时原件与派生 md 怎么放

---

## 1. 结论先行

| 问题 | 设计 |
|---|---|
| 返回要不要原始文件链接？ | **要**，但只在有 `files.read` 权限的 key 的响应里出现；没有权限的 key **服务端不下发 links 字段**，且下载端点同样 403（不是前端藏一下） |
| 有的 key 能返回链接、有的不能？ | **能**。Key 有 `scopes` + `collections` 两个维度：`search` / `files.read` / `write` / `manage` |
| 有的 key 能写、有的不能？ | **能**。`write` scope + collection 白名单；没有 `write` → 403 `insufficient_scope` |
| 原始 PDF vs 生成 md 怎么放？ | **`sources/` 只放原件；`derived/<sha256>/<parser版本>/` 放派生物；`index/` 放索引**。三个地方分开，派生可删可重建，不污染原件 |

---

## 2. API Key 与权限模型

### 2.1 数据模型

```sql
api_keys(
  key_id TEXT PK,            -- 稳定 id，用于审计
  name TEXT,                 -- "chatbot-prod" / "dsh-agent" / "weekly-sync"
  prefix TEXT,               -- 前 8 位，用于列表显示（不存明文）
  secret_hash TEXT,          -- argon2id/bcrypt
  scopes TEXT,               -- JSON: ["search","files.read"]  或 ["search","write"]
  collections TEXT,          -- JSON: ["products-docs","datasheets"] 或 ["*"]
  qps_limit INTEGER,
  daily_deep_limit INTEGER,
  expires_at TEXT,
  revoked_at TEXT,
  created_by TEXT,
  last_used_at TEXT
)
```

- 创建时返回一次明文 `kb_<prefix>_<random>`，之后只存 hash。
- 请求头：`Authorization: Bearer kb_…`；Web 端走登录 session，不拿 API key。
- 每次请求写 `audit_log(key_id, route, collection, query_hash, status, bytes, ts, ip)`。

### 2.2 权限表

| scope | 允许 | 不允许 |
|---|---|---|
| `search` | `POST /search`、`GET /collections`、`GET /doc`（元数据）、`read`（**已抽取文本**，按 chars 上限分页） | 拿原始二进制、目录树 |
| `files.read` | 响应里带 `links.original` / `links.markdown` / `links.web`；`GET /files` 目录树；`GET /api/v1/files/{asset_id}/original` 下载/预览 | 写入 |
| `write` | `POST /collections/{c}/files` 上传 + 更新（仅白名单 collection）；`POST /docs/{id}/reindex`（自己的） | 删文档、管理 key |
| `manage` | 删文档、重建全库、建/吊销 key、改 collection 配置、看任务队列 | — |

**四个典型 key**

| 名字 | scopes | collections | 能拿原始链接? | 能写? |
|---|---|---|---|---|
| `chatbot-prod` | `search` | products-docs, datasheets, schematic-desc | ❌ | ❌ |
| `dsh-agent`（同事的 agent） | `search`, `files.read` | `*` | ✅ | ❌ |
| `weekly-sync` | `write` | products-docs, datasheets | ❌ | ✅ |
| `admin` | `search`, `files.read`, `write`, `manage` | `*` | ✅ | ✅ |

> 两个维度都要过：`scope` 决定动作，`collections` 决定能看/能写哪些源。比如 `write` 但白名单只有 `datasheets` → 往 products-docs 传就是 403。

### 2.3 拦截点（必须服务端做）

```
API middleware:
  authenticate(key)  → 无效/过期/revoked → 401
  authorize(scope, collection)
      - 该 key 没有 scope       → 403 {"error":"insufficient_scope","required":"files.read"}
      - collection 不在白名单    → 403 {"error":"collection_forbidden","collection":"…"}
  handler → 返回时按 scope 投影字段
```

- **响应投影（服务端裁剪）**：无 `files.read` 时，`results[*].links` 字段**整体不出现**（不是空字符串/不可点）。
- **端点校验**：`GET /api/v1/files/{asset_id}/original`、`/files` 目录树都要求 `files.read` 且 collection 合法 → 就算手工拼 URL 也 403。
- **链接本身**：`links.original` 用**短时签名 URL**（HMAC：key_id+asset_id+exp，默认 15 分钟），适合浏览器/agent 直接 GET；也可带 Bearer 走 `/api/.../original`。签名 URL 里不带长期 key。
- 审计所有下载；`files.read` key 的下载也记哪条 doc/asset。
- 限流：`qps_limit`、`daily_deep_limit`，每个 key 单独计；超限 429。

### 2.4 `search` 返回长什么样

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

**没有 `files.read` 的 key（`chatbot-prod`）：**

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

- `citation`（path/line/page）**永远给**——是引用与可追溯性需要的；**links（可点击/可下载）是 `files.read` 才给**。
- 若连 path 都不想暴露：可配置为只给 `doc_id`（默认：给 path；见 [OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)）。
- `read(doc_id, offset, limit)`（文本，`search` 也能调）→ 返回派生文本的有界片段；`GET original` 才需要 `files.read`。同事的 agent 要看原始版式/图表 → 用 `files.read`。
- MCP 工具映射同一套权限；MCP 初始化时按 key 的 scope 返回**裁剪后的工具集**与说明（e.g. 没有 files.read 就不暴露 `get_original_file`）。

---

## 3. 写入（上传）

```
POST /api/v1/collections/{collection}/files
Authorization: Bearer <key with write>
multipart/form-data: file=<PDF/…>, path=<相对路径，可选>, note=<…>, expected_revision=<可选>
  → 202 {"job_id":"j_…","asset_id":"a_…","doc_id":"d_…","status":"queued"}
  → 403 insufficient_scope / collection_forbidden（无权限）
  → 413 超大小 / 415 不支持类型 / 409 路径冲突（不同 sha 且未给 expected_revision）
```

- 权限：`write` scope + collection 白名单；Web 登录用户在 UI 上传用同样 policy（role → scopes）。
- **所有上传都走同一条 ingest job**：先落 `sources/`，再排 `parse → derive → chunk → index`；`202` 立即返回 job id，进度在 web「任务页」看。
- `POST /api/v1/docs/{id}/reindex`（`write`/manage）；`DELETE /api/v1/docs/{id}` 需要 `manage`（软删 tombstone + 原件进 `history/`）。
- `write` key 只能新增/更新，**不能**删、不能建 key、不能改 collection 配置。
- 审计：谁、何时、哪个 path、sha、大小、job。
- 拒绝路径穿越（`..`、绝对路径、symlink 出白名单）；只写 `sources/<collection>/` 下。
- 并发：同 path 两个上传 → 以 `sha` 去重 / 409 / 后者 revision+1（视 `expected_revision`）；不静默覆盖。
- 可选：`PUT /api/v1/files/{doc_id}` 作为更新别名；WebDAV 上传等价走同一套（用 WebDAV 账号映射到一个 key/角色）。

---

## 4. 文件布局：原件 vs 派生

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
│   ├── uiflow2-docs/ ...
│   └── code/uiflow2/ ...              # git 仓库
│
├── derived/                           # 派生物：可删、可重建，不进备份重点
│   └── <sha256>/                      # 按原件内容寻址（同一 PDF 只一份）
│       ├── meta.json                  # sha, mime, pages, parser, model, created_at, page_map
│       └── mineru-v2.5-vlm/
│           ├── full.md                # 解析后的 Markdown（检索/展示用）
│           └── images/                # 抽出的图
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

### 4.1 三条规则

1. **`sources/` 永远只有原件**（PDF、md、图纸、代码）；处理后的 md **绝不**写回 `sources/`。
2. **`derived/` 以 `sha256` 寻址**：同一 PDF 重复上传 → sha 相同 → 复用已有 derived（去重）；
   parser/模型升级 → 新目录 `mineru-v2.6-…`，**不影响旧结果**，切换是原子的。
3. **`documents` 只存指针**：`doc_id → asset_id(sha) → source rel_path + derived_prefix + parser_version + page_map`；引用行号：md 原件指向源 md，PDF 指向 `derived/…/full.md`（并带 `page`）。

### 4.2 上传一篇 PDF 的完整旅程

```
用户/API 上传 foo.pdf (POST 或 Web UI 或 WebDAV)
  1. 落临时文件 → sha256=a3f...
  2. sources/<collection>/<path>.pdf 写入（同名同 sha 已存在→去重；同名不同 sha→旧版进 history/…@oldsha）
  3. manifest 增加 asset（sha, path, source_url, mtime）；documents 挂 doc_id（status=parsing）
  4. job: MinerU → derived/a3f…/mineru-v2.5-vlm/full.md + images + meta(page_map)
  5. chunk → 写 index（FTS5 + facts）→ documents.status=indexed, revision=1
  6. 返回 202 + job_id；web 任务页看到进度
```

- 上传到“可浏览的位置”？**`sources/<collection>/<path>`**；例如 `datasheets/p0412_foo.pdf`。
  上传 API 的 `path` 参数可选：默认 `datasheets/<原文件名>`；也可以指定 `datasheets/unit/foo.pdf`（目录自动建）。
- 文件名冲突/改内容：旧文件不直接覆盖 → `history/<collection>/<path>@<sha8>`；`revision` 记录；可撤销回上一版。
- 派生清理：只有被索引引用的 `derived/<sha>/<ver>` 保留；GC 按引用计数；`derived` 丢了可重解析（只是时间）。

### 4.3 链接语义

| link | 指向 | 需要 |
|---|---|---|
| `citation.path` | 人读的源路径（datasheets/…pdf） | `search` 就有 |
| `links.web` | Web UI 的文档详情页（md 渲染 / pdf.js 预览） | `files.read` |
| `links.original` | **原始 PDF / 原 md**（Content-Disposition 原文件名） | `files.read` |
| `links.markdown` | 派生的 `derived/…/full.md`（纯文本视图） | `files.read` |

- 下载端点：`GET /api/v1/files/{asset_id}/original`（Bearer 或签名）；`GET /api/v1/files/{asset_id}/derived`。
- 同事 agent 的流程：`search` → 拿 `links.original` → 下载 PDF；无 files.read 的 key 只能拿 `snippet` + `read`（已抽取文本，chars 上限分页），保证“只看片段”的用法。

---

## 5. 待确认的默认值（见 [OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)）

1. `citation.path` 对所有 key 都给（默认）——还是无 files.read 时只给 `doc_id`？
2. 链接用**短时签名 URL**（15min，适合浏览器直接打开）还是 Bearer-only 端点？我默认签名 URL + 所有端点再次校验 scope。
3. `write` 是否允许“更新已有 path”？我默认允许，按 revision 递增；删除要 `manage`。
4. 上传的默认路径命名：`{collection}/{原文件名}` 还是 `{collection}/{sku}/…`？我默认前者，`path` 参数可覆盖。
5. 要不要 WebDAV/SMB 直接写 `sources/`？——可以保留，但直写绕过了 API 的 scope/审计；默认只读挂载，写入走 API（或 WebDAV 映射到 write key 并审计）。
