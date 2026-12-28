"""Search already-authorized documentation pages, never turn a guide into a product fact."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache

from . import catalog, center_downloads, center_evidence, center_pages, knowledge, media
from .parsers_facts import fold

_COLLECTION = "docs-center"
# Hardware and UIFlow method questions must not be redirected just because they
# contain a product name, “API”, or a word such as “Flash”.
_INTENT = re.compile(
    r"教程|指南|快速(?:开始|入门|上手|入口)|使用手册|文档中心|服务文档|接口文档|开发环境|开发工具|接入流程|"
    r"安装步骤|示例(?:代码|程序)|恢复出厂|烧录|固件升级|编译上传|控制协议|进入下载模式|语音助手|云服务|"
    r"チュートリアル|ガイド|使い方|インストール|工場出荷|書き込み|获取\s*access code|"
    r"\b(?:tutorials?|guides?|walkthrough|quick[ -]?start|getting started|"
    r"factory (?:firmware|reset)|flash(?:ing)? firmware|example (?:code|project)s?|"
    r"(?:documentation|docs?) cent(?:er|re)|"
    r"aiflow|ezdata[0-9]*|m5burner|stackflow|homeassistant|esphome)\b",
    re.ASCII,
)
_PLATFORM = re.compile(r"\b(?:arduino|espidf|uiflow[12]?|m5unified|m5gfx)\b", re.ASCII)
_NATIVE = re.compile(r"\b(?:arduino|espidf)\b", re.ASCII)
_PYTHON = re.compile(r"\b(?:uiflow[12]?|micropython|python)\b", re.ASCII)
_MEMBER = re.compile(r"\b[a-z_]\w*(?:\.[a-z_]\w*)+\b", re.ASCII)
_CALL = re.compile(_MEMBER.pattern + r"(?=\s*\()", re.ASCII)
_FIELD = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", re.ASCII)
_LITERALS = re.compile(
    r"/(?:api|v[0-9]+)(?:/[\w.-]*[\w-])+|"
    r"(?<![\w.])v?[0-9]+(?:\.[0-9]+){2,3}(?!\w|\.[0-9])",
    re.ASCII,
)
_PACKAGE = re.compile(r"(?<![\w-])[a-z][a-z0-9]+(?:-[a-z0-9]{2,}){3,}(?![\w-])", re.ASCII)
_NAMED = re.compile(
    r"\b(?:named|called)\s+([a-z][\w-]+)\b|"
    r"\b([a-z][a-z0-9]*)[ -](?:cli|helper|plugin|sdk|utility)\b",
    re.ASCII,
)
_SELECT = re.compile(r"选择|选中|选取|選択|を選|\b(?:choose|pick|select)\b", re.ASCII)
_CHOICE = re.compile(
    _SELECT.pattern
    + r"|选哪|该选|应选|选什么|哪个(?:菜单|选项|按钮|端口)|どの(?:メニュー|ボタン|ポート)|"
    r"\bwhich (?:[\w-]+ ){0,2}(?:menu|option|setting|device|port|button|board)\b",
    re.ASCII,
)
_SERVICE = re.compile(
    r"固件恢复|恢复(?:初始|原厂)固件|出荷時|初期ファームウェア|ファームウェア.{0,10}復元|"
    r"串口驱动|云平台|语音(?:合成|识别)|デバイス(?:登録|管理)|クラウドサービス|"
    r"阿里云|腾讯云|遠隔操作|音声合成|音声認識|小智助手|"
    r"开发平台|管理平台|控制台|クラウド|認証|使用例|帐号注册|账户注册|账号注册|"
    r"\b(?:openai|azure|blynk|esptool|(?:aws|ali|tencent)\s*iot|chatbox|"
    r"restful|webhook|access\s*(?:token|code)|"
    r"rest (?:api|endpoint)|api (?:key|endpoint|reference)|(?:web|desktop|ai|cloud) (?:ide|console|portal)|"
    r"chat\s*completions?|text\s*to\s*speech|speech\s*to\s*text|mqtt\s*broker)\b",
    re.ASCII,
)
_PROTOCOL = re.compile(
    r"(?:协议|プロトコル|寄存器|レジスタ|命令帧|控制指令|命令格式|通信命令|"
    r"通讯帧|データフレーム|数据帧|指令集|命令码|命令字|波特率|ボーレート)|"
    r"\b(?:0x[0-9a-f]+|protocols?|registers?|commands?|packet format|command set|baud rate|opcodes?)\b",
    re.ASCII,
)
_BUS = re.compile(
    r"串口|通信|通讯|\b(?:i2c|uart|spi|modbus|rs485|communication|esp[\s-]?now)\b",
    re.ASCII,
)
_INTERFACE = re.compile(_BUS.pattern + r"|制御|レジスタ|寄存器|\b[akmu]\d{3}\b", re.ASCII)
_PERIPHERAL = re.compile(
    r"(?:外设|传感器|扩展板|ユニット|モジュール)|"
    r"\b(?:unit|module|hat|chain|faces|peripheral|sensor|actuator)\b",
    re.ASCII,
)
_CONTROL = re.compile(
    r"读取|写入|控制|切换|复位|使能|清零|返回值|校验和|指令码|命令格式|"
    r"読み取|書き込|切り替|制御|リセット|応答|取得方法|"
    r"\b(?:read|write|control|reset|enable|disable|change|set|configure|transmit|"
    r"query|checksum|request frame|response format|status codes?|byte order)\b",
    re.ASCII,
)
_OPERATION = re.compile(
    r"(?:操作|配置|开通|上传|故障|报错|安装|初始化|激活|授权|调试|恢复|编译|设置|发布|流程|排查|生成|"
    r"範例|コマンド|設定|初期化|書き込|手順|ダウンロード|起動|サンプル|導入|対処|エラー)|"
    r"\b(?:install\w*|configur\w*|setup|set up|flash the|publish\w*|upload\w*|"
    r"troubleshoot\w*|enable|deploy\w*|provision\w*|factory|pairing|steps)\b",
    re.ASCII,
)
_SPECIFICATION = re.compile(
    r"规格|型号|支持|兼容|电压|电流|重量|尺寸|引脚|原理图|数据手册|封装|"
    r"多少|多大|多重|多长|几[个颗路只枚寸]|内置|板载|续航|功耗|供电|"
    r"仕様|対応|サポート|回路図|ピン配置|搭載|消費電力|"
    r"\b(?:supports?|specs?|specifications?|compatible|pins?|pinout|schematics?|datasheets?|"
    r"dimensions?|capacity|voltage|weight|power consumption|how (?:much|many)|"
    r"available on|built[ -]?in|on[ -]?board|comes? with|what kind|what type)\b|"
    r"i2c\s*(?:address|地址|アドレス)",
    re.ASCII,
)
_PROCEDURE = re.compile(
    r"如何|怎么|怎样|步骤|方法|为什么|流程|手順|するに|実行|始め|使う|利用|開く|変更|"
    r"\b(?:how|where|why|select|configure|start|run|install|use|enter|restore|"
    r"perform|instructions?|steps?|tools?)\b",
    re.ASCII,
)
_TRANSFER = re.compile(
    r"入れ直す|戻す|データ転送|バックアップ|固件备份|备份固件|备份程序|"
    r"\b(?:back ?up|flash|restore|recover|reset|export|upgrade|update|erase|"
    r"pair|publish|upload|install|apply|change|select)\b",
    re.ASCII,
)
_TARGET = re.compile(
    r"ファームウェア|固件|开机模式|usb 驱动|"
    r"\b(?:firmware|sketch|bootloader|boot mode|binary image|driver|factory defaults?|"
    r"board manager|com port|serial monitor|toolchain|serial port|esp32 core)\b",
    re.ASCII,
)
_SOFTWARE = re.compile(
    r"固件(?:更新|还原|重置)|重刷|刷机|刷入|刷回|刷成|ファームウェア.{0,8}(?:更新|書込|戻)|"
    r"编程模式|调试模式|音声アシスタント|"
    r"\b(?:firmware (?:update|upgrade|restor\w*|flashing)|upload mode|download mode|"
    r"reflash\w*|flashing tool|cli|command line|shell command|curl|adb|pip install|"
    r"(?:terminal|boot|usb|programming|recovery) mode|ssh|"
    r"voice assistant|device registration|account activat\w*)\b",
    re.ASCII,
)
_INSTRUCTIONS = re.compile(
    r"操作|读出|读取|写入|发送|置位|切换|指令|命令|返回值|帧格式|校验|"
    r"読み出|読み取|書き込|送信|切り替|応答|戻り値|チェックサム|"
    r"\b(?:commands?|read|write|send|transmit|query|opcode|responses?|frame|packet|"
    r"checksum|crc\d*|offset|byte order)\b",
    re.ASCII,
)
_PAYLOAD = re.compile(
    r"打包|对齐|位域|字节序|取值范围|バイト境界|バイト順|ビット幅|設定値|"
    r"\b(?:align(?:ment)?|endianness|bit fields?|(?:low|high|first|last) bytes?|"
    r"(?:default|allowed|valid)\b.{0,60}\b(?:range|settings?|values?|limits?))\b",
    re.ASCII,
)
_SCREEN = re.compile(
    r"菜单|界面|对话框|メニュー|ダイアログ|画面|"
    r"\b(?:menu|submenu|dialog|checkbox|drop[ -]?down|screen control)\b",
    re.ASCII,
)
_OPTION = re.compile(
    r"选项|固件|插件|選択肢|ファームウェア|"
    r"\b(?:options?|settings?|installer|firmware|bin|ide)\b",
    re.ASCII,
)
_INTERACT = re.compile(
    r"点击|双击|点哪|选哪|选什么|打开|按哪|返回|退出|进入|切换|开启|"
    r"を押|タップ|クリック|選択|選ぶ|を開|切り替|戻る|"
    r"\b(?:click|tap|open|choose|go back|press|switch|select)\b",
    re.ASCII,
)
_LOCATION = re.compile(
    r"(?:哪个|什么|哪一|哪条).{0,6}(?:目录|文件夹)|保存先|保存場所|"
    r"\b(?:which|what)\s+(?:[\w-]+ ){0,2}(?:directory|folder)\b|"
    r"\bwhere\b.{0,60}\b(?:saved|logged|written)\b",
    re.ASCII,
)
_GENERATED = re.compile(
    r"保存|写入|导出|输出|日志|录音|测量|照片|截图|録音|ログ|写真|"
    r"\b(?:saved|logged|written|exported|logs?|measurements?|recordings?|screenshots?|photos?)\b",
    re.ASCII,
)
_ARTIFACT = re.compile(
    r"结构文件|固件|源文件|源码|源代码|图纸|手册|ファームウェア|"
    r"\b(?:firmware|source code|mechanical|cad|step|stl|manuals?)\b",
    re.ASCII,
)
_NETWORK = re.compile(
    r"浏览器|网页|网络服务|ブラウザ|ウェブ|"
    r"\b(?:browser|web page|web app|dashboard|server|localhost)\b",
    re.ASCII,
)
_SOFTWARE_CONTEXT = re.compile(
    r"开发板管理器|编译选项|ライブラリ|デバッグ|シリアルモニタ|"
    r"\b(?:ide|libraries|library|sketch|debugger|serial monitor|blockly|build flags?|"
    r"api (?:parameters?|requests?|responses?|error codes?|examples?)|"
    r"(?:error|status) codes?|(?:request|response) (?:fields?|parameters?|format))\b",
    re.ASCII,
)
_WORKFLOW = re.compile(
    r"如何|怎么|怎样|操作|配置|升级|更新|绑定|连接|"
    r"接続|登録|開く|変更|更新|手順|使う|設定|方法|"
    r"\b(?:how (?:do|to|can|should)|connect|upgrad\w*|updat\w*|bind\w*|register\w*|"
    r"creat\w*|access|export\w*|import\w*|restore|enrol\w*|set|change)\b",
    re.ASCII,
)
_APPLICATION = re.compile(
    r"配网|联网|开关设置|激活码|账户|账号|帐号|调试|ダッシュボード|"
    r"アカウント|デスクトップ|ペアリング|アクセスコード|"
    r"\b(?:accounts?|dashboard|websocket|mqtt|web server|logs?|"
    r"firmware|gui|settings|device manager|wi[ -]?fi|hotspot|configuration|programming)\b",
    re.ASCII,
)
_TECHNICAL = re.compile(
    r"(?:0[xX][0-9a-fA-F]{2,}\b|[A-Za-z0-9]+(?:_[A-Za-z0-9]+){2,}|"
    r"\b(?:GET|POST|PUT|DELETE)\s+/|/(?:api|v[0-9]+)/|"
    r"指令|コマンド|操作方法|操作步骤|[读写]取寄存器|サンプルコード|"
    r"\b(?:payload|endpoint|request body|call the api|example sketch|firmware image|"
    r"factory firmware|json response|user manual)\b)",
    re.ASCII | re.IGNORECASE,
)
_BOARD = re.compile(
    r"(?:[akmuf]\d{3}\w*|(?:atom|board|core|stick|stamp|tab|cardputer|stackchan|"
    r"dial|paper|uiflow|ezdata|unit|m5)\w*\d\w*)",
    re.ASCII,
)
_ACTION = re.compile(
    r"如何|怎么|安装|配置|入门|操作|部署|接入|例程|示例|设置|串口|项目|字体|分享|文件管理|开发|"
    r"入口|開発|設定|方法|共有|プロジェクト|始め|入門|書き込|"
    r"\b(?:how to|setup|set up|install\w*|configur\w*|examples?|deploy\w*|integrat\w*|"
    r"project\w*|fonts?|shar\w*|access code|bsp)\b",
    re.ASCII,
)
_QUESTION = re.compile(
    r"怎么|如何|哪|什么|怎样|多久|[吗呢]|要不要|"
    r"ど[のうこ]|何[をが]|すれば|すか|たいです|でしょう|"
    r"\b(?:how|which|what|why|when|where|should i|do i|can i)\b|[?？]",
    re.ASCII,
)
_FOLLOW_UP = re.compile(
    r"下一步|接下来|然后|还得|再按|为什么还|なら|すれば|ときに|"
    r"\b(?:what next|afterwards|next step|while|but now|before i|after i)\b",
    re.ASCII,
)
_DIRECT_TASK = re.compile(
    r"怎么|怎样|如何|どう|"
    r"\b(?:how (?:can|do|should|would) (?:i|we)|what should (?:i|we)|how to)\b",
    re.ASCII,
)
_CLAUSES = re.compile(r"[\n,;，、；。！]|\.(?!\w)", re.ASCII)
# An operation, a second step after a completed one, or a fault report.
# A feature noun (display, button, camera...) alone is not an instruction.
_NEXT_STEP = re.compile(
    r"按[住下]|松[手开]|[接插][入上线]|校准|配对|连上|[开关]机|重启|已经|之后|下一步|还得|接下来|起来了|"
    r"押[すせし]|選[ぶべ]|入れ|有効に|したい|いたい|すれば|したら|"
    r"\b(?:pressed|pressing|hold|holding|plugged|running|restart|reboot|turn|"
    r"i(?:['’]m| am) \w+ing|(?:do|can|should) i (?:add|set|turn|connect|pair))\b",
    re.ASCII,
)
_SYMPTOM = re.compile(
    r"异常|出错|失败|报错|卡[死住]|没法|无法|没有?(?:反应|响应|动静)|"
    r"不到|不了|不通|不工作|没连上|"
    r"エラー|失敗|できな|ません(?!か)|見つから|つながら|表示されない|"
    r"\b(?:won['’]t|can['’]t|cannot|doesn['’]t|unable|stuck|keeps? \w+ing|"
    r"errors?|fail(?:s|ure|ing|ed)?|stopped|unresponsive|missing)\b",
    re.ASCII,
)
_ADVICE = re.compile(
    r"注意|请检查|否则|不能|若|場合|必要です|ご確認|"
    r"\b(?:note|warning|otherwise|troubleshoot\w*|workaround)\b",
    re.ASCII,
)
_CODE_REQUEST = re.compile(
    r"源?代码|例程|调用|函数|代码块|コーディング|関数|サンプルコード|"
    r"\b(?:source code|sample code|example code|program listing|functions?|methods?|calls?)\b",
    re.ASCII,
)
_PROGRAM = re.compile(
    r"^[ \t]*(?://|#include|(?:void|def|import)\s+\w+|from\s+\w+\s+import\b|"
    r"(?:if|for|while)\s*\(|while\s+\w+:)",
    re.MULTILINE | re.ASCII,
)
_NUMBERED = re.compile(r"^\s*[-*]?\s*[0-9]{1,2}\\?[.、)．]\s+")
_LANGUAGES = {
    "en": re.compile(
        r"(?:\b(?:english|en)\b|英语|英文|英語)(?!\s*(?:model|voice|模型|语音|モデル|音声))", re.ASCII
    ),
    "ja": re.compile(
        r"(?:\b(?:japanese|ja)\b|日文|日语|日本語)(?!\s*(?:model|voice|模型|语音|モデル|音声))",
        re.ASCII,
    ),
    "zh_CN": re.compile(
        r"(?:\b(?:chinese|zh[_-]cn)\b|中文|中国語)(?!\s*(?:model|voice|模型|语音|モデル|音声))",
        re.ASCII,
    ),
}
# A language used for ranking can refer to the UI, the answer or a voice.
# Narrow the source only when the language qualifies a document noun.
_GUIDE_NOUN = (
    r"(?:原文|(?:使用|参考|用户|官方|入门|安装|配置|快速(?:入门|开始)|api ?)?"
    r"(?:教程|手册|文档(?!中心)|指南|说明书)|"
    r"(?:ユーザー|公式|入門|取扱|クイックスタート|インストール|api ?)?"
    r"(?:マニュアル|ガイド|ドキュメント|チュートリアル|説明書|手引き|手順書)|"
    r"\b(?:api |official |setup |installation |quick[ -]start |getting started |configuration )?"
    r"(?:docs?|documentation|documents?|tutorials?|(?:user |reference )?(?:guides?|manuals?)|"
    r"original(?: text)?)\b)"
)
_LOCALIZED_GUIDE = re.compile(
    r"(?:-language| (?:version|edition) of (?:the )?)? ?(?:版(?:本)?)? ?(?:的|の|で書かれた)? ?"
    + _GUIDE_NOUN
    + r"(?! ?(?:按钮|菜单|模式|标签|ボタン|メニュー|モード|ラベル|buttons?\b|menus?\b|mode\b|labels?\b))",
    re.ASCII,
)
_GUIDE_EDITION = re.compile(_GUIDE_NOUN + r" ?(?:の|を|に|的|有|有没有|[’']s)? ?\Z", re.ASCII)
_GUIDE_WRITTEN_IN = re.compile(_GUIDE_NOUN + r" (?:written )?in \Z", re.ASCII)
_OUTPUT_LANGUAGE = re.compile(
    r"\b(?:answer|respond|reply|explain|describe|explanation|summary|summari[sz]e)\b", re.ASCII
)
_UNCLEAR_LANGUAGE = re.compile(
    r"""["‘“「『《\x60]|(?<!\w)'|翻译|翻訳|訳し|译成|译为|比较|对比|比較|繁[体體]|"""
    r"不要|不用|不想|不需要|别(?:用|看|给)|排除|以外|ではな|じゃな|除い|使わな|ないで|要らな|"
    r"标签(?:为|写)|语言设置|切换到|切り替|表示言語|ラベル(?:に|が)|"
    r"\b(?:translat\w*|compar\w*|not|never|except|exclude|without|instead of|rather than|traditional|"
    r"don['’]t|label(?:led|ed| says| reads| shows| is)|switch|click|toggle|hide|write|generate)\b",
    re.ASCII,
)
_NOISE = re.compile(
    r"文档中心|如何|怎么|查找|请问|教程|说明书|文档|指南|参考手册|リファレンス|步骤|示例|例程|资料|上哪|在哪|"
    r"帮我|给我|一下|什么|哪个|有哪些|能否|有没有|使用方法|使用|方法|云服务|服务|案例|"
    r"チュートリアル|ガイド|使い方|サービス|サンプル|始めたい|"
    r"\b(?:a|about|an|and|as|are|do|does|docs?|documentation|examples?|find|for|from|"
    r"guides?|how|i|in|is|m5stack|of|on|please|references?|services?|show|the|to|tutorials?|use|using|"
    r"what|where|with|set up)\b",
    re.ASCII,
)
_ACCOUNT = re.compile(r"\baccounts?\b|账号|账户|帐号|アカウント", re.ASCII)
_REGISTER = re.compile(
    r"注册|註冊|登録|\b(?:register(?:ed|ing)?|registration|sign[ -]?up|creat(?:e|ing))\b", re.ASCII
)
_TOOLS = {"m5unified", "m5gfx", "m5burner"}
_DEPENDENCIES = _TOOLS | {"esp32", "esp8266", "arduino", "esphome"}
_PROTOCOL_LABELS = {
    "http",
    "https",
    "websocket",
    "mqtt",
    "modbus",
    "i2c",
    "i2s",
    "spi",
    "uart",
    "rs485",
    "can",
    "tcp",
    "udp",
    "ble",
    "rtsp",
    "rest",
}
_SPACES = re.compile(r"[\s._-]+")
_DASHES = str.maketrans("‐‑‒–", "----")
_ALIAS = re.compile(
    r"\b(?:home[ _-]assistant|esp[ _-]idf|ai[ _-]flow|stack[ _-]flow|m5[ _-]burner)\b", re.ASCII
)
_FLOW = re.compile(r"\b(ui[ _-]?flow|ez[ _-]?data)[ _-]?v?(\d+)(?:\.0)?\b", re.ASCII)
_EDITION = r"(?:se|adv|pro|mini|lite|plus[0-9]*)"
_SUFFIX = re.compile(r"\b[a-z0-9]+(?:[ _-]" + _EDITION + r")+\b", re.ASCII)
_COMPOSITE = re.compile(r"[a-z0-9]" + _EDITION + _EDITION + r"\Z", re.ASCII)
_VARIANT = re.compile(r"\b([a-z]+\d+)-([a-z]{1,2})\b", re.ASCII)
_PLUS = re.compile(r"\b([a-z][a-z0-9]{2,})\+([0-9]*)(?![\w+])", re.ASCII)
_SKU = re.compile(r"\b([a-z]{1,2}\d{3})-([a-z0-9]+)\b", re.ASCII)
_VERSION = re.compile(r"\b(?:uiflow|ezdata|v)[0-9]{1,4}\.[0-9]{1,4}\b(?!\.\d)", re.ASCII)
_BRAND = re.compile(r"\bm5(?=core|atom|cardputer|stick|stamp|paper|tab|unit|dial|capsule)", re.ASCII)
_ANCHORS = {
    "aiflow",
    "arduino",
    "espidf",
    "esphome",
    "ezdata",
    "homeassistant",
    "m5burner",
    "m5gfx",
    "m5unified",
    "stackflow",
    "uiflow",
}
_OVERVIEW = {"overview", "usage", "intro", "program", "quick_start", "getting_started"}
# A number of translated guides retain the original English action in the
# filename and H1. Searchable alternatives, never manufactured display titles.
_ACTION_WORDS = {
    "api": "接口",
    "program": "入门 上手",
    "publish": "发布 公開",
    "export": "导出 エクスポート",
    "import": "导入 インポート",
    "serial_monitor": "串口监视器 串口助手 シリアルモニター",
    "restore_factory": "恢复出厂 工場出荷",
    "desktop": "桌面版 桌面端 デスクトップ",
    "getting_started": "快速入门 快速上手",
    "library": "开发库 库管理 ライブラリ",
}


