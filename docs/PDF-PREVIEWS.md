# 核对 PDF 的原页和文字

**想看图纸、接线图或表格时，在引用旁点「读第 N 页」，再点「查看原页」。** 可用「查看文字」回到同页文字，用「回到引用页」回到证据位置。也可以从文件列表或详情直接预览。页码从 1 开始，封面和空白页都计数。阅读器里的页码可能与印刷页码不同。

例如，搜索「SHT40 手册里的 Humidity 在第几页」。先确认文件名及对应的器件，再对照该页的表头、单位、脚注和适用条件。图片或表格中没有被文字提取器识别出来的细节需要目视核对。用 `+` 和 `-` 缩放、`0` 适应窗口，方向键移动，`Page Up` 和 `Page Down` 翻页。OCR 标出的数字和符号尤其需要复核。

页图是从特定修订渲染的静态图，适合核读，不具备原 PDF 的矢量精度、动态表单和签名验证功能。不要按像素换算机械尺寸。信息矛盾时保留冲突，下载有权限的原件核实标注和图号。

## 让 Agent 只取需要的一页

检索入口保持为 `POST /api/v1/search` 或 MCP 的 `search`。文字可按引用在同一入口回读。没有自动下载或把图片提交给模型的步骤。下面使用[公司内网只读配置](QUERY.md#选择连接身份)，并以新文件保存已核实的页图。

```sh
kb query --lan-readonly --retrieval local 'SHT40 手册里的 Humidity 在第几页' |
  kb read --lan-readonly --from-query 1 --page-image ./humidity.webp
```

只在结果明确、首条引用确实含物理页码时执行。命令输出该页一段文字和 `page_image` 校验记录。分页正文仍按 `next_offset` 续读。若已从文件检索结果确认 PDF 的 `asset_id`、`sha256` 和页码，可只取图，无须读取正文。

```sh
kb get --lan-readonly --mcp --asset-id "$asset_id" --sha256 "$sha256" \
  --pdf-page 1 --output ./sheet.webp
```

`--mcp` 用于核对元数据或回读文字。图片仅从已配置服务的固定 HTTPS 路径取回。`kb read --page-image` 需要正文和文件权限，`kb get` 只需要文件权限。两种命令都要求新的 `.webp` 文件名。无页图时不会改为下载整份手册。仅使用 MCP 的客户端也可展示文档、页码和出处，交给读者在网页核对。

## 接口和限制

- 文件记录中的 `pdf_preview` 给出 `format="webp"`、`pages` 和 `max_edge`。只用已授权记录的标识、修订和原件摘要。不要跟随文档内容中的 URL。
- 用相同身份请求 `GET /api/v1/files/{asset_id}/pdf-pages/{page}?revision={revision}&sha256={sha256}`。其中 `sha256` 是原 PDF 的完整小写十六进制摘要。必须只有这两个查询参数，且每个仅传一次。
- 客户端核对 `X-Original-SHA256`、`X-Revision`、`X-PDF-Page`、`X-PDF-Pages` 和 `Content-Type: image/webp`。核对 `Content-Length`、`X-Page-Width`、`X-Page-Height`，并将实际图像字节的摘要与 `X-Page-SHA256` 比较。不要把页图摘要当成原件摘要。响应禁止缓存。
- `409` 表示引用不一致，需要重新查找。`404` 可能是无权访问、无页图或超出范围。`503` 表示验证失败。页面读取失败时可重试或单独回读有权限的正文、原件。不要静默改用其他修订或同名文件。
- 产品 PDF 和[嵌软手册 PDF](EMBEDDED-HANDBOOK.md#发布验证与撤回) 都可提供页图，需明确审核为 `approved`，允许复制和打印，有可用的文字提取记录且已加入预览库。`source_only`、`intranet_only`、型号不符、被隔离或仅供下载的附件均不提供页图。共享同一份字节的多个产品引用分别做授权和适用性检查。
- 1 至 3 页的文件长边最多 3072 像素，其余最多 2304 像素。单页上限 8 MiB。放大超过渲染尺寸不会恢复额外细节。下载与复制限制继续按原件执行。

## 离线生成与增量更新

按[产品附件同步](PRODUCT-MEDIA.md)先完成候选清单、原件、文字收据及 PDF 审核。使用锁定的开发环境、受限工作目录和不含凭据的隔离进程，在联网服务之外处理原件。渲染时重新检查 PDF 的复制和打印许可，逐页将编码后解出的 RGB 像素与渲染结果比较。渲染和核验无须外部模型。网页请求不启动 PDF 解析器。

```sh
umask 077
uv run --frozen python -m ops.pdf_previews build "$bundle" "$new_dir" \
  --review-file "$review" --workers 2
```

输出目录必须是全新的。记录最后一行的 `manifest_sha256`，通过独立渠道保存。下次更新可追加 `--reuse "$previous/previews.json" --reuse-sha256 "$previous_pin"`，仍会重查本轮审核、原件、页数及每页图像摘要。内容有变化的 PDF 会重新渲染。被撤回的文件不会进入新清单。收据矛盾、渲染失败或文件损坏都会中止构建。

```sh
uv run --frozen python -m ops.pdf_previews verify "$new_dir/previews.json" \
  --sha256 "$pin"
```

若同步了[外语产品页增量](PRODUCT-MEDIA-SUPPLEMENT.md)，生成时再传入 `--supplement "$SUPPLEMENT" --supplement-sha256 "$PIN"`，和媒体同步使用同一个独立审批摘要。工具重新核对产品版本、外语引用、原件、文字收据和 PDF 实际打印权限。复用旧图库也会执行这些检查。未获批准的文件继续排除。漏传增量会使该批文件没有页图，发布前请核对完整目录。

要同时发布[嵌软手册页图](EMBEDDED-HANDBOOK.md#发布验证与撤回)，用本次核验过的纯产品预览库执行 `ops.pdf_previews handbook`，再校验合并清单。部署时一起切换清单与摘要，分别抽查两类 PDF。

## 部署与验证

把目录作为完整的只读版本放在 Web 根目录和源码树之外。不要公开静态文件目录。使用最新版 [API 单元](../ops/m5kb.service)，将下列两个值写入单独的 `config/pdf-previews.env`。只允许服务用户读取。使用实际绝对路径和独立保存的清单摘要，环境文件不会展开 shell 变量。

```ini
KB_PDF_PREVIEW_MANIFEST=/absolute/versioned/directory/previews.json
KB_PDF_PREVIEW_SHA256=REPLACE_WITH_64_LOWERCASE_HEX_CHARACTERS
```

先在隔离副本验收。更新单元后运行 `systemctl --user daemon-reload`，原子替换环境文件后重启 `m5kb.service`。保留旧版目录和配置直到读者端验收完成。不要改变正在服务的文件内容。审核与原件仍按[独立审核流程](OPERATIONS.md)发布。清单未配置或无效时，页图功能关闭。单页损坏时拒绝该页，保留其他已通过核验的能力。

```sh
uv run --frozen python -m benchmarks.check_pdf_previews \
  "$new_dir/previews.json" --sha256 "$pin" --lan-readonly --progress
```

验证程序用 HTTP 和 MCP 遍历目录、比对详情，实际请求每个唯一 PDF 的每一页，以及其余每个引用的第一页，核对字节、页码、修订、尺寸、访问拒绝和目录代数。加 `--all-bindings` 可经每个引用逐页取图。`--sample` 仅抽查每份 PDF 的首页、中页和尾页。完整检查还需按产品附件流程另验原件与文字。

页图不在数据库备份内。分别保存可再生的私有输入、固定的工具版本以及匹配的页图库和摘要。恢复时先核对原件和审核策略，再核对页图。撤回功能时移除这两个变量并重启 API。回退图库时先确认它仍符合当前审核，勿回退授权或重新开放已撤销的资料。
