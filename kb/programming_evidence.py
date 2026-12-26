"""Resolve interface contracts, examples, and their implementation separately."""

from __future__ import annotations

import re

from .source_evidence import FLAGS, UIFLOW, flat

_INTEREST = re.compile(
    r"\b(?:m5gfx|m5cardputer|record_into|uiflow\s*2(?:\.0)?|micropython|"
    r"keyboard|userdemo|getaccel|getgyro|playraw|wateringunit)\b|"
    r"应用列表|哪些应用|应用程序|哪些程序|预装|出厂.*(?:软件|应用|程序|App)|\buser[\s_-]*demo\b|\bpre-?installed.*apps?\b|"
    r"键盘|录音|写入.{0,10}(?:SD|存储)|(?:出厂|预装|原厂).*SD|SD.*出厂|M5Cardputer-UserDemo|"
    r"74HC138|Grove.*(?:线|引脚)|\bY[0-7]\b.*(?:扫描|选通)|\bRGB\(\)|接\s*Unit\b|\bUnit\s+\w+.*(?:ADC|电压)|I2C.*(?:scan|扫描)|(?:scan|扫描).*I2C",
    FLAGS,
)
_SYMBOL = re.compile(r"(?<![\w.])(?:M5\.)?([A-Z_]\w*)\.([A-Z_]\w*)(?![\w./])", FLAGS)
_UI = re.compile(r"\b(?:uiflow\s*2(?:\.0)?|micropython)\b", FLAGS)
_SIG = re.compile(
    r"参数|原型|用法|重载|签名|返回|声明|怎么|如何|读取|前两项|传入|第.项|坐标|"
    r"\b(?:overloads?|signatur\w*|überladungen|standardwerte|parameters?|usage|defaults?|returns?|how)\b",
    FLAGS,
)


def interested(q):
    return bool(_INTEREST.search(q))


def call_not_filename(q):
    """Do not split a qualified method into a file and an 'example' branch."""
    return bool(
        _UI.search(q)
        and re.search(
            r"(?<![\w.])(?:(?:Recorder|Player|Speaker|Mic|Imu|Display|Lcd|RGB)\.\w+\b|Recorder\s+(?:record_into|create_pcm_buf)\b)",
            q,
            FLAGS,
        )
        and (_SIG.search(q) or re.search(r"示例|\b(?:sample|example|sync|pcm)\b", q, FLAGS))
        and not re.search(
            r"下载|附件|源文件|原件|文件名|\.py\b|\b(?:files?|download|pdf|source code)\b", q, FLAGS
        )
    )


def _graphics(src):
    # A public method can be introduced by a macro. Require both the exact
    # invocation and the matching formal with defaults, never a dependency URL.
    symbols = list(dict.fromkeys(re.findall(r"\bdraw[A-Za-z0-9_]+\b", src.q, FLAGS)))
    if len(symbols) != 1 or src.has(r"\b(?:LovyanGFX|Adafruit|TFT_eSPI|U8g2|LVGL|CircuitPython)\b"):
        return None
    name = symbols[0]
    file = name.lower().endswith("file")
    base = name[:-4] if file else name
    api = src.code("M5GFX", "src/lgfx/v1/LGFXBase.hpp")
    if not api:
        return None
    call = api.locate(r"^\s*(\w+)\(\s*" + re.escape(base) + r"\s*,\s*\w+\s*\)\s*$")
    if not call:
        return None
    macro = api.lines[call - 1].strip().partition("(")[0]
    start = api.locate(r"^\s*#define\s+" + re.escape(macro) + r"\(")
    if not start:
        return None
    formal = api.lines[start - 1].partition("(")[2].partition(",")[0].strip()
    if not formal.isidentifier():
        return None
    end = start
    while end < call and api.lines[end - 1].rstrip().endswith("\\"):
        end += 1
    signature = r"^\s*(?:inline\s+)?\w+\s+" + re.escape(formal) + (r"##File" if file else "") + r"\("
    hits = list(api.positions(signature, start=start, stop=end))
    if not hits:
        return None
    if file:
        # One compact range covers the generated file overloads and the
        # separate instantiation proves which concrete image type is meant.
        parts = [api.span(hits[0], hits[-1]), api.span(call, call)]
    else:
        parts = [api.span(start, hits[-1]), api.span(call, call)]
    return src.result(
        "macro_declaration",
        *parts,
        complete=bool(
            len(hits) >= 2
            and src.has(
                r"原型|声明|参数|重载|签名|缺省|默认|返回|前两项|传入|第.项|坐标|overload|signatur|berladung|standardwert|parameter|default|return"
            )
            and not src.has(
                r"性能|耗时|速度|fps|crash|报错|失败|故障|编译|版本|举例|示例|用法|如何|怎么|是否支持|是否可以|正确调用|支持格式|屏幕|显示|读取|格式支持|转换|SD卡|挂载|初始化|Arduino|"
                r"\b(?:time|error|version|bug|sample|example|usage|speed|how|format|why)\b"
            )
        ),
    )


