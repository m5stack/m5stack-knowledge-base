# 企业知识库的访问、密钥与文件权限

> **访问指南** · [试用指南](PILOT.md) · [Agent 接入](AGENT-SETUP.md) · [领取原件](FETCH.md) · [运维](OPERATIONS.md)
>
> `/api/v1` 是现用 HTTP 路由前缀，升级后继续使用。2026-12-18 的 v1.3 首版计划和[示意图](assets/knowledge-base-architecture.svg)属于历史设计。相关资料见[总体架构](ARCHITECTURE.md)、[文件目录](FILE-CATALOG.md)和[版本与更新规则](METADATA-VERSIONS-RULES.md)。

## 1. 登录后只看到文件，怎样进入管理？

**先看右上角的身份，再点「管理」。** 有检索权限时默认进入「搜索」。只有原件权限的身份先打开「文件」。能否管理取决于这枚知识库访问密钥的权限。登录成功、能看文件或位于公司内网都不会自动获得管理权。

| 页头身份 | 点击「管理」会看到什么 | 下一步 |
|---|---|---|
| 内网只读 | 锁形图标，点击进入「登录管理界面」 | 用管理员密钥登录。只查资料可选「返回内网只读浏览」 |
| 读者、协作者、待授权 | 锁形图标，点击打开「管理与访问密钥」权限说明 | 先保存草稿，选「切换身份」，用管理员密钥登录。没有管理员密钥时请有权限的同事代为签发 |
| 审计员 | 已有 `admin.read`，可查看访问密钥、集合、任务、审计和检索状态 | 创建、轮换或撤销密钥需额外的 `admin.write` |
| 管理员 | 已有 `admin.write`，可直接「创建密钥」 | 同时有 `admin.read` 时能从列表选择集合、查看已有授权。仅有管理写权限时需填已知集合标识 |

打开右上角账户可核对具体权限和可用集合。**只有「文件」而没有「搜索」「规格」**时，检查 `search` 和 `search_collections` 是否覆盖至少一个非规则集合。只授予 `files.read` 并指定集合，可以在这些集合内浏览、预览和取原件。只有管理权限的身份也需要单独的资料授权才能查文档。

下面的路径都相对于知识库网页根地址。未登录时打开管理链接会先要求登录。已登录的普通读者打开相同链接仍会看到权限说明。

| 路径 | 用途 |
|---|---|
| `/`、`/#login` | 主页与主动登录入口。免登录浏览时可直接点页头「登录」。已有会话时请先退出或切换身份 |
| `/#admin`、`/#keys`、`/#retrieval` | 进入管理、访问密钥、检索与模型。可见栏目仍取决于权限 |
| `/#center`、`/#tutorials` | 前者优先打开内部文档，后者直达产品教程。只显示当前身份可检索的资料 |
| `/#agents` | 「MCP / Skill」，窄屏显示「接入」 |
| `/#file/{asset_id}` | 按固定原件标识打开详情，由收件人自己的权限决定能否读取 |

### 1.1 创建、轮换和撤销 API Key

首次建库时，运维人员为引导密钥指定一个尚不存在的私有文件路径，运行 `kb init --output "$KEY_FILE"` 保存密钥，其中 `KEY_FILE` 代表该路径。引导身份具备 `admin.read` 和 `admin.write`。已有库不要重新初始化。登录框使用知识库签发的访问密钥，模型服务的 API Key 只供服务端配置。

1. 用有 `admin.write` 的身份打开「管理」→「创建密钥」。给每个使用者或 Agent 取独立名称，按需设置失效时间。输入按浏览器本地时间处理，管理列表按上海时间显示。
2. 同时有 `admin.read` 时，选权限模板并勾选一个或多个集合。默认「检索与正文」适合查资料、按修订回读。「完整只读」另含原件下载。「仅检索」和「仅原件」各只开一项。可以按名称或标识筛选，筛选不会取消已勾选的集合。提交前核对已选数量。「清空选择」也会取消筛选外的勾选。没有 `admin.read` 时，按权限分别填写已知集合标识。
3. 如需逐集合调整，选「自定义」。已选集合会带入当前模板的权限。切回只读模板会恢复之前勾选的集合，清除自定义设置。需要协作时，对可写集合开启「写入」。若只允许更新指定文档或目录，取消该集合的「写入」勾选，展开「限定写入范围」，按行填写集合和文档键或目录，例如 `progress/team-progress`。普通读者和 Agent 保持「授予全局管理权限」下两项关闭。
4. 核对后提交，立即把「保存新密钥」窗口里的值保存到凭据管理器。**明文只显示一次**。不要把它放到网址、项目、聊天或截图里。关闭窗口后，有 `admin.read` 的身份仍能查看授权范围，无法取回明文。
5. 使用同时有两项管理权限的身份，打开「管理」→「访问密钥」→目标行「查看」。对有效密钥选择「轮换密钥」或「撤销密钥」并确认。两者都会立即作废旧密钥和关联登录会话。轮换后新密钥继承原权限和失效时间，需同步更新使用它的客户端。要改变授权范围，请另行签发并撤销旧密钥。

