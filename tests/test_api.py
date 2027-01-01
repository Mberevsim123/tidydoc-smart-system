import io
import time
import zipfile

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient

from app import cli
from app.accounts.models import LoginSession, User
from app.core.config import Settings
from app.core.database import Base, now
from app.core.errors import AppError, Conflict
from app.documents.models import DocumentJob
from app.documents.validation import check_upload, clean_name
from app.main import create_app
from app.spec.assisted import AssistedInterpreter
from app.spec.interpreter import RuleInterpreter

from .samples import LOREM, messy_project

PASSWORD = "mango river table 9"
ASK = "Arial 11, 1.5 line spacing, number the pages, add a table of contents"


@pytest.fixture
def app(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{tmp_path}/t.db", storage_dir=tmp_path / "files",
                              max_upload_mb=2, daily_documents=5, _env_file=None))  # fmt: skip
    Base.metadata.create_all(app.state.database.engine)
    return app


@pytest.fixture
def client(app):
    with TestClient(app, headers={"X-Requested-With": "tidydoc"}) as c:
        yield c


def sign_up(client, email="simon@example.com"):
    client.cookies.clear()
    r = client.post("/api/auth/register", json={"email": email, "name": "Simon", "password": PASSWORD})
    assert r.status_code == 201, r.text
    return r


def submit(client, content=None, name="my project.docx", ask=ASK):
    content = messy_project(2, 2) if content is None else content
    return client.post("/api/documents", files={"file": (name, content)}, data={"instructions": ask})


def finish(client, document_id):
    deadline = time.monotonic() + 150  # LibreOffice can need 20 seconds a pass on a busy laptop
    while time.monotonic() < deadline:
        job = client.get(f"/api/documents/{document_id}").json()
        if job["status"] in ("ready", "failed"):
            return job
        time.sleep(0.1)
    raise AssertionError("did not finish")


# ---- the whole journey ---------------------------------------------------------------------------


def test_upload_preview_correct_download_delete(client, app):
    sign_up(client)
    created = submit(client)
    assert created.status_code == 202 and "Table of contents" in created.json()["understood"]
    job = finish(client, created.json()["id"])
    assert job["status"] == "ready", job
    url = f"/api/documents/{job['id']}"
    assert client.get(f"{url}/pages/1").content[:4] == b"\x89PNG"
    assert client.get(f"{url}/pages/999").status_code == 404
    got = client.get(f"{url}/download/docx")
    assert "my%20project%20-%20formatted.docx" in got.headers["content-disposition"]
    assert Document(io.BytesIO(got.content)).styles["Heading 2"].font.size.pt == 14

    assert client.post(f"{url}/refine", json={"instructions": "make the headings bigger"}).status_code == 202
    assert finish(client, job["id"])["revision"] == 2
    styles = Document(io.BytesIO(client.get(f"{url}/download/docx").content)).styles
    assert styles["Heading 2"].font.size.pt == 16 and styles["TidyDoc Body"].font.name == "Arial"
    assert client.get(f"{url}/download/pdf").content[:4] == b"%PDF"

    folder = app.state.settings.storage_dir / job["id"]
    assert folder.exists() and client.delete(url).status_code == 204
    assert not folder.exists() and client.get(url).status_code == 404


def test_pasted_text(client):
    sign_up(client)
    r = client.post("/api/documents", data={"instructions": "Arial 12", "text": f"# Title\n\n**Hi** {LOREM}"})
    assert finish(client, r.json()["id"])["status"] == "ready"


def test_saved_formats(client):
    sign_up(client)
    saved = client.post("/api/formats", json={"name": "NSUK project", "instructions": ASK}).json()
    assert client.get("/api/formats").json() == [saved]
    assert client.delete(f"/api/formats/{saved['id']}").status_code == 204


def test_instruction_without_meaning_is_refused_kindly(client):
    sign_up(client)
    r = submit(client, ask="make it nice please")
    assert r.status_code == 400 and "Try something like" in r.json()["detail"]


# ---- authentication ------------------------------------------------------------------------------


def test_everything_private_needs_a_sign_in(client):
    some = "0" * 32
    for method, path in [("get", "/api/documents"), ("get", f"/api/documents/{some}"), ("get", "/api/formats"),
                         ("get", f"/api/documents/{some}/download/pdf"), ("delete", f"/api/documents/{some}"),
                         ("get", f"/api/documents/{some}/pages/1"), ("get", "/api/admin/summary"),
                         ("get", "/api/auth/me")]:  # fmt: skip
        assert getattr(client, method)(path).status_code == 401, path


def test_secrets_are_stored_hashed_and_cookie_is_protected(client, app):
    r = sign_up(client)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    with app.state.database.session() as db:
        assert db.query(User).one().password_hash.startswith("$argon2id$")
        assert db.query(LoginSession).one().token_hash != client.cookies["tidydoc"]


def test_logout_ends_the_session_on_the_server(client):
    sign_up(client)
    token = client.cookies["tidydoc"]
    client.post("/api/auth/logout")
    client.cookies.set("tidydoc", token)
    assert client.get("/api/auth/me").status_code == 401


