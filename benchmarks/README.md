# 知识库验收与历史基准

[评估计划](../docs/EVALUATION.md)按 M0–M4 划分范围。运行命令见[服务回归](../docs/OPERATIONS.md)。使用独立临时服务回放文件用例，使用受控试点服务核对真实样本与证据。

## v3 内容刷新

跨版本验收时保留旧快照和旧评分器。准备两份封存的产品目录 `OLD`、`NEW`，一个带提取记录的附件包 `MEDIA` 和一个 UIFlow2 包 `UIFLOW`。摘要从审核记录独立取得。`REJECTIONS` 是审核后不发布的摘要及原因清单。目录、清单、题目和输出均保存在受控位置。详见[附件发布与回读](../docs/PRODUCT-MEDIA.md)。

```sh
unset KB_TOKEN_FILE
uv run --frozen python -m benchmarks.check_revision_labels "$OLD" "$NEW" --offline
uv run --frozen python -m benchmarks.check_revision_labels "$OLD" "$NEW" \
  --lan-readonly --all-readable --requests-per-second 50 --output "$NEW_REPORT"
uv run --frozen python -m benchmarks.check_media_delivery "$MEDIA" \
  --expect "$INPUT_SHA256" --rejections "$REJECTIONS" --offline
uv run --frozen python -m benchmarks.check_media_delivery "$MEDIA" \
  --expect "$INPUT_SHA256" --rejections "$REJECTIONS" --lan-readonly --full --progress
uv run --frozen python -m benchmarks.check_uiflow_sync "$UIFLOW" \
  --expect "$UIFLOW_SHA256" --lan-readonly --mixed
uv run --frozen python -m benchmarks.check_uiflow_sync "$UIFLOW" \
  --expect "$UIFLOW_SHA256" --lan-readonly --mixed --mcp
```

附件与预览的逐件验收默认串行执行。对同层目录、独立原件和物理页，可在 `check_media_delivery` 或 `check_pdf_previews` 加 `--workers 4 --qps 24`。每个进程允许 1 到 6 个并发任务，共用启动速率上限。同页偏移、HTTP 和 MCP 比对、同一目录分页及最终版本核验仍按顺序执行。同层目录按发现顺序汇总。并行启动两个进程时，两边的速率上限相加。遇到内容变化或请求失败，应保留失败记录，查清原因再整轮重验。

- 规格检查从两份快照预先确定每页应有的修订和原始行号。HTTP 与 MCP 须返回一致结果，同页引用还需通过原文核对。程序为每道非首条精确匹配保留原因。条件不明确、信号冲突、仅有段落证据均不能记为首条精确匹配。`NEW_REPORT` 需指向新文件。
- 附件全检会逐件下载并校验摘要，按每个来源绑定回读全部可检索的 PDF 页。初测可去掉 `--full`，或用 `--pdf-pages unique` 对同一摘要只做一次全页检查。单列只有原件的 PDF 以及未发布或仅有线索的记录。
- UIFlow2 检查按声明名和出处核对两个通道。板上运行示例、核对工程下载和确认固件兼容性须分别验证。
- 压测单独运行，分开记录日常查询、增量更新、大包复制三种负载。`--retrieval local` 要求预热和计量中均无外部模型参与。默认 `auto` 可产生费用。保留 HTTP 失败、客户端队列溢出、错版本和错误取件在内的全部计数，端到端延迟含排队时间。

```sh
uv run --frozen python -m benchmarks.service_load --profile products-v3 \
  --lan-readonly --retrieval local --seconds 1800 --qps 50 --concurrency 8 \
  >"$LOAD_REPORT" 2>"$PROGRESS"
```

## v2 的三组检查