def _key_reader(src, board):
    if not board or not src.has(
        r"键盘|按键|keyboard|M5Cardputer\.update|74hc138|isChange|\bY[0-7]\b.*选通"
    ):
        return None
    if not src.has(
        r"中断|轮询|扫描|矩阵|译码|74hc138|选通|更新|换键|按键变化|isChange|update\b|\bINT\b|interrupts?|polling|scan|matrix"
    ):
        return None
    library = "M5Cardputer"
    dependency = src.code(library, "src/utility/Keyboard/Keyboard.cpp")
    if not dependency:
        return None
    target = flat(board.asset["product"])
    # Resolve from the board dispatch in the source, not a guessed layout.
    if not board.locate(r"github\.com/m5stack/" + library + r"(?:\s|\)|$)"):
        return None
    token = re.escape(re.sub(r"v\d+$", "", target.removeprefix("m5")))
    branch = dependency.locate(r"board_M5" + token + r"\b")
    if not branch or branch == len(dependency.lines):
        return None
    found = re.search(r"make_unique<(\w+)KeyboardReader>", dependency.lines[branch])
    if not found:
        return None
    name = found[1]
    stem = "src/utility/Keyboard/KeyboardReader/" + name
    driver = src.code(library, stem + ".cpp")
    if not driver:
        return None
    if src.has(r"矩阵|扫描|译码|74hc138|选通|scan|matrix") and not src.has(r"中断|interrupt"):
        header = src.code(library, stem + ".h")
        keys = src.code(library, "src/utility/Keyboard/Keyboard.h")
        if not header or not keys:
            return None
        wiring = header.between(r"\boutput_list\b", r"\bX_map_chart\b")
        coordinates = driver.between(
            r"for\s*\(.+<\s*\d+;.*\)", r"_key_list\.push_back", start=driver.locate(r"::update\(") or 1
        )
        table = keys.between(r"const\s+\w+\s+_key_value_map\[", r"\}\s*;", within=80)
        if not (wiring and coordinates and table):
            return None
        if src.has(r"地址输入|地址线|行列引脚|引脚顺序|address pins?"):
            connections = board.near(r"^\|\s*74HC138\s*\|", before=3)
            drive = driver.between(r"::set_output\(", r"^}", within=20)
            if connections and drive:
                return src.result(
                    "matrix_wiring",
                    connections,
                    wiring,
                    drive,
                    complete=bool(
                        "A2/A1/A0" in board.text(connections)
                        and not src.has(r"按键|键值|时序|延时|频率|极性|改线|重映射|自定义|key values?")
                    ),
                )
        return src.result(
            "matrix_scan",
            wiring,
            coordinates,
            table,
            complete=bool(
                "X_map_chart" in driver.text(coordinates)
                and "coor.y" in driver.text(coordinates)
                and not src.has(
                    r"改键|重映射|自定义|回调|remap|custom|callback|debounc|ghost|完整|所有代码|实现代码|翻转|倒序|接线|错误|不工作|ghosting|时序"
                )
            ),
        )
    controller = src.code(library, "src/M5Cardputer.cpp")
    if not controller:
        return None
    update = controller.between(r"::update\(", r"^}", within=16)
    dispatch = dependency.between(r"::updateKeyList\(", r"^}")
    if src.has(r"isChange|换键|按键变化"):
        change = dependency.between(r"::isChange\(", r"^}")
        return src.result("keyboard_update", update, dispatch, change, complete=bool(change))
    if src.has(r"中断|轮询|\bINT\b|interrupt|polling"):
        irq = driver.between(
            r"^void .*::gpio_isr_handler\(", r"_isr_flag\s*=\s*false", within=60, after=1
        )
        if not irq:
            return None
        # Evidence for the actual event path does not prove that the caller
        # can remove update() or obtain an interrupt callback.
        return src.result(
            "keyboard_interrupt",
            update,
            dependency.span(branch, dispatch.end) if dispatch else None,
            irq,
            complete=bool(
                "attachInterrupt" in driver.text(irq)
                and not src.has(
                    r"instead|avoid|免轮询|回调|callback|取代|替代|不调用|blocking|阻塞|怎么|how|自定义|custom|修改|无法|示例|程序|代码|error|fail|引脚|哪个脚|接口|重写|库版本"
                )
            ),
        )
    return src.result(
        "keyboard_update", update, dispatch, driver.near(r"::update\(", after=10), complete=True
    )


