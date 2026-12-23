# 嵌软手册与规范

网页打开 `/#handbook`。先选流程与规范、测试标准、芯片与方案、参考资料、芯片手册或附图，再按关键词缩小范围。只想知道一条测试如何验收时，选「测试标准」，查看判定标准、适用范围、审核状态和原文。遇到同名测试、同一编号下的不同功能或不同芯片后缀，先确认对象。

## Agent 如何核对一条规范

用 [统一查询](QUERY.md) 的 HTTP 或 MCP 入口。全部例子都使用 `POST /api/v1/search` 或工具 `search`。

| 任务 | 查询参数 |
|---|---|
| 查交接流程 | `{"q":"产测固件如何命名","collections":["embedded-handbook"],"filters":{"role":"procedure"},"retrieval":"local"}` |
| 查一条已确认的判定标准 | `{"q":"触摸屏四角","criteria":{"status":"confirmed"},"context_chars":800}` |
| 列重点测试项 | `{"criteria":{"important":true},"limit":100}` |
| 核对某颗芯片的手册状态 | `{"q":"BMI270","collections":["embedded-handbook"],"filters":{"role":"chip"}}` |
| 查看文档数、条款数与可用分类 | `{"mode":"catalog","collections":["embedded-handbook"]}` |

- 审核状态沿用原站测试分类的标记。`confirmed` 表示已确认，`review` 表示待确认，`unreviewed` 表示待核对。后两种必须提示复核。重点标记属于单条测试项，`false` 只取非重点，省略时不限制。条件冲突时不能自行改查相反条件。
- 数值筛选核对同一段中的明确数值和单位。例如 `5 ms` 可匹配 `0.005 秒`，不会用另一条测试的电压、时间或重点标记拼接成结论。请按原文判断上下限、工作模式、误差和适用版本。检索结果不能证明某台产品已经通过测试。
- 如果 `outcome="ambiguous"`，将 `clarification` 中的问题转给用户，补全型号、硬件版次、测试来源或交付阶段再查。即使有候选条款，也不能直接拿第一条作答。遇到 `insufficient_evidence` 应说明缺少什么依据。
- `criteria={}` 表示限定测试条款，保留全部状态。它只用于当前正文查询。指定集合时只填 `embedded-handbook`。不要和文件、规格事实或历史回读混用。返回的 `total` 可能大于所取条数。按 `catalog.facets.family` 分组，把具体值传给 `filters.family`，核对各组总数。跨组汇总前检查目录和索引版本。
- 查看每条 `results[].citation` 中的 `doc_id`、`revision`、`asset_id`、`sha256`、`line_start` 与 `line_end`，连同 `handbook.test_id`、`handbook.status`、`handbook.important` 引用。条款顺序和简称都可能重复或变化。使用 `context_chars` 或按引用[回读原文](AGENT-SETUP.md)，别把相邻条款当成该项的条件。
- 芯片记录里的 `handbook.manuals` 说明待补、型号不符、待复核或复用情况。只有看到 `handbook.attachments` 的具体绑定才可按授权取件。复用手册时保留目标集合和原件身份，`alias=true` 表示原站导出文件与库中原件字节不同。下载后检查目标摘要。附图若标为截断，请核对完整操作步骤。
- `distribution_notice=intranet_only` 仅供内部查阅。`media.method=restricted` 不提供正文。只有当前文件明确声明 `pdf_preview`，才可按[物理页](PDF-PREVIEWS.md)取图。特定条款、附件信息和内部原文不发送给外部模型。请在处理内部问题时明确指定本地检索，不把答案、图片或凭据转发到外部。

## 核对两个操作和数值条件

一个接口可能给主板供电，也可能由主板向外设供电。问句可以同时列出两个方向。

```json
{"q":"Grove 两个供电方向分别怎么验","criteria":{},"limit":5,"retrieval":"local"}
```