def document_filters(q: str, filters: dict) -> dict:
    """Keep structured input authoritative. Never infer scope from the question's script."""
    if "locale" in filters:
        return filters
    text = " ".join(fold(q).split())
    if _UNCLEAR_LANGUAGE.search(text):
        return filters
    matches = [
        (locale, match)
        for locale, pattern in _LANGUAGES.items()
        for match in pattern.finditer(text)
        if match[0] not in {"en", "ja", "zh-cn", "zh_cn"}
    ]
    if len(matches) != 1:
        return filters
    locale, match = matches[0]
    left, right = text[: match.start()], text[match.end() :]
    if left.endswith((" and ", " or ", "/", "、")):
        return filters
    if (
        _LOCALIZED_GUIDE.match(right)
        or (
            _GUIDE_EDITION.search(left)
            and re.match(r"(?: ?版| (?:edition|version)\b)", right, re.ASCII)
        )
        or (
            _GUIDE_WRITTEN_IN.search(left)
            and re.match(r"(?:$|[.,?!]| (?:for|on|about|please)\b)", right, re.ASCII)
            and not _OUTPUT_LANGUAGE.search(left)
        )
    ):
        return {**filters, "locale": locale}
    return filters


def _normalize(text):
    """Match spelling variants without a prefix search on model or version numbers."""
    text = fold(text).translate(_DASHES)
    text = _ALIAS.sub(lambda m: _SPACES.sub("", m[0]), text)
    text = _FLOW.sub(lambda m: _SPACES.sub("", m[1]) + m[2], text)
    text = _SKU.sub(r"\1\2", text)
    text = _PLUS.sub(r"\1plus\2", text)
    text = _VARIANT.sub(r"\1\2", text)
    # Consume consecutive edition words together. The catalog and the
    # question can otherwise disagree after a second normalization pass.
    text = _SUFFIX.sub(lambda m: _SPACES.sub("", m[0]), text)
    return _BRAND.sub("", text)


