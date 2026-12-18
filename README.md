# M5Stack 企业知识库

M5Stack 自建的中央文件库与知识检索服务。首版先让同事和 Agent **找到、确认并取得正确版本的文件**，同时能用原文证据回答产品问题。

> **v1.3 · 内部试点**　网页、HTTP 和 MCP 已提供原件登记与下载、带引用的知识检索、权限、审计和条件更新。参见[试点范围和已知限制](docs/PILOT.md)。这个公开 Git 仓库用于协作开发，企业原件存放在单独授权的文件库中。请勿在这里提交内部图纸、项目源码包、客户资料或访问凭据。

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

[放大查看架构图](docs/assets/knowledge-base-architecture.svg) · [查询与取件详图](docs/assets/query-and-retrieval.svg) · [文件未命中与多跳检索](docs/assets/multi-hop-files.svg) · [存储与检索设计](docs/ARCHITECTURE.md) · [权限示例与边界](docs/ACCESS-AND-FILES.md)

**日常协作用读写组合。** 研发在 Codex 里先读进度，带修订号更新。测试在 DSH 中按自己的权限读取已发布版本，再写回复核结果。只写配置留给无需读取业务内容的单向上报程序。

**找文件也走查询。** 查资料内容用事实表和全文索引，找原件用文件清单。Agent 可以在同一次对话里分别完成两项查询，再按选定的修订领取文件。

**第一次没搜到时沿线索继续查。** 例如“找 CoreS3 管供电的芯片手册”。先从可见规格确认电源管理芯片是 AXP2101，再用料号查手册。试点通过已授权的本地关系和原文继续查找。只有文件线索时标明尚未归档。JEV 和短文本向量的[对照试验](docs/EVALUATION.md)与在线服务分开运行。

## 同事会怎样用

| 请求 | 首版应该怎样处理 |
|---|---|
| “找一下 CoreS3 的原理图” | 按产品与资料类型查目录，返回主机原理图 PDF、版次和下载入口。底座图单独标明用途 |
| “找一下这个产品的源文件” | 若同时有 PCB 工程、结构设计和固件源码，先让用户选。明确了仓库、文件名或后缀时直接定位 |
| “列出这个产品的所有资料” | 按类型浏览原理图、设计文件、手册、源码、固件和说明。显示哪些原件已保存，哪些仅有来源线索 |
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
| [权限与文件](docs/ACCESS-AND-FILES.md) | 分集合授权、单文档写入、上传、下载、管理与审计 |
| [元数据、版本与 Rules](docs/METADATA-VERSIONS-RULES.md) | 产品和资料关系、精确过滤、修订、冲突、日报与规则 |
| [代码仓库](docs/CODE-REPO.md) | 首版按提交取源文件，后续加入符号、引用和历史检索 |
| [评估计划](docs/EVALUATION.md) · [验收样例](benchmarks/README.md) | 文件取回与问答分别评分，保留历史实验口径 |
| [待确认项](docs/OPEN-QUESTIONS.md) · [决策记录](docs/DECISION-LOG.md) · [候选方案](docs/ALTERNATIVES.md) | 默认值、采用原因与方案演进 |

## 第一版交付顺序

1. **登记原件。** 从受控目录、Git 快照和授权上传接入资料。保留原文件名、路径、摘要、来源、版本和适用对象。
2. **查找与取件。** 按 SKU、型号、文件名、后缀、目录、仓库或提交查询。支持网页目录与下载，Agent 使用 `find_files` 和 `get_original_file`。
3. **检索知识。** 先做结构化事实与 FTS5 全文检索，给出对应修订的引用。解析进度独立展示。先贯通有依据的跨库查询。小向量和 JEV 多跳经对照评测后再启用。

试点范围与可复测步骤见[运行说明](docs/OPERATIONS.md)。开发时按[验收用例](benchmarks/file-queries.json)核对文件身份、权限与可下载性，另用真实授权样本比对下载字节。不要用问答命中率代替取件成功率。

## 参与开发

先读对应的设计与待确认项。变更接口时同步更新样例和验收条件。只提交合成或有权再分发的测试材料。历史 [v0 草稿](docs/archive/ARCHITECTURE-v0.md)仅供追溯。

项目许可证待定。
