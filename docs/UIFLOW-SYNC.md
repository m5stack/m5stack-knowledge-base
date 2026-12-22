# UIFlow 编程指南、示例与版本更新

读者可在同一个检索入口中用 `UIFlow2 IMU.getAccel`、`UIFlow2 M5Label.set_text` 搜索方法。查积木工程时用准确文件名或路径，例如 `examples/hardware/imu/imu_cores3_example.m5f2`。需要区分同名硬件时，用 `collection=uiflow2-docs`、`family=hardware` 或 `family=unit` 缩小范围。返回行号、修订和摘要后，通过相同的文档及修订 ID 回读，取件后核对文件 SHA-256。

| 资料 | 位置与用途 |
| --- | --- |
| UIFlow 1.x 和 2.x 的产品教程、平台入门 | 由 [公开文档同步](CENTER-SYNC.md) 维护，集合 `docs-center`，按 `family=uiflow` 或 `family=uiflow2` 和语言选择 |
| UIFlow2 编程指南 | `uiflow2-docs` 的 `api_reference`、`tutorial`、`reference`。英文页沿用 `static/zh_CN/uiflow2-docs/`，判断语言请用 `locale` |
| 中文译文摘录 | `localized/zh_CN/uiflow2-docs/`，仅含能与当前同主题英文段落或表格对应的官方译文。缺少中文说明时回查英文页 |
| 示例 | `examples/` 下的 `role=example`。Python 提供行号检索和原件。积木工程 `.m5f2` 提供 JSON 原件，按文件检索。两者均未经运行，适用机型和固件需另行验证 |
| 板卡能力数据 | `quick-reference/board-capabilities.md` 供阅读，配套的 `board-capabilities.json` 供取件 |
| 许可 | `licenses` 下的 `UIFlow2/<完整提交>/LICENSE` 和 `COPYRIGHT.md`，应随副本保留。取件身份需要相应的 `files.read` 权限 |

## 固定来源

从 M5Stack 的 `uiflow_micropython` 官方 `develop_m5things` 选择已经审核的完整 Git 提交。准备过程仅访问本地 Git 对象。它不读取工作区修改、站点的忽略目录或测试项目，也不运行 Sphinx、导入固件模块、解析外部资源或跟随下载链接。目录索引、未发布页面、空占位、贡献模板和无关媒体不进入正文。

每条记录的 `path` 是知识库路径，`path_in_repo` 与 `commit` 标识所用 Git 来源。`sha256` 总是对应实际提供的文件。`source` 标明原件、Markdown 投影、中文摘录及筛查副本。候选包 `uiflow.json` 内另有 `input_sha256`，中文摘录附同主题 `docs/locales/zh_CN/LC_MESSAGES/<主题>.po` 的 `translation_sha256`。`duplicates` 保留重复示例路径到唯一取件路径的对应关系。

- 每个主题以 `docs/source` 的 RST 为基础。转换保留原行序，标题、声明和表格行定位到各自起始行。表头与该行数据一起显示。外部引用和资源均不展开。
- 含动态类文档的主题使用同一提交的 `tools/knowledge-base/uiflow2-coder/docs`。只按明确的类标题补全方法名，保留原参数。预生成页漏掉的显式声明单独保存为 `*.additional.md`，行号指向 RST。
- 中文摘录逐段匹配当前英文，保留英文标题和方法上下文，沿用英文输入行号。跳过空译、模糊、废弃、冲突和无法对齐的条目。不能据此认定全部英文段落均有翻译。
- 文档中的疑似凭据、私有地址等以 `[REDACTED]` 标识。示例筛查包含 Python 语法、Blockly 片段、敏感字段和部分机型矛盾检查。命中风险时整份示例暂缓收录。已识别的错配版本按文件路径和摘要隔离。筛查可能误拦，仍需核对候选来源和变更清单。

