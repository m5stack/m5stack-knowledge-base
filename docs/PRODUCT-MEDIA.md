# 产品附图、PDF 与内嵌协议

采集器面向已审核的 `products-v1` 产品包。每条记录描述某一版产品页在特定行列的一处引用。产品页、协议正文、附件字节各自有摘要。相同链接可以出现在多个页面，同一份原件也可以有多个来源链接。引用同一协议或同一张图不能证明硬件兼容。

## 准备环境

在仓库根目录使用项目开发环境。采集和离线核验图片需要 Pillow，PDF 需要 Poppler 的 `pdfinfo`。示例用 `uv run --no-sync --with pillow` 临时加载图片依赖，可换成已经装好依赖的 Python。工具不会读取模型密钥，也不需要登录知识库。以下路径是示例，输出目录应在版本库之外、仅当前用户可读。

```sh
umask 077
PRODUCTS=../approved-products
DOCS=../docs-checkout
OUT=../product-media
uv run --no-sync python -m ops.product_media prepare "$PRODUCTS" "$OUT"
```

`prepare` 只读本地文件。它核对公开产品路径、每页 SHA-256、占位内容和重复路径，并写出 `inventory.json`。检查清单里的来源域、文档版本、拒收项和数量。将核准的摘要保存到独立记录，后续使用该值。每次源版本更新都另建输出目录。

```sh
INVENTORY_SHA=REPLACE_WITH_APPROVED_INVENTORY_SHA256
uv run --no-sync --with pillow python -m ops.product_media fetch "$PRODUCTS" "$OUT" \
    --docs "$DOCS" --expect "$INVENTORY_SHA" --workers 4 --gib 14
MANIFEST_SHA=REPLACE_WITH_RECORDED_MANIFEST_SHA256
uv run --no-sync --with pillow python -m ops.product_media verify "$PRODUCTS" "$OUT" \
    --expect "$INVENTORY_SHA" --manifest-sha256 "$MANIFEST_SHA"
```

`fetch` 和 `verify` 都会从原文重建清单，摘要不符即停止。`verify` 在本地逐个读取原件、复算摘要、检查类型和权限信息，再核对来源、重复引用的一致性和汇总。`.sha256` 文件可发现意外改动，独立留存的可信摘要才能用于比对整包被替换的情况。核验成功表示清单与实物一致，仍需检查 `summary.json` 中未成功的项目。

## 同步内嵌协议

部分产品页通过 `MarkdownPreview` 嵌入通信协议。仅跟随原页中明确声明的 `/zh_CN/protocol/` 路径，从同一 Git 提交提取对应的 Markdown 文件。采集器不会把该目录中其他独立文件自动加入补充包。

```sh
PROTOCOLS=../protocol-pages
MEDIA=../protocol-media
uv run --no-sync python -m ops.product_media_protocol "$PRODUCTS" "$DOCS" "$PROTOCOLS"
uv run --no-sync python -m ops.product_media prepare "$PROTOCOLS" "$MEDIA" --products "$PRODUCTS"
PROTOCOL_INVENTORY_SHA=REPLACE_WITH_APPROVED_PROTOCOL_INVENTORY_SHA256
uv run --no-sync --with pillow python -m ops.product_media fetch "$PROTOCOLS" "$MEDIA" \
    --products "$PRODUCTS" --docs "$DOCS" --expect "$PROTOCOL_INVENTORY_SHA"
PROTOCOL_MANIFEST_SHA=REPLACE_WITH_RECORDED_PROTOCOL_MANIFEST_SHA256
uv run --no-sync --with pillow python -m ops.product_media verify "$PROTOCOLS" "$MEDIA" \
    --products "$PRODUCTS" --expect "$PROTOCOL_INVENTORY_SHA" --manifest-sha256 "$PROTOCOL_MANIFEST_SHA"
```

`products-protocol-v1` 的 `products.json` 关联原产品清单摘要和固定提交。正文在 `pages/static/zh_CN/protocol/` 下。`pages` 用协议标题和引用方原始 SKU 文本辅助检索。`references` 逐处列出原页路径、行列、SKU、原页摘要、协议路径及摘要。处理共享协议时按 `references` 回到各原页，不能从汇总 SKU 拆出兼容关系。该补充包必须单独导入，不能替代产品目录快照。

## 清单和原件

