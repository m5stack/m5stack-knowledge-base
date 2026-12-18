# 精确过滤、版本/时间、约束(Rules)、更新语义

> 状态：**讨论稿**（2026-12-18）；配套 [ARCHITECTURE.md](ARCHITECTURE.md)、[ACCESS-AND-FILES.md](ACCESS-AND-FILES.md)、[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)。

- 日期：2026-12-18
- 配套：`ARCHITECTURE.md`（v1.1）、`ACCESS-AND-FILES.md`
- 回答四类问题：
  1. 产品型号 / `v0.1`、`v0.2` / 文档时间，能不能“精准检索”？
  2. 每天日报（按人按天）这种，怎么保证不返回一大片没带日期的？
  3. 「约束性内容」（提交规范等）怎么让 agent 在动手前查到并遵守？
  4. API 更新文档，是删旧换新怎么办？怎么防“类似文档越来越多”？

---

## 0. 结论

| 诉求 | 机制 |
|---|---|
| 型号 / 版本 / 日期的精确命中 | **结构化字段 + hard filter**，在 SQL/FTS 查询**之前**过；不是让 BM25 去“猜” |
| 日报“某人某天” | `author_id + report_date` 是**必填字段**；`doc_key = report:{author}:{date}` 一天一条；查询必须带 filter，**不做无过滤回退** |
| 版本 | `doc_family`（逻辑文档）+ `version`（v0.1/v0.2，规范化后比较）+ `doc_date`；默认只出当前有效版本，`version=` 精确锁定 |
| 约束 | `rules` 是一等文档类型：结构化 front matter + `applicable_rules(scope, action)` 接口；agent 在 `commit` 前拉取适用规则 |
| 更新 | **`doc_key` upsert**（同一个逻辑文档永远只有一条 documents）；修改→**同事务**删旧 chunks/FTS/facts 插新→`revision+1`；旧版只留档不索引；同内容 sha 相同→`unchanged` |
| 防脏 | 同 path 就是更新；同 sha 拒绝/去重；近似重复检测只告警；`supersedes` 显式接管旧文档；旧版本默认不出 |

---

## 1. 文档元数据（都成字段，不做“靠正文搜”）

```sql
documents(
  doc_id PK, doc_key UNIQUE,               -- 身份（见 §5）
  collection, doc_type,                     -- product | datasheet | guide | faq | report | rule | code
  doc_family,                               -- 逻辑文档族：如 "datasheet:CoreS3" / "product:CoreS3"
  title, product_id, product_name, sku,
  version,                                  -- "v0.2"（规范化，原文另存）
  doc_date, doc_date_source,                -- 内容日期；来自 frontmatter/registry/文件名/正文；null=未知
  author_id, author_name,                   -- 日报/规则等
  locale, tags_json,
  status,                                   -- active | superseded | deleted
  current_revision,
  created_at, updated_at,
  -- 可选：valid_from, valid_to
)
doc_revisions(doc_id, revision, sha256, source_rel_path, created_at, created_by, active)
```

**关键规则：**

- `doc_date` 的来源要记：`frontmatter | registry | filename | content | unknown`；**不拿文件 mtime 当内容日期**（入库/同步时间单独存 `ingested_at`）。
- `doc_date` 未知就 `NULL`，**用日期过滤时它不会出现**（也不会“兜底”混进来）；未过滤时它照常能搜，返回里标 `"doc_date": null`。
- `version` 规范化：`V0.2`/`v0.2`/`0.2` → `v0.2`；保留 `version_raw`。存一个可排序的 `version_key`（数字元组或 semver 解析），供排序/比较。
- **两个“版本”要分清**：`version` 是产品/文档版本（v0.1 vs v0.2，两个**不同逻辑文档**）；`revision` 是同一篇文档被更新（内部修订号，处理见 §5）。**不要用 revision 表达 v0.1/v0.2**。
- 产品/型号：`product_id` 走 canonical 表（`CoreS3`/`core s3`/`K128` → 同一 id），`aliases` 从 `product_collection_cn.json` + 文档自动汇总。

检索得分里，**元数据过滤全部进入 SQL 的 `WHERE`**（命中 `documents`/物化到 `chunks` 的字段），不是先召回再“筛掉”。不满足过滤条件的结果**永远不会进候选**。

---

## 2. 查询接口：`filters`（hard）+ `q`（软）

