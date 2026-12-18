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
