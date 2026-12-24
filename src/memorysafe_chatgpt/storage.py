from __future__ import annotations

import math
import re
import unicodedata
import sqlite3
import uuid
from collections import Counter
from functools import lru_cache
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .token_metrics import count_text_tokens, tokenizer_metadata
from .text import clean_text, flat
from .lifecycle import consider_incoming, extract_values, merge_compatible, record_relation
from .backends import Backend
from .backends.sqlite import ERASE_UNFINISHED_STATUS, SqliteBackend
from .recall_context import context_terms
from . import plans, retention
from . import retention_rules as retention_rules_module


# The numbers here used to be hand-entered constants with no derivation anywhere in
# the repository, and they silently went stale the moment a tool description changed.
# They are now measured from the live server on every call, and the comparison they
# rest on is written down in token_metrics.break_even_facts so it can be argued with.
AVERAGE_FACT_TOKENS = 60


def token_benchmark(
    average_fact_tokens: int = AVERAGE_FACT_TOKENS,
    facts_stored: int = 0,
) -> dict[str, Any]:
    """Measure the fixed context cost of running MemorySafe, and when it pays for itself."""

    from .token_metrics import (
        RECALLED_PER_TURN,
        break_even_facts,
        fixed_overhead_tokens,
        tokenizer_metadata,
    )

    overhead = fixed_overhead_tokens()
    fixed = overhead["fixed_overhead_tokens"]

    def _savings(count: int) -> float:
        baseline = count * average_fact_tokens
        governed = fixed + RECALLED_PER_TURN * average_fact_tokens
        if baseline <= 0:
            return 0.0
        return round(max(0.0, 100.0 * (1.0 - governed / baseline)), 1)

    def _compare(count: int) -> dict[str, Any]:
        avg = max(1, int(average_fact_tokens))
        n = max(0, int(count))
        without = n * avg
        with_ms = fixed + RECALLED_PER_TURN * avg
        saved = max(0, without - with_ms)
        paying_off = without >= with_ms and without > 0
        percent = round(100.0 * saved / without, 1) if paying_off else 0.0
        extra = max(0, with_ms - without)
        return {
            "facts_stored": n,
            "average_fact_tokens": avg,
            "facts_recalled_per_turn": RECALLED_PER_TURN,
            "fixed_overhead_tokens": fixed,
            "without_memorysafe_tokens": without,
            "with_memorysafe_tokens": with_ms,
            "tokens_saved_per_turn": saved,
            "tokens_extra_per_turn": extra,
            "percent_saved": percent,
            "paying_off": paying_off,
        }

    return {
        "kind": "measured_input_payload_model",
        "tokenizer": tokenizer_metadata()["tokenizer"],
        "tool_schema_tokens": overhead["tool_schema_tokens"],
        "instruction_tokens": overhead["instruction_tokens"],
        "fixed_overhead_tokens": fixed,
        "average_fact_tokens": average_fact_tokens,
        "recalled_per_turn": RECALLED_PER_TURN,
        "break_even_facts": break_even_facts(average_fact_tokens),
        "savings_at_80_facts": _savings(80),
        "savings_at_160_facts": _savings(160),
        "live_compare": _compare(facts_stored),
        "chatgpt_live_usage_available": False,
        "model": (
            "Baseline restates every stored fact each turn (N x average). MemorySafe costs "
            "the fixed overhead plus the facts actually recalled. Break-even at "
            "N = overhead / average + recalled_per_turn."
        ),
        "note": (
            "Measured live from this server's tool definitions and instructions, not a stored "
            "constant. It models input payload only: it says nothing about answer quality and "
            "is not anyone's billed usage."
        ),
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@lru_cache(maxsize=8192)
def _normalize(content: str) -> str:
    """Fold text to comparable words, in any language.

    This matched [a-z0-9] only. Portuguese broke at every accent — "submissão" became
    "submiss o" and "coração" became "cora o" — and Japanese, Russian, Arabic and Greek
    normalised to nothing at all, so those memories were refused as containing no
    letters. Accents are folded as well, so "submissao" finds "submissão": people do not
    reliably type their own accents into a search box.
    """

    folded = unicodedata.normalize("NFKD", content.casefold())
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[^\W_]+", stripped, flags=re.UNICODE))


# Words that carry no retrieval signal. Left in, they were the whole false-positive
# problem: "what is the capital of Portugal" shares "is" and "of" with a memory about
# who holds equity, which scored 0.244 against a 0.12 bar and came back as a hit.
_STOPWORDS = frozenset("""
a an and any are as at be been by can did do does for from get give had has have how i
if in into is it its many me much my of on or our should so some tell that the their
them then there these they this to was we were what when where which who whom why will
with would you your about actually just really please
""".split())


def _stem(token: str) -> str:
    """Enough stemming to match patent/patents and incorporation/incorporated.

    Both were real misses. A full stemmer is not worth the dependency or the surprises;
    these three suffixes cover the plural-and-tense mismatches that actually occurred.
    """

    # Longest first, and "ated" before "ation": stripping only "ation" turned
    # incorporation into "incorpor" while incorporated became "incorporat", so the two
    # never met and "what is my incorporation number" matched the NEQ instead.
    for suffix in ("ations", "ation", "ated", "ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


_DATE_HINT = re.compile(
    r"\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}"
    r"|\b20\d{2}\b|\b\d{1,2}/\d{1,2}\b|\b\d{1,2}(?:st|nd|rd|th)\b",
    re.IGNORECASE,
)
_AMOUNT_HINT = re.compile(
    r"[$€£]\s?\d|\b(?:cad|usd|eur)\s?\$?\d|\b\d[\d,]*\s?(?:k|m)\b|\b\d{1,3}(?:,\d{3})+\b|\b\d+\s?%",
    re.IGNORECASE,
)
_PERSON_HINT = re.compile(r"\b[A-Z][a-z]+\s+[A-Z][a-z]+\b")


def _question_shape(query: str) -> str | None:
    """What kind of answer the question is asking for.

    Every near-miss in the benchmark was a tie: two memories matched the same single
    word and the ranking fell to length and importance, which is arbitrary. The
    question word says what the answer should look like — "when" wants a date, "how
    much" wants an amount — and the memory that has one is almost always the right one.
    """

    lowered = query.casefold()
    if lowered.startswith("when") or " when " in lowered:
        return "date"
    if "how much" in lowered or "how many" in lowered or "how big" in lowered:
        return "amount"
    if lowered.startswith("who") or " who " in lowered:
        return "person"
    return None


def _shape_bonus(shape: str | None, content: str) -> float:
    if shape == "date" and _DATE_HINT.search(content):
        return 1.0
    if shape == "amount" and _AMOUNT_HINT.search(content):
        return 1.0
    if shape == "person" and _PERSON_HINT.search(content):
        return 1.0
    return 0.0


def _content_terms(text: str) -> set[str]:
    """The words worth matching on: no stopwords, lightly stemmed."""

    return {_stem(t) for t in _normalize(text).split() if t not in _STOPWORDS and len(t) > 1}


# ---------------------------------------------------------------------------
# Recall scoring.
#
# A search used to score a memory by how many of the query's words it held, every word
# counting the same. "Which platforms ship first" then ranked a note that said "ships"
# above the one about platforms, because "ship" and "platform" weighed alike although
# six notes mention shipping and one lists the platforms. Each query word is now weighed
# by how few memories hold it (the inverse document frequency of BM25, computed over this
# store at search time, nothing precomputed), and a memory must cover enough of that
# weight to come back at all.
RELEVANCE_BAR = 0.35
# A query word found in no memory at all says little either way ("tell", "first"); at
# full weight it sank true matches. It counts for this fraction of the heaviest word that
# was found.
ABSENT_WORD_WEIGHT = 0.6
SMALL_STORE = 20
FUZZY_MATCH = 0.8
MAX_KEYWORDS = 8
MAX_KEYWORD_CHARS = 40
MAX_SEARCH_TERMS = 24

_CJK = re.compile("[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff66-\uff9f]")
_QUERY_WORD = re.compile(r"[^\W\d_][\w'’-]*", re.UNICODE)


def _stem_query(token: str) -> str:
    """_stem, plus the one plural it missed: enemies -> enemy (it gave "enemi")."""

    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    return _stem(token)


@lru_cache(maxsize=16384)
def _match_terms(text: str) -> frozenset[str]:
    """The words of a memory or a query that recall matches on (cached: every search
    asks this of every candidate, and a store's texts repeat from one search to the next)."""

    return frozenset(
        _stem_query(token) for token in _normalize(text).split() if token not in _STOPWORDS and len(token) > 1
    )


def _fuzzy(left: str, right: str) -> float:
    """1.0 for the same word, FUZZY_MATCH for one that only ends differently, else 0.

    "publish" and "publisher", "deploy" and "deployment": the short stemmer leaves them
    apart. They share everything but the ending when the common prefix is all of the
    shorter word but its last letter, and the shorter word is long enough that this is
    not "cat" and "category".
    """

    if left == right:
        return 1.0
    short, long_ = (left, right) if len(left) <= len(right) else (right, left)
    if len(short) < 4:
        return 0.0
    common = 0
    for a, b in zip(short, long_):
        if a != b:
            break
        common += 1
    if common >= max(4, len(short) - 1) and (len(short) >= 6 or len(long_) - common <= 3):
        return FUZZY_MATCH
    return 0.0


def _named_in_query(query: str) -> frozenset[str]:
    """The names a question is about: its capitalised words, other than the first.

    "Who published Hollow Knight?" is about Hollow Knight. A store that has never heard
    of it has no answer, however many of its memories mention a publisher.
    """

    words = _QUERY_WORD.findall(query)
    names = set()
    for position, word in enumerate(words):
        if position and word[0].isupper() and word.casefold() not in _STOPWORDS:
            names.update(_match_terms(word))
    return frozenset(names)


def clean_keywords(keywords: Any, content: str = "") -> str:
    """Search words an assistant offered with a memory, as stored: folded, deduplicated,
    without the words the memory already holds, bounded in number and length."""

    if not keywords:
        return ""
    if isinstance(keywords, str):
        keywords = re.split(r"[,;\n]+", keywords)
    held = set(_normalize(content).split())
    words: list[str] = []
    for keyword in list(keywords)[:MAX_KEYWORDS]:
        for word in _normalize(str(keyword)[:MAX_KEYWORD_CHARS]).split():
            if word not in held and word not in words and word not in _STOPWORDS and len(word) > 1:
                words.append(word)
    return " ".join(words[:MAX_SEARCH_TERMS])


def _merged_terms(held: Any, incoming: str, content: str) -> str:
    """A memory's search words after the same fact was saved again with more of them."""

    return clean_keywords(f"{held or ''} {incoming}".split(), content)


MERGE_THRESHOLD = 0.88
# What remember() says when the fact is already held in a memory it may not change,
# which only happens in a store several people share.
SKIP_READ_ONLY_REASON = "already in your organization's memory"
# A store shared between people can show a row to someone who may not change it, and
# its database may drop such an update without an error, so the engine must refuse
# rather than report a change that did not happen.
READ_ONLY_REASON = "Nothing was changed: this memory is shared with you to read, not to change."

_NUMBERISH = re.compile(r"\d")


@lru_cache(maxsize=8192)
def _number_tokens(normalized: str) -> frozenset[str]:
    """Tokens carrying a digit: room numbers, item numbers, versions, dates."""

    return frozenset(token for token in normalized.split() if _NUMBERISH.search(token))


@lru_cache(maxsize=8192)
def _template(normalized: str) -> str:
    """The sentence with every number blanked: 'routine item # checked room #'.

    Memories that share a template and differ only in their numbers are routine
    entries of one kind -- a log line, a checklist tick. That is the signal used to
    keep them from being auto-protected and to evict them first under a capacity
    bound, where a one-off fact that shares its shape with nothing is kept.
    """

    return " ".join("#" if _NUMBERISH.search(token) else token for token in normalized.split())


# Evidence that a project note is something later work depends on, rather than a
# routine log line. Only project notes with one of these are auto-protected.
_DURABLE_ANCHOR = re.compile(
    r"\b(?:decided|decision|agreed|must|never|always|deadline|due|budget|contract|"
    r"requirement|constraint|blocked|depends on|owner|launch(?:es)?|milestone)\b",
    re.IGNORECASE,
)
ROUTINE_MIN_SIBLINGS = 2
# Under a capacity bound, what earns an unprotected memory its place: what kind it is,
# how often it has come up (each use counts, with diminishing returns), a little for how
# recently (so a memory saved this week is not evicted before anyone could need it), and
# stating something later work depends on (a rule, a deadline, a commitment). Having been
# used counts for far more than being new: weighing the two alike kept last week's status
# updates and evicted facts that had been looked up for months. Dates and amounts alone
# are not an anchor, because every meeting note has one.
USE_KEEP = 2.0
RECENCY_KEEP = 0.3
ANCHOR_KEEP = 1.5


def _max_active() -> int | None:
    """MEMORYSAFE_MAX_ACTIVE: optional cap on active memories. Unset or 0 means none."""

    import os

    raw = os.environ.get("MEMORYSAFE_MAX_ACTIVE", "").strip()
    try:
        value = int(raw) if raw else 0
    except ValueError:
        return None
    return value if value > 0 else None


# British and American spellings of the same word. "favourite colour is teal" and
# "favorite color is teal" were stored as two memories (tester report, 17 Oct 2026).
# Only for deciding that two texts are the same memory: stored text and search are
# untouched. Prefixes, so "colours" and "organisation" fold too; both sides fold alike.
_UK_US = (
    ("colour", "color"), ("favour", "favor"), ("flavour", "flavor"), ("behaviour", "behavior"),
    ("honour", "honor"), ("neighbour", "neighbor"), ("labour", "labor"), ("humour", "humor"),
    ("organis", "organiz"), ("realis", "realiz"), ("recognis", "recogniz"), ("prioritis", "prioritiz"),
    ("centre", "center"), ("theatre", "theater"), ("licence", "license"), ("analys", "analyz"),
    ("catalogue", "catalog"), ("programme", "program"), ("grey", "gray"), ("travell", "travel"),
    ("cancell", "cancel"), ("modell", "model"), ("labell", "label"),
)


def _spelling_key(normalized: str) -> str:
    """Normalised text with UK spellings folded to US and spaces removed, so a hyphen,
    a joined word or a spelling variant does not make two memories of one fact."""
    words = []
    for word in normalized.split():
        for uk, us in _UK_US:
            if word.startswith(uk):
                word = us + word[len(uk):]
                break
        words.append(word)
    return "".join(words)


def _similarity(left: str, right: str, minimum: float = 0.0) -> float:
    """Blended token/sequence similarity, in [0, 1].

    SequenceMatcher is quadratic and dominates the cost of every write: the duplicate
    check runs it against up to 250 candidates. The token overlap is cheap and bounds
    the result, because the sequence term cannot exceed 1.0 -- so a pair whose best
    possible score falls short of `minimum` is rejected without ever building the
    matcher. Callers that want the true score leave `minimum` at zero.
    """
    if not left or not right:
        return 0.0
    if _spelling_key(left) == _spelling_key(right):
        # The same letters in the same order, split differently: "e-mails" normalises to
        # "e mails" and scored 0.69 against "emails", so "prefers short e-mails." was not
        # merged with "prefers short emails" and went on to supersede it as a contradiction.
        # Different numbers never merge (the caller checks them), so "item 1 2" is safe.
        return 1.0
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    union = left_tokens | right_tokens
    jaccard = len(left_tokens & right_tokens) / len(union) if union else 0.0
    if (0.6 * jaccard) + 0.4 < minimum:
        return 0.0
    sequence = SequenceMatcher(None, left, right).ratio()
    return (0.6 * jaccard) + (0.4 * sequence)


def _days_since(timestamp: str | None) -> int | None:
    """Whole days between an ISO-8601 event timestamp and now, or None if unreadable.

    Timestamps written by this module carry an explicit offset, but a store may have been
    written by an older build that stored a naive string; treat those as UTC rather than
    raising. A clock skewed backwards must not report a negative age, so clamp at zero.
    """
    if not timestamp:
        return None
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - moment).days)


