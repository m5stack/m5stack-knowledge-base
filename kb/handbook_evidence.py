"""Match explicit engineering constraints against one cited passage."""

from __future__ import annotations

import re
from functools import lru_cache

from . import handbook_quantities
from .handbook_terms import contains, norm, quantities, tokens

_COUNT = r"(?:\d+|[零一二两三四五六七八九十百千万半]+)"
_VALUE = r"(?<![a-z0-9.])\d|[一二两三四五六七八九十百千万半]+\s*(?:时|秒|次|个|天|月|周|年|组|份|轮|台)"
_DURATION = (
    _COUNT
    + r"\s*(?:毫秒|秒|分(?:钟)?|小时|天|日|周|月|年|ms|s|secs?|seconds?|mins?|minutes?|h|hrs?|hours?|days?|weeks?)(?![a-z])"
)
_VOLTAGE = _COUNT + r"\s*(?:千伏|毫伏|伏|kv|mv|v)(?![a-z])"

# A drawing name, general catalogue entry or test objective does not establish
# a missing tolerance, pin supply, document retention period or grace period.
# Each pair expresses the request vocabulary and acceptable evidence markers.
_FIELDS = tuple(
    (re.compile(request), re.compile(required))
    for request, required in (
        (
            r"多少|多大|多长时间|多久|几(?:次|台|秒|轮|天|周|分钟|小时)|\bhow (?:many|much|long)\b",
            _VALUE,
        ),
        (
            r"多久|多长时间|几(?:秒|分钟|小时)|\bhow long\b|多少\s*(?:毫秒|秒|分钟|小时|天|周|年)",
            _DURATION,
        ),
        (r"几台|多少台", _COUNT + r"\s*台"),
        (r"几次|多少次|重复次数", _COUNT + r"\s*次"),
        (r"电压.{0,9}(?:多少|多大)|多少.{0,7}(?:电压|伏)|电压等级", _VOLTAGE),
        (
            r"电流.{0,9}(?:多少|多大)|多少.{0,7}(?:电流|安培)",
            _COUNT + r"\s*(?:微安|毫安|安培|安|μa|ua|ma|a|amps?)(?![a-z])",
        ),
        (
            r"(?:合格|允许|默认|最大|最小|限制|多少|多大).{0,9}(?:文件大小|附件大小)|最大.{0,6}(?:容量|字节)|(?:maximum|limit).{0,24}(?:size|attachment)",
            _COUNT + r"\s*(?:[kmgt]i?b|[kmgt]字节|字节|bytes?)",
        ),
        (r"微秒|(?<![a-z])(?:μs|us)(?![a-z])", r"\d\s*(?:微秒|μs|us|ms|毫秒|纳秒|ns|秒|s)(?![a-z])"),
        (r"脉宽|脉冲(?:宽度|时间)|(?:高|低)脉冲", r"脉宽|脉冲|pulse"),
        (r"公差|容差|允许偏差|允许偏频", r"公差|容差|偏差|偏频|±|ppm|tolerance"),
        (
            r"(?:多少|最低|最高|最少|最大|固定|具体|明确).{0,8}百分比|百分之几|几个百分点|多少%",
            r"\d\s*%|百分之",
        ),
        (r"宽限|延期.{0,5}(?:天数|工作日)", r"宽限|可延[期迟]|允许.{0,6}(?:延[期迟]|推迟)|逾期"),
        (
            r"(?:保存|保留|保管|归档|存放|留存).{0,6}(?:年|期限|多久)|销毁",
            r"保存期|保留期|保管期|销毁|永久|(?:保留|保管|留存|保存|归档).{0,8}[一二三四五六七八九十\d]\s*(?:年|个月|天)",
        ),
        (r"眼图|eye diagram", r"眼图|eye diagram"),
        (
            r"频率扫描|扫频|frequency sweep",
            r"频率扫描|扫频|frequency sweep|\d\s*[kmgt]?hz\s*(?:~|至|到|上限|[-–—])\s*\d+\s*[kmgt]?hz",
        ),
        (r"有效包率|丢包率|收包率", r"(?:有效|丢|收|误|成功|错)包率|丢包|收包比例|packet loss"),
    )
)
_RAIL = re.compile(r"(?<![a-z0-9])(?:[ad]?(?:vdd|vss)[a-z0-9]*|vcc[a-z0-9]*|vbat|vbus)(?![a-z0-9])")

# These are distinguishable operations or physical attributes, not stopwords.
# Firmware setup does not imply rollback, and an interface name does not
# substantiate a register value. Accept synonyms on either side of a match.
_TOPICS = tuple(
    re.compile(expr, re.ASCII)
    for expr in (
        r"回滚|回退|回刷|降版|恢复旧版|rollback|roll back",
        r"撤销|撤回|退回|驳回|重新送审|重新提交|withdraw|resubmit",
        r"抽样|抽检|抽查|取样|\baql\b|acceptance sampling",
        r"停线|停产|停止生产|停工|halt production",
        r"基线版本|版本基线|批准版本|冻结版本|版本冻结|baseline version",
        r"过期|续期|保留期|有效期|留存期|expiry|retention",
        r"示波器|oscilloscope",
        r"电磁兼容|抗扰度|抗干扰|\bem[ci]\b|immunity",
        r"浪涌|surge",
        r"过压|overvoltage",
        r"磁吸|magnetic mount",
        r"导轨|din rail",
        r"阻燃|耐火|燃烧|flammab|fire retard",
        r"拔脱力|拔出力|拉拔力|pull.off force|withdrawal force",
        r"静电|空气放电|接触放电|\besd\b|electrostatic",
        r"寄存器|registers?",
        r"积分非线性|微分非线性|\b(?:inl|dnl)\b|non[- ]?linearity",
        r"伽马|灰阶|gamma",
        r"中断源|中断使能|中断掩码|interrupt (?:source|mask|enable)",
        r"分配内存|内存分配|缓冲区|缓冲大小|buffers?|memory allocation",
        r"计量检定|计量机构|检定|送检|metrological verification",
        r"循环寿命|容量保持率|容量衰减|cycle life|capacity retention",
        r"计权|加权|weighting",
        r"漫游|roaming",
        r"寿命|耐久|老化|疲劳|endurance|lifetime|aging",
    )
)