def _firmware(src, board):
    """Follow only a published firmware link and a call present in that app."""
    if not board or not src.has(r"出厂|预装|原厂|默认|default|pre-?installed|user[\s_-]*demo"):
        return None
    storage = src.has(r"\b(?:micro)?SD(?:card)?\b|存储卡")
    listing = src.has(r"\bapps?\b|应用|哪些程序|什么程序|软件列表")
    if not (storage or listing):
        return None
    match = r"github\.com/m5stack/([\w-]+-UserDemo)\b"
    link = board.near(match)
    if not link:
        return None
    repo = re.search(match, board.text(link), FLAGS)[1]
    readme = src.code(repo, "README.md")
    if (
        not readme
        or not board.asset.get("sku")
        or not any(
            readme.locate(r"/products/sku/" + re.escape(sku) + r"(?:\)|/|\s|$)")
            for sku in board.asset["sku"].split("/")
        )
    ):
        return None
    if listing and not storage:
        boot = src.code(repo, "main/main.cpp")
        if not boot or not (start := boot.locate(r"\bapp_main\(void\)")):
            return None
        loop = boot.locate(r"^\s*while\s*\(", start=start)
        calls = list(boot.positions(r"^\s*[\w().>_-]+\.installApp\(", start=start, stop=loop))
        if not loop or not calls or calls != list(range(calls[0], calls[-1] + 1)):
            return None
        span = boot.span(calls[0], calls[-1])
        if not span:
            return None
        specific = src.has(r"user[\s_-]*demo") and src.has(
            r"列表|列出|哪些|注册了|包含.*程序|which|list|installed apps|what apps"
        )
        uncertain = src.has(
            r"这台|批次|到手|实机|我的|重装|刷入|安装步骤|下载|菜单|功能|如何|怎么|运行|支持|"
            r"\b(?:how|why|menu|missing|my|shipped|support|installing|flash|run|can|does)\b"
        )
        return src.result(
            "firmware_registration",
            link,
            readme.near(r"/products/sku/"),
            span,
            complete=bool(
                specific and not uncertain and not boot.locate(r"^\s*#if", start=start, stop=loop)
            ),
        )
    app = src.code(repo, "main/apps/app_sdcard/app_sdcard.cpp")
    hal = src.code(repo, "main/hal/hal.cpp")
    if not app or not hal:
        return None
    invoke = app.between(r"::onOpen\(", r"GetHAL\(\)\.sdCardProbe\(", within=45)
    code = hal.between(r"::sdCardProbe\(", r"fclose\(", after=1)
    return src.result(
        "firmware_file_io",
        link,
        invoke,
        code,
        complete=bool(
            code
            and src.has(r"写|writ|保存|覆盖|改动|修改")
            and re.search(r"\bfwrite\(", hal.text(code))
            and not src.has(
                r"容量|速度|故障|失败|写保护|支持格式|recover|maximum|speed|format|error|fail|log files"
            )
        ),
    )


