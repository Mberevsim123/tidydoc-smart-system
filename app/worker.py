"""Does the heavy work outside the web server:  python -m app.worker

Each job runs in a process of its own, with a time and a memory limit, so a bad file can only harm itself.
Start as many workers as the machine has room for. ``--check`` tells a health check whether this one is alive.
"""

from __future__ import annotations

import argparse
import logging
import resource
import socket
import sys

from rq import Worker
from rq.serializers import JSONSerializer
from rq.worker import SpawnWorker

from .assembly import assemble
from .core.config import Settings, SettingsProblem, get_settings
from .core.logs import describe
from .core.redis_client import connect
from .core.workspace import remove_abandoned_workspaces
from .jobs.queue import Ticket
from .jobs.redis_queue import QUEUE

log = logging.getLogger("tidydoc.worker")
SIGN_OF_LIFE_SECONDS = 90


class JobNotRecorded(Exception):
    """The database could not be reached. The job is announced again later."""


def run_ticket(kind: str, job_id: str, revision: int) -> None:
    settings = get_settings()
    remove_abandoned_workspaces()
    limit_memory(settings.job_memory_mb)
    try:
        assemble(settings).jobs.run(Ticket(kind, job_id, revision))
    except Exception as error:
        log.error("%s job %s: %s", kind, job_id, describe(error))
        # RQ keeps the error text in Redis, so it must not carry the original message.
        raise JobNotRecorded from None


def limit_memory(megabytes: int) -> None:
    try:
        _, most = resource.getrlimit(resource.RLIMIT_AS)
        resource.setrlimit(resource.RLIMIT_AS, (megabytes * 1024 * 1024, most))
    except (ValueError, OSError):
        log.debug("this system does not support memory limits (macOS)")


def work(settings: Settings) -> int:
    redis = connect(settings, patient=True)
    if redis is None:
        print(
            "Without TIDYDOC_REDIS_URL the web server does the work itself; no worker is needed.",
            file=sys.stderr,
        )
        return 1
    # Forking is not safe on macOS. Its replacement shows the Redis address to other users of the Mac, so it is
    # for development only.
    kind = SpawnWorker if sys.platform == "darwin" else Worker
    worker = kind([QUEUE], connection=redis, serializer=JSONSerializer, worker_ttl=SIGN_OF_LIFE_SECONDS,
                  log_job_description=False)  # fmt: skip
    worker.work(logging_level="WARNING")
    return 0


def is_alive(settings: Settings) -> bool:
    redis = connect(settings)
    return redis is not None and any(
        worker.hostname == socket.gethostname()
        for worker in Worker.all(connection=redis, serializer=JSONSerializer)
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="tidydoc-worker")
    parser.add_argument(
        "--check", action="store_true", help="exit with 0 if a worker is alive on this machine"
    )
    arguments = parser.parse_args()
    try:
        if arguments.check:
            return 0 if is_alive(get_settings()) else 1
        return work(get_settings())
    except SettingsProblem as problem:
        print(problem, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
