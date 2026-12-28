"""Shared exclusions for diagrams and the image index."""

import re
from urllib.parse import unquote, urlsplit


def author_icon(name: str) -> bool:
    """Contributor avatars are embedded next to drawing credits on product pages."""
    filename = unquote(urlsplit(name).path).rsplit("/", 1)[-1]
    return bool(re.fullmatch(r"@[a-zA-Z0-9_-]{1,64}\.(?:webp|png|jpe?g|gif)", filename, re.IGNORECASE))
