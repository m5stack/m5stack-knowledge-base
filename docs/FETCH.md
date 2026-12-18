# 用命令行选择和领取原件

仓库环境使用 Python 3.11 及以上版本，先运行 `uv sync --frozen`。已安装 wheel 的环境可直接用 `kb find` 和 `kb get`，省略下文的 `uv run`。仓库内仍支持 `python -m ops.fetch_original`。服务地址放在环境变量 `BASE_URL`。将个人令牌保存在仅本人可读的文件中，用 `KB_TOKEN_FILE` 指定该文件。服务使用内部 CA 时，用 `KB_CA_FILE` 指定 PEM 格式的 CA 证书文件。命令行参数无需包含令牌。

远端只接受 HTTPS。开发时允许通过 `localhost`、`127.0.0.1` 或 `::1` 的 HTTP 回环连接。客户端不会跟随重定向。文件查询和下载都需要目标集合的 `files.read` 权限。指定辅助证据集合时还需要相应的 `search` 权限。

## 1. 找文件

以下命令仅查目录。先确认产品、用途、适用硬件与资料版次，再选定一条记录。

```sh
uv run kb find \
  --q '找一下 K128 的原理图' --collection schematics \
  --filters '{"role":"mainboard","kind":"schematic_pdf"}' --selection one
```

加上 `--mcp` 可用 MCP 的 `find_files` 查找。例如，限定数据手册集合，并允许服务从产品文档核实器件型号。

```sh
uv run kb find --mcp \
  --q '找 CoreS3 管供电的芯片手册' \
  --collection datasheets --evidence-collection products-docs
```

- `--q` 与 `--filters` 至少给出一项。过滤条件采用 JSON 对象。可重复指定 `--collection` 和 `--evidence-collection`。需要列举时可指定 `--selection list`。查看历史资料版次可加 `--include-history`。
- 返回 JSON 中，`outcome` 表示选择结果，`availability` 表示原件状态。遇到 `ambiguous` 时按 `clarification` 补充条件。只看到一条分页结果也可能需要澄清。使用原查询和相同 `--limit`，再加 `--cursor` 并传入 `next_cursor` 查看下一页。收到 409 时重新查询。
- 只有 `available` 的原件可领取。`reference_only` 表示已登记线索，`unavailable` 表示原件目前不可取。`not_found` 表示授权范围内没有匹配项。出现 `degraded` 时辅助查询可能不完整。
- 结果省略路径、下载链接、来源地址、作者和证据正文。区分同名代码文件可指定 `--filters '{"path_in_repo":"src/main.cpp"}'`。候选信息限授权范围内使用。

## 2. 直接读文件出处

有来源集合正文权限且产品页仍与登记版本一致时，候选会附上 `source_citation`。可以通过管道查看选中记录对应的产品页原文。下例直接定位到手册链接所在的那一行。

```sh
uv run kb find --q '找 CoreS3 管供电的芯片手册' --collection datasheets \
  --evidence-collection products-docs --mcp | uv run kb read --from-file 1 --limit 300 --mcp
```

`--from-file N` 按本页从 1 开始的序号选择，也接受 `kb query --files` 输出中的文件结果。若要读内容检索的引用，用 [`--from-query N`](QUERY.md)。两种引用不能混用。读文件出处前会重新确认文件及来源修订、资产、行号与摘要，原文读取单独检查正文权限。若遇到歧义、链接缺失、来源已换版或授权变更，请重新查询。

输出的 `source_for` 指向文件记录，`citation` 指向来源页。即使读到了手册链接，`reference_only` 仍表示手册本身尚未归档。客户端不会访问外部链接。

## 3. 领取指定修订

从同一条已确认记录中复制 `asset_id` 和完整的 64 位 `sha256`。以下示例在终端中分两行读取这两个值，文件名由领取人指定。

```sh
read -r asset_id
read -r sha256
uv run kb get \
  --asset-id "$asset_id" --sha256 "$sha256" --output ./chosen.pdf
```

加上 `--mcp` 后，客户端通过 `get_original_file` 核对指定资产。两种模式都从同一服务的受保护 HTTP 端点下载，服务会再次验证权限。客户端拒绝摘要不符、缺失原件或指向其他位置的领取地址。

目标目录须已存在且支持硬链接。文件先写入同目录的私有临时文件，刷盘后重新校验大小和 SHA-256。通过后原子创建目标文件。如果已有同名文件、目录或悬空符号链接，或下载期间目标被占用，客户端保留原有条目并退出。失败时不会自动改取其他版次。

成功执行查询或取得 `outcome=verified` 的下载回执时退出码为 0。查询结果仍需检查 `outcome` 和 `availability`。请求、写入或核验失败时退出码为 1，参数或环境配置错误时为 2。诊断写入标准错误，避免把服务地址、响应正文或令牌带入日志。

## 4. 验证

运行 `uv run pytest -q tests/test_fetch_original.py tests/test_citation_read.py`。测试用合成文件和临时身份启动回环服务，实际通过 HTTP 和 MCP 查找、选择、查出处、下载并逐字节比对。另验换版、撤权、原件损坏、同名竞争及传输异常。测试不需要配置现有服务。
