# 在本地预检各来源的 Git 变化

准备同步前，用 `ops.source_status` 比较已发布提交与候选提交，决定哪些来源值得先复查。在项目检出目录用已安装项目依赖的 Python 运行。命令只读指定本地仓库的提交和树信息，无需服务账号，不联网、不更新索引或发布状态。

## 选起点和目标

从各自的发布记录取已发布的完整 Git 提交号。增量发布后，未变文章可能保留旧修订，不能用抽到的某篇文章代替整次发布的起点。目标也要固定为本地已有的完整提交号，接受 40 或 64 位小写十六进制。首次导入没有起点时，直接走对应的完整准备流程。

每个 `--check` 依次给来源、本地仓库根目录、已发布提交和目标提交。即使共用仓库也可分别指定起点和目标。若产品基础组和扩展组起点不同，再加一组 `--check products-docs`。请在受控环境中自行设置示例变量。

```sh
python -B -m ops.source_status \
  --check internal-docs     "$PORTAL" "$PORTAL_OLD" "$PORTAL_NEW" \
  --check products-docs     "$DOCS"   "$PRODUCTS_OLD" "$DOCS_NEW" \
  --check product-media     "$DOCS"   "$MEDIA_OLD" "$DOCS_NEW" \
  --check product-languages "$DOCS"   "$LANGUAGES_OLD" "$DOCS_NEW" \
  --check docs-center       "$DOCS"   "$GUIDES_OLD" "$DOCS_NEW" \
  --check uiflow2-docs      "$FLOW"   "$FLOW_OLD" "$FLOW_NEW"
```

## 看结果再做决定

JSON 的 `checks` 按传参顺序排列。`categories` 统计两棵树间的全部变动，`hits` 只统计影响该项的已识别变动。移动拆成旧位置删除 `D` 和新位置新增 `A`，修改记为 `M`。`same_commit` 表示两端提交号相同。`not_checked` 列出未指定的来源类型，工具无法知道同一类型是否还有其他发布起点。

| 退出码 | 总状态 | 下一步 |
| --- | --- | --- |
| 0 | `no_input_diff` | 所选项未发现匹配的 Git 输入差异。`outside` 仍会计数，代表当前输入树以外的变化。 |
| 1 | `review` | 有匹配的变化，或 `unknown` 提醒复核无法分类的路径、格式、链接或子模块。用对应工具准备并预览。 |
| 2 | `unverified` | 至少一项无法核实。按 `reason` 核对来源名、根目录、对象是否齐全和历史。参数格式错误也返回 2。 |

只要存在无法核实的项，总状态优先返回 2。浅克隆、嫁接的历史、非祖先起点、缺少预期顶层目录都需先核对。命令忽略本地替换引用，不打印仓库路径、提交号、文件名、正文和 Git 的错误原文。

| 来源 | 值得复查的内容 |
| --- | --- |
| [内网文档](PORTAL-SYNC.md) | 文章和导航目录，单独调整入口别名也会提示。 |
| [中文产品](PRODUCT-SYNC.md) | 中文产品目录、已知产品目录树及独立产品页。 |
| [产品附件](PRODUCT-MEDIA.md) | 产品页与目录、中文协议页、中文树内可能引用的图片和 PDF。含[外语补充来源](PRODUCT-MEDIA-SUPPLEMENT.md)的线索。`product-media` 是预检分组。 |
| [英日产品](PRODUCT-LANGUAGES.md) | 英日产品页、中文归属页和三语目录。 |
| [公开教程](CENTER-SYNC.md) | 产品树以外的三语 Markdown、产品目录、起始页、下载目录及其加载器。仅教程正文变化不会标为产品页变化。 |
| [UIFlow2](UIFLOW-SYNC.md) | RST、中文译文、Markdown 补充、板型表、示例和许可声明。 |

## 预检的范围

只比较首尾两棵树，忽略未提交修改、暂存区和期间已撤销的改动。这里只按已知路径保守分类，未核验仓库身份、正文、附件引用关系、文件对象完整性、授权或实际收录情况。新增产品目录需连同目录清单复核。即使没有命中，推进发布版本仍需执行原有完整准入流程。

Git 没有变化时，远端同一链接下的附件仍可能被替换。实际站点、外部附件和独立维护的筛查策略需按各自流程另行核验。