def test_password_change_signs_out_other_devices(client):
    sign_up(client)
    old = client.cookies["tidydoc"]
    body = {"current": PASSWORD, "new": "green kettle sings 4"}
    assert client.post("/api/auth/password", json=body).status_code == 204
    assert client.get("/api/auth/me").status_code == 200
    client.cookies.clear()
    client.cookies.set("tidydoc", old)
    assert client.get("/api/auth/me").status_code == 401


def test_password_guessing_is_slowed_down_and_reveals_nothing(client):
    sign_up(client)
    client.cookies.clear()
    wrong = client.post("/api/auth/login", json={"email": "simon@example.com", "password": "x"})
    unknown = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "x"})
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
    for _ in range(6):
        last = client.post("/api/auth/login", json={"email": "simon@example.com", "password": "x"})
    assert last.status_code == 429


@pytest.mark.parametrize("password", ["short", "password123", "aaaaaaaaaaaa"])
def test_weak_passwords_are_refused(client, password):
    r = client.post("/api/auth/register", json={"email": "a@b.co", "name": "A", "password": password})
    assert r.status_code in (400, 422) and password not in r.text


def test_deleting_an_account_removes_everything(client, app):
    sign_up(client)
    job = finish(client, submit(client).json()["id"])
    assert client.post("/api/auth/delete", json={"password": "wrong"}).status_code == 400
    assert client.post("/api/auth/delete", json={"password": PASSWORD}).status_code == 204
    with app.state.database.session() as db:
        assert not db.query(User).count() and not db.query(DocumentJob).count()
        assert not db.query(LoginSession).count()
    assert not (app.state.settings.storage_dir / job["id"]).exists()


# ---- authorization -------------------------------------------------------------------------------


def test_one_user_can_never_reach_anothers_things(client):
    sign_up(client, "owner@example.com")
    job = finish(client, submit(client).json()["id"])
    saved = client.post("/api/formats", json={"name": "Mine", "instructions": ASK}).json()
    sign_up(client, "stranger@example.com")
    url = f"/api/documents/{job['id']}"
    assert client.get("/api/documents").json() == [] and client.get("/api/formats").json() == []
    for r in (client.get(url), client.get(f"{url}/pages/1"), client.get(f"{url}/download/docx"), client.delete(url),
              client.post(f"{url}/refine", json={"instructions": "Arial 12"}),
              client.delete(f"/api/formats/{saved['id']}")):  # fmt: skip
        assert r.status_code == 404


def test_admin_area_is_for_admins(client, app):
    sign_up(client)
    assert client.get("/api/admin/summary").status_code == 403
    with app.state.database.session() as db:
        db.query(User).one().role = "admin"
        db.commit()
    assert client.get("/api/admin/summary").json()["users"] == 1


def test_role_cannot_be_chosen_at_sign_up(client):
    r = client.post(
        "/api/auth/register", json={"email": "a@b.co", "name": "A", "password": PASSWORD, "role": "admin"}
    )
    assert r.json()["role"] == "user"


# ---- request protection ----------------------------------------------------------------------------


def test_requests_from_other_sites_are_blocked(client):
    sign_up(client)
    assert client.post("/api/auth/logout", headers={"X-Requested-With": ""}).status_code == 403
    assert client.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/auth/logout", headers={"Origin": "http://testserver"}).status_code == 204


def test_security_headers(client):
    h = client.get("/").headers
    assert (
        "script-src 'self'" in h["content-security-policy"] and "unsafe" not in h["content-security-policy"]
    )
    assert h["x-content-type-options"] == "nosniff"


def test_oversized_uploads_are_cut_off(client):
    sign_up(client)
    assert submit(client, b"x" * 3_000_000, "big.txt").status_code == 413

    def stream():  # no Content-Length at all
        for _ in range(40):
            yield b"y" * 100_000

    r = client.post(
        "/api/documents", content=stream(), headers={"Content-Type": "multipart/form-data; boundary=b"}
    )
    assert r.status_code == 413


def test_limits_per_day(client):
    sign_up(client)
    codes = []
    for _ in range(6):
        r = submit(client, LOREM.encode(), "a.txt", "Arial 12")
        codes.append(r.status_code)
        if r.status_code == 202:
            finish(client, r.json()["id"])
    assert codes == [202] * 5 + [429]


# ---- hostile files ---------------------------------------------------------------------------------


def rebuild(change=None, extra=None):
    """A real document with some parts altered."""
    source = io.BytesIO()
    d = Document()
    d.add_paragraph("hello")
    d.save(source)
    out = io.BytesIO()
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.infolist():
            data = old.read(item)
            new.writestr(item.filename, change(item.filename, data) if change else data)
        for name, data in (extra or {}).items():
            new.writestr(name, data)
    return out.getvalue()


def entity(name, data):
    if name != "word/document.xml":
        return data
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]>'
    return bomb + data.split(b"?>", 1)[1].replace(b"hello", b"&a;")


