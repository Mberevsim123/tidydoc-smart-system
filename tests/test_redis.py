"""Shared limits, queue and cache. Each test run starts its own private Redis and never touches another one."""

import contextlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from redis import Redis

from app.accounts.models import User
from app.assembly import assemble
from app.core.cache import MemoryCache, RedisCache
from app.core.config import Settings, SettingsProblem
from app.core.crypto import TextCipher
from app.core.database import Base, now
from app.core.errors import TooManyRequests
from app.core.keys import MasterKeys
from app.core.rate_limit import MemoryRateLimiter, RedisRateLimiter
from app.core.redis_client import connect
from app.documents.cached_reading import CachedInterpreter
from app.documents.models import DocumentJob
from app.engine.pipeline import FormatResult, Report
from app.engine.renderer import Renderer, RenderError
from app.jobs import runner as runner_module
from app.jobs.models import Status
from app.jobs.queue import Ticket
from app.main import create_app
from app.spec.interpreter import RuleInterpreter

ROOT = Path(__file__).parent.parent
SERVER = shutil.which("redis-server", path=f"{os.environ['PATH']}:/usr/local/bin:/opt/homebrew/bin")
PASSWORD = "only-for-this-test-run"
KEY = MasterKeys.generate()
MARK = "Zainab-Marker-08039998877"
pytestmark = pytest.mark.skipif(
    not SERVER and not os.environ.get("CI"), reason="redis-server is not installed"
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RedisServer:
    def __init__(self, folder):
        self.port, self.folder, self.process = free_port(), folder, None
        self.url = f"redis://:{PASSWORD}@127.0.0.1:{self.port}/0"
        self.client = Redis.from_url(self.url)
        self.start()

    def start(self):
        self.process = subprocess.Popen(
            [SERVER, "--port", str(self.port), "--bind", "127.0.0.1", "--requirepass", PASSWORD, "--save", "",
             "--dir", str(self.folder)], stdout=subprocess.DEVNULL)  # fmt: skip
        for _ in range(200):
            with contextlib.suppress(Exception):
                if self.client.ping():
                    return
            time.sleep(0.05)
        raise AssertionError("redis did not start")

    def stop(self):
        self.process.kill()
        self.process.wait()

    def everything(self):
        """Every key and value Redis holds, as bytes."""
        found = b""
        for key in self.client.keys("*"):
            kind = self.client.type(key)
            read = {b"string": self.client.get, b"hash": self.client.hgetall, b"set": self.client.smembers,
                    b"list": lambda k: self.client.lrange(k, 0, -1), b"stream": self.client.xrange,
                    b"zset": lambda k: self.client.zrange(k, 0, -1, withscores=True)}[kind]  # fmt: skip
            value = read(key)
            found += key + repr(value).encode()
            for part in value.values() if isinstance(value, dict) else []:
                with contextlib.suppress(zlib.error):  # RQ compresses what it stores
                    found += zlib.decompress(part)
        return found


@pytest.fixture(scope="module")
def shared_redis(tmp_path_factory):
    server = RedisServer(tmp_path_factory.mktemp("redis"))
    yield server
    server.stop()


@pytest.fixture
def redis(shared_redis):
    if shared_redis.process.poll() is not None:
        shared_redis.start()
    shared_redis.client.flushall()
    return shared_redis


class FakeFormatter:
    def format(self, content, extension, spec):
        return FormatResult(b"docx", b"pdf", Report(pages=1))


class Site:
    """A web server with its queue in Redis. ``work`` plays the part of a worker."""

    def __init__(self, folder, url, **settings):
        self.settings = Settings(database_url=f"sqlite:///{folder}/t.db", storage_dir=folder / "files",
                                 master_keys=KEY, redis_url=url, _env_file=None, **settings)  # fmt: skip
        self.app = create_app(self.settings)
        self.documents = self.app.state.documents
        self.documents._formatter = FakeFormatter()
        self.jobs = self.app.state.jobs
        Base.metadata.create_all(self.app.state.database.engine)
        self.client = TestClient(self.app, headers={"X-Requested-With": "tidydoc"})

    def sign_up(self, email="a@example.com"):
        return self.client.post(
            "/api/auth/register", json={"email": email, "name": "A", "password": "mango river 9"}
        )

    def upload(self):
        return self.client.post("/api/documents", files={"file": (f"{MARK}.txt", MARK.encode())},
                                data={"instructions": "Arial 12"})  # fmt: skip

    def tickets(self):
        return [Ticket(*job.args) for job in self.jobs.queue._queue.jobs]

    def row(self, job_id):
        with self.app.state.database.session() as db:
            return db.get(DocumentJob, job_id)

    def change(self, job_id, **values):
        with self.app.state.database.session() as db:
            job = db.get(DocumentJob, job_id)
            for name, value in values.items():
                setattr(job, name, value)
            db.commit()


@pytest.fixture
def site(tmp_path, redis):
    site = Site(tmp_path, redis.url)
    assert site.sign_up().status_code == 201
    return site


# ---- rate limits -----------------------------------------------------------------------------------------


@pytest.fixture(params=["memory", "redis"])
def limiter(request, redis):
    return MemoryRateLimiter() if request.param == "memory" else RedisRateLimiter(redis.client, b"s" * 32)


def test_both_limiters_count_the_same_way(limiter):
    for _ in range(3):
        limiter.hit("a", 3, 1)
    with pytest.raises(TooManyRequests) as caught:
        limiter.hit("a", 3, 1)
    assert caught.value.headers["Retry-After"] in ("1", "2")
    limiter.hit("b", 3, 1)  # someone else
    time.sleep(1.1)
    limiter.hit("a", 1, 1)  # the window has moved on
    limiter.reset("a")
    limiter.hit("a", 1, 1)


def test_the_last_places_cannot_be_taken_twice(limiter):
    def attempt(_):
        try:
            limiter.hit("rush", 10, 60)
            return 1
        except TooManyRequests:
            return 0

    with ThreadPoolExecutor(16) as pool:
        assert sum(pool.map(attempt, range(100))) == 10


def test_counting_keys_expire_and_hide_who_is_counted(redis):
    RedisRateLimiter(redis.client, b"s" * 32).hit("login:1.2.3.4:amina@example.com", 5, 60)
    (key,) = redis.client.keys("*")
    assert 0 < redis.client.pttl(key) <= 60_000 and b"amina" not in key and b"1.2.3.4" not in key


def test_upload_limit_answers_429_with_retry_after(tmp_path, redis):
    site = Site(tmp_path, redis.url, uploads_per_hour=1)
    site.sign_up()
    assert site.upload().status_code == 202
    answer = site.upload()
    assert answer.status_code == 429 and int(answer.headers["retry-after"]) > 3000


# ---- jobs --------------------------------------------------------------------------------------------------


def test_a_job_goes_through_redis_without_private_data(site, redis):
    job_id = site.upload().json()["id"]
    (ticket,) = site.tickets()
    assert ticket == Ticket("document", job_id, 1) and site.row(job_id).status == Status.QUEUED
    held = redis.everything()
    assert job_id.encode() in held
    for private in (MARK, "a@example.com", "mango", "Arial", KEY[2:], site.client.cookies["tidydoc"]):
        assert private.encode() not in held, private
    site.jobs.run(ticket)
    assert site.row(job_id).status == Status.READY


def test_a_ticket_delivered_many_times_runs_once(site):
    job_id, runs = site.upload().json()["id"], []
    original = site.documents.work
    site.documents.work = lambda job: (runs.append(1), time.sleep(0.2), original(job))[2]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(site.jobs.run, site.tickets() * 6))
    assert len(runs) == 1 and site.row(job_id).status == Status.READY


