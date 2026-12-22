# 更新产品附图、PDF 与内嵌协议

每次发布都从固定提交准备完整产品包，再按产品页的实际引用收集协议、图片和 PDF。先在隔离副本走完发布和回读，再在目标库重新预览、批准。**产品页与媒体分两次提交。** 第二步失败时，第一步已经生效。提前保存可验证的备份，给修复和回读留出维护时间。

- 准备资料时读第 1 至 4 节。只有采集公开附件的 `fetch` 步骤需要访问资料站。文字提取在本机离线完成。
- 接收封存包时先按第 3、4 节核对审核决定和文件布局，按第 5 节入库、第 6 节回读。复测采集过程需要另存的采集工作目录。
- 例行更新、链接失效或下架见第 7 节。[产品页同步](PRODUCT-SYNC.md)和[部署运维](OPERATIONS.md)分别说明产品检查点、索引切换与恢复。
- 可选的[PDF 原页预览](PDF-PREVIEWS.md)使用相同的原件、文字收据和审核决定，每次变更后单独生成并验收。
- 已启用[外语产品页附件](PRODUCT-MEDIA-SUPPLEMENT.md)的库，每次发布都要带上同一版的独立增量及审核摘要，包括本页所有媒体预览、批准和零变更复测命令。省略会阻止发布。

## 1. 固定文档与工具版本

在对应发布版的源码根目录分段执行，遇到失败或需要审核的摘要就停下。下文 `REPLACE_` 均为占位值。各段沿用同一终端里的变量，换终端时从受控记录恢复目录和已核准的摘要。记录实际提交、工具版本、审批摘要、回执和差异。清单、原件、正文、隔离件和审核材料均放在仓库外，不提交到 Git。

维护环境使用 Python 3.11 或更高版本和项目锁文件中的开发依赖，包括 Pillow 和 `pypdfium2==5.15.2`。采集、核验 PDF 时还需 Poppler 的 `pdfinfo`。线上精简环境可能没有这些依赖，给维护命令单独准备同版本环境，不改运行中的服务环境。

```sh
umask 077
DOCS=../REPLACE_DOCS_CHECKOUT
WORK=../REPLACE_NEW_RELEASE
BUNDLE="$WORK/bundle"
RUN="$WORK/review"
mkdir -m 700 "$WORK" "$BUNDLE" "$RUN"
export UV_PROJECT_ENVIRONMENT="$WORK/environment"
uv sync --frozen --no-install-project
PY="$UV_PROJECT_ENVIRONMENT/bin/python"
PRODUCTS="$BUNDLE/products"
MAIN="$BUNDLE/media"
PROTOCOLS="$BUNDLE/protocols"
PROTO_MEDIA="$BUNDLE/protocol-media"
TARGET=REPLACE_FULL_TARGET_COMMIT
PREVIOUS=REPLACE_FULL_PUBLISHED_COMMIT
"$PY" -m ops.product_sync prepare "$PRODUCTS" "$DOCS" "$TARGET" \
    --from-commit "$PREVIOUS" > "$RUN/products-prepared.json"
```

提交号用完整 Git 哈希。首次从空库导入时省略 `--from-commit`。两个来源检查点不同时，为每个起点各写一次该参数。检查起点、目标、入选与跳过项，独立留存 `bundle_sha256`。工具只读本地 Git 对象，不采集未提交的工作区文件。

有 `MarkdownPreview` 明确引用的中文协议时，从同一提交准备 `protocols`，并配套生成 `protocol-media`。只跟随产品页声明的 `static/zh_CN/protocol` 下的路径。核对 `protocol_sha256`、父包 `products_sha256` 和 `references`。引用方共用协议或多 SKU 页面并不能证明各硬件版次兼容。无协议的首次导入只运行下段中的主包 `prepare`，跳过后续协议命令。已发布过协议时先检查撤链影响。

```sh
"$PY" -m ops.product_media_protocol "$PRODUCTS" "$DOCS" "$PROTOCOLS" \
    > "$RUN/protocols-prepared.json"
"$PY" -m ops.product_media prepare "$PRODUCTS" "$MAIN" > "$RUN/main-inventory.json"
"$PY" -m ops.product_media prepare "$PROTOCOLS" "$PROTO_MEDIA" --products "$PRODUCTS" \
    > "$RUN/protocol-inventory.json"
```

## 2. 逐处核对引用，再采集和验件

`prepare` 从页面重建 `inventory.json`。分别核准两份 `inventory_sha256`。逐项确认来源域、固定版本、产品页摘要、角色、未获准的来源与引用总量。`path`、`line`、`column` 指向源文档，行列从 1 开始。引用式链接记录使用位置。`label`、`section`、`role` 辅助定位相册、引脚、尺寸、原理图和手册，保留多型号原文。