def _why_protected(category: str, importance: float, source: str) -> str:
    """Say what earned this memory its protection, not merely that it has some.

    Every protected memory carried the same sentence — "High-value memory protected
    from normal cleanup" — which records that a decision happened without saying why
    this memory got it. A reason that is identical for every case explains nothing, and
    a guarantee you cannot interrogate is only a claim.
    """

    if category == "safety":
        return "Safety-relevant, so it is never dropped automatically."
    if category == "decision":
        return "This records a decision, and decisions stay until they are reversed."
    if category == "preference":
        return "A stated preference about how you want to work."
    if category == "project":
        return "Ongoing project detail that later work is likely to depend on."
    if category == "personal":
        return "Durable context about you rather than a passing remark."
    asked = "you asked for it directly" if source == "manual" else "it scored above the threshold"
    return f"Kept because {asked} (importance {importance:.2f})."


class _StoreFull(Exception):
    """A new memory would take the store past its plan. Raised inside the write's
    transaction, so nothing of the write survives."""

    def __init__(self, used: int, limit: int, plan: str):
        super().__init__("store full")
        self.used, self.limit, self.plan = used, limit, plan


class MemoryStore:
    """One user's memories: the engine that decides, over a backend that stores.

    Everything that decides -- merging, supersession, recall scoring, protection --
    lives here and runs the same on every backend. The backend only opens a
    transaction and owns the schema: SqliteBackend for the local file, and
    PostgresBackend for the hosted edition.
    """

    def __init__(self, database_path: Path | None = None, *, backend: Backend | None = None):
        if backend is None:
            if database_path is None:
                raise TypeError("MemoryStore needs a database_path or a backend.")
            backend = SqliteBackend(database_path)
        self._backend = backend
        # Only a local store has a file. Callers that copy, snapshot or display it read
        # this; on the hosted edition it is None.
        self.database_path = backend.database_path
        backend.initialize()

    def _session(self):
        """One connection for one operation, committed or rolled back, then closed."""
        return self._backend.session()

    def explain(self, memory_id: str) -> dict[str, Any]:
        """Why this memory is held, and on whose decision.

        Protection was a bare boolean everywhere a user could see it. The reason existed
        — every decision is logged with one — but only in a table reachable by SQL, so
        "protected" was something the product asserted rather than something it could
        account for. A guarantee nobody can inspect is a claim.
        """

        with self._session() as connection:
            memory = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
            if memory is None:
                return {"memory_id": memory_id, "found": False}
            events = connection.execute(
                """
                SELECT decision, reason, created_at, source FROM decision_events
                WHERE memory_id = ? ORDER BY id
                """,
                (memory_id,),
            ).fetchall()

        history = [
            {
                "decision": str(row["decision"]),
                "reason": str(row["reason"]),
                "at": str(row["created_at"]),
                "source": str(row["source"]),
            }
            for row in events
        ]
        protecting = next(
            (event for event in reversed(history) if event["decision"] == "PROTECT"), None
        )
        is_protected = bool(memory["protected"])
        return {
            "memory_id": memory_id,
            "found": True,
            "content": str(memory["content"]),
            "protected": is_protected,
            "protected_because": protecting["reason"] if protecting and is_protected else None,
            "protected_since": protecting["at"] if protecting and is_protected else None,
            "confidence": float(memory["confidence"]),
            "recall_count": int(memory["recall_count"] or 0),
            "restated_count": int(memory["restated_count"] or 0),
            "last_used_at": memory["last_used_at"],
            "keywords": str(memory["search_terms"] or "").split(),
            "state": str(memory["state"]),
            "history": history,
            "relations": self._relations_for(memory_id),
            "note": (
                "Age never revokes protection. A protected memory leaves active recall "
                "only when later evidence supersedes it, or when someone confirms it "
                "should be forgotten; it is never evicted by a capacity limit. Forget "
                "and eviction remove a memory from recall; neither permanently erases "
                "the row or its history."
            ),
        }

    def _plan_summary(self) -> dict[str, Any] | None:
        """{"plan", "used", "limit"} for a store that has a plan limit, else None."""

        with self._session() as connection:
            room = getattr(self._backend, "room", lambda _connection: None)(connection)
        if room is None:
            return None
        return {"plan": room[2], "used": room[0], "limit": room[1]}

    def _pruned_recall_count(self, connection: sqlite3.Connection) -> int:
        row = connection.execute(
            "SELECT value FROM settings WHERE key = 'recall_events_pruned'"
        ).fetchone()
        try:
            return int(row[0]) if row else 0
        except (TypeError, ValueError):
            return 0

    def _recall_summary(self, recall_events: int, recalled_bytes: int, total: int) -> dict[str, Any]:
        """What the store actually gave back, and what it never did.

        Storing is cost; recall is the return. A memory that has never been read has
        earned nothing, and saying so plainly is more useful than a health score that
        only ever rates how tidy the shelf looks.
        """

        with self._session() as connection:
            # Pruning trims the log, not the history. Without adding the pruned tally
            # back, the reported total silently stopped at the cap while the real number
            # kept climbing — a counter that lies once it matters most.
            recall_events += self._pruned_recall_count(connection)
            used = int(
                connection.execute(
                    "SELECT COUNT(*) FROM memories WHERE state = 'active' AND COALESCE(recall_count, 0) > 0"
                ).fetchone()[0]
            )
            top = connection.execute(
                """
                SELECT content, recall_count FROM memories
                WHERE state = 'active' AND COALESCE(recall_count, 0) > 0
                ORDER BY recall_count DESC, updated_at DESC LIMIT 3
                """
            ).fetchall()
            last = connection.execute(
                "SELECT created_at FROM decision_events WHERE decision = 'RECALL' ORDER BY id DESC LIMIT 1"
            ).fetchone()

        never_used = max(0, total - used)
        return {
            "times_memory_was_consulted": recall_events,
            "memories_ever_recalled": used,
            "memories_never_recalled": never_used,
            "content_bytes_recalled": recalled_bytes,
            "average_bytes_per_recall": (
                round(recalled_bytes / recall_events) if recall_events else 0
            ),
            "last_recall_at": str(last["created_at"]) if last else None,
            "most_used": [
                {"content": str(r["content"]), "recall_count": int(r["recall_count"])} for r in top
            ],
            "note": (
                "Recall is the benefit. Memories that are never recalled are pure cost — "
                "this is the number that says whether MemorySafe is earning its context."
            ),
        }

    def _prune_recall_events(self, connection: sqlite3.Connection, keep: int = 2000) -> None:
        """Keep the recall log from growing for ever.

        One row is written per search. Nothing removed them, so a year of ordinary use
        would leave hundreds of thousands of rows that only the health summary reads.
        The durable per-memory counter lives on the memory itself, and the running total
        is kept in settings, so pruning loses no reported number.
        """

        total = connection.execute(
            "SELECT COUNT(*) FROM decision_events WHERE decision = 'RECALL'"
        ).fetchone()[0]
        if total <= keep:
            return
        connection.execute(
            f"""
            INSERT INTO settings(key, value, updated_at)
            VALUES ('recall_events_pruned', ?, ?)
            ON CONFLICT({self._backend.settings_conflict_target}) DO UPDATE SET value = CAST(
                CAST(settings.value AS INTEGER) + ? AS TEXT
            ), updated_at = excluded.updated_at
            """,
            (str(total - keep), _now(), total - keep),
        )
        connection.execute(
            """
            DELETE FROM decision_events
            WHERE decision = 'RECALL' AND id NOT IN (
                SELECT id FROM decision_events WHERE decision = 'RECALL'
                ORDER BY id DESC LIMIT ?
            )
            """,
            (keep,),
        )

    def snapshot(self, keep: int = 5) -> Path | None:
        """Take a consistent copy of the store, keeping the last few (SqliteBackend.snapshot)."""
        return self._backend.snapshot(keep)

    def checkpoint(self) -> dict[str, int]:
        """Fold the write-ahead log into the main file (SqliteBackend.checkpoint)."""
        return self._backend.checkpoint()

    def _record_event(
        self,
        connection: sqlite3.Connection,
        decision: str,
        memory_id: str | None,
        reason: str,
        content_bytes: int = 0,
        source: str = "manual",
    ) -> None:
        connection.execute(
            """
            INSERT INTO decision_events(
                decision, memory_id, reason, content_bytes, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (decision, memory_id, reason, content_bytes, source, _now()),
        )

    def automatic_mode_enabled(self) -> bool:
        with self._session() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = 'automatic_mode'"
            ).fetchone()
        return bool(row and row["value"] == "enabled")

    def set_automatic_mode(self, enabled: bool) -> dict[str, Any]:
        value = "enabled" if enabled else "disabled"
        with self._session() as connection:
            connection.execute(
                f"""
                INSERT INTO settings(key, value, updated_at)
                VALUES ('automatic_mode', ?, ?)
                ON CONFLICT({self._backend.settings_conflict_target}) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (value, _now()),
            )
        return {
            "enabled": enabled,
            "reason": (
                "Automatic mode is on for chats where MemorySafe is selected."
                if enabled
                else "Automatic mode is off. Memories are saved only after an explicit request."
            ),
        }

    # The person's own "don't keep" rules (retention_rules.py). One settings row holding a
    # JSON list, written the way automatic_mode is, so the same statement serves the local
    # file and the hosted edition, where settings rows are already the person's own under
    # row-level security and travel in the account-data export.
    def retention_rules(self) -> list[dict[str, Any]]:
        with self._session() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?", (retention_rules_module.SETTINGS_KEY,)
            ).fetchone()
        return retention_rules_module.loads(row["value"] if row else None)

    def _write_retention_rules(self, connection: Any, rules: list[dict[str, Any]]) -> None:
        connection.execute(
            f"""
            INSERT INTO settings(key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT({self._backend.settings_conflict_target}) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (retention_rules_module.SETTINGS_KEY, retention_rules_module.dumps(rules), _now()),
        )

    def _active_matching(self, connection: Any, rule: dict[str, Any]) -> int:
        rows = connection.execute(
            "SELECT content, category FROM memories WHERE state = 'active'"
        ).fetchall()
        return sum(
            1 for row in rows if retention_rules_module.matches(rule, row["content"], row["category"])
        )

    def add_retention_rule(self, statement: str) -> dict[str, Any]:
        rule = retention_rules_module.parse(statement)
        with self._session() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?", (retention_rules_module.SETTINGS_KEY,)
            ).fetchone()
            rules = retention_rules_module.loads(row["value"] if row else None)
            existing = next((r for r in rules if retention_rules_module.same(r, rule)), None)
            if existing is not None:
                return {
                    "changed": False,
                    "rule": existing,
                    "rules": rules,
                    "matching_memories": self._active_matching(connection, existing),
                    "reason": f"Already a rule: automatic capture does not keep {retention_rules_module.label(existing)}.",
                }
            if len(rules) >= retention_rules_module.MAX_RULES:
                raise ValueError(
                    f"At most {retention_rules_module.MAX_RULES} rules. Remove one before adding another."
                )
            rule = {"id": "R-" + uuid.uuid4().hex[:6].upper(), **rule, "created_at": _now()}
            rules.append(rule)
            self._write_retention_rules(connection, rules)
            matching = self._active_matching(connection, rule)
        # Nothing already stored is touched: a rule governs what is captured from now on.
        # The count says how many memories already match, so the person can forget them.
        reason = f"Automatic capture will no longer keep {retention_rules_module.label(rule)}."
        if matching:
            reason += (
                f" {matching} memor{'y' if matching == 1 else 'ies'} already stored match; "
                "they stay until you forget them."
            )
        return {"changed": True, "rule": rule, "rules": rules, "matching_memories": matching, "reason": reason}

    def remove_retention_rule(self, rule: str) -> dict[str, Any]:
        wanted = " ".join(str(rule).split())
        with self._session() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?", (retention_rules_module.SETTINGS_KEY,)
            ).fetchone()
            rules = retention_rules_module.loads(row["value"] if row else None)
            target = next((r for r in rules if r["id"].lower() == wanted.lower()), None)
            if target is None and wanted:
                try:
                    parsed = retention_rules_module.parse(wanted)
                except ValueError:
                    parsed = None
                if parsed is not None:
                    target = next((r for r in rules if retention_rules_module.same(r, parsed)), None)
            if target is None:
                return {"changed": False, "rule": None, "rules": rules, "matching_memories": None,
                        "reason": "No rule like that. List the rules to see their ids."}
            rules = [r for r in rules if r is not target]
            self._write_retention_rules(connection, rules)
        return {"changed": True, "rule": target, "rules": rules, "matching_memories": None,
                "reason": f"Automatic capture may keep {retention_rules_module.label(target)} again."}

    def record_automatic_skip(self, reason: str, content: str = "") -> None:
        with self._session() as connection:
            self._record_event(
                connection,
                "SKIP_AUTO",
                None,
                reason,
                len(content.encode("utf-8")),
                source="automatic",
            )

    # Importance and confidence used to be supplied by the calling model, which meant
    # the model graded its own input and the health score reported that grade — 60% of
    # a score that consequently never moved. They are derived here instead, from things
    # this process can actually observe: what kind of memory it is, whether the user
    # asked for it outright, and whether it has come up before.
    _CATEGORY_IMPORTANCE = {
        "safety": 0.95,
        "decision": 0.95,
        "preference": 0.85,
        # 0.85 only with a durable anchor (a date, a decision, a deadline...), see
        # remember(). 149 of 500 routine project log lines were auto-protected when
        # every project note scored 0.85.
        "project": 0.75,
        "personal": 0.80,
        "task": 0.70,
        "other": 0.60,
    }

    @classmethod
    def score_memory(cls, category: str, source: str, repeated: bool = False) -> tuple[float, float]:
        """Derive (importance, confidence) from observable signals, never self-report."""

        importance = cls._CATEGORY_IMPORTANCE.get(category, 0.60)
        if repeated:
            # Saying the same thing twice is evidence of importance, and it is evidence
            # the server has and the model does not.
            importance = min(1.0, importance + 0.05)
        # An outright request is stronger evidence than a volunteered capture.
        confidence = 0.95 if source == "manual" else 0.85
        return round(importance, 2), confidence

    def remember(
        self,
        content: str,
        category: str,
        importance: float | None = None,
        confidence: float | None = None,
        source: str = "manual",
        keywords: Any = None,
    ) -> dict[str, Any]:
        """Store one memory, unless the store is full.

        A plan holds so many active memories (memorysafe_chatgpt.plans). A new memory that
        would take the store past its plan is not saved, and nothing is removed to make room
        for it: the write is rolled back whole and the result says FULL, with the count and
        what to do. Saying a fact again (a merge) and correcting one (a replacement) add no
        memory, so they still work in a full store.
        """

        try:
            return self._remember(content, category, importance, confidence, source, keywords)
        except _StoreFull as full:
            with self._session() as connection:
                self._record_event(
                    connection, "FULL", None, plans.full_reason(full.used, full.limit, full.plan),
                    len(content.encode("utf-8")), source,
                )
            return {
                "decision": "FULL",
                "memory_id": None,
                "content": clean_text(content),
                "category": category,
                "importance": None,
                "confidence": None,
                "protected": False,
                "reason": plans.full_reason(full.used, full.limit, full.plan),
                "lifecycle": "none",
                "replaced_memory_id": None,
                "conflict_id": None,
                "lifecycle_reason": None,
                "evicted_memory_ids": [],
            }

    def _remember(
        self,
        content: str,
        category: str,
        importance: float | None = None,
        confidence: float | None = None,
        source: str = "manual",
        keywords: Any = None,
    ) -> dict[str, Any]:
        """Store one memory. `keywords` are other words it might be searched by, offered by
        whoever is saving it: an assistant asked for "the persistence layer" finds the note
        that says "save system uses JSON files" only if something says they are the same
        thing, and the assistant writing the note is the one that knows. They are search
        words only: never shown as the memory, never compared when deciding duplicates or
        contradictions, and they travel and are erased with the memory's row."""

        # Stored with its line breaks; every analysis below reads flat_content, which is
        # exactly what 0.4.30 stored (memorysafe_chatgpt.text).
        clean_content = clean_text(content)
        flat_content = flat(clean_content)
        search_terms = clean_keywords(keywords, flat_content)
        if not clean_content:
            raise ValueError("Memory content cannot be empty.")
        if len(clean_content) > 10_000:
            raise ValueError("Memory content is limited to 10,000 characters.")

        normalized = _normalize(flat_content)
        if not normalized:
            raise ValueError("Memory content must include letters or numbers.")

        content_bytes = len(clean_content.encode("utf-8"))
        timestamp = _now()
        derived = importance is None
        if importance is None or confidence is None:
            derived_importance, derived_confidence = self.score_memory(category, source)
            importance = derived_importance if importance is None else importance
            confidence = derived_confidence if confidence is None else confidence
        anchored = bool(_DURABLE_ANCHOR.search(flat_content) or _DATE_HINT.search(flat_content)
                        or _AMOUNT_HINT.search(flat_content))
        if derived and category == "project" and anchored:
            importance = 0.85

        with self._session() as connection:
            exact_matches = connection.execute(
                """
                SELECT * FROM memories
                WHERE state = 'active' AND normalized_content = ?
                ORDER BY updated_at DESC
                """,
                (normalized,),
            ).fetchall()
            exact = next((row for row in exact_matches
                          if merge_compatible(flat_content, row["content"])), None)
            if exact and not self._backend.writable(exact):
                return self._skip_read_only(connection, exact, content_bytes, source)
            if exact:
                must_protect = self._protection_rule(category, importance, anchored, routine=False)
                protected = bool(exact["protected"] or must_protect)
                new_importance = max(float(exact["importance"]), importance)
                new_confidence = max(float(exact["confidence"]), confidence)
                # A memory stored flat (every one before 0.4.31) takes the incoming wording
                # when it brings line breaks back; a formatted memory is never flattened.
                kept_content = (clean_content if "\n" in clean_content and "\n" not in exact["content"]
                                else exact["content"])
                connection.execute(
                    """
                    UPDATE memories
                    SET content = ?, importance = ?, confidence = ?, protected = ?, updated_at = ?,
                        restated_count = COALESCE(restated_count, 0) + 1, last_used_at = ?,
                        search_terms = ?
                    WHERE id = ?
                    """,
                    # Saying the same thing again is a use: the fact came up a second time,
                    # which is evidence it matters that the store has and the model does not.
                    (kept_content, new_importance, new_confidence, int(protected), timestamp,
                     timestamp, _merged_terms(exact["search_terms"], search_terms, kept_content),
                     exact["id"]),
                )
                self._record_event(
                    connection,
                    "MERGE",
                    exact["id"],
                    "Exact duplicate merged into the existing memory.",
                    content_bytes,
                    source,
                )
                return {
                    "decision": "MERGE",
                    "memory_id": exact["id"],
                    "content": kept_content,
                    "category": exact["category"],
                    "importance": new_importance,
                    "confidence": new_confidence,
                    "protected": protected,
                    "reason": "This matched an existing memory, so MemorySafe kept one copy.",
                }

            # Only the normalised text is needed to pick a merge target; the chosen
            # row is read in full below. Fetching every column of 250 rows per write
            # was most of the write path's time once duplicates stopped being merged.
            candidates = connection.execute(
                """
                SELECT normalized_content, id, content FROM memories
                WHERE state = 'active' AND category = ?
                ORDER BY updated_at DESC LIMIT 250
                """,
                (category,),
            ).fetchall()
            # Only a merge consumes this result, so anything that cannot reach the
            # merge threshold is worth nothing and is skipped inside _similarity.
            closest = None
            closest_score = 0.0
            numbers = _number_tokens(normalized)
            template = _template(normalized)
            siblings = 0
            for row in candidates:
                row_normalized = row[0]
                if numbers and _template(row_normalized) == template:
                    siblings += 1
                # Different numbers are different facts: "item 27, room 27" was merged
                # into "item 7, room 7" at similarity 0.92 and its text was lost.
                if _number_tokens(row_normalized) != numbers:
                    continue
                if not merge_compatible(flat_content, row["content"]):
                    continue
                score = _similarity(normalized, row_normalized, minimum=MERGE_THRESHOLD)
                if score > closest_score:
                    closest, closest_score = row, score
            if closest is not None and closest_score >= MERGE_THRESHOLD:
                closest = connection.execute(
                    "SELECT * FROM memories WHERE id = ?", (closest[1],)
                ).fetchone()
                if not self._backend.writable(closest):
                    return self._skip_read_only(connection, closest, content_bytes, source)
            routine = siblings >= ROUTINE_MIN_SIBLINGS and category not in {"decision", "safety"}
            if routine and derived:
                importance = min(importance, 0.5)
            must_protect = self._protection_rule(category, importance, anchored, routine)
            if closest is not None and closest_score >= MERGE_THRESHOLD:
                protected = bool(closest["protected"] or must_protect)
                new_importance = max(float(closest["importance"]), importance)
                new_confidence = max(float(closest["confidence"]), confidence)
                # A formatted memory is never flattened by a one-line wording, however long
                # (0.4.31: memories keep their line breaks); the wording goes into the history.
                flattening = "\n" in closest["content"] and "\n" not in clean_content
                replacement = (clean_content if confidence >= float(closest["confidence"])
                               and len(clean_content) >= len(closest["content"]) and not flattening
                               else closest["content"])
                # Never lose text on a merge: whichever wording is not kept as the
                # content is written into the history, where explain can show it.
                kept_note = ""
                if replacement != closest["content"]:
                    kept_note = f" Previous text: {closest['content']}"
                elif clean_content != closest["content"]:
                    kept_note = f" Incoming text: {clean_content}"
                connection.execute(
                    """
                    UPDATE memories
                    SET content = ?, normalized_content = ?, importance = ?, confidence = ?,
                        protected = ?, updated_at = ?,
                        restated_count = COALESCE(restated_count, 0) + 1, last_used_at = ?,
                        search_terms = ?
                    WHERE id = ?
                    """,
                    (
                        replacement,
                        _normalize(replacement),
                        new_importance,
                        new_confidence,
                        int(protected),
                        timestamp,
                        timestamp,
                        _merged_terms(closest["search_terms"], search_terms, replacement),
                        closest["id"],
                    ),
                )
                self._record_event(
                    connection,
                    "MERGE",
                    closest["id"],
                    f"Near duplicate merged (similarity {closest_score:.2f}).{kept_note}",
                    content_bytes,
                    source,
                )
                return {
                    "decision": "MERGE",
                    "memory_id": closest["id"],
                    "content": replacement,
                    "category": category,
                    "importance": new_importance,
                    "confidence": new_confidence,
                    "protected": protected,
                    "reason": "This was very similar to an existing memory, so MemorySafe merged them.",
                }

            memory_id = f"MS-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:8].upper()}"
            decision = "PROTECT" if must_protect else "STORE"
            protection_reason = _why_protected(category, importance, source)
            if must_protect:
                reason = protection_reason
            elif routine:
                reason = (
                    f"Routine entry: {siblings} recent memories share this wording apart "
                    "from their numbers, so it is stored but not protected."
                )
            elif category == "project":
                reason = (
                    "Project note stored. Not protected automatically: it names no date, "
                    "decision, deadline or amount. Protect it explicitly if it matters."
                )
            else:
                reason = "Useful distinct memory stored."
            connection.execute(
                """
                INSERT INTO memories(
                    id, content, normalized_content, category, importance, confidence,
                    protected, state, source, created_at, updated_at, search_terms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    clean_content,
                    normalized,
                    category,
                    importance,
                    confidence,
                    int(must_protect),
                    source,
                    timestamp,
                    timestamp,
                    search_terms,
                ),
            )
            self._record_event(
                connection,
                decision,
                memory_id,
                reason,
                content_bytes,
                source,
            )
            # A memory can only be compared with one naming the same identifiers
            # ("room 27" is never about "room 7"; see lifecycle.consider_incoming), so
            # when this one has identifiers, let SQLite drop rows that lack them.
            identifiers = sorted(extract_values(flat_content)[1])
            others = connection.execute(
                """
                SELECT id, content, confidence FROM memories
                WHERE state = 'active' AND id != ? {}
                ORDER BY updated_at DESC LIMIT 2000
                """.format("".join(" AND instr(content, ?) > 0" for _ in identifiers)),
                (memory_id, *identifiers),
            ).fetchall()
            lifecycle = self._apply_incoming_lifecycle(
                connection,
                new_id=memory_id,
                new_content=flat_content,
                new_confidence=float(confidence),
                others=others,
                source=source,
                timestamp=timestamp,
            )
            cap = _max_active()
            evicted = self._enforce_capacity(connection, cap, keep_id=memory_id) if cap else []
            # Last, so a correction that replaced an older fact, or an eviction the person
            # opted into, has already made its room. Raising here rolls the whole write
            # back: the memory, its events, and any conflict it opened.
            room = getattr(self._backend, "room", lambda _connection, **_: None)(connection, memory_id=memory_id)
            if room is not None and room[0] > room[1]:
                raise _StoreFull(room[0] - 1, room[1], room[2])
            room_note = plans.nearly_full_note(*room) if room is not None else None

        result = {
            "decision": decision,
            "memory_id": memory_id,
            "content": clean_content,
            "category": category,
            "importance": importance,
            "confidence": confidence,
            "protected": must_protect,
            "reason": reason,
        }
        result.update(lifecycle)
        result["evicted_memory_ids"] = evicted
        if room_note:
            result["room_note"] = room_note
        if lifecycle.get("replaced_memory_id"):
            result["reason"] = (
                f"{reason} Replaced {lifecycle['replaced_memory_id']}: "
                f"{lifecycle['lifecycle_reason']}"
            )
        elif lifecycle.get("conflict_id"):
            result["reason"] = (
                f"{reason} Possible conflict with an existing memory; marked for review "
                f"(conflict {lifecycle['conflict_id']})."
            )
        if evicted:
            result["reason"] += (
                f" Capacity limit reached: {len(evicted)} low-value unprotected "
                "memor{} evicted (restorable).".format("y was" if len(evicted) == 1 else "ies were")
            )
        return result

    def _skip_read_only(
        self, connection: Any, row: Any, content_bytes: int, source: str
    ) -> dict[str, Any]:
        """The incoming fact is already held, in a memory this call may not change.

        A store several people share can show a writer a memory someone else curates.
        Merging into it would be refused or silently dropped by the store, and a second
        copy would repeat a fact everyone already reads, so the write is a SKIP: one
        event against the matched memory, and no memory changed.
        """

        self._record_event(
            connection, "SKIP", row["id"], SKIP_READ_ONLY_REASON, content_bytes, source
        )
        return {
            "decision": "SKIP",
            "memory_id": row["id"],
            "content": row["content"],
            "category": row["category"],
            "importance": float(row["importance"]),
            "confidence": float(row["confidence"]),
            "protected": bool(row["protected"]),
            "reason": SKIP_READ_ONLY_REASON,
        }

    @staticmethod
    def _protection_rule(category: str, importance: float, anchored: bool, routine: bool) -> bool:
        """Which memories are protected without being asked.

        - safety and decision: always.
        - routine entries (the third or later memory whose wording differs from recent
          ones only in its numbers): never automatically.
        - project: only with a durable anchor -- a date, amount, deadline, decision or
          constraint -- and importance >= 0.8.
        - everything else: importance >= 0.8.
        Anything can still be protected explicitly with protect().
        """

        if category in {"decision", "safety"}:
            return True
        if routine:
            return False
        if category == "project":
            return anchored and importance >= 0.8
        return importance >= 0.8

    def _enforce_capacity(
        self, connection: sqlite3.Connection, cap: int, keep_id: str | None = None
    ) -> list[str]:
        """Evict down to `cap` active memories, least valuable first. Protected
        memories, open-conflict participants and the memory just written are
        never evicted. If only these remain, the target can be exceeded.

        Order: routine entries first (a memory that shares its wording apart from numbers
        with 2+ other active ones), oldest of each series first; then the one-off
        memories least likely to be needed again. "Least likely to be needed" was
        never-recalled, then lowest importance, then oldest, which read every memory
        nobody had searched for as equally worthless: a hard constraint saved once and
        never looked up again has no recalls to show, and it was among the first to go. It is now what kind of memory it
        is, how often and how recently it has come up, and whether it states a rule, a
        deadline or a commitment. A rare fact therefore outlives hundreds of routine log
        lines even when its category scores lower. Eviction is a state change, recorded
        as an EVICT event, and restore() brings a memory back.
        """

        active = int(
            connection.execute("SELECT COUNT(*) FROM memories WHERE state = 'active'").fetchone()[0]
        )
        overflow = active - cap
        if overflow <= 0:
            return []
        rows = connection.execute(
            """
            SELECT id, content, normalized_content, importance, protected, source, created_at,
                   updated_at, last_used_at, COALESCE(restated_count, 0) AS restated_count,
                   COALESCE(recall_count, 0) AS recall_count
            FROM memories WHERE state = 'active'
            """
        ).fetchall()
        now = retention.parse_time(_now()) or datetime.now(timezone.utc)
        templates = Counter(_template(row["normalized_content"]) for row in rows)
        # A confidence review promises both sides remain available. Eviction must
        # not undo that decision immediately, or on a later unrelated write.
        unresolved = {str(row[0]) for row in connection.execute("""
            SELECT old_memory_id FROM memory_relations WHERE status = 'open'
            UNION SELECT new_memory_id FROM memory_relations WHERE status = 'open'
        """)}
        candidates = [row for row in rows if not row["protected"]
                      and row["id"] != keep_id and row["id"] not in unresolved]

        def value(row: sqlite3.Row) -> tuple:
            siblings = templates[_template(row["normalized_content"])] - 1
            routine = siblings >= ROUTINE_MIN_SIBLINGS
            if routine:
                # Within a routine series the entries are interchangeable, including
                # the first two (scored before the series was recognisable): oldest go.
                return (0, 0.0, str(row["updated_at"]))
            text = flat(str(row["content"]))
            uses = int(row["recall_count"] or 0) + int(row["restated_count"] or 0)
            kept_for = (
                retention.SALIENCE_WEIGHT * float(row["importance"])
                + USE_KEEP * math.log1p(uses)
                + RECENCY_KEEP * retention.row_activation(row, now)
            )
            if _DURABLE_ANCHOR.search(text):
                kept_for += ANCHOR_KEEP
            return (1, kept_for, str(row["updated_at"]))

        candidates.sort(key=value)
        timestamp = _now()
        evicted: list[str] = []
        for row in candidates[:overflow]:
            siblings = templates[_template(row["normalized_content"])] - 1
            connection.execute(
                "UPDATE memories SET state = 'evicted', updated_at = ? WHERE id = ?",
                (timestamp, row["id"]),
            )
            self._record_event(
                connection,
                "EVICT",
                row["id"],
                (
                    f"Capacity limit of {cap} active memories reached (MEMORYSAFE_MAX_ACTIVE). "
                    f"Evicted as the least valuable unprotected memory: "
                    f"{'routine, ' + str(siblings) + ' similar entries' if siblings >= ROUTINE_MIN_SIBLINGS else 'one-off'}, "
                    f"recalled {row['recall_count']} time(s), importance {float(row['importance']):.2f}. "
                    "Restore brings it back."
                ),
                source="capacity",
            )
            evicted.append(str(row["id"]))
        return evicted

    def find(self, query: str, limit: int, record: bool = True) -> list[dict[str, Any]]:
        query_normalized = _normalize(query)
        query_terms = set(_match_terms(query))
        rule_terms = context_terms(set(_content_terms(query)), _content_terms)
        # Single digits never survived _content_terms (len > 1), so "room 7" searched
        # for "room" alone and returned rooms 4, 5 and 6. Numbers only boost; they do
        # not widen the candidate set.
        query_numbers = _number_tokens(query_normalized)
        query_padded = f" {query_normalized} "
        shape = _question_shape(query)
        named = _named_in_query(query)
        if query_normalized and not query_terms:
            # Nothing but stopwords: no basis to return anything.
            query_normalized = ""
        active_total = 0
        with self._session() as connection:
            if query_terms:
                # Previously this took the top 1000 by protection, importance and
                # recency and scored only those. Past a thousand memories anything
                # ranked below the cut became permanently unfindable — still stored,
                # still counted, still "protected", and impossible to recall. Narrow by
                # the words actually being searched for instead of by rank, so the
                # candidate set can never silently exclude the answer.
                #
                # Each word is looked for in the memory's text and in its search words.
                # Both stems of a word are tried, because the stored text is not stemmed:
                # "enemies" is found by "enemi" and "enemy" by "enemy".
                like_terms = sorted(query_terms | _content_terms(query))
                clause = " OR ".join(
                    "normalized_content LIKE ? OR search_terms LIKE ?" for _ in like_terms
                )
                params: list[Any] = []
                for term in like_terms:
                    params.extend((f"%{term}%", f"%{term}%"))
                if rule_terms:
                    rule_clause = " OR ".join("normalized_content LIKE ?" for _ in rule_terms)
                    clause += (
                        " OR (category IN ('preference', 'decision') AND ("
                        + rule_clause + "))"
                    )
                    params.extend(f"%{term}%" for term in sorted(rule_terms))
                rows = connection.execute(
                    f"SELECT * FROM memories WHERE state = 'active' AND ({clause})",
                    params,
                ).fetchall()
                # How rare a word is needs the size of the store it is rare in.
                active_total = int(connection.execute(
                    "SELECT COUNT(*) FROM memories WHERE state = 'active'"
                ).fetchone()[0])
            else:
                # Browsing with no query: rank order is the right answer, and a cap is
                # honest because the caller asked for "recent and important".
                rows = connection.execute(
                    """
                    SELECT * FROM memories
                    WHERE state = 'active'
                    ORDER BY protected DESC, importance DESC, updated_at DESC
                    LIMIT 1000
                    """
                ).fetchall()
            # Read on the same connection: open conflicts are few (indexed by status),
            # and a second connection per search cost more than the query.
            open_relations = connection.execute(
                "SELECT id, old_memory_id, new_memory_id FROM memory_relations WHERE status = 'open'"
            ).fetchall()

        scored: list[tuple[float, sqlite3.Row]] = []
        context_candidates: list[tuple[sqlite3.Row, set[str]]] = []
        if query_normalized:
            # First pass: which query words each candidate holds, and how well.
            held: list[dict[str, float]] = []
            all_terms: list[frozenset[str]] = []
            found_in = dict.fromkeys(query_terms, 0)
            for row in rows:
                normalized_row = str(row["normalized_content"])
                terms = _match_terms(normalized_row)
                keywords = str(row["search_terms"] or "")
                if keywords:
                    terms = terms | _match_terms(keywords)
                    normalized_row = f"{normalized_row} {keywords}"
                all_terms.append(terms)
                matches: dict[str, float] = {}
                for term in query_terms:
                    if term in terms:
                        matches[term] = 1.0
                        continue
                    best = max((_fuzzy(term, other) for other in terms), default=0.0)
                    if best:
                        matches[term] = best
                    elif len(term) >= 3 and term in normalized_row:
                        # Languages without spaces — Japanese, Chinese — put a whole
                        # sentence in one token, so a term never matches by equality and
                        # the memory becomes storable but unfindable. Containment also
                        # finds a word inside a compound ("light" in "lighthouse").
                        matches[term] = 1.0
                held.append(matches)
                for term in matches:
                    found_in[term] += 1
            total = max(active_total, len(rows), 1)
            weight = {
                term: math.log(1.0 + (total - count + 0.5) / (count + 0.5))
                for term, count in found_in.items()
            }
            heaviest_found = max((weight[t] for t, count in found_in.items() if count), default=1.0)
            # In a store of a handful of memories every word is "rare", so rarity says
            # nothing and an absent word keeps its full weight: one shared word out of
            # three ("pharmacy close" against "closes 4 November") is then not enough.
            absent = ABSENT_WORD_WEIGHT if total >= SMALL_STORE else 1.0
            for term, count in found_in.items():
                if not count:
                    weight[term] = min(weight[term], absent * heaviest_found)
            total_weight = sum(weight.values()) or 1.0

            for row, matches, content_terms in zip(rows, held, all_terms):
                covered = sum(weight[term] * strength for term, strength in matches.items()) / total_weight
                coverage = len(matches) / len(query_terms)
                # Relevance has to clear the bar on its own. Importance used to be inside
                # the threshold test, and at a typical importance of 0.85 its term alone
                # exceeded the cut — so every stored memory was returned for every query,
                # relevant or not. Importance now only breaks ties between memories that
                # already matched.
                # Holding half the query's words, and at least two of them, is a match
                # whatever the weights say: in a small store one rare word can outweigh
                # two shared ones ("daily standup 9am" against the 10am note).
                dropped = covered < RELEVANCE_BAR and not (len(matches) >= 2 and coverage >= 0.5)
                if not dropped and named and not (
                    named & content_terms
                    or any(_fuzzy(name, other) for name in named for other in content_terms)
                ):
                    # The question names something; this memory names none of it.
                    dropped = True
                row_numbers = _number_tokens(str(row["normalized_content"]))
                exact = len(query_numbers & row_numbers) / len(query_numbers) if query_numbers else 0.0
                if not dropped and query_numbers and row_numbers and not exact and len(matches) <= 1:
                    # "bug 305" is not answered by the note about bug 212.
                    dropped = True
                if dropped:
                    if row["category"] in {"preference", "decision"} and rule_terms & _content_terms(
                        str(row["normalized_content"])
                    ):
                        context_candidates.append((row, _content_terms(str(row["normalized_content"]))))
                    continue
                # Only a tiebreak: too small to pull an irrelevant memory over the bar,
                # big enough to separate two memories that matched equally well.
                score = (
                    (0.8 * covered)
                    + (0.2 * coverage)
                    + (0.1 * float(row["importance"]))
                    + (0.08 * _shape_bonus(shape, flat(str(row["content"]))))
                )
                if query_numbers:
                    score += 0.25 * exact
                    if row_numbers and not exact:
                        score -= 0.05
                    if exact and len(query_normalized.split()) > 1 and query_padded in f" {row['normalized_content']} ":
                        score += 0.1
                scored.append((score, row))
        else:
            scored = [(float(row["importance"]), row) for row in rows]

        # Supplement an actual answer, never invent one for an unmatched query.
        # Preferences live in the user's personal layer on Hosted. Decisions also
        # need a shared query anchor with a directly relevant memory (e.g. a project
        # name); merely mentioning CSS must not pull in another project's rules.
        # No new connection: the candidate query above uses the backend's normal
        # read scope, including Hosted's user/project/organization RLS policies.
        if scored and context_candidates:
            direct_anchors = set().union(*(
                query_terms & _match_terms(str(row["normalized_content"]))
                for _, row in scored
            )) - rule_terms
            for row, terms in context_candidates:
                if row["category"] == "decision" and not (terms & direct_anchors):
                    continue
                # Below every qualifying lexical result, including after importance
                # tie-breaking. Bounded by the caller's limit just like direct hits.
                score = 0.02 + 0.01 * len(terms & rule_terms) / len(rule_terms)
                scored.append((score, row))

        scored.sort(key=lambda item: (item[0], item[1]["updated_at"]), reverse=True)
        flags = self._conflict_flags(scored, limit, open_relations)
        if flags:
            scored.sort(key=lambda item: (item[0], item[1]["updated_at"]), reverse=True)
        if record and scored[:limit]:
            # Recall is the benefit. Storing memories nobody ever reads back is cost with
            # no return, and until now nothing recorded whether a memory was ever used —
            # so neither the dashboard nor the user could tell the difference.
            surfaced = scored[:limit]
            recalled_bytes = sum(len(str(row["content"]).encode("utf-8")) for _, row in surfaced)
            with self._session() as connection:
                self._record_event(
                    connection,
                    "RECALL",
                    None,
                    # The count, never the words. A search is the person's own text, and
                    # this log outlives every memory it found: the query used to be written
                    # here, where forgetting a memory could not reach it.
                    f"Recalled {len(surfaced)} memories.",
                    content_bytes=recalled_bytes,
                    source="recall",
                )
                used_at = _now()
                connection.executemany(
                    "UPDATE memories SET recall_count = COALESCE(recall_count, 0) + 1, "
                    "last_used_at = ? WHERE id = ?",
                    [(used_at, row["id"]) for _, row in surfaced],
                )
                self._prune_recall_events(connection)
        return [
            {
                "memory_id": row["id"],
                "content": row["content"],
                "category": row["category"],
                "importance": float(row["importance"]),
                "confidence": float(row["confidence"]),
                "protected": bool(row["protected"]),
                "match_score": round(score, 3),
                "updated_at": row["updated_at"],
                "needs_review": row["id"] in flags,
                "open_conflict_ids": flags.get(row["id"], {}).get("ids", []),
                "review_note": flags.get(row["id"], {}).get("note"),
            }
            for score, row in scored[:limit]
        ]

    def recent(self, limit: int) -> list[dict[str, Any]]:
        """The newest active memories, newest first, without counting as recall.

        The dashboard's "Recent memories" and the health tool used find("", 6), which ranks
        by protection and importance and records a recall. So the list labelled LATEST showed
        the six most important memories, never the one just saved, and every dashboard load
        or refresh -- and every health call -- counted as a search that used those six,
        inflating "memory searches", "memories used" and "most used" (reported 17 Oct 2026).

        Timestamps are whole seconds, so memories saved within one second tied, and the tie
        came back in storage order: oldest first. rowid breaks it -- SQLite's own, and an
        identity column of that name on Postgres (pg_migrations/0005_memories_rowid.sql) --
        both increasing with every insert.
        """

        with self._session() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memories
                WHERE state = 'active'
                ORDER BY updated_at DESC, created_at DESC, rowid DESC
                LIMIT ?
                """,
                (max(0, int(limit)),),
            ).fetchall()
            open_relations = connection.execute(
                "SELECT id, old_memory_id, new_memory_id FROM memory_relations WHERE status = 'open'"
            ).fetchall()
        scored = [(float(row["importance"]), row) for row in rows]
        flags = self._conflict_flags(scored, limit, open_relations)
        return [
            {
                "memory_id": row["id"],
                "content": row["content"],
                "category": row["category"],
                "importance": float(row["importance"]),
                "confidence": float(row["confidence"]),
                "protected": bool(row["protected"]),
                "match_score": round(score, 3),
                "updated_at": row["updated_at"],
                "needs_review": row["id"] in flags,
                "open_conflict_ids": flags.get(row["id"], {}).get("ids", []),
                "review_note": flags.get(row["id"], {}).get("note"),
            }
            for score, row in scored
        ]

    def _conflict_flags(
        self,
        scored: list[tuple[float, sqlite3.Row]],
        limit: int,
        open_relations: list[sqlite3.Row],
    ) -> dict[str, dict[str, Any]]:
        """Mark results that sit in an open conflict, and keep the older side of a
        conflict from outranking the newer one unless the newer is less trusted.

        A contradiction left open used to come back from find as two plain facts --
        often the stale one first -- with nothing to say either was in question.
        Mutates `scored` scores in place; returns memory_id -> {ids, note}.
        """

        if not open_relations or not scored:
            return {}
        window = {str(row["id"]) for _, row in scored[: max(limit * 3, limit + 10)]}
        relations = [
            rel for rel in open_relations
            if str(rel["old_memory_id"]) in window or str(rel["new_memory_id"]) in window
        ]
        if not relations:
            return {}
        index = {str(row["id"]): position for position, (_, row) in enumerate(scored)}
        flags: dict[str, dict[str, Any]] = {}

        def flag(memory_id: str, conflict_id: int, note: str) -> None:
            entry = flags.setdefault(memory_id, {"ids": [], "note": None})
            entry["ids"].append(conflict_id)
            entry["note"] = note if entry["note"] is None else f"{entry['note']} {note}"

        for rel in relations:
            old_id, new_id, cid = str(rel["old_memory_id"]), str(rel["new_memory_id"]), int(rel["id"])
            old_pos, new_pos = index.get(old_id), index.get(new_id)
            old_conf = float(scored[old_pos][1]["confidence"]) if old_pos is not None else None
            new_conf = float(scored[new_pos][1]["confidence"]) if new_pos is not None else None
            if old_pos is not None and new_pos is not None:
                (old_score, old_row), (new_score, _) = scored[old_pos], scored[new_pos]
                if new_conf >= old_conf and old_score >= new_score:
                    scored[old_pos] = (new_score - 0.001, old_row)
                elif new_conf < old_conf and new_score >= old_score:
                    # The less trusted side stays below the one it disputes. Equal scores
                    # used to fall to the newer one whenever the two saves were a second
                    # apart, and to the older one when they were not.
                    scored[new_pos] = (old_score - 0.001, scored[new_pos][1])
            if old_pos is not None:
                if new_conf is not None and new_conf < old_conf:
                    note = (f"Conflict {cid} open: a newer, lower-confidence ({new_conf:.2f}) "
                            f"memory {new_id} disagrees with this one; not yet decided.")
                else:
                    note = (f"Conflict {cid} open: may be outdated -- newer memory {new_id} "
                            "disagrees; not yet decided.")
                flag(old_id, cid, note)
            if new_pos is not None:
                flag(new_id, cid, f"Conflict {cid} open: disagrees with older memory {old_id}; "
                                  "not yet confirmed.")
        return flags

    def forget(self, memory_id: str, confirm: bool = False) -> dict[str, Any]:
        timestamp = _now()
        with self._session() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
            if row is None:
                return {
                    "memory_id": memory_id,
                    "forgotten": False,
                    "reason": "No memory with that ID was found.",
                }
            if not self._backend.writable(row):
                return {
                    "memory_id": memory_id,
                    "forgotten": False,
                    "reason": READ_ONLY_REASON,
                }
            if row["state"] == "deleted":
                return {
                    "memory_id": memory_id,
                    "forgotten": True,
                    "reason": "That memory was already forgotten.",
                }
            if row["protected"] and not confirm:
                return {
                    "memory_id": memory_id,
                    "forgotten": False,
                    "needs_confirmation": True,
                    "reason": (
                        "Nothing was changed. This memory is protected; call again with "
                        "confirm=true after the user agrees to forget it."
                    ),
                }
            connection.execute(
                "UPDATE memories SET state = 'deleted', deleted_at = ?, updated_at = ? WHERE id = ?",
                (timestamp, timestamp, memory_id),
            )
            self._record_event(
                connection,
                "FORGET",
                memory_id,
                "User requested that this memory be forgotten."
                + (" It was protected; the user confirmed." if row["protected"] else ""),
            )
            # A conflict is a question about two memories. Once one of them has left
            # recall the question cannot be answered and cannot be acted on, but it
            # stayed 'open' forever and kept counting against the review queue --
            # pointing at rows the user can no longer see in normal recall.
            closed = connection.execute(
                """
                UPDATE memory_relations
                SET status = 'closed',
                    resolved_at = ?,
                    reason = reason || ' Closed automatically: one side was forgotten.'
                WHERE status = 'open'
                  AND (old_memory_id = ? OR new_memory_id = ?)
                """,
                (timestamp, memory_id, memory_id),
            ).rowcount
        return {
            "memory_id": memory_id,
            "forgotten": True,
            "conflicts_closed": int(closed or 0),
            "reason": (
                "The memory was removed from active recall. It was not permanently erased; "
                "its content and decision history remain inspectable."
            ),
        }

    def _apply_incoming_lifecycle(
        self,
        connection: sqlite3.Connection,
        *,
        new_id: str,
        new_content: str,
        others: list[sqlite3.Row],
        source: str,
        timestamp: str,
        new_confidence: float = 1.0,
    ) -> dict[str, Any]:
        empty = {
            "lifecycle": "none",
            "replaced_memory_id": None,
            "conflict_id": None,
            "lifecycle_reason": None,
        }
        # `others` holds three columns and the backend judges a whole row, so a
        # contradicted row is read in full before it is asked about.
        verdict = consider_incoming(
            new_content,
            others,
            writable=lambda row: self._backend.writable(
                connection.execute("SELECT * FROM memories WHERE id = ?", (row["id"],)).fetchone()
            ),
        )
        if verdict is None:
            return empty
        old = verdict["old"]
        old_id = str(old["id"])
        old_confidence = float(old["confidence"])
        if verdict["action"] == "contradict" and new_confidence + 1e-9 < old_confidence:
            # A weaker source must not silently overwrite a stronger one: an agent's
            # guess (0.85) replaced a fact the user stated outright (0.95). Keep both
            # in recall, flagged, and let a person decide.
            verdict = dict(verdict)
            verdict["action"] = "review"
            verdict["reason"] = (
                f"{verdict['reason']} Not applied automatically: the new write has lower "
                f"confidence ({new_confidence:.2f}) than the existing fact ({old_confidence:.2f})."
            )
        if verdict["action"] == "contradict" and not self._backend.may_replace(
            connection.execute("SELECT * FROM memories WHERE id = ?", (old_id,)).fetchone(),
            connection.execute("SELECT * FROM memories WHERE id = ?", (new_id,)).fetchone(),
        ):
            # Seen by different people: a private note retired a memory a whole team relied
            # on, for a replacement none of them could see. A person decides instead.
            verdict = dict(verdict)
            verdict["action"] = "review"
            verdict["reason"] = (
                f"{verdict['reason']} Not applied automatically: these two memories are not "
                "shared with the same people."
            )
        if verdict["action"] == "contradict":
            connection.execute(
                "UPDATE memories SET state = 'superseded', updated_at = ? WHERE id = ?",
                (timestamp, old_id),
            )
            relation_id = record_relation(
                connection,
                old_memory_id=old_id,
                new_memory_id=new_id,
                decision="SUPERSEDE",
                status="resolved",
                reason=verdict["reason"],
                evidence=verdict["evidence"],
                confidence=verdict["confidence"],
                source=source,
                created_at=timestamp,
            )
            self._record_event(
                connection,
                "SUPERSEDE",
                old_id,
                f"{verdict['reason']} Evidence: {verdict['evidence']}. Replaced by {new_id}.",
                source=source,
            )
            return {
                "lifecycle": "superseded_previous",
                "replaced_memory_id": old_id,
                "conflict_id": relation_id,
                "lifecycle_reason": verdict["reason"],
            }
        relation_id = record_relation(
            connection,
            old_memory_id=old_id,
            new_memory_id=new_id,
            decision="REVIEW",
            status="open",
            reason=verdict["reason"],
            evidence=verdict["evidence"],
            confidence=verdict["confidence"],
            source=source,
            created_at=timestamp,
        )
        self._record_event(
            connection,
            "REVIEW",
            old_id,
            f"{verdict['reason']} Evidence: {verdict['evidence']}. New memory {new_id}.",
            source=source,
        )
        return {
            "lifecycle": "needs_review",
            "replaced_memory_id": None,
            "conflict_id": relation_id,
            "lifecycle_reason": verdict["reason"],
        }

    def _may_resolve(
        self, connection: Any, relation: Any, action: str, old_id: str, new_id: str
    ) -> bool:
        """May this call answer the conflict `relation` with `action`?

        In a store several people share, a conflict, or a memory it names, can be visible
        to someone who may not change it, or a memory it names not visible at all, and the
        store drops such an update without an error. Answering anyway told a member "the
        prior fact is back in active recall" when nothing had moved. So every answer needs
        the conflict itself writable, both memories in view, and each memory this answer
        would actually change writable: keep_both, restore and revert move only the rows
        whose state they change, so dismissing one's own review of a memory one only reads
        (keep_both on an active memory) still works. With every row writable, as in one
        person's file, this is always true.
        """

        if not self._backend.writable(relation):
            return False
        old = connection.execute("SELECT * FROM memories WHERE id = ?", (old_id,)).fetchone()
        new = connection.execute("SELECT * FROM memories WHERE id = ?", (new_id,)).fetchone()
        if old is None or new is None:
            return False
        if action == "supersede":
            changed = [old]
        elif action == "keep_both":
            changed = [m for m in (old, new) if m["state"] == "superseded"]
        elif action == "revert":
            changed = [old] if old["state"] != "active" else []
            changed += [new] if new["state"] == "active" else []
        else:  # restore
            changed = [old] if old["state"] == "superseded" else []
        return all(self._backend.writable(memory) for memory in changed)

    def _relations_for(self, memory_id: str) -> list[dict[str, Any]]:
        with self._session() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memory_relations
                WHERE old_memory_id = ? OR new_memory_id = ?
                ORDER BY id
                """,
                (memory_id, memory_id),
            ).fetchall()
        return [
            {
                "conflict_id": int(row["id"]),
                "old_memory_id": str(row["old_memory_id"]),
                "new_memory_id": str(row["new_memory_id"]),
                "decision": str(row["decision"]),
                "status": str(row["status"]),
                "reason": str(row["reason"]),
                "evidence": str(row["evidence"]),
                "confidence": float(row["confidence"]),
                "source": str(row["source"]),
                "created_at": str(row["created_at"]),
                "resolved_at": row["resolved_at"],
            }
            for row in rows
        ]

    def inspect_memory(self, memory_id: str) -> dict[str, Any]:
        """Any state: active, superseded, or forgotten. Not limited to recall."""
        return self.explain(memory_id)

    def review_conflicts(self, include_resolved: bool = False) -> dict[str, Any]:
        with self._session() as connection:
            if include_resolved:
                rows = connection.execute(
                    "SELECT * FROM memory_relations ORDER BY id DESC LIMIT 50"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM memory_relations WHERE status = 'open' ORDER BY id DESC"
                ).fetchall()
            items = []
            for row in rows:
                old = connection.execute(
                    "SELECT id, content, state, protected FROM memories WHERE id = ?",
                    (row["old_memory_id"],),
                ).fetchone()
                new = connection.execute(
                    "SELECT id, content, state, protected FROM memories WHERE id = ?",
                    (row["new_memory_id"],),
                ).fetchone()
                items.append(
                    {
                        "conflict_id": int(row["id"]),
                        "decision": str(row["decision"]),
                        "status": str(row["status"]),
                        "reason": str(row["reason"]),
                        "evidence": str(row["evidence"]),
                        "confidence": float(row["confidence"]),
                        "source": str(row["source"]),
                        "created_at": str(row["created_at"]),
                        "old": None
                        if old is None
                        else {
                            "memory_id": str(old["id"]),
                            "content": str(old["content"]),
                            "state": str(old["state"]),
                            "protected": bool(old["protected"]),
                        },
                        "new": None
                        if new is None
                        else {
                            "memory_id": str(new["id"]),
                            "content": str(new["content"]),
                            "state": str(new["state"]),
                            "protected": bool(new["protected"]),
                        },
                    }
                )
        return {"count": len(items), "conflicts": items}

    def resolve_conflict(
        self, conflict_id: int, action: str, confirm: bool = False
    ) -> dict[str, Any]:
        """action: supersede | keep_both | restore | revert. All need confirm=True.

        - supersede: the newer memory wins; the older leaves recall.
        - keep_both: both are true; both stay in recall and the conflict is closed.
        - restore:   put the older memory back; the question stays OPEN and flagged
                     until someone picks supersede, keep_both or revert.
        - revert:    the newer update was wrong. Reject it and put the older fact
                     back, in one step.
        """

        action = action.strip().lower()
        if action not in {"supersede", "keep_both", "restore", "revert"}:
            return {
                "resolved": False,
                "reason": "Action must be supersede, keep_both, restore, or revert.",
            }
        if not confirm:
            return {
                "resolved": False,
                "needs_confirmation": True,
                "reason": (
                    "Nothing was changed. Call again with confirm=true after the user "
                    "agrees. supersede removes the older memory from recall; restore "
                    "puts a superseded memory back and keeps the conflict open; "
                    "keep_both leaves both active; revert rejects the newer update and "
                    "puts the older fact back."
                ),
            }
        timestamp = _now()
        with self._session() as connection:
            row = connection.execute(
                "SELECT * FROM memory_relations WHERE id = ?", (conflict_id,)
            ).fetchone()
            if row is None:
                return {"resolved": False, "reason": "No conflict with that ID was found."}
            old_id = str(row["old_memory_id"])
            new_id = str(row["new_memory_id"])
            if not self._may_resolve(connection, row, action, old_id, new_id):
                return {"resolved": False, "reason": READ_ONLY_REASON}

            def settle(decision: str, status: str) -> None:
                connection.execute(
                    """
                    UPDATE memory_relations SET decision = ?, status = ?, resolved_at = ?
                    WHERE id = ?
                    """,
                    (decision, status, None if status == "open" else timestamp, conflict_id),
                )

            if action == "supersede":
                connection.execute(
                    "UPDATE memories SET state = 'superseded', updated_at = ? WHERE id = ?",
                    (timestamp, old_id),
                )
                settle("SUPERSEDE", "resolved")
                self._record_event(
                    connection,
                    "SUPERSEDE",
                    old_id,
                    f"User confirmed supersession. Replaced by {new_id}.",
                )
                return {
                    "resolved": True,
                    "action": "supersede",
                    "old_memory_id": old_id,
                    "new_memory_id": new_id,
                    "conflict_status": "resolved",
                    "reason": "The older memory was removed from active recall and kept for inspection.",
                }
            if action == "keep_both":
                # Only un-supersede. Forgetting is a direct instruction from the user and
                # resolving an unrelated-looking conflict must never quietly undo it --
                # this revived two deleted memories, left their deleted_at set, and put
                # them back into recall without anyone asking. memorysafe_restore is the
                # explicit, confirmed path back from forgotten.
                connection.execute(
                    """
                    UPDATE memories SET state = 'active', updated_at = ?
                    WHERE id IN (?, ?) AND state = 'superseded'
                    """,
                    (timestamp, old_id, new_id),
                )
                settle("KEEP_BOTH", "resolved")
                self._record_event(
                    connection,
                    "KEEP_BOTH",
                    old_id,
                    f"User kept both memories active. Other id {new_id}.",
                )
                return {
                    "resolved": True,
                    "action": "keep_both",
                    "old_memory_id": old_id,
                    "new_memory_id": new_id,
                    "conflict_status": "resolved",
                    "reason": "Both memories remain in active recall.",
                }
            if action == "revert":
                connection.execute(
                    """
                    UPDATE memories SET state = 'active', deleted_at = NULL, updated_at = ?
                    WHERE id = ? AND state != 'active'
                    """,
                    (timestamp, old_id),
                )
                connection.execute(
                    """
                    UPDATE memories SET state = 'rejected', updated_at = ?
                    WHERE id = ? AND state = 'active'
                    """,
                    (timestamp, new_id),
                )
                settle("REVERT", "resolved")
                self._record_event(
                    connection,
                    "REJECT",
                    new_id,
                    f"User rejected this update as wrong (conflict {conflict_id}). "
                    f"The prior fact {old_id} is back in recall.",
                )
                self._record_event(
                    connection,
                    "RESTORE",
                    old_id,
                    f"Restored because the update {new_id} that replaced it was rejected "
                    f"(conflict {conflict_id}).",
                )
                return {
                    "resolved": True,
                    "action": "revert",
                    "old_memory_id": old_id,
                    "new_memory_id": new_id,
                    "conflict_status": "resolved",
                    "reason": "The newer update was rejected and the prior fact is back in active recall.",
                }
            # Same guard as keep_both: this restores a memory that was superseded by
            # the conflict, never one the user chose to forget.
            connection.execute(
                """
                UPDATE memories SET state = 'active', updated_at = ?
                WHERE id = ? AND state = 'superseded'
                """,
                (timestamp, old_id),
            )
            new_state = connection.execute(
                "SELECT state FROM memories WHERE id = ?", (new_id,)
            ).fetchone()
            both_active = new_state is not None and new_state["state"] == "active"
            # Both facts active with no flag was the old outcome: a contradiction that
            # looked settled. While both are in recall the question stays open.
            settle("RESTORE", "open" if both_active else "restored")
            self._record_event(
                connection,
                "RESTORE",
                old_id,
                f"User restored this memory to active recall. It had been replaced by {new_id}."
                + (" Both are active, so the conflict stays open." if both_active else ""),
            )
        return {
            "resolved": True,
            "action": "restore",
            "old_memory_id": old_id,
            "new_memory_id": new_id,
            "conflict_status": "open" if both_active else "restored",
            "reason": "The older memory is back in active recall."
            + (
                " The newer one is still active, so the conflict stays open and both are "
                "flagged in recall until you choose supersede, keep_both or revert."
                if both_active
                else ""
            ),
        }

    def protect(self, memory_id: str, protected: bool = True, reason: str = "") -> dict[str, Any]:
        """Explicitly protect (or unprotect) one memory. Audited in its history."""

        timestamp = _now()
        with self._session() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
            if row is None:
                return {
                    "memory_id": memory_id,
                    "changed": False,
                    "protected": False,
                    "reason": "No memory with that ID was found.",
                }
            if not self._backend.writable(row):
                return {
                    "memory_id": memory_id,
                    "changed": False,
                    "protected": bool(row["protected"]),
                    "reason": READ_ONLY_REASON,
                }
            if bool(row["protected"]) == protected:
                return {
                    "memory_id": memory_id,
                    "changed": False,
                    "protected": protected,
                    "reason": f"That memory was already {'protected' if protected else 'unprotected'}.",
                }
            connection.execute(
                "UPDATE memories SET protected = ?, updated_at = ? WHERE id = ?",
                (int(protected), timestamp, memory_id),
            )
            why = reason.strip() or (
                "You asked for this memory to be protected."
                if protected
                else "You asked for protection to be removed."
            )
            self._record_event(connection, "PROTECT" if protected else "UNPROTECT", memory_id, why)
        return {
            "memory_id": memory_id,
            "changed": True,
            "protected": protected,
            "reason": (
                "Protected: it is never evicted, and forgetting it needs confirmation."
                if protected
                else "Protection removed: it is treated like any other memory again."
            ),
        }

    def restore(self, memory_id: str, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            return {
                "restored": False,
                "needs_confirmation": True,
                "memory_id": memory_id,
                "reason": "Nothing was changed. Call again with confirm=true after the user agrees.",
            }
        timestamp = _now()
        with self._session() as connection:
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
            if row is None:
                return {
                    "restored": False,
                    "memory_id": memory_id,
                    "reason": "No memory with that ID was found.",
                }
            if not self._backend.writable(row):
                return {
                    "restored": False,
                    "memory_id": memory_id,
                    "reason": READ_ONLY_REASON,
                }
            if row["state"] == "active":
                return {
                    "restored": True,
                    "memory_id": memory_id,
                    "reason": "That memory is already in active recall.",
                }
            connection.execute(
                "UPDATE memories SET state = 'active', deleted_at = NULL, updated_at = ? WHERE id = ?",
                (timestamp, memory_id),
            )
            reopened = self._reopen_conflicts(connection, memory_id, timestamp)
            connection.execute(
                """
                UPDATE memory_relations
                SET decision = 'RESTORE', status = 'restored', resolved_at = ?
                WHERE old_memory_id = ? AND status IN ('open', 'resolved')
                  AND id NOT IN ({})
                """.format(",".join("?" * len(reopened)) or "NULL"),
                (timestamp, memory_id, *reopened),
            )
            self._record_event(
                connection,
                "RESTORE",
                memory_id,
                f"User restored this memory to active recall (from {row['state']})."
                + (f" Reopened conflict(s) {', '.join(map(str, reopened))}." if reopened else ""),
            )
        return {
            "restored": True,
            "memory_id": memory_id,
            "reopened_conflicts": reopened,
            "reason": "The memory is back in active recall."
            + (
                f" {len(reopened)} conflict(s) with it are open again and flagged in recall."
                if reopened
                else ""
            ),
        }

    def _reopen_conflicts(
        self, connection: sqlite3.Connection, memory_id: str, timestamp: str
    ) -> list[int]:
        """A memory coming back brings its unanswered questions back with it.

        Forgetting one side closes a conflict, and restoring used to leave it closed:
        forget + restore silently resolved a contradiction nobody had decided. Any
        conflict with this memory whose other side is still active is reopened --
        whether it was closed by the forget, or had superseded this memory.
        """

        rows = connection.execute(
            """
            SELECT r.id, r.old_memory_id, r.new_memory_id, r.status, r.decision
            FROM memory_relations r
            WHERE (r.old_memory_id = ? OR r.new_memory_id = ?)
              AND (r.status = 'closed'
                   OR (r.status IN ('resolved', 'restored') AND r.decision IN ('SUPERSEDE', 'REVERT', 'RESTORE')))
            """,
            (memory_id, memory_id),
        ).fetchall()
        reopened: list[int] = []
        for rel in rows:
            other = rel["new_memory_id"] if rel["old_memory_id"] == memory_id else rel["old_memory_id"]
            state = connection.execute(
                "SELECT state FROM memories WHERE id = ?", (other,)
            ).fetchone()
            if state is None or state["state"] != "active":
                continue
            if rel["status"] != "closed" and rel["old_memory_id"] != memory_id and rel["decision"] != "REVERT":
                # This memory is the *newer* side of a finished replacement; bringing
                # it back does not reopen the question unless it had been rejected.
                continue
            connection.execute(
                """
                UPDATE memory_relations
                SET status = 'open', decision = 'REVIEW', resolved_at = NULL,
                    reason = reason || ' Reopened: a side was restored while the other is still active.'
                WHERE id = ?
                """,
                (rel["id"],),
            )
            reopened.append(int(rel["id"]))
        return reopened

    def health(self) -> dict[str, Any]:
        with self._session() as connection:
            memories = connection.execute(
                "SELECT * FROM memories WHERE state = 'active'"
            ).fetchall()
            events = connection.execute(
                """
                SELECT decision, source, COUNT(*) AS count, SUM(content_bytes) AS bytes
                FROM decision_events
                GROUP BY decision, source
                """
            ).fetchall()
            last_automatic_event = connection.execute(
                """
                SELECT decision, reason, created_at
                FROM decision_events
                WHERE source = 'automatic'
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            # Liveness is tracked separately from the health score on purpose. Every term
            # in the score measures the quality of what is already stored, so a store that
            # has stopped receiving anything keeps its score -- or improves it, since a
            # small tidy set scores well. Nothing in the score can fall when capture dies,
            # which is exactly when the user most needs to be told.
            last_capture_event = connection.execute(
                """
                SELECT created_at
                FROM decision_events
                WHERE decision IN ('STORE', 'PROTECT', 'MERGE')
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            superseded_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM memories WHERE state = 'superseded'"
                ).fetchone()[0]
            )
            evicted_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM memories WHERE state = 'evicted'"
                ).fetchone()[0]
            )
            open_reviews = int(
                connection.execute(
                    "SELECT COUNT(*) FROM memory_relations WHERE status = 'open'"
                ).fetchone()[0]
            )
            # A permanent erase whose file could not be rewritten yet. Only the store on
            # this computer has a file to rewrite; a backend without one never has this.
            pending_erase = getattr(self._backend, "erase_unfinished", None)
            erase_unfinished = bool(pending_erase(connection)) if pending_erase else False
            # The governance trail. Every number above this line -- counts, recall,
            # tokens -- is something any memory product can show. This is the part
            # that is only true of MemorySafe: a fact replaced by a later one, the
            # evidence for it written down, and a human able to reverse it. It was
            # being computed and shown nowhere.
            governance_rows = connection.execute(
                """
                SELECT r.id, r.decision, r.status, r.reason, r.evidence, r.created_at,
                       -- A forgotten side is named, never quoted: the trail showed the
                       -- text of a memory the person had taken out of recall, on the
                       -- dashboard and to any assistant that asked for health.
                       CASE WHEN o.state = 'deleted' THEN NULL ELSE o.content END AS old_content,
                       CASE WHEN n.state = 'deleted' THEN NULL ELSE n.content END AS new_content,
                       CASE WHEN o.state = 'deleted' OR n.state = 'deleted' THEN 1 ELSE 0 END AS forgotten_side
                FROM memory_relations r
                LEFT JOIN memories o ON o.id = r.old_memory_id
                LEFT JOIN memories n ON n.id = r.new_memory_id
                -- A conflict where both sides have been forgotten is not a live
                -- governance decision, it is litter from a deleted pair.
                WHERE o.state != 'deleted' OR n.state != 'deleted'
                ORDER BY r.id DESC
                LIMIT 8
                """
            ).fetchall()

        total = len(memories)
        protected = sum(bool(row["protected"]) for row in memories)
        active_bytes = sum(len(row["content"].encode("utf-8")) for row in memories)
        average_importance = (
            sum(float(row["importance"]) for row in memories) / total if total else 0.0
        )
        average_confidence = (
            sum(float(row["confidence"]) for row in memories) / total if total else 0.0
        )
        high_value = [row for row in memories if float(row["importance"]) >= 0.8]
        protected_high_value = sum(bool(row["protected"]) for row in high_value)
        protection_coverage = protected_high_value / len(high_value) if high_value else 1.0
        normalized_counts = Counter(row["normalized_content"] for row in memories)
        duplicates = sum(count - 1 for count in normalized_counts.values() if count > 1)
        duplicate_cleanliness = 1 - (duplicates / total) if total else 1.0
        quality = (average_importance + average_confidence) / 2 if total else 1.0
        # Open conflicts are unanswered questions about what is true; each one costs
        # points so the score cannot read "healthy" while contradictions pile up.
        conflict_penalty = min(30, 5 * open_reviews)
        # No score for an empty store. Every term defaults to perfect there, so it read
        # 100, and the first good memory saved then lowered it.
        health_score = max(0, round(
            100 * ((0.6 * quality) + (0.3 * protection_coverage) + (0.1 * duplicate_cleanliness))
        ) - conflict_penalty) if total else None

        decisions: Counter[str] = Counter()
        recall_events = 0
        recalled_bytes = 0
        for row in events:
            if row["decision"] == "RECALL":
                # Recall is not a governance decision and does not belong beside
                # STORE/PROTECT/FORGET; counting it there would inflate the governance
                # story with reads.
                recall_events += int(row["count"])
                recalled_bytes += int(row["bytes"] or 0)
                continue
            decisions[row["decision"]] += int(row["count"])
        raw_attempts = sum(decisions.get(name, 0) for name in ("STORE", "PROTECT", "MERGE"))
        # A MERGE is the only event that proves an incoming remember request was
        # consolidated instead of creating another active copy. Comparing all-time
        # attempts with the current active count also counted forgotten/superseded
        # memories as duplicates, which overstated what deduplication accomplished.
        saved_count = decisions.get("MERGE", 0)
        saved_bytes = sum(
            int(row["bytes"] or 0) for row in events if row["decision"] == "MERGE"
        )
        automatic_captures = sum(
            int(row["count"])
            for row in events
            if row["source"] == "automatic"
            and row["decision"] in {"STORE", "PROTECT", "MERGE"}
        )
        automatic_skips = sum(
            int(row["count"])
            for row in events
            if row["source"] == "automatic" and row["decision"] == "SKIP_AUTO"
        )
        automatic_mode = self.automatic_mode_enabled()
        automatic_evaluated = automatic_captures + automatic_skips
        if not automatic_mode:
            automatic_status = "Automatic capture is off. Nothing is saved without an explicit request."
        elif automatic_evaluated == 0:
            automatic_status = (
                "Automatic capture is on, but no candidate has reached MemorySafe yet. "
                "Select MemorySafe in the chat where you want automatic capture."
            )
        else:
            automatic_status = (
                f"Automatic capture is on and has evaluated {automatic_evaluated} "
                f"candidate{'s' if automatic_evaluated != 1 else ''}."
            )

        last_capture_at = str(last_capture_event["created_at"]) if last_capture_event else None
        days_since_last_capture = _days_since(last_capture_at)
        if last_capture_at is None:
            capture_freshness = "never"
            capture_status = "Nothing has ever been captured. MemorySafe is empty, not healthy."
        elif days_since_last_capture is None:
            capture_freshness = "unknown"
            capture_status = f"Last capture timestamp could not be read ({last_capture_at})."
        elif days_since_last_capture >= 7:
            capture_freshness = "stale"
            capture_status = (
                f"No memory captured in {days_since_last_capture} days. "
                "Capture only runs when the assistant calls it, so silence usually means "
                "nothing is asking MemorySafe to remember -- not that it refused."
            )
        elif days_since_last_capture >= 2:
            capture_freshness = "quiet"
            capture_status = f"Last capture was {days_since_last_capture} days ago."
        else:
            capture_freshness = "active"
            capture_status = (
                "Captured today."
                if days_since_last_capture == 0
                else "Last capture was yesterday."
            )

        # Open conflicts are the one governance number the score cannot express. The
        # formula rates the quality of what is stored; an unresolved conflict is a
        # question nobody has answered yet, and it can sit open indefinitely while the
        # score stays at 92. Say so in words, the way capture_freshness does.
        if open_reviews == 0:
            governance_status = "No conflicts are waiting for a decision."
        elif open_reviews == 1:
            governance_status = (
                "1 conflict is open and waiting for a decision. Until it is resolved both "
                "memories stay in recall, so a superseded fact can still be returned."
            )
        else:
            governance_status = (
                f"{open_reviews} conflicts are open and waiting for a decision. Until they "
                "are resolved both sides stay in recall, so superseded facts can still be "
                "returned. Call memorysafe_review_conflicts to see them."
            )

        ranked_memories = sorted(
            memories,
            key=lambda row: (
                bool(row["protected"]),
                float(row["importance"]),
                row["updated_at"],
            ),
            reverse=True,
        )
        active_memory_tokens = sum(count_text_tokens(row["content"]) for row in memories)
        top_context_tokens = sum(
            count_text_tokens(row["content"]) for row in ranked_memories[:6]
        )
        tokenization = tokenizer_metadata()

        database_bytes = self._backend.storage_bytes()

        # Break-even depends on how big this user's memories actually are, so use the
        # observed average rather than a stored assumption. A store of one-line
        # preferences pays off at a different point than one full of meeting notes.
        live_average = round(active_memory_tokens / total) if total else 0

        return {
            "memory_health": health_score,
            "active_memories": total,
            "superseded_memories": superseded_count,
            "open_reviews": open_reviews,
            "erase_unfinished": erase_unfinished,
            "erase_status": ERASE_UNFINISHED_STATUS if erase_unfinished else "",
            "protected_memories": protected,
            "average_importance": round(average_importance, 3),
            "average_confidence": round(average_confidence, 3),
            "active_content_bytes": active_bytes,
            "database_bytes": database_bytes,
            "decision_counts": dict(decisions),
            "recall": self._recall_summary(recall_events, recalled_bytes, total),
            "automatic_mode": automatic_mode,
            "automatic_captures": automatic_captures,
            "automatic_skips": automatic_skips,
            "automatic_candidates_evaluated": automatic_evaluated,
            "automatic_status": automatic_status,
            "automatic_last_event_at": (
                str(last_automatic_event["created_at"]) if last_automatic_event else None
            ),
            "automatic_last_decision": (
                str(last_automatic_event["decision"]) if last_automatic_event else None
            ),
            "automatic_last_reason": (
                str(last_automatic_event["reason"]) if last_automatic_event else None
            ),
            "comparison": {
                "raw_remember_requests": raw_attempts,
                "memories_with_memorysafe": total,
                "duplicate_copies_avoided": saved_count,
                "content_bytes_avoided": saved_bytes,
                "note": "Duplicate avoidance counts confirmed MERGE decisions only. Task quality and retrieval speed are not claimed until measured by an evaluation.",
            },
            "live_token_metrics": {
                "kind": "live_local",
                "tokenizer": tokenization["tokenizer"],
                "exact": tokenization["exact"],
                "active_memory_tokens": active_memory_tokens,
                "top_context_tokens": top_context_tokens,
                "average_memory_tokens": round(active_memory_tokens / total) if total else 0,
                "counted_memories": total,
                "chatgpt_live_usage_available": False,
                "note": f"{tokenization['note']} These are not anyone's billed-token totals.",
            },
            "token_benchmark": token_benchmark(
                live_average or AVERAGE_FACT_TOKENS,
                facts_stored=total,
            ),
            "last_capture_at": last_capture_at,
            "days_since_last_capture": days_since_last_capture,
            "capture_freshness": capture_freshness,
            "capture_status": capture_status,
            "governance_status": governance_status,
            "governance_events": [
                {
                    "conflict_id": int(row["id"]),
                    "decision": str(row["decision"]),
                    "status": str(row["status"]),
                    "reason": str(row["reason"] or ""),
                    # The evidence quotes both values, so it goes with a forgotten side.
                    "evidence": "" if row["forgotten_side"] else str(row["evidence"] or ""),
                    "created_at": str(row["created_at"] or ""),
                    "replaced": str(row["old_content"] or ""),
                    "kept": str(row["new_content"] or ""),
                }
                for row in governance_rows
            ],
            "formula": "60% average importance/confidence + 30% protection of high-value memories + 10% duplicate cleanliness, minus 5 points per open conflict (max 30).",
            "conflict_penalty": conflict_penalty,
            "evicted_memories": evicted_count,
            "max_active": _max_active(),
            "plan": self._plan_summary(),
            "formula_note": (
                "The score rates the quality of what is stored. It deliberately says nothing "
                "about whether anything is still arriving -- read capture_freshness for that."
            ),
            # An empty store is ambiguous unless you can see which database is being read.
            "database_path": self._backend.location(),
        }