def test_a_dead_workers_job_is_announced_again_but_a_living_ones_is_not(site, redis):
    job_id = site.upload().json()["id"]
    redis.client.flushall()
    site.change(job_id, status=Status.WORKING, attempts=1, attention_at=now() + timedelta(seconds=30))
    assert site.jobs.recover() == 0 and site.tickets() == []
    site.change(job_id, attention_at=now() - timedelta(seconds=1))
    assert site.jobs.recover() == 1 and site.jobs.recover() == 0
    site.jobs.run(site.tickets()[0])
    assert site.row(job_id).status == Status.READY


def test_a_restarting_server_leaves_the_workers_jobs_alone(site):
    job_id = site.upload().json()["id"]
    site.change(job_id, status=Status.WORKING, attempts=1, attention_at=now() + timedelta(seconds=30))
    site.jobs.resume()
    assert site.row(job_id).status == Status.WORKING and len(site.tickets()) == 1


def test_long_work_keeps_its_claim(site, monkeypatch):
    monkeypatch.setattr(runner_module, "LEASE", timedelta(seconds=0.8))
    job_id = site.upload().json()["id"]
    original, again = site.documents.work, []

    def slow(job):
        for _ in range(10):
            time.sleep(0.2)
            again.append(site.jobs.recover())
        return original(job)

    site.documents.work = slow
    site.jobs.run(site.tickets()[0])
    assert sum(again) == 0 and site.row(job_id).status == Status.READY


