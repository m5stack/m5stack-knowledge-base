# 中央文件库的访问、写入与存储

> **v1.3 规划稿 · 2026-12-18**　[总体架构](ARCHITECTURE.md) · [文件目录与查询契约](FILE-CATALOG.md) · [版本与更新规则](METADATA-VERSIONS-RULES.md)

## 1. 首版交付

前 10 个工作日（M0–M2）让同事和 agent 能找到、浏览、下载并校验一份确定的原件。同步提供受限上传和更新、身份校验、授权、审计与备份恢复。原理图 PDF、设计源文件和指定提交的代码文件都能直接入目录，下载不依赖 OCR、分块、模型或代码解析。

| 操作 | HTTP | MCP / Web 行为 |
|---|---|---|
| 找文件 | `POST /api/v1/files/search` | `find_files` 返回候选及匹配结果 |
| 浏览目录 | `GET /api/v1/files?collection=&path=` | `list_files` 和 Web 按集合与相对路径列出直接子项 |
| 取原件 | `GET /api/v1/files/{asset_id}/original` | `get_original_file` 使用调用者身份取指定版本，Web 预览和下载走同一授权 |
| 新增文件 | `POST /api/v1/collections/{collection}/files` | 受限上传，文件和元数据一同提交 |
| 查询本人上传回执 | `GET /api/v1/jobs/{job_id}` | 仅提交者凭仍有效的写入授权读取该任务的阶段、修订和结果。查看全局任务需要管理权限 |
| 更新文档 | `PUT /api/v1/collections/{collection}/docs/{doc_key}` | 带版本条件更新，返回写入回执 |

文件的 `kind` 采用 `schematic_pdf`、`design_source`、`source_code`、`datasheet`、`firmware`、`document`。查询结果 `outcome` 与能否下载独立判断。

- `found` 表示目标明确，查找单个文件时须唯一命中，显式浏览时可列出多个结果。仅当 `availability=available` 时返回可下载的原件地址。下载后按清单核对字节数和 SHA-256。
- `ambiguous` 返回有权访问的候选及型号、版本、路径等差异，不给下载链接。选定后按固定标识领取或补齐条件重新查询。
- `not_found` 表示授权范围内没有匹配项。`reference_only` 表示仅有来源记录，`unavailable` 表示原件当前不可取。两者都不能交付下载链接，也不能用描述文档或派生文本代替原件。

## 2. 每次请求如何授权

HTTP 使用 Bearer 身份，Web 使用登录会话，MCP 透传或绑定调用者身份。三个入口共用服务端策略。M1 先实现 `files.read`、`write` 及必要的管理能力，M2 增加 `search` 与 `text.read`。代码检索沿用下表。

| scope | 资源范围 | 可以做什么 |
|---|---|---|
| `files.read` | `files_collections` | 文件查询、目录、预览、下载原件。仅需找文件时无需开通全文检索 |
| `search` | `search_collections` | 文本或代码检索的有界片段、得分和引用。没有按偏移量连续读取正文的接口 |
| `text.read` | `text_collections` | 按文档与版本分页读派生长文、代码上下文 |
| `write` | `write_collections`、`write_docs`、`write_prefixes` 三者命中其一 | 新建、条件更新。无删除、授权、重建权限 |
| `admin.read` | 系统管理元数据 | 状态、脱敏日志、审计、任务、用量、授权清单 |
| `admin.write` | 系统管理操作 | 创建、轮换或撤销凭据，配置集合、重建、软删除 |

1. 身份无效、过期或被撤销返回 401。缺少 scope 或显式请求白名单外资源返回 403。未指定集合的查询只在对应白名单内执行，先过滤再匹配、计数、排序、分页。默认空白名单不授予访问权。
2. 通过 `asset_id`、`doc_id` 等读取时，按服务端记录解析所属集合、版本和当前可见性，再授权。调用方不能自行指定归属。管理权限不自动赋予内容读取权。隐藏 MCP 工具只改善使用体验，每次调用仍执行检查。
3. 片段引用包含 `collection`、`doc_id`、`revision`、`asset_id` 和适用的页码、行号。路径按集合披露策略处理。只有同时满足 `files.read` 与目标 `files_collections` 的请求才可获得原件链接。其余请求省略 `links`，派生长文另验 `text.read`。无论是否命中缓存，均执行相同的校验与字段筛选。

