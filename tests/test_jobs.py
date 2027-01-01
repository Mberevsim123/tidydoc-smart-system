"""The shared job system, proved with a made-up second feature that knows nothing about documents."""

import ast
import logging
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Mapped

from app.accounts.models import User
from app.core.config import Settings
from app.core.crypto import FileCipher, TextCipher
from app.core.database import Base, Database, now
from app.core.errors import Conflict, NotFound, TooManyRequests
from app.core.keys import MasterKeys
from app.core.logs import describe
from app.jobs.models import JobRecord, Status
from app.jobs.queue import ThreadQueue
from app.jobs.runner import JobRunner
from app.jobs.service import JobLimits, JobResult, JobService, Wording
from app.jobs.storage import FileStorage
from app.main import create_app

SECRET = "Amina 08031234567"  # noqa: S105 - made-up customer data that must never reach a log


class ShoutJob(JobRecord):
    __tablename__ = "test_shouts"
    length: Mapped[int | None]


class ShoutService(JobService[ShoutJob]):
    """Turns text into capitals."""

    kind = "shout"
    model = ShoutJob
    wording = Wording(missing="No such shout.", busy="Still shouting.", too_many="Too many shouts.",
                      failed="Could not shout.")  # fmt: skip
    explained = {ZeroDivisionError: "Nothing can be divided by zero."}

    def __init__(self, runner, limits):
        super().__init__(runner, limits)
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()
        self.error = None

    def submit(self, db, user_id, content):
        self.check_quota(db, user_id)
        return self.accept(db, ShoutJob(user_id=user_id, name="shout"), content)

    def original_name(self, job):
        return "source.txt"

    def work(self, job):
        self.started.set()
        assert self.gate.wait(10)
        if self.error:
            raise self.error
        loud = self.read(job, "source.txt").upper()
        return JobResult(files={"result.txt": loud}, values={"length": len(loud)})


class Bench:
    def __init__(self, folder):
        keys = MasterKeys.parse(MasterKeys.generate())
        self.database = Database(f"sqlite:///{folder}/jobs.db", TextCipher(keys))
        Base.metadata.create_all(self.database.engine)
        self.files = FileStorage(folder / "files", FileCipher(keys))
        self.runner = JobRunner(self.database, self.files, lambda run: ThreadQueue(run, 1), active_limit=2)
        self.shouts = ShoutService(self.runner, JobLimits(keep_hours=24, daily=4))
        with self.database.session() as db:
            people = [User(email=f"{n}@example.com", name=n, password_hash="x") for n in ("ada", "bola")]
            db.add_all(people)
            db.commit()
            self.ada, self.bola = (p.id for p in people)

    def finish(self):
        self.runner.queue._pool.submit(int).result(20)  # one worker, so everything before this is done


@pytest.fixture
def bench(tmp_path):
    bench = Bench(tmp_path)
    yield bench
    bench.shouts.gate.set()
    bench.runner.close()


def test_a_second_feature_uses_the_same_job_system(bench):
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        assert job.status == Status.QUEUED and job.revision == 1
        bench.finish()
        db.refresh(job)
        assert (job.status, job.length, job.error) == (Status.READY, 5, None)
        assert bench.shouts.result(db, bench.ada, job.id, "result.txt")[1] == b"HELLO"


def test_ownership_holds_for_every_feature(bench):
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        bench.finish()
        assert bench.shouts.list(db, bench.bola) == []
        for call in (bench.shouts.get, bench.shouts.delete,
                     lambda *a: bench.shouts.result(*a, "result.txt")):  # fmt: skip
            with pytest.raises(NotFound, match="No such shout"):
                call(db, bench.bola, job.id)
        assert bench.shouts.get(db, bench.ada, job.id)


def test_a_result_is_not_handed_out_early_and_a_busy_job_cannot_restart(bench):
    bench.shouts.gate.clear()
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        with pytest.raises(Conflict):
            bench.shouts.result(db, bench.ada, job.id, "result.txt")
        with pytest.raises(Conflict, match="Still shouting"):
            bench.shouts.restart(db, job, {})


def test_restart_runs_again_as_a_new_revision(bench):
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        bench.finish()
        db.refresh(job)
        job = bench.shouts.restart(db, job, {"name": "again"})
        bench.finish()
        db.refresh(job)
        assert (job.revision, job.name, job.status) == (2, "again", Status.READY)


def test_limits_on_active_and_daily_jobs(bench):
    bench.shouts.gate.clear()
    with bench.database.session() as db:
        for _ in range(2):
            bench.shouts.submit(db, bench.ada, b"x")
        with pytest.raises(TooManyRequests, match="Too many shouts"):
            bench.shouts.submit(db, bench.ada, b"x")
        bench.shouts.submit(db, bench.bola, b"x")  # other people are not affected
        bench.shouts.gate.set()
        bench.finish()
        for _ in range(2):
            bench.shouts.submit(db, bench.ada, b"x")
            bench.finish()
        with pytest.raises(TooManyRequests, match="today"):
            bench.shouts.submit(db, bench.ada, b"x")