def _sensor(src, board):
    if not board:
        return None
    name = flat(board.asset["product"])
    if src.has(r"\brgb\b|彩灯") and src.has(r"板载|内置|操作|on[ -]?board|built[ -]?in"):
        reference = src.api("hardware/rgb")
        if not reference:
            return None
        if src.has(
            r"外接|灯带|外置|扩展|画图|图形|绘图|external|strip|draw\w*|pixel|display|NeoPixel|Unit RGB"
        ):
            return None
        hardware = board.section(r"RGB LED") or board.near(r"^\|\s*RGB LED\b")
        target = reference.locate(r"^\s*\|\s*" + re.escape(name) + r"\s*\|")
        notice = reference.near(r"\b" + re.escape(name) + r",.*RGB\(", before=1, after=1)
        binding = notice or (reference.span(target, target) if target else None)
        if not hardware or not binding:
            return None
        if "M5Unified" in reference.text(binding):
            sample = reference.between(
                r"^The .*M5Unified LED.*driver", r"M5\.Led\.display\(", within=20
            )
        else:
            sample = reference.between(
                r"from hardware import RGB", r"\.set_color\(", before=1, within=16
            )
        return src.result(
            "onboard_led",
            hardware,
            binding,
            sample,
            complete=bool(
                sample
                and not src.has(
                    r"API.*参数|故障|失败|pwm|接口地址|报警|频率|闪烁|自定义|同时|模拟|实时|传感|光强|定时|亮度|渐变|呼吸|原理|传输|调试|电路|电流|电压|脚本|模式|FASTEST|mode|display|brightness|效果|示例代码|IO口|组装|接线|接入|端口|错误|error|fail|port|pin|why|firmware|version"
                )
            ),
        )
    if src.has(r"getAccel|getGyro|加速度.*角速度|角速度.*加速度"):
        ref = src.api("hardware/imu")
        if not ref:
            return None
        sample = [
            a
            for a in src.items(UIFLOW)
            if a["path"].startswith("examples/controllers/")
            and flat(a["path"].split("/")[2]) == name
            and a["path"].endswith("_imu_example.py")
        ]
        demo = src.open(sample[0]) if len(sample) == 1 else None
        if not demo:
            return None
        if src.has(
            r"喇叭|扬声器|录音|音量|供电|电池|USB|屏幕|芯片型号|Speaker|tone\(|displa[y]|按键|显示|LCD|磁力|波形|FFT|"
            r"采样率|频率|带宽|量程|校准|原始寄存器|报错|rate|frequency|calibrat|magnet|offset|power|range|error"
        ):
            return None
        calls = demo.between(r"\.getAccel\(", r"\.getGyro\(", after=4)
        accel = ref.near(r"^### .*IMU\.getAccel\(", after=3)
        gyro = ref.near(r"^### .*IMU\.getGyro\(", after=3)
        parts = re.findall(r"\b(?:BMI|MPU|BMM|ICM)[-_]?\w+\b", src.q, FLAGS)
        if any(not board.locate(re.escape(chip)) for chip in parts):
            return None
        return src.result(
            "imu_units",
            calls,
            accel,
            gyro,
            complete=bool(
                calls
                and accel
                and gyro
                and "gravity" in ref.text(accel)
                and "degrees per second" in ref.text(gyro)
                and not src.has(
                    r"完整程序|项目|写个|生成|换算|改成|转换|\bsi\b|convert|translate|°|倾角|旋转|触发|方向|位置|哪个引脚|哪一版|revision|wiring|source code"
                )
            ),
        )
    return None


