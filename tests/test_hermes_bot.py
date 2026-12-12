#!/usr/bin/env python3
"""hermes_bot policy-core tests — pure stdlib, no mesh, no hermes binary.

Covers the allowlist (admin.txt seed), cooldown, trigger extraction,
ANSI stripping/reply cap, per-peer session naming, argv construction,
DM + channel dispatch with a fake hermes runner, and hub-address
parsing. The real LXMF/link delivery lives in integ-style runs, like
the other peers here.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hermes_bot as hb  # noqa: E402

H = "b" * 32
H2 = "c" * 32


def cfg(**over):
    c = dict(hb.DEFAULT_CONFIG)
    c["seed_admins_from"] = ""                 # keep tests off the real admin.txt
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

    def test_junk_hashes_dropped_and_deduped(self):
        base = tempfile.mkdtemp()
        admin_txt = os.path.join(base, "admin.txt")
        with open(admin_txt, "w") as f:
            f.write("# guild admins\n%s\n\njunk-line\n%s\n" % (H.upper(), H2))
        cfg_path = os.path.join(base, "hermes_bot.json")
        with open(cfg_path, "w") as f:
            json.dump({"seed_admins_from": admin_txt}, f)
        c = hb.load_config(cfg_path)
        self.assertEqual(c["allow"], [H, H2])      # comments/junk gone, deduped
        self.assertTrue(hb.is_allowed(H, c))

    def test_missing_admin_file_is_noop(self):
        cfg_path = os.path.join(tempfile.mkdtemp(), "hermes_bot.json")
        with open(cfg_path, "w") as f:
            json.dump({"seed_admins_from": "/nonexistent/admin.txt",
                       "allow": [H]}, f)
        self.assertEqual(hb.load_config(cfg_path)["allow"], [H])

    def test_is_user_hash(self):
        self.assertTrue(hb.is_user_hash("a" * 32))
        self.assertFalse(hb.is_user_hash("a" * 31))
        self.assertFalse(hb.is_user_hash("g" * 32))


class TestChannelsConfig(unittest.TestCase):
    def _load(self, raw):
        cfg_path = os.path.join(tempfile.mkdtemp(), "hermes_bot.json")
        with open(cfg_path, "w") as f:
            json.dump(raw, f)
        return hb.load_config(cfg_path)

    def test_hash_strip_and_defaults(self):
        self.assertEqual(hb.load_config.__module__, "hermes_bot")
        c = self._load({"channels": ["#general", " ops ", ""]})
        self.assertEqual(c["channels"], ["general", "ops"])

    def test_bad_channels_fall_back(self):
        self.assertEqual(self._load({"channels": []})["channels"], ["general"])
        self.assertEqual(self._load({"channels": 5})["channels"], ["general"])



class TestHermesBin(unittest.TestCase):
    def test_cfg_bin_override(self):
        base = tempfile.mkdtemp()
        exe = os.path.join(base, "myhermes")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(exe, 0o755)
        self.assertEqual(hb.resolve_hermes_bin(exe), exe)

    def test_fallback_when_missing(self):
        old_home = os.environ.get("HOME")
        try:
            os.environ["HOME"] = tempfile.mkdtemp()
            which = shutil.which
            shutil.which = lambda name, **k: None
            self.assertEqual(hb.resolve_hermes_bin(""), "hermes")
            # a set-but-unusable cfg_bin passes through (the error surfaces
            # at spawn time, which is more diagnosable than silent guessing)
            self.assertEqual(hb.resolve_hermes_bin("/nonexistent/h"),
                             "/nonexistent/h")
        finally:
            shutil.which = which
            if old_home is not None:
                os.environ["HOME"] = old_home


class TestHubTcp(unittest.TestCase):
    def test_explicit_passthrough(self):
        self.assertEqual(hb.parse_hub_tcp("10.0.0.9:4242"), "10.0.0.9:4242")
        self.assertEqual(hb.parse_hub_tcp("199.231.189.136:29221"),
                         "199.231.189.136:29221")
        self.assertEqual(hb.DEFAULT_CONFIG["hub_tcp"], "199.231.189.136:29221")

    def test_invalid_addresses_rejected(self):
        self.assertIsNone(hb.parse_hub_tcp(""))
        self.assertIsNone(hb.parse_hub_tcp(None))
        self.assertIsNone(hb.parse_hub_tcp("no-port-here"))
        self.assertIsNone(hb.parse_hub_tcp("host:notaport"))
        self.assertIsNone(hb.parse_hub_tcp(":6666"))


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

    def test_keys_independent(self):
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


class TestTrigger(unittest.TestCase):
    def test_leading_trigger(self):
        self.assertEqual(hb.extract_trigger("!hermes what is 2+2", "!hermes"),
                         "what is 2+2")

    def test_trigger_anywhere(self):
        self.assertEqual(hb.extract_trigger("hey !HERMES sum this", "!hermes"),
                         "sum this")

    def test_no_trigger(self):
        self.assertIsNone(hb.extract_trigger("just chatting", "!hermes"))

    def test_bare_trigger_is_ignored(self):
        self.assertIsNone(hb.extract_trigger("!hermes", "!hermes"))

    def test_empty_trigger_disables(self):
        self.assertIsNone(hb.extract_trigger("!hermes hi", ""))


class TestSessionsAndArgv(unittest.TestCase):
    def test_session_name_sanitizes(self):
        self.assertEqual(hb.session_name(H), "sHades-bbbbbbbbbbbb")
        self.assertEqual(hb.session_name(H, 2), "sHades-bbbbbbbbbbbb-2")
        self.assertEqual(hb.session_name("ch:general:abcd1234"),
                         "sHades-chgeneralabc")

    def test_argv_flag_free_and_bounded(self):
        argv = hb.build_argv("sHades-aaaaaaaa", cfg(run_budget_s=90))
        self.assertEqual(argv[argv.index("--query-file") + 1], "-")
        self.assertIn("--create-if-missing", argv)
        self.assertIn("--continue", argv)
        # hermes rejects creation overrides on --continue: runtime is bounded
        # by the bot's wall-clock cap instead (run_budget_s + pad)
        self.assertNotIn("--run-budget", argv)
        self.assertNotIn("--max-turns", argv)


class TestDMDispatch(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.bot = hb.Bot(cfg(allow=[H], cooldown_s=15), runner=self._runner)

    def _runner(self, text, session, cfg):
        self.calls.append((text, session))
        return "reply-%d" % len(self.calls), None

    def test_disallowed_gets_notice_and_no_hermes(self):
        out = self.bot.handle_dm("hello", H2)
        self.assertIn("not authorized", out)
        self.assertEqual(self.calls, [])

    def test_help_is_local(self):
        out = self.bot.handle_dm("/help", H)
        self.assertIn("/new", out)
        self.assertEqual(self.calls, [])

    def test_first_message_creates_then_resumes(self):
        self.bot.limiter = hb.RateLimiter(0)       # lift the cooldown for this test
        self.bot.handle_dm("hi", H)
        self.bot.handle_dm("again", H)
        self.assertEqual(self.calls[0][1], "sHades-dmbbbbbbbbbb")

    def test_new_bumps_generation(self):
        self.bot.limiter = hb.RateLimiter(0)
        self.bot.handle_dm("hi", H)
        out = self.bot.handle_dm("/new", H)
        self.assertIn("new conversation", out)
        self.bot.handle_dm("fresh", H)
        self.assertEqual(self.calls[-1][1], "sHades-dmbbbbbbbbbb-2")

    def test_cooldown_reply_without_hermes(self):
        self.bot.handle_dm("one", H)
        n = len(self.calls)
        out = self.bot.handle_dm("two", H)
        self.assertIn("slow down", out)
        self.assertEqual(len(self.calls), n)

    def test_hermes_error_surfaced(self):
        self.bot.runner = lambda *a: (None, "boom")
        out = self.bot.handle_dm("hi", H)
        self.assertIn("hermes error: boom", out)


class TestChannelDispatch(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.bot = hb.Bot(cfg(trigger="!hermes", cooldown_s=15),
                          runner=self._runner)
        self.bot.own_hash = "f" * 32

    def _runner(self, text, session, cfg):
        self.calls.append((text, session))
        return "answer", None

    def _msg(self, content, author=H2):
        return {"msg_id": "m1", "author_hash": author, "content": content}

    def test_own_posts_skipped(self):
        self.assertEqual(self.bot.handle_channel(
            "general", self._msg("!hermes echo", author="f" * 32)), (None, None))
        self.assertEqual(self.calls, [])

    def test_trigger_runs_hermes(self):
        reply, _ = self.bot.handle_channel("general", self._msg("!hermes 2+2?"))
        self.assertEqual(reply, "answer")
        self.assertEqual(self.calls[0][0], "2+2?")
        self.assertEqual(self.calls[0][1], "sHades-chgeneralccc")

    def test_no_trigger_ignored(self):
        self.assertEqual(self.bot.handle_channel("general", self._msg("hi all")),
                         (None, None))
        self.assertEqual(self.calls, [])

    def test_cooldown_skips_quietly(self):
        self.bot.handle_channel("general", self._msg("!hermes one"))
        self.assertEqual(self.bot.handle_channel("general", self._msg("!hermes two")),
                         (None, None))
        self.assertEqual(len(self.calls), 1)

    def test_other_channel_independent_cooldown(self):
        self.bot.handle_channel("general", self._msg("!hermes one"))
        reply, _ = self.bot.handle_channel("ops", self._msg("!hermes two"))
        self.assertEqual(reply, "answer")


class TestStatePersistence(unittest.TestCase):
    def test_roundtrip(self):
        base = tempfile.mkdtemp()
        path = os.path.join(base, "state.json")
        bot = hb.Bot(cfg(allow=[H]), runner=lambda *a: ("r", None))
        bot.own_hash = "f" * 32
        bot.handle_dm("hi", H)
        bot.handle_channel("general", {"msg_id": "m9",
                                       "author_hash": H2,
                                       "content": "!hermes q"})
        bot.cursors["general"] = "m9"               # the poller owns cursors
        bot.save_state(path)
        other = hb.Bot(cfg(allow=[H]))
        other.load_state(path)
        self.assertEqual(other.peer_state("dm:" + H)["session"],
                         "sHades-dmbbbbbbbbbb")
        self.assertEqual(other.cursors.get("general"), "m9")

    def test_corrupt_state_recovered(self):
        base = tempfile.mkdtemp()
        path = os.path.join(base, "state.json")
        with open(path, "w") as f:
            f.write("{broken")
        bot = hb.Bot(cfg(allow=[H]))
        bot.load_state(path)                        # must not raise
        self.assertEqual(bot.peer_state("dm:" + H)["session"],
                         "sHades-dmbbbbbbbbbb")


if __name__ == "__main__":
    unittest.main(verbosity=2)
