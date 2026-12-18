"""Read-only check of the approved extension designs through the installed CLI.

Use --live with BASE_URL, KB_TOKEN_FILE and, if necessary, KB_CA_FILE.
The operator can select a separately installed kb executable with --client.
Only return aggregate results. Original bytes are held in private temporary files.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from ops.prepare_footprints import (
    FOOTPRINT,
    HOST,
    KICAD_LICENSE,
    MECH,
    MECH_LICENSE,
    TEMPLATE,
    attribution,
)

POSITIVE = (
    (TEMPLATE, ("CoreS3 的 PCB 模板", "K128 PcbDoc", "CoreS3 Module Type A 扩展模块模板")),
    (FOOTPRINT, ("S012 KiCad 封装库", "Stamp C6LoRa KiCad Footprint Library", "S012 SMD 封装")),
)
NEGATIVE = (
    "CoreS3 主板 PCB 工程",
    "CoreS3 硬件设计工程",
    "CoreS3-Lite PCB 模板",
    "K128 主板 PcbDoc",
    "K128 PCB 模板 v9.9",
    "S012 DIP 封装",
    "S012 PCB 工程",
    "S012 PcbDoc",
    "S012 KiCad 封装库 v9.9",
    "S012 贴片封装 .stl",
    "S012-X KiCad 封装库",
)


def check_execution(command, mcp, folder, stage):
    trace = []
    verified = []

    def call(*args, data=None, failure=None):
        stage[0] = args[0]
        completed = subprocess.run(
            [*command, *args, *(["--mcp"] if mcp else [])],
            input=json.dumps(data) if data is not None else None,
            text=True,
            capture_output=True,
            check=False,
            timeout=60,
        )
        if failure:
            assert completed.returncode == 1 and not completed.stdout
            result = json.loads(completed.stderr)
            assert result["error"] == failure
        else:
            assert completed.returncode == 0 and not completed.stderr
            result = json.loads(completed.stdout)
        trace.append(result)
        return result

    def find(q):
        return call("find", "--q", q)

    choice = find("找一下 CoreS3 的源文件")
    assert choice["outcome"] == "ambiguous" and choice["total"] == 2
    assert {r["role"] for r in choice["results"]} == {"mechanical", "template"}
    for index, q in enumerate(NEGATIVE):
        response = find(q)
        stage[0] = "negative-" + str(index + 1)
        assert response["outcome"] == "not_found" and response["results"] == []
    for target, questions in POSITIVE:
        match = None
        for q in (*questions, Path(target.path).name, target.path):
            reply = find(q)
            stage[0] = target.role + "-identity"
            assert reply["outcome"] == "found" and reply["total"] == 1
            (row,) = reply["results"]
            assert all(
                row[key] == getattr(target, key) for key in ("product", "sku", "role", "subject")
            )
            assert row["sha256"] == target.digest and row["size_bytes"] == target.size
            assert row["filename"] == Path(target.path).name and row["availability"] == "available"
            assert row["source_citation"]["sha256"] == target.page_sha
            assert (
                row["source_citation"]["line_start"]
                == row["source_citation"]["line_end"]
                == target.line
            )
            assert match is None or match == row
            match = row
        result = call("read", "--from-file", "1", "--limit", "500", data=reply)
        stage[0] = target.role + "-source"
        assert result["citation"]["line_start"] == target.line
        assert result["text"].splitlines()[0] == f"- [{target.label}]({HOST}blob/master/{target.path})"
        if target is TEMPLATE:
            assert "适配 CoreS3 Module Type A 拓展模块" in result["text"]
        notice = MECH_LICENSE if target is TEMPLATE else KICAD_LICENSE
        assert row["license_file"]["sha256"] == notice["sha256"]
        assert row["license_file"]["source_rev"] == MECH
        root = folder / target.role
        root.mkdir(mode=0o700)
        original, terms, credits = (root / name for name in ("original", "license", "credits"))
        args = [
            "get",
            "--asset-id",
            row["asset_id"],
            "--sha256",
            row["sha256"],
            "--output",
            original,
            "--license-output",
            terms,
        ]
        with_credit = [*args, "--attribution-output", credits]
        if target is FOOTPRINT:
            assert row["attribution_file"]["sha256"] == hashlib.sha256(attribution()).hexdigest()
            args = with_credit
        else:
            assert "attribution_file" not in row
            call(*with_credit, failure="attribution_unavailable")
            assert not list(root.iterdir())
        receipt = call(*args)
        call(*args, failure="output_exists")
        stage[0] = target.role + "-bytes"
        files = {original: (receipt, row), terms: (receipt["license_file"], row["license_file"])}
        if target is FOOTPRINT:
            assert credits.read_bytes() == attribution()
            files[credits] = (receipt["attribution_file"], row["attribution_file"])
        assert set(root.iterdir()) == files.keys()
        for path, (saved, pin) in files.items():
            with path.open("rb") as stream:
                assert hashlib.file_digest(stream, "sha256").hexdigest() == pin["sha256"]
            assert saved["outcome"] == "verified"
            assert path.stat().st_size == saved["size_bytes"] == pin["size_bytes"]
            assert saved["asset_id"] == pin["asset_id"] and saved["sha256"] == pin["sha256"]
            verified.append({"sha256": pin["sha256"], "bytes": pin["size_bytes"]})
    return trace, verified


def run(command):
    if not __debug__:
        raise RuntimeError("Assertions required")
    stage = ["setup"]
    try:
        reports = []
        for mcp in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                reports.append(check_execution(command, mcp, Path(directory), stage))
        stage[0] = "parity"
        assert reports[0] == reports[1]
        requests, files = reports[0]
        return {
            "status": "PASS",
            "protocols": ["http", "mcp"],
            "identical": True,
            "commands_per_protocol": len(requests),
            "absent_per_protocol": len(NEGATIVE),
            "templates": 1,
            "footprints": 1,
            "source_lines": [TEMPLATE.line, FOOTPRINT.line],
            "verified_bytes_per_protocol": sum(x["bytes"] for x in files),
            "files": files,
        }
    except (
        AssertionError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        raise SystemExit(f"FAILED {stage[0]} ({type(error).__name__})") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--client", type=Path)
    opts = parser.parse_args()
    program = [opts.client.resolve()] if opts.client else [sys.executable, "-m", "kb.cli"]
    print(json.dumps(run(program), indent=2))
