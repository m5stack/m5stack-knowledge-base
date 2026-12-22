# 查阅和更新英文、日文产品页

网页进入「文档中心 → 英日产品页」，也可以打开 `/#languages`。按语言和系列筛选，输入完整型号或 SKU。查询具体字段时加上原文的字段名。查产品规格仍从中文产品页开始。刷机步骤和开发示例在[产品教程](CENTER-SYNC.md)或 [UIFlow2](UIFLOW-SYNC.md)。

## 用同一个接口核对产品

每一行都是一次 `POST /api/v1/search` 或 MCP `search` 的参数。

| 目的 | 请求 |
|---|---|
| 看目录版本、收录量、语言和系列 | `{"mode":"catalog","collections":["product-languages"]}` |
| 对照两种语言 | `{"q":"U153 英文和日文产品页"}` |
| 查看英文规格表中印出的字段 | `{"q":"K128 英文产品页 Flash"}` |
| 查日文段落 | `{"collections":["product-languages"],"q":"CoreS3 電源","filters":{"locale":"ja"}}` |
| 指定共用 U037 的某款产品 | `{"q":"U037 英文产品页","filters":{"product":"M5Camera-F New"}}` |

只提供语言还可能指向教程或 API。需要严格限定时，使用集合名和 `locale`。引用前核对 `citation.product`、`sku`、`locale`、`source_rev`、修订和原文行号。`redacted` 表示回读的是脱敏稿。请保留 `language_notices` 中的相关提示，如同页涉及多个型号、混合语言、局部内容待补充或标题与目录名称有差异。

| `reference_match` | 如何解读 |
|---|---|
| `catalog` | 目录、路径或型号定位到页面。显示首段，标题和正文覆盖率可能同时为零 |
| `passage` | 关键词在标题或正文段落中有依据。优先检查同名规格表字段 |
| `candidate` | 多款产品共用此 SKU。先检查 `outcome=ambiguous` 和 `candidate_products`，指定产品全名后重查 |

英日产品页提供需核实的原文证据，使用独立的本地全文索引。该集合不提供结构化规格事实，不向外部模型发送标题或正文。

规格表中的列可能重名。例如 CoreS3 的英文对比表中有两列都写着 CoreS3，下一行分别标明 K128 和 K128-V1B。核对时将 `table_header`、可选的 `table_skus` 和 `snippet` 一起阅读。对应原件的行号分别在 `citation.header_line`、`citation.sku_line` 和 `citation.line_start`。网页可按 SKU 分行展示，展开「查看原文节选」可对照印刷顺序。看到 `table_notice=verify_columns` 或缺少列名时，请回读原表，不要按某一列猜测规格。

表格节选沿用检索正文的格式处理。链接保留文字，换行标记转成分隔符，图片引用或格式符号可能被省略。要核实图片、脚注或 Markdown 标记，请用引用中的修订号回读正文。

同一页的不同章节可能给同名功能列出不同指令。例如查询 `K118 英文产品页 Set Print Position` 时，如果首条命中指令表，服务会在同一修订内核对其他符合查询的表格行。找到同名功能和不同指令时，`outcome=ambiguous`，`clarification` 列出需要对照的行号。即使指定 `limit=1` 也会提醒。可改查 `K118 英文产品页 "Setting" "Set Print Position"`，再回读章节并对照协议手册。此检查只识别有明确功能列和指令列的表格，无法验证指令的实际作用。

### 核对中文页

有中文产品页正文权限且版本核对通过时，结果提供「核对中文页」。Agent 可从 `citation.zh_reference` 取 `doc_id`、`asset_id`、`revision`，放入 `search` 的 `read` 对象。从第 1 行回读，核对返回的 `citation.sha256` 和 `source_rev`。入口指向产品页开头，具体规格须再定位到对应字段。各语言的行号通常不同。

服务按目录路径、产品名、SKU、系列和经核准的中文原件摘要匹配。中文记录缺失、内容变更、撤回、尚未索引或没有正文授权时，不返回跳转。译文有独立修订。中文页已更新时，重新核对译文与中文的对应关系后才能恢复跳转。即使语言页字节没有改变，这次关联变化也会生成新的元数据修订。

```sh
uv run kb center --lan-readonly --mcp --languages
uv run kb query --lan-readonly --mcp --retrieval local 'U153 英文和日文产品页'
uv run kb query --lan-readonly --mcp --collection product-languages --filters '{"locale":"ja"}' 'CoreS3 電源'
```

## 按版本增量更新

1. 在开发环境准备 `nuxt-m5-docs` 的完整 Git 历史。按[中文产品同步](PRODUCT-SYNC.md)将两个中文来源发布到目标提交。两个中文快照必须一致。若只变更译文，中文来源也要推进快照。
2. 设置 `DOCS`、`TARGET` 和未占用的输出目录 `BUNDLE`。沿用上次英日产品页快照的完整提交号 `PREVIOUS`。首次发布省略 `--from-commit "$PREVIOUS"`。目录、文件和审批回执保存在私有工作区。

   ```sh
   umask 077
   uv run python -m ops.product_language_sync prepare "$BUNDLE" "$DOCS" "$TARGET" --from-commit "$PREVIOUS"
   ```

3. 核对 `target`、`skipped`、`locales`、`notices`、`screened` 和 `product-languages.json` 对应的实际内容。将经核准的 `bundle_sha256` 独立保存为 `APPROVED_BUNDLE`。仅将核对过的包传到发布机。不要从收到的文件自行生成批准值。
4. 在服务的环境和 `KB_HOME` 下预览。若存在 `blocked`、异常撤文或无法对应的中文产品，先处理来源。检查新增、内容和元数据修订。仅在审核通过后使用此轮的 `preview_sha256` 作为 `APPROVED_CHANGE`。确需撤文时逐项核实并显式加 `--allow-withdrawals`。

   ```sh
   python -m ops.product_language_sync preview "$BUNDLE" --bundle-sha256 "$APPROVED_BUNDLE"
   python -m ops.product_language_sync apply "$BUNDLE" --bundle-sha256 "$APPROVED_BUNDLE" --expect "$APPROVED_CHANGE"
   ```

5. 等待索引任务完成，再次预览应无变更。通过现有授权机制分配读权限。公司内网访客需由部署者在 `KB_LAN_COLLECTIONS` 中明确加入 `product-languages`，保留原本的受信网段和主机限制。用普通读者身份验收。

   ```sh
   uv run python -m benchmarks.check_product_languages --bundle "$BUNDLE" --bundle-sha256 "$APPROVED_BUNDLE" --compare-zh --qps 30 --progress
   ```

验收按页对比 HTTP 和 MCP 的文件列表、取件元数据、固定修订正文、首段检索和原件字节。`--compare-zh` 另外要求中文正文权限，逐条核验对照引用的修订、型号、摘要和可见路径。`--sample` 只做抽样深查。目录或索引变化时应先核实，再用稳定快照重跑。
