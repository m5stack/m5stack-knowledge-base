# 一次查询取证和找文件

`ops.query` 用一次命令提交一个内容问题和一个可选的文件问题。两次请求分别鉴权，独立返回结果。客户端不自动下载原件，也不会把内容答案填进文件过滤条件。

## 提问

在仓库根目录运行命令。沿用[原件客户端](FETCH.md)的环境设置。将服务地址写入 `BASE_URL`，将个人令牌文件的位置写入 `KB_TOKEN_FILE`。使用内部 CA 时，通过 `KB_CA_FILE` 指定证书文件。远端须使用 HTTPS，客户端拒绝重定向。请勿把令牌放在命令行参数里。

只查内容时直接输入问题。默认调用 `search`，可返回带出处的事实或段落。指定 `--facts` 可只查结构化事实。

```sh
uv run python -m ops.query 'CoreS3 的 Flash 多大' --facts --collection products-docs
```

同时需要主机图纸时，在 `--files` 后明确写出文件目标。内容权限和原件权限可以不同。

```sh
uv run python -m ops.query 'CoreS3 的 Flash 多大' \
  --facts --collection products-docs --filters '{"product":"CoreS3"}' \
  --files '找一下 K128 的主机原理图' --file-collection schematics \
  --file-filters '{"kind":"schematic_pdf","role":"mainboard"}' --limit 5
```

加上 `--mcp` 后，两项操作都通过 MCP 调用。以下示例在两个问题中分别给出已知型号。若需要从产品文档确认芯片型号，服务端会按可用证据和授权处理手册请求。

```sh
uv run python -m ops.query 'CoreS3 用了哪颗电源管理芯片' \
  --collection products-docs \
  --files '找 CoreS3 管供电的芯片手册' --file-collection datasheets --mcp
```

- `--collection`、`--filters` 只作用于内容检索。内容需要相应集合的 `search` 权限。
- `--file-collection`、`--file-filters` 只作用于文件查询，须与 `--files` 一起使用。目标原件集合需要 `files.read`。文件追查如需辅助证据，服务端另验 `search`。内容检索的筛选范围不会自动传给该追查。
- 两类集合选项都可重复使用。过滤条件须为 JSON 对象。两侧各自最多显示 `--limit` 条，默认 5，可选 1 至 100。

## 看结果

标准输出为一个 JSON 对象。查看 `content.outcome` 和 `files.outcome` 了解各自的结果。未请求文件时省略 `files`。总数 `total` 大于返回条数时会显示 `truncated: true`，可以增大显示上限或缩小范围。即使只显示一条，也要先检查是否有冲突或歧义。

| 状态 | 如何使用 |
|---|---|
| `found` | 内容侧查看 `results` 中的数值、单位、条件或原文片段。文件侧逐条检查 `availability` |
| `insufficient_evidence` | 证据不足。部分已知数据仍可显示，`coverage` 可列出缺失的属性、产品或未完成索引的产品 |
| `conflict` | 各来源结论有冲突。逐条对照条件和引用，不能默认采用第一条 |
| `ambiguous` | 按 `clarification` 指示补充型号、工作条件、版本或用途。在对应分支重查 |
| `not_found` | 当前允许范围内没有匹配项。若出现 `degraded: true`，本次检索可能不完整 |
| `denied` 或 `error` | 该请求被拒或失败。有数字 `status` 时可据此排查身份、范围和服务状态。另一项的结果仍会保留 |

内容引用 `citation` 含集合、文档标识、资产标识和修订号。`line_start` 与 `line_end` 为从 1 开始的起止行号。表格可附 `column`，PDF 可附 `page`。文件候选中的 `reference_only` 代表尚未归档，`unavailable` 代表原件当前不可取。选定 `available` 的具体版本后，使用同一记录的 `asset_id` 与 `sha256`，按照[原件领取说明](FETCH.md)另行核验和保存。

退出码 0 表示所有请求正常返回，包括缺证、冲突、歧义和无匹配。退出码 1 表示至少一项请求失败，应分别读取标准输出中的两项状态。退出码 2 表示调用参数或本地配置错误，诊断写入标准错误。客户端省略服务端错误正文、原始请求、下载链接和来源路径。返回的证据和候选仍属于已授权资料，分享前须核对接收人的可见范围。

## 补充条件后重查

已导入[扩展产品页](OPERATIONS.md#产品扩容)的读者可以试用以下问题。所有判断来自当前身份可见的修订。

```sh
uv run python -m ops.query 'Unit INA226 能测到几安的电流'
uv run python -m ops.query 'Unit INA226 能测到几安的电流' --filters '{"product":"Unit INA226-1A"}'
uv run python -m ops.query 'U182 待机电流是多少' --facts
uv run python -m ops.query 'U182 在 RS-485 口 16V 供电时待机电流是多少' --facts --mcp
```

第一问有多个额定规格，先确认购买的 SKU 或完整型号。第三问的同一表格单元格包含两种供电方式。补齐工况后，`matched_condition` 显示匹配的原文节选，`value` 仍保留整个单元格。网页可在“补充问题”处继续修改，也可从已有候选中选择型号。缺少相符的接口、电压或负载时，不会跨工况拼出答案。

正文描述请用内容检索。比如定时拍照的续航需要原文同时给出频率和工作时间。不能把另一段中的联网功能附加到原有工况，也不能用电池容量替代续航。规格查询只返回表格等结构化证据。

## 隔离复验

运行 `uv run pytest -q tests/test_query_cli.py`。测试创建临时库、合成资料和独立身份，通过回环服务分别运行 HTTP 与 MCP 命令，并检查授权、撤权、证据行号、冲突、歧义、原件缺失和审计记录。测试不需要现有服务的地址或令牌。
