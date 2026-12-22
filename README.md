# M5Stack 企业知识库

M5Stack 自建的中央文件库与知识检索服务。用网页、HTTP、命令行或 MCP 找到正确版本的文件，核对规格并回读对应修订的原文。

> **v3.9.2 · 内部试点**　[嵌软手册与规范](docs/EMBEDDED-HANDBOOK.md) · [英日产品页](docs/PRODUCT-LANGUAGES.md) · [PDF 原页核对](docs/PDF-PREVIEWS.md) · [产品附图与 PDF](docs/PRODUCT-MEDIA.md) · [UIFlow2](docs/UIFLOW-SYNC.md) · [内网文档同步](docs/PORTAL-SYNC.md) · [产品教程同步](docs/CENTER-SYNC.md) · [试用指南](docs/PILOT.md) · [内网访问与密钥管理](docs/ACCESS-AND-FILES.md) · [检索依据](docs/RETRIEVAL-V2.md) · [接入 MCP 和 Skill](docs/AGENT-SETUP.md) · [多模态实测](docs/MULTIMODAL.md)
>
> 这个公开仓库用于协作开发。企业原件由单独授权的文件库管理。请勿在这里提交内部图纸、项目源码包、客户资料或访问凭据。

**先用一个问题试试。** 网页打开「搜索」，程序调用 `POST /api/v1/search`，Agent 调用 MCP 工具 `search`。三个入口用同一套授权和引用。

```json
{"q":"CoreS3 的 Flash 多大，再给我 K128 的原理图","limit":3}
```