网页不提供当前登录密钥的自助轮换或撤销。需要更换时，用另一枚同时具备管理读写权限的密钥登录后操作。`admin.write` 能签发新的管理员身份，应严格控制。

### 1.2 内网免登录和个人身份

- **内网只读**由服务逐次检查直连来源、请求的主机名和端口、允许访问的同步集合。运维需同时设置 `KB_LAN_NETWORKS`、`KB_LAN_HOSTS` 和 `KB_LAN_COLLECTIONS`。未配置时关闭。带转发标头的请求不能使用这条免登录路径。
- 仅当请求未提供 `Authorization` 且不含 `kb_session` 时，才可能使用内网授权。`GET /api/v1/me` 返回 `guest: true` 和名称「公司内网」。访客不建立登录会话，仅能读取明确开放的 `sync` 集合，不能查内部日报或规则、写入、管理或给自己加权限。
- **主动登录**使用个人授权，权限不会与内网范围叠加。网页登录调用 `POST /api/v1/session`，服务设置 HttpOnly、SameSite=Strict 会话 Cookie，HTTPS 下另设 Secure。会话最长 8 小时，密钥过期或撤销也会使其失效。独立 HTTP 客户端使用 Bearer 密钥。通过 `/api/v1/me` 验证无效密钥或失效会话时返回 401，同一次请求不会改用内网身份。
- **退出登录**会结束当前会话。支持跨标签通知的浏览器会让同源知识库标签页重新检查身份，请先保存工作。符合免登录条件时退出后回到内网只读，其他环境回到登录页。撤销个人身份不会取消网络本身允许的公共资料访问。需要逐人审计的内容应使用独立身份并排除在免登录范围外。

### 1.3 MCP、Skill 与检索时的数据流向

在「MCP / Skill」点「检查当前工具」即可通过同源 `/mcp` 执行初始化和工具清单查询。公司内网读者具有六项基础工具，包括 `find_files`、`list_files`、`get_original_file`、`search`、`facts`、`read`。`search` 可完成检索、文件定位、目录统计和指定修订回读，各项仍需对应的权限。管理员可独立开放[内部文档](PORTAL-SYNC.md)和[产品教程](CENTER-SYNC.md)。拥有产品教程检索权限时还可用 `docs_center`。个人身份按授权列出工具。管理操作保留在网页和管理 API，纯管理员看到零个资料工具属于正常情况。

有至少一个集合的检索或原件读取权限时可点「下载 Skill 包」。网页核对 `GET /api/v1/integrations/skill.zip` 返回的长度和 SHA-256。其他身份可从接入页的仓库链接获取。独立客户端不继承网页会话，运行 Agent 的机器也需符合内网直连条件。安装与 `--lan-readonly check` 的用法见[接入指南](AGENT-SETUP.md)。

**查询不应发给外部模型时，提交前在「搜索」或「规格」选择「仅本地」**，API 设置 `retrieval` 为 `local`。两页共用选择，重置筛选会保留，重新加载网页后恢复「自动」。默认 `auto` 和主动选择的 `semantic` 都可能将查询发给嵌入模型 `gemini-embedding-2`，将问题和获准的公开候选原文发给 `jev-latest`。内网开放集合与模型获准集合分别配置。文件查询、原件下载和查看同型号相关原文不触发语义检索。

向量索引只嵌入标题，查询时可以另行计算问题向量。「标题覆盖」与「正文覆盖」分别衡量去重后前 48 个查询词的匹配情况。规格的属性名计入标题，数值、单位与条件计入正文。展开「检索依据」查看标题出处与本次可用的分数。「待核对」原文需要回读，JEV 相关度不代表事实准确率。模型不可用时可回退到本地检索，回退提示不能证明此前未发出模型请求。详见[检索说明](RETRIEVAL-V2.md)。

## 2. 请求与授权