```json
POST /api/v1/search
{
  "q": "屏幕 分辨率",
  "collections": ["products-docs", "datasheets"],
  "filters": {
    "doc_type": ["product", "datasheet"],
    "product": "CoreS3",
    "version": "v0.2",
    "sku": "K128",
    "doc_date": {"from": "2026-01-01", "to": "2026-12-31"},
    "author": "zhangsan",
    "tags": ["camera"],
    "status": "active"
  },
  "limit": 5
}
```

- `filters` 的每个键都是**硬约束**：无命中 → `results: []` + `hints`（例如可选值/可用日期），**绝不 `ignore filters` 回退**。
- 响应里回显 `resolved_filters`（把 `product: "CoreS3"` 归一成 `product_id: core-s3`、`author: "张三"` 归一成 `author_id: zhang_san`），供调用方核对。
- 排序（相关性）只在过滤之后的候选里做；`filters` 里 `doc_date` 用**闭区间**（`from`/`to` 都是日期，时区固定 `Asia/Shanghai`）；要单日就传 `from == to`。
- 默认 `status=active`：`superseded`/`deleted` 不进结果（`include_history=true` 才看得到）。
- 响应每条 hit 都带：`collection, doc_id, doc_type, product, version, doc_date, author?, title, heading, snippet, citation, score`。

### 2.1 “查张三 2026-12-17 的日报”

- `daily-reports` collection 上传时**必填**：`author_id`、`report_date`，`doc_key = report:{author_id}:{report_date}`（一人一天一条）。
- 查询：

```json
{"collections":["daily-reports"], "filters":{"author":"张三","doc_date":"2026-12-17"}, "limit":3}
```

- 只出这一人这一天（0 或 1 条）。**没有**就返回空 + `hints.available_dates`（例如「张三最近提交：12-16、12-15」），**不会**因为没命中就回退到全文搜「张三 日报」然后把所有日期都返回。
- 问「昨天」「上周五」→ **agent 先换算成绝对日期**（服务端响应当前日期 `server_today`；或调用方传 `as_of`），API 只接绝对日期。`resolved_filters` 会回显实际查的日期，错了能看出来。
- 如果调用方没给 `filters`，只在 query 里写“张三 12-17 日报”——**planner 必须解析出 author + date 两个 filter** 才允许查 `daily-reports`；解析不出就返回澄清/空，而不是打全量（可在 collection 配置里标 `requires_filters: ["author","doc_date"]`）。

### 2.2 型号 / 版本

| 请求 | 行为 |
|---|---|
| `product=CoreS3`（不传 version） | 默认 `doc_family` 的 **latest active**（该 family 里 `version_key` 最大/最新日期）；响应带 `version` + `is_latest:true` |
| `product=CoreS3, version=v0.1` | **只**能命中 v0.1；没有 v0.1 → 空，不会拿 v0.2 凑 |
| `product=CoreS3, include_history=true` | 返回 v0.1、v0.2 ...，每条带 `version`/`doc_date` |
| `doc_type=datasheet, product=CoreS3, version=v0.2` | 先按字段过滤，再在文档内做 BM25/JEV |

- `doc_family` 从 `product_id + doc_type` 自动生成（可人工覆盖），`is_latest` 构建时算。
- 版本对比题（「v0.1 和 v0.2 的屏幕有什么区别」）→ 两次 `query_facts/product` 分别 `version=v0.1`、`version=v0.2`，再对字段做 diff。
- 版本号在**文件名/路径/标题/正文**都可能出现（`CoreS3 v1.0 原理图`、datasheet `V1.2`）：入库时从 `frontmatter`/文件名/正文抽进 `version`，**原文 `version_raw` 保留**；抽不到就空，不瞎猜。

---

## 3. 约束性内容（Rules）—— 让 agent 在动手前能查到

### 3.1 Rule 是一等文档类型

- 放 `rules` collection；一篇 md 一个 rule（front matter + 正文），或走 `POST /api/v1/rules`（需 `admin.write`）。
- `doc_type=rule`，结构化字段：

```yaml
rule_id: git-commit-message
title: 提交信息必须用 Conventional Commits
severity: must            # must | should | must_not
priority: 100             # 同 scope 冲突时大者先
scope:
  repos: ["m5stack/uiflow2"]
  paths: ["src/**"]
  actions: ["commit"]     # commit | pr | review | merge | deploy | code_gen
  branches: ["main", "release/*"]
effective_from: 2026-12-01
effective_to: null
owner: platform-team
review_at: 2027-03-01
status: active
---
正文：一句话结论 + 正反例 + 依据…
```

