"""Files and private texts are unreadable, unchangeable and not interchangeable without the master key."""

import io
import json
import os
import sqlite3
import stat
import time
import tracemalloc

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import cli
from app.core.config import Settings, get_settings
from app.core.crypto import CHUNK, TAG, FileCipher, SealBroken, TextCipher
from app.core.database import Base
from app.core.errors import Refused
from app.core.keys import KeyProblem, MasterKeys, load_keys
from app.core.workspace import remove_abandoned_workspaces
from app.documents.models import DocumentJob
from app.engine.pipeline import FormatResult, Report
from app.jobs.storage import FileRef, FileStorage
from app.main import create_app

OLD, NEW = MasterKeys.generate(1), MasterKeys.generate(2)
WHO = "owner/job/file"
MARK = "Zainab-Marker-08039998877"
HEAD = FileCipher._HEAD.size


def cipher(keys=OLD):
    return FileCipher(MasterKeys.parse(keys))


def sealed(content, identity=WHO, keys=OLD):
    target = io.BytesIO()
    cipher(keys).seal(io.BytesIO(content), target, identity)
    return target.getvalue()


def opened(data, identity=WHO, keys=OLD):
    return b"".join(cipher(keys).open(io.BytesIO(data), identity))


# ---- files -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, CHUNK * 3])
def test_every_size_comes_back_unchanged(size):
    content = os.urandom(size)
    assert opened(sealed(content)) == content


def test_the_same_content_never_looks_the_same_twice():
    one, two = sealed(MARK.encode()), sealed(MARK.encode())
    assert one[HEAD:] != two[HEAD:] and MARK.encode() not in one


def three_chunks():
    data = sealed(os.urandom(CHUNK * 3))
    size = CHUNK + TAG
    return data[:HEAD], [data[HEAD + i * size : HEAD + (i + 1) * size] for i in range(3)]


def test_any_changed_byte_is_noticed():
    data = sealed(b"balance 5000")
    for position in range(len(data)):
        changed = bytearray(data)
        changed[position] ^= 1
        with pytest.raises(SealBroken):
            opened(bytes(changed))


def test_removed_reordered_repeated_or_added_chunks_are_noticed():
    head, (a, b, c) = three_chunks()
    assert len(opened(head + a + b + c)) == CHUNK * 3
    for chunks in (
        [a, b],
        [a],
        [],
        [b, a, c],
        [a, c],
        [a, a, b, c],
        [a, b, c, c],
        [a, b, c, b"extra"],
        [a, b, c[:-1]],
    ):
        with pytest.raises(SealBroken):
            opened(head + b"".join(chunks))


@pytest.mark.parametrize("other", ["other/job/file", "owner/other/file", "owner/job/other"])
def test_a_file_cannot_stand_in_for_another(other):
    with pytest.raises(SealBroken):
        opened(sealed(b"x"), other)


def test_a_wrong_or_missing_key_is_refused():
    with pytest.raises(SealBroken):
        opened(sealed(b"x"), keys=MasterKeys.generate(1))
    with pytest.raises(SealBroken, match="version"):
        opened(sealed(b"x"), keys=NEW)


def test_large_files_do_not_fill_the_memory(tmp_path):
    (tmp_path / "big").write_bytes(bytes(32 * 1024 * 1024))
    tracemalloc.start()
    with (tmp_path / "big").open("rb") as source, (tmp_path / "sealed").open("wb") as target:
        cipher().seal(source, target, WHO)
    with (tmp_path / "sealed").open("rb") as source:
        total = sum(len(chunk) for chunk in cipher().open(source, WHO))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert total == 32 * 1024 * 1024 and peak < 4 * 1024 * 1024


def test_readable_files_are_accepted_only_from_before_encryption(tmp_path):
    storage = FileStorage(tmp_path, cipher())
    job = "a" * 32
    (tmp_path / job).mkdir()
    (tmp_path / job / "source.txt").write_bytes(b"from yesterday")
    assert storage.read(FileRef("o", job, "source.txt", sealed=False)) == b"from yesterday"
    with pytest.raises(Refused):  # otherwise anyone with disk access could plant a file
        storage.read(FileRef("o", job, "source.txt"))


# ---- texts ---------------------------------------------------------------------------------------------


def test_texts_cannot_be_read_changed_or_moved():
    texts = TextCipher(MasterKeys.parse(OLD))
    token = texts.seal(MARK, "a.column")
    assert texts.open(token, "a.column") == MARK and MARK not in token
    assert texts.seal(MARK, "a.column") != token
    for bad, purpose in [(token, "b.column"), (token[:-8] + "AAAAAAA=", "a.column"), (MARK, "a.column"),
                         ("1.", "a.column"), ("", "a.column"), ("9" + token[1:], "a.column")]:  # fmt: skip
        with pytest.raises(SealBroken):
            texts.open(bad, purpose)