- `product-media-v1` 的 `source_rev` 是文档 Git 提交，`products_sha256` 对应本包输入的 `products.json`。`entries` 按引用位置排列。`path` 是源仓库路径，`line` 和 `column` 从 1 开始。Markdown 引用式链接记录使用位置。
- `label`、`section` 和 `role` 来自原文标签、章节和组件。`gallery`、`pinout`、`dimension`、`schematic`、`diagram`、`manual`、`datasheet` 等角色只用于导航。`sku` 保持多型号原文。
- `status=ok` 的 `sha256` 指向 `objects/<摘要前两位>/<完整摘要>`。每次接收按实际字节判别 MIME。扩展名差异见 `extension_mismatch`。图片记录宽高，BMP 还需核对文件头长度。PDF 必须以 `%PDF-` 或紧贴它的 UTF-8 BOM 起始，末尾 4 KiB 内须有 `%%EOF`。带 BOM 的文件另标记 `validation=pdf_bom`，原件不改写。PDF 记录页数、加密标记、`copyable` 与 `printable`。权限无法确认时使用 `null`。只有 `copyable=true` 的文件才进入后续文字处理。采集器只运行元信息检查，不解密、不提取正文。
- `blocked`、`unavailable`、`invalid` 分别涵盖未获准来源、下载失败和格式或容量不合格。`reason` 记录简短分类。未获准的初始链接不保存 URL 或原始标签。不要把失败记录或隔离文件当作可用原件。
- `summary.json` 分域名、角色、状态、MIME 和种类给出引用次数、独立 URL 数、独立 SHA-256 数、字节数和最大页数。`object_bytes` 按内容去重，`referenced_bytes` 按引用累计。各组可能共享原件，不能直接相加。

## 传输与复核

仅允许代码列明的公开 HTTPS 域和路径，少数厂商 PDF 精确到 URL。GitHub 只解析已批准仓库的公开分支，固定提交后读取并记录 `resolved_rev`。本地相对路径限定在源提交的 `static/zh_CN/`，不回退到工作区文件。拒收带参数、身份信息、签名、路径穿越或重定向的地址。不发送凭据，不跟随登录页，不跳过 TLS 验证。若服务迁移，先核对官方出处，审查允许列表再重新准备清单。

每个来源最多同时两个请求，起始间隔至少 150 毫秒。只对暂时性故障有限重试。较长的限流指示会暂停本轮该域的后续请求。重跑原命令可复用 `.media-cache` 已校验的收据。中断下载需强 ETag、已知总长、分段摘要和正确的 `Content-Range` 才能续传。缓存不能证明远端在同一 URL 下未换文件。需要重新采样时使用新目录并比对两次摘要。

普通文件上限为 64 MiB。可为 `fetch` 增加 `--review-oversize`，仅为隔离复核接收至多 256 MiB 的可识别二进制文件。超限文件不能被自动发布或渲染。普通图片检查首帧解码，未对动画的所有帧作保证。超过 6,400 万像素的静态 PNG 仅对受支持的非交错 8 位编码做有界流式校验，检查分块 CRC、行滤波和解压长度，以 64 KiB 块为单位，限制为 4 亿像素和 1,200,000,000 字节展开量，单文件流式检查设 20 秒截止时间。通过时标记 `validation=streamed_png`，下游应按像素限制预览。

`.review/objects/` 与普通对象分开保存，`.review/items/` 的记录用 `SHA256(UTF8(source_rev + "\0" + url))` 对应原始引用，其中分隔符是单个零字节。可识别的异常二进制原件和大型图纸留在这里，HTML 错误页不存档。清单、收据、原件、隔离件和复核记录均留在私有工作目录，不能提交到代码仓库。

下游渲染可复制且允许打印的 PDF 时，应给渲染进程提供可读的字体配置和可写的独立缓存。先分别测量首次和重复渲染，再排查超时。图纸可能没有文本层，需保留原件和页面预览入口。

## 超大 GIF 的受限补充包

审核主清单后，可单独验证已隔离的产品 GIF。输入为直接源链接、超过 64 MiB 且不超过 100 MiB 的原件。此步骤离线执行，无法替代主清单的 `verify`。如无适用文件，无需运行。

```sh
LARGE=../product-media-large
uv run --no-sync --with pillow python -m ops.product_media_gif "$PRODUCTS" "$OUT" "$LARGE" \
    --expect "$MANIFEST_SHA"
uv run --no-sync --with pillow python -m ops.product_media_gif "$PRODUCTS" "$OUT" "$LARGE" \
    --expect "$MANIFEST_SHA" --verify --manifest-sha256 REPLACE_WITH_RECORDED_GIF_MANIFEST_SHA256
```

每个文件单独逐帧解码核验，限制画布为 1,600 万像素、最多 256 帧、总像素不超过 5.12 亿，检查每帧矩形和文件尾。输出 `validation=gif_frames`、`frames`、`duration_ms`、`total_pixels`（画布宽 × 高 × 帧数）和 `encoded_pixels`（实际帧矩形面积之和）。`auto_preview=false` 表示禁止自动预览。主清单仍保留 `too_large`，补充包不能绕过通用上传限制。按同一来源位置合并统计时，不能重复计算引用。
