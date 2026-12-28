"""Evidence for board interfaces, components and firmware behaviour.

Find the two ends of a link before joining. A pin map cannot establish safe
power, mechanical fit or tested compatibility. Mark those gaps explicitly.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from . import editions
from .evidence_sources import INTEGRATION, WEB
from .source_evidence import FLAGS, PRODUCTS, flat

_INTEREST = re.compile(
    r"串口|外接.{0,12}chain|设备地址|设备编号|\bchain\b.{0,45}\b(?:external|id|address)\b|控制器型号|驱动芯片|控制芯片|分辨率|controller.*bus|display.*resolution|排针|hat\d*排|端口对应|引脚对应|对(?:应|接).{0,8}引脚|共用|回中|回位|复位机构|尼龙|表带|ベルト|バンド|邮票孔|焊盘|"
    r"供电|带载|实[际测]|3\.3\s*[vV]|电池|续航|充电|用多久|运行时长|工作时长|"
    r"兼容|主控|主机|适配|叠加|连接|能接|堆叠|跳线|共阴|共阳|预装|出厂|原厂|刷好固件|已充满|内存|"
    r"蓝牙|打断|离线|中文支持|支持中文|中文设置|手机.*语言|指示灯|Gamepad|Module\d+.*(?:和|与)|\b(?:I2S|I2C|BMI\d+|BMM\d+)\b|"
    r"\b(?:port[ ._-]?a|header|pins?|return to cent\w*|self[- ]cent\w*|joystick|strap|"
    r"bluetooth|BLE|battery|charging|power supply|runtime|PSRAM|compatible|compatibility|"
    r"stack(?:ed)?|work with|used with|connect\w*|reflash\w*|SWD|pre-?installed|M5Burner|Windows|MCP|interrupt\w*)\b",
    FLAGS,
)


def interested(q):
    return bool(_INTEREST.search(q) or editions.length_variant(q))


def _port(src, doc):
    if not src.has(r"排针|\b(?:header|hat2?)(?:[ -]bus)?\b|共用") or not src.has(
        r"port[ ._-]?[abc]|grove|HY2|[abc]\s*口"
    ):
        return None
    target = src.has(r"port[ ._-]?([abc])\b") or src.has(r"([abc])\s*口")
    port = re.escape(target[1]) if target else "[ABC]"
    flow = doc.between(r"\bPORT[ ._-]?" + port + r"\b\s*$", r"^\|\s*PORT\.", within=8)
    port_map = flow or doc.near(r"^\|\s*PORT\." + port + r"\s*\|", before=2)
    header = doc.section(r"(?:HAT\d*[- ]?Bus|Pin Header|排针)")
    if (
        not port_map
        or not header
        or len(set(re.findall(r"port[ ._-]?([abc])\b", src.q.lower(), FLAGS))) > 1
        or src.has(
            r"兼容|蓝牙|功耗|电流|供电|I2C 地址|compatible|power|battery|current|uiflow|microPython"
        )
    ):
        return None
    return src.result(
        "port_and_header",
        port_map,
        header,
        complete=bool(
            len(set(re.findall(r"\bG\d+\b", doc.text(port_map)))) >= 2
            and _pins(doc, header)
            and not src.has(r"改造|转接|焊|solder|adapter")
        ),
    )


def _component(src, doc):
    if not src.has(r"回中|回位|复位机构|self[- ]cent|return to cent"):
        return None
    # A vendor part number must actually occur on this product's approved
    # schematic, not just in the user question or on another board.
    parts = [p for p in src.items(WEB) if p.get("subject") and p["subject"] != "MCP"]
    for p in parts:
        part = p["subject"]
        ref = src.web(part)
        if not ref:
            continue
        for schem in src.schematics(doc):
            pos = schem.locate(r"^\s*" + re.escape(part) + r"\s*$")
            if not pos:
                continue
            code = src.pdf_range(schem, schem.span(pos - 1, pos))
            if not code:
                continue
            name = ref.locate("^" + re.escape(part) + "$")
            feature = ref.locate(r"复位机构|回位机构|Return mechanism")
            if not name or not feature or feature <= name:
                continue
            # Skip site navigation and the vendor's legend for unrelated
            # lifecycle states between the product name and the table.
            identity = ref.span(name, name + 1)
            spec = ref.span(feature, feature + 1)
            if not spec or any(
                x.upper() != part.upper() for x in re.findall(r"\bRKJ\w+", src.q, FLAGS)
            ):
                continue
            return src.result(
                "schematic_component",
                code,
                identity,
                spec,
                complete=bool(
                    re.fullmatch(r"(?:有|无|Yes|No)", ref.lines[spec.end - 1].strip())
                    and not src.has(
                        r"精度|误差|角度|偏移|寿命|力度|漂移|软件|accuracy|force|drift|angle|lifetime"
                    )
                ),
            )
    return None


def _radio(src, doc):
    if not src.has(r"蓝牙|\b(?:bluetooth|ble)\b"):
        return None
    # Follow tutorial links only from the target page. A different controller's
    # setup steps, a chip name or an unrelated BLE sample cannot answer this.
    if src.has(
        r"版本|距离|协议栈|低功耗|蓝牙音频|源码|编程|接线|引脚|classic|audio|range|mesh proxy|"
        r"arduino|micropython|uiflow|code|library|bluetooth\s*\d|\d+\.\d+"
    ):
        return None
    for line in doc.lines:
        for path in re.findall(r"\]\(/zh_CN/(guide/[\w./-]+)\)", line)[:3]:
            tutorial = src.tutorial(path.removesuffix(".md"))
            if not tutorial:
                continue
            pair = tutorial.near(r"蓝牙.*(?:扫描|配对|节点)|(?:配对|连接).*蓝牙")
            restriction = tutorial.near(r"蓝牙.*Wi-?Fi|Wi-?Fi.*蓝牙")
            if pair and restriction:
                link = doc.near(re.escape(path))
                return src.result(
                    "firmware_wireless",
                    link,
                    pair,
                    restriction,
                    complete=not src.has(
                        r"失败|异常|断连|原因|error|fails?|why|how|custom|AP[Ii]|configuration|configure|implement"
                    ),
                )
    return None


def _table(doc, heading):
    start = doc.locate(r"^###\s+" + heading + r"\s*$")
    if not start:
        return None
    stop = doc.locate(r"^::\s*$|^##", start=start + 1, stop=start + 35)
    return doc.span(start, stop - 1) if stop else doc.section(heading)


def _pins(doc, table):
    """Map paired positions to the signal cells on *their own* side."""
    if not table:
        return {}
    pairs = []
    for line in doc.text(table).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) not in {4, 6}:
            continue
        mid = len(cells) // 2
        left, right = cells[mid - 1 : mid + 1]
        if left.isascii() and left.isdigit() and right.isascii() and right.isdigit():
            pairs.append((left, right, " ".join(cells[: mid - 1]), " ".join(cells[mid + 1 :])))
    # Hat headers can number down each column. Infer that layout only from
    # two complete, disjoint runs starting at 1, never from the pin offset alone.
    n = len(pairs)
    column_major = n >= 2 and all(
        (left, right) == (str(i), str(i + n)) for i, (left, right, _, _) in enumerate(pairs, 1)
    )
    pins = {}
    for left, right, ls, rs in pairs:
        if len(left) > 4 or len(right) > 4 or left in pins or right in pins:
            return {}
        if not column_major and int(left) + 1 != int(right):
            return {}
        pins[left], pins[right] = ls, rs
    return pins


def _serial_positions(pins, hostpins):
    """Find the actual opposite UART signals, not a pin number in another row."""

    def pairs(signal, opposite):
        return [
            pin
            for pin, role in pins.items()
            if re.search(r"(?:^|_|\b)" + signal + r"\b", role.partition("/")[0], FLAGS)
            and re.search(r"(?:^|_|\b)" + opposite + r"(?:D[12])?\b", hostpins.get(pin, ""), FLAGS)
            and re.search(r"\b(?:LP)?G\d+\b", hostpins.get(pin, ""), FLAGS)
        ]

    return [(t, r) for t in pairs("TX", "RX") for r in pairs("RX", "TX") if t != r]


def _host_examples(src, pins):
    """Examples with non-console RX/TX, one per distinct GPIO pair."""
    if not any("TX" in v for v in pins.values()) or not any("RX" in v for v in pins.values()):
        return []
    examples = {}
    for a in src.items(PRODUCTS):
        if "/core/" not in a["path"] or not (host := src.open(a)):
            continue
        if not host.locate(r"^\| *(?:SoC|主控芯片) *\| *ESP32(?:-D|\b)"):
            continue
        table = _table(host, r"M5[ -]?Bus")
        header = _pins(host, table)
        for tx, rx in _serial_positions(pins, header):
            if int(tx) + 1 != int(rx):
                continue
            row = host.near(
                r"\|\s*" + tx + r"\s*\|\s*" + rx + r"\s*\|", start=table.start, stop=table.end
            )
            if not row or any("PSRAM" in header[p] or "BUSY" in header[p] for p in (tx, rx)):
                continue
            signals = tuple(re.findall(r"\bG\d+\b", host.text(row), FLAGS))
            if len(signals) == 2:
                examples.setdefault(signals, row)
    return list(examples.values())[:3]


def _chain(src, products):
    """An external node uses the Chain bus, not the host's onboard LED."""
    if len(products) != 2 or not src.has(r"串口|外接|地址|编号|\b(?:UART|external|address|ID)\b"):
        return None
    if not all("/chain/" in a["path"] for a in products):
        return None
    docs = [src.open(a) for a in products]
    if not all(docs):
        return None
    for host, node in (docs, docs[::-1]):
        port = host.near(r"^\|\s*PORT\.CHAIN\s*\|.*UART", before=2)
        bus = node.near(r"^\|\s*通[信讯]方式\s*\|.*UART")
        if not port or not bus:
            continue
        link = node.locate(r"\]\(/zh_CN/arduino/projects/chain/[\w-]+\)")
        example = None
        if link and not src.has(r"UIFlow|Python|ESP-IDF|Home Assistant|ESPHome"):
            topic = re.search(r"\]\(/zh_CN/(arduino/projects/chain/[\w-]+)\)", node.lines[link - 1])[1]
            guide = src.tutorial(topic)
            if guide and flat(node.asset["product"]) in flat(guide.lines[0]):
                example = guide.between(r"\.getDeviceList\(", r"devices\[.*\]\.id\s*;", within=12)
        # The peripheral tutorial can use another board. It does not prove a
        # specific address on this user's physical chain.
        return src.result("chain_addressing", port, bus, example)
    return None