def _audio(src, board):
    calls = [
        (a.lower(), b.lower())
        for a, b in _SYMBOL.findall(src.q)
        if a.lower() in {"recorder", "player", "speaker"}
    ]
    if not calls:
        calls = [
            (a.lower(), b.lower())
            for a, b in re.findall(r"\b(Recorder)\s+([a-z][a-z0-9]*_[a-z0-9_]+)\b", src.q, FLAGS)
        ]
    if (
        not calls
        and src.has(r"\bRecorder\b")
        and src.has(r"内存|缓冲|buffer")
        and not _SYMBOL.search(src.q)
    ):
        calls = [("recorder", "record_into")]
    if not calls and board and src.has(r"录音.*(?:回放|播放)|record.*playback"):
        return _playback(src, board)
    if (
        len(calls) != 1
        or len(_SYMBOL.findall(src.q)) > 1
        or src.has(r"getAccel|getGyro|蓝牙|协议|示波器|报错|失败|为何|why|error|crash")
    ):
        return None
    owner, method = calls[0]
    if (owner, method) == ("speaker", "playraw") and not board and src.has(r"PCM|采样|格式|format"):
        ref = src.api("hardware/speaker")
        if not ref or src.has(
            r"原理图|Arduino|(?:Core|Atom|Cardputer|Stick|Tab|StackChan|Stamp|Unit|Hat)[A-Z\d]"
        ):
            return None
        frame = ref.between(r"^### .*Speaker\.playRaw\(", r"interleaved", after=1, within=30)
        return src.result(
            "audio_format",
            frame,
            complete=bool(
                frame
                and not src.has(
                    r"示例|转换|MP3|错误|example|convert|WAV|压缩|SD\s*卡|声道转换|参数|默认|噪音|多少次|代码|缓冲"
                )
            ),
        )
    if owner != "recorder" or not src.has(
        r"异步|同步|缓冲|内存|签名|原型|参数|示例|sample rate|example|signature|buffer|parameters?|pcm|sync"
    ):
        return None
    ref = src.api("system/audio." + owner)
    if not ref:
        return None
    decl = ref.section(re.escape(owner + "." + method) + r"\(")
    if not decl:
        return None
    init = ref.section(r"class audio\.Recorder\(")
    if not init:
        return None
    # Prefer the original reStructuredText, which retains cross-references
    # and the buffer length expression lost in generated Markdown.
    raw = src.code("uiflow-micropython", "docs/source/system/audio.recorder.rst")
    if raw and method == "record_into":
        section = raw.between(
            r"^\.\. method:: Recorder\.create_pcm_buf\(", r"^\s*:rtype: bool", within=40
        )
        constructor = raw.between(
            r"^\.\. class:: (?:audio\.)?Recorder\(", r"^\s*:param bool stereo:", within=18
        )
        if section and constructor and "Recorder.record_into(" in raw.text(section):
            decl, init = section, constructor
    examples = bool(src.has(r"示例|例程|例子|example|sample code"))
    contract_only = not src.has(
        r"停止|终止|重启|结束|错误|故障|出错|具体代码|录制时间|返回空|播放|音量|引脚|代码|录音文件|while|stop|end a recording|interrupt|cancel|save|wav|amr|code sample|streaming|loss"
    )
    if not board:
        if src.has(r"(?:Stick|Core|Atom|M5|Tab|Cardputer|Chain|StackChan|Stamp|Unit|Hat|[A-Z]\d{3})"):
            return None
        return src.result("audio_api", decl, init, complete=not examples and contract_only)
    sample = _audio_example(src, board)
    if not sample or not (constructor := sample.near(r"=\s*Recorder\(")):
        return None
    if examples:
        call = sample.near(r"\." + re.escape(method) + r"\(", before=1, after=2)
        if not call or (src.has(r"\bsync\b|synchronous|同步") and "False" in sample.text(call)):
            return src.result("audio_api", decl, init, constructor)
        return src.result("audio_api", decl, init, call, complete=contract_only)
    return src.result(
        "audio_api", decl, init, constructor, complete=method == "record_into" and contract_only
    )


