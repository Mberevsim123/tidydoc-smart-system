from __future__ import annotations

import logging

from redis import Redis
from redis.exceptions import RedisError
from rq import Queue
from rq.serializers import JSONSerializer

from .queue import Ticket

log = logging.getLogger("tidydoc.jobs")
QUEUE = "tidydoc"
TASK = "app.worker.run_ticket"


class RedisQueue:
    """Hands tickets to separate worker processes. If Redis is down, the database still knows about the job."""

    durable = True

    def __init__(self, redis: Redis, timeout: int) -> None:
        # JSON, not the default pickle: unpickling would let anyone who can write to Redis run code on a worker.
        self._queue = Queue(QUEUE, connection=redis, serializer=JSONSerializer)
        self._timeout = timeout

    def put(self, ticket: Ticket) -> None:
        try:
            self._queue.enqueue_call(
                TASK, args=(ticket.kind, ticket.job_id, ticket.revision), timeout=self._timeout, result_ttl=0,
                failure_ttl=3600, description=ticket.kind,
            )  # fmt: skip
        except RedisError as error:
            log.warning("job %s waits in the database: %s", ticket.job_id, type(error).__name__)

    def close(self) -> None:
        """Waiting tickets stay in Redis for the workers."""
