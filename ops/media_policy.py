"""Reject reviewed source errors by content across all URL aliases.

Different bytes require a new preview. A replacement at the same URL is not
automatically rejected, and the original Markdown remains the source of record.
"""

REJECTED = {
    "39e61c1f6a703acf45b41e62e3a7e033c74c0ae72a141c105c3b680b5200dd82": "mislabeled_report",
    "4d17909ea34e2152aca4e6b8a5dde44f22eefad79a099f5b8c78bfea73c750e2": "model_conflict",
    "535828e9c7df1bccf7643c1ffa4445f8c0d1a64cd8612506f45f9b88aa28d6ec": "model_conflict",
    "5af461ba120041e04776b183878a7280873a07c51c43da0d880ab1ab345e61e9": "marked_nonpublic",
    "7e2ac7d542c079c1b64c298e4f06bd6aff305732361e6937e848d268d838f344": "model_conflict",
    "8738d9c9033a6da6c09d738fd733027cabb1eb0428afc9652f88e696e0966717": "model_conflict",
    "94ab70b839a113feb9147982c30c8be99598237c2de03f56ea3ace8fed2cf69d": "model_conflict",
    "ce6c77a8abddfb2f803ca56c5099c9d00db73beef75e5d0b739e034d33272f40": "model_conflict",
}