### 3.2 取规则：**按 scope 的确定性查询**，不是语义搜索

```
GET /api/v1/rules?repo=m5stack/uiflow2&paths=src/core/camera.cpp&action=commit&as_of=2026-12-18
→ [ {rule_id, version: 3, severity, statement, examples, owner, effective_from,
      citation: {doc_id, path, line}, priority, stale: false}, ... ]
```

- 过滤条件：`repo`（匹配 repo 或 `repos:["*"]`）、`path`（glob）、`action`、`branch`、`as_of`（生效时间）。**只返回 active 且 `effective_from ≤ as_of < effective_to`** 的规则；按 `priority` + scope 具体度排序；同一 rule 返回当前版本。
- MCP tool：`applicable_rules(repo, paths, action)`；也在 `search` 里支持 `filters.doc_type=rule` 查「提交规范是什么」这类说明性提问。
- **怎么约束使用者的 agent**（三层，前两层是软的、最后一层硬）：
  1. **Tool/Skill 指令**：KB 提供 `kb-commit-gate` skill/提示词：「执行 `git commit` / 开 PR 之前，必须先调 `applicable_rules`，把返回的 `must` 条目逐条核对；有冲突先问用户」。
  2. **DSH / 其他宿主的 hook / 插件**：`pre-tool-use`（对 bash 的 `git commit`、`git push`、或 PR API）先拉规则、注入/拦截。会话里也方便引用 `rule_id` + citation。
  3. **CI / pre-commit 机器校验**（真正的硬门槛）：commitlint、lint、PR 模板 checklist；KB 只作为规则的“人可读 + agent 可读”真源，`rule_id` 与 CI 检查一一对应。
- 审计/治理：`rule_usage(rule_id, session/key, ts)`、`last_used`、`review_at` 过期标 `stale:true`；`must` 优先于 `should`；冲突规则在返回里标 `conflicts_with`，由调用方/agent 询问用户；`owner` 负责复审。退役规则 `status=deprecated` 不再返回。
- 新员工的 agent：只要接入 `applicable_rules`，就能在提交前吃到这些约束（而不是靠人去翻 wiki）。

---

## 4. 更新语义：`doc_key` upsert，不是“再放一份”

### 4.1 身份 `doc_key`（最关键）

| 来源 | doc_key |
|---|---|
| 文件/同步源 | `{collection}:{relative_path}`（路径变了→按 sha 找旧 doc 迁移，或删+增） |
| 上传 API（有 path） | `{collection}:{path}` |
| 业务文档（日报） | `report:{author_id}:{report_date}` |
| 外部系统 | 调用方传 `doc_key`（或 `external_id`），最长 200，`[a-z0-9:/_.-]` |
| 产品多版本 | 路径不同（如 `CoreS3_v0.2.md`）→ 不同 doc_key；`doc_family` 关联 |

**一个 doc_key = 一条 documents 记录**（唯一索引）。内容变 → 同一个 doc 的 `revision+1`；内容不变 → no-op。

### 4.2 三个 API 场景

```
① 新建：PUT /api/v1/collections/{c}/docs/{doc_key}   (或 POST /collections/{c}/files?path=…)
② 修改同一文档：同一个 PUT，带 If-Match: "<revision>" 或 body.expected_revision
③ 删除：DELETE /api/v1/docs/{doc_id}   （要 admin.write；软删，旧版进 history）
```

- **服务端先按 doc_key 找**：没有→`201 created`；有→比较 sha：
  - `sha == current_sha` → `200 {"unchanged":true}`；
  - 不同 → `200 {"action":"replaced","revision":N}`，**原子替换**（见 4.3）。
- 调用方不需要“先查有没有再决定 delete/add”；`PUT` 本身是幂等 upsert。也提供 `GET /api/v1/docs/resolve?doc_key=…|path=…|sha256=…` 给需要先看的客户端。
- `expected_revision` 不匹配 → `409 conflict_current_revision`（防并发覆盖），body 带当前 revision。

### 4.3 改一篇文档到底发生什么（一个事务，**先删旧再插新**）

