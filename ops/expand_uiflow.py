"""Stage the reviewed UIFlow2 hardware API documents offline.

Run from this project root:
    uv run python ops/expand_uiflow.py OUT DOCS UIFLOW
    uv run kb import OUT/plan.json

DOCS is the authorized nuxt-m5-docs checkout with the separately maintained
UIFlow2 Markdown tree. UIFLOW is a local UIFlow MicroPython Git checkout with
the pinned documentation revision. No source tree is traversed or updated.
The destination needs the pilot's licenses and uiflow2-docs collections.
Include notices/UIFlow2/COPYRIGHT.md and notices/UIFlow2/LICENSE with copies.
These are reference documents. They do not establish a firmware version or
runtime compatibility. The pilot IMU page retains its own original revision.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from fastapi import HTTPException

from kb.importer import read_git, read_local

REVISION = "2d611096d6fa7b8729d16129e175490e06b010c6"
SKILL = "tools/knowledge-base/uiflow2-coder/docs"
BASE = "static/zh_CN/uiflow2-docs/hardware"
LIMIT = 1024 * 1024
NOTICES = {
    "COPYRIGHT.md": (
        f"{SKILL}/COPYRIGHT.md",
        "a0e0b39cc017a331c97142f8ebb4e5574a73ee9d25b5f1fbc6f1c05ff66e4022",
    ),
    "LICENSE": ("LICENSE", "d26109a17bcc04860b38276faea28eff0f918a13b59215c1cb70c900636fb7ef"),
}
USB_RST = "docs/source/hardware/usbhost.rst"
USB_RST_SHA256 = "3c81f32442fe5a5ebd125746dcdc7480d05974cb2d9e81d071453622721622aa"
# Reviewed English hardware topics from the public programming guide:
# https://uiflow-micropython.readthedocs.io/en/latest/hardware/index.html
# Each row binds one subject and the exact original Markdown bytes. USB Host
# is a separately generated page checked against the matching reference RST.
PAGES = {
    "adc": ("ADC", "1fc0825eeb3ada700d622c12b86f2f485b0a93cf35f2e5df893522a5a98f63ee"),
    "als": ("ALS", "6febc37373faa98db076cb9d0a1b15cffb0035736275a8198c0a030966244b31"),
    "button": ("Button", "a8c80fe6e07fed185fd2b3256ea495f5a17496394bfdfb10e7714be96b035135"),
    "can": ("CAN", "bb8aa388d7fdfedbcc3e8b5bd5f8efceb009faa861f2959236a887fa32f1ed4a"),
    "display": ("Display", "c017e7bad2c621f0db7f75112cecab947c0d7d8f2a4d36747b6e03b2497493b8"),
    "i2c": ("I2C", "adb90a201d89d408c53bee8e1a17e6dc1f689873fd34ff951077e35c61c270c2"),
    "ir": ("IR", "d21e9f9db7dc25e2c04e428f5c045e8bcd079b935e1d5553b643953a795ca0a6"),
    "keycode": ("KeyCode", "09005e10432566f177116c1bb541c1c816f1055278c209f1895995344b27970f"),
    "lora": ("LoRa", "473613f9140dba586e407601511b261a11e17417f21187a5d9c9079a574b5af5"),
    "mic": ("Mic", "82caf343670b8768e43e3f3ecfa7ba1d4293a3c604c3cbc13def352478be38db"),
    "nfc": ("NFC", "f7bcadcc32803cb81813b9c46bcbc063ee3a3aa787f1209d87b94becc729af37"),
    "pin": ("Pin", "3cfd5969d94427810b16f81a6229b3b58925f5332f543bac6ab8991bded5a519"),
    "pwr485": ("PWR485", "ed8f70acbe84584a7d4de88c85307e75bc96f2d1c4a3f63eaaf8aeff19c1248d"),
    "pwrcan": ("PWRCAN", "cfc82e40c537dfc9254aca437f562881efbf525c98c3bcec506d83a82c5aaf89"),
    "rotary": ("Rotary", "f786619f737445264f33bc700e63bec07b5cf38995b898c86c87983a5c71aa24"),
    "rtc": ("RTC", "74a7c4b57dc534a6207be3b571b8dc1802682d6f357c6413988fd1b2248d88f0"),
    "scd40": ("SCD40", "5f27d13477ea48498870d25b229130ced76c64e56b2845ce763fe6f19e6db67c"),
    "sen55": ("SEN55", "a5385695cf0075593859c901f861210837615cbe9db57605d81a680eee4568ca"),
    "sht30": ("SHT30", "0269121757291d34e980fbe7502d65f7185e231ea1dafc8e1a9007cb109d3b93"),
    "sht4x": ("SHT4X", "38b952524142c6fecb3344d26bbd7eef55eb06faab980c50882407a514128211"),
    "speaker": ("Speaker", "def2de7652f59d0e29ba91a7444b84fe032484a9ea7a046435a5f5163a6846c2"),
    "touch": ("Touch", "ae073b7f6cca96946fe403663d280f346f67aa552165b55ccf1844ce6ff3d8bd"),
    "uart": ("UART", "623dbb57d2d7532e5af61ec6979b7e9c4219940633475ffb10890d87af5e5293"),
    "usbhost": ("USB Host", "af1ed73953b63c77054eb14b1482db8ff5078f5bcdd76866e02695eec439e1be"),
    "wdt": ("WDT", "81b3c3a4a7a30cc3b5e8f9614062f5c97ae79a3f3164f680e5a653d4041b6a56"),
}


def checked(data: bytes, digest: str) -> bytes:
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Reviewed source digest mismatch")
    return data


def prepare(out: Path, docs: Path, uiflow: Path) -> dict:
    """Validate every input before writing a new, self-contained package."""
    if any(out.resolve().is_relative_to(root.resolve()) for root in (docs, uiflow)):
        raise ValueError("Choose a new output directory outside the source repositories")

    def git(path, expected):
        return checked(read_git(uiflow, REVISION, path, LIMIT), expected)

    notices = {name: git(path, sha) for name, (path, sha) in NOTICES.items()}
    git(USB_RST, USB_RST_SHA256)

    def group(title, revision, collection="uiflow2-docs", root="pages"):
        return {
            "collection": collection,
            "source": title,
            "source_rev": revision,
            "connector": "directory",
            "root": root,
            "entries": [],
        }

    licenses = group("M5Stack UIFlow2 license notices", REVISION, "licenses", "notices")
    api = group("M5Stack UIFlow2 hardware API", REVISION)
    generated = group("M5Stack UIFlow2 generated USB Host reference", PAGES["usbhost"][1])
    originals = {}

    def add(source, path, data, metadata):
        originals[Path(source["root"]) / path] = data
        source["entries"].append(
            {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "metadata": metadata}
        )

    for name, raw in notices.items():
        add(licenses, f"UIFlow2/{name}", raw, {"subject": "UIFlow2", "role": "license", "locale": "en"})
    for name, (subject, sha) in PAGES.items():
        path = f"{BASE}/{name}.md"
        metadata = {"product": "UIFlow2", "subject": subject, "locale": "en", "role": "api_reference"}
        if name == "usbhost":
            data = checked(read_local(docs, path, LIMIT), sha)
            add(generated, path, data, metadata)
        else:
            data = git(f"{SKILL}/hardware/{name}.md", sha)
            add(api, path, data, metadata)

    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    for path, raw in originals.items():
        target = out / path
        target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
    summary = {
        "documentation_revision": REVISION,
        "git_documents": len(api["entries"]),
        "generated_documents": len(generated["entries"]),
        "generated_from": {"path": USB_RST, "sha256": USB_RST_SHA256},
        "included": len(originals),
        "size_bytes": sum(len(raw) for raw in originals.values()),
        "notice_bytes": sum(len(raw) for raw in notices.values()),
        "notices": {name: sha for name, (_, sha) in NOTICES.items()},
        "pilot_imu": "excluded",
    }
    (out / "report.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    pending = out / ".plan.tmp"
    pending.write_text(
        json.dumps({"sources": [licenses, api, generated]}, indent=2) + "\n", encoding="utf-8"
    )
    pending.rename(out / "plan.json")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New, private staging directory")
    parser.add_argument("docs", type=Path, help="Local nuxt-m5-docs repository")
    parser.add_argument("uiflow", type=Path, help="Local UIFlow MicroPython Git repository")
    args = parser.parse_args()
    os.environ.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    try:
        result = prepare(args.out, args.docs, args.uiflow)
    except (HTTPException, OSError, ValueError, subprocess.SubprocessError):
        parser.error("Check local Git objects, reviewed document digests and the output directory")
    print(json.dumps(result))