def _audio_example(src, board):
    name = flat(board.asset["product"])
    pages = [
        a
        for a in src.items(UIFLOW)
        if a["path"].startswith("examples/controllers/")
        and flat(a["path"].split("/")[2]) == name
        and a["path"].endswith("_audio_example.py")
    ]
    return src.open(pages[0]) if len(pages) == 1 else None


def _playback(src, board):
    if src.has(
        r"录音流|缓冲|PCM|record_into|蓝牙|I2S|SD卡|stream|error|故障|失败|同步|并发|同时|全双工|定时|计划|闹钟|\d\s*:\s*\d|自启动"
    ):
        return None
    sample = _audio_example(src, board)
    if not sample:
        return None
    init = sample.between(
        r"BtnA\.setCallback\(", r"record_file_path\s*=\s*['\"]", within=14
    ) or sample.between(r"=\s*Recorder\(", r"=\s*Player\(", before=1, within=5)
    record = sample.between(r"if not .*is_recording\(", r"\.record\(", within=14) or sample.near(
        r"\.record\(", before=3
    )
    play = sample.between(
        r"^\s*if recorder\.is_recording\(", r"\.play\(", after=2, within=24
    ) or sample.near(r"\.play\(", before=1, after=2)
    if not (init and record and play):
        return None
    return src.result(
        "file_record_playback",
        init,
        record,
        play,
        complete=bool(
            all("file://" in sample.text(r) for r in (record, play))
            and not src.has("原理|接线|调试|完整|代码|格式|音量|降噪|降采样|边录边播|延迟|时长")
        ),
    )


def _unit(src, products):
    units = [x for x in products if x["product"].startswith("Unit ")]
    hosts = [x for x in products if "/core/" in x["path"]]
    if len(units) != 1 or len(hosts) > 1 or len(products) != len(hosts) + 1:
        return None
    unit = src.open(units[0])
    host = src.open(hosts[0]) if hosts else None
    if not unit or (hosts and not host):
        return None
    name = flat(unit.asset["product"].removeprefix("Unit "))
    if not name.isascii() or not name.isalnum():
        return None
    device = re.sub(r"(?:iii|ii|iv)$", "", name)
    driver = src.code("uiflow-micropython", "m5stack/libs/unit/" + device + ".py")
    if not driver:
        return None
    if src.has(r"ADC|电压|voltage|get_voltage|get_raw|接\s*Unit\b|Grove.*(?:线|引脚)"):
        if src.has(r"get_raw\b"):
            voltage = driver.between(r"^\s*def get_voltage\(", r"return .*\.read_uv\(")
            raw = driver.between(r"^\s*def get_raw\(", r"return .*\.read_u16\(")
            if voltage and raw and not host:
                return src.result(
                    "adc_api",
                    raw,
                    voltage,
                    complete=bool(
                        "65535" in driver.text(raw)
                        and not src.has(
                            r"引脚|接线|供电|精度|误差|干湿|示例|适用|故障|换算|原理|校准|convert|range in volts|accuracy"
                        )
                    ),
                )
        wiring = driver.between(r"self\.\w+\s*=\s*Pin\(port\[", r"return .*\.read_uv\(")
        pins = unit.near(r"^\|\s*PORT\..*Analog Output", before=2)
        if not wiring:
            return None
        if not host:
            if src.has(r"引脚|接线|接入|主控|连接|连线|接\s*Unit|接到|connect|wiring|supply|供电"):
                return None
            return src.result(
                "adc_api",
                wiring,
                pins,
                complete=bool(
                    pins
                    and "ADC(" in driver.text(wiring)
                    and src.has(r"返回|单位|returns?|unit of")
                    and not src.has(r"量程|精度|误差|范围|校准|干湿|range|calibrat")
                ),
            )
        bus = host.near(r"^\|\s*PORT\.(?:CUSTOM|A)\s*\|", before=2)
        return src.result(
            "adc_and_port",
            wiring,
            pins,
            bus,
            complete=bool(
                pins
                and bus
                and "ADC(" in driver.text(wiring)
                and len(set(re.findall(r"\bG\d+\b", host.text(bus)))) >= 2
                and not src.has(
                    r"精度|误差|电流|量程|干湿|校准|范围|原因|示例|为什么|失败|故障|具体程序|教程|accuracy|power|supply|safe|calibrat|range|error|why|example"
                )
            ),
        )
    if host and src.has(r"detect|troubleshoot|扫描|找不到|排查|识别|\bscan\b"):
        api = src.api("hardware/i2c")
        model = flat(host.asset["product"])
        scan = (
            api.between(r"Scan PORT\.A on " + re.escape(model) + r"\b", r"\.scan\(", within=12)
            if api
            else None
        )
        spec = unit.near(r"^\|.*(?:I2C|I²C).*0x") or unit.near(r"0x", before=1, after=2)
        return src.result("bus_diagnostics", host.near(r"^\|\s*PORT\.A\s*\|", before=2), spec, scan)
    return None


