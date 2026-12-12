#!/usr/bin/env python3
"""hermes_bot policy-core tests — pure stdlib, no mesh, no hermes binary.

Covers the allowlist, cooldown, ANSI stripping/reply cap, per-peer session
naming, argv construction, and command dispatch with a fake hermes runner.
The real LXMF delivery lives in integ-style runs, like the other peers here.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hermes_bot as hb  # noqa: E402

H = "b" * 32
H2 = "c" * 32


def cfg(**over):
    c = dict(hb.DEFAULT_CONFIG)
    c.update(over)
    return c


class TestAllowlist(unittest.TestCase):
    def test_deny_by_default(self):
        self.assertFalse(hb.is_allowed(H, cfg()))
        self.assertFalse(hb.is_allowed(H, cfg(allow_all=False, allow=[])))

    def test_allowlisted_hash(self):
        self.assertTrue(hb.is_allowed(H, cfg(allow=[H])))

    def test_allow_all(self):
        self.assertTrue(hb.is_allowed(H, cfg(allow_all=True)))

    def test_junk_hashes_dropped_on_load(self):
        self.assertEqual(hb.load_config.__module__, "hermes_bot")
        raw = {"allow": [H, "zz", "a" * 31, H.upper(), 5, None]}
        import json
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(raw, f)
            path = f.name
        c = hb.load_config(path)
        self.assertEqual(c["allow"], [H])          # upper-cased normalised, junk gone
        os.unlink(path)

    def test_is_user_hash(self):
        self.assertTrue(hb.is_user_hash("a" * 32))
        self.assertFalse(hb.is_user_hash("a" * 31))
        self.assertFalse(hb.is_user_hash("g" * 32))

    def test_seed_admins_from_hub_file(self):
        base = tempfile.mkdtemp()
        admin_txt = os.path.join(base, "admin.txt")
        with open(admin_txt, "w") as f:
            f.write("# guild admins\n%s\n\njunk-line\n%s\n" % (H.upper(), H2))
        # default seed path points at ~/.sHades/admin.txt; exercise the merge
        # by writing a config that names our temp file
        import json
        cfg_path = os.path.join(base, "hermes_bot.json")
        with open(cfg_path, "w") as f:
            json.dump({"seed_admins_from": admin_txt}, f)
        c = hb.load_config(cfg_path)
        self.assertEqual(c["allow"], [H, H2])       # comments/junk gone, deduped
        self.assertTrue(hb.is_allowed(H, c))


class TestRateLimiter(unittest.TestCase):
    def test_first_ok_then_blocked_then_ok(self):
        rl = hb.RateLimiter(15)
        t = 1000.0
        ok, _ = rl.check(H, now=t)
        self.assertTrue(ok)
        ok, wait = rl.check(H, now=t + 5)
        self.assertFalse(ok)
        self.assertEqual(wait, 10)
        ok, _ = rl.check(H, now=t + 15)
        self.assertTrue(ok)

    def test_peers_independent(self):
        rl = hb.RateLimiter(15)
        self.assertTrue(rl.check(H, now=0))
        self.assertTrue(rl.check(H2, now=0))


class TestTextShaping(unittest.TestCase):
    def test_strip_ansi(self):
        self.assertEqual(hb.strip_ansi("\x1b[32mPONG\x1b[0m"), "PONG")
        self.assertEqual(hb.strip_ansi("\x1b]0;title\x07body"), "body")
        self.assertEqual(hb.strip_ansi(None), "")

    def test_cap_reply(self):
        self.assertEqual(hb.cap_reply("  hi  ", 10), "hi")
        self.assertEqual(len(hb.cap_reply("x" * 5000, 4000)), 4000)
        self.assertTrue(hb.cap_reply("x" * 5000, 4000).endswith("…"))


class TestSessionsAndArgv(unittest.TestCase):
    def test_session_name(self):
        self.assertEqual(hb.session_name(H), "sHades-" + H[:8])
        self.assertEqual(hb.session_name(H, 2), "sHades-" + H[:8] + "-2")

    def test_create_argv_carries_limits(self):
        argv = hb.build_argv("sHades-aaaaaaaa", True, cfg(run_budget_s=90, max_turns=6))
        self.assertIn("--query-file", argv)
        self.assertEqual(argv[argv.index("--query-file") + 1], "-")
        self.assertIn("--create-if-missing", argv)
        self.assertEqual(argv[argv.index("--run-budget") + 1], "90")
        self.assertEqual(argv[argv.index("--max-turns") + 1], "6")

    def test_resume_argv_has_no_overrides(self):
        argv = hb.build_argv("sHades-aaaaaaaa", False, cfg(run_budget_s=90, max_turns=6))
        self.assertNotIn("--run-budget", argv)
        self.assertNotIn("--max-turns", argv)
        self.assertIn("--continue", argv)
        self.assertEqual(argv[argv.index("--continue") + 1], "sHades-aaaaaaaa")


class TestBotDispatch(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.bot = hb.Bot(cfg(allow=[H], cooldown_s=15), runner=self._runner)

    def _runner(self, text, session, created, cfg):
        self.calls.append((text, session, created))
        return "reply-%d" % len(self.calls), None

    def test_disallowed_gets_notice_and_no_hermes(self):
        out = self.bot.handle_message("hello", H2)
        self.assertIn("not authorized", out)
        self.assertEqual(self.calls, [])

    def test_help_is_local(self):
        out = self.bot.handle_message("/help", H)
        self.assertIn("/new", out)
        self.assertEqual(self.calls, [])

    def test_first_message_creates_then_resumes(self):
        self.bot.limiter = hb.RateLimiter(0)        # lift the cooldown for this test
        self.bot.handle_message("hi", H)
        self.bot.handle_message("again", H)
        self.assertEqual([c[2] for c in self.calls], [True, False])
        self.assertEqual(self.calls[0][1], "sHades-" + H[:8])

    def test_new_bumps_generation(self):
        self.bot.limiter = hb.RateLimiter(0)
        self.bot.handle_message("hi", H)
        out = self.bot.handle_message("/new", H)
        self.assertIn("new conversation", out)
        self.bot.handle_message("fresh", H)
        self.assertEqual(self.calls[-1][1], "sHades-" + H[:8] + "-2")
        self.assertTrue(self.calls[-1][2])          # fresh session -> create flags

    def test_cooldown_reply_without_hermes(self):
        self.bot.handle_message("one", H)
        n = len(self.calls)
        out = self.bot.handle_message("two", H)
        self.assertIn("slow down", out)
        self.assertEqual(len(self.calls), n)

    def test_hermes_error_surfaced(self):
        self.bot.runner = lambda *a: (None, "boom")
        out = self.bot.handle_message("hi", H)
        self.assertIn("hermes error: boom", out)

    def test_sessions_roundtrip(self):
        base = tempfile.mkdtemp()
        path = os.path.join(base, "sessions.json")
        self.bot.handle_message("hi", H)
        self.bot.save_sessions(path)
        other = hb.Bot(cfg(allow=[H]), runner=self._runner)
        other.load_sessions(path)
        self.assertEqual(other.peer_state(H)["session"], "sHades-" + H[:8])

    def test_corrupt_sessions_recovered(self):
        base = tempfile.mkdtemp()
        path = os.path.join(base, "sessions.json")
        with open(path, "w") as f:
            f.write("{broken")
        self.bot.load_sessions(path)                # must not raise
        self.assertEqual(self.bot.peer_state(H)["session"], "sHades-" + H[:8])


if __name__ == "__main__":
    unittest.main(verbosity=2)