公开资料还需检查[临时签名链接](PRODUCT-SYNC.md#临时签名链接)。准备或读取候选时提示需脱敏的，先在来源方完成复核。

## 准备与复核

使用安装了项目依赖的 Python，在源码根目录运行。`REPO` 为本地上游仓库，`TARGET` 为完整提交，`BUNDLE` 是源仓库外尚不存在的私有目录。`PREVIOUS` 填运行库上次同步的完整提交。旧 26 篇试点升级时填 `2d611096d6fa7b8729d16129e175490e06b010c6`。仅空库首次导入可省略 `--from-commit`。

```sh
umask 077
python -m ops.uiflow_sync prepare "$BUNDLE" "$REPO" "$TARGET" \
  --from-commit "$PREVIOUS" > "$PREPARE_REPORT"
```

报告给出文档类型、语言、唯一文件数、跳过原因以及清单的 `bundle_sha256`。只传输完整候选目录，在服务器上核对 `uiflow.json` 与受信准备报告中的 SHA-256 一致。用正式版本的源码和指向目标库的 `KB_HOME` 生成只读预览，报告及备份保存在私有新路径。

```sh
python -m ops.uiflow_sync preview "$BUNDLE" > "$REVIEW"
```

复核 `target`、`previous`、`bundle_sha256`、`changes`、`skipped` 和 `new_notices`。任何 `blocked` 项都需要先处理。检查新增及变化的示例、翻译覆盖、筛查标记、保留路径和撤回清单。未经复核的清单不能单独证明上游真实性。首轮迁移只接收原先已审核的来源、路径和摘要。管理员手工撤下的路径及其内容不会自动恢复。

## 发布和回读

审核通过后，使用此次非空 `preview_sha256` 作为 `APPROVED`。先按[备份与恢复流程](OPERATIONS.md#备份恢复与撤回)建立可恢复备份。

```sh
python -m ops.uiflow_sync apply "$BUNDLE" --expect "$APPROVED" > "$RECEIPT"
kb worker --once
kb verify
```

运行库已有工作进程时，可等它完成本批索引后再校验。仅在逐项确认上游撤文时才为 `apply` 增加 `--allow-withdrawals`。撤文同时关闭该文档及历史修订的访问，未来同路径的新文档取得新身份。现有文档更新沿用原身份，先前修订仍可按 ID 回读。

候选内容、文档状态、许可或快照水位有变化时，重新预览。每次更新都需要准备新的固定提交。未变化页面沿用首次发布的精确提交、内容和许可。预览后重复发布相同快照时应看到 `published=0`、`withdrawn=0`、`snapshot_changed=false`。该命令组仅执行一次，没有启动自动轮询。

检验时用实际读者权限经 HTTP 和 MCP 各查一次 API，核对文档 ID、引用行、固定提交和文件摘要。另取一组 Python 与积木示例，验证 Python 正文可读及两份原件逐字节匹配。`tests/test_uiflow_sync.py` 包含可离线重放的 Git、筛查、读写和撤回测试。

## 可选的同主题示例导航

为 `prepare` 添加 `--topic-examples` 后，准备报告会列出 `example_topics`。复核 `uiflow.json` 的 `topic_examples`、整包摘要和预览的 `topic_examples_changed`。导航只说明示例与本页同主题，具体方法及机型仍需看原文和脚本。另见[取件与证据范围](QUERY.md#回读附件和示例)。

开启后，先按同一提交的 RST 中 `literalinclude` 的完整相对路径关联已收录的 Python 示例。积木还须在 RST 明写文件名、与脚本同目录同名且文件名唯一，并通过相同的收录审核。

缺少上述指令时，只有 [`_REVIEWED`](../ops/uiflow_navigation.py) 登记的原文和脚本可补充 Python 入口。准备时在同一 Git 快照内复核双方路径、完整 SHA-256、引用行和收录状态。无关页面更新不影响关联，改名、内容变化或撤下会使相应登记失效。

- `hardware/usbhost` 的鼠标示例与同目录配套脚本须同时通过，配套文件名须唯一。相机示例单独核对。
- `module/ain4`、`module/hmi`、`module/plus` 和 `unit/tmos` 通过完整内嵌程序与独立脚本的比对登记，存在重复脚本时暂缓关联。

更新登记前，回到同一固定提交复核正文中明确的文件路径和配套关系。对内嵌示例，按登记的首末行提取整段并去除公共缩进，离线核对其 `ast.dump(ast.parse(...))` 与整份脚本一致。记录双方原始字节的 SHA-256，`rst_line` 指向正文引用行或完整程序首行。准备与检索不会为导航导入、运行示例或按相似名称扩展关联。

同一上游提交、页面内容和清单覆盖范围未变时，可以重新预览并批准导航变更。仅变更导航时 `published=0`、`snapshot_changed=true`，正文、行号、原件和索引任务保持不变。更新后重新备份，恢复时仍核对快照。复用旧格式候选或下次准备省略 `--topic-examples` 会在批准发布时清除导航，即使来源提交相同。需要保留时每次准备都带此选项。失效、未授权或已撤下的示例不会随检索返回。

## 复核译文与方法声明

同一方法可能同时出现在英文原文和中文摘录中。检索或回读时，`citation.method_notices` 仅列出当前引用行范围内需要复核的方法。文件详情的 `method_notices` 列出整份文件里的提示。每条提示给出方法、起止行和原因，并设 `review_required=true`。保留原文和提示，避免直接根据有疑问的译文生成代码。

| 原因 | 处理方法 |
| --- | --- |
| `conflict` | 说明和方法声明有冲突。核对同一版本的英文原文、实现和返回值。两种语言也可能有相同的错误。 |
| `omitted_qualifier` | 中文缺少限定词，按方法和参数核对具体对象。 |
| `omitted_range` | 摘录省略了范围，不要把默认值当成上下限。 |
| `uncertain_rendering` | 数字排版有疑问，检查对应版本源码再确认取值。 |

标记按已提供文件的 SHA-256 和声明行绑定。若本次结果已包含复核过的同版英文声明，并且读者有正文权限，中文提示的 `english` 字段会给出可回读引用，网页显示「核对英文声明」。指定仅搜中文或英文结果不在返回范围时，不附加引用。服务端不依据方法名改写内容，不把另一份文件的正文或路径加入提示。

复核新版本时，逐一比对[已标记的声明](../kb/uiflow_review.py)、英文段落、中文摘录和来源行。文件字节变化后需要重新审阅。没有提示不保证文档完全正确。

## 全量声明回放

`benchmarks.check_uiflow_sync` 先从已审核候选包独立提取英文 API 的点式标题，再通过默认搜索入口逐一查询。首条结果须为同一声明，匹配大小写、文件 SHA-256 和起始行。脚本只验证文档检索。输出包含逐条预期、实际摘要和耗时，保存在私有目录。它不会取回或运行示例程序。

设置 `BASE_URL`、`KB_TOKEN_FILE` 及必要的 `KB_CA_FILE`。在允许免登录的 HTTPS 局域网内也可使用 `--lan-readonly`。`BUNDLE_SHA` 取自受信准备报告的 `bundle_sha256`。

```sh
python -m benchmarks.check_uiflow_sync "$BUNDLE" --expect "$BUNDLE_SHA" > "$HTTP_REPORT"
python -m benchmarks.check_uiflow_sync "$BUNDLE" --expect "$BUNDLE_SHA" --mcp > "$MCP_REPORT"
```

默认限制为 `uiflow2-docs`，加 `--mixed` 可检查帐号能见的全部集合是否影响排名。`--limit 10` 只检查前十条，报告中的 `available` 和 `total` 分别是候选总数和实际执行数。
