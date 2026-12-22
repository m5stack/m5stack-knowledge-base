# 网页验收

网页使用同源 HTTP 接口。主动登录后使用 HttpOnly 会话，获准的公司内网可免登录浏览指定资料。静态资源由服务的 `/` 和 `/static` 提供，无需前端构建、第三方脚本或外网字体。`logo.svg` 和 `favicon.ico` 来自 M5Stack 官方品牌资源，仅用于此项目的页面身份。

## 隔离浏览器回归

在仓库根目录执行。首次使用 Playwright 时需要安装对应的浏览器。测试会创建临时目录、合成原件和随机身份，运行一次解析任务，并通过真实回环 HTTP 服务执行浏览器操作。退出时删除临时库。

```sh
uv sync --frozen
uv run --no-sync --with playwright==1.64.1 playwright install chromium firefox webkit
uv run --no-sync --with playwright==1.64.1 python -m tests.web.browser
uv run --no-sync --with playwright==1.64.1 python -m tests.web.browser --browser firefox
uv run --no-sync --with playwright==1.64.1 python -m tests.web.browser --browser webkit
```

可追加 `--screenshots tests/web/.artifacts/chromium`，为每种引擎使用不同目录。检查 1440、1024、768、390、320 像素宽的页面，另用 390 像素宽的触控上下文复测核心操作与减少动态效果设置。触控模拟不能代表实体手机浏览器。

[18 条文件用例](../../benchmarks/file-queries.json)与 HTTP、MCP 使用同一份合成清单。16 条通过界面填写问题和筛选条件，核对请求、候选标识与下载按钮，对其中 7 份可下载文件逐字节校验。其余两条先检查相应入口不可选，再通过浏览器的同一会话核对接口拒绝。另测口语查找、过期游标重查、网络中断重试、旧修订重放及会话撤权后的取件拒绝。

协作回归覆盖上传、条件更新、冲突草稿、日报作者与日期、仅写入角色和回执。检索回归覆盖片段与正文分别授权、按行定位、分页和待解析提示。管理回归覆盖创建集合、密钥发放及撤销、规则发布与查询的分离授权、过期基准拒绝、冲突与复审提醒。

“预览原件”使用 `files.read`。在用户点击时按固定资产标识重新取件，校验长度，在支持 Web Crypto 的环境中同时检查 SHA-256。仅支持白名单内不超过 1 MiB 的 UTF-8 文本文件，最多显示前 64 KiB 的完整字符，HTML 等标记按原样显示。“读正文”独立检查 `text.read`，读取已解析的指定修订。回归覆盖单独授权、超限、截断处的多字节字符、点击前无取件请求以及撤权后预览拒绝。

## 产品附图和 PDF 页码

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.media
```

这组回归在隔离的回环服务中使用合成资料，默认在 Chromium、Firefox、WebKit 各测 320 和 1440 像素宽度。可追加 `--browser chromium --width 390` 单测，或用 `--screenshots tests/web/.artifacts/media` 留存截图。PDF 测试直接构造固定修订的提取结果，验证浏览器读取和定位流程，不调用 OCR 服务。

- 从文件列表点按预览图片。只允许授权的产品资料，重新核对修订、实际字节数、SHA-256 和格式。关闭弹窗立即释放预览地址。权限变化、长度或摘要不符、伪装成图片的标记均应停止预览。
- 超大图纸和大幅动图只允许显式下载。网页预览限制为 16 MiB、6400 万像素、单边 32768 像素，GIF 另限 8 MiB。需要能使用 Web Crypto 的安全上下文，且服务仅在 `img-src` 中允许 `blob:` 图片。
- 从 OCR 引用直达对应物理页，按页切换、跳转或回到引用页，检查空页、超长页的 Unicode 偏移量和重试。正文和文件分别授权。限制复制的原件不显示读正文入口，待复核引用只保留来源提示。网页显示已提取文字，下载原件后可用 PDF 阅读器核对版面。

## 内部文档、嵌软规范与公开产品教程

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.center
uv run --no-sync --with playwright==1.64.1 python -m tests.web.unified
uv run --no-sync --with playwright==1.64.1 python -m tests.web.handbook
```

