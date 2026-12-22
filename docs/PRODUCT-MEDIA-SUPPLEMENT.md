# 单独收录外语产品页的附件

当中文产品页没有对应附件时，可以选入日文页明确标为时序图的 PDF，或经人工确认的英文相册包装图。附件仍使用 `product-pdfs`、`product-images` 的权限。包装图只供核对外观，不能用来判断当前标配或随附清单。来源语种指引用页面，PDF 正文可能使用其他语言。

本流程不抓取文件，不扫描整个外语目录。按[媒体维护说明](PRODUCT-MEDIA.md)准备主包、受控目录、维护环境、OCR 工具与备份。保留所有原始输入、审批记录和摘要。新建的私有目录使用 `umask 077`，以下 `REPLACE_` 均为占位值。

## 1. 固定位置、用途与原件

- 从同一个本地 Git 提交确认中外文公开产品目录和页面。路径只允许语种段不同，产品名与单个完整 SKU 必须完全相同。核对外语页的 SKU 标记、引用用途、标题、实物与分发范围。无法排除同名、版本冲突、多 SKU、私密内容、签名参数或占位文档时先停下。
- 仅使用直接公开的 M5 附件，单件最多 64 MiB。按 `ops.product_media.extract` 复核引用，`line`、`column` 从 1 开始，URL 摘要取规范化 `url` 的 UTF-8 字节，不加换行。原件摘要取实际字节。两者都须来自同一次已审核采集。不要用相似文件、历史缓存或仅凭文件名绑定。多个语言指向同一附件时只选一个有明确证据的出处。
- 手中已有相同固定版本、逐条审核过的 `package/manifest.json`、`package/objects` 和配套 `text` 时，可直接进入第 2 步。否则将已审核原件按 `objects/摘要前两位/完整摘要` 放入独立输入目录。使用以下命令生成供提取的包。可重复传入位置参数，单次选 1 至 64 项。

```sh
umask 077
SOURCE=REPLACE_VERIFIED_OBJECT_DIRECTORY
REVIEW=REPLACE_NEW_REVIEW_DIRECTORY
JA=static/ja/REPLACE_PRODUCT.md:REPLACE_LINE:REPLACE_COLUMN
EN=static/en/REPLACE_PRODUCT.md:REPLACE_LINE:REPLACE_COLUMN
"$PY" -m ops.media_supplement "$PRODUCTS" "$DOCS" "$SOURCE" "$REVIEW" \
    --capture \
    --timing "$JA:REPLACE_PDF_URL_SHA256:REPLACE_PDF_SHA256" \
    --packaging "$EN:REPLACE_IMAGE_URL_SHA256:REPLACE_IMAGE_SHA256"
"$PY" -m ops.media_extract "$REVIEW/package" "$REVIEW/text" \
    --vision "$VISION" --workers 1
```

`--capture` 只读本机普通文件。保留 `sources.json` 和 `package/manifest.json` 审计凭据，逐项比对位置、链接、原件、真实格式、尺寸、复制权限与页数。只有图片时省略正文步骤和 `--text-sha256`。PDF 需经过 `pdfinfo` 和固定版 PDFium 双检，另按原件检查 OCR 与物理页。加密、禁止复制、无可用文字的 PDF 和需特殊处理的文件留待独立复核。

## 2. 封存可独立移交的增量

独立核准 `package/manifest.json` 与 `text/清单摘要.json` 的 SHA-256。保持正文回执原名，重新采集时按新清单重新提取。保留原引用的行列和选用用途，未选位置不会被自动导入。

```sh
SUPPLEMENT=REPLACE_NEW_SUPPLEMENT_DIRECTORY
"$PY" -m ops.media_supplement "$PRODUCTS" "$DOCS" "$REVIEW" "$SUPPLEMENT" \
    --manifest-sha256 REPLACE_REVIEWED_CAPTURE_SHA256 \
    --text-sha256 REPLACE_REVIEWED_REPORT_SHA256 \
    --timing "$JA" --packaging "$EN"
```

工具重新读取本地 Git 对象与两个公开目录，核对中文产品包、外语原文和链接。封存 `supplement.json`、`pages`、`objects` 和选用的 `text/objects`。只移交这份增量和完整主包。逐项审核后通过独立记录传递 `supplement_sha256`。发布端离线信任这条经过核准的摘要，重新验证原文、位置、SKU、链接、原件与正文，不访问 Git。切勿从收到的目录自行取摘要代替审批。

## 3. 同步、验证与换版

