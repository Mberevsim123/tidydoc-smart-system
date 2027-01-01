"""Errors that are safe to show to a user. Everything else becomes a generic message."""


class AppError(Exception):
    status = 400

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.headers = {"Retry-After": str(retry_after)} if retry_after else {}


class NotSignedIn(AppError):
    status = 401


class NotAllowed(AppError):
    status = 403


class NotFound(AppError):
    status = 404


class Conflict(AppError):
    status = 409


class TooLarge(AppError):
    status = 413


class Refused(AppError):
    """Something stored here was changed, swapped or damaged. We would rather hand over nothing."""

    status = 500

    def __init__(self) -> None:
        super().__init__(
            "This file did not pass our safety check, so we stopped. Please delete it and upload it again."
        )


class TooManyRequests(AppError):
    status = 429

    def __init__(self, message: str, retry_after: int = 60) -> None:
        super().__init__(message, retry_after)


class TryAgainShortly(AppError):
    """A part we depend on is down, and going on without it would not be safe."""

    status = 503

    def __init__(self) -> None:
        super().__init__("This is not available for a moment. Please try again shortly.", 30)