`center` 在隔离的回环服务中运行 Chromium、Firefox 和 WebKit，默认各测上述五种宽度。可用 `--browser chromium --width 320` 单测，用 `--screenshots tests/web/.artifacts/center` 保存截图。用合成页面检查目录版本与刷新、按语言和栏目筛选、正文检索与定位、分页、在线版链接、服务入口目录、脱敏副本下载及不同身份的可见范围。只对请求失败、伪造链接和分类下线模拟响应。测试不访问外站或模型。

`unified` 和 `handbook` 在本机拦截请求，用合成响应检查交互。实际检索质量与收录的资料需另行核验。

- `unified` 测试一句话同时查规格、原件与内部文档，检查正文授权、集合切换、过时响应和分页。可用 `--browser chromium` 单测，默认覆盖五种宽度。
- `handbook` 从 `#handbook` 打开嵌软规范，核对原站分类审核状态、重点项、引用、共用手册、PDF 页码和附图。复测筛选条件不符、正文或附件摘要变化、权限撤回以及重试。支持与 `center` 相同的浏览器和宽度选项。

## 身份、密钥与 Agent 接入

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.access
```

默认在 Chromium、Firefox、WebKit 各运行 320 与 1440 像素宽的窗口。可用 `--browser chromium` 单独验收，或用 `--width 320 --width 390 --width 768 --width 1024 --width 1440` 复查五种宽度。可加 `--screenshots tests/web/.artifacts/access` 将截图保存在本地。测试不记录登录密钥，也不截取一次性密钥弹窗。

- 在临时回环服务上以仅原件、读者、协作者、审计员、仅可管理写入及完整管理员身份登录。检查锁定的管理入口、身份切换、管理链接和服务端拒绝。按集合配置独立权限，并单独检查文档、目录、有效期和全局管理选项。
- 实际签发、使用、轮换与撤销密钥，检查旧会话立即失效，浏览器地址、历史状态、网页存储和关闭后的文档中均无明文。模拟读取集合失败和剪贴板不可用。
- 通过同源 MCP 服务完成初始化及工具清单查询，按身份核对可用工具。校验 Skill 压缩包的 SHA-256、文件名和四个条目，损坏的包不触发下载。测试不执行压缩包中的脚本。
- 使用合成 Markdown、实际标题索引和本地模拟的模型 HTTP 响应，检查未启用、索引不完整、已就绪、已降级和 UTC 日用量。另用合成响应检查旧服务缺少报告时的提示。此项不连接模型供应商。

## 内网免登录回归

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.lan
```

使用真实回环 HTTP 服务、临时端口、合成产品文档和测试身份。免登录仅对这次回环连接和测试集合开放。默认在 Chromium、Firefox 和 WebKit 各跑 320 与 1440 像素宽度。可用 `--browser`、`--width` 和 `--screenshots`，参数与 `tests.web.access` 相同。只截图合成目录和空登录表单。

- 不建立登录会话，检查内网只读提示、页头「登录」、文件分享直链、原件字节、规格与原文、六个基础只读 MCP 工具、按权限提供的 `docs_center` 和 Skill 下载。
- 检查 `#login`、`#admin`、`#keys` 和 `#retrieval` 的登录目标，返回免登录浏览，读者、管理员与协作者的切换，以及退出后其他标签页的权限清理。
- 使用无效 Cookie 和错误密钥检查拒绝，再模拟登录响应未设置 Cookie，确保免登录身份不会被当作登录成功。

## 部署后的只读导航验收

在与部署版本一致的仓库根目录运行 `tests.web.navigation`。默认在开放内网和原认证环境都使用个人读者身份，内网会先点页头「登录」。先设置以下环境变量，密钥文件只保存密钥本身，使用当前用户拥有的私有文件（如权限 `0600`），不要把密钥写进命令行。