1. 先看 `outcome`。如果问题缺少方向、装配状态、制造阶段或测试分类，按 `clarification` 补充信息。候选条款只供辨别范围。
2. 两个方向分开引证。对每个操作逐一核对对象、前提、动作、通过条件和审核状态。同样，插拔检测和反复插拔、锁止检查和寿命后检查也可能需要两处证据。若一条结果容纳不下，增加 `limit` 或分别查询。
3. 数值前先找字段。输入和输出、充电和放电、读取和写入、峰值和平均值都可能给出不同数值。比如 `0.25 A` 和 `250 mA` 等值，`1 MB/s` 和 `1 Mbit/s` 不等值。保留原文的严格或含等号边界，区分示例、建议和强制要求。
4. 若只写按项目确认书执行，引用这项要求，并说明还缺哪份确认书。不得从别的型号、相邻表格或测量工具的默认值补出门限。没有直接依据时保留 `insufficient_evidence` 或 `not_found`。

系统按见到的词和单位查找相关条款。未识别的单位、缩写、跨表条件和多重否定都需要回读核实。查询不执行验收计算，也不对实物下结论。找设备的量程、编程用法、测试报告附件或维修进度时，直接说明要找的文档和型号，不要加 `criteria`。

## 原站只有手册名称时

芯片页在「产品库候选手册」单独列出有权读取的当前文件，每个摘要只显示一次，最多五项。同名文件优先，其他文件按文件名中的完整型号查找。新文件替换旧版时会重新核对审核清单和下载权限。型号不符或待复核的原站条目不会自动关联其他文件。

在查询结果的 `handbook.catalog_matches` 中，`match="filename"` 表示文件名相同，`match="model"` 表示文件名含该型号。两者都须复核。请对照封面、完整料号、版本和适用范围，并引用候选文件自己的出处和摘要。候选不会改变原站手册的待补状态，也不会作为已核对附件提供给同步任务。若原站随后提供了文件，按下文重新比对原件。

## 管理员如何准备更新

采集和发布分开进行。以下示例从匹配服务版本的源代码目录运行。采集工作站需安装开发依赖，发布端使用服务的虚拟环境和同一套 `KB_HOME`、复核策略及来源配置。所有目录和摘要均由操作者从受控材料中指定。每一轮使用新的私有目录，原始副本、比较材料、审核文件、发布包和日志不得提交代码仓库。

```sh
umask 077
python -m kb.handbook_source --origin "$KB_HANDBOOK_ORIGIN" --output "$ACQUISITION"
```

源地址只接受私网 IPv4 的 HTTP 或 HTTPS 站点根地址。采集器只读取约定的公开路径，先核对现行目录、启用状态和字段，再生成可审阅的 `handbook.json` 和内容对象。保留命令返回的 `sha256`。若源站正在更新，等目录稳定后在新目录重复采集并核对差异。原始工作表、外部链接和归档包不作为可下载附件发布。已退出目录的历史测试项不参与检索。

在服务端执行下条命令，将输出的私有清单带回工作站。每次准备更新前重新导出，不能把此前的文件数或标题当成去重证据。

```sh
python -m ops.handbook_sync inventory > "$INVENTORY"
```

### 检查跨库重名、重复和另存版本

用离线工作站核对本次收到的 PDF 和清单中仍可用的手册。每个 `--objects` 指向受控的产品文件目录，文件按 `摘要前两位/完整摘要` 或 `完整摘要` 存放。缺少清单中的可用原件时，先补齐已获授权的副本。无需将 PDF 交给模型。

```sh
python -m ops.handbook_compare "$ACQUISITION" "$COMPARISON" \
  --acquisition "$ACQUISITION_SHA256" --inventory "$INVENTORY" \
  --objects "$PRODUCT_SNAPSHOT/media/objects" \
  --objects "$PRODUCT_SNAPSHOT/protocol-media/objects" \
  --objects "$PRODUCT_SNAPSHOT/exceptions/objects"
```

核对命令返回的两个摘要。把 `review.json` 和 `receipts.json` 留在私有目录。后续使用新的输出目录，追加 `--receipts "$PREVIOUS_RECEIPTS" --receipts-sha256 "$REVIEWED_SHA256"` 可复用已核对的指纹。仍须重新导出当前清单，校验本次采集的每份原件。渲染工具发生变化时重新计算全部指纹。

