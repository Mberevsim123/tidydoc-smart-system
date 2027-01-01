import csv
import io
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core.audit import AuditEvent
from app.core.config import Settings
from app.core.database import Base
from app.data.models import CleaningJob
from app.main import create_app

from .messy import csv_bytes, customers, workbook
from .test_api import sign_up
from .test_data_cleaning import to_csv
from .test_data_profiles import BANK, statement

LIST = csv_bytes("Customer ID,Full Name,Phone,Email,State", "C-1, Amina Bello ,08031234567,a@gmial.com,Lagos",
                 "C-2,Bola Ade,+2348051234567,b@gmial.com,lagos", "C-3,Musa Eze,0803,c@x.com,Lagos",
                 "C-4,Ngozi Obi,08061234567,,Kano")  # fmt: skip


@pytest.fixture
def app(tmp_path):
    app = create_app(Settings(database_url=f"sqlite:///{tmp_path}/t.db", storage_dir=tmp_path / "files",
                              max_upload_mb=2, checks_per_hour=8, _env_file=None))  # fmt: skip
    Base.metadata.create_all(app.state.database.engine)
    return app


@pytest.fixture
def client(app):
    with TestClient(app, headers={"X-Requested-With": "tidydoc"}) as c:
        sign_up(c)
        yield c


def upload(client, content=LIST, name="customers.csv"):
    return client.post("/api/cleanings", files={"file": (name, content)})