- `BASE_URL` 为可信的服务根地址，不含路径、查询或凭据。部署使用 HTTPS，仅本机回环地址允许 HTTP。
- `KB_TOKEN_FILE` 为读者密钥文件的绝对路径。需要 `products-docs` 检索权限和已解析的 CoreS3 产品页。另有该集合正文权限时，验收会打开引用并核对 Flash 所在行。
- `KB_CA_FILE` 可选，指向已从可信渠道独立核对的 CA 或自签名服务证书 PEM 绝对路径。Playwright 把浏览器的同源请求及其 Cookie 交给 HTTPX 发送，验证证书链、有效期和主机名，拒绝重定向和未列入清单的请求。
- `KB_ADMIN_TOKEN_FILE` 可选，指向另一枚具有 `admin.read` 和 `admin.write` 的管理员密钥文件绝对路径。省略时只验读者路径。

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.navigation
```

在已开放的公司内网，加 `--lan-readonly` 直接验收免登录身份，跳过 `KB_TOKEN_FILE` 并要求服务明确返回内网只读权限。仍可选配 `KB_ADMIN_TOKEN_FILE` 检查后续管理员登录与退出。若全程无需建立会话，请同时移除该管理变量。

Chromium 从 320 像素宽的读者界面开始，使用「仅本地」查询 CoreS3 的 Flash，核对 16 MB、实际标题、标题与正文两项独立覆盖率。检查管理权限说明、接入指南链接及当前身份的 MCP 工具清单。下载 Skill 后与本地同版本包逐字节比对并核验 SHA-256，随后删除下载件。配置管理员时，在 1440 像素宽的界面通过「切换身份」或「登录管理密钥」进入密钥管理，只打开创建表单检查集合与默认权限，按 Escape 关闭，不提交。再核对「检索与模型」和跨标签退出。在免登录网络退出后恢复内网只读。使用个人读者密钥时还检查浏览器后退的权限隔离。

模型已启用且标题索引就绪时，可在命令末尾加 `--models`。这会额外从「内容」以语义模式发出同一条公开问题，允许服务向模型发送查询和获准的公开证据，要求查询向量和 JEV 都生效，并核对标题余弦、RRF 和 JEV 相关度。回退本地会判为失败。这里验证服务报告的检索路径，缓存命中时不一定新增模型请求。

测试不创建、轮换或撤销密钥，不改资料和配置。正常登录、退出与读取会产生临时会话和审计记录，模型调用按服务计量。脚本检查受保护响应的 `no-store`、会话 Cookie 属性、页面及当前历史状态、Web Storage、Cache Storage 和 IndexedDB，不截屏或录制跟踪。输出仅含测试阶段、浏览器版本、计数、分值、摘要与固定状态。未配置的可选路径标记为 `not_run`。

## 导航、窄屏与键盘操作

另用合成响应检查页面行为，无需启动服务。默认在 Chromium、Firefox 和 WebKit 上复跑，单独运行可加 `--browser chromium`。

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.usability
```

覆盖两种竖屏、手机横屏、桌面、只授予检索的身份及延迟响应。检查型号澄清后的首条结果、阅读与原件选择、关闭嵌套弹窗的焦点、浏览器后退和连续两次 Escape。后退恢复当前会话已打开的栏目，不重新提交旧请求。该组用例不计入真实原件下载的验收。

## 缺证后的原文核对

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.related
uv run --no-sync --with playwright==1.64.1 python -m tests.web.related_live
```

第一组使用合成响应检查额外请求、错误、取消、页面切换和过期响应。第二组用临时目录、合成 Markdown、实际解析任务和回环服务，在三种引擎的 320 与 1440 像素宽度分别测试正文读者及仅检索身份。核对缺证后手动打开原文、定位引用行、返回原查询、历史和多型号不提供入口、无权读取时返回 403。两组都不连接外部部署。

## 管理页重试

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.retry
```

