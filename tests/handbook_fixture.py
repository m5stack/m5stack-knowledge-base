"""Isolated synthetic handbook fixtures. No service or preexisting document access."""

import hashlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from kb import access, handbook, models, originals, unified, worker
from kb.center import HANDBOOK as H
from kb.db import Store, transaction
from kb.pdf_review import Review
from kb.retrieval import UnifiedQuery

P = "products-docs"
D = "datasheets"


def makepdf(label):
    from io import BytesIO

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    output = BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(200, 160)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F 12 Tf 12 80 Td ({label}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(output)
    return output.getvalue()


ART = makepdf("synthetic-alpha")
REF = makepdf("synthetic-beta")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def key(kind, idx):
    return f"{kind}-{idx:024x}"


class Offline:
    def __init__(self, root, collections=(P,)):
        self.settings = models.Settings(collections=frozenset(collections), judge=True, embedding=True)
        self.root = root
        self.called = []

    def encode(self, data, **kwargs):
        self.called.append(("encode", data))
        raise models.Unavailable("fixture")

    def choose(self, *args, **kwargs):
        self.called.append(("judge", args))
        raise models.Unavailable("fixture")

    def close(self):
        pass


def publish(store, db, collection, name, raw, *, expected=None, **metadata):
    values = dict(metadata)
    b = originals.stage(store, values["path"], raw)
    with transaction(db):
        return originals.publish(db, collection, name, values, b, expected=expected)


def hand(store, db, source_kind, i, title, raw, *, info=None, **kw):
    name = key(source_kind, i)
    role = handbook.ROLES[source_kind]
    path = kw.pop("path", f"{role}/{name}.md")
    details = {"key": name, "route": f"/synthetic/{i}/", "status": "published", "revision": 4}
    details.update(info or {})
    metadata = {
        "path": path,
        "path_in_repo": path,
        "source": H,
        "source_rev": "c" * 64,
        "repo": H,
        "role": role,
        "title": title,
        "locale": "zh_CN",
        "family": "synthetic",
        "handbook": details,
    }
    metadata.update(kw)
    return publish(store, db, H, name, raw, **metadata)


def identity(db, search=(), files=(), text=(), *, token=False):
    scopes = [
        s for s, values in (("search", search), ("files.read", files), ("text.read", text)) if values
    ]
    policy = access.Policy(
        name="fixture",
        scopes=scopes,
        search_collections=list(search),
        files_collections=list(files),
        text_collections=list(text),
    )
    with transaction(db):
        issue = access.issue(db, policy, actor="fixture")
    if token:
        return {"Authorization": "Bearer " + issue["token"]}
    return access.identify(db, token=issue["token"])


def ask(store, db, who, **args):
    return unified.lookup(store, db, who, UnifiedQuery(**args))


def fill(store, db):
    ids = {}
    with transaction(db):
        db.execute("insert into collections values(?,?,?)", (H, "sync", 1))
    worker.ensure_index(store)
    ids["private-pdf"] = hand(
        store,
        db,
        "manual",
        1,
        "NimbusA Hand Manual",
        ART,
        path=f"manual/{key('manual', 1)}/NimbusManual.pdf",
        kind="datasheet",
        media={
            "filename": "NimbusManual.pdf",
            "role": "manual",
            "link_sha256": "a" * 64,
            "method": "empty",
            "pages": 1,
        },
    )
    ids["ref-pdf"] = publish(
        store,
        db,
        D,
        "xref",
        REF,
        path="reference/manual.pdf",
        kind="datasheet",
        role="component",
        title="External separate manual",
    )
    ids["procedure"] = hand(
        store,
        db,
        "doc",
        4,
        "NimbusA launch guide",
        b"# NimbusA launch guide\n## Configure\nInternal special layout attachment violet.\n",
        aliases=["NimbusA launch guide"],
        info={
            "bindings": [
                {
                    "key": key("manual", 1),
                    "title": "Inline manual",
                    "action": "new",
                    "source_sha256": sha(ART),
                    "sha256": sha(ART),
                },
                {
                    "key": key("manual", 2),
                    "title": "Related manual",
                    "action": "reference",
                    "source_sha256": sha(REF),
                    "sha256": sha(REF),
                },
            ]
        },
    )
    ids["chip"] = hand(
        store, db, "chip", 5, "Nebula93", b"# Nebula93\nSynthetic I2C\n", aliases=["Nebula93"]
    )
    for i, (name, status) in enumerate([("NimbusA", "confirmed"), ("NimbusB", "review")], 1):
        text = (
            f"# {name} 项目\n"
            "## 高亮支路\n目标 violet\n条件 5ms\n重点\n"
            "## 低亮支路\n目标 indigo\n条件 90ms\n"
        )
        details = {
            "status": status,
            "code": "XA" if i == 1 else "XB",
            "scope": f"{name} only",
            "tests": [
                {
                    "test_id": key("test", i * 10),
                    "seq": 1,
                    "anchor": f"first{i}",
                    "revision": 2,
                    "important": True,
                    "line_start": 2,
                    "line_end": 5,
                },
                {
                    "test_id": key("test", i * 10 + 1),
                    "seq": 2,
                    "anchor": f"second{i}",
                    "revision": 3,
                    "important": False,
                    "line_start": 6,
                    "line_end": 8,
                },
            ],
        }
        ids[name] = hand(
            store, db, "feature", i, f"{name} 项目", text.encode(), aliases=[name], info=details
        )
    ids["public"] = publish(
        store,
        db,
        P,
        "item",
        "# Orbit93\n## Boot setup\nSynthetic public sample.\n内置固件和出厂固件均支持 Boot setup。\n".encode(),
        source="products-docs",
        path="Public.md",
        product="Orbit93",
        sku="Z999",
        title="Orbit93",
    )
    while job := worker.claim(db):
        status = worker.process(store, db, job)
        assert status == "ready", (status, job["job_id"])
    return ids


@contextmanager
def dataset():
    with TemporaryDirectory(dir=Path.cwd()) as td:
        root = Path(td) / "db"
        store = Store(root, models=Offline(root), pdf_review=Review({sha(ART): "approved"}))
        store.migrate()
        with store.connect() as db:
            ids = fill(store, db)
            yield store, db, ids