### 2.1 单文档写入示例

以下身份可检索产品文档，只能向进度集合写入一篇指定文档。可预先授权尚未创建的目标。文档归属由 `collection` 与 `doc_key` 一起确定。

```json
{
  "name": "supervisor-progress",
  "scopes": ["search", "write"],
  "search_collections": ["products-docs"],
  "files_collections": [],
  "text_collections": [],
  "write_collections": [],
  "write_docs": [{"collection": "progress", "doc_key": "team-progress"}],
  "write_prefixes": [],
  "write_implies_read": false
}
```

`write_implies_read` 默认关闭。若后续启用，只允许按授权的单篇文档标识回读有界片段，不能枚举其他文档或取得原件。写入回执仅提供本次操作的标识、修订号和处理状态。需要校验原件或阅读正文时单独授权。前缀写授权同时限定集合及规范化目录边界，例如 `reports/team/` 不覆盖 `reports/team-old/`。服务端核对文档身份、已有路径和新路径，禁止用同名键、改路径或覆盖其他文档扩大授权。

### 2.2 下载与缓存

首版 `links.original` 是站内地址 `/api/v1/files/{asset_id}/original`。下载、预览、重试和分段读取都带身份，按资产绑定的不可变字节提供内容。校验失败或对象缺失时停止交付并更新可用状态。URL 不带长期凭据，受保护响应默认 `Cache-Control: private, no-store`。

若以后增加短时签名，签名绑定请求方法、身份、资产、用途、授权版本与过期时间。下载端校验签名、当前身份、撤销状态、集合权限与资产状态，过期或权限变化立即拒绝。不给无身份的分享链接。

服务端查询缓存按身份或等效授权范围、策略版本、集合、规范化查询与过滤条件、分页和数据代次隔离。文件目录用 `catalog_generation`，派生索引用对应 `index_generation`。缓存只留授权范围内的候选标识，重新检查可见性并生成响应。撤销或缩小权限后，旧缓存和游标不能继续返回内容。

## 3. 原件、修订与并发更新

- `doc_id` 是稳定的逻辑文档标识。`doc_key` 在集合内唯一。一次修订以 `(doc_id, revision)` 定位，`asset_id` 固定绑定该集合内这篇文档的一个文件修订，包括仅登记来源线索的记录。新修订分配新资产，旧地址永远不指向新字节。
- `sha256` 仅用于内容完整性和物理去重。不同文档、不同集合可提交相同字节，分别分配资产并独立授权。不得从哈希反查其他集合的文档，也不得向上传方披露其他文档是否存在。
- 上传采用 multipart 文件与元数据。路径相对集合根，缺省取原文件名。拒绝绝对路径、目录穿越、越界符号链接和规范化后冲突的目标。文件名或类型不可信，执行大小与类型检查，超限返回 413，不支持的类型返回 415。设计包、固件和源码按原字节保留，不自动执行。

| 场景 | 处理 |
|---|---|
| 新建 | POST 受理返回 202 和 `job_id`，登记成功后取得文档与资产标识。已存在的键或占用中的路径返回 409，事务中用唯一约束再次防止并发重名 |
| 更新 | 必须带 `expected_revision` 或 `If-Match`，如 `If-Match: "7"`。缺少条件返回 428，版本过期返回 409。两者同时传入但不一致返回 400 |
| 当前修订与提交的内容及元数据完全相同 | 在授权和版本条件通过后返回 `unchanged`，不重复创建修订 |
| 有效变更 | PUT 在同一事务比较并更新当前修订，成功同步返回 200、新 `revision` 和 `asset_id`，正文解析另行排队。两个调用者都以版本 7 更新时，只有一个能写入版本 8 |

