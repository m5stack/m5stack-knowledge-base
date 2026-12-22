"""Read optional timing spans without storing arbitrary response headers."""

import re


def timing(response):
    """Optional aggregate server spans. Never copy response headers to the report."""
    match = re.fullmatch(
        r"app;dur=(\d{1,8}\.\d{3}), audit;dur=(\d{1,8}\.\d{3})",
        response.headers.get("server-timing", ""),
    )
    if match:
        return float(match[1]) / 1000, float(match[2]) / 1000
    return None, None
