# 待确认问题 / 默认值

> 状态：2026-12-18（v1.2）。以下**默认值已写进设计文档**；如无异议，开发按默认值实现。请在本文件对应条目上评论或提 issue。
>
> v1.2 更新：权限改为 **按 scope 的资源白名单**（`search_collections` / `files_collections` / `write_collections` / `write_docs` / `write_prefixes`），`manage` 改为 **`admin.read` / `admin.write`**；新增 admin API（日志/审计/任务/建 key 等）。详见 [ACCESS-AND-FILES.md](ACCESS-AND-FILES.md)。

## 已确定的约束（来自需求）

- 自建；**本地原件是唯一真源**，以后还要放原理图等资产（中央文件系统）
- **不做全文 chunk embedding**（换模型=重建库；多模态/代码不适合）
- 高并发、低成本
- 型号 / `v0.1`、`v0.2` 版本 / 文档日期要求精确；日报按人按天；约束性内容可约束 agent
- 按 API key 区分：能否拿到原始文件链接、能否写入；**读写分离**，可以「读产品文档 + 只写某一个 doc」
- 系统要有 admin API / key：查日志、审计、任务、建 key、重建等
- 多源（产品文档、UIFlow 文档、代码）不能混
- 每周新增产品、文档改内容 → 增量更新不能脏

## 待确认（带默认值）

| ID | 问题 | 建议默认 | 影响 |
|---|---|---|---|
| Q1 | 目标并发：峰值 QPS / 在线人数 / p99 | **假设 50 QPS 峰值，p99 fast <200ms** | worker 数、是否多副本、压测目标 |
| Q2 | 小向量层是否接受 | **接受**：标题 ~4.8k + heading ~76k + 属性标签千级（约 8 万条短文本，换模型分钟级重建）；不做 chunk 全文向量 | 语义召回方案 |
| Q3 | 源 vs 服务放哪 | **源在 NAS**（容量 + 备份），**检索在内部测试机**（16C/62G）读本地镜像 | 部署拓扑 |
| Q4 | 自建轻服务 还是 fork SAG-Wiki | **新写轻量服务（Python/FastAPI + SQLite 起步）**；SAG-Wiki 留作参照 / 基线 | P1 实现 |
| Q5 | 先做哪块 | **P1 文本检索 + P2 小向量/spec_facts，Core 系列 + 13 题闭环** | 第一个里程碑 |
| Q6 | `daily-reports` 强制过滤 | **`requires_filters: [author, doc_date]`**；缺了就空/400，不回退全量 | 日报检索 |
| Q7 | 不传 `version` 时的默认 | **同 `doc_family` 只出 latest active**；`include_history=true` 看全部；`version=` 精确锁定 | 版本检索 |
| Q8 | 同 sha、不同 path 再次上传 | **默认 409 duplicate**（返回已存在 doc），`allow_duplicate=true` 才建 alias | 防重复 |
| Q9 | 近似重复（内容改过但换了路径/文件名） | **只 warn + `similar_to` 提示**，调用方确认后 `POST /docs/{old}/supersede`；不自动删 | 防脏 |
| Q10 | 原始文件链接形式 | **短时签名 URL（15min）+ 端点再次校验 scope**；无 `files.read` 时响应**不出现 `links` 字段** | 权限 |
| Q11 | 无 `files.read` 的 key，`citation.path` 还给不给 | **给 path/line/page**（引用需要）；若 path 也敏感则改为只给 `doc_id`（配置项） | 返回字段 |
| Q12 | `write` 能否更新已有 path | **允许**：同 `doc_key` → `revision+1` 原子替换；删除要 `admin.write` | 更新语义 |
| Q13 | 上传默认路径 | **`{collection}/{原文件名}`**，`path` 参数可覆盖；同名不同内容 → 旧版进 history | 上传 |
| Q14 | WebDAV/SMB 是否可写 | **默认只读挂载**；写入走 API（或 WebDAV 映射 write key + 审计） | 写入通道 |
| Q15 | Rules 的强制力 | **skill/指令 + DSH hook 软约束 + CI/pre-commit 硬校验**；KB 本身不阻止 commit | 约束落地 |
| Q16 | 近似重复判定 | 标题归一 + chunk shingle Jaccard（阈值待定，先 0.8 出 warning） | 实现细节 |
| Q17 | 默认时区 / 日期格式 | `Asia/Shanghai`；API 只接绝对日期（agent 把「昨天」换算成绝对日期），响应回显 `server_today` | 时间过滤 |
| Q18 | Web UI 用什么做 | 自建轻量页面（collections → 文件树 → 预览 → 搜索 → 任务）；批量文件管理可直接用 NAS 的 SMB/WebDAV | P4 |

