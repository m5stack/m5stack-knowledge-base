# 代码仓库：初始化、索引与检索

> 状态：**讨论稿**（2026-12-18）；配套 [ARCHITECTURE.md](ARCHITECTURE.md)、[ACCESS-AND-FILES.md](ACCESS-AND-FILES.md)、[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md)。

回答：**代码仓库语义信息少，我们怎么初始化、怎么检索？**

---

## 0. 一句话

代码检索**不靠语义向量**，靠四样东西：

1. **精确的符号/标识符索引**（`uart_init`、`M5.begin`、`CONFIG_FREERTOS_HZ`）
2. **语法结构**（tree-sitter：函数/类/结构体/宏、签名、定义位置、近似引用）
3. **词法全文**（代码按 camelCase/snake_case 拆词后进 FTS5；含注释、docstring）
4. **历史与自然语言层**（README/docs、注释、commit message、错误字符串 → 这些才是代码里"语义"的载体）

自然语言问句在**查询时**由 LLM planner 转成「候选标识符 + 关键词 + 可能的 regex / 路径」，再去查上面的结构化索引；**不给代码行建 embedding**。

---

## 1. 范围与约定

- **collection 独立**：每个代码仓库一个 collection，id 形如 `code:uiflow2`（或 `code/<repo>`），**不混进文档的 BM25 索引**。
- **源**：`sources/code/<repo>/`（bare mirror `.git` + 指定 ref 的 checkout），或 `sources/code/<repo>.git` + worktree。
- **索引维度**：`repo + ref(commit)`；默认只索引 **default branch**，后面可加其他 ref/版本。
- **排除**：`node_modules/`、`vendor/`、`third_party/`、`dist/`、`build/`、`*_generated.*`、min 文件、lock 文件、二进制、>1MB 文件、submodule。
- **语言**：先 C / C++（uiflow 固件） + Python；后续 JS/TS、Go、Rust、Shell 等按需加 tree-sitter grammar。
- **权限**：与文档共用 API key/权限模型；一个 key 的 `search_collections` 里给 `code:uiflow2` 才能搜这个仓。读源码文本用 `search`（`code_read` 有 chars 上限）；拿原始文件走 `files.read`。

---

## 2. 初始化：从 0 到可搜

### 2.1 登记 repo

```yaml
# collections.yaml 中
- id: code:uiflow2
  type: code
  source:
    git: https://github.com/m5stack/uiflow_micropython.git
    ref: main                       # 默认分支；可后续加 refs
    include: ["**/*.c", "**/*.h", "**/*.cpp", "**/*.py", "**/*.md"]
    exclude: ["build/**", "dist/**", "**/node_modules/**", "**/third_party/**",
              "**/managed_components/**", "**/*.min.*", "**/*.lock"]
  parse:
    parser: tree-sitter
    chunk: symbol                   # 按函数/类切；无符号的文件按 200 行
    refs: true                      # 抽 identifier 引用（近似）
    max_file_bytes: 1048576
  refresh: git-poll（5min）+ webhook
```

CLI / admin：

```
kb repo add uiflow2 --url … --ref main [--include … --exclude …]
kb repo index uiflow2          # ← 初始化（异步 job）
kb repo status uiflow2         # 文件/符号/commit 计数、失败列表、耗时
kb repo reindex uiflow2        # 换 grammar/全量重建
kb repo sync uiflow2           # 增量：fetch + diff
```

### 2.2 初始化流程（一次完整建库）

```
1. git clone --mirror（或完整 clone）→ 记下 commit_sha、license、repo size
2. git ls-tree -r -z <commit>   → 全部文件列表
3. classify：扩展名→language；docs/config/test/generated；按 include/exclude 过滤
4. 对每个文件跑 tree-sitter：
     code_symbols：name, kind(function/class/struct/enum/macro/typedef/constant),
                    signature, doc_comment, start_line, end_line, parent_symbol
     code_units： 按 symbol 切块（含注释）→ 原文（code 列 + FTS 列）
     code_refs：  遍历 identifier/call 表达式 → (from_symbol, name, path, line)
5. git 历史：git log --name-status（默认全量或近 N 年）
     code_commits：sha, author, authored_at, subject, body, changed_paths
6. 全部写进新索引（单事务 / 新 generation），算 stats
7. 抽样校验：文件数、符号数、parser 失败数 → repo status
```

- **大仓**：`git clone --filter=blob:none` 可后补 blob；但第一步先完整 clone，简单可靠。首次建库允许几分钟。
- **解析失败**：不阻塞整仓——记 `parse_errors`，文件仍以纯文本进 FTS（fallback）。
- **重复/生成文件**：`exclude` 由 repo 级配置；`kb repo plan <path>` 先给出文件/LOC/语言统计，确认排除后再 index。

