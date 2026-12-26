# 运行中央文件库

新部署从[初始化和授权](#初始化和授权)开始。已有库请先看[切换索引](#更换解析器与切换索引)和[备份与恢复](#清单和原件)。v3.9.x 使用 `local-6` 解析器。保留旧代码、独立运行环境和上一次可验证的备份，直到新版本验收完成。

## 初始化和授权

使用 Python 3.11 或更高版本，以及支持 FTS5、JSON 的 SQLite 3.35 或更高版本。以下命令由服务账号在固定版本的源码根目录运行。状态、凭据、导入清单与备份均放在源码树外。`KB_HOME` 默认指向当前工作目录下的 `.kb`，**每次维护先确认使用同一绝对路径**。命令行不会自动读取 systemd 的环境文件。

### 全新部署

仅对全新的状态目录执行一次。示例使用仓库中用户级 systemd 单元的默认布局，下文的 `config/` 和 `state/` 均位于 `$base` 下。`current` 与 `env` 分别指向这一版的源码和环境，服务运行期间不要在原位置换版本。每步成功后再继续。

```sh
umask 077
base="$HOME/.local/share/m5kb"
export KB_HOME="$base/state"
runtime="$base/venvs/$(git rev-parse --short=12 HEAD)"
mkdir -p "$base/config" "$base/venvs" "$HOME/.config/systemd/user"
UV_PROJECT_ENVIRONMENT="$runtime" uv sync --frozen --no-dev
kb="$runtime/bin/kb"
"$kb" init --output "$base/config/bootstrap.key"
"$kb" worker --once
"$kb" verify
ln -s "$(pwd -P)" "$base/current"
ln -s "$runtime" "$base/env"
```

`init --output` 必须新建普通文件。已有文件和符号链接（包括悬空链接）都会使创建失败。父目录可经符号链接到达，请先确认实际写入位置。程序先将凭据文件及父目录同步到磁盘，再提交引导身份。保管好新建的 0600 文件，不带 `--output` 会把密钥输出到终端。已有库会拒绝重复初始化。

首次登录后在「管理」中选择「创建密钥」，或使用 `admin.write` 权限向 `POST /api/v1/admin/keys` 提交[授权策略](ACCESS-AND-FILES.md)。新密钥仅展示一次。管理权限不自动授予原件、正文或搜索权限。

个人 API 使用 Bearer 认证。网页用 `POST /api/v1/session` 换取 8 小时 HttpOnly 会话，同源写请求带 `X-KB-Request: web`。`GET /api/v1/me` 返回当前权限。撤销或轮换立即使旧会话失效。访问限额默认每分钟 6000 次，个人按身份、内网读者按直连来源计数，可用 `KB_REQUESTS_PER_MINUTE` 调整。

**批量查阅和限流。** HTTP 和 MCP 共用最近 60 秒的请求额度。将多个验收程序、网页和个人脚本的请求合在一起计算。HTTP/MCP 成对校验一次通常会发两条请求，取原件、确认身份和翻页还会额外计数。分批执行，给交互查询留出余量。

额度耗尽时返回 HTTP 429。首个名额到期前的剩余秒数会向上取整，放在 `Retry-After` 中。被拒绝的请求不续期。这个时间不预留名额，并发读取时仍可能再次遇到 429。未开放任何额度时没有可预计的恢复时间。网页显示等待提示，CLI 和 Skill 桥接在可用时返回整数 `retry_after_seconds`。客户端不会自动重放写入。

### 端口、TLS 与常驻服务

`kb serve` 手动运行默认监听 `127.0.0.1:8000`，不带证书时仅供本机调试。更改监听须显式传 `--host` 和 `--port`，非回环地址还须同时提供 `--cert` 与 `--key`。网页、`/api/v1`、`/mcp` 和 `/healthz` 共用一个端口。

[API 单元](../ops/m5kb.service)总是启用 TLS。准备 `config/tls.crt` 证书链与 `config/tls.key` 匹配私钥，证书 SAN 应覆盖客户端使用的域名或 IP。服务账号须能读取文件，配置目录设为 0700，私钥与环境文件设为 0600。私有 CA 证书通过独立可信渠道核验后安装，客户端保持证书和主机名校验。以下是 `config/service.env` 的回环测试配置，正式部署改为获准监听的接口和端口，并用防火墙限制来源。

```ini
KB_HOST=127.0.0.1
KB_PORT=8443
```

API 另读可选的 `config/lan.env`、`config/models.env` 与 `config/pdf-previews.env`。可独立启用[PDF 原页预览](PDF-PREVIEWS.md#部署与验证)。[解析进程](../ops/m5kb-worker.service)独立处理本地队列。[标题向量进程](../ops/m5kb-titles.service)读取 `config/models.env`，仅在启用标题嵌入后启动。API 与标题进程还共用可选的 `config/review.env`，用于提供审核文件路径。三个单元共享 `state`，各自设置 `KB_HOME`。不要在某一个环境文件中单独覆盖它。环境文件中使用实际绝对路径，`$HOME` 等 shell 变量不会展开。

```sh
install -m 600 ops/m5kb*.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now m5kb-worker.service m5kb.service
systemctl --user is-active m5kb-worker.service m5kb.service
```

单元更新后重新安装、加载并重启受影响服务。仅修改环境文件或 TLS 文件时重启读取它们的进程。确认服务账号的用户管理器在无人登录和重启后仍会运行。

检索、事实查询、找文件和目录浏览共用本地并发上限。HTTP 和 MCP 在完成身份校验、计入请求额度并收到请求体后排队。每个服务进程默认同时处理 2 个此类查询。排队时不占用工作线程和数据库连接。轮到请求时重新核对权限并读取当前版本。遇到模型请求或等待同一请求的结果时，释放本地名额，模型仍按自己的并发和预算执行。登录、撤销密钥、上传、下载和审计不经过这个队列。

可设置 API 环境变量 `KB_LOCAL_READ_SLOTS=1` 至 `32` 调整并发，设为 `0` 可关闭本地排队。重启 API 后生效。请在相同的产品检索、UIFlow2 查询、服务指南和原文回读混合负载下比较端到端延迟、未发出请求数及审计时间。增加进程还会拆分每分钟访问限额和模型请求缓存，单实例试点保持一个 HTTP 进程。

**并发请求的审计写入。** 从 v3.5.2 起，可在 API 进程设置 `KB_AUDIT_BATCH_SIZE=16` 并重启，范围为 1 到 64，默认值 1 沿用逐请求写入。大于 1 时，一个专用线程复用 SQLite 连接，每次只合并已经在等待的请求，最多写入指定条数。空闲时收到一条就立即处理。排队达到上限后，新请求等待写入名额。每个请求仍有独立记录，提交使用 `synchronous=FULL`，响应等待提交结果。索引、授权和业务变更沿用各自的事务。停止服务会等待已接收的审计记录写完。

从 3.6 起，批量审计队列达到容量后，同一服务事件循环的请求轮流等待入队，避免大量等待占满处理健康检查的线程池。已进入交接过程的记录会在客户端取消后继续入队，停服时先完成交接再排空。磁盘同步变慢时，健康检查仍可能成功，受保护的请求却要继续等待。应同时观察端到端延迟、审计用时、未发出的请求和逐条回读速率。

一次提交失败会影响整批响应，返回 503。请先核对业务操作是否已经生效。存储延迟高时，分批提交能减少写盘次数，单次落盘的延迟仍会影响读者。用同一份数据、相同并发和磁盘条件比较两种配置，结合 `KB_SERVER_TIMING` 的审计时间和混合负载的 P99 判断效果。若需恢复逐请求写入，设置为 1 并重启 API。在进程运行期间切勿移动、替换或手工截断 SQLite 文件及其 WAL 和共享内存文件。

在包含相同资料的恢复副本上，使用[并行模拟三类读者](../benchmarks/README.md#并行模拟三类读者)的方法做对照。先只运行主负载，再加 `--mixed-readers`。两次均应检查 `passed`、`dropped` 和 `fast.end_to_end_ms.p99`。第二次还要核对每组的实际完成量和错误数。将服务器本机与读者电脑的结果分开记录，避免把网络和排队时间都计入后端处理时间。

对资料较多且有并发读取的实例，可在 API 单元的环境文件设置 `KB_SERVER_GC_THRESHOLD=7000`。这是 `kb serve` 在运行期间使用的 Python 第零代垃圾回收阈值，允许 700–50000 的整数。留空时请删除整行，以保留解释器默认设置。该选项不影响解析、标题索引或嵌入其他程序的 ASGI 应用。实际收益取决于 Python 版本、堆大小和负载。比较相同请求、同样的同期更新和内存峰值后再启用，移除该项并重启 API 即可恢复默认值。

### 服务验收

- 使用受信任的 HTTPS 地址请求 `GET /healthz`。`{"status":"ok"}` 只说明清单版本通过检查。
- 使用 `admin.read` 查看 `GET /api/v1/admin/status` 的 `parse_status`、`incidents` 和代际，再检查 `GET /api/v1/admin/retrieval` 的向量与模型状态。`kb verify` 检查原件及 `ready` 修订的全文索引分区、分块覆盖与引用，`indexed_revisions` 为核验的就绪修订数。待解析或失败任务须另外排查。
- 用读者身份从网页与 MCP 查同一份获准资料，回读引用并比对领取原件的 SHA-256。另测未授权集合、写入及管理入口的拒绝结果。

### 内网免登录只读

默认关闭。启用时在 `config/lan.env` 同时设置以下三项，多个值以逗号分隔。示例仅供回环测试，正式部署请填写获准的直连来源、实际访问地址和已批准的公开集合，重启 API 后生效。

```ini
KB_LAN_NETWORKS=127.0.0.1/32
KB_LAN_HOSTS=127.0.0.1:8443
KB_LAN_COLLECTIONS=products-docs
```

- 网段使用私有 IPv4 或 IPv6 ULA 的规范 CIDR，回环仅允许单一地址。`KB_LAN_HOSTS` 匹配实际 `Host` 头，包含客户端发送的端口，不加协议或路径。集合必须已存在且为 `sync`。缺项或无效配置会阻止启动。全部移除并重启 API 即关闭。
- 仅向可信网段直连开放，不允许代理代转。服务使用连接来源，带 `Forwarded`、`X-Forwarded-For`、`X-Forwarded-Host`、`X-Forwarded-Proto` 或 `X-Real-IP` 的请求不适用免登录。提交了无效 Bearer 或会话的请求会被拒绝。
- 从获准地址不带凭据访问 `GET /api/v1/me`，应见 `guest: true`、名称“公司内网”和 `files.read`、`search`、`text.read`。只开放指定集合的查询、回读与原件领取及配套客户端，禁止管理、写入、规则和内部报告。开放集合前应审查其中的原件和可读历史修订。

## 安装只读客户端

用 `uv build --wheel` 打包当前版本，发布者核对 wheel 的 SHA-256 后，在独立环境安装受信任的文件。若需要可复现安装，先用 `uv export --frozen --no-dev --no-emit-project -o requirements.txt` 导出带哈希的依赖，执行 `uv pip install --require-hashes -r requirements.txt`，再用 `uv pip install --no-deps` 安装指定 wheel。

命令行 `kb query`、`kb read`、`kb find`、`kb get` 读取 `BASE_URL` 和可选的 `KB_CA_FILE`，无需本地清单。个人模式设置 `KB_TOKEN_FILE`，不分发引导密钥。内网读者在每条子命令后显式加 `--lan-readonly`，使用 HTTPS，无需个人密钥。参见[查证据](QUERY.md)和[领原件](FETCH.md)。

## 受控来源

同步前运行[本地 Git 变化预检](SOURCE-STATUS.md)。指定每个来源各自的已发布提交和目标提交。输出只包含分类计数和待复核项。站点实际内容、同地址换图和授权变化需要独立核验。预检不会修改服务，也不会自动发布。

`POST /api/v1/admin/collections` 创建集合，参数为 `id` 和 `channel`。受控同步使用 `sync`，协作写入使用 `upload`。产品、手册、设计、图纸和固件集合默认只接受同步，`progress`、`daily-reports` 接受授权上传。管理权限本身不授予取件权。

```json
{
  "sources": [
    {
      "source": "Demo release",
      "source_rev": "batch-001",
      "connector": "directory",
      "collection": "products-docs",
      "root": "approved",
      "entries": [
        {"path":"Board.md","metadata":{"product":"DemoBoard","sku":"TEST-B","locale":"zh_CN"}}
      ]
    }
  ]
}
```

将清单放在受保护的位置，同级 `approved/Board.md` 准备获准原件，运行 `uv run kb import /path/to/plan.json`。只读取列出的相对路径，逐层拒绝符号链接。建议提供每条记录的 `sha256`。换快照时新增 `expected_snapshot` 指明上次返回的快照 ID。同一来源版本的更正也建议带上该条件。已完成的计划可以重放，若其间发生了更正，旧条件不能覆盖更新的数据或改变当前发布指针。每个来源独立提交，缺项、中断和空清单不会推断删除。显式 `reference_only: true` 只登记线索。目录与 Git 导入均支持重复执行。

`connector: git` 使用本地受控仓库和完整提交号，拒绝符号链接、子模块和 LFS 指针。代码集合使用 `code:<repo>`。同一路径在不同快照独立登记，目录以仓库相对路径浏览，`commit` 可指定历史提交。当前版本由已发布快照指针确定。选中的单个源文件不表示完整构建包。

### 切换代码提交

- 代码来源默认发布为当前版本。仅登记历史材料时设 `current_release: false`。首次发布新提交可带 `expected_head` 固定仓库当前提交，避免依据过期状态发布。若已有当前提交，切回曾登记的提交必须填写 `expected_head`，值为切换前的完整 40 或 64 位小写提交号，可在当前代码查找结果的 `commit` 核对。
- `expected_snapshot` 仍只约束同一来源。该来源换版时同时遵守原快照条件。仓库只有历史记录、从未发布时，首次启用已登记提交需用对应来源的最新 `expected_snapshot` 确认。
- 切换时需重新提供目标提交在该集合已登记的全部路径和原件。未提供全部路径、版本中有撤回记录、仅有线索或故障未修复时拒绝切换。清单外的仓库内容仍由接入方审核。不同提交使用独立文档键。
- `changed` 统计文件修订，`head_changed` 表示是否切换提交，`active_commit` 返回切换后的当前提交。指针切换与文件登记在同一事务中完成，生成 `code.release` 审计记录。若返回 409，先核对当前提交和来源快照再决定是否重试。

[试点准备脚本](../ops/prepare_pilot.py)接受新输出目录、产品文档检出目录、已获准的 CoreS3 样本目录与 M5Unified Git 仓库。使用 `uv run python ops/prepare_pilot.py OUT DOCS SAMPLES UNIFIED`，只读取脚本中固定的清单。样本目录包括两份原理图 PDF、CoreS3.stl 和 M5_Hardware 的 LICENSE。生成物须在受控位置保存。需先新增 `code:M5Unified` 和 `licenses` 两个同步集合。授权使用代码时同时提供对应许可证。

## 文件接口和回归

- 直接查目录和领取原件见[文件契约](FILE-CATALOG.md)。先判歧义，再按游标分页。`GET /api/v1/files/{asset_id}` 可重新确认一条候选。目录默认当前版，历史资料用 `include_history` 或精确版次查找。
- `POST /api/v1/collections/{collection}/files` 使用 multipart 的 `file` 和 JSON 字符串 `metadata`，默认上限 64 MiB，可通过 `KB_MAX_BYTES` 设置。202 回执表示已完成持久化登记，解析独立排队。原件只按附件交付，不解压或执行上传内容。
- `PUT /api/v1/collections/{collection}/docs/{doc_key}` 写 Markdown，支持 `If-Match` 或 JSON 中的 `expected_revision`。回滚使用 `POST /api/v1/admin/docs/{doc_id}/rollback` 和 `{"revision":1,"expected_revision":3}`，成功产生新修订。软删后业务键与路径继续保留，防止同步误恢复。
- `uv run python -m benchmarks.replay_files --live --http-only` 启动独立临时服务，不读取现有数据。对实际服务设置 `BASE_URL`、`KB_TOKEN_FILE` 和可选的 `KB_CA_FILE`，运行 `uv run python benchmarks/check_originals.py OUT/plan.json`。按原件逐字节验收，独立列出线索。

## 知识检索、Web 与 MCP

同步时若查询跨越多次目录或索引提交，服务会重新取得一致视图。只在连续两次读取都碰到版本变化时，最后一次尝试前才会等候短暂的稳定期，每 25 毫秒检查一次，最多四次，随后重新鉴权。持续变更可能返回 `409 Results changed, repeat query`，此时重新发起查询。直接返回的权限错误、过期游标、引用不匹配和写入冲突不适用这项重试。

使用与 API 同版本、同一 `KB_HOME` 的 `kb worker`。`kb worker --once` 在当前可处理的任务完成后退出。

处理中的任务租期为 300 秒，进程每 60 秒按认领凭据尝试续租。连续五次过期后，下次认领时记录 `lease_expired`，当前修订的任务标为 `failed`，已被替代的标为 `superseded`。先排查进程退出和存储阻塞，再对可重试的任务执行重试。

解析器读取 UTF-8 文本和有文字层的 PDF，保留原文行号、表格列与 PDF 页码。无文字层的扫描件需要另行处理。解析失败仍保留原件。修复来源或配置后，可用 `POST /api/v1/admin/reindex` 重试当前修订，请求体为 `{"doc_id":"…"}`、`{"collection":"products-docs"}` 或 `{}`，受影响内容进入待解析状态。更换解析版本请执行[完整索引切换](#更换解析器与切换索引)。

### 可选的标题向量服务

本地解析和标题索引不依赖模型。先验收本地查询，再按[检索与模型配置](RETRIEVAL-V2.md)设置 `config/models.env`。`KB_MODEL_COLLECTIONS` 留空时关闭外部模型。启用时只允许已获准外发的 `products-docs`、`uiflow2-docs`、`schematic-desc` 同步来源，和内网免登录集合分开配置。`KB_MODEL_KEY_FILE` 仅填写密钥文件的绝对路径，文件归服务账号所有，使用 0600 普通文件，禁止符号链接。

- 启用嵌入后执行 `systemctl --user enable --now m5kb-titles.service`。进程运行 `kb titles --watch`，每轮最多处理 8 批，每批最多 32 个标题，间隔 30 秒。已有有效向量会复用。未启用嵌入时该命令正常退出。
- 模型配置变更后重启 API 与已启用的标题进程。要完全停用外部调用，停用标题进程，移除共享模型配置并重启 API。仅停止标题进程时，API 仍可调用模型。单次查询可指定 `kb query --retrieval local`。
- `kb titles --status` 只检查本地配置、计量和标题覆盖，不发起模型调用。运行它的终端须设置与服务相同的模型环境变量。优先在管理端检查 API 实际加载的配置与降级状态。`warming` 时观察 `titles.pending` 是否下降，`ready` 仍需实际查询确认模型可用。`degraded` 时检查密钥文件、额度、网络与服务日志。
- 手工执行 `kb titles` 会向提供方发送待嵌入标题并计入额度。先停止常驻标题进程，完成后再恢复。不要手动删除锁文件。

### 网页与引用回读

网页入口为服务根路径。文件、内容、规格、协作和管理按登录者的权限显示。历史文本使用 `GET /api/v1/docs/{doc_id}/revisions/{revision}/text`，字符偏移从 0 开始，行号与页码从 1 开始。用 `line` 和可选的 `before` 可直接定位行号。带上引用里的 `asset_id` 可锁定资产。资产不符返回 409，行号不存在返回 400。下一页使用 `offset`，不再传行号和前文行数。原件与派生正文分别检查权限。问答返回证据和结构化判定，不自动编写推测性的答案。

### 批量领取文件

在文件库同一个目录或同一次已明确的查询中勾选原件。加载更多时保留勾选，切换目录和查询时清空。仅在有原件权限、状态为可取、大小和摘要齐全且浏览器支持校验时显示批量选择。需要澄清时先核对对象和版次。仅有线索的资料不能加入清单。

点击“批量取件”，核对文件名、路径、版本、数量和总大小，再点“确认取件”。网页每批最多选择 20 份、合计 64 MiB，逐件重新鉴权，校验长度和 SHA-256 后发起下载。可在途中停止，已开始的下载仍需在浏览器管理。身份或权限失效会停止余项。浏览器可能限制连续下载，请核对保存结果。若需重试，点对应行的“单独下载”，服务将重新检查权限和字节。

### Agent 接入

Agent 通过服务根路径下的 `/mcp` 使用 Streamable HTTP。参见[客户端与 Skill 接入](AGENT-SETUP.md)。内网只读身份提供 `find_files`、`list_files`、`get_original_file`、`search`、`facts`、`read` 六个工具，开放 `docs-center` 时另有 `docs_center`。个人 Bearer 身份按授权提供工具，可另有 `applicable_rules`。对至少有一处有效上传授权的写入者，另提供 `write_document` 与 `get_write_job`。工具返回的原件地址是站内相对地址，仍须以同一身份下载并比对 SHA-256。服务采用无状态 JSON 响应，不开放管理工具。每个客户端独立保管身份文件，避免把密钥写入参数或项目配置。

例如，在已授权的进度集合调用 `write_document`，提交的是整篇 Markdown。首次创建明确传入整数 0。修改时填入读到的当前修订号，元数据可只传要修改的字段。

```json
{"collection":"progress","doc_key":"sample","markdown":"样机已送测","expected_revision":0}
```

- 回执含 `doc_id`、`asset_id` 和 `revision`，有新任务时用 `get_write_job` 传入 `{"job_id":"…"}` 查看本人任务。未变更时返回 `unchanged`，不产生新修订。
- 工具失败检查 `isError` 和 `structuredContent.status`。409 表示冲突。重新获取当前修订，读回并合并后再提交。只写身份应停止并交给有权读取的协作者处理。不得直接递增修订号重试。
- 写入授权可限单篇或路径前缀。移动文档要求同时有权写入新旧路径。日报使用 `report:作者标识:YYYY-MM-DD`，`metadata.author_id` 和 `metadata.report_date` 必须与业务键一致。同步集合与规则发布不经过此工具。
- `uv run python -m benchmarks.check_handoff` 用两个独立身份和本机临时库回放同时更新、冲突、合并、旧版回读和原件校验，不改变试点资料。

对实际服务使用专用验收身份，设置 `BASE_URL`、`KB_TOKEN_FILE` 和可选的 `KB_CA_FILE` 后，可分开复验以下路径。

```sh
uv run python -m benchmarks.replay_files --live
uv run python benchmarks/check_originals.py OUT/plan.json --mcp
uv run python benchmarks/check_facts.py
uv run python benchmarks/check_questions.py
uv run python benchmarks/check_mcp.py
uv run --no-sync --with playwright==1.64.1 python -m tests.web.pilot --preview --plan OUT/plan.json
```

浏览器测试依赖对应 Playwright 浏览器。独立的合成界面测试入口为 `python -m tests.web.browser --browser chromium`，也可指定 firefox 或 webkit。试点基准的 20 项统计包括资料冲突、证据不足和文档定位，不能用它代表 20 道题都有确定的事实答案。启用模型的服务可能产生外部调用，验收前确认测试范围和预算。

导入下一节的全部扩展产品后，可给 `tests.web.pilot` 追加 `--expanded`，以只读身份实际核对主机原理图和结构件两件下载，复验按供电工况确认电流、超出量程时缺证，以及按候选型号重查。若已同时导入扩展模板和封装，再加 `--templates`。

## 文档中心同步

内网文档中心使用 [portal_sync](PORTAL-SYNC.md)，按固定 Git 提交核对线上目录、页面摘要、筛查记录和引用行。门户中的知识库使用说明也从这个来源维护。发布到 `internal-docs` 后，用 `{"mode":"catalog","collections":["internal-docs"]}` 检查快照，再用 `{"q":"如何查知识库的资料","collections":["internal-docs"],"retrieval":"local"}` 检查正文。没有变化的页面沿用原修订的来源提交，不能把整站提交号强加给每一页。

公开产品教程见[服务、教程和示例](CENTER-SYNC.md)。`python -m ops.center_sync` 负责准备、预览、审核后增量发布。首次导入完成且索引就绪后，可将 `docs-center` 追加到已开放的内网集合。已颁发的密钥保留原授权。升级后要同时运行新版 API 和解析 worker，确保教程进入独立的页面与段落索引。验证时先看 `kb center`，再运行[逐页清点与回读](../benchmarks/README.md#公开产品教程复验)。

## 更新嵌软手册

按[嵌软手册更新步骤](EMBEDDED-HANDBOOK.md)采集现行条款、复核脱敏副本和附件、核对在库手册。通过预览和固定摘要发布后，再开启 `embedded-handbook` 的读权限。可在 API 环境单独配置 `KB_HANDBOOK_ORIGIN` 指向内网原站，以便读者从未脱敏的公开条目回到对应章节。内网地址、审批材料和原件不进仓库。不要将本集合加入外部模型来源。

## 导入公开代码和网站原文

在服务目录外准备已经审阅的原件和 `sources.json`。只使用上游已发布的版本。下列命令在已设置 `KB_HOME` 的服务环境运行。预览和发布均不联网。

1. 核对仓库来源、公开权限、适用对象、许可及完整提交。清单是数组，每个代码来源指定 `repo`、`commit` 和 `paths`，使用同目录的 `<repo>.git`。适用时用 `license` 指定仓库的许可路径。审阅每个路径，更新时保留仍需提供的同源文件。网站项指定 `site` 和 `subject`，同目录保存对应的 `<subject>.html`。核对原始网页和提取后的正文。
2. 在隔离副本运行 `python -m ops.public_references "$SOURCE_DIR"`，检查来源、摘要和将被替换的修订。复核预览后以 `--apply "$PREVIEW_SHA256"` 发布到副本，完成解析并校验每条引用。生产库先备份并重新预览。快照或摘要变化时先查明原因。
3. 仅将确需共享且已复核的代码集合和 `public-references` 加入访客范围。单独验证检索、正文和原件授权。现有个人密钥保持原范围。恢复时同时核对代码版本、集合和索引。
4. 原件内部的许可证保留作分发依据。更新依据来自上游提交或网站抓取，检索时提取原文窗口。禁止用手写问答或未合并分支代替发布源。

## 持续更新产品、UIFlow2 和附件

同一批次先处理[产品页](PRODUCT-SYNC.md)，再从同一提交准备[内嵌协议、原图和 PDF](PRODUCT-MEDIA.md)。[UIFlow2 文档、Python 示例和积木工程](UIFLOW-SYNC.md)单独按版本维护。三条链路都要审核预览差异和预期摘要，发布后等解析任务完成，逐项核验并重跑预览。对删除、改名、同地址换文件、原来有文字的新 PDF 变为不可读等情况逐一复核。保持最后一次可用快照，禁止用不完整的扫描覆盖已有目录。

1. 重要更新先完成[备份与恢复](#备份恢复与撤回)。大批量图片核验和 PDF 提取放到离线目录。低优先级、分批限速传输，在隔离副本复演全量流程。压测分别记录平稳读取和导入并行时的响应、超时、客户端溢出、审计耗时与错件。
2. 复用 `local-6` 索引的存量实例可以运行 `kb backfill-pdf-pages` 补建物理页偏移，再执行 `kb verify`。第二次补建在就绪修订不变时应返回 `updated=0`。无需为补偏移重新向外部模型发送正文。
3. 先核实授权和正常取件，再决定是否把 `product-images`、`product-pdfs`、`product-protocols` 追加到 `KB_LAN_COLLECTIONS`。产品、原理图、数据手册和 UIFlow2 的集合仍需分别授权。`pdf-extractions` 仅存放解析依据，不向读者、内网访客或模型开放。读者凭对应原件集合的授权查询和回读。已有个人密钥保留原范围。
4. 服务进程与后台解析进程必须切到同一版本。使用获准的内网访客和个人身份各验一次，确认工具列表、旧引用、整页回读和下载字节。恢复后旧浏览器会话失效，个人用户需重新登录。核对最新授权、撤销状态与审计，按[恢复步骤](#校验和恢复)另行恢复模型计量。

### 芯片对照和原件说明

可选的 `component-notes` 是单独授权的只读同步集合。先由维护者在受控目录中核对产品页原始链接、工作表和对应协议，清除作者信息、批注、打印设置、外部引用及工作簿对象。只同步人工复核的 Markdown 摘录。前端、MCP 和 HTTP 都按调用者的实际权限展示。已经发出的个人密钥不会跟随内网读者权限的变化自动扩权。该集合只做本地查询，不能加入 `KB_MODEL_COLLECTIONS`。

- `role=register_table` 使用芯片名作为 `subject`。保留来源指纹以及原表模式、位置和保留段。第一列写模式与原表位置，第二列写十六进制地址或闭区间，可用 `·` 分隔寄存器符号。默认值写在独立列。模式、名称、单位或范围冲突应在同一行说明，不能用邻行推断。
- `role=reference` 记录原件及其与已有协议的关系。用 `evidence_collection`、`evidence_source_rev`、`evidence_path`、`evidence_sha256` 和 `evidence_line` 固定来源。原件说明不代替协议正文。当前来源发生变化后，不会把旧行号投射到新版本。
- 协议或产品更新前，复核对应说明的来源清单和行号，准备受控导入计划。原件版本、封面标识或锚点变化时暂停发布该说明，重新审阅，必要时撤下。通过 `kb import` 同步复核稿，运行解析后用 [统一查询](QUERY.md#回读附件和示例) 核对正常读者、无授权读者、冲突地址和修订回读。原表与校验材料只在受控归档中保存。

## 产品扩容

从固定产品目录提取 `public=true` 的中文页面。默认扩展 Unit 路径，也可显式选择 `--series`、`--path` 或 `--all`。先准备基础试点，再执行以下命令。

```sh
uv run python ops/expand_products.py MORE DOCS --all
uv run kb import MORE/plan.json
uv run kb verify
```

扩容脚本只读与产品目录同提交的普通 Git 文件。已收录的 33 页、未发布条目、整篇占位与目录外路径不进追加清单，核对 `MORE/report.json` 查看跳过原因。追加产品页不会自动保存链接指向的文件。用 `benchmarks/check_originals.py MORE/plan.json` 单独验收。规则发布和查询见[规则说明](RULES.md)。

后续产品目录换版使用[产品页增量更新](PRODUCT-SYNC.md)。先在开发环境从完整 Git 提交生成受控同步包，服务端先预览两组来源的差异，再用预览摘要有条件地发布。每个未修改页面保持原修订和来源行。其他集合继续单独管理。

## 从产品页登记原理图线索

先导入同一提交的 661 个产品页并完成解析。准备工具只读取本地 Git，不访问页面中的下载地址。冻结的中文目录为 `d2e7c87d8d0f1070a5954e2cb158e8dc01fa0810`。新建一个受控输出目录，先查看准备报告，再导入已经核准的清单。报告与清单留在仓库外。

```sh
uv run python -m ops.prepare_drawing_refs DRAWINGS DOCS
uv run python -m benchmarks.check_drawing_refs DRAWINGS/plan.json --docs DOCS --loopback
uv run kb import DRAWINGS/plan.json
uv run kb verify
uv run python -m benchmarks.check_drawing_refs DRAWINGS/plan.json --docs DOCS --live
```

`report.json` 列出 110 项接纳和 551 项排除理由。只接受产品名、唯一 SKU、页面标题、明确的原理图链接、PDF 文件名和同名预览均能对应的条目。8 项主板、102 项模块，59 项有文件版号。版号不代表硬件版。现有 CoreS3 图纸仍走原件清单。每个新条目以 `evidence_sha256` 固定来源页面，`reference_only` 本身没有 PDF 原件摘要。当前生成的 `plan.json` 文件 SHA-256 为 `aaead1ce57a741284e8349382685b7ecf300b40f3d06c6c487e55f788117cf86`。

`--loopback` 使用独立临时库和真实回环服务。`--live` 只读现有服务，身份需有 `schematics` 的原件权限和 `products-docs` 的正文权限。按产品、SKU、文件名和显式版本核对 HTTP 与 MCP，检查错误硬件版及文件版无匹配，逐项读回来源行并对照 Git。未归档时无下载链接，直接请求原件须返回 410。网页复测在 `--expanded` 之后增加 `--drawings`。

本清单只适用于指定快照。产品页换版后，旧文件名不能证明链接仍有效。按[产品同步说明](PRODUCT-SYNC.md)检查受影响的引用，核对新正文、行号和摘要后再发布线索修订。若以后取得可分发的 PDF，需另行复核批准的来源、适用对象和原件字节。

## UIFlow2 文档和手册出处

以下步骤只复现最早一批样例。更新完整语料请使用[版本化 UIFlow2 同步](UIFLOW-SYNC.md)。基础清单含 IMU。先建好 `licenses` 同步集合，指定本机的产品文档和 UIFlow MicroPython 检出目录。导入后等待 worker 处理完，授予相应的 `search` 与 `files.read` 权限，再分协议验证。

```sh
uv run python ops/expand_uiflow.py API_DOCS DOCS UIFLOW
uv run kb import API_DOCS/plan.json
uv run python -m benchmarks.check_uiflow
uv run python -m benchmarks.check_uiflow --mcp
uv run python benchmarks/check_originals.py API_DOCS/plan.json
uv run python benchmarks/check_originals.py API_DOCS/plan.json --mcp
```

清单先登记版权声明和许可，随后是 24 篇 Git 文档与一份由 SHA-256 固定的 USB Host 文档。脚本同时核对这份生成件对应的 RST 源文件。文档提交不表示固件发行版。API 查询如 `UIFlow2 Speaker.setVolume`，命中须回到原始声明行。测试包含不存在的方法与缺少无线协议规格的反例。

文件详情中的“定位来源行”需要来源集合的 `text.read`。来源文档必须仍然有效、来源修订一致且解析就绪。手册状态为 `reference_only` 时只说明产品页引用过这份资料。可用[命令行客户端](FETCH.md)按摘要领取已归档文件。

## 从产品页补充手册出处

基础清单已含 11 份 CoreS3 手册线索。沿用上文产品提交，先生成两个独立的私有目录。确认清单和排除原因后再导入。准备脚本和测试只访问本地仓库及指定服务，不下载文档中的外部 PDF。

```sh
uv run python -m ops.expand_manual_references MANUAL_SINGLE DOCS
uv run python -m ops.expand_shared_manuals MANUAL_SHARED DOCS
uv run python -m benchmarks.check_manual_refs MANUAL_SINGLE/plan.json MANUAL_SHARED/plan.json \
  --docs DOCS --loopback
uv run kb import MANUAL_SINGLE/plan.json
uv run kb import MANUAL_SHARED/plan.json
uv run kb verify
uv run python -m benchmarks.check_manual_refs MANUAL_SINGLE/plan.json MANUAL_SHARED/plan.json \
  --docs DOCS --live
```

新增 21 条单产品和 14 条多产品线索。共 46 份手册，覆盖 68 个产品的 83 组来源。读者需要 `datasheets` 的文件权限，及 `products-docs` 的检索和正文权限。检查项包括文档版本、产品与部件、来源行、HTTP 和 MCP 一致性，以及每份未归档手册都不能下载。若后续按授权补齐 PDF，先更新对应的验收清单。

## 登记结构设计、扩展模板和封装

沿用产品页快照。下列命令中的 `HARDWARE` 指本地 `M5_Hardware` 仓库，需要提交 `1f54026e3fa736d183f0f625e8ee3f4015b672d3` 中实际使用的文件。`SAMPLES/CoreS3.stl` 与基础清单使用同一原件。已导入基础清单的根许可证后，按下面的顺序生成并检查清单。输出目录需要是新目录，位置在代码仓库之外。

```sh
uv run python -m ops.pin_core_structure CORE_MODEL DOCS SAMPLES/CoreS3.stl
uv run python -m ops.prepare_structures STRUCTURES DOCS HARDWARE
uv run python -m ops.prepare_footprints FOOTPRINTS DOCS HARDWARE
uv run python -m benchmarks.check_structures STRUCTURES/plan.json CORE_MODEL/plan.json \
  --docs DOCS --hardware HARDWARE
uv run kb import CORE_MODEL/plan.json
uv run kb import STRUCTURES/plan.json
uv run kb import FOOTPRINTS/plan.json
uv run kb verify
```

- 新库的基础清单已包含 CoreS3 产品页第 307 行及许可，`CORE_MODEL` 重放应为零变更。只有缺少这两项的旧试点会产生新修订，原始 STL 摘要保持不变。另 91 个 STL 各有独立的 SKU、产品页与行号。不要在统计交付数时重复计算 CoreS3。
- `FOOTPRINTS` 先导入 KiCad 目录的上游许可和单独生成的署名，再导入 K128 扩展模块模板与 S012 SMD 封装。模板沿用仓库根许可。对其他硬件版本、封装形式或外部依赖不明确的文件保留排除结果。
- 领取原件需 `design-sources` 的 `files.read`，许可与署名单独要求 `licenses` 的 `files.read`。检查产品页出处还需 `products-docs` 的正文和检索权限。部署端与受控验收端可以分开，以下命令在备有源仓库、清单和只读客户端的验收端运行。

```sh
uv run python -m benchmarks.check_structures STRUCTURES/plan.json CORE_MODEL/plan.json \
  --docs DOCS --hardware HARDWARE --live
uv run python -m benchmarks.check_footprints --live --client .venv/bin/kb
```

按[网页复验](../tests/web/README.md)逐件检查模型预览。按[全量下载对照](../benchmarks/README.md#原件逐件核对与恢复对照)核对全部八批当前记录。每个身份的请求配额是共享的。逐批执行大型检查，遇到 HTTP 429 先等配额恢复，保留失败记录后重新执行。

## 隔离固件样本

`uv run python -m ops.prepare_firmware FW ARCHIVE` 校验 CoreS3 Arduino 显示例程的 Git LFS 指针、原始字节、构建清单、构建说明及许可文件。只读取本机已准备好的受控归档。用独立的 `KB_HOME`、`licenses` 和 `firmware` 集合运行 `kb import FW/plan.json`，以仅能读取这两个集合的临时身份复验 `check_originals.py` 两种协议。未确认整包分发范围前不要向普通读者开放。该文件只适用于固定构建的显示例程，不能标成出厂或 UIFlow2 镜像。

## 运营统计与测试剔除

集成验收优先使用隔离副本。必须经过线上入口的验收应记录对应的审计编号，在服务端配置好目标 `KB_HOME` 后，从当前版本源码目录运行以下命令。编号为示例，先根据验收记录逐一核实，禁止按共享身份整批剔除。

```bash
python -m ops.review_usage 123 124
python -m ops.review_usage 123 124 --apply
python -m ops.review_usage 123 124 --restore --apply
```

第一条只预览计数变化。第二条提交排除，第三条撤回这两个编号的排除。命令只接受试点边界之后的资料操作，重复执行不会重复扣减，一批内存在不合格记录时整批拒绝。该工具仅更新清单中的运营筛选配置，审计表不变。客户端无法用请求头跳过统计。

统计记录与请求审计一同进入清单或待合并队列。3.10 可读旧队列。降级到旧版前先停止接收请求，用当前版排空待合并审计并核对队列为空，再切回旧运行环境。备份恢复沿用当前授权清单中的审计、统计与排除规则。

## 回放历史与性能

```sh
uv run python -m benchmarks.check_history DOCS
uv run python -m benchmarks.check_updates OUT/plan.json MORE/plan.json API_DOCS/plan.json \
  --seconds 60 --qps 50 --updates-per-second 7
uv run python -m benchmarks.check_idle
uv run python -m benchmarks.service_load --seconds 1800 --qps 50 --concurrency 8 --warmup 5 \
  > results.json 2> intervals.jsonl
```

前两项使用临时库，分别测试 Git 版本切换和私有进度写入期间的并发查询。后两项访问 `BASE_URL`，默认使用独立且限时的试验身份，结束后撤销并核验身份失效。`service_load` 也可加 `--lan-readonly` 复验获准网络上的 HTTPS 免登录访问，先核实已公开的资料范围与测试相符。默认 `auto` 在个别问题上可能使用模型。单测本地吞吐时加 `--retrieval local` 并检查 `local_verified`。同时检查预热和正式测量的 `retrieval` 路由汇总，模型参与次数包括缓存命中。服务可临时设置 `KB_SERVER_TIMING=1`，在已认证的成功响应中分别报告应用与审计用时。结果文件应放在仓库外。

复现[完整试点](PILOT.md)的并发写入检查，先按[八批清单](../benchmarks/README.md#原件逐件核对与恢复对照)设置变量，使用已带 CoreS3 来源的新版基础清单。以下命令在本机临时库中重建目录。核对 `registered=949`、`progress_revisions=420`、`writer_readbacks=420`、`denied_unrelated=403` 以及各组错误数。此处的写入速率是设定值。

```sh
uv run python -m benchmarks.check_updates \
  "$OUT/plan.json" "$MORE/plan.json" "$API_DOCS/plan.json" "$DRAWINGS/plan.json" \
  "$MANUAL_SINGLE/plan.json" "$MANUAL_SHARED/plan.json" \
  "$STRUCTURES/plan.json" "$FOOTPRINTS/plan.json" \
  --seconds 60 --qps 50 --updates-per-second 7
```

`check_idle` 运行 72 对身份读取请求，每对间隔接近 HTTPX 默认的 5 秒连接闲置上限。客户端可以复用或重连，传输异常计为失败。服务端允许每条连接空闲 15 秒，避免与客户端同时关闭。

负载发生器按固定时刻派发请求，排队计入端到端耗时。未发出、超时、降级和选错文件都计失败，另报 `fast` 分组 p99。压测不传原件。逐件下载的首块延迟、总耗时和字节校验由 `check_originals.py` 独立记录。

## 更换解析器与切换索引

### 从 v1 升级到 v2

v1 的 `local-3` 索引缺少新版标题与引用信息。`kb migrate` 处理清单结构，`kb build-index` 和 `kb switch-index` 负责生成与切换 `local-6` 索引。只执行迁移、重启解析进程或在管理页重试当前修订，均不能完成历史索引升级。

1. 在单独的 v2 源码目录准备新环境，保留原代码、环境、单元及配置。下面沿用[默认布局](#全新部署)，要求当前服务的实际 `KB_HOME` 与示例相同。先核对路径、已有清单、剩余磁盘空间和旧版本的校验结果。每一步都应检查退出状态，失败时停止后续操作。

```sh
umask 077
base="$HOME/.local/share/m5kb"
export KB_HOME="$base/state"
test -f "$KB_HOME/manifest.sqlite"
old_code="$(cd "$base/current" && pwd -P)"
old_env="$(cd "$base/env" && pwd -P)"
new_code="$(pwd -P)"
runtime="$base/venvs/$(git rev-parse --short=12 HEAD)"
UV_PROJECT_ENVIRONMENT="$runtime" uv sync --frozen --no-dev
new="$runtime/bin/kb"
run="$(mktemp -d "$base/upgrade.XXXXXXXX")"
(cd "$old_code" && "$old_env/bin/python" -m kb.cli verify)
(cd "$old_code" && "$old_env/bin/python" -m kb.cli backup "$run/snapshot")
```

2. 独立保管备份回执里的 `manifest_sha256`，将其读入 `MANIFEST_SHA256`。按[备份步骤](#清单和原件)另存已有模型计量、向量及运行配置。以下构建可在旧服务在线时进行。候选、回退和快照目录须为未使用的新路径。

```sh
"$new" verify-backup "$run/snapshot" --manifest-sha256 "$MANIFEST_SHA256"
"$new" build-index "$run/candidate"
```

构建核验所有未撤回且已就绪的当前和历史修订原件，最多四遍追赶变更。待解析和失败任务保留原状态。核对回执的 `parser` 为 `local-6` 和 `indexed_revisions` 数量。若原始资料或来源快照已变化，更新备份。封存后的就绪集合变化会使切换失败，使用新目录重新构建。

3. 暂停导入、上传和其他写入者，停止已安装的标题进程、API 与解析进程。确认无残留任务后执行切换。v1 没有标题进程时只停后两项。

```sh
# 已安装标题进程的部署先执行 systemctl --user stop m5kb-titles.service
systemctl --user stop m5kb.service m5kb-worker.service
"$new" migrate
"$new" switch-index "$run/candidate" --save-current "$run/previous"
"$new" verify
```

切换检查输入指纹、索引覆盖、完整性、行号、页边界和解析版本。候选与回退目录含可读正文，按原件权限保存。清单与派生索引分别提交。两次提交之间若中断，保持停服，保留已生成的回退目录，重新执行 `"$new" switch-index "$run/candidate"` 后再校验。

4. 验证通过后，将 `current` 与 `env` 同步指向 `$new_code` 和 `$runtime`。下例只适用于 GNU/Linux 且两个入口均为原有符号链接的布局。若原入口是实际目录，先保留原目录并调整单元路径，不覆盖旧版本。部署有定制单元时，在重新加载前合入现场参数。

```sh
test -L "$base/current" && test -L "$base/env" &&
  ln -sfnT "$new_code" "$base/current" &&
  ln -sfnT "$runtime" "$base/env" &&
  install -m 600 ops/m5kb*.service "$HOME/.config/systemd/user/"
```

确认两个链接和单元参数后再启动。

```sh
systemctl --user daemon-reload
systemctl --user enable --now m5kb-worker.service m5kb.service
```

按[服务验收](#服务验收)检查授权、当前和历史引用、下载完整性，确认解析版本为 `local-6`。按需启用标题进程，最后恢复写入。导入与后台脚本也要切换到对应版本。

### 回退到原解析器

若仅模型服务异常，可先停用外部调用，继续使用本地索引。确需回退时，再次暂停所有写入与服务，禁用新增的标题进程。核对 `$run/previous/index.json` 的 `parser` 与旧版实际解析器相符。有就绪修订的 v1 库应为 `local-3`。以下示例仍由 **v2 CLI** 执行索引切换，再由旧版校验。

```sh
old_parser="$("$runtime/bin/python" -c 'import json,sys; print(json.load(sys.stdin)["parser"])' < "$run/previous/index.json")"
"$new" switch-index "$run/previous" --for-parser "$old_parser"
(cd "$old_code" && "$old_env/bin/python" -m kb.cli verify)
```

验证后将 `current` 与 `env` 指回 `$old_code` 和 `$old_env`，还原旧单元与对应配置，重新加载后只启动旧版需要的服务。复验授权、撤回、引用和原件。若就绪集合已变化，必须在最新清单与原件基础上用目标版本重建并验收，禁止强行复制旧索引或用旧清单覆盖新授权。

## 原件缺失或损坏

下载或巡检发现原件异常时，服务将所有引用同一摘要的修订标记为不可用。管理状态的 `incidents` 按对象计数。用本机运维命令取得待修清单，从受控上游或已验证备份中取回原始字节。

```sh
uv run kb verify
uv run kb incidents
uv run kb repair "$SHA256" "$SOURCE_FILE"
uv run kb verify
```

首次校验遇到异常会返回非零状态。修复命令只接受待修清单中的摘要。字节数、SHA-256 和落盘校验都通过后，原有修订重新可取，已撤回的文档保持下架。当前修订的失败或待处理解析任务重新排队。换版必须通过正常发布流程。可用 `uv run pytest -q tests/test_repair.py` 复测同长度损坏、历史修订、撤回和命令行修复。

## 备份、恢复与撤回

### 可选的复核决定绑定

使用 `KB_PDF_REVIEW_FILE` 或 `KB_GUIDE_REVIEW_FILE` 的库，可由掌握本机清单的运维人员显式绑定决定。未绑定的库维持原行为。绑定后，漏配、增减复核类型或决定不符会阻止 API 启动、标题上传和正式恢复。读取已关闭备份的 `kb verify-backup` 无需这两份配置。

如果启动时清单暂不可读，`/healthz` 和其他请求均返回 503。清单恢复可读后，在派发任何请求前会再校验审核绑定和内网授权。校验失败时继续拒绝服务。清单可读但决定不匹配时，API 会在开放端口前报错。

先确认部署的 API 和标题进程单元均加载 `config/review.env`，替换单元后运行 `systemctl --user daemon-reload`。将审核变量集中写入该文件，每行一个 `变量名=绝对路径`，仅限服务用户读取。不要在其他环境文件中重复配置。运维终端也须导出相同值，包括执行 `kb titles --status` 时。

1. 停止所有服务和写入者，确认 `KB_HOME` 及正在使用的程序版本。将复核文件及旧版本另行受控保存。将运维终端和服务单元中的变量指向同一批已审核的私有文件，使用绝对路径。
2. 运行 `kb review-policy`，核对 `bound`、`loaded` 和外部留存的 `head`。首次绑定时 `head` 应为 `unbound`。各类摘要根据解析后按键排序的紧凑 JSON 计算，移动文件或调整空格不改变摘要。`candidate` 为空时，先补齐决定。
3. 逐项复核变化后，将该次预览输出的 `head` 和 `candidate` 分别填入下列变量。进程不会热加载决定。

```sh
kb review-policy --expect "$REVIEW_HEAD" --apply "$REVIEW_CANDIDATE"
kb review-policy
```

确认 `loaded` 等于 `bound`，独立保存新的 `head`，重新备份并重启所有进程。验收受限原件、正文和公开资料。需要纠错时，停服并换回经确认的文件，用当前 `head` 重新预览、确认。允许明确切回曾用过的决定，已绑定的类型必须保留。旧版程序可能忽略绑定，切回程序时也须保留这项检查。

恢复时使用最新授权清单及与其一致的复核文件。旧快照只能沿用最新授权中的绑定，分叉或过期的授权会被拒绝。若快照和授权同时回退，单靠二者无法发现，请在恢复前后分别以 `kb review-policy` 核对独立保管的最新 `head`。没有最新授权或复核材料时继续停服。

### 清单和原件

以下示例沿用默认布局。先确认 `KB_HOME` 指向实际生产清单、`kb` 指向与现有索引匹配的版本。备份完成后，将回执中的 `manifest_sha256` 与备份目录分开保管，并将副本转存至独立的受控存储。

普通 `kb backup` 和 `kb restore` 都要求目标目录尚不存在。目标及各级父目录均不得是符号链接，路径中不得含 `..` 路径段。目标已占用（包括悬空链接）时报 `Choose an unused destination`，父目录含符号链接或路径含 `..` 时报 `Choose a destination without symbolic links`。这些冲突的内部状态码为 409，命令行打印错误并以退出码 2 结束。

```sh
umask 077
base="$HOME/.local/share/m5kb"
export KB_HOME="$base/state"
kb="$base/env/bin/kb"
run="$(mktemp -d "$base/backup.XXXXXXXX")"
"$kb" verify
"$kb" backup "$run/snapshot"
```

`kb backup` 在线复制 SQLite 清单，从副本中清除浏览器会话（恢复后须重新登录），逐件检查并复制仍留存的原件，包括历史修订。备份包括 `snapshot.sqlite`、`backup.json` 和原件，含授权摘要、来源策略与审计。未关闭的原件故障或标记为 `unavailable` 的修订会阻止创建、校验和恢复相应备份。先按[修复步骤](#原件缺失或损坏)处理故障。已有健康备份仍可用于修复当前库的原件丢失。

从 v3.9.2 起，普通全量备份和恢复按摘要前两位分目录复制，最多并行处理 8 个目录。系统允许打开的文件较少时会降低并行度。每份原件在复制前后都核对长度和 SHA-256。目标文件设为只读并逐件同步到磁盘，同一目录的文件全部通过后再同步目录。恢复过程中，程序在未发布的临时目录内按每批最多 64 条修订重建索引。复制或提交失败时，先等待工作线程退出，再清理临时副本。目标目录仅在全部检查通过后出现。恢复期间请勿手工移动暂存文件或将服务指向临时目录。

**请求审计的延迟。** 从 v3.3.1 起，HTTP 请求审计遇到清单写锁时可先写入 `KB_HOME/pending-audit.sqlite`。API 进程每半秒尝试合并，每批 256 条，重启后会续传。管理员看到的编号是入表顺序，回溯请求请看时间戳。若出现 `Cannot merge pending request audit`，检查存储空间、文件权限和 SQLite 完整性。若写入返回 `503 write_outcome_unknown`，先核对修订、任务或[授权操作状态](AGENT-SETUP.md#常见问题)，勿盲目重试。

从 v3.4.1 起，等待队列写锁时也会重新检查清单库。v3.4.1 的重试预算为 2 秒。v3.5 将请求获取写锁的预算改为 5 秒，后台合并沿用 2 秒的队列等待时间。磁盘操作本身可能更长。已开始插入或提交的事件不自动重试。错误日志中的 `stage` 标出失败的环节，如启用队列 WAL、获取写锁、插入或提交。`code` 和 `name` 是 SQLite 错误标识。出现 `SQLITE_BUSY` 时，请结合当时的导入、备份和磁盘延迟排查。若出现 I/O 或权限错误，应先修复存储。

请求审计耗时超过 1 秒时，日志记录写入位置 `target`、取锁时间 `acquire_ms` 与写入、提交和关闭连接的总耗时 `write_ms`。失败时记录 `elapsed_ms`。请同时检查存储设备的等待和队列，单次写锁超时无法证明是哪一个程序造成了阻塞。

v3.5 在尚未发布的空目标库上使用回滚日志，避免整份清单先写入 WAL 再写回主文件。复制完毕后启用 WAL，检查写回结果。在线库保留原有日志模式。

`kb backup` 在副本中补入未合并记录，恢复时以最新授权库及其待合并审计为准。直接迁移运行目录须先停服，完整保留该文件与同名的 WAL 等伴随文件，权限仅限服务用户。回退到早期版本前暂停流量，保留新版本 API，确认队列文件不存在或 `SELECT count(*) FROM pending` 已归零，再停服切换。不要手工清空队列。

**需另行保存**版本化代码、依赖锁、服务单元、环境配置、证书、私钥和模型凭据。密钥使用独立的机密存储。派生的 `index.sqlite` 在恢复时重建。模型数据库也不在 `kb backup` 中。

若启用了 [PDF 审核](PRODUCT-MEDIA.md#按摘要决定-pdf-原件与正文能否提供) 或 [教程复核](CENTER-SYNC.md)，同时保留 `KB_PDF_REVIEW_FILE` 和 `KB_GUIDE_REVIEW_FILE` 实际指向的文件及各自摘要，另存最新撤回和审核变更。单独保留环境变量名无法恢复审核决定。重新开放服务前按当前决定核对以下行为。

1. 用隔离副本和相同授权检查已获准的 PDF，按 SHA-256 复验原件，回读一个指定物理页。
2. 在目录中找到一份仅显示出处的 PDF。按原件标识请求下载和页内回读，确认两者均被拒绝。对旧修订重复这一步。
3. 查看教程目录的 `held_for_review` 和 `with_notices`。核对受限路径不能回读正文、允许路径仍可读取，带提示的条目保留复核原因。
4. 用一条已撤回的资料和一把已撤销的读者密钥复核拒绝行为。测试不得把密钥、私有路径或业务原文写入公开日志。

文档频繁更新时，可以用[复用已校验的备份原件](BACKUP-REUSE.md)减少磁盘占用。默认仍为独立全量备份。复用模式需要先前已关闭的快照与另存的摘要。共享同一原件的多个快照会同时受损，务必保留独立介质上的全备。

### 模型计量和向量

`model_usage.sqlite` 保存共享的请求计量和 UTC 日额度记录。`title_vectors.sqlite` 是按标题摘要和嵌入配置区分的派生缓存，缺失时可由标题进程重建，会再次消耗额度。不要复制正在使用的 SQLite 主文件或手动清理 WAL。正式切换前先停止 API、标题进程及所有模型调用者，再取最后一份模型库副本。

从上节的同一终端执行以下命令，为每个存在的库创建独立快照，记录 SHA-256。确认缺失项符合预期，出现异常时弃用本轮未完成的模型副本，换新目录重做。

```sh
"$base/env/bin/python" - "$KB_HOME" "$run/model-db" <<'PY'
from contextlib import closing
from pathlib import Path
import hashlib, sqlite3, sys

root, out = map(Path, sys.argv[1:])
out.mkdir(mode=0o700)
for name in ("model_usage.sqlite", "title_vectors.sqlite"):
    src, dst = root / name, out / name
    if src.is_symlink():
        raise SystemExit("unexpected link: " + name)
    if not src.exists():
        print("absent", name)
        continue
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(dst)) as copy:
            original.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SystemExit("integrity check failed: " + name)
    with dst.open("rb") as data:
        print(hashlib.file_digest(data, "sha256").hexdigest(), name)
PY
```

### 校验和恢复

从独立回执读取 `MANIFEST_SHA256`。`verify-backup` 可在第二台机器或只读介质上离线执行，核对清单、修订指针、数量、原件长度与摘要。省略摘要参数仅验证目录内部一致性，返回 `pinned: false`。备份目录须完整、关闭且保持只读，禁止在其中初始化、迁移或创建恢复库。

```sh
"$kb" verify-backup "$run/snapshot" --manifest-sha256 "$MANIFEST_SHA256"
```

恢复演练使用隔离环境，正式恢复前暂停全部服务和写入者。执行 `restore` 时让 `KB_HOME` 继续指向**最新授权清单**。在备份目录外选择尚未使用的目标路径，按[备份目标要求](#清单和原件)确认目标及各级父目录均无符号链接，路径中也没有 `..` 路径段。

```sh
recovered="$base/state-recovered-$(date -u +%Y%m%dT%H%M%SZ)"
"$kb" restore "$run/snapshot" "$recovered" --manifest-sha256 "$MANIFEST_SHA256"
KB_HOME="$recovered" "$kb" verify
```

- 将 `restore` 的 `revisions`、`unique_blobs`、`bytes` 与已验证备份逐项对照。恢复会更新目录代次，使旧游标失效。新的 `catalog_generation` 等于备份和当前授权库两者中较大的代次加一。在恢复目录运行 `verify`，其代次应与 `restore` 回执一致。
- 核对 `pinned: true`、`ready`、`history` 与 `failed`，复查当前和历史引用。不同库、文档或修订有分歧、当前源码提交不同、来源快照已变化时均拒绝恢复。即使正文不变，来源推进到新提交后也应重新备份。
- 恢复以当前授权库的初始化状态、授权、撤销记录及创建和轮换授权的幂等回执为准，合并删除状态、集合策略和审计。旧游标和浏览器会话失效，个人用户须重新登录。拿不到最新授权与撤回记录时，禁止直接用历史备份开放服务。
- 恢复模型调用前，复核独立记录的摘要和数据库完整性。仅将停服时的最新计量副本以 0600 放到新状态目录的 `model_usage.sqlite`，可同时放回匹配的 `title_vectors.sqlite`。禁止覆盖运行库或用旧计量回退额度。计量无法确认时先保持模型关闭。
- 复查授权和撤回状态，将所有已安装单元与运维终端的 `KB_HOME` 一起切到验收通过的新目录，重新加载单元，再启动 API、解析及所需的标题进程。保留旧目录，按[服务验收](#服务验收)复验后恢复写入。若需切回，重新核对期间的授权、修订和用量变化。
- 单篇更正优先用带预期修订的回滚。删除时使用管理接口下架，保留历史引用的审计。

## PDF 结构索引

服务在已授权的物理页上定位段落、表格、图注与代码。离线构建可叠加 PDF 书签和经过同页文字核验的 MinerU 标题。原件、提取文件与单页正文均按 SHA-256 绑定。没有匹配的结构库时，普通大小的页使用本地分段。超过 128 Ki 个字符的单页跳过在线标注。正文检索和页码回读继续使用原索引，无需重建向量。

在已安装锁定开发依赖的维护环境中，沿用服务的 `KB_HOME`、PDF 及指南审核配置。先设置仅服务账号可读的输出目录。只做本地构建时，使用下面最后一条命令并去掉 `--hints`。

```sh
umask 077
mkdir -p "$base/pdf-layout"
cache="$base/pdf-layout/mineru"
python -m ops.pdf_mineru_daily "$cache" --pages 2000
# 仅在已确认外发范围和账户可用额度后运行
python -m ops.pdf_mineru_daily "$cache" --pages 2000 --scope "$base/pdf-layout/scope.json" --token-file "$base/config/mineru.token" --apply
python -m ops.pdf_layout_refresh "$cache" "$base/pdf-layout/active.sqlite"
# 如只需构建独立文件
python -m ops.pdf_layout "$base/pdf-layout/new.sqlite" --hints "$cache"
```

- 不带 `--apply` 只做本地盘点。固定清单 `scope.json` 是 `ops.pdf_mineru.inventory` 返回的原件摘要到物理页数的 JSON 对象。省略 `--scope` 时会扫描所有当前合格文件。每次均重新核对在用引用、审核决定、产品页固定版本及行号、附件链接摘要与原件摘要。共享资料可由任一有效公开产品页证明，协议页还要核对嵌入来源。仅接纳公开产品 PDF、规格书、原理图及已核实的语言附件。仅限内网、原件限制复制、内部手册、仅展示出处与没有可靠公开来源的资料不发送。
- `approved` 表示服务内按权限读取，单凭此标记无法判断能否外发。保密、受众、分发与复制提示供审核时核对，按文件摘要记录结论。不得将这些信号直接解释为企业密级。
- 按上海自然日计算预算。每次先预扣整份物理页数，超时和失败当天不返还。当天其他调用用 `--used-today` 一次性预占，重复传入取最大值。其他客户端的实时消耗不可见。配置的页数上限根据实际账户调整。密钥文件仅服务账号可读。切勿与旧版单次命令混用，旧命令不查每日账本。
- `daily-ledger.json` 记录当天预扣，`daily-status.json` 显示待处理页数、超限数、失败数和授权变化。定时器可重复执行，重入时持有独占锁，已成功的文件按摘要和页数校验后跳过。更换审核文件或原件后失去授权的清单项标记为 `withheld`。预算小于单份页数的项目会单独列为 `oversize`。
- 每轮解析后执行 `ops.pdf_layout_refresh`。缓存和清单没有变化时跳过重建，变化时在同一文件系统校验整库页数、页范围、输入摘要和完整性，再整体替换 `active.sqlite`。上次版本保留为 `.previous`。首次把 `KB_PDF_LAYOUT` 指向该固定路径后重启服务，后续更新无需重启。只在队列报告 `complete` 且刷新通过后停用本轮定时器。
- `ops/m5kb-pdf-daily.service` 和同名 `.timer` 是独立的用户单元。启动前核对挂载点、固定清单、私有密钥位置、审核环境文件与解释器路径，解析进程需要锁定版本的 pypdfium2。按上海时间每日 09:10 启动，关机错过时补跑。单元失败后间隔 30 分钟重试，8 小时内最多启动 4 次。完成后自动停用本轮定时器。
- 标准 V4 接口使用 VLM，长文件每 200 页分册，按原页偏移合并。上传和下载地址只接受指定 HTTPS 存储域名。缓存只保存标题建议。遇到中断先确认原审核配置仍有效，再使用同一缓存目录恢复已提交批次。每日任务会继续处理剩余额度。失败或分册不齐的原件保留本地解析，可重新计划。不要在同一缓存目录并发运行。
- 独立构建命令只创建新文件。检查输出的页数、标题、表头、提示拒绝数和完整性后，设 `KB_PDF_LAYOUT` 为对应版本的绝对路径并重启服务。运行中不要原地改写。新修订会先按本地原文分段，后续可重建。恢复时可沿用已核验的匹配版本，或清除该设置。
- 可选的 `KB_PDF_VISUAL_FILE` 是人工逐页核对的 UTF-8 JSON 数组，另设 `KB_PDF_VISUAL_SHA256` 固定文件摘要。每项含原件 `sha256`、从 1 开始的 `page`、原页预览 `image_sha256` 和经核对的 `lines` 字符串数组。仅对已批准、能核验原页图的 OCR 页生效。不要自动采纳模型输出。审核文件和缓存均须私有保存，不能随应用包分发。

## 资料来源与更正

技术资料以可定位的上游文档、源码和附件为依据。发现错误时，先在对应仓库修订并评审，或登记尚待确认的问题。上游合并后，从新版本生成清单，预览差异，核验来源和引用，再分批发布。不要在检索项目中另写或维护答案副本。格式转换、译文摘录和示例脱敏应当保留原始路径与版本，以便复核。

如曾试用单独的支持说明集合，升级前请从局域网发布清单移除 `support-guides`。该名称已停用，恢复旧备份也不授予读取权限。旧资料按来源撤回并保留审计。已有引用应改指对应的上游修订。