### 3.1 从上传到可下载

1. 在暂存区接收文件，计算大小和 SHA-256，校验通过后持久化不可变原件。上传期间旧版本仍可读。POST 受理只表示上传任务已持久入队，不保证原件已可下载。任务分别记录原件登记和派生解析的进度。
2. 在清单事务中复核授权与版本条件，写入修订、资产、当前指针 `current_revision`、目录代次、审计及待处理任务。提交后文件才可见，原件登记失败保留上个指针。异步任务冲突写入失败原因，无引用的暂存对象延后清理。
3. 文本、缩略图与高级索引可异步生成。任务固定 `doc_id + revision + asset_id`，发布时校验当前版本，迟到任务不能覆盖新修订。派生失败可重试，原件仍可取。索引成功发布时再更新 `indexed_revision`。未追平 `current_revision` 时默认全文与事实查询排除该文档，历史引用须绑定原修订并重新授权。
4. 软删除需要 `admin.write` 和当前修订条件，目录、下载、搜索、预览与缓存均须服从删除状态。恢复时做受审计的版本变更。清理对象前检查所有集合的修订引用、保留策略和备份状态。

### 3.2 存储职责

| 层 | 内容与恢复策略 |
|---|---|
| `sources/` | 原件与受控 Git 快照。与清单一致备份，恢复后逐项核对哈希 |
| `manifest.sqlite` | 集合、逻辑文档、修订、资产、目录、来源、可用性、发布指针和待处理任务 |
| `derived/<sha256>/<parser-version>/` | 可重建的解析文本、图片、页码映射。只有解析配置相同才可复用，权限和文档元数据始终单独保存 |
| `index/`、`versions/` | 按代次构建的检索库及回滚快照。重建时独立校验，完成后原子切换 |

目录展示由清单生成。目录对日报等受限集合强制执行必填过滤条件，未满足时不列出子项。存储路径不直接暴露给调用方。若提供 SMB 或 WebDAV 只读视图，必须有等效身份和集合隔离，禁止绕开授权直连整个原件目录。代码快照见 [代码仓库](CODE-REPO.md)。

## 4. 管理与审计

初始化时用 `kb init` 一次性发放引导身份，日常操作使用最小权限凭据。只存凭据摘要及可识别的前缀、授权范围、策略版本、到期与撤销时间。管理 API 经 HTTP 或 Web 管理页使用，默认不开放管理 MCP 工具。

| 权限 | 规划接口 |
|---|---|
| `admin.read` | `GET /api/v1/admin/status`、`/api/v1/admin/jobs`、`/api/v1/admin/audit`、`/api/v1/admin/logs`、`/api/v1/admin/usage`、`/api/v1/admin/keys`、`/api/v1/admin/collections` |
| `admin.write` | `POST /api/v1/admin/keys`、`POST /api/v1/admin/keys/{id}/revoke`、`POST /api/v1/admin/keys/{id}/rotate`、`POST /api/v1/admin/reindex`、`POST /api/v1/admin/collections`、`PATCH /api/v1/admin/collections/{id}`、`DELETE /api/v1/admin/docs/{doc_id}` |

记录时间、调用身份标识、操作、目标集合与文档修订、结果、字节数及任务标识。查询只存 `query_hash`，不记明文凭据、签名链接、文件内容或原始查询。下载、拒绝和管理操作均记录。按身份限制请求速率和深度查询预算，超限返回 429。

## 5. 验收计划

- 从 Web 目录和 MCP 查询同一原理图、设计源文件和代码文件，下载后与源文件逐字节核对。验证同名多版本、只有引用、原件不可取和无匹配四种情况。
- 分别用仅文件、仅单文档写入和跨集合身份核对授权与拒绝结果，撤权后重试旧链接和游标。M2 补测仅片段身份。启用缓存前复测命中时的字段筛选。
- 两个集合上传相同字节后独立授权。并发条件更新、中途失败、任务乱序、删除与备份恢复后复核版本指针、可见性、下载哈希及审计。
