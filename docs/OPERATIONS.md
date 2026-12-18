# 运行中央文件库

在 Python 3.12、启用 FTS5 与 JSON 的 SQLite 上开发。使用 `uv sync --frozen`，维护服务时可用 `uv export --frozen --no-dev --no-emit-project` 导出带哈希的运行依赖。所有命令读取同一 `KB_HOME`，默认值为当前目录的 `.kb/`。把状态、凭据、导入清单与备份放在源码树之外，仅服务账号可读。

## 初始化和授权

```sh
umask 077
export KB_HOME="$HOME/.local/share/m5kb/state"
uv run kb init --output "$HOME/.m5kb-admin"
uv run kb serve
```

首次初始化建立清单和管理身份。升级时先备份，再用 `kb migrate`，重复初始化会被拒绝。默认只监听本机。部署示例见 [用户级 systemd 单元](../ops/m5kb.service)。单元基目录为用户数据目录下的 `m5kb`，`current` 指向对应版本，`env` 为隔离环境，`state` 保存服务数据。在 `config/service.env` 指定 `KB_HOST` 和 `KB_PORT`。非回环地址必须提供匹配的 TLS 证书和私钥，示例单元使用 `config/tls.crt` 与 `config/tls.key`。仅在已授权网络开放监听。使用私有证书时先从可信通道取得并核对证书，客户端显式指定信任文件。

向 `POST /api/v1/admin/keys` 提交[授权策略](ACCESS-AND-FILES.md)。HTTP 请求通过 Authorization 的 Bearer 方案认证，密钥创建时只展示一次。无隐式全库授权。Web 用 `POST /api/v1/session` 换取 8 小时 HttpOnly 会话，同源写请求要带 `X-KB-Request: web`。`GET /api/v1/me` 返回当前权限。撤销或轮换立即使旧会话失效。按身份每分钟默认 6000 次，可调 `KB_REQUESTS_PER_MINUTE`。

## 安装只读客户端

用 `uv build --wheel` 打包当前版本，发布者核对 wheel 的 SHA-256 后，在独立环境安装受信任的文件。若需要可复现安装，先使用上文导出的带哈希依赖执行 `uv pip install --require-hashes -r requirements.txt`，再用 `uv pip install --no-deps` 安装指定 wheel。命令行入口 `kb query`、`kb read`、`kb find`、`kb get` 读取 `BASE_URL`、`KB_TOKEN_FILE` 和可选的 `KB_CA_FILE`，无需本地清单或服务管理权限。参见[查证据](QUERY.md)和[领原件](FETCH.md)。不要在用户终端分发引导密钥。

## 受控来源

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

运行 `uv run kb worker`，与 API 共用同一个状态目录。也可以用 `uv run kb worker --once` 处理完队列后退出。部署使用[独立进程](../ops/m5kb-worker.service)。本地解析器读取 UTF-8 文本和有文字层的 PDF，保留原文行号、表格列与 PDF 页码。无文字层的扫描件需要另行处理。解析失败保留原件。修复来源或解析配置后，管理员可提交 `POST /api/v1/admin/reindex`，请求体为 `{"doc_id":"…"}`、`{"collection":"products-docs"}` 或 `{}`。处理期间受影响内容标记待解析。

网页入口为服务根路径。文件、内容、规格、协作和管理按登录者的权限显示。历史文本使用 `GET /api/v1/docs/{doc_id}/revisions/{revision}/text`，字符偏移从 0 开始，行号与页码从 1 开始。用 `line` 和可选的 `before` 可直接定位行号。带上引用里的 `asset_id` 可锁定资产。资产不符返回 409，行号不存在返回 400。下一页使用 `offset`，不再传行号和前文行数。原件与派生正文分别检查权限。问答返回证据和结构化判定，不自动编写推测性的答案。

### 批量领取文件

在文件库同一个目录或同一次已明确的查询中勾选原件。加载更多时保留勾选，切换目录和查询时清空。仅在有原件权限、状态为可取、大小和摘要齐全且浏览器支持校验时显示批量选择。需要澄清时先核对对象和版次。仅有线索的资料不能加入清单。

