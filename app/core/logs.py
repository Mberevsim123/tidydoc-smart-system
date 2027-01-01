"""Describes errors for the log without repeating anything a user wrote.

Error messages often quote the value that caused them ("could not convert 'Amina 0803...'"), so only the kind of
error and the place in the code are kept.
"""

import traceback

FRAMES = 6


def describe(error: BaseException | None) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        frames = traceback.extract_tb(error.__traceback__)[-FRAMES:]
        places = " > ".join(f"{frame.filename}:{frame.lineno} {frame.name}" for frame in frames)
        parts.append(f"{type(error).__name__} at [{places}]")
        error = error.__cause__ or error.__context__
    return ", caused by ".join(parts)