先在隔离库确认产品页已同步并解析完成，正式库再独立审批。PDF 分发审核按原件摘要单独执行，原有主包检查不包含外部增量。启用 `KB_PDF_REVIEW_FILE` 后，新摘要缺少决定时仅提供出处。按[媒体维护说明第 5 节](PRODUCT-MEDIA.md#5-预览批准索引与复核)设置 `KB_HOME` 等变量，替换其中的媒体命令。

```sh
PIN=REPLACE_APPROVED_SUPPLEMENT_SHA256
"$PY" -m ops.media_sync preview "$BUNDLE" --supplement "$SUPPLEMENT" \
    --supplement-sha256 "$PIN" > "$RUN/media-review.json"
```

核对 `target`、`summary.packages.language-media`、`coverage`、`counts` 和 `blocked`。每个新原件只增加一条公开文件记录。每个选中页面在既有私有集合 `pdf-extractions` 保存一份 `language-proof` 原文，另按原规则保存 PDF 提取收据。私有记录不能授权、下载、检索或计入普通产品页。阻塞为空后，使用本次目标库预览中的 `preview_sha256`。

```sh
"$PY" -m ops.media_sync apply "$BUNDLE" --supplement "$SUPPLEMENT" \
    --supplement-sha256 "$PIN" --expect REPLACE_APPROVED_PREVIEW_SHA256
"$PY" -m kb.cli worker --once
"$PY" -m kb.cli backfill-pdf-pages
"$PY" -m kb.cli verify
"$PY" -m ops.media_sync preview "$BUNDLE" --supplement "$SUPPLEMENT" \
    --supplement-sha256 "$PIN" > "$RUN/media-noop.json"
```

复测应只有 `unchanged`，没有阻塞。用统一入口检查“型号 + 时序图”“型号 + 包装图”和产品相册。比对原件摘要、真实格式、物理页与 OCR 标记。保留原首图、旧书签与原件下载权限。只有同时允许读取产品页正文时才投影 `source_reference`，其中有语种、提交、原文摘要、行列和行摘要。路径遵循产品集合的 `show_path`。私有原文不提供可回读的 `source_citation`。复测无权限、仅出处、错误型号、错页与恢复后的同一查询。

每次换版都要重新检查两种语言的原始页面和链接，并对新原件按摘要审核。再次准备增量，同时更新预览和批准参数。同一提交下的 Git 页面内容变化会触发 `review_changed_git_page`。产品归属变化会触发 `review_changed_product`。缺包、移除旧引用或换链接会触发 `review_removed_link`。遇到重复、改链、资料撤下或正文缺失，停止发布，核对既有身份、修订和审批记录，按原下架流程处理。不要改写旧包、重命名旧收据或从中文页面补造引证。

## 读者端验收

沿用[五包验收](PRODUCT-MEDIA.md#6-从读者端独立验收)的输入和读者权限。`PIN` 是独立核准的 `supplement.json` 字节摘要。`REJECTIONS` 和 `PDF_REVIEW` 分别为独立复核的拒收表和完整 PDF 分发决定表。拒收摘要出现在外语候选时停止，验收工具不会打开该原件或对应正文。先检查本地封包。

```sh
"$PY" -m benchmarks.check_media_delivery "$BUNDLE" --offline \
    --supplement "$SUPPLEMENT" --supplement-sha256 "$PIN" \
    --rejections "$REJECTIONS" --pdf-review "$PDF_REVIEW" \
    > "$RUN/language-offline.json"
```

核对 `passed`、`input.supplement_sha256`、`input.language_pages`、`input.language_roles` 及 `input.accepted_positions.language-media`。外语页只作出处，不增加公开产品的 `markdown` 数量。验收会核对与主包相同的提交、产品清单、完整 SKU、原文和行摘要、链接位置、对象字节及 PDF 提取收据。Git 目录所属和图片内容仍由前面的封存与人审确认。把经复核的 `input.input_sha256` 独立保留为 `CHECK_SHA`，不要混用同步预览摘要。在线读取时固定同一组输入。

```sh
"$PY" -m benchmarks.check_media_delivery "$BUNDLE" \
    --supplement "$SUPPLEMENT" --supplement-sha256 "$PIN" \
    --rejections "$REJECTIONS" --pdf-review "$PDF_REVIEW" \
    --expect "$CHECK_SHA" --lan-readonly --qps 20 --progress --full \
    > "$RUN/language-delivery.json"
```

确认 HTTP 和 MCP 都返回对应外语原文的 `source_reference`。若路径可见，则逐字核对仓库路径。包装图保留外观参考声明，归档扩展名按实际媒体格式判断，来源文件名仍按原文核对。即使省略 `--full`，验收也会逐件下载可用的外语附件，按物理页和绝对偏移核对全部可读正文。检查 `counts.language_bindings`、`counts.language_originals`、`counts.language_pdf_pages`，零次的计数可能省略。仅出处的 PDF 保留绑定，还要确认下载和正文均被拒绝。

PDF 页图单独核验。新增已核准的可读 PDF 时，应先确认逐页预览清单及对应图片已包含该摘要。缺件时不要把旧预览清单当作完整结果。预览验收直接按读者目录和独立固定的页图清单核对，无需传外语包。正文核验通过不能替代逐页图像核验。

```sh
"$PY" -m benchmarks.check_pdf_previews "$PREVIEWS" --sha256 "$PREVIEWS_SHA" \
    --lan-readonly --qps 20 --all-bindings > "$RUN/language-previews.json"
```