def _bus(src, products):
    if not src.has(
        r"兼容|适配|配接|主控|连接|能接|堆叠|compatible|work with|used with|connect\w*|stack(?:ed)?\b|bus|PSRAM|主机|板载内存|支持"
    ) and not (len(products) == 2 and src.has(r"Module\d+") and src.has(" 和 | 与 ")):
        return None
    hosts = [a for a in products if "/core/" in a["path"]]
    modules = [a for a in products if re.search(r"/(?:module|base|faces)/", a["path"])]
    if len(modules) != 1 or len(hosts) > 1 or len(products) != len(hosts) + 1:
        return None
    mod = src.open(modules[0])
    if not mod:
        return None
    bus = _table(mod, r"M5[ -]?Bus")
    pins = _pins(mod, bus)
    if not hosts:
        if not pins:
            return None
        if src.has(r"大内存|内存更大|PSRAM|large memory") and not src.has(r"自身|板载|onboard"):
            return _memory(src, mod, bus, pins)
        if src.has(r"板载内存"):
            return src.result("module_components", mod.near(r"^\|.*以太网.*W5500|^\|.*W5500.*\|"))
        if not src.has(r"主控|主机|controllers?|hosts?") or src.has(
            r"(?:与|和|跟)主[机控].{0,3}(?:通讯|通信|收发)|communicat\w* with"
        ):
            return None
        # The public compatibility schema can document exclusions or routing;
        # an absent exception is not a guarantee of compatibility.
        kind = "base" if "/base/" in mod.asset["path"] else "module"
        data = src.code("nuxt-m5-docs", "static/compatible/product_" + kind + "_compatible.json")
        entry = None
        if data and mod.asset.get("sku"):
            sku = re.escape(mod.asset["sku"])
            pos = data.locate(r'^\s*"' + sku + r'"\s*:')
            if pos:
                entry = data.span(pos, pos + 2)
                match = re.search(r'"template":\s*"([^"]+)"', data.text(entry)) if entry else None
                if match:
                    parent = data.locate(r'^\s*"' + re.escape(match[1]) + r'"\s*:')
                    if parent and 0 < pos - parent < 90:
                        entry = data.span(parent, pos + 2) or entry
        examples = _host_examples(src, pins)
        return src.result("host_selection", bus, *examples, entry)
    host = src.open(hosts[0])
    if not host:
        return None
    header = _table(host, r"M5[ -]?Bus")
    if not header:
        return None
    if not bus:
        panel = _table(mod, r"Faces Panel Bus")
        if panel:
            guide = src.tutorial(
                "arduino/projects/faces/" + PurePosixPath(mod.asset["path"]).stem.lower()
            )
            bridge = guide.near(r"引脚兼容性.*Faces Bottom.*M5-Bus") if guide else None
            adapter = None
            if bridge:
                matches = [
                    a
                    for a in src.items(PRODUCTS)
                    if a.get("product", "").startswith("Faces Bottom")
                    and a["product"] in guide.text(bridge)
                ]
                mapping = src.code("nuxt-m5-docs", "static/compatible/product_faces_define.json")
                if matches and mapping:
                    part = max(matches, key=lambda x: len(x["product"]))
                    if part.get("sku"):
                        adapter = mapping.between(
                            r'^\s*"' + re.escape(part["sku"]) + r'"\s*:',
                            r'"(?:SCL|I2C_SCL)"',
                            within=48,
                        )
            return src.result("panel_and_bus", bridge, header, adapter, panel)
        return None
    # Match the same physical bus positions in both tables. UART bridge
    # labels must be complementary; no extrapolation to power or firmware.
    match = _serial_positions(pins, _pins(host, header))
    serial = mod.near(r"^\|.*(?:UART|串口|RS232)\s*(?:通信|通讯|接口)|^.*UART.*切换开关")
    if match and serial:
        return src.result(
            "uart_pin_mapping",
            bus,
            header,
            serial,
            complete=not src.has(
                r"供电|负载|固件|电流|机械|尺寸|I2C|SPI|USB|GPIO\d|完整|程序|驱动|协议|失败|异常|故障|不能连接|连不上|不通|如何编程|库函数|"
                r"\b(?:voltage|power|firmware|tested|fully|software|examples?|code|adapter|conflicts?)\b"
            ),
        )
    return src.result("bus_mapping", bus, header) if src.has(r"总线|M5[ -]?Bus|引脚对应") else None