网页、HTTP 和 MCP 共用服务端授权。先核对身份，再检查操作、集合和具体资源。网页只展示适用的入口，服务端对每个请求重新鉴权。

| scope | 范围 | 允许的操作 |
|---|---|---|
| `files.read` | `files_collections` | 文件查询、目录、详情、预览和下载原件 |
| `search` | `search_collections` | 有界片段、规格、得分和引用。查询适用规则还需授权 `rules` 集合 |
| `text.read` | `text_collections` | 按文档和修订分页阅读解析正文 |
| `write` | `write_collections`、`write_docs`、`write_prefixes` 中的任一有效范围 | 在 `upload` 集合新增、条件更新和读取本人任务回执 |
| `admin.read` | 全局管理元数据 | 状态、任务、审计、异常、用量、授权清单、模型与标题索引报告 |
| `admin.write` | 系统管理操作 | 签发和撤销授权、配置集合、重建、重试、撤回、回滚和发布规则 |

缺少操作权限或显式请求范围外集合通常返回 403。按标识访问不可见原件、正文或任务时也可能返回 404。省略集合时，查询只在该操作允许的集合内执行，默认排除 `daily-reports`。查日报时要明确选择集合，提供作者和绝对日期。空授权范围不会变成全库访问。

### 2.1 日常协作与单向投递

需要**协作编辑**时，可以允许成员读取项目 A 的进度资料，将写入限于同一集合的 `team-progress`。三个读取范围显式列出。只需取原件再修改时，可省去片段检索和解析正文权限。若同事只可读一篇，就把该篇放进独立授权的集合。当前单篇白名单只约束写入，不能拿它限制集合读取。

```json
{
  "name": "project-a-editor",
  "scopes": ["search", "text.read", "files.read", "write"],
  "search_collections": ["progress-a"],
  "text_collections": ["progress-a"],
  "files_collections": ["progress-a"],
  "write_collections": [],
  "write_docs": [{"collection": "progress-a", "doc_key": "team-progress"}],
  "write_prefixes": [],
  "write_implies_read": false
}
```

程序只需**单向投递**状态时，授予 `write` 和对应的单篇写入范围，读取集合保持为空。`write` 支持新建及条件更新，并不保证只能追加。需要保留逐次独立记录时应分别建档，不将其当作不可修改的审计接口。

也可组合不同集合的权限。例如，以下身份可检索产品文档，只能向进度集合写入一篇指定文档。可预先授权尚未创建的目标。文档归属由 `collection` 与 `doc_key` 一起确定。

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

`write_implies_read` 只接受 `false`。需要校验原件或阅读正文时单独授权。前缀写授权同时限定集合和规范化目录边界，例如 `reports/team/` 不覆盖 `reports/team-old/`。服务端在更新时会同时核对原路径和新路径。

**跨 Agent 交接**时，假设研发在 Codex 取回第 17 版原件，带 `If-Match: "17"` 提交实际变更，取得第 18 版和新的资产标识。测试在 DSH 使用自己的身份查清单，取回并核对第 18 版。测试若先提交了第 19 版，其他基于第 18 版的提交会收到 409。具备读取权限的协作者应回读最新版本、合并差异后再提交。单向上报程序遇到版本冲突时应停止并交由有读取权限的人处理。

[合成交接回放](../benchmarks/check_handoff.py)使用 HTTP 客户端和 MCP Python SDK。上例中的 Codex 和 DSH 表示两种调用方，请在自己的客户端核对接入和权限。

### 2.2 文件、查询和下载

下表 HTTP 路径均以 `/api/v1` 为前缀。集合、文档和原件标识来自已授权的查询结果。

