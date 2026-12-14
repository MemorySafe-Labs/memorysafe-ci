"""Importing the list another assistant gives when asked what it remembers.

A new store is empty while the person's other assistant already knows them. The other
assistant cannot export a file, but it will list its memory; these tests pin how that list
becomes memories. The rule that matters most: a pasted list was never governed, so each line
passes the automatic-capture policy, and what is refused is counted by shape and never
repeated, in the result or in what the command prints.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from memorysafe_chatgpt import cli, paste_import, transfer
from memorysafe_chatgpt.storage import MemoryStore

ANSWER = """Here is everything I have stored about you:

```
[preference] (2026-03-14) The user prefers short answers with the conclusion first.
[personal] The user lives in Montreal and works as a data analyst.
- [project] (2026-05-02) The user is migrating the billing service to Postgres.
3. [decision] The user's team chose weekly releases over daily ones.
The user is learning Portuguese.
```
"""


class ParseTests(unittest.TestCase):
    def test_labels_dates_bullets_and_fences_are_read(self):
        parsed = paste_import.parse(ANSWER, "ChatGPT")
        self.assertEqual(
            [(m["category"], m["content"]) for m in parsed["memories"]],
            [
                ("preference", "The user prefers short answers with the conclusion first."),
                ("personal", "The user lives in Montreal and works as a data analyst."),
                ("project", "The user is migrating the billing service to Postgres."),
                ("decision", "The user's team chose weekly releases over daily ones."),
                ("other", "The user is learning Portuguese."),
            ],
        )
        self.assertEqual(parsed["memories"][0]["created_at"], "2026-03-14T12:00:00+00:00")
        self.assertNotIn("created_at", parsed["memories"][1])
        self.assertTrue(all(m["source"] == "import:chatgpt" for m in parsed["memories"]))
        self.assertEqual(parsed["held_back"], {})

    def test_the_introducing_sentence_is_not_a_memory(self):
        """An answer opens with "Here is everything ...:". It ends in a colon and is about
        the list, so it is not imported as a fact about the person."""
        contents = [m["content"] for m in paste_import.parse(ANSWER)["memories"]]
        self.assertFalse(any("everything I have stored" in c for c in contents))

    def test_a_sensitive_line_is_counted_by_shape_and_its_text_goes_nowhere(self):
        text = (
            "[personal] The user's work email is taylor.reed@example.com.\n"
            "[other] The user's API key is sk-live-4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c.\n"
            "[preference] The user prefers tabs over spaces.\n"
        )
        parsed = paste_import.parse(text)
        self.assertEqual([m["content"] for m in parsed["memories"]], ["The user prefers tabs over spaces."])
        self.assertEqual(sum(parsed["held_back"].values()), 2)
        everything = json.dumps(parsed) + " ".join(paste_import.held_back_lines(parsed["held_back"]))
        self.assertNotIn("taylor.reed", everything)
        self.assertNotIn("sk-live", everything)

    def test_a_list_of_only_sensitive_lines_is_a_result_not_an_error(self):
        """The person should learn that their lines were held back, not be told the paste
        was unreadable."""
        parsed = paste_import.parse("The user's email is taylor.reed@example.com.")
        self.assertEqual(parsed["memories"], [])
        self.assertEqual(sum(parsed["held_back"].values()), 1)

    def test_repeats_single_words_and_long_lines_are_skipped_and_counted(self):
        text = "The user likes tea.\nthe user  likes TEA.\nOkay\n" + "The user " + "x" * 2100 + "\n"
        parsed = paste_import.parse(text)
        self.assertEqual(len(parsed["memories"]), 1)
        self.assertEqual(parsed["skipped"], {"duplicate": 1, "too_long": 1, "too_short": 1})

    def test_a_future_or_impossible_date_is_dropped_and_the_line_kept(self):
        parsed = paste_import.parse("[task] (2999-01-01) The user files taxes in April.\n[task] (2026-13-40) The user renews the domain yearly.")
        self.assertEqual(len(parsed["memories"]), 2)
        self.assertTrue(all("created_at" not in m for m in parsed["memories"]))

    def test_an_unknown_label_stays_in_the_text_and_an_unknown_source_is_other(self):
        parsed = paste_import.parse("[Montreal] The user moved there in 2024.", "some-new-bot")
        self.assertEqual(parsed["memories"][0]["content"], "[Montreal] The user moved there in 2024.")
        self.assertEqual(parsed["memories"][0]["source"], "import:other")

    def test_text_with_nothing_in_it_is_refused(self):
        for text in ("", "```\n```", "# My memories\n\n", "\x00"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    paste_import.parse(text)

    def test_a_paste_past_the_limit_is_cut_and_says_so(self):
        text = "\n".join(f"The user owns book number {n}." for n in range(paste_import.MAX_LINES + 5))
        parsed = paste_import.parse(text)
        self.assertEqual(len(parsed["memories"]), paste_import.MAX_LINES)
        self.assertTrue(parsed["truncated"])

    def test_the_parsed_list_is_a_valid_export(self):
        """Anything that takes an export file takes a pasted list, so there is one import."""
        parsed = paste_import.parse(ANSWER)
        self.assertEqual(transfer.parse_export(paste_import.as_export(parsed["memories"])), parsed["memories"])

    def test_the_prompt_asks_for_what_the_parser_reads(self):
        for label in ("[preference]", "[personal]", "[project]", "[decision]", "[task]", "[other]"):
            self.assertIn(label, paste_import.PROMPT)
        example = [line for line in paste_import.PROMPT.splitlines() if line.startswith("[preference] (")]
        parsed = paste_import.parse(example[0])
        self.assertEqual(parsed["memories"][0]["category"], "preference")
        self.assertIn("created_at", parsed["memories"][0])


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.database = self.dir / "store.sqlite3"
        self.pasted = self.dir / "answer.txt"
        self.pasted.write_text(ANSWER + "The user's phone number is 514-555-0188.\n", encoding="utf-8")

    def run_cli(self, *arguments: str) -> str:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["memorysafe", *arguments]), \
                mock.patch.dict("os.environ", {"MEMORYSAFE_DB_PATH": str(self.database)}), redirect_stdout(out):
            cli.main()
        return out.getvalue()

    def test_the_command_imports_keeps_dates_and_merges_a_second_run(self):
        first = json.loads(self.run_cli("import", "--pasted", str(self.pasted), "--from", "chatgpt", "--json"))
        self.assertEqual((first["stored"], first["merged"], first["failed"]), (5, 0, 0))
        self.assertEqual(sum(first["held_back"].values()), 1)
        store = MemoryStore(self.database)
        with store._session() as connection:
            row = connection.execute(
                "SELECT created_at, source FROM memories WHERE content LIKE 'The user prefers short answers%'"
            ).fetchone()
        self.assertEqual((row["created_at"], row["source"]), ("2026-03-14T12:00:00+00:00", "import:chatgpt"))
        second = json.loads(self.run_cli("import", "--pasted", str(self.pasted), "--json"))
        self.assertEqual((second["stored"], second["merged"]), (0, 5))

    def test_what_was_held_back_is_said_without_the_text(self):
        printed = self.run_cli("import", "--pasted", str(self.pasted))
        self.assertIn("1 line was left out as sensitive", printed)
        self.assertNotIn("514", printed)
        with MemoryStore(self.database)._session() as connection:
            stored = " ".join(str(row["content"]) for row in connection.execute("SELECT content FROM memories"))
        self.assertNotIn("514", stored)

    def test_a_dry_run_saves_nothing(self):
        printed = self.run_cli("import", "--pasted", str(self.pasted), "--dry-run")
        self.assertIn("5 memories would be imported. Nothing was saved.", printed)
        with MemoryStore(self.database)._session() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0], 0)

    def test_the_prompt_is_printed_and_no_store_is_opened(self):
        self.assertEqual(self.run_cli("import", "--prompt"), paste_import.PROMPT)
        self.assertFalse(self.database.exists())

    def test_import_with_nothing_to_import_says_what_to_give(self):
        with self.assertRaises(SystemExit) as stopped:
            self.run_cli("import")
        self.assertIn("--pasted", str(stopped.exception))


if __name__ == "__main__":
    unittest.main()