def finish(client, job_id):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = client.get(f"/api/cleanings/{job_id}").json()
        if job["status"] in ("ready", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("did not finish")


def cleaned(client, content=LIST, name="customers.csv"):
    created = upload(client, content, name)
    assert created.status_code == 202, created.text
    return finish(client, created.json()["id"])


def send(client, job, where, **body):
    r = client.post(f"/api/cleanings/{job['id']}/{where}", json={"revision": job["revision"], **body})
    assert r.status_code == 202, r.text
    return finish(client, job["id"])


def rows_of(client, job, what="csv"):
    content = client.get(f"/api/cleanings/{job['id']}/download/{what}").content
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"), newline="")))


def test_the_whole_journey(client, app):
    job = cleaned(client)
    first = job["summary"]
    assert job["status"] == "ready" and first["profile"] == "customers", job
    assert first["after"]["overall"] > first["before"]["overall"] and first["rows"] == 4
    (slip,) = first["suggested"]
    assert slip["count"] == 2 and slip["samples"]["new"] == ["a@gmail.com", "b@gmail.com"]
    url = f"/api/cleanings/{job['id']}"
    page = client.get(f"{url}/items", params={"list": "suggested", "key": slip["key"]}).json()
    assert page["total"] == 2 and [i["file_rows"] for i in page["items"]] == [2, 3]
    assert page["items"][0]["label"].startswith("C-1")
    phone = next(u for u in first["unknown"] if u["name"] == "Phone")
    job = send(client, job, "check", decisions=[
        {"action": "accept", "key": slip["key"], "rows": [0]}, {"action": "decline", "key": slip["key"]},
        {"action": "write", "rows": phone["samples"]["rows"], "column": phone["column"], "value": "08071234567"},
    ])  # fmt: skip
    second = job["summary"]
    assert (
        second["suggested"] == [] and second["after"]["overall"] > first["after"]["overall"] == first["best"]
    )
    assert second["best"] == second["after"]["overall"] and second["missed"] == 0
    data = rows_of(client, job)
    assert [r[3] for r in data[1:]] == ["a@gmail.com", "b@gmial.com", "c@x.com", ""] and data[3][
        2
    ] == "08071234567"
    assert {r[5] for r in rows_of(client, job, "changes")[1:]} == {
        "Automatic",
        "Approved by you",
        "Typed by you",
    }
    assert [r[3] for r in rows_of(client, job, "open")[1:]] == ["Missing"]
    book = load_workbook(io.BytesIO(client.get(f"{url}/download/xlsx").content))
    assert book["Clean data"]["B2"].value == "Amina Bello"

    spaces = next(g for g in second["fixed"] if "spaces" in g["title"])
    job = send(client, job, "check", decisions=[{"action": "undo", "group": int(spaces["key"])}])
    assert rows_of(client, job)[1][1] == " Amina Bello "
    with app.state.database.session() as db:
        events = [(e.action, e.counts) for e in db.query(AuditEvent).order_by(AuditEvent.id)]
    assert [a for a, _ in events[:3]] == ["uploaded", "ready", "decided"] and "downloaded" in [
        a for a, _ in events
    ]
    assert events[2][1] == {"accept": 1, "decline": 1, "write": 1, "undo": 0}
    folder = app.state.cleanings.files.root / job["id"]
    assert folder.exists() and client.delete(url).status_code == 204
    assert not folder.exists() and client.get(url).status_code == 404


def test_nobody_else_can_reach_it(client):
    job = cleaned(client)
    url = f"/api/cleanings/{job['id']}"
    sign_up(client, "stranger@example.com")
    body = {"revision": 1}
    assert client.get("/api/cleanings").json() == []
    for r in (client.get(url), client.get(f"{url}/items", params={"list": "fixed", "key": "1"}), client.delete(url),
              client.post(f"{url}/check", json=body), client.post(f"{url}/settings", json=body),
              client.post(f"{url}/training", json=body),
              *(client.get(f"{url}/download/{w}") for w in ("xlsx", "csv", "changes", "open", "training"))):  # fmt: skip
        assert r.status_code == 404
    client.cookies.clear()
    assert client.get(url).status_code == 401 and upload(client).status_code == 401


def test_several_sheets_have_to_be_chosen_from(client):
    def more(book, _):
        book.create_sheet("May").append(["Town", "Qty"])
        book["May"].append(["Jos ", 5])
        hidden = book.create_sheet("Secret")
        hidden.sheet_state = "hidden"
        hidden.append(["x"])

    job = cleaned(client, workbook(["Name"], ["Amina"], ["Bola"], title="April", change=more), "book.xlsx")
    assert job["status"] == "ready" and job["summary"] == {"sheets": ["April", "May"], "choose_sheet": True}
    assert client.get(f"/api/cleanings/{job['id']}/download/csv").status_code == 409
    job = send(client, job, "settings", sheet="May")
    assert rows_of(client, job) == [["Town", "Qty"], ["Jos", "5"]]
    job = send(client, job, "settings", sheet="Nowhere")
    assert job["status"] == "failed" and "not in the workbook" in job["error"]
    assert send(client, job, "settings", sheet="April")["summary"]["rows"] == 2


def test_settings(client):
    job = cleaned(client)
    score = job["summary"]["after"]["overall"]
    email = next(c["id"] for c in job["summary"]["columns"] if c["name"] == "Email")
    job = send(client, job, "settings", optional=[email])
    assert job["summary"]["after"]["overall"] > score
    job = send(client, job, "settings", optional=[])
    assert job["summary"]["after"]["overall"] == score
    job = send(client, job, "settings", profile="products")
    assert job["summary"]["profile"] == "products" and job["summary"]["suggested_profile"] == "customers"
    job = send(client, job, "settings", has_header=False)
    assert job["summary"]["rows"] == 5
    bad = client.post(
        f"/api/cleanings/{job['id']}/settings", json={"revision": job["revision"], "profile": "nope"}
    )
    assert bad.status_code == 400


def test_bank_files_stay_locked_and_masked(client):
    rows = statement()
    rows[5][5] = "1"
    job = cleaned(client, to_csv(BANK, rows), "bank.csv")
    summary = job["summary"]
    assert (
        summary["profile"] == "bank"
        and summary["suggested"] == []
        and [u["count"] for u in summary["unknown"]] == [1]
    )
    assert "0123456789" not in json.dumps(job) and "6789" in json.dumps(summary["unknown"])
    url = f"/api/cleanings/{job['id']}"
    write = {"action": "write", "rows": [5], "column": "c5", "value": "9"}
    r = client.post(f"{url}/check", json={"revision": job["revision"], "decisions": [write]})
    assert r.status_code == 400 and "source" in r.json()["detail"]
    assert rows_of(client, job)[1:] == rows  # the download holds the real numbers
    page = client.get(f"{url}/items", params={"list": "unknown", "key": summary["unknown"][0]["key"]}).text
    assert "0123456789" not in page


def test_cards_with_security_codes_are_not_kept(client, app):
    def more(book, _):
        hidden = book.create_sheet("Old")
        hidden.sheet_state = "hidden"
        hidden.append(["Card Number", "CVV"])
        hidden.append(["4111 1111 1111 1111", "123"])

    content = csv_bytes("Name,Card Number,CVV", "Amina,4111111111111111,123", "Bola,4111111111111111,456")
    for name, file in (("a.csv", content), ("b.xlsx", workbook(["Name"], ["Amina"], ["Bola"], change=more))):
        job = cleaned(client, file, name)
        assert job["status"] == "failed" and "security codes" in job["error"]
        assert not (app.state.cleanings.files.root / job["id"]).exists()
        again = client.post(f"/api/cleanings/{job['id']}/check", json={"revision": job["revision"]})
        assert again.status_code == 409 and "upload it again" in again.json()["detail"]


def test_ai_training(client):
    job = cleaned(client)
    url = f"/api/cleanings/{job['id']}"
    assert client.get(f"{url}/download/training").status_code == 404
    personal = [c["id"] for c in job["summary"]["columns"] if c["personal"]]
    state = next(c["id"] for c in job["summary"]["columns"] if c["name"] == "State")
    assert len(personal) == 3
    job = send(client, job, "training", leave_out=personal, target=state)
    assert job["training"]["target"]["classes"] == [["Lagos", 3], ["Kano", 1]] and job["summary"]["rows"] == 4
    package = zipfile.ZipFile(io.BytesIO(client.get(f"{url}/download/training").content))
    assert package.namelist() == ["data.csv", "report.txt"]
    assert package.read("data.csv").decode("utf-8-sig").splitlines()[0] == '"customer_id","state"'
    job = send(client, job, "check")
    assert job["training"] is None and client.get(f"{url}/download/training").status_code == 404
    everything = [c["id"] for c in job["summary"]["columns"]]
    for body in ({"leave_out": everything}, {"leave_out": [state], "target": state}):
        assert client.post(f"{url}/training", json={"revision": job["revision"], **body}).status_code == 400


def test_old_pages_and_bad_requests_are_refused(client):
    job = cleaned(client)
    url = f"/api/cleanings/{job['id']}"
    assert client.post(f"{url}/check", json={"revision": 9}).status_code == 409
    for decision in ({"action": "accept"}, {"action": "write", "rows": [1, 2], "column": "c1", "value": "x"},
                     {"action": "undo"}, {"action": "explode", "key": "x"}, {"action": "write", "rows": [1], "column": "id"},
                     {"action": "write", "rows": [1], "column": "c1", "value": "x" * 2001}):  # fmt: skip
        assert client.post(f"{url}/check", json={"revision": 1, "decisions": [decision]}).status_code == 422
    for name, content in (("a.xls", b"x"), ("a.pdf", b"x"), ("a.csv", b""), ("a.xlsx", b"not a zip")):
        assert upload(client, content, name).status_code == 400


def test_checking_again_has_its_own_limit(client):
    job = cleaned(client)
    url = f"/api/cleanings/{job['id']}/check"
    codes = [client.post(url, json={"revision": 999}).status_code for _ in range(9)]
    assert codes == [409] * 8 + [429]


def test_nothing_readable_is_stored_or_logged(client, app, caplog, tmp_path):
    job = cleaned(client)
    send(
        client,
        job,
        "check",
        decisions=[{"action": "write", "rows": [2], "column": "c1", "value": "Typed Secretname"}],
    )
    client.portal.call(lambda: None)
    with app.state.database.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    stored = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    for secret in ("Amina", "Secretname", "gmial", "08031234567", "Lagos", "Full Name", "customers"):
        assert secret.encode() not in stored and secret not in caplog.text


def test_a_run_repeated_after_a_crash_does_not_decide_twice(client, app):
    job = cleaned(client)
    service = app.state.cleanings
    key = job["summary"]["suggested"][0]["key"]
    job = send(client, job, "check", decisions=[{"action": "accept", "key": key}])
    with app.state.database.session() as db:
        stored = db.get(CleaningJob, job["id"])
        stored.decisions = [
            {"action": "undo", "key": "", "rows": None, "column": "", "value": "", "group": 1}
        ]
        before = json.loads(service.read(stored, "state.json"))["session"]
        result = service.work(stored)
    assert json.loads(result.files["state.json"])["session"] == before


def test_a_bigger_messy_file(client):
    header, *rows = customers(300, 4)
    job = cleaned(client, to_csv(header, rows))
    decisions = [{"action": "accept", "key": s["key"]} for s in job["summary"]["suggested"]]
    job = send(client, job, "check", decisions=decisions)
    assert job["summary"]["suggested"] == [] and job["summary"]["missed"] == 0
    assert len(rows_of(client, job)) == job["summary"]["rows_now"] + 1