def test_expired_jobs_are_hidden_then_removed_with_their_files(bench):
    with bench.database.session() as db:
        old, fresh = (bench.shouts.submit(db, bench.ada, b"x") for _ in range(2))
        bench.finish()
        db.refresh(old)
        old.expires_at = now() - timedelta(seconds=1)
        db.commit()
        with pytest.raises(NotFound):
            bench.shouts.get(db, bench.ada, old.id)
    assert bench.runner.purge_expired() == 1
    assert [p.name for p in (bench.files.root).iterdir()] == [fresh.id]


def test_deleting_an_owner_covers_every_feature_but_nobody_else(bench):
    with bench.database.session() as db:
        bench.shouts.submit(db, bench.ada, b"x")
        kept = bench.shouts.submit(db, bench.bola, b"x")
        bench.finish()
        bench.runner.delete_all_for(db, bench.ada)
        db.commit()
        assert db.query(ShoutJob).one().id == kept.id
    assert [p.name for p in bench.files.root.iterdir()] == [kept.id]


def test_a_job_deleted_while_it_runs_leaves_nothing_behind(bench):
    bench.shouts.gate.clear()
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        assert bench.shouts.started.wait(10)
        bench.shouts.delete(db, bench.ada, job.id)
    bench.shouts.gate.set()
    bench.finish()
    assert list(bench.files.root.iterdir()) == []


def test_interrupted_jobs_resume(bench):
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        bench.finish()
        db.refresh(job)
        job.status = Status.WORKING
        db.commit()
        bench.runner.resume()
        bench.finish()
        db.refresh(job)
        assert job.status == Status.READY


@pytest.mark.parametrize(("error", "shown"), [
    (ZeroDivisionError(SECRET), "Nothing can be divided by zero."), (ValueError(SECRET), "Could not shout."),
])  # fmt: skip
def test_failures_are_explained_without_leaking_data(bench, caplog, error, shown):
    bench.shouts.error = error
    with bench.database.session() as db:
        job = bench.shouts.submit(db, bench.ada, b"hello")
        bench.finish()
        db.refresh(job)
        assert (job.status, job.error) == (Status.FAILED, shown)
    written = caplog.text
    assert type(error).__name__ in written and "test_jobs.py" in written  # still useful for finding the fault
    assert SECRET not in written


# ---- nothing private in the logs -------------------------------------------------------------------


def test_error_descriptions_name_every_cause_but_no_values():
    try:
        try:
            int(SECRET)
        except ValueError as error:
            raise KeyError(SECRET) from error
    except KeyError as error:
        said = describe(error)
    assert "KeyError" in said and "ValueError" in said and SECRET not in said


def test_database_errors_do_not_repeat_the_values(bench):
    with bench.database.session() as db, pytest.raises(Exception) as caught:
        db.execute(text("INSERT INTO nowhere VALUES (:v)"), {"v": SECRET})
    assert SECRET not in str(caught.value)


def test_an_unexpected_error_is_logged_and_answered_safely(tmp_path, caplog):
    app = create_app(Settings(database_url=f"sqlite:///{tmp_path}/t.db", storage_dir=tmp_path / "f",
                              _env_file=None))  # fmt: skip

    @app.get("/broken")
    def broken():
        raise ValueError(SECRET)

    # An exception that escapes the app would be printed in full by the web server; the client would raise it here.
    answer = TestClient(app).get("/broken")
    assert answer.status_code == 500 and "on our side" in answer.json()["detail"]
    assert answer.headers["x-content-type-options"] == "nosniff"
    with caplog.at_level(logging.DEBUG):
        assert SECRET not in caplog.text and "ValueError" in caplog.text


# ---- structure ---------------------------------------------------------------------------------------


APP = Path(__file__).parent.parent / "app"


def imports_of(package):
    for path in (APP / package).rglob("*.py"):
        depth = len(path.relative_to(APP).parts)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                yield from (name.name for name in node.names)
            elif isinstance(node, ast.ImportFrom):
                inside = node.level == depth  # "..x" from app/<package>/file.py means app/x
                yield f"app.{node.module}" if inside else "" if node.level else node.module


@pytest.mark.parametrize(("package", "forbidden"), [
    ("spec", ("fastapi", "sqlalchemy", "app.core", "app.jobs", "app.documents", "app.engine")),
    ("engine", ("fastapi", "sqlalchemy", "app.core", "app.jobs", "app.documents", "app.accounts")),
    ("data/engine", ("fastapi", "sqlalchemy", "app.core", "app.jobs", "app.documents", "app.accounts", "app.spec")),
    ("letters/engine", ("fastapi", "sqlalchemy", "app.core", "app.jobs", "app.documents", "app.accounts", "app.engine", "app.data")),
    ("jobs", ("fastapi", "app.letters", "app.documents", "app.engine", "app.spec", "app.accounts")),
    ("core", ("app.jobs", "app.documents", "app.accounts", "app.engine")),
])  # fmt: skip
def test_dependencies_point_one_way(package, forbidden):
    used = set(imports_of(package))
    assert used and not [name for name in used if name.startswith(forbidden)]
