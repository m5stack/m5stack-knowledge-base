# 网页验收

网页使用同源 HTTP 接口和 HttpOnly 会话。静态资源由服务的 `/` 和 `/static` 提供，无需前端构建、第三方脚本或外网字体。`logo.svg` 和 `favicon.ico` 来自 M5Stack 官方品牌资源，仅用于此项目的页面身份。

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

## 已部署试点的只读验收

`tests.web.pilot` 使用 [试点清单](../../ops/prepare_pilot.py) 中的 CoreS3 样本。先在受控环境配置 `BASE_URL` 与 `KB_TOKEN_FILE`，分别指向服务源站与仅本用户可读的个人访问密钥文件。需要原理图、结构设计、M5Unified 源码、手册的原件权限和产品文档的检索权限。有产品正文权限时也会校验高亮行。

非回环服务必须使用 HTTPS。对自签名证书，先独立核对目标服务器指纹，再把 `KB_CA_FILE` 指向已核对的服务器叶证书 PEM。此选项让本次 Chromium 进程仅额外信任该证书中的公钥。

```sh
uv run --no-sync --with playwright==1.64.1 python -m tests.web.pilot --plan "$PLAN"
```

`PLAN` 指向获准试点包的 `plan.json`。提供此参数会将 4 次实际下载的摘要与输入清单逐一比对，分别核对主机图、机械设计和两个固定提交的源文件。可追加 `--preview`，将两份代码的网页预览内容与下载原件逐字符对照。另查 Flash、供电芯片与手册线索。输出不含访问密钥。可追加 `--screenshots "$PRIVATE_OUTPUT"` 留存私有证据。截图可能含查询结果、路径与修订标识，请放在受控目录，勿提交到公开仓库。

在扩展试点上使用 `--expanded`，复验两个原件的批量取回、工作条件、型号澄清及缺证判断。屏幕刷新率和闪存容量联合提问时只应给出容量。窄屏上从 CoreS3 麦克风灵敏度缺证进入相关原文，查看第 81 行的音频输入说明，返回后仍保持缺证。导入受控图纸线索后追加 `--drawings`，检查 U104 原理图未归档、没有下载按钮，且来源定位到产品页第 57 行。
