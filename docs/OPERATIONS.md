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

将清单放在受保护的位置，同级 `approved/Board.md` 准备获准原件，运行 `uv run kb import /path/to/plan.json`。只读取列出的相对路径，逐层拒绝符号链接。建议提供每条记录的 `sha256`。换快照时新增 `expected_snapshot` 指明上次返回的快照 ID。每个来源独立提交，缺项、中断和空清单不会推断删除。显式 `reference_only: true` 只登记线索。目录与 Git 导入均支持重复执行。

`connector: git` 使用本地受控仓库和完整提交号，拒绝符号链接、子模块和 LFS 指针。代码集合使用 `code:<repo>`。同一路径在不同快照独立登记，目录以仓库相对路径浏览，`commit` 可指定历史提交。当前版本由已发布快照指针确定。选中的单个源文件不表示完整构建包。

[试点准备脚本](../ops/prepare_pilot.py)接受新输出目录、产品文档检出目录、已获准的 CoreS3 样本目录与 M5Unified Git 仓库。使用 `uv run python ops/prepare_pilot.py OUT DOCS SAMPLES UNIFIED`，只读取脚本中固定的清单。样本目录包括两份原理图 PDF、CoreS3.stl 和 M5_Hardware 的 LICENSE。生成物须在受控位置保存。需先新增 `code:M5Unified` 和 `licenses` 两个同步集合。授权使用代码时同时提供对应许可证。

## 文件接口和回归

- 直接查目录和领取原件见[文件契约](FILE-CATALOG.md)。先判歧义，再按游标分页。`GET /api/v1/files/{asset_id}` 可重新确认一条候选。目录默认当前版，历史资料用 `include_history` 或精确版次查找。
- `POST /api/v1/collections/{collection}/files` 使用 multipart 的 `file` 和 JSON 字符串 `metadata`，默认上限 64 MiB，可通过 `KB_MAX_BYTES` 设置。202 回执表示已完成持久化登记，解析独立排队。原件只按附件交付，不解压或执行上传内容。
- `PUT /api/v1/collections/{collection}/docs/{doc_key}` 写 Markdown，支持 `If-Match` 或 JSON 中的 `expected_revision`。回滚使用 `POST /api/v1/admin/docs/{doc_id}/rollback` 和 `{"revision":1,"expected_revision":3}`，成功产生新修订。软删后业务键与路径继续保留，防止同步误恢复。
- `uv run python -m benchmarks.replay_files --live --http-only` 启动独立临时服务，不读取现有数据。对实际服务设置 `BASE_URL`、`KB_TOKEN_FILE` 和可选的 `KB_CA_FILE`，运行 `uv run python benchmarks/check_originals.py OUT/plan.json`。按原件逐字节验收，独立列出线索。

## 知识检索、Web 与 MCP

运行 `uv run kb worker`，与 API 共用同一个状态目录。也可以用 `uv run kb worker --once` 处理完队列后退出。部署使用[独立进程](../ops/m5kb-worker.service)。本地解析器读取 UTF-8 文本和有文字层的 PDF，保留原文行号、表格列与 PDF 页码。无文字层的扫描件需要另行处理。解析失败保留原件。修复来源或解析配置后，管理员可提交 `POST /api/v1/admin/reindex`，请求体为 `{"doc_id":"…"}`、`{"collection":"products-docs"}` 或 `{}`。处理期间受影响内容标记待解析。

网页入口为服务根路径。文件、内容、规格、协作和管理按登录者的权限显示。历史文本使用 `GET /api/v1/docs/{doc_id}/revisions/{revision}/text`，字符偏移从 0 开始，行号与页码从 1 开始。原件与派生正文分别检查权限。问答返回证据和结构化判定，不自动编写推测性的答案。

Agent 使用服务根路径下的 `/mcp`，选择 Streamable HTTP，绑定本人的 Bearer 身份。按授权公开 `find_files`、`list_files`、`get_original_file`、`search`、`facts`、`read`、`applicable_rules`。工具返回的原件地址是站内相对地址，仍须用同一身份下载并比对 SHA-256。服务采用无状态 JSON 响应，不开管理工具。每个客户端独立保管身份文件，避免把密钥写入参数或项目配置。

设置上一节的环境变量后，可分开复验以下路径。

```sh
uv run python -m benchmarks.replay_files --live
uv run python benchmarks/check_originals.py OUT/plan.json --mcp
uv run python benchmarks/check_facts.py
uv run python benchmarks/check_questions.py
uv run python benchmarks/check_mcp.py
uv run --no-sync --with playwright==1.64.1 python -m tests.web.pilot --plan OUT/plan.json
```

浏览器测试依赖对应 Playwright 浏览器。独立的合成界面测试入口为 `python -m tests.web.browser --browser chromium`，也可指定 firefox 或 webkit。试点基准的 20 项统计包括资料冲突、证据不足和文档定位，不能用它代表 20 道题都有确定的事实答案。模型、外部 OCR 和向量服务默认无调用。

## 产品扩容

从固定产品目录提取 `public=true` 的中文页面。默认扩展 Unit 路径，也可显式选择 `--series`、`--path` 或 `--all`。先准备基础试点，再执行以下命令。

```sh
uv run python ops/expand_products.py MORE DOCS --all
uv run kb import MORE/plan.json
uv run kb verify
```

扩容脚本只读与产品目录同提交的普通 Git 文件。已收录的 33 页、未发布条目、整篇占位与目录外路径不进追加清单，核对 `MORE/report.json` 查看跳过原因。追加产品页不会自动保存链接指向的文件。用 `benchmarks/check_originals.py MORE/plan.json` 单独验收。规则发布和查询见[规则说明](RULES.md)。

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
uv run kb restore SNAPSHOT RECOVERED
KB_HOME="$PWD/RECOVERED" uv run kb verify
```

- 备份从 SQLite 在线备份接口取清单副本，逐件复制所有仍留存的历史原件，校验字节数和摘要。输出含敏感的授权摘要和审计，必须在受控存储上保管。缺少原件、校验失败或目标已存在时中止，不覆盖原目录。清单、来源策略和派生索引可以按此流程恢复，运行环境配置、TLS 私钥、服务单元需另行保护。
- 恢复到新目录并重新生成索引。原 `KB_HOME` 中的最新清单用于核对撤销、删除、集合策略、快照与审计。不同库、在线修订已推进、产品新增或当前源码提交不同会拒绝恢复。普通会话和旧游标一律不沿用。无法取得最新授权和撤回记录时，禁止直接用历史备份开放服务。
- 演练可在隔离网络下启动恢复实例，重复文件、历史引用、知识和权限检查。切换前暂停写入，确认授权与删除水位仍一致。停止 API 与 worker，同步将两者的 `KB_HOME` 指向验收通过的目录，再依次启动。保留原有目录，失败时按同样步骤切回并重新核对最新授权。
- 单篇更正优先用带预期修订的回滚。删除时使用管理接口下架，保留全部历史引用的审计。索引可以用重建任务恢复，不能靠替换旧索引恢复旧授权。
