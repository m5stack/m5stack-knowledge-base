# 一次查询取证和找文件

`kb query`、网页「搜索」和 MCP 都能用一句话查规格、读指南或定位文件。服务逐项鉴权。领取文件需要单独选择原件并校验摘要。

## 一个检索接口

HTTP 调用 `POST /api/v1/search`，MCP 调用 `search`，两者共用查询参数。先发 `q` 就可以。内网读者通过已开放的 HTTPS 地址直连，个人身份按[接入指南](AGENT-SETUP.md)配置。

Agent 的 stdio 接入默认先返回 3 项，长正文按 1,600 字符分段。MCP 可在工具参数顶层加 `"detail":"full"` 恢复完整结果和原始默认页长。普通 HTTP 查询无需此参数。翻页、回读及省略标记见[接入指南](AGENT-SETUP.md)。

| 目标 | 请求示例 |
|---|---|
| 查规格和说明 | `{"q":"CoreS3 的 Flash 多大"}` |
| 查内部教程，顺便取上下文 | `{"q":"如何申请 API Key","collections":["internal-docs"],"context_chars":2400,"retrieval":"local"}` |
| 查看内网快照、收录数及分类 | `{"mode":"catalog","collections":["internal-docs"]}` |
| [查流程与规范](EMBEDDED-HANDBOOK.md) | `{"q":"产测固件如何命名","collections":["embedded-handbook"],"filters":{"role":"procedure"},"retrieval":"local"}` |
| 查看已确认的测试条款 | `{"q":"触摸屏四角","criteria":{"status":"confirmed"},"context_chars":800}` |
| 列出非重点项 | `{"criteria":{"important":false},"limit":100}` |
| 从头浏览内部文档 | `{"collections":["internal-docs"],"filters":{"source":"internal-docs"},"limit":100}` |
| 查公开产品教程 | `{"q":"CoreS3 Arduino 快速上手","collections":["docs-center"],"filters":{"locale":"zh_CN"}}` |
| 核对[英日产品页](PRODUCT-LANGUAGES.md) | `{"q":"U153 英文和日文产品页"}` |
| 查英文产品页印出的 Flash 字段 | `{"q":"K128 Flash","collections":["product-languages"],"filters":{"locale":"en"}}` |
| 找产品页引用的芯片手册 | `{"q":"请帮我找 Unit Heart 的 MAX30100 数据手册","limit":5}` |
| 找图纸 | `{"q":"K128 原理图"}` |
| 列相册 | `{"q":"列出 CM4Stack 产品相册中的原图","selection":"list"}` |
| 定位 PDF 物理页 | `{"q":"在 SH1107Datasheet.pdf 中哪页能找到 Ordering Information？"}` |
| 按文件名找 PDF | `{"q":"下载 SIM7020 Series_AT Command Manual_V1.05.pdf 原件"}` |
| 查通信协议 | `{"q":"根据 Module 4EncoderMotor 的 I2C 控制协议，从机地址是多少？"}` |
| [查同名指令](#查指令和寄存器) | `{"q":"K118 Set Print Position","limit":1}` |
| [对照协议中的多处说明](#核对控制协议中的多处说明) | `{"q":"U205 主动上报的按键事件里 Status 为 1 是什么动作，主机要回一帧吗？","limit":5}` |
| [查随盒配件](#查随盒配件和板上芯片) | `{"q":"Unit 8Servos 随盒的 Grove 线有多长？"}` |
| 查芯片寄存器 | `{"q":"FT6336U 普通模式 0x02","collections":["component-notes"]}` |
| 查 UIFlow2 方法 | `{"q":"UIFlow2 IMU.getAccel","collections":["uiflow2-docs"]}` |
| 查参数声明 | `{"q":"UIFlow2 ByteButtonUnit.set_led_brightness 的 brightness 取值范围是多少？","retrieval":"local"}` |
| 取 Python 示例或积木工程 | `{"q":"下载 UIFlow2 示例 cores3_digi_clock_example.py 原件"}` 或 `{"q":"下载 UIFlow2 示例 gps_core2_example.m5f2 原件"}` |
| 同时查内容和文件 | `{"q":"CoreS3 的 Flash 多大，再给我 K128 的原理图"}` |
| 分别限定两个目标 | `{"q":"CoreS3 Flash","collections":["products-docs"],"files":{"q":"K128 原理图","collections":["schematics"]}}` |

- 正文和规格看 `outcome`、`results` 与 `citation`。文件看 `files.outcome`、`files.total` 和 `files.results`。只找文件时，顶层 `results` 为空。仅看顶层条数会漏掉文件。只取目录时看 `catalog`。
- `context_chars` 取 1 到 4000，为前三条结果中有正文授权的条目附上 `context`，最多向前取 8 行。需要更多时，从同一条引用复制三个标识，继续调用 `search`。例如 `{"read":{"doc_id":"DOC_ID","revision":1,"asset_id":"ASSET_ID","line":15,"before":8,"limit":2400}}`。将示例修订、标识和行号换成实际引用，查看 `read.text`。按 `next_offset` 继续读取时用 `offset` 代替 `line`，去掉 `before`。
- 自动判断不合适时，`mode` 可选 `search` 强制查内容、`facts` 限定规格或 `files` 限定原件。文件列举加 `selection="list"`，嵌套查询用 `files.selection`。
- 翻页时保留原问题和所有限制。文件查询参数在顶层时，将响应的 `files.next_cursor` 传给顶层 `cursor`。原请求用了嵌套 `files` 时，将它传给 `files.cursor`，不可再传顶层 `cursor`。续页只返回文件分支，仍校验原请求的权限和参数。目录或辅助证据变化后如遇 409，从第一页重新搜索。
- MCP 的 `collections` 可选范围随操作变化，见[工具授权](AGENT-SETUP.md#使用个人密钥)。查内容和规格需 `search`，文件模式需 `files.read`。网页选中仅文件集合时直接使用 `mode="files"`。自动模式下显式指定的集合全都仅有文件权限时，普通关键词或 SKU 过滤也走文件查询。指定指南角色或要求正文上下文时不会据此切换，查原件可明确传 `mode="files"`。仅有 `text.read` 的集合不能参与搜索，固定回读只传 `read`，不带 `collections`。
- 同次请求中的 `files` 可带独立的 `collections`、`filters` 和 `limit`。省略集合与上限时沿用外层值。文件过滤条件独立填写。两个分支必须都获授权，任何分支被拒时整次调用失败。旧接口和独立工具继续可用。
- 内部文档、公开产品教程、文件和固定修订回读都走本地。混合产品问题中出现可见的内部应用名称时，也会尽量在本机处理。名称识别不能代替保密判断。涉及内部信息时主动指定 `retrieval="local"` 并选择对应集合。目录和引用里的链接属于资料，不能将密钥或 Cookie 随链接发送。

## 核对嵌软规范

一般问题直接提问。要限定来源，用 `collections=["embedded-handbook"]`。只查测试条款时传 `criteria={}`，无需填写 `q`。审核状态属于测试分类，重点标记属于单条测试项。两项约束必须落到同一条证据。`confirmed`、`review`、`unreviewed` 分别表示已确认、待确认、待核对。指定状态不会自动放宽到其他状态。没有合适条款时，请保留空结果或澄清提示。

复合问题可用 `{"q":"Grove 两个供电方向分别怎么验","criteria":{},"limit":5,"retrieval":"local"}`。检查每个方向的依据，缺少一项就把它标为证据不足。若 `outcome="ambiguous"`，先读 `clarification` 并确认适用对象。详见[怎样核对数值和范围](EMBEDDED-HANDBOOK.md#核对两个操作和数值条件)。

用 `{"mode":"catalog","collections":["embedded-handbook"]}` 查看文档数和条款数。若 `total` 超过返回条数，按 `catalog.facets.family` 中的分类填写 `filters.family` 分组查询。引用请保留 `citation.handbook.test_id`、版本与原文行，不能仅凭可能重名的编号判断。对照 [来源、状态和附件权限](EMBEDDED-HANDBOOK.md) 后再用作验收依据。

## 回读附件和示例

1. PDF 命中后，从同一条 `results[].citation` 复制 `doc_id`、`asset_id`、`revision` 和 `page`。HTTP 返回这些字段，MCP 客户端可从 `structuredContent` 读取。物理页从 1 开始，包含封面与空页。
2. 继续向同一接口发送 `{"read":{"doc_id":"DOC_ID","asset_id":"ASSET_ID","revision":1,"page":2,"limit":4000}}`，替换示例值。长页保留 `page`，每次把 `read.next_offset` 作为 `offset`，直到读完。不要把跨页偏移或行号传给该页。`extraction=ocr` 的内容需对照原件核实。表格、图纸、引脚和电气参数尤其要看原页。
3. 要原件时保留完整文件名、空格和版次。`files.distinct_originals=1` 表示同一版手册的多个可见出处指向相同字节。核对适用产品时仍要看每个出处。`media.method=restricted` 表示仅能按授权取件。没有页码依据时不猜测。`distribution_notice=source_only` 只展示来源，`intranet_only` 只供公司内部查阅，勿转发给外部模型。
4. 产品页、协议、附图和 PDF 独立更新。用 `source_citation` 或 `source_citations` 回读对应产品页，不能把共用附件当作兼容性证明。`product-images` 提供图片及其用途，检索依赖标题、说明和绑定关系。没有按像素推断产品型号。
5. UIFlow2 编程接口、Python 示例、积木工程在 `uiflow2-docs`，操作教程在 `docs-center`。同名示例应补全路径。下载后核对摘要及许可。能定位某份示例只证明该修订收录了它，运行效果还需按设备环境另验。

搜索结果和单页回读可能带有 `pdf_block`。其中 `kind` 区分段落、表格、代码和图注，`heading` 为本页可核实的章节路径，`header` 为表头。起止行号使用全文行号，仅指这个块。原始引文有时跨越几个块，引用时仍按 `citation` 和 `snippet` 标注。没有可靠标题时相应字段留空或省略。

问某个词在哪页时，可以给出完整文件名并把词放在引号内。若常规检索未找到这个词，且原页图有经核对的文字，结果会标注 `match_scope=pdf_visual` 和 `review_required=true`。`visual_match` 来自原页图，`snippet` 仍是该页的 OCR 文字，可能缺少查询词。请打开原页核对，尤其注意读数、代码和单位。此补充仅覆盖已核对的片段。

仅在指定一份文件并询问单个带引号的词组在哪页时，精确检索和原页图核验均无结果，才会补充少量近似写法。例如查询 “Pin Description” 可能找到 “Pin Descriptions”。结果中的 `match_scope=pdf_variant`、`review_required=true` 和 `matched_text` 标明原文写法。复述时请引用实际文字，尤其要保留电路图中的完整料号，不能据此判断不同封装通用。指定页码、逐字要求、多重条件和反向提问不会触发这项补充。

查整机结构文件时可以用完整产品名加 `.stl`，例如 `{"q":"Unit 8Servos.stl","retrieval":"local"}`。先按文件原名查找。如果没有命中，只有在完整型号相符、将空格换成下划线后与结构原件的文件名一致时，才返回 `Unit_8Servos.stl`。如须逐字查文件名，请用 `{"mode":"files","filters":{"filename":"Unit_8Servos.stl"}}`。同一写法不会补齐缺失的版本号或零件名。固定回读时只传 `read`。

结构文件可按产品名或 SKU 查找。例如 `{"q":"U031-B 底壳 STL"}`、`{"q":"K036-B 夹爪的左臂结构文件"}`。型号确定后，底壳、中框、侧键和左右臂等部件名称可以匹配英文文件名。请按完整型号查询，不能用旧版 SKU 代替新版。一个产品分成多个零件时，先用 `selection="list"` 查看清单，再用完整文件名查具体部件。`shared_design_bytes=true` 说明同一设计集合的另一条现行记录具有相同的文件摘要。仍须保留各自的 `asset_id`、修订、产品页和许可，不能据此判断零件通用性、尺寸公差或适配版本。

芯片对照表单独放在 `component-notes`。例如 `{"q":"FT6336U 寄存器 0x02"}` 可能有不止一个工作模式，`outcome=ambiguous` 时请按模式区分。已知符号时，可查 `{"q":"工厂模式 Work_Mode","collections":["component-notes"]}`。这里的摘录保留 `review_required=true`，要核对表头、模式和原表位置，不能作为板卡工作电压、型号兼容或写入步骤的证据。若原始链接名和工作簿文件名存在差异，按说明保留两种拼写，不自动互换。协议原文仍查 `product-protocols`。

核对寄存器时，把工作模式、符号、地址和默认值写在同一子句中。裸写的十六进制数按地址匹配，十进制地址请写明“地址”或 `address`，例如 `地址 2` 或 `address should equal 2`。用“默认值”“复位值”或 `default value` 指定默认值，按同一行的默认值列核对。数值支持十进制整数（最多 10 位）和带 `0x` 前缀的十六进制整数（最多 8 位），正负号紧贴数字。`1`、`+1` 和 `+0x01` 等值，`-1` 不会转换为无符号字节。只接受完整的整数赋值。可以在整数后用括号标明对应的进制，也可以加确认语，例如“地址 2，默认值应为 1（十进制），请问对吗？”。无法解析的地址条件、算式或缺少操作数的写法（如 `默认值应为 1+`、`默认值应为 1/`）不会按数值前缀命中。查询多个符号时可用“和”或 `and` 分隔，分别写出各自的数值条件，工作模式可沿用上一子句。寄存器对照表只提供 `search` 摘录，`facts` 不返回寄存器行。

查通信协议时可以直接问 `{"q":"GO PLUS 2 的 B2 方向默认值是什么？"}`。在当前 M025-B 的 I2C 协议中，第 71 行表头与第 77 行数据对应。`table_cell.selector` 的第 3 列是 B2 地址 `0x81`，`table_cell` 的第 6 列才是方向默认值 `0（输出）`。`citation.header_line`、`citation.line_start` 和 `citation.column` 都从 1 开始计数。HTTP、MCP 和 `kb query` 保留表头 `table_header` 与完整行 `snippet`，可按文档、修订和原件 ID 回读。只在同一修订里仅有一个匹配行和列时提供选中值。缺少通道、存在多条定义或值未指定时，请补充引脚、寄存器名或地址，不能把空白作零处理。

若同步时启用了[示例导航](UIFLOW-SYNC.md#可选的同主题示例导航)，HTTP 和 MCP 的 `search` 首条 UIFlow2 API 结果可能带有 `results[0].topic_examples`。`scope=topic_only` 仅表示该主题的原始 RST 引用了这些示例，不能据此推断某个方法的用法。`source.commit`、`source.sha256` 与 `items[].rst_line` 标识 RST 依据，和 API 引用行分开核对。当前读者须有该集合的 `files.read` 权限。隐藏路径时仍提供文件名和版本，单次最多四个文件。按 `items[].asset_id` 回读文件详情，核对修订和 `sha256` 后取件。完整路径仅随允许展示路径的检索结果返回。`kb query` 保留身份、文件名、摘要、引用行和版本，省略下载链接及目录。网页点「同主题示例」里的文件名会重新核对版本。缺少导航时仍可按文件名查询。

### 查指令和寄存器

把型号或 SKU 和原文里的名称放在同一个问题里。查表时可以加上“指令”“寄存器”、总线或小节名，方便区分同名功能。HTTP、MCP 都只需调用一次 `search`。查文件时沿用 `mode="files"` 或 `selection="list"`。

| 问题 | 需要核对的原文 |
|---|---|
| `K118 Set Print Position` | 同版 UART 协议的 Setting 和 Print 章节写了不同指令。即使只取一条，也要看 `outcome` 和 `clarification` |
| `K118 的 Print 组里，Set Print Position X mm 为什么和二维码有关？` | 指定章节只限定出处。若带 `check_printer_commands`，仍须核对参数及厂商说明 |
| `M144 寄存器 LED2_R` | 表头横排多组地址和字段。核对相邻的一组，保留 `table_cell.selector.column` 和 `citation.column` |
| `U129 的 AT+MQKEEP 心跳间隔能设多少秒？` | 对照设置行的单位、范围和应答。查询行的含义另行核对 |
| `A133-B 的图像读请求码和回复码分别是什么？` | 在同一小节核对两个码的方向，保留 SKU 后缀 |

把 `citation` 里的 `doc_id`、`asset_id`、`revision` 和 `line_start` 对应传给 `read` 的同名字段及 `line`。需要比对多处说明时，逐处回读。查到控制码只能证明这版资料如何记载，不能据此断言设备实际行为或直接下发命令。

### 核对控制协议中的多处说明

把型号、具体操作和要确认的条件一起发给 `search`，例如 `{"q":"只看 Chain ToF 的协议，0x52 的应答应该按测量模式还是测量时间解析，能确定吗？","limit":5,"retrieval":"local"}`。服务会在获准读取的现行协议中查找有关段落。网页、HTTP 和 MCP 都可这样问。

看到 `protocol_review` 时，先检查顶层 `outcome`，再读引用。按同一型号、总线和修订分组，结合小节、表头和行号核验。这里的 `passage` 带 `review_required=true`，分数只表示相关程度。查询明确的表格单元格仍可使用上一节的写法。

| 返回状态 | 示例和处理方式 |
|---|---|
| `found` | `U205 主动上报的按键事件里 Status 为 1 是什么动作，主机要回一帧吗？` 分别核对事件状态和应答要求，区分主动上报和轮询 |
| `ambiguous` | `8Servos2 上想一次读取多路 ADC，主机应该发哪个命令？` 先确认产品全名、版本和接口，不能拼接不同设备的参数 |
| `conflict` | 上述 Chain ToF 问题需要对照返回参数名和应答帧。`U222 的 WS2812 颜色数据到底按 B、R、G 还是 B、G、R 写？协议前后说法一致吗？` 需要同时引用颜色顺序的两处说明 |
| `insufficient_evidence` | `M5IOE1 的 0x2C 上电默认值是多少？我想按这个数检查初始化结果。` 检查是否落在保留区。部分设备需要读回当前版本、极性或配置 |

冲突和依据不足也可能返回原文。请保留 `clarification`，不要直接采用首条内容。限制为一条时可能只显示其中一处，可增加 `limit` 后重查。当前能识别部分颜色顺序、应答字段、读写权限及时间范围的矛盾，其他差异仍需人工核对。文档无法证明某台设备的实际状态。


### 查随盒配件和板上芯片

用完整名称问随盒配件，例如 `BugC2 包装里一共配了几个硅胶脚垫？`。只看同一版清单里明确写出的数量或长度。多个套装混排、同一物品重复列出或只有通用线材描述时，需要先确认版本和附件名。

问板上某颗芯片的地址时，同时给出板名、料号和总线，例如 `Module Audio 上 ES8388 的 I2C 地址是多少？`。请检查所引规格行能否同时证明这三项。芯片手册的可选地址需要结合板卡资料才能确定。

英日文产品页支持用中文提问，例如 `K118 英文产品页里的 Printing speed 是多少？`。字段名与其他产品名重合时，可以用引号标出完整字段，如 `Unit 8Servos 日文产品页的「電流取得 IC」写的是什么？`。引用译文时保留复核提示。

### UIFlow2 方法和译文

开发者可直接输入 `UIFlow2 IMU 怎么读取加速度`。如果知道 API 名称，用 `UIFlow2 IMU.getAccel`。问题涉及同名硬件、示例和 API 时可限定 `"collections":["uiflow2-docs"]`。限定组件名、操作方向、版本或引脚后仍缺证时，请核实型号、库版本和方法拼写。

需要核对参数范围时，用 `类名.方法名` 和参数名提问，省略括号与调用示例。例如 `UIFlow2 ByteButtonUnit.set_led_brightness 的 brightness 取值范围是多少？`。把 `brightness` 换成 `num` 可另查 LED 序号。核对返回的参数行、单位和版本。未识别的参数、互相矛盾的声明或缺少明确范围时，可能没有结果。不要从相邻参数、示例值或默认值推算边界。文档声明不能证明设备运行时会自动限制数值。

只记得类名时也可以问“UIFlow2 ByteButtonUnit 的 brightness 取值范围是多少？”。手册中的 LED 和指示灯设置都使用这个参数。出现 `outcome=ambiguous` 时，先按 `clarification` 确认具体用途。如果要控制 LED，将原问题中的 `ByteButtonUnit` 替换为 `ByteButtonUnit.set_led_brightness`，其余内容保持不变。系统仅在可读手册中能定位到唯一方法和明确范围时才会代为补全。

方法问题缺少证据时，先核对类名大小写和操作方向，保留所有硬件和版本条件。`related=true` 仅用于产品页。公开问题写明 UIFlow2、一个完整类名和单一读取或扫描操作后，若本地没找到匹配方法，启用了 JEV 的自动模式可[查找候选方法](RETRIEVAL-V2.md)。需要保留在本地的问题用 `retrieval="local"`。只有问题可公开且用户明确允许外部模型时才可另发 `retrieval="semantic"` 请求。若 `retrieval.reason=method_candidate`，请按 `citation` 回读英文声明，保留 `review_required`，原文不足时继续标注缺证。

搜索 `UIFlow2 ATOMGPSBase.get_latitude` 时，中文段落可能出现 `citation.method_notices`。每条提示含 `method`、`reason`、`line_start` 和 `line_end`，仅适用于对应修订和原文行。看到「核对英文声明」可打开英文正文。程序可从提示中的 `english` 取四个定位字段，仍然调用 `search`。

```json
{"read":{"doc_id":"DOC_ID","asset_id":"ASSET_ID","revision":1,"line":134,"limit":800}}
```

把标识和修订换成返回值，`line` 使用 `english.line_start`。确认摘要、声明、参数和返回值后再引用。缺少英文定位时不要臆测译文。[复核范围与原因](UIFLOW-SYNC.md#复核译文与方法声明)

### 取产品页上的手册

只要原件，写出产品全称、芯片完整料号和文件用途。知道型号但不知道文件名时，也可以这样问。

```json
{"q":"麻烦给我一份 Unit Heart 产品页列的 MAX30100 数据手册。","retrieval":"local","limit":5}
```

- 查看 `files.outcome`，在 `files.results` 核对 `subject`、产品和版本。用 `source_citation` 回读该产品的链接行。共享原件还可能列出 `source_citations`。同一文件出现在两个页面上，各自保留来源。
- 如果写的是 Hat Heart 和 MAX30102，两个条件都要保留。换错了某个条件且没有对应记录时，可以澄清，不能替换为近似产品。想要整机说明时写“用户手册”。查参数时直接问参数，可注明要核对的手册和页码。
- 遇到 `ambiguous`，先看 `clarification` 并确认板件或版次。即使得到了授权链接，也要保留 `review_required`、`distribution_notice` 和适用范围。[原件领取与校验](FETCH.md)

### 查操作配图、结构件和封装

| 想拿到的文件 | 发送给 `search` 的请求 | 如何核对 |
| --- | --- | --- |
| 下载模式动图 | `{"q":"CoreS3-SE 进入下载模式的动图","retrieval":"local"}` | 看 `media.reviewed_caption`，再读原文中的按键、接线顺序和指示灯说明 |
| DIP 开关图 | `{"q":"找一下 Atomic ToUnit Base 的 DIP 开关引脚图","retrieval":"local"}` | 对照来源行附近的引脚表。接线示意图和操作照片各有用途 |
| 结构件 | `{"q":"发我 Chain Joystick 的 STL 文件","retrieval":"local"}` | 原件详情里的「定位来源行」指向具体零件。「定位结构目录」可查看同一修订中的父目录 |
| 贴片封装 | `{"q":"Stamp C6LoRa 贴片 KiCad 封装","retrieval":"local"}` | 核对 `role="footprint"`、封装形式和文件后缀 |

相册序号按产品页的顺序计算。指定文件名、格式或文件 ID 只会核对该位置的图片，不会把后面的图重新排到第一张。相同图片可以被多个型号复用，不宜据此判断型号差异。动图可能只演示一部分步骤。大幅动图可下载原件查看。未收录的 EXE 请回产品页确认发布链接。

有权回读产品页时，结构文件的 `source_citation` 指向文件行。若返回 `source_references`，可从 `purpose="design_directory"` 的条目取 `citation` 回读同一版本的目录行。两者的 `doc_id`、`asset_id`、版本和摘要应一致。目录只用于核对出处。要领取其他零件，需分别查询和确认。

想看原理图时，请把具体部件、版次和文件格式写在一起。例如「请发我 Atom VoiceS3R 的主板原理图 PDF，只要 v0.4.1」和「给我 Atom VoiceS3R 的底板原理图图片」查的是不同部件。原理图预览可借助同一页、同一版、同一文件名主体的 PDF 标注区分主板和底板。若限制为只查图片，这条辅助依据就不可用。

版本、SKU 或格式也可以放在逗号后面。若约束矛盾或无法确认版本，先核对 `files.clarification`。Agent 已知精确值时可直接发 `{"q":"Atom VoiceS3R 主板原理图","filters":{"version":"v0.4.1","ext":"pdf"}}`。硬件版请用 `hardware_version`。查询时请保留完整的产品名、代次和后缀。

已知完整文件名和产品页时，可以直接问「给我某产品页上的某个文件原件」，把产品名和带扩展名的文件名填全。文件名中的型号不会替代产品页的归属。若同名文件有多个不同版本，请先核对清单再下载。

要按页面上的附件标题查接口，可试 `{"q":"请给我 Unit RollerCAN 页面上标题含 CAN 的协议 PDF","selection":"list"}`。当 `files.match_scope="attachment_label"` 时，接口名称来自该页的附件标注。产品名中的 RollerCAN 不能让 I²C 手册命中 CAN。协议区的用户手册、产品对比图等可能包含其他型号。遇到 `review_required=true`，请核对原件中的适用版本和接口。

`collections` 限定可返回的文件集合。`evidence_collections` 限定用来查找关系和返回出处的集合。例如按文件 ID 查结构件时，若只允许引用 `design-sources`，结果仍可包含结构文件，但不会附带 `products-docs` 的文件行或目录行。依赖产品页才能确认的附件可能查不到。

### 多款产品共用同一页

输入具体 SKU 时优先查明确标注该型号的文件。目录里没有单款依据、有权读产品页且能核对原文时，检索可能返回同一页上的相册、尺寸图、引脚图或使用手册。首轮 `files.outcome="ambiguous"`，不带原件链接。`files.match_scope="product_page"` 表示只查到了关联页面，`files.requested_sku` 保留所问编码，`files.resolved_filters.sku` 是页面列出的整组编码。

例如先查 `{"q":"K128 尺寸图 PDF"}`，回读候选的 `source_citation`，检查型号、图例和版本。确认需要浏览同页资料时可用同一个问题加 `"selection":"list"`。此时仍保留 `review_required=true`。需要严格筛选单款附件时，用 `filters.sku`，不要把同页结果当作该款专属图纸。多款共用整页原理图或芯片手册时，仍须核对各自的正式绑定。

## 组合提问与限制

| 一次提交的 `q` | 怎样核对 |
|---|---|
| CoreS3 有多沉？把主机原理图也给我 | 在 `results` 看产品重量和原始表格位置，在 `files.results` 确认主机、资料版次及可取状态 |
| CoreS3 的电源管理芯片是什么？手册也给我 | 查看规格的完整料号，核对 `files.evidence` 和手册候选的产品适用关系 |
| CoreS3 的原理图和 Flash 容量 | 文件也可以放在前半句。省略的型号只能从对应授权范围中识别 |
| CoreS3 的 Flash 在原理图第几页 | 此处需要 PDF 正文与 `citation.page`。只有规格或只有文件名时不能回答页码 |
| CoreS3 的主机原理图在哪里下载，产品重量是多少？ | 在 `files.results` 查主机图纸，在 `results` 核对重量的表格原文 |
| CoreS3 的主机原理图和底座原理图都给我 | 分别检查两种角色。只确认其中一类时会提示 `ambiguous`，请补充条件后再取件 |

自动拆分面向一项内容问题和一项独立的文件请求。问“如何下载”会保留操作步骤。“对照手册，工作电压是多少”只查内容。“电压是多少，再发我手册”同时查证据和文件。指定另一个型号、文件名或版本时，核对两个分支各自的范围。涉及多个产品、不同集合或限定条件时，建议显式填写 `files`。单个候选只能满足部分目标时也可能需要澄清。选取文件前务必检查 `files.outcome`。

若第二段省略型号，服务仅在该分支有权访问的目录里识别前文的产品、SKU 和硬件版次。例如“某型号 B 版的容量是多少，主机原理图也给我”。即使产品页涵盖两个 SKU，共用页面也不能证明一份只标注 A 版的图纸适用于 B 版。此时可能有规格证据，文件仍返回 `not_found`。未识别的型号后缀不能直接丢弃。明确指定不同产品的两段仍独立查询。

## 如何选择检索方式

默认 `--retrieval auto` 先试本地，需要时把问题和获准的公开证据交给模型判断。仅查本地可以选 `--retrieval local`。要检查语义候选用 `--retrieval semantic`，仍受权限与数据范围限制。展开每条内容的 `title_source`、`scores` 和 `citation` 可核对[标题生成、正文覆盖与证据边界](RETRIEVAL-V2.md)。文件查询独立进行。

`retrieval.requested` 保留调用方的选择，实际执行方式看 `retrieval.route`。例如自动识别“在知识库查询 DemoBoard”并去掉引导语后，即使原请求为 `auto` 或 `semantic`，正文检索也会返回 `route="local"` 和 `forced_local="lookup_prefix"`。CLI 接受这种强制本地响应，保留 `requested` 和 `forced_local`。若请求为 `--retrieval local` 或响应带有 `forced_local`，路由必须为 `local`，`embedding` 和 `judge` 必须均为 `false`，否则 CLI 报 `invalid_response`。

## 选择连接身份

在仓库根目录用 `uv run kb`。已安装项目 wheel 时直接用 `kb`，无需开发目录。仓库内仍兼容 `python -m ops.query`。将服务根地址写入 `BASE_URL`，例如 `https://kb.example.org`，省略 `/mcp`。使用内部 CA 时，通过 `KB_CA_FILE` 指定已核验的证书文件。客户端校验证书并拒绝重定向。

**个人密钥**沿用[原件客户端](FETCH.md)的环境设置，将个人令牌文件的位置写入 `KB_TOKEN_FILE`。请勿把令牌放在命令行参数里。未提供令牌、凭据无效或被撤销时，客户端不会自动切换到内网读者。

**公司内网免登录**需要从获准网段直接访问管理员指定的 HTTPS 地址和端口。对 `kb query`、`kb find`、`kb read` 或 `kb get` 显式加上 `--lan-readonly`。此模式忽略继承的 `KB_TOKEN_FILE`，不发送密钥或 Cookie。客户端在提交问题或取件前通过 `/api/v1/me` 确认“公司内网”只读身份。只能访问服务端开放的同步资料，内部报告和规则另需个人授权。

每条命令单独选择身份，包括管道两端。`--mcp` 可与内网选项同用。

```sh
uv run kb query --lan-readonly 'CoreS3 的 Flash 多大' --facts --collection products-docs --mcp |
  uv run kb read --lan-readonly --from-query 1 --before 2 --limit 800 --mcp

uv run kb find --lan-readonly --q 'K128 主机原理图' --collection schematics
```

确认所需型号、用途和修订后，从同一条 `available` 记录依次输入资产标识和完整 SHA-256。下面的 `--mcp` 用于核对元数据，原件字节仍从同一 HTTPS 服务下载。客户端校验长度和摘要，不覆盖已有文件。

```sh
read -r asset_id
read -r sha256
uv run kb get --lan-readonly --mcp --asset-id "$asset_id" --sha256 "$sha256" --output ./chosen.pdf
```

收到 `401`、`403` 或 `unexpected_lan_identity` 时，核对命令运行机器的直连网段、主机名、端口与开放集合。下文示例默认使用个人身份。需要免登录访问时，为每条命令加上 `--lan-readonly`。

## 提问

直接输入问题，默认调用 `search`。也可用 `--facts` 限定结构化事实。

```sh
uv run kb query 'K128 原理图'
uv run kb query 'CoreS3 的 Flash 多大，再给我 K128 的原理图'
uv run kb query '如何申请 API Key' --collection internal-docs --retrieval local
uv run kb center --internal --mcp
uv run kb center --handbook --mcp
uv run kb query '触摸屏四角' --criteria-status confirmed --retrieval local
uv run kb query --criteria --important --limit 20 --mcp
```

```sh
uv run kb query 'CoreS3 的 Flash 多大' --facts --collection products-docs
```

两个目标需要独立处理失败时，命令行可在 `--files` 后单列文件问题。此兼容用法分别发出两次请求，内容权限与原件权限可以不同。

```sh
uv run kb query 'CoreS3 的 Flash 多大' \
  --facts --collection products-docs --filters '{"product":"CoreS3"}' \
  --files '找一下 K128 的主机原理图' --file-collection schematics \
  --file-filters '{"kind":"schematic_pdf","role":"mainboard"}' --limit 5
```

加上 `--mcp` 后，两项操作都通过 MCP 调用。以下示例在两个问题中分别给出已知型号。若需要从产品文档确认芯片型号，服务端会按可用证据和授权处理手册请求。

```sh
uv run kb query 'CoreS3 用了哪颗电源管理芯片' \
  --collection products-docs \
  --files '找 CoreS3 管供电的芯片手册' --file-collection datasheets --mcp
```

- 只传一句问题时，`kb query` 从统一搜索入口识别目标，`--collection` 和 `--filters` 限定本次查询范围。需要一次调用同时取得两个结果的程序也可用 HTTP 或 MCP 的 `files` 对象。
- 显式使用命令行 `--files` 时保留原有的两次独立请求，任一侧的权限错误都不会抹掉另一侧的结果。这时 `--collection`、`--filters` 只作用于内容检索，内容需要相应集合的 `search` 权限。
- `--file-collection`、`--file-filters` 只作用于文件查询，须与 `--files` 一起使用。目标原件集合需要 `files.read`。文件追查如需辅助证据，服务端另验 `search`。内容检索的筛选范围不会自动传给该追查。
- 两类集合选项都可重复使用。过滤条件须为 JSON 对象。两侧各自最多显示 `--limit` 条，默认 5，可选 1 至 100。

## 查服务与教程

用 `kb center --internal` 查看内网文档的发布版本、栏目和索引进度。用 `kb center` 查看公开产品教程。指定 `docs-center` 可限定为产品教程，正文检索在本地完成。下例面向获准的 HTTPS 内网读者。个人密钥模式移除 `--lan-readonly`，按前文配置独立身份。

```sh
uv run kb center --lan-readonly --mcp
uv run kb query 'CoreS3 Arduino 快速上手' --lan-readonly --collection docs-center \
  --filters '{"locale":"zh_CN","family":"arduino"}' --limit 5
uv run kb query 'M5Burner MacOS' --lan-readonly --collection docs-center \
  --filters '{"locale":"multi","family":"download"}' --mcp
```

若未命中，先查 `kb center` 的实际分类，再按平台或设备名缩短问题。硬件规格可另用 `--facts --collection products-docs`。`source_url` 用于打开当前线上网站，引用固定版本时以 `asset_id` 和行号为准。`redacted=true` 表示提供脱敏副本。参阅[来源与更新规则](CENTER-SYNC.md)。

### 让 Agent 定位操作步骤

可以把下列对象直接传给 HTTP 或 MCP 的 `search`。有具体版本、工具名或操作系统时一并写明。

| 问题 | 请求示例 | 核对要点 |
|---|---|---|
| 权限不足 | `{"q":"访客没登录能创建知识库密钥吗","retrieval":"local"}` | 区分访客限制、密钥签发权限和一般登录流程 |
| 接入知识库 | `{"q":"Agent 如何回读 PDF 物理页，需要哪些字段","collections":["internal-docs"],"retrieval":"local","context_chars":2400}` | 检查 `citation` 中的修订、资产和页码，续读时保留相同页码 |
| 找历史构建 | `{"q":"M5Burner 怎么查历史版本","retrieval":"local"}` | 核对对应服务、步骤和发布方。下载或烧录需要另行选择 |
| 核对整机按钮 | `{"q":"CoreS3 如何开机和关机","retrieval":"local"}` | 回读整机操作段落。区分开机、关机、复位和程序里的按键事件 |

知道工具的完整名称时，保留原来的短横线、下划线和数字。比较两种工具时，需要能同时支持两者关系的出处。只命中导航、缺少型号或操作条件、结果带 `review_required` 时，先回读上下文再作答。不要用相似的名称、其他版次或邻近步骤补足缺失的操作参数。

## 同一产品页上的多个型号

把完整型号放进问题，保留版次、负载和单位。以下问法只需一个 `search` 请求。

| 想核对的内容 | 示例 | 怎样核实 |
|---|---|---|
| 线缆长度与数量 | `{"q":"A034-G 多长，几根"}` | 看包装清单里的同一行。长度和件数都应对应所问型号 |
| 整包重量 | `{"q":"A034-G 整包多重"}` | 清单与规格表有相同的长度和件数才可关联。单根重量不能用总重除以件数代替 |
| 两个版次的区别 | `{"q":"K128 和 K128-V1B 有什么区别"}` | 对齐表中 SKU 行和具体属性行，保留列的原始顺序 |
| 套件是否含电池 | `{"q":"C145 出厂带电池吗"}` | 对照产品提示与所问型号的包装清单。没列出某个部件不能单独证明没有 |
| 图片手册 | `{"q":"K126 使用手册"}` | 不限定格式时也能找到明确放在操作说明章节的手册。需要 PDF 可在问题里写明 |
| 对比配图 | `{"q":"CoreS3 产品对比图"}` | 回读原表，核对具体列。页面可能展示其他产品 |

`match_scope="sku"` 表示返回的证据能定位到 `matched_skus`。单一型号另有 `selected_sku`。`citation.sku` 是原文登记的 SKU，可能是整组或先登记的主型号。使用 `source_lines` 核对节选中的原始行号，表格只压缩对齐空格，省略的非空行用省略号表示。点“读正文”或把对应行号传给 `read.line` 可回读原文。多型号文章的简介可带 `page_skus`、`page_header_line` 和 `identification`，仅说明页面关联。

网页按原有顺序展示对比表，突出所问型号所在的行或列。小屏幕优先展示所问型号，可以点“显示全部型号”展开其他列。点击“查看原文节选”可对照表格文本。`match_scope="product_page"` 和 `review_required=true` 需要回读原文。不要根据多项数值的排列顺序给每个型号分配一个值。单查结构化字段时，只有同款原始单元格才能支持明确的型号结论。要同时核对清单、说明或版本记录，直接用一句话搜索。

附件的 `media.context` 可标记图片版手册 `illustrated_manual`、协议章节附件 `protocol_section`、产品对比图 `comparison`。通信协议可能仅涉及某颗芯片。检索具体型号时，对比图的文件名和历史目录都不能证明兼容性。

### 从通信协议找附件

| 需要的证据 | 传给 `search` 的请求 |
|---|---|
| 产品页上的协议正文 | `{"q":"K053 的通信协议原文"}` |
| 具体控制帧 | `{"q":"LidarBot 主控与底板 Wheels 控制的通信帧格式"}` |
| 列出全部协议引用 | `{"q":"列出 LidarBot 的通信协议附件"}` |
| 只看产品页的直链 | `{"q":"列出 K017-C 产品页通信协议章节的图片附件"}` |
| 查看独立协议页的图片 | `{"q":"列出 K033-C 的 I2C 协议页引用的图片附件"}` |
| 获取协议 Markdown | `{"q":"下载 M138-V11 的 I2C 协议 Markdown 文件"}` |

不指定总线或范围时，一次查询可以同时列出产品页和协议页的引用。选择一份时，可能需要先补充模块、总线或完整文件名。查询中保留完整 SKU 和型号后缀。`files.results[].source_citation` 定位直接引用该文件的一行。如果文件来自内嵌协议，`protocol_origin` 列出所问产品、SKU 和产品页中的协议入口。产品和协议正文都需授权，文件下载还需文件授权。相邻硬件版本可能共用同一份附件。`review_required=true` 提醒核对芯片、固件和文件版本。

同一页列出多个 SKU 时，附件上的专用型号会缩小适用范围。比较硬件时请分别查完整 SKU、总线和版本。例如，查某型号的 UART 协议 PDF 时，其他型号专用的手册不能证明这款产品的协议。查询“协议页引用的 PDF 附件”可查看该页引用的材料，其中可能包含其他硬件的参考文件。回读来源时，`--source-sku` 使用 `protocol_origin.sku` 原值，保留联合产品页中的斜线和所有型号。判断适用范围时再核对附件自己的 `sku` 和原文。

以下命令分别回读插图所在的协议页和该协议所在的产品页。第二条管道使用 `--source-sku`，客户端会向服务重新核对两层来源以及文件修订。

```sh
uv run kb query --lan-readonly 'K033-C 通信协议附件' |
  uv run kb read --lan-readonly --from-file 1 --before 3 --limit 800
uv run kb query --lan-readonly 'K033-C 通信协议附件' --mcp |
  uv run kb read --lan-readonly --from-file 1 --source-sku K033-C --before 3 --limit 800 --mcp
```

### 核对部件与尺寸

例如 `A173 底座尺寸图` 会列出候选。用 `A173 挂墙底座尺寸图` 或 `A173 积木底座尺寸图` 指定一种底座。问 `U139 继电器本体尺寸` 时，控制器图不能单独证明继电器的尺寸。

在同一检索入口试试 `K016-H2 主机尺寸`、`U188 支架尺寸图` 和 `U200 产品尺寸`。查询带屏主机或支架时保留部件名。服务保留产品原文，核对意见单独显示。遇到 `conflict`，请分别列出两个来源的标注，核实版本和测量端点后再决定加工尺寸。

在文件结果或证据的 `citation` 中查看 `dimension_note` 和 `dimension_scope`。`component_only` 仅描述指定部件，`measurement_endpoints` 提醒核对测量基准。`numeric_conflict` 表示两处数字不一致，`scope_conflict` 表示型号或部件范围有出入。`unconfirmed` 表示当前证据不足。没有这些字段也不能推断图纸和规格完全相符。

若有 `citation.dimension_drawing`，`line` 是同一篇产品页引用图纸的行，其他字段定位已核对的图纸原件。在网页上点“核对尺寸图”。Agent 可用 `asset_id` 读取详情并核对 `source_citation`，下载后核对 `sha256`。图纸链接与表格行分开引用。没有权限或图纸已变更时，不能沿用旧的核对意见。

### 核对来自其他语言产品页的附件

在同一个入口问「U153 的 I2C 时序图」或「K144 包装图」。`match_scope=timing_diagram` 的 PDF 可按物理页读图和文字。查页码可问「U153 的 I2C 时序图里 additional stop bit 在第几页」，或用「U153 时序图第 2 页」直接打开该页。总线类型必须与引用标签吻合。`match_scope=packaging_reference` 只供核对包装外观，不能用来确定当前标配。优先看核验后的文件类型，原始链接的扩展名可能有误。

有权阅读产品页时，`source_reference` 可显示引用页的语种、版本、行列和摘要。它是出处记录，不能作为 `source_citation` 传给正文回读，文件自身仍可按授权和修订取件。目录、详情、下载和原页导出的客户端会保留已核准的出处。不要把引用页的语言当作 PDF 内文语言。

### 按用途找图片

可以试试 `AtomS3 IMU 三轴方向图`、`AtomS3 下载模式动图`、`StamPLC 低电平接线图`、`A177 第十四张装配图`。序号按原文中符合条件的图片排序，和实际安装步骤编号可能不同。`media.reviewed_caption` 来自与原件摘要绑定的逐项复核。`shared_dimension_bytes=true` 说明其他产品也引用了同一张尺寸图。核对图上标注的部件和产品规格表，再报告整机尺寸。

## 看结果

教程目录中的 `held_for_review` 只计暂缓提供的来源。文件出现 `guide_review` 时，不得用标题推断操作步骤。`guide_notice` 会标记需核对的链接、版次或局部信息。遇到 `check_title`、`check_claim` 时，请查其他可靠来源。不同语言文件应逐一核对型号。

`check_uart_pins` 表示资料间的 UART 引脚方向不一致。`check_printer_commands` 提醒核对打印指令、功能名称和行距参数。两类教程只供主动查阅。相同原文的产品协议也会带打印指令提醒。查询命中协议的指令表时，即使 `limit=1`，服务也会在本版原文中查找同名异码的行，并用 `ambiguous` 提醒。

标准输出为一个 JSON 对象。查看 `content.outcome` 和 `files.outcome` 了解各自的结果。只返回文件时省略 `content`，只返回内容时省略 `files`。总数 `total` 大于返回条数时会显示 `truncated: true`，可以增大显示上限或缩小范围。即使只显示一条，也要先检查是否有冲突或歧义。

| 状态 | 如何使用 |
|---|---|
| `found` | 内容侧查看 `results` 中的数值、单位、条件或原文片段。文件侧逐条检查 `availability` |
| `insufficient_evidence` | 证据不足。部分已知数据仍可显示，`coverage` 可列出缺失的属性、产品或未完成索引的产品 |
| `conflict` | 各来源结论有冲突。逐条对照条件和引用，不能默认采用第一条 |
| `ambiguous` | 按 `clarification` 指示补充型号、工作条件、版本或用途。型号不明确时可按 `candidate_products` 列出的完整名称重查。有些候选可能缺少该属性，不能据第一页自动认定型号 |
| `not_found` | 当前允许范围内没有匹配项。若出现 `degraded: true`，本次检索可能不完整 |
| `denied` 或 `error` | 该请求被拒或失败。有数字 `status` 时可据此排查身份、范围和服务状态。另一项的结果仍会保留 |

内容检索的 `found` 表示找到了可引用的资料。结构化事实提供 `type=fact`、原始字段和值。若问题只与某行规格相关、字段对应关系仍需核对，内容检索可返回 `type=passage` 且 `review_required=true` 的摘录。先读该行的原文、条件和修订，再决定能否采用其中的数值。出现多个相关字段时先澄清。摘录不会作为结构化事实追查部件或领取文件。只想取结构化事实时使用 `--facts`。

同一单元格也可能同时列出两项读数。例如 Flash 一栏附带 PSRAM 容量时，内容检索只列一次原始单元格，保留原字段和值。若 `type=fact` 上出现 `review_required=true`，请回读原文核对第二项的含义。`structured_coverage.missing_attributes` 表示哪些字段还没有独立的结构化取值。即使 `outcome=found`，也不应把第一项的值套给第二项。

内容引用 `citation` 含集合、文档标识、资产标识和修订号。`line_start` 与 `line_end` 为从 1 开始的起止行号。表格可附 `column`，PDF 可附 `page`。文件候选中的 `reference_only` 代表尚未归档，`unavailable` 代表原件当前不可取。选定 `available` 的具体版本后，使用同一记录的 `asset_id` 与 `sha256`，按照[原件领取说明](FETCH.md)另行核验和保存。

退出码 0 表示所有请求正常返回，包括缺证、冲突、歧义和无匹配。退出码 1 表示至少一项请求失败，应分别读取标准输出中的两项状态。退出码 2 表示调用参数或本地配置错误，诊断写入标准错误。客户端省略服务端错误正文、原始请求、下载链接和来源路径。返回的证据和候选仍属于已授权资料，分享前须核对接收人的可见范围。

### 数量和使用条件

```sh
uv run kb query 'Unit CardKB 有几个键位' --collection products-docs
uv run kb query 'Unit CardKB 每通道有几个键位' --collection products-docs
uv run kb query 'AI Pyramid-Pro 麦克风' --facts --collection products-docs
uv run kb query 'AI Pyramid-Pro 有几个麦克风' --facts --collection products-docs
```

CardKB 原文写有 50 个键位，未提供每通道的键位数量。AI Pyramid-Pro 的 `ES7210` 一行能定位音频输入信息，料号里的数字不能用来推算麦克风数量。相同原则适用于待机、低温、供电电压、负载和量程等限制。只采用明确支持所问条件的原文，未写出的逐通道值不能用总数填充。

问“最多能测出多重的物体”“能测到的最大重量”或 `the heaviest weight I can measure` 时，测量动作和质量描述共同限定了所查的规格。直接问“称量范围”或 `weight range` 也只采用带质量单位的称量规格。只写“量程上限”而未指定物理量时，只有当前产品页的范围字段唯一且明确表示称量时才能据此返回称量范围。查询上限或下限会保留原文给出的完整范围。产品自重、机械承重和负载都不能作为称量量程的依据。

### 核对按键与供电状态

先给出整机的准确型号，再写明开机、关机或复位。想核对按键、长按秒数、外部供电、电池供电等条件时，把这些限制写进问题。

问“只接 USB，怎么开机”或“仅由 USB 供电时如何开机”，需要开机说明本身支持 USB 单独供电。要求同时接入电池和 USB 的说明只能用于双供电问题。只提到接口位置也不能证明它可以供电。若电池和 USB 各有一行开机说明，只引用符合条件的操作行。无法识别开机所需的供电条件时，请补充供电方式后再查。操作说明用 `search` 查询，`facts` 只查结构化规格。需要核对多项操作时，逐项检查操作步骤和相应的注意事项。

- `{"q":"CoreS3 如何开机和关机","retrieval":"local"}` 可让 Agent 在产品说明中查找操作行。对应文字可能带供电条件，回读时请保留这一行和相关说明。
- 查找整机操作和查询 UIFlow2 里的按键事件是两个任务。编程问题应同时写上开发环境和 API 名称。未找到证据时，不要改用邻近型号的按键表，也不要从电气原理图推断用户操作。

### 读功耗栏中的电流

```sh
uv run kb query 'Module ASR 在 5 V 供电时的待机电流是多少毫安' --collection products-docs
uv run kb query 'Module ASR 在 9.71 V 供电时的待机电流是多少' --collection products-docs
```

当前产品页第 63 行分开列出待机和各工作档位。第一问可引用待机时的 `DC 5V@52.14mA`，第二问没有对应电压的证据。`kb query` 在两种协议下都保留原表字段 `attribute`、字段键 `key` 和完整的 `value`。本例中 `matched_key=standby_current` 表示本次匹配的是待机电流，`matched_condition` 是选中的原文节选，`unit` 是该读数的单位。`citation.header_line` 和 `citation.line_start` 分别指向表头与该行。当整格只含所需读数时可以省略 `matched_condition`。保留原文单位，不从瓦数推算，不把电池容量当作电流。

只有普通检索已定位到一篇当前产品页且查不到直接字段时，才检查功耗栏中的具名工作或待机读数。指定 `--facts`、显式属性或历史范围时，不使用这一补充路径。状态不明、有同条件的多条读数或另设工况列时，应核对原表。

## 补充条件后重查

查规格时，所有正向指定的型号都要能识别。排除多个型号时，可用“和”“以及”或 `and` 连在一起，在整组前写“排除”“请忽略”“请跳过”或 `please skip`，也可在组末写“都不用返回”或“都不要列出来”。组末的排除指令要写到分句结束。比如“请跳过甲和乙，查丙的重量”只查丙，“甲和乙的重量，不含包装”保留两款产品。`not only … but also …` 表示同时查询。若同一型号既被指定又被排除，需要澄清后重查。

资料版本和硬件版本分别核对。例如 `资料版本要求为 2.0，HW ver. 1.0` 须同时满足两项。只支持明确的等值条件，写出的版本限制无法解析时返回空结果。也可传 `filters.version` 和 `filters.hardware_version`。

如果标签只露出型号的一部分，可以把这个情况一并写明。例如下面的第一条查询按可见产品目录列出 `Unit EXT.IO` 和 `Unit EXT.IO2`。第二条通过已确认的 SKU 选定目标。即使当前页只出现一个规格值，也要先查看 `candidate_products`。遇到跨产品线重名、未知后缀或多个无法对应的型号，建议直接补充完整名称。

```sh
uv run kb query '只能看清 EXT.IO，尾号磨掉了，I2C 地址是多少？'
uv run kb query '只能看清 EXT.IO，尾号磨掉了，I2C 地址是多少？' --filters '{"sku":"U011-B"}'
```

已导入[扩展产品页](OPERATIONS.md#产品扩容)的读者可以试用以下问题。所有判断来自当前身份可见的修订。

```sh
uv run kb query 'Unit INA226 能测到几安的电流'
uv run kb query 'Unit INA226 能测到几安的电流' --filters '{"product":"Unit INA226-1A"}'
uv run kb query 'U182 待机电流是多少' --facts
uv run kb query 'U182 在 RS-485 口 16V 供电时待机电流是多少' --facts --mcp
```

第一问有多个额定规格，先确认购买的 SKU 或完整型号。第三问的同一表格单元格包含两种供电方式。补齐工况后，`matched_condition` 显示匹配的原文节选，`value` 仍保留整个单元格。网页可在“补充问题”处继续修改，也可从已有候选中选择型号。缺少相符的接口、电压或负载时，不会跨工况拼出答案。

正文描述请用内容检索。比如定时拍照的续航需要原文同时给出频率和工作时间。不能把另一段中的联网功能附加到原有工况，也不能用电池容量替代续航。规格查询只返回表格等结构化证据。

## 缺证时手动查阅同型号原文

例如，产品页可能介绍麦克风接入方式，却没有灵敏度测量值。网页「搜索」能定位单款产品且缺证时，可以点“查看同型号相关原文”。“返回原查询”恢复原判断。查阅过程不会把摘录中的数字写回答案。

```sh
uv run kb query 'CoreS3 的麦克风灵敏度是多少'
uv run kb query 'CoreS3 的麦克风灵敏度是多少' --related
uv run kb query 'CoreS3 的麦克风灵敏度是多少' --related --mcp \
  | uv run kb read --from-query 1 --before 1 --limit 500
```

HTTP 的 `POST /api/v1/search` 和 MCP 的 `search` 使用同一个开关 `related: true`。保留问题、集合和硬筛选条件。这个模式要求有问题，不能同时指定属性、历史版本或 `--facts`。只有可见范围内唯一且已解析的当前产品页能返回片段。无法消除型号、资料或版本歧义时，先确认具体文件或 SKU。服务不会切换到其他型号或整库检索。

响应中 `related: true` 与每条 `review_required: true` 表示供人核对的原文。此时 `found` 只说明找到了段落。请核对原文、修订和工况，缺少依据时仍应回答缺证。索引降级、读取权限不足或来源改变时，不要沿用先前的结果补出数值。

## 核对图纸和扫描页

网页中从引用点「读第 N 页」，用「查看原页」和「查看文字」切换。已核对的产品 PDF 可直接保存引用页，参见[权限、摘要和页码](PDF-PREVIEWS.md)。

```sh
uv run kb query --lan-readonly --retrieval local 'SHT40 手册里的 Humidity 在第几页' |
  uv run kb read --lan-readonly --from-query 1 --page-image ./humidity.webp
```

## 从检索结果直接读原文

读正文还需要对应集合的 `text.read` 权限。以下命令选中第一条证据，从引用所在行附近开始读。两段命令都可以选择 HTTP 或追加 `--mcp`。

```sh
uv run kb query 'CoreS3 的 Flash 多大' --facts --collection products-docs |
  uv run kb read --from-query 1 --before 2 --limit 800 --mcp
```

`--from-query N` 读取标准输入中最多 4 MiB 的单个查询结果。N 从 1 开始。只接受 `content.outcome=found` 且没有降级的结果。它沿用所选证据的文档、修订、资产标识和起始行。遇到缺证、冲突或需要澄清的情况，请先查看查询结果，再明确选定单项引用。

也可以把引用的四个字段依次填入以下命令。使用明确修订可回读历史版本。若资产和修订不符，服务会拒绝回读。

```sh
read -r doc_id
read -r revision
read -r asset_id
read -r line_start
uv run kb read --doc-id "$doc_id" --revision "$revision" --asset-id "$asset_id" \
  --line "$line_start" --before 4 --limit 1000
```

行号从 1 开始。`--before` 最多向前取 20 行，前文不超过本次字符额度的一半。返回的 `offset`、`next_offset` 和 `total` 以规范化正文的 Unicode 字符计数。下一次阅读可在相同的文档、资产与修订下改用 `--offset` 传入 `next_offset`，此时省略 `--line` 和 `--before`。每次最多返回 16000 个字符。原文件字节仍按[原件领取说明](FETCH.md)单独下载。

## 隔离复验

运行 `uv run pytest -q tests/test_query_cli.py tests/test_citation_read.py tests/test_fetch_original.py tests/test_lan_cli.py`。测试创建临时库、合成资料和独立身份，通过回环服务分别运行 HTTP 与 MCP 命令，并检查授权、撤权、证据行号、冲突、歧义、原件缺失和审计记录。测试不需要现有服务的地址或令牌。