@pytest.mark.parametrize("content", [
    b"not a zip at all", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 100, b"  ",
    rebuild(extra={"word/vbaProject.bin": b"macro"}), rebuild(extra={"../../evil.txt": b"x"}),
    rebuild(entity), rebuild(extra={"word/media/pad.bin": b"\0" * (251 * 1024 * 1024)}),
])  # fmt: skip
def test_hostile_word_files_are_refused(content):
    with pytest.raises(AppError):
        check_upload(content, ".docx")


def test_links_that_call_other_machines_are_cut():
    def change(name, data):
        if name == "word/_rels/document.xml.rels":
            return data.replace(
                b"</Relationships>",
                b'<Relationship Id="rId99" TargetMode="External" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="http://10.0.0.1/x.png"/></Relationships>',
            )
        if name == "word/document.xml":
            return data.replace(
                b"<w:t>hello</w:t>", b'<w:instrText>INCLUDEPICTURE "http://10.0.0.1/y"</w:instrText>'
            )
        return data

    with zipfile.ZipFile(io.BytesIO(check_upload(rebuild(change), ".docx"))) as z:
        assert not any(b"10.0.0.1" in z.read(n) for n in z.namelist())


def test_file_names_are_harmless():
    assert clean_name("../../etc/passwd.docx") == ("passwd", ".docx")
    assert clean_name("C:\\Users\\me\\My <b>file</b>.DOCX")[1] == ".docx"
    assert clean_name("Ọ̀rọ̀ mi.docx")[0].startswith("Ọ")
    for bad in ("virus.exe", "old.doc", "scan.pdf", None):
        with pytest.raises(AppError):
            clean_name(bad)


def test_damaged_document_fails_with_an_explanation(client):
    sign_up(client)
    broken = rebuild(lambda n, d: d.replace(b"w:body", b"w:nobody") if n == "word/document.xml" else d)
    job = finish(client, submit(client, broken).json()["id"])
    assert job["status"] == "failed" and "Word" in job["error"]


# ---- housekeeping ----------------------------------------------------------------------------------


def test_expired_documents_disappear(client, app):
    sign_up(client)
    job = finish(client, submit(client).json()["id"])
    with app.state.database.session() as db:
        db.get(DocumentJob, job["id"]).expires_at = now()
        db.commit()
    assert client.get(f"/api/documents/{job['id']}").status_code == 404
    assert app.state.documents.purge_expired() == 1
    assert not (app.state.settings.storage_dir / job["id"]).exists()


def test_interrupted_work_resumes_after_a_restart(client, app):
    sign_up(client)
    job = finish(client, submit(client).json()["id"])
    with app.state.database.session() as db:
        db.get(DocumentJob, job["id"]).status = "working"
        db.commit()
    app.state.documents.resume()
    assert finish(client, job["id"])["status"] == "ready"


# ---- optional AI help ------------------------------------------------------------------------------


def assisted(reply, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    client = httpx.Client(base_url="https://ai.example/v1/", transport=httpx.MockTransport(handler))
    return AssistedInterpreter(RuleInterpreter(), client, "m")


def test_ai_fills_gaps_but_cannot_break_the_rules():
    seen = []
    ok = assisted('{"settings": {"body": {"font": "Lato"}}, "unsupported": []}', seen)
    r = ok.interpret("size 11, typeface lato please")
    assert r.spec.body.font == "Lato" and r.spec.body.size == 11 and not r.not_understood
    assert "size 11" not in seen[0]  # only the leftovers are sent
    for bad in (
        '{"settings": {"body": {"font": "x\\"/><evil"}}}',
        '{"settings": {"run": "rm"}}',
        "nonsense",
        "[]",
    ):
        r = assisted(bad).interpret("size 11, typeface lato please")
        assert r.spec.body.size == 11 and r.not_understood


# ---- added after the second review ------------------------------------------------------------------


def test_only_one_of_two_simultaneous_corrections_wins(client, app):
    sign_up(client)
    job = finish(client, submit(client).json()["id"])
    service = app.state.documents
    with app.state.database.session() as one, app.state.database.session() as two:
        owner = one.get(DocumentJob, job["id"]).user_id
        service.get(two, owner, job["id"])  # the second request has already read "ready"
        two.commit()
        service.refine(one, owner, job["id"], "headings 18")
        with pytest.raises(Conflict):
            service.refine(two, owner, job["id"], "headings 20")
    assert finish(client, job["id"])["revision"] == 2


def test_password_reset_from_the_server(client, app, monkeypatch, capsys):
    sign_up(client)
    monkeypatch.setattr(cli, "get_settings", lambda: app.state.settings)
    monkeypatch.setattr("sys.argv", ["tidydoc", "reset-password", "simon@example.com"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "short")
    assert cli.main() == 1
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "brand new river 7")
    assert cli.main() == 0
    assert "brand new" not in capsys.readouterr().out
    assert client.get("/api/auth/me").status_code == 401  # signed out everywhere
    old, new = ({"email": "simon@example.com", "password": p} for p in (PASSWORD, "brand new river 7"))
    assert client.post("/api/auth/login", json=old).status_code == 401
    assert client.post("/api/auth/login", json=new).status_code == 200