# ---- keys ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [
    "", "password", "1:password", "1:" + "A" * 43 + "=", "1:" + "MTIzNDU2Nzg5MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTI=",
    "0:" + OLD[2:], "x:" + OLD[2:], f"{OLD},{OLD}", f"{OLD},3:{OLD[2:]}", OLD[:-6],
])  # fmt: skip
def test_production_refuses_missing_or_weak_keys_without_repeating_them(tmp_path, value):
    with pytest.raises(KeyProblem) as caught:
        create_app(Settings(production=True, master_keys=value, storage_dir=tmp_path / "f",
                            database_url=f"sqlite:///{tmp_path}/t.db", _env_file=None))  # fmt: skip
    assert OLD[2:] not in str(caught.value) and "MTIz" not in str(caught.value)


def test_keys_do_not_show_when_printed():
    keys = MasterKeys.parse(f"{NEW},{OLD}")
    assert keys.current == 2 and OLD[2:12] not in repr(keys) + str(keys) + repr(Settings(master_keys=OLD))


def test_a_laptop_gets_its_own_private_key_once(tmp_path):
    settings = Settings(storage_dir=tmp_path / "files", _env_file=None)
    first, again = load_keys(settings), load_keys(settings)
    assert first.by_version == again.by_version
    assert [p.name for p in tmp_path.iterdir()] == ["development.key"]
    assert stat.S_IMODE((tmp_path / "development.key").stat().st_mode) == 0o600


# ---- the whole app ---------------------------------------------------------------------------------------


class FakeFormatter:
    """Instant, and repeats the document's words in the report like the real one can."""

    def format(self, content, extension, spec):
        return FormatResult(b"docx " + content, b"pdf " + content,
                            Report(pages=1, warnings=[f"This line looks odd: {content.decode()[:60]}"]))  # fmt: skip


class Site:
    def __init__(self, folder, keys=OLD):
        self.folder = folder
        self.settings = Settings(database_url=f"sqlite:///{folder}/t.db", storage_dir=folder / "files",
                                 master_keys=keys, _env_file=None)  # fmt: skip
        self.app = create_app(self.settings)
        self.app.state.documents._formatter = FakeFormatter()
        Base.metadata.create_all(self.app.state.database.engine)
        self.client = TestClient(self.app, headers={"X-Requested-With": "tidydoc"})

    def sign_up(self, email="a@example.com"):
        self.client.cookies.clear()
        self.client.post(
            "/api/auth/register", json={"email": email, "name": "A", "password": "mango river 9"}
        )

    def upload(self):
        r = self.client.post("/api/documents", files={"file": (f"{MARK}.txt", MARK.encode())},
                             data={"instructions": "Arial 12"})  # fmt: skip
        assert r.status_code == 202, r.text
        return self.finish(r.json()["id"])

    def finish(self, job_id):
        for _ in range(200):
            job = self.client.get(f"/api/documents/{job_id}").json()
            if job["status"] in ("ready", "failed"):
                return job
            time.sleep(0.02)
        raise AssertionError("did not finish")

    def download(self, job_id):
        return self.client.get(f"/api/documents/{job_id}/download/docx")

    def path(self, job_id, name):
        return self.settings.storage_dir / job_id / name

    def sql(self, statement, **values):
        with self.app.state.database.session() as db:
            result = db.execute(text(statement), values)
            rows = result.all() if result.returns_rows else None
            db.commit()
            return rows


@pytest.fixture
def site(tmp_path):
    site = Site(tmp_path)
    site.sign_up()
    return site


def readable_places(folder, mark=MARK):
    return [str(p) for p in folder.rglob("*") if p.is_file() and mark.encode() in p.read_bytes()]


def test_nothing_on_disk_or_in_the_logs_can_be_read(site, caplog):
    job = site.upload()
    assert job["name"] == MARK and MARK in job["report"]["warnings"][0]  # the owner still sees it all
    assert site.download(job["id"]).content == b"docx " + MARK.encode()
    assert len(list(site.settings.storage_dir.rglob("*.*"))) == 3
    assert readable_places(site.folder) == [] and MARK not in caplog.text


def test_a_changed_result_is_refused_and_recorded_without_private_data(site, caplog):
    job = site.upload()
    path = site.path(job["id"], "result.docx")
    path.write_bytes(path.read_bytes()[:-1] + b"?")
    answer = site.download(job["id"])
    assert answer.status_code == 500 and "safety check" in answer.json()["detail"]
    events = [r for r in caplog.records if r.name == "tidydoc.security"]
    assert len(events) == 1 and job["id"] in events[0].getMessage() and MARK not in caplog.text


def test_another_users_file_put_in_place_is_refused(site):
    mine = site.upload()
    site.sign_up("b@example.com")
    theirs = site.upload()
    site.path(theirs["id"], "result.docx").write_bytes(site.path(mine["id"], "result.docx").read_bytes())
    assert site.download(theirs["id"]).status_code == 500


def test_a_changed_original_fails_the_job_kindly(site):
    job = site.upload()
    site.path(job["id"], "source.txt").write_bytes(b"planted")
    site.client.post(f"/api/documents/{job['id']}/refine", json={"instructions": "Arial 14"})
    again = site.finish(job["id"])
    assert again["status"] == "failed" and "safety check" in again["error"]