```sh
INVENTORY_SHA=REPLACE_APPROVED_MAIN_INVENTORY_SHA256
PROTOCOL_INVENTORY_SHA=REPLACE_APPROVED_PROTOCOL_INVENTORY_SHA256
"$PY" -m ops.product_media fetch "$PRODUCTS" "$MAIN" --docs "$DOCS" \
    --expect "$INVENTORY_SHA" --workers 4 --gib 14 --review-oversize
"$PY" -m ops.product_media fetch "$PROTOCOLS" "$PROTO_MEDIA" --products "$PRODUCTS" \
    --docs "$DOCS" --expect "$PROTOCOL_INVENTORY_SHA" --workers 4 --gib 14
```

`--gib` 按输出目录分别计量，先检查总空间。普通原件上限 64 MiB。仅在有隔离复核需求时加 `--review-oversize`，允许将至多 256 MiB 的可识别异常文件放进 `.review`。`.review/items` 的键由 `source_rev`、单个零字节和 URL 顺次按 UTF-8 编码后计算 SHA-256 得到。`.review/objects` 与普通原件分开。HTML 错误页不存档。不要执行附件、自动渲染隔离件或将其算入可交付原件。

采集仅允许代码列明的公开 HTTPS 域和路径，部分厂商 PDF 精确到 URL。获准的 GitHub 分支解析到提交并记录 `resolved_rev`。相对路径仅从固定提交的 `static/zh_CN` 读取。拒绝附带参数、身份信息、签名、越界路径或重定向的地址。不得发送凭据、跟随登录页或关闭 TLS 校验。遇到迁站先核实官方出处，再审查允许列表并重建清单。

取数后对照 `manifest.json`、`summary.json` 与来源差异。单独记录核准的 `manifest_sha256`，随包的 `.sha256` 仅供排查传输错误。以下命令离线重建清单，读取每份原件，复算摘要并检查格式、权限、重复引用和汇总。

```sh
MANIFEST_SHA=REPLACE_REVIEWED_MAIN_MANIFEST_SHA256
PROTOCOL_MANIFEST_SHA=REPLACE_REVIEWED_PROTOCOL_MANIFEST_SHA256
"$PY" -m ops.product_media verify "$PRODUCTS" "$MAIN" \
    --expect "$INVENTORY_SHA" --manifest-sha256 "$MANIFEST_SHA"
"$PY" -m ops.product_media verify "$PROTOCOLS" "$PROTO_MEDIA" --products "$PRODUCTS" \
    --expect "$PROTOCOL_INVENTORY_SHA" --manifest-sha256 "$PROTOCOL_MANIFEST_SHA"
```

| 查什么 | 如何判断 |
|---|---|
| 来源和计数 | `product-media-v1` 的 `source_rev` 为 Git 提交，`products_sha256` 绑定各自的 `products.json`。按来源域、角色、状态、MIME 查看引用次数、独立 URL、独立 SHA-256 和最大页数。`object_bytes` 按内容去重，`referenced_bytes` 按引用累计，各组有交集 |
| 成功项 | `status=ok` 对应 `objects/<摘要前两位>/<完整摘要>`。按实际字节判别 MIME，逐项核对 `extension_mismatch`。同一版本同一 URL 的状态、原因、内容摘要和解析提交必须一致。不同 URL 指向同一内容时，各处引证都要保留 |
| 图片 | 核对宽高和首帧，普通动画不保证逐帧核验。超过 6,400 万像素的静态 PNG 只支持非交错 8 位编码的有界流式核验，检查 CRC、行滤波和解压长度。上限 4 亿像素、展开量 1,200,000,000 字节，单文件限时 20 秒。`streamed_png` 要单独检查预览限制 |
| PDF | 检查页数、加密、`copyable` 和 `printable`。允许 `%PDF-` 开头或紧贴它的 UTF-8 BOM，后者标为 `pdf_bom`。常规文件末尾 4 KiB 内必须有 `%%EOF`。保留原始字节。页数或复制权限未知先停下复核 |
| 失败项 | `blocked` 为来源未获准，`unavailable` 为取件失败，`invalid` 为格式或容量不合格。核对 `reason` 和原文位置。初始就被拦截的链接不保存 URL 或原始标签。即使 `verify` 成功，也须逐项处置未成功的引用 |

## 3. 复核补充包和禁止发布项

### 选用的大 GIF、特殊 PDF 与历史附件

`large` 只处理主包中 `invalid`、`too_large` 且文件名以 `.gif` 结尾的直接引用。确认隔离件齐备再离线生成。没有合格候选时跳过。复核仍需主包原始清单、`inventory.json` 和 `.review/items`。