| 在 `review.json` 中查看 | 如何处理 |
| --- | --- |
| `existing_bytes` 和 `shared_bytes` | 现有手册已经包含相同字节，或多个新条目提供同一文件。优先复用原件，保留所有出处。 |
| `candidates` | 所有页的文本或打印画面逐页匹配。用两个摘要取出 `receipts.json` 中对应的记录，逐份检查文字、标注、封面版次和分发限制。空白文本层也可能相同。 |
| `unavailable_signals` | 复制或打印权限等原因使某一项无法比较。缺证据时保留待复核。 |
| `counts.repeated_xref_tail` | 旧库原件末尾重复了文件内的空闲交叉引用记录。离线检查会比对完整文件和去掉重复尾部的内存副本。原始摘要及警告留在指纹中，该记录不能用于另存版本复用审批。 |

比对工具不生成授权决定，也不上传或改动文件。页面重排、局部改字或重新扫描会使逐页匹配失败。即使没有候选，仍需按型号和版次核实。发布时会再次核对目标原件是否可用。

### 复核手册、插图和正文

1. 核对型号、修订、原件摘要、分发许可及文件自身限制。相同字节优先复用授权目录中的现行原件。多处引用同一摘要时只选一个所有者。未知摘要、换版或无法证明等效的另存版本先停下复核。标题相同不能证明内容等同。
2. 手册决定文件为 JSON 数组。每个摘要只有一条记录，字段为 `key`、`sha256`、`action`。字段取自当前采集清单。`new` 指定本次收录原件的唯一来源键，`revoke` 禁止该摘要继续作为来源或目标。`reference` 另需 `target_sha256` 和 `evidence`。后者的 `new`、`old` 分别来自 [fingerprint](../kb/manual_identity.py) 对新文件与拟复用原件的完整比对凭据。核对每个打印页、可复制正文、批注、权限和版本。证据不匹配时不建立别名。待补或型号不符的链接只能保留说明。
3. 逐图解码核对内容和尺寸，注意截断、个人信息与访问配置。图片决定文件包含 `"decision":"lan_only"` 和按 SHA-256 索引的 `images`。每条含 `sha256`、`bytes`、`size`（宽高数组）、`status="approved"`、`scope="lan_only"` 和布尔值 `truncated`。两份审核文件的摘要放在包外，独立校验。
4. 首次构建省略 `--previous`。后续更新从当前目录的 `catalog.source_rev` 取得上一版摘要。构建后人工复核将要发布的每个变更，逐行对照正文、表格、标题和附件，检查脱敏副本保留原文行号。自动筛查不能替代人工判断。

```sh
python -m ops.handbook_sync prepare "$ACQUISITION" "$BUNDLE" \
  --acquisition "$ACQUISITION_SHA256" \
  --approvals "$DECISIONS" --approval-sha256 "$DECISIONS_SHA256" \
  --images "$IMAGES" --image-sha256 "$IMAGES_SHA256" \
  --inventory "$INVENTORY" --previous "$PREVIOUS"
```

### 附加工具包的内网说明

一个静态来源页只链接一个归档包且明示该包的 SHA-256 时，可以为这个包另写工具说明。离线比对下载摘要和来源页，人工复核每节说明的出处、版本、适用范围和冲突。保留逐节复核记录。不要运行归档内的脚本，不要上传原包、原始成员、操作口令、代理指令或未填模板。

将复核过的纯文本说明放在工作站私有 JSON 文件中，在上面的准备命令追加 `--notes "$NOTES" --notes-sha256 "$NOTES_SHA256"`。两个参数必须同时给出。以下字段的值可从采集清单和离线复核记录取得。

| 字段 | 内容 |
| --- | --- |
| `format`、`decision` | 分别固定为 `handbook-notes-v1`、`lan_only` |
| `source_key`、`source_sha256` | 采集清单中对应静态来源页的键和原文 SHA-256 |
| `archive_sha256` | 来源页上列出且已比对的包摘要 |
| `notes` | 数组。每篇含稳定标识 `slug`、从 1 起的修订号 `revision` 和以一级标题开头的纯文本 `markdown` |

说明以参考资料展示，保留原页面入口和包摘要，状态统一为待复核。不得将工具的默认门限作为产品合格标准。来源页变化时先复核原包再更新，保持同一篇的标识并递增修订号。后续构建需要继续提供说明，遗漏会在预览里显示撤回。

### 发布、验证与撤回

向服务端转移已复核的发布包和手册决定文件。核对包的 `target`，保持采集原件与服务端隔离。新 PDF 逐份追加到现有审核清单，原有条目保持不变。按[复核策略](OPERATIONS.md)核对并绑定新策略。复核记录仅在同意对相应读者开放时才可标为 `approved` 或 `intranet_only`。不满足条件的文件暂不发布。先在恢复副本执行下列步骤。