def _procedure(text):
    """A subject alone is ambiguous. Look for a corresponding operation."""
    if (
        re.search(r"拨码|ディップスイッチ|\bdip\s*(?:switch|开关)", text, re.ASCII)
        and re.search(r"设置|设定|切换|設定|選択|\b(?:set|select|switch to)\b", text, re.ASCII)
        and not re.search(r"多少|几个|支持|规格|how many|specification|support", text)
    ):
        return True
    if _SPECIFICATION.search(text):
        return False
    interface = _INTERFACE.search(text)
    protocol = _PROTOCOL.search(text)
    if interface or protocol:
        if _INSTRUCTIONS.search(text) and (interface or len(text.split()) > 1):
            return True
        if _PERIPHERAL.search(text) and _CONTROL.search(text):
            return True
        # A SKU on its own is not a protocol or data bus.
        if (protocol or _BUS.search(text)) and _PAYLOAD.search(text):
            return True
    # A menu choice, save location or service port is an operational
    # question even if the caller does not say "tutorial" or "setup".
    # Distinguish data produced by an operation from an existing catalog
    # item. "Which directory" alone says nothing about a tutorial.
    if _LOCATION.search(text):
        if _ARTIFACT.search(text):
            return False
        if _GENERATED.search(text):
            return True
    screen = _SCREEN.search(text)
    if screen and re.search(r"哪个|哪里|どの|どこ|\b(?:which|what|where)\b", text, re.ASCII):
        return True
    if (screen or _OPTION.search(text)) and _INTERACT.search(text):
        return True
    if _NETWORK.search(text) and re.search(
        r"端口|访问地址|ポート|\b(?:port|url|access)\b", text, re.ASCII
    ):
        return True
    if (
        _NATIVE.search(text)
        and not _PYTHON.search(text)
        and (
            _CONTROL.search(text)
            or re.search(r"读写|调用|読む|書く|押す|呼び出|\b(?:invoke|calls?)\b", text, re.ASCII)
        )
    ):
        return True
    if re.search(
        r"フレーム.{0,8}(?:構成|書式|形式|長さ)|(?:帧|报文)格式|校验和|"
        r"\b(?:(?:request|response|data) frame|byte order|checksum (?:example|calculation)|"
        r"register (?:map|table|address)|status code|command (?:details|format|description))\b",
        text,
        re.ASCII,
    ):
        return True
    if _SOFTWARE.search(text) or _TARGET.search(text) and _TRANSFER.search(text):
        return True
    procedure = _PROCEDURE.search(text)
    if re.search(r"校准|キャリブレーション|\bcalibrat\w*\b", text, re.ASCII) and (
        procedure or re.search(r"(?:校准|キャリブレーション|\bcalibration)\s*[?。]?$", text, re.ASCII)
    ):
        return True
    platform = _PLATFORM.search(text)
    workflow = _WORKFLOW.search(text)
    if _SOFTWARE_CONTEXT.search(text) and (platform or re.search(r"\bapi\b", text, re.ASCII)):
        return True
    if platform and workflow or _APPLICATION.search(text) and procedure:
        return True
    if (procedure or workflow) and re.search(
        r"\b(?:meshtastic|xiaozhi|xiaoling|remoteplus|ttn)\b", text, re.ASCII
    ):
        return True
    return bool(
        re.search(r"\b(?:upgrad\w*|restor\w*)\b", text, re.ASCII)
        and any(_BOARD.fullmatch(t) for t in _tokens(text))
    )