### 2.3 表（在独立 code 索引库里；或同一 SQLite 的 code 前缀表）

```sql
repos(repo_id PK, url, ref, commit_sha, indexed_at, langs_json, stats_json, status)
code_files(repo_id, path, sha, lang, size, loc, commit_sha, PRIMARY KEY(repo_id,path))
code_symbols(symbol_id PK, repo_id, path, name, kind, parent_symbol,
             start_line, end_line, signature, doc_comment)
code_units(unit_id PK, repo_id, path, symbol_id, kind, start_line, end_line, code)
code_units_fts(FTS5: symbol_name, path, doc_comment, code)    -- 词化后的文本
code_refs(repo_id, from_symbol_id, name, path, line)          -- 近似引用
code_commits(sha PK, repo_id, author, authored_at, subject, body, changed_paths)
code_commits_fts(FTS5: subject, body, changed_paths)
```

- 文本词化（入 FTS 前）：`getAccelData` → `get accel data getacceldata`；`uart_init` → `uart init uart_init`；原样保留；中文注释用中文分词。统一小写。
- 行号/路径/commit 永远带在结果里 → 可引用、可跳转、可 `code_read`。

### 2.4 增量更新（`repo sync`）

```
git fetch → git diff --name-status -M <old_sha>..<new_sha>
  A/M: 重解析该 file → 删除该 file 旧 symbols/units/refs → 写新的（按文件事务）
  D  : 删除该 file 的索引行
  R  : 按 rename 处理（更新 path，内容可复用同一解析结果）
  → 更新 repos.commit_sha；新 commits 进 code_commits；
  → index_generation += 1 → 缓存失效
```

- 只重算变更文件；每周/每天多次提交也快。
- grammar/分词器升级 → `repo reindex`（整仓重建，分钟级）。
- 多 ref（release 分支）以后可做：`ref` 作为独立版本号建快照；默认只 main。

---

## 3. 代码里「语义很少」怎么办

**代码行不 embedding，但代码库里其实有 5 类自然语言文本**，全部进词法索引：

| 语义来源 | 在哪 | 用途 |
|---|---|---|
| README / docs / examples | `**/*.md`、`docs/` | 「怎么用」「概念是什么」 |
| 注释 / docstring | tree-sitter 抽到 `doc_comment` | 函数干什么、参数含义 |
| commit message | `code_commits` | 「谁在什么时候改了什么/为什么」 |
| 符号名 / 常量名 / 错误字符串 | 标识符拆词 | 领域词（如 `esp_camera_init`） |
| 测试 / 插件 / 配置 | 文件、配置项 | 用法、默认值 |

**查询时**再补语义：

1. **LLM planner** 把「摄像头初始化在哪」→ 候选词 `camera / cam / esp_camera / ov2640 / gc0308 / init` + 可能的中文注释词「摄像头」。
2. 用这些词查 **code_units_fts + code_symbols + docs**；再按结果让 LLM 判断/追问（agent 读代码）。
3. **术语表**：docs 里「摄像头 → camera」这类对应关系可自动从产品文档/代码用词共现挖出候选，缓存在查询 planner 侧（不是手工维护的主数据）。
4. 可选的**小向量**：只对 **README/文档 heading** 和 **symbol 的 docstring 一行**（若有）做少量 embedding——高信号、量小、可随时重建；**代码正文不 embed**。默认先不上，等 BM25 不够再说。

---

## 4. 检索查询

### 4.1 四类查询（都不需要 embedding）

| 用户要什么 | 走什么 | 例 |
|---|---|---|
| 找符号定义 | `code_symbols` 精确 / 前缀匹配 | `uart_init`、`M5.begin`、`CONFIG_FREERTOS_HZ` |
| 正则 / 字符串 | `code_grep`（ripgrep 级） | `GPIO35`、`#define.*WIFI`、报错原文 |
| 自然语言 | `POST /api/v1/code/search` → planner → 词法/符号 | 「摄像头初始化在哪」「怎么设置 Wi‑Fi」 |
| 历史变更 | `code_history`（git log / commits FTS） | 「最近谁改过 camera」「哪天引入了 X」 |

### 4.2 MCP / API 工具

