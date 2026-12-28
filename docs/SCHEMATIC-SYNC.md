# 原理图描述同步与复核

`ops.schematic_sync` 为企业库的 `schematic-desc` 集合生成可检索的中文说明。产品页、协议、原图、说明分别保留自己的来源和授权。说明中的图纸哈希与页码只用于核验，取原件还需相应文件集合的权限。

## 逐脚证据

从原理图生成器导出经复核的成对 Markdown 和 JSON，核对图纸原件摘要、页码、位置和产品版本。生成器的图纸区域、校对差异、OCR 候选和审核历史留在受控工作目录。企业库只读取选定的发布对。遇到生成器挂起记录时，应当先核对原图并重新生成，避免以旧的参数表覆盖待核状态。

一条可逐脚查询的确认事实应有明确的位号，如 `reference=J1`，每个可定位脚分别保留 `pin1=GND` 等字段。可用 `pin1_name` 补充脚名。只看得到脚名时不填网络。器件的 `/NC` 装配标注和单脚悬空分别保存。不要从多脚的排列、附近文字或同系列产品推断缺失的端点。

按位号查脚或从网络反查时，结果的 `pin_connections` 保留脚号、值和可选脚名。客户端按同一段引文逐项校验。多脚查询需覆盖所问各脚，装配、实测电压及运行时配置仍需其他依据。检索后用同版正文和独立获授权的原件核验。升级代码本身不会改写旧稿，需按下列步骤预览、同步并验收索引。

## 离线准备

1. 按[产品页流程](PRODUCT-SYNC.md)生成 `PRODUCTS`。从同一提交导出 `static/zh_CN` 为 `DOCS_ZH`，保留其中引用的协议。准备已复核的 EOL 清单 `EOL_FILE`，格式为 `{"EOL": ["SKU"]}`。
2. `DESCRIPTIONS` 是本次完整的中文说明目录。`--facts` 可重复，每次传入一个批次的 `artifacts/facts` 目录。同批次 `generated_docs` 中要有同名且正文一致的 Markdown。较新的批次放在后面。
3. 需要换图或新增时，先复核对应原件字节、页数和使用限制，按新图出具逐条带页码和位置的结构化事实及 Markdown。将两者分别放在 `SUPPLEMENT/artifacts/facts` 和 `SUPPLEMENT/generated_docs`。同名旧稿仅进入私有历史。没有补件时省略 `--supplement`。

在已安装依赖的企业库源码目录运行。输出目录须不存在。命令只读本地输入，不下载 Markdown 中的链接。

```sh
umask 077
python -m ops.schematic_sync prepare "$BUNDLE" "$DOCS_ZH" "$DESCRIPTIONS" \
  --products "$PRODUCTS" --eol "$EOL_FILE" \
  --facts "$FACTS" --supplement "$SUPPLEMENT"
```

保存输出的 `bundle_sha256`，在受控目标环境对照 `schematics.json` 的完整摘要。哈希可用于核对传输内容，来源和准入范围仍须人工确认。候选包、差异清单和原稿可能含内网资料，均须保存在受控目录，禁止放入公共仓库、对外模型或公开下载目录。

### 检查证据与缺件

- `schematics.json` 逐份记录文件名、证据文件摘要、暂缓原因和当前公开目录缺口。无图纸来源的旧稿只记录文件名和原因。没有获准产品、占位页、图纸链接集合不符、无法确定硬件版本或重复归属时，先核对 `review`。相同产品有多份说明时只允许与产品正式名称一致的唯一稿。
- `proofs/<文件名的 SHA-256>.json` 中，`input` 是原稿，`derived` 保留器件、原稿行号、置信度、图纸 SHA-256、页码、定位说明和 NC 标记。`native` 保存与原稿配对的原始 JSON，包括有类型的参数及审核项。缺少配对时该字段为 `null`，仅恢复 Markdown 显式信息。替换的旧稿在 `superseded`，当前产品和依赖在 `latest`、`protocols`、`eol`。
- `derived.source_sha256` 不同于 `latest.sha256` 表明原稿依据的产品页字节有变化。优先复核硬件改版、SKU 和协议。原图首尾一致仍不能证明装配或固件配置没有变化。
- 正文保留主要器件和已确认条目的原始证据。参数索引由已确认条目重建。带图纸证据的待确认项单列，旧稿的无证据审核问题留在私有证据文件中。标有 NC 的位号仍可查，不能据此断言已贴装。图纸上的器件型号与产品页有冲突时应同时展示两处出处，禁止用同系列或不同版次填空。

## 在企业库核对与发布

先完成产品页及相应[图纸和协议](PRODUCT-MEDIA.md)的独立准入。使用与服务同一版本的代码、`KB_HOME` 及已绑定的 `KB_PDF_REVIEW_FILE`、`KB_GUIDE_REVIEW_FILE`。确认同一批图纸的审核决定已生效。预览只读当前清单与文件。

```sh
umask 077
python -m ops.schematic_sync preview "$BUNDLE" > "$REVIEW"
python -m json.tool "$REVIEW"
```

| 字段 | 核对方法 |
| --- | --- |
| `records` | 比对每份原稿的 `proof_sha256`、SKU、EOL、投影正文哈希及原修订。依赖项中保留产品页摘要、版本、原图所在行，各张图纸摘要和来源版本，各协议当前摘要、版本及匹配状态 |
| `counts`、`changes` | 区分新增、更新、保持原修订。复用图纸按张计数，文档按份计数 |
| `review` | 新说明缺少当前产品页或原图时跳过。协议缺件或版本不符会列出具体路径，原图仍可独立引用。协议中的地址、寄存器或行为不能自动归为原图证据 |
| `blocked` | 已发布说明缺失、原件受限或归属冲突等会阻止整批应用。核查旧页后按授权单独撤回或修复，再预览。同步不会自动删除旧件 |
| `preview_sha256` | 无阻塞时才生成。只对已复核的当前库状态、候选和依赖有效 |