def intent(q: str) -> bool:
    """Conservative positive signal for callers that also search product documents."""
    text = _normalize(q)
    if _CALL.search(text):
        # A bare method normally belongs to an API reference. An explicit
        # native toolchain identifies the corresponding programming guide.
        return bool(_NATIVE.search(text) and not _PYTHON.search(text))
    if catalog.design_delivery(text):
        return False
    if (
        media.image_task(text)
        and not _SPECIFICATION.search(text)
        and (
            _PLATFORM.search(text)
            or _PROCEDURE.search(text)
            or _INSTRUCTIONS.search(text)
            or re.search(r"函数|教程|関数|\b(?:tutorial|steps?|functions?|when)\b", text, re.ASCII)
        )
    ):
        return True
    if _SERVICE.search(text) or (
        _TECHNICAL.search(q)
        and not re.search(
            r"引脚|规格|原理图|外形|封装|i2c\s*(?:address|地址|アドレス)|\bpinout\b", text, re.ASCII
        )
    ):
        return True
    if (
        _PROTOCOL.search(text)
        and _INTERFACE.search(text)
        and not re.search(r"支持|规格|兼容|対応|サポート|support|specification|compatible", text)
    ):
        return True
    if _INTENT.search(text) or (
        "m5stack" in text
        and (_ACCOUNT.search(text) or re.search(r"服务|サービス|\bservices?\b", text, re.ASCII))
    ):
        return True
    if _procedure(text):
        return True
    if center_downloads.requested(text) and re.search(
        r"驱动|软件|ドライバ|\b(?:drivers?|tools?|software|ch9102|cp210x|uiflow[12]?|arduino|ide|"
        r"windows|linux|macos|android|ios)\b",
        text,
        re.ASCII,
    ):
        return True
    if not _PLATFORM.search(text):
        return bool(
            _OPERATION.search(text)
            and not re.search(
                r"多少|是什么|规格|参数|引脚|原理图|封装|几路|対応|仕様|仕様書|サポート|ピン配置|"
                r"\b(?:support\w*|spec\w*|compatible|pins?|pinout|schematic\w*|dimensions?)\b",
                text,
                re.ASCII,
            )
        )
    # The Arduino example catalog is organized by board and feature. Explicit
    # questions about support and product specifications still go to hardware.
    return bool(
        _ACTION.search(text)
        or (
            re.search(r"\b(?:arduino|espidf)\b", text, re.ASCII)
            and re.search(r"\b[a-z]+\d[a-z0-9]*\b", text, re.ASCII)
            and not media._SCHEMATIC.search(text)
            and not re.search(r"支持|规格|多少|兼容|support|specification|compatible", text)
        )
    )


def _tokens(text):
    normalized = _normalize(text)
    # Keep the index's whole spelling next to the release itself. Appending
    # it to the end of the question instead splits a versioned product name
    # from its qualifier whenever more words follow it.
    if "." in normalized:
        normalized = _VERSION.sub(lambda m: m[0] + " " + knowledge._tokens(m[0])[0] + " ", normalized)
    return knowledge._tokens(_SPACES.sub(" ", normalized))


def task_request(q):
    """A user's action or symptom needs a visible tutorial subject before routing."""
    text = _normalize(q)
    if (
        _SPECIFICATION.search(text)
        or _MEMBER.search(text)
        or _FIELD.search(text)
        or _PYTHON.search(text)
        or _ARTIFACT.search(text)
        or re.search(
            r"选型|推荐|哪些产品|哪款|适用|功能有|参数|接口是什么|源文件|附件|产品图|实物图|"
            r"管脚|脚位|推奨|電圧|電流|サイズ|製品画像|(?:どの|何番の?)ピン|ピン(?:番号|割り当て)|"
            r"\b(?:recommend\w*|which (?:product|device|model|board|version)s?|"
            r"features?|capabilit\w*|designed for|chip|size|rated|gpio\d*|pdf|pcb|drawings?)\b",
            text,
            re.ASCII,
        )
    ):
        return False
    step = _NEXT_STEP.search(text)
    action = step or _INTERACT.search(text)
    issue = _SYMPTOM.search(text)
    if _DIRECT_TASK.search(text):
        return bool(action or issue)
    # A user may report a failed action without a question mark.
    if issue and action:
        return True
    # A second, operational clause distinguishes "I powered it up. Which
    # switch do I press?" from "Which switch does it have?".
    if not _QUESTION.search(text):
        return False
    if not _FOLLOW_UP.search(text) and not any(
        _QUESTION.search(part) and part.strip("?？ ") for part in _CLAUSES.split(text)[1:]
    ):
        return False
    return bool(
        issue
        or step
        or action
        and (_WORKFLOW.search(text) or re.search(r"\bdo i\b", text, re.ASCII))
        or _NATIVE.search(text)
    )


def _named_in_title(asset, identity):
    """Confirm the whole owner phrase, preserving edition and word order."""
    title = " ".join(_tokens(asset.get("title") or ""))
    return bool(identity) and f" {' '.join(identity)} " in f" {title} "


