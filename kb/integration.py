"""Ship a reviewed, reproducible Skill without consulting runtime configuration."""

import hashlib
import io
import os
import stat
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from fastapi import HTTPException, Request, Response

from .db import check
from .importer import read_local

PACKAGE = Path(__file__).parent
# Only these exact release files may be shared. A maintainer must review changed
# bytes before updating the corresponding SHA-256. Never walk a user's Skill tree.
MEMBERS = {
    "docs/AGENT-SETUP.md": "cb671a9fc1f51a3fb5d2710e9d79e76df3be5007a9dac421fdf5dd9ce99c1b0b",
    "skills/m5stack-knowledge-base/SKILL.md": "271ede9fb1f319ed7dacbba3a3beff2e9061fd743e08f4f1b500cf9d8b7edb9a",
    "skills/m5stack-knowledge-base/agents/openai.yaml": "5469c66049ff7b4ab3ed1c6869df5810e123ea7a89fdccc647817449e1bac75c",
    "skills/m5stack-knowledge-base/scripts/mcp_client.py": "8a10974de04d2c1ad9a11bafb53baf5fb0cd4453f17fbb94c12a69dde2ffc497",
}


def skill_archive():
    # The wheel reproduces the same relative paths under a private data folder.
    packaged = PACKAGE / "_integration"
    root = packaged if os.path.lexists(packaged) else PACKAGE.parent
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for path, expected in MEMBERS.items():
            try:
                data = read_local(root, path, 128 * 1024)
            except (OSError, HTTPException):
                raise HTTPException(503, "Skill package unavailable") from None
            check(hashlib.sha256(data).hexdigest() == expected, 503, "Skill package unavailable")
            # Drop only the top-level docs/ or skills/. ZipInfo uses a fixed date
            # and uncompressed bytes, independent of filesystem timestamps and zlib.
            member = ZipInfo(path.partition("/")[2])
            member.create_system = 3
            mode = 0o755 if path.endswith(".py") else 0o644
            member.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(member, data)
    return output.getvalue()


def register_integration(app, store):
    @app.get("/api/v1/integrations/skill.zip")
    def download_skill(req: Request):
        user = req.state.identity
        check(user.allowed("search") or user.allowed("files.read"), 403, "Read grant required")
        data = skill_archive()
        digest = hashlib.sha256(data).hexdigest()
        with store.connect() as db:
            user.recheck(db)
        req.state.audit["size_bytes"] = len(data)
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="m5stack-knowledge-base.zip"',
                "X-Content-SHA256": digest,
                "ETag": f'"{digest}"',
            },
        )