只有当前图纸 SHA-256、产品身份、硬件 SKU、产品页路径、来源链接和图纸类别均匹配才可用。复用旧产品页的图纸还要回查原页相应链接，验证新旧产品页均引用相同资源。命令核对库内原件的完整字节。若外部站点在相同 URL 下替换了文件，需先重新采集和审核图纸，单独运行说明同步无法发现站点换图。

已配置 PDF 审核时，未审或 `source_only` 原图不得用于发布可读说明。任一图纸为 `intranet_only` 时，说明继承该限制并在检索、引用和取件时保留 `distribution_notice`。后续单纯放宽图纸审核不会自动解除说明原有限制。当前图纸变得更严格时执行更严格的决定。绑定原图的说明仅在本地检索，标题与正文不送外部模型。

核对差异并授权本批后，将 `APPROVED` 设为本次预览摘要。先备份再应用。下例中的 `worker --once` 适用于没有常驻解析进程的隔离环境。常驻服务直接检查任务队列。

```sh
python -m kb.cli backup "$BACKUP"
python -m ops.schematic_sync apply "$BUNDLE" --expect "$APPROVED"
python -m kb.cli worker --once
python -m kb.cli verify
python -m ops.schematic_sync preview "$BUNDLE" > "$AFTER"
```

事务内再次核验当前清单和依赖，摘要失效时重新预览。无变化时 `AFTER` 应无写入项。更新保持文档身份并建立新修订，受控试点按原文档键升级。异常时暂停后续发布，先修正来源和审核状态，必要时按[运维流程](OPERATIONS.md)执行有条件的撤回或回滚。历史说明也需满足当前原图限制。

## 后续增量与验收

产品页、协议、图纸版本、原稿事实、审核状态、EOL 和 SKU 变化后，以完整输入重复准备与预览。按文档依赖指纹发布增量，无需手工删旧。命令本身不订阅上游事件，也不修改线上公共知识库。

```sh
python -m pytest -q tests/test_schematic_sync.py tests/test_schematic_evidence.py \
  tests/test_schematic_files.py tests/test_pdf_review.py tests/test_review_policy.py
```

发布后按 SKU、位号、网络名和页码抽检。至少覆盖当前版本与其他版次、NC 与已贴装、已确认与待核、真冲突与已过期问题，并分开检查仅有搜索授权、仅有文件授权、原图被撤回和限制变严的行为。导入条目数、可解析行数、检索召回率和实际器件装配结论需要分别记录。

## 增补新图纸和归档旧版

在原件尚未收入完整媒体包时，使用 `ops.drawing_sync` 增补指定公开产品页的全部原理图链接。下载端需要 Pillow、PDFium 与 Poppler 的 `pdfinfo`。离线预览和发布也依赖 Pillow 与 `pdfinfo` 复核字节、格式和许可。只接受当前产品页的直接归属。多 SKU 的版次约束需先依据产品对照表审核，再在 `ops.media_bindings.DRAWING_EDITIONS` 中绑定页面摘要和具体 SKU。

```sh
umask 077
python -m ops.drawing_sync prepare "$PRODUCTS" "$DRAWINGS" --page "$PRODUCT_PATH"
python -m ops.drawing_sync preview "$PRODUCTS" "$DRAWINGS" --page "$PRODUCT_PATH" >drawing-review.json
# 审阅原图、复制许可、归属、变更和历史链接后，使用该次预览摘要
python -m ops.drawing_sync apply "$PRODUCTS" "$DRAWINGS" --page "$PRODUCT_PATH" --expect "$DRAWING_APPROVAL"
python -m ops.drawing_sync preview "$PRODUCTS" "$DRAWINGS" --page "$PRODUCT_PATH"
```

路径以 `static/zh_CN/` 开始，可重复传入 `--page`。部署端必须先完成同版产品页同步。原件新增、文本提取和旧版标记在同一事务中提交，保留原始链接与引用。缺件或审核摘要改变会终止提交。若同一链接发生字节变化、人工绑定需要重审、出现共享图纸或既有元数据冲突，转入[完整媒体复核](PRODUCT-MEDIA.md)。增补不会推进整套媒体的同步水位。按原有 PDF 决策流程逐个审核新摘要，默认仅显示来源。先在隔离库验证审核绑定、领取权限、正文与重复运行，再切换服务。

### 发布后逐件对账

索引任务完成后运行 `python -m ops.schematic_sync verify "$BUNDLE"`，在受控目录保存回执。先检查候选数、跳过数、复核项和协议状态。逐件对照文档和原件 ID、修订、SHA-256、正文、切段数量、全文检索记录、器件及已确认关系行数。若全文索引存在无对应切段的孤立行，停止局部修复并按运维流程重建本地索引。若出现缺行，先核对 `missing` 和任务状态。使用 `verify "$BUNDLE" --repair "$INVENTORY_SHA256"` 只将这次回执中的异常文档重新入队。运行 worker 后再核对一次。输入变化或已有任务时会阻止重复修复。原件缺失需先按存储恢复流程补齐，原稿未同步需先重做预览与发布。
