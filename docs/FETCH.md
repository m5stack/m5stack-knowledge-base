# 用命令行选择和领取原件

仓库环境使用 Python 3.11 及以上版本，先运行 `uv sync --frozen`。已安装 wheel 的环境可直接用 `kb find` 和 `kb get`，省略下文的 `uv run`。仓库内仍支持 `python -m ops.fetch_original`。服务地址放在环境变量 `BASE_URL`。将个人令牌保存在仅本人可读的文件中，用 `KB_TOKEN_FILE` 指定该文件。服务使用内部 CA 时，用 `KB_CA_FILE` 指定 PEM 格式的 CA 证书文件。命令行参数无需包含令牌。

远端只接受 HTTPS。开发时允许通过 `localhost`、`127.0.0.1` 或 `::1` 的 HTTP 回环连接。客户端不会跟随重定向。文件查询和下载都需要目标集合的 `files.read` 权限。指定辅助证据集合时还需要相应的 `search` 权限。

有 `pdf_preview` 的产品或嵌软手册 PDF 可以[只取某一物理页](PDF-PREVIEWS.md#让-agent-只取需要的一页)。给 `kb get` 添加 `--pdf-page 1`，选择一个新的 `.webp` 输出路径。去掉该参数时仍下载原件。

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

**同一份手册可能有多个出处。** 例如 OV3660 手册被三款 TimerCamera 产品引用。按文件名找到的同一条记录可能返回 `source_citations`。先核对候选的 SKU，再选择要读的来源。直接按 SKU 和部件用途查询也能得到唯一来源。

```sh
uv run kb find --q 'OV3660_datasheet.pdf' |
  uv run kb read --from-file 1 --source-sku U082-X --limit 240
uv run kb find --q '找 U082-F 的图像传感器手册' --mcp |
  uv run kb read --from-file 1 --limit 240 --mcp
```

当前快照中，U082、U082-F、U082-X 三个链接分别在第 121、134、141 行。没有指定唯一来源或 SKU 与候选不匹配时，客户端不会默认选第一款。`source_unavailable` 表示已登记的出处目前无法复核。产品换版后要重新确认关系。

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

### 结构、扩展模板与封装

查询“CoreS3 的源文件”会先要求确认用途。选择“结构设计”可取 STL，选择“扩展模板”可取 K128 对应的扩展模块 `.PcbDoc`。请求主板 PCB 工程时，扩展模板不符合条件。`S012 KiCad 封装库` 对应独立的 SMD `.kicad_mod`，没有 DIP 封装或整板布线。

若结果有 `license_file` 或 `attribution_file`，可将相应文件一起保存到不同的新路径。以下例子针对同时提供两项声明的 S012。请先核对目标文件，再从同一条记录输入标识及摘要。

```sh
uv run kb find --q 'S012 KiCad 封装库'
read -r asset_id
read -r sha256
uv run kb get --mcp --asset-id "$asset_id" --sha256 "$sha256" \
  --output ./Stamp_C6LoRa_SMD.kicad_mod \
  --license-output ./KiCad-LICENSE.txt --attribution-output ./KiCad-ATTRIBUTION.txt
```

`license_file` 保留上游许可原件。`attribution_file` 由知识库生成，独立记录摘要、来源与修订。二者均要求对应的文件权限。客户端先核实所有指定的声明，再逐项写入，最后领取设计文件。成功时回执含各自的摘要与大小。每个文件单独创建，若中途失败，已核验并写入的声明可能仍在磁盘上。重试请检查已有文件，选择新路径。仅需许可证的 STL 或扩展模板省略 `--attribution-output`。

## 4. 验证

运行 `uv run pytest -q tests/test_fetch_original.py tests/test_citation_read.py`。测试用合成文件和临时身份启动回环服务，实际通过 HTTP 和 MCP 查找、选择、查出处、下载并逐字节比对。另验换版、撤权、原件损坏、同名竞争及传输异常。测试不需要配置现有服务。