def _memory(src, mod, bus, pins):
    # A mounting candidate must map the module's actual bus positions to
    # all of the declared GPIOs. Merely mentioning PSRAM is not enough.
    section = mod.between(r"^\|\s*\w+\s*\|\s*ESP32 Chip", r"^\|\s*INT\w*\s*\|", within=14)
    if not section:
        return src.result("bus_mapping", bus)
    wiring = {
        signal.upper(): pin.upper()
        for signal, pin in re.findall(r"\|\s*(\w+)\s*\|\s*(G\d+)\s*\|", mod.text(section), FLAGS)
    }
    candidates = []
    for a in src.items(PRODUCTS):
        if "/core/" not in a["path"]:
            continue
        host = src.open(a)
        if not host:
            continue
        ram = host.near(r"^\|\s*PSRAM\s*\|\s*\d+\s*MB")
        if not ram or not host.locate(r"ESP32(?:-D|\s|\|)"):
            continue
        table = _table(host, r"M5[ -]?Bus")
        hostpins = _pins(host, table)
        if not hostpins or not wiring:
            continue
        count = sum(
            any(
                pin in hostpins
                and re.search(r"\b" + wire + r"\b", hostpins[pin], FLAGS)
                and signal.rstrip("N") in label.upper()
                for pin, label in pins.items()
            )
            for signal, wire in wiring.items()
        )
        if count == len(wiring) and count >= 4:
            capacity = int(re.search(r"(\d+)\s*MB", host.text(ram), FLAGS)[1])
            version = tuple(map(int, re.findall(r"\d+", a["product"].partition(" v")[2])))
            candidates.append((capacity, version, a["product"], table, ram))
    if candidates:
        # Show one candidate with the largest published RAM, breaking ties
        # by product revision. Other matches may exist. This is a lead only.
        _, _, _, table, ram = max(candidates, key=lambda x: x[:3])
        return src.result("bus_and_memory", mod.span(section.start, bus.end) or bus, table, ram)
    return src.result("bus_mapping", section, bus)