def task_subject(q, assets):
    """Use only visible and ready pages, without reading any unrelated bodies."""
    if not assets or center_downloads.requested(fold(q)):
        return False

    def guide(a):
        return a.get("collection") == _COLLECTION and a.get("family") not in {
            "start",
            "download",
            "protocol",
        }

    names = set(catalog.names_in_query(assets, q))
    if names:
        # A peripheral in a parts list, a protocol name or a directory
        # link alone is not a tutorial about the requested product.
        rows = assets.named(names) if isinstance(assets, catalog.CatalogView) else assets
        identities = {name: _tokens(name) for name in names}
        return any(
            _named_in_title(a, identities[name])
            for a in rows
            if guide(a)
            for name in names.intersection(a.get("related_products") or ())
        )
    # A guide without owner metadata may name a tool or model in its title.
    query = _query(q, assets)
    names = query.identifiers | (query.required - _ANCHORS)
    if not names:
        return False
    terms = query.words - _ANCHORS
    for asset in assets:
        if not guide(asset):
            continue
        top, keys, _ = _keys(asset)
        if names <= keys and not top.isdisjoint(names) and len(top & terms) >= 2:
            return True
    return False


@dataclass(frozen=True)
class _Query:
    text: str
    locale: str
    words: frozenset[str]
    required: frozenset[str]
    role: str | None
    download: bool
    account: bool
    identifiers: frozenset[str]
    products: frozenset[tuple[str, ...]]


@lru_cache(maxsize=2048)
def _identities(names):
    return tuple(tuple(_tokens(name)) for name in names)


def _query(q, assets):
    text = fold(q)
    locale = next((lang for lang, pattern in _LANGUAGES.items() if pattern.search(text)), None)
    if not locale:
        locale = "ja" if re.search("[ぁ-ヿ]", text) else "zh_CN" if re.search("[㐀-鿿]", text) else "en"
    for pattern in _LANGUAGES.values():
        text = pattern.sub(" ", text)
    download = (
        center_downloads.requested(text)
        or bool(assets)
        and all(a.get("family") == "download" for a in assets)
    )
    account = "m5stack" in text and bool(_ACCOUNT.search(text))
    if download:
        text = center_downloads.strip(text)
    # Avoid matching C++/Python control flow or a lone variable name for
    # "I'm ... while ..." / "it won't ..." in a troubleshooting question.
    if (
        _QUESTION.search(text)
        and (_NEXT_STEP.search(text) or _SYMPTOM.search(text))
        and not _CODE_REQUEST.search(text)
    ):
        text = re.sub(
            r"\b(?:(?:i|you|we|they)['’](?:m|re|ve|ll|d)|"
            r"(?:is|are|do|does|did|ca|wo|could|would|should)n['’]t|while|if)\b",
            " ",
            text,
            flags=re.ASCII,
        )
    # Keep the CAN bus acronym while removing auxiliary verbs in questions.
    if "CAN" not in q:
        text = re.sub(r"\bcan\b", " ", text, flags=re.ASCII)
    # In an access question "on the same LAN" describes the caller's
    # location, not the name of a component or mandatory command.
    if _NETWORK.search(text):
        text = re.sub(r"\bsame lan\b", " ", text, flags=re.ASCII)
    text = re.sub(
        r"\b(?:could|would|should|does|my|me|need|want|there|it|this|which|its|their|from|get|"
        r"we|our|your|you|any|be|must|these|that|when|via|into|lets?|needed|required|at|up)\b|"
        r"我想|我的|上面|里面|有没有|请问|怎么才能|去哪里|教えて|たいです|したい|するには|する方法|"
        r"ができる|できますか|どうすれば|を使って|について|ください|どこから|必要ですか|よいですか|"
        r"を使った|ている|ですか|するときの|するとき|どうやって|できます|したら|知りたい|"
        r"するための|を教えて|いいですか|にする|でしょうか",
        " ",
        text,
        flags=re.ASCII,
    )
    # Normalize a suffix first. In "Board7-A" the A is part of the
    # hardware identity even though it looks like an English article.
    if locale == "ja":
        # A bigram such as にイ, spanning the particle before インストール,
        # is a poor discriminator despite its high inverse frequency.
        text = re.sub(r"(?<=[ァ-ヿ㐀-鿿])[をはのへがにでと](?=[ァ-ヿ㐀-鿿]|$)", " ", text)
    normalized = _normalize(text)
    tokens = dict.fromkeys(
        w
        for w in _tokens(_NOISE.sub(" ", normalized))
        if w
        not in {
            "的",
            "和",
            "用",
            "在",
            "中",
            "上",
            "给",
            "版",
            "の",
            "で",
            "を",
            "に",
            "は",
            "が",
            "と",
            "へ",
            "s",
        }
    )
    identifiers = frozenset(
        part
        for name in re.findall(
            r"\b(?:0[xX][0-9A-Fa-f]+|[A-Z]{3,}|[A-Z]+(?:_[A-Z]+)+|[A-Z]*[a-z]{2,}[A-Z]\w*)\b",
            q,
            re.ASCII,
        )
        for part in _tokens(name)
        if part in tokens
        and len(part) > 1
        and part
        not in {
            "rest",
            "http",
            "https",
            "json",
            "wifi",
            "api",
            "url",
            "ide",
            "sdk",
            "gui",
            "app",
            "cli",
            "bin",
            "usb",
            "esp",
            "idf",
            "led",
            "iot",
            "can",
            "mac",
            "set",
            "get",
            "put",
            "usa",
            "faq",
        }
    )
    identifiers |= frozenset(
        t
        for pair in _NAMED.findall(normalized)
        for name in pair
        if name
        for t in _tokens(name)
        if t in tokens and t not in {"use", "install", "local", "with"}
    )
    required = frozenset(
        w
        for w in tokens
        if w in _ANCHORS
        or w.endswith("plus")
        or _COMPOSITE.search(w)
        or (
            w.isascii()
            and not w.isdigit()
            and re.search("[0-9]", w)
            and not re.fullmatch(r"0x[0-9a-f]+", w)
        )
    )
    role = None
    if re.search(r"服务|サービス|\bservices?\b", text, re.ASCII):
        role = "service"
    elif re.search(r"例程|示例|案例|サンプル|\bexamples?\b", text, re.ASCII):
        role = "example"
    elif re.search(r"教程|チュートリアル|\btutorials?\b", text, re.ASCII):
        role = "tutorial"
    elif re.search(r"指南|ガイド|\bguides?\b", text, re.ASCII):
        role = "guide"
    elif re.search(r"参考手册|リファレンス|\breferences?\b", text, re.ASCII):
        role = "reference"
    # Non-numeric board names such as Cardputer-Adv come from this
    # authorization snapshot, not a global list of products.
    products = set()
    if not download and any(w.isascii() and w not in required for w in tokens):
        named = set()
        # A query about a Unit's RGB LED is not necessarily about the
        # separate "Unit RGB LED" accessory. Require a printed product
        # phrase in order, including the intervening words.
        phrase = " " + " ".join(_tokens(normalized)) + " "
        for a in assets:
            if a.get("collection") == _COLLECTION and a.get("related_products"):
                for identity in _identities(tuple(a["related_products"])):
                    if identity and identity[0] in tokens and " " + " ".join(identity) + " " in phrase:
                        named.update(identity)
                        products.add(identity)
        required = required.union(named)
    words = required.union(list(tokens)[:48])
    return _Query(
        q.strip(),
        locale,
        words,
        required,
        role,
        download,
        account,
        identifiers - required,
        frozenset(products),
    )


@lru_cache(maxsize=8192)
def _labels(path, title, aliases, products):
    # Only derived public labels are cached, never queries or permission decisions.
    route = path.partition("/")[2].removesuffix(".md")
    name = route.rsplit("/", 1)[-1]
    top = frozenset(_tokens(title))
    extra = _ACTION_WORDS.get(name) or _ACTION_WORDS.get(name.split("_")[-1], "")
    keys = frozenset(_tokens("/".join([route, *aliases, *products, extra]))) | top
    # Unversioned product queries can discover both generations. A version
    # in the query stays mandatory. The original UiFlow namespace predates
    # the numbered one and is still the source of first-generation guides.
    if route.startswith("uiflow/") and "uiflow2" not in keys:
        keys |= {"uiflow1"}
    if "uiflow2" in keys:
        keys |= {"uiflow"}
    if "ezdata2" in keys:
        keys |= {"ezdata"}
    return top, keys, name in _OVERVIEW


def _keys(asset):
    return _labels(
        asset["path"],
        asset.get("title") or "",
        tuple(asset.get("aliases") or ()),
        tuple(asset.get("related_products") or ()),
    )


def _stable(asset):
    return asset["path"], asset["asset_id"]


def _page_rank(asset, query):
    top, keys, overview = _keys(asset)
    matched = query.words.intersection(keys)
    return (
        2 if asset.get("title") == query.text else int(fold(asset.get("title")) == fold(query.text)),
        len(matched) + int("api" in matched),
        asset.get("locale") == query.locale,
        bool(query.role and query.role == asset.get("role")),
        len(matched.intersection(top)),
        overview,
        -len(top),
    )