点击“批量取件”，核对文件名、路径、版本、数量和总大小，再点“确认取件”。网页每批最多选择 20 份、合计 64 MiB，逐件重新鉴权，校验长度和 SHA-256 后发起下载。可在途中停止，已开始的下载仍需在浏览器管理。身份或权限失效会停止余项。浏览器可能限制连续下载，请核对保存结果。若需重试，点对应行的“单独下载”，服务将重新检查权限和字节。

### Agent 接入

Agent 使用服务根路径下的 `/mcp`，选择 Streamable HTTP，绑定本人的 Bearer 身份。按授权公开 `find_files`、`list_files`、`get_original_file`、`search`、`facts`、`read`、`applicable_rules`。对至少有一处有效上传授权的写入者，另提供 `write_document` 与 `get_write_job`。工具返回的原件地址是站内相对地址，仍须用同一身份下载并比对 SHA-256。服务采用无状态 JSON 响应，不开管理工具。每个客户端独立保管身份文件，避免把密钥写入参数或项目配置。

例如，在已授权的进度集合调用 `write_document`，提交的是整篇 Markdown。首次创建明确传入整数 0。修改时填入读到的当前修订号，元数据可只传要修改的字段。

```json
{"collection":"progress","doc_key":"sample","markdown":"样机已送测","expected_revision":0}
```

- 回执含 `doc_id`、`asset_id` 和 `revision`，有新任务时用 `get_write_job` 传入 `{"job_id":"…"}` 查看本人任务。未变更时返回 `unchanged`，不产生新修订。
- 工具失败检查 `isError` 和 `structuredContent.status`。409 表示冲突。重新获取当前修订，读回并合并后再提交。只写身份应停止并交给有权读取的协作者处理。不得直接递增修订号重试。
- 写入授权可限单篇或路径前缀。移动文档要求同时有权写入新旧路径。日报使用 `report:作者标识:YYYY-MM-DD`，`metadata.author_id` 和 `metadata.report_date` 必须与业务键一致。同步集合与规则发布不经过此工具。
- `uv run python -m benchmarks.check_handoff` 用两个独立身份和本机临时库回放同时更新、冲突、合并、旧版回读和原件校验，不改变试点资料。

设置上一节的环境变量后，可分开复验以下路径。

```sh
uv run python -m benchmarks.replay_files --live
uv run python benchmarks/check_originals.py OUT/plan.json --mcp
uv run python benchmarks/check_facts.py
uv run python benchmarks/check_questions.py
uv run python benchmarks/check_mcp.py
uv run --no-sync --with playwright==1.64.1 python -m tests.web.pilot --preview --plan OUT/plan.json
```

浏览器测试依赖对应 Playwright 浏览器。独立的合成界面测试入口为 `python -m tests.web.browser --browser chromium`，也可指定 firefox 或 webkit。试点基准的 20 项统计包括资料冲突、证据不足和文档定位，不能用它代表 20 道题都有确定的事实答案。模型、外部 OCR 和向量服务默认无调用。

导入下一节的全部扩展产品后，可给 `tests.web.pilot` 追加 `--expanded`，以只读身份实际核对主机原理图和结构件两件下载，复验按供电工况确认电流、超出量程时缺证，以及按候选型号重查。若已同时导入扩展模板和封装，再加 `--templates`。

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

基础清单含 IMU。先建好 `licenses` 同步集合，指定本机的产品文档和 UIFlow MicroPython 检出目录。导入后等待 worker 处理完，授予相应的 `search` 与 `files.read` 权限，再分协议验证。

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

## 回放历史与性能

```sh
uv run python -m benchmarks.check_history DOCS
uv run python -m benchmarks.check_updates OUT/plan.json MORE/plan.json API_DOCS/plan.json \
  --seconds 60 --qps 50 --updates-per-second 7
uv run python -m benchmarks.check_idle
uv run python -m benchmarks.service_load --seconds 1800 --qps 50 --concurrency 8 --warmup 5 \
  > results.json 2> intervals.jsonl
```

前两项使用临时库，分别测试 Git 版本切换和私有进度写入期间的并发查询。后两项访问 `BASE_URL`，需有独立且限时的试验身份，结束后撤销并核验身份失效。服务可临时设置 `KB_SERVER_TIMING=1`，在已认证的成功响应中分别报告应用与审计用时。结果文件应放在仓库外。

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

