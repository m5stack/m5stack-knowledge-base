"""Only a concrete time-bound sharing link should stop public-source admission."""

import base64
import hashlib
from collections import Counter
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException

from ops import center_source as center
from ops import product_media_protocol, product_sync
from ops import uiflow_source as uiflow
from ops.center_safety import screen_internal
from tests import test_media_sync as media
from tests import test_product_sync as products

HOST = "https://files.example.invalid/guide.pdf?"
SIG = base64.b64encode(hashlib.sha256(b"opaque fixture for offline comparison").digest()).decode()
OWNER = "SyntheticIssuer2026"
TIMED = {"Signature": SIG, "Expires": 1900000000, "OSSAccessKeyId": OWNER}
LINK = HOST + urlencode(TIMED)
BODY = ("# Device\n\nRead the user guide.\n[Guide](" + LINK + ")\n").encode()
PATH = "en/guide/demo.md"


def write(root, rel, data=BODY):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def page(data):
    return center.Page(
        path=PATH,
        locale="en",
        role=center._role(PATH),
        family=center._family(PATH),
        sha256=media.sha(data),
        title=center._title(PATH, data),
        source_url=center._url(PATH),
    )


def refused(fn):
    with pytest.raises(HTTPException) as result:
        fn()
    assert result.value.status_code == 409
    assert result.value.detail == "Temporary signed link detected. Redact it before publishing."


@pytest.mark.parametrize(
    "link",
    [
        LINK,
        LINK.replace("&", "&amp;"),
        HOST
        + urlencode(
            {
                "X-Amz-Signature": media.sha(b"time-bound"),
                "X-Amz-Expires": 600,
                "X-Amz-Date": "20261201T120000Z",
                "X-Amz-Credential": OWNER + "/20261201/region/storage/request",
            }
        ),
        HOST
        + urlencode(
            {"sv": "2026-01-01", "se": "2026-01-01T12:00:00Z", "sp": "r", "sr": "b", "sig": SIG}
        ),
    ],
    ids=["object-store", "html", "scoped", "shared-access"],
)
def test_download_reference_rechecked_on_public_tutorial_load(tmp_path, link):
    raw = ("# Device\n\nSee the guide at " + link + "\n").encode()
    p = write(tmp_path, "pages/" + PATH, raw)
    refused(lambda: center.read_page(tmp_path, page(raw)))
    assert p.read_bytes() == raw


@pytest.mark.parametrize(
    "link",
    [
        HOST + urlencode({"signature": SIG, "expires": 1900000000}),
        HOST + urlencode({"sig": SIG, "version": "1.0", "page": 2}),
        HOST + urlencode({**TIMED, "Signature": "replace_me"}),
        HOST + urlencode({**TIMED, "OSSAccessKeyId": "EXAMPLE_USER"}),
        HOST
        + urlencode({"Signature": SIG})
        + " and "
        + HOST
        + urlencode({"Expires": 1900000000, "OSSAccessKeyId": OWNER}),
        "def sign(signature, expires, issuer): return signature",
        "Signature=" + SIG + "&Expires=1900000000&OSSAccessKeyId=" + OWNER,
    ],
    ids=[
        "logical-signature",
        "ordinary-query",
        "placeholder",
        "sample-issuer",
        "separate-links",
        "method",
        "parameters",
    ],
)
def test_parameters_and_placeholders_are_not_concrete_temporary_urls(tmp_path, link):
    data = ("# Guide\n\nRead the setup notes.\n" + link + "\n").encode()
    write(tmp_path, "pages/" + PATH, data)
    assert center.read_page(tmp_path, page(data)) == data


def test_check_public_guide_before_screening_or_writing(tmp_path, monkeypatch):
    revision = "1" * 40
    monkeypatch.setattr(center, "_git", lambda *_: revision.encode())
    monkeypatch.setattr(center, "read_git", lambda *_: b'{"Products":[]}')
    monkeypatch.setattr(center, "_routes", lambda *_: [(PATH,)])
    monkeypatch.setattr(center, "_blobs", lambda *_: [(PATH, BODY)])
    folder = tmp_path / "prepared"
    refused(lambda: center.prepare(folder, tmp_path, revision))
    assert not (folder / "pages" / PATH).exists()
    clean = screen_internal(BODY.decode())
    assert SIG not in clean and OWNER not in clean


def test_check_product_before_packaging_and_when_reading(tmp_path, monkeypatch):
    product = products.BASE[0]
    path = products.path(product)
    refused(lambda: products.make(tmp_path, monkeypatch, [product], extra={path: BODY}))
    assert not (tmp_path / "1" / "products.json").exists()
    p = write(tmp_path, "pages/" + path)
    item = product_sync.Page(
        path=path, product="Point", sku="T1", series="Core", sha256=media.sha(BODY)
    )
    refused(lambda: product_sync._bytes(tmp_path, item, product_sync.LIMIT))
    assert p.read_bytes() == BODY


def test_embedded_protocol_is_checked_before_copying(tmp_path, monkeypatch):
    f = media.bundle(tmp_path, monkeypatch, media.EMBED)
    refused(lambda: product_media_protocol._collect(f / "products", lambda *_: BODY))


def test_uiflow_projection_and_stored_copy_are_both_checked(tmp_path):
    source = uiflow.EXAMPLE_GUIDE
    refused(lambda: list(uiflow._assemble({source: BODY}, Counter(), {})))
    route = uiflow._route(source, False, "git")
    doc = uiflow.Page(
        path=route,
        sha256=media.sha(BODY),
        input_path=source,
        input_sha256=media.sha(BODY),
        title=uiflow._heading(route, BODY),
        redacted=False,
        edition="git",
    )
    p = write(tmp_path, "blobs/" + doc.sha256)
    refused(lambda: uiflow.read_page(tmp_path, doc))
    assert p.read_bytes() == BODY