def _software(src, doc):
    if src.has(r"SWD|reflash|调试口"):
        source = doc.near(r"\[.*(?:内置|内部)固件.*\]\(https://github")
        if source:
            repo = re.search(r"github\.com/m5stack/([\w-]+)", doc.text(source), FLAGS)
            if not repo:
                return None
            starts = []
            for item in src.items("code:" + repo[1]):
                path = item.get("path_in_repo", "")
                if path.endswith("/Core/Src/main.c"):
                    proj = src.code(repo[1], path)
                    if proj:
                        point = proj.near(r"^#define\s+APPLICATION_ADDRESS\s+.*0x\w+")
                        if point:
                            starts.append(point)
            # Addresses in application and bootloader sources are not
            # instructions to erase, connect or reprogram a physical unit.
            return src.result("firmware_project", source, *(starts or [doc.near(r"^\|\s*MCU\s*\|")]))
    if src.has(r"打断|interrupt.*(?:speech|reply|speaking|playback)") and src.has(
        r"语音|播放|播报|说话|reply|playback|speech|speaking"
    ):
        repo = flat(doc.asset["product"])
        code = next((a for a in src.allowed if a.startswith("code:") and flat(a[5:]) == repo), None)
        if not code:
            return None
        readme = src.code(code[5:], "firmware/README.md")
        report = src.code(code[5:], "firmware/tests/ai-audio-device-observations.md")
        if readme and report:
            operation = readme.near(r"For interruption, trigger", before=2, after=4)
            observation = report.between(r"bench-only", r"\bInterrupted\b", after=1, within=12)
            condition = report.near(r"^# .*observations", after=4)
            return src.result(
                "observed_interruption",
                operation,
                condition,
                observation,
                complete=bool(
                    observation
                    and not src.has(
                        r"免唤醒|延迟|多久|所有|保证|必定|自由|任意|功能开发|latency|always|arbitrary|固件版本|升级|默认固件|设置步骤|配置|原因|信号|原理|问题|报错|代码|错误|例程|API|网络|调试|编译|为什么|怎么实现|开发|接入|定制"
                    )
                ),
            )
    if src.has(r"指示灯|status led|charging light|已充满") and src.has(r"充满|充电|charging|battery"):
        code = src.code(doc.asset["product"], "firmware/main/apps/common/status_bar/status_bar.cpp")
        status = doc.between(r"RGB LED.*状态", r"不亮", within=6)
        icon = code.near(r"setCharging\(GetHAL", before=3) if code else None
        if icon or status:
            return src.result("status_display", doc.near(r"状态栏.*电量"), icon, status)
    if src.has(r"(?:手机|app).*(?:中文|语言)|中文支持|支持中文|界面语言|中文设置"):
        setup = src.code(doc.asset["product"], "firmware/main/apps/app_setup/app_setup.cpp")
        app = src.code(doc.asset["product"], "app/lib/view/home/mcp_page.dart")
        return src.result(
            "language_scope",
            doc.near(r"对话语言", before=2, after=1),
            setup.near(r'"Brightness"', before=1, after=6) if setup else None,
            app.near("Access Point Status", after=4) if app else doc.near(r"手机 app 中的设置"),
        )
    if src.has(r"\bMCP\b") and src.has(r"绑定|手机|离线|APP|Home Assistant|offline"):
        if src.has(
            r"外部驱动|控制.*RGB|串口|编程|API|驱动|其他平台|claude|codex|专用服务|开发板|docker|自建|不用|替代|instead|without"
        ):
            return None
        app = src.code(doc.asset["product"], "app/lib/view/home/mcp_page.dart")
        linked = doc.near(r"Home Assistant.*插件.*MCP")
        if app and linked and f"github.com/c1pher-cn/{INTEGRATION}/" in doc.text(linked):
            manual = src.code(INTEGRATION, "README.md")
            state = app.between(r"Access Point Status", r"Access point address")
            if manual and state:
                steps = manual.between(r"^### 安装方法", r"设置.*语音助手.*公开", within=52)
                # One documented integration. Do not diagnose the actual
                # connection or recommend it to someone using a different host.
                if (
                    steps
                    and "toolList.isEmpty" in app.text(state)
                    and not src.has(
                        r"不用|没装|自建|其他平台|自行开发|自行搭建|自定义|本地服务|自己的|stdio|python|SSE|custom|own server|docker|RGB|驱动|外部|api|固件|开发板|代码|插件开发|服务器地址"
                    )
                ):
                    return src.result(
                        "integration_setup",
                        state,
                        linked,
                        steps,
                        complete=bool(
                            src.has(r"如何|怎么|配置|接入|how|setup|configure")
                            and not src.has(r"为什么|原因|报错|失败|无法|why|error|diagnos|fail")
                            and "Offline" in app.text(state)
                            and all(t in manual.text(steps) for t in ("接入点地址", "刷新", "HACS"))
                        ),
                    )
        return src.result(
            "integration_status",
            app.between(r"Access Point Status", r"Access point address")
            if app
            else doc.near(r"手机 app 中的设置.*MCP"),
            app.between(r"Future.*getEndpointsList\(", r"toolList.value\s*=") if app else None,
            linked,
        )
    if src.has(
        r"预装|预烧|出厂时|出厂默认|原厂状态|刷好固件|未刷机|出厂固件\s*$|pre-?installed"
    ) and src.has(r"固件|firmware|预装"):
        if src.has(
            r"烧录步骤|编程|开发|代码|项目|实现|教程|恢复|刷回|重新烧录|刷机方法|restore|build|flash(?:ing)?\b"
        ):
            return None
        link = doc.near(r"出厂.*固件.*https|出厂自带.*固件")
        if not link:
            link = doc.near(r"^### 快速上手\s*$", after=3)
        if link:
            return src.result("firmware_availability", link)
    return None