查看 `results` 中的原文证据和 `files.results` 中的文件候选。内网服务和教程也可以直接提问，指定 `"collections":["internal-docs"]` 可限定来源。[统一查询示例](docs/QUERY.md#一个检索接口)

| 同一接口的常用问题 | 可以继续核对的依据 |
|---|---|
| 接口输入和输出供电分别怎么验？ | 在[测试条款](docs/EMBEDDED-HANDBOOK.md#核对两个操作和数值条件)中指定接口。分别检查方向、适用条件、审核状态和原文。 |
| 请帮我找 Unit Heart 的 MAX30100 数据手册 | 核对产品页上的料号与 `source_citation`，从 `files.results` 领取已开放的 PDF。遇到多版先选版本 |
| 列出 CoreS3 的所有资料 | `files.results` 的文件修订与来源。多页时沿用 `files.next_cursor` 续查 |
| UIFlow2 IMU.getAccel | API 声明原文。启用[同主题示例](docs/UIFLOW-SYNC.md#可选的同主题示例导航)后，还能核对源文档所列的 Python 和积木工程 |
| UIFlow2 ATOMGPSBase.get_latitude | 按[译文提示](docs/QUERY.md#uiflow2-方法和译文)回读同版英文声明 |
| U153 英文和日文产品页 | [按型号对照阅读](docs/PRODUCT-LANGUAGES.md)，可从获准的引用跳到中文产品页 |
| U153 的 I2C 时序图 | 按[来源](docs/PRODUCT-MEDIA-SUPPLEMENT.md)核对日文产品页与三页 PDF |
| GO PLUS 2 的 B2 方向默认值是什么？ | [协议表的行、表头和列](docs/QUERY.md#回读附件和示例)。将地址、默认值和权限分开读取 |
| K118 Set Print Position | [对照指令所在章节](docs/QUERY.md#查指令和寄存器)。同名功能有不同指令时，先核对原文 |
| U222 的 WS2812 颜色数据到底按 B、R、G 还是 B、G、R 写？协议前后说法一致吗？ | [对照同版协议的两处原文](docs/QUERY.md#核对控制协议中的多处说明)。有冲突时先确认固件和实际行为 |
| Module Audio 上 ES8388 的 I2C 地址是多少？ | 核对板卡规格中同时写有芯片、总线和地址的单元格 |
| FT6336U 寄存器 0x02 | 授权对照表中的不同工作模式。先确认模式，再回读原表，不据此判定板卡兼容性 |

## 打开服务之后

| 身份或任务 | 在哪里操作 |
|---|---|
| 公司内网读者 | 右上角显示「内网只读」即可浏览、检索、读正文和下载已开放的资料。不能改文件、发密钥或看受限集合 |
| 登录后只看到文件 | 点击右上角身份查看权限。个人密钥需要有对应集合的 `search` 才能查内容。点「管理」可切换管理员身份 |
| 管理员 | 用管理密钥访问 `/#keys` 创建、轮换或撤销访问密钥。在 `/#retrieval` 查看模型、标题索引和 UTC 当日用量 |
| 查内部服务和使用指南 | 访问 `/#center`，选择内部文档，按工具、任务或栏目查找，点「读正文」核对完整步骤 |
| 核对设计流程和测试规范 | 访问 [嵌软手册](docs/EMBEDDED-HANDBOOK.md) 的 `/#handbook` 入口。按分类、审核状态和重点标记筛选，点开条款核对判定标准、原文行和适用范围 |
| 查产品教程 | 访问 `/#tutorials`，按语言、用途和栏目查驱动、通信协议和示例 |
| 对照英文和日文产品页 | 访问 `/#languages`，选择语言和系列。可用型号、原文关键词或完整文件路径定位 |
| 接入 Agent | 访问 `/#agents` 检查当前工具、下载 Skill 和查看客户端配置。只读工具可独立找原件、读正文、查规格和检索知识 |

内网文档、公开产品教程、英日产品页和中文产品规格分别由固定的 Git 提交发布。`search` 传 `{"mode":"catalog","collections":["internal-docs"]}` 可以核对当前内网快照。改为 `docs-center` 可查看公开产品教程快照。英日产品页用 `product-languages`。三个集合都在本地检索。参见[内网更新流程](docs/PORTAL-SYNC.md)、[产品教程更新流程](docs/CENTER-SYNC.md)和[复验方法](benchmarks/README.md#内部文档复验)。

内网免登录和外部模型均需部署者明确启用。试点允许产品文档与 UIFlow2 文档使用语义检索。自动模式可能向模型提供方发送问题和获准的公开候选原文。涉及非公开信息时，在提交前选择「仅本地」。

[![内网读者查看 CoreS3 的 Flash 规格、标题与正文覆盖率、模型匹配和原文出处。](docs/assets/guest-search.png)](docs/PILOT.md)

## 开发环境

[同时查规格和找文件](docs/QUERY.md) · [按 SHA-256 领取原件](docs/FETCH.md) · [部署、导入与回归步骤](docs/OPERATIONS.md) · [发布和查询规则](docs/RULES.md)

使用 Python 3.12 和 uv，在项目根目录运行。引导凭据保存在受限文件中，只在首次初始化时签发。请将文件存放在仓库外。

```sh
uv sync --frozen
uv run pytest
uv run python ops/smoke_auth.py
uv run kb init --output "$HOME/.m5kb-bootstrap"
uv run kb serve
# 另开终端，使用相同的 KB_HOME
uv run kb worker
```

默认状态目录为 `.kb/`，可通过 `KB_HOME` 指定。健康检查为 `GET /healthz`。引导身份只负责管理，使用 `POST /api/v1/admin/keys` 按集合单独授权。详见[授权示例](docs/ACCESS-AND-FILES.md)。

## 存储、检索与权限

[![M5Stack 企业知识库首版架构。原件先登记，文件按清单取回，知识从事实表和全文索引检索。右侧列出六种授权示例。](docs/assets/knowledge-base-architecture.png)](docs/assets/knowledge-base-architecture.svg)

[v2 访问与模型边界图，下载后可离线打开](docs/assets/access-and-retrieval.html) · [放大查看架构图](docs/assets/knowledge-base-architecture.svg) · [查询与取件详图](docs/assets/query-and-retrieval.svg) · [文件未命中与多跳检索](docs/assets/multi-hop-files.svg) · [存储与检索设计](docs/ARCHITECTURE.md) · [权限示例与边界](docs/ACCESS-AND-FILES.md)

**日常协作用读写组合。** 研发在 Codex 里先读进度，带修订号更新。测试在 DSH 中按自己的权限读取已发布版本，再写回复核结果。只写配置留给无需读取业务内容的单向上报程序。

**同一次查询也能找文件。** 服务按问题检查事实表、全文索引或文件清单，逐项核对权限。Agent 确认型号、修订和摘要后再领取原件。

**第一次没搜到时沿线索继续查。** 例如“找 CoreS3 管供电的芯片手册”。先从可见规格确认电源管理芯片是 AXP2101，再用料号查手册。试点通过已授权的本地关系和原文继续查找。只有文件线索时标明尚未归档。文件查询和原件领取始终在本地执行。

**查知识时展开「检索依据」。** 标题与正文分别显示命中词比例和可用的 BM25 贡献。短标题向量参与候选排序，JEV 核对公开证据，原文、版次和行号保留在结果中。参见[检索流程与实测](docs/EVALUATION.md)。

## 同事会怎样用

| 请求 | 服务如何处理 |
|---|---|
| “找一下 CoreS3 的原理图” | 先确认型号和硬件版次，再给出主机图。底座和扩展板单独标明用途 |
| “列出 CM4Stack 产品相册中的原图” | 按产品页的引用顺序给出原图，标明联合型号页和单一 SKU 来源 |
| “在 SH1107Datasheet.pdf 中哪页能找到 Ordering Information？” | 命中时给出物理页码，回读固定版本时保留页码 |
| “下载 UIFlow2 示例 gps_core2_example.m5f2 原件” | 直接定位积木工程。需要 Python 文件时明确给出 `.py` |
| “知识库的 Agent 怎么连接” | 查内网文档中心中的接入说明，按当前身份区分可用工具 |
| “找一下这个产品的源文件” | 若同时有 PCB 工程、结构设计和固件源码，先让用户选。明确了仓库、文件名或后缀时直接定位 |
| “列出 CoreS3 的所有资料” | 按类型浏览原理图、设计文件、手册、源码、固件和说明。显示哪些原件已保存，哪些仅有来源线索 |
| “CoreS3 的 Flash 有多大？” | 查规格与原文，附产品型号、文档修订和行号。资料缺失或冲突时说明依据 |
| “电源管理芯片是什么？手册也给我” | 先查芯片料号，再找对应手册。知识片段和原件分别授权 |

网页、HTTP 与 MCP 共用身份、权限和版本规则。**直接查目录和下载不依赖 OCR、全文索引或大模型**。产品页提到某个文件，不代表已收录该原件。文件名相似也不能代替型号与版本匹配。

## 从哪里开始

| 文档 | 用途 |
|---|---|
| [试点说明](docs/PILOT.md) | 可查资料与示例、实际验收结果、限制和上线前的待办 |
| [中央文件库](docs/FILE-CATALOG.md) | 文件类别、目录浏览、找原理图与源文件、澄清、取件接口和原件状态 |
| [开发计划](docs/ROADMAP.md) | 前 10 个工作日的交付、六周试点计划与验收条件 |
| [总架构](docs/ARCHITECTURE.md) | 来源、原件、目录发布、检索与可选模型的边界 |
| [同步前检查来源](docs/SOURCE-STATUS.md) | 按各自的已发布修订，找出内部文档、产品、附件、译文、教程和 UIFlow2 的待复核变动 |
| [权限与文件](docs/ACCESS-AND-FILES.md) | 分集合授权、单文档写入、上传、下载、管理与审计 |
| [元数据、版本与 Rules](docs/METADATA-VERSIONS-RULES.md) | 产品和资料关系、精确过滤、修订、冲突、日报与规则 |
| [代码仓库](docs/CODE-REPO.md) | 首版按提交取源文件，后续加入符号、引用和历史检索 |
| [评估计划](docs/EVALUATION.md) · [验收样例](benchmarks/README.md) | 文件取回与问答分别评分，保留历史实验口径 |
| [待确认项](docs/OPEN-QUESTIONS.md) · [决策记录](docs/DECISION-LOG.md) · [候选方案](docs/ALTERNATIVES.md) | 默认值、采用原因与方案演进 |

## 三条可以独立验收的路径

1. **登记原件。** 从受控目录、Git 快照和授权上传接入资料。保留原文件名、路径、摘要、来源、版本和适用对象。
2. **查找与取件。** 按 SKU、型号、文件名、后缀、目录、仓库或提交查询。支持网页目录与下载，Agent 使用 `find_files` 和 `get_original_file`。
3. **检索知识。** 先做结构化事实与 FTS5 全文检索，给出对应修订的引用。解析进度独立展示。对已获准的公开资料，可再用 `gemini-embedding-2` 比较短标题并由 `jev-latest` 核对来源。模型超时或不可用时回到本地结果并标注降级。

试点范围与可复测步骤见[运行说明](docs/OPERATIONS.md)。开发时按[验收用例](benchmarks/file-queries.json)核对文件身份、权限与可下载性，另用真实授权样本比对下载字节。不要用问答命中率代替取件成功率。

## 参与开发

先读对应的设计与待确认项。变更接口时同步更新样例和验收条件。只提交合成或有权再分发的测试材料。历史 [v0 草稿](docs/archive/ARCHITECTURE-v0.md)仅供追溯。

项目许可证待定。