def _ranked(assets, query):
    pages = []
    for a in assets:
        if a.get("collection") != _COLLECTION:
            continue
        if a.get("family") == "start" and len(query.required) > 1:
            # Distinct platform links on a home page are not a joint guide.
            continue
        if not query.words:
            if query.role and query.role == a.get("role"):
                pages.append(a)
            continue
        _, keys, _ = _keys(a)
        if query.required <= keys and not query.words.isdisjoint(keys):
            pages.append(a)
    pages.sort(key=_stable)
    pages.sort(key=lambda a: _page_rank(a, query), reverse=True)
    return pages


def _split(assets):
    files, directories = [], []
    for a in assets:
        if a.get("collection") == _COLLECTION:
            (directories if a.get("family") == "download" else files).append(a)
    return files, sorted(directories, key=_stable)


def rank_files(assets: list[dict], q: str) -> list[dict]:
    """Rank original file records using metadata only. Never consult the content index."""
    if not q.strip():
        return sorted((a for a in assets if a.get("collection") == _COLLECTION), key=_stable)
    query = _query(q, assets)
    files, directories = _split(assets)
    if query.download and directories:
        matches = [a for a in directories if center_downloads.matches_file(a, query.words)]
        if matches or center_downloads.constrained(query.words):
            return matches
    ranked = _ranked(files, query)
    if query.account:
        return [
            a
            for a in ranked
            if _ACCOUNT.search(fold(a.get("title"))) and "m5stack" in fold(a.get("title"))
        ]
    # Rank on the visible metadata alone. A near board and the same library
    # in an unrelated guide cannot stand in for a missing model.
    words = query.words - query.required
    hits = [a for a in ranked if not words.isdisjoint(_keys(a)[1])]
    if hits or not words:
        return hits or ranked
    return ranked if query.required and query.required <= _ANCHORS else []


def _introduction(db, asset, required=()):
    entry = asset.get("family") == "start" and required
    rows = db.execute(
        """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
           WHERE c.asset_id=? AND e.parser=? ORDER BY c.line_start,c.id LIMIT ?""",
        (asset["asset_id"], knowledge.PARSER_VERSION, -1 if entry else 6),
    )
    if entry:
        # A start page contains many unrelated links. Return its matching card.
        rows = [row for row in rows if required <= set(_tokens(row["heading"]))]
    else:
        rows = rows.fetchall()
    if not rows:
        return None
    # Prefer a short original paragraph over the repeated heading. Never
    # synthesize a summary or assemble non-contiguous lines.
    row = next((r for r in rows if not re.match(r"^(?:#{1,6}\s|\||---|!\[)", r["snippet"])), rows[0])
    return {
        "type": "passage",
        "heading": row["heading"],
        "snippet": row["snippet"],
        "citation": knowledge._citation(asset, row["line_start"], row["line_end"], row["page"]),
    }


def _body_pages(db, assets, words):
    # A task can be a chapter in a manual whose title says nothing about it.
    # Get only authorized IDs from the inverted index. Never use SQLite's
    # global document frequencies to rank a caller's visible subset.
    scope = {a["asset_id"]: a for a in assets if a.get("collection") == _COLLECTION}
    if not scope:
        return []
    if len(words) == 1:
        # One term anywhere on the page satisfies the same-chunk
        # condition. Read page postings instead of every chunk mentioning
        # a common tool such as Arduino.
        rows = db.execute(
            """SELECT c.asset_id FROM center_terms
               JOIN chunks c ON c.id=center_terms.rowid JOIN extracted e USING(asset_id)
               WHERE center_terms MATCH ? AND e.parser=?
               AND c.asset_id IN (SELECT value FROM json_each(?))""",
            (f'"{next(iter(words))}"', knowledge.PARSER_VERSION, knowledge._ids(scope)),
        )
        return [scope[sid] for (sid,) in rows]
    expr = "{heading body} : (" + " AND ".join(f'"{t}"' for t in sorted(words)) + ")"
    rows = db.execute(
        """SELECT DISTINCT c.asset_id FROM center_fts
            JOIN chunks c ON c.id=center_fts.rowid JOIN extracted e USING(asset_id)
            WHERE center_fts MATCH ? AND e.parser=?
            AND c.asset_id IN (SELECT value FROM json_each(?))""",
        (expr, knowledge.PARSER_VERSION, knowledge._ids(scope)),
    )
    return [scope[sid] for (sid,) in rows]


def _candidates(db, assets, query, words):
    if words and not query.required and not query.account:
        return assets
    ranked = _ranked(assets, query)
    # Tool and library names can appear under "Requirements" on a tutorial
    # about a particular board. Only relax tool placement, never the board.
    tools = query.required & _DEPENDENCIES
    owner = query.required - tools
    if tools and owner and (not ranked or words and owner - _ANCHORS):
        # An unrelated article for the same model can mention the tool
        # in its title. Keep the task-specific chapter eligible as well.
        boards = [
            a
            for a in assets
            if a.get("family") != "start" and owner <= _keys(a)[1] and not tools <= _keys(a)[1]
        ]
        ranked.extend(_body_pages(db, boards, tools))
        ranked.sort(key=_stable)
        ranked.sort(key=lambda a: _page_rank(a, query), reverse=True)
    if query.account:
        # Third-party account creation is not registration on M5Stack.
        anchors = set(_tokens(_ACCOUNT.search(fold(query.text))[0])) | {"m5stack"}
        pages = _body_pages(db, ranked if query.required else assets, anchors)
        return sorted(pages, key=_stable)
    return ranked


def _alternative(text, boards):
    return any(
        {left, right} == boards
        for left, right in re.findall(
            r"\b(\w+)\s*(?:或(?:者)?|または|\bor\b)\s*(\w+)\b", fold(text), re.ASCII
        )
    )


def _references(db, assets, query, words):
    """A neutral manual can explicitly discuss a model outside its title.

    Never attribute another board's page to it. Only the quoted section
    counts. A linked product, directory entry or other chapter is not enough.
    """
    if not words or query.account or query.download or not query.required:
        return []
    boards = {t for t in query.required if _BOARD.fullmatch(t) and t not in _ANCHORS}
    paired = len(boards) == 2 and _alternative(query.text, boards)
    if len(boards) != 1 and not paired:
        return []
    if any(
        re.fullmatch(r"[akmuf]\d{3}\w*", model) or model.startswith(("uiflow", "ezdata"))
        for model in boards
    ):
        return []
    candidates = []
    for a in assets:
        if a.get("family") in {"start", "protocol"}:
            continue
        keys = _keys(a)[1]
        # Two explicitly alternative boards need a neutral guide on the
        # named topic. Both models must occur in the same passage below.
        if paired and (a.get("related_products") or words.isdisjoint(_keys(a)[0])):
            continue
        if query.required - keys != boards:
            continue
        other = {t for t in keys - _ANCHORS if _BOARD.fullmatch(t)}
        if other:
            # A peripheral's own SKU can be an alias of the requested
            # accessory, not a conflicting host. Only accept one named
            # owner, in the title, with no competing board or SKU.
            owners = _identities(tuple(a.get("related_products") or ()))
            if (
                len(other) != 1
                or not re.fullmatch(r"[akmuf]\d{3}\w*", next(iter(other)))
                or not other <= set(_tokens(" ".join(a.get("aliases") or ())))
                or len(owners) != 1
                or owners[0] not in query.products
                or not _named_in_title(a, owners[0])
                or not _PERIPHERAL.search(" ".join(owners[0]))
            ):
                continue
        candidates.append(a)
    return _body_pages(db, candidates, boards)


def _code_symbols(text: str, products) -> set[str]:
    """Literal fields and routes are distinct from overlapping prose tokens."""
    normalized = _normalize(text)
    original = fold(text)
    symbols = set(_LITERALS.findall(original))
    if center_evidence.installation(normalized, literal=True):
        # A full package name in an installation question is a literal,
        # not an invitation to substitute a different release or size.
        symbols.update(name for name in _PACKAGE.findall(original) if not _NOISE.search(name))
    if _NATIVE.search(normalized) and not _PYTHON.search(normalized):
        symbols.update(_CALL.findall(original))
    if products and "_" in original:
        # A partial snake_case prefix of a complete catalog name such as
        # "Orchid_Mini-Adv" is not a separately requested field. Keep
        # standalone identifiers, even when repeated outside the name.
        def owner(match):
            name = match[0]
            if (" " in name or "-" in name) and tuple(_tokens(name)) in products:
                return " "
            return name

        original = _SUFFIX.sub(owner, original.translate(_DASHES))
    symbols.update(
        name
        for name in _FIELD.findall(original)
        if _normalize(name) not in _ANCHORS and name not in {"zh_cn", "en_us"}
    )
    return symbols


