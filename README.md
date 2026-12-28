# M5Stack 企业知识库

**v3.17.0 · 内部试点**　[试用指南](docs/PILOT.md) · [部署与恢复](docs/OPERATIONS.md) · [Agent 接入](docs/AGENT-SETUP.md) · [原理图同步](docs/SCHEMATIC-SYNC.md) · [版本变更](docs/CHANGELOG.md)

这是 M5Stack 自建的中央文件库与知识检索服务。第 1 阶段的核心系统和试点能力已完成。网页、HTTP、命令行与 MCP 共用集合授权和修订记录。公开仓库提供服务代码和验收样例，企业原件由部署方另行管理。

## 查一项规格，取一份原件

在网页「搜索」中输入下面的问题，或将这段 JSON 发给 `POST /api/v1/search` 或 MCP 工具 `search`。示例需要已收录产品页和原理图，并分别授权。

```json
{"q":"CoreS3 的 Flash 多大，再给我 K128 的原理图","retrieval":"local","limit":3}
```

- **查证据**　看 `outcome` 和 `results`，按 `citation` 的修订、行号或 PDF 物理页回读。遇到共用产品页，先核对 SKU 和表头。
- **取原件**　另看 `files.outcome` 和 `files.results`。确认主机、版次和用途后，领取 `available` 的原件并比对 SHA-256。`reference_only` 只有来源线索。直接查目录和下载无需等待正文解析或调用模型。
- **找专题**　从网页进入[嵌软手册与规范](docs/EMBEDDED-HANDBOOK.md)、[英日产品页](docs/PRODUCT-LANGUAGES.md)或[产品教程](docs/CENTER-SYNC.md)。查 [UIFlow2](docs/UIFLOW-SYNC.md) 方法时可用完整类名和方法名。

[![网页检索示例，查看 CoreS3 规格和原文出处](docs/assets/guest-search.png)](docs/QUERY.md)

## 本地快速开始

在仓库根目录使用 Python 3.11 或更高版本、uv 和支持 FTS5、JSON 的 SQLite。先安装锁定依赖，运行测试和独立的授权冒烟检查。

```sh
uv sync --frozen
uv run pytest -q
uv run python ops/smoke_auth.py
```

仅在新环境初始化一次。下面使用仓库外的独立状态目录。引导凭据写入新文件，请妥善保管。

```sh
export KB_HOME="$HOME/.m5kb-dev"
uv run kb init --output "$HOME/.m5kb-dev-bootstrap"
uv run kb serve
```

另开终端，在同一仓库根目录启动解析进程。

```sh
export KB_HOME="$HOME/.m5kb-dev"
uv run kb worker
```

打开 [本机网页](http://127.0.0.1:8000/)，用 `GET /healthz` 检查服务。未设置 `KB_HOME` 时默认使用当前目录的 `.kb/`。新库没有企业资料。按[受控来源](docs/OPERATIONS.md#受控来源)导入样本，用引导身份在「管理」中为读者单独授予检索、正文或取件权限。

## 部署与接入

- **部署者**　按[运行手册](docs/OPERATIONS.md)配置 TLS、常驻进程、同步和备份恢复。[内网免登录只读](docs/OPERATIONS.md#内网免登录只读)默认关闭。启用时同时限定 `KB_LAN_NETWORKS`、`KB_LAN_HOSTS` 和 `KB_LAN_COLLECTIONS`，只开放获准的同步集合。[写入和管理](docs/ACCESS-AND-FILES.md)需另行授权。
- **Agent 开发者**　在网页 `/#agents` 检查当前工具，按[接入指南](docs/AGENT-SETUP.md)直连 `/mcp` 或安装 Skill 和本地桥接。Agent 独立选择身份。写入前核对修订，提交结果未知时先查状态。
- **资料使用者**　外部模型默认关闭。启用后，自动检索可能把问题和获准的公开候选原文发给模型。涉及非公开信息时选择「仅本地」，并确认客户端不会另行转发结果。

## 文档索引

- 查阅与下载　[统一查询与 CLI](docs/QUERY.md) · [按摘要取件](docs/FETCH.md) · [PDF 原页](docs/PDF-PREVIEWS.md) · [检索依据与模型](docs/RETRIEVAL-V2.md)
- 维护资料　[来源预检](docs/SOURCE-STATUS.md) · [中文产品页](docs/PRODUCT-SYNC.md) · [附图、协议与 PDF](docs/PRODUCT-MEDIA.md) · [内网文档](docs/PORTAL-SYNC.md)
- 开发与验收　[架构](docs/ARCHITECTURE.md) · [规则接口](docs/RULES.md) · [验收样例](benchmarks/README.md) · [评估与历史基线](docs/EVALUATION.md) · [历史归档](docs/archive/README.md)

## 已知限制与下一阶段

- **检索质量与限制**　3.9.4 自动检索在 661 页冻结产品库上通过 232/295，双证据题严格通过 5/28。多工况问题需逐行核对。局域网快速请求 p99 低于 200 ms 的目标仍待复测。详见[六组对照与历史记录](docs/EVALUATION.md)。
- **验收范围有限**　默认环境中，真实原件、手册、结构件和封装测试需另备授权样本。多轮模型找文件尚未上线，供应商账单尚未核对完成。
- **尚未实现**　Agent、hook 或 CI 自动执行 Rules，源码符号与引用检索，图纸网络表解析，以及全库近似重复提示。保留期限、恢复目标和 SSO 仍需确认。详见[路线图](docs/ROADMAP.md)和[待确认项](docs/OPEN-QUESTIONS.md)。

## 参与开发

变更接口时同步更新样例与验收条件。只提交合成或有权再分发的测试材料，勿提交内部图纸、项目源码包、客户资料或凭据。

项目许可证待定。