def _electrical(src, doc):
    if src.has(r"5\s*V|电压|voltage") and src.has(r"实际|实测|带载|measured") and src.has(r"ext|扩展"):
        port = doc.between(r"^### EXT\b", r"\b5VOUT\b", within=14)
        if port:
            for sheet in src.schematics(doc):
                power = sheet.between(r"\bEXT_5VOUT\b", r"battery only", within=13)
                if info := src.pdf_range(sheet, power):
                    return src.result("power_label", port, info)
            return src.result("power_label", port)
    if src.has(r"跳线|共阴|共阳|jumper|common.cathode") and doc.locate(r"跳线帽"):
        name = PurePosixPath(doc.asset["path"]).stem.lower()
        tutorial = src.tutorial("arduino/projects/module/" + name)
        safe = tutorial.between(r"负载与接线", r"工作模式", within=6) if tutorial else None
        return src.result("wiring_constraints", safe, doc.near(r"^\|.*(?:负载能力|最大负载)"))
    if src.has(r"电池|充电|续航|用多久|\bbattery\b"):
        if src.has(r"叠加|电池模块|扩容|能用电池|larger|charging specifications|external|\bDIN\b"):
            pack = src.path(PRODUCTS, "static/zh_CN/module/Module13.2_Battery.md")
            pack_spec = pack.near(r"^- .*电池模块堆叠", before=2, after=3) if pack else None
            if "/module/" in doc.asset["path"]:
                power = doc.between(r"电源模块.*主机供电", r"输出电压\s*=", within=9) or doc.near(
                    r"输入直接相连|输出电压\s*="
                )
                return (
                    src.result(
                        "power_path", power, doc.near(r"\|\s*\d+\s*\|\s*\d+\s*\|\s*5V\s*\|"), pack_spec
                    )
                    if power
                    else None
                )
            if doc.locate(r"Base\s*DIN|DIN\s*Base"):
                base = src.path(PRODUCTS, "static/zh_CN/base/Base_DIN.md")
                return src.result(
                    "battery_options",
                    doc.near(r"(?:DIN\s*Base|Base\s*DIN).*mAh|mAh.*(?:DIN\s*Base|Base\s*DIN)"),
                    base.near(r"锂电池容量", before=2) if base else None,
                    pack_spec,
                )
        if src.has(
            r"电流|开关|操作|屏幕|项目|故障|音频|显示|方案|外接|芯片|演示|关机|断电|待机电流|数据|测量|采集|识别|工作模式|failed|error|power.?off"
        ):
            return None
        if src.has(
            r"用多久|充电.*多久|续航|运行时长|工作时长|how long|run on (?:a )?battery|battery life"
        ):
            # Preserve typed facts and missing-attribute reporting when the
            # caller explicitly requested capacity as well as runtime.
            if src.has(r"容量|电量|电池大小|毫安时|mAh|capacit(?:y|ies)|分别|各多少"):
                return None
            # A capacity is at most a lead. Prefer actual stated durations
            # from the existing field engine when they are present.
            if doc.locate(r"(?:续航|运行时间|工作时间|使用时间).{0,24}\d+\s*(?:h|min|小时|分钟)"):
                return None
            # A comparison matrix or bundled base's rating does not identify
            # the battery actually powering the named controller.
            if doc.locate(r"(?:Base\s*DIN|DIN\s*Base|选配电池|电池底座|电池模块)"):
                return None
            return src.result(
                "battery_rating", doc.near(r"^\|\s*(?:电源|供电|(?:内置)?电池(?:容量)?)\s*\|[^|]*mAh")
            )
    return None