| 工具 | 参数 | 返回 |
|---|---|---|
| `code_search` | `query, repos?, mode(auto|symbol|text|regex|history), kinds?, path_glob?, limit` | 混合命中（见下） |
| `code_symbol` | `name, repo?, exact?` | 定义：path、signature、start/end、docstring、refs 数 |
| `code_refs` | `name` 或 `symbol_id` | 引用点（file:line，近似） |
| `code_read` | `repo, path, start_line, end_line` | 源码片段（有字符上限） |
| `code_grep` | `pattern, repo?, glob?` | 匹配行（ripgrep，最多 N 条） |
| `code_history` | `repo, path? | symbol?, since?, until?, limit?` | commits（sha、author、日期、message） |
| `code_outline` | `repo, path` | 该文件符号树 |

统一搜索请求/响应：

```json
POST /api/v1/code/search
{"query": "camera init", "repos": ["uiflow2"], "mode": "auto",
 "kinds": ["function"], "path_glob": "**/*.c", "limit": 10}
→ {"results": [{
     "repo": "uiflow2", "commit": "6e1c…", "path": "components/esp32-camera/esp_camera.c",
     "symbol": "esp_camera_init", "kind": "function",
     "signature": "esp_err_t esp_camera_init(const camera_config_t *config)",
     "start_line": 142, "end_line": 210,
     "snippet": "…", "score": 0.83,
     "match": "symbol", "links": {"web": "...", "original": "..."}
   }]}
```

### 4.3 排序（BM25 + 结构加权，无向量）

```
score = BM25(code_units_fts, symbol_name=3, path=2, doc_comment=2, code=1)
      + symbol 精确命中（name == query）大幅加权
      + 前缀命中（name starts with query）
      + path 命中
      + kind 权重（function/class > variable）
      + 引用次数（可选：被引用多的符号略提权）
```

- 拆词是核心：`getAccelData` 要能用 `accel`、`get accel` 查到；`uart_init` 能用 `uart init` 查到。
- 结果必带 `repo + commit + path + line` → 引用可复盘；agent 接着 `code_read`/`code_refs` 深挖。
- **不返回整个文件**（给 snippet + `code_read` 分页）；默认 top 10。

### 4.4 自然语言链路示例：「摄像头初始化在哪」

```
LLM planner → tokens: camera, cam, esp_camera, ov2640, gc0308, init, 摄像头, 初始化
 → 并行：symbol 精确/前缀 + code_units_fts + docs(README/docs) + 可选 grep
 → 候选：esp_camera_init (components/esp32-camera/esp_camera.c:142)
 → 命中返回（path:line + signature + docstring）
 → 如不够：code_refs(esp_camera_init) → 调用点；code_read 看上下文
```

其它例子：

| 问法 | 路由 |
|---|---|
| 「`uart_init` 在哪」 | symbol 精确 → path:line |
| 「谁调用了 `uart_init`」 | `code_refs` → 所有调用点 |
| 「GPIO35 用在哪」 | grep / refs |
| 「最近谁改过 camera」 | history（path 过滤） |
| 「`CONFIG_FREERTOS_HZ` 默认值」 | symbol/常量 |
| 「UIFlow2 里 IMU 怎么用」 | docs + 代码 examples → 由 agent 读 |

### 4.5 和文档检索的衔接

- 文档里出现 API 名时，`search` 命中 doc → 再 `code_symbol` 找实现；
- 交叉问题（「CoreS3 摄像头的 SDK 接口叫什么」）→ planner 同时查 `products-docs` + `code:uiflow2`；
- 代码的「约束」（提交规范等）不是代码索引，放 `rules` collection（见 METADATA-VERSIONS-RULES.md）。

---

## 5. 初始化与验收（先做一个仓）

1. `kb repo plan <uiflow2>`：clone，统计语言/LOC/文件数/建议 include-exclude
2. `kb repo index uiflow2` → 记录：文件数、symbols 数、parse 失败数、耗时、索引大小
3. 写 10 条 code 题（含符号、grep、自然语言、历史各 2–3 条），看 top-5 命中
4. 验证 `repo sync`：新增/修改/删除/重命名各 1 个文件 → 只重算对应文件，generation 增长
5. 压测：symbol 精确查询、FTS 词法查询（复用 benchmark 方式）
6. 之后再加第二个仓

**待确认（CODE 相关）**

- 要接哪些仓？（uiflow2 / 固件 / SDK / 其他）；默认分支？大概多大？
- 需要哪些语言（C/C++、Python、TS…）？
- 要不要索引全量 git 历史，还是近 1–2 年？
- 多 release 分支要不要支持（同一 repo 多个 ref 版本）？
- 排除清单口径：vendor / third_party 是否真的都不对 agent 开放？
- 是否要 commit message 的语义搜索/向量？（默认：只 BM25）
