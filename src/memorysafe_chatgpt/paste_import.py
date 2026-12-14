"""Bring the memory another assistant already holds into MemorySafe.

A new store is empty, and the person already told another assistant who they are. The other
assistants cannot hand their memory over as a file, but each will list it when asked. So the
move is two steps a person can do in a minute: paste PROMPT into the other assistant, then
give its answer to parse(). parse() turns that answer into the same shape `memorysafe export`
writes, so everything after it is the import that already exists: every line goes through
remember(), duplicates merge, contradictions are decided or flagged, and the result says how
many of each happened.

What is different from importing MemorySafe's own file is who wrote the text. An export was
governed when it was saved. A pasted list was not: another assistant chose it, and it holds
whatever that assistant kept, card numbers and health details included. So every line passes
capture_policy.classify, the same test automatic capture uses, and a refused line is counted
by the shape that refused it and left out. Only the shape's name is kept, never the line: a
report of what was held back must not be a second copy of it. To keep such a fact anyway the
person saves it themselves, which is the rule everywhere else in MemorySafe.

Nothing here reads the other assistant, calls a model or touches the network. It reads text
the person pasted.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from . import capture_policy, transfer

# The sources a person can name. The name travels in each memory's `source` so the history
# says where a memory came from; anything else is recorded as "other".
SOURCES = ("chatgpt", "claude", "gemini", "copilot", "other")

# One fact per line and a fixed label set, because a line is the only unit this parser can
# trust: prose would need a model to split, and there is none on this path.
PROMPT = """\
I'm moving what you remember about me to another tool. List every fact, preference, \
instruction and ongoing project you have stored about me, from your memory and from what you \
have learned in our past conversations.

Format the answer as one code block and nothing else:
- one fact per line, a full sentence that makes sense on its own, about me in the third \
person ("The user ...")
- start each line with one label in square brackets: [preference], [personal], [project], \
[decision], [task] or [other]
- if you know when you learned it, add the date after the label as (YYYY-MM-DD)
- keep my own wording where you have it; do not summarise several facts into one line
- leave out passwords, keys, card or ID numbers, phone numbers, addresses and health details

Example line:
[preference] (2026-03-14) The user prefers short answers with the conclusion first.
"""

# A pasted answer far past this is not one person's memory list.
MAX_LINES = 2_000
# One fact, one line. Longer than this is a paragraph the other assistant did not split.
MAX_LINE_LENGTH = 2_000
# "Vegetarian." is a fact; "ok" is not. Two words is the shortest line worth a memory.
MIN_WORDS = 2

_FENCE = re.compile(r"^\s*(```|~~~)")
_BULLET = re.compile(r"^\s*(?:[-*•–—]|\d{1,4}[.)])\s+")
_LABEL = re.compile(r"^\[\s*([A-Za-z_ ]{3,20})\s*\]\s*[:\-]?\s*")
_DATE = re.compile(r"^[\[(]\s*(\d{4}-\d{2}-\d{2})\s*[\])]\s*[:\-]?\s*")
_HEADING = re.compile(r"^\s*#{1,6}\s")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
# Labels another assistant is likely to write for one of ours.
_LABELS = {
    "preference": "preference", "preferences": "preference", "instruction": "preference",
    "instructions": "preference", "style": "preference",
    "personal": "personal", "profile": "personal", "about": "personal", "identity": "personal",
    "project": "project", "projects": "project", "work": "project",
    "decision": "decision", "decisions": "decision",
    "task": "task", "tasks": "task", "todo": "task",
    "other": "other", "fact": "other", "facts": "other", "context": "other",
}


def _stamp(day: str) -> str | None:
    """Midday UTC on a real past date, so the date reads the same in every time zone."""

    try:
        parsed = datetime.strptime(day, "%Y-%m-%d").replace(hour=12, tzinfo=timezone.utc)
    except ValueError:
        return None
    return parsed.isoformat(timespec="seconds") if parsed <= datetime.now(timezone.utc) else None


def _source(name: str | None) -> str:
    cleaned = (name or "").strip().lower()
    return cleaned if cleaned in SOURCES else "other"


def parse(text: str, source: str | None = None) -> dict[str, Any]:
    """The memories in a pasted list, and counts of what was left out and why.

    Returns `memories` (dicts in the export format's shape), `held_back` (refused shape ->
    how many lines, never the lines), `skipped` (reason -> how many: "duplicate", "too_long",
    "too_short") and `truncated` (true when the paste ran past MAX_LINES and the rest was
    not read). Raises ValueError when the text holds no line that could be a memory.
    """

    if not isinstance(text, str) or "\x00" in text:
        raise ValueError("The pasted text is not plain text.")
    origin = "import:" + _source(source)
    memories: list[dict[str, Any]] = []
    held_back: dict[str, int] = {}
    skipped = {"duplicate": 0, "too_long": 0, "too_short": 0}
    seen: set[str] = set()
    truncated = False
    read = 0
    for raw in text.splitlines():
        if _FENCE.match(raw) or _HEADING.match(raw):
            continue
        line = _BULLET.sub("", raw.strip(), count=1).strip()
        if not line:
            continue
        category = "other"
        label = _LABEL.match(line)
        if label:
            known = _LABELS.get(label.group(1).strip().lower())
            if known:
                category = known
                line = line[label.end():]
        created = None
        dated = _DATE.match(line)
        if dated:
            created = _stamp(dated.group(1))
            line = line[dated.end():]
        line = line.strip().strip('"“”').strip()
        # A line that ends in a colon introduces the lines under it; it is not a fact.
        if not line or line.endswith(":"):
            continue
        read += 1
        if read > MAX_LINES:
            truncated = True
            break
        if len(_WORD.findall(line)) < MIN_WORDS:
            skipped["too_short"] += 1
            continue
        if len(line) > MAX_LINE_LENGTH:
            skipped["too_long"] += 1
            continue
        key = " ".join(line.lower().split())
        if key in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(key)
        shape = capture_policy.classify(line)
        if shape:
            held_back[shape] = held_back.get(shape, 0) + 1
            continue
        memory: dict[str, Any] = {"content": line, "category": category, "protected": False, "source": origin}
        if created:
            memory["created_at"] = created
            memory["updated_at"] = created
        memories.append(memory)
    if not memories and not held_back:
        raise ValueError(
            "No memories were found in the pasted text. Paste the other assistant's whole answer: "
            "one fact per line."
        )
    return {"memories": memories, "held_back": held_back, "skipped": skipped, "truncated": truncated}


def as_export(memories: list[dict[str, Any]]) -> dict[str, Any]:
    """The parsed memories as an export file's content, for anything that takes that file."""

    from . import bootstrap_catalog

    return {
        "format": transfer.FORMAT,
        "format_version": transfer.FORMAT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "exported_by": f"MemorySafe {bootstrap_catalog.VERSION} (pasted list)",
        "memories": memories,
    }


def held_back_lines(held_back: dict[str, int]) -> list[str]:
    """One sentence per refused shape, with its count. The shape's name is all there is to
    say: the policy's own reasons speak of automatic capture, which this is not."""

    lines = []
    for shape in sorted(held_back):
        count = held_back[shape]
        noun = "line was" if count == 1 else "lines were"
        lines.append(
            f"{count} {noun} left out as sensitive ({shape.replace('_', ' ')}). "
            "To keep one anyway, ask an assistant to remember it."
        )
    return lines