def _sensor_bus(src, board):
    """A sensor address belongs with its labelled signal row and its host."""
    if not src.has(r"\bI2C\b") or src.has(
        r"频率|速率|中断|唤醒|调试|修改|故障|Arduino|UIFlow|scan|error|driver|example|frequency"
    ):
        return None
    parts = set(re.findall(r"\b(?:BMI|BMM|MPU|ICM)\d+\b", src.q.upper(), FLAGS))
    if not parts or any(not board.locate(r"\b" + p + r"\b") for p in parts):
        return None
    rows = []
    for part in sorted(parts):
        pos = board.locate(r"^\|\s*" + part + r"\s*\(0x[\da-f]+\)\s*\|.*(?:SCL|SDA)")
        if not pos:
            continue
        header = next(
            (
                i
                for i in range(pos - 1, max(0, pos - 10), -1)
                if not board.lines[i - 1].startswith("|")
                or re.search(r"\|\s*G\d+\s*\|", board.lines[i - 1])
            ),
            None,
        )
        row = board.span(header, pos) if header and board.lines[header - 1].startswith("|") else None
        if row and re.search(r"\bG\d+\b", board.text(row)):
            rows.append(row)
    if not rows:
        return None
    changes = board.near(r"^\|\s*\d{4}.*(?:移除|替换).*(?:" + "|".join(sorted(parts)) + r")")
    if changes:
        rows.append(changes)
    return src.result(
        "sensor_bus",
        *rows,
        complete=not changes
        and len(rows) == len(parts)
        and not src.has(
            r"地址冲突|不能|无法|示例|代码|寄存器|\b[A-Z]\d{3}\b|0x[a-f\d]{2}|connection|why|conflict|量程|加速度|读写|通信异常"
        ),
    )