def test_a_worker_that_was_replaced_cannot_overwrite_the_result(site):
    job_id = site.upload().json()["id"]
    original = site.documents.work

    def replaced_meanwhile(job):
        site.change(job_id, attempts=2, error="the other worker was here")
        return original(job)

    site.documents.work = replaced_meanwhile
    site.jobs.run(site.tickets()[0])
    row = site.row(job_id)
    assert row.status == Status.WORKING and row.error == "the other worker was here"
    assert not (site.settings.storage_dir / job_id / "result.docx").exists()


def test_a_job_that_kills_every_worker_is_given_up(site):
    job_id = site.upload().json()["id"]
    site.change(job_id, attempts=3)
    site.jobs.run(site.tickets()[0])
    row = site.row(job_id)
    assert row.status == Status.FAILED and "smaller file" in row.error


# ---- when Redis is down ----------------------------------------------------------------------------------------


def test_without_redis_the_risky_doors_close_and_finished_work_stays_available(site, redis):
    done = site.upload().json()["id"]
    site.jobs.run(site.tickets()[0])
    redis.stop()
    for answer in (site.sign_up("b@example.com"), site.upload(),
                   site.client.post("/api/auth/login", json={"email": "a@example.com", "password": "x"})):  # fmt: skip
        assert answer.status_code == 503 and "try again shortly" in answer.json()["detail"]
        assert answer.headers["retry-after"] == "30"
    assert site.client.get("/api/documents").json()[0]["id"] == done
    assert site.client.get(f"/api/documents/{done}/download/docx").content == b"docx"
    assert site.client.get("/healthz").json() == {"status": "degraded"}


def test_a_job_accepted_just_as_redis_dies_is_not_lost(site, redis):
    with site.app.state.database.session() as db:
        owner = db.query(User).one().id
        redis.stop()
        job = site.documents.submit(db, owner, "n", ".txt", b"hello", "Arial 12")
    assert site.row(job.id).status == Status.QUEUED
    redis.start()
    site.change(job.id, attention_at=now())
    assert site.jobs.recover() == 1
    site.jobs.run(site.tickets()[0])
    assert site.row(job.id).status == Status.READY


# ---- cache ---------------------------------------------------------------------------------------------------------


def test_both_caches_keep_forget_and_expire(redis):
    texts = TextCipher(MasterKeys.parse(KEY))
    for cache in (MemoryCache(size=2), RedisCache(redis.client, texts)):
        cache.set("a", MARK, 1)
        assert cache.get("a") == MARK and cache.get("b") is None
        cache.delete("a")
        assert cache.get("a") is None
        cache.set("a", MARK, 1)
        assert MARK.encode() not in redis.everything()
        time.sleep(1.1)
        assert cache.get("a") is None
    small = MemoryCache(size=2)
    for name in "abc":
        small.set(name, name, 60)
    assert [small.get(n) for n in "abc"] == [None, "b", "c"]
    redis.stop()
    cache.set("a", "x", 1)
    cache.delete("a")
    assert cache.get("a") is None


def test_ai_answers_are_remembered_but_failures_are_not():
    rules, calls = RuleInterpreter(), []

    class Assisted:
        helpful = False

        def interpret(self, text, base=None):
            calls.append(text)
            reading = rules.interpret(text, base)
            return reading.model_copy(update={"not_understood": []}) if self.helpful else reading

    assisted = Assisted()
    reader = CachedInterpreter(rules, assisted, MemoryCache(), b"s" * 32)
    reader.interpret("Arial 12")
    assert not calls  # the rules were enough
    ask = "Arial 12, sparkle the gizmo"
    reader.interpret(ask)
    reader.interpret(ask)
    assert len(calls) == 2
    assisted.helpful = True
    first, second = reader.interpret(ask), reader.interpret(ask)
    assert len(calls) == 3 and first == second and not second.not_understood


# ---- settings -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "", "redis://redis:6379/0", "redis://:short@redis:6379", "redis://:a-long-enough-password@10.0.0.5:6379",
    "redis://:a-long-enough-password@cache.example.com:6379", "http://:a-long-enough-password@redis",
])  # fmt: skip
def test_production_refuses_missing_or_unsafe_redis(tmp_path, url):
    with pytest.raises(SettingsProblem) as caught:
        assemble(Settings(production=True, master_keys=KEY, redis_url=url, storage_dir=tmp_path / "f",
                          database_url=f"sqlite:///{tmp_path}/t.db", _env_file=None))  # fmt: skip
    assert "a-long-enough" not in str(caught.value)


@pytest.mark.parametrize("url", ["redis://:a-long-enough-password@redis:6379/0",
                                 "rediss://:a-long-enough-password@cache.example.com:6379"])  # fmt: skip
def test_production_accepts_safe_redis(url):
    assert connect(Settings(production=True, redis_url=url, _env_file=None)) is not None