```sh
python -m ops.handbook_sync preview "$BUNDLE" \
  --approvals "$DECISIONS" --approval-sha256 "$DECISIONS_SHA256"
```

检查 `target`、`previous`、`changes`、`blocked`、角色数量和依赖摘要。用审核通过的那一轮 `preview_sha256` 执行发布。目标修订、当前手册、正文凭据和已审依赖任一变化都要重新核对。若有撤回，逐条确认后才可显式增加 `--allow-withdrawals`。正文、附件、来源引用、撤回和索引任务在同一事务中提交。读取索引由工作进程随后完成。

```sh
python -m ops.handbook_sync apply "$BUNDLE" \
  --approvals "$DECISIONS" --approval-sha256 "$DECISIONS_SHA256" \
  --expect "$PREVIEW_SHA256"
python -m ops.handbook_sync preview "$BUNDLE" \
  --approvals "$DECISIONS" --approval-sha256 "$DECISIONS_SHA256"
```

再次预览应无变更。没有常驻索引进程的恢复副本可执行 `python -m kb.cli worker --once`。核对目录版本、角色数量、审核状态和条款总数，逐项回读测试条件及附件。正文未获准的 PDF 和图片不会计入可检索正文数。核对完成后按需把 `embedded-handbook` 追加到 `KB_LAN_COLLECTIONS`。仅向已授权读者开放，重启相关服务后再次以真实读者身份检查。需要原站链接时，单独在 API 环境设置 `KB_HANDBOOK_ORIGIN`。脱敏条目不返回原站直达链接。

符合[页图审核与读取条件](PDF-PREVIEWS.md#接口和限制)的嵌软手册 PDF 可预览。在有 PDF 渲染依赖的工作站将此版本附加到已核对的**纯产品**预览库。早期混合库不能作为下一次的产品基线。

```sh
python -m ops.pdf_previews handbook "$BUNDLE" "$COMBINED" \
  --target "$TARGET" --review-file "$KB_PDF_REVIEW_FILE" \
  --products "$PRODUCT_PREVIEWS" --products-sha256 "$PRODUCT_PREVIEWS_SHA256"
python -m ops.pdf_previews verify "$COMBINED/previews.json" --sha256 "$COMBINED_SHA256"
```

按[预览部署流程](PDF-PREVIEWS.md)一起切换清单和摘要，检查产品与手册两条读取路径。禁止用旧图补新修订缺失的页面。

在持有审核包的工作站上，设置读者入口 `BASE_URL` 与验证服务证书的 `KB_CA_FILE`。使用源代码中的验收工具按普通局域网读者权限核对当前版本。

```sh
python -m benchmarks.check_handbook_inventory \
  --snapshot "$BUNDLE" --target "$TARGET" --lan-readonly --qps 10 \
  --previews "$COMBINED/previews.json" --previews-sha256 "$COMBINED_SHA256"
```

工具逐项核对目录、原件摘要、可读段落及条款行号，并单独统计复用的原件与不可用的预览。预览清单须使用规范化绝对路径。省略最后两个参数时，仅校验可见预览的响应摘要、尺寸和格式。请求失败或版本变化时应保留失败记录，确认当前发布目标后完整重跑。不要把私有快照或逐条响应提交到仓库。

### 产品文档后来收录了同一原件

产品附件预览出现 `handbook_original` 时，先确定是否真的需要变更原件归属。仅重复提供下载时保留已有入口。若经审核要改由产品库管理，先把该摘要的决定改为 `handoff`，重建手册包并明确复核撤回。交接期间条目暂为待补，原件不能从该入口取用。产品侧重新预览并发布同一摘要后，再取最新清单重建手册包。引用会指向新的现行原件，仍需目标集合的独立权限。核对正文凭据、旧引用、页面预览和授权。

`handbook_reexport` 表示将要发布的文件已通过逐页比对指向另一份现行原件。先核对已审别名、原站版本与目标记录，避免把重新导出当成更新。内容有变化时重新复核，保留历史修订。回退正文也要走新的预览与审核，不能回退当前授权清单或直接覆盖数据库。