def lookup(src):
    if not interested(src.q):
        return None
    if src.has(r"\bM5GFX\b") and _SIG.search(src.q) and not _UI.search(src.q):
        return _graphics(src)
    if not (
        _UI.search(src.q)
        or src.has(
            r"wateringunit|Grove.*(?:线|引脚)|\bRGB\(\)|接\s*Unit\b|\bUnit\s+\w+.*(?:ADC|电压)|I2C.*(?:scan|扫描)|(?:scan|扫描).*I2C"
        )
    ):
        board = src.single()
        return _key_reader(src, board) or _firmware(src, board)
    if src.has(r"Arduino|ESP[-_ ]?IDF|\bUIFlow1\b"):
        return None
    products = src.products()
    if (
        not products
        and (unit := src.has(r"^\s*([a-z][a-z0-9]+)Unit\.get_(?:raw|voltage)\b"))
        and not src.has(
            r"\b(?:[A-Z]\d{3}|Cardputer|Core\w*|Atom\w*|Stick\w*|Stamp\w*|Unit\s+\w+|Hat|Tab\w*|V\d)\b"
        )
    ):
        from .source_evidence import PRODUCTS

        products = [
            a for a in src.items(PRODUCTS) if a.get("product", "").lower() == "unit " + unit[1].lower()
        ]
    if len(products) == 2 or (len(products) == 1 and products[0]["product"].startswith("Unit ")):
        return _unit(src, products)
    if len(products) > 1:
        return None
    board = src.single()
    if (
        board
        and src.has(r"main\.py|boot\.py|自启动|开机")
        and src.has(r"黑屏|排查|blank screen|troubleshoot")
    ):
        guide = src.tutorial("uiflow2/m5" + flat(board.asset["product"]) + "/program")
        if guide:
            return src.result(
                "startup_diagnostics",
                guide.near(r"Boot Option", after=3),
                guide.near(r"Run Once.*Run Always", after=4),
                guide.near(r"WebTerminal.*串行端口", after=4),
            )
    if board and src.has(r"启动\s*UIFlow\s*2\s*$"):
        guide = src.tutorial("uiflow2/m5" + flat(board.asset["product"]) + "/program")
        if guide:
            return src.result(
                "startup_options",
                guide.near(r"Boot Option", after=3),
                guide.near(r"Run Once.*Run Always", after=4),
            )
    return _sensor(src, board) or _audio(src, board)
