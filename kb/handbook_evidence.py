"""Match explicit engineering constraints against a single citeable passage."""

from __future__ import annotations

import re
from functools import lru_cache

from .handbook_terms import contains, quantities

# A drawing name, general catalogue entry or test objective does not establish
# a missing tolerance, pin supply, document retention period or grace period.
# Each pair expresses the request vocabulary and acceptable evidence markers.
_FIELDS = tuple(
    (re.compile(request), re.compile(required))
    for request, required in (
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
        (r"眼图", r"眼图|eye diagram"),
        (r"有效包率|丢包率|收包率", r"(?:有效|丢|收|误|成功|错)包率|丢包|收包比例|packet loss"),
    )
)
_RAIL = re.compile(r"(?<![a-z0-9])(?:[ad]?(?:vdd|vss)[a-z0-9]*|vcc[a-z0-9]*|vbat|vbus)(?![a-z0-9])")


@lru_cache(maxsize=256)
def _fields(query):
    return tuple(test for ask, test in _FIELDS if ask.search(query)), frozenset(_RAIL.findall(query))


def supported(query, passage):
    if not quantities(query) <= quantities(passage):
        return False
    fields, rails = _fields(query)
    return all(test.search(passage) for test in fields) and all(contains(passage, r) for r in rails)