1. **在线问答。** 用同一份读者授权和同一快照运行下列命令。需要能查产品文档且可回读正文。程序先请求 HTTP，再用 MCP 重问同一问题，测量原文覆盖、首位完整性、错误型号、拒答、引用回读、模型参与和延迟。第二次请求可能受缓存影响。自动模式可能产生模型费用。
2. **文件领取与权限。** 按[八批清单](#原件逐件核对与恢复对照)比较两个通道的原始字节。按[网页验收步骤](../tests/web/README.md)复测访客、个人与管理员身份。避免把压力流量和批量下载共用一把个人密钥。
3. **多模态研究。** 样本和缓存与在线服务分开。[评测步骤及复现条件](../docs/MULTIMODAL.md)包含产品图、PDF、图纸渲染、合成语音、静音短片和联合编码。下载和付费调用都需要显式开关。

```sh
uv run --frozen python -m benchmarks.measure_retrieval --live --suite v2 --retrieval local --read-back
uv run --frozen python -m benchmarks.measure_retrieval --live --suite v2 --retrieval auto --read-back
```

退出码 0 表示全题通过，1 表示至少一题未通过，2 表示执行或配置异常。其余题组可替换为 `semantic`、`field`、`reserve`、`transfer-a`、`transfer-b` 或 `acceptance` 并去掉 `--read-back`。对 v2、迁移 B 和验收组只读汇总，保持冻结题目和原评分器独立。

### 六种产品检索策略的隔离对照

将 `KB_HOME` 保持为原模型运行目录，沿用已获准的产品模型配置和预算。`ISOLATED_HOME` 指向另一个已完成索引的冻结库，限 661 页公开产品文档。`BUNDLE` 是同版产品快照。入口逐件核对原件、修订和标题缓存，缺少向量时中止。仅复用标题向量，禁止正文向量化。模型请求会消耗共享配额，审计写入隔离库。

```sh
uv run --frozen python -m benchmarks.run_isolated --live \
  --isolated-home "$ISOLATED_HOME" --bundle "$BUNDLE" \
  --state-dir "$STATE" --run-id "$RUN_ID"
```

同一进程内依次运行 `local`、`legacy`、`lexical_jev`、`hybrid_jev`、`vector`、`hybrid`，最后两组关闭 JEV，分别按标题余弦和融合排名返回待复核原文。每组并发两题，HTTP 先发，MCP 后发，共用内存缓存。p95 只计进程内检索，排除证据回读。七组 295 题和成对证据 28 题分别统计。

每次独立实验使用新的私有状态目录和运行标识。相同命令可续跑，追加 `--retry` 只重试请求或回读出错、降级及协议不一致的题。各策略保留 SQLite 断点、首轮 `*.first.json` 和最新 `*.latest.json`。退出码含义同上。

### 同一产品的两项证据

[独立中英文题集](evidence-pairs.json)锁定了 17 个系列、28 个不同的产品、48 行核对目标。先将 661 页产品快照目录设为 `BUNDLE`，离线核对快照、题目摘要、SKU、原行及答案。线上分别比较两个工具和两种检索方式，不查看单题结果调参。

```sh
uv run --frozen python -m benchmarks.check_pairs "$BUNDLE"
for tool in search facts
do
  for mode in local auto
  do
    uv run --frozen python -m benchmarks.check_pairs "$BUNDLE" --live --tool "$tool" --retrieval "$mode"
  done
done
```

- `passed` 决定退出码。两项都有证据才可判定找到。缺一项时要返回证据不足并保留已有项。两种情况都要核对结果总数、值、出处、单行原文、字符偏移和 HTTP/MCP 一致性，出现额外行也算失败。
- `display_passed` 是诊断指标。段落显示时允许合并 Markdown 空白、将表格中的换行标签显示为分隔符。依然要用原修订按行读回完整原文并逐字符比对。结构化值仍按原评分比较。它不改变 `passed` 和退出码。
- `verified_lines` 和 `display_verified_lines` 按协议分别汇报两种口径的证据行数。`partial_claimed_found` 单列只提供一项证据却声称已找到的题数。

## 内部文档复验

按[内网文档发布流程](../docs/PORTAL-SYNC.md)准备 `BUNDLE`，在有权访问源站的环境里配置 `KB_PORTAL_ORIGIN`。用 `portal_verify` 比对已发布的 Git 版本和实际源站。再以知识库读者身份逐页核对已发布的脱敏版本、快照、正文和文件，配置 `BASE_URL` 和所需的 `KB_CA_FILE`，清除 `KB_TOKEN_FILE`。

```sh
uv run python -m ops.portal_verify --docs "$DOCS" --target "$TARGET"
uv run python -m benchmarks.check_center_inventory --snapshot "$BUNDLE" \
  --lan-readonly --internal --qps 25 --originals
```

两次检查所对照的内容不同。知识库中经筛查的副本按候选包中的摘要校验，正文及其下载均不得回退到筛查前的文件。

## 公开产品教程复验

准备和发布流程见[文档中心](../docs/CENTER-SYNC.md)。在源码根目录运行，`SOURCE` 为含 `center.json` 与 `pages/` 的私有候选目录。全量检查和题组分开记录。测试数据不包含在客户端包中。

```sh
# 按语言在同一集合中查找唯一原标题，跳过同语种同名页和共用下载目录
uv run python -m benchmarks.check_center_titles "$SOURCE"

# 先后两批真实来源，第二包在准备时指定第一包提交为 --from-commit
uv run python -m benchmarks.check_center_refresh "$PREVIOUS_BUNDLE" "$NEXT_BUNDLE"

# 实站两种协议，设置 BASE_URL、必要的 KB_CA_FILE，清除 KB_TOKEN_FILE
uv run python -m benchmarks.check_center_inventory --snapshot "$SOURCE" \
  --lan-readonly --qps 50 --originals

# 有人工审阅结论时，改用独立保管的审阅文件和批准时的 SHA-256
uv run python -m benchmarks.check_center_inventory --snapshot "$SOURCE" \
  --lan-readonly --qps 50 --originals \
  --guide-review "$GUIDE_REVIEW" --guide-review-sha256 "$GUIDE_REVIEW_SHA256"
```

- 增量回放在全新的临时库运行，检查前后原文、修订与哈希、改名和撤文行为、重跑零写入，以及变化页的索引任务。不会修改现有服务。
- 逐页清点需要该集合的文件、检索和正文授权。它对照快照，从 HTTP 和 MCP 枚举相同可见文件，按偏移连续回读固定修订并比较规范化文本。`--originals` 另行流式核对下载字节。`--qps` 是两个协议共用的速率。升级中索引、游标或来源变化时要在稳定版本重跑。个人密钥模式移除 `--lan-readonly` 并按[接入说明](../docs/AGENT-SETUP.md)设置密钥。
- 默认要求全部公开教程已索引、可读且没有未声明的提醒。工具不会从服务器或 `KB_GUIDE_REVIEW_FILE` 推断预期。两项审阅参数必须同时传入，不能与 `--internal` 合用。用独立批准记录中的 SHA-256 核对审阅 JSON 文件的原始字节，摘要应为 64 个小写十六进制字符。请勿用待核文件现场生成自己的批准摘要。
- 工具按 `center.json` 中的相对路径和 `sha256` 核对审阅结论。脱敏页用已准入副本的摘要。教程路径缺失、无匹配版本、判断未知、记录重复或回执不符都会失败。旧版判断只计入 `historical_decisions`。产品集合 `static/zh_CN/` 的有效判断单列 `other_collection_decisions`，本次不验证该集合。
- 每篇拦截页都要保留来源元数据。限定路径检索必须无正文，直接回读和统一 `search` 回读均须明确返回正文不可用的 409 错误。即使省略 `--originals`，也会核验拦截页的下载请求返回 410。带提醒的页仍需保留提醒、逐段读完。
- 使用审阅清单验收成功时，`held_verified` 与 `held_for_review` 相等，`notices_read` 与 `with_notices` 相等，`pages_read` 加 `held_verified` 等于总页数。启用 `--originals` 时 `originals_checked` 与 `pages_read` 相等。
- [48 题独立快照](center-cases.json)绑定特定修订，三种语言各含 15 道正题与 1 道缺证题。先冻结题组，再在检索服务上记录汇总。若已切换新来源，历史题组需在对应旧快照的独立环境执行。不要改动题目来迁就当前服务。

```sh
uv run python -m benchmarks.check_center --snapshot "$SOURCE" --offline
uv run python -m benchmarks.check_center --snapshot "$SOURCE" --lan-readonly
uv run python -m benchmarks.check_center --snapshot "$SOURCE" --lan-readonly --implicit
```

最后两条分别限定 `docs-center` 和省略集合。原样保留前五名，同语言且同路径才算命中页面。`direct_at_5` 要求某一条引用完整覆盖证据区间。`read_at_5` 按同一命中的起始行向前取 8 行、最多读 2,400 字符，再检查覆盖。单独统计缺证与协议不一致，退出码为零只表示协议与执行检查通过。标题直达率、自然问法命中率、证据覆盖率含义不同。

## 文件目录用例

[file-queries.json](file-queries.json) 包含 3 个合成权限配置、10 个文件修订和 18 个用例，覆盖原理图、模块、设计与代码源文件、同名歧义、版本、缺失原件和权限。所有产品、路径、提交与身份均为虚构测试数据。

1. 在独立测试目录中按 `assets` 导入元数据。`asset_id` 标识一个不可变文件修订，若服务自动生成 ID，保存与样例 ID 的映射。`filename` 取路径末段，`ext` 不带点。为每个 `available` 条目准备独立测试原件并记录字节数和 SHA-256。`reference_only` 只登记引用，`unavailable` 模拟登记过的原件不可读。JSON 不含二进制或下载链接。
2. 使用 `principal` 对应的 `principals` 配置，只把 `request` 送到 [HTTP 文件检索](../docs/FILE-CATALOG.md) `POST /api/v1/files/search` 和 MCP `find_files`。先用有权限身份查询，再用受限身份复测同一请求，覆盖缓存命中。
3. `expect.status` 是 HTTP 状态。成功时比较 `outcome`、`results` 中的修订 ID 集合（`asset_ids`）和含原件链接的 ID 集合（`original_link_asset_ids`），同时逐条比对 `kind`、`availability`、路径和版本。候选不得重复。对有链接的条目实际下载，校验字节数和 SHA-256。歧义只列可见候选，缺原件时可找到目录记录但不能给原件链接。
4. 显式请求未授权集合或缺少文件权限时，HTTP 应拒绝请求且不返回文件信息。MCP 应隐藏无权限工具或返回相同权限拒绝。省略集合时只在可见范围内找，不能通过候选、总数、目录或下载暴露其他文件。记录协议、用例 ID、实际结果和差异，不留凭据与签名链接。

## 在任意检出目录复现测试

`uv sync --frozen` 后运行 `uv run --frozen pytest -q -rs`。默认套件使用临时库和合成样本。部分测试还会检查相邻的 `nuxt-m5-docs`、`uiflow_micropython` 和 `m5stack-firmware-archive`。若已备好全部受控样本，可以从任意目录检出的项目根目录执行以下命令。`DOCS`、`UIFLOW`、`ARCHIVE`、`HARDWARE` 指向本地源仓库，`MANUALS` 指向有权测试的三份 PDF 所在目录。

```sh
(
  set -eu
  export KB_TEST_DOCS="$DOCS" KB_TEST_UIFLOW="$UIFLOW" KB_TEST_FIRMWARE="$ARCHIVE"
  export KB_MANUALS_DIR="$MANUALS" KB_DRAWING_DOCS="$DOCS"
  export KB_STRUCTURE_DOCS="$DOCS" KB_STRUCTURE_HARDWARE="$HARDWARE"
  export KB_FOOTPRINT_DOCS="$DOCS" KB_FOOTPRINT_HARDWARE="$HARDWARE"
  uv run --frozen pytest -q -rs
)
```

- 检查产品库及历史提交对象、[两份 UIFlow2 页面](../ops/expand_uiflow.py)和对应源码快照。固件测试需要[固定归档](../ops/prepare_firmware.py)的 16 MiB Git LFS 原件，只有指针时报告跳过。
- [三份手册](../ops/prepare_manuals.py)按文件名和摘要核验，仅在隔离库内处理。准备结构与扩展件使用同一固定硬件提交，详情见[导入说明](../docs/OPERATIONS.md#登记结构设计扩展模板和封装)。
- 请在完整报告中列出跳过项和缺少的来源。`pytest` 通过且存在跳过项时，不能推断相应真实文件已完成验收。网页、已部署服务与虚拟设备分别复测。

## 服务试点复验

从项目根目录执行。按[运行说明](../docs/OPERATIONS.md)准备试点清单。图纸、手册、结构与封装检查需要各自的扩展批次。以下命令访问 `BASE_URL`，使用 `KB_TOKEN_FILE` 中的个人身份与可选的 `KB_CA_FILE`。将运行结果存到仓库之外。合成测试和真实资料分别计分。

| 检查 | 覆盖 |
|---|---|
| `uv run python -m benchmarks.replay_files --live` | 在回环新建临时库，按 HTTP 与 MCP 回放 18 例并实际下载。此处的 live 表示独立服务进程 |
| `uv run python -m benchmarks.check_facts` | 对照 [30 个规格单元格](core-facts.json)，核对值、条件、单位、产品和出处 |
| `uv run python -m benchmarks.check_questions` | 回放 13 + 7 题，单事实、比较、枚举、冲突、文档定位和缺证单列 |
| `uv run python -m benchmarks.check_mcp` | SDK 握手、工具权限、检索一致性、原文引用和原件核验 |
| `uv run python -m benchmarks.check_held_out --live` | [非 Core 30 题](held-out-products.json)的双协议逐项比较。不加 `--live` 时传文档检出目录，运行临时库 |
| `uv run python -m benchmarks.check_semantic --live` | 对比[口语 27 题](products-semantic-blind.json)的完整响应、证据顺序、原始单元格与正文。加 `--suite field` 换成[另 16 题](products-field-blind.json)。将 `--live` 换成 `--verify-git DOCS` 核对 Git 快照和公开目录 |
| `uv run python -m benchmarks.model_trial DOCS` | 在固定公开题目和页面上记录本地候选。按[评估说明](../docs/EVALUATION.md)另行启用可计费的在线对照 |
| `uv run python -m benchmarks.file_hops` | 在合成库对比文件初查与两轮扩展，核对每步权限、选版、下载和停止条件。默认不用模型 |
| `uv run python -m benchmarks.check_identity OUT/plan.json MORE/plan.json` | 按可见产品名称和 SKU 验证范围、歧义与协议一致性，不能代替每个重量值的人工核准 |
| `uv run python -m benchmarks.check_cells BUNDLE` | 从[冻结的产品页目录](../docs/PRODUCT-SYNC.md)独立读取 656 页的 2,580 个规格单元格，核对重量、毛重、产品及包装尺寸和精确原文行。仅统计 661 页中有指定双列字段的页面，分别通过 HTTP、MCP 查询和回读 |
| `uv run python -m benchmarks.check_labels BUNDLE` | 按“产品名的字段名是什么”机械生成 7,469 个问题，覆盖 660 页、1,466 种纯文本标签。固定以首条结构化单元格和双协议一致为通过条件，另列段落、迟到、歧义、缺证与冲突。默认每秒最多 30 对请求，可用 `--pairs-per-second` 在 1 到 40 之间调整。需要独立的只读测试身份 |
| `uv run python -m benchmarks.check_counts BUNDLE --live` | 20 条有原文行的正例和 35 条数量、料号与工况反例。`BUNDLE` 是冻结的产品同步目录，控制组还要实际回读原文 |
| `uv run python -m benchmarks.check_counts BUNDLE --interfaces search --live` | 16 个引脚、接口和传感器字段对照及 49 个数量反例。另用 `--interfaces facts` 复验结构化入口 |
| `uv run python -m benchmarks.check_power BUNDLE --live` | 从冻结产品页独立抽取 42 处具名电流，核对 163 个正向问法和 336 个约束反例。每处正例需要同一行、状态、单位和完整读数，另经 HTTP 与 MCP 回读来源 |
| `uv run python -m benchmarks.check_drawing_refs DRAWINGS/plan.json --docs DOCS --live` | 110 份图纸线索，核对文件版、硬件版、来源与无原件链接 |
| `uv run python -m benchmarks.check_manual_refs MANUAL_SINGLE/plan.json MANUAL_SHARED/plan.json --docs DOCS --live` | 46 份手册、83 组引用。两组线索测试也可用 `--loopback` 建隔离库 |
| `uv run python -m benchmarks.check_structures STRUCTURES/plan.json CORE_MODEL/plan.json --docs DOCS --hardware HARDWARE --live` | 按 92 个实际文件的字节、许可与产品行验收。省略 `--live` 使用回环服务 |
| `uv run python -m benchmarks.check_footprints --live --client .venv/bin/kb` | 两种协议下真实执行 CLI。核对模板、SMD 封装、两份许可证与一份生成署名，以及错误版次和错误类型 |
| `uv run python -m benchmarks.check_uiflow` | 验证 API 声明行、未知方法和缺证。加 `--mcp` 用另一入口重跑，不执行设备 API |
| `uv run python -m benchmarks.check_handoff` | 回环临时库中模拟只写方与协作者，竞争同一版本后合并和回读 |
| `uv run python -m benchmarks.check_history DOCS` | 两次 Git 快照、元数据更新、回滚、删除、重建与恢复的临时库回放 |
| `uv run python -m benchmarks.check_product_sync DOCS` | 以十个历史提交演练[产品页增量更新](../docs/PRODUCT-SYNC.md)、两来源原子发布、旧引用和公开范围缩减 |
| `uv run python -m benchmarks.check_semantic --suite reserve --live` | 独立保留的[24 道新题](products-reserve-blind.json)，每次使用同一冻结快照、问题、证据与首位完整性规则 |
| `uv run python -m benchmarks.check_semantic --suite acceptance --live` | 独立冻结的[36 道验收题](products-acceptance-blind.json)，覆盖 41 款另外的产品与 24 个系列。只传问题和条数。每题须同时满足证据和双协议一致性要求 |
| `uv run python -m benchmarks.check_semantic --suite transfer-a --live` | [A 组 50 题](products-transfer-a.json)与 [B 组 50 题](products-transfer-b.json)独立编写，另一组用 `--suite transfer-b`。按源路径 UTF-8 的 SHA-256 首字节奇偶划分，两组共 111 个新产品。每组各 28 道规格、12 道正文、5 道澄清和 5 道缺证，沿用同一评分规则 |

数量、接口及电流工况回放可给 `check_counts` 和 `check_power` 添加 `--pairs-per-second 2`，限制每秒开始的成对查询。每对含 HTTP 与 MCP 各一次请求，独立回读另计。它不改变问题、通过条件或线上限额。多套同时执行仍会共享模型预算和身份配额。遇到 `model_budget`、`degraded`、`protocol_mismatch` 均以错误退出。保留该次结果，分开回放并核对用量记录。

### 成对查原表列出的规格

`uv run --frozen python -m benchmarks.check_labels "$BUNDLE" --adjacent` 对同一页相邻的两个可核对字段提一个问题，共 6,809 题。按上面单字段检查的规则排除重复列名、富文本、空值及过长文本，再在同一页内依序配对。可用 `--pairs-per-second` 控制每秒发出的问题数。每题分别请求 HTTP 和 MCP，固定用 `facts` 和 `retrieval=local`，不调用模型。

将 `--adjacent` 换为 `--separate`，对完全相同的 6,809 组字段改用“产品的甲是什么？乙是什么？”这一形式。两个问句仍在同一个请求中，第二句省略产品名。两轮的总数、快照和评分规则相同，这个对照只检查改变问法的影响。

必须返回恰好两项原表事实，按型号、SKU、修订、文件摘要、行号、列号、原字段和原值核对，顺序可不同。协议不一致、错源、缺项、多给结果、待澄清和冲突都单独计数。这个结果衡量按已知的表格字段取值，不代表能听懂口语或确认实物规格。自然语言的检索表现另见[独立中英文题集](#同一产品的两项证据)。

使用 `--missing` 时先核对 661 页都没有“测试占位字段”。在 660 个有样本的页面分别选第一项合格字段和占位名，正反各问一次，共 1,320 题。应返回 `insufficient_evidence`，准确指出缺的是哪一项，并且只给出另一项的原始单元格。此时 `found` 均为误报，冲突或只拒答也不算完全通过。用于检查一个已知值能否掩盖另一个缺项。这种合成问题无法估计真实业务的误答率。

### 检查默认跨库检索

给上面的 `check_labels` 加上 `--all-readable`，服务按测试身份的全部可读集合检索。应包含产品文档和同型号的原理图或 API 文档。命令只省略请求中的集合过滤，授权范围仍由服务决定。每道题都强制使用本地检索，并检查两种协议一致、没有使用嵌入或判定模型。单字段走 `search`，其余三组走 `facts`。

```sh
uv run --frozen python -m benchmarks.check_labels "$BUNDLE" --all-readable
uv run --frozen python -m benchmarks.check_labels "$BUNDLE" --all-readable --adjacent
uv run --frozen python -m benchmarks.check_labels "$BUNDLE" --all-readable --separate
uv run --frozen python -m benchmarks.check_labels "$BUNDLE" --all-readable --missing
```

按组记录题数、快照、可见集合、`scope`、`counts` 和未通过题的页号、行号。单字段的无参数版本保留服务默认的检索策略，比较前先确认两轮模型设置。若没有原理图或其他同名文档，这组测试无法覆盖跨库歧义。

### 原件逐件核对与恢复对照

设置 `RESULTS` 为私有结果目录，以下八个输入变量分别指向[准备命令](../docs/OPERATIONS.md)生成的目录。`CORE_MODEL` 只用于补齐 CoreS3 的元数据，已包含在 `OUT` 的交付检查中。确认服务身份只覆盖允许的集合。针对在用实例与恢复实例分别运行下列循环，切换实例时同时更换接入配置和结果目录。

```sh
umask 077
mkdir -p "$RESULTS"
set --
for batch in files pages ui-files drawing manual-singles manual-shared structures footprints; do
  case "$batch" in
    files) plan="$OUT/plan.json" ;;
    pages) plan="$MORE/plan.json" ;;
    ui-files) plan="$API_DOCS/plan.json" ;;
    drawing) plan="$DRAWINGS/plan.json" ;;
    manual-singles) plan="$MANUAL_SINGLE/plan.json" ;;
    manual-shared) plan="$MANUAL_SHARED/plan.json" ;;
    structures) plan="$STRUCTURES/plan.json" ;;
    footprints) plan="$FOOTPRINTS/plan.json" ;;
  esac
  set -- "$@" --batch "$batch"
  uv run python -m benchmarks.check_originals "$plan" > "$RESULTS/http-$batch.json" || exit 1
  uv run python -m benchmarks.check_originals "$plan" --mcp > "$RESULTS/mcp-$batch.json" || exit 1
done
uv run python -m benchmarks.compare_originals "$RESULTS" "$@"
```

比较两次结果时在 `"$RESULTS"` 后追加另一个目录。比较器核对集合、来源修订、路径、文档、修订及资产的联合摘要，还比对状态、大小和内容摘要。它要求两个实例来自同一份清单。独立初始化的库会生成新标识。首块时间从原件 GET 开始，端到端时间含选择、取件和校验。MCP 查询后仍由受保护的 HTTP GET 传输字节。

### 分别初始化的新库与升级库

两个库独立生成的文档与资产标识不同。对每个库分别运行上面的八批循环，每次都使用与本库匹配的输入清单。使用 `FRESH` 和 `UPGRADED` 指向两个结果目录，比较同一集合、来源提交和路径上的原件。

```sh
uv run python -m benchmarks.compare_originals "$FRESH" "$UPGRADED" --by-source \
  --batch files --batch pages --batch ui-files --batch drawing \
  --batch manual-singles --batch manual-shared --batch structures --batch footprints
```

- 每个库内部仍检查 HTTP 与 MCP 选中的文档、资产、修订和下载结果完全一致。跨库只比对来源、可用性、长度和内容摘要。重复来源、缺失来源摘要或原件不一致都会报错。旧报告无 `source_binding_sha256` 时请重新取件。
- `source_manifest_sha256` 是来源及交付内容的汇总摘要。`revision_differences_from_first` 按参数顺序列出各库相对第一个库修订号不同的记录数。试点返回 `[0, 1]`，差异为补齐 CoreS3 模型出处的修订。
- 此检查无法证明历史、许可关系、元数据和权限一致。验证备份恢复请省略 `--by-source`，保留全部库内标识的严格比较，另测撤权、撤回与历史引用。两个模式的汇总摘要不能替代 `kb backup` 给出的清单校验值。

### 更新与负载

[运行步骤](../docs/OPERATIONS.md)给出 `check_updates`、`check_idle` 和 `service_load` 的环境与参数。前者回放私有进度更新对可见检索的影响。后两者使用已部署的试验服务，先核对目标和测试时间。下载指标与检索负载分开统计。

对于获准的 HTTPS 免登录环境，可分别运行以下两种模式。默认 `auto` 保留原来的 8 个场景。只有 `local` 显式限制四类内容请求，并校验预热与正式测量的每次响应均为本地且两个模型都未参与。文件请求的参数不变。所有模式均保留原有的请求调度、校验、计时与丢弃统计。

```sh
uv run --frozen python -m benchmarks.service_load --lan-readonly --seconds 1800 --qps 50 --concurrency 8
uv run --frozen python -m benchmarks.service_load --lan-readonly --seconds 60 --qps 50 --concurrency 8 --retrieval local
```

`total.retrieval.routes` 和各组的同名项按响应计数。模型参与包含命中缓存的响应，付费调用以服务计量和提供方账单为准。检查 `warmup` 和 `total` 两处错误，并单独报告 `fast.end_to_end_ms.p99`。快速组不含电源手册多跳场景。局域网身份按来源限流，默认每分钟 6,000 次。

每分钟进度中的 `interval_scheduler_ms` 统计计划时刻到任务入队的时间，`interval_queue_ms` 统计入队到真正发送，`interval_dispatch_ms` 是前两段合计。`interval_service_ms` 从客户端发起请求量到收到响应，含网络与客户端等待。`interval_end_to_end_ms` 从计划时刻量到收到响应。各项按本分钟完成的请求分别计算分位数，不能把两项 p99 直接相加。未能入队的请求列入 `interval_dropped` 和总错误数，最终统计还包括队列排空期间的响应。复测时保留原失败轮次，单独记录测试机和服务端的并发工作。

### 并行模拟三类读者

在固定的 v3 产品、UIFlow2、中英文产品页和内部文档快照上测量同时阅读的影响。先单独跑一轮主负载，再使用相同的机器和参数加入 `--mixed-readers`。此选项只接受 `--profile products-v3 --retrieval local`。示例合计目标为每秒 90 次，连接池容纳 8 个主请求和 3 个辅助请求。分开运行两轮，留意同一身份最近一分钟的限额。

```sh
uv run --frozen python -m benchmarks.service_load --lan-readonly \
  --profile products-v3 --retrieval local --mixed-readers \
  --seconds 60 --qps 50 --concurrency 8 >"$MIXED_REPORT" 2>"$MIXED_PROGRESS"
```

预热前，程序用 HTTP 和 MCP 分别核验 6 个 UIFlow2 方法、6 个内部文档问题、1 次英文产品页定位和 1 次固定修订的正文回读，共 28 次。检索必须明确走本地路径且两个模型都未参与。回读只传 `read`，要求引用指向已核对的同一文档、资产、修订、文件摘要及第 82 行，首行须为 Flash 16MB 表项，响应中应无检索元数据。MCP 文本也须与结构化输出一致。认证、证据或协议不合格会在加压前停止。

正式计量期间，三路各自顺序交替调用 HTTP 统一检索与 MCP 的 `search` 工具。下次发送时间以该路上次实际发出时刻为准，遇到慢请求不会追发。每次都比对预检时的完整响应，包括排序、引用和索引世代。运行中更新快照会导致核验失败。报告仅保留统计和固定错误类别。

| `mixed_readers.groups` 下的分组 | 请求内容 | 每秒目标数 |
| --- | --- | ---: |
| `uiflow` | 轮询 UIFlow2 方法并核对首条标题 | 12 |
| `internal` | 轮询内部服务说明并核对首条出处及路由 | 10 |
| `read` | 按预检锁定的修订和行号读回原文 | 18 |

主请求的到达计划、排队、排空时间和 `total` 均独立统计。各辅助组单列实际发送数 `sent`、窗口内完成数 `completed_in_window`、协议计数、错误数及往返耗时 `service_ms` 的 p50、p95、p99 和最大值。截止后才收到的响应计入延迟和错误，不能补足窗口内的完成数。各组均须零错误，窗口内至少完成两轮全部问题且达到目标量的 90%（向上取整）。60 秒时三组最低完成数依次为 648、540 和 972。总判定 `passed` 还要求主负载通过原有检查。

各组的 `start_lag_ms` 是实际发送时刻相对该次计划的延迟，包括上一请求未完成、客户端核验和调度等影响。`service_over_period` 统计往返时间超过单次发送周期的请求数。`service_overrun_mean_ms` 对每个已发请求计算超过该周期的毫秒数，未超时时按零计算，再对全部已发请求取平均值。最后一个请求也计入，不能据此直接推算漏发数。

在隔离服务打开 `KB_SERVER_TIMING=1` 时，查看每组 `server_timed`、`server_app_ms`、`server_audit_ms` 和 `audit_over_period`。它们分别表示可拆分计时的响应数、应用处理时间、审计等待时间和审计等待本身超过该组发送周期的次数。审计包括写入前排队及提交，无法单凭该值测得磁盘延迟。缺失或格式不符的计时头不参与拆分，计时数为零时两个分位数字段为 `null`。所有计时都与响应核验分开统计，不影响通过条件。

## 历史实验

| 材料 | 复用限制 |
|---|---|
| [主评测 13 题](queries-13.json) | 只发送原始 `query`，独立复核评分依据。`local` 含提示，部分 `expect` 与快照冲突或缺少具体值 |
| [口语 7 题](synonym-queries.json) | 全部针对 CoreS3，缺少逐题标注。需补可答性、产品版本和引用 |
| [FTS5 脚本](fts_bench.py) | 在仓库根目录运行 `uv run python -m benchmarks.fts_bench COPY`，传入获准使用的旧 SAG-Wiki 数据库副本。仅测重复短词的 SQLite 只读吞吐，未验证命中或端到端延迟 |

原始逐题结果未收录。不要将历史数字与新版服务的验收结果合并。