| 操作 | HTTP | MCP 或网页行为 |
|---|---|---|
| 找文件 | `POST /files/search` | `find_files` 查询候选及可用性 |
| 浏览目录 | `GET /files?collection=…&path=…` | `list_files` 按集合与相对路径列出直接子项 |
| 查看原件详情 | `GET /files/{asset_id}` | `get_original_file` 返回指定版本的元数据及可用的下载链接 |
| 取原件字节 | `GET /files/{asset_id}/original` | 按同一身份发起 HTTP 下载 |
| 预览 PDF 原页 | `GET /files/{asset_id}/pdf-pages/{page}?revision=…&sha256=…` | 仅对声明 `pdf_preview` 的修订提供已核验的 [WebP 页图](PDF-PREVIEWS.md#接口和限制) |
| 检索与查规格 | `POST /search`、`POST /facts` | `search`、`facts` 返回证据、检索方式及可用分数 |
| 回读正文 | `GET /docs/{doc_id}/revisions/{revision}/text` | `read` 可附 `asset_id` 固定原件，按行或字符偏移定位 |
| 上传新文件 | `POST /collections/{collection}/files` | 网页或 HTTP 提交文件和元数据 |
| 提交文档 | `PUT /collections/{collection}/docs/{doc_key}` | `write_document` 整篇提交 Markdown。更新已有文档须带版本条件 |
| 查任务回执 | `GET /jobs/{job_id}` | `get_write_job` 只查本人仍有权写入的任务。HTTP 还允许 `admin.read` 查看 |

文件的 `kind` 采用 `schematic_pdf`、`design_source`、`source_code`、`datasheet`、`firmware`、`document`、`image`。`image` 仅供连接器登记已核验来源和媒体元数据的图片，普通图片上传请选择 `document`。PDF 原页由独立的 `pdf-pages` 接口按修订和摘要提供，使用原件读取权限。文件查找结果 `outcome` 与能否下载独立判断。

- `found` 表示目标明确。指定列表查询可返回多项。查单个文件时先确认唯一命中。只在可下载时提供 `links.original`。
- `ambiguous` 返回有权访问的候选与型号、版本或路径差异，暂不提供下载链接。选定后按固定标识查看详情，或补齐条件重新查询。
- `not_found` 表示授权范围内没有匹配项。`reference_only` 表示仅有来源记录，`unavailable` 表示原件当前不可取。两者都不能用描述文档或派生文本替代原件。

`links.original` 是站内路径。请求原件时，服务端核对身份、可见性、长度和 SHA-256，校验失败时停止交付。下载方应将返回字节与清单中的长度、摘要比对。分享链接只传递原件标识，已下载到本地的副本不在服务端撤权范围内。

服务响应设置 `Cache-Control: private, no-store`。进程内可按集合、目录代次和索引代次复用清单元数据。链接与来源按本次授权生成。文件查询游标绑定身份、授权版本、查询参数与目录代次，使用辅助证据时还需核对索引代次，过期返回 409 时从第一页重查。

管理审计 `GET /admin/audit` 按 ID 降序返回。下页用本页最后一条的 `id` 作为 `before_id`，避免列表读取产生的新记录影响翻页。旧版 `offset` 仍可单独使用，不能与游标同时指定非零偏移。

### 2.3 引用、出处与附带文件

内容引用包含 `collection`、`doc_id`、`revision`、`asset_id` 和适用的页码、行号。路径按集合的 `show_path` 策略展示。只有目标集合的 `files.read` 授权才会带来原件链接。阅读解析正文另验 `text.read`，若指定资产与引用不符或该修订尚未就绪，返回 409。

受控来源可用 `evidence_collection`、`evidence_path`、`evidence_line` 和 `evidence_sha256` 固定出处。原件版本为 `source_rev`，产品页可用 `evidence_source_rev` 单独固定。普通上传不能设置这些受控字段。只有对出处集合有读取或检索权限且证据页通过核对时，才提供来源位置。显示路径还需来源集合允许。阅读带行号的 `source_citation` 需要来源集合的正文权限及就绪的对应版本。

共用手册的 `source_citations` 只列出可读且通过核对的来源。选定产品后再给出该产品的 `source_citation`。产品页更新、撤回或解析状态变化后，不把旧引用套到新行号。未固定页面摘要的旧引用遇到同版同路径内容冲突时停止来源定位。

设计资料用 `license_ref` 固定上游许可，`attribution_ref` 指向连接器生成的署名。取得这些附件还需 `licenses` 的 `files.read` 授权。`generated_attribution` 有独立身份和生成内容摘要，不能代替上游许可证。参见[查出处和领取附带文件](FETCH.md)。

## 3. 原件、修订与并发更新

`doc_id` 是稳定的逻辑文档标识。`doc_key` 在集合内唯一。`asset_id` 固定绑定一篇文档的一个修订，包括仅登记来源线索的记录。新修订分配新资产，旧地址始终指向旧版本。相同字节可按 SHA-256 去重，各份资料仍独立授权。

| 场景 | 行为 |
|---|---|
| 上传新文件 | 使用 multipart 字段 `file` 和 JSON 字符串 `metadata`。默认路径取原文件名。路径或文档键被占用时返回 409。超限返回 413，不支持的格式返回 415 |
| 提交现有文档 | HTTP PUT 使用 `expected_revision` 或 `If-Match`，缺少条件返回 428，两者不一致返回 400。MCP `write_document` 必填 `expected_revision`（新建填 0），缺少时 HTTP 200、`isError=true`、`structuredContent.status=400`。修订过期时 HTTP PUT 返回 409，MCP 工具的 `structuredContent.status` 为 409 |
| 提交未变化的内容 | 内容与元数据均相同且版本条件通过时返回 `unchanged`，沿用原修订和资产标识 |
| 有效变更 | 在同一清单事务内检查授权、版本与路径，写入修订、当前指针、任务和审计。两个基于同一修订的不同更新只能有一个成功 |

### 3.1 从上传到可检索

1. 服务校验文件，计算长度和摘要，将暂存字节写为不可变原件。上传成功的 POST 返回 202，**此时原件已登记**，回执包含 `doc_id`、`asset_id`、`revision`、`job_id`。有效变更的 PUT 返回 200。原件下载无需等待正文解析。
2. 后台任务按固定资产处理可解析文件。任务发布时核对当前修订和解析器版本，过期任务标记为 `superseded`。当前原件可用、解析状态为 `ready` 且 `indexed_version` 匹配当前解析器时，才参与正常检索。解析失败仍可按原件权限取件。
3. 管理员可带当前修订条件撤回文档。回滚接口对未撤回文档选定一个已有修订，按预期当前版本再发布为新修订。文档回滚和从备份恢复整库是两种操作，后者见[运维说明](OPERATIONS.md)。

### 3.2 存储职责

| 状态目录中的相对名称 | 内容 |
|---|---|
| `staging/`、`sources/` | 暂存和按摘要分层存放的原件 |
| `manifest.sqlite` | 集合、授权、会话、文档、修订、任务、审计、来源快照和异常记录 |
| `index.sqlite` | 解析正文、事实、全文索引、标题和引用位置 |
| `title_vectors.sqlite` | 可重建的标题向量缓存 |
| `model_usage.sqlite` | 按时间和操作统计的模型用量 |

目录来自清单，服务按调用者授权提供访问。直接开放底层存储会绕过这些检查。备份、校验、恢复与派生索引切换按[运维流程](OPERATIONS.md)执行。

## 4. 管理 API 与审计

管理 API 路径均以 `/api/v1/admin` 为前缀。参照[签发指定权限的密钥](KEY-API.md)创建读者身份、核对授权、查回执和撤销。

| 权限 | 方法 | 资源 |
|---|---|---|
| `admin.read` | GET | `/status`、`/retrieval`、`/collections`、`/keys`、`/jobs`、`/snapshots`、`/audit`、`/logs`、`/usage` |
| `admin.write` | GET | `/key-operation` 查询创建或轮换授权的提交状态，原签发身份须带原 `Idempotency-Key` |
| `admin.write` | POST | `/keys`、`/keys/{id}/rotate`、`/keys/{id}/revoke`、`/collections`、`/reindex`、`/jobs/{job_id}/retry`、`/docs/{doc_id}/rollback`、`/rules` |
| `admin.write` | PATCH | `/collections/{id}` 更新引用路径显示策略 |
| `admin.write` | DELETE | `/docs/{doc_id}` 带版本条件撤回 |

若收到 `503 write_outcome_unknown`，请先按[故障排查](AGENT-SETUP.md#常见问题)核对修订、任务或授权回执，勿盲目重试。

「检索与模型」展示获准集合、标题数量、待嵌入数量、模型配置和 UTC 当日用量。状态包括「未启用」「索引不完整」「已就绪」「已降级」。逐次检索是否使用模型应查看该次响应的 `retrieval`。任务列表的 `retryable` 标识当前修订最近一次可重试的失败，若目标已变化，重试会返回 409。

服务端保存密钥摘要、可识别前缀、授权策略、版本及有效期和撤销时间。审计按请求记录时间、身份、操作与结果，并按操作记录集合、文档、修订、字节数或任务标识。查询摘要字段为 `query_hash`，审计表不保存原始查询、文件正文或密钥明文。请求速率超限返回 429。内网访客共享 `lan-reader` 审计身份，服务按直连来源分别限流。

## 5. 怎样验收

[网页验收](../tests/web/README.md)区分本地隔离测试和部署后的只读检查。`tests.web.lan` 验证免登录与身份切换，`tests.web.access` 在临时库中实际签发、轮换和撤销密钥，`tests.web.navigation` 检查部署后的入口、权限和检索路径，配置管理员身份时只打开创建表单并核对授权选项，不提交。请勿把临时库结果当作生产部署记录。