# ---- LibreOffice never outlives its job ---------------------------------------------------------------------------------


def test_an_interrupted_renderer_stops_its_program(tmp_path):
    program = tmp_path / "soffice"
    program.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\nexec sleep 60\n")
    program.chmod(0o755)
    with pytest.raises(RenderError):
        Renderer(timeout=1, program=str(program)).to_pdf(b"x")

    pid = tmp_path / "pid"
    pid.unlink(missing_ok=True)
    renderer = Renderer(timeout=50, program=str(program))

    class OutOfTime(Exception):
        pass

    def interrupt(*_):
        if pid.exists() and pid.read_text().strip():  # only once the program really runs
            signal.setitimer(signal.ITIMER_REAL, 0)
            raise OutOfTime

    previous = signal.signal(signal.SIGALRM, interrupt)  # how RQ enforces its time limit
    signal.setitimer(signal.ITIMER_REAL, 0.1, 0.1)
    try:
        with pytest.raises(OutOfTime):
            renderer.to_pdf(b"x")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


# ---- real processes ------------------------------------------------------------------------------------------------------


@pytest.fixture
def town(tmp_path, redis):
    """Two real web servers and one real worker sharing a database, a folder and Redis."""
    environment = {**os.environ, "TIDYDOC_DATABASE_URL": f"sqlite:///{tmp_path}/t.db", "TIDYDOC_MASTER_KEYS": KEY,
                   "TIDYDOC_STORAGE_DIR": str(tmp_path / "files"), "TIDYDOC_REDIS_URL": redis.url,
                   "TIDYDOC_PRODUCTION": "false"}  # fmt: skip
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=environment, check=True
    )
    ports = [free_port(), free_port()]
    log = (tmp_path / "all.log").open("wb")
    commands = [["uvicorn", "app.main:create_app", "--factory", "--port", str(p)] for p in ports] + [
        ["app.worker"]
    ]
    running = [subprocess.Popen([sys.executable, "-m", *c], cwd=ROOT, env=environment, stdout=log, stderr=log)
               for c in commands]  # fmt: skip
    servers = [httpx.Client(base_url=f"http://127.0.0.1:{p}", timeout=30,
                            headers={"X-Requested-With": "tidydoc"}) for p in ports]  # fmt: skip
    try:
        for server in servers:
            for _ in range(300):
                with contextlib.suppress(httpx.HTTPError):
                    if server.get("/healthz").status_code == 200:
                        break
                time.sleep(0.1)
            else:
                raise AssertionError("server did not start")
        yield servers, environment, tmp_path
    finally:
        for process in running:
            process.terminate()
        for process in running:
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(20)
            process.kill()
        log.close()


def test_two_servers_and_a_worker_behave_as_one(town):
    (one, two), environment, folder = town
    account = {"email": "a@example.com", "name": "A", "password": "mango river 9"}
    assert one.post("/api/auth/register", json=account).status_code == 201
    two.cookies = one.cookies
    made = one.post("/api/documents", data={"instructions": "Arial 12", "text": f"# Title\n\n{MARK}"}).json()
    # Meanwhile, password guesses are spread over both servers.
    guess = {"email": "a@example.com", "password": "wrong"}
    answers = [
        server.post("/api/auth/login", json=guess).status_code for _ in range(4) for server in (one, two)
    ]
    assert answers == [401] * 6 + [429] * 2
    deadline = time.monotonic() + 150
    while (job := two.get(f"/api/documents/{made['id']}").json())["status"] in ("queued", "working"):
        assert time.monotonic() < deadline, (folder / "all.log").read_text()
        time.sleep(0.3)
    assert job["status"] == "ready", job
    assert two.get(f"/api/documents/{job['id']}/download/pdf").content[:4] == b"%PDF"
    check = subprocess.run([sys.executable, "-m", "app.worker", "--check"], cwd=ROOT, env=environment)
    assert check.returncode == 0
    for path in folder.rglob("*"):
        assert not path.is_file() or MARK.encode() not in path.read_bytes(), path


def test_the_worker_check_fails_when_no_worker_runs(tmp_path, redis):
    environment = {**os.environ, "TIDYDOC_REDIS_URL": redis.url, "TIDYDOC_PRODUCTION": "false"}
    command = [sys.executable, "-m", "app.worker", "--check"]
    assert subprocess.run(command, cwd=ROOT, env=environment).returncode == 1


def test_memory_limit_stops_a_greedy_job_on_linux():
    if sys.platform != "linux":
        pytest.skip("only Linux enforces memory limits")
    code = "from app.worker import limit_memory; limit_memory(512); bytearray(1024**3)"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode != 0 and "MemoryError" in done.stderr
