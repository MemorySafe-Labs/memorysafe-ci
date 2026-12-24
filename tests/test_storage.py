from __future__ import annotations

import math
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from memorysafe_chatgpt import storage
from memorysafe_chatgpt.backends.sqlite import SqliteBackend
from memorysafe_chatgpt.lifecycle import merge_compatible
from memorysafe_chatgpt.storage import MemoryStore


class MemoryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp_dir.name) / "test.sqlite3")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    # Line breaks (0.4.31). Until then remember() flattened every memory to one line, so a
    # list or a heading never reached the store. The stored text now keeps its lines and
    # every analysis reads the flat form, which is exactly what 0.4.30 stored.
    def test_a_multi_line_memory_is_stored_with_its_breaks(self) -> None:
        text = "# Launch\n\n- staging\n- prod"
        self.assertEqual(self.store.remember(text, "project")["content"], text)
        self.assertEqual(self.store.find("launch staging", 5)[0]["content"], text)

    # The person's own "don't keep" rules (retention_rules.py), kept in settings so the
    # local file and the hosted edition store them the same way; rerun on Postgres.
    def test_a_retention_rule_is_added_listed_and_removed(self) -> None:
        added = self.store.add_retention_rule("Do not retain the user's pet information.")
        self.assertTrue(added["changed"])
        self.assertEqual(added["rule"]["topic"], "pet")
        self.assertEqual([r["topic"] for r in self.store.retention_rules()], ["pet"])
        again = self.store.add_retention_rule("my pets")
        self.assertFalse(again["changed"], "the same topic said differently is one rule")
        self.assertEqual(len(self.store.retention_rules()), 1)
        removed = self.store.remove_retention_rule(added["rule"]["id"].lower())
        self.assertTrue(removed["changed"])
        self.assertEqual(self.store.retention_rules(), [])
        self.assertFalse(self.store.remove_retention_rule("pets")["changed"])

    def test_a_retention_rule_is_removed_by_its_topic(self) -> None:
        self.store.add_retention_rule("health")
        self.store.add_retention_rule("Project Falcon")
        self.assertTrue(self.store.remove_retention_rule("my health info")["changed"])
        self.assertEqual([r["words"] for r in self.store.retention_rules()], [["project falcon"]])

    def test_a_new_rule_counts_what_already_matches_and_touches_none_of_it(self) -> None:
        kept = self.store.remember("Our cat Miso is twelve.", "personal")
        self.store.remember("The release is on Friday.", "project")
        added = self.store.add_retention_rule("pets")
        self.assertEqual(added["matching_memories"], 1)
        self.assertIn("stay until you forget them", added["reason"])
        self.assertEqual(self.store.explain(kept["memory_id"])["state"], "active")

    def test_a_damaged_rules_row_reads_as_no_rules(self) -> None:
        with self.store._session() as connection:
            self.store._write_retention_rules(connection, [])
            connection.execute("UPDATE settings SET value = ? WHERE key = 'retention_rules'", ("{not json",))
        self.assertEqual(self.store.retention_rules(), [])
        self.assertTrue(self.store.add_retention_rule("pets")["changed"])

    def test_a_one_line_memory_is_stored_as_before(self) -> None:
        self.assertEqual(self.store.remember("  I  prefer   tea. ", "preference")["content"], "I prefer tea.")

    def test_only_line_breaks_is_refused_as_empty(self) -> None:
        with self.assertRaisesRegex(ValueError, "cannot be empty"):
            self.store.remember("\n\N{LINE SEPARATOR}\r\n  ", "other")

    def test_exact_match_upgrades_a_flat_memory_to_its_formatted_twin(self) -> None:
        # A memory stored before 0.4.31 lost its lines; an assistant saving it again
        # with them gives them back.
        first = self.store.remember("Launch: - staging - prod", "project")
        again = self.store.remember("Launch:\n- staging\n- prod", "project")
        self.assertEqual(again["decision"], "MERGE")
        self.assertEqual(again["memory_id"], first["memory_id"])
        self.assertEqual(self.store.explain(first["memory_id"])["content"], "Launch:\n- staging\n- prod")

    def test_exact_match_never_flattens_a_formatted_memory(self) -> None:
        first = self.store.remember("Launch:\n- staging\n- prod", "project")
        self.store.remember("Launch: - staging - prod", "project")
        self.assertEqual(self.store.explain(first["memory_id"])["content"], "Launch:\n- staging\n- prod")

    def test_a_near_duplicate_never_flattens_a_formatted_memory(self) -> None:
        # A one-line wording that is longer still loses to the stored lines: the merge
        # keeps the formatted text and writes the incoming wording into the history.
        first = self.store.remember("The release checklist followup\nlives in the wiki under Operations", "other")
        again = self.store.remember("The release checklist follow-up lives in the wiki under Operations", "other")
        self.assertEqual(again["decision"], "MERGE")
        detail = self.store.explain(first["memory_id"])
        self.assertEqual(detail["content"], "The release checklist followup\nlives in the wiki under Operations")
        self.assertIn("Incoming text: The release checklist follow-up lives in the wiki under Operations",
                      " ".join(event["reason"] for event in detail["history"]))

    def test_protection_hints_read_the_flat_text(self) -> None:
        # "depends\non" and "12\nMay" are judged as "depends on" and "12 May", as before.
        for text in ["Release\ndepends\non the audit", "Sprint goal:\n- ship the 12\nMay build"]:
            with self.subTest(text=text):
                split = self.store.remember(text, "project")
                self.store.forget(split["memory_id"], confirm=True)
                joined = self.store.remember(" ".join(text.split()), "project")
                self.assertNotEqual(joined["memory_id"], split["memory_id"])
                self.assertEqual((split["protected"], split["importance"]),
                                 (joined["protected"], joined["importance"]))

    def test_store_merge_find_forget_and_health(self) -> None:
        self.assertFalse(self.store.automatic_mode_enabled())
        self.store.set_automatic_mode(True)
        self.assertTrue(self.store.automatic_mode_enabled())

        first = self.store.remember(
            "I prefer concise answers.", "preference", 0.9, 0.95
        )
        self.assertEqual(first["decision"], "PROTECT")
        self.assertTrue(first["protected"])

        duplicate = self.store.remember(
            "I prefer concise answers.", "preference", 0.8, 0.9
        )
        self.assertEqual(duplicate["decision"], "MERGE")
        self.assertEqual(duplicate["memory_id"], first["memory_id"])

        matches = self.store.find("concise answers", 5)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["memory_id"], first["memory_id"])

        health = self.store.health()
        self.assertEqual(health["active_memories"], 1)
        self.assertEqual(health["comparison"]["raw_remember_requests"], 2)
        self.assertEqual(health["comparison"]["duplicate_copies_avoided"], 1)
        self.assertTrue(health["automatic_mode"])
        self.assertEqual(health["automatic_captures"], 0)
        self.assertEqual(health["automatic_candidates_evaluated"], 0)
        self.assertIn("no candidate has reached", health["automatic_status"])
        self.assertIsNone(health["automatic_last_event_at"])
        benchmark = health["token_benchmark"]
        # Pinning the old hand-entered figures is what let them go stale; assert the
        # invariants the model must satisfy instead of a number that moves whenever a
        # tool description is edited.
        self.assertEqual(benchmark["kind"], "measured_input_payload_model")
        self.assertGreater(benchmark["tool_schema_tokens"], 0)
        self.assertEqual(
            benchmark["fixed_overhead_tokens"],
            benchmark["tool_schema_tokens"] + benchmark["instruction_tokens"],
        )
        self.assertEqual(
            benchmark["break_even_facts"],
            math.ceil(benchmark["fixed_overhead_tokens"] / benchmark["average_fact_tokens"])
            + benchmark["recalled_per_turn"],
        )
        at_break_even = benchmark["break_even_facts"] * benchmark["average_fact_tokens"]
        governed = benchmark["fixed_overhead_tokens"] + (
            benchmark["recalled_per_turn"] * benchmark["average_fact_tokens"]
        )
        self.assertGreaterEqual(at_break_even, governed)
        self.assertLess(
            (benchmark["break_even_facts"] - 1) * benchmark["average_fact_tokens"],
            governed,
        )
        self.assertFalse(health["token_benchmark"]["chatgpt_live_usage_available"])
        compare = health["token_benchmark"]["live_compare"]
        self.assertEqual(compare["facts_stored"], 1)
        self.assertEqual(
            compare["without_memorysafe_tokens"],
            compare["facts_stored"] * compare["average_fact_tokens"],
        )
        self.assertEqual(
            compare["with_memorysafe_tokens"],
            compare["fixed_overhead_tokens"]
            + compare["facts_recalled_per_turn"] * compare["average_fact_tokens"],
        )
        self.assertIn(compare["paying_off"], (True, False))
        if compare["paying_off"]:
            self.assertGreater(compare["tokens_saved_per_turn"], 0)
        else:
            self.assertEqual(compare["tokens_saved_per_turn"], 0)
            self.assertGreaterEqual(compare["tokens_extra_per_turn"], 0)
        self.assertEqual(health["live_token_metrics"]["counted_memories"], 1)
        self.assertGreater(health["live_token_metrics"]["active_memory_tokens"], 0)
        self.assertEqual(
            health["live_token_metrics"]["active_memory_tokens"],
            health["live_token_metrics"]["top_context_tokens"],
        )

        self.store.remember(
            "My preferred editor is VS Code.",
            "preference",
            0.7,
            0.9,
            source="automatic",
        )
        self.store.record_automatic_skip("Sensitive candidate skipped.")
        health = self.store.health()
        self.assertEqual(health["automatic_captures"], 1)
        self.assertEqual(health["automatic_skips"], 1)
        self.assertEqual(health["automatic_candidates_evaluated"], 2)
        self.assertIn("evaluated 2 candidates", health["automatic_status"])
        self.assertEqual(health["automatic_last_decision"], "SKIP_AUTO")
        self.assertEqual(health["automatic_last_reason"], "Sensitive candidate skipped.")
        self.assertIsNotNone(health["automatic_last_event_at"])

        # 0.4.11: a protected memory is forgotten only with confirm=True.
        forgotten = self.store.forget(first["memory_id"], confirm=True)
        self.assertTrue(forgotten["forgotten"])
        remaining_ids = {item["memory_id"] for item in self.store.find("concise", 5)}
        self.assertNotIn(first["memory_id"], remaining_ids)

    def test_forgotten_memory_is_not_reported_as_a_duplicate_avoided(self) -> None:
        saved = self.store.remember("A unique memory that will be forgotten.", "other")
        self.store.forget(saved["memory_id"])

        comparison = self.store.health()["comparison"]

        self.assertEqual(comparison["raw_remember_requests"], 1)
        self.assertEqual(comparison["duplicate_copies_avoided"], 0)
        self.assertEqual(comparison["content_bytes_avoided"], 0)

    def test_irrelevant_memories_are_not_recalled(self) -> None:
        """Importance must not smuggle an unrelated memory into a recall.

        The relevance term and the importance term used to be added before the cut, so a
        typical importance of 0.85 contributed 0.085 against a 0.08 threshold: every
        stored memory came back for every query. Recall stopped being selective and the
        caller paid context for the whole store on each turn.
        """

        store = self.store
        store.remember("Primo-adoptants deadline is 4 November 2026", "project")
        store.remember("Likes oat milk", "other")

        hits = [item["content"] for item in store.find("when is the primo deadline", 5)]

        self.assertTrue(any("Primo-adoptants" in text for text in hits))
        self.assertFalse(any("oat milk" in text for text in hits))

    def test_recall_is_recorded_and_separated_from_governance(self) -> None:
        store = self.store
        store.remember("Morgan is Head of Operations, no equity", "decision")
        store.find("Morgan", 5)

        health = store.health()
        self.assertNotIn("RECALL", health["decision_counts"])
        self.assertEqual(health["recall"]["times_memory_was_consulted"], 1)
        self.assertEqual(health["recall"]["memories_ever_recalled"], 1)

    def test_stopwords_do_not_create_matches(self) -> None:
        """A shared "is" and "of" is not a reason to return a memory.

        Before content words were isolated, "what is the capital of Portugal" scored
        0.244 against a 0.12 bar on a memory about who holds equity — every
        unanswerable question came back with confident, irrelevant context.
        """

        store = self.store
        store.remember("Morgan Reyes is Head of Operations and holds no equity", "decision")
        store.remember("Primo-adoptants closes 4 November 2026", "project")

        self.assertEqual(store.find("how do I roast a chicken", 5, record=False), [])
        self.assertEqual(store.find("what time does the pharmacy close", 5, record=False), [])
        self.assertTrue(store.find("when does primo close", 5, record=False))

    def test_light_stemming_matches_plural_and_tense(self) -> None:
        store = self.store
        store.remember("One provisional patent filed April 2026", "decision")
        hits = [h["content"] for h in store.find("how many patents do I have", 5, record=False)]
        self.assertTrue(any("provisional patent" in h for h in hits))

    def test_question_shape_breaks_ties(self) -> None:
        """A "when" question should prefer the memory that contains a date.

        Every near-miss in the recall benchmark was a tie: two memories matched the
        same single word and ranking fell to length and importance, which is arbitrary.
        The question word says what the answer should look like.
        """

        store = self.store
        store.remember("Jordan Ellis is a strategic advisor and NXL alum", "personal")
        store.remember("NXL-Toronto admission decision expected 18 September 2026", "project")

        hits = store.find("when will NXL tell me", 5, record=False)
        self.assertTrue(hits)
        self.assertIn("18 September", hits[0]["content"])

    def test_stemmer_matches_incorporation_and_incorporated(self) -> None:
        # "ation" alone left incorporation as "incorpor" and incorporated as
        # "incorporat", so the two never met.
        from memorysafe_chatgpt.storage import _stem

        self.assertEqual(_stem("incorporation"), _stem("incorporated"))
        self.assertEqual(_stem("notarization"), _stem("notarized"))

    def test_protection_never_lapses_with_age(self) -> None:
        """Nothing may revoke protection because a memory got old.

        Only evidence should demote a memory, never the calendar. This asserts the
        property directly rather than trusting that no decay logic gets added later.
        """

        store = self.store
        saved = store.remember("Morgan holds no equity as of August 2026", "decision")
        self.assertTrue(saved["protected"])

        with store._session() as connection:
            connection.execute(
                "UPDATE memories SET created_at = ?, updated_at = ? WHERE id = ?",
                ("2019-01-01T00:00:00+00:00", "2019-01-01T00:00:00+00:00", saved["memory_id"]),
            )

        store.health()
        store.find("equity", 5, record=False)
        explained = store.explain(saved["memory_id"])
        self.assertTrue(explained["protected"])
        self.assertEqual(explained["state"], "active")

    def test_every_protection_and_revocation_is_explainable(self) -> None:
        store = self.store
        saved = store.remember("One provisional patent filed April 2026", "decision")
        explained = store.explain(saved["memory_id"])
        self.assertTrue(explained["protected"])
        self.assertTrue(explained["protected_because"])
        self.assertTrue(explained["protected_since"])

        store.forget(saved["memory_id"], confirm=True)
        after = store.explain(saved["memory_id"])
        self.assertEqual(after["state"], "deleted")
        forgets = [e for e in after["history"] if e["decision"] == "FORGET"]
        self.assertEqual(len(forgets), 1)
        self.assertTrue(forgets[0]["reason"])

    def test_explain_survives_a_missing_memory(self) -> None:
        # A command a user reaches for when confused must not itself raise.
        detail = self.store.explain("MS-does-not-exist")
        self.assertFalse(detail["found"])

    def test_protection_reasons_distinguish_why(self) -> None:
        """Different triggers must give different reasons.

        Every protected memory used to carry one identical sentence, which recorded
        that a decision happened without saying why this memory got it. A reason that
        is the same for every case explains nothing.
        """

        store = self.store
        reasons = {
            category: store.remember(f"a durable {category} fact", category)["reason"]
            for category in ("decision", "safety", "preference", "project", "personal")
        }
        self.assertEqual(len(set(reasons.values())), len(reasons), reasons)
        self.assertIn("decision", reasons["decision"].lower())
        self.assertIn("safety", reasons["safety"].lower())

    def test_both_assistants_resolve_to_one_store(self) -> None:
        """Claude and the Codex connector must land on the same file by default.

        They install into different roots, and the store used to be resolved relative
        to each of them. The result was two memories that never met, with each
        assistant appearing to have forgotten what the other was told.
        """

        import os
        from memorysafe_chatgpt.server import _default_database_path, canonical_data_dir

        saved = os.environ.pop("MEMORYSAFE_DB_PATH", None)
        try:
            as_claude = _default_database_path()
            os.environ["MEMORYSAFE_INSTALL_ROOT"] = "/tmp/some-other-install-root"
            as_codex = _default_database_path()
        finally:
            os.environ.pop("MEMORYSAFE_INSTALL_ROOT", None)
            if saved is not None:
                os.environ["MEMORYSAFE_DB_PATH"] = saved

        self.assertEqual(as_claude, as_codex)
        self.assertNotIn("MemorySafe Beta", str(canonical_data_dir()))

    def test_linux_store_is_under_xdg_data_home(self) -> None:
        import os
        from unittest.mock import patch
        from memorysafe_chatgpt import server as connector

        with patch.object(connector.sys, "platform", "linux"):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("XDG_DATA_HOME", None)
                os.environ.pop("MEMORYSAFE_DB_PATH", None)
                path = connector.canonical_data_dir()
        self.assertEqual(path, Path.home() / ".local" / "share" / "MemorySafe" / "data")

    def test_windows_localappdata_present_never_evaluates_home_fallback(self) -> None:
        """os.environ.get("LOCALAPPDATA", Path.home() / ...) evaluates Path.home()
        unconditionally, since Python evaluates a call's arguments before the call
        runs -- even when LOCALAPPDATA is set and the fallback is discarded. On
        Windows, Path.home() can raise RuntimeError when neither USERPROFILE nor
        HOMEDRIVE/HOMEPATH is set, which would crash canonical_data_dir() -- the
        production MCP server's own resolution of where the user's memories live --
        even though LOCALAPPDATA was present and the fallback was never going to be
        used. Four other call sites had this bug fixed in 4ec89fd; this one was
        missed twice because both fix lists came from a triage report rather than
        an exhaustive grep.
        """

        import os
        from unittest.mock import patch
        from memorysafe_chatgpt import server as connector

        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary) / "Local"
            local.mkdir()
            with patch.object(connector.sys, "platform", "win32"), patch.dict(
                os.environ, {"LOCALAPPDATA": str(local)}, clear=True
            ), patch.object(
                connector.Path, "home", side_effect=RuntimeError("no home directory")
            ):
                path = connector.canonical_data_dir()
        self.assertEqual(path, (local / "MemorySafe" / "data"))

    def test_setup_skips_assistants_that_are_not_installed(self) -> None:
        """A Codex-only Mac must not be given Claude instructions.

        The beta shipped three files and asked the tester which one they needed. The
        machine can answer that itself, and an absent assistant is the normal case,
        not an error.
        """

        import importlib.util, io, contextlib
        from pathlib import Path

        spec = importlib.util.spec_from_file_location(
            "setup_assistants",
            Path(__file__).resolve().parents[1] / "scripts" / "setup_assistants.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        module.detect = lambda: {"claude_desktop": False, "claude_code": False, "codex": True}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = module.main()
        output = buffer.getvalue()

        self.assertEqual(code, 0)
        self.assertIn("Codex", output)
        self.assertNotIn("ChatGPT / Codex", output)
        self.assertIn("Claude Desktop    not installed", output)
        self.assertIn("Claude Code       not installed", output)

        module.detect = lambda: {"claude_desktop": False, "claude_code": False, "codex": False}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = module.main()
        self.assertEqual(code, 1)
        self.assertIn("No supported assistant found", buffer.getvalue())

    def test_repeat_notifications_are_suppressed(self) -> None:
        """A crash loop restarts every thirty seconds; warning each time is its own bug."""

        import importlib.util
        from pathlib import Path

        spec = importlib.util.spec_from_file_location(
            "ms_notify", Path(__file__).resolve().parents[1] / "scripts" / "notify.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.STATE = Path(self.temp_dir.name) / "state"

        sent = []
        module.subprocess = type("S", (), {"run": staticmethod(lambda *a, **k: sent.append(1))})()

        self.assertTrue(module.notify("t", "m", "key-under-test"))
        self.assertFalse(module.notify("t", "m", "key-under-test"))
        self.assertEqual(len(sent), 1)

    @unittest.skip("needs crash-loop notification in run_setup_service.sh and run_tunnel_service.sh, not written yet")
    def test_service_scripts_watch_for_crash_loops(self) -> None:
        """launchd restarts a dead service forever and tells nobody.

        That is how this install ran broken for eleven days: both services were dying
        on launch, and a dying service was indistinguishable from a working one.
        """

        from pathlib import Path

        scripts = Path(__file__).resolve().parents[1] / "scripts"
        for name in ("run_setup_service.sh", "run_tunnel_service.sh"):
            body = (scripts / name).read_text()
            self.assertIn("notify.py", body, name)
            self.assertIn(".starts", body, name)

    def test_search_reaches_memories_below_the_top_thousand(self) -> None:
        """A memory outside the top 1000 by rank must still be findable.

        Candidates were selected with ORDER BY protected, importance, updated_at
        LIMIT 1000 and only those were scored. Past a thousand memories, anything
        ranked below the cut was stored, counted, described as protected, and
        impossible to recall — the failure a memory product cannot have.
        """

        store = self.store
        store.remember("The Fasken workshop runs 28 August to 1 September 2026", "other")
        for index in range(1200):
            store.remember(f"routine project note number {index}", "project")

        hits = store.find("when does the fasken workshop run", 5, record=False)
        self.assertTrue(hits, "the buried memory was unreachable")
        self.assertIn("Fasken", hits[0]["content"])

    def test_accented_and_non_latin_memories_work(self) -> None:
        """Portuguese must not shred at every accent, and other scripts must store.

        Normalisation matched [a-z0-9] only: "submissão" became "submiss o", "coração"
        became "cora o", and Japanese, Russian, Arabic and Greek folded to nothing and
        were refused as containing no letters. For a product built in Brazil that is
        not an edge case.
        """

        store = self.store
        store.remember("A submissão do Gama Fund é 28 de setembro", "project")
        store.remember("Reunião com Mathieu Rinaldi no BDC Capital", "project")
        store.remember("Привет, это память", "other")

        # Found with the accents, and without them — people do not type their own.
        for query in ("submissão do gama", "submissao do gama"):
            hits = store.find(query, 3, record=False)
            self.assertTrue(hits, query)
            self.assertIn("submissão", hits[0]["content"])

        self.assertTrue(store.find("reuniao com mathieu", 3, record=False))
        self.assertTrue(store.find("память", 3, record=False))

    def test_spaceless_scripts_are_findable(self) -> None:
        # A whole Japanese sentence is one token, so equality never matches and the
        # memory was storable but unrecallable.
        store = self.store
        store.remember("日本語のメモリーをテストします", "other")
        self.assertTrue(store.find("日本語", 3, record=False))

    def test_injection_attempts_do_not_damage_the_store(self) -> None:
        store = self.store
        for attack in ("'; DROP TABLE memories; --", "1' OR '1'='1"):
            store.remember(attack, "other")
            store.find(attack, 3, record=False)
        self.assertGreaterEqual(store.health()["active_memories"], 2)

    def test_recall_log_is_pruned_without_losing_the_count(self) -> None:
        """The log is capped; the history is not.

        One row is written per search and nothing removed them, so ordinary use would
        leave hundreds of thousands of rows. Trimming them is fine — reporting a total
        that silently stops at the cap is not.
        """

        store = self.store
        for index in range(5):
            store.remember(f"memory number {index}", "project")
        searches = 2100
        for _ in range(searches):
            store.find("memory number 1", 5)

        # Through the store's own session, so this runs on every backend.
        with store._session() as connection:
            kept = connection.execute(
                "SELECT COUNT(*) FROM decision_events WHERE decision = 'RECALL'"
            ).fetchone()[0]
        self.assertLessEqual(kept, 2000, "recall log grew past its cap")
        self.assertEqual(
            store.health()["recall"]["times_memory_was_consulted"],
            searches,
            "pruning lost consultations from the reported total",
        )

    def test_write_time_does_not_grow_with_the_store(self) -> None:
        """Writes slowed as the store grew: 8 ms at a hundred, 21 ms at two thousand.

        Near-duplicate detection orders by updated_at, which had no index to satisfy it,
        so every write sorted the whole table.
        """

        from contextlib import closing

        with closing(sqlite3.connect(self.store.database_path)) as connection:
            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
        self.assertIn("memories_recent_by_category", indexes)

    def test_operations_leave_no_open_connection_behind(self) -> None:
        """`with sqlite3.Connection:` commits or rolls back -- it never closes.

        Verified against CPython: that context manager only manages the transaction.
        Every one of storage.py's 17 `with self._connect() as connection:` blocks
        used to exit with the connection still open. On POSIX that was invisible,
        because unlinking or replacing a file that some process still has open is
        legal. On Windows it is not: SQLite opens its database file without
        FILE_SHARE_DELETE, so a connection MemoryStore forgot to close blocked
        deleting, renaming or replacing memorysafe.sqlite3 the next time anything
        touched it -- doctor.py's support-bundle copy, `memorysafe migrate`, or a
        user just moving their store. That surfaced as 66 CI failures on
        windows-latest, all `PermissionError: [WinError 32] ... being used by
        another process` in tearDown.

        "The file can be deleted afterwards" is not a portable check: on POSIX it
        passes whether or not the connection was ever closed, so it would not have
        caught this bug here. The property that is actually broken, and that is
        observable identically on every platform, is simpler: no sqlite3.Connection
        object MemoryStore opened for the operation should still be usable once the
        operation returns. A closed connection raises ProgrammingError on any further
        use, so intercept every connection opened during one remember() call and
        assert each one now raises rather than answering a query.
        """

        opened: list[sqlite3.Connection] = []
        real_connect = sqlite3.connect

        def _tracking_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            opened.append(connection)
            return connection

        with mock.patch(
            "memorysafe_chatgpt.storage.sqlite3.connect", side_effect=_tracking_connect
        ):
            self.store.remember("Windows enforces what POSIX quietly allows.", "project")

        self.assertGreater(
            len(opened), 0, "the tracking patch never observed a connection open"
        )
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")

    def _burst_in_one_second(self, facts: list[tuple[str, str]]) -> list[str]:
        """Save facts back to back, with the real clock, until a burst lands in one second."""
        for _attempt in range(5):
            # Attempt number in the text, so a retry never meets the forgotten copy.
            ids = [self.store.remember(f"{fact} (try {_attempt})", category)["memory_id"] for fact, category in facts]
            stamps = {item["updated_at"] for item in self.store.recent(len(facts) * 10) if item["memory_id"] in ids}
            if len(stamps) == 1:
                return ids
            for memory_id in ids:
                self.store.forget(memory_id, confirm=True)
        self.fail("five bursts each straddled a second boundary")

    def test_recent_lists_a_same_second_burst_newest_first(self) -> None:
        """Timestamps are whole seconds; the tie came back oldest first (18 Oct 2026)."""
        n = uuid.uuid4().hex[:6]
        facts = [
            (f"Burst {n}: Quill likes kayaking", "personal"),
            (f"Burst {n}: the build uses make", "project"),
            (f"Burst {n}: Quill lives in Moncton", "personal"),
            (f"Burst {n}: the release ships on Friday", "decision"),
            (f"Burst {n}: the office plant is a fern", "other"),
        ]
        ids = self._burst_in_one_second(facts)
        listed = [item["memory_id"] for item in self.store.recent(10) if item["memory_id"] in ids]
        self.assertEqual(listed, list(reversed(ids)))
        self.assertEqual(self.store.recent(1)[0]["memory_id"], ids[-1])

    def test_recent_still_puts_a_later_second_first(self) -> None:
        """The tie-breaker only orders a tie: a memory written in a later second still leads."""
        n = uuid.uuid4().hex[:6]
        ids = self._burst_in_one_second([(f"Early {n}: Quill likes kayaking", "personal"),
                                         (f"Early {n}: the build uses make", "project")])
        time.sleep(1.05)
        later = self.store.remember(f"Later {n}: Quill lives in Moncton", "personal")["memory_id"]
        listed = [item["memory_id"] for item in self.store.recent(10) if item["memory_id"] in ids + [later]]
        self.assertEqual(listed, [later, ids[1], ids[0]])


if __name__ == "__main__":
    unittest.main()


class RecentMemoriesTests(unittest.TestCase):
    """The dashboard's "Recent memories" (labelled LATEST) and the health tool used
    find("", 6): the six most important memories, never the newest, and each view
    recorded a recall that inflated "memories used" and "most used"."""

    def setUp(self) -> None:
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = MemoryStore(Path(self.temp_dir.name) / "recent.sqlite3")
        # Timestamps are whole seconds; give each save its own second so "newest" is defined.
        ticks = iter(f"2026-10-17T12:{minute:02d}:00+00:00" for minute in range(60))
        clock = mock.patch("memorysafe_chatgpt.storage._now", side_effect=lambda: next(ticks))
        clock.start()
        self.addCleanup(clock.stop)
        for i in range(8):
            self.store.remember(f"On {i + 1} May 2026 the team decided item {i} ships", "decision")
        self.newest = self.store.remember("The office plant is a fern", "other")["memory_id"]

    def test_the_newest_memory_comes_first_even_when_it_is_unimportant(self) -> None:
        self.assertEqual(self.store.recent(6)[0]["memory_id"], self.newest)

    def test_reading_recent_memories_is_not_a_recall(self) -> None:
        before = self.store.health()["recall"]
        for _ in range(5):
            self.store.recent(6)
        after = self.store.health()["recall"]
        self.assertEqual(after["times_memory_was_consulted"], before["times_memory_was_consulted"])
        self.assertEqual(after["memories_ever_recalled"], before["memories_ever_recalled"])

    def test_a_forgotten_memory_is_not_recent(self) -> None:
        self.store.forget(self.newest, confirm=True)
        self.assertNotIn(self.newest, [item["memory_id"] for item in self.store.recent(6)])

    def test_the_dashboard_and_health_tool_use_it(self) -> None:
        root = Path(__file__).resolve().parents[1] / "src" / "memorysafe_chatgpt"
        for name in ("setup_app.py", "server.py"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertIn('["recent_memories"] =', text)
            self.assertNotIn('find("", 6)', text, name)


class _ReadOnlyRows(SqliteBackend):
    """A backend that refuses changes to chosen rows, as a store shared between people does."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.refused: set[str] = set()
        # Memories that no other memory may replace, nor be replaced by, without a person.
        self.kept_apart: set[str] = set()

    def writable(self, row) -> bool:
        return row["id"] not in self.refused

    def may_replace(self, old, new) -> bool:
        return not ({old["id"], new["id"]} & self.kept_apart)


class ReadOnlyRowTests(unittest.TestCase):
    """A store several people share can show a writer a memory they may not change.

    Merging into it or superseding it would then either fail or be silently dropped by
    the store, so the engine asks the backend first: a duplicate of a read-only memory
    is a SKIP and a contradiction of one opens a conflict. With every row writable,
    which is the local file's case, nothing changes.
    """

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.tmp = self.temp_dir.name
        self.store = self.make_store()

    def make_store(self) -> MemoryStore:
        # Overridden where the same tests run against a shared database.
        return MemoryStore(backend=_ReadOnlyRows(Path(self.tmp) / "ro.sqlite3"))

    def refuse(self, memory_id: str) -> None:
        self.store._backend.refused.add(memory_id)

    def _row(self, memory_id: str):
        with self.store._session() as connection:
            return connection.execute(
                "SELECT content, importance, updated_at FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()

    def test_every_row_writable_changes_nothing(self) -> None:
        plain = SqliteBackend(Path(self.tmp) / "plain.sqlite3")
        self.assertTrue(plain.writable({"id": "x"}))
        self.assertTrue(plain.may_replace({"id": "x"}, {"id": "y"}))
        first = self.store.remember("Deploys happen on Fridays", "other")
        self.assertEqual(self.store.remember("Deploys happen on Fridays", "other")["decision"], "MERGE")
        self.store.remember("The release checklist follow-up lives in the wiki under Operations", "other")
        near = self.store.remember("The release checklist followup lives in the wiki under Operations", "other")
        self.assertEqual(near["decision"], "MERGE")
        self.store.remember("I live in Toronto", "other")
        moved = self.store.remember("I live in Montreal", "other")
        self.assertEqual(moved["lifecycle"], "superseded_previous")
        self.assertEqual(self.store.explain(first["memory_id"])["state"], "active")

    def test_a_formatted_twin_of_a_read_only_row_is_a_skip_and_changes_nothing(self) -> None:
        first = self.store.remember("Deploys happen on Fridays: - staging - prod", "other")
        self.refuse(first["memory_id"])
        again = self.store.remember("Deploys happen on Fridays:\n- staging\n- prod", "other")
        self.assertEqual(again["decision"], "SKIP")
        self.assertEqual(self._row(first["memory_id"])["content"], "Deploys happen on Fridays: - staging - prod")

    def test_an_exact_duplicate_of_a_read_only_memory_is_skipped(self) -> None:
        first = self.store.remember("Deploys happen on Fridays", "other")
        self.refuse(first["memory_id"])
        before = self._row(first["memory_id"])
        # A higher importance than the stored one: a merge would raise it.
        again = self.store.remember("Deploys happen on Fridays", "other", importance=0.95)
        self.assertEqual(again["decision"], "SKIP")
        self.assertEqual(again["memory_id"], first["memory_id"])
        self.assertEqual(again["reason"], "already in your organization's memory")
        self.assertEqual(again["importance"], first["importance"])
        after = self._row(first["memory_id"])
        self.assertEqual(after["updated_at"], before["updated_at"])
        self.assertEqual(float(after["importance"]), float(before["importance"]))
        history = self.store.explain(first["memory_id"])["history"]
        self.assertEqual([event["decision"] for event in history].count("SKIP"), 1)
        self.assertEqual(self.store.health()["active_memories"], 1)

    def test_a_near_duplicate_of_a_read_only_memory_is_skipped(self) -> None:
        # Near, not exact: the same words with a hyphen dropped, the kind of variant the
        # near-duplicate path merges.
        a = "The release checklist follow-up lives in the wiki under Operations"
        b = "The release checklist followup lives in the wiki under Operations"
        self.assertTrue(merge_compatible(b, a))
        self.assertNotEqual(storage._normalize(a), storage._normalize(b))
        self.assertGreaterEqual(
            storage._similarity(storage._normalize(a), storage._normalize(b)),
            storage.MERGE_THRESHOLD,
        )
        first = self.store.remember(a, "other")
        self.refuse(first["memory_id"])
        again = self.store.remember(b, "other")
        self.assertEqual(again["decision"], "SKIP")
        self.assertEqual(again["memory_id"], first["memory_id"])
        self.assertEqual(again["content"], a)
        self.assertEqual(self._row(first["memory_id"])["content"], a)
        self.assertEqual(self.store.health()["active_memories"], 1)

    def test_a_contradiction_of_a_read_only_memory_opens_a_conflict(self) -> None:
        old = self.store.remember("I live in Toronto", "other")
        self.refuse(old["memory_id"])
        new = self.store.remember("I live in Montreal", "other")
        self.assertEqual(new["lifecycle"], "needs_review")
        self.assertIsNone(new["replaced_memory_id"])
        self.assertIsNotNone(new["conflict_id"])
        self.assertIn("to read, not to change.", new["lifecycle_reason"])
        self.assertEqual(self.store.explain(old["memory_id"])["state"], "active")
        open_ids = [c["conflict_id"] for c in self.store.review_conflicts()["conflicts"]]
        self.assertIn(new["conflict_id"], open_ids)

    def _history(self, memory_id: str) -> list[str]:
        return [event["decision"] for event in self.store.explain(memory_id)["history"]]

    def test_forget_of_a_read_only_memory_changes_nothing(self) -> None:
        made = self.store.remember("Deploys happen on Fridays", "other")
        mid = made["memory_id"]
        self.refuse(mid)
        result = self.store.forget(mid, confirm=True)
        self.assertIs(result["forgotten"], False)
        self.assertEqual(result["reason"], storage.READ_ONLY_REASON)
        self.assertEqual(self.store.explain(mid)["state"], "active")
        self.assertNotIn("FORGET", self._history(mid))

    def test_restore_of_a_read_only_memory_changes_nothing(self) -> None:
        mid = self.store.remember("Deploys happen on Fridays", "other")["memory_id"]
        self.assertTrue(self.store.forget(mid, confirm=True)["forgotten"])
        self.refuse(mid)
        result = self.store.restore(mid, confirm=True)
        self.assertIs(result["restored"], False)
        self.assertEqual(result["reason"], storage.READ_ONLY_REASON)
        self.assertEqual(self.store.explain(mid)["state"], "deleted")
        self.assertNotIn("RESTORE", self._history(mid))

    def test_protect_of_a_read_only_memory_changes_nothing(self) -> None:
        mid = self.store.remember("Deploys happen on Fridays", "other")["memory_id"]
        before = self.store.explain(mid)["protected"]
        self.refuse(mid)
        result = self.store.protect(mid, True)
        self.assertIs(result["changed"], False)
        self.assertEqual(result["reason"], storage.READ_ONLY_REASON)
        self.assertEqual(bool(result["protected"]), bool(before))
        self.assertEqual(self.store.explain(mid)["protected"], before)
        self.assertNotIn("PROTECT", self._history(mid))

    def test_a_conflict_cannot_supersede_a_read_only_memory(self) -> None:
        old = self.store.remember("I live in Toronto", "other")
        self.refuse(old["memory_id"])
        new = self.store.remember("I live in Montreal", "other")
        cid = new["conflict_id"]
        events = self._event_count()
        result = self.store.resolve_conflict(cid, "supersede", confirm=True)
        self.assertIs(result["resolved"], False)
        self.assertEqual(result["reason"], storage.READ_ONLY_REASON)
        self.assertEqual(self.store.explain(old["memory_id"])["state"], "active")
        self.assertEqual(self._event_count(), events)
        with self.store._session() as connection:
            status = connection.execute(
                "SELECT status FROM memory_relations WHERE id = ?", (cid,)
            ).fetchone()["status"]
        self.assertEqual(status, "open")
        self.assertIs(self.store.resolve_conflict(cid, "keep_both", confirm=True)["resolved"], True)

    def _event_count(self) -> int:
        with self.store._session() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM decision_events").fetchone()[0])

    def _relation_status(self, cid: int) -> str:
        with self.store._session() as connection:
            return str(connection.execute(
                "SELECT status FROM memory_relations WHERE id = ?", (cid,)
            ).fetchone()["status"])

    def _superseded_pair(self) -> tuple[str, str, int]:
        old = self.store.remember("I live in Toronto", "other")
        new = self.store.remember("I live in Montreal", "other")
        self.assertEqual(new["lifecycle"], "superseded_previous")
        return old["memory_id"], new["memory_id"], new["conflict_id"]

    def _assert_refused(self, cid: int, action: str) -> None:
        events = self._event_count()
        result = self.store.resolve_conflict(cid, action, confirm=True)
        self.assertIs(result["resolved"], False, action)
        self.assertEqual(result["reason"], storage.READ_ONLY_REASON, action)
        self.assertEqual(self._event_count(), events, action)

    def test_a_read_only_conflict_cannot_be_resolved_at_all(self) -> None:
        # The conflict itself is someone else's (filed where this caller only reads): every
        # answer would change it, and the store would drop that change without an error. A
        # member was told "the prior fact is back in active recall" when nothing had moved.
        old_id, new_id, cid = self._superseded_pair()
        self.store._backend.refused.add(cid)
        for action in ("revert", "keep_both", "restore", "supersede"):
            self._assert_refused(cid, action)
        self.assertEqual(self.store.explain(old_id)["state"], "superseded")
        self.assertEqual(self.store.explain(new_id)["state"], "active")
        self.assertEqual(self._relation_status(cid), "resolved")

    def test_revert_of_a_read_only_new_memory_changes_nothing(self) -> None:
        # Revert rejects the newer memory; when that one is not the caller's to change, nothing
        # may happen, the older side's restore included.
        old_id, new_id, cid = self._superseded_pair()
        self.refuse(new_id)
        self._assert_refused(cid, "revert")
        self.assertEqual(self.store.explain(old_id)["state"], "superseded")
        self.assertEqual(self.store.explain(new_id)["state"], "active")
        self.assertEqual(self._relation_status(cid), "resolved")

    def test_a_superseded_read_only_memory_is_not_brought_back(self) -> None:
        # keep_both, restore and revert all un-supersede the older memory.
        old_id, new_id, cid = self._superseded_pair()
        self.refuse(old_id)
        for action in ("keep_both", "restore", "revert"):
            self._assert_refused(cid, action)
        self.assertEqual(self.store.explain(old_id)["state"], "superseded")
        self.assertEqual(self.store.explain(new_id)["state"], "active")

    def test_a_conflict_with_a_side_out_of_view_is_refused(self) -> None:
        # A conflict can name a memory this caller cannot see at all (another person's, in a
        # shared store). Nothing about it can be checked, so nothing is changed: supersede used
        # to skip its check when the older memory was not found and report success.
        old = self.store.remember("I live in Toronto", "other")
        self.refuse(old["memory_id"])
        cid = self.store.remember("I live in Montreal", "other")["conflict_id"]
        with self.store._session() as connection:
            connection.execute("DELETE FROM memories WHERE id = ?", (old["memory_id"],))
        for action in ("supersede", "keep_both", "restore", "revert"):
            self._assert_refused(cid, action)
        self.assertEqual(self._relation_status(cid), "open")

    def test_keep_both_on_a_read_only_active_memory_settles_only_the_conflict(self) -> None:
        # The caller's own review of a memory they only read: keeping both changes no memory,
        # only the conflict, which is theirs, so it is allowed (and is how they dismiss it).
        old = self.store.remember("I live in Toronto", "other")
        self.refuse(old["memory_id"])
        cid = self.store.remember("I live in Montreal", "other")["conflict_id"]
        self.assertIs(self.store.resolve_conflict(cid, "keep_both", confirm=True)["resolved"], True)
        self.assertEqual(self._relation_status(cid), "resolved")
        self.assertEqual(self.store.explain(old["memory_id"])["state"], "active")

    def test_a_contradiction_the_backend_keeps_apart_is_only_a_review(self) -> None:
        # Two memories seen by different people (one private, one shared): neither may retire
        # the other silently, though the caller could change both. A private note retired a
        # memory every teammate relied on, with a replacement none of them could see.
        old = self.store.remember("I live in Toronto", "other")
        self.store._backend.kept_apart.add(old["memory_id"])
        new = self.store.remember("I live in Montreal", "other")
        self.assertEqual(new["lifecycle"], "needs_review")
        self.assertIsNone(new["replaced_memory_id"])
        self.assertIn("not shared with the same people", new["lifecycle_reason"])
        self.assertEqual(self.store.explain(old["memory_id"])["state"], "active")
        self.assertNotIn("SUPERSEDE", self._history(old["memory_id"]))
        open_ids = [c["conflict_id"] for c in self.store.review_conflicts()["conflicts"]]
        self.assertIn(new["conflict_id"], open_ids)


class WhatStaysPrivateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.database = Path(self.temp_dir.name) / "data" / "memorysafe.sqlite3"
        self.store = MemoryStore(self.database)

    def test_a_forgotten_memory_is_not_quoted_in_the_governance_trail(self) -> None:
        """health() hid a pair only when both sides were forgotten, so forgetting the old
        fact left its text on the dashboard and in every memorysafe_health answer."""
        old = self.store.remember("I live in Quillfeather", "personal")
        self.store.remember("I live in Ottawa", "personal")
        trail = self.store.health()["governance_events"]
        self.assertEqual(trail[0]["replaced"], "I live in Quillfeather")
        self.store.forget(old["memory_id"], confirm=True)
        trail = self.store.health()["governance_events"]
        self.assertEqual(len(trail), 1)
        self.assertNotIn("Quillfeather", str(trail))
        self.assertEqual(trail[0]["kept"], "I live in Ottawa")

    def test_the_words_of_older_searches_go_each_time_the_store_is_opened(self) -> None:
        """Releases before 10 Nov 2026 logged each search with its query. Up to 2,000 of
        those rows stayed until pruned; opening the store clears their words and keeps the
        count the health summary reads. It used to run on every search."""
        self.store.remember("The tide tables are in the blue binder", "other")
        with self.store._session() as connection:
            for query in ("who insures Quillfeather", "Quillfeather for: renewal"):
                connection.execute(
                    "INSERT INTO decision_events(decision, memory_id, reason, content_bytes, source, created_at) "
                    "VALUES ('RECALL', NULL, ?, 40, 'recall', '2026-10-01T00:00:00+00:00')",
                    (f"Recalled 1 memories for: {query}",))
        before = self.store.health()["recall"]["times_memory_was_consulted"]
        self.store = MemoryStore(self.database)
        self.store.find("tide tables", 5)
        with self.store._session() as connection:
            reasons = [str(row["reason"]) for row in connection.execute(
                "SELECT reason FROM decision_events WHERE decision = 'RECALL' ORDER BY id")]
        self.assertEqual(reasons, ["Recalled 1 memories."] * 3)
        self.assertEqual(self.store.health()["recall"]["times_memory_was_consulted"], before + 1)
        # An older host sharing the file logs words again after this one cleaned: the next
        # time the store is opened takes them out too.
        with self.store._session() as connection:
            connection.execute(
                "INSERT INTO decision_events(decision, memory_id, reason, content_bytes, source, created_at) "
                "VALUES ('RECALL', NULL, 'Recalled 1 memories for: who insures Quillfeather', 40, 'recall', "
                "'2026-11-12T00:00:00+00:00')")
        MemoryStore(self.database)
        with self.store._session() as connection:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM decision_events WHERE reason LIKE '%Quillfeather%'").fetchone()[0], 0)

    @unittest.skipIf(sys.platform == "win32", "Windows keeps its own ACLs")
    def test_the_store_and_its_snapshots_are_the_owners_alone(self) -> None:
        self.store.remember("The tide tables are in the blue binder", "other")
        snapshot = self.store.snapshot()
        modes = {path.name: oct(path.stat().st_mode & 0o777) for path in (
            self.database.parent, self.database, snapshot.parent, snapshot)}
        self.assertEqual(modes, {"data": "0o700", "memorysafe.sqlite3": "0o600",
                                 "snapshots": "0o700", snapshot.name: "0o600"})