def test_the_original_is_proved_unchanged_after_the_work(site):
    service, job = site.app.state.documents, site.upload()
    with site.app.state.database.session() as db:
        row = db.get(DocumentJob, job["id"])
        service.check_original(row)
        # Even a correctly encrypted replacement does not match the fingerprint.
        service.files.write(service.ref(row, "source.txt"), b"something else")
        with pytest.raises(Refused):
            service.check_original(row)


def test_an_unreadable_row_cannot_stop_deletion(site):
    job = site.upload()
    site.sql("UPDATE documents SET name = 'planted'")
    assert site.client.get(f"/api/documents/{job['id']}").status_code == 500
    assert site.client.delete(f"/api/documents/{job['id']}").status_code == 204
    site.upload()
    site.sql("UPDATE documents SET name = 'planted', expires_at = '2020-01-01 00:00:00'")
    assert site.app.state.jobs.purge_expired() == 1
    assert list(site.settings.storage_dir.iterdir()) == []


def test_changing_the_master_key(site, monkeypatch, capsys):
    job = site.upload()

    def run(keys):
        settings = site.settings.model_copy(update={"master_keys": Settings(master_keys=keys).master_keys})
        monkeypatch.setattr(cli, "get_settings", lambda: settings)
        monkeypatch.setattr("sys.argv", ["tidydoc", "rotate-keys"])
        return cli.main(), capsys.readouterr()

    code, said = run(f"{NEW},{OLD}")
    assert code == 0 and "3 files and 2 database values" in said.out
    code, said = run(f"{NEW},{OLD}")
    assert code == 0 and "0 files and 0 database values" in said.out  # nothing left to do
    cookies = site.client.cookies
    for keys, status in ((NEW, 200), (OLD, 500)):
        later = Site(site.folder, keys)
        later.client.cookies = cookies
        assert later.download(job["id"]).status_code == status
    code, said = run(MasterKeys.generate(3))  # somebody removed the old key too early
    assert code == 1 and "Keep the old key" in said.err


def test_new_key_command_numbers_the_next_key(monkeypatch, capsys):
    for existing, number in (("", 1), (f"{NEW},{OLD}", 3)):
        monkeypatch.setattr(cli, "get_settings", lambda e=existing: Settings(master_keys=e, _env_file=None))
        monkeypatch.setattr("sys.argv", ["tidydoc", "new-key"])
        assert cli.main() == 0
        assert MasterKeys.parse(capsys.readouterr().out.strip()).current == number


# ---- data from before this change ------------------------------------------------------------------------


def test_existing_documents_survive_the_upgrade_and_become_unreadable_on_disk(tmp_path, monkeypatch):
    database = tmp_path / "t.db"
    monkeypatch.setenv("TIDYDOC_DATABASE_URL", f"sqlite:///{database}")
    monkeypatch.setenv("TIDYDOC_STORAGE_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("TIDYDOC_MASTER_KEYS", OLD)
    get_settings.cache_clear()
    try:
        config = Config("alembic.ini")
        command.upgrade(config, "0001")
        db = sqlite3.connect(database)
        db.execute("INSERT INTO users VALUES ('u','a@example.com','A','x','user',1,'2026-01-01')")
        for number, report in enumerate([json.dumps({"warnings": [MARK]}), "null", None]):
            db.execute("INSERT INTO documents VALUES (?,'u',?,'.txt','Arial','{}','[]','[]','ready',1,NULL,?,"
                       "'2026-01-01','2099-01-01')", (str(number) * 32, MARK, report))  # fmt: skip
        db.commit()
        db.close()
        assert readable_places(tmp_path)
        command.upgrade(config, "head")
        assert readable_places(tmp_path) == []
        site = Site(tmp_path)
        with site.app.state.database.session() as session:
            jobs = session.query(DocumentJob).order_by(DocumentJob.id).all()
            assert [j.name for j in jobs] == [MARK] * 3 and not any(j.sealed for j in jobs)
            assert [j.report for j in jobs] == [{"warnings": [MARK]}, None, None]
        command.downgrade(config, "0001")
        db = sqlite3.connect(database)
        assert db.execute("SELECT name, report FROM documents ORDER BY id").fetchone() == (
            MARK, json.dumps({"warnings": [MARK]}))  # fmt: skip
        db.close()
    finally:
        get_settings.cache_clear()


# ---- working copies ----------------------------------------------------------------------------------------


def test_only_our_own_abandoned_working_copies_are_removed(tmp_path):
    for name in ("tidydoc-abcd1234", "tidydoc-wxyz5678", "tidydoc-my-own-notes", "other-abcd1234"):
        (tmp_path / name).mkdir()
        os.utime(tmp_path / name, (1, 1))
    os.utime(tmp_path / "tidydoc-wxyz5678")  # still in use
    assert remove_abandoned_workspaces(tmp_path) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["other-abcd1234", "tidydoc-my-own-notes",
                                                          "tidydoc-wxyz5678"]  # fmt: skip
