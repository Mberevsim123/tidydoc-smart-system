import io
import subprocess
import sys
import time
import zipfile

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from app.core.audit import AuditEvent
from app.core.config import Settings
from app.core.crypto import FileCipher, TextCipher
from app.core.database import Base, Database
from app.core.keys import MasterKeys
from app.engine.renderer import Renderer
from app.jobs.rotation import KeyRotation
from app.jobs.storage import FileStorage
from app.letters.models import SavedLetterhead
from app.main import create_app

from .test_api import PASSWORD, sign_up
from .test_letters import FULL, full, own_word_file, picture


class FakeRenderer(Renderer):
    def to_pdf(self, docx):
        writer, target = PdfWriter(), io.BytesIO()
        writer.add_blank_page(595, 842)
        writer.write(target)
        return target.getvalue()


def build(folder, **settings):
    app = create_app(Settings(database_url=f"sqlite:///{folder}/t.db", storage_dir=folder / "files", max_upload_mb=2,
                              _env_file=None, **settings))  # fmt: skip
    Base.metadata.create_all(app.state.database.engine)
    return app


@pytest.fixture
def app(tmp_path):
    return build(tmp_path, letters_per_hour=12, active_jobs=20)


@pytest.fixture
def client(app):
    app.state.letters._renderer = FakeRenderer()
    with TestClient(app, headers={"X-Requested-With": "tidydoc"}) as c:
        sign_up(c)
        yield c


def finish(client, letter_id):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = client.get(f"/api/letters/{letter_id}").json()
        if job["status"] in ("ready", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("did not finish")


def write(client, template="formal", fields=None, **more):
    return client.post(
        "/api/letters", json={"template": template, "fields": fields or full(template), **more}
    )


def made(client, *args, **more):
    r = write(client, *args, **more)
    assert r.status_code == 202, r.text
    return finish(client, r.json()["id"])


def add_head(client, files=None, **data):
    form = {
        "name": "Bello Stores Ltd",
        "address": "4 Market Road\nJos",
        "phone": "0803 123 4567",
        "confirmed": "true",
    }
    return client.post("/api/letterheads", data=form | data, files=files)


def words_in(client, letter_id):
    return Document(io.BytesIO(client.get(f"/api/letters/{letter_id}/download/docx").content))


def test_the_whole_journey_with_real_pages(client, app):
    app.state.letters._renderer = Renderer()
    found = client.post(
        "/api/letters/arrange",
        json={"template": "formal", "text": "Dear Mr Okafor,\n\nPlease call me.\n\nAmina"},
    )
    assert found.json() == {"salutation": "Dear Mr Okafor,", "body": "Please call me.\n\nAmina"}
    job = made(client, fields=full("formal", date=""))
    assert job["status"] == "ready", job
    assert job["report"] == {"pages": 1, "blanks": ["Date"], "close": "Yours faithfully,"}
    assert job["name"] == "Formal letter - Request for a statement of account"
    url = f"/api/letters/{job['id']}"
    pdf = client.get(f"{url}/download/pdf")
    text = PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
    assert (
        "[Date]" in text and "Amina Bello" in text and "Formal%20letter" in pdf.headers["content-disposition"]
    )
    assert (
        client.get(f"{url}/pages/1").content.startswith(b"\x89PNG")
        and client.get(f"{url}/pages/2").status_code == 404
    )

    change = {
        "template": "formal",
        "fields": job["details"]["fields"] | {"date": "5 March 2027"},
        "revision": 1,
    }
    assert client.put(url, json=change).status_code == 202
    again = finish(client, job["id"])
    assert again["report"]["blanks"] == [] and again["revision"] == 2
    assert client.put(url, json=change).status_code == 409  # from another device with the old version
    with app.state.database.session() as db:
        events = [(e.action, e.kind) for e in db.query(AuditEvent).order_by(AuditEvent.id)]
    assert ("uploaded", "letter") in events and ("downloaded", "letter") in events
    folder = app.state.letters.files.root / job["id"]
    assert folder.exists() and client.delete(url).status_code == 204 and not folder.exists()


def test_a_letter_of_several_pages_on_a_letterhead(client, app):
    app.state.letters._renderer = Renderer()
    head = add_head(client, {"logo": ("logo.png", picture())}, colour="#AA2200").json()
    body = "\n\n".join(
        f"Paragraph {n}. " + "These are ordinary words in a long letter. " * 8 for n in range(14)
    )
    job = made(client, "letterhead", full("letterhead", body=body), letterhead=head["id"])
    assert job["report"]["pages"] in (2, 3), job
    pdf = PdfReader(io.BytesIO(client.get(f"/api/letters/{job['id']}/download/pdf").content))
    pages = [p.extract_text() for p in pdf.pages]
    assert "Bello Stores Ltd" in pages[0] and "Bello Stores Ltd" not in pages[1]
    assert "Yours faithfully" in pages[-1] and "Amina Bello" in pages[-1]


def test_nobody_else_can_reach_it(client):
    head, job = add_head(client).json(), made(client)
    url = f"/api/letters/{job['id']}"
    sign_up(client, "stranger@example.com")
    assert client.get("/api/letters").json() == [] and client.get("/api/letterheads").json() == []
    body = {"template": "formal", "fields": full("formal"), "revision": 1}
    for r in (client.get(url), client.put(url, json=body), client.delete(url), client.get(f"{url}/pages/1"),
              client.get(f"{url}/download/docx"), client.get(f"{url}/download/pdf"),
              client.delete(f"/api/letterheads/{head['id']}"), write(client, "letterhead", letterhead=head["id"])):  # fmt: skip
        assert r.status_code == 404
    client.cookies.clear()
    for r in (client.get(url), write(client), add_head(client), client.get("/api/letterheads")):
        assert r.status_code == 401


def test_letterheads_are_kept_and_deleted(client, app):
    refused = add_head(client, confirmed="false")
    assert refused.status_code == 400 and "may use" in refused.json()["detail"]
    head = add_head(client, {"word_file": ("Head.docx", own_word_file())}, name="").json()
    assert head["source"] == "word" and head["contact"]["name"] == "Head"
    job = made(client, "letterhead", letterhead=head["id"])
    assert words_in(client, job["id"]).sections[0].header.paragraphs[0].text == "Bello Stores Ltd"
    folder = app.state.letters.files.root / head["id"]
    assert folder.exists() and client.delete(f"/api/letterheads/{head['id']}").status_code == 204
    assert not folder.exists() and client.get(f"/api/letters/{job['id']}/download/docx").status_code == 200
    assert write(client, "letterhead", letterhead=head["id"]).status_code == 404
    assert "letterhead first" in write(client, "letterhead").json()["detail"]
    for _ in range(10):
        assert add_head(client).status_code == 201
    assert "up to 10" in add_head(client).json()["detail"]


def macro_file():
    source, target = zipfile.ZipFile(io.BytesIO(own_word_file())), io.BytesIO()
    with zipfile.ZipFile(target, "w") as package:
        for name in source.namelist():
            package.writestr(name, source.read(name))
        package.writestr("word/vbaProject.bin", b"x")
    return target.getvalue()


@pytest.mark.parametrize(("files", "data"), [
    ({"word_file": ("a.docx", b"PK not a file")}, {}), ({"word_file": ("a.docx", macro_file())}, {}),
    ({"word_file": ("a.pdf", b"%PDF")}, {}), ({"word_file": ("a.docx", own_word_file("", ""))}, {}),
    ({"logo": ("a.png", b"<svg onload=x>")}, {}), (None, {"name": " "}), (None, {"colour": "red"}), (None, {"address": "x" * 500}),
])  # fmt: skip
def test_bad_letterheads_are_refused(client, app, files, data):
    assert add_head(client, files, **data).status_code in (400, 422)
    assert client.get("/api/letterheads").json() == [] and not list(app.state.letters.files.root.iterdir())


@pytest.mark.parametrize("body", [
    {"template": "poem"}, {"fields": {"colour": "x"}}, {"fields": {"body": "  "}}, {"fields": {"name": "x" * 301}},
    {"fields": {"body": "x" * 50_001}}, {"fields": {"body": "x\n" * 1_501}}, {"look": {"font": "Comic Sans"}}, {"look": {"size": 99}}, {"look": {"evil": 1}},
])  # fmt: skip
def test_bad_letters_are_refused(client, body):
    sent = {"template": "formal", "fields": full("formal")} | body
    assert client.post("/api/letters", json=sent).status_code == 400
    assert client.get("/api/letters").json() == []


def test_too_many_letters_in_an_hour(client):
    answers = [write(client, fields={"body": "Hello"}) for _ in range(13)]
    assert [a.status_code for a in answers] == [202] * 12 + [429] and int(
        answers[-1].headers["retry-after"]
    ) > 0


def test_nothing_readable_is_stored_and_the_account_takes_all_with_it(client, app, tmp_path):
    add_head(client, {"logo": ("logo.png", picture())})
    made(client)
    app.state.database.engine.dispose()
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p.suffix != ".key")
    assert len(stored) > 10_000
    for secret in ("Amina Bello", "Bello Stores", "statement of account", "4 Market Road", "0803 123"):
        assert secret.encode() not in stored
    assert client.post("/api/auth/delete", json={"password": PASSWORD}).status_code == 204
    assert not list(app.state.letters.files.root.iterdir())
    with app.state.database.session() as db:
        assert db.query(SavedLetterhead).count() == 0


