"""Sorts pasted text into the fields of a letter. It moves words; it never changes, adds or drops one.

The user sees the result in the form and can correct it. What does not clearly belong somewhere stays in the message.
"""

from __future__ import annotations

import re

from .template import LetterTemplate

_GREETING = re.compile(r"(?:dear|hello|hi|hey|my dear|dearest)\b.{0,80}", re.I)
_CLOSE = re.compile(
    r"(?:yours?(?: very)?(?: (?:faithfully|sincerely|truly|respectfully|ever|lovingly))?|(?:best|kind|warm|many)? ?regards"
    r"|sincerely(?: yours)?|respectfully(?: yours)?|with love|thank you|thanks)[,.]?", re.I)  # fmt: skip
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]{0,6}"
_DATE = re.compile(
    rf"(?:date ?: ?)?(?:(?:\w{{6,9}}, ?)?\d{{1,2}}(?:st|nd|rd|th)?,? (?:of )?{_MONTH},? \d{{4}}|{_MONTH} \d{{1,2}}(?:st|nd|rd|th)?,? \d{{4}}"
    r"|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2})\.?", re.I)  # fmt: skip
_LABELS = (
    ("date", re.compile(r"date ?:", re.I)), ("to", re.compile(r"to ?:", re.I)), ("from", re.compile(r"from ?:", re.I)),
    ("your_ref", re.compile(r"your ref(?:erence)?(?: no)?\.? ?:", re.I)),
    ("our_ref", re.compile(r"(?:our )?ref(?:erence)?(?: no)?\.? ?:", re.I)),
    ("copies", re.compile(r"(?:cc|copies to|copy to) ?:", re.I)),
    ("enclosures", re.compile(r"(?:encl?(?:osures?|osed)?\.?) ?:", re.I)),
    ("subject", re.compile(r"(?:re|subject|sub) ?:", re.I)),
)  # fmt: skip
_MEMO_TITLE = re.compile(r"(?:internal |office |inter-?office )?memo(?:randum)?", re.I)


def arrange(text: str, template: LetterTemplate) -> dict[str, str]:
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    sorter = _Sorter({f.key for f in template.fields})
    greeting = next(
        (i for i, line in enumerate(lines[:40]) if _GREETING.fullmatch(_plain(line)) and len(line) <= 90),
        None,
    )
    if "to" in sorter.known:
        sorter.memo(lines)
    elif greeting is None:
        sorter.body = lines
    else:
        sorter.top(lines[:greeting])
        sorter.put("salutation", [lines[greeting]])
        sorter.rest(lines[greeting + 1 :])
    return sorter.result()


def _plain(line: str) -> str:
    return line.strip("*_# ")


class _Sorter:
    def __init__(self, known: set[str]) -> None:
        self.known = known
        self.found: dict[str, list[str]] = {}
        self.homeless: list[str] = []  # clearly found, but this type of letter has no place for it
        self.body: list[str] = []

    def put(self, key: str, lines: list[str]) -> None:
        kept = [_plain(line) for line in lines if _plain(line)]
        if not kept:
            return
        key = "reference" if key == "our_ref" and "reference" in self.known else key
        if key in self.known:
            self.found.setdefault(key, []).extend(kept)
        else:
            self.homeless += kept

    def labelled(self, line: str) -> bool:
        plain = _plain(line)
        for key, label in _LABELS:
            if found := label.match(plain):
                self.put(key, [plain[found.end() :]])
                return True
        return False

    def top(self, lines: list[str]) -> None:
        """Before the greeting: the sender's address, the date, and who it goes to."""
        blocks: list[list[str]] = [[]]
        date_after: int | None = None
        for line in lines:
            if _DATE.fullmatch(_plain(line)):
                self.put("date", [re.sub(r"^date ?: ?", "", _plain(line), flags=re.I)])
                blocks.append([])
                date_after = len(blocks) - 1
            elif not line:
                blocks.append([])
            elif not self.labelled(line):
                blocks[-1].append(line)
        if date_after is not None:
            sender, recipient = blocks[:date_after], blocks[date_after:]
            if not any(sender) and sum(map(bool, recipient)) > 1:  # the date stands at the very top
                filled = [b for b in recipient if b]
                sender, recipient = filled[:1], filled[1:]
        else:
            filled = [b for b in blocks if b]
            to_somebody = len(filled) == 1 and re.match(
                r"(?:the|mr|mrs|miss|ms|dr|prof|chief|alhaji|messrs)\b", filled[0][0], re.I
            )
            sender, recipient = ([], filled) if to_somebody else (filled[:1], filled[1:])
        self.put("sender_address", [line for block in sender for line in block])
        self.put("recipient", [line for block in recipient for line in block])

    def rest(self, lines: list[str]) -> None:
        """After the greeting: perhaps a subject, the message, the closing words and the name."""
        start = next((i for i, line in enumerate(lines) if line), len(lines))
        if start < len(lines) and self._is_subject(lines[start]):
            if not self.labelled(lines[start]):
                self.put("subject", [lines[start]])
            start += 1
        closing = [i for i in range(start, len(lines)) if _CLOSE.fullmatch(_plain(lines[i]))]
        # Only near the end: "Thank you." may also stand in the middle of the message.
        near = [i for i in closing if sum(map(bool, lines[i + 1 :])) <= 8]
        formal = (i for i in near if _plain(lines[i]).lower().startswith("yours"))
        end = next(formal, near[0] if near else None)
        if end is None:
            self.body = lines[start:]
            return
        self.body = lines[start:end]
        self.put("close", [lines[end]])
        after = [line for line in lines[end + 1 :] if line and not self.labelled(line)]
        self.put("name", after[:1])
        self.put("contact" if "contact" in self.known else "position", after[1:])

    @staticmethod
    def _is_subject(line: str) -> bool:
        plain = _plain(line)
        if any(label.match(plain) for key, label in _LABELS if key == "subject"):
            return True
        return (
            len(plain) <= 150
            and any(c.isalpha() for c in plain)
            and (plain.isupper() or line.startswith("**") and line.endswith("**"))
        )

    def memo(self, lines: list[str]) -> None:
        start = 0
        for start, line in enumerate(lines):  # noqa: B007 - its last value is used below
            if line and not _MEMO_TITLE.fullmatch(_plain(line)) and not self.labelled(line):
                break
        else:
            start = len(lines)
        self.body = lines[start:]

    def result(self) -> dict[str, str]:
        fields = {key: "\n".join(lines) for key, lines in self.found.items()}
        message = "\n".join(self.body).strip("\n")
        if self.homeless:
            message = "\n".join(self.homeless) + "\n\n" + message
        return fields | ({"body": message.strip("\n")} if message.strip() else {})