```sh
LARGE="$BUNDLE/large"
"$PY" -m ops.product_media_gif "$PRODUCTS" "$MAIN" "$LARGE" --expect "$MANIFEST_SHA"
GIF_SHA=REPLACE_REVIEWED_GIF_MANIFEST_SHA256
"$PY" -m ops.product_media_gif "$PRODUCTS" "$MAIN" "$LARGE" \
    --expect "$MANIFEST_SHA" --verify --manifest-sha256 "$GIF_SHA"
```

只接受超过 64 MiB 且不超过 100 MiB 的 GIF。逐帧解码，画布最多 1,600 万像素，最多 256 帧，总像素不超过 5.12 亿。检查 `gif_frames`、帧数、时长、总像素与各帧矩形面积之和。`auto_preview=false` 表示禁止自动预览。主清单保留原原因，补充包按同一处行列替代失败项，只计一次。不改变通用上传上限。

另两类补充包只接收已独立审核的 `product-media-v1` 清单与对应原件，当前没有通用生成命令。

- `exceptions` 仅可补主包的 `missing_pdf_eof`。核对本次产品清单摘要、提交、页面摘要和位置。`reviewed_xref_tail` 只适用于 [reviewed_tail](../kb/pdf_text.py) 固定的单一摘要和长度，要求 `%%EOF` 后 10,533 字节完全匹配已审查的尾部形式。不得截断、改写原件或借此接纳其他异常文件。
- `legacy-media` 仅用于可追溯的旧版 PDF。库内必须有较早的可用产品页修订，路径、摘要、提交及重新解析的文中引用均须匹配。先在保留历史的副本中复核。不具备历史页的空库不能直接套用旧包。旧型号手册不构成当前版次适用的证明。

### 同一份人工决定，两个独立检查

在生成正文前核对原件标题、器件、型号、版本和公开范围。按完整小写 SHA-256 记录禁止发布的字节及理由。`mislabeled_report` 表示报告与标签不符，`model_conflict` 表示型号冲突，`marked_nonpublic` 表示原件标记为非公开。换文件名或增加别名不会改变决定。链接换成新字节后重新审核。

- 发布端由 [media_policy.py](../ops/media_policy.py) 的 `REJECTED` 执行。新决定需经代码审核并部署到执行同步的版本。`media_sync` 不读取 `--rejections`。预览会核验被拒原件的输入摘要，发布时跳过所有相同字节及其派生正文。
- 验收端独立保留由人工审核记录形成的私有 JSON 对象，以原件摘要为键，以上述原因代码为值。`check_media_delivery --rejections` 独立校验它，既不从部署代码生成预期，也不打开被拒原件和对应正文对象。拒收表文件摘要参与验收。两端不一致先核对审核原始记录。

还要区分“内容本身禁止发布”和“某个产品页引用错误”。[逐项复核逻辑](../kb/media_corrections.py)用集合、来源、型号、标题主体和文件摘要识别特定的错误引用。确认仅有一条引用指错时，屏蔽相应附件的下载、正文和检索结果，保留产品页的复核提示。不要因此隐藏其他型号引用的正确手册。核实上游修正后，按新快照复验。