def test_a_new_master_key_reaches_letterheads_too(tmp_path):
    old = MasterKeys.generate(1)
    both = f"{MasterKeys.generate(2)},{old}"
    app = build(tmp_path, master_keys=old)
    app.state.letters._renderer = FakeRenderer()
    with TestClient(app, headers={"X-Requested-With": "tidydoc"}) as client:
        sign_up(client)
        head = add_head(client, {"logo": ("logo.png", picture())}).json()
        made(client, "letterhead", letterhead=head["id"])
        owner = client.get("/api/auth/me").json()
    assert owner
    keys = MasterKeys.parse(both)
    files, texts = FileStorage(tmp_path / "files", FileCipher(keys)), TextCipher(keys)
    with Database(f"sqlite:///{tmp_path}/t.db", texts).session() as db:
        moved = KeyRotation(db, files, texts).run()
    assert moved.failed == 0 and moved.files == 4  # logo, source, Word, PDF
    only_new = MasterKeys.parse(both.split(",")[0])
    with Database(f"sqlite:///{tmp_path}/t.db", TextCipher(only_new)).session() as db:
        saved = db.query(SavedLetterhead).one()
        assert saved.contact["name"] == "Bello Stores Ltd"


def test_the_rotation_command_knows_every_table():
    """In a fresh process: inside the tests other modules would already have loaded the tables."""
    code = "import app.cli; from app.core.database import Base; print(*Base.metadata.tables)"
    seen = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.split()  # noqa: S603
    assert {"documents", "cleanings", "letters", "letterheads"} <= set(seen)


def test_templates_are_listed_without_signing_in(app):
    with TestClient(app) as client:
        listed = client.get("/api/letters/templates").json()
    assert [t["key"] for t in listed["templates"]] == [
        "formal",
        "informal",
        "application",
        "memo",
        "letterhead",
    ]
    assert FULL.keys() >= {f["key"] for t in listed["templates"] for f in t["fields"]} - {"close"}
