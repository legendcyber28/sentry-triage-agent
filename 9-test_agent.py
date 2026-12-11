"""Tests for the parts that can break silently: SLA mapping, JSON parsing and the repair path,
the tool calls, token/cost accounting, and the T-1002 regression.

No network: the model is replaced with a scripted fake.
"""
import json, os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import llm, tools, triage

TICKETS = json.load(open("data/tickets.json"))
T1002 = next(t for t in TICKETS if t["id"] == "T-1002")


class FakeChat:
    """Scripted replacement for llm.chat. Records every prompt it is given."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, model, system, user, max_tokens=400, temperature=0.0):
        self.prompts.append(user)
        text = self.replies.pop(0) if self.replies else "{}"
        class U:
            prompt_tokens = 100
            completion_tokens = 20
        return text, U(), 1.0, 0.0


def with_fake(replies):
    fake = FakeChat(replies)
    original = llm.chat
    llm.chat = fake
    triage.model.chat = fake
    return fake, original


class TestSla(unittest.TestCase):
    def test_each_priority_maps_to_its_owner_and_window(self):
        self.assertEqual(tools.sla_for("p1"), {"first_response_minutes": 15, "owner": "on-call"})
        self.assertEqual(tools.sla_for("p2"), {"first_response_minutes": 60, "owner": "support-pod"})
        self.assertEqual(tools.sla_for("p3"), {"first_response_minutes": 480, "owner": "support-queue"})
        self.assertEqual(tools.sla_for("p4"), {"first_response_minutes": 1440, "owner": "support-queue"})

    def test_unknown_priority_falls_back_to_p3(self):
        self.assertEqual(tools.sla_for("High")["owner"], "support-queue")


class TestParsing(unittest.TestCase):
    def test_strict_parser_rejects_fenced_json(self):
        with self.assertRaises(json.JSONDecodeError):
            llm.parse_strict('```json\n{"priority": "p1"}\n```')

    def test_tolerant_parser_accepts_fenced_json(self):
        self.assertEqual(llm.parse_tolerant('```json\n{"priority": "p1"}\n```'), {"priority": "p1"})

    def test_tolerant_parser_accepts_prose_around_the_object(self):
        self.assertEqual(llm.parse_tolerant('Sure: {"priority": "p2"} hope that helps'),
                         {"priority": "p2"})

    def test_tolerant_parser_accepts_trailing_comma(self):
        self.assertEqual(llm.parse_tolerant('{"priority": "p1",}'), {"priority": "p1"})

    def test_tolerant_parser_still_rejects_garbage(self):
        with self.assertRaises(json.JSONDecodeError):
            llm.parse_tolerant("Login Issues, High priority, needs a human")


class TestTools(unittest.TestCase):
    def test_search_kb_respects_limit(self):
        self.assertEqual(len(tools.search_kb("password reset sign-in page", 3)), 3)

    def test_search_kb_returns_no_limit_everything_matching(self):
        hits = tools.search_kb("password reset sign-in page", None)
        self.assertGreaterEqual(len(hits), 3)
        self.assertLessEqual(len(hits), len(tools.kb_articles()))

    def test_search_kb_ranks_a_relevant_article_first(self):
        hits = tools.search_kb("SCIM provisioning bearer token expired", 3)
        self.assertEqual(hits[0]["tag"], "sso")

    def test_lookup_customer_finds_a_real_contact(self):
        row = tools.lookup_customer("mira.k@northwind-labs.com", naive=False)
        self.assertTrue(row["found"])
        self.assertEqual(row["plan"], "starter")
        self.assertEqual(row["columns"], 3)

    def test_lookup_customer_reports_missing_contact(self):
        row = tools.lookup_customer("nobody@example.invalid", naive=False)
        self.assertFalse(row["found"])
        self.assertEqual(row["plan"], "unknown")

    def test_naive_lookup_returns_the_same_customer(self):
        naive = tools.lookup_customer("mira.k@northwind-labs.com", naive=True)
        indexed = tools.lookup_customer("mira.k@northwind-labs.com", naive=False)
        self.assertEqual(naive["plan"], indexed["plan"])


class TestPromptSize(unittest.TestCase):
    """The whole point of the fix: naive sends every article, fixed sends three."""

    def test_naive_prompt_carries_every_article_and_fixed_does_not(self):
        valid = '{"category": "sso", "priority": "p1", "needs_human": false, "reason": "x"}'
        fake, original = with_fake([valid, valid])
        try:
            articles = tools.search_kb(T1002["subject"] + " " + T1002["body"], 3)
            triage.classify(T1002, articles, "fixed")
            triage.classify(T1002, articles, "naive")
        finally:
            triage.model.chat = original
        fixed_prompt, naive_prompt = fake.prompts[0], fake.prompts[1]
        self.assertEqual(fixed_prompt.count("[kb-"), 3)
        self.assertEqual(naive_prompt.count("[kb-"), len(tools.kb_articles()))
        self.assertGreater(len(naive_prompt), len(fixed_prompt) * 3)


class TestCost(unittest.TestCase):
    def test_cost_uses_both_models_and_both_directions(self):
        u1 = {"in": 1_000_000, "out": 0}      # small model, 1M input tokens
        u2 = {"in": 0, "out": 1_000_000}      # large model, 1M output tokens
        self.assertAlmostEqual(triage.cost_of(u1, u2), 0.17 + 0.71, places=6)

    def test_a_typical_ticket_costs_fractions_of_a_cent(self):
        u1 = {"in": 700, "out": 120}
        u2 = {"in": 900, "out": 400}
        self.assertLess(triage.cost_of(u1, u2), 0.002)
        self.assertGreater(triage.cost_of(u1, u2), 0.0)


class TestT1002Regression(unittest.TestCase):
    """The ticket that failed before: an SSO loop that locked a team out.

    The old code asked for JSON, got prose twice, and silently fell back to p3 /
    support-queue / 480 minutes. The fix sends one repair call and lands on p1 / on-call / 15.
    """
    PROSE = "Login Issues, High priority, needs a human because the whole team is locked out"
    GOOD = '{"category": "sso", "priority": "p1", "needs_human": false, "reason": "SAML NameID mismatch"}'

    def test_naive_version_reproduces_the_old_silent_misroute(self):
        fake, original = with_fake([self.PROSE, self.PROSE])
        try:
            articles = tools.search_kb(T1002["subject"] + " " + T1002["body"], 3)
            data, usage, retries = triage.classify(T1002, articles, "naive")
        finally:
            triage.model.chat = original
        self.assertEqual(retries, 2)
        self.assertEqual(data["priority"], "p3")
        self.assertEqual(tools.sla_for(data["priority"])["owner"], "support-queue")
        self.assertEqual(tools.sla_for(data["priority"])["first_response_minutes"], 480)

    def test_fixed_version_repairs_and_classifies_p1(self):
        fake, original = with_fake([self.PROSE, self.GOOD])
        try:
            articles = tools.search_kb(T1002["subject"] + " " + T1002["body"], 3)
            data, usage, retries = triage.classify(T1002, articles, "fixed")
        finally:
            triage.model.chat = original
        self.assertEqual(retries, 1)
        self.assertEqual(data["priority"], "p1")
        sla = tools.sla_for(data["priority"])
        self.assertEqual(sla["owner"], "on-call")
        self.assertEqual(sla["first_response_minutes"], 15)
        self.assertIn("p1, p2, p3, p4", fake.prompts[1])   # the repair call names the allowed values

    def test_fixed_version_falls_back_loudly_if_repair_also_fails(self):
        fake, original = with_fake([self.PROSE, self.PROSE])
        try:
            articles = tools.search_kb(T1002["subject"] + " " + T1002["body"], 3)
            data, usage, retries = triage.classify(T1002, articles, "fixed")
        finally:
            triage.model.chat = original
        self.assertEqual(retries, 2)
        self.assertTrue(data["needs_human"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