def _audio_accessory(src, products):
    if not (src.has(r"\batomic[ _-]echo(?:[ _-]base)?\b") and src.has(r"\bI2S\b")):
        return None
    hosts = [a for a in products if "/core/" in a["path"] and flat(a["product"]) != "atomic"]
    if len(hosts) != 1 or any(flat(x["product"]) != "atomic" and x != hosts[0] for x in products):
        return None
    guide = src.tutorial("arduino/projects/atomic/atomic_echo_base")
    if not guide:
        return None
    hardware = guide.near(r"本教程中使用的主控设备为\s*" + re.escape(hosts[0]["product"]) + r"\b")
    if hardware and not src.has(r"UIFlow|MicroPython|M5Unified|驱动|冲突|Pyramid"):
        calls = guide.between(r"^\w+\.init\(.*I2C", r"I2S BCK", within=2, start=hardware.start)
        if calls and all(key in guide.text(calls) for key in ("I2S DIN", "I2S WS", "I2S DOUT")):
            return src.result(
                "accessory_example",
                hardware,
                calls,
                complete=bool(src.has(r"引脚|pins?|GPIO") and len(src.q) < 68),
            )
    return None


def _specs(src, doc):
    # Compound specification questions need the selected variant or both
    # labelled rows on the same page. Never use a similarly named product.
    if variant := editions.length_variant(src.q):
        line = editions.length_mass_line(doc.lines, variant)
        if line:
            return src.result("length_and_mass", doc.span(line, line), complete=True)
    if src.has(
        r"兼容|尺寸|替换|实测|电[流压]|示例|地址|模式|配置|代码|时序|引脚|供电|主频|频率|颜色|色深|速率|如何|怎么|驱动库|温度|功耗|重量|容量|闪存|内存|触摸|接线|像素格式|文档下载|调试|异常|故障|例程|初始化|采购|价格|安装|协议栈|wiring|frequency|power|storage|example|how|temp|pinout|voltage|weight|memory|touch|width|size|SPI|I2C|UART"
    ):
        return None
    if src.has(r"以太网控制器|ethernet controller") and src.has(r"总线|通信|通讯|bus"):
        labels = ("以太网控制器", "(?:通讯|通信)方式")
    elif src.has(r"驱动芯片|控制芯片|display (?:driver|controller)") and src.has(r"分辨率|resolution"):
        labels = ("(?:显示|屏幕)?(?:驱动|控制)芯片", "分辨率")
    else:
        return None
    spans = []
    for label in labels:
        positions = list(doc.positions(r"^\|\s*" + label + r"\s*\|\s*[^|]+?\s*\|\s*$"))
        if len(positions) != 1 or doc.heading(positions[0]) not in {"规格参数", "规格", "产品参数"}:
            return None
        pos = positions[0]
        value = doc.lines[pos - 1].split("|")[2].strip()
        if label == "分辨率" and not re.fullmatch(r"\d+\s*[x×]\s*\d+", value, FLAGS):
            return None
        if not re.fullmatch(r"[a-z0-9][a-z0-9 ._-]*(?:\s*×\s*\d+)?", value, FLAGS) or value.lower() in {
            "unknown",
            "none",
            "tbd",
            "nc",
        }:
            return None
        spans.append(doc.span(pos, pos))
    return src.result("paired_specs", *spans, complete=True)


