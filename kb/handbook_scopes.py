"""Keep a testing operation attached to its component and applicable scope."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .handbook_terms import contains, norm


@dataclass(frozen=True)
class Scope:
    labels: tuple
    cues: tuple
    clarify: str = ""
    directions: tuple = ()

    def eligible(self, point):
        if not point.point:
            return False
        # The same part can occur as a component under test and as the name
        # of an entire category. Only its own passage may broaden a match.
        text = norm(point.asset["title"]) + " " + norm(point.text)
        return all(contains(text, name) for name in self.labels) and all(
            re.search(cue, text, re.ASCII) for cue in self.cues
        )

    def variants(self, ranked, limit):
        if self.directions:
            pair = {}
            for row in ranked:
                heading = norm(row[1].heading)
                matches = [k for k in self.directions if re.search(k, heading)]
                if len(matches) == 1:
                    pair.setdefault(matches[0], row)
            if self.clarify:
                return list(pair.values()), "ambiguous", self.clarify
            if len(pair) < len(self.directions):
                return [], "insufficient_evidence", "需要分别核对供电输入和输出的原文。"
            if limit < len(pair):
                return [], "insufficient_evidence", "请增加 limit，以便同时返回不同方向的条款。"
            return list(pair.values()), "found", None
        if self.clarify:
            # Return only the most specific operation for each visible source.
            best = {}
            for row in ranked:
                best.setdefault(row[1].asset["asset_id"], row)
            if len(best) > 1:
                return list(best.values()), "ambiguous", self.clarify
        return None


_SUPPLY = (r"输入供电|供电输入|电源输入", r"输出供电|供电输出|电源输出")


def identify(query, matched, uncertain):
    labels = tuple(matched)
    if "过压" in query and labels:
        return Scope(labels, ("过压",))
    if (
        labels
        and re.search(r"装壳|装配后|整机组装|装好整机|装入外壳", query)
        and re.search(r"插拔|反复按|按压|按几次", query)
    ):
        return Scope(labels, ("装配|装壳|组装", "插拔|按压|按键"))
    if labels and "供电" in query:
        both = re.search("分别|两种|两个|各自|同时", query)
        transfer = re.search("供电方向|电源方向|供电路径|给主板|给外设|谁给谁|电源箭头", query)
        if transfer and (both or uncertain):
            hint = "请确认供电方向，主板从接口取电，还是主板给外设供电？" if uncertain else ""
            return Scope(labels, ("供电",), hint, _SUPPLY)
    if "辅助控制器" in query and re.search(r"烧录|刷完|刷入|i/?o", query):
        if uncertain and re.search(r"阶段|生产|验收|工位", query):
            return Scope(
                labels,
                ("辅助控制器", "烧录", "i/?o|输入和输出"),
                "请说明测试阶段，需要看生产工位的量产烧录，还是板上功能测试？",
            )
        if re.search("产线|量产|工位|生产测试|脱机", query):
            return Scope(labels, ("辅助控制器", "烧录", "量产|产线|脱机|工位|生产测试"))
    if uncertain and "误切换" in query and "拨动开关" in query:
        return Scope(
            tuple(name for name in labels if name != "拨动开关"),
            ("拨动(?:电源)?开关", "误切换"),
            "请确认开关用途，是功能档位选择，还是控制电源通断？",
        )
    if uncertain and "容量" in query and re.search(r"\bflash\b|存储", query, re.ASCII):
        return Scope(
            labels,
            ("容量", "flash|存储"),
            "请补充测试组，先核对料号和物理容量，还是要验证分区及可寻址范围？",
        )
    return None


@dataclass(frozen=True)
class Pair:
    first: re.Pattern
    second: re.Pattern
    missing: str

    def group(self, ranked):
        by_asset = {}
        for row in ranked:
            _, point = row
            if not point.point:
                continue
            heading = norm(point.heading)
            kinds = by_asset.setdefault(point.asset["asset_id"], {})
            if self.first.search(heading):
                kinds.setdefault("first", row)
            elif self.second.search(heading):
                kinds.setdefault("second", row)
        return [(r["first"], r["second"]) for r in by_asset.values() if len(r) == 2]


_INSERTION = Pair(
    re.compile(r"插拔(?:事件|识别|检测)|插入检测|热插拔事件|拔出检测"),
    re.compile(r"(?:(?:\d+\s*次|反复|循环|多次).{0,6}插拔|插拔.{0,8}(?:\d+\s*次|循环|耐久))"),
    "需要同一接口的插拔检测和反复插拔两项条款。",
)
_LATCH = Pair(
    re.compile(r"卡扣|锁止|锁扣"),
    re.compile(r"拆装寿命|拆装耐久"),
    "请分别核对锁止检查与拆装寿命后的状态。",
)


def paired_tasks(query):
    if (
        re.search(r"反复插拔|循环插拔|插拔耐久|插拔循环|多次插拔", query)
        and _INSERTION.first.search(query)
        and not re.search(r"寿命|额定|失效|疲劳", query)
    ):
        return _INSERTION, re.sub(r"插拔耐久", "反复插拔", query)
    if (
        _LATCH.first.search(query)
        and "拆装" in query
        and re.search("寿命后|耐久后", query)
        and re.search("刚装|装好后|初始|前后|装配时", query)
    ):
        # One inspection per stage describes the comparison. A
        # numerical load, duration or cycle count is still mandatory.
        query = re.sub(r"前后\s*两\s*次", "前后", query)
        query = re.sub(r"(?:测|验|查)\s*一\s*次", "检查", query)
        # The second heading has to establish the lifecycle condition.
        query = re.sub(r"(?:寿命|耐久)后", "之后", query)
        return _LATCH, query
    return None, query