在临时回环服务里让一次解析失败，再分别尝试原修订重试和同事已发布新修订后的过期重试。确认当前失败任务可以恢复，过期任务返回 409，已发布的新版仍可检索和阅读。默认在三种浏览器的 320 与 1440 像素视口运行。单引擎可加 `--browser chromium`。

## 已部署试点的只读验收

`tests.web.pilot` 使用 [试点清单](../../ops/prepare_pilot.py) 中的 CoreS3 样本。先在受控环境配置 `BASE_URL` 与 `KB_TOKEN_FILE`，分别指向服务源站与仅本用户可读的个人访问密钥文件。需要原理图、结构设计、M5Unified 源码、手册的原件权限和产品文档的检索权限。有产品正文权限时也会校验高亮行。

非回环服务必须使用 HTTPS。对自签名证书，先独立核对目标服务器指纹，再把 `KB_CA_FILE` 指向已核对的服务器叶证书 PEM。此选项让本次 Chromium 进程仅额外信任该证书中的公钥。

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.pilot --plan "$PLAN"
```

`PLAN` 指向获准试点包的 `plan.json`。提供此参数会将 4 次实际下载的摘要与输入清单逐一比对，分别核对主机图、机械设计和两个固定提交的源文件。可追加 `--preview`，将两份代码的网页预览内容与下载原件逐字符对照。另查 Flash、供电芯片与手册线索。输出不含访问密钥。可追加 `--screenshots "$PRIVATE_OUTPUT"` 留存私有证据。截图可能含查询结果、路径与修订标识，请放在受控目录，勿提交到公开仓库。

在扩展试点上使用 `--expanded`，复验两个原件的批量取回、工作条件、型号澄清及缺证判断。屏幕刷新率和闪存容量联合提问时只应给出容量。窄屏上从 CoreS3 麦克风灵敏度缺证进入相关原文，查看第 81 行的音频输入说明，返回后仍保持缺证。导入受控图纸线索后追加 `--drawings`，检查 U104 原理图未归档、没有下载按钮，且来源定位到产品页第 57 行。导入扩展模板后加 `--templates`。

## 共用手册、结构和扩展件

完成[扩展清单导入](../../docs/OPERATIONS.md)并等待解析结束后，按顺序使用只读身份复验。`STRUCTURES` 和 `CORE_MODEL` 是两份模型清单的受控目录。以下命令以升级库为例。初次建库时给 `structure_files` 增加 `--core-revision 1`。

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.manuals --width 320 --width 1440
uv run --no-sync --with playwright==1.64.1 python -m tests.web.structure_files
uv run --no-sync --with playwright==1.64.1 python -m tests.web.footprints
uv run --no-sync --with playwright==1.64.1 python -m tests.web.stl --live --browser chromium
uv run --no-sync --with playwright==1.64.1 python -m tests.web.stl --live --browser chromium --cardputer
for width in 320 1440; do
  uv run --no-sync --with playwright==1.64.1 python -m tests.web.stl_collection \
    --plan "$STRUCTURES/plan.json" --plan "$CORE_MODEL/plan.json" --width "$width" || exit 1
done
```

- `manuals` 核对多产品共用的 OV3660 手册和各自的来源行，返回时恢复焦点。
- `structure_files` 核对 U104、K128 的产品页、许可和原件下载。`footprints` 检查 K128 模板及 S012 的 SMD 封装、上游许可、生成署名，同时排除错误类型和版次。浏览器下载只用于验收，验完删除。
- `stl` 不带 `--live` 使用离线样例和异常字节。实际预览须由用户发起，按清单核对大小与摘要后才解析二进制三角面。上限为 8 MiB。`stl_collection` 对 92 件逐一检索、开详情、预览、旋转、复位、返回并释放画布。输出只包含摘要和检查阶段。遇到 `rate_limit` 时退出码为 2，先等测试身份的配额恢复再重跑。
- 320 和 1440 表示模拟视口宽度。冒烟结果不能推断物理设备上的渲染速度或模型的实际装配精度。