def lookup(src):
    if not interested(src.q):
        return None
    if src.has(r"\bM5Burner\b") and src.has(r"\bWindows\s*(?:\d+|XP|Vista)\b|32\s*位"):
        intro = src.tutorial("uiflow/m5burner/intro")
        return src.result("os_download", intro.near(r"M5Burner_Windows")) if intro else None
    if src.has(r"\bMCP\b") and src.has(r"安装|配置|install|setup|configure|接入"):
        page = src.web("MCP")
        if (
            page
            and src.has(r"\bM5Stack\b")
            and not src.products()
            and not src.has(
                r"\bAPP\b|离线|offline|M5Burner|Arduino|stdio|Docker|开发|自建|部署|本地|"
                r"GitHub|tool|source|token|api.?key|\blocal\b|授权|认证|故障|报错|error|Python|Node\.?js|推荐|区别|"
                r"claude|cursor|copilot|codex|vscode|vs code|cherry studio|cline|dify|coze|gemini|客户端版本|自定义|第三方|json|代理|网关|sdk|transport|streamable|扩展|插件|命令行|配置文件"
            )
        ):
            endpoint = page.between(r"\bMCP server\b", r"\bSSE server\b", within=5)
            return src.result(
                "service_setup", endpoint, complete=bool(endpoint and "https://" in page.text(endpoint))
            )
    products = src.products()
    if sample := _audio_accessory(src, products):
        return sample
    if len(products) == 2:
        return _chain(src, products) or _bus(src, products)
    doc = src.single()
    if not doc:
        if (
            src.has(r"\bCardKB\b")
            and src.has(r"供电|电源|power supply|能接\s*3\.3\s*V")
            and not products
            and not src.has(r"v\d|U\d{3}|hat")
        ):
            pages = [
                src.open(a)
                for a in src.items(PRODUCTS)
                if re.fullmatch(r"Unit CardKB(?: v\d+\.\d+)?", a.get("product", ""), FLAGS)
            ]
            return src.result(
                "connector_voltage", *(p.near(r"^\|\s*PORT\.A\b", before=2) for p in pages if p)
            )
        return None
    if (
        src.has(r"焊盘|邮票孔")
        and src.has(r"PCB|载板|推荐|尺寸|封装")
        and not doc.locate(r"^\|\s*(?:邮票孔|焊盘)(?:间距|尺寸|规格)\s*\|")
    ):
        return src.result(
            "mechanical_reference", doc.near(r"产品尺寸|模块尺寸"), doc.near(r"^## .*尺寸", after=2)
        )
    if (
        src.has(r"尼龙|ベルト|バンド|表带|strap")
        and src.has(r"幅|宽|width|尺寸")
        and (material := doc.near(r"表带材质"))
    ):
        return src.result("strap_properties", material, doc.near(r"^## 尺寸图\s*$", after=2))
    return (
        _specs(src, doc)
        or _port(src, doc)
        or _sensor_bus(src, doc)
        or _component(src, doc)
        or _radio(src, doc)
        or _software(src, doc)
        or _electrical(src, doc)
        or _bus(src, products)
    )
