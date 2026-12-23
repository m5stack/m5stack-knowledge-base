# 按变更范围查规则

研发或 Agent 在提交前传入仓库、变更文件、动作、分支和日期。服务返回适用条款、命中路径与发布修订。若需强制执行，调用方须自行在 CI 或宿主中按稳定的 `rule_id` 接入校验程序。服务只匹配数据，不执行规则文本。

## 1. 发布与换版

持有 `admin.write` 的管理员可以向 `POST /api/v1/admin/rules` 提交一条完整的 JSON 规则。以下为合成示例。

```json
{
  "rule_id": "commit-title",
  "title": "提交标题",
  "statement": "提交标题须包含变更类型。",
  "severity": "must",
  "priority": 100,
  "scope": {
    "repos": ["demo/firmware"],
    "paths": ["src/**"],
    "actions": ["commit"],
    "branches": ["main", "release/*"]
  },
  "effective_from": "2026-12-01",
  "effective_to": null,
  "review_at": "2027-03-01",
  "owner": "platform-team",
  "status": "active"
}
```

- `rule_id` 在 `rules` 集合内唯一，以英文字母或数字开头，其余字符可以是英文字母、数字、点、下划线或短横线，总长不超过 96。它同时是业务键。同一规则每次改动产生新的原件和修订号。
- `title`、`statement` 至少填写一项，每项不超过 256 字符。只提供标题时，查询将标题用作条款。级别可选 `must`、`must_not`、`should`。优先级为整数，默认 0。负责人、复审日和生效日必填。
- 首次发布可以省略修订条件，也可以提交 `expected_revision: 0`。更新时提交完整规则，带上 `If-Match: "1"` 或请求体中的 `expected_revision`。缺条件返回 428，过期返回 409，两者不一致返回 400。内容一致时返回 `unchanged`。成功回执带 `rule_id`、`doc_id`、`asset_id`、`revision` 和 `status`。
- 将 `status` 改为 `retired` 并指定退役生效日即可停止适用。回滚和软删除沿用[原件管理接口](ACCESS-AND-FILES.md)。回滚会生成新修订。软删除会撤下该文档的全部历史引用。
- 唯一发布通道是规则管理接口。普通文档、同步的 Markdown 和上传的 JSON 即使含有同名字段，也无法发布约束。单独的 `write`、`admin.read` 或 `search` 都不能发布。

## 2. 查询和授权

`search` 的 `search_collections` 必须包含 `rules`。请求每个变更文件时重复传入 `paths`。仓库、动作、分支和绝对日期各传一次。

```http
GET /api/v1/rules?repo=demo%2Ffirmware&paths=src%2Fcore%2Fdisplay.cpp&paths=test%2Fscreen.cpp&action=commit&branch=main&as_of=2026-12-18
```

MCP 只开放查询。对 `applicable_rules` 传入同样的条件即可。

```json
{
  "repo": "demo/firmware",
  "paths": ["src/core/display.cpp", "test/screen.cpp"],
  "action": "commit",
  "branch": "main",
  "as_of": "2026-12-18"
}
```

示例规则只匹配 `src/core/display.cpp`。响应中的 `results` 每条规则只出现一次，列出 `matched_paths`、`rule_id`、`revision`、`severity`、`statement`、`priority`、`owner`、`review_at`、`stale`、`conflicts_with` 和 `citation`。顶层 `resolved_filters` 回显实际条件，`total` 给出条款数。

查询只返回有界条款与判断所需的字段。原件为单行 UTF-8 JSON，引用绑定集合、文档、修订、资产、第 1 行和 SHA-256。集合开启路径披露时才显示原件相对路径。同时有 `files.read` 和 `rules` 原件权限时才有 `citation.links.original`。原件下载每次重新鉴权。审计按命中的规则 ID、修订、操作身份、时间和查询摘要追踪使用，不记录查询原文。

## 3. 匹配和冲突

- 四类范围都需提供非空列表，每类最多 64 个模式。同类取并集，四类同时满足才适用。匹配从头到尾区分大小写。`*` 匹配单段内零或多个字符，`?` 匹配单个字符，独立路径段 `**` 匹配零或多段。方括号按字面匹配。例如 `release/*` 不含 `release/one/test`，`src/**/board?.cpp` 可匹配 `src/board1.cpp` 和 `src/device/board2.cpp`。
- 查询须提供实际仓库与分支、1 至 256 条仓库内相对路径、动作和 `YYYY-MM-DD` 日期，禁止传入通配符、绝对路径及 `..`。同一路径重复传入只算一次。
- 按业务日期核对生效区间，包含 `effective_from` 当天，排除 `effective_to` 当天。结束日期省略或为空表示无上界。排期发布时，先选在 `as_of` 已开始生效的最大修订，再判断状态和结束日期。新修订到期或退役后不会自动恢复旧条款。历史查询按现有发布记录的生效区间解释，事后更正可能改变过去日期的答案。审计中的固定修订仍可追溯。自 `review_at` 当天起标记 `stale: true`，提醒负责人复核。
- 按优先级从高到低排列。同优先级优先匹配更多精确条件、更多固定字符和更少通配符。最后用规则 ID 稳定排序。
- 两条规则命中共同的变更路径时，任一方声明 `conflicts_with` 包含对方规则 ID 即列为双向冲突。`must` 与 `must_not` 还可通过相同的 `constraint_id` 标明约束对象。两者均未填该字段时，只对相同条款文字自动识别相反级别。语义矛盾需要发布者显式标注。结果保留全部冲突条款，由负责人确认。

`outcome` 可为 `found`、`conflict` 或 `not_found`。没有匹配条款不能证明变更已通过校验。缺少条件或格式错误返回 400，未授权返回 401 或 403，查询期间目录变动可返回 409 并要求重查。需要核验的原件缺失、摘要不符或格式异常时返回 503，调用方应暂停据此作出合规判断。

## 4. 验证

在仓库根目录运行 `uv run pytest -q tests/test_rules.py`。测试使用独立临时库，验证发布范围、并发换版、回滚和撤回、跨目录匹配、复审过期、冲突、原件权限及失效处理。另启动临时回环服务，用 Python MCP 客户端完成初始化、列工具和调用，并将返回值与 HTTP 逐项核对。测试不会向现有规则库写入数据。
