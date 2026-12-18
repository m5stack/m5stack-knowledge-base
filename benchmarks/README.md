# 验收用例与历史基准 v1.3

[评估计划](../docs/EVALUATION.md)按 M0–M4 划分范围。运行命令见[服务回归](../docs/OPERATIONS.md)。使用独立临时服务回放文件用例，使用受控试点服务核对真实样本与证据。

## 文件目录用例

[file-queries.json](file-queries.json) 包含 3 个合成权限配置、10 个文件修订和 18 个用例，覆盖原理图、模块、设计与代码源文件、同名歧义、版本、缺失原件和权限。所有产品、路径、提交与身份均为虚构测试数据。

1. 在独立测试目录中按 `assets` 导入元数据。`asset_id` 标识一个不可变文件修订，若服务自动生成 ID，保存与样例 ID 的映射。`filename` 取路径末段，`ext` 不带点。为每个 `available` 条目准备独立测试原件并记录字节数和 SHA-256。`reference_only` 只登记引用，`unavailable` 模拟登记过的原件不可读。JSON 不含二进制或下载链接。
2. 使用 `principal` 对应的 `principals` 配置，只把 `request` 送到 [HTTP 文件检索](../docs/FILE-CATALOG.md) `POST /api/v1/files/search` 和 MCP `find_files`。先用有权限身份查询，再用受限身份复测同一请求，覆盖缓存命中。
3. `expect.status` 是 HTTP 状态。成功时比较 `outcome`、`results` 中的修订 ID 集合（`asset_ids`）和含原件链接的 ID 集合（`original_link_asset_ids`），同时逐条比对 `kind`、`availability`、路径和版本。候选不得重复。对有链接的条目实际下载，校验字节数和 SHA-256。歧义只列可见候选，缺原件时可找到目录记录但不能给原件链接。
4. 显式请求未授权集合或缺少文件权限时，HTTP 应拒绝请求且不返回文件信息。MCP 应隐藏无权限工具或返回相同权限拒绝。省略集合时只在可见范围内找，不能通过候选、总数、目录或下载暴露其他文件。记录协议、用例 ID、实际结果和差异，不留凭据与签名链接。

## 历史实验

| 材料 | 复用限制 |
|---|---|
| [主评测 13 题](queries-13.json) | 只发送原始 `query`，独立复核评分依据。`local` 含提示，部分 `expect` 与快照冲突或缺少具体值 |
| [口语 7 题](synonym-queries.json) | 全部针对 CoreS3，缺少逐题标注。需补可答性、产品版本和引用 |
| [FTS5 脚本](fts_bench.py) | 依赖既有 SAG-Wiki 数据库和固定路径，需配置本地副本。仅测重复短词的 SQLite 只读吞吐，未验证命中或端到端延迟 |

原始逐题结果未收录。不要将历史数字与新版服务的验收结果合并。