@lru_cache(maxsize=256)
def _fields(query):
    required = [test for ask, test in _FIELDS if ask.search(query)]
    required.extend(term for term in _TOPICS if term.search(query))
    return tuple(required), frozenset(_RAIL.findall(query))


def supported(query, passage, *, subject=""):
    values = quantities(query)
    if values and not values <= quantities(passage):
        return False
    fields, rails = _fields(query)
    return (
        all(test.search(passage) for test in fields)
        and all(contains(passage, r) for r in rails)
        and handbook_quantities.supports(query, passage, subject=subject)
    )


_IDENTIFIED_ROW = re.compile(
    r"^\s*\|\s*([a-z]+\d+[a-z0-9_-]*)\s*[(（]([^|()（）]+)[)）]", re.IGNORECASE | re.ASCII
)


def _several_variants(query, rows):
    labels = {}
    for p in rows:
        if p.asset["role"] not in {"procedure", "reference"} or "|" not in p.text:
            continue
        for line in p.text.splitlines():
            m = _IDENTIFIED_ROW.search(line)
            if m and contains(query, norm(m[1])):
                labels.setdefault(norm(m[1]), set()).add(norm(m[2]))
    for choices in labels.values():
        if len(choices) > 1:
            sets = [tokens(g) for g in choices]
            common = set.intersection(*(set(x) for x in sets))
            if sum(bool(tokens(query) & (s - common)) for s in sets) != 1:
                return True
    return False


def variants(query, rows):
    """Distinguish evidence of alternatives from a single applicable requirement."""
    if not query or not rows:
        return None
    if _several_variants(query, rows):
        return "同一型号在表中有多个适用对象。请补充主机或治具类型。"
    if len(rows) < 2:
        return None
    head = rows[0]
    peers = [p for p in rows if p.asset["role"] == head.asset["role"]]
    related = [p for p in peers if p.asset["asset_id"] == head.asset["asset_id"]]
    headings = " ".join(norm(p.heading) for p in related)
    if head.point:
        if (
            "认假率" in headings
            and "拒真率" in headings
            and re.search("错误率|误识率|错误比例", query)
            and not re.search("认假|拒真|未录入|已录入", query)
        ):
            return "请确认要统计认假率还是拒真率。两项测试使用的样本和分母不同。"
        if (
            "唤醒" in query
            and "睡眠" in headings
            and "开机" in headings
            and not re.search("睡眠|开机|断电|关机|掉电|休眠|深睡|sleep|power.off", query)
        ):
            return "请确认唤醒前设备是关机还是睡眠，两个状态对应不同的测试。"
        if "吞吐" in query and not re.search("有线|无线|wifi|以太网|蓝牙|ble|ethernet", query):
            channels = {p.asset["asset_id"] for p in peers if "吞吐" in norm(p.text)}
            if len(channels) > 1:
                return "请说明要测的通信接口和传输方向，各接口的吞吐要求不同。"
        if re.search(r"多少次|几次|重复次数", query) and not quantities(query):
            words = tokens(query)
            counts = {
                v
                for p in related
                if tokens(norm(p.heading)) & words
                for v, u in quantities(norm(p.text))
                if u == "次"
            }
            if len(counts) > 1 and not re.search(r"认假|拒真|至少|成功|总共|累计", query):
                return "多个测试项规定了不同次数。请说明要检查的具体操作或测试阶段。"
    if head.asset["role"] == "procedure" and re.search(r"多久|多少|多长|间隔", query):
        classes = {p.heading for p in related if p.heading.endswith("类") and quantities(norm(p.text))}
        if len(classes) > 1 and not any(tokens(norm(label)) & tokens(query) for label in classes):
            return "不同产品类别的测试参数不同。请补充产品类别或机型。"
    if (
        re.search(r"收件人|接收人|抄送|发给谁", query)
        and "报告" in query
        and not re.search(r"物料|样品|产测|产线|生产|软件|报告类型", query)
    ):
        return "请说明报告类型和交付阶段，再核对收件人及抄送范围。"
    if (
        contains(query, "mis")
        and "固件" in query
        and re.search("上传|提交|随附", query)
        and not re.search("内置|生产|产线|出厂|样品|正式|测试版", query)
    ):
        return "请补充固件用途，例如产线测试或产品出厂，再核对交接材料。"
    if (
        head.asset["role"] == "reference"
        and "工具" in query
        and re.search("哪个|哪一[个种]|怎么选", query)
        and not re.search("报告|图表|曲线|校准|电压|采样|单项|整机|调试|烧录|供电|台架|复位", query)
    ):
        return "请补充要完成的任务，例如采集数据、分析曲线或生成报告。"
    return None
