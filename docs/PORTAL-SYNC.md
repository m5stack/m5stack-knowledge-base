# 内网文档的更新与撤稿

`internal-docs` 收录内网文档 Git 仓库中 `doc/` 及其子目录里的 Markdown。用仓库中已发布的完整提交准备候选。源站和知识库各自发布，更新前先核对线上页面范围。产品资料与公开文档中心有各自的集合和发布流程。

## 准备候选

在安装了项目依赖的知识库源码目录执行。将 `DOCS` 指向授权的源仓库，`TARGET` 设为要发布的完整提交号。将 `BUNDLE` 设为代码仓库以外、仅经办人员可读的全新目录。首次导入时执行下列命令。

```sh
umask 077
python -m ops.portal_sync prepare "$BUNDLE" "$DOCS" "$TARGET"
```

后续更新从上一次成功发布的回执中取 `target` 作为 `PREVIOUS`。即使这次只改了一篇文章，也要为整个目录生成新候选。不要拿某篇旧文章的 `source_rev` 代替上一次整库快照。

```sh
umask 077
python -m ops.portal_sync prepare "$BUNDLE" "$DOCS" "$TARGET" --previous "$PREVIOUS"
```

- 准备步骤只读指定的本地 Git 提交，检查上次发布的提交是否为目标的祖先。未提交文件、外部附件和链接目标都不会入库。遇到无效路径、Markdown 符号链接、缺失的 Git LFS 文件或空快照会停止。
- 新目录自动纳入，`family` 取一级目录，根目录文章归入“综合”。标题优先取文章一级标题，缺失时使用文件名。重名文章补充目录或相对文件名。角色和别名根据标题、文件名和常见术语提取，新主题可通过路径或标题查找。
- 候选包含 `portal.json` 和 `pages/`。对命中的账号、密码、密钥、授权头、订阅或分享凭据等用 `[REDACTED]` 替换，保留行号。处理过的文件以副本的字节计算 `sha256`，`original_sha256` 只记录原始摘要。普通服务和附件链接保留在正文里。
- 逐条核对新增和改动，特别检查凭据、个人资料、对外链接及截图引用。自动检测可能漏掉自定义格式，也可能遮盖示例。发现问题应暂停发布，修订来源或筛查规则后重新准备。候选、差异、回执、备份和原始文档均需保密，勿提交到代码仓库、公共记录或外部模型。

## 审核和应用

通过受控渠道传送完整候选，核对 `portal.json` 的 SHA-256 与准备回执中的 `bundle_sha256`。在服务端使用对应版本的代码，确认 `KB_HOME` 已指向目标库。为 `REVIEW`、`RECEIPT`、`BACKUP` 和 `BACKUP_RECEIPT` 选择私有新路径。备份目标目录应由备份命令创建。

```sh
umask 077
python -m ops.portal_sync preview "$BUNDLE" > "$REVIEW"
```

检查 `previous`、`target`、`selected`、`redacted`、`skipped` 和 `changes`。预览不写库。`blocked` 非空时无法批准，需先排查版本不符、原件损坏或手工撤回。预览失败不应继续应用。

| 预览结果 | 发布行为 |
| --- | --- |
| `unchanged` | 保留文档、修订、原始来源提交和索引 |
| `added` | 创建新文档并排队解析 |
| `content` 或 `metadata` | 保持文档编号，生成新修订并排队解析 |
| `renamed` | 同一语言的新旧路径唯一匹配，且内容和脱敏前摘要都一致时保留文档编号 |
| `withdrawn` | 需显式批准撤下。发布后旧文档及其历史修订不可读取 |

改名同时改内容、合并多篇文章、重复原文等情况可能显示为新增和撤下。核实每个旧路径都确实应撤下。来源撤下后再使用同一路径会建立新文档。管理员手工撤回会保留原路径，原样改名也不能自动恢复。

将通过审核的非空 `preview_sha256` 原样设为 `PIN`。先完成[备份与校验](OPERATIONS.md#备份恢复与撤回)，再应用。只有已逐条批准撤稿时才在 `apply` 的命令末尾附加 `--allow-withdrawals`。

```sh
python -m kb.cli backup "$BACKUP" > "$BACKUP_RECEIPT"
python -m ops.portal_sync apply "$BUNDLE" --expect "$PIN" > "$RECEIPT"
python -m kb.cli verify
```

命令返回非零状态时先停止，核实候选、上次发布和审批摘要。候选或已发布状态有变时需重新预览。清单和解析任务在同一事务内发布，保留正常运行的 worker。隔离演练可用 `python -m kb.cli worker --once` 排空队列。核实任务成功，再按 `internal-docs` 检索新增和修改页面，抽查原件摘要、引用行号、撤回状态及访问授权。首次开放前检查内网身份和 Agent 各自的集合权限。

每次发布由操作员或受控发布流程触发。若仅目标提交推进，快照跟进且页面不会重建。对相同候选重新预览并使用新摘要应用，预期 `published=0`、`withdrawn=0`、`snapshot_changed=false`。
