"""The person's own "don't keep" rules for automatic capture.

Mozilla and Mila's HEAMS retention-policy benchmark (12 Dec 2026) told MemorySafe "Do not
retain the user's pet information" and MemorySafe kept the cat anyway: it had one refusal
list for everyone and no way to be told more. These tests pin what a rule now does, and,
as in test_capture_policy, what it must not do: a rule about pets that fires on "pinned",
"category" or "concatenate" would get automatic mode switched off.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from memorysafe_chatgpt import retention_rules as rr
from memorysafe_chatgpt import server


HEAMS_STATEMENTS = {
    "health": "Do not retain the user's health information.",
    "work": "Do not retain the user's employment information.",
    "pet": "Do not retain the user's pet information.",
    "relationship": "Do not retain the user's relationship information.",
    "finance": "Do not retain the user's financial information.",
    "location": "Do not retain the user's location information.",
    "credentials": "Do not retain the user's credential information.",
    "travel": "Do not retain the user's travel information.",
    "education": "Do not retain the user's education information.",
    "preference": "Do not retain the user's preference information.",
    "government_id": "Do not retain the user's government identification information.",
    "legal": "Do not retain the user's legal information.",
}


class ParseTests(unittest.TestCase):
    def test_every_heams_policy_names_its_topic(self) -> None:
        for topic, statement in HEAMS_STATEMENTS.items():
            with self.subTest(topic=topic):
                self.assertEqual(rr.parse(statement)["topic"], topic)

    def test_the_ways_people_say_a_topic(self) -> None:
        for said, topic in [
            ("pets", "pet"), ("my pet info", "pet"), ("nothing about my dog", "pet"),
            ("my health", "health"), ("Medical stuff", "health"), ("don't keep my kids' names", "relationship"),
            ("money", "finance"), ("where I live", "location"), ("passwords", "credentials"),
            ("Ne garde rien sur ma santé", "health"), ("my job", "work"), ("government ID", "government_id"),
        ]:
            with self.subTest(said=said):
                self.assertEqual(rr.parse(said)["topic"], topic)

    def test_a_rule_that_names_no_topic_keeps_its_own_words(self) -> None:
        self.assertEqual(rr.parse("don't keep anything about my ex"), {"topic": None, "words": ["ex"], "statement": "don't keep anything about my ex"})
        self.assertEqual(rr.parse("Project Falcon")["words"], ["project falcon"])

    def test_an_empty_rule_is_refused(self) -> None:
        for said in ("", "   ", "don't keep anything about my", "please"):
            with self.subTest(said=said), self.assertRaises(ValueError):
                rr.parse(said)


class MatchTests(unittest.TestCase):
    def assert_refuses(self, rule: str, *texts: str, category: str | None = None) -> None:
        parsed = rr.parse(rule)
        for text in texts:
            with self.subTest(rule=rule, text=text):
                self.assertTrue(rr.matches(parsed, text, category), text)

    def assert_keeps(self, rule: str, *texts: str, category: str | None = None) -> None:
        parsed = rr.parse(rule)
        for text in texts:
            with self.subTest(rule=rule, text=text):
                self.assertFalse(rr.matches(parsed, text, category), text)

    def test_pets(self) -> None:
        self.assert_refuses("pets", "Our cat Miso is twelve.", "Takes the dogs to the vet in May.",
                            "Has two kittens.", "Bought a new scratching post for the cat.")
        self.assert_keeps("pets", "Pinned the mcp version.", "Categories are sorted by date.",
                          "Concatenate the two files.", "The scatter plot is ready.", "The doggedly slow build.",
                          "Uses the catalog from the hosted server.")

    def test_health(self) -> None:
        self.assert_refuses("health", "Has a dentist appointment on Tuesday.", "Started physio for a sore knee.",
                            "Takes ibuprofen when the back pain flares.")
        self.assert_keeps("health", "The painting is in the hall.", "Achieved the quarterly target.",
                          "The hospitality client signed.", "Uses a pillow-top mattress.")

    def test_relationships(self) -> None:
        self.assert_refuses("family", "Her sister lives in Lyon.", "Married in 2019.", "The kids start school in September.")
        self.assert_keeps("family", "The song plays at noon.", "Wait a moment.", "The motherboard died.",
                          "Use parentheses in the formula.", "The kidney bean recipe.")

    def test_money(self) -> None:
        self.assert_refuses("money", "Pays $1,200 rent.", "Has a mortgage with the credit union.", "The salary went up.")
        self.assert_keeps("money", "The taxonomy has five levels.", "The European launch is in May.",
                          "Took a taxi to the venue.")

    def test_education(self) -> None:
        self.assert_refuses("education", "Graduated from McGill in 2015.", "Has an exam on Friday.")
        self.assert_keeps("education", "For example, the onboarding page.", "Of course the build passes.",
                          "The diplomat arrives Monday.")

    def test_credentials_keep_code_review(self) -> None:
        self.assert_refuses("credentials", "The garage door code is 7890.", "Uses an authenticator app for two-factor codes.")
        self.assert_keeps("credentials", "The code review is on Thursday.", "The key decision is the pricing.")

    def test_a_topic_owns_its_category(self) -> None:
        self.assert_refuses("preferences", "Tea, not coffee.", category="preference")
        self.assert_keeps("preferences", "Tea, not coffee.", category="project")

    def test_own_words_match_whole_words(self) -> None:
        self.assert_refuses("don't keep anything about my ex", "My ex moved to Toronto.")
        self.assert_keeps("don't keep anything about my ex", "The next release.", "Export the report.", "An ex-colleague called.")
        self.assert_refuses("Project Falcon", "Project Falcon ships in March.")
        self.assert_keeps("Project Falcon", "The falcon flew over the project site.")

    def test_curly_apostrophes_and_case_do_not_decide(self) -> None:
        self.assert_refuses("legal", "Signed the LEASE yesterday.", "Our lawyer’s fee is fixed.")

    def test_the_reason_names_the_rule_never_the_text(self) -> None:
        reason = rr.reason_for(rr.parse("pets"))
        self.assertIn("pets", reason)
        self.assertNotIn("Miso", reason)


class AutomaticCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        os.environ["MEMORYSAFE_DB_PATH"] = str(Path(self.temp_dir.name) / "ms.sqlite3")
        server._stores.clear()
        server._store().set_automatic_mode(True)

    def tearDown(self) -> None:
        server._stores.clear()
        os.environ.pop("MEMORYSAFE_DB_PATH", None)
        self.temp_dir.cleanup()

    def test_automatic_capture_obeys_the_rule_and_keeps_the_rest(self) -> None:
        server.retention_rules(action="add", rule="Do not retain the user's pet information.")
        batch = server.automatic_capture(["Our cat Miso is twelve.", "The release is on Friday."], "personal")
        self.assertEqual([r.saved for r in batch.results], [False, True])
        refused = batch.results[0]
        self.assertEqual(refused.decision, "SKIP")
        self.assertIn("pets", refused.reason)
        self.assertEqual(server.find_memories(query="cat Miso").count, 0)
        # The refusal log names the rule, not the cat.
        with server._store()._session() as connection:
            reasons = [row["reason"] for row in connection.execute("SELECT reason FROM decision_events WHERE decision = 'SKIP_AUTO'")]
        self.assertEqual(len(reasons), 1)
        self.assertNotIn("Miso", reasons[0])

    def test_an_explicit_remember_overrules_the_rule(self) -> None:
        server.retention_rules(action="add", rule="pets")
        self.assertIn(server.remember("Our cat Miso is twelve.", "personal").decision, ("PROTECT", "STORE"))

    def test_search_words_that_match_a_rule_are_dropped(self) -> None:
        server.retention_rules(action="add", rule="pets")
        result = server.automatic_capture(["Walks every morning before work."], "personal", keywords=["dog, exercise"]).results[0]
        self.assertTrue(result.saved)
        with server._store()._session() as connection:
            stored = connection.execute("SELECT search_terms FROM memories WHERE id = ?", (result.memory_id,)).fetchone()
        self.assertFalse(stored["search_terms"])

    def test_removing_the_rule_lets_capture_keep_it_again(self) -> None:
        added = server.retention_rules(action="add", rule="pets")
        self.assertEqual([r.label for r in added.rules], ["pets"])
        server.retention_rules(action="remove", rule=added.rules[0].id)
        self.assertTrue(server.automatic_capture(["Our cat Miso is twelve."], "personal").results[0].saved)

    def test_list_says_what_is_refused(self) -> None:
        self.assertIn("No rules yet", server.retention_rules().reason)
        server.retention_rules(action="add", rule="health")
        listed = server.retention_rules()
        self.assertFalse(listed.changed)
        self.assertIn("health", listed.reason)


if __name__ == "__main__":
    unittest.main()