```
BEGIN IMMEDIATE;
  UPDATE doc_revisions SET active=0 WHERE doc_id=? AND active=1;
  DELETE FROM chunks     WHERE doc_id=?;
  DELETE FROM chunk_fts  WHERE rowid IN (旧 chunk ids);
  DELETE FROM spec_facts WHERE doc_id=?;
  UPDATE documents SET sha256=?, current_revision=?, doc_date=?, version=?, …;
  INSERT 新 doc_revisions (revision, sha, source_rel_path, active=1);
  INSERT 新 chunks / chunk_fts / spec_facts;
COMMIT;
-- 然后：该 doc 的标题/heading 小向量更新；index_generation+=1（缓存自然失效）
```

- 读者只会看到「旧文档整体」或「新文档整体」；中途崩溃 → rollback，旧版本仍在。
- **旧 revision 只留档**（doc_revisions/history），**不进索引**；默认搜索只认 `current_revision` 的 chunks。
- `sources/` 旧文件进 `history/<collection>/<path>@<oldsha8>`；`derived/<oldsha>/…` 可留可 GC。

### 4.4 防“类似文档越堆越多”

| 情况 | 处理 |
|---|---|
| 同 path 传了新版 | 就是 `revision+1` 替换（上面），**不会多一份** |
| 同一份文件（sha 相同）又传一次 / 换个 path 传 | 先看 sha：已存在 → 返回 `duplicate_of`，**默认拒绝建新 doc**（`allow_duplicate=true` 才建，且 alias 到同一 asset） |
| 改了内容但没给同一个 doc_key（例如上传成新文件名） | **近似重复检测**（标题归一 + chunk 内容 shingle Jaccard）→ 响应里 `warnings: ["similar_to:doc_…"]`，不自动删；让调用方确认；确认后 `POST /docs/{old_id}/supersede` → 旧 doc `status=superseded`，默认搜索不再出 |
| 产品 v0.1 / v0.2 两版 | **不是重复**：`doc_family` 相同、`version` 不同 → 都保留；默认查（不指定 version）只出 latest active；`version=` 精确锁；`include_history` 全要 |
| 两个源里同产品重复文档 | 同步源走 git diff + path；上游若复制出两份 → 同 sha 捕获；不同 sha 近似 → warn |
| 旧版本该失效 | `status=superseded` / `doc_date` 过期标注；默认过滤 `active` |

- 定期巡检：`kb duplicates report`（按 sha/标题指纹/chunk 相似度列出可疑对）；`kb verify` 核对 manifest↔DB↔files；孤儿 derived/asset GC。

### 4.5 例子：日报改一篇

```
PUT /api/v1/collections/daily-reports/docs/report:zhangsan:2026-12-17
{"doc_key":"report:zhangsan:2026-12-17",
 "metadata":{"author":"张三","report_date":"2026-12-17"},
 "markdown":"今天做了…"}
→ 200 {"doc_id":"d_…","revision":2,"action":"replaced"}
```
同一天重传 → 不会出现两条「张三 12-17 日报」。查询永远只命中 revision 最新的那条。

---

## 5. 落到实现/验收

- **必须加入的测试用例**：
  - `product=CoreS3, version=v0.1` 永不返回 v0.2；缺版本→latest；`include_history` 出全部。
  - `author=张三, doc_date=2026-12-17` 只返回 0/1 条；无结果时不会回退全量。
  - `doc_date` 为 null 的文档在日期过滤下不出现；无日期过滤时正常出现。
  - 同 doc_key 改 3 次 → documents 仍 1 行、revision=3、FTS 只有最新 chunks；旧词搜不到。
  - 同 sha 换 path 上传 → 默认 409 duplicate，不新增 doc。
  - 近似重复 → warning，不自动删除；supersede 后旧 doc 默认搜不到。
  - `applicable_rules(repo=uiflow2, action=commit)` 只回 active、生效期内的规则，按 priority 排序。
  - 并发两个 PUT 同一 doc_key（无 expected_revision）→ 串行覆盖（后者 revision+1）；带 expected_revision → 409。

---

## 6. 几个默认值（见 [OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)）

1. **不带 version 时默认 latest**（同 doc_family 只出最新），还是全部版本都出、只在字段里标？——我建议默认 latest，`include_history=true` 或 `version=` 看全。
2. `daily-reports` 的 `requires_filters` 强制「author + 日期」；无过滤直接 400/提示——同意？
3. 同 sha 换 path 默认 **409 duplicate**（要 `allow_duplicate=true`）——还是静默 alias？
4. 近似重复只 warn，人工/调用方 `supersede` 才隐藏旧版——还是要自动隐藏？
5. rules 的强约束是「skill 指令 + hook 软约束 + CI 硬校验」；KB 本身不阻止 commit——这样定位对吗？
