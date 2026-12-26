"""Official sources requiring a deliberate publication grant.

The collection is a repository, not a set of generated answers.  Version,
path and original bytes are handled by the regular code snapshot importer.
"""

from __future__ import annotations

import re
from urllib.parse import quote

WEB = "public-references"
INTEGRATION = "ha-mcp-for-xiaozhi"
REPOS = frozenset(
    {
        "M5Cardputer",
        "M5Cardputer-UserDemo",
        "M5GFX",
        "M5Module-4-20mA-Internal-FW",
        "StackChan",
        "uiflow-micropython",
        "nuxt-m5-docs",
        INTEGRATION,
    }
)
CODE = frozenset("code:" + repo for repo in REPOS)
SOURCES = CODE | {WEB}
# Only these public pages may supply text to this route. Never construct a URL
# from a question or from the content of a search result.
SITES = {
    "chat.m5stack.com": "https://chat.m5stack.com/",
    "tech.alpsalpine.com": "https://tech.alpsalpine.com/c/products/detail/",
}


def trusted_web(asset):
    if asset.get("collection") != WEB or asset.get("role") != "web_reference":
        return False
    url = asset.get("source", "")
    part = asset.get("subject") or ""
    return (url == SITES["chat.m5stack.com"] and part == "MCP") or bool(
        re.fullmatch("[A-Z0-9_-]{2,80}", part) and url == SITES["tech.alpsalpine.com"] + part + "/"
    )


def public_url(asset, citation):
    """Derive links solely from a published path and an immutable revision."""
    if trusted_web(asset):
        return asset["source"]
    repo = asset.get("repo")
    rev = asset.get("commit")
    path = asset.get("path_in_repo")
    if (
        repo not in REPOS
        or asset["collection"] != "code:" + repo
        or repo != asset.get("source")
        or asset.get("role") != "implementation"
        or not path
        or not re.fullmatch("[a-f0-9]{40}", rev or "")
        or rev != asset.get("source_rev")
        or any(p in {"", ".", ".."} for p in path.split("/"))
    ):
        return None
    if repo == "nuxt-m5-docs":
        if re.fullmatch(r"static/compatible/product_[a-z_]+\.json", path):
            return "https://docs.m5stack.com/" + path.removeprefix("static/")
        return None
    owner = "c1pher-cn" if repo == INTEGRATION else "m5stack"
    url = f"https://github.com/{owner}/{repo}/blob/{rev}/" + quote(path)
    if start := citation.get("line_start"):
        url += f"#L{start}"
        if (end := citation.get("line_end")) and end > start:
            url += f"-L{end}"
    return url
