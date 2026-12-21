"""Offline triage for the sealed product PDF bundle. Never print page content.

A match is a review prompt, not a license decision. Coverage is limited to
permitted text / OCR, so also review image-only marks and original notices.
"""

import argparse
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from benchmarks.check_media_delivery import Bundle, require

RULES = {
    "confidential": r"\bconfidential\b|保密声[明眀]|保密信息|[机機]密[文資资]|商[业業]秘密",
    "audience": (
        r"\b(?:restricted\s+(?:distribution|circulation)|development\s+partners?\s+only|"
        r"(?:internal|private|restricted)\s+(?:document|distribution|release|copy|use\s+only)|"
        r"company\s+(?:internal|restricted))\b|[内內]部(?:文[档檔件]|[专專]用|[资資]料|[机機]密|使用|保密)"
    ),
    "distribution": (
        r"(?:not|never)(?:\s+(?:to|be|for|made|intended|authorized|approved|permitted|available|"
        r"the|in|any|form|or|otherwise|may|either)){0,6}\s+(?:public|redistribut|distribut|disclos|"
        r"publish|(?:reproduced|copied)\s+or\s+distribut|provided\s+to\s+(?:third|any|others))|"
        r"(?:不得|未经授权)[^。\n]{0,50}以任何形式传播|"
        r"(?:严禁|禁止|不可|不得|切勿|请勿|未经(?:授权|许可))[^，。,.\n]{0,26}"
        r"(?:外传|外发|公开|分发|传播|流传|传阅|透露|泄漏|披露|传给|提供给|转发)"
    ),
    "copy_notice": (
        r"\bproprietary\s+information\b|not\s+(?:be\s+)?(?:reproduc|duplicat|copied)|"
        r"(?:严禁|禁止|不得|未经(?:授权|许可))[^，。,.\n]{0,26}(?:复制|复印|複製|轉載|转载)"
    ),
}
PATTERNS = {k: re.compile(v, re.IGNORECASE) for k, v in RULES.items()}
SPACE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")


def signals(pages):
    hits = defaultdict(list)
    for number, text in enumerate(pages, 1):
        normalized = SPACE.sub("", unicodedata.normalize("NFKC", text))
        for key, pattern in PATTERNS.items():
            if pattern.search(normalized):
                hits[key].append(number)
    return dict(hits)


def scan(bundle):
    result = {}
    for sha, receipt in sorted(bundle.receipts.items()):
        method = receipt["method"]
        flags = signals(bundle.pdf(sha)) if method in {"text", "ocr", "mixed"} else None
        result[sha] = {"method": method, "pages": receipt["pages"], "signals": flags}
    return {"input_sha256": bundle.seal, "review": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expect", required=True, help="Verified seal before applying PDF decisions")
    parser.add_argument("--rejections", type=Path)
    args = parser.parse_args()
    bundle = Bundle(args.bundle, args.rejections)
    require(bundle.seal == args.expect, "different_bundle")
    print(json.dumps(scan(bundle), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