解析器从 `local-2` 升级至 `local-3` 后，旧索引不能提供新版引用。新版识别规格参数下的“参数 / 说明”双列表和单品重量、尺寸。请从新版本的代码目录运行下列命令，保持同一个 `KB_HOME`。先备份，再在新的受控目录构建候选。原服务在构建期间仍可使用。切换前暂停两项服务和其他写入者，切换后用匹配的版本启动 API 和 worker。

```sh
uv run kb backup BEFORE
uv run kb build-index CANDIDATE
# 暂停读写服务与 worker 后执行
uv run kb switch-index CANDIDATE --save-current PREVIOUS
uv run kb verify
```

- 逐件核对当前及历史可读修订的原始字节。构建中新增或撤回的就绪修订会在下一遍处理，最多执行四遍。封存后就绪集合发生变化时拒绝切换，应改用新目录重建。待解析和未能解析的修订保留其任务状态。
- 切换核对来源指纹、完整性、行号、页边界、索引覆盖和解析器版本。候选与回退目录只保存派生数据及其校验信息，含可读正文，按原件权限保管。只使用服务自身在受控目录生成的索引。
- 回退时暂停服务，仍从新版本目录执行 `uv run kb switch-index PREVIOUS --for-parser local-2`（替换为备份实际版本）。改回上一版代码并执行 `kb verify`，确认通过再启动。旧索引不能恢复已撤销的授权。存在新修订或已删除原件时，应以最新清单重新构建。
- 清单和派生库各自独立提交。若在两次提交之间中断，服务保持停止，重新执行 `kb switch-index CANDIDATE` 并校验。新旧解析器的引用不可混用。普通单篇重试可直接使用管理页的重建索引操作。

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

```sh
uv run kb verify
uv run kb backup SNAPSHOT
uv run kb verify-backup SNAPSHOT --manifest-sha256 "$MANIFEST_SHA256"
uv run kb restore SNAPSHOT RECOVERED --manifest-sha256 "$MANIFEST_SHA256"
KB_HOME="$PWD/RECOVERED" uv run kb verify
```

- 未关闭的原件故障或标记为 `unavailable` 的修订会阻止创建、校验和恢复该备份。仅将相同字节放回存储不会解除故障。先按上节运行 `kb repair`、`kb verify`，再创建新备份。恢复已核验的健康备份仍可用于处理当前库的原件丢失。
- `verify-backup` 可在第二台机器或只读介质上离线复核已完成的备份目录。将创建备份时返回的 `manifest_sha256` 通过独立可信渠道保存到 `MANIFEST_SHA256`。此命令复核清单完整性、修订指针、数量以及每个原件的长度和摘要，不访问当前库、不恢复身份，也不启动服务。省略该参数时只验证目录内部一致性，返回 `pinned: false`。备份来源、可恢复性和最新撤权状态仍需另行确认。
- 备份从 SQLite 在线备份接口取清单副本，逐件复制所有仍留存的历史原件，校验字节数和摘要。输出含敏感的授权摘要和审计，必须在受控存储上保管。缺少原件、校验失败或目标已存在时中止，不覆盖原目录。清单、来源策略和派生索引可以按此流程恢复，运行环境配置、TLS 私钥、服务单元需另行保护。
- 校验和恢复都要求备份已关闭且完整。带上独立保存的摘要可固定本次恢复的确切清单，成功回执含 `pinned: true`。勿对冷备执行迁移、初始化或在其中创建恢复库。
- 恢复到新目录并重新生成索引。原 `KB_HOME` 中的最新清单用于核对撤销、删除、集合策略、快照与审计。不同库、文档清单或修订有分歧、当前源码提交不同、来源快照已变化时均拒绝恢复。新增后又撤回的文档仍占用原业务键。即使正文不变，来源推进到新提交后也应重新备份。若仅发生撤权或下架，恢复时合并最新状态。普通会话和旧游标一律不沿用。无法取得最新授权和撤回记录时，禁止直接用历史备份开放服务。
- 演练可在隔离网络下启动恢复实例，重复文件、历史引用、知识和权限检查。切换前暂停写入，确认授权与删除水位仍一致。停止 API 与 worker，同步将两者的 `KB_HOME` 指向验收通过的目录，再依次启动。保留原有目录，失败时按同样步骤切回并重新核对最新授权。
- 单篇更正优先用带预期修订的回滚。删除时使用管理接口下架，保留全部历史引用的审计。索引可以用重建任务恢复，不能靠替换旧索引恢复旧授权。