def _literal_support(symbols):
    # Filter before limiting passages. A generic article that repeats
    # "frame" and "position" must not crowd out a real frame_position
    # assignment on a later page, even inside a longer object expression.
    def matches(row, owner):
        text = fold(row["snippet"])
        return symbols.issubset(
            _MEMBER.findall(text)
            + _FIELD.findall(text)
            + _LITERALS.findall(text)
            + _PACKAGE.findall(text)
        )

    return matches


def _literal_term(symbols, weights):
    """Every literal match includes its constituent index terms.

    Search on the rarest one instead of reading all passages that contain
    generic prose such as "example". A field can also appear as obj.field,
    so the encoded standalone identifier alone is not sufficient.
    """
    components = {
        t for name in symbols for t in re.findall(r"[a-z0-9]+", name, re.ASCII) if t in weights
    }
    if components:
        return max(components, key=lambda t: (weights[t], len(t), t))
    return None


def _platforms(db, assets, query, words):
    """A platform's software manual may have a section per supported model.

    Only consider the exact named software title and full ordered hardware
    identity, independently known in this authorized catalog. The excerpt
    proves support, not the applicability of neighboring instructions.
    """
    if query.account or len(query.products) != 1 or len(words) < 2:
        return [], {}
    (model,) = query.products
    platform = query.required.difference(model)
    if len(model) < 2 or not platform or not platform <= _ANCHORS:
        return [], {}
    asked = center_evidence.phrase(query.text)
    pages = []
    found = {}
    for a in assets:
        if a.get("related_products") or a.get("family") in {"start", "protocol"}:
            continue
        top, keys, _ = _keys(a)
        if not (platform | query.identifiers) <= keys or len(top & words) < 2:
            continue
        if not center_evidence.title_match(asked, a.get("title")):
            continue
        task = (
            words
            - top
            - {"support", "supported", "platform", "platforms", "devices", "支持", "平台", "対応"}
        )
        task = task - {"command", "commands", "命令"} or task
        if proof := center_evidence.declaration(db, a, model, _tokens, task):
            pages.append(a)
            found[a["asset_id"]] = proof
    pages.sort(key=lambda a: (a.get("locale") != query.locale, _stable(a)))
    return pages, found


def _paired_calls(db, candidates, query):
    """Use same-passage calls only within a named board's Arduino examples."""
    if "arduino" not in query.required or query.account:
        return None
    parts = center_evidence.call_pair(query.text)
    if not parts or _PYTHON.search(fold(query.text)):
        return None
    model = query.required - _ANCHORS
    identifiers = query.identifiers - parts
    if not model and not identifiers:
        return None
    # Restrict both the model and the two member names in the index before
    # reading snippets. A standalone article about each part is insufficient.
    sku = any(re.fullmatch(r"[akmuf]\d{3}\w*", name, re.ASCII) for name in model)
    boards = []
    for a in candidates:
        if a.get("family") != "arduino" or not query.required <= _keys(a)[1]:
            continue
        # A board plus an accessory can share all of the board's words.
        # Require the full owner label or an explicit matching SKU.
        owners = _identities(tuple(a.get("related_products") or ()))
        if owners and model and not sku and not any(set(p) <= query.required for p in owners):
            continue
        boards.append(a)
    terms = parts if model else parts | identifiers
    found = {a["asset_id"]: a for a in _body_pages(db, boards, terms)}
    if found:
        rows, _ = knowledge._passages(
            db,
            found,
            " ".join(sorted(parts)),
            300,
            support=lambda row, owner: center_evidence.has_calls(row["snippet"], parts),
        )
        return parts, rows
    return parts, []