| Q19 | 写权限是否隐含该 doc 的 read | **默认是**：`write_docs` 里的 doc 可回读（`write_implies_read: true`）；可关 | 单文档写 |
| Q20 | 是否支持 `write_prefixes` 路径前缀写 | **支持**（`progress/` 前缀可写） | 写白名单 |
| Q21 | admin 是否拆 `admin.read` / `admin.write` | **拆**：只读日志/审计可用 `admin.read`；建 key、删文档、重建要 `admin.write` | 管理权限 |
| Q22 | bootstrap admin key 怎么给 | **首次 `kb init` 打印一次 / 环境变量 `KB_BOOTSTRAP_ADMIN_KEY`**；只存 hash；无写死万能 key | 引导 |
| Q23 | 审计是否存 query 原文 | **默认只存 `query_hash`**（可选开启原文）；日志/审计默认脱敏，不记 secret | 隐私 |
| Q24 | 审计/日志保留多久 | **审计 180 天，应用日志 30 天**（可配） | 存储/合规 |
| Q25 | 是否要 collection 级管理员（owner） | **先全局 admin**；后续可加 collection owner | 分权 |
| Q26 | Web 登录的 role→scope 映射 | **viewer = search + files.read；editor = +write；admin = +admin.read +admin.write** | Web UI |
| Q27 | admin MCP tool 是否开放 | **默认不开放**（admin 走 HTTP + Web 管理页）；只读 `admin.read` 可另开只读工具 | 安全 |
| Q28 | 是否要 IP allowlist / 内网限制 | 默认无（内网 + key）；可加 | 安全 |
| Q29 | 是否需要「分享链接」（免 key 且看不到 key） | 默认不做；如要做必须限时 + 可撤销 + 单独审计 | 后续 |
| Q30 | `write_docs` 是否允许创建尚不存在的 doc | **允许**：白名单里的 doc_key 可创建/更新（如首次写 progress） | 写语义 |


## 已按讨论采纳、想再确认的点

1. **标题 embedding**：最早要求「不做全文 embedding」，后讨论认可「标题 embedding」；最终写进架构的是「小向量层」（文档标题 4.8k + heading 76k + 属性标签千级），不是 chunk 全文。若只能保留一种，先做**文档标题 + 属性标签**（~5k 级），heading 76k 可后补。
2. **`doc_family` + `version`**：`v0.1`、`v0.2` 视为**不同逻辑文档**（同一 family）；同一个文档内容改动用 `revision`。两者不要混。
3. **`doc_key` 身份**：文件源 `collection:rel_path`；上传 `collection:path`；日报 `report:author_id:date`。`doc_key` 唯一 = 无重复文档。
4. **权限 v1.2**：按 scope 的资源白名单（不再是一个全局 collections 列表）；同一个 key 可读产品文档 + 只写某个 doc_key；`admin.read`/`admin.write` 分开。

## 未定的对接细节（有答案就更新）

- 上游产品文档的具体同步方式：nuxt-m5-docs 是 git webhook 还是定时 pull？（默认：git pull 定时 + 可手动同步）
- 数据手册 469 份的 URL 清单与 `document_registry.json` 是否作为正式 `datasheets` collection 的输入？（默认：是）
- 原理图描述的 `references/docs/schematic/*.md` 归属 `schematic-desc` 还是 `products-docs`？（默认：`schematic-desc` 独立 collection）
- `uiflow2-code` 仓库清单、默认分支、仓库大小？（待给）
- 审批/发布流：上传即生效，还是草稿→审核？（默认：上传即入索引；受 `write` scope 限制，先不做审核流）
- 是否要对外公开 API、是否需要 SSO？（默认：内网 + API key）
- License（当前未选）