[图像角色表](../kb/media_roles.tsv)用完整文件摘要和原始角色限定更正。`media.source_role` 保留原角色，`media.reviewed_caption` 提供复核过的名称。更新后要重新核对上游文件及用途。若同一幅图在不同页面含义不同，不应添加全局更正。`shared_dimension_bytes` 只提示另一产品也在使用该图，不能据此确认整机尺寸。抽验时先问具体产品和图的用途，再用固定的修订、摘要和来源行核验，参见[检索示例](QUERY.md#从通信协议找附件)。

可在维护环境先检查两份决定是否一致。此步骤只核对映射，后续仍须单独验收。

```sh
REJECTIONS="$RUN/rejections.json"
"$PY" - "$REJECTIONS" <<'PY'
import sys
from pathlib import Path
from benchmarks.check_media_delivery import rejections
from ops.media_policy import REJECTED

reviewed, digest = rejections(Path(sys.argv[1]))
print(len(reviewed), digest)
raise SystemExit(int(reviewed != REJECTED))
PY
```

`media_extract` 先按代码中的 `REJECTED` 检查原件摘要。命中时只返回 `method=withheld` 和拒收原因，不打开原件、旧缓存，也不调用解析器或 OCR。旧输出不会自动删除。新决定通过审核后在新的私有目录提取，重新生成回执。历史包的原件与已提取正文继续隔离。发布端仍要单独校验输入字节。若无权访问输入，先解决来源或工具隔离问题，不得通过手工改行或外发文件完成同步。

## 4. 提取文字、重新绑定与封存

在允许处理原件的 Mac 上用系统 Swift 和 Vision 离线识别。没有 OCR 需求时跳过编译并去掉 `--vision "$VISION"`，只处理原生文字层。所有包保持相同的提取版本和 OCR 设置。跨环境只交付已核验的数据，不运行随资料传入的程序。

```sh
VISION="$RUN/pdf-vision"
swiftc -O ops/pdf_vision.swift -o "$VISION"
for part in media protocol-media exceptions legacy-media
do
    test -d "$BUNDLE/$part" || continue
    "$PY" -m ops.media_extract "$BUNDLE/$part" "$BUNDLE/text" \
        --vision "$VISION" --workers 3 > "$RUN/$part-extract.log" || exit 1
done
```

- 先核对原件大小、摘要、PDF 结构与复制权限。`copyable=false` 只留原件，禁止提取、OCR 或解密。允许复制时再由 PDFium 检查页数和实际复制位。`printable` 单独记录，工具不以它作为 OCR 开关。有额外渲染限制时先停下复核。
- 原生文字去掉空白后不足 8 个字符的页才尝试 Vision。灰度图长边最多 2,240 像素，最大 4 倍缩放，按最多 8 页一批识别简体中文和英文。仅采用比原文字更长的非空结果。`ocr_pages` 记录实际采用的物理页号，从 1 起，含封面与空页。核对型号、引脚、单位和数值时，回到同一摘要的原件相应页。
- 核对每包 `documents`、`pages`、`counts`、`ocr_pages` 和 `unknown_page_count`。`text`、`ocr`、`mixed` 可读正文，`empty` 未取得文字，`restricted` 只保留原件。`error` 或权限、页数冲突须先查清。检查 PDFium 版本、原件、字体、缓存权限和 Vision 超时，修复后重跑。
- 每个有成功 PDF 的分包都要有 `text/<该包 manifest.json 的 SHA-256>.json`，即使全是受限件或拒收件。可读正文保存为 `text/objects/<原件摘要前两位>/<原件摘要>.json.gz`。文件名用原件摘要，正文压缩字节用回执内的 `text_sha256` 核对。

**重新绑定清单与正文。** 更换产品提交、引用位置、下载结果或补充包后，重建受影响的候选并重新执行提取命令。工具按新清单摘要写回执，可复用 `text/receipts` 下原件、版本、权限、页数和 Vision 启用状态均匹配的缓存。不要将旧回执重命名为新摘要。更换 Vision 程序或识别环境时使用新的 `text` 目录重跑所有分包，缓存只区分是否启用 Vision。同一 PDF 在多个包内必须有一致的检查与正文结果。

封存时保留下面的相对布局。只复制本次需要的清单、受控原件和正文对象，核对每个文件的大小与摘要。禁止符号链接。另存工作目录中的 `inventory.json`、`summary.json`、摘要旁证、`.review`、`.media-cache` 和提取缓存。仅凭精简交付包无法重跑采集核验。

| 相对目录 | 交付内容 |
|---|---|
| `products`、选用的 `protocols` | 各自的 `products.json` 与 `pages` |
| `media`、与协议配套的 `protocol-media` | 各自的 `manifest.json` 与 `objects` |
| 选用的 `large`、`exceptions`、`legacy-media` | 各自的 `manifest.json` 与 `objects`，只含对应的受审材料 |
| `text` | 本次各分包的提取回执，以及发布所需的正文对象 |

精简包仍可能含仅供审查的原件，应按受控输入保管，不能当作读者下载目录。使用完整五包时，先执行第 6 节离线验收，独立保存 `input.input_sha256`。

### 按摘要决定 PDF 原件与正文能否提供

产品页公开链接、PDF 的复制标志和原件声明是三个不同的检查项。`ops.media_policy` 的拒收决定先执行。已有的受限件、错链或错误型号不能靠下面的配置恢复。对已通过来源检查的附件，可以再按 SHA-256 设置读取范围。先完成第 6 节针对原始输入的离线检查，再在私有目录运行

```sh
umask 077
"$PY" -m ops.pdf_notices "$BUNDLE" --rejections "$REJECTIONS" \
    --expect "$CHECK_SHA" > "$RUN/notice-review.json"
```

报告按摘要列出提示类别和物理页号，不输出原文。`signals=null` 表示没有允许读取的文字，不能当作无风险。页眉图片、OCR 漏字、表格中的草稿说明、描述芯片内部使用的引脚都需要人工判断。对本次的所有 PDF 生成一份私有 JSON 对象，每个键为 64 位小写 SHA-256，每个值由资料负责人按原件和适用范围决定。

| 决定 | 服务行为 |
| --- | --- |
| `source_only` | 展示来源行、已核实的摘要和文件元数据。所有同字节引用及历史修订不返回下载链接和正文，直接取原件返回 410，回读正文返回 409 |
| `intranet_only` | 已确认公司内部查阅范围。保留使用提醒，正文与下载仍分别检查集合权限和复制标志。客户端须遵守内部使用要求，不得把内容发给外部模型 |
| `approved` | 按原有权限与提取状态提供。仅表示本次服务内的读取决定 |

将文件保存在服务账号独享的配置目录，权限 `0600`。在服务环境设置 `KB_PDF_REVIEW_FILE` 的绝对路径，重启后生效。启用后新出现的产品 PDF 摘要默认只显示出处，换 URL、重命名和重复引用不改变已核对的字节范围。保留旧摘要并单独备份配置，以便恢复旧修订的限制。不能只恢复数据库就上线。缺失、空白、重复或格式错误的已配置文件会使启动失败。没有配置该变量的独立安装保留原有行为。该设置不会删除原件或提取记录，也不会改变原始产品页本身的公开链接。内网提示不能控制读者已取走的副本，无法约束客户端时选择 `source_only`。

启用后，另用 `--pdf-review "$KB_PDF_REVIEW_FILE"` 重新执行第 6 节离线检查，单独保存包含决定的输入摘要并在在线验收时提供同一选项。原始输入摘要和决定生效后的摘要分别留存。验收检查每个绑定、所有仅显示出处项的原件和正文拒绝、每次内部查阅的提示，并对可读范围逐页复查。

## 5. 预览、批准、索引与复核

在与服务同版本的源码根目录，使用服务账号和独立维护环境。重新设置本机的 `PY`、`BUNDLE`、`RUN` 和 `REJECTIONS`，将回执写入新的私有目录。`KB_HOME` 要与本次目标一致，先确认是隔离副本还是正式库。命令行不会自动继承服务的配置。新空库先按[初始化和授权](OPERATIONS.md#初始化和授权)准备。

```sh
umask 077
PY=REPLACE_MAINTENANCE_PYTHON
BUNDLE=REPLACE_REVIEWED_BUNDLE
RUN=REPLACE_NEW_REVIEW_DIRECTORY
REJECTIONS=REPLACE_REVIEWED_JSON_FILE
export KB_HOME=REPLACE_VERIFIED_STATE_DIRECTORY
test -f "$KB_HOME/manifest.sqlite" || exit 1
mkdir -m 700 "$RUN"
PRODUCTS="$BUNDLE/products"
BACKUP=REPLACE_NEW_BACKUP_DIRECTORY
"$PY" -m kb.cli backup "$BACKUP" > "$RUN/backup.json"
BACKUP_SHA=REPLACE_RECORDED_BACKUP_MANIFEST_SHA256
"$PY" -m kb.cli verify-backup "$BACKUP" --manifest-sha256 "$BACKUP_SHA" \
    > "$RUN/backup-check.json"
"$PY" -m ops.product_sync preview "$PRODUCTS" > "$RUN/product-review.json"
```

核对备份回执、产品包摘要和每个检查点。逐项核查 `changes` 中的 `citations_to_review`。确认 `blocked` 为空，再人工取本次产品预览的 `preview_sha256` 批准。以下两次 `worker --once` 适合未运行常驻解析进程的维护窗口。已有同版本 worker 时，等它处理完并检查任务状态即可。

```sh
PRODUCT_APPROVAL=REPLACE_APPROVED_PRODUCT_PREVIEW_SHA256
"$PY" -m ops.product_sync apply "$PRODUCTS" --expect "$PRODUCT_APPROVAL" \
    > "$RUN/product-receipt.json"
"$PY" -m kb.cli worker --once
"$PY" -m ops.media_sync preview "$BUNDLE" > "$RUN/media-review.json"
```

两个产品来源检查点都须指向本次目标，产品页需全部可用且 `ready`，数量、摘要、产品名、系列与 SKU 均应匹配。只更新同一提交的附件且已满足这些条件时，可以直接做媒体预览。媒体预览和应用都会重新验证输入，由 Pillow 和 PDFium 核对实际文件与申报信息。既有原件也要通过完整性检查。

普通 PNG、JPEG 和 WebP 较多时，可在 `preview` 和 `apply` 后加 `--image-workers 2`。默认是单线程。并行仅限普通图片解码，最多同时处理两个各不超过 8 MiB 的输入。解码后的像素另占内存。文件访问、哈希、超大 PNG、GIF、PDFium 和发布仍在主线程。两种模式应输出相同的预览和批准摘要，首次启用时可在同一个未变更的库上比较两份完整预览。

升级到 3.1 后，对原来已通过审核的同一媒体包重新执行预览。`media.context` 来自上游原文的章节。`comparison` 表示产品对比图，不能从文件名前缀推断对应型号。`protocol_section` 表示通信协议附件，可能仅涉及模组。`illustrated_manual` 表示操作说明章节里的图片版手册。已有的对比图保留下载路径。复核 `metadata` 变化时应确认原件摘要、路径、引用行不变，SKU 仅可从单一误匹配恢复到该页的完整型号组。待发布、重建索引与下文的原文核验完成，再使用新版验收脚本。

| 预览字段 | 审核重点 |
|---|---|
| `target`、`summary.packages`、`coverage` | 比对提交、分包摘要和每个集合的候选摘要。确认使用了同一份已审资料 |
| `summary` | 核对 `links`、`accepted`、`excluded`、`excluded_references`、`distinct_originals` 和 `methods`。按路径和行列逐处核对排除原因。一次引用成功不代表文件获准发布 |
| `collections`、`counts` | 分清引用位置、独立原件、发布记录与私有 `pdf-extractions`。`added` 新增，`metadata` 元数据更新，`content` 内容换版，`promoted` 旧引用补齐实物，`withheld` 旧引用保留受审提示，`unchanged` 沿用已有修订 |
| `changes` | 核对旧修订、前后摘要、差异字段和引证。新增项与仅推进 `source_rev` 的元数据变化不会逐条出现在这里，同时查 `counts` 和原清单 |
| `blocked`、`preview_sha256` | 有阻塞、命令失败或未返回批准摘要就停止。不得将产品批准摘要、文件摘要或离线验收摘要用作媒体批准摘要 |

单一产品引用的手册新增共享来源时，先核对 `changes[].previous_path` 和 `new_product_sources` 中的每个新增来源、SKU、产品页摘要与行号。原引用、产品、SKU、元件、链接和原件摘要都能唯一确认时，保留文档身份，归档路径转入 `shared/`，历史修订保留各自出处。共享后不再默认选定一个产品。若同时更换原件、合并多个既有手册或移除来源，先分别复核变更，不将其视作单纯增加引用。

试点旧记录回绑时，程序从首版 `src-` 记录核对产品页、文件名、集合、SKU、所有引用方及已有摘要。底板图还需所属产品的直接引证。冲突须复核原版证据。仅有单一来源、被拒收且原本就是 `reference_only` 的特定旧记录可保留出处提示，不能提供下载或作为规格依据。

```sh
MEDIA_APPROVAL=REPLACE_APPROVED_MEDIA_PREVIEW_SHA256
"$PY" -m ops.media_sync apply "$BUNDLE" --expect "$MEDIA_APPROVAL" \
    > "$RUN/media-receipt.json"
"$PY" -m kb.cli worker --once
"$PY" -m kb.cli backfill-pdf-pages > "$RUN/backfill.json"
"$PY" -m kb.cli verify > "$RUN/verify.json"
"$PY" -m ops.media_sync preview "$BUNDLE" > "$RUN/media-noop.json"
```

1. 比对 `published`、各集合数量及覆盖摘要。查看管理页的待处理、失败任务和原件故障。`verify` 校验原件和已就绪索引，仍需单独确认解析任务已完成。
2. 页码回填针对当前解析版本已就绪、可用的 PDF，包含符合条件的历史修订。核对 `documents`、`pages`、`updated`。已完整时 `updated=0` 正常。若现有正文和重算结果不一致，按[索引切换](OPERATIONS.md#更换解析器与切换索引)排查，勿直接改页码。
3. 重复预览应无阻塞、无差异，`counts` 只剩 `unchanged`，目标、分包和集合覆盖摘要一致。需要验证重复应用时，单独批准这次无变化预览并核对 `published=0`，不能复用首次批准值。

```sh
NOOP_APPROVAL=REPLACE_APPROVED_NOOP_PREVIEW_SHA256
"$PY" -m ops.media_sync apply "$BUNDLE" --expect "$NOOP_APPROVAL" \
    > "$RUN/media-noop-receipt.json"
```

## 6. 从读者端独立验收

[check_media_delivery](../benchmarks/check_media_delivery.py) 要求存量五包及其来源齐备，包括 `products`、`protocols`、`media`、`protocol-media`、`large`、`exceptions`、`legacy-media` 和相应 `text`。同步工具可接受部分补充包缺省，验收脚本的输入更严格。缺包时按实际范围逐项回读并记录未覆盖部分，不填造空包，不声称通过五包验收。

如果本次发布还包含[外语附件](PRODUCT-MEDIA-SUPPLEMENT.md#读者端验收)，离线和在线命令都要附加 `--supplement "$SUPPLEMENT" --supplement-sha256 "$PIN"`。启用 PDF 分发审核时还要用 `--pdf-review "$PDF_REVIEW"` 提供独立的完整决定表。只验旧包时省略外语参数，沿用原有验收摘要。增量包和审核表的变更都需要重新确认联合摘要。

```sh
"$PY" -m benchmarks.check_media_delivery "$BUNDLE" --offline \
    --rejections "$REJECTIONS" > "$RUN/offline.json"
CHECK_SHA=REPLACE_APPROVED_INPUT_SHA256
"$PY" -m benchmarks.check_media_delivery "$BUNDLE" --offline \
    --rejections "$REJECTIONS" --expect "$CHECK_SHA" > "$RUN/offline-recheck.json"
```

首次离线验收核对 `passed`、`scope` 和 `input`。按产品和协议原文、历史附件、补充位置、拒收决定、独立原件、PDF 方法和可读页数对账。独立留存 `input.input_sha256`。换机或重新封存后用受信值复核。离线通过只说明输入通过检查，历史产品页仍须在目标库复验。

读者需要访问 `products-docs`、`product-protocols`、`product-images`、`product-pdfs`、`schematics`、`datasheets` 六个集合。不要开放 `pdf-extractions`。在已授权的可信 HTTPS 环境设置服务根地址 `BASE_URL` 和按需使用的 `KB_CA_FILE`。下例先验证局域网匿名只读身份。使用受控只读身份时，配置 `KB_TOKEN_FILE` 并去掉 `--lan-readonly`，分别验证其文件和正文读取权限。不要将凭据写入命令、报告或仓库。

```sh
"$PY" -m benchmarks.check_media_delivery "$BUNDLE" --rejections "$REJECTIONS" \
    --expect "$CHECK_SHA" --lan-readonly --qps 20 --progress > "$RUN/delivery-sample.json"
"$PY" -m benchmarks.check_media_delivery "$BUNDLE" --rejections "$REJECTIONS" \
    --expect "$CHECK_SHA" --lan-readonly --qps 20 --progress --full > "$RUN/delivery-full.json"
```

- 每轮都由 HTTP 和 MCP 遍历目录并比对同一代际、原件元数据、正文和来源行。产品与协议 Markdown 全文回读。两端元数据一致后，原件字节流通过 HTTP 读取并校验。发现被拒摘要仍在已发布目录时立即失败。
- 默认按来源、集合、角色、格式和提取方式抽样原件。每个可读 PDF 绑定抽查首、中、末页和全部 OCR 页，并覆盖可选的空页与长页。`--originals all --pdf-pages unique` 校验所有原件并对每份独立可读 PDF 逐页检查，其余绑定仍抽样。`--full` 按每份绑定回读全部可读页。受限件和无正文的文件不读取正文。
- 按服务负载设置 `--qps`，允许 1 至 74。核对退出状态、`passed=true`、`scope=delivery`、覆盖模式和各项计数。另用实际检索核对产品相册、尺寸图、主板原理图、共享手册和协议。按返回修订及物理页号复查 OCR 文字，多页长文沿 `next_offset` 读完。验收脚本不评价检索排序、图纸语义或 OCR 内容准确度。

## 7. 周期更新、换图与撤链

撤下产品说明页后，现行及历史手册都不再引用该页。手册有独立的取件授权，原件和旧修订不会随产品说明自动撤下。若手册本身也须停用，按手册当前修订号单独撤回，再按旧文件标识逐项确认不可读取，并复核其他产品页的独立记录。

每次产品文档发布后按新提交准备完整候选。即使 Git 未变化，也按资料更新频率安排独立的远端重采，识别同一 URL 下的新原件。命令不会自行定时发布。保留上次封存包、审查记录和验收摘要，以提交、页面、角色、行列和 URL 对照两批引用，再比较原件摘要、权限和正文。

| 场景 | 处置 |
|---|---|
| 下载中断或限流 | 每个来源最多两个并发请求，启动间隔至少 150 毫秒。长限流会暂停本轮该域请求。等候后，在同一次采集目录重跑 `fetch`，不要重跑 `prepare`。`.media-cache` 可复用已校验收据，续传需强 ETag、总长、分段摘要和正确的 `Content-Range`。重试后重新审核清单 |
| 原 URL 换图或换 PDF | 周期重采使用新目录，旧缓存不能证明远端未变。核对 `content` 前后摘要，重新提取并核对正文、页数、复制权限和产品版次。按旧修订和新修订分别回读各自字节与证据 |
| 同一原件被多次引用 | 保留各处原文。相同页面、角色和摘要可合并成一条发布记录，已有 URL 仍在时优先沿用。共享手册与协议核对每个来源页。相同 URL 结果冲突、同一摘要检查信息不一致时，重新采集并复核全部相关分包 |
| 失效、改名或撤链 | `review_removed_link` 表示旧记录未进入本次候选，`review_removed_source` 表示来源页减少，`review_withdrawal` 表示已有原件将退回线索，`review_removed_text` 表示同一原件将失去正文。先查漏包、网络失败、角色变化和提取设置。确认撤稿后按[撤回流程](OPERATIONS.md#备份恢复与撤回)处置。预览阻塞不会自动下架旧件 |
| 已撤手册再次出现 | `review_withdrawn_source` 表示同一引用页再次关联已撤手册的链接或原件摘要，包括旧修订从单页转为共享或转回单页。旧试点缺少链接摘要时，同页同名也需核查。保持撤回，逐项复核来源与授权。其他产品页不因单纯同名或同字节自动撤下 |
| 误公开、所有权冲突 | 需要立即停用时先由管理员按当前修订撤回并复核各别名和共享来源。`withdrawn` 保留已撤回标识与路径，`occupied_path` 和 `foreign_record` 需核实归属。不得改名重发、覆盖他人记录或直接改库。仍有阻塞时保留证据，单独审查迁移方案 |
| 旧件丢失、暂存失败或批准过期 | 遇到 `repair_original` 或 `original_needs_repair` 先运行 `"$PY" -m kb.cli verify`，按[原件修复](OPERATIONS.md#原件缺失或损坏)恢复相同字节。输入、状态或目录代际改变后，核对实际发布状态，再从受影响步骤重新预览和批准 |
| 回读差异或验收中途变版 | 记录失败阶段、代际、修订、摘要和页码。核查身份授权、目录分页、来源行和正文回执。在稳定代际重新执行同等范围的验收，保留前后结果。不要以降低覆盖范围或更新预期摘要替代修复 |

### 复用没有变化的修订

例行更新时，可在 `ops.media_sync preview` 和 `apply` 两步都加 `--reuse-unchanged`。单独保留本次集合快照，已核对的普通附件只有在字节、归属、全部引证和其他元数据都与原修订一致时才可保留原编号和修订。外语补充、历史链接和待复核的来源依然按原流程核验。完整读取所有原件并校验摘要的步骤不变。

记录预览的 `retained.count` 和 `retained.sha256`。在读者验收命令中传入同一摘要作为 `--reuse-sha256`。验收程序用实际返回的集合、文档与资产标识、修订、原件摘要和来源版本，按本次目标提交重新计算，逐一核对新包中的引用及原件。漏项、多项或旧修订被替换都会使验收失败。没有此参数时仍要求附件版本严格匹配本次来源。保留该参数复跑同步，以免把已复用的附件全量换版。

### 链接移入通信协议

如果产品页从「通信协议」或「通讯协议」章节直接链接的原件移到该页单独引用的协议 Markdown，预览会用 `protocol_parent` 标出原产品路径。先核对该页对协议的引用，再核对协议内的链接、型号、摘要和行号。确认前仍须检查本次预览并绑定摘要。文件保留原下载路径和文档标识，历史修订保留直接引用，新修订从附件经协议追溯到产品。检索按新用途和原文分类。重复链接按原件归并。

这条规则只覆盖同一产品、单一 SKU、同一链接和相同字节。多产品协议、跨产品、改链接、换文件、来源不明及已撤下的情况需要单独复核。勿按文件名猜测。首次发布后再预览一次，应无变化。

## 复核共用尺寸图

同一份图纸可能在一个产品页表示整机，在另一个产品页只表示配件。不能只凭文件名、相似型号或文件摘要扩展审核结论。逐张打开原件，记录测量端点、标注、对应规格表行与可见的型号差异。PDF 与配图分别核对。

`kb/dimension_reviews.tsv` 每行绑定 SKU、产品页路径和摘要、原始引用行、链接摘要、集合及文件摘要。只在原文和图纸仍能对应时使用该条记录。`line` 是原文引用图纸的行号，`spec_line` 为与图纸对照的规格行，填 0 表示不为整机规格添加这条注释。多张图同时关联同一规格行时，默认取最早的适用部件，明确询问其他部件时按其自身引用行定位。

新增或更新记录时，分别核对有权查看两种来源、只能查看规格、只能查看文件的结果，复测共用该图的其他页面和撤图场景。对照原图审核记录后再更新测试中的摘要。运行 `uv run pytest tests/test_dimensions.py tests/test_media_corrections.py`。同步时遇到表格、引用或文件内容变更，重新核对受影响行，保留此前审核的版本记录。