def _search_pages(db, assets, query, symbols):
    # Numeric names can be firmware commands, chip numbers or versioned
    # options. Require these on the same page, without treating every such
    # token as a board. A product or SKU still has to match page metadata.
    technical = {
        name
        for name in query.required - _TOOLS - _ANCHORS
        if any(c.isdigit() for c in name) and not _BOARD.fullmatch(name)
    }
    if technical:
        # A bus can qualify the task rather than the model. Seeing it in
        # some other product's name cannot restrict a named device to the
        # protocol directory. Still require it in the selected evidence.
        protocols = technical & _PROTOCOL_LABELS
        for asset in assets:
            for name in _identities(tuple(asset.get("related_products") or ())):
                technical.difference_update(name)
            if not technical:
                break
        if protocols and query.products:
            technical.update(protocols.difference(*query.products))
    if technical:
        query = replace(
            query,
            required=query.required - technical,
            identifiers=query.identifiers.union(technical),
        )
    # Remove terms fixed by page identity. "Arduino" on every line of an
    # Arduino example says little about the requested task.
    words = query.words - query.required
    # A hyphen can split a model number or a Roman edition off a
    # recognized family. Keep the edition on the same owner. Uncatalogued
    # names must at least show the qualifier in the title or excerpt.
    # Keep its original weight in passages that compare several editions.
    versions = re.findall(r"\b([a-z][a-z0-9]+)-(\d{3,}|[ivx]{1,6})\b", _normalize(query.text), re.ASCII)
    if versions:
        suffixes = {v for _, v in versions if v in query.words}
        owner = query.required | {v for stem, v in versions if stem in query.required}
        query = replace(query, required=owner, identifiers=(query.identifiers | suffixes) - owner)
    ranked = _candidates(db, assets, query, words)
    # The setup instructions can name a requested library in a step
    # rather than the title. Require both the IDE and the task in the
    # page identity, and the library in the cited step. Never relax a board.
    references = set()
    libraries = query.required & _TOOLS
    framework = query.required - libraries
    if (
        len(libraries) == 1
        and framework
        and framework <= (_DEPENDENCIES & _ANCHORS)
        and not (query.account or query.download or symbols)
        and center_evidence.installation(fold(query.text))
    ):
        guides = [
            a
            for a in assets
            if not a.get("related_products")
            and a.get("family") not in {"start", "protocol"}
            and framework <= _keys(a)[1]
            and not libraries <= _keys(a)[1]
            and not words.isdisjoint(_keys(a)[0])
        ]
        if additional := _body_pages(db, guides, libraries):
            ranked.extend(additional)
            references = {a["asset_id"] for a in additional}
            words |= libraries
            query = replace(query, identifiers=query.identifiers | libraries)
    if not symbols and query.products:
        platforms, evidence = _platforms(db, assets, query, words)
        if platforms and not any(
            center_evidence.title_match(center_evidence.phrase(query.text), a.get("title"))
            for a in ranked
        ):
            return platforms, evidence
    if not ranked:
        ranked = _references(db, assets, query, words)
        references = {a["asset_id"] for a in ranked}
        if references:
            words = words | {t for t in query.required if _BOARD.fullmatch(t)}
    if not words or not ranked:
        if symbols:
            ranked = []
        return ranked, {}
    paired = None if symbols or references else _paired_calls(db, ranked, query)
    examples = []
    if paired:
        parts, examples = paired
        if not examples:
            return [], {}
        words = words.union(parts)
        ids = {row["citation"]["asset_id"] for row in examples}
        ranked = [a for a in ranked if a["asset_id"] in ids]
    ranked, page_scores, weights, forms = center_pages.rank(db, ranked, query, words, _keys)
    if len(words) >= 5 and len(weights) <= 1 and not query.required - _ANCHORS:
        return [], {}
    # The original title may be in a different language from the rest
    # of a translated article. Give a multi-word name its own signal
    # before the passage budget is applied.
    asked = center_evidence.phrase(query.text)
    titles = {a["asset_id"] for a in ranked if center_evidence.title_match(asked, a.get("title"))}
    if titles:
        for sid in titles:
            page_scores[sid] *= 1.75
        ranked.sort(key=lambda a: page_scores[a["asset_id"]], reverse=True)
    # Fixed candidate budget independent of the caller's display limit.
    top = page_scores[ranked[0]["asset_id"]] if ranked else 0
    scope = {
        a["asset_id"]: a
        for a in (ranked if symbols else ranked[:16])
        if symbols or page_scores[a["asset_id"]] * 2 >= top
    }
    if not scope:
        return [], {}
    if examples:
        rows = [r for r in examples if r["citation"]["asset_id"] in scope]
        for row in rows:
            row["review_required"] = True
    else:
        terms = [*sorted(set(weights) - set(forms.values())), *sorted(forms)]
        rows, _ = knowledge._passages(
            db,
            scope,
            _literal_term(symbols, weights) or " ".join(terms),
            300,
            support=_literal_support(symbols) if symbols else None,
        )
    ancestors = center_evidence.parents(db, rows, _tokens, words)
    best = {}
    text = fold(query.text)
    choosing = _CHOICE.search(text)
    operation = bool(
        _QUESTION.search(text)
        and not (query.account or symbols or examples or _CODE_REQUEST.search(text))
    )
    fault = operation and _SYMPTOM.search(text)
    step = operation and _FOLLOW_UP.search(text)
    detail = center_evidence.focus(query.text)
    focus = {}
    registering = query.account and _REGISTER.search(fold(query.text))
    for row in rows:
        sid = row["citation"]["asset_id"]
        if query.account and not (
            _ACCOUNT.search(fold(row["snippet"]))
            and "m5stack" in fold(row["snippet"])
            and (not registering or _REGISTER.search(fold(row["snippet"])))
        ):
            continue
        head = words.intersection(forms.get(t, t) for t in _tokens(row["heading"]))
        body = words.intersection(forms.get(t, t) for t in _tokens(row["snippet"]))
        bare = bool(re.fullmatch(r"#{1,6}\s+[^\n]+", row["snippet"]))
        if bare:
            body = set()
        matches = head | body
        if sid in references:
            topic, keys, _ = _keys(scope[sid])
            missing = query.required - keys
            if missing & _TOOLS or len(missing) > 1:
                # A neutral guide should not stand in for a missing
                # platform, transport or tool. Ignore CJK bigrams that
                # merely cross a particle into text already in the quote.
                seen = set("".join(keys) + row["heading"] + row["snippet"])
                if any(
                    t.isascii() or re.fullmatch("[㐀-鿿ァ-ヿ]{2}", t) and seen.isdisjoint(t)
                    for t in words - matches - keys
                ):
                    continue
            if missing & _TOOLS and not (
                missing <= body and center_evidence.installation(fold(row["snippet"]))
            ):
                continue
            if len(missing) > 1 and not (
                _alternative(row["snippet"], missing) and (body - query.required) & topic
            ):
                continue
            if not missing <= matches or not matches - query.required:
                continue
            if re.search(
                r"不适用|不支持|不兼容|不能|不可|非対応|対象外|できません|できない|"
                r"\b(?:not|except|excluded|without|incompatible|unsupported|cannot|can['’]t)\b",
                fold(row["heading"] + " " + row["snippet"]),
                re.ASCII,
            ):
                continue
            row["review_required"] = True
        if not matches:
            continue
        # The displayed section trail can establish a protocol, never a
        # register value, SKU, release, endpoint or literal identifier.
        parent = ancestors(row["citation"]) - matches - (query.identifiers - _PROTOCOL_LABELS)
        if query.identifiers - matches - parent - _keys(scope[sid])[1]:
            continue
        context = sum(weights.get(t, 1.0) for t in sorted(parent))
        if scope[sid].get("family") == "start" and not query.required <= set(_tokens(row["heading"])):
            continue
        # "Request URL:" is a label. Prefer the next passage in that section
        # when it actually provides the URL. Never splice the two citations.
        label = center_evidence.label(row["snippet"])
        score = (
            sum(weights.get(t, 1.0) for t in sorted(matches))
            + context
            + 0.65 * sum(weights.get(t, 1.0) for t in sorted(head))
            - label,
            not bare,
            len(row["snippet"]) > 16,
            len(body),
            row["score"],
            -row["citation"]["line_start"],
        )
        if sid not in best or score > best[sid][0]:
            best[sid] = (score, row, matches | parent)
        local = center_evidence.emphasis(
            row, head, body, scope[sid], _keys(scope[sid])[0], weights, detail
        )
        relevance = local[0] + context - 1.5 * label
        if choosing and not bare and _SELECT.search(fold(row["snippet"])):
            # Double the weight of task words on a matching selection step.
            # A generic "select" elsewhere in the manual must not veto a
            # section that actually explains the available choices.
            details = body - _keys(scope[sid])[0]
            relevance += sum(weights.get(t, 1.0) for t in sorted(details))
        if operation and not bare and not label:
            # A program loop or comment can mention many of the same words
            # as a user reporting a problem. Prefer directions in prose,
            # without dropping a single otherwise valid candidate.
            content = fold(row["snippet"])
            if _PROGRAM.search(content):
                relevance *= 0.4
            else:
                if step and _NUMBERED.match(content):
                    relevance *= 1.2
                if body and (fault or detail.parameters):
                    relevance += 0.5 * local[1]
                    if fault and (_SYMPTOM.search(content) or _ADVICE.search(content)):
                        relevance *= 1.5
        # An illustration caption often ends in a colon. Prefer a full
        # instruction when the passage evidence is otherwise equal.
        caption = operation and row["snippet"].endswith((":", "："))
        anchor = (relevance, not bare and not label, local[1], not caption, score)
        if sid not in focus or anchor > focus[sid][0]:
            focus[sid] = (anchor, row)

    # Require support for the actual task as well as its framework. Showing
    # hundreds of pages merely repeating a common word obscures useful hits.
    def support(a):
        index = best.get(a["asset_id"])
        if (a["asset_id"] in references or symbols or examples) and not index:
            return 0
        common = words.intersection(_keys(a)[1]) if a.get("family") != "start" else set()
        if index:
            return len(common.union(index[2]))
        return 0 if query.account or a.get("family") == "start" else len(common)

    threshold = max((support(a) for a in ranked), default=0) // 2
    ranked = [
        a for a in ranked if support(a) > threshold or a["asset_id"] in titles and support(a) >= 2
    ]

    def order(a):
        exact, matches, preferred, role, title, intro, size = _page_rank(a, query)
        hit = best.get(a["asset_id"])
        extra = hit[0][0] if hit else 0
        quality = page_scores[a["asset_id"]] + 0.85 * extra + 0.25 * matches
        # For equivalent call sites the surrounding explanation should
        # be in the requested language, even when the code is identical.
        return exact, bool(examples) and preferred, quality, preferred, title, role, intro, size

    ranked.sort(key=order, reverse=True)
    return ranked, {sid: item[1] for sid, item in focus.items()}


def _result(rows, total):
    return {
        "outcome": "found" if rows else "not_found",
        "total": total if rows else 0,
        "results": rows,
    }


def _annotate(row, asset):
    row.update({k: asset[k] for k in ("locale", "role", "family", "title") if asset.get(k)})
    return row


def _weak(row, asset, query):
    # A board match plus one generic word does not support a detailed task.
    keys = _keys(asset)[1]
    if query.download or query.required.intersection(_DEPENDENCIES) - keys:
        return True
    if re.fullmatch(r"#{1,6}\s+[^\n]+", row["snippet"]):
        return True
    words = query.words - query.required
    missing = words - keys
    if len(missing) * 2 > len(words):
        missing = missing.difference(_tokens(row["heading"]), _tokens(row["snippet"]))
    return len(missing) * 2 > len(words)


def search(db, assets: list[dict], q: str, limit: int) -> dict:
    """Return revision-bound excerpts on authorized, filtered, ready pages."""
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(q, str) or len(q) > 2048:
        raise ValueError("Invalid question or limit")
    # A posting and its first chunk must stay in the same SQLite snapshot,
    # even while another connection replaces an indexed revision.
    own = not db.in_transaction
    if own:
        db.execute("BEGIN")
    try:
        return _search(db, assets, q, limit)
    finally:
        if own:
            db.execute("ROLLBACK")


def _search(db, assets, q, limit):
    from . import operating

    best = {}
    query = None
    symbols = set()
    if not q.strip():
        pages = rank_files(assets, q)
    else:
        query = _query(q, assets)
        symbols = _code_symbols(q, query.products)
        assets, directories = _split(assets)
        if query.download and directories:
            rows = [
                _annotate(r, a)
                for a in sorted(directories, key=_stable)
                for r in center_downloads.entries(db, a, query.words)
            ]
            if rows or center_downloads.constrained(query.words):
                return _result(rows[:limit], len(rows))
        pages, best = _search_pages(db, assets, query, symbols)
        # Code comments about switching off a peripheral do not establish
        # how to power off the whole device in a guides-only search.
        actions = operating.named(assets, q, guides=True)
        if actions is not None:
            pages = [
                a
                for a in pages
                if (row := best.get(a["asset_id"])) and operating.supports(db, a, row, actions)
            ]
    results = []
    for a in pages:
        row = best.get(a["asset_id"])
        # The document title already appears on the result. Use the original
        # introduction for the excerpt instead of repeating an H1 as evidence.
        if not row or (
            not symbols
            and re.fullmatch(r"#\s+[^\n]+", row["snippet"])
            and fold(row["heading"]) == fold(a.get("title"))
        ):
            row = _introduction(db, a, query.required if query else ()) or row
        if row:
            if query and _weak(row, a, query):
                row["review_required"] = True
            if (
                query
                and a.get("family") not in {"start", "download"}
                and not query.account
                and not symbols
            ):
                row = center_evidence.complete(db, row, query.text)
            results.append(_annotate(row, a))
        if len(results) >= limit:
            break
    return _result(results, len(pages))
