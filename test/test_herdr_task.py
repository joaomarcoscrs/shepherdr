"""herdr-task: every module compiles, the add-on switch it reads, and (on CI only, where HOME is
a throwaway) its commands start. On a person's machine herdr-task never runs with another HOME."""
import home_guard  # noqa: F401  (first: every test on a throwaway home, never the real one)
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "mods", "tasks", "bin")
CI = os.environ.get("CI") == "true"


class HerdrTask(unittest.TestCase):
    def test_compiles(self):
        files = [os.path.join(BIN, "herdr-task")] + [os.path.join(BIN, "herdr_task", f) for f in sorted(os.listdir(os.path.join(BIN, "herdr_task"))) if f.endswith(".py")]
        files += [os.path.join(ROOT, "mods", "artifacts", "bin", "herdr-artifact"), os.path.join(ROOT, "bin", "herdr-secret"),
                  os.path.join(ROOT, "bin", "sync-shared"), os.path.join(ROOT, "bin", "shepherdr")]
        for f in files:
            with open(f, "rb") as fh:
                compile(fh.read(), f, "exec")

    def test_addon_off(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"everywhere": {"off": ["browser"]}}, f)
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.base import addon_off; print(addon_off('browser'), addon_off('voice'))")
        env = {**os.environ, "HERDR_TASK_SETTINGS": f.name}
        out = subprocess.run([sys.executable, "-c", code, BIN], capture_output=True, text=True, env=env)
        os.unlink(f.name)
        self.assertEqual(out.stdout.split(), ["True", "False"], out.stderr)

    def test_tell_takes_a_chat_mention(self):
        """A chat's #-mention (core/mentions.js) names its Assistant for tell-assistant: whole, its target, or #name."""
        code = ("import sys, json; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.machines import _find;"
                "rows = [{'target': 'vm-demo/t3', 'route': 'vm-demo', 'space': 'sp-shop', 'space_name': 'shop'},"
                "        {'target': 't1', 'route': None, 'space': 'sp-web', 'space_name': 'web'}];"
                "print(json.dumps([[a['target'] for a in _find(rows, t)] for t in sys.argv[2:]]))")
        forms = ["[#shop](space:vm-demo/sp-shop)", "space:vm-demo/sp-shop", "vm-demo/sp-shop", "sp-shop", "#shop", "[#web](space:sp-web)", "#nope"]
        out = subprocess.run([sys.executable, "-c", code, BIN, *forms], capture_output=True, text=True)
        self.assertEqual(json.loads(out.stdout), [["vm-demo/t3"]] * 5 + [["t1"], []], out.stderr)

    @unittest.skipUnless(CI, "runs only on CI: herdr-task never runs with a changed HOME on a person's machine")
    def test_commands_start(self):
        home = tempfile.mkdtemp()
        env = {**os.environ, "HOME": home, "HERDR_TASK_STORE": os.path.join(home, "tasks")}
        for args in (["--help"], ["--version"], ["list", "--help"], ["machines", "sync", "--help"]):
            p = subprocess.run([sys.executable, os.path.join(BIN, "herdr-task"), *args], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, f"herdr-task {' '.join(args)}: {p.stderr}")


class Autopilot(unittest.TestCase):
    """Autopilot's Everywhere and each space's own (herdr_task/autopilot.py), in a throwaway store,
    heartbeat folder and settings file: herdr-app and hc are never run (the window's spaces are given)."""

    def setUp(self):
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.autopilot as ap
        self.ap, self.io, self.redirect = ap, io, contextlib.redirect_stdout
        self.tmp = tempfile.mkdtemp()
        self.lists = []  # the task lists a wake looks at (waiting())
        self.folder = os.path.join(self.tmp, "tt-repo")
        os.makedirs(self.folder)
        store = os.path.join(self.tmp, "tasks")

        def never(*a, **k):
            raise AssertionError("ran a program")
        import herdr_task.settings as settings
        self.settings_file = os.path.join(self.tmp, "shepherdr.json")
        p = mock.patch.object(settings, "SETTINGS", self.settings_file)
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("STORE", store), ("STATE", os.path.join(store, ".autopilot.json")),
                            ("HEARTBEATS", os.path.join(self.tmp, "beats")), ("run", never), ("hc_json", never),
                            ("space_info", lambda s: ("~", self.folder) if s == "sp1" else (None, None)),
                            ("window_spaces", lambda: None), ("ensure_scheduler", self.scheduler),
                            ("coordinator_in", lambda s: None), ("store_files", lambda: self.lists)):
            p = mock.patch.object(ap, name, value)
            p.start()
            self.addCleanup(p.stop)

    def scheduler(self, quiet=False):
        self.schedulers = getattr(self, "schedulers", 0) + 1
        return {}

    def cmd(self, sub, **kw):
        import argparse
        args = argparse.Namespace(autopilot=sub, json=True, space=None, everywhere=False, every=None, on=None, heartbeat=None,
                                  name=None, space_folder=None, here=False)
        for k, v in kw.items():
            setattr(args, k, v)
        out = self.io.StringIO()
        with self.redirect(out):
            self.ap.cmd_autopilot(args)
        return json.loads(out.getvalue())

    def test_the_rule_is_cores(self):
        """The cases core/autopilot.test.js checks pilotFor() on."""
        with open(os.path.join(ROOT, "core", "autopilot.cases.json")) as f:
            cases = json.load(f)["cases"]
        for c in cases:
            eff = self.ap.resolve(c["file"], c["file"]["spaces"].get(c["space"]), c["space"], c.get("settings", {}))
            got = {"on": eff["on"], "every": (eff["every"] or {}).get("text"), "events": eff["events"], "own": eff["own"]}
            self.assertEqual(got, c["expect"], c["name"])

    def test_a_spaces_old_settings_go(self):
        """Version 1's per-space schedule and events (and a switch on Everywhere) go on the next
        read; a space keeps its on/off and how its wakes went."""
        os.makedirs(self.ap.STORE)
        with open(self.ap.STATE, "w") as f:
            json.dump({"version": 1, "everywhere": {"on": True}, "spaces": {
                "on1": {"on": True, "every": self.ap.parse_every("every 30 minutes"), "events": ["ready"], "next_run": 5},
                "off1": {"on": False, "every": self.ap.parse_every("weekdays 9:00"), "events": []}}}, f)
        with self.ap.state():
            pass
        with open(self.ap.STATE) as f:
            d = json.load(f)
        self.assertEqual(d["version"], 2)
        self.assertNotIn("on", d["everywhere"])
        self.assertEqual(d["spaces"]["on1"]["on"], True)
        for a in d["spaces"].values():
            self.assertFalse({"every", "events"} & set(a))
        on1 = next(v for v in self.cmd("list")["spaces"] if v["space"] == "on1")
        self.assertEqual((on1["on"], on1["every"], on1["events"]), (True, "every 60 minutes", []))

    def test_everywhere_unless_a_space_sets_its_own(self):
        e = self.cmd("set", everywhere=True, every="every 30 minutes", on="ready")
        self.assertEqual((e["everywhere"], e["every"], e["events"]), (True, "every 30 minutes", ["ready"]))
        # kept in Shepherdr settings, with everything else there
        with open(self.settings_file) as f:
            self.assertEqual(json.load(f)["everywhere"]["autopilot"], {"every": "every 30 minutes", "events": ["ready"]})
        v = self.cmd("show", space="sp1")
        self.assertEqual((v["on"], v["every"], v["events"], v["own"]), (False, "every 30 minutes", ["ready"], []))
        # switched on in its header: Everywhere's schedule, a next wake
        v = self.cmd("on", space="sp1")
        self.assertEqual((v["on"], v["every"], v["heartbeat"]), (True, "every 30 minutes", self.ap.heartbeat_path()))
        self.assertTrue(v["next_run"])
        self.assertTrue(os.path.exists(self.ap.heartbeat_path()))
        # Everywhere's schedule changes reach it
        v0 = v["next_run"]
        self.cmd("set", everywhere=True, every="weekdays 9:07")
        v = self.cmd("show", space="sp1")
        self.assertEqual(v["every"], "weekdays 9:07")
        self.assertNotEqual(v["next_run"], v0)
        # its own schedule wins there (and gets its own next wake); its events still follow Everywhere's
        v = self.cmd("set", space="sp1", every="every 2 hours")
        self.assertEqual((v["every"], v["events"], v["own"]), ("every 2 hours", ["ready"], ["every"]))
        self.assertEqual(self.cmd("show", space="sp2")["every"], "weekdays 9:07")
        self.cmd("set", everywhere=True, every="every 60 minutes")
        self.assertEqual(self.cmd("show", space="sp1")["every"], "every 2 hours")
        # "default": back to Everywhere's
        v = self.cmd("set", space="sp1", every="default")
        self.assertEqual((v["every"], v["own"]), ("every 60 minutes", []))
        with open(self.settings_file) as f:
            self.assertNotIn("sp1", json.load(f).get("spaces", {}))
        # a schedule that isn't one is refused, and one written by hand is passed over
        with self.assertRaises(self.ap.Fail):
            self.cmd("set", space="sp1", every="whenever")
        self.assertEqual(self.ap.resolve({}, {}, "sp1", {"spaces": {"sp1": {"autopilot": {"every": "whenever"}}}})["every"]["text"], "every 60 minutes")
        # Everywhere can't switch spaces on or off
        for sub in ("on", "off", "run-now"):
            with self.assertRaises(self.ap.Fail):
                self.cmd(sub, everywhere=True)
        v = self.cmd("off", space="sp1")
        self.assertEqual((v["on"], v["next_run"]), (False, None))
        self.assertEqual([x["space"] for x in self.cmd("list")["spaces"]], ["sp1"])

    def test_heartbeats(self):
        """Everywhere's file from before, until Settings has one; a space's own wins there."""
        v = self.cmd("heartbeat")
        self.assertEqual((v["heartbeat"], v["heartbeat_from"], v["blank"]), (self.ap.heartbeat_path(), "file", False))
        with open(v["heartbeat"]) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        # the starter is a real heartbeat: a wake brings it as it is
        self.assertIn("Push the project forward", self.ap.message("sp1", {}, ["run now"]))
        with open(v["heartbeat"], "w") as f:
            f.write("Ship the docs.\n")
        self.assertIn("Ship the docs.", self.ap.message("sp1", {}, ["run now"]))
        self.cmd("set", everywhere=True, heartbeat="Keep the tests green.")
        self.cmd("set", space="sp1", heartbeat="Only the web app.")
        one, two = self.ap.message("sp1", {}, ["run now"]), self.ap.message("sp2", {}, ["run now"])
        self.assertIn("Only the web app.", one)
        self.assertIn("this space's own", one)
        self.assertIn("Keep the tests green.", two)
        self.assertNotIn("Ship the docs.", two)
        self.assertEqual(self.cmd("heartbeat", space="sp1")["heartbeat_from"], "space")
        self.assertEqual(self.cmd("show", space="sp1")["own"], ["heartbeat"])

    def test_old_starter_gets_the_new_one(self):
        """An earlier version's starter, never edited, stands for today's: the file is rewritten,
        Settings' words are read as it; an edited one is kept, an empty one stays blank."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = self.ap.OLD_STARTERS[-1]  # the first starter, a form to fill in
        with open(path, "w") as f:
            f.write(old)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path, "w") as f:
            f.write("  " + old.strip() + "\n\n")
        self.assertIn("Push the project forward", self.ap.message("sp1", {}, ["run now"]))
        # edited, even a little: kept as the person wrote it
        edited = old.replace("Priorities:\n-", "Priorities:\n- the docs")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("heartbeat")
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        # in Settings, Everywhere's or a space's own: read as today's
        self.cmd("set", space="sp1", heartbeat=old)
        v = self.cmd("show", space="sp1")
        self.assertEqual((v["heartbeat_text"], v["blank"]), (self.ap.STARTER, False))
        self.assertIn("Push the project forward", self.ap.message("sp1", {}, ["run now"]))
        # empty: no heartbeat, and a wake says so
        self.cmd("set", space="sp1", heartbeat="")
        self.assertTrue(self.cmd("show", space="sp1")["blank"])
        self.assertIn("not written yet", self.ap.message("sp1", {}, ["run now"]))

    def test_the_last_starter_upgrades_with_a_backup(self):
        """A machine still on the starter that said "Don't invent work" gets today's, the old one kept
        as everywhere.md.bak; a file the person edited is left as it is, with no backup."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        last = next(x for x in self.ap.OLD_STARTERS if "Don't invent work" in x)
        with open(path, "w") as f:
            f.write(last)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path + ".bak") as f:
            self.assertEqual(f.read(), last)
        os.remove(path + ".bak")
        # today's starter: nothing to do, no backup
        self.cmd("list")
        self.assertFalse(os.path.exists(path + ".bak"))
        # edited: kept, no backup
        edited = last.replace("4. New tasks: only follow-ups I asked for", "4. New tasks: only what I ask for")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        self.assertFalse(os.path.exists(path + ".bak"))
        self.assertIn("4. New tasks: only what I ask for", self.ap.message("sp1", {}, ["run now"]))

    def test_the_asking_starter_upgrades_with_a_backup(self):
        """3.1.5's starter (which told it to ask) becomes today's deciding one, kept as everywhere.md.bak;
        an edited one stays as it is, with no backup."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        last = next(x for x in self.ap.OLD_STARTERS if "ask me once, in one clear question" in x)
        with open(path, "w") as f:
            f.write(last)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path + ".bak") as f:
            self.assertEqual(f.read(), last)
        os.remove(path + ".bak")
        edited = last.replace("At most 2 a wake", "At most 1 a wake")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        self.assertFalse(os.path.exists(path + ".bak"))

    def test_a_wake_decides_instead_of_asking(self):
        """The wake and the starter tell it to make the calls itself and never ask; only a take-over,
        for what's critical, goes to the person as an alert."""
        m = self.ap.message("sp1", {}, ["schedule"])
        for words in ("Never ask the person a question on a wake", "pick the best option", "Never ask me a question",
                      "Take over: the only time you stop for me", "herdr-task alert", "carry on with other work",
                      "answer it yourself"):
            self.assertIn(words, m)
        for words in ("ask me once", "Ask before anything", "Tell me in a line if it looks right"):
            self.assertNotIn(words, m)

    def test_a_wake_drives_the_project(self):
        """By default a wake asks for new tasks that push the project forward, toward the space's
        Direction when it has one (else the project's own), and a quiet reply only when there's
        truly nothing worth doing."""
        m = self.ap.message("sp1", {}, ["schedule"])
        for words in ("Push the project forward", "add and start the next most valuable", "Direction: none set",
                      "truly nothing worth doing", "Never merge, Accept"):
            self.assertIn(words, m)
        self.assertNotIn("Don't invent work", m)
        self.cmd("set", space="sp1", direction="  Launch the\n shop  ")
        v = self.cmd("show", space="sp1")
        self.assertEqual((v["direction"], v["own"]), ("Launch the shop", ["direction"]))
        self.assertIn("Direction (set by the person, Shepherdr settings > Autopilot): Launch the shop", self.ap.message("sp1", {}, ["schedule"]))
        self.assertIn("Direction: none set", self.ap.message("sp2", {}, ["schedule"]))
        self.cmd("set", space="sp1", direction="")
        self.assertEqual(self.cmd("show", space="sp1")["direction"], "")

    def test_check_and_pushed_copies(self):
        self.assertEqual(self.cmd("check", every="Weekdays 9:00")["every"], "Weekdays 9:00")
        self.assertEqual(self.cmd("check", every="off")["every"], None)
        with self.assertRaises(self.ap.Fail):
            self.cmd("check", every="whenever")
        # a copy the window pushed here: its machine holds the truth
        with open(self.settings_file, "w") as f:
            json.dump({"pushed_from": "herdr-app", "here": "vm"}, f)
        with self.assertRaises(self.ap.Fail):
            self.cmd("set", space="sp1", every="every 2 hours")

    def test_complete_turns_it_off(self):
        import argparse
        self.cmd("on", space="sp1")
        out = self.io.StringIO()
        with self.redirect(out):
            self.ap.cmd_complete(argparse.Namespace(space="sp1", evidence="All docs merged.", json=True))
        v = json.loads(out.getvalue())
        self.assertEqual((v["on"], v["completed"]["text"]), (False, "All docs merged."))

    def test_list_names_a_space_as_the_screens_do(self):
        self.cmd("on", space="sp1")
        args = __import__("argparse").Namespace(autopilot="list", json=False)
        out = self.io.StringIO()
        with self.redirect(out):
            self.ap.cmd_autopilot(args)
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("Everywhere: Every hour"), lines)
        self.assertTrue(lines[1].startswith("tt-repo: Autopilot on"), lines)

    def test_on_starts_this_machines_scheduler(self):
        self.cmd("on", space="sp1")
        self.assertEqual(getattr(self, "schedulers", 0), 1)
        self.cmd("off", space="sp1")
        self.assertEqual(self.schedulers, 1)

    def test_a_folder_told_from_another_machines_window(self):
        # A VM has no window: the machine whose window lists the space says its name and folder.
        v = self.cmd("on", space="sp7", name="exedev", space_folder=self.folder)
        self.assertEqual((v["on"], v["name"], v["folder"]), (True, "exedev", self.folder))

    def remote(self, answers):
        """herdr-task on other machines, as cli.remote_run runs it: answers[machine](argv) -> its JSON out."""
        from unittest import mock
        import subprocess
        import herdr_task.cli as cli
        self.sent = []

        def run(machine, argv, timeout=None):
            self.sent.append((machine, argv))
            out = answers[machine](argv)
            return subprocess.CompletedProcess(argv, 0 if out is not None else 1, json.dumps(out) if out is not None else "", "" if out is not None else "hc: unreachable")
        p = mock.patch.object(cli, "remote_run", run)
        p.start()
        self.addCleanup(p.stop)

    def test_another_machines_space_is_switched_there(self):
        from unittest import mock
        win = [{"id": "sp1", "name": "~", "folder": self.folder},
               {"id": "vm/sp9", "machine": "vm", "name": "exedev", "folder": "/home/exedev"}]
        p = mock.patch.object(self.ap, "window_spaces", lambda: win)
        p.start()
        self.addCleanup(p.stop)
        self.remote({"vm": lambda argv: {"space": "sp9", "on": argv[1] == "on", "name": "exedev", "trigger": "Every hour"}})
        v = self.cmd("on", space="vm/sp9")
        self.assertEqual(self.sent, [("vm", ["autopilot", "on", "--space", "sp9", "--json", "--name", "exedev", "--space-folder", "/home/exedev"])])
        self.assertEqual((v["space"], v["machine"], v["on"]), ("vm/sp9", "vm", True))
        # Nothing here wakes it: no record of it on this machine, and this machine's scheduler isn't asked.
        self.assertFalse(os.path.exists(self.ap.STATE))
        self.assertEqual(getattr(self, "schedulers", 0), 0)
        self.cmd("run-now", space="vm/sp9")
        self.assertEqual(self.sent[-1][1][:4], ["autopilot", "run-now", "--space", "sp9"])

    def test_another_machines_refusal_is_said_here(self):
        self.remote({"vm": lambda argv: {"error": "Autopilot is off in this space: turn it on first."}})
        with self.assertRaises(self.ap.Fail) as e:
            self.cmd("run-now", space="vm/sp9")
        self.assertIn("turn it on first", str(e.exception))
        self.remote({"vm": lambda argv: None})
        with self.assertRaises(self.ap.Fail) as e:
            self.cmd("off", space="vm/sp9")
        self.assertIn("Couldn't reach vm", str(e.exception))

    def test_another_machines_space_is_set_here_by_its_full_id(self):
        self.remote({})
        v = self.cmd("set", space="vm/sp9", every="every 2 hours")
        with open(self.settings_file) as f:
            self.assertEqual(json.load(f)["spaces"]["vm/sp9"]["autopilot"], {"every": "every 2 hours"})
        self.assertEqual((v["space"], v["own"], self.sent), ("vm/sp9", ["every"], []))

    def test_list_holds_every_machines_spaces(self):
        from unittest import mock
        self.cmd("on", space="sp1")
        self.cmd("on", space="spgone")  # a space the window no longer lists
        win = [{"id": "sp1", "name": "~", "folder": self.folder}, {"id": "sp2", "name": "docs", "folder": "/tmp/docs"},
               {"id": "vm/sp9", "machine": "vm", "name": "exedev", "folder": "/home/exedev"},
               {"id": "vm/sp8", "machine": "vm", "name": "~", "folder": "/home/exedev/dev/game"},
               {"id": "mini/sp5", "machine": "mini", "name": "Home", "folder": "/Users/me"}]
        p = mock.patch.object(self.ap, "window_spaces", lambda: win)
        p.start()
        self.addCleanup(p.stop)
        self.remote({"vm": lambda argv: {"everywhere": {"trigger": "Every hour"},
                                         "spaces": [{"space": "sp9", "on": True, "trigger": "Every hour", "next_run": None, "own": []}]},
                     "mini": lambda argv: None})
        out = self.cmd("list")
        self.assertEqual(sorted(m for m, _ in self.sent), ["mini", "vm"])
        self.assertTrue(all(argv == ["autopilot", "list", "--here", "--json"] for _, argv in self.sent))
        got = {v["space"]: v for v in out["spaces"]}
        self.assertEqual(list(got), ["sp1", "sp2", "vm/sp9", "vm/sp8", "mini/sp5"])
        self.assertEqual([got[k]["on"] for k in ("sp1", "sp2", "vm/sp9", "vm/sp8")], [True, False, True, False])
        self.assertTrue(got["mini/sp5"].get("unreachable"))
        lines = [self.ap.line_of(v) for v in out["spaces"]]
        self.assertTrue(lines[2].startswith("exedev on vm: Autopilot on"), lines)
        self.assertTrue(lines[3].startswith("game on vm: Autopilot off"), lines)
        self.assertEqual(lines[4], "Home on mini: can't tell, mini didn't answer")
        # --here: this machine's only, nothing asked elsewhere
        self.sent = []
        self.assertEqual([v["space"] for v in self.cmd("list", here=True)["spaces"]], ["sp1", "sp2"])
        self.assertEqual(self.sent, [])

    def test_the_parking_starter_upgrades_with_a_backup(self):
        """SHEP-40: 3.1.7's starter (whose quiet wakes parked behind an Accept with a bare no-reply)
        becomes today's, kept as everywhere.md.bak; an edited one stays as it is."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        last = self.ap.OLD_STARTERS[0]
        self.assertIn("Reply only <hc no-reply/> when there's truly nothing worth doing", last)
        self.assertIn("Never ask me a question on a wake", last)
        with open(path, "w") as f:
            f.write(last)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path + ".bak") as f:
            self.assertEqual(f.read(), last)
        for words in ("Never park on a task waiting for my Accept", "never a limit of your own",
                      'end with <hc no-reply why="', "never a bare <hc no-reply/>"):
            self.assertIn(words, self.ap.STARTER)
        self.assertNotIn("Reply only <hc no-reply/>", self.ap.STARTER)
        # in Settings, as it was: read as today's
        self.cmd("set", space="sp1", heartbeat=last)
        self.assertEqual(self.cmd("show", space="sp1")["heartbeat_text"], self.ap.STARTER)
        # edited: kept, no backup
        os.remove(path + ".bak")
        edited = last.replace("At most 2 a wake", "At most 1 a wake")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        self.assertFalse(os.path.exists(path + ".bak"))

    def test_a_wake_never_parks_on_an_accept(self):
        """SHEP-40, tor-gameboy: TG-2 Ready, TG-3 queued after it and TG-4 after TG-3. The wake names
        what waits on the person, asks for work around it, a why on a quiet reply, and no self-made limits."""
        p = os.path.join(self.tmp, "tasks", "dev-tor-gameboy.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            json.dump({"folder": self.folder, "prefix": "TG", "tasks": [
                {"id": 1, "state": "done", "space": "sp1"},
                {"id": 2, "state": "ready", "space": "sp1"},
                {"id": 3, "state": "queued", "after": [2]},
                {"id": 4, "state": "queued", "after": [3]},
                {"id": 5, "state": "ready", "space": "sp1"},
                {"id": 6, "state": "ready", "space": "sp9"},
                {"id": 7, "state": "queued", "after": [6], "space": "sp9"}]}, f)
        self.lists = [p]
        a = {"folder": self.folder, "progress": {"text": "TG-3 queued behind it (Elias pace: one at a time).", "at": self.ap.now()}}
        self.assertEqual(self.ap.waiting("sp1", a), ["TG-2 is Ready, waiting on the person's Accept; TG-3 and TG-4 wait behind it"])
        self.assertEqual(self.ap.waiting("sp9", {}), ["TG-6 is Ready, waiting on the person's Accept; TG-7 waits behind it"])
        m = self.ap.message("sp1", a, ["schedule"])
        for words in ("Waiting on the person:\n- TG-2 is Ready, waiting on the person's Accept; TG-3 and TG-4 wait behind it",
                      "never parks you", "work that doesn't need it", "say in one line what waits on the person's Accept",
                      "never a limit or pace of your own", "doesn't apply", '<hc no-reply why="..."/>',
                      "never a bare <hc no-reply/>"):
            self.assertIn(words, m)
        # nothing waiting: no such section
        self.lists = []
        self.assertNotIn("Waiting on the person", self.ap.message("sp1", a, ["schedule"]))

    def wake(self, ago, turn=3):
        """sp1 on, with a wake delivered to t9 `ago` ms back (its turn then: `turn`)."""
        self.cmd("on", space="sp1")
        with self.ap.state() as d:
            a = d["spaces"]["sp1"]
            a.pop("pending", None)  # the first wake switching on queued: this one stands for it
            a["inflight"] = {"at": self.ap.now() - ago, "reason": "schedule", "to": "t9", "turn": turn}
            self.ap.log_wake(a, "schedule", "Delivered", a["inflight"]["at"])

    def settled(self, k):
        """settle() with the Assistant as `k` (hc get's): the wake left, if its turn ended."""
        from unittest import mock
        k = {"state": "live", "foreground": {"name": "claude"}, **k}
        with mock.patch.object(self.ap, "hc_json", lambda *a: k), self.ap.state() as d:
            self.ap.settle(d["spaces"]["sp1"])
            return d["spaces"]["sp1"]

    def test_a_wake_ends_with_its_turn(self):
        """SHEP-34: the header leaves "Waking" once the wake's turn ends, by its count or, should
        that miss it, the Assistant idle a while; else after the timeout."""
        done = {"turn": 4, "status": {"state": "done"}}
        self.wake(5000)
        self.assertIn("inflight", self.settled({"turn": 4, "status": {"state": "working"}}))
        a = self.settled(done)
        self.assertNotIn("inflight", a)
        self.assertEqual(a["last_wake"]["outcome"], "Turn ended, no progress saved")
        self.assertEqual(self.cmd("show", space="sp1")["inflight"], None)
        # its turn not counted: idle a while after the wake ends it, not at once
        self.wake(5000)
        self.assertIn("inflight", self.settled({"turn": 3, "status": {"state": "idle"}, "status_ms": self.ap.now() - 60000}))
        # SHEP-40: a one-second quiet turn the count missed: its status settled after the wake ends it at once
        self.wake(5000)
        a = self.settled({"turn": 3, "status": {"state": "done"}, "status_ms": self.ap.now() - 4000})
        self.assertNotIn("inflight", a)
        self.assertEqual(a["last_wake"]["outcome"], "Turn ended, no progress saved")
        self.assertEqual(self.cmd("show", space="sp1")["inflight"], None)
        # still working since the wake: not ended
        self.wake(5000)
        self.assertIn("inflight", self.settled({"turn": 3, "status": {"state": "working"}, "status_ms": self.ap.now() - 4000}))
        self.wake(self.ap.IDLE_AFTER_MS + 1000)
        self.assertNotIn("inflight", self.settled({"turn": 3, "status": {"state": "idle"}}))
        # asking the person something: still its wake, until the timeout
        self.wake(self.ap.IDLE_AFTER_MS + 1000)
        self.assertIn("inflight", self.settled({"turn": 3, "status": {"state": "blocked"}}))
        self.wake(self.ap.TURN_MAX_MS + 1000)
        self.assertEqual(self.settled({"turn": 3, "status": {"state": "working"}})["last_wake"]["outcome"],
                         "No turn end seen, no progress saved")
        # its agent quit (a shell left) or its terminal gone
        self.wake(5000)
        self.assertEqual(self.settled({"foreground": {"name": "bash"}, "turn": 3})["last_wake"]["outcome"],
                         "Assistant stopped, no progress saved")

    def test_switching_on_wakes_at_once(self):
        """SHEP-5: switched on, its first wake goes now (not one interval later); already on, no second one."""
        from unittest import mock
        v = self.cmd("on", space="sp1")
        # no Assistant running yet: queued, said so, and still a scheduled wake after it
        self.assertEqual(v["pending"]["reasons"], ["switched on"])
        self.assertTrue(v["next_run"])
        self.cmd("off", space="sp1")
        self.assertEqual(self.cmd("show", space="sp1")["pending"], None)
        k = {"state": "live", "foreground": {"name": "claude"}, "turn": 2, "status": {"state": "idle"}}
        sent = []
        with mock.patch.object(self.ap, "hc_json", lambda *a: k), mock.patch.object(self.ap, "coordinator_in", lambda s: "t9"), \
                mock.patch.object(self.ap, "typing", lambda *a: False), \
                mock.patch.object(self.ap, "news_send", lambda to, m, check=True: sent.append(m) or True):
            v = self.cmd("on", space="sp1")
            self.assertEqual((len(sent), v["inflight"]["reason"]), (1, "switched on"))
            self.assertIn('reason="switched on"', sent[0])
            self.cmd("on", space="sp1")
        self.assertEqual(len(sent), 1)

    def test_run_now_goes_after_a_wake_whose_turn_ended(self):
        """A wake the scheduler hasn't closed yet never holds Run now back."""
        from unittest import mock
        self.wake(5000)
        k = {"state": "live", "foreground": {"name": "claude"}, "turn": 4, "status": {"state": "done"}}
        sent = []
        with mock.patch.object(self.ap, "hc_json", lambda *a: k), mock.patch.object(self.ap, "coordinator_in", lambda s: "t9"), \
                mock.patch.object(self.ap, "typing", lambda *a: False), \
                mock.patch.object(self.ap, "news_send", lambda to, m, check=True: sent.append(to) or True):
            v = self.cmd("run-now", space="sp1")
        self.assertEqual(sent, ["t9"])
        self.assertEqual((v["inflight"]["reason"], v["inflight"]["turn"]), ("run now", 4))
        self.assertEqual([w["outcome"] for w in v["wakes"]], ["Turn ended, no progress saved", "Delivered"])


class RemoteInstall(unittest.TestCase):
    """herdr-task --on installs itself on the other machine first, never over a machine that holds its source."""

    def setUp(self):
        from unittest import mock
        import subprocess
        sys.path.insert(0, BIN)
        import herdr_task.cli as cli
        self.cli, self.store, self.ran, self.wrote = cli, tempfile.mkdtemp(), [], []
        self.source = False

        def run(argv, cwd=None, check=False):
            self.ran.append(argv)
            code = 0 if argv[:2] != ["hc", "exec"] or "test" not in argv else (0 if self.source else 1)
            return subprocess.CompletedProcess(argv, code, "{}" if "test" not in argv else "", "")

        def write(argv, **kw):
            self.wrote.append(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        for name, value in (("run", run), ("STORE", self.store), ("sync_held", lambda: None), ("guard", lambda a: None),
                            ("install_secret", lambda m: None)):
            p = mock.patch.object(cli, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(cli.subprocess, "run", write)
        p.start()
        self.addCleanup(p.stop)

    def test_a_machine_without_the_source_gets_this_copy(self):
        self.cli.remote_run("vm", ["autopilot", "list", "--json"])
        self.assertEqual(self.wrote[0][:5], ["hc", "file", "write", "--on", "vm"])

    def test_a_machine_holding_the_source_is_never_written_to(self):
        self.source = True
        self.cli.remote_run("mini", ["autopilot", "list", "--json"])
        self.cli.remote_run("mini", ["autopilot", "list", "--json"])
        self.assertEqual(self.wrote, [])
        self.assertEqual(sum(1 for a in self.ran if "test" in a), 1)  # asked once, then remembered
        self.assertEqual(self.ran[-1][-3:], ["autopilot", "list", "--json"])


class AutomationMachine(unittest.TestCase):
    """auto list/show --json say whose an automation is: none here, the machine through --on (SHEP-43)."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.cli as cli
        self.cli, self.answer = cli, ""
        p = mock.patch.object(cli, "remote_run", lambda m, argv: subprocess.CompletedProcess(argv, 0, self.answer, ""))
        p.start()
        self.addCleanup(p.stop)

    def remote(self, argv, answer):
        from unittest import mock
        import io
        self.answer = json.dumps(answer)
        with mock.patch.object(sys, "stdout", io.StringIO()) as out:
            self.cli.remote("vm-b", argv)
        return json.loads(out.getvalue())

    def test_a_list_from_another_machine_names_it(self):
        got = self.remote(["auto", "list", "--json", "--all"], [{"ref": "X-A1", "folder": "/w", "machine": None}])
        self.assertEqual(got[0]["machine"], "vm-b")

    def test_one_from_another_machine_names_it(self):
        got = self.remote(["auto", "show", "--json", "X-A1"], {"ref": "X-A1", "folder": "/w", "machine": None})
        self.assertEqual(got["machine"], "vm-b")

    def test_a_feed_is_left_as_it_is(self):
        got = self.remote(["auto", "feed", "--json"], {"folder": "/w", "prefix": "X", "tasks": []})
        self.assertNotIn("machine", got)

    def test_here_it_names_none(self):
        import herdr_task.automations as au
        s = type("S", (), {"loc": {"folder": "/w"}, "prefix": "X", "data": {}})()
        with __import__("unittest").mock.patch.object(au, "settings_for", lambda s, sp: {"automations": {}}):
            v = au.auto_view(s, {"id": 1, "title": "t"})
        self.assertIsNone(v["machine"])


class SchedulerRound(unittest.TestCase):
    """The scheduler's round (automations.one_pass) and the window's or service's tick share one lock,
    both every 15 s. SHEP-34: a round that found the tick holding it skipped, and in step with the
    tick it skipped every time, so no autopilot wake was ever closed (the header stuck on "Waking")."""

    def test_a_round_waits_for_the_tick_and_runs(self):
        import fcntl
        import threading
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.automations as au
        import herdr_task.autopilot as ap
        import herdr_task.home as home
        store = tempfile.mkdtemp()
        ran = []
        patches = [mock.patch.object(au, "STORE", store), mock.patch.object(au, "SEEN", os.path.join(store, ".seen.json")),
                   mock.patch.object(au, "store_files", lambda *a: []), mock.patch.object(ap, "autopilot_pass", ran.append),
                   mock.patch.object(home, "home_pass", lambda r: None)]
        patches += [mock.patch.object(au, n, lambda *a, **k: None) for n in (
            "retry_pass", "archive_pass", "news_pass", "end_done_pass", "memory_guard", "backup_pass", "cli_check_pass", "machines_pass")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        # a tick holds the lock as the round starts, and lets go a moment later
        tick = open(os.path.join(store, ".tick.lock"), "a")
        fcntl.flock(tick, fcntl.LOCK_EX)
        threading.Timer(0.5, lambda: (fcntl.flock(tick, fcntl.LOCK_UN), tick.close())).start()
        au.one_pass({})
        self.assertEqual(len(ran), 1, "the round gave way to the tick and skipped autopilot")
        self.assertTrue(os.path.exists(os.path.join(store, ".seen.json")))
        # a lock held past the wait: this round skips, the scheduler tries again in 15 s
        with open(os.path.join(store, ".tick.lock"), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch.object(au, "LOCK_WAIT_S", 0.3):
                au.one_pass({})
        self.assertEqual(len(ran), 1)


class MemoryGuardRepeat(unittest.TestCase):
    """#1047: memory hovering at 85-86% toasted every tick: each dip to 85% removed the guard file and with it
    the time of the last alert. Now one alert per 30 min while it stays near the limit."""

    def test_one_alert_while_memory_hovers(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.tick as tick
        import herdr_task.machine as machine
        store = tempfile.mkdtemp()
        mem, clock, labels = [86], [10_000_000], []
        ok = type("R", (), {"returncode": 0})()
        for obj, name, value in ((tick, "GUARD_FILE", os.path.join(store, ".memory-guard.json")),
                                 (machine, "sample", lambda: {"memory": mem[0]}), (tick, "now", lambda: clock[0]),
                                 (tick, "end_done_pass", lambda r, pressed=False: []),
                                 (tick, "hc_json", lambda *a: {"state": "live"} if a[0] == "get" else {"terminals": []}),
                                 (tick, "run", lambda argv: (labels.append(argv), ok)[1]), (tick, "machine_name", lambda: "vm")):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        for reading in [86, 85, 86, 85, 86, 86, 85, 86]:  # one tick every 15 s for two minutes
            mem[0] = reading
            tick.memory_guard({})
            clock[0] += 15_000
        self.assertEqual(len(labels), 1, "alerted again after a dip to the limit")
        clock[0] += tick.GUARD_ALERT_EVERY_MS
        mem[0] = 86
        tick.memory_guard({})
        self.assertEqual(len(labels), 2, "half an hour on, still high: told again")
        # well under: forgotten, so a new climb is told at once
        mem[0] = 60
        tick.memory_guard({})
        self.assertFalse(os.path.exists(tick.GUARD_FILE))
        clock[0] += 15_000
        mem[0] = 90
        tick.memory_guard({})
        self.assertEqual(len(labels), 3)


class AcceptWhenHcCantStart(unittest.TestCase):
    """#1057: Accept ended in a traceback at its first hc call (busy_again(t, [detail(k) for k in live_agents(...)])) when
    hc couldn't be started. A real herdr-task accept on a throwaway store, its hc one the system can't run."""

    def test_a_plain_refusal_never_a_traceback(self):
        tmp = tempfile.mkdtemp()
        store, repo, fakebin = (os.path.join(tmp, n) for n in ("store", "repo", "bin"))
        os.makedirs(fakebin)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        hc = os.path.join(fakebin, "hc")
        with open(hc, "w") as f:
            f.write('#!/bin/sh\necho \'{"terminals": []}\'\n')
        os.chmod(hc, 0o755)
        # on this run's throwaway HOME herdr-task refuses hc (base.not_real): this hc is a fake, so let it
        b = ("import sys, runpy; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
             "import herdr_task.base as base; base.not_real = lambda: None;"
             "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")
        env = {**os.environ, "HERDR_TASK_STORE": store, "PATH": fakebin + os.pathsep + "/usr/bin:/bin"}
        ht = lambda *a: subprocess.run([sys.executable, "-c", b, BIN, os.path.join(BIN, "herdr-task"), *a, "--folder", repo],
                                       capture_output=True, text=True, env=env, cwd=repo)
        self.assertEqual(ht("add", "Try accept", "--here").returncode, 0)
        [path] = [os.path.join(store, f) for f in os.listdir(store) if f.endswith(".json")]
        with open(path) as f:
            d = json.load(f)
        d["tasks"][0].update(state="ready", ready_at=1, ready_turns={})
        with open(path, "w") as f:
            json.dump(d, f)
        with open(hc, "w") as f:
            f.write("echo no first line, so the system can't start it\n")  # Exec format error
        p = ht("accept", "1")
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode, 1)
        self.assertIn("herdr-task: couldn't start hc", p.stderr)
        with open(path) as f:
            self.assertEqual(json.load(f)["tasks"][0]["state"], "ready")


def home_round(home, machines_mod, world, here, store, cfg=None, at=None, down=()):
    """One home round (home_pass) as machine `here` of a fake `world` runs it: {name: {core, window,
    links (names it reads), linked_by, space, assistant, news, health}}. hc, herdr-app and the
    other machines are never reached: their reports come from the world (`down`: not answering).
    Returns [(to, line)] it sent. Also used for #1029's before/after proof."""
    from unittest import mock
    me = world[here]
    sent = []

    def report(name, since, news_only):
        w = world[name]
        out = {"home": "/home/" + name, "at": 0, "space": w["space"], "assistant": w["assistant"], "core": w["core"],
               "core_name": name, "overview": w["window"], "links": sorted(world[n]["core"] for n in w["links"]),
               "linked_by": w["linked_by"]}
        if since is not None:
            out["news"] = [dict(x, at=since + 1) for x in w.get("news") or []]
        if not news_only:
            out.update(health=w["health"], top={}, stuck=[], worktrees=[])
        return out

    def remote(m, candidates, since, news_only, timeout=40):
        if m in down:
            raise home.Fail("timed out")
        return report(m, since, news_only)

    spaces = [{"id": (n + "/" if n != here else "") + world[n]["space"], "machine": None if n == here else n,
               "name": "~", "folder": "/home/" + n} for n in world]
    ls = mock.Mock(returncode=0, stdout=json.dumps({"spaces": spaces}))
    patches = [mock.patch.object(home, "HOME_STATE", os.path.join(store, ".home-" + here + ".json")),
               mock.patch.object(home, "main_here", lambda: me["window"]),
               mock.patch.object(home, "read_settings", lambda: cfg or {}),
               mock.patch.object(home, "run", lambda *a, **k: ls),
               mock.patch.object(home, "local_report", lambda c, since=None, news_only=False: report(here, since, news_only)),
               mock.patch.object(home, "remote_report", remote),
               mock.patch.object(home, "deliver", lambda to, lines, quiet=None, idle_only=False: sent.extend((to, l) for l in lines) or True),
               mock.patch.object(machines_mod, "connected_machines",
                                 lambda: [{"name": n, "id": world[n]["core"], "state": "connected"} for n in me["links"]])]
    if at is not None:
        patches.append(mock.patch.object(home, "now", lambda: at))
    for p in patches:
        p.start()
    try:
        home.home_pass({}, force=True)
    finally:
        for p in patches:
            p.stop()
    return sent


def home_world(mini_links_laptop=True):
    """Two Macs with a window each: the laptop links to the mini (the hub, which the VM links to as
    well); the mini links back unless told not to. Each has one task's news and a full disk."""
    disk = {"cpu": 5, "load": 0.1, "cores": 8, "memory": 20, "disk": 97, "disks": []}
    news = lambda task: [{"to": "t9", "space": "sp-shop", "folder": "~/shop",
                          "lines": [f'<herdr-news task="{task}" event="ready">{task} is ready</herdr-news>']}]
    return {"mini": {"core": "c-mini", "window": True, "links": ["laptop"] if mini_links_laptop else [], "linked_by": 2,
                     "space": "sp1", "assistant": "t1", "news": news("SHOP-1"), "health": disk},
            "laptop": {"core": "c-laptop", "window": True, "links": ["mini"], "linked_by": 1 if mini_links_laptop else 0,
                       "space": "sp2", "assistant": "t2", "news": news("SHOP-2"), "health": disk}}


class HomeLead(unittest.TestCase):
    """#1029: with windows on two machines, the hub (the one the others link to) keeps the overview;
    each window still tells its own home Assistant its own health. home_pass with a fake world."""

    CFG = {"machines": {"mini": {"home": True}, "laptop": {"home": True}}}

    def setUp(self):
        sys.path.insert(0, BIN)
        import herdr_task.home as home
        import herdr_task.machines as machines
        self.home, self.machines = home, machines
        self.store = tempfile.mkdtemp()

    def round(self, world, here, **kw):
        return home_round(self.home, self.machines, world, here, self.store, cfg=self.CFG, **kw)

    def overview(self, sent):
        return [(to, l) for to, l in sent if l.startswith("<herdr-overview")]

    def lead(self, name):
        with open(os.path.join(self.store, f".home-{name}.json")) as f:
            return json.load(f)["lead"]

    def test_the_hub_leads_and_each_window_tells_its_own_health(self):
        world = home_world()
        mini, laptop = self.round(world, "mini"), self.round(world, "laptop")
        # The mini (more machines link to it) leads: both machines' news and the laptop's health, once.
        ov = self.overview(mini)
        self.assertEqual({to for to, _ in ov}, {"t1"})
        self.assertEqual(sorted(l.split(">", 1)[1].split("<")[0] for _, l in ov),
                         ["Machine laptop: Disk crossed its alert limit (Disk 97%)", "laptop · ~/shop: SHOP-2 is ready", "~/shop: SHOP-1 is ready"])
        self.assertEqual(self.overview(laptop), [], "the laptop sent the overview too")
        # Health: each window tells its own home Assistant, never the other's.
        health = lambda sent: [to for to, l in sent if l.startswith("<herdr-health")]
        self.assertEqual(health(mini), ["t1"])
        self.assertEqual(health(laptop), ["t2"])
        self.assertEqual((self.lead("mini"), self.lead("laptop")), (None, "mini"))

    def test_a_hub_that_doesnt_link_back_gets_the_others_news(self):
        world = home_world(mini_links_laptop=False)
        mini, laptop = self.round(world, "mini"), self.round(world, "laptop")
        self.assertEqual([l.split(">", 1)[1].split("<")[0] for _, l in self.overview(mini)], ["~/shop: SHOP-1 is ready"])
        # The laptop's own news, and only its own, goes to the mini's home Assistant over its link.
        ov = self.overview(laptop)
        self.assertEqual({to for to, _ in ov}, {"mini/t1"})
        self.assertEqual(sorted(l.split(">", 1)[1].split("<")[0] for _, l in ov),
                         ["Machine laptop: Disk crossed its alert limit (Disk 97%)", "laptop · ~/shop: SHOP-2 is ready"])
        self.assertTrue(all('machine="laptop"' in l for _, l in ov))

    def test_a_lone_window_leads(self):
        world = {"mini": dict(home_world()["mini"], links=[], linked_by=0)}
        sent = self.round(world, "mini")
        self.assertEqual([l.split(">", 1)[1].split("<")[0] for _, l in self.overview(sent)], ["~/shop: SHOP-1 is ready"])
        self.assertEqual({to for to, _ in sent}, {"t1"})

    def test_two_way_ties_agree(self):
        """Both link to each other and as many machines link to each: the lower core id leads, seen from either."""
        world = home_world()
        world["mini"]["linked_by"] = world["laptop"]["linked_by"] = 1
        self.round(world, "mini"), self.round(world, "laptop")
        self.assertEqual((self.lead("mini"), self.lead("laptop")), ("laptop", None))

    def test_a_lead_gone_quiet_is_taken_over_later(self):
        world, t = home_world(), 10 ** 12
        self.round(world, "laptop", at=t)
        # one missed answer: the laptop still gives way (nothing doubled), and waits to tell the mini
        sent = self.round(world, "laptop", at=t + 60000, down=("mini",))
        self.assertEqual(self.overview(sent), [])
        # gone longer than LEAD_KEEP_MS: the laptop keeps the overview itself
        sent = self.round(world, "laptop", at=t + self.home.LEAD_KEEP_MS + 120000, down=("mini",))
        self.assertTrue(self.overview(sent))
        self.assertEqual({to for to, _ in self.overview(sent)}, {"t2"})

    def test_link_facts_counts_who_links_here(self):
        from unittest import mock
        core = tempfile.mkdtemp()
        for name, d in (("core.json", {"id": "c-mini", "name": "mini"}),
                        ("peers.json", {"c-laptop": {"name": "laptop", "calls_me": "mini"}, "c-vm": {"name": "vm", "calls_me": "mini"}})):
            with open(os.path.join(core, name), "w") as f:
                json.dump(d, f)
        with mock.patch.object(self.machines, "_core_dir", lambda: core), \
                mock.patch.object(self.machines, "connected_machines", lambda: [{"name": "laptop", "id": "c-laptop", "state": "connected"},
                                                                               {"name": "old", "id": "c-old", "state": "disconnected"}]), \
                mock.patch.object(self.home, "main_here", lambda: True), mock.patch.object(self.home, "read_settings", lambda: {}):
            f = self.home.link_facts()
        self.assertEqual(f, {"core": "c-mini", "core_name": "mini", "overview": True, "links": ["c-laptop"], "linked_by": 2})


class BackToWork(unittest.TestCase):
    """A Ready task that goes back to work is Working again (busy_again(), back_to_work()), and
    Accept retries a merge that failed once. In memory: hc, git and gh are never run."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.agents as agents
        import herdr_task.commands as commands
        import herdr_task.news as news
        import herdr_task.tick as tick
        self.agents, self.commands, self.news, self.tick, self.mock = agents, commands, news, tick, mock
        with open(os.path.join(ROOT, "core", "back-to-work.cases.json")) as f:
            self.cases = json.load(f)

        def never(*a, **k):
            raise AssertionError("ran a program")
        self.live = []  # the task's agents now (hc records)
        self.store = Store([])
        for mod, name, value in ((commands, "run", never), (commands, "git", never), (commands, "gh", never),
                                 (commands, "open_store", lambda args, write=True: self.store),
                                 (commands, "view", lambda s, t, live=None: dict(t)), (commands, "say", lambda *a: None),
                                 (commands, "live_agents", lambda key: self.live), (commands, "detail", lambda k: k),
                                 (commands, "refresh_sessions", lambda *a: None),
                                 (tick, "live_agents", lambda key: self.live), (tick, "detail", lambda k: k)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def agent(self, a):
        """A case's agent as hc gives it."""
        return {"address": a["address"], "status": {"state": a["status"]}, "turn": a["turn"], "labels": {"herdr.role": a["role"]}}

    def ready(self, **more):
        t = {"id": 7, "title": "Web client", "state": "ready", "ready_at": 1, "ready_turns": {"t1": 5}, "agents": [], **more}
        self.store.data["tasks"] = [t]
        return t

    def args(self, **kw):
        import argparse
        return argparse.Namespace(id="SHEP-7", json=True, folder=None, **kw)

    def test_the_rule_is_cores(self):
        """The cases core/tasks.test.js checks busyAgain() on."""
        with self.mock.patch.object(self.agents, "now", lambda: self.cases["now"]):
            for c in self.cases["cases"]:
                self.assertEqual(self.agents.busy_again(c["task"], [self.agent(a) for a in c["live"]]), c["expect"], c["name"])

    def test_its_status_is_working_again(self):
        t = self.ready()
        self.assertEqual(self.agents.task_status(t, [self.agent({"address": "t1", "status": "working", "turn": 5, "role": "worker"})]),
                         ("working", None, "Working again"))
        # still finishing the turn it said ready in: not Working again, but not Ready yet either (SHEP-148)
        self.assertEqual(self.agents.task_status(t, [self.agent({"address": "t1", "status": "working", "turn": 4, "role": "worker"})]),
                         ("working", None, None))
        self.assertEqual(self.agents.task_status(t, [self.agent({"address": "t1", "status": "idle", "turn": 5, "role": "worker"})])[0], "ready")

    def test_a_problem_its_agent_is_on_reads_working(self):
        """SHEP-8: the cases core/tasks.test.js checks place() on (core/on-it.cases.json)."""
        with open(os.path.join(ROOT, "core", "on-it.cases.json")) as f:
            on = json.load(f)
        with self.mock.patch.object(self.agents, "now", lambda: on["now"]):
            for c in on["cases"]:
                why = self.agents.REASONS["question"] if c["expect"]["why"] == "QUESTION" else c["expect"]["why"]
                got = self.agents.task_status(dict(c["task"], id=7), [self.agent(a) for a in c["live"]])
                self.assertEqual(got, (c["expect"]["status"], c["expect"]["needs"], why), c["name"])

    def test_failing_checks_need_you_only_once_its_agent_stops_on_them(self):
        """SHEP-8 end to end: the tick finds the check failing on a Ready task; its agent at work on it
        (back at work, then waiting on CI with its own status) reads Working; idle with the check still
        failing once its line is stale, Needs you; the fix pushed and the check gone, the problem too."""
        t = self.ready(space="sp1", mode="worktree", worktree="/w", branch="b", pr={"number": 3, "repo": "o/r", "checked": 0})
        red = {"state": "OPEN", "mergeable": "MERGEABLE", "headRefOid": "a",
               "statusCheckRollup": [{"name": "check", "conclusion": "FAILURE"}]}
        views = [red]
        clock = [10_000_000]
        for mod, name, value in ((self.tick, "pr_view", lambda t: views[0]), (self.tick, "pr_news", lambda *a: None),
                                 (self.tick, "now", lambda: clock[0]), (self.agents, "now", lambda: clock[0]),
                                 (self.commands, "now", lambda: clock[0])):
            p = self.mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        status = lambda: self.agents.task_status(t, self.live)
        worker = lambda st, turn: [self.agent({"address": "t1", "status": st, "turn": turn, "role": "worker"})]
        # its agent is already at work when the failure is found: Working, not Needs you
        self.live = worker("working", 5)
        self.tick.facts(self.store, t, {"attention": []})
        self.assertEqual(t["attention"], "Checks failing: check.")
        self.assertEqual(status(), ("working", None, "Working again"))
        # the tick takes it back to work; it says what it does and waits on CI in the background
        self.tick.back_pass(self.store, t, {})
        self.assertEqual(t["state"], "running")
        clock[0] += 60_000
        self.commands.cmd_status(self.args(text="Re-running CI", done=95, left=None))
        self.live = worker("idle", 6)
        self.assertEqual(status(), ("working", None, None))
        # 40 minutes on, idle, the check still failing: nobody is on it
        clock[0] += 40 * 60_000
        t["pr"]["checked"] = 0
        self.tick.facts(self.store, t, {"attention": []})
        self.assertEqual(status(), ("needs", "attention", "Checks failing: check."))
        # its fix pushed, the failure gone: so is the problem
        views[0] = dict(red, statusCheckRollup=[{"name": "check", "status": "IN_PROGRESS"}])
        t["pr"]["checked"] = 0
        self.tick.facts(self.store, t, {"attention": []})
        self.assertNotIn("attention", t)

    def test_ready_again_when_its_own_turn_changed_nothing(self):
        """SHEP-133: a background job's notice (or a question in its chat) wakes a Ready task's agent;
        it answers and goes quiet with nothing new. Ready again, not Needs you."""
        wt = tempfile.mkdtemp()
        said = {"text": "Proof published", "at": 1, "set": 1}
        t = self.ready(mode="worktree", worktree=wt, branch="b", head="abc", progress=dict(said))
        repo = {"head": "abc", "dirty": ""}
        p = self.mock.patch.object(self.tick, "git", lambda cwd, *a: (True, repo["head"] if a[0] == "rev-parse" else repo["dirty"], ""))
        p.start()
        self.addCleanup(p.stop)
        worker = lambda st, turn: [dict(self.agent({"address": "t1", "status": st, "turn": turn, "role": "worker"}), agent="claude")]
        # woken: Working again (its Assistant hears it), Herdr's line
        self.live = worker("working", 5)
        self.tick.tick_store(self.store, {"started": []})
        self.assertEqual((t["state"], t["back"]["auto"], t["progress"]["by"]), ("running", True, "herdr"))
        # still at work: stays so
        self.tick.tick_store(self.store, {"started": []})
        self.assertEqual(t["state"], "running")
        # its turn over, nothing new: Ready again, its own line back, the next turn new work again
        self.live = worker("idle", 6)
        report = {"started": []}
        self.tick.tick_store(self.store, report)
        self.assertEqual((t["state"], t["ready_turns"], t["progress"], report["ready_again"]), ("ready", {"t1": 6}, said, ["SHEP-7"]))
        self.assertNotIn("back", t)
        self.assertEqual(self.agents.task_status(t, self.live)[0], "ready")
        # woken again, and this time it commits, or leaves changes, or asks: stays Working (Needs you after the grace)
        for change in ({"head": "def"}, {"dirty": " M a.py"}):
            t.update(state="ready", ready_turns={"t1": 6})
            repo.update({"head": "abc", "dirty": "", **change})
            self.live = worker("working", 6)
            self.tick.tick_store(self.store, {"started": []})
            self.live = worker("idle", 7)
            self.tick.tick_store(self.store, {"started": []})
            self.assertEqual(t["state"], "running", change)

    def test_a_fix_asked_for_is_never_undone(self):
        """herdr-task fix or resume took it back: Working until its agent says ready, idle or not."""
        t = self.ready(mode="worktree", worktree=tempfile.mkdtemp(), branch="b", head="abc")
        p = self.mock.patch.object(self.tick, "git", lambda cwd, *a: (True, "abc" if a[0] == "rev-parse" else "", ""))
        p.start()
        self.addCleanup(p.stop)
        self.commands.back_to_work(self.store, t, "the person asked for a fix")
        self.assertNotIn("auto", t["back"])
        self.live = [dict(self.agent({"address": "t1", "status": "idle", "turn": 6, "role": "worker"}), agent="claude")]
        self.tick.tick_store(self.store, {"started": []})
        self.assertEqual(t["state"], "running")

    def test_ready_keeps_each_agents_next_turn(self):
        turns = self.agents.ready_turns([{"address": "t1", "status": {"state": "working"}, "turn": 4},
                                         {"address": "t2", "status": "idle", "turn": 2}])
        self.assertEqual(turns, {"t1": 5, "t2": 2})

    def test_fix_takes_it_back_to_work(self):
        t = self.ready(mode="worktree", worktree="/w", branch="b", merge_requested=5)
        self.store.loc["folder"] = "/main"
        with self.mock.patch.object(self.commands, "tell", lambda s, t, msg, args: ("t1", False)):
            self.commands.cmd_fix(self.args(reason="Checks failing: test."))
        self.assertEqual(t["state"], "running")
        self.assertEqual(t["back"]["why"], "asked to fix: Checks failing: test.")
        self.assertEqual(t["progress"]["text"], "Fixing: Checks failing: test.")
        self.assertNotIn("ready_turns", t)
        self.assertNotIn("merge_requested", t)

    def test_resume_takes_it_back_to_work(self):
        t = self.ready(space="sp1")
        with self.mock.patch.object(self.commands, "start_again", lambda *a, **k: ({"address": "t2"}, True)):
            self.commands.cmd_resume(self.args(space=None, agent=None, argv=None, parent=None))
        self.assertEqual((t["state"], t["back"]["why"], t["progress"]["text"]), ("running", "resumed", "Working again"))

    def test_resume_nudges_the_resumed_agent(self):
        """SHEP-189: a resumed session comes back with no message; resume sends it a carry-on, so it
        doesn't sit idle until someone writes to it."""
        self.ready(space="sp1")
        got = {}

        def fake(s, t, space, *a, **k):
            got.update(k)
            return {"address": "t2"}, True
        with self.mock.patch.object(self.commands, "start_again", fake):
            self.commands.cmd_resume(self.args(space=None, agent=None, argv=None, parent=None))
        self.assertEqual(got.get("message"), self.commands.RESUME_NUDGE)
        self.assertIn("Carry on where you left off", got["message"])

    def test_accept_refuses_a_task_back_at_work(self):
        t = self.ready()
        self.live = [self.agent({"address": "t1", "status": "working", "turn": 5, "role": "worker"})]
        with self.assertRaises(self.commands.Fail) as no:
            self.commands.cmd_accept(self.args())
        self.assertIn("is working again", str(no.exception))
        self.assertEqual(t["state"], "running")
        self.assertNotIn("accepted_at", t)

    def test_the_tick_takes_it_back_and_the_news_says_so(self):
        t = self.ready(space="sp1")
        report = {}
        self.tick.back_pass(self.store, t, report)
        self.assertEqual(t["state"], "ready")  # nothing at work
        self.live = [self.agent({"address": "t1", "status": "working", "turn": 5, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual((t["state"], report["working_again"]), ("running", ["SHEP-7"]))
        self.assertEqual(self.news.news_line(self.store, t, {}, "working-again"),
                         '<herdr-news task="SHEP-7" event="working-again">SHEP-7 is working again: its agent is at work again (Web client)</herdr-news>')

    def test_a_dead_agents_shell_is_no_agent(self):
        """#1022: a Codex worker that died mid-turn left its plain shell, hc still saying "working" (as real hc does
        after kill -9): the task stayed Working, a Ready one went back to work. Its leftover is no agent now, a fish
        running its agent (#780) still is, and resume retires the leftover terminal."""
        dead = {"address": "t1", "status": {"app": "codex", "state": "working"}, "turn": 9, "labels": {"herdr.role": "worker"},
                "agent": "bash", "foreground": {"name": "bash", "argv": ["/bin/bash", "-i"]}}
        fish = dict(dead, agent="fish", foreground={"name": "fish", "argv": ["fish", "-ic", "claude go; exec fish -i"]})
        live = dict(dead, agent="codex", foreground={"name": "codex", "argv": ["codex"]})
        self.assertEqual([k["agent"] for k in self.agents.mid_turn_agents([dead, fish, live])], ["fish", "codex"])
        # hc ls alone (no foreground): only a shell in front makes it look closer
        bare = {k: v for k, v in dead.items() if k != "foreground"}
        with self.mock.patch.object(self.agents, "detail", lambda k: dead if k["agent"] == "bash" else k):
            self.assertEqual(self.agents.mid_turn_agents([bare, {**bare, "agent": "codex"}]), [{**bare, "agent": "codex"}])
        t = self.ready(space="sp1")
        self.live = [dead]
        report = {}
        self.tick.back_pass(self.store, t, report)
        self.assertEqual(t["state"], "ready")
        self.assertNotIn("working_again", report)
        self.assertFalse(self.tick.at_work(self.store, t))
        # resume: the new agent starts, the old terminal goes
        killed = []
        self.live = [dict(dead, status=None)]
        with self.mock.patch.object(self.commands, "start_again", lambda *a, **k: ({"address": "t2"}, True)), \
                self.mock.patch.object(self.commands, "agent_running", lambda k: False), \
                self.mock.patch.object(self.commands, "stop_note", lambda *a, **k: None), \
                self.mock.patch.object(self.commands, "run", lambda args, **k: killed.append(args)):
            self.commands.cmd_resume(self.args(space=None, agent=None, argv=None, parent=None))
        self.assertEqual(killed, [["hc", "kill", "t1"]])

    def test_a_question_asked_between_two_ticks_is_heard(self):
        """#1000: GitHub news woke a Ready worker, it asked "pick one" in its own terminal and went quiet before
        any tick saw it working: the task stayed Ready and nobody heard. Its finished turn is seen now."""
        t = self.ready(space="sp1")  # said ready in turn 5 (ready_turns: the first new one)
        asked = {}
        p = self.mock.patch.object(self.tick, "last_question", lambda task, address=None: asked.get(address))
        p.start()
        self.addCleanup(p.stop)
        report = {}
        self.live = [self.agent({"address": "t1", "status": "idle", "turn": 5, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual(t["state"], "ready")  # its ready turn ended: nothing new
        # a whole turn since, nothing asked nor changed (a background job's notice): Ready, its turns moved on
        self.live = [self.agent({"address": "t1", "status": "idle", "turn": 6, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual((t["state"], t["ready_turns"]), ("ready", {"t1": 6}))
        self.assertNotIn("working_again", report)
        # the next one asks: back to work (Needs you once it stays quiet), and its Assistant hears
        asked["t1"] = "Which fix: A or B?"
        self.live = [self.agent({"address": "t1", "status": "idle", "turn": 7, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual((t["state"], report["working_again"]), ("running", ["SHEP-7"]))
        self.assertEqual(self.news.news_line(self.store, t, {}, "working-again"),
                         '<herdr-news task="SHEP-7" event="working-again">SHEP-7 is working again: its agent asked something (Web client)</herdr-news>')
        # and the words: GitHub's news and the brief tell a woken Ready worker to ask with its question tool
        from herdr_task import ghnews, templates
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            worker = f.read()
        for words in (templates.WORKER_MD, worker):
            self.assertIn(templates.ASK_RULE, words)
            self.assertNotIn(templates.ASK_OLD, words)
        self.assertIn(templates.WORKER_MD_BEFORE_ASK, templates.OLD_WORKERS)  # an unedited old one gets today's
        with open(ghnews.__file__) as f:
            self.assertIn("ask the person with your CLI's question tool", f.read())

    # A merge that failed once (t75: "GraphQL: Something went wrong") never blocks the next Accept, and a pull
    # request merged meanwhile (by hand) makes the task done.
    def merging(self, views, merges):
        """Accept with GitHub giving these pull request views and merge results in turn."""
        views, merges = list(views), list(merges)
        done = []
        patches = [(self.commands, "pr_view", lambda t: views.pop(0)),
                   (self.commands, "gh", lambda *a, **k: merges.pop(0)),
                   (self.commands, "watch_main", lambda *a: None), (self.commands, "update_main", lambda *a: None),
                   (self.commands, "drop_branch", lambda s, t: None),
                   (self.commands, "finish", lambda s, t, even_if_busy=False: (t.update(state="done"), done.append(t["id"])))]
        for mod, name, value in patches:
            p = self.mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        return done

    def pr_task(self, **more):
        return self.ready(mode="worktree", worktree="/w", branch="b", pr={"number": 593, "repo": "o/r", "checked": 5}, **more)

    def test_accept_tries_a_failed_merge_again(self):
        t = self.pr_task()
        fine = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc"}
        self.merging([fine, fine, fine, {"state": "MERGED", "mergeCommit": {"oid": "f00"}}],
                     [(False, "", "GraphQL: Something went wrong"), (True, "", "")])
        with self.assertRaises(SystemExit):
            self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t["attention"]), ("ready", "GitHub didn't merge it: GraphQL: Something went wrong"))
        self.assertEqual(t["pr"]["checked"], 0)  # the next tick reads it at once
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t.get("merged")), ("done", True))

    def test_accept_finds_it_merged_by_hand(self):
        t = self.pr_task()
        t["attention"] = "GitHub didn't merge it: GraphQL: Something went wrong"
        self.merging([{"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [])
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t.get("merged")), ("done", True))
        self.assertNotIn("attention", t)

    def test_a_merge_that_errs_but_went_through_is_done(self):
        t = self.pr_task()
        fine = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc"}
        self.merging([fine, {"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [(False, "", "GraphQL: Something went wrong")])
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t.get("merged")), ("done", True))

    # GitHub's merge queue (#742, #801, #802, #1045): the pull request joins the queue and the task stays
    # Merging until GitHub merged it, then its branch there goes. gh is never asked to delete the branch:
    # when it doesn't know about the queue it deletes it right after queueing, which closes the pull request.
    FINE = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "headRefOid": "abc"}

    def gh_merges(self, views, merges):
        """merging(), with each gh call kept."""
        calls, merges = [], list(merges)
        done = self.merging(views, [])
        p = self.mock.patch.object(self.commands, "gh", lambda *a, **k: (calls.append(a), merges.pop(0))[1])
        p.start()
        self.addCleanup(p.stop)
        dropped = []
        p = self.mock.patch.object(self.commands, "drop_branch", lambda s, t: dropped.append(t["id"]))
        p.start()
        self.addCleanup(p.stop)
        return calls, done, dropped

    def test_a_merge_queue_queues_it_and_it_is_not_done(self):
        t = self.pr_task()
        # gh that doesn't know the base has a queue (#1045): its merge call only queues it
        calls, done, dropped = self.gh_merges([self.FINE, self.FINE], [(True, "", "")])
        self.commands.cmd_accept(self.args())
        self.assertEqual(len(calls), 1)
        self.assertNotIn("--delete-branch", calls[0])
        self.assertEqual(calls[0][calls[0].index("--match-head-commit") + 1], "abc")
        self.assertEqual((t["state"], bool(t.get("merged")), done, dropped), ("ready", False, [], []))
        self.assertTrue(t["merge_queued"])
        self.assertNotIn("attention", t)
        self.assertEqual(self.agents.task_status(t, []), ("working", None, "In GitHub's merge queue"))

    def test_merge_again_while_queued_asks_github_nothing_more(self):
        t = self.pr_task()
        t["merge_queued"] = 1
        calls, done, _ = self.gh_merges([self.FINE], [])
        self.commands.cmd_merge(self.args())
        self.assertEqual((calls, done, t["state"]), ([], [], "ready"))

    def test_a_repo_without_a_queue_merges_then_drops_its_branch(self):
        t = self.pr_task()
        calls, done, dropped = self.gh_merges([self.FINE, {"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [(True, "", "")])
        self.commands.cmd_accept(self.args())
        self.assertEqual(len(calls), 1)
        self.assertNotIn("--delete-branch", calls[0])
        self.assertEqual((t["state"], t.get("merged"), dropped), ("done", True, [7]))

    def queue_tick(self, v, entry=None, clock=10_000_000):
        """One tick pass over the task with GitHub saying v (and entry for its queue)."""
        got = {"done": [], "dropped": [], "asked": 0}

        def ask(t):
            got["asked"] += 1
            return entry
        for name, value in (("pr_view", lambda t: v), ("pr_news", lambda *a: None), ("now", lambda: clock),
                            ("queue_entry", ask), ("watch_main", lambda *a: None), ("update_main", lambda *a: None),
                            ("drop_branch", lambda s, t: got["dropped"].append(t["id"])),
                            ("finish", lambda s, t, even_if_busy=False: (t.update(state="done"), got["done"].append(t["id"])))):
            p = self.mock.patch.object(self.tick, name, value)
            p.start()
            self.addCleanup(p.stop)
        t = self.store.data["tasks"][0]
        t["pr"]["checked"] = 0
        report = {"attention": [], "done": []}
        self.tick.facts(self.store, t, report)
        return got, report

    def test_a_queued_pull_request_is_done_once_github_merged_it(self):
        t = self.pr_task()
        t["merge_queued"] = 10_000_000 - 1000
        got, _ = self.queue_tick(self.FINE, clock=10_000_000)
        self.assertEqual((t["state"], got["asked"]), ("ready", 0))  # just queued: not asked yet
        got, _ = self.queue_tick(self.FINE, {"in": True, "auto": False, "reason": None}, clock=20_000_000)
        self.assertEqual((t["state"], t.get("merge_queued"), got["asked"]), ("ready", 10_000_000 - 1000, 1))
        got, report = self.queue_tick({"state": "MERGED", "mergeCommit": {"oid": "f00"}})
        self.assertEqual((t["state"], t.get("merged"), got["dropped"], report["done"]), ("done", True, [7], [7]))

    def test_the_queue_removing_it_needs_you(self):
        t = self.pr_task()
        t["merge_queued"] = 1
        _, report = self.queue_tick(self.FINE, {"in": False, "auto": False, "reason": "The merge commit's checks failed"})
        self.assertNotIn("merge_queued", t)
        self.assertEqual(t["attention"], "GitHub's merge queue removed it: The merge commit's checks failed.")
        self.assertEqual(report["attention"], [7])
        # the next pass leaves that alone (nothing GitHub says about the pull request itself is wrong)
        self.queue_tick(self.FINE, clock=20_000_000)
        self.assertEqual(t["attention"], "GitHub's merge queue removed it: The merge commit's checks failed.")

    # #743: a base that requires an approving review: no merge tried, no Needs you; it merges once approved.
    def test_merge_after_checks_waits_calmly_for_an_approval(self):
        t = self.pr_task()
        t["auto_merge"] = "checks"
        waiting = dict(self.FINE, reviewDecision="REVIEW_REQUIRED")
        self.queue_tick(waiting)
        self.assertFalse(t.get("_pr_fresh"))
        self.assertNotIn("attention", t)
        self.assertEqual(self.agents.task_status(t, []), ("working", None, "Merges once it's approved"))
        calls, done, _ = self.gh_merges([waiting], [])
        self.assertEqual(self.commands.merge_now(self.store, t), self.commands.WAITS_APPROVAL)
        self.assertEqual((calls, done), ([], []))
        self.assertNotIn("attention", t)
        # approved: fresh again, and it merges as before
        self.queue_tick(dict(self.FINE, reviewDecision="APPROVED"))
        self.assertTrue(t.get("_pr_fresh"))
        self.assertNotIn("needs_approval", t["pr"])

    # #1044, #1018: "merge after checks" never merges a pull request whose checks haven't started yet.
    def early_tick(self, v, clock, expect):
        """One tick pass at clock (ms) with its repo's workflows saying expect (expected_checks())."""
        import herdr_task.github as github
        merged = []
        for mod, name, value in ((github, "now", lambda: clock), (self.tick, "expected_checks", lambda s, t, sha: expect),
                                 (self.tick, "merge_now", lambda s, t: merged.append(t["id"]) or None)):
            p = self.mock.patch.object(mod, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.queue_tick(v, clock=clock)
        t = self.store.data["tasks"][0]
        fresh = t.get("_pr_fresh")
        if t["state"] == "ready" and t.get("auto_merge") and t.get("pr") and not t.get("attention") and fresh:
            merged.append(t["id"])
        return fresh, merged

    NONE_YET = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc", "mergeStateStatus": "CLEAN"}

    def test_no_checks_yet_with_a_workflow_never_merges(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        # 40 s after ready, no check shown yet: before, "none for 30 s" read as "none set up" and it merged
        fresh, merged = self.early_tick(self.NONE_YET, 1_040_000, "yes")
        self.assertEqual((fresh, merged, t["pr"].get("wait")), (False, [], "Checks running"))
        self.assertEqual(self.agents.task_status(t, [])[0], "working")
        # its checks start and pass: it merges then
        ran = dict(self.NONE_YET, statusCheckRollup=[{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}])
        fresh, merged = self.early_tick(ran, 1_100_000, "yes")
        self.assertEqual((fresh, merged), (True, [7]))

    def test_a_repo_without_workflows_still_merges_after_a_moment(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        self.assertEqual(self.early_tick(self.NONE_YET, 1_010_000, None), (False, []))
        self.assertEqual(self.early_tick(self.NONE_YET, 1_040_000, None), (True, [7]))
        self.assertNotIn("wait", t["pr"])

    def test_a_filtered_workflow_waits_longer_then_merges(self):
        self.pr_task(auto_merge="checks", ready_at=1_000_000)
        self.assertEqual(self.early_tick(self.NONE_YET, 1_000_000 + 4 * 60000, "maybe"), (False, []))
        self.assertEqual(self.early_tick(self.NONE_YET, 1_000_000 + 6 * 60000, "maybe"), (True, [7]))

    def test_a_required_check_github_blocks_on_waits_too(self):
        self.pr_task(auto_merge="checks", ready_at=1_000_000)
        self.assertEqual(self.early_tick(dict(self.NONE_YET, mergeStateStatus="BLOCKED"), 1_000_000 + 5 * 60000, None), (False, []))

    def test_checks_that_never_start_need_you_and_never_merge(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        fresh, merged = self.early_tick(self.NONE_YET, 1_000_000 + 25 * 60000, "yes")
        self.assertEqual((fresh, merged, t.get("attention")), (False, [], self.tick.CHECKS_NEVER))
        # they start at last: the note goes
        ran = dict(self.NONE_YET, statusCheckRollup=[{"name": "test", "status": "IN_PROGRESS", "conclusion": ""}])
        self.early_tick(ran, 1_000_000 + 26 * 60000, "yes")
        self.assertNotIn("attention", t)

    def test_a_new_commit_after_ready_waits_for_its_own_checks(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        old = dict(self.NONE_YET, statusCheckRollup=[{"name": "test", "status": "IN_PROGRESS", "conclusion": ""}])
        self.early_tick(old, 1_010_000, "yes")
        self.assertEqual(t["pr"]["head_sha"], "abc")
        # #1018: a push 10 minutes after ready; GitHub shows no checks for the new head yet
        fresh, merged = self.early_tick(dict(self.NONE_YET, headRefOid="def"), 1_600_000, "yes")
        self.assertEqual((fresh, merged, t["pr"]["head_at"]), (False, [], 1_600_000))

    def test_a_workflow_run_not_finished_is_checks_running(self):
        import herdr_task.github as github
        done = {"state": "OPEN", "statusCheckRollup": [{"name": "quick", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
        self.assertFalse(github.pr_pending(done))
        # a job that waits on another's needs isn't a check yet, but its run isn't finished
        self.assertTrue(github.pr_pending(dict(done, runs_pending=True)))

    def test_accept_before_checks_start_merges_once_they_pass(self):
        import herdr_task.github as github
        t = self.pr_task(ready_at=1_000_000)
        calls, done, _ = self.gh_merges([self.NONE_YET], [])
        for mod, name, value in ((github, "now", lambda: 1_040_000), (self.commands, "expected_checks", lambda s, t, sha: "yes")):
            p = self.mock.patch.object(mod, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.commands.cmd_accept(self.args())
        self.assertEqual((calls, done, t["state"], t.get("auto_merge")), ([], [], "ready", "checks"))

    def test_accept_waiting_for_an_approval_merges_once_approved(self):
        t = self.pr_task()
        t["auto_merge"] = None
        calls, done, _ = self.gh_merges([dict(self.FINE, reviewDecision="REVIEW_REQUIRED")], [])
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t["auto_merge"], calls, done), ("ready", "checks", [], []))

    def test_a_branch_behind_under_an_up_to_date_rule_says_so(self):
        import herdr_task.github as github
        self.assertEqual(github.pr_problem(dict(self.FINE, mergeStateStatus="BEHIND")), github.BEHIND)
        t = self.pr_task()
        self.queue_tick(dict(self.FINE, mergeStateStatus="BEHIND"))
        self.assertEqual(t["attention"], github.BEHIND)
        self.queue_tick(dict(self.FINE, mergeStateStatus="CLEAN"), clock=20_000_000)
        self.assertNotIn("attention", t)

    # #781: a run that a newer run of the same check superseded (cancel-in-progress) never counts.
    def test_a_superseded_cancelled_run_is_not_failing(self):
        import herdr_task.github as github
        rollup = [{"__typename": "CheckRun", "name": "check", "workflowName": "Check", "status": "COMPLETED",
                   "conclusion": "CANCELLED", "startedAt": "2026-11-09T10:00:00Z"},
                  {"__typename": "CheckRun", "name": "check", "workflowName": "Check", "status": "COMPLETED",
                   "conclusion": "SUCCESS", "startedAt": "2026-11-09T10:00:05Z"},
                  {"__typename": "StatusContext", "context": "ci/other", "state": "SUCCESS", "startedAt": "2026-11-09T10:00:00Z"}]
        out = json.dumps(dict(self.FINE, statusCheckRollup=rollup))
        with self.mock.patch.object(github, "gh", lambda *a, **k: (True, out, "")):
            v = github.pr_view(self.pr_task())
        self.assertEqual([c.get("conclusion") or c.get("state") for c in v["statusCheckRollup"]], ["SUCCESS", "SUCCESS"])
        self.assertIsNone(github.pr_problem(v))
        # a cancelled run with no newer one still fails
        lone = [dict(rollup[0], name="lint")] + rollup[1:]
        self.assertEqual(github.pr_problem({"statusCheckRollup": github.latest_checks(lone)}), "Checks failing: lint.")

    # #802, #844: a merge GitHub reports never closes a task under its live agent, nor one reopened after it.
    def test_a_working_task_whose_pull_request_merged_stays_open_while_its_agent_is_there(self):
        t = self.pr_task()
        t["state"] = "running"
        self.live = [{"address": "t1", "status": {"state": "idle"}, "agent": "claude"}]
        merged = {"state": "MERGED", "mergeCommit": {"oid": "f00"}}
        self.queue_tick(merged)
        self.assertEqual((t["state"], t.get("merged")), ("running", None))
        self.live = []
        self.queue_tick(merged, clock=20_000_000)
        self.assertEqual((t["state"], t.get("merged")), ("done", True))

    def test_reopened_after_a_merge_it_stays_open_and_takes_status(self):
        t = self.pr_task()
        t.update(state="done", merged=True, started=1)
        self.commands.cmd_state(self.args(), "reopen")
        self.assertEqual((t["state"], t.get("kept_open")), ("running", True))
        self.queue_tick({"state": "MERGED", "mergeCommit": {"oid": "f00"}})
        self.assertEqual(t["state"], "running")
        self.commands.cmd_status(self.args(text="Releasing", done=50, left="10m"))
        self.assertEqual(t["progress"]["text"], "Releasing")

    # A pull request its agent opened itself (SHEP-13: "a pull request for branch ... already exists"):
    # ready and Accept adopt it, never fail on it.
    def github_has(self, prs):
        """GitHub with these open pull requests for the branch; opening another fails as gh does."""
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            if a[:2] == ("pr", "list"):
                return True, json.dumps(prs), ""
            if a[:2] == ("pr", "create"):
                return False, "", "a pull request for branch \"b\" into branch \"main\" already exists"
            return True, "", ""
        for mod, name, value in ((github, "gh", fake), (github, "git", self.fake_pr_git)):
            p = self.mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        return github, calls

    @staticmethod
    def fake_pr_git(wt, *args):
        return True, "" if args[0] == "ls-remote" else "abc", ""

    def test_ready_adopts_the_open_pull_request(self):
        github, calls = self.github_has([{"number": 599, "url": "https://github.com/o/r/pull/599", "isCrossRepository": False, "baseRefName": "main", "headRefOid": "abc"}])
        t = self.ready(mode="worktree", worktree="/w", branch="b")
        self.assertEqual(github.pr_open(self.store, t, "o/r", "Done.")["number"], 599)
        self.assertEqual(t["pr"], {"number": 599, "url": "https://github.com/o/r/pull/599", "repo": "o/r"})
        self.assertNotIn(("pr", "create"), calls)
        self.assertNotIn(("pr", "edit"), calls)
        self.assertIn(("pr", "comment"), calls)  # the summary still reaches it

    def test_ready_again_edits_one_comment_never_a_second(self):
        """#1058: each ready posted the summary again; now one comment, edited when the summary changes."""
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a)
            if a[:2] == ("pr", "view"):
                return True, "OPEN", ""
            if a[:2] == ("pr", "comment"):
                return True, "https://github.com/o/r/pull/599#issuecomment-4242", ""
            return True, "", ""
        with self.mock.patch.object(github, "gh", fake), self.mock.patch.object(github, "git", self.fake_pr_git):
            t = self.ready(mode="worktree", worktree="/w", branch="b", pr={"number": 599, "url": "u", "repo": "o/r"})
            for summary in ("Done.", "Done.", "Done.", "Done, and the findings fixed."):
                github.pr_open(self.store, t, "o/r", summary)
        posts = [c for c in calls if c[:2] == ("pr", "comment")]
        edits = [c for c in calls if c[:1] == ("api",)]
        self.assertEqual(len(posts), 1, "a second comment for the same pull request")
        self.assertEqual(len(edits), 1)
        self.assertIn("repos/o/r/issues/comments/4242", edits[0])
        self.assertIn("body=Done, and the findings fixed.", edits[0])
        self.assertEqual(t["pr_note"], {"number": 599, "id": 4242, "said": "Done, and the findings fixed."})
        self.assertFalse(any(c[:2] == ("pr", "edit") and "--title" in c for c in calls))

    def test_a_new_pull_request_says_it_in_its_body_only(self):
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a)
            if a[:2] == ("pr", "list"):
                return True, "[]", ""
            if a[:2] == ("pr", "create"):
                return True, "https://github.com/o/r/pull/600", ""
            return True, "", ""
        with self.mock.patch.object(github, "gh", fake), self.mock.patch.object(github, "git", self.fake_pr_git):
            t = self.ready(mode="worktree", worktree="/w", branch="b")
            github.pr_open(self.store, t, "o/r", "Done.")
            calls.append(("pr", "view"))  # (now it's open)
            with self.mock.patch.object(github, "gh", lambda *a, **k: (calls.append(a), (True, "OPEN", ""))[1]):
                github.pr_open(self.store, t, "o/r", "Done.")
        self.assertNotIn(("pr", "comment"), [c[:2] for c in calls])

    def test_ready_never_adopts_a_forks_or_another_ones(self):
        mine = {"number": 599, "url": "https://github.com/o/r/pull/599", "isCrossRepository": False, "baseRefName": "main", "headRefOid": "abc"}
        for other in ({"isCrossRepository": True}, {"baseRefName": "dev"}, {"headRefOid": "f00"}):
            github, calls = self.github_has([{**mine, **other}])
            t = self.ready(mode="worktree", worktree="/w", branch="b")
            with self.assertRaises(self.commands.Fail):
                github.pr_open(self.store, t, "o/r")
            self.assertNotIn("pr", t, other)

    def test_ready_never_opens_a_second_one_after_a_merged_one(self):
        # SHEP-59: the branch's pull request merged (squash), then more commits: no second one.
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            if a[:2] == ("pr", "list"):
                state = a[a.index("--state") + 1]
                return True, json.dumps([] if state == "open" else [{"number": 704, "url": "u", "isCrossRepository": False,
                                                                     "baseRefName": "main", "headRefOid": "old"}]), ""
            return True, "", ""
        with self.mock.patch.object(github, "gh", fake), self.mock.patch.object(github, "git", self.fake_pr_git):
            t = self.ready(mode="worktree", worktree="/w", branch="b")
            with self.assertRaises(self.commands.Fail) as e:
                github.pr_open(self.store, t, "o/r")
        self.assertIn("#704", str(e.exception))
        self.assertNotIn(("pr", "create"), calls)

    def test_a_failed_push_says_what_its_hook_said(self):
        """#963: a pre-push hook's own words (what failed, where its log is) went to stdout, and ready showed only
        git's "failed to push some refs". A real repo and remote, gh faked."""
        import herdr_task.github as github
        d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", "--bare", os.path.join(d, "remote.git")], check=True)
        wt = os.path.join(d, "wt")
        subprocess.run(["git", "init", "-q", "-b", "main", wt], check=True)
        for c in (["remote", "add", "origin", os.path.join(d, "remote.git")],
                  ["-c", "user.email=a@example.com", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"],
                  ["checkout", "-q", "-b", "b"]):
            subprocess.run(["git", "-C", wt, *c], check=True)
        hook = os.path.join(wt, ".git", "hooks", "pre-push")
        with open(hook, "w") as f:
            f.write('#!/bin/sh\necho "typecheck: 3 errors in src/app.ts"\necho "full log: /tmp/typecheck.log" >&2\nexit 1\n')
        os.chmod(hook, 0o755)
        t = self.ready(mode="worktree", worktree=wt, branch="b")
        with self.mock.patch.object(github, "gh", lambda *a, **k: (False, "", "")), \
                self.mock.patch.dict(self.store.loc, {"folder": wt}):
            with self.assertRaises(self.commands.Fail) as e:
                github.pr_open(self.store, t, "o/r")
        said = str(e.exception)
        self.assertIn("typecheck: 3 errors in src/app.ts", said)
        self.assertIn("full log: /tmp/typecheck.log", said)
        self.assertIn("failed to push some refs", said)
        self.assertEqual(github.push_error("\n".join(map(str, range(30))), ""), "\n".join(map(str, range(15, 30))))

    def test_ready_opens_one_when_there_is_none(self):
        github, calls = self.github_has([])
        t = self.ready(mode="worktree", worktree="/w", branch="b")
        with self.assertRaises(self.commands.Fail):
            github.pr_open(self.store, t, "o/r")
        self.assertIn(("pr", "create"), calls)

    def test_accept_adopts_the_open_pull_request(self):
        self.github_has([{"number": 599, "url": "https://github.com/o/r/pull/599", "isCrossRepository": False, "baseRefName": "main", "headRefOid": "abc"}])
        t = self.ready(mode="worktree", worktree="/w", branch="b",
                       attention="Couldn't open a pull request: a pull request for branch \"b\" already exists")
        self.merging([{"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [])
        with self.mock.patch.object(self.commands, "github", lambda s: "o/r"):
            self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t["pr"]["number"]), ("done", 599))
        self.assertNotIn("attention", t)

    def test_the_tick_clears_a_failed_merge(self):
        t = self.pr_task()
        t["attention"], t["pr"]["checked"] = "GitHub didn't merge it: GraphQL: Something went wrong", 0
        fine = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc"}
        with self.mock.patch.object(self.tick, "pr_view", lambda t: fine), self.mock.patch.object(self.tick, "pr_news", lambda *a: None):
            self.tick.facts(self.store, t, {"attention": [], "done": []})
        self.assertNotIn("attention", t)  # Ready, its Accept back


class OwnBackgroundWork(unittest.TestCase):
    """SHEP-53: an agent quiet with its own work still running (a background shell, a Monitor,
    Codex's background terminal), or whose fresh status line says it waits on CI or a review, is
    Working, not Needs you; asking the person, or quiet with nothing running, Needs you. Real logs
    in a temp folder; hc is never run."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.agents as agents
        self.agents, self.mock = agents, mock
        self.clock = 1_800_000_000_000
        p = mock.patch.object(agents, "now", lambda: self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.hc = {}  # what hc ls --label herdr.task=<key> and hc get answer: {"ls": [...], "get": {address: record}}
        h = mock.patch.object(agents, "hc_json", lambda *a: ({"terminals": self.hc.get("ls", [])} if a[0] == "ls"
                                                               else self.hc.get("get", {}).get(a[1])))
        h.start()
        self.addCleanup(h.stop)
        self.dir = tempfile.mkdtemp()
        self.log = os.path.join(self.dir, "s.jsonl")
        self.lines = []
        self.task = {"id": 7, "title": "Fix", "state": "running", "started": self.clock - 3600_000,
                     "agents": [{"address": "t1", "at": self.clock - 3600_000, "log": self.log}]}
        self.idle = [{"address": "t1", "status": {"state": "idle"}, "labels": {"herdr.role": "worker"}}]
        self.stamp(-600_000, {"type": "user", "message": {"role": "user", "content": "Fix the bug"}})

    def stamp(self, ago, d):
        import datetime
        at = datetime.datetime.fromtimestamp((self.clock + ago) / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        self.lines.append(json.dumps(dict(d, timestamp=at)))
        with open(self.log, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.agents._bg_cache.clear()

    def say(self, ago, text):
        self.stamp(ago, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})

    def background(self, ago, job="b1"):
        self.stamp(ago, {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "gh run watch", "run_in_background": True}}]}})
        self.stamp(ago, {"type": "user", "toolUseResult": {"stdout": "", "backgroundTaskId": job}, "message": {"role": "user", "content": [
            {"tool_use_id": "toolu_1", "type": "tool_result", "content": f"Command running in background with ID: {job}. Output is being written to: /tmp/x"}]}})

    def finished(self, ago, job="b1"):
        self.stamp(ago, {"type": "queue-operation", "operation": "enqueue", "content":
                         f"<task-notification>\n<task-id>{job}</task-id>\n<status>completed</status>\n</task-notification>"})

    def status(self, live=None):
        return self.agents.task_status(self.task, self.idle if live is None else live)

    def test_idle_with_a_background_shell_is_working(self):
        self.background(-300_000)
        self.say(-200_000, "Review is running in the background; I'll pick it up when it ends.")
        self.assertEqual(self.status(), ("working", None, None))
        # a Monitor counts the same
        self.lines[:] = self.lines[:1]
        self.stamp(-300_000, {"type": "user", "toolUseResult": {"taskId": "m1", "timeoutMs": 900000, "persistent": False},
                              "message": {"role": "user", "content": [{"tool_use_id": "toolu_2", "type": "tool_result",
                                                                       "content": "Monitor started (task m1, expires in 15m)"}]}})
        self.assertEqual(self.status(), ("working", None, None))

    def test_a_plain_question_needs_you_once_nothing_runs(self):
        """SHEP-148: a plain question with its own work still running is no ask yet (asking for real
        is its question tool or a permission: blocked); once nothing runs, it is."""
        self.background(-300_000)
        self.say(-200_000, "Tests run in the background. Should I also update the docs?")
        self.assertEqual(self.status(), ("working", None, None))
        # asking with its question tool or a permission: blocked, Needs you at once
        self.assertEqual(self.status([dict(self.idle[0], status={"state": "blocked"})])[:2], ("needs", "asks"))
        # its shell ended: the question is the person's now
        self.finished(-100_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_idle_with_nothing_running_needs_you(self):
        self.say(-200_000, "Done with the first part.")
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # its background job ended and it went quiet again: Needs you as before
        self.background(-300_000)
        self.finished(-100_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # a job started hours ago and never told ended no longer counts
        self.lines[:] = self.lines[:1]
        self.background(-4 * 3600_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_its_status_line_says_it_waits_on_ci_or_review(self):
        self.say(-200_000, "Pushed.")
        for text, want in (("Waiting on review round 1", "working"), ("Rebased, waiting on GitHub check", "working"),
                           ("Codex reviewing the change", "working"), ("Waiting for your go on the merge", "needs"),
                           ("Fixed the menu", "needs")):
            self.task["progress"] = {"text": text, "set": self.clock - 120_000, "at": self.clock - 120_000}
            self.assertEqual(self.status()[0], want, text)
        # stale (over 30 minutes), set before its turn began, or said by Herdr: no longer counts
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 40 * 60_000}
        self.assertEqual(self.status()[0], "needs")
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 700_000}
        self.assertEqual(self.status()[0], "needs")
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 120_000, "by": "herdr"}
        self.assertEqual(self.status()[0], "needs")
        # a background job of its ended after it said so: it's back, then quiet
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 120_000}
        self.background(-110_000)
        self.finished(-60_000)
        self.assertEqual(self.status()[0], "needs")

    def test_codex_background_terminal(self):
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "exec_command",
                                                                   "arguments": json.dumps({"cmd": "gh run watch", "yield_time_ms": 1000})}})
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1",
                                                                   "output": "Process running with session ID 42"}})
        self.assertEqual(self.status(), ("working", None, None))
        self.stamp(-100_000, {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c2", "output": [
            {"type": "input_text", "text": json.dumps({"chunk_id": "a", "session_id": 42, "exit_code": 0, "output": ""})}]}})
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_the_tasks_panel_gets_it(self):
        """view() marks it (own_work), which news_pass keeps on the task for core/tasks.js place()."""
        import herdr_task.output as output
        self.background(-300_000)

        class S:
            write, loc, prefix = False, {"folder": "/f"}, "X"
            key = ref = lambda self, t: "X-7"
        with self.mock.patch.object(output, "waiting_for", lambda s, t: []), self.mock.patch.object(output, "waiting_ext", lambda t: []):
            v = output.view(S(), self.task, [dict(k, foreground={"name": "claude"}) for k in self.idle])
        self.assertEqual((v["status"], v["own_work"]), ("working", True))


class CodexCodeMode(unittest.TestCase):
    """SHEP-207: Codex 0.163+ code mode runs its commands from a script (one exec call with
    tools.exec_command and tools.write_stdin inside Promise.allSettled). A poll's result drops its
    session id once the command exited, so each result is matched to the session its call polled,
    and a Codex job counts only while its agent's process tree runs something besides the code-mode
    host. The items are a real run's (fixtures/codex-code-mode); the process tree is faked (ps)."""

    setUp = OwnBackgroundWork.setUp
    stamp, status = OwnBackgroundWork.stamp, OwnBackgroundWork.status

    def setUp_ps(self, ps=""):
        """The `ps` output codex_working() reads (the rest of the test's processes: none). Each line "pid ppid
        [+seconds] args", as ps writes it with its start time (lstart): the agent (ppid 1) at 10:00:00, the
        others a minute later unless +seconds says when."""
        from types import SimpleNamespace
        if not hasattr(self, "ps"):
            p = self.mock.patch.object(self.agents, "run", lambda args, **kw: SimpleNamespace(stdout=self.ps), create=True)
            p.start()
            self.addCleanup(p.stop)
        rows = []
        for line in ps.splitlines():
            pid, ppid, rest = line.split(None, 2)
            m = re.match(r"\+(\d+) (.*)", rest)
            after, args = (int(m.group(1)), m.group(2)) if m else (0 if ppid == "1" else 60, rest)
            rows.append(f"{pid} {ppid} Sun Nov 15 10:{after // 60:02d}:{after % 60:02d} 2026 {args}")
        self.ps = "\n".join(rows) + "\n"

    def replay(self, n=None):
        with open(os.path.join(ROOT, "test", "fixtures", "codex-code-mode", "rollout-items.jsonl")) as f:
            items = [json.loads(line) for line in f if line.strip()]
        for i, item in enumerate(items[:n]):
            self.stamp(-300_000 + i * 1000, item)

    def codex(self, ps_pid=100):
        return [{"address": "t1", "status": {"state": "idle"}, "labels": {"herdr.role": "worker"},
                 "foreground": {"pid": ps_pid, "name": "codex"}}]

    def test_each_poll_ends_its_own_session(self):
        self.setUp_ps()
        self.replay(2)  # both commands started: their results carry their session ids
        self.assertEqual(sorted(self.agents.background_jobs(self.log)[0]), ["codex:50495", "codex:69674"])
        self.replay(4)  # the script polls both in one call: "Script running with cell ID 2"
        self.assertEqual(sorted(self.agents.background_jobs(self.log)[0]), ["codex:50495", "codex:69674"])
        self.replay()  # wait on cell 2: alpha's result has no session id (exited), beta still runs
        jobs, ended = self.agents.background_jobs(self.log)
        self.assertEqual(list(jobs), ["codex:50495"])
        self.assertGreater(ended, 0)

    def test_a_result_without_its_id_ends_the_session_its_place_polled(self):
        self.setUp_ps()
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "p1", "name": "exec",
                              "input": "await Promise.allSettled([tools.write_stdin({session_id:7, chars:''}), tools.write_stdin({session_id:8, chars:''})])"}})
        self.stamp(-299_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "p1", "output": [
            {"type": "input_text", "text": "[{\"status\":\"fulfilled\",\"value\":{\"exit_code\":0,\"output\":\"\"}},"
                                         "{\"status\":\"fulfilled\",\"value\":{\"session_id\":8,\"output\":\"\"}}]"}]}})
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["codex:8"])

    def test_a_code_mode_job_with_no_process_is_over(self):
        """The bug: the log still counts beta, but its agent is idle and no command runs under it."""
        self.setUp_ps("100 1 codex --no-daemon\n101 100 /usr/local/lib/codex/codex-code-mode-host\n")
        self.replay(4)
        live = self.codex()
        self.assertEqual(self.status(live)[:2], ("needs", "reply"))
        self.assertFalse(self.agents.own_work(self.task, live, ready=True))

    def test_a_running_command_under_the_agent_is_still_work(self):
        self.setUp_ps("100 1 codex --no-daemon\n101 100 /usr/local/lib/codex/codex-code-mode-host\n"
                      "102 101 /bin/bash -lc sleep 60\n")
        self.replay(4)
        live = self.codex()
        self.assertEqual(self.status(live)[:2], ("working", None))
        self.assertTrue(self.agents.own_work(self.task, live, ready=True))

    def test_an_agent_without_a_pid_keeps_the_log_s_word(self):
        self.setUp_ps()
        self.replay(4)
        self.assertEqual(self.status()[:2], ("working", None))

    def test_the_old_write_stdin_format_still_ends(self):
        self.setUp_ps()
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "exec_command",
                              "arguments": json.dumps({"cmd": "gh run watch"})}})
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1",
                              "output": "Process running with session ID 42"}})
        self.stamp(-200_000, {"type": "response_item", "payload": {"type": "function_call", "call_id": "c2", "name": "write_stdin",
                              "arguments": json.dumps({"session_id": 42, "chars": ""})}})
        self.stamp(-100_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2",
                              "output": "Process exited with code 0\nOutput:\nok"}})
        self.assertEqual(self.agents.background_jobs(self.log)[0], {})

    def test_real_grouped_polls_clear_finished_jobs(self):
        """SHEP-218: trimmed real log, including a variable loop and mixed exec/poll results."""
        fixture = os.path.join(ROOT, "test", "fixtures", "codex-code-mode", "grouped-polls.jsonl")
        with open(fixture) as f:
            for i, line in enumerate(f):
                self.stamp(-300_000 + i * 1000, json.loads(line))
        self.assertEqual(self.agents.background_jobs(self.log)[0], {})
        self.task["state"] = "ready"
        self.setUp_ps("100 1 codex\n101 100 codex-code-mode-host\n")
        self.assertEqual(self.status(self.codex())[0], "ready")

    def test_mixed_commands_do_not_end_the_wrong_poll(self):
        running = {"codex:7": 1, "codex:8": 1}
        call = "text(await tools.exec_command({cmd:'true'})); text(await tools.write_stdin({session_id:7}));"
        slots = self.agents._codex_polled(call)
        self.assertEqual(slots, [None, "7"])
        self.agents._codex_output([
            {"text": json.dumps({"exit_code": 0, "output": ""})},
            {"text": json.dumps({"session_id": 7, "exit_code": None, "output": ""})}
        ], slots, {}, running, 2)
        self.assertEqual(sorted(running), ["codex:7", "codex:8"])

    def test_stdout_examples_and_ambiguous_polls_are_not_completion(self):
        running = {"codex:7": 1}
        self.agents._codex_output([{"text": json.dumps({"exit_code": 0, "output":
            'Process running with session ID 99; {"session_id":7,"exit_code":0}'})}],
            [None], {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})
        # Arbitrary expressions are not evaluated or guessed.
        slots = self.agents._codex_polled("text(await tools.write_stdin({session_id:load('id')}));")
        self.agents._codex_output([{"text": '{"exit_code":0}'}], slots, {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})

    def test_partial_and_rejected_batch_keeps_running_jobs(self):
        running = {"codex:7": 1, "codex:8": 1}
        self.agents._codex_output([{"text": '[{"status":"rejected","reason":"timeout"},'
            '{"status":"fulfilled","value":{"exit_code":0}}]'}], ["7", "8"], {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})
        self.agents._codex_output([{"text": '{"exit_code":0}'}], ["7", "8"], {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})
        self.assertEqual(self.agents._codex_polled("tools.write_stdin({session_id:7+1})"), [None])

    def test_codex_working_reads_the_process_tree(self):
        codex = {"foreground": {"pid": 100}}
        self.setUp_ps("100 1 codex\n101 100 codex-code-mode-host\n")
        self.assertFalse(self.agents.codex_working(codex))
        self.setUp_ps("100 1 codex\n101 100 codex-code-mode-host\n102 101 sleep 9\n")
        self.assertTrue(self.agents.codex_working(codex))
        self.assertTrue(self.agents.codex_working({}))  # no pid: its log decides

    def test_its_tool_servers_are_no_job(self):
        """#946/#1022: a Codex worker's MCP servers (its children since it started, as real Codex 0.163 starts
        them) kept finished jobs counting: the task stayed Working after ready. A command it started later still
        counts, and so does one under its code-mode host; a helper an MCP server starts later is the server's."""
        codex = {"foreground": {"pid": 100}}
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n102 100 +4 codex-code-mode-host\n"
                      "103 101 +300 chrome --headless\n")
        self.assertFalse(self.agents.codex_working(codex))
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n104 100 +83 sleep 400\n")
        self.assertTrue(self.agents.codex_working(codex))
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n102 100 +4 codex-code-mode-host\n"
                      "105 102 +90 /bin/bash -lc sleep 60\n")
        self.assertTrue(self.agents.codex_working(codex))
        # its log still says a session is open, but only its tool servers run: over, the task Ready
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n102 100 +4 codex-code-mode-host\n")
        self.replay(4)
        live = self.codex()
        self.assertFalse(self.agents.own_work(self.task, live, ready=True))


class NoFalseNeedsYou(unittest.TestCase):
    """SHEP-133: no Needs you for a few seconds that moves on by itself. A quiet agent or a problem
    Herdr found needs the person only after a grace (GRACE_MS); asking needs them at once; Herdr's
    own "Working again" is never the reason; a background job started before megabytes of
    screenshots still counts. Real logs in a temp folder; hc is never run."""

    setUp = OwnBackgroundWork.setUp
    stamp, say, background, finished, status = (OwnBackgroundWork.stamp, OwnBackgroundWork.say, OwnBackgroundWork.background,
                                                OwnBackgroundWork.finished, OwnBackgroundWork.status)

    def test_the_rule_is_cores(self):
        """The cases core/tasks.test.js checks place() on (core/grace.cases.json)."""
        with open(os.path.join(ROOT, "core", "grace.cases.json")) as f:
            g = json.load(f)
        self.assertEqual(self.agents.GRACE_MS, 20_000)
        agent = lambda a: {"address": a["address"], "status": {"state": a["status"]}, "turn": a["turn"],
                           "labels": {"herdr.role": a["role"]}, **({"status_ms": a["since"]} if "since" in a else {})}
        held = {}  # #995: the card's request herdr-task reads, as the scheduler keeps it on the task (held_ask)
        with self.mock.patch.object(self.agents, "now", lambda: g["now"]), \
                self.mock.patch.object(self.agents, "held_ask", lambda address: held.get(address)):
            for i, c in enumerate(g["cases"]):
                task = dict(c["task"], id=7)
                held.clear()
                if task.get("held_ask"):
                    held[task["held_ask"]] = {"tool_name": "AskUserQuestion", "tool_input": {}}
                if "log" in c:
                    # SHEP-148: an agent's real state, its session log written as Claude Code writes it
                    log = os.path.join(self.dir, f"case{i}.jsonl")
                    with open(log, "w") as f:
                        f.write("".join(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n" for d in c["log"]))
                    task["agents"] = [dict(a, log=log) for a in task["agents"]]
                live = [agent(a) for a in c["live"]]
                got = self.agents.task_status(task, live)
                self.assertEqual(got[:2], (c["expect"]["status"], c["expect"]["needs"]), c["name"])
                # core reads task.own_work: what herdr-task's scheduler keeps from that same log
                if "own_work" in c["task"]:
                    self.assertEqual(self.agents.own_work(task, live, ready=task["state"] == "ready"), c["task"]["own_work"], c["name"])

    def test_a_question_on_the_card_needs_you_while_it_reads_working(self):
        """#995: a worker sat on its AskUserQuestion card, the task Working (needs None) and then stalled. The card's
        request (ask-hook.sh's file) makes it Needs you, with the question as its reason; one a killed hook left
        behind, older than the hook's 30 minutes, doesn't."""
        req = os.path.join(self.agents.HOME, ".config", "herdr-app", "data", "chat-asks", "req")
        os.makedirs(req, exist_ok=True)
        self.addCleanup(lambda: [os.remove(os.path.join(req, n)) for n in os.listdir(req)])
        p = os.path.join(req, "t1.1799999000.42.json")
        with open(p, "w") as f:
            json.dump({"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Scope or green?"}]}}, f)
        working = [dict(self.idle[0], status={"state": "working"})]
        os.utime(p, (self.clock / 1000 - 60, self.clock / 1000 - 60))
        self.assertEqual(self.status(working)[:2], ("needs", "asks"))
        self.assertTrue(self.agents.asking(working[0]))
        self.assertEqual(self.agents.ask_reason(self.task, "t1", self.agents.held_ask("t1")), "Scope or green?")
        os.utime(p, (self.clock / 1000 - 32 * 60, self.clock / 1000 - 32 * 60))
        self.assertEqual(self.status(working), ("working", None, None))

    def test_a_quiet_agent_needs_you_once_the_grace_is_over(self):
        self.say(-3_000, "Done with the first part.")
        quiet = lambda ago, st="idle": [dict(self.idle[0], status={"state": st}, status_ms=self.clock - ago)]
        self.assertEqual(self.status(quiet(3_000)), ("working", None, None))
        self.assertEqual(self.status(quiet(19_000)), ("working", None, None))
        self.assertEqual(self.status(quiet(21_000))[:2], ("needs", "reply"))
        # a question or a permission: at once
        self.assertEqual(self.status(quiet(1_000, "blocked"))[:2], ("needs", "asks"))

    def test_herdrs_own_words_are_never_its_reason(self):
        """SHEP-126 read "Needs you · Working again": a background job's notice woke it while Ready
        (back_to_work() set Herdr's line), it said it was still ready and went quiet."""
        self.say(-60_000, "That was an old file search finishing. Nothing changes: the task is still ready.")
        self.task["progress"] = {"text": "Working again", "at": self.clock - 70_000, "set": self.clock - 70_000, "by": "herdr"}
        self.assertIsNone(self.agents.own_line(self.task))
        self.assertEqual(self.agents.last_words(self.task), "Nothing changes: the task is still…")
        # its own line said this turn still is the reason
        self.task["progress"] = {"text": "Waiting for your go on the menu", "at": self.clock - 50_000, "set": self.clock - 50_000}
        self.assertEqual(self.agents.own_line(self.task), "Waiting for your go on the menu")

    def test_a_job_before_megabytes_of_screenshots_still_counts(self):
        """HOME-1 read Needs you while its Monitor ran: 4.5 MB of image results after the Monitor's
        start pushed it out of the 1 MB the log's end was read for."""
        self.background(-300_000)
        image = {"type": "image", "source": {"type": "base64", "data": "A" * 700_000}}
        for i in range(4):
            self.stamp(-200_000 + i, {"type": "user", "message": {"role": "user", "content": [
                {"tool_use_id": f"toolu_r{i}", "type": "tool_result", "content": [image]}]}})
        self.say(-100_000, "Four look clean. Waiting for the rest.")
        self.assertGreater(os.path.getsize(self.log), 2_500_000)
        self.assertEqual(self.status(), ("working", None, None))
        # it ends: quiet with nothing left, Needs you
        self.finished(-50_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_a_long_command_in_the_foreground_is_work(self):
        """HOME-1 read Needs you twice mid-turn: a 50 s and a 110 s Bash running in the foreground,
        Claude Code read idle meanwhile. Its log has the call open: Working. A permission for it
        held, Needs you; done, or open past FG_MAX_MS, quiet as before."""
        held = {}
        p = self.mock.patch.object(self.agents, "held_ask", lambda address: held.get(address))
        p.start()
        self.addCleanup(p.stop)
        self.say(-60_000, "Passes. Finishing all 10, then the gallery.")
        # Claude Code's own compact lines, as its log writes them
        self.lines.append('{"parentUuid":"a","isSidechain":false,"message":{"role":"assistant","content":[{"type":"tool_use",'
                          '"id":"toolu_9","name":"Bash","input":{"command":"./finish.sh"}}]},"type":"assistant","timestamp":"%s"}'
                          % self.iso(-50_000))
        self.write()
        self.assertEqual(self.status(), ("working", None, None))
        self.assertEqual(self.agents.open_tool(self.log)[0], "Bash")
        held["t1"] = {"tool_name": "Bash", "tool_input": {"command": "./finish.sh"}}
        self.assertEqual(self.status()[:2], ("needs", "asks"))  # #995: a permission held on the card asks
        held.clear()
        # its result in: quiet, Needs you
        self.lines.append('{"parentUuid":"b","isSidechain":false,"type":"user","message":{"role":"user","content":[{"tool_use_id":'
                          '"toolu_9","type":"tool_result","content":"done"}]},"timestamp":"%s"}' % self.iso(-10_000))
        self.write()
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # a subagent's call (its side chain) or a question tool is no work of its own; one open 15 minutes, none
        for line in ('{"isSidechain":true,"message":{"content":[{"type":"tool_use","id":"toolu_a","name":"Bash"}]},"type":"assistant","timestamp":"%s"}' % self.iso(-5_000),
                     '{"isSidechain":false,"message":{"content":[{"type":"tool_use","id":"toolu_b","name":"AskUserQuestion"}]},"type":"assistant","timestamp":"%s"}' % self.iso(-5_000),
                     '{"isSidechain":false,"message":{"content":[{"type":"tool_use","id":"toolu_c","name":"Bash"}]},"type":"assistant","timestamp":"%s"}' % self.iso(-16 * 60_000)):
            self.lines.append(line)
            self.write()
            self.assertEqual(self.status()[:2], ("needs", "reply"), line)
            self.lines.pop()

    def iso(self, ago):
        import datetime
        return datetime.datetime.fromtimestamp((self.clock + ago) / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")

    def write(self):
        with open(self.log, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.agents._bg_cache.clear()

    def test_the_log_is_read_as_it_grows(self):
        self.background(-300_000)
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["b1"])
        line = json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": "2027-01-15T08:00:00Z",
                           "content": "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"})
        # half a line still being written: not read yet
        with open(self.log, "a") as f:
            f.write(line[:40])
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["b1"])
        with open(self.log, "a") as f:
            f.write(line[40:] + "\n")
        jobs, ended = self.agents.background_jobs(self.log)
        self.assertEqual((jobs, bool(ended)), ({}, True))
        # a new log in its place (same name): read afresh
        os.remove(self.log)
        with open(self.log, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["b1"])


class WorkersOwnHelpers(OwnBackgroundWork):
    """SHEP-54: a worker runs its review as an hc child (herdr.task, herdr.role=reviewer, its
    terminal the parent). Never one of the task's agents (no second worker, nothing it says counts as
    the task's status); while it works, its quiet worker is Working; the Tasks panel lists it."""

    def setUp(self):
        super().setUp()
        self.idle = [dict(self.idle[0], labels={"herdr.task": "x#7"})]
        # idle here (SHEP-53's cases, inherited, hold with it), working in each case below
        self.reviewer = {"address": "t2", "parent": "t1", "state": "live", "status": "idle", "agent": "codex",
                         "labels": {"herdr.task": "x#7", "herdr.role": "reviewer", "herdr.agent": "codex"}, "created_ms": 5}
        self.worker = {"address": "t1", "state": "live", "status": "idle", "labels": {"herdr.task": "x#7"}}
        self.hc = {"ls": [self.worker, self.reviewer], "get": {"t2": self.reviewer}}

    def test_never_one_of_the_tasks_agents(self):
        self.reviewer["status"] = "working"
        self.assertEqual([k["address"] for k in self.agents.live_agents("x#7")], ["t1"])
        self.assertEqual([k["address"] for k in self.agents.live_helpers("x#7")], ["t2"])
        # hc ls gives no labels: its parent, the task's own terminal, says so
        self.hc["ls"] = [self.worker, dict(self.reviewer, labels={})]
        self.assertEqual([k["address"] for k in self.agents.live_agents("x#7")], ["t1"])
        self.assertEqual([k["address"] for k in self.agents.live_helpers("x#7")], ["t2"])
        # another machine's: its parent named there
        self.hc["ls"] = [dict(self.worker, address="vm/t1"), dict(self.reviewer, address="vm/t2", labels={})]
        self.assertEqual([k["address"] for k in self.agents.live_helpers("x#7")], ["vm/t2"])
        # one with no parent (an old herdr-task reviewer) stays the task's
        self.hc["ls"] = [self.worker, dict(self.reviewer, parent=None)]
        self.assertEqual([k["address"] for k in self.agents.live_agents("x#7")], ["t1", "t2"])

    def test_its_quiet_worker_is_working_while_it_reviews(self):
        self.reviewer["status"] = "working"
        self.say(-200_000, "Codex reviews it now.")
        self.assertEqual(self.status(), ("working", None, None))
        # a plain question while its reviewer still works: no ask yet (SHEP-148), Working
        self.say(-100_000, "Should I also update the docs?")
        self.assertEqual(self.status(), ("working", None, None))
        # the review over: quiet again
        self.lines[:] = self.lines[:1]
        self.say(-100_000, "Done.")
        self.reviewer["status"] = "idle"
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # another worker's child doesn't count
        self.reviewer.update(status="working", parent="t9")
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_the_tasks_panel_lists_it(self):
        import herdr_task.output as output
        self.reviewer["status"] = "working"

        class S:
            write, loc, prefix = False, {"folder": "/f"}, "X"
            key = lambda self, t: "x#7"
            ref = lambda self, t: "X-7"
        with self.mock.patch.object(output, "waiting_for", lambda s, t: []), self.mock.patch.object(output, "waiting_ext", lambda t: []), \
                self.mock.patch.object(output, "detail", lambda k: self.hc["get"].get(k["address"], k)):
            v = output.view(S(), self.task, [dict(k, foreground={"name": "claude"}) for k in self.idle])
        self.assertEqual(v["status"], "working")
        self.assertEqual(v["subagents"], [{"address": "t2", "parent": "t1", "role": "reviewer", "agent": "codex", "name": None,
                                           "status": "working", "at": 5}])
        self.assertEqual([x["role"] for x in v["live"]], ["worker"])


class DoneWorktreesGo(unittest.TestCase):
    """SHEP-161: a Done task whose agent was still open when it finished keeps its worktree only until
    its agents are gone; leftovers from before go on the next pass. Never with uncommitted work, never
    a folder a terminal is live in. A throwaway git repo; hc is never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.github as github
        import herdr_task.tick as tick
        self.github, self.tick = github, tick
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", self.main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", k, v)
        self.git(self.main, "commit", "-q", "--allow-empty", "-m", "base")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1", wt, "HEAD")
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "reactions")
        self.git(self.main, "merge", "-q", "--ff-only", "task/1")
        self.live, self.others = [], []  # the task's live terminals; every live terminal (hc ls)
        self.store = Store([{"id": 1, "title": "Reactions", "state": "running", "mode": "worktree", "worktree": wt,
                             "branch": "task/1", "base": "main", "merged": True, "agents": []}])
        self.store.loc["folder"] = self.main
        self.task = self.store.data["tasks"][0]
        live = lambda key: list(self.live)
        for mod, name, value in ((github, "live_agents", live), (github, "live_helpers", lambda key: []),
                                 (github, "detail", lambda k: k),
                                 (github, "hc_json", lambda *a: {"terminals": self.live + self.others}),
                                 (tick, "live_agents", live), (tick, "detail", lambda k: k),
                                 (tick, "refresh_sessions", lambda *a: None), (tick, "quiet_hc", self.end),
                                 (tick, "store_files", lambda folder=None: ["/f.json"]),
                                 (tick, "read_list", lambda p: {"folder": self.main, "tasks": self.store.data["tasks"]}),
                                 (tick, "locate", lambda f: self.store.loc), (tick, "Store", lambda loc: self.store),
                                 (tick.time, "sleep", lambda n: None)):
            p = mock.patch.object(mod, name, value, create=True)  # create: the test runs on the code before too
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def end(self, verb, k):
        self.live = [x for x in self.live if x is not k]
        return subprocess.CompletedProcess([], 0)

    def agent_open(self):
        self.live = [{"address": "t1", "state": "live", "agent": "claude", "status": "idle", "cwd": self.task["worktree"],
                      "labels": {"herdr.role": "worker"}}]

    def later(self, ms):
        for k in ("done_at", "ended_at", "worktree_kept"):
            if self.task.get(k):
                self.task[k] -= ms

    def pass_(self):
        report = {}
        self.tick.end_done_pass(report)
        return report

    def test_its_worktree_goes_once_its_agent_ended(self):
        self.agent_open()
        self.github.finish(self.store, self.task)
        self.assertTrue(os.path.isdir(self.task["worktree"]))  # its agent still open: kept for now
        self.later(self.tick.DONE_GRACE_MS + 1000)
        self.pass_()                                             # the agent ends
        self.assertEqual(self.live, [])
        report = self.pass_()                                    # nothing left of it: its worktree goes
        self.assertFalse(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "task/1"), "")
        self.assertEqual(report["worktrees_removed"], [{"task": "SHEP-1", "path": self.task["worktree"]}])
        self.assertEqual(self.pass_(), {})                       # then never looked at again

    def test_a_leftover_from_before_goes_on_the_next_pass(self):
        self.task.update(state="done", done_at=1000, ended_at=2000)
        self.pass_()
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_uncommitted_work_keeps_it(self):
        self.task.update(state="done", done_at=1000, ended_at=2000)
        with open(os.path.join(self.task["worktree"], "a.txt"), "w") as f:
            f.write("x")
        self.git(self.task["worktree"], "add", "a.txt")
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertIn("worktree_kept", self.task)
        self.git(self.task["worktree"], "reset", "-q", "--hard")
        self.pass_()                                             # not looked at again at once
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.later(3600000)  # TIDY_AGAIN_MS
        self.pass_()                                             # clean since: it goes
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_new_commits_after_the_merge_keep_it(self):
        self.task.update(state="done", done_at=1000, ended_at=2000)
        self.git(self.task["worktree"], "commit", "-q", "--allow-empty", "-m", "after the merge")
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "--format=%(refname:short)", "task/1"), "task/1")

    def test_a_terminal_in_it_keeps_it(self):
        self.task.update(state="done", done_at=1000, ended_at=2000)
        self.others = [{"address": "t9", "state": "live", "cwd": os.path.join(self.task["worktree"], "web")}]
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.others = [{"address": "t9", "state": "live", "cwd": self.task["worktree"] + "-other"}]
        self.later(3600000)  # TIDY_AGAIN_MS
        self.pass_()
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_done_by_hand_unmerged_keeps_it(self):
        self.git(self.main, "reset", "-q", "--hard", "HEAD~1")  # its work never merged
        self.task.update(state="done", done_at=1000, ended_at=2000, merged=False)
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "--format=%(refname:short)", "task/1"), "task/1")

    def auto_merge(self, status):
        """The tick's auto-merge of a Ready task whose pull request GitHub merged: merge_now() with its
        agent at the given status (SHEP-188). Nothing but GitHub and git is stubbed."""
        from unittest import mock
        import herdr_task.commands as commands
        wt = self.task["worktree"]
        self.live = [{"address": "t1", "state": "live", "agent": "claude", "status": status, "cwd": wt,
                      "labels": {"herdr.role": "worker"}}]
        self.task.update(state="ready", merged=False, auto_merge="checks", pr={"number": 5, "repo": "o/r"})
        merged = {"state": "MERGED", "mergeCommit": {"oid": "f00"}}
        for name, value in (("pr_view", lambda t: merged), ("note_checks", lambda s, t, v: None),
                            ("watch_main", lambda *a: None), ("update_main", lambda *a: None)):
            p = mock.patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.assertIsNone(commands.merge_now(self.store, self.task))
        self.assertEqual(self.task["state"], "done")
        return os.path.isdir(wt)

    def test_an_auto_merge_keeps_the_folder_while_its_agent_is_mid_turn(self):
        self.assertTrue(self.auto_merge("working"))              # its turn after ready: not pulled out
        self.live = []                                           # its agent ended (end_done after the grace)
        self.later(self.tick.DONE_GRACE_MS + 1000)
        self.pass_()
        self.assertFalse(os.path.isdir(self.task["worktree"]))   # then its worktree goes

    def test_an_auto_merge_while_its_agent_asks_keeps_the_folder(self):
        self.assertTrue(self.auto_merge("blocked"))

    def test_an_auto_merge_with_its_agent_idle_still_removes_the_folder(self):
        self.assertFalse(self.auto_merge("idle"))                # as before: nothing mid-turn, gone at once


class NewWorktrees(unittest.TestCase):
    """SHEP-74: a new task's worktree starts from its base fetched first (#574), on its own branch
    name or its folder's Branch names pattern (#570). Throwaway repos (a bare origin and a clone)
    and a throwaway settings file; hc and gh are never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.launch as launch
        import herdr_task.settings as settings
        from herdr_task.base import Fail
        self.launch, self.settings, self.Fail = launch, settings, Fail
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.origin, self.main, self.other = (os.path.join(self.root, x) for x in ("origin.git", "repo", "other"))
        self.git(self.root, "init", "-q", "--bare", "-b", "main", self.origin)
        self.git(self.root, "clone", "-q", self.origin, self.main)
        self.commit(self.main, "first")
        self.git(self.main, "push", "-q", "origin", "main")
        self.git(self.root, "clone", "-q", self.origin, self.other)
        self.settings_file = os.path.join(self.root, "shepherdr.json")
        for mod, name, value in ((launch, "WORKTREES", os.path.join(self.root, "wt")), (settings, "SETTINGS", self.settings_file)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.store = Store([])
        self.store.loc["folder"] = self.main

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words):
        self.git(cwd, "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                 "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def task(self, title="Check base", **kw):
        t = {"id": len(self.store.data["tasks"]) + 1, "title": title, "mode": "worktree", "state": "todo", **kw}
        self.store.data["tasks"].append(t)
        return t

    def new_worktree(self, t=None):
        t = t or self.task()
        return t, self.launch.folder_for(self.store, t)

    def test_starts_from_the_remote_base_when_the_folder_is_behind(self):
        theirs = self.commit(self.other, "merged on GitHub")
        self.git(self.other, "push", "-q", "origin", "main")
        before = self.git(self.main, "rev-parse", "main")
        t, path = self.new_worktree()
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), theirs)
        self.assertEqual(t["start"], theirs)
        self.assertEqual(t["base"], "main")
        self.assertEqual(self.git(self.main, "rev-parse", "main"), before)  # the folder's own checkout stays as it was
        # no upstream: the task's branch never tracks origin/main
        self.assertEqual(subprocess.run(["git", "-C", path, "rev-parse", "--abbrev-ref", "@{u}"], capture_output=True).returncode, 128)

    def test_keeps_the_local_base_when_it_has_work_of_its_own(self):
        mine = self.commit(self.main, "merged here, not pushed")
        _, path = self.new_worktree()
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), mine)

    def test_offline_starts_from_the_local_base(self):
        self.git(self.main, "remote", "set-url", "origin", os.path.join(self.root, "gone.git"))
        here = self.git(self.main, "rev-parse", "main")
        _, path = self.new_worktree()
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), here)

    def test_default_branch_name_stays(self):
        t, _ = self.new_worktree(self.task("Fix the login page"))
        self.assertEqual(t["branch"], "task/1-fix-the-login-page")

    def write_settings(self, d):
        with open(self.settings_file, "w") as f:
            json.dump(d, f)

    def test_the_folders_pattern(self):
        self.write_settings({"everywhere": {"tasks": {"branch": "feat/{key}-{slug}"}},
                             "spaces": {"sp1": {"folder": self.main, "tasks": {"branch": "{key}"}}}})
        t, path = self.new_worktree(self.task("Fix login"))
        self.assertEqual(t["branch"], "SHEP-1")
        self.assertEqual(self.git(path, "rev-parse", "--abbrev-ref", "HEAD"), "SHEP-1")
        self.write_settings({"everywhere": {"tasks": {"branch": "feat/{key}-{slug}"}}})
        self.assertEqual(self.new_worktree(self.task("Fix login"))[0]["branch"], "feat/SHEP-2-fix-login")
        # one that can't be used (no {n} or {key}: every task would share it) falls back to the default
        self.write_settings({"everywhere": {"tasks": {"branch": "feat/{slug}"}}})
        self.assertEqual(self.new_worktree(self.task("Fix login"))[0]["branch"], "task/3-fix-login")

    def test_pattern_problems(self):
        problem = self.settings.branch_pattern_problem
        for ok in ("", "task/{n}-{slug}", "{key}", "users/me/{key}-{slug}"):
            self.assertIsNone(problem(ok), ok)
        for bad in ("feat/{slug}", "x/{n}/{bad}", "{n} x", "-{n}", "a..{n}", "{key}.lock"):
            self.assertIsNotNone(problem(bad), bad)

    def test_an_exact_branch(self):
        t = self.task("Fix login")
        self.launch.set_branch(self.store, t, "ABC-2137")
        _, path = self.new_worktree(t)
        self.assertEqual(t["branch"], "ABC-2137")
        self.assertEqual(self.git(path, "rev-parse", "--abbrev-ref", "HEAD"), "ABC-2137")
        self.assertTrue(path.endswith("/ABC-2137"))
        self.launch.set_branch(self.store, t, "ABC-2137")  # the same again: nothing to do
        with self.assertRaisesRegex(self.Fail, "can't change now"):
            self.launch.set_branch(self.store, t, "ABC-1")

    def test_an_exact_branch_is_refused_when_taken_or_invalid(self):
        set_branch, t = self.launch.set_branch, self.task()
        for bad in ("two words", "a..b", "-x", "x.lock"):
            with self.assertRaisesRegex(self.Fail, "isn't a valid branch name"):
                set_branch(self.store, t, bad)
        self.git(self.main, "branch", "here-already")
        with self.assertRaisesRegex(self.Fail, "already here"):
            set_branch(self.store, t, "here-already")
        self.git(self.other, "push", "-q", "origin", "HEAD:refs/heads/ABC-1")  # pushed by someone else, never fetched here
        with self.assertRaisesRegex(self.Fail, "origin already has"):
            set_branch(self.store, t, "ABC-1")
        set_branch(self.store, self.task(), "ABC-2")
        with self.assertRaisesRegex(self.Fail, "SHEP-2 already uses it"):
            set_branch(self.store, t, "ABC-2")
        self.assertNotIn("branch", t)
        set_branch(self.store, t, "ABC-3")
        set_branch(self.store, t, "")  # back to the pattern
        self.assertNotIn("branch", t)
        with self.assertRaisesRegex(self.Fail, "in a worktree"):
            set_branch(self.store, self.task(mode="here"), "ABC-4")


class MergedOnlyWithOwnWork(unittest.TestCase):
    """SHEP-23: a task counts as merged only when work of its own landed (its pull request merged, or
    commits made on its branch now in the base), never when its branch just caught up with main, and
    never while its agent is mid-turn. A throwaway git repo; hc and gh are never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        import herdr_task.tick as tick
        self.commands, self.tick = commands, tick
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", self.main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", k, v)
        self.commit(self.main, "base")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1", wt, "HEAD")
        self.live = []  # the task's agents now (hc records)
        self.store = Store([{"id": 1, "title": "Reactions", "state": "running", "mode": "worktree", "worktree": wt,
                             "branch": "task/1", "base": "main", "start": self.git(wt, "rev-parse", "HEAD"), "agents": []}])
        self.store.loc["folder"] = self.main
        self.task = self.store.data["tasks"][0]
        done = lambda s, t, even_if_busy=False: t.update(state="done")
        for mod, name, value in ((tick, "live_agents", lambda key: self.live), (tick, "detail", lambda k: k), (tick, "finish", done),
                                 (tick, "watch_main", lambda *a: None), (commands, "finish", done),
                                 (commands, "open_store", lambda args, write=True: self.store),
                                 (commands, "view", lambda s, t, live=None: dict(t)), (commands, "say", lambda *a: None),
                                 (commands, "live_agents", lambda key: self.live), (commands, "detail", lambda k: k)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words):
        self.git(cwd, "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def tick_once(self):
        self.tick.facts(self.store, self.task, {"attention": [], "done": []})
        return self.task["state"], bool(self.task.get("merged"))

    def working(self):
        self.live = [{"address": "t1", "status": {"state": "working"}}]

    def test_a_fresh_branch_is_not_merged(self):
        self.assertEqual(self.tick_once(), ("running", False))

    def test_the_accept_card_says_whether_accept_merges(self):
        """SHEP-225 (#1046): the evidence says `merges` exactly when Accept will merge (its branch has work of its
        own): the card's button then reads "Accept and merge", else plain "Accept"."""
        from unittest import mock
        import herdr_task.proof as proof
        with mock.patch.object(proof, "artifacts_of", lambda folder: []):
            merges = lambda: proof.evidence(self.store, self.task)["merges"]
            self.assertFalse(merges())  # nothing of its own yet: Accept only marks it done
            self.commit(self.task["worktree"], "its work")
            self.assertTrue(merges())
            self.git(self.main, "merge", "-q", "--ff-only", "task/1")  # merged by hand: nothing left to merge
            self.assertFalse(merges())
            self.task["pr"] = {"number": 7, "url": "https://example.com/pr/7"}  # an open pull request is merged
            with mock.patch.object(proof, "checks_of", lambda t: {"state": "none", "text": ""}):
                self.assertTrue(merges())
            self.task.pop("pr")
            self.task.update(mode="here")  # worked in the folder itself: never merges
            self.assertFalse(merges())

    def test_a_roboflow_tasks_card_links_its_pull_request_and_environment(self):
        """SHEP-4: a roboflow/roboflow task's evidence carries its pull request and its ephemeral environment; any other
        task's evidence is as before, and GitHub is never asked about an environment for it."""
        from unittest import mock
        import herdr_task.proof as proof
        asked = []
        env = lambda t: asked.append(t["pr"]["number"]) or {"state": "none"}
        with mock.patch.object(proof, "artifacts_of", lambda folder: []), mock.patch.object(proof, "ephemeral_of", env), \
                mock.patch.object(proof, "checks_of", lambda t: {"state": "none", "text": ""}):
            self.task["pr"] = {"number": 7, "url": "https://github.com/o/r/pull/7", "repo": "o/r"}
            e = proof.evidence(self.store, self.task)
            self.assertNotIn("ephemeral", e)
            self.assertNotIn("pr", e)
            self.assertEqual(asked, [])
            self.task["pr"] = {"number": 19640, "url": "https://github.com/roboflow/roboflow/pull/19640", "repo": "roboflow/roboflow"}
            e = proof.evidence(self.store, self.task)
            self.assertEqual(e["pr"], {"number": 19640, "url": "https://github.com/roboflow/roboflow/pull/19640"})
            self.assertEqual(e["ephemeral"], {"state": "none"})
            self.assertEqual(asked, [19640])

    def test_a_branch_caught_up_with_main_is_not_merged(self):
        self.commit(self.main, "another task merged")
        self.git(self.task["worktree"], "merge", "-q", "--ff-only", "main")  # SHEP-17's agent
        self.assertEqual(self.tick_once(), ("running", False))
        self.assertNotIn("own", self.task)
        # Accepted so: done, nothing to merge, never "merged".
        self.task["state"] = "ready"
        import argparse
        self.commands.cmd_accept(argparse.Namespace(id="SHEP-1", json=True, folder=None))
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))

    def test_a_branch_caught_up_with_origin_main_is_not_merged(self):
        self.git(self.main, "update-ref", "refs/remotes/origin/main", self.commit(self.main, "on GitHub"))
        self.git(self.main, "reset", "-q", "--hard", "HEAD~1")  # local main behind its remote
        self.git(self.task["worktree"], "merge", "-q", "--ff-only", "origin/main")
        self.assertEqual(self.tick_once(), ("running", False))
        self.git(self.main, "merge", "-q", "--ff-only", "origin/main")  # main pulled
        self.assertEqual(self.tick_once(), ("running", False))

    def test_its_commits_merged_by_hand_make_it_done(self):
        own = self.commit(self.task["worktree"], "reactions on the left")
        self.assertEqual(self.tick_once(), ("running", False))
        self.assertEqual(self.task["own"], own)
        self.git(self.main, "merge", "-q", "--ff-only", "task/1")
        self.working()
        self.assertEqual(self.tick_once(), ("running", False))  # never under a working agent
        self.live = []
        self.assertEqual(self.tick_once(), ("done", True))

    def test_its_merged_pull_request_makes_it_done(self):
        self.commit(self.task["worktree"], "reactions on the left")
        self.task.update(state="ready", pr={"number": 610, "repo": "o/r", "checked": 0})
        with self.mock_pr({"state": "MERGED", "mergeCommit": {"oid": "f00"}}):
            self.working()
            self.assertEqual(self.tick_once(), ("ready", False))
            self.live, self.task["pr"]["checked"] = [], 0
            self.assertEqual(self.tick_once(), ("done", True))

    def mock_pr(self, v):
        from unittest import mock
        return mock.patch.object(self.tick, "pr_view", lambda t: v)

    # SHEP-59: a pull request squash-merged (its commits never in main), then ready: done, never a
    # second pull request; nor when its work is in main some other way (nothing left to merge).
    def change(self, cwd, words):
        with open(os.path.join(cwd, "reactions.txt"), "w") as f:
            f.write(words)
        self.git(cwd, "add", "reactions.txt")
        return self.commit(cwd, words)

    def squash_into_main(self):
        self.git(self.main, "merge", "-q", "--squash", "task/1")
        return self.commit(self.main, "SHEP-1 Reactions (#704)")

    def github(self, merged):
        """GitHub for o/r with these merged pull requests for the branch (none open); the gh calls."""
        from unittest import mock
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            if a[:2] == ("pr", "list"):
                return True, json.dumps(merged if a[a.index("--state") + 1] == "merged" else []), ""
            if a[:2] == ("pr", "create"):
                return True, "https://github.com/o/r/pull/705", ""
            return True, "", ""
        for mod, name, value in ((github, "gh", fake), (github, "github", lambda s: "o/r"), (self.commands, "github", lambda s: "o/r"),
                                 (github, "watch_main", lambda *a: None), (self.commands, "watch_main", lambda *a: None),
                                 (self.tick, "github", lambda s: "o/r")):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        return calls

    def ready_now(self):
        import argparse
        from unittest import mock
        with mock.patch.object(self.commands, "review_refusal", lambda *a: None), \
                mock.patch.object(self.commands, "find_proof", lambda *a: None), \
                mock.patch.object(self.commands, "task_settings", lambda *a: []), \
                mock.patch.object(self.commands, "ready_turns", lambda *a: {}), \
                mock.patch.object(self.commands, "pr_open", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("a pull request opened"))):
            self.commands.cmd_ready(argparse.Namespace(id="SHEP-1", json=True, folder=None, summary="Done.", details=None,
                                                       proof=None, agents_md=None))
        return self.task["state"], bool(self.task.get("merged"))

    def test_ready_after_its_pull_request_squash_merged_is_done(self):
        tip = self.change(self.task["worktree"], "reactions on the left")
        self.squash_into_main()
        self.commit(self.main, "another task merged after it")
        calls = self.github([{"number": 704, "url": "https://github.com/o/r/pull/704", "isCrossRepository": False,
                              "baseRefName": "main", "headRefOid": tip, "mergeCommit": {"oid": "f00"}}])
        self.assertEqual(self.ready_now(), ("done", True))
        self.assertEqual(self.task["pr"]["number"], 704)
        self.assertNotIn(("pr", "create"), calls)

    def test_ready_with_nothing_left_to_merge_is_done(self):
        self.change(self.task["worktree"], "reactions on the left")
        self.squash_into_main()  # by hand, no pull request
        calls = self.github([])
        self.assertEqual(self.ready_now(), ("done", True))
        self.assertNotIn("pr", self.task)
        self.assertNotIn(("pr", "create"), calls)

    # SHEP-96: a task with no commits beyond its base (research, an artifact only) still waits in
    # Ready for the person's Accept, its words kept; Accept just marks it done and cleans up.
    def ready_said(self, summary="Found three options.", details="- Read five sources"):
        import argparse
        from unittest import mock
        with mock.patch.object(self.commands, "review_refusal", lambda *a: None), \
                mock.patch.object(self.commands, "find_proof", lambda *a: None), \
                mock.patch.object(self.commands, "task_settings", lambda *a: []), \
                mock.patch.object(self.commands, "ready_turns", lambda *a: {}), \
                mock.patch.object(self.commands, "merge_policy", lambda *a: "auto"), \
                mock.patch.object(self.commands, "tell", lambda *a: (_ for _ in ()).throw(AssertionError("asked to merge"))), \
                mock.patch.object(self.commands, "pr_open", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("a pull request opened"))):
            self.commands.cmd_ready(argparse.Namespace(id="SHEP-1", json=True, folder=None, summary=summary, details=details,
                                                       proof=None, agents_md=None))
        return self.task["state"]

    def accept_now(self):
        import argparse
        from unittest import mock
        import herdr_task.github as github
        with mock.patch.object(self.commands, "finish", github.finish), \
                mock.patch.object(github, "live_agents", lambda key: self.live), \
                mock.patch.object(github, "live_helpers", lambda key: []):  # the real one: worktree and branch go
            self.commands.cmd_accept(argparse.Namespace(id="SHEP-1", json=True, folder=None))

    def test_ready_with_no_commits_waits_for_accept(self):
        calls = self.github([])
        self.assertEqual(self.ready_said(), "ready")
        self.assertEqual((self.task["summary"], self.task["details"]), ("Found three options.", "- Read five sources"))
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertNotIn("auto_merge", self.task)
        self.assertNotIn("pr", self.task)
        self.assertNotIn(("pr", "create"), calls)
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        # the tick leaves it for the person too
        self.assertEqual(self.tick_once(), ("ready", False))
        self.task["gh_checked"] = 0
        self.assertEqual(self.tick_once(), ("ready", False))
        # Accept: done, never merged, its worktree and branch cleaned up
        self.accept_now()
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertFalse(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "task/1"), "")

    def test_ready_only_caught_up_with_main_waits_for_accept(self):
        self.github([])
        self.commit(self.main, "another task merged")
        self.git(self.task["worktree"], "merge", "-q", "--ff-only", "main")
        self.assertEqual(self.ready_said(), "ready")
        self.assertTrue(self.task["nothing_to_merge"])
        self.accept_now()
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))

    def test_ready_rebased_onto_origin_main_waits_for_accept(self):
        """#737: no commits of its own, its branch rebased onto origin/main while the local main is
        behind: nothing to merge and nothing to review, never an empty pull request."""
        from unittest import mock
        calls = self.github([])
        self.git(self.main, "update-ref", "refs/remotes/origin/main", self.commit(self.main, "on GitHub"))
        self.git(self.main, "reset", "-q", "--hard", "HEAD~1")  # local main behind its remote
        self.git(self.task["worktree"], "rebase", "-q", "origin/main")
        self.task["head"] = self.git(self.task["worktree"], "rev-parse", "HEAD")
        self.task["review_gate"] = True
        with mock.patch.object(self.commands, "review_limits", lambda *a: (True, 2)):
            self.assertIsNone(self.commands.review_refusal(self.store, self.task, self.task["worktree"]))
        self.assertEqual(self.ready_said(), "ready")
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertNotIn(("pr", "create"), calls)

    # SHEP-117: a research task runs in the folder itself (--here), commits nothing and ends with an
    # artifact: ready waits for Accept with no branch or pull request, whatever the merge setting.
    def test_research_in_the_folder_itself_goes_ready_then_done(self):
        calls = self.github([])
        for k in ("worktree", "branch", "start"):
            self.task.pop(k)
        self.task["mode"] = "here"
        self.assertEqual(self.ready_said(), "ready")
        self.assertEqual(self.task["summary"], "Found three options.")
        self.assertNotIn("auto_merge", self.task)
        self.assertNotIn("pr", self.task)
        self.assertNotIn(("pr", "create"), calls)
        self.accept_now()
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))
        self.assertEqual(self.git(self.main, "rev-list", "--count", "HEAD"), "1")

    def test_commits_after_a_no_commit_ready_go_the_usual_way(self):
        self.github([])
        self.assertEqual(self.ready_said(), "ready")
        self.task["state"] = "running"  # back at work
        self.change(self.task["worktree"], "reactions on the left")
        with self.assertRaises(AssertionError):
            self.ready_said()  # on to pr_open
        self.assertNotIn("nothing_to_merge", self.task)

    def test_ready_with_work_left_opens_its_pull_request(self):
        self.change(self.task["worktree"], "reactions on the left")
        self.github([])
        with self.assertRaises(AssertionError):
            self.ready_now()  # on to pr_open

    def test_the_tick_finds_a_squash_merged_pull_request(self):
        tip = self.change(self.task["worktree"], "reactions on the left")
        self.assertEqual(self.tick_once(), ("running", False))
        self.squash_into_main()
        self.github([{"number": 704, "url": "u", "isCrossRepository": False, "baseRefName": "main", "headRefOid": tip}])
        self.working()
        self.assertEqual(self.tick_once(), ("running", False))  # never under a working agent
        self.live, self.task["gh_checked"] = [], 0  # GitHub asked at most once a minute
        self.assertEqual(self.tick_once(), ("done", True))
        self.assertEqual(self.task["pr"]["number"], 704)

    def test_the_tick_finds_a_ready_task_already_in_main(self):
        self.change(self.task["worktree"], "reactions on the left")
        self.tick_once()
        self.task["state"] = "ready"
        self.github([])
        self.squash_into_main()
        self.task["gh_checked"] = 0
        self.assertEqual(self.tick_once(), ("done", True))


class TimeLeft(unittest.TestCase):
    """Every status gives the time left, a rough guess beats none (SHEP-13): the minutes show from
    the first one, one without --left asks for it, and every brief and template says so. In memory."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        self.commands, self.said = commands, []
        self.store = Store([{"id": 7, "title": "Web client", "state": "running", "agents": []}])
        for name, value in (("open_store", lambda args, write=True: self.store), ("view", lambda s, t, live=None: {}),
                            ("live_agents", lambda key: []), ("say", lambda args, data, text: self.said.append(text))):
            p = mock.patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)

    def status(self, left=None, done=None):
        import argparse
        self.commands.cmd_status(argparse.Namespace(id="SHEP-7", json=False, folder=None, text="Starting", done=done, left=left))
        return self.said[-1]

    def test_the_first_status_shows_its_minutes(self):
        from herdr_task.output import report_of
        self.status("20m", 0)
        self.assertEqual(report_of(self.store.find(7), "working")["left"], 20)

    def test_a_status_without_left_asks_for_it(self):
        self.assertIn("Add --left", self.status())
        self.assertNotIn("Add --left", self.status("20m"))

    def test_every_brief_and_template_says_always(self):
        from herdr_task import templates
        launch = open(os.path.join(BIN, "herdr_task", "launch.py")).read()
        for words in (templates.WORKER_MD, open(os.path.join(ROOT, "templates", "worker.md")).read(), launch):
            self.assertNotIn("real estimate", words)
            self.assertIn("rough guess beats none", words)
        self.assertIn(templates.WORKER_MD_BEFORE_LEFT, templates.OLD_WORKERS)  # an unedited old one gets today's

    def test_a_status_at_least_every_5_minutes_its_time_left_revised_honestly(self):
        """SHEP-214: the system prompt and the brief's footer both ask for a status at least every 5
        minutes and an honest --left each time; an unedited earlier template gets today's words."""
        from herdr_task import templates
        with open(os.path.join(BIN, "herdr_task", "launch.py")) as f:
            launch = f.read()
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            worker = f.read()
        for words in (templates.WORKER_MD, worker, launch):
            self.assertIn("at least every 5 minutes while you work", words)
            self.assertIn("revise it honestly", words)
            self.assertNotIn("update it at every step", words)
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            line = [x for x in f.read().splitlines() if x.startswith("- Say how it's going")]
        self.assertEqual(line, [x for x in templates.WORKER_MD.splitlines() if x.startswith("- Say how it's going")])
        self.assertIn(templates.WORKER_MD_BEFORE_OFTEN, templates.OLD_WORKERS)
        self.assertNotEqual(templates.WORKER_MD_BEFORE_OFTEN, templates.WORKER_MD)


class ReviewAsAHelperAgent(unittest.TestCase):
    """SHEP-54: workers run their review as an interactive hc child people see, never headless; an
    unedited earlier worker or reviewer template gets today's words."""

    def test_the_words(self):
        sys.path.insert(0, BIN)
        from herdr_task import templates
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            worker = f.read()
        for words in (templates.WORKER_MD, worker):
            self.assertIn("--label herdr.role=reviewer", words)
            self.assertIn("herdr.task=$HERDR_BROWSER_TASK", words)
            self.assertIn("codex --no-daemon --sandbox read-only", words)
            self.assertIn("claude --permission-mode plan", words)
            self.assertIn("exactly as the Reviewer line gives it", words)
            self.assertIn("hc wait <address>", words)
            self.assertIn("hc kill <address>", words)
            self.assertIn(templates.HELPER_CLEANUP.strip(), words)
            self.assertNotIn("< /dev/null", words)
        self.assertIn(templates.WORKER_MD_BEFORE_SUBAGENTS, templates.OLD_WORKERS)
        self.assertIn(templates.WORKER_MD_BEFORE_COMMAND, templates.OLD_WORKERS)
        self.assertIn(templates.WORKER_MD_BEFORE_HELPER_IDS, templates.OLD_WORKERS)
        with open(os.path.join(ROOT, "templates", "reviewer.md")) as f:
            self.assertIn(templates.REVIEWER_MD.strip(), f.read())

    def test_an_unedited_old_reviewer_gets_todays(self):
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import templates
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "reviewer.md"), "w") as f:
            f.write(templates.TEMPLATE_HEADS["reviewer"] + templates.REVIEWER_MD_BEFORE_SUBAGENT)
        with mock.patch.object(templates, "TEMPLATES", d):
            self.assertEqual(templates.instructions("reviewer"), templates.REVIEWER_MD.strip())
            with open(os.path.join(d, "reviewer.md"), "w") as f:
                f.write(templates.TEMPLATE_HEADS["reviewer"] + "My own words.")
            self.assertEqual(templates.instructions("reviewer"), "My own words.")

    def test_the_reviewer_says_which_checks_its_sandbox_cant_run(self):
        """#840: herdr-app check hangs and doctor can't reach the service in Codex's read-only sandbox."""
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import templates
        with open(os.path.join(ROOT, "templates", "reviewer.md")) as f:
            words = f.read()
        for w in (words, templates.REVIEWER_MD):
            self.assertIn("`herdr-app check` hangs there", w)
            self.assertIn("Not run in my sandbox:", w)
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "reviewer.md"), "w") as f:
            f.write(templates.TEMPLATE_HEADS["reviewer"] + templates.REVIEWER_MD_BEFORE_SANDBOX)
        with mock.patch.object(templates, "TEMPLATES", d):
            self.assertEqual(templates.instructions("reviewer"), templates.REVIEWER_MD.strip())



class ReviewerLine(unittest.TestCase):
    """#745: the brief's Reviewer line gives the reviewer's whole command (Codex's on its own app
    server, --no-daemon), and a CLI the sign-in check says is signed out here never reviews: the
    task's own CLI does, and the line says how to bring the other back."""

    def setUp(self):
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import settings, takeover
        self.settings = settings
        d = tempfile.mkdtemp()
        self.checks = os.path.join(d, "cli-check.json")
        with open(os.path.join(d, "settings.json"), "w") as f:
            json.dump({"everywhere": {"tasks": {"review_rounds": 2}}}, f)
        for p in (mock.patch.object(settings, "SETTINGS", os.path.join(d, "settings.json")),
                  mock.patch.object(takeover, "CLI_CHECK", self.checks),
                  mock.patch.object(settings.shutil, "which", lambda name: f"/usr/bin/{name}")):
            p.start()
            self.addCleanup(p.stop)

    def line(self, codex):
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": codex}}}, f)
        t = {"id": 1, "title": "x", "mode": "worktree"}
        return next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")

    def test_codex_runs_on_its_own_server(self):
        r = self.line("ready")
        self.assertEqual(r["value"]["agent"], "codex")
        self.assertTrue(r["value"]["command"].startswith("codex --no-daemon --sandbox read-only --ask-for-approval never"))
        self.assertIn("(the other CLI); start it as `codex --no-daemon", r["text"])

    def test_signed_out_codex_never_reviews(self):
        r = self.line("signed-out")
        self.assertEqual(r["value"]["agent"], "claude")
        self.assertTrue(r["value"]["command"].startswith("claude --permission-mode plan"))
        self.assertIn("Codex isn't signed in here", r["text"])
        self.assertIn("`codex login`", r["text"])

    def test_an_unknown_check_keeps_codex(self):
        self.assertEqual(self.line(None)["value"]["agent"], "codex")

    def test_codex_asked_now_for_a_brief(self):
        """#947: an unreadable Codex auth file answers `codex login status` with an error, which the periodic check
        can't read (unknown), and the reviewer sat on Codex's sign-in screen. A brief asks Codex now: not signed in,
        the task's own CLI reviews and the line says what Codex said."""
        from unittest import mock
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": None}}}, f)
        t = {"id": 1, "title": "x", "mode": "worktree"}
        said = "Error: premature end of input at line 10 column 46"
        with mock.patch.object(self.settings, "codex_login_now", lambda: (False, said)):
            r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"], live=True) if x["label"] == "Reviewer")
            shown = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "claude")
        self.assertIn("Codex isn't signed in here", r["text"])
        self.assertIn(said, r["text"])
        self.assertEqual(shown["value"]["agent"], "codex", "show never runs Codex: only a brief asks it now")
        with mock.patch.object(self.settings, "codex_login_now", lambda: (True, "")):
            r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"], live=True) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "codex")

    def test_codex_login_now_reads_its_answer(self):
        """codex login status's own words: logged in, not logged in, or an error (also not signed in)."""
        from unittest import mock
        d = tempfile.mkdtemp()
        codex = os.path.join(d, "codex")
        for out, want in (("Logged in using ChatGPT", True), ("Not logged in", False),
                          ("Error: premature end of input at line 10 column 46", False)):
            with open(codex, "w") as f:
                f.write(f"#!/bin/sh\necho '{out}' >&2\nexit 1\n" if want is False else f"#!/bin/sh\necho '{out}'\n")
            os.chmod(codex, 0o755)
            with mock.patch.dict(os.environ, {"PATH": d + ":" + os.environ["PATH"]}), \
                    mock.patch.object(self.settings.shutil, "which", lambda name: codex):
                ok, said = self.settings.codex_login_now()
            self.assertEqual(ok, want, out)
            self.assertEqual(said, "" if want else out)

    def models_cache(self, *ids):
        from unittest import mock
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "models_cache.json"), "w") as f:
            json.dump({"models": [{"slug": i, "display_name": i} for i in ids]}, f)
        p = mock.patch.dict(os.environ, {"CODEX_HOME": d})
        p.start()
        self.addCleanup(p.stop)

    def test_a_model_codex_lacks_is_its_default(self):
        """#948: Codex refused gpt-6.1-sol on a ChatGPT account, every round. The brief gives Codex's own default
        instead, and says why."""
        self.models_cache("gpt-6-sol", "gpt-6-luna")
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": "ready"}}}, f)
        t = {"id": 1, "title": "x", "mode": "worktree", "reviewer": "codex", "reviewer_model": "gpt-6.1-sol"}
        r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "codex")
        self.assertIsNone(r["value"]["model"])
        self.assertNotIn("-m gpt-6.1-sol", r["value"]["command"])
        self.assertIn("Codex here doesn't offer gpt-6.1-sol", r["text"])
        t["reviewer_model"] = "gpt-6-sol"
        r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertIn("-m gpt-6-sol", r["value"]["command"])

    def test_a_model_codex_lacks_is_refused_when_set(self):
        """#948: caught when it is picked (add/edit --reviewer-model or --set reviewer.model), with what Codex offers."""
        from types import SimpleNamespace
        self.models_cache("gpt-6-sol", "gpt-6-luna")
        args = lambda **k: SimpleNamespace(**{"agent": None, "model": None, "effort": None, "reviewer": None,
                                              "reviewer_model": None, "reviewer_effort": None, "set": None, **k})
        with self.assertRaises(self.settings.Fail) as e:
            self.settings.set_opts({}, args(reviewer_model="gpt-6.1-sol"))
        self.assertIn("gpt-6-sol, gpt-6-luna", str(e.exception))
        with self.assertRaises(self.settings.Fail):
            self.settings.set_opts({}, args(set=["reviewer.model=gpt-6.1-sol"]))
        t = {}
        self.settings.set_opts(t, args(reviewer_model="gpt-6-sol"))
        self.assertEqual(t["reviewer_model"], "gpt-6-sol")
        # a Claude model, or a Claude reviewer, isn't Codex's to judge
        self.settings.set_opts({}, args(reviewer_model="opus"))
        self.settings.set_opts({}, args(reviewer="claude", reviewer_model="some-model"))

    def test_codex_skips_its_trust_and_hooks_screens(self):
        """#798, #753: a reviewer in a task's worktree never stops on "Trust this folder?" (its repo's
        root and the worktree trusted for this run, as a table: the path has dots) or "Hooks need review"."""
        import shlex
        d = os.path.realpath(tempfile.mkdtemp())
        main, wt = os.path.join(d, "re.po"), os.path.join(d, ".local", "wt")
        subprocess.run(["git", "init", "-q", main], check=True)
        subprocess.run(["git", "-C", main, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        subprocess.run(["git", "-C", main, "worktree", "add", "-q", wt, "-b", "t1"], check=True)
        cmd = shlex.split(self.settings.reviewer_command("codex", folder=wt))
        self.assertIn("--disable", cmd)
        self.assertEqual(cmd[cmd.index("--disable") + 1], "hooks")
        trust = cmd[cmd.index("-c") + 1]
        self.assertEqual(trust, "projects={%s={trust_level=\"trusted\"},%s={trust_level=\"trusted\"}}"
                         % (json.dumps(wt), json.dumps(main)))



class ReadOnlyStore(unittest.TestCase):
    """#841: in a read-only sandbox (a Codex reviewer's) show and list read the task list (write="try");
    a change is refused with a clear message, never a traceback."""

    def test_reads_without_a_writable_lock(self):
        import builtins
        import errno
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import store
        d = tempfile.mkdtemp()
        folder = os.path.join(d, "proj")
        os.makedirs(folder)
        loc = {"folder": folder, "kind": "folder", "name": "proj", "common": None}
        with mock.patch.object(store, "STORE", os.path.join(d, "tasks")):
            with store.Store(loc) as s:
                s.data["tasks"].append({"id": 1, "title": "x", "state": "running"})
                s.dirty = True
            real = builtins.open

            def ro(path, mode="r", *a, **k):
                if any(c in mode for c in "wax+"):
                    raise OSError(errno.EROFS, "Read-only file system", path)
                return real(path, mode, *a, **k)
            with mock.patch.object(store, "open", ro, create=True):
                for write in ("try", False):
                    with store.Store(loc, write=write) as s:
                        self.assertEqual([t["id"] for t in s.data["tasks"]], [1])
                        s.dirty = True  # what show learns is kept only where it can be
                with self.assertRaises(store.Fail) as e:
                    with store.Store(loc):
                        pass
                self.assertIn("read-only", str(e.exception))


class ReadOnlyAutopilot(unittest.TestCase):
    """#900: autopilot list and show read the autopilot state in a read-only sandbox (a Codex
    reviewer's) without a writable lock; a change is refused with a clear message, never a traceback."""

    def test_reads_without_a_writable_lock(self):
        import builtins
        import errno
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import autopilot, store
        d = tempfile.mkdtemp()
        stash = os.path.join(d, "tasks")
        os.makedirs(stash)
        state_file = os.path.join(stash, ".autopilot.json")
        with open(state_file, "w") as f:
            json.dump({"version": 2, "spaces": {"sp1": {"on": True}}}, f)
        real = builtins.open

        def ro(path, mode="r", *a, **k):
            if any(c in mode for c in "wax+"):
                raise OSError(errno.EROFS, "Read-only file system", path)
            return real(path, mode, *a, **k)
        with mock.patch.object(autopilot, "STORE", stash), mock.patch.object(autopilot, "STATE", state_file), \
                mock.patch.object(store, "STORE", stash), mock.patch.object(store, "open", ro, create=True), \
                mock.patch.object(autopilot, "open", ro, create=True):
            # No lock file yet (read-only, so it can't be made): a read still works.
            with autopilot.state(write=False) as st:
                self.assertTrue(st["spaces"]["sp1"]["on"])
            # With a lock file there, a read takes it shared.
            open(os.path.join(stash, ".autopilot.lock"), "w").close()
            with autopilot.state(write=False) as st:
                self.assertTrue(st["spaces"]["sp1"]["on"])
            with self.assertRaises(autopilot.Fail) as e:
                with autopilot.state(write=True):
                    pass
            self.assertIn("read-only", str(e.exception))


class PrLooks(unittest.TestCase):
    """A Ready task's pull request as the tick sees it. A fake gh (what HERDR_TASK_GH points herdr-task at:
    github.GH here, its store a throwaway) answers each look (gh_script())."""

    def gh_script(self):
        return ("#!/usr/bin/env python3\nimport json, sys\n"
                f"open({self.gh_log!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "if sys.argv[1:3] == ['pr', 'view']:\n"
                f"    print(open({os.path.join(self.dir, 'view.json')!r}).read())\n"
                "elif sys.argv[1] == 'api':\n    print('[]')\n")

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.agents as agents
        import herdr_task.commands as commands
        import herdr_task.ghnews as ghnews
        import herdr_task.github as github
        import herdr_task.news as news
        import herdr_task.tick as tick
        self.agents, self.commands, self.ghnews, self.news, self.tick = agents, commands, ghnews, news, tick
        self.dir = tempfile.mkdtemp()
        self.gh_log = os.path.join(self.dir, "gh.log")
        gh = os.path.join(self.dir, "gh")
        with open(gh, "w") as f:
            f.write(self.gh_script())
        os.chmod(gh, 0o755)
        self.clock = [50_000_000]
        self.live = [{"address": "t1", "agent": "claude", "status": {"state": "idle"}, "turn": 6, "status_ms": 1,
                      "labels": {"herdr.role": "worker"}}]
        self.sent = []
        self.store = Store([])
        for mod, name, value in ((github, "GH", gh), (github, "STORE", self.dir),
                                 (tick, "now", lambda: self.clock[0]), (agents, "now", lambda: self.clock[0]),
                                 (github, "now", lambda: self.clock[0]), (ghnews, "now", lambda: self.clock[0]),
                                 (commands, "now", lambda: self.clock[0]),
                                 (commands, "live_agents", lambda key: self.live), (commands, "detail", lambda k: k),
                                 (tick, "live_agents", lambda key: self.live), (tick, "detail", lambda k: k),
                                 (ghnews, "news_send", lambda to, text: self.sent.append((to, text)) or True)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def said_ready(self, **more):
        """A task its agent just said ready for: its pull request opened (as finalize leaves it)."""
        t = {"id": 9, "title": "Login", "state": "running", "space": "sp1", "agents": [], "mode": "worktree",
             "worktree": self.dir, "branch": "b", "set": {"merge": "ask"}, **more}
        self.store.data["tasks"] = [t]
        opened = {"number": 41, "url": "https://github.com/o/r/pull/41", "repo": "o/r"}
        with unittest.mock.patch.object(self.commands, "github", lambda s: "o/r"), \
                unittest.mock.patch.object(self.commands, "pr_open", lambda s, t, repo, summary=None, **kw: t.setdefault("pr", dict(opened))):
            msg = self.commands.finalize(self.store, t)
        self.assertIn("shows Working until its checks pass", msg)
        return t

    def github_says(self, mergeable="MERGEABLE", checks=()):
        with open(os.path.join(self.dir, "view.json"), "w") as f:
            json.dump({"state": "OPEN", "mergeable": mergeable, "headRefOid": "abc", "statusCheckRollup": list(checks)}, f)

    def look(self, t, after=60_000):
        """A tick's look at the task, after this long; (status, needs, why) and the news event then."""
        self.clock[0] += after
        t["pr"]["checked"] = 0
        self.tick.facts(self.store, t, {"attention": []})
        v = {**dict(zip(("status", "needs", "why"), self.agents.task_status(t, self.live))), "own_work": False}
        with unittest.mock.patch.object(self.news, "view", lambda s, t, live=None: v):
            event = self.news.news_state(self.store, t, self.live)[1]
        return v["status"], v["why"], event



class ChecksBeforeReady(PrLooks):
    """SHEP-175: a task said ready in a GitHub repo is Working (never Ready nor Needs you, no ready
    news) until its pull request's checks are done and GitHub knows it can merge."""

    RUNNING = {"name": "check", "status": "IN_PROGRESS", "conclusion": ""}
    PASSED = {"name": "check", "status": "COMPLETED", "conclusion": "SUCCESS"}
    FAILED = {"name": "check", "status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": ""}

    def test_working_while_checks_run_then_ready(self):
        t = self.said_ready()
        self.assertEqual(self.agents.task_status(t, self.live), ("working", None, "Checks running"))
        self.github_says(checks=[self.RUNNING])
        self.assertEqual(self.look(t), ("working", "Checks running", None))
        self.github_says(checks=[self.PASSED])
        self.assertEqual(self.look(t), ("ready", None, "ready"))
        with open(self.gh_log) as f:
            self.assertTrue(any(a[:2] == ["pr", "view"] for a in map(json.loads, f)))

    def test_github_still_working_out_mergeable_is_working(self):
        t = self.said_ready()
        self.github_says(mergeable="UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t), ("working", "Waiting for GitHub", None))

    def test_a_failing_check_goes_back_to_its_agent_never_ready_first(self):
        t = self.said_ready()
        self.github_says(checks=[self.FAILED])
        self.assertEqual(self.look(t, after=1000), ("working", "Back to its agent to fix", None))
        self.assertEqual(t["attention"], "Checks failing: check.")
        # handed to its resting agent at once (pr_news, pr_deliver): it is on it, still Working past the grace
        self.tick.pr_deliver(self.store, t, {})
        self.assertEqual(self.sent[-1][0], "t1")
        self.assertIn('Check \\"check\\" failed', json.dumps(self.sent[-1][1]))
        self.clock[0] += 30_000
        self.assertEqual(self.agents.task_status(t, self.live)[0], "working")
        # it never fixes it and stays quiet: Needs you, as only the person can act now
        self.clock[0] += 10 * 60_000
        self.assertEqual(self.agents.task_status(t, self.live), ("needs", "attention", "Checks failing: check."))

    def test_a_conflict_goes_back_to_its_agent(self):
        t = self.said_ready(base="main")
        self.github_says(mergeable="CONFLICTING", checks=[self.PASSED])
        self.assertEqual(self.look(t, after=1000), ("working", "Back to its agent to fix", None))
        self.tick.pr_deliver(self.store, t, {})
        self.assertIn("It conflicts with main: rebase onto main", self.sent[-1][1])
        self.assertEqual(self.agents.task_status(t, self.live)[0], "working")

    def test_no_checks_is_ready_once_github_had_time_to_start_them(self):
        t = self.said_ready()
        self.github_says(checks=[])
        self.assertEqual(self.look(t, after=5000), ("working", "Checks running", None))
        self.assertEqual(self.look(t, after=30_000), ("ready", None, "ready"))

    def test_merging_by_itself_is_working_then_done(self):
        t = self.said_ready()
        t["auto_merge"] = "checks"
        self.assertEqual(self.agents.task_status(t, self.live), ("working", None, "Merges once its checks pass"))
        t["merge_requested"] = 1
        self.assertEqual(self.agents.task_status(t, self.live), ("working", None, "Merging"))


class MergeableUnknownFlap(PrLooks):
    """SHEP-8: GitHub says mergeable UNKNOWN for a while each time the base branch moves. In a busy repo a tick often
    reads it then: a Ready task flipped to Working ("Waiting for GitHub") and back, with news each time, nothing about
    its pull request changed. A brief UNKNOWN at a head GitHub said MERGEABLE keeps it Ready; a real change still
    moves it."""

    RUNNING, PASSED, FAILED = ChecksBeforeReady.RUNNING, ChecksBeforeReady.PASSED, ChecksBeforeReady.FAILED
    READY, LOOKS = ("ready", None, "ready"), ("working", "Waiting for GitHub", None)

    def github_says(self, mergeable="MERGEABLE", checks=(), head="abc"):
        with open(os.path.join(self.dir, "view.json"), "w") as f:
            json.dump({"state": "OPEN", "mergeable": mergeable, "headRefOid": head, "statusCheckRollup": list(checks)}, f)

    def ready_at_a_mergeable_head(self):
        t = self.said_ready()
        self.github_says(checks=[self.PASSED])
        self.assertEqual(self.look(t), self.READY)
        return t

    def test_base_moving_again_and_again_never_flips_it(self):
        t = self.ready_at_a_mergeable_head()
        looks = []
        for _ in range(6):  # hours of merges on its base: each tick may land in GitHub's recompute
            self.github_says("UNKNOWN", checks=[self.PASSED])
            looks.append(self.look(t))
            self.github_says(checks=[self.PASSED])
            looks.append(self.look(t))
        self.assertEqual(looks, [self.READY] * 12)  # one status the whole time: no working-again nor ready news
        self.assertNotIn("wait", t["pr"])

    def test_unknown_that_lasts_is_waiting_for_github_then_ready(self):
        t = self.ready_at_a_mergeable_head()
        self.github_says("UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t), self.READY)
        self.assertEqual(self.look(t, after=3 * 60_000), self.READY)
        self.assertEqual(self.look(t, after=3 * 60_000), self.LOOKS)
        self.github_says(checks=[self.PASSED])
        self.assertEqual(self.look(t), self.READY)

    def test_unknown_again_after_mergeable_starts_its_clock_over(self):
        t = self.ready_at_a_mergeable_head()
        self.github_says("UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t, after=4 * 60_000), self.READY)
        self.github_says(checks=[self.PASSED])
        self.assertEqual(self.look(t), self.READY)
        self.github_says("UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t, after=4 * 60_000), self.READY)
        self.assertEqual(self.look(t, after=60_000), self.READY)

    def test_a_conflict_still_goes_back_to_its_agent(self):
        t = self.ready_at_a_mergeable_head()
        self.github_says("CONFLICTING", checks=[self.PASSED])
        self.assertEqual(self.look(t), ("working", "Back to its agent to fix", None))
        self.assertEqual(t["attention"], "It conflicts with the base branch.")
        # after a conflict, GitHub's UNKNOWN at the same head is no longer known to be fine
        self.github_says("UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t), self.LOOKS)

    def test_a_failing_check_still_goes_back_to_its_agent(self):
        t = self.ready_at_a_mergeable_head()
        self.github_says("UNKNOWN", checks=[self.FAILED])
        self.assertEqual(self.look(t), ("working", "Back to its agent to fix", None))
        self.assertEqual(t["attention"], "Checks failing: check.")

    def test_a_new_commit_with_running_checks_still_moves_it(self):
        t = self.ready_at_a_mergeable_head()
        self.github_says("UNKNOWN", checks=[self.RUNNING], head="def")
        self.assertEqual(self.look(t), ("working", "Checks running", None))
        # its checks passed, GitHub still working it out at this new head: never seen MERGEABLE there
        self.github_says("UNKNOWN", checks=[self.PASSED], head="def")
        self.assertEqual(self.look(t), self.LOOKS)
        self.github_says(checks=[self.PASSED], head="def")
        self.assertEqual(self.look(t), self.READY)

    def test_never_seen_mergeable_at_its_head_waits_for_github_as_before(self):
        t = self.said_ready()
        self.github_says("UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t), self.LOOKS)
        self.assertEqual(self.look(t), self.LOOKS)
        self.github_says(checks=[self.PASSED])
        self.assertEqual(self.look(t), self.READY)


class ChecksUnreadable(PrLooks):
    """SHEP-179: a GitHub token that reads the pull request but not its checks (the exe.dev GitHub integration's):
    gh pr view with statusCheckRollup fails with GitHub's own GraphQL error, and the REST check runs with a 403. The
    task is never stuck Working on checks nobody can see, and Accept merges (GitHub refuses what its checks block)."""

    ERR = ("GraphQL: Resource not accessible by personal access token (repository.pullRequest.statusCheckRollup.nodes.0"
           ".commit.statusCheckRollup.contexts.nodes.0), Resource not accessible by personal access token "
           "(repository.pullRequest.statusCheckRollup.nodes.0.commit.statusCheckRollup.contexts.nodes.1)")
    DENIED = ('{"message":"Resource not accessible by personal access token","status":"403"}'
              "gh: Resource not accessible by personal access token (HTTP 403)")

    def gh_script(self):
        d = self.dir
        return ("#!/usr/bin/env python3\nimport json, os, sys\n"
                f"a = sys.argv[1:]\nopen({self.gh_log!r}, 'a').write(json.dumps(a) + '\\n')\n"
                f"def file(n):\n    p = os.path.join({d!r}, n)\n    return open(p).read() if os.path.exists(p) else None\n"
                "if a[:2] == ['pr', 'view'] and 'statusCheckRollup' in a[-1]:\n"
                f"    sys.stderr.write({self.ERR!r}); sys.exit(1)\n"
                "elif a[:2] == ['pr', 'view']:\n    print(file('view.json'))\n"
                "elif a[:2] == ['pr', 'merge']:\n"
                f"    open(os.path.join({d!r}, 'view.json'), 'w').write(json.dumps({{'state': 'MERGED', 'mergeCommit': {{'oid': 'f00'}}}}))\n"
                "elif a[0] == 'api' and a[1].endswith('/status'):\n"
                "    print(file('status.json') or json.dumps({'state': 'pending', 'statuses': []}))\n"
                "elif a[0] == 'api' and '/check-runs' in a[1] and file('runs.json'):\n    print(file('runs.json'))\n"
                "elif a[0] == 'api':\n"
                f"    print({self.DENIED!r}); sys.stderr.write('gh: Resource not accessible by personal access token (HTTP 403)'); sys.exit(1)\n")

    def github_says(self, merge_state="CLEAN", mergeable="MERGEABLE", runs=None):
        with open(os.path.join(self.dir, "view.json"), "w") as f:
            json.dump({"state": "OPEN", "mergeable": mergeable, "headRefOid": "abc", "mergeStateStatus": merge_state,
                       "reviewDecision": ""}, f)
        if runs is not None:
            with open(os.path.join(self.dir, "runs.json"), "w") as f:
                json.dump({"check_runs": runs}, f)

    def test_the_view_reads_the_rest_and_says_checks_are_unknown(self):
        import herdr_task.github as github
        self.github_says()
        v = github.pr_view({"pr": {"number": 7, "repo": "o/r"}})
        self.assertEqual((v["state"], v["mergeable"], v["statusCheckRollup"], v["checks_unknown"]), ("OPEN", "MERGEABLE", [], True))
        with open(self.gh_log) as f:
            calls = [json.loads(x) for x in f]
        self.assertIn(["api", "repos/o/r/commits/abc/check-runs?per_page=100"], calls)

    def test_ready_with_a_note_when_github_says_clean(self):
        t = self.said_ready()
        self.github_says("CLEAN")
        self.assertEqual(self.look(t, after=5000)[:2], ("working", "Checks running"))  # GitHub may not have started them
        self.assertEqual(self.look(t, after=30_000), ("ready", None, "ready"))
        self.assertTrue(t["pr"]["checks_unknown"])
        self.assertEqual(self.store.data["github_checks"]["repo"], "o/r")
        import herdr_task.proof as proof
        self.assertEqual(proof.checks_of(t), {"state": "unknown", "text": "Can't read GitHub checks here: check them on GitHub."})

    def test_blocked_waits_a_while_then_is_ready_anyway(self):
        t = self.said_ready()
        self.github_says("BLOCKED")
        self.assertEqual(self.look(t, after=60_000)[:2], ("working", "Checks running"))
        self.assertEqual(self.look(t, after=10 * 60_000)[:2], ("working", "Checks running"))
        self.assertEqual(self.look(t, after=10 * 60_000), ("ready", None, "ready"))

    def test_rest_check_runs_still_count_when_graphql_refuses(self):
        t = self.said_ready()
        self.github_says("BLOCKED", runs=[{"name": "test", "status": "in_progress", "conclusion": None}])
        self.assertEqual(self.look(t)[:2], ("working", "Checks running"))
        self.github_says("CLEAN", runs=[{"name": "test", "status": "completed", "conclusion": "success"}])
        self.assertEqual(self.look(t), ("ready", None, "ready"))
        self.assertNotIn("checks_unknown", t["pr"])  # REST read them all: known
        self.assertNotIn("github_checks", self.store.data)
        self.github_says("BLOCKED", runs=[{"name": "test", "status": "completed", "conclusion": "failure"}])
        self.assertEqual(self.look(t, after=1000)[:2], ("working", "Back to its agent to fix"))
        self.assertEqual(t["attention"], "Checks failing: test.")

    def test_accept_merges_without_check_access(self):
        t = self.said_ready()
        t["state"], t["ready_at"] = "ready", 1  # past the moment GitHub gets to start checks (#1044)
        self.github_says("CLEAN")
        for name in ("watch_main", "update_main"):
            p = unittest.mock.patch.object(self.commands, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)
        p = unittest.mock.patch.object(self.commands, "finish", lambda s, t, even_if_busy=False: t.update(state="done"))
        p.start()
        self.addCleanup(p.stop)
        self.assertIsNone(self.commands.merge_now(self.store, t))
        self.assertEqual((t["state"], t.get("merged")), ("done", True))
        with open(self.gh_log) as f:
            self.assertTrue(any(a[:2] == ["pr", "merge"] for a in map(json.loads, f)))

    def test_a_network_blip_is_not_taken_for_a_permission(self):
        import herdr_task.github as github
        self.assertFalse(github.denied("error connecting to api.github.com"))
        self.assertTrue(github.denied(self.ERR))
        self.assertTrue(github.denied(self.DENIED))


class Store:
    """Enough of herdr_task.store.Store for the commands, in memory."""
    def __init__(self, tasks):
        self.data, self.loc, self.dirty, self.write = {"tasks": tasks}, {"folder": "/f", "kind": "repo", "name": "f"}, False, True
        self.prefix, self.slug = "SHEP", "f"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def find(self, ref):
        return next(t for t in self.data["tasks"] if t["id"] == int(str(ref).split("-")[-1]))

    def ref(self, t):
        return f"SHEP-{t['id']}"

    def key(self, t):
        return f"f#{t['id']}"


class Scheduled(unittest.TestCase):
    """APP-38: a task that starts by itself at a time (--at "fri 8:15", --in 6h). A real task list on
    disk in a throwaway store and a throwaway git repo; only starting an agent, hc and the clock are faked."""

    def setUp(self):
        import argparse
        import contextlib
        import io
        import shutil
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        import herdr_task.queues as queues
        import herdr_task.settings as settings
        import herdr_task.store as store
        import herdr_task.tick as tick
        from herdr_task.base import Fail
        self.commands, self.tick, self.store_mod, self.Fail = commands, tick, store, Fail
        self.argparse, self.io, self.redirect = argparse, io, contextlib.redirect_stdout
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "app")
        os.makedirs(self.folder)
        subprocess.run(["git", "init", "-q", "-b", "main", self.folder], check=True)
        subprocess.run(["git", "-C", self.folder, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q",
                        "--allow-empty", "-m", "base"], check=True)
        self.started, self.clock = [], None

        def begin(s, t, argv, space, parent=None):
            t["state"], t["started"] = "running", 1
            for k in ("queue", "queued_at", "held", "scheduled_for"):
                t.pop(k, None)
            s.dirty = True
            self.started.append((s.ref(t), argv, space, parent))
            return {"address": "t9", "agent": "claude"}

        later = lambda: self.clock if self.clock is not None else int(__import__("time").time() * 1000)
        patches = [mock.patch.object(store, "STORE", os.path.join(self.tmp, "tasks")),
                   mock.patch.object(settings, "SETTINGS", os.path.join(self.tmp, "settings.json")),
                   mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}),
                   mock.patch.object(commands, "begin", begin), mock.patch.object(tick, "begin", begin),
                   mock.patch.object(commands, "ensure_scheduler", lambda quiet=False: {}),
                   mock.patch.object(commands, "default_space", lambda: "sp1"),
                   mock.patch.object(commands, "caller_space", lambda: None),
                   mock.patch.object(commands, "worker_argv", lambda s, t, space, key=None: ["claude"]),
                   mock.patch.object(tick, "worker_argv", lambda s, t, space, key=None: ["claude"]),
                   mock.patch.object(commands, "live_agents", lambda key: []),
                   mock.patch.object(queues, "live_agents", lambda key: []),
                   mock.patch.object(queues, "machine_hold", lambda: None),
                   mock.patch.object(tick, "machine_hold", lambda: None),
                   mock.patch.object(tick, "now", later)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, fn, **kw):
        base = dict(folder=self.folder, json=True, id=None, title=None, prompt=None, prompt_file=None, here=False,
                    worktree=False, after=None, space=None, at=None, in_=None, agent=None, model=None, effort=None,
                    argv=None, parent=None, now=False, base=None, start_notes=None, finish_notes=None, set=None)
        args = self.argparse.Namespace(**{**base, **kw})
        out = self.io.StringIO()
        with self.redirect(out):
            fn(args)
        return json.loads(out.getvalue())

    def add(self, title, **kw):
        return self.run_cmd(self.commands.cmd_add, title=title, **kw)

    def tick_at(self, ms):
        """One tick at that moment, the list read fresh from disk (as after a restart)."""
        self.clock = ms
        report = {"started": [], "done": [], "attention": [], "fired": []}
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            self.tick.tick_store(s, report)
        return [x["ref"] for x in report["started"]]

    def task(self, n):
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            return dict(s.find(n))

    def test_parsing_absolute_relative_and_refused(self):
        import datetime
        from herdr_task.when import parse_at, parse_in, when_from
        thu = int(datetime.datetime(2026, 11, 5, 10, 0).timestamp() * 1000)  # a Thursday, 10:00
        at = lambda words: datetime.datetime.fromtimestamp(parse_at(words, thu) / 1000).strftime("%a %Y-%m-%d %H:%M")
        self.assertEqual(at("2026-11-06 09:00"), "Fri 2026-11-06 09:00")
        self.assertEqual(at("tomorrow 9:00"), "Fri 2026-11-06 09:00")
        self.assertEqual(at("fri 8:15"), "Fri 2026-11-06 08:15")
        self.assertEqual(at("thu 9:00"), "Thu 2026-11-12 09:00")  # passed today: next week's
        self.assertEqual(at("today 18:00"), "Thu 2026-11-05 18:00")
        self.assertEqual(at("9:00"), "Fri 2026-11-06 09:00")  # a bare time: the next one
        self.assertEqual(at("next friday at 5:30 pm"), "Fri 2026-11-06 17:30")
        self.assertEqual([parse_in(x) // 60000 for x in ("6h", "90m", "2 days", "6 hours", "1h 30m", "in 6 hours")],
                         [360, 90, 2880, 360, 90, 360])
        for words in ("soon", "tomorrow", "blah 9:00", "25:00", "2026-02-30 9:00", "2026-11-06"):
            with self.assertRaises(self.Fail, msg=words) as e:
                parse_at(words, thu)
            self.assertRegex(str(e.exception), r"tomorrow 9:00|No such date|2026-11-06 09:00")
        for words in ("6", "soon", "6 parsecs", ""):
            with self.assertRaises(self.Fail, msg=words) as e:
                parse_in(words)
            self.assertTrue("6h" in str(e.exception) or "how long" in str(e.exception), str(e.exception))
        with self.assertRaises(self.Fail):
            when_from("2020-01-01 09:00", None)  # passed
        self.assertEqual(when_from("in 6 hours", None, thu), thu + 6 * 3600000)  # a span where a time goes: from now
        with self.assertRaises(self.Fail) as e:
            when_from("whenever", None, thu)
        self.assertIn('"tomorrow 9:00"', str(e.exception))
        with self.assertRaises(self.Fail):
            self.add("Both", at="18:00", in_="6h")  # one or the other (argparse refuses it too)

    def test_automations_once_takes_the_same_words(self):
        import datetime
        from herdr_task.automations import parse_every
        r = parse_every("once tomorrow 9:00")
        tomorrow = datetime.date.today() + datetime.timedelta(days=1)
        self.assertEqual(r, {"text": "once tomorrow 9:00", "kind": "once", "at": f"{tomorrow:%Y-%m-%d} 09:00"})
        self.assertEqual(parse_every("once 2026-11-05 9:00")["at"], "2026-11-05 09:00")
        with self.assertRaises(self.Fail):
            parse_every("once whenever")

    def test_it_starts_on_time_not_before(self):
        import time
        v = self.add("Nightly cleanup", in_="6h")
        self.assertEqual(v["status"], "scheduled")
        self.assertEqual(v["status_text"], "Scheduled")
        self.assertRegex(v["why"], r"^Starts (Today|Tomorrow) \d+:\d\d \(in (5h \d+m|6h)\)$")
        due = v["scheduled_for"]
        self.assertAlmostEqual(due, time.time() * 1000 + 6 * 3600000, delta=5000)
        self.assertEqual(self.tick_at(due - 60000), [])
        self.assertEqual(self.task(1)["state"], "scheduled")
        self.assertEqual(self.tick_at(due + 1000), ["APP-1"])
        self.assertEqual(self.started, [("APP-1", ["claude"], "sp1", None)])  # the space it was added in
        t = self.task(1)
        self.assertEqual(t["state"], "running")
        self.assertNotIn("scheduled_for", t)
        self.assertEqual(self.tick_at(due + 20000), [])  # once

    def test_a_time_passed_while_the_machine_was_off_starts_once(self):
        v = self.add("Report", at="2099-01-01 09:00")
        self.assertEqual(v["status"], "scheduled")
        # The machine was off on the day: the first tick after (a fresh read of the list) starts it.
        a_day_late = v["scheduled_for"] + 86400000
        self.assertEqual(self.tick_at(a_day_late), ["APP-1"])
        self.assertEqual(self.tick_at(a_day_late + 15000), [])
        self.assertEqual(len(self.started), 1)

    def test_no_room_then_it_queues(self):
        from unittest import mock
        import herdr_task.queues as queues
        self.add("Busy one")
        self.run_cmd(self.commands.cmd_start, id="1", now=True)
        v = self.add("Later", in_="1h")
        with mock.patch.object(self.store_mod.Store, "max_running", lambda s: 1), \
                mock.patch.object(queues, "working", lambda s, t: t["state"] == "running"):
            self.assertEqual(self.tick_at(v["scheduled_for"] + 1000), [])
            self.assertEqual(self.task(2)["state"], "queued")

    def test_after_and_a_time_start_when_both_hold(self):
        self.add("First")
        v = self.add("Second", in_="1h", after="1")
        due = v["scheduled_for"]
        self.assertEqual(v["status"], "scheduled")
        self.assertEqual(self.tick_at(due + 1000), [])  # its time came, SHEP-1 isn't done
        self.assertEqual(self.task(2)["state"], "queued")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["state"] = "done"
            s.dirty = True
        self.assertEqual(self.tick_at(due + 20000), ["APP-2"])
        # the other way round: done first, then its time
        self.add("Third")
        v = self.add("Fourth", in_="2h", after="3")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(3)["state"] = "done"
            s.dirty = True
        self.assertEqual(self.tick_at(v["scheduled_for"] - 60000), [])
        self.assertEqual(self.tick_at(v["scheduled_for"] + 1000), ["APP-4"])

    def test_start_at_now_reschedule_and_unschedule(self):
        self.add("Deploy")
        v = self.run_cmd(self.commands.cmd_start, id="1", at="2099-01-01 09:00", agent=None)
        self.assertEqual((v["status"], v["queue"]["space"]), ("scheduled", "sp1"))
        v = self.run_cmd(self.commands.cmd_edit, id="1", in_="3h")
        self.assertEqual(v["status"], "scheduled")
        self.assertEqual(v["queue"]["argv"], ["claude"])  # what start would use, kept
        v = self.run_cmd(self.commands.cmd_edit, id="1", at="")
        self.assertEqual(v["status"], "todo")
        self.assertNotIn("scheduled_for", v)
        self.run_cmd(self.commands.cmd_edit, id="1", at="tomorrow 9:00")
        self.assertEqual(self.task(1)["state"], "scheduled")
        v = self.run_cmd(self.commands.cmd_start, id="1", now=True)
        self.assertEqual(v["state"], "running")
        self.assertEqual([x[0] for x in self.started], ["APP-1"])
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_edit, id="1", in_="1h")  # started: too late
        with self.assertRaises(self.Fail):
            self.add("Typo", at="fry 9:00")


class FastOffIsSaid(unittest.TestCase):
    """SHEP-41: a worker with Fast off runs standard even when config.toml sets service_tier."""

    def test_codex_fast_on_and_off(self):
        sys.path.insert(0, BIN)
        from herdr_task.settings import argv_for
        off = argv_for({"agent": "codex", "model": "gpt-x", "fast": False})
        self.assertIn('service_tier="default"', off)
        self.assertNotIn('service_tier="fast"', off)
        self.assertIn('service_tier="fast"', argv_for({"agent": "codex", "fast": True}))
        self.assertIn('{"fastMode": false}', argv_for({"agent": "claude", "fast": False}))


class AcceptCardArtifacts(unittest.TestCase):
    """SHEP-96: the Accept card links the task's other artifacts (a research report) beside its proof."""

    def test_its_other_artifacts_since_it_started(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.proof as proof
        arts = [{"id": "report-0003", "title": "SHEP-1: Three options", "task": "SHEP-1", "at": 300},
                {"id": "proof-0002", "title": "SHEP-1: Reactions · Proof", "task": "SHEP-1", "at": 200, "files": ["recipe.json"]},
                {"id": "other-0004", "title": "SHEP-2: Elsewhere", "task": "SHEP-2", "at": 400},
                {"id": "old-0001", "title": "SHEP-1: Before it started", "task": "SHEP-1", "at": 50}]
        s = Store([{"id": 1, "title": "Reactions", "state": "ready", "started": 100, "agents": []}])
        t = s.data["tasks"][0]
        with mock.patch.object(proof, "artifacts_of", lambda folder: arts):
            self.assertEqual(proof.task_artifacts(s, t, {"id": "proof-0002"}), [{"id": "report-0003", "title": "SHEP-1: Three options"}])
            self.assertEqual([a["id"] for a in proof.task_artifacts(s, t)], ["report-0003", "proof-0002"])


class ReviewerFlags(unittest.TestCase):
    """#803: add/edit's --reviewer-model and --reviewer-effort set the task's reviewer, as --set does."""

    def test_the_flags_set_the_reviewer(self):
        import argparse
        sys.path.insert(0, BIN)
        from herdr_task.settings import set_opts
        t = {}
        set_opts(t, argparse.Namespace(reviewer="codex", reviewer_model="gpt-5", reviewer_effort="xhigh"))
        self.assertEqual((t["reviewer"], t["reviewer_model"], t["reviewer_effort"]), ("codex", "gpt-5", "xhigh"))
        set_opts(t, argparse.Namespace(set=["reviewer-effort=high", "reviewer_model=default"]))
        self.assertEqual(t["reviewer_effort"], "high")
        self.assertNotIn("reviewer_model", t)


class MachineHoldFollowsSettings(unittest.TestCase):
    """#768: limits a tick kept in machine-hold.json (--machine/--hold) never shadow Settings >
    Machines saved after them; a newer --hold wins again. Throwaway files; nothing is sampled."""

    def setUp(self):
        import shutil
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.machine as machine
        import herdr_task.queues as queues
        import herdr_task.settings as settings
        self.queues, self.tmp = queues, tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.settings = os.path.join(self.tmp, "shepherdr.json")
        busy = {"memory": 40, "load": 0.1, "cores": 4, "cpu": 3, "disk": 96}
        for mod, name, value in ((settings, "SETTINGS", self.settings), (queues, "HOLD_FILE", os.path.join(self.tmp, "machine-hold.json")),
                                 (machine, "sample", lambda: busy), (queues, "_hold", {})):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def hold(self):
        self.queues._hold.clear()
        return self.queues.machine_hold()

    def save_settings(self, disk, at):
        with open(self.settings, "w") as f:
            json.dump({"machines": {"vm-demo": {"machine": {"start_disk": disk}}}}, f)
        os.utime(self.settings, (at, at))

    def test_settings_saved_after_the_hold_win(self):
        self.queues.set_hold("vm-demo", {"start_load": 1.0, "start_memory": 80, "start_disk": 90})
        os.utime(self.queues.HOLD_FILE, (1000, 1000))
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")
        self.save_settings(100, 2000)  # raised in Settings > Machines
        self.assertIsNone(self.hold())
        self.queues.set_hold("vm-demo", {"start_load": 1.0, "start_memory": 80, "start_disk": 90})  # a newer tick's
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")

    def test_no_settings_file_keeps_the_hold(self):
        self.queues.set_hold("vm-demo", {"start_disk": 90})
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")


class MacMemoryIsWhatMacOSCallsFree(unittest.TestCase):
    """SHEP-199 / GitHub #922: on a Mac the memory hold reads macOS's own free share
    (kern.memorystatus_level, the figure memory_pressure prints), not a sum of vm_stat pages that
    leaves out the cache macOS counts as free. Only sysctl and vm_stat are faked; the numbers are
    the report's: vm_stat's sum says 81% used, macOS says 39% free (61% used)."""

    TOTAL = 16 * 2 ** 30  # 16 GB, 16 KB pages: 1048576 pages
    VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                 40000.
Pages active:                              300000.
Pages inactive:                            120000.
Pages speculative:                           9000.
Pages throttled:                                0.
Pages wired down:                          150000.
Pages purgeable:                            30000.
File-backed pages:                          90000.
Anonymous pages:                           250000.
Pages stored in compressor:                 80000.
Pages occupied by compressor:               40000.
"""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.machine as machine
        self.machine = machine
        self.sysctl_level = "39\n"
        fake = {"sysctl -n hw.memsize": "%d\n" % self.TOTAL, "vm_stat": self.VM_STAT}

        def run(argv, timeout=10):
            key = " ".join(argv)
            if key == "sysctl -n kern.memorystatus_level":
                return self.sysctl_level
            return fake.get(key, "")
        for name, value in (("MAC", True), ("_run", run)):
            p = mock.patch.object(machine, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_uses_the_free_share_macos_reports(self):
        total, used = self.machine._memory()
        self.assertEqual(total, self.TOTAL)
        self.assertEqual(round(used * 100 / total), 61)  # 100 - 39, not vm_stat's 81
        self.assertEqual(self.machine.sample()["memory"], 61)

    def test_without_the_sysctl_counts_vm_stat_pages(self):
        self.sysctl_level = ""
        total, used = self.machine._memory()
        # free + inactive + speculative + purgeable = 199000 of 1048576 pages: 81% used
        self.assertEqual(round(used * 100 / total), 81)


class ReviewedNamesItsCommit(unittest.TestCase):
    """#797: `reviewed --commit <sha>` records a round on the commit it reviewed, fixes committed
    since; only a commit on the task's branch. A throwaway git repo; hc and gh are never run."""

    def setUp(self):
        import argparse
        import shutil
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        self.commands, self.argparse = commands, argparse
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        main, self.wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(main, "config", k, v)
        self.git(main, "commit", "-q", "--allow-empty", "-m", "base")
        self.git(main, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        self.other = self.git(main, "rev-parse", "HEAD")
        self.git(main, "worktree", "add", "-q", "-b", "task/1", self.wt, "HEAD~1")
        self.store = Store([{"id": 1, "title": "Reactions", "state": "running", "mode": "worktree", "worktree": self.wt,
                             "branch": "task/1", "base": "main", "start": self.git(self.wt, "rev-parse", "HEAD"), "agents": [],
                             "review_gate": True}])
        self.store.loc["folder"] = main
        self.task = self.store.data["tasks"][0]
        for name, value in (("open_store", lambda args, write=True: self.store), ("view", lambda s, t, live=None: dict(t)),
                            ("say", lambda *a: None), ("review_limits", lambda *a: (True, 3))):
            p = mock.patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, words):
        self.git(self.wt, "commit", "-q", "--allow-empty", "-m", words)
        return self.git(self.wt, "rev-parse", "HEAD")

    def reviewed(self, commit=None):
        self.commands.cmd_reviewed(self.argparse.Namespace(id="SHEP-1", json=True, folder=None, report="one major, fixed",
                                                           commit=commit))
        return self.task["reviews"][-1]["head"]

    def test_a_round_on_the_commit_it_reviewed(self):
        a = self.commit("reactions on the left")
        b = self.commit("the round's fixes")
        self.assertEqual(self.reviewed(a[:9]), a)
        self.task["head"] = b
        refusal = self.commands.review_refusal(self.store, self.task, self.wt)
        self.assertIn(f"your final commit {b[:7]} (rounds are recorded on {a[:7]})", refusal)
        self.assertEqual(self.reviewed(), b)  # by default HEAD, as before
        self.assertIsNone(self.commands.review_refusal(self.store, self.task, self.wt))

    def test_uncommitted_fixes_still_record_the_named_commit(self):
        a = self.commit("reactions on the left")
        with open(os.path.join(self.wt, "fix.txt"), "w") as f:
            f.write("a fix")
        self.git(self.wt, "add", "fix.txt")
        with self.assertRaises(Exception):
            self.reviewed()
        self.assertEqual(self.reviewed(a), a)

    def test_only_a_commit_on_its_branch(self):
        self.commit("reactions on the left")
        for bad in (self.other, "nope"):
            with self.assertRaises(Exception):
                self.reviewed(bad)
        self.assertNotIn("reviews", self.task)


if __name__ == "__main__":
    unittest.main()


class CleanEnv(unittest.TestCase):
    """SHEP-86: herdr-core's holder hands every terminal the environment it was started with, so a holder started from
    inside Claude Code would hand each agent that session's markers (transcripts off, no folder-trust prompt). A task's
    agent launched through launch() runs without them; the person's own Claude Code config stays. Fake values only:
    hc is never run, the launch's own argv runs for real with `env` as its agent."""
    MARKERS = {"CLAUDECODE": "1", "CLAUDE_PID": "4242", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_SESSION_ID": "fake-session",
               "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/fake.sock", "CLAUDE_CODE_MESSAGING_TOKEN": "fake-token"}
    KEPT = {"CLAUDE_CONFIG_DIR": "/tmp/fake-claude", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_DISABLE_AUTOUPDATER": "1", "FAKE_OTHER": "x"}

    def agent_env(self, argv):
        """What the agent at the end of a launch argv sees, started from a parent environment with the markers."""
        out = subprocess.run(argv, env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **self.MARKERS, **self.KEPT}, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return dict(l.split("=", 1) for l in out.stdout.splitlines() if "=" in l)

    def test_a_task_agent_starts_without_a_parent_claude_session(self):
        from types import SimpleNamespace
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.launch as L
        ran = []

        def run(argv, *a, **k):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"address": "t9"}), "")
        s = SimpleNamespace(key=lambda t: "dev#6", dirty=False)
        task = {"id": 6, "title": "fake", "agents": []}
        with mock.patch.object(L, "run", run), mock.patch.object(L, "folder_for", lambda s, t: "/tmp"), \
                mock.patch.object(L, "agent_name", lambda *a: "dev-6-fake"), mock.patch.object(L, "track", lambda *a: None), \
                mock.patch.object(L, "coordinator_tab", lambda a: None), mock.patch.object(L, "own_argv", lambda a, *_: a), \
                mock.patch.object(L, "in_shell", lambda a: a), mock.patch.object(L, "low_priority", lambda a, n: a):
            L.launch(s, task, ["env"], "sp1")
        hc = ran[0]
        self.assertEqual(hc[:2], ["hc", "run"])
        env = self.agent_env(hc[hc.index("--") + 1:])
        for k in self.MARKERS:
            self.assertNotIn(k, env)
        for k, v in self.KEPT.items():
            self.assertEqual(env.get(k), v)
        self.assertEqual(env.get("HERDR_BROWSER_TASK"), "dev#6")  # what the launch sets on purpose stays

    def test_the_same_line_everywhere(self):
        """herdr-task, the window and the service (core/clean-env.js) and restart.sh clear the same names."""
        sys.path.insert(0, BIN)
        import herdr_task.launch as L
        js = subprocess.run(["sh", "-c", 'grep -o "export const CLEAN_ENV = .*" "$1"', "x", os.path.join(ROOT, "core", "clean-env.js")],
                            capture_output=True, text=True).stdout.strip()
        self.assertEqual(js.split("`")[1].replace("\\\\", "\\"), L.CLEAN_ENV)
        restart = os.path.join(ROOT, "mods", "coordinator", "restart.sh")
        line = subprocess.run(["bash", "-c", 'eval "$(grep "^clean=" "$1")"; printf %s "$clean"', "x", restart], capture_output=True, text=True).stdout
        self.assertEqual(line, L.CLEAN_ENV)
        self.assertEqual(self.agent_env(["sh", "-c", line + ' exec env']).keys() & self.MARKERS.keys(), set())


class Revive(unittest.TestCase):
    """SHEP-30:an Assistant or a task's agent the core gave a plain shell (a crash, a power loss, a
    reboot) gets its agent typed back into that shell, on its own session. A fake core in memory:
    hc and the agents' session files are never touched."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.revive as revive
        self.r, self.mock = revive, mock
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.log = os.path.join(self.dir, "S1.jsonl")
        open(self.log, "w").close()
        self.terms = {}
        self.sent, self.sent_env, self.screens, self.sessions = [], [], {}, {}
        self.handoffs = []
        self.clock = 1000
        self.send_error = self.label_error = False

        def hc(args, env=None):
            out, code = "", 0
            if args[:2] == ["hc", "label"]:
                if self.label_error:
                    return subprocess.CompletedProcess(args, 1, "", "label refused")
                k, v = args[3].split("=", 1)
                self.terms[args[2]].setdefault("labels", {})[k] = v
            elif args[:2] == ["hc", "send"]:
                head, name = shlex.split(args[3])
                self.assertEqual(head, ".")
                handoff = Path(name)
                record = self.r.read_record(self.terms[args[2]])
                self.assertEqual(record["attempt"], handoff.name)  # reservation precedes delivery
                self.assertEqual(handoff.stat().st_mode & 0o777, 0o600)
                self.handoffs.append((handoff, args[3]))
                payload = "\n".join(handoff.read_text().splitlines()[2:-1])
                self.assertTrue(payload.startswith(revive.CLEAN_ENV + " "), payload)
                self.sent.append((args[2], payload[len(revive.CLEAN_ENV) + 1:]))
                self.sent_env.append(env)
                code = int(self.send_error)
            elif args[:2] == ["hc", "read"]:
                out = self.screens.get(args[2], "")
            else:
                raise AssertionError(f"ran {args}")
            return subprocess.CompletedProcess(args, code, out, "")

        def hc_json(*args):
            if args == ("ls",):
                return {"terminals": [{"address": a, "state": t["state"]} for a, t in self.terms.items()]}
            if args[0] == "get":
                return json.loads(json.dumps(self.terms[args[1]]))
            raise AssertionError(f"hc {args}")
        self.tasks = {"dev#6": {"id": 6, "state": "running", "agents": []}}
        for name, value in (("run", hc), ("hc_json", hc_json), ("session_of", lambda pid: self.sessions.get(pid, (None, None))),
                            ("now", lambda: self.clock), ("PAYLOADS", Path(self.dir) / "recovery"),
                            ("task_of", lambda k: self.tasks.get((k.get("labels") or {}).get("herdr.task")))):
            p = mock.patch.object(revive, name, value)
            p.start()
            self.addCleanup(p.stop)

    def assistant(self, addr="t1", pid=100, agent_pid=101, status="done"):
        self.terms[addr] = {"address": addr, "state": "live", "pid": pid, "cwd": "/home/me", "template": "assistant",
                            "argv": ["claude", "--model", "opus", "You are the coordinator..."], "status": {"state": status},
                            "foreground": {"pid": agent_pid, "name": "claude", "argv": ["/opt/claude", "--model", "opus", "You are..."], "cwd": "/home/me/app"},
                            "labels": {"herdr.role": "coordinator", "herdr.chat": "p1"}}
        self.sessions[agent_pid] = ("S1", self.log)

    def crash(self, addr, pid=200):
        """What the core does with a kept terminal whose program was lost: a shell, labels kept."""
        t = self.terms[addr]
        t.update(pid=pid, argv=["/bin/bash"], template=None, status=None, foreground={"pid": pid, "name": "bash", "argv": ["/bin/bash"], "cwd": t["cwd"]})

    def tick(self):
        report = {}
        self.r.revive_pass(report)
        return report

    def test_the_assistant_resumes_its_own_session(self):
        self.assistant()
        self.tick()
        rec = json.loads(self.terms["t1"]["labels"]["herdr.resume"])
        self.assertEqual((rec["session"], rec["argv"], rec["pid"], rec["shell"]), ("S1", ["claude", "--model", "opus"], 100, False))
        self.assertEqual(self.sent, [])
        self.crash("t1")
        report = self.tick()
        self.assertEqual(report["revive_submitted"], [{"terminal": "t1", "how": "resume"}])
        self.assertNotIn("revived", report)
        self.assertEqual(self.sent, [("t1", "cd /home/me/app && command claude --model opus --resume S1")])
        # Once: the next tick types nothing again, even while the agent starts.
        self.tick()
        self.assertEqual(len(self.sent), 1)

        # Once it is actually in the same session, confirm and remember its direct launch.
        self.terms["t1"]["foreground"] = {"pid": 201, "name": "claude", "argv": ["claude", "--resume", "S1"]}
        self.sessions[201] = ("S1", self.log)
        report = self.tick()
        self.assertEqual(report["revived"], [{"terminal": "t1", "how": "resume", "session": "S1"}])
        self.crash("t1", pid=300)
        self.tick()
        self.assertIn("command claude --model opus --resume S1", self.sent[1][1])

    def test_the_line_goes_into_the_shell_with_no_caller(self):
        """SHEP-202 (GitHub #925): the scheduler runs under an agent's HC_TERMINAL_ID, and hc then wraps the typed
        line in <hc from=…> when the shell reports its status, so bash or zsh can't run it. Sent with no caller."""
        with self.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t2"}):
            self.assistant()
            self.tick()
            self.crash("t1")
            self.tick()
            # None would mean the inherited environment, which holds HC_TERMINAL_ID here
            env = self.sent_env[0] if self.sent_env and self.sent_env[0] is not None else dict(os.environ)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("command claude --model opus --resume S1", self.sent[0][1])
        self.assertNotIn("HC_TERMINAL_ID", env)
        self.assertIn("PATH", env)

    def test_a_working_agent_carries_on(self):
        self.assistant(status="working")
        self.tick()
        self.crash("t1")
        self.tick()
        self.assertIn("--resume S1 'Herdr restarted", self.sent[0][1])

    def test_an_agent_that_quit_at_its_shell_stays_there(self):
        """The same process (no crash): a person who quit the agent keeps their shell."""
        self.assistant()
        self.tick()
        t = self.terms["t1"]
        t["foreground"] = {"pid": 100, "name": "bash", "argv": ["/bin/bash"]}
        self.tick()
        self.assertEqual(self.sent, [])

    def test_a_gone_session_starts_a_new_assistant_that_says_so(self):
        self.assistant()
        self.tick()
        os.unlink(self.log)
        self.crash("t1")
        with self.mock.patch.object(self.r, "template_of", lambda name="assistant": ("claude", "---\ncommand: claude\n---\nYou are the Assistant.")):
            self.tick()
        line = self.sent[0][1]
        self.assertTrue(line.startswith("cd /home/me/app && command claude --model opus '<restart>Your earlier session is gone"), line)
        self.assertIn("You are the Assistant.", line)
        self.assertNotIn("--resume", line)

    def test_a_resume_the_cli_refuses_starts_anew_once(self):
        self.assistant()
        self.tick()
        self.crash("t1")
        self.tick()
        # An old failure still in the same scrollback is not this attempt's response.
        self.screens["t1"] = "No conversation found with session ID: S1\n$ "
        self.assertEqual(self.tick(), {})
        marker = self.r.START_MARKER + self.handoffs[0][0].name
        self.screens["t1"] += f"\n{marker}\nNo conversation found with session ID: S1\n$ "
        with self.mock.patch.object(self.r, "template_of", lambda name="assistant": ("claude", None)):
            report = self.tick()
            self.tick()
        self.assertEqual(report["revive_submitted"][0]["how"], "fresh")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("<restart>", self.sent[1][1])

    def test_never_a_second_copy_of_a_running_session(self):
        self.assistant()
        self.assistant("t2", pid=300, agent_pid=301)
        self.tick()
        self.crash("t1")
        report = self.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(report["revive_skipped"][0]["how"], "running")

    def test_two_recovered_shells_do_not_submit_the_same_resume(self):
        self.assistant()
        self.assistant("t2", pid=300, agent_pid=301)
        self.tick()
        self.crash("t1", pid=200)
        self.crash("t2", pid=400)
        self.tick()
        self.tick()
        self.assertEqual([t for t, _ in self.sent], ["t1"])

    def test_unconfirmed_delivery_expires_without_typing_again(self):
        self.assistant()
        self.tick()
        self.crash("t1")
        self.tick()
        stub, _ = self.handoffs[0]
        os.utime(stub, (1, 1))
        self.clock += self.r.START_MS
        self.assertEqual(self.tick()["revive_failed"][0]["terminal"], "t1")
        self.assertTrue(self.r.read_record(self.terms["t1"])["failed"])
        self.assertFalse(stub.exists())
        self.assertEqual(self.tick(), {})
        self.assertEqual(len(self.sent), 1)

    def test_legacy_submission_is_reported_failed_without_typing_over_the_shell(self):
        self.assistant()
        self.tick()
        self.crash("t1")
        rec = dict(self.r.read_record(self.terms["t1"]), pid=200, how="resume", sent=self.clock)
        self.r.write_record(self.terms["t1"], rec)
        self.clock += self.r.START_MS
        self.assertIn("revive_failed", self.tick())
        self.assertEqual(self.sent, [])

    def test_ambiguous_send_failure_is_never_submitted_again(self):
        self.assistant()
        self.tick()
        self.crash("t1")
        self.send_error = True
        self.assertIn("revive_failed", self.tick())
        self.assertFalse(self.handoffs[0][0].exists())
        self.tick()
        self.assertEqual(len(self.sent), 1)

    def test_recovery_is_not_sent_without_a_reservation(self):
        self.assistant()
        self.tick()
        self.crash("t1")
        self.label_error = True
        self.assertIn("revive_failed", self.tick())
        self.assertEqual(self.sent, [])
        self.assertEqual(list(self.r.PAYLOADS.iterdir()), [])

    def test_a_worker_resumes_with_its_task_browser(self):
        self.terms["t5"] = {"address": "t5", "state": "live", "pid": 500, "cwd": "/wt", "name": "shep-6-web",
                            "argv": ["sh", "-c", "low", "herdr-low", "env", "HERDR_BROWSER_TASK=dev#6", "/bin/bash", "-ic", "x", "/bin/bash",
                                     "claude", "--settings", '{"a":1}', "Brief..."],
                            "status": {"state": "working"}, "foreground": {"pid": 501, "name": "claude", "argv": ["claude"], "cwd": "/wt"},
                            "labels": {"herdr.task": "dev#6", "herdr.agent": "claude"}}
        self.sessions[501] = ("S1", self.log)
        self.tick()
        self.crash("t5")
        self.tick()
        self.assertTrue(self.sent[0][1].startswith("""cd /wt && HERDR_BROWSER_TASK='dev#6' claude --settings '{"a":1}' --resume S1 'Herdr restarted"""), self.sent[0][1])

    def test_an_assistant_lost_before_any_record_starts_anew(self):
        """Lost before this change (or before its first record): a new Assistant, never a bare shell."""
        self.assistant()
        self.crash("t1")
        with self.mock.patch.object(self.r, "template_of", lambda name="assistant": ("claude", "---\ncommand: claude\n---\nRole.")):
            self.tick()
            self.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][1].startswith("cd /home/me && command claude '<restart>"), self.sent[0][1])

    def test_other_terminals_are_left_alone(self):
        self.terms["t9"] = {"address": "t9", "state": "live", "pid": 9, "argv": ["/bin/bash"], "foreground": {"pid": 9, "name": "bash"}, "labels": {}}
        self.tick()
        self.assertEqual((self.sent, self.terms["t9"]["labels"]), ([], {}))

    def test_one_typed_into_a_shell_comes_back_the_same_way(self):
        """An Assistant the person restarted by hand in its shell (claude -c): its process's flags, through the shell again."""
        self.assistant()
        t = self.terms["t1"]
        t.update(argv=["/bin/bash"], foreground={"pid": 101, "name": "claude", "argv": ["/opt/claude", "--dangerously-skip-permissions", "-c"], "cwd": "/home/me"})
        self.tick()
        self.crash("t1")
        self.tick()
        self.assertEqual(self.sent, [("t1", "cd /home/me && claude --dangerously-skip-permissions --resume S1")])

    def test_a_finished_tasks_worker_stays_a_shell(self):
        self.terms["t5"] = {"address": "t5", "state": "live", "pid": 500, "cwd": "/wt", "name": "shep-6-web", "argv": ["claude", "Brief"],
                            "foreground": {"pid": 501, "name": "claude", "argv": ["claude"], "cwd": "/wt"}, "labels": {"herdr.task": "dev#6"}}
        self.sessions[501] = ("S1", self.log)
        self.tick()
        self.tasks["dev#6"]["state"] = "done"
        self.crash("t5")
        self.tick()
        self.assertEqual(self.sent, [])

    def test_a_worker_lost_before_any_record_resumes_its_tasks_session(self):
        self.tasks["dev#6"]["agents"] = [{"address": "t5", "argv": ["claude"], "session": "S1", "log": self.log}]
        self.terms["t5"] = {"address": "t5", "state": "live", "pid": 500, "cwd": "/wt", "name": "shep-6-web", "argv": ["claude"],
                            "labels": {"herdr.task": "dev#6"}}
        self.crash("t5")
        self.terms["t5"]["argv"].append("-l")
        with self.mock.patch("herdr_task.launch.own_argv", lambda argv, *_: argv):
            self.tick()
        self.assertTrue(self.sent[0][1].startswith("cd /wt && HERDR_BROWSER_TASK='dev#6' claude --resume S1 'Herdr restarted"), self.sent)

    def test_shell_handoff_preserves_arguments_and_is_only_consumed_by_its_shell(self):
        directory = Path(self.dir) / "work tree's directory"
        directory.mkdir()
        worker = Path(self.dir) / "claude"
        worker.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "print(json.dumps([sys.argv[1:], os.getcwd(), os.environ['HERDR_BROWSER_TASK'], "
            "[os.environ.get(k) for k in ('CLAUDECODE', 'CLAUDE_CODE_CHILD_SESSION', 'CLAUDE_CODE_USE_BEDROCK')]]))\n"
        )
        worker.chmod(0o700)
        args = ["--settings", json.dumps({"value": "x" * 1600 + " café ' \\"}, ensure_ascii=False),
                "--resume", "session-id", "text ' $HOME `uname` \\\nend", ""]
        env = dict(os.environ, PATH=f"{self.dir}:{os.environ['PATH']}", CLAUDECODE="1",
                   CLAUDE_CODE_CHILD_SESSION="1", CLAUDE_CODE_USE_BEDROCK="1")
        shells = [(["/bin/bash", "--noprofile", "--norc"],
                   "shopt -s expand_aliases\nalias claude='claude --from-shell'\n")]
        if fish := shutil.which("fish"):
            shells.append(([fish, "--no-config"], "function claude; command claude --from-shell $argv; end\n"))
        for shell, setup in shells:
            for direct in (False, True):
                with self.subTest(shell=shell[0], direct=direct), subprocess.Popen(
                    shell, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                ) as p:
                    k = {"pid": p.pid, "argv": [shell[0]], "labels": {"herdr.task": "dev#6"}}
                    path, line = self.r.stage_launch(k, {"cwd": str(directory)}, ["claude", *args], direct)
                    self.assertLess(len(line), 256)
                    foreign = subprocess.run(shell, input=line + "\n", env=env, capture_output=True, text=True)
                    self.assertEqual(foreign.stdout, "")
                    self.assertTrue(path.exists())
                    out, err = p.communicate(setup + line + "\n" + line + "\n", timeout=10)
                    self.assertEqual(
                        json.loads(out.splitlines()[1]),
                        [args if direct else ["--from-shell", *args], str(directory.resolve()), "dev#6", [None, None, "1"]],
                        err,
                    )
                    self.assertEqual(len(out.splitlines()), 2)
                    self.assertFalse(path.exists())


class AutomationFromAnotherMachine(unittest.TestCase):
    """SHEP-14: an automation on machine A hears task events in a folder on machine B (--from). Two
    linked machines, simulated: B is a real herdr-task process on its own task store (asked as
    `herdr-task --on vmb auto feed` would ask it, its hc a fake that knows no terminals); A runs the
    scheduler's real round on another store. Only starting agents and the other passes are mocked."""

    def setUp(self):
        import argparse
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.automations as au
        import herdr_task.store as store
        import herdr_task.settings as settings
        import herdr_task.machines as machines
        import herdr_task.home as home
        import herdr_task.autopilot as ap
        self.au, self.argparse, self.io, self.redirect = au, argparse, io, contextlib.redirect_stdout
        self.tmp = tempfile.mkdtemp()
        self.a_store, self.b_store = os.path.join(self.tmp, "a-tasks"), os.path.join(self.tmp, "b-tasks")
        self.a_folder, self.b_folder = os.path.join(self.tmp, "a-app"), os.path.join(self.tmp, "shepherdr")
        for f in (self.a_folder, self.b_folder):
            os.makedirs(f)
            subprocess.run(["git", "init", "-q", f], check=True)
        os.makedirs(self.b_store)
        fakebin = os.path.join(self.tmp, "bin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "hc"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(fakebin, "hc"), 0o755)
        self.b_env = {**os.environ, "HERDR_TASK_STORE": self.b_store, "PATH": fakebin + os.pathsep + os.environ.get("PATH", ""),
                      "HERDR_TASK_SETTINGS": os.path.join(self.tmp, "b-settings.json")}
        self.b_tasks, self.b_up, self.started = [], True, []
        self.write_b()
        real_run = subprocess.run

        def run(argv, **kw):
            # A's `herdr-task --on vmb ...`: answered by B's own herdr-task, or not at all while B is down.
            if "--on" in argv and argv[argv.index("--on") + 1] == "vmb":
                if not self.b_up:
                    return subprocess.CompletedProcess(argv, 1, "", "hc: vmb: connection refused\n")
                rest = argv[argv.index("--on") + 2:]
                # on this run's throwaway HOME herdr-task refuses hc (base.not_real): B's hc is a fake, so let it
                b = ("import sys, runpy; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                     "import herdr_task.base as base; base.not_real = lambda: None;"
                     "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")
                return real_run([sys.executable, "-c", b, BIN, os.path.join(BIN, "herdr-task"), *rest], env=self.b_env, **kw)
            return real_run(argv, **kw)

        def begin(s, t, argv, space, parent=None):
            t["state"], t["started"] = "running", 1
            self.started.append({"ref": s.ref(t), "prompt": t["prompt"]})

        patches = [mock.patch.object(store, "STORE", self.a_store), mock.patch.object(au, "STORE", self.a_store),
                   mock.patch.object(au, "SEEN", os.path.join(self.a_store, ".seen.json")),
                   mock.patch.object(settings, "SETTINGS", os.path.join(self.tmp, "a-settings.json")),
                   mock.patch.object(au.subprocess, "run", run), mock.patch.object(au, "guard", lambda a: None),
                   mock.patch.object(au, "begin", begin), mock.patch.object(au, "queue_reason", lambda s, t: None),
                   mock.patch.object(au, "worker_argv", lambda s, t, space: ["claude"]),
                   mock.patch.object(au, "ensure_scheduler", lambda quiet=False: {}),
                   mock.patch.object(au, "default_space", lambda: "sp1"),
                   mock.patch.object(au, "live_agents", lambda key: []),
                   mock.patch.object(machines, "connected_machines", lambda: [{"name": "vmb", "state": "connected"}]),
                   mock.patch.object(ap, "autopilot_pass", lambda r: None), mock.patch.object(home, "home_pass", lambda r: None),
                   mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""})]
        patches += [mock.patch.object(au, n, lambda *a, **k: None) for n in (
            "tick_store", "retry_pass", "archive_pass", "news_pass", "end_done_pass", "memory_guard", "backup_pass",
            "cli_check_pass", "machines_pass")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write_b(self):
        """B's task list as its own herdr-task keeps it."""
        from_b = {"version": 1, "folder": self.b_folder, "kind": "repo", "name": "shepherdr", "prefix": "SHEP",
                  "next": len(self.b_tasks) + 1, "tasks": self.b_tasks}
        slug = self.b_folder.strip("/").replace("/", "-")
        with open(os.path.join(self.b_store, slug + ".json"), "w") as f:
            json.dump(from_b, f)

    def b_task(self, title, state="todo", **kw):
        self.b_tasks.append({"id": len(self.b_tasks) + 1, "title": title, "prompt": "", "mode": "worktree", "state": state,
                             "created": 1, "agents": [], **kw})
        self.write_b()

    def b_merge(self, n):
        t = self.b_tasks[n - 1]
        t.update(state="done", merged=True, done_at=2)
        self.write_b()

    def auto(self, sub, **kw):
        args = self.argparse.Namespace(auto=sub, folder=self.a_folder, json=True, id=None, title=None, prompt=None,
                                       prompt_file=None, every=None, on=None, match=None, agent=None, space=None,
                                       parent=None, here=False, worktree=False, from_=None)
        for k, v in kw.items():
            setattr(args, k, v)
        out = self.io.StringIO()
        with self.redirect(out):
            self.au.cmd_auto(args)
        return json.loads(out.getvalue())

    def round(self):
        """One scheduler round on A; each round reads all it knows from disk (a restart loses nothing)."""
        report = {"started": [], "done": [], "attention": [], "fired": []}
        self.au.one_pass(report)
        return report["fired"]

    def test_a_merge_on_b_starts_one_run_on_a(self):
        self.b_task("Fix the scheduler")
        self.b_task("Write docs")
        a = self.auto("add", title="Update Shepherdr everywhere", prompt="Update every machine.", on="merged",
                      from_=f"vmb:{self.b_folder}")
        self.assertEqual(a["from"], f"vmb:{self.b_folder}")
        self.assertIn(f"When a task is merged in vmb:{self.b_folder}", a["trigger"])
        self.assertNotIn("warning", a)
        self.assertEqual(self.round(), [])  # nothing happened on B yet
        self.b_merge(1)
        fired = self.round()
        self.assertEqual([f["why"] for f in fired], ["merged: vmb:SHEP-1"])
        self.assertEqual(len(self.started), 1)
        brief = self.started[0]["prompt"]
        self.assertTrue(brief.startswith("Update every machine."))
        for words in ("SHEP-1", "Fix the scheduler", "vmb"):
            self.assertIn(words, brief)
        # Rounds again, and A's scheduler restarted (a round keeps nothing in memory): no second run.
        self.assertEqual(self.round() + self.round(), [])
        self.assertEqual(len(self.started), 1)
        # auto show and list say where it listens
        shown = self.auto("show", id="1")
        self.assertEqual(shown["from"], f"vmb:{self.b_folder}")
        self.assertEqual(shown["runs"][-1]["from"], f"vmb:{self.b_folder}")

    def test_missed_while_down_is_caught_up_once(self):
        self.b_task("Fix one")
        self.auto("add", title="Update", prompt="Go.", on="merged", from_=f"vmb:{self.b_folder}")
        self.round()
        # B can't be reached: its merges meanwhile wait, and nothing fires
        self.b_up = False
        self.b_merge(1)
        self.b_task("Fix two", state="done", merged=True)  # added and merged while unseen
        self.assertEqual(self.round(), [])
        self.assertIn("Couldn't ask vmb", self.auto("show", id="1")["last_error"]["message"])
        # B is back: each merge fires once, the error goes
        self.b_up = True
        self.assertEqual(sorted(f["why"] for f in self.round()), ["merged: vmb:SHEP-1", "merged: vmb:SHEP-2"])
        self.assertEqual(self.round(), [])
        self.assertIsNone(self.auto("show", id="1")["last_error"])
        # A was down (no rounds) while B merged another: once, on A's next round
        self.b_task("Fix three")
        self.round()
        self.b_merge(3)
        self.assertEqual([f["why"] for f in self.round()], ["merged: vmb:SHEP-3"])
        self.assertEqual(self.round(), [])
        self.assertEqual(len(self.started), 3)

    def test_match_still_narrows(self):
        self.b_task("Fix the scheduler")
        self.b_task("Write docs")
        self.auto("add", title="Update", prompt="Go.", on="merged", match="fix", from_=f"vmb:{self.b_folder}")
        self.b_merge(2)
        self.assertEqual(self.round(), [])
        self.b_merge(1)
        self.assertEqual([f["why"] for f in self.round()], ["merged: vmb:SHEP-1"])

    def test_other_events_too(self):
        self.auto("add", title="Look", prompt="Look.", on="added,ready", from_=f"vmb:{self.b_folder}")
        self.b_task("New thing")
        self.assertEqual([f["why"] for f in self.round()], ["added: vmb:SHEP-1"])
        self.b_tasks[0]["state"] = "ready"
        self.write_b()
        self.assertEqual([f["why"] for f in self.round()], ["ready: vmb:SHEP-1"])

    def test_unknown_or_unreachable_machine(self):
        with self.assertRaises(self.au.Fail) as e:
            self.auto("add", title="Update", prompt="Go.", on="merged", from_="vm-nope:/home/x/app")
        self.assertIn("No machine vm-nope", str(e.exception))
        with self.assertRaises(self.au.Fail):
            self.auto("add", title="Update", prompt="Go.", from_=f"vmb:{self.b_folder}")  # no --on
        self.b_up = False
        a = self.auto("add", title="Update", prompt="Go.", on="merged", from_=f"vmb:{self.b_folder}")
        self.assertIn("couldn't ask vmb", a["warning"])
        # its first answer is its first look: from then on every merge is news
        self.b_task("Fix")
        self.b_up = True
        self.assertEqual(self.round(), [])
        self.b_merge(1)
        self.assertEqual(len(self.round()), 1)


class LostLogs(unittest.TestCase):
    """SHEP-26: a task agent that ended before any pass saw its session (a short automation run) gets
    its log found afterwards, so its chat reads back once its terminal is gone. A throwaway HOME
    with Claude Code and Codex logs; nothing is run."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.sessions as sessions
        import herdr_task.tick as tick
        self.sessions, self.tick = sessions, tick
        self.home = tempfile.mkdtemp()
        p = mock.patch.object(sessions, "HOME", self.home)
        p.start()
        self.addCleanup(p.stop)
        self.folder = "/Users/me"
        self.at = 1793873842495  # the agent's launch (ms)

    def stamp(self, ms):
        import datetime
        return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")

    def claude_log(self, sid, at, first, folder=None):
        d = self.sessions.project_dir(folder or self.folder)
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, sid + ".jsonl")
        with open(f, "w") as fh:
            fh.write(json.dumps({"type": "mode", "mode": "normal", "sessionId": sid}) + "\n")
            fh.write(json.dumps({"type": "user", "timestamp": self.stamp(at), "sessionId": sid, "message": {"role": "user", "content": first}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "timestamp": self.stamp(at + 2000), "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}}) + "\n")
        return f

    def store(self, task):
        class S:
            dirty = False
            loc = {"folder": self.folder}
            def ref(self, t): return "ELIA-5"
        return S()

    def test_an_ended_agent_without_a_session_gets_the_log_that_names_its_task(self):
        # the Home Assistant's own session in the same folder (started earlier), another task's run after, and its own
        self.claude_log("assistant", self.at - 3600000, "You are the coordinator of one space in Herdr")
        self.claude_log("other", self.at + 5000, "Your task, ELIA-50:\nSomething else")
        mine = self.claude_log("mine", self.at + 1500, [{"type": "text", "text": "You work on one Herdr task.\n\nYour task, ELIA-5:\nSay hi"}])
        t = {"id": 5, "state": "done", "done_at": self.at + 14268, "ended_at": self.at + 81555,
             "agents": [{"address": "t1h", "agent": "claude", "argv": ["claude"], "at": self.at, "parent": "t13", "ended": self.at + 81555}]}
        self.assertTrue(self.tick.lost_log(t, t["agents"][0]))
        s = self.store(t)
        self.sessions.find_lost_logs(s, t)
        self.assertEqual(t["agents"][0]["log"], mine)
        self.assertTrue(s.dirty)
        # looked for once: never again
        self.assertFalse(self.tick.lost_log(t, t["agents"][0]))

    def test_by_its_session_when_it_has_one(self):
        mine = self.claude_log("S9", self.at, "anything", folder="/elsewhere")
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "claude", "session": "S9", "at": self.at, "ended": self.at + 1}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertEqual(t["agents"][0]["log"], mine)

    def test_a_codex_rollout(self):
        import datetime
        day = datetime.date.fromtimestamp(self.at / 1000)
        d = os.path.join(self.home, ".codex", "sessions", f"{day:%Y}", f"{day:%m}", f"{day:%d}")
        os.makedirs(d)
        f = os.path.join(d, "rollout-2026-11-05T10-00-00-0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl")
        with open(f, "w") as fh:
            fh.write(json.dumps({"timestamp": self.stamp(self.at + 800), "type": "session_meta", "payload": {
                "id": "0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "source": "cli",
                "timestamp": self.stamp(self.at + 800), "cwd": self.folder}}) + "\n")
            fh.write(json.dumps({"timestamp": self.stamp(self.at + 900), "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>…</environment_context>"}]}}) + "\n")
            fh.write(json.dumps({"timestamp": self.stamp(self.at + 900), "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Your task, ELIA-5:\nSay hi"}]}}) + "\n")
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "codex", "at": self.at, "ended": self.at + 60000}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertEqual(t["agents"][0]["log"], f)

    def test_no_log_left_is_looked_for_once_and_stays_none(self):
        self.claude_log("before", self.at - 7200000, "Your task, ELIA-5:\nan older run")  # started long before this agent
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "claude", "at": self.at, "ended": self.at + 60000}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertNotIn("log", t["agents"][0])
        self.assertTrue(t["agents"][0]["log_looked"])
        self.assertFalse(self.tick.lost_log(t, t["agents"][0]))

    def test_a_running_agent_is_left_to_the_session_pass(self):
        t = {"id": 5, "state": "running", "agents": [{"address": "t1", "agent": "claude", "at": self.at}]}
        self.assertFalse(self.tick.lost_log(t, t["agents"][0]))


class AgentReactions(unittest.TestCase):
    """SHEP-48: Reactions for every agent: a task worker, an automation's run and a plain agent tab are
    told by their space at the start (no settings block), and a running one its hook taught gets one
    <herdr-setting name="reactions"> line when it changes, telling it to carry on. A throwaway settings
    file and state; hc is faked (its terminals are dicts), nothing is sent."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.settings as settings
        import herdr_task.reactions as reactions
        import herdr_task.assistant_settings as aset
        import herdr_task.news as news
        self.settings, self.reactions, self.aset = settings, reactions, aset
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "shepherdr.json")
        self.terminals, self.sent = {}, []

        def hc_json(*args):
            if args[0] == "ls":  # hc ls --label herdr.reactions=<v>
                k, v = args[2].split("=", 1)
                return {"terminals": [{"address": a, "state": t["state"]} for a, t in self.terminals.items()
                                      if (t.get("labels") or {}).get(k) == v]}
            return self.terminals.get(args[1]) if args[0] == "get" else None

        def run(args, **_):
            if args[:2] == ["hc", "label"]:
                k, v = args[3].split("=", 1)
                t = self.terminals[args[2]]
                t["labels"] = {**(t.get("labels") or {}), k: v}
            return subprocess.CompletedProcess(args, 0, "", "")

        for target, name, value in [
            (settings, "SETTINGS", self.file), (reactions, "SETTINGS", self.file),
            (reactions, "STATE", os.path.join(self.dir, ".reactions.json")),
            (reactions, "hc_json", hc_json), (aset, "hc_json", hc_json), (reactions, "run", run), (aset, "run", run),
            (reactions, "addon_off", lambda name: False),
            (news, "news_send", lambda addr, text: self.sent.append((addr, text)) or True),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, d):
        with open(self.file, "w") as f:
            json.dump(d, f)
        self.saves = getattr(self, "saves", 0) + 1
        os.utime(self.file, (1700000000 + self.saves, 1700000000 + self.saves))

    def worker(self, addr="t9", space="sp1", turn=3, **labels):
        """A task's agent (a worker, or an automation's run): its task's space on its terminal."""
        self.terminals[addr] = {"state": "live", "turn": turn, "cwd": "/wt/task-1", "labels": {"herdr.task": "dev#1", "herdr.task.space": space, **labels}}

    def test_every_agent_type_is_told_by_its_space(self):
        """A task worker and an automation's run (their task's space), a plain agent tab (the space whose folder
        holds its folder, else Everywhere's): the Assistant's Reactions words, on and off, without its block."""
        self.worker("t9", "sp2")
        self.worker("t10", "sp1", **{"herdr.task": "dev#auto-3"})
        self.terminals["t11"] = {"state": "live", "cwd": "/repos/shop/web", "labels": {}}
        self.terminals["t12"] = {"state": "live", "cwd": "/elsewhere"}
        self.write({"spaces": {"sp2": {"agents": {"reactions": False}}, "sp4": {"folder": "/repos/shop", "agents": {"reactions": False}}}})
        notes = {a: self.aset.session_note(a) for a in ("t9", "t10", "t11", "t12")}
        from herdr_task.feedback import AGENT_NOTE
        fb = "\n" + AGENT_NOTE  # Feedback offers (SHEP-78), on by default
        self.assertEqual(notes, {"t9": self.reactions.OFF + fb, "t10": self.reactions.GUIDE + fb, "t11": self.reactions.OFF + fb, "t12": self.reactions.GUIDE + fb})
        self.assertEqual([self.terminals[a]["labels"]["herdr.reactions"] for a in ("t9", "t10", "t11", "t12")], ["off", "on", "off", "on"])
        self.write({"everywhere": {"agents": {"reactions": False}}})
        for a in ("t9", "t10", "t11", "t12"):
            self.assertIn("never react", self.aset.session_note(a))
        for words in ("👀", "👍", "✅", "😂", "🙏", "<hc react=", "never more than one", "never instead of an answer", "<hc no-reply/>", "In to=, leave out double quotes",
                      "most specific, delightful or funny emoji", "not a generic 👍 or 👀 by default", "🚀", "🔥", "🐛", "🧹", "🫡", "🤌", "🍿",
                      "Keep it tasteful", "most messages get none"):
            self.assertIn(words, self.reactions.GUIDE)
        # the turned-on notice carries the same guidance
        self.assertIn("most specific, delightful or funny emoji", self.reactions.TURNED_ON)

    def test_running_agents_of_every_type_are_told_once(self):
        """Workers, automation runs and agent tabs their hook taught are told once when it changes for their
        space, and told to carry on; one never taught (started before) and Assistants (the settings pass
        tells them) are left alone."""
        self.worker("t9", "sp1", **{"herdr.reactions": "on"})
        self.worker("t10", "sp2", **{"herdr.reactions": "on", "herdr.task": "dev#auto-3"})
        self.terminals["t11"] = {"state": "live", "turn": 2, "cwd": "/repos/shop", "labels": {"herdr.reactions": "on"}}
        self.worker("t12", "sp1")  # started before: no label
        self.terminals["t5"] = {"state": "live", "turn": 3, "labels": {"herdr.role": "coordinator", "herdr.space": "sp1", "herdr.reactions": "on"}}
        self.write({"spaces": {"sp1": {"agents": {"reactions": False}}, "sp4": {"folder": "/repos/shop", "agents": {"reactions": False}}}})
        report = {}
        self.reactions.reactions_pass(report, {})
        self.assertEqual(sorted(a for a, _ in self.sent), ["t11", "t9"])
        for _, w in self.sent:
            self.assertRegex(w, r'^<herdr-setting name="reactions" value="off" scope="space">Reactions are now off[^<]*'
                                r'<hc react> lines\)\. Nothing to answer: carry on with what you were doing; if nothing, reply only <hc no-reply/>\.</herdr-setting>$')
        self.assertEqual(self.terminals["t9"]["labels"]["herdr.reactions"], "off")
        self.assertEqual(self.terminals["t10"]["labels"]["herdr.reactions"], "on")
        self.assertNotIn("herdr.reactions", self.terminals["t12"]["labels"])
        self.assertEqual(self.terminals["t5"]["labels"]["herdr.reactions"], "on")
        self.reactions.reactions_pass({}, {})  # the file didn't change: nothing again
        self.write({"spaces": {"sp1": {"agents": {"reactions": False}}, "sp4": {"folder": "/repos/shop", "agents": {"reactions": False}}}, "tasks": {}})
        self.reactions.reactions_pass({}, {})
        self.assertEqual(len(self.sent), 2)
        self.write({})  # back on: each told again, with the how
        self.reactions.reactions_pass({}, {})
        self.assertEqual(sorted(a for a, _ in self.sent[2:]), ["t11", "t9"])
        self.assertIn('scope="everywhere">Reactions are now on', self.sent[2][1])
        self.assertIn("👀", self.sent[2][1])


class AssistantSettings(unittest.TestCase):
    """SHEP-42/SHEP-49: a space's Assistant is told its settings (Reactions among them): the block its
    session gets at the start, and the one message a running one gets when some change. A throwaway
    settings file and state; hc is faked (its terminals are dicts), nothing is sent."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.settings as settings
        import herdr_task.assistant_settings as aset
        import herdr_task.news as news
        self.settings, self.aset, self.news = settings, aset, news
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "shepherdr.json")
        self.terminals, self.labelled, self.sent = {}, [], []
        self.auto = {}  # space -> (on, schedule, direction)

        def hc_json(*args):
            return self.terminals.get(args[1]) if args[0] == "get" else None

        def run(args, **_):
            if args[:2] == ["hc", "label"]:
                k, v = args[3].split("=", 1)
                self.terminals[args[2]].setdefault("labels", {})[k] = v
                self.labelled.append((args[2], args[3]))
            return subprocess.CompletedProcess(args, 0, "", "")

        for target, name, value in [
            (settings, "SETTINGS", self.file), (aset, "SETTINGS", self.file),
            (aset, "STATE", os.path.join(self.dir, ".assistant-settings.json")), (aset, "hc_json", hc_json),
            (aset, "run", run), (aset.reactions, "run", run), (aset, "addon_off", lambda name: False),
            (aset, "coordinators", lambda: list(self.terminals)),
            (aset, "autopilot_of", lambda space, cfg: self.auto.get(space, (False, "every 60 minutes", ""))),
            (news, "news_send", lambda addr, text: self.sent.append((addr, text)) or True),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, d):
        with open(self.file, "w") as f:
            json.dump(d, f)
        # a change the pass looks at at once (the file's time), as the window's or the web's save
        self.saves = getattr(self, "saves", 0) + 1
        os.utime(self.file, (1700000000 + self.saves, 1700000000 + self.saves))

    def assistant(self, addr="t5", space="sp1", turn=3, **labels):
        self.terminals[addr] = {"state": "live", "turn": turn, "labels": {"herdr.role": "coordinator", "herdr.space": space, **labels}}

    def line(self, note, label):
        return next(x for x in note.split("\n") if x.startswith(f"- {label}: "))

    def test_reactions_on_by_default_everywhere_and_a_space_sets_its_own(self):
        self.assertTrue(self.settings.DEFAULTS["agents"]["reactions"])
        self.assertTrue(self.settings.reactions_on("sp1"))
        self.write({"everywhere": {"agents": {"reactions": False}}, "spaces": {"sp2": {"agents": {"reactions": True}}}})
        self.assertFalse(self.settings.reactions_on("sp1"))
        self.assertTrue(self.settings.reactions_on("vm/sp2"))
        self.assertFalse(self.settings.reactions_on(None))

    def test_the_assistants_reactions_from_before_still_apply(self):
        """SHEP-48: SHEP-42 kept it as assistant.reactions: read where a layer has no agents.reactions (the
        window and the web app move it on their next change), in reactions_on and the Assistant's block."""
        self.write({"everywhere": {"assistant": {"reactions": False}}, "spaces": {"sp2": {"assistant": {"reactions": True}},
                                                                                 "sp3": {"assistant": {"reactions": True}, "agents": {"reactions": False}}}})
        self.assertFalse(self.settings.reactions_on("sp1"))
        self.assertTrue(self.settings.reactions_on("sp2"))
        self.assertFalse(self.settings.reactions_on("sp3"))
        self.assistant("t5", "sp2")
        self.assertIn("- Reactions: on", self.aset.session_note("t5"))
        self.assistant("t6", "sp3")
        self.assertIn("- Reactions: off (never react to the person's messages); set for this space", self.aset.session_note("t6"))
        self.write({"everywhere": {"assistant": {"reactions": False}, "agents": {"reactions": True}}})
        self.assertTrue(self.settings.reactions_on("sp1"))

    def test_the_block_by_default(self):
        self.assistant()
        note = self.aset.session_note("t5")
        self.assertTrue(note.startswith("Your settings: "))
        for label, words in [("Review", "off"), ("Merge", "ask the person first"), ("Proof", "on"), ("Worker default", "claude"),
                             ("Base branch", "the folder's checked-out branch"), ("Worktrees", "on"), ("Tasks at once", "10 per folder"),
                             ("Task notes", "none"), ("Autopilot", "off"), ("Reactions", "on"),
                             ("Accept when ready", "off (each Ready task waits for the person's Accept)"),
                             ("Feedback offers", "on (offer once to file a Shepherdr problem as an issue on eliasstravik/shepherdr")]:
            self.assertTrue(self.line(note, label).startswith(f"- {label}: {words}"), self.line(note, label))
        # nothing differs from Herdr's default: no line says who set it
        self.assertNotIn("; set for", note)
        self.assertNotIn("; your setting", note)
        self.assertEqual(len(note.split("\n")), 16)  # head, 14 lines (Suggested next message, Accept when ready, Delivery), the Reactions guide
        self.assertIn("- Delivery: merge (a Ready task is merged as Merge says)\n", note)
        self.assertIn("- Suggested next message: on (end each reply", note)

    def test_the_block_for_a_space_with_its_own(self):
        self.write({"everywhere": {"tasks": {"review_rounds": 2, "merge": "checks"}, "assistant": {"reactions": True}},
                    "spaces": {"sp1": {"tasks": {"base": "dev", "start_notes": "bun install", "max_running": 3, "worktrees": False},
                                       "worker": {"agent": "codex", "model": "gpt-5", "effort": "high"},
                                       "reviewer": {"agent": "claude", "model": "opus"},
                                       "assistant": {"reactions": False}},
                               "sp2": {"tasks": {"merge": "auto"}}}})
        self.auto["sp1"] = (True, "every 30 minutes", "Ship the beta")
        self.assistant()
        note = self.aset.session_note("t5")
        self.assertEqual(self.line(note, "Review"), "- Review: on, at most 2 rounds, must fix major and up (blocker, major), reviewer claude, model opus; set for this space")
        self.assertEqual(self.line(note, "Merge"), "- Merge: after checks (Herdr merges a ready task once its checks pass); your setting everywhere")
        self.assertEqual(self.line(note, "Proof"), "- Proof: on")
        worker = self.line(note, "Worker default")
        self.assertTrue(worker.startswith("- Worker default: codex, model gpt-5, effort high."))
        self.assertIn("Tasks you launch use your current provider", worker)
        self.assertTrue(worker.endswith("; set for this space"))
        self.assertIn("- Base branch: dev ", note)
        self.assertIn("- Worktrees: off (tasks work in the folder itself); set for this space", note)
        self.assertIn("- Tasks at once: 3 per folder", note)
        self.assertIn("- Task notes: start notes set", note)
        self.assertEqual(self.line(note, "Autopilot"), "- Autopilot: on, every 30 minutes, direction: Ship the beta; set for this space")
        self.assertIn("- Reactions: off", note)
        self.assertIn("never react", note.split("\n")[-1])
        self.assertNotIn("👀", note)
        labels = self.terminals["t5"]["labels"]
        self.assertEqual(labels["herdr.reactions"], "off")
        self.assertEqual(sorted(self.aset.parse(labels["herdr.settings"])),
                         sorted(["review", "merge", "auto_accept", "delivery", "proof", "agent", "base", "worktrees", "max_running", "notes", "autopilot", "reactions", "suggestions", "feedback"]))
        # another space inherits Everywhere's, with its own merge
        self.assistant("t6", "sp2")
        other = self.aset.session_note("t6")
        self.assertIn("- Merge: on its own (Herdr merges a ready task); set for this space", other)
        self.assertIn("- Reactions: on", other)
        self.assertIn("👀", other)

    def test_only_assistants_get_the_block_other_agents_reactions_only(self):
        self.terminals["t9"] = {"state": "live", "labels": {"herdr.task": "SHEP-1"}}
        note = self.aset.session_note("t9")
        self.assertNotIn("Your settings", note)
        from herdr_task.feedback import AGENT_NOTE
        self.assertEqual(note, self.aset.reactions.GUIDE + "\n" + AGENT_NOTE)  # and Feedback (SHEP-78), on by default
        self.assertEqual(self.terminals["t9"]["labels"], {"herdr.task": "SHEP-1", "herdr.reactions": "on"})
        self.assertEqual(self.aset.session_note("nope"), "")  # not a terminal here

    def test_the_hook_text_is_json_ready(self):
        import contextlib
        import io
        self.assistant()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.aset.cmd_session_note(type("A", (), {"terminal": "t5"})())
        ctx = json.loads('{"c":"base.' + out.getvalue() + '"}')["c"]
        self.assertTrue(ctx.startswith("base. Your settings: "))
        self.assertIn("\n- Review: off\n", ctx)
        self.assertIn('<hc react="👀"', ctx)

    def test_a_running_assistant_is_told_once_what_changed_in_one_message(self):
        self.assistant()
        self.aset.session_note("t5")
        quiet = {}
        self.aset.settings_pass({}, quiet)
        self.assertEqual(self.sent, [])  # told at its start already
        self.write({"everywhere": {"tasks": {"review_rounds": 3}}, "spaces": {"sp1": {"assistant": {"reactions": False}}}})
        report = {}
        self.aset.settings_pass(report, quiet)
        self.assertEqual(len(self.sent), 1)
        lines = self.sent[0][1].split("\n")
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r'^<herdr-setting name="review" value="on" scope="everywhere">Review is now on, at most 3 rounds[^<]*'
                                   r'; your setting everywhere\. Tasks you add from now on get it; running ones keep their brief\.</herdr-setting>$')
        self.assertRegex(lines[1], r'^<herdr-setting name="reactions" value="off" scope="space">Reactions are now off[\s\S]*<hc no-reply/>\.</herdr-setting>$')
        self.assertEqual(report["settings"], [{"to": "t5", "changed": ["review", "reactions"]}])
        self.assertEqual(self.terminals["t5"]["labels"]["herdr.reactions"], "off")

    def test_a_save_that_changes_nothing_for_it_says_nothing(self):
        self.write({"everywhere": {"tasks": {"merge": "checks"}}})
        self.assistant()
        self.aset.session_note("t5")
        # the same values saved again
        self.write({"everywhere": {"tasks": {"merge": "checks"}}})
        self.aset.settings_pass({}, {})
        # another space's change, and Everywhere's where this space sets its own
        self.write({"everywhere": {"tasks": {"merge": "checks"}}, "spaces": {"sp2": {"tasks": {"merge": "auto"}}}})
        self.aset.settings_pass({}, {})
        self.write({"everywhere": {"tasks": {"merge": "checks"}, "worker": {"agent": "codex"}},
                    "spaces": {"sp1": {"worker": {"agent": "claude", "model": "opus"}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)  # only the last: sp1's own agent
        self.assertIn('name="agent" value="claude/opus" scope="space"', self.sent[0][1])
        self.write({"everywhere": {"tasks": {"merge": "checks"}, "worker": {"agent": "codex"}},
                    "spaces": {"sp1": {"worker": {"agent": "claude", "model": "opus"}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)

    def test_back_to_the_default_says_so(self):
        self.write({"everywhere": {"tasks": {"proof": False}}})
        self.assistant()
        self.aset.session_note("t5")
        self.write({})
        self.aset.settings_pass({}, {})
        self.assertIn('<herdr-setting name="proof" value="on" scope="everywhere">Proof is now on; Herdr\'s default.', self.sent[0][1])

    def test_one_started_before_gets_the_whole_block_once_it_has_had_a_turn(self):
        self.assistant("t5", "sp1", **{"herdr.reactions": "on"})
        self.assistant("t6", "sp2")
        self.assistant("t7", "sp1", turn=0)  # just started: its hook tells it
        self.write({"spaces": {"sp2": {"assistant": {"reactions": True}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual([a for a, _ in self.sent], ["t5", "t6"])
        self.assertTrue(self.sent[0][1].startswith('<herdr-setting name="all">Your settings: '))
        self.assertNotIn("👀", self.sent[0][1])  # taught reactions already
        self.assertIn("👀", self.sent[1][1])
        self.assertNotIn("herdr.settings", self.terminals["t7"]["labels"])
        self.write({"spaces": {"sp2": {"assistant": {"reactions": True}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 2)

    def test_busy_with_the_person_tries_again_next_time(self):
        from unittest import mock
        self.assistant()
        self.aset.session_note("t5")
        self.write({"everywhere": {"tasks": {"merge": "auto"}}})
        with mock.patch.object(self.news, "news_send", lambda addr, text: False):
            self.aset.settings_pass({}, {})
        self.write({"everywhere": {"tasks": {"merge": "auto"}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)
        self.assertIn('name="merge" value="auto"', self.sent[0][1])

    def test_delivery_line_new_since_is_no_change_until_a_space_sets_it(self):
        """SHEP-7: an Assistant told its settings before Delivery existed isn't sent a notice for the new line while it says
        Herdr's default (Merge); a space setting Open PR tells it once, in its own words."""
        self.assistant()
        self.aset.session_note("t5")
        labels = self.terminals["t5"]["labels"]
        labels["herdr.settings"] = ",".join(x for x in labels["herdr.settings"].split(",") if not x.startswith("delivery:"))
        self.write({})
        self.aset.settings_pass({}, {})
        self.assertEqual(self.sent, [])
        self.assertIn("delivery:", self.terminals["t5"]["labels"]["herdr.settings"])  # noted, quietly
        self.write({"spaces": {"sp1": {"tasks": {"delivery": "open_pr", "pr_assign": "joao", "pr_review": "jarbas-local"}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)
        self.assertRegex(self.sent[0][1], r'^<herdr-setting name="delivery" value="open_pr" scope="space">Delivery is now open PR \(each '
                                          r"task's ready opens its pull request, assigns it to @joao, waits for Jarbas Local's approval of "
                                          r"its exact head and hands it to the person, never merged")

    def test_chat_tags_hide_the_message(self):
        """Every line is one <herdr-…> tag: the chat shows nothing of it (core/chat-log.js strips Herdr's tags)."""
        rs = self.aset.rows("sp1", {}, (False, "", ""))
        for line in self.aset.notice(rs).split("\n"):
            self.assertRegex(line, r'^<herdr-setting name="\w+" value="[^"]*" scope="\w+">[^\n]*</herdr-setting>$')


class NoStarPrompt(unittest.TestCase):
    """SHEP-225 (#981): the one-time "Enjoying Shepherdr?" GitHub star card (SHEP-79) is gone: no command, no module,
    no words in the Assistant's instructions; a settings file still holding its star_prompt reads as before."""

    def test_gone(self):
        self.assertFalse(os.path.exists(os.path.join(BIN, "herdr_task", "star.py")))
        r = subprocess.run([sys.executable, os.path.join(BIN, "herdr-task"), "star", "check"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("invalid choice", r.stderr)
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            words = f.read()
        self.assertNotRegex(words, r"herdr-task star\b|Enjoying Shepherdr|GitHub star")

    def test_an_old_settings_file_still_loads(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.settings as settings
        path = os.path.join(tempfile.mkdtemp(), "settings.json")
        with open(path, "w") as f:
            json.dump({"version": 1, "everywhere": {"star_prompt": {"asked": 1, "answer": "no"}, "tasks": {"merge": "checks"}}}, f)
        with mock.patch.object(settings, "SETTINGS", path):
            d = settings.read_settings()
        self.assertEqual(d["everywhere"]["tasks"]["merge"], "checks")


class Feedback(unittest.TestCase):
    """SHEP-78: an agent's report of a problem in Shepherdr itself returns at once and reaches its
    Assistant as a feedback news line; the Assistant offers once per problem, remembers the
    person's No, searches for a duplicate before filing and files a redacted issue. A throwaway
    store and settings file; hc and gh are faked, nothing is sent or filed. Made-up names only."""

    def setUp(self):
        import io
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.cli as cli
        import herdr_task.feedback as fb
        import herdr_task.launch as launch
        import herdr_task.settings as settings
        self.cli, self.fb, self.io, self.mock = cli, fb, io, mock
        self.queue = fb.queue_news  # the real one (faked below)
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "shepherdr.json")
        self.held, self.gh, self.issues = [], [], []
        self.caller = {"labels": {"herdr.task": "dev#7", "herdr.task.space": "sp1", "herdr.agent": "codex"}, "name": "shep-7-fix"}
        with open(os.path.join(self.dir, "dev.json"), "w") as f:
            json.dump({"prefix": "SHEP", "tasks": [{"id": 7, "title": "Fix login"}]}, f)

        def run(args, **_):
            self.gh.append(args)
            if args[1:3] == ["issue", "list"]:
                return subprocess.CompletedProcess(args, 0, json.dumps(self.issues), "")
            if "--body-file" in args:
                with open(args[args.index("--body-file") + 1]) as f:
                    self.body = f.read()
                return subprocess.CompletedProcess(args, 0, "https://github.com/acme/shep/issues/42\n", "")
            return subprocess.CompletedProcess(args, 1, "", "unexpected")

        for target, name, value in [
            (settings, "SETTINGS", self.file), (fb, "STATE", os.path.join(self.dir, ".feedback.json")), (fb, "STORE", self.dir),
            (fb, "me", lambda: ("t9", self.caller)), (fb, "run", run), (fb, "cli_version", lambda agent: "0.9.1"),
            (fb, "private_words", lambda: ["Jane Doe", "Jane", "janes-box"]), (fb, "shepherdr_version", lambda: "3.1.12"),
            (launch, "caller_space", lambda: (self.caller.get("labels") or {}).get("herdr.task.space") or (self.caller.get("labels") or {}).get("herdr.space")),
            (launch, "coordinator_in", lambda space: "t5" if space == "sp1" else None),
            (fb, "queue_news", lambda to, text: self.held.append((to, text, "news"))),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def settings(self, d):
        with open(self.file, "w") as f:
            json.dump(d, f)

    def assistant(self):
        self.caller = {"labels": {"herdr.role": "coordinator", "herdr.space": "sp1", "herdr.agent": "claude"}, "name": "assistant"}

    def say(self, *argv):
        import contextlib
        out, err = self.io.StringIO(), self.io.StringIO()
        with self.mock.patch.object(sys, "argv", ["herdr-task", "feedback", *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cli.main()
        return code, out.getvalue() + err.getvalue()

    def test_a_report_returns_at_once_and_reaches_the_assistant(self):
        import time
        t = time.time()
        code, out = self.say("The Accept card shows an empty diff", "--details", "Goal: accept SHEP-7. Expected: its 3 files.")
        self.assertLess(time.time() - t, 2)
        self.assertEqual(code, 0)
        self.assertIn("Carry on", out)
        self.assertEqual(len(self.held), 1)
        to, text, how = self.held[0]
        self.assertEqual((to, how), ("t5", "news"))
        self.assertRegex(text, r'^<herdr-news task="SHEP-7" event="feedback" key="[0-9a-f]{10}">SHEP-7 feedback: The Accept card shows an empty diff · '
                               r'Goal: accept SHEP-7\. Expected: its 3 files\. \(Fix login\)</herdr-news>$')
        # the same problem again (other small words): nothing more is sent
        code, out = self.say("the accept card shows the empty diff")
        self.assertIn("already has this one", out)
        self.assertEqual(len(self.held), 1)

    def test_the_chat_reads_it_as_a_news_row(self):
        self.say("Status lines vanish after a restart")
        js = ("const m = await import(process.argv[1]); const t = process.argv[2];"
            "const r = [...t.matchAll(/<herdr-news\\b([^>]*)>([\\s\\S]*?)<\\/herdr-news\\s*>/g)].length;"
            "const w = (await import(process.argv[3])).newsWords({ ref: 'SHEP-7', event: 'feedback', text: t.replace(/<[^>]*>/g, '') }, { title: 'Fix login' });"
            "console.log(JSON.stringify([r, w]));")
        out = subprocess.run(["node", "--input-type=module", "-e", js, os.path.join(ROOT, "core", "chat-log.js"), self.held[0][1],
                              os.path.join(ROOT, "core", "chat-view.js")], capture_output=True, text=True)
        if out.returncode:
            self.skipTest(out.stderr[-300:])
        n, words = json.loads(out.stdout)
        self.assertEqual(n, 1)
        self.assertEqual(words, {"mark": "other", "what": "feedback", "text": "Status lines vanish after a restart"})

    def test_off_in_settings_sends_nothing(self):
        self.settings({"spaces": {"sp1": {"agents": {"feedback": False}}}})
        code, out = self.say("Status lines vanish after a restart")
        self.assertEqual((code, self.held), (0, []))
        self.assertIn("off in Settings", out)
        self.assistant()
        self.assertIn("off in Settings", self.say("Status lines vanish after a restart")[1])
        self.assertIn("off in Settings", self.say("Status lines vanish after a restart", "--file", "--new")[1])
        self.assertEqual(self.gh, [])
        # Everywhere off, the space on: on there
        self.settings({"everywhere": {"agents": {"feedback": False}}, "spaces": {"sp1": {"agents": {"feedback": True}}}})
        self.assertTrue(self.fb.feedback_on("sp1"))
        self.assertFalse(self.fb.feedback_on("sp2"))

    def test_offered_once_and_no_is_remembered(self):
        self.assistant()
        code, out = self.say("Ready refuses a reviewed commit")
        self.assertIn('"Leave feedback for Shepherdr about Ready refuses a reviewed commit?"', out)
        self.assertIn("Already offered", self.say("ready refuses the reviewed commit")[1])
        self.assertIn("Remembered", self.say("Ready refuses a reviewed commit", "--no")[1])
        self.assertIn("said no", self.say("Ready refuses a reviewed commit")[1])
        self.caller = {"labels": {"herdr.task": "dev#7", "herdr.task.space": "sp1"}}
        self.assertIn("said no", self.say("Ready refuses a reviewed commit")[1])
        self.assertEqual(self.held, [])

    def test_only_an_assistant_files(self):
        code, out = self.say("Ready refuses a reviewed commit", "--file")
        self.assertEqual(code, 1)
        self.assertIn("Only an Assistant", out)
        self.assertEqual(self.gh, [])

    def test_a_duplicate_is_offered_before_filing(self):
        self.assistant()
        self.issues = [{"number": 12, "title": "Ready refuses reviewed commits", "url": "https://github.com/acme/shep/issues/12"}]
        code, out = self.say("Ready refuses a reviewed commit", "--file", "--happened", "It said no round was recorded.")
        self.assertIn("#12 Ready refuses reviewed commits", out)
        self.assertIn("--comment", out)
        self.assertEqual([a[1:3] for a in self.gh], [["issue", "list"]])
        self.assertIn("eliasstravik/shepherdr", self.gh[0])  # the default repo
        self.assertEqual(self.gh[0][self.gh[0].index("--search") + 1], "ready refuses reviewed commit")
        code, out = self.say("Ready refuses a reviewed commit", "--file", "--comment", "12", "--happened", "Again on 3.1.12.")
        self.assertEqual(self.gh[-1][:4], ["gh", "issue", "comment", "12"])
        self.assertIn("Commented: https://github.com/acme/shep/issues/42", out)
        self.assertIn("Already filed", self.say("Ready refuses a reviewed commit")[1])

    def test_the_issue_is_redacted_and_complete(self):
        self.assistant()
        self.settings({"everywhere": {"agents": {"feedback_repo": "https://github.com/acme/shep.git"}}})
        code, out = self.say(
            "Tasks panel loses a task's status line", "--file", "--surface", "web",
            "--goal", "Watch SHEP-7 from my phone.",
            "--happened", "Jane Doe saw it blank on janes-box.example.ts.net (100.101.1.2); log at /home/jane/.herdr/tasks/dev.json, "
                          "token ghp_abcdefghijklmnopqrstuvwxyz012345, GH_TOKEN=s3cr3t, mail jane@example.com\n" + "\n".join(f"log line {i}" for i in range(60)),
            "--tried", "Reloaded the page.", "--expected", "Its last status line.", "--fix", "Keep it in the store.",
            "--repro", "1. Start a task\n2. Restart the service")
        self.assertEqual(code, 0, out)
        self.assertIn("Filed: https://github.com/acme/shep/issues/42", out)
        create = self.gh[-1]
        self.assertEqual(create[:5], ["gh", "issue", "create", "--repo", "acme/shep"])
        self.assertEqual(create[create.index("--title") + 1], "Tasks panel loses a task's status line")
        b = self.body
        for head in ("## Goal", "## What happened", "## What was tried", "## Expected", "## Suggested fix", "## Steps to reproduce", "## Environment"):
            self.assertIn(head, b)
        for words in ("- Shepherdr: 3.1.12", "- Agent CLI: Claude Code 0.9.1", "- Used from: the web app", "1. Start a task", "… (cut)"):
            self.assertIn(words, b)
        for secret in ("Jane", "janes-box", "100.101.1.2", "/home/jane", "ghp_", "s3cr3t", "jane@example.com", "log line 40"):
            self.assertNotIn(secret, b)
        self.assertIn("~/.herdr/tasks/dev.json", b)
        self.assertIn("GH_TOKEN=<redacted>", b)

    def test_the_search_never_carries_a_secret(self):
        """The duplicate search leaves the machine too: its words are redacted first."""
        self.assistant()
        self.say("Login fails with GH_TOKEN=supersecret123 for Jane", "--file")
        q = self.gh[0][self.gh[0].index("--search") + 1]
        self.assertEqual(q, "login fails token")
        for w in ("supersecret123", "jane", "redacted", "name"):
            self.assertNotIn(w, q.lower())

    def test_filing_holds_no_lock_while_gh_runs(self):
        """A worker's report while the Assistant's gh call is slow: it still returns at once."""
        import fcntl
        self.assistant()
        locked = []

        def gh(args, **_):
            with open(self.fb.STATE + ".lock", "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked.append(False)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                except OSError:
                    locked.append(True)
            return subprocess.CompletedProcess(args, 0, "[]" if args[1:3] == ["issue", "list"] else "https://github.com/acme/shep/issues/9\n", "")
        with self.mock.patch.object(self.fb, "run", gh):
            code, out = self.say("Status lines vanish after a restart", "--file")
        self.assertIn("Filed: https://github.com/acme/shep/issues/9", out)
        self.assertTrue(locked and not any(locked), locked)  # every search and the create ran with the lock free
        self.assertIn("Already filed: https://github.com/acme/shep/issues/9", self.say("Status lines vanish after a restart")[1])

    def test_never_filed_twice(self):
        """Filed (or a comment added): another --file of the same problem files nothing; one under way
        holds a second off; one that found duplicates or failed leaves it as it was."""
        self.assistant()
        self.issues = [{"number": 12, "title": "Status lines vanish", "url": "https://github.com/acme/shep/issues/12"}]
        self.say("Status lines vanish after a restart", "--file")  # duplicates: nothing filed, nothing held
        self.assertNotIn("filing", open(self.fb.STATE).read())
        self.say("Status lines vanish after a restart", "--file", "--comment", "12")
        n = len(self.gh)
        for again in (["--new"], ["--comment", "12"]):
            code, out = self.say("Status lines vanish after a restart", "--file", *again)
            self.assertIn("Already filed", out)
        self.assertEqual(len(self.gh), n)
        with self.fb.problems() as ps:
            ps[self.fb.key_of("Ready hangs")] = {"line": "Ready hangs", "state": "filing", "at": self.fb.now()}
        self.assertIn("being filed right now", self.say("Ready hangs", "--file", "--new")[1])
        # a report or an offer while it's filed leaves it marked: a second --file still files nothing
        self.assertIn("filing this one right now", self.say("Ready hangs")[1])
        self.caller = {"labels": {"herdr.task": "dev#7", "herdr.task.space": "sp1"}}
        self.assertIn("filing this one right now", self.say("Ready hangs")[1])
        self.assistant()
        self.assertIn("being filed right now", self.say("Ready hangs", "--file", "--comment", "12")[1])
        self.assertEqual((len(self.gh), self.held), (n, []))

    def test_a_report_queues_in_the_background(self):
        """The news line goes to a detached herdr-task (_hold-news): a report never waits on the held messages' lock."""
        calls = []
        with self.mock.patch.object(self.fb.subprocess, "Popen", lambda args, **kw: calls.append((args, kw))):
            self.queue("t5", "<herdr-news …>")
        (args, kw), = calls
        self.assertEqual(args[-3:], ["_hold-news", "t5", "<herdr-news …>"])
        self.assertTrue(kw["start_new_session"])

    def test_a_workers_details_and_cli_go_in_the_issue(self):
        self.say("Status lines vanish after a restart", "--details", "Restarted the service; every status line went blank.")
        self.assistant()
        self.say("Status lines vanish after a restart", "--file", "--new", "--dry-run")
        self.assertEqual(self.gh, [])
        code, out = self.say("Status lines vanish after a restart", "--file", "--new")
        self.assertIn("every status line went blank", self.body)
        self.assertIn("- Agent CLI: Codex 0.9.1", self.body)

    def test_autopilot_notes_it_for_later(self):
        self.assistant()
        self.assertIn("Noted", self.say("Status lines vanish after a restart", "--later")[1])
        self.assertIn("later  Status lines vanish after a restart", self.say("--list")[1])

    def test_every_role_is_told(self):
        from herdr_task import templates, reactions, autopilot
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            a = f.read()
        for words in ("## Feedback for Shepherdr", "Leave feedback for Shepherdr about", "--no", "--later", "duplicate", "--comment", "in the middle of something urgent"):
            self.assertIn(words, a)
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            self.assertIn(templates.FEEDBACK_RULE.strip(), f.read())
        self.assertIn(templates.FEEDBACK_RULE, templates.WORKER_MD)
        self.assertIn(templates.WORKER_MD_BEFORE_FEEDBACK, templates.OLD_WORKERS)
        with open(os.path.join(ROOT, "templates", "reviewer.md")) as f:
            self.assertIn(templates.REVIEWER_FEEDBACK.strip(), f.read())
        self.assertIn("herdr-task feedback", self.fb.AGENT_NOTE)
        with open(os.path.join(BIN, "herdr_task", "autopilot.py")) as f:
            self.assertIn("herdr-task feedback", f.read())
        self.assertIn("feedback", __import__("herdr_task.launch", fromlist=["OWN"]).OWN)


class OwnSubagentPermission(unittest.TestCase):
    """Replay provider requests against a fake local hc. Only get is reachable in the fixture."""

    def setUp(self):
        from contextlib import ExitStack
        from unittest import mock
        import socket
        sys.path.insert(0, BIN)
        from herdr_task import base, launch
        self.launch, self.mock = launch, mock
        resources = ExitStack()
        self.addCleanup(resources.close)
        work = resources.enter_context(tempfile.TemporaryDirectory(prefix="shep-", dir="/tmp"))
        listener = resources.enter_context(socket.socket(socket.AF_UNIX))
        endpoint = os.path.join(work, "core.sock")
        listener.bind(endpoint)
        self.hc = os.path.join(work, "hc")
        self.state = os.path.join(work, "terminals.json")
        with open(self.hc, "w") as f:
            f.write(f"#!{sys.executable}\n"
                    "import json, os, sys\n"
                    "assert len(sys.argv) == 4 and sys.argv[1] == 'get' and sys.argv[3] == '--json'\n"
                    "with open(os.environ['TEST_HC_STATE']) as f:\n"
                    "    row = json.load(f).get(sys.argv[2])\n"
                    "if row is None: sys.exit(1)\n"
                    "if os.environ.get('TEST_HC_OTHER_CORE') and not os.environ.get('HC_SOCKET'):\n"
                    "    row['created_ms'] += 1\n"
                    "print(json.dumps(row))\n")
        os.chmod(self.hc, 0o755)
        resources.enter_context(mock.patch.dict(os.environ, {
            "PATH": work + os.pathsep + os.environ["PATH"], "HC_TERMINAL_ID": "t3",
            "HC_TERMINAL_SOCKET": endpoint, "HERDR_BROWSER_TASK": "demo#1", "TEST_HC_STATE": self.state,
        }))
        resources.enter_context(mock.patch.object(base, "real_home", return_value=os.environ["HOME"]))
        worker = {"herdr.task": "demo#1", "herdr.task.space": "sp1"}
        reviewer = {"herdr.task": "demo#1", "herdr.role": "reviewer"}
        self.rows = {
            "t3": dict(address="t3", state="live", pid=100, created_ms=1000, labels=worker),
            "t4": dict(address="t4", state="live", parent="t3", labels=reviewer),
            "t5": dict(address="t5", state="live", parent="t2", labels=reviewer),
            "t6": dict(address="t6", state="live", parent="t3", labels={**reviewer, "herdr.task": "demo#2"}),
            "t7": dict(address="t7", state="live", parent="t3", labels={**reviewer, "herdr.task.space": "sp2"}),
            "t8": dict(address="t8", state="finished", parent="t3", labels=reviewer),
            "t9": dict(address="t9", state="live", parent="t3", labels=worker),
            "foreign-review": dict(address="t5", state="live", parent="t2", labels=reviewer),
        }

    def permission(self, command, codex=True, tool="Bash"):
        import argparse
        import io
        with open(self.state, "w") as f:
            json.dump(self.rows, f)
        req = dict(hook_event_name="PermissionRequest", tool_name=tool, tool_input={"command": command})
        if codex:
            req["turn_id"] = "turn-1"
        else:
            req["permission_suggestions"] = []
        raw, out = io.BytesIO(json.dumps(req).encode()), io.StringIO()
        with self.mock.patch.object(sys, "stdin", self.mock.Mock(buffer=raw)), \
                self.mock.patch.object(sys, "stdout", out), \
                self.mock.patch.object(self.launch, "ask_card", return_value='{"card": true}'):
            self.launch.cmd_allow(argparse.Namespace(command="/x/herdr-task", sandboxed=codex))
        return json.loads(out.getvalue())

    def assert_allowed(self, command, **kwargs):
        self.assertEqual(self.permission(command, **kwargs), self.launch.SHARED_ALLOW, command)

    def assert_asks(self, command, **kwargs):
        self.assertEqual(self.permission(command, **kwargs), {"card": True}, command)

    def test_live_actual_child_cleanup_in_both_hooks(self):
        for codex in (True, False):
            for command in ("hc get t4 --json", "hc wait t4 --timeout 600", "hc read --lines 400 t4",
                            f"{self.hc} kill t4", "hc interrupt t4 --timeout 10", "hc rm t8"):
                with self.subTest(codex=codex, command=command):
                    self.assert_allowed(command, codex=codex)

    def test_cannot_manage_another_terminal_by_address_or_name(self):
        for target in ("t3", "t5", "t6", "t7", "t9", "t10", "foreign-review", "demo-1-review", "vm/t4"):
            self.assert_asks(f"hc kill {target}")
        self.rows["t10"] = self.rows["t4"]  # A name lookup claiming the wrong address.
        self.assert_asks("hc kill t10")

    def test_malformed_or_unrelated_requests_reach_normal_approval(self):
        for command in ("hc kill", "hc kill t4 t8", "hc kill t4 --on elsewhere", "hc wait --children all t4",
                        "hc wait t4 --timeout nope", "hc read t4 --lines 1 --lines 2", "hc rm t4",
                        "hc send t4 hi", "kill 123", "/tmp/hc kill t4", "hc kill t4 && git status",
                        "hc kill t4\nhc kill t5", "hc kill \"$CHILD\"", "hc kill t4 >out",
                        "HC_SOCKET=/tmp/other hc kill t4", "hc kill 't4", "hc kill t4*",
                        ["/not/a/shell", "-lc", "hc kill t4"], ["hc", "kill", None]):
            self.assert_asks(command)
        self.assert_asks("hc kill t4", tool="mcp__example__command")
        self.assert_allowed(["/bin/zsh", "-lc", "hc kill t4"])
        self.assert_allowed([self.hc, "kill", "t4"])

    def test_unknown_ownership_falls_through(self):
        for key in ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HERDR_BROWSER_TASK"):
            with self.mock.patch.dict(os.environ, {key: ""}):
                self.assert_asks("hc kill t4")
        del self.rows["t4"]["parent"]
        self.assert_asks("hc kill t4")

    def test_command_and_hook_must_use_the_same_core(self):
        # The shared guard allows Linux's default socket even if the worker's own socket differs.
        linux_default = f"/run/user/{os.getuid()}/herdr-core/default.sock"
        for env in ({"HC_SOCKET": linux_default}, {"HC_SOCKET": "/tmp/another-core.sock"}, {"TEST_HC_OTHER_CORE": "1"}):
            with self.mock.patch.dict(os.environ, env):
                self.assert_asks("hc kill t4")
        with self.mock.patch.dict(os.environ, {"HC_SOCKET": os.environ["HC_TERMINAL_SOCKET"]}):
            self.assert_allowed("hc kill t4")


class CodexAsksOnTheCard(unittest.TestCase):
    """SHEP-91: a Codex worker's PermissionRequest hook (`herdr-task _allow`) allows its own commands, and hands anything
    else to the chat's card (ask-hook.sh, marked HERDR_ASK_CHAINED), waiting as long as the card does."""

    def run_allow(self, command, hook, home=None):
        app = tempfile.mkdtemp()
        if hook is not None:
            os.makedirs(os.path.join(app, "mods", "chat"))
            with open(os.path.join(app, "mods", "chat", "ask-hook.sh"), "w") as f:
                f.write(hook)
        code = ("import sys, types, argparse; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.launch import cmd_allow; cmd_allow(argparse.Namespace(command='/x/herdr-task'))")
        req = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "turn_id": "t1"})
        # its own HOME too: else, with no hook in the app home, cmd_allow falls back to ~/.local/share/herdr/ask's
        # copy, and the real one files a real card for this test and waits on it forever (SHEP-147)
        env = {**os.environ, "HERDR_APP_HOME": app, "HOME": home or app}
        env.pop("HERDR_ASK_CHAINED", None)
        return subprocess.run([sys.executable, "-c", code, BIN], input=req, capture_output=True, text=True, env=env)

    def test_its_own_command_never_asks(self):
        out = self.run_allow("/x/herdr-task status SHEP-1 hi", 'echo "should not run"')
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"], {"behavior": "allow"}, out.stderr)

    def test_anything_else_goes_to_the_card(self):
        card = ('[ "$HERDR_ASK_CHAINED" = 1 ] || exit 0; grep -q "rm -rf build" || exit 0; '
                'echo \'{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"no"}}}\'')
        out = self.run_allow("rm -rf build", card)
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "no"}, out.stderr)
        # no card answer (answered in the terminal, or no chat hook installed): no decision, Codex asks itself
        self.assertEqual(self.run_allow("rm -rf build", "exit 0").stdout, "")
        self.assertEqual(self.run_allow("rm -rf build", None).stdout, "")

    def test_without_an_app_hook_the_synced_copy_answers(self):
        """SHEP-147: a machine that only runs tasks has no app-home hook; cmd_allow falls back to the copy a sync left in
        ~/.local/share/herdr/ask. It is HOME's own: a test's HOME, never the person's real one."""
        home = tempfile.mkdtemp()
        ask = os.path.join(home, ".local", "share", "herdr", "ask")
        os.makedirs(ask)
        with open(os.path.join(ask, "ask-hook.sh"), "w") as f:
            f.write('[ "$HERDR_ASK_CHAINED" = 1 ] || exit 0; '
                    'echo \'{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"synced"}}}\'')
        out = self.run_allow("rm -rf build", None, home=home)
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"]["message"], "synced", out.stderr)
        # neither: nothing answers, and no other home's copy is asked
        self.assertEqual(self.run_allow("rm -rf build", None, home=tempfile.mkdtemp()).stdout, "")
        # this run itself: a throwaway HOME, so no test can reach the real copy (test/home_guard.py)
        self.assertNotEqual(os.path.realpath(os.path.expanduser("~")), home_guard.REAL)

    def test_a_claude_worker_asks_on_the_card_too(self):
        # SHEP-139: a Claude worker's question tool (AskUserQuestion) reached the card only where ~/.claude/settings.json
        # had Herdr's hook: a machine that only runs tasks (synced herdr-task, no Herdr app) showed just "Open terminal".
        # Its launch now carries the same hook as Codex's, in its --settings, once, beside what was there.
        sys.path.insert(0, BIN)
        from herdr_task import launch
        argv = launch.own_argv(["claude", "--settings", json.dumps({"fastMode": False, "hooks": {"Stop": [{"hooks": []}]}}), "go"])
        st = json.loads(argv[argv.index("--settings") + 1])
        [entry] = st["hooks"]["PermissionRequest"]
        self.assertIn(" _allow --command ", entry["hooks"][0]["command"])
        self.assertEqual(entry["hooks"][0]["timeout"], launch.ASK_TIMEOUT)
        self.assertFalse(st["fastMode"])
        self.assertIn("Stop", st["hooks"])
        # resumed (its argv given again): still one hook, and its allow rules not repeated
        again = launch.own_argv(argv)
        st2 = json.loads(again[again.index("--settings") + 1])
        self.assertEqual(len(st2["hooks"]["PermissionRequest"]), 1)
        self.assertEqual(st2["permissions"]["allow"], st["permissions"]["allow"])
        # no --settings of its own: one is added
        plain = launch.own_argv(["claude", "go"])
        self.assertIn("PermissionRequest", json.loads(plain[2])["hooks"])

    def test_the_card_hook_where_only_tasks_run(self):
        # no Herdr app home here: the copy a sync left in ~/.local/share/herdr/ask is the card's hook
        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, ".local", "share", "herdr", "ask"))
        hook = os.path.join(home, ".local", "share", "herdr", "ask", "ask-hook.sh")
        with open(hook, "w") as f:
            f.write("exit 0\n")
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.launch import ask_hook; print(ask_hook())")
        env = {**os.environ, "HOME": home, "HERDR_APP_HOME": os.path.join(home, "none")}
        out = subprocess.run([sys.executable, "-c", code, BIN], capture_output=True, text=True, env=env)
        self.assertEqual(out.stdout.strip(), hook, out.stderr)

    def test_a_sync_takes_the_card_hook_along(self):
        sys.path.insert(0, BIN)
        from herdr_task import machines
        app = tempfile.mkdtemp()
        os.makedirs(os.path.join(app, "mods", "chat"))
        for name in ("ask-hook.sh", "ask-end.py", "ask-auto.py"):
            with open(os.path.join(app, "mods", "chat", name), "w") as f:
                f.write(f"# {name}\n")
        from unittest import mock
        with mock.patch.object(machines, "APP_HOME", app):
            files = {f["path"]: f for f in machines.manifest()["files"]}
        self.assertEqual(files[".local/share/herdr/ask/ask-hook.sh"]["data"], b"# ask-hook.sh\n")
        self.assertEqual(files[".local/share/herdr/ask/ask-hook.sh"]["mode"], 0o755)
        self.assertIn(".local/share/herdr/ask/ask-end.py", files)
        self.assertIn(".local/share/herdr/ask/ask-auto.py", files)

    def test_codex_waits_as_long_as_the_card(self):
        sys.path.insert(0, BIN)
        from herdr_task import launch
        argv = launch.own_argv(["codex", "--sandbox", "workspace-write"])
        self.assertIn(f"timeout={launch.ASK_TIMEOUT}", argv[2])
        self.assertEqual(launch.ASK_TIMEOUT, 1800)

    def test_a_codex_workers_proof_and_commits_never_ask(self):
        """#866: Codex's sandbox can't write Shepherdr's stores nor git's data, so a Codex worker runs its proof and
        commits escalated: its own hook allows exactly those (not a Claude worker's, nor anything chained or riskier)."""
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import launch
        with mock.patch.object(launch.shutil, "which", lambda n: None):
            own = lambda c, sb=True: launch.own_command("/x/herdr-task", c, sb)  # noqa: E731
            for c in ("herdr-artifact publish /tmp/p --title 'X · Proof'", "herdr-artifact guide", "herdr-artifact update a-1 /tmp/p",
                      "git add calc.py", "git commit -m 'Fix add'", "/x/herdr-task ready SHEP-1 --summary hi"):
                self.assertTrue(own(c), c)
            for c in ("herdr-artifact publish /tmp/p --custom", "herdr-artifact rm a-1", "git push", "git -c core.hooksPath=/tmp commit",
                      "git -C /elsewhere commit -m x", "git add . && git commit -m x", "git commit -m \"$(id)\"", "rm -rf build"):
                self.assertFalse(own(c), c)
            self.assertFalse(own("git commit -m x", False))
            self.assertFalse(own("herdr-artifact publish /tmp/p", False))
        # Its review launch still accepts only the Reviewer line's read-only command.
        from herdr_task.settings import reviewer_command
        rv = reviewer_command("codex", folder=tempfile.mkdtemp())
        with mock.patch.dict(os.environ, {"HERDR_BROWSER_TASK": "demo#1"}):
            own = lambda c, sb=True: launch.own_command("/x/herdr-task", c, sb)  # noqa: E731
            yes = [f"hc run --bg --name demo-1-review --label \"herdr.task=$HERDR_BROWSER_TASK\" --label herdr.role=reviewer "
                   f"--label herdr.agent=codex -- {rv} 'Review it: \"ok\" & $x'",
                   "hc run --bg --name demo-1-review -- claude --permission-mode plan --model opus 'review'"]
            no = ["hc run --bg --name demo-1-review -- claude --permission-mode plan --dangerously-skip-permissions x",
                  "hc run --bg --name demo-1-review -- codex --no-daemon --sandbox read-only --ask-for-approval never "
                  "-c sandbox_mode=\"danger-full-access\" x",
                  "hc run --bg --name demo-1-review -- sh -c 'rm -rf /'", "hc run --bg --name x -- claude --permission-mode plan x",
                  "hc kill demo-1-review", "hc send demo-1-review hi"]
            for c in yes:
                self.assertTrue(own(c), c)
            for c in no:
                self.assertFalse(own(c), c)
            self.assertFalse(own(yes[0], False))
        argv = launch.own_argv(["codex", "-s", "workspace-write"])
        self.assertIn(" _allow --command ", argv[2])
        self.assertIn(" --sandboxed", argv[2])
        claude = json.loads(launch.own_argv(["claude", "go"])[2])["hooks"]["PermissionRequest"][0]["hooks"][0]["command"]
        self.assertNotIn("--sandboxed", claude)

    def test_a_codex_worker_never_stops_on_trust_this_folder(self):
        """#866: a Codex worker in a folder Codex hasn't seen sat at "Trust this folder?", nobody at the keys."""
        sys.path.insert(0, BIN)
        from herdr_task import launch
        d = os.path.realpath(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", d], check=True)
        argv = launch.own_argv(["codex", "-s", "workspace-write"], d)
        self.assertIn("projects={%s={trust_level=\"trusted\"}}" % json.dumps(d), argv)
        # given already (the person's own argv): left as it is
        mine = ["codex", "-c", "projects={}"]
        self.assertEqual(sum(str(a).startswith("projects") for a in launch.own_argv(mine, d)), 1)
        self.assertFalse(any(str(a).startswith("projects") for a in launch.own_argv(["codex"])))

    def test_a_codex_worker_never_stops_on_shepherdrs_own_hooks(self):
        """#977: Shepherdr's chat hooks in ~/.codex/hooks.json, new or updated, stopped a resumed Codex worker at
        "Hooks need review" while the task showed Working. Its launch trusts exactly those, as Codex hashes them
        (the hash below is what real Codex 0.163 wrote to config.toml on "Trust all")."""
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import launch
        home = tempfile.mkdtemp()
        note = "sh '/x/mods/chat/session-note.sh'"
        with open(os.path.join(home, "hooks.json"), "w") as f:
            json.dump({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": note, "timeout": 10}]}],
                                 "PermissionRequest": [{"hooks": [{"type": "command", "command": "sh mine.sh", "timeout": 5}]},
                                                       {"hooks": [{"type": "command", "command": "sh '/x/mods/chat/ask-hook.sh'",
                                                                   "timeout": 1800}]}]}}, f)
        with mock.patch.dict(os.environ, {"CODEX_HOME": home}):
            argv = launch.own_argv(["codex", "-s", "workspace-write"])
        [state] = [a for a in argv if str(a).startswith("hooks.state=")]
        self.assertIn('%s={trusted_hash="sha256:27e15e7a6fd4251f1d46d945ad404948371404ab0a0d725f899e178a8417bbb4"}'
                      % json.dumps(home + "/hooks.json:session_start:0:0"), state)
        self.assertIn(json.dumps(home + "/hooks.json:permission_request:1:0"), state)
        self.assertNotIn(":permission_request:0:0\"={", state.replace("/<session-flags>/config.toml:permission_request:0:0", ""))
        self.assertIn('"/<session-flags>/config.toml:permission_request:0:0"', state)  # its own -c hook, as before
        # no hooks.json: only its own -c hook
        with mock.patch.dict(os.environ, {"CODEX_HOME": tempfile.mkdtemp()}):
            [state] = [a for a in launch.own_argv(["codex"]) if str(a).startswith("hooks.state=")]
        self.assertEqual(state.count("trusted_hash"), 1)

    def test_a_claude_worker_never_compacts_while_idle(self):
        """#1021: a Ready Claude worker flipped to Working about hourly: Claude Code's idle compaction is a turn."""
        sys.path.insert(0, BIN)
        from herdr_task import launch
        st = json.loads(launch.own_argv(["claude", "go"])[2])
        self.assertIs(st["idleCompaction"], False)
        mine = launch.own_argv(["claude", "--settings", json.dumps({"idleCompaction": True}), "go"])
        self.assertIs(json.loads(mine[2])["idleCompaction"], True)  # the person's own argv says otherwise: theirs

class CodexTaskHelp(unittest.TestCase):
    def setUp(self):
        import shlex
        import shutil
        from pathlib import Path
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import launch

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        home = Path(scratch.name).resolve()
        app = home / ".config/herdr-app"
        self.entry = app / "mods/tasks/bin/herdr-task"
        shutil.copytree(BIN, self.entry.parent, ignore=shutil.ignore_patterns("__pycache__"))
        self.alias = home / ".local/bin/herdr-task"
        self.alias.parent.mkdir(parents=True)
        self.alias.symlink_to(self.entry)
        self.denied = {"behavior": "deny", "message": "card fixture"}
        card = app / "mods/chat/ask-hook.sh"
        card.parent.mkdir()
        card.write_text("[ \"$HERDR_ASK_CHAINED\" = 1 ] || exit 0\n"
                        f"printf '%s\\n' {shlex.quote(json.dumps(self.response(self.denied)))}\n")
        self.env = {**os.environ, "HOME": str(home), "HERDR_APP_HOME": str(app), "SHEPHERDR_NO_MIGRATE": "1"}
        self.env.pop("HERDR_TASK_HOOK_LOG", None)
        with mock.patch.object(launch, "ENTRY", str(self.entry)):
            self.hook = shlex.split(launch.ask_command(str(self.entry), sandboxed=True))
            self.alias_hook = shlex.split(launch.ask_command(str(self.alias), sandboxed=True))

    @staticmethod
    def response(decision):
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}

    def permission(self, command, hook=None):
        request = {"hook_event_name": "PermissionRequest", "session_id": "session-1", "turn_id": "turn-1",
                   "transcript_path": "", "cwd": ROOT, "permission_mode": "default", "tool_name": "Bash",
                   "tool_input": {"command": command, "description": "Check the task CLI help"}}
        result = subprocess.run(hook or self.hook, input=json.dumps(request), capture_output=True, text=True,
                                check=True, env=self.env, timeout=5)
        return json.loads(result.stdout)

    def test_local_top_level_help_is_allowed(self):
        allow = self.response({"behavior": "allow"})
        for path, hook in ((self.alias, self.hook), (self.alias, self.alias_hook), (self.entry, self.hook)):
            for flag in ("-h", "--help"):
                command = f"{path} {flag}"
                with self.subTest(command=command, hook=hook):
                    self.assertEqual(self.permission(command, hook), allow)
        self.assertEqual(self.permission(f"{self.entry} status SHEP-1 working"), allow)

    def test_other_commands_still_reach_the_card(self):
        other = self.alias.with_name("other-herdr-task")
        other.symlink_to(self.entry)
        for command in ("herdr-task --help", f"{other} --help", f"{self.alias} --version",
                        f"{self.alias} cursor-chat --help", f"{self.alias} --on vm --help",
                        f"{self.alias} --help extra", f"{self.alias} --help && pwd", f"{self.alias} -h\npwd",
                        f"{self.alias} --help >out", f'{self.alias} "--help$(pwd)"', f"\u00a0{self.alias} --help",
                        "git merge-tree --write-tree --name-only --no-messages HEAD origin/master"):
            with self.subTest(command=command):
                self.assertEqual(self.permission(command), self.response(self.denied))
        self.alias.unlink()
        self.alias.symlink_to(self.entry.with_name("different-entry"))
        self.assertEqual(self.permission(f"{self.alias} --help", self.alias_hook), self.response(self.denied))

    def test_top_level_help_does_not_migrate_state(self):
        import contextlib
        import io
        import runpy
        from unittest import mock
        from herdr_task import layout

        for flag in ("-h", "--help"):
            with self.subTest(flag=flag), mock.patch.object(sys, "argv", [str(self.entry), flag]), \
                    mock.patch.object(layout, "ensure", return_value="newer") as migrate, \
                    contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(self.entry), run_name="__main__")
            self.assertEqual(stopped.exception.code, 0)
            self.assertIn("usage: herdr-task", out.getvalue())
            migrate.assert_not_called()


class CodexAutoWorker(unittest.TestCase):
    def test_native_flag_requires_support_for_fresh_start_and_resume(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import launch, revive, settings

        def probe(argv, **kwargs):
            reply = "      --approve-for-me\n" if len(argv) == 2 or resume_support else "  -s, --sandbox <MODE>\n"
            return subprocess.CompletedProcess(argv, 0, reply)

        pick = {"agent": "codex", "model": "gpt-x", "effort": "high", "perm": "auto"}
        with mock.patch.object(settings.shutil, "which", return_value="/fake/codex"), mock.patch.object(settings.subprocess, "run", side_effect=probe):
            resume_support = False
            old = settings.argv_for(pick)
            self.assertEqual(old[-4:], ["-s", "workspace-write", "-a", "on-request"])
            self.assertNotIn("--approve-for-me", old)

            resume_support = True
            auto = settings.argv_for(pick)
            self.assertEqual(auto, ["codex", "--no-daemon", "-m", "gpt-x", "-c", 'model_reasoning_effort="high"',
                                    "-c", 'service_tier="default"', "--approve-for-me"])
            resumed = launch.resume_argv(auto, "S1")
            self.assertEqual(resumed, ["codex", "resume", *auto[1:], "S1"])
            self.assertEqual(revive.base_argv(resumed), ("codex", auto))
            self.assertEqual(revive.resume_argv("codex", auto, "S2"), ["codex", "resume", *auto[1:], "S2"])
            for mode, flag in (("read-only", "read-only"), ("full", "--dangerously-bypass-approvals-and-sandbox")):
                other = settings.argv_for({**pick, "perm": mode})
                self.assertIn(flag, other)
                self.assertNotIn("--approve-for-me", other)
                self.assertEqual(other[-2:], ["-c", 'approvals_reviewer="user"'])

    def test_existing_explicit_argv_remains_the_persons_choice(self):
        sys.path.insert(0, BIN)
        from herdr_task import settings
        raw = ["codex", "-a", "never", "-s", "read-only"]
        self.assertEqual(settings.argv_for({"agent": "codex", "perm": "auto", "argv": raw}), raw)


class TaskFlow(unittest.TestCase):
    """SHEP-170's task flow fixes, in a throwaway git repo and store; hc and gh are never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        self.commands, self.mock = commands, mock
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", self.main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", k, v)
        self.commit(self.main, "base")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1", wt, "HEAD")
        self.live = []
        self.said = []
        self.store = Store([{"id": 1, "title": "Flow", "state": "running", "mode": "worktree", "worktree": wt,
                             "branch": "task/1", "base": "main", "start": self.git(wt, "rev-parse", "HEAD"), "agents": [],
                             "started": 1}])
        self.store.loc["folder"] = self.main
        self.task = self.store.data["tasks"][0]
        self.patch(commands, "open_store", lambda args, write=True: self.store)
        self.patch(commands, "view", lambda s, t, live=None: dict(t))
        self.patch(commands, "say", lambda args, v, text: self.said.append(text))
        self.patch(commands, "live_agents", lambda key: self.live)
        self.patch(commands, "detail", lambda k: k)

    def patch(self, mod, name, value):
        p = self.mock.patch.object(mod, name, value)
        p.start()
        self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words, file=None):
        if file:
            with open(os.path.join(cwd, file), "a") as f:
                f.write(words + "\n")
            self.git(cwd, "add", file)
        self.git(cwd, "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def args(self, **kw):
        import argparse
        return argparse.Namespace(**{"id": "SHEP-1", "json": True, "folder": None, **kw})

    def test_switch_moves_the_task_to_the_given_space(self):
        """#837: an explicit --space wins over the old agent's herdr.task.space label."""
        self.task["space"] = "sp-a"
        self.live = [{"address": "t1", "status": {"state": "working"}, "labels": {"herdr.task.space": "sp-a"}}]
        got = []
        self.patch(self.commands, "agent_running", lambda k: True)
        self.patch(self.commands, "refresh_sessions", lambda *a: None)
        self.patch(self.commands, "run", lambda *a, **k: None)
        self.patch(self.commands, "start_again", lambda s, t, space, *a, **k: (got.append(space), ({"address": "t2", "agent": "claude"}, False))[1])
        self.commands.cmd_switch(self.args(space="sp-b", agent="claude", argv=None, parent="t9", keep=False))
        self.assertEqual(got, ["sp-b"])
        got.clear()
        self.commands.cmd_switch(self.args(space=None, agent="claude", argv=None, parent=None, keep=False))
        self.assertEqual(got, ["sp-a"])  # none given: the old agent's own space

    def switch_events(self, me=None):
        """cmd_switch with the old agent t1 mid-turn on session S1: what it ran, in order."""
        self.live = [{"address": "t1", "status": {"state": "working"}, "labels": {"herdr.task.space": "sp-a"}}]
        self.task["agents"] = [{"address": "t1", "agent": "claude", "argv": ["claude"], "at": 1, "session": "S1"}]
        events = []
        self.patch(self.commands, "agent_running", lambda k: True)
        self.patch(self.commands, "refresh_sessions", lambda *a: None)
        self.patch(self.commands, "stop_note", lambda *a, **k: None)
        self.patch(self.commands, "unarchive", lambda *a: None)
        self.patch(self.commands, "parent_for", lambda parent, space: parent)
        self.patch(self.commands, "run", lambda argv, **k: events.append(("run", argv)))

        def launch(s, t, argv, space, message=None, parent=None, resume=None, role=None):
            events.append(("launch", resume, message))
            return {"address": "t2", "agent": "claude", "argv": argv}
        self.patch(self.commands, "launch", launch)
        env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
        if me:
            env["HC_TERMINAL_ID"] = me
        with self.mock.patch.dict(os.environ, env, clear=True):
            self.commands.cmd_switch(self.args(space=None, agent=None, argv='["claude", "--model", "opus"]', parent=None,
                                               keep=False))
        return events

    def test_switch_ends_the_old_agent_before_resuming_its_session(self):
        """SHEP-211: switch resumed the old agent's session while the old agent was mid-turn, then killed it: the
        new agent sat on "Interrupted" with no message (a false "needs you"). Now the old one ends first, and the
        resumed session gets a first message to carry on."""
        events = self.switch_events()
        self.assertEqual(events[0], ("run", ["hc", "kill", "t1"]))
        self.assertEqual([e[0] for e in events], ["run", "launch"])
        _, resume, message = events[1]
        # #1056: the mode a new session would get (none set on this home: default), not the old session's
        self.assertEqual(resume, ["claude", "--model", "opus", "--permission-mode", "default", "--resume", "S1"])
        self.assertEqual(message, self.commands.SWITCH_NUDGE)
        self.assertEqual(self.said[-1], "SHEP-1: claude t2 resumed its session, t1 ended")

    def test_a_resumed_claude_starts_in_the_configured_mode(self):
        """#1056: Claude Code resumes a session in the permission mode it ended in (a stuck agent left in plan or
        ask came back so after switch). The resume says the mode a new session gets: argv's own, else its
        --settings', the folder's settings, then the person's ~/.claude/settings.json."""
        from herdr_task import launch
        from unittest import mock
        d = tempfile.mkdtemp()
        home, folder = os.path.join(d, "claude"), os.path.join(d, "repo")
        os.makedirs(home)
        os.makedirs(os.path.join(folder, ".claude"))
        with open(os.path.join(home, "settings.json"), "w") as f:
            json.dump({"permissions": {"defaultMode": "auto"}}, f)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": home}):
            self.assertEqual(launch.resume_argv(["claude"], "S1", folder), ["claude", "--permission-mode", "auto", "--resume", "S1"])
            with open(os.path.join(folder, ".claude", "settings.json"), "w") as f:
                json.dump({"permissions": {"defaultMode": "acceptEdits"}}, f)
            self.assertEqual(launch.resume_argv(["claude"], "S1", folder)[1:3], ["--permission-mode", "acceptEdits"])
            argv = ["claude", "--settings", json.dumps({"permissions": {"defaultMode": "plan"}})]
            self.assertEqual(launch.resume_argv(argv, "S1", folder)[3:5], ["--permission-mode", "plan"])
            # said already: kept as it is
            for argv in (["claude", "--permission-mode", "bypassPermissions"], ["claude", "--dangerously-skip-permissions"]):
                self.assertEqual(launch.resume_argv(argv, "S1", folder), argv + ["--resume", "S1"])
        # Codex's sandbox is in its argv already
        self.assertEqual(launch.resume_argv(["codex", "-s", "read-only"], "S1"), ["codex", "resume", "-s", "read-only", "S1"])

    def test_an_agent_switching_itself_ends_after_the_new_one_starts(self):
        """SHEP-211: ending the caller first would end the switch command with it."""
        events = self.switch_events(me="t1")
        self.assertEqual([e[0] for e in events], ["launch", "run"])
        self.assertEqual(events[1], ("run", ["hc", "kill", "t1"]))

    def settings(self, d):
        import herdr_task.settings as settings
        f = os.path.join(self.root, "shepherdr.json")
        with open(f, "w") as fh:
            json.dump(d, fh)
        self.patch(settings, "SETTINGS", f)
        return settings

    def test_suggested_next_message_in_the_brief(self):
        """SHEP-186: a worker's brief says whether its replies end with a suggested next message: on by default,
        and off when Settings › Agents turns it off (the agent then writes no suggest line)."""
        settings = self.settings({})
        self.assertIn("- Suggested next message: on (your reply ends with the message you'd likely send next",
                      settings.settings_block(self.store, self.task))
        settings = self.settings({"everywhere": {"agents": {"suggestions": False}}})
        self.assertIn("- Suggested next message: off (no suggested next message) (your setting everywhere)",
                      settings.settings_block(self.store, self.task))

    def test_a_running_task_keeps_its_briefs_review(self):
        """#750: Review turned on everywhere while a task runs: its brief said off, so show and ready say off too."""
        settings = self.settings({})
        self.task["agents"] = [{"argv": ["claude"], "agent": "claude"}]
        settings.keep_review(self.store, self.task)  # its brief: Review off
        self.task["review_gate"] = True
        self.commit(self.task["worktree"], "work", "a.txt")
        self.task["head"] = self.git(self.task["worktree"], "rev-parse", "HEAD")
        self.settings({"everywhere": {"tasks": {"review_rounds": 3}}})
        self.assertEqual(settings.review_limits(self.store, self.task)[0], False)
        self.assertIn("- Review: off", settings.settings_block(self.store, self.task))
        self.assertIsNone(self.commands.review_refusal(self.store, self.task, self.task["worktree"]))
        # A fresh brief (a task started now) gets today's: on, three rounds, and ready waits for one.
        settings.keep_review(self.store, self.task)
        self.assertEqual(settings.review_limits(self.store, self.task), (True, 3))
        self.assertIn("isn't reviewed", self.commands.review_refusal(self.store, self.task, self.task["worktree"]))
        # Turned off again meanwhile: still on for this one, as its brief said.
        self.settings({})
        self.assertEqual(settings.review_limits(self.store, self.task), (True, 3))

    def test_a_broken_codex_sandbox_is_in_the_brief(self):
        """SHEP-227 (#998): Codex's sandbox can't start here: a Codex worker's or reviewer's brief says so and why, and
        tells it to leave the sandbox on and tell the person. A Claude-only task, or a sandbox that starts, says nothing."""
        import herdr_task.sandbox as sandbox
        settings = self.settings({})
        broken = {"error": "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted", "bwrap": "/usr/bin/bwrap", "userns": True}
        self.patch(sandbox, "check", lambda fresh=False: broken)
        self.assertNotIn("- Sandbox:", settings.settings_block(self.store, self.task, argv=["claude"]))
        block = settings.settings_block(self.store, self.task, argv=["codex", "--no-daemon", "-s", "workspace-write"])
        self.assertIn("- Sandbox: Codex's sandbox can't start on this machine (bwrap: loopback: Failed RTM_NEWADDR", block)
        self.assertIn("Don't loosen the sandbox yourself: tell the person", block)
        # full access runs no sandbox: nothing to say
        self.assertNotIn("- Sandbox:", settings.settings_block(self.store, self.task,
                                                                argv=["codex", "--dangerously-bypass-approvals-and-sandbox"]))
        # a Claude worker with a Codex reviewer: the review can't read files, so it is said too
        self.settings({"everywhere": {"tasks": {"review_rounds": 1}, "reviewer": {"agent": "codex"}}})
        self.assertIn("- Sandbox: Codex's sandbox", settings.settings_block(self.store, self.task, argv=["claude"]))
        self.patch(sandbox, "check", lambda fresh=False: None)
        self.assertNotIn("- Sandbox:", settings.settings_block(self.store, self.task, argv=["codex", "--no-daemon"]))

    def reviewed_task(self):
        self.settings({"everywhere": {"tasks": {"review_rounds": 3}}})
        self.task["review_gate"] = True
        wt = self.task["worktree"]
        head = self.commit(wt, "work", "a.txt")
        self.task["reviews"] = [{"round": 1, "result": "report", "at": 2, "head": head}]
        return wt

    def refusal(self):
        wt = self.task["worktree"]
        self.task["head"] = self.git(wt, "rev-parse", "HEAD")
        return self.commands.review_refusal(self.store, self.task, wt)

    def test_a_clean_merge_from_the_base_needs_no_new_round(self):
        """#741: merging the base into a reviewed branch, cleanly, keeps it reviewed."""
        wt = self.reviewed_task()
        self.assertIsNone(self.refusal())
        self.commit(self.main, "another task", "b.txt")
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(self.refusal())
        self.commit(self.main, "and another", "c.txt")
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(self.refusal())  # twice over
        self.commit(wt, "a fix of its own", "a.txt")
        self.assertIn("isn't reviewed", self.refusal())

    def test_a_merge_with_more_in_it_needs_a_round(self):
        wt = self.reviewed_task()
        self.commit(self.main, "another task", "b.txt")
        self.git(wt, "merge", "-q", "--no-edit", "main")
        with open(os.path.join(wt, "b.txt"), "a") as f:
            f.write("slipped in\n")
        self.git(wt, "commit", "-q", "-a", "--amend", "--no-edit")
        self.assertIn("isn't reviewed", self.refusal())

    def test_a_merge_with_conflicts_needs_a_round(self):
        wt = self.reviewed_task()
        self.commit(self.main, "the same file", "a.txt")
        subprocess.run(["git", "-C", wt, "merge", "-q", "--no-edit", "main"], capture_output=True)
        with open(os.path.join(wt, "a.txt"), "w") as f:
            f.write("resolved\n")
        self.git(wt, "commit", "-q", "-a", "--no-edit")
        self.assertIn("isn't reviewed", self.refusal())

    def test_a_fix_after_the_last_round_asks_for_one_more(self):
        """#951: the fix of the last round's findings was refused, and the Assistant had told the worker to just
        say ready. The refusal and the Assistant's guide both say that fix needs a round of its own (review-more)."""
        wt = self.reviewed_task()
        head = self.task["reviews"][0]["head"]
        self.task["reviews"] += [{"round": 2, "result": "report", "at": 3, "head": head},
                                 {"round": 3, "result": "report", "at": 4, "head": head}]
        self.commit(wt, "fix round 3's majors", "a.txt")
        out = self.refusal()
        self.assertIn("A fix made after the last round needs a round of its own", out)
        self.assertIn("review-more", out)
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            guide = f.read()
        [line] = [x for x in guide.splitlines() if x.startswith("- A task out of review rounds")]
        self.assertIn("that fix needs a round of its own", line)
        self.assertIn("Never tell it to say ready without one", line)

    def test_out_of_rounds_needs_you_whatever_its_line_says(self):
        """#784: ready refused for rounds, the worker's status line "waiting for a review round" is no work of its own."""
        from herdr_task import agents, base
        t = base.now()
        self.task.update(started=t - 3600000, agents=[{"address": "t1", "at": t - 3600000}],
                         progress={"text": "Out of review rounds: waiting for a review round", "set": t - 60000, "at": t - 60000})
        live = [{"address": "t1", "status": {"state": "idle"}, "status_ms": t - 120000}]
        self.patch(agents, "agent_log", lambda *a, **k: None)
        self.assertEqual(agents.task_status(self.task, live)[0], "working")  # its own line: on its own review
        self.task["review_out"] = t - 90000
        self.assertEqual(agents.task_status(self.task, live)[:2], ("needs", "reply"))

    def test_out_of_rounds_after_fixing_a_conflict_needs_you_at_once(self):
        """#1040: a conflict its agent fixed by merging the base, then ready refused for rounds: its fresh status
        line kept it Working on the conflict, and only the 20-minute stall reached the Assistant."""
        from herdr_task import agents, base
        t = base.now()
        self.task.update(started=t - 3600000, agents=[{"address": "t1", "at": t - 3600000}],
                         attention="Conflicts with main", attention_at=t - 600000,
                         progress={"text": "Merging main in", "set": t - 300000, "at": t - 300000})
        live = [{"address": "t1", "status": {"state": "idle"}, "status_ms": t - 5000}]
        self.patch(agents, "agent_log", lambda *a, **k: None)
        self.assertEqual(agents.task_status(self.task, live)[0], "working")  # on the conflict
        self.task["review_out"] = t - 5000
        self.assertEqual(agents.task_status(self.task, live), ("needs", "reply", "Out of review rounds"))
        # still at it (its turn not ended yet): Working
        self.assertEqual(agents.task_status(self.task, [{**live[0], "status": {"state": "working"}}])[0], "working")

    def test_ready_pushes_only_what_the_remote_lacks(self):
        """#795: the branch already on its remote at its tip: no push through a pre-push hook that fails."""
        import herdr_task.github as github
        wt, remote = self.task["worktree"], os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        self.commit(wt, "work", "a.txt")
        self.git(wt, "push", "-q", "--no-verify", "origin", "task/1")  # by hand
        hooks = os.path.join(self.main, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, "pre-push"), "w") as f:
            f.write("#!/bin/sh\necho 'over the time budget' >&2\nexit 1\n")
        os.chmod(os.path.join(hooks, "pre-push"), 0o755)
        asked = []

        def gh(*a, **k):
            asked.append(a[:2])
            return (True, "https://github.com/o/r/pull/7", "") if a[:2] == ("pr", "create") else (True, "[]", "")
        self.patch(github, "gh", gh)
        self.assertEqual(github.pr_open(self.store, self.task, "o/r")["number"], 7)
        self.assertIn(("pr", "create"), asked)
        # A commit the remote lacks: pushed, and the hook's failure said.
        self.task.pop("pr")
        self.commit(wt, "more", "a.txt")
        with self.assertRaises(Exception) as e:
            github.pr_open(self.store, self.task, "o/r")
        self.assertIn("Couldn't push task/1", str(e.exception))

    def test_the_pull_request_title_and_body_are_short(self):
        """Only the current task's reference is omitted from the title. The body still includes it."""
        import herdr_task.github as github
        wt, remote = self.task["worktree"], os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        self.commit(wt, "work", "a.txt")
        ref = self.store.ref(self.task)
        self.task.update({"title": "Flow", "prompt": "BRIEF-ONLY-LINE do the whole thing", "details": "- Checked the flow",
                          "proof": {"id": "a-1", "title": f"{ref}: Flow · Proof"}})
        asked = []

        def gh(*a, **k):
            asked.append(a)
            return (True, "https://github.com/o/r/pull/9", "") if a[:2] == ("pr", "create") else (True, "[]", "")
        self.patch(github, "gh", gh)
        self.assertEqual(github.pr_open(self.store, self.task, "o/r", "The flow works now")["number"], 9)
        create = next(a for a in asked if a[:2] == ("pr", "create"))
        title, body = create[create.index("--title") + 1], create[create.index("--body") + 1]
        self.assertNotIn("BRIEF-ONLY-LINE", body)
        self.assertIn(f"Task: {ref}", body)
        self.assertIn("The flow works now", body)
        self.assertIn("- Checked the flow", body)
        self.assertIn(f"{ref}: Flow · Proof", body)
        self.assertLess(len(body), 400)
        with self.subTest(task_title="Flow"):
            self.assertEqual(title, "Flow")
        for task_title, expected in (
            (f"{ref}: Fix flow", "Fix flow"),
            (f"[{ref.lower()}] Fix flow", "Fix flow"),
            (f"{ref} - Fix flow", "Fix flow"),
            (f"{ref} — Fix flow", "Fix flow"),
            (f"{ref} Fix flow", "Fix flow"),
            (f"Fix flow ({ref})", "Fix flow"),
            (f"Fix flow ({ref}).", "Fix flow."),
            (f"Fix flow | {ref}", "Fix flow"),
            (f"Fix {ref} flow.", "Fix flow."),
            (f"Fix flow | [{ref}] | Web", "Fix flow | Web"),
            (f"Fix [{ref}] flow (DATA-42, #123).", "Fix flow (DATA-42, #123)."),
            (f"[{ref}] DATA-42: Fix flow (#123)!", "DATA-42: Fix flow (#123)!"),
            (f"Fix {ref}0, X{ref}, {ref}_v2 and {ref}-v2", f"Fix {ref}0, X{ref}, {ref}_v2 and {ref}-v2"),
            (f"RFC: Keep '{ref}0' — as-is!", f"RFC: Keep '{ref}0' — as-is!"),
            (ref, "Update project"),
            (f" [{ref}] — ", "Update project"),
            (" \t\n ", "Update project"),
        ):
            with self.subTest(task_title=task_title):
                task = {k: v for k, v in self.task.items() if k != "pr"}
                task["title"] = task_title
                github.pr_open(self.store, task, "o/r", "The flow works now")
                create = asked[-1]
                self.assertEqual(create[:2], ("pr", "create"))
                self.assertEqual(create[create.index("--title") + 1], expected)

    def test_ready_keeps_the_pull_request_the_task_continues(self):
        """#828: the work pushed to an open pull request's own branch: ready takes that one, never a second."""
        import herdr_task.github as github
        wt, remote = self.task["worktree"], os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        tip = self.commit(wt, "finish it", "a.txt")
        self.git(wt, "push", "-q", "origin", "task/1:refs/heads/feature")  # by the agent
        asked = []

        def gh(*a, **k):
            asked.append(a)
            if a[:2] == ("pr", "list") and "--search" in a:
                return True, json.dumps([{"number": 2918, "url": "https://github.com/o/r/pull/2918", "isCrossRepository": False,
                                          "baseRefName": "main", "headRefName": "feature", "headRefOid": tip}]), ""
            if a[:2] == ("pr", "view"):
                return True, "OPEN", ""
            return (False, "", "no") if a[:2] == ("pr", "create") else (True, "[]", "")
        self.patch(github, "gh", gh)
        self.assertEqual(github.pr_open(self.store, self.task, "o/r", "Done")["number"], 2918)
        self.assertNotIn("create", [a[1] for a in asked])
        self.assertEqual(self.git(self.root, "--git-dir", remote, "branch", "--list", "task/1"), "")  # no branch of its own
        # A later commit goes to that pull request's branch.
        tip = self.commit(wt, "a fix", "a.txt")
        self.assertEqual(github.pr_open(self.store, self.task, "o/r")["number"], 2918)
        self.assertEqual(self.git(self.root, "--git-dir", remote, "rev-parse", "feature"), tip)

    def test_the_same_red_checks_are_told_once(self):
        """#796: after ready again, the same failing checks of the same commit aren't news again."""
        from herdr_task import ghnews, base
        self.patch(ghnews, "resting", lambda s, t: {"address": "t1"})
        self.patch(ghnews, "pr_comments", lambda repo, n: [])
        self.patch(ghnews, "log_tail", lambda repo, rid: None)
        self.task.update(state="ready", ready_at=base.now() - 1000, pr={"number": 7, "repo": "o/r", "url": "u"})
        v = {"state": "OPEN", "headRefOid": "abc", "statusCheckRollup": [{"name": "test", "conclusion": "FAILURE", "detailsUrl": "x"}]}
        ghnews.pr_news(self.store, self.task, v, {})
        self.assertIn('Check "test" failed', self.task["pr"].pop("news")["text"])  # told, then ready again
        self.task["ready_at"] = base.now()
        ghnews.pr_news(self.store, self.task, v, {})
        self.assertNotIn("news", self.task["pr"])
        # A new commit's runs failing: news.
        self.task["ready_at"] = base.now() + 1
        ghnews.pr_news(self.store, self.task, {**v, "headRefOid": "def"}, {})
        self.assertIn("news", self.task["pr"])

    def test_an_automation_sets_its_tasks_review(self):
        """#744: auto add/edit --set, kept on the automation and given to each task it adds."""
        import argparse
        from herdr_task import automations
        none = dict(title=None, prompt=None, prompt_file=None, every=None, on="ready", match=None, from_=None, agent=None,
                    here=False, worktree=False, space=None, parent=None)
        a = {"id": 1, "title": "Sweep", "prompt": "Read the open pull requests", "space": "sp1"}
        automations.set_auto_fields(self.store, a, argparse.Namespace(**none, set=["review=off", "reviewer.model=opus"]))
        self.assertEqual(a["set"], {"review": "off", "reviewer.model": "opus"})
        with self.assertRaises(Exception):
            automations.set_auto_fields(self.store, a, argparse.Namespace(**none, set=["colour=red"]))
        automations.set_auto_fields(self.store, a, argparse.Namespace(**none, set=["reviewer.model="]))
        self.assertEqual(a["set"], {"review": "off"})
        self.store.new = lambda title, prompt, mode: self.store.data["tasks"].append(
            {"id": 2, "title": title, "prompt": prompt, "mode": mode, "state": "todo", "agents": []}) or self.store.data["tasks"][-1]
        for name, value in (("worker_argv", lambda s, t, space: ["claude"]), ("queue_reason", lambda s, t: None),
                            ("begin", lambda *a, **k: None)):
            self.patch(automations, name, value)
        t = automations.fire(self.store, a, "every")
        self.assertEqual(t["set"], {"review": "off"})

    def test_a_folder_task_that_changed_nothing_needs_no_review(self):
        """#744: a task in the folder itself, still on the commit it started at with nothing changed: nothing to review."""
        self.settings({"everywhere": {"tasks": {"review_rounds": 3}}})
        self.task.update(mode="here", worktree=None, review_gate=True, folder_start=self.git(self.main, "rev-parse", "HEAD"))
        self.assertIsNone(self.commands.review_refusal(self.store, self.task, None))
        with open(os.path.join(self.main, "a.txt"), "w") as f:
            f.write("x\n")
        self.git(self.main, "add", "a.txt")
        self.assertIn("isn't reviewed", self.commands.review_refusal(self.store, self.task, None))  # changed
        self.git(self.main, "commit", "-q", "-m", "a")
        self.assertIn("isn't reviewed", self.commands.review_refusal(self.store, self.task, None))  # committed

    def test_the_folder_trust_dialog_needs_you(self):
        """#755: Claude Code's folder-trust dialog (no status reported yet) is Needs you, not Working."""
        from herdr_task import agents, base
        screen = "Accessing workspace:\\n\\n Quick safety check: Is this a project you created or one you trust?\\n ❯ No, exit\\n   Yes, I trust this folder\\n"
        shown = [screen]
        self.patch(agents, "_trust_seen", {})
        self.patch(base, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, shown[0], ""))
        self.task.update(started=base.now() - 10000, agents=[{"address": "t1", "at": base.now() - 10000}])
        live = [{"address": "t1", "status": None, "turn": 0}]
        self.assertEqual(agents.task_status(self.task, live), ("needs", "asks", agents.REASONS["trust"]))
        agents._trust_seen.clear()
        shown[0] = "❯ "
        self.assertEqual(agents.task_status(self.task, live)[0], "working")  # just started, no dialog
        live[0]["status"] = "working"
        shown[0] = screen  # never read once it reports
        self.assertEqual(agents.task_status(self.task, live)[0], "working")

    def test_low_priority_says_nothing_without_proc(self):
        """#755: no "oom_score_adj: No such file" line where /proc isn't (a Mac)."""
        from herdr_task import launch
        low = launch.LOW.replace("/proc/self/oom_score_adj", os.path.join(self.root, "none", "oom_score_adj"))
        p = subprocess.run(["sh", "-c", low, "herdr-low", "true"], capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr), (0, ""))

    def test_an_agent_under_fish_is_running(self):
        """#780: under fish the foreground stays `fish -ic "<agent>; exec fish -i"` while its agent works."""
        from herdr_task import agents
        fg = lambda *argv: {"address": "t1", "foreground": {"name": "fish", "argv": list(argv), "pid": 9}}
        self.assertTrue(agents.agent_running(fg("/usr/bin/fish", "-ic", "claude --model x; exec fish -i")))
        self.assertTrue(agents.agent_running(fg("fish", "-l", "--command", "claude; exec fish -i")))
        self.assertFalse(agents.agent_running(fg("fish", "-i")))  # exec'ed its own shell: the agent exited
        self.assertFalse(agents.agent_running(fg("bash")))
        self.assertTrue(agents.agent_running({"foreground": {"name": "claude", "argv": ["claude"]}}))


class ReachProbeSpaces(unittest.TestCase):
    """SHEP-185: a machine's reach map lists its spaces from the window's live list (herdr-app ls) when a window there
    names some, else herdr-core's saved document; the probe runs for real with fake hc and herdr-app on PATH."""

    def probe(self, live=None, saved=None):
        sys.path.insert(0, BIN)
        from herdr_task.machines import PROBE
        root = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        bin_ = os.path.join(root, "bin")
        os.makedirs(bin_)
        state = os.path.join(root, "state", "herdr-core", "default")
        os.makedirs(state)
        with open(os.path.join(state, "docs.json"), "w") as f:
            json.dump({"herdr-app": {"value": {"spaces": saved or []}, "version": 3}}, f)
        hc = ('#!/bin/sh\ncase "$1 $2" in\n'
              '"server status") echo \'{"core":{"id":"c-b","name":"vm-b"}}\' ;;\n'
              '"machine ls") echo \'{"machines":[]}\' ;;\n'
              '"ls --json") echo \'{"terminals":[]}\' ;;\n'
              '*) echo "{}" ;;\nesac\n')
        for name, body in (("hc", hc), ("herdr-app", None if live is None else '#!/bin/sh\necho \'%s\'\n' % json.dumps({"spaces": live}))):
            if body is None:
                continue
            with open(os.path.join(bin_, name), "w") as f:
                f.write(body)
            os.chmod(os.path.join(bin_, name), 0o755)
        env = {**os.environ, "PATH": bin_, "XDG_STATE_HOME": os.path.join(root, "state")}
        out = subprocess.run([sys.executable, "-c", "import sys; S = sys.stdin.read(); exec(S)", json.dumps({"depth": 0, "seen": [], "timeout": 20})],
                             input=PROBE, capture_output=True, text=True, env=env, timeout=120)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_the_window_list_beats_a_saved_document_that_is_empty(self):
        got = self.probe(live=[{"id": "sp1", "name": "", "folder": os.path.expanduser('~')}], saved=[])
        self.assertEqual([(s["id"], s["folder"]) for s in got["spaces"]], [("sp1", os.path.expanduser('~'))])
        self.assertEqual(got["home"], os.path.expanduser("~"))

    def test_without_a_window_the_saved_document_is_read(self):
        got = self.probe(live=None, saved=[{"id": "sp2", "name": "shop", "folder": "/base/shop"}])
        self.assertEqual([(s["id"], s["name"]) for s in got["spaces"]], [("sp2", "shop")])

    def test_a_window_without_spaces_falls_back_to_the_document(self):
        got = self.probe(live=[], saved=[{"id": "sp3", "name": "lab", "folder": "/base/x"}])
        self.assertEqual([s["id"] for s in got["spaces"]], ["sp3"])


class StopLog(unittest.TestCase):
    """SHEP-189: the stop log keeps the last lines as JSON, and never raises into the work it logs."""

    def test_keeps_the_last_lines_as_json(self):
        import herdr_task.base as base
        d = tempfile.mkdtemp()
        from unittest import mock
        with mock.patch.object(base, "STOP_LOG", os.path.join(d, "stops.jsonl")):
            for i in range(base.STOP_LOG_LINES + 5):
                base.stop_note("end-done", n=i)
            with open(base.STOP_LOG) as f:
                lines = f.read().splitlines()
        self.assertEqual(len(lines), base.STOP_LOG_LINES)
        last = json.loads(lines[-1])
        self.assertEqual((last["kind"], last["n"]), ("end-done", base.STOP_LOG_LINES + 4))
        self.assertIn("at", last)

    def test_a_log_that_cannot_be_written_does_not_raise(self):
        import herdr_task.base as base
        from unittest import mock
        with mock.patch.object(base, "STOP_LOG", "/proc/forbidden/stops.jsonl"):
            base.stop_note("gone", task="SHEP-1")  # must not raise


class ExpectedChecks(unittest.TestCase):
    """#1044: whether checks will come for a pull request, read from its repo's workflows at its head
    (a real throwaway git repo)."""

    def setUp(self):
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.github as github
        self.github = github
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.git = lambda *a: subprocess.run(["git", "-C", self.dir, "-c", "user.name=T", "-c", "user.email=t@example.com", *a],
                                             check=True, capture_output=True, text=True).stdout.strip()
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "base")

    def commit(self, files):
        for name, text in files.items():
            path = os.path.join(self.dir, ".github", "workflows", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "workflows")
        return self.git("rev-parse", "HEAD")

    def expect(self, sha, task=None):
        s = Store([])
        s.loc = {"folder": self.dir, "kind": "repo", "name": "app"}
        return self.github.expected_checks(s, task or {"pr": {}, "base": "main", "branch": "main"}, sha)

    def test_triggers(self):
        w = self.github.workflow_checks
        with open(os.path.join(ROOT, ".github", "workflows", "check.yml")) as f:
            self.assertEqual(w(f.read()), "yes")
        for text, want in (("on: pull_request", "yes"), ("on: [push, pull_request]", "yes"), ("on:\n  - push\n  - pull_request\n", "yes"),
                           ("on:\n  pull_request:\n    branches: [ main ]\n", "yes"),
                           ("on:\n  pull_request:\n    types: [opened, synchronize]\njobs:\n  a:\n    runs-on: x\n", "yes"),
                           ("'on':\n  pull_request_target:\n", "yes"),
                           ("on:\n  pull_request:\n    branches:\n      - develop\n", "maybe"),
                           ("on:\n  pull_request:\n    paths: ['src/**']\n", "maybe"),
                           ("on:\n  push:\n    branches: [main]\n  pull_request:\n    paths-ignore: [docs/**]\n", "maybe"),
                           ("on: [push]", "maybe"), ("on:\n  workflow_dispatch:\n  # pull_request: off for now\n", None),
                           ("on:\n  schedule:\n    - cron: '0 3 * * *'\n", None)):
            self.assertEqual(w(text), want, text)

    def test_read_at_its_head_and_kept_per_commit(self):
        self.assertIsNone(self.expect(self.git("rev-parse", "HEAD")))
        sha = self.commit({"docs.yml": "on:\n  workflow_dispatch:\n", "ci.yaml": "on:\n  pull_request:\n    branches: [main]\n"})
        task = {"pr": {"number": 1}, "base": "main", "branch": "main"}
        self.assertEqual(self.expect(sha, task), "yes")
        self.assertEqual(task["pr"]["expects"], {"sha": sha, "is": "yes"})
        # a commit not here yet (pushed elsewhere): its branch's workflows stand in
        self.assertEqual(self.expect("0" * 40), "yes")


class DoubleStart(unittest.TestCase):
    """#1053: a queued task started by the tick, then by an explicit start (or a message) a moment
    later, while its new agent still shows its shell: one agent, never two. Scheduled's real store."""
    run_cmd, add, tick_at, task = Scheduled.run_cmd, Scheduled.add, Scheduled.tick_at, Scheduled.task

    def setUp(self):
        Scheduled.setUp(self)
        import time
        from unittest import mock

        def begin(s, t, argv, space, parent=None):
            t["state"], t["started"] = "running", 1
            for k in ("queue", "queued_at", "held", "scheduled_for"):
                t.pop(k, None)
            t.setdefault("agents", []).append({"address": f"t{len(self.started) + 44}", "agent": "claude", "at": int(time.time() * 1000)})
            s.dirty = True
            self.started.append(s.ref(t))
            return t["agents"][-1]
        for mod in (self.commands, self.tick):
            p = mock.patch.object(mod, "begin", begin)
            p.start()
            self.addCleanup(p.stop)

    def test_start_right_after_the_queue_started_it(self):
        self.add("First")
        self.add("Second", after="1")
        self.run_cmd(self.commands.cmd_start, id="2")
        self.assertEqual(self.task(2)["state"], "queued")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["state"] = "done"  # its dependency cleared
            s.dirty = True
        self.assertEqual(self.tick_at(int(__import__("time").time() * 1000)), ["APP-2"])
        with self.assertRaises(self.Fail) as e:
            self.run_cmd(self.commands.cmd_start, id="2")
        self.assertIn("already running (t44)", str(e.exception))
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_resume, id="2")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            with self.assertRaises(self.Fail):
                self.commands.tell(s, s.find(2), "a note", None)
        self.assertEqual((self.started, len(self.task(2)["agents"])), (["APP-2"], 1))

    def test_an_agent_gone_long_after_can_start_again(self):
        self.add("Only")
        self.run_cmd(self.commands.cmd_start, id="1", now=True)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["agents"][-1]["at"] -= self.commands.STARTING_MS + 1000
            s.dirty = True
        self.run_cmd(self.commands.cmd_start, id="1", now=True)
        self.assertEqual(len(self.task(1)["agents"]), 2)


class ReadyMergeGit(unittest.TestCase):
    """SHEP-231: ready, merge and git fixes (#1007, #1004, #988, #989, #1041, #1052, #1023), in TaskFlow's
    throwaway repo and store; hc and gh are never run."""
    setUp, patch, git, commit, args = TaskFlow.setUp, TaskFlow.patch, TaskFlow.git, TaskFlow.commit, TaskFlow.args

    def patch_new(self, mod, name, value):
        """A name the fix adds (create: so the same test runs against the code before it)."""
        p = self.mock.patch.object(mod, name, value, create=True)
        p.start()
        self.addCleanup(p.stop)

    def remote(self):
        remote = os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        return remote

    def test_ready_pushes_without_holding_the_task_list(self):
        """#1007: while ready's push runs the repo's pre-push hook, the task list's lock is free, and what another
        command saved meanwhile (a status line) is kept."""
        import herdr_task.github as github
        import herdr_task.store as store
        tasks = os.path.join(self.root, "tasks")
        self.patch(store, "STORE", tasks)
        self.remote()
        self.commit(self.task["worktree"], "work", "a.txt")
        seen = os.path.join(self.root, "seen")
        hook = os.path.join(self.root, "hook.py")
        with open(hook, "w") as f:
            f.write("import fcntl, glob, json, os, sys\n"
                    "tasks, seen = sys.argv[1], sys.argv[2]\n"
                    "lock = open(glob.glob(os.path.join(tasks, '.*.lock'))[0], 'a')\n"
                    "try:\n"
                    "    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                    "except OSError:\n"
                    "    open(seen, 'w').write('held')\n"
                    "    sys.exit(0)\n"
                    "p = [x for x in glob.glob(os.path.join(tasks, '*.json'))][0]\n"
                    "d = json.load(open(p))\n"
                    "d['tasks'][0]['progress'] = {'text': 'said by another command'}\n"
                    "json.dump(d, open(p, 'w'))\n"
                    "open(seen, 'w').write('free')\n")
        hooks = os.path.join(self.main, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, "pre-push"), "w") as f:
            f.write(f"#!/bin/sh\n{sys.executable} {hook} {tasks} {seen}\nexit 0\n")
        os.chmod(os.path.join(hooks, "pre-push"), 0o755)
        self.patch(github, "gh", lambda *a, **k: (True, "https://github.com/o/r/pull/7", "") if a[:2] == ("pr", "create") else (True, "[]", ""))
        loc = {"folder": self.main, "kind": "repo", "name": "repo", "common": os.path.join(self.main, ".git")}
        with store.Store(loc) as s:
            s.data["tasks"] = [dict(self.task, id=1)]
            s.data["next"] = 2
            s.dirty = True
        with store.Store(loc) as s:
            t = s.find("1")
            self.assertEqual(github.pr_open(s, t, "o/r")["number"], 7)
        with open(seen) as f:
            self.assertEqual(f.read(), "free")
        with store.Store(loc, write=False) as s:
            t = s.find("1")
            self.assertEqual((t["pr"]["number"], t["progress"]["text"]), (7, "said by another command"))

    def test_a_second_ready_updates_the_pull_request_description(self):
        """#1004: the open pull request Herdr opened gets this ready's details; one a person wrote is left alone."""
        import herdr_task.github as github
        self.remote()
        self.commit(self.task["worktree"], "work", "a.txt")
        self.task.update(pr={"number": 7, "url": "u", "repo": "o/r"}, details="- The second round's fix")
        body = ["Task: SHEP-1\n\n## Details\n\n- The first round"]
        asked = []

        def gh(*a, **k):
            asked.append(a)
            if a[:2] == ("pr", "view") and "body" in a:
                return True, body[0], ""
            return (True, "OPEN", "") if a[:2] == ("pr", "view") else (True, "[]", "")
        self.patch(github, "gh", gh)
        github.pr_open(self.store, self.task, "o/r", "Fixed after review")
        edit = [a for a in asked if a[:2] == ("pr", "edit")]
        self.assertEqual(len(edit), 1)
        self.assertIn("- The second round's fix", edit[0][edit[0].index("--body") + 1])
        self.assertIn("Fixed after review", edit[0][edit[0].index("--body") + 1])
        asked.clear()
        body[0] = "My own words on this change"
        github.pr_open(self.store, self.task, "o/r", "Fixed after review")
        self.assertEqual([a for a in asked if a[:2] == ("pr", "edit")], [])

    def own_commit(self):
        from herdr_task import github
        self.patch(github, "live_agents", lambda key: [])
        self.patch(github, "live_helpers", lambda key: [])
        tip = self.commit(self.task["worktree"], "work", "a.txt")
        self.task.update(state="ready", head=tip)
        github.own_work(self.store, self.task)  # as ready records it
        return tip

    def test_accept_merges_the_open_pull_request_not_here(self):
        """#988: no pull request on record, its agent opened one: Accept merges that one on GitHub, the base here untouched."""
        import herdr_task.github as github
        tip = self.own_commit()
        base = self.git(self.main, "rev-parse", "main")
        self.patch(self.commands, "github", lambda s: "o/r")
        self.patch(github, "gh", lambda *a, **k: (True, json.dumps([{"number": 12, "url": "https://github.com/o/r/pull/12",
                                                                        "isCrossRepository": False, "baseRefName": "main",
                                                                        "headRefOid": tip}]), "") if a[:2] == ("pr", "list") else (True, "", ""))
        merged = []
        self.patch(self.commands, "merge_now", lambda s, t: merged.append(t["pr"]["number"]))
        self.commands.cmd_accept(self.args())
        self.assertEqual(merged, [12])
        self.assertEqual(self.git(self.main, "rev-parse", "main"), base)

    def test_accept_never_merges_here_when_github_cant_be_asked(self):
        """#988: a repo on GitHub that gh couldn't reach just now: nothing merged here; a pull request behind the tip: refused too."""
        import herdr_task.github as github
        self.own_commit()
        base = self.git(self.main, "rev-parse", "main")
        self.patch(self.commands, "github", lambda s: None)
        self.patch_new(self.commands, "github_unreachable", lambda s: "HTTP 502")
        with self.assertRaises(self.commands.Fail) as e:
            self.commands.cmd_accept(self.args())
        self.assertIn("HTTP 502", str(e.exception))
        self.patch(self.commands, "github", lambda s: "o/r")
        self.patch(github, "gh", lambda *a, **k: (True, json.dumps([{"number": 12, "url": "u", "isCrossRepository": False,
                                                                        "baseRefName": "main", "headRefOid": "0" * 40}]), ""))
        with self.assertRaises(self.commands.Fail) as e:
            self.commands.cmd_accept(self.args())
        self.assertIn("#12", str(e.exception))
        self.assertEqual(self.git(self.main, "rev-parse", "main"), base)
        self.assertNotIn("pr", self.task)

    def test_github_down_is_not_remembered_as_no_github(self):
        """#988: gh failing on a repo whose remote is on GitHub isn't kept for an hour as "merge locally"."""
        import herdr_task.github as github
        self.git(self.main, "remote", "add", "origin", "git@github.com:o/r.git")
        self.store.data = {"tasks": [self.task]}
        self.store.loc["kind"] = "repo"
        self.patch(github.shutil, "which", lambda x: "/usr/bin/gh")
        self.patch(github, "gh", lambda *a, **k: (False, "", "error connecting to api.github.com"))
        self.assertIsNone(github.github(self.store))
        self.assertNotIn("github", self.store.data)
        self.assertIn("api.github.com", github.github_unreachable(self.store))
        # ready then says it couldn't open its pull request, never Ready as if merged here.
        self.store.data["tasks"] = [self.task]
        self.patch(self.commands, "github", github.github)
        self.patch(self.commands, "merge_policy", lambda s, t: "ask")
        msg = self.commands.finalize(self.store, self.task)
        self.assertIn("Couldn't reach GitHub", msg)
        self.assertIn("Couldn't reach GitHub", self.task["attention"])
        # gh never signed in here: no GitHub for tasks (they merge locally), as before.
        self.patch(github, "gh", lambda *a, **k: (False, "", "To get started with GitHub CLI, please run:  gh auth login"))
        self.assertIsNone(github.github(self.store))
        self.assertEqual(self.store.data["github"]["repo"], None)

    def test_a_reopened_task_merged_here_stays_open(self):
        """#989: reopened after its work merged here: the tick doesn't mark it done again under its fix."""
        from herdr_task import tick
        self.own_commit()
        self.git(self.main, "merge", "-q", "--ff-only", "task/1")
        self.task["state"] = "done"
        self.task["merged"] = True
        self.patch(self.commands, "unarchive", lambda *a: None)
        self.commands.cmd_state(self.args(), "reopen")
        self.assertEqual(self.task["state"], "running")
        self.patch(tick, "live_agents", lambda key: [])
        done = []
        self.patch(tick, "finish", lambda s, t, *a, **k: done.append(t["id"]))
        tick.facts(self.store, self.task, {"done": [], "attention": []})
        self.assertEqual(done, [])
        self.task.pop("kept_open")  # as before #989: done at once
        tick.facts(self.store, self.task, {"done": [], "attention": []})
        self.assertEqual(done, [1])

    def test_a_merge_queue_timeout_is_queued_again_once(self):
        """#1041: removed from the merge queue for checks_timed_out: queued again once by itself; a second time at
        the same commit needs the person; queued again by hand, its attention goes."""
        from herdr_task import tick, base
        self.task.update(state="ready", pr={"number": 7, "url": "u", "repo": "o/r"}, merge_queued=base.now() - 10 * 60000)
        q = {"in": False, "auto": False, "reason": "CHECKS_TIMED_OUT", "state": "OPEN"}
        self.patch(tick, "queue_entry", lambda t: dict(q))
        merged = []
        self.patch_new(tick, "queue_merge", lambda t, head: (merged.append(head), (True, ""))[1])
        v = {"state": "OPEN", "headRefOid": "abc", "mergeable": "MERGEABLE", "statusCheckRollup": []}
        report = {"attention": []}
        tick.queue_pass(self.store, self.task, v, report)
        self.assertEqual((merged, self.task.get("attention"), bool(self.task.get("merge_queued"))), (["abc"], None, True))
        self.task["merge_queued"] = base.now() - 10 * 60000
        tick.queue_pass(self.store, self.task, v, report)
        self.assertEqual(merged, ["abc"])
        self.assertEqual(self.task["attention"], "GitHub's merge queue removed it: CHECKS_TIMED_OUT.")
        q["in"] = True  # the person queued it again
        tick.back_in_queue(self.store, self.task, report)
        self.assertNotIn("attention", self.task)
        self.assertTrue(self.task.get("merge_queued"))
        # A failed check there is never queued again.
        self.task.update(merge_queued=base.now() - 10 * 60000, requeued=None)
        q.update({"in": False, "reason": "FAILED_CHECKS"})
        tick.queue_pass(self.store, self.task, v, report)
        self.assertEqual(merged, ["abc"])
        self.assertTrue(self.task["attention"].endswith("FAILED_CHECKS."))
        # A timeout on a different head needs a fresh Ready before any automatic retry.
        self.task.update(merge_queued=base.now() - 10 * 60000, requeued=None)
        self.task["pr"]["ready_head"] = "abc"
        q["reason"] = "CHECKS_TIMED_OUT"
        tick.queue_pass(self.store, self.task, {**v, "headRefOid": "next"}, report)
        self.assertEqual(merged, ["abc"])

    def test_add_refuses_a_repo_set_to_bare_by_mistake(self):
        """#1052: core.bare = true in a checked-out repo: add says so instead of quietly working in the folder."""
        from herdr_task import store
        self.git(self.main, "config", "core.bare", "true")
        self.store.loc.update(folder=self.main, kind="folder")
        args = self.args(title="Next", prompt="x", prompt_file=None, here=False, worktree=False, space=None, base=None,
                         branch=None, after=None, at=None, **{"in": None})
        self.patch(self.commands, "scheduled_at", lambda a: None)
        self.store.new = lambda title, prompt, mode: (_ for _ in ()).throw(AssertionError(f"added, in mode {mode!r}"))
        with self.assertRaises(self.commands.Fail) as e:
            self.commands.cmd_add(args)
        self.assertIn("core.bare", str(e.exception))
        self.assertEqual(len(self.store.data["tasks"]), 1)
        self.git(self.main, "config", "core.bare", "false")
        self.assertIsNone(store.bare_by_mistake(self.main))
        real = os.path.join(self.root, "real.git")
        self.git(self.root, "init", "-q", "--bare", real)
        self.assertIsNone(store.bare_by_mistake(real))  # a real bare repo isn't a mistake

    def test_a_start_reuses_its_registered_worktree(self):
        """#1023: the task lost its worktree fields while its worktree stayed, switched by its agent to another branch:
        it starts there again, on that branch, never "already exists"."""
        from herdr_task import launch
        wts = os.path.join(self.root, "worktrees")
        self.patch(launch, "settings_for", lambda s, space=None: {"tasks": {"worktree_root": wts}})
        path = os.path.join(wts, "repo", "task-1-flow")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1-flow", path, "main")
        self.commit(path, "work", "a.txt")
        self.git(path, "switch", "-q", "-c", "task/1-flow-reland")
        t = {"id": 1, "title": "Flow", "state": "running", "mode": "worktree", "agents": []}
        self.store.data["tasks"] = [t]
        self.assertEqual(launch.folder_for(self.store, t), path)
        self.assertEqual((t["worktree"], t["branch"], t["base"]), (path, "task/1-flow-reland", "main"))
        self.assertEqual(t["start"], self.git(self.main, "rev-parse", "main"))


class ProcessTable(unittest.TestCase):
    """GitHub #1013: finding an agent's session walked its process tree with a `pgrep -P` per process (each one
    reading every process), per agent, per task, from every tracker and list. One read of the process table now
    serves a pass: no process started on Linux, one `ps` on macOS."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.sessions as sessions
        self.sessions, self.mock = sessions, mock
        sessions._table["at"] = None
        self.addCleanup(lambda: sessions._table.update(at=None, children={}))

    def test_a_real_tree_from_one_read(self):
        import signal
        tree = subprocess.Popen(["sh", "-c", "sh -c 'sleep 30 & wait' & sleep 30 & wait"], start_new_session=True)
        self.addCleanup(lambda: (os.killpg(tree.pid, signal.SIGKILL), tree.wait()))
        import time
        time.sleep(0.3)
        ran, reads = [], []
        real = self.sessions._read_table
        with self.mock.patch.object(self.sessions, "run", lambda args, **kw: ran.append(args)), \
                self.mock.patch.object(self.sessions, "_read_table", lambda: reads.append(1) or real()):
            under = self.sessions.kids(tree.pid)
            for _ in range(20):   # a pass's other agents and session lookups share the same read
                self.sessions.kids(tree.pid)
                self.sessions.session_of(tree.pid)
        self.assertEqual(len(under), 3, under)   # the inner sh and both sleeps
        if os.path.isdir("/proc/self"):
            self.assertEqual(ran, [])   # nothing started: no pgrep, no ps
        self.assertEqual(len(reads), 1)
        # the next pass (TABLE_FOR later) reads it again, so new processes show
        self.sessions._table["at"] -= self.sessions.TABLE_FOR + 1
        with self.mock.patch.object(self.sessions, "_read_table", lambda: reads.append(1) or real()):
            self.sessions.kids(tree.pid)
        self.assertEqual(len(reads), 2)

    def test_macos_reads_one_ps(self):
        from types import SimpleNamespace
        ps = "  1     0\n 13     1\n 10     1\n 11    10\n 12    11\n 99    98\n"
        ran = []
        real_isdir = os.path.isdir
        with self.mock.patch.object(self.sessions.os.path, "isdir", lambda p: False if p == "/proc/self" else real_isdir(p)), \
                self.mock.patch.object(self.sessions, "run", lambda args, **kw: ran.append(args) or SimpleNamespace(stdout=ps)):
            self.assertEqual(self.sessions.kids(10), ["11", "12"])
            # as the pgrep walk gave them: a child, all under it, then its next sibling by pid
            self.assertEqual(self.sessions.kids(1), ["10", "11", "12", "13"])
            self.assertEqual(self.sessions.kids(99), [])
        self.assertEqual(ran, [["ps", "-axo", "pid=,ppid="]])

    def test_a_name_with_brackets_and_spaces(self):
        """/proc/<pid>/stat's name can hold ") " itself: the parent is read after its last bracket."""
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "a) b (c")
            os.symlink("/bin/sleep", exe)
            p = subprocess.Popen([exe, "30"])
            self.addCleanup(lambda: (p.kill(), p.wait()))
            import time
            time.sleep(0.2)
            if not os.path.isdir("/proc/self"):
                self.skipTest("no /proc")
            self.assertIn(str(p.pid), self.sessions.kids(os.getpid()))
class CodexSandbox(unittest.TestCase):
    """SHEP-227 (#998, #1024): Codex's bwrap sandbox refused on this host (Ubuntu's AppArmor user-namespace limit) is
    found once, by a real `codex sandbox -- true` (here a fake codex), said with the fix for this host, never loosened."""

    def setUp(self):
        sys.dont_write_bytecode = True
        sys.path.insert(0, BIN)
        import herdr_task.sandbox as sandbox
        self.sandbox = sandbox
        self.dir = tempfile.mkdtemp()
        self.calls = os.path.join(self.dir, "calls")
        self.codex = os.path.join(self.dir, "codex")
        self.userns = os.path.join(self.dir, "userns")
        with open(self.userns, "w") as f:
            f.write("1\n")
        self.fake("echo 'bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted' >&2; exit 1")
        self.saved = {k: getattr(sandbox, k) for k in ("CACHE", "USERNS_SYSCTL", "APPARMOR_D")}
        sandbox.CACHE = os.path.join(self.dir, "state", "codex-sandbox.json")
        sandbox.USERNS_SYSCTL = self.userns
        sandbox.APPARMOR_D = os.path.join(self.dir, "apparmor.d")
        self.path = os.environ.get("PATH", "")
        os.environ["PATH"] = self.dir + os.pathsep + self.path

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.sandbox, k, v)
        os.environ["PATH"] = self.path
        sys.path.remove(BIN)

    def fake(self, body):
        with open(self.codex, "w") as f:
            f.write(f"#!/bin/sh\necho \"$*\" >> {self.calls}\n{body}\n")
        os.chmod(self.codex, 0o755)

    def probes(self):
        try:
            with open(self.calls) as f:
                return f.read().splitlines()
        except OSError:
            return []

    @unittest.skipUnless(sys.platform.startswith("linux"), "bwrap is Linux's")
    def test_found_once_and_said_with_the_fix(self):
        b = self.sandbox.check()
        self.assertEqual(b["error"], "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted")
        self.assertTrue(b["userns"])
        self.assertEqual(self.probes(), ["sandbox -- true"])
        # asked once: kept until something it depends on changes
        self.assertEqual(self.sandbox.check(), b)
        self.assertEqual(len(self.probes()), 1)
        text = self.sandbox.notice(b)
        self.assertIn("AppArmor blocks it", text)
        self.assertIn("flags=(unconfined)", text)
        self.assertIn("apparmor_parser -r", text)
        self.assertIn("The sandbox stays on and nothing was changed", text)
        # the person adds the profile: asked again, and it starts now
        os.makedirs(self.sandbox.APPARMOR_D)
        with open(os.path.join(self.sandbox.APPARMOR_D, self.sandbox.PROFILE), "w") as f:
            f.write("profile x {}\n")
        self.fake("exit 0")
        self.assertIsNone(self.sandbox.check())
        self.assertEqual(len(self.probes()), 2)

    @unittest.skipUnless(sys.platform.startswith("linux"), "bwrap is Linux's")
    def test_without_apparmor_its_own_words(self):
        with open(self.userns, "w") as f:
            f.write("0\n")
        b = self.sandbox.check()
        self.assertFalse(b["userns"])
        self.assertNotIn("apparmor_parser", self.sandbox.notice(b))
        self.assertIn("user namespace", self.sandbox.notice(b))

    @unittest.skipUnless(sys.platform.startswith("linux"), "bwrap is Linux's")
    def test_other_failures_say_nothing(self):
        """Only bwrap's own refusal counts: an older Codex without `sandbox`, or a slow one, is no word."""
        self.fake("echo \"error: unrecognized subcommand 'sandbox'\" >&2; exit 2")
        self.assertIsNone(self.sandbox.check(fresh=True))

    def test_which_commands_run_in_the_sandbox(self):
        sb = self.sandbox.sandboxed
        self.assertTrue(sb(["codex", "--no-daemon", "-s", "workspace-write", "-a", "on-request"]))
        self.assertTrue(sb(["codex", "--no-daemon", "--sandbox", "read-only"]))
        self.assertFalse(sb(["codex", "--dangerously-bypass-approvals-and-sandbox"]))
        self.assertFalse(sb(["codex", "-s", "danger-full-access"]))
        self.assertFalse(sb(["claude", "--model", "opus"]))
        self.assertFalse(sb(None))


class LinkActions(unittest.TestCase):
    """SHEP-227 (#1055, #1016): the person's action on another machine runs there as its own hc terminal (a dropped
    link doesn't end it) and its result is read back across a reconnect; still running, it's "pending" with a job to
    follow; a link that never comes back gets words that say what may have happened. hc is faked: a script of answers."""

    LOST = '{"error":{"kind":"unavailable","message":"lost the line to vmb during the call"}}'
    DOWN = '{"error":{"kind":"unavailable","message":"vmb is unreachable: cannot reach it"}}'

    def setUp(self):
        sys.dont_write_bytecode = True
        sys.path.insert(0, BIN)
        import herdr_task.link as link
        self.link = link
        self.calls = []
        self.saved = (link.run, link.time.sleep)
        link.time.sleep = lambda s: None
        os.environ["HERDR_TASK_ACTION_WAIT"] = "5"

    def tearDown(self):
        self.link.run, self.link.time.sleep = self.saved
        os.environ.pop("HERDR_TASK_ACTION_WAIT", None)
        sys.path.remove(BIN)

    def hc(self, starts, polls):
        """Fake hc: `hc run` answers from starts, `hc exec` (the poll) from polls; each (code, stdout, stderr)."""
        def run(argv, **k):
            self.calls.append(argv[1])
            seq = starts if argv[1] == "run" else polls
            code, out, err = seq.pop(0) if len(seq) > 1 else seq[0]
            return subprocess.CompletedProcess(argv, code, out, err)
        self.link.run = run

    def test_a_drop_mid_action_is_waited_out(self):
        result = json.dumps({"rc": 0, "out": '{"id": 1, "state": "done"}\n', "err": ""})
        self.hc([(0, '{"address":"vmb/t3"}', "")], [(0, "running\n", ""), (5, "", self.LOST), (5, "", self.LOST),
                                                     (0, "running\n", ""), (0, "done\n" + result, "")])
        r = self.link.action("vmb", ["accept", "1", "--json"])
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"id": 1, "state": "done"}))
        self.assertEqual(self.calls.count("run"), 1)   # started once, never again

    def test_its_own_failure_is_its_own(self):
        result = json.dumps({"rc": 1, "out": '{"error": "SHEP-1 is done. Reopen it first."}\n', "err": ""})
        self.hc([(0, "{}", "")], [(0, "done\n" + result, "")])
        r = self.link.action("vmb", ["start", "1", "--json"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("Reopen it first", r.stdout)

    def test_still_running_is_pending_with_its_job(self):
        self.hc([(0, "{}", "")], [(0, "running\n", "")])
        os.environ["HERDR_TASK_ACTION_WAIT"] = "0.05"
        r = self.link.action("vmb", ["accept", "1", "--json"])
        out = json.loads(r.stdout)
        self.assertEqual((r.returncode, out["machine"]), (self.link.PENDING, "vmb"))
        self.assertIn(f"_job {out['pending']}", out["error"])
        self.assertIn("slow to answer", out["error"])

    def test_a_start_cut_off_starts_once_the_machine_says_it_never_began(self):
        result = json.dumps({"rc": 0, "out": "{}", "err": ""})
        self.hc([(5, "", self.LOST), (0, "{}", "")], [(5, "", self.LOST), (0, "none\n", ""), (0, "none\n", ""),
                                                      (0, "running\n", ""), (0, "done\n" + result, "")])
        r = self.link.action("vmb", ["edit", "1", "--title", "x", "--json"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.calls.count("run"), 2)

    def test_a_start_cut_off_that_had_begun_runs_once(self):
        result = json.dumps({"rc": 0, "out": "{}", "err": ""})
        self.hc([(5, "", self.LOST)], [(0, "running\n", ""), (0, "done\n" + result, "")])
        self.assertEqual(self.link.action("vmb", ["merge", "1", "--json"]).returncode, 0)
        self.assertEqual(self.calls.count("run"), 1)

    def test_a_link_that_never_comes_back_says_what_may_have_happened(self):
        os.environ["HERDR_TASK_ACTION_WAIT"] = "0.05"
        self.hc([(5, "", self.DOWN)], [(5, "", self.DOWN)])
        r = self.link.action("vmb", ["accept", "1"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("Can't reach vmb", r.stderr)
        self.assertIn("nothing was run there", r.stderr)
        self.hc([(5, "", self.LOST)], [(5, "", self.DOWN)])
        r = self.link.action("vmb", ["accept", "1", "--json"])
        self.assertIn("it may have run there", json.loads(r.stdout)["error"])
        # started, then the link went: it keeps running there, followed later with its job
        self.hc([(0, "{}", "")], [(5, "", self.LOST)])
        r = self.link.action("vmb", ["accept", "1", "--json"])
        self.assertEqual(r.returncode, self.link.PENDING)
        self.assertIn("its link dropped", json.loads(r.stdout)["error"])

    def test_hc_refusing_is_said_as_it_was(self):
        self.hc([(4, "", '{"error":{"kind":"machine_unknown","message":"unknown machine \\"vmb\\""}}')], [(0, "", "")])
        r = self.link.action("vmb", ["accept", "1"])
        self.assertEqual(r.returncode, 4)
        self.assertEqual(self.calls, ["run"])

    def test_reads_run_again_once_the_link_is_back(self):
        answers = [(5, "", self.LOST), (5, "", self.DOWN), (0, "[]", "")]
        r = self.link.again("vmb", ["list"], lambda: subprocess.CompletedProcess([], *answers.pop(0)))
        self.assertEqual((r.returncode, r.stdout), (0, "[]"))
        self.assertFalse(self.link.lost(subprocess.CompletedProcess([], 1, "", "herdr-task: no such task")))


class RoboflowEphemeral(unittest.TestCase):
    """SHEP-4: a Roboflow task's ephemeral environment, read only from featur's "featur / environment" check run on its
    pull request's head (herdr_task/ephemeral.py): a link only when that check says Ready for this very pull request;
    never made up, never inferred. gh is faked; nothing is labelled, built or torn down."""

    AT = 1795000000000  # before the lease below ends (2026-11-19T17:43:20Z)

    def setUp(self):
        sys.path.insert(0, BIN)
        import herdr_task.ephemeral as eph
        self.eph = eph

    def pr(self, state="open", labels=("ephemeral", "eph-shared-db"), merged=None, n=19640):
        return {"number": n, "state": state, "merged_at": merged, "head": {"sha": "6eb37a3a74e2"},
                "labels": [{"name": x} for x in labels]}

    def run_(self, status="completed", conclusion="success", title="Ready — pr-19640.eph.roboflow.one",
             url="https://pr-19640.eph.roboflow.one", app="roboflow-featur", started="2026-11-16T17:40:23Z", id=1):
        # trimmed from a real check run (roboflow/roboflow#19640)
        return {"id": id, "name": "featur / environment", "status": status, "conclusion": conclusion, "details_url": url,
                "html_url": "https://github.com/roboflow/roboflow/runs/133487312816", "app": {"slug": app},
                "started_at": started, "output": {"title": title, "summary":
                "| Environment | https://pr-19640.eph.roboflow.one |\n| Expires | 2026-11-19T17:43:20Z (in 71h59m) |\n"}}

    def test_ready_on_its_head_is_a_link(self):
        r = self.eph.read(self.pr(), self.run_(), self.AT)
        self.assertEqual(r["state"], "ready")
        self.assertEqual(r["url"], "https://pr-19640.eph.roboflow.one")
        self.assertEqual(r["host"], "pr-19640.eph.roboflow.one")
        self.assertEqual(r["expires"], 1795110200000)

    def test_dev_controller_host_is_its_own_too(self):
        r = self.eph.read(self.pr(labels=("dev-ephemeral",)), self.run_(url="https://pr-19640.dev.eph.roboflow.one"), self.AT)
        self.assertEqual((r["state"], r["url"]), ("ready", "https://pr-19640.dev.eph.roboflow.one"))

    def test_nothing_but_ready_gets_a_link(self):
        cases = [
            (self.pr(), self.run_(status="in_progress", conclusion=None, title="Building — pr-19640.eph.roboflow.one"), "starting"),
            (self.pr(), self.run_(conclusion="failure", title="Failed — pr-19640.eph.roboflow.one"), "failed"),
            (self.pr(), self.run_(conclusion="neutral", title="Environment destroyed"), "gone"),
            # merged minutes ago, the check still saying Ready (seen on roboflow/roboflow#19635): gone
            (self.pr(state="closed", merged="2026-11-16T17:51:24Z"), self.run_(), "gone"),
            (self.pr(labels=("eph-shared-db",)), self.run_(), "gone"),  # label taken off: being torn down
            (self.pr(), self.run_(url="https://pr-1.eph.roboflow.one"), "unknown"),  # another PR's
            (self.pr(), self.run_(url="https://evil.example/pr-19640.eph.roboflow.one"), "unknown"),
            (self.pr(), self.run_(url="http://pr-19640.eph.roboflow.one"), "unknown"),
            (self.pr(labels=()), None, "none"),
            (self.pr(), None, "starting"),  # labelled, no check on its head yet
        ]
        for pr, run, want in cases:
            r = self.eph.read(pr, run, self.AT)
            self.assertEqual(r["state"], want, (pr, run and run["output"]["title"], r))
            self.assertNotIn("url", r)
        self.assertEqual(self.eph.read(self.pr(), self.run_(), 1795110200000)["state"], "gone")  # its lease is over
        self.assertEqual(self.eph.read(self.pr(), self.run_(status="queued", conclusion=None,
                                                            title="Building — x"), self.AT)["phase"], "Building")

    def test_only_featurs_newest_check_counts(self):
        old, new = self.run_(conclusion="failure", started="2026-11-16T10:00:00Z", id=1), self.run_(id=2)
        fake = dict(self.run_(app="someone-else"), started_at="2026-11-17T00:00:00Z", id=3)
        self.assertIs(self.eph.latest([old, fake, new]), new)
        self.assertIsNone(self.eph.latest([fake]))

    def test_asks_github_only_for_roboflow_tasks(self):
        from unittest import mock
        calls = []

        def gh(*args):
            calls.append(args)
            if args[1].startswith("repos/roboflow/roboflow/pulls/"):
                return True, json.dumps(self.pr()), ""
            return True, json.dumps({"check_runs": [self.run_()]}), ""
        with mock.patch.object(self.eph, "gh", gh):
            self.assertIsNone(self.eph.ephemeral_of({"pr": {"number": 7, "repo": "o/r"}}))
            self.assertIsNone(self.eph.ephemeral_of({"title": "no PR"}))
            self.assertEqual(calls, [])
            r = self.eph.ephemeral_of({"pr": {"number": 19640, "repo": "roboflow/roboflow"}}, at=self.AT)
            self.assertEqual(r["state"], "ready")
            self.assertEqual([c[1] for c in calls], ["repos/roboflow/roboflow/pulls/19640",
                                                    "repos/roboflow/roboflow/commits/6eb37a3a74e2/check-runs?check_name=featur%20%2F%20environment"])
        with mock.patch.object(self.eph, "gh", lambda *a: (False, "", "HTTP 502")):
            self.assertEqual(self.eph.ephemeral_of({"pr": {"number": 19640, "repo": "roboflow/roboflow"}}), {"state": "unknown"})


class AutoAccept(unittest.TestCase):
    """SHEP-3: the person's Accept given ahead for one task ("Accept when ready" in its Tasks panel menu, herdr-task
    auto-accept). Scheduled's real task list on disk (read fresh each tick, as after a restart) and a real throwaway
    git repo with real worktrees: Accept's own merge (a fast-forward here) runs for real. hc, gh and agents are faked."""
    run_cmd, add, task = Scheduled.run_cmd, Scheduled.add, Scheduled.task

    def setUp(self):
        Scheduled.setUp(self)
        from unittest import mock
        import herdr_task.agents as agents
        import herdr_task.github as github
        import herdr_task.news as news
        self.news = news
        self.live = []  # the task's agents now (hc records)
        self.told = []
        self.tell_fails = None

        def tell(s, t, msg, args):
            if self.tell_fails:
                raise self.Fail(self.tell_fails)
            self.told.append((s.ref(t), msg))
            return "t9", False
        for mod, name, value in ((self.tick, "live_agents", lambda key: self.live), (self.tick, "detail", lambda k: k),
                                 (self.commands, "live_agents", lambda key: self.live), (self.commands, "detail", lambda k: k),
                                 (github, "live_agents", lambda key: self.live), (github, "live_helpers", lambda key: []),
                                 (agents, "live_agents", lambda key: self.live),
                                 (self.commands, "github", lambda s: None), (self.commands, "github_unreachable", lambda s: None),
                                 (github, "github", lambda s: None), (self.commands, "tell", tell)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.now = int(__import__("time").time() * 1000)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def worktree_task(self, title, n, commits=1):
        """A task in its own worktree with commits of its own, Working."""
        self.add(title, here=True)
        wt = os.path.join(self.tmp, f"wt{n}")
        self.git(self.folder, "worktree", "add", "-q", "-b", f"task/{n}", wt, "main")
        start = self.git(wt, "rev-parse", "HEAD")
        for i in range(commits):
            with open(os.path.join(wt, f"task{n}-{i}.txt"), "w") as f:
                f.write(f"{title} {i}\n")
            self.git(wt, "add", "-A")
            self.git(wt, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", f"{title} {i}")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(n).update(state="running", started=1, mode="worktree", worktree=wt, branch=f"task/{n}", base="main", start=start)
            s.dirty = True
        return wt

    def say_ready(self, n, at):
        """Its agent's ready, as cmd_ready leaves a local task (no GitHub): Ready, its head kept."""
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(n)
            t.update(state="ready", ready_at=at, ready_turns={}, head=self.git(t["worktree"], "rev-parse", "HEAD"))
            s.dirty = True

    def tick_at(self, ms):
        self.clock = ms
        report = {"started": [], "done": [], "attention": [], "fired": []}
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            self.tick.tick_store(s, report)
        return report

    def status(self, n):
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            v = self.commands.view(s, s.find(n), self.live)
        return v["status"], v["why"]

    def auto(self, n, off=False):
        return self.run_cmd(self.commands.cmd_auto_accept, id=str(n), off=off)

    def on_main(self):
        return self.git(self.folder, "log", "--format=%s", "main")

    def test_accepted_once_when_ready_and_merged_once(self):
        wt = self.worktree_task("Bigger card", 1)
        self.auto(1)
        self.assertEqual(self.task(1)["auto_accept"]["at"] > 0, True)
        # Working: nothing happens, however many ticks (and restarts: the list is read fresh each time)
        for i in range(3):
            self.assertNotIn("auto_accepted", self.tick_at(self.now + i))
        self.assertEqual(self.task(1)["state"], "running")
        self.assertNotIn("Bigger card 0", self.on_main())
        # Ready: until the tick takes it, it reads Working "Accepting by itself" (no Review, no Ready news)
        self.say_ready(1, self.now + 10)
        self.assertEqual(self.status(1), ("working", "Accepting by itself"))
        report = self.tick_at(self.now + 20)
        self.assertEqual(report["auto_accepted"], [{"ref": "APP-1", "how": "merged"}])
        t = self.task(1)
        self.assertEqual((t["state"], t.get("merged"), t.get("accepted_by")), ("done", True, "auto"))
        self.assertEqual(self.on_main().count("Bigger card 0"), 1)
        self.assertFalse(os.path.isdir(wt))  # Accept's own clean-up ran
        # Never twice: later ticks do nothing, and the person's own Accept now finds it done
        self.assertNotIn("auto_accepted", self.tick_at(self.now + 30))
        with self.assertRaises(self.Fail) as e:
            self.run_cmd(self.commands.cmd_accept, id="1")
        self.assertIn("isn't ready (done)", str(e.exception))
        self.assertEqual(self.on_main().count("Bigger card 0"), 1)

    def test_only_the_task_it_was_turned_on_for(self):
        self.worktree_task("Mine", 1)
        self.worktree_task("Other", 2)
        self.auto(1)
        self.say_ready(1, self.now)
        self.say_ready(2, self.now)
        self.tick_at(self.now + 1)
        self.assertEqual((self.task(1)["state"], self.task(2)["state"]), ("done", "ready"))
        self.assertEqual(self.status(2), ("ready", None))  # the default: waits for the person's Accept
        self.assertNotIn("Other 0", self.on_main())

    def test_never_while_it_isnt_the_persons_call_yet(self):
        """Its checks still running, a problem it needs looked at, a question, its agent at work again: not accepted."""
        self.worktree_task("Careful", 1)
        self.auto(1)
        self.say_ready(1, self.now)
        cases = [({"pr": {"number": 4, "url": "u", "repo": "o/r", "wait": "Checks are still running.", "checked": self.now + 10 ** 9}}, None),
                 ({"attention": "Checks failing: test", "attention_at": 1}, None),
                 ({}, [{"address": "t1", "status": {"state": "blocked"}, "labels": {}, "foreground": {"name": "claude"}}]),
                 ({}, [{"address": "t1", "status": {"state": "working"}, "labels": {}, "turn": 3, "foreground": {"name": "claude"}}])]
        for extra, live in cases:
            with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
                t = s.find(1)
                for k in ("pr", "attention", "attention_at"):
                    t.pop(k, None)
                t.update(state="ready", **extra)
                s.dirty = True
            self.live = live or []
            self.tick_at(self.now + 1)
            t = self.task(1)
            self.assertNotEqual(t["state"], "done", extra or live)
            self.assertNotIn("tried", t["auto_accept"], extra or live)
        self.assertNotIn("Careful 0", self.on_main())

    def test_turned_off_before_ready_it_waits_for_the_person(self):
        self.worktree_task("Changed my mind", 1)
        self.auto(1)
        out = self.auto(1, off=True)
        self.assertNotIn("auto_accept", out)
        self.say_ready(1, self.now)
        self.tick_at(self.now + 1)
        self.assertEqual(self.status(1), ("ready", None))
        self.assertNotIn("Changed my mind 0", self.on_main())

    def test_a_try_that_fails_is_said_and_not_repeated(self):
        """One try per ready: it stays Ready for the person, saying why; its next ready (or turning it on again) tries again."""
        wt = self.worktree_task("Diverged", 1)
        # main moved on: no fast-forward, so Accept asks its agent to merge (here that ask fails)
        with open(os.path.join(self.folder, "other.txt"), "w") as f:
            f.write("other work\n")
        self.git(self.folder, "add", "-A")
        self.git(self.folder, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "other work")
        self.auto(1)
        self.say_ready(1, self.now)
        self.tell_fails = "hc send to t9 failed"
        report = self.tick_at(self.now + 1)
        self.assertEqual(report["auto_accept_failed"], [{"ref": "APP-1", "why": "hc send to t9 failed"}])
        t = self.task(1)
        self.assertEqual((t["state"], t["auto_accept"]["failed"], t["auto_accept"]["tried"]), ("ready", "hc send to t9 failed", self.now))
        self.assertEqual(self.status(1), ("ready", None))  # the person's Review now
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            line = self.news.news_line(s, s.find(1), {}, "ready")
        self.assertIn("Auto-accept stopped: hc send to t9 failed", line)
        self.tell_fails = None
        self.assertNotIn("auto_accept_failed", self.tick_at(self.now + 2))  # not again for this ready
        self.assertEqual(self.told, [])
        # turned on again (the menu, after the person looked): tried again
        self.auto(1)
        self.assertEqual(self.tick_at(self.now + 3)["auto_accepted"], [{"ref": "APP-1", "how": "agent"}])
        self.assertEqual(len(self.told), 1)
        self.assertIn("Merge task APP-1", self.told[0][1])
        # its agent merging (merge_requested): never asked twice
        self.live = [{"address": "t9", "status": {"state": "idle"}, "labels": {}, "turn": 1, "foreground": {"name": "claude"}}]
        self.tick_at(self.now + 4)
        self.assertEqual(len(self.told), 1)
        # the person's Accept card, open from before, pressed now: refused, never a second merge
        with self.assertRaises(self.Fail) as e:
            self.run_cmd(self.commands.cmd_accept, id="1")
        self.assertIn("was just accepted by itself (auto-accept): Merging", str(e.exception))
        self.assertEqual(len(self.told), 1)
        self.assertTrue(os.path.isdir(wt))

    def test_waits_for_an_approval_and_can_be_taken_back(self):
        """A pull request GitHub says needs an approving review: accepted, it merges once approved (never bypassed);
        turned off before then, it is the person's Accept again."""
        from unittest import mock
        self.worktree_task("Reviewed", 1)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["pr"] = {"number": 7, "url": "https://example.com/pr/7", "repo": "o/r", "checked": self.now + 10 ** 9}
            s.dirty = True
        self.auto(1)
        self.say_ready(1, self.now)
        with mock.patch.object(self.commands, "merge_now", lambda s, t: self.commands.WAITS_APPROVAL):
            self.assertEqual(self.tick_at(self.now + 1)["auto_accepted"], [{"ref": "APP-1", "how": "approval"}])
        t = self.task(1)
        self.assertEqual((t["state"], t["auto_merge"], t["accepted_by"]), ("ready", "checks", "auto"))
        out = self.auto(1, off=True)
        self.assertNotIn("auto_merge", out)
        self.assertNotIn("accepted_at", out)
        self.assertEqual(self.status(1), ("ready", None))

    def test_refused_from_the_tasks_own_agents(self):
        from unittest import mock
        self.worktree_task("Self merge", 1)
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            key = s.key(s.find(1))
        with mock.patch.dict(os.environ, {"HERDR_BROWSER_TASK": key}):
            with self.assertRaises(self.Fail) as e:
                self.auto(1)
        self.assertIn("Only the person", str(e.exception))
        self.assertNotIn("auto_accept", self.task(1))

    def test_refused_when_done_and_used_up_when_reopened(self):
        self.worktree_task("Again", 1)
        self.auto(1)
        self.say_ready(1, self.now)
        self.tick_at(self.now + 1)
        self.assertEqual(self.task(1)["state"], "done")
        with self.assertRaises(self.Fail):
            self.auto(1)
        self.run_cmd(lambda a: self.commands.cmd_state(a, "reopen"), id="1")
        t = self.task(1)
        self.assertNotIn("auto_accept", t)
        self.assertNotIn("accepted_by", t)

    def test_the_accept_card_says_so(self):
        from unittest import mock
        import herdr_task.proof as proof
        self.worktree_task("Card", 1)
        self.auto(1)
        with mock.patch.object(proof, "artifacts_of", lambda folder: []), mock.patch.object(proof, "checks_of", lambda t: {"state": "none", "text": ""}):
            with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
                self.assertEqual(proof.evidence(s, s.find(1))["auto_accept"], {"on": True})


class SpaceAutoAccept(unittest.TestCase):
    """SHEP-5: Settings › Tasks › Accept when ready, a space's default for its new tasks: read by the space's own id
    (never its folder: joão HQ's tasks work in other folders, and another space in the same folder keeps its own), else
    Everywhere's, else off; decided once per task and kept on it, so it lasts across restarts and a later change of the
    setting touches only tasks added after. On, a task gets SHEP-3's own per-task auto_accept: the same tick, refusals
    and merge (AutoAccept's real task list on disk and real worktrees; hc, gh and agents faked)."""
    HQ = "spdf9f8bf6c510f7c2385572c1b576da3e"  # joão HQ
    setUp, run_cmd, task, git = AutoAccept.setUp, Scheduled.run_cmd, Scheduled.task, AutoAccept.git
    say_ready, tick_at, status, auto, on_main = AutoAccept.say_ready, AutoAccept.tick_at, AutoAccept.status, AutoAccept.auto, AutoAccept.on_main

    def settings(self, d):
        with open(os.path.join(self.tmp, "settings.json"), "w") as f:
            json.dump(d, f)

    def hq_on(self, everywhere=None):
        """The person's choice: on for joão HQ only (its own layer by its id; its folder is the home folder, not this repo)."""
        self.settings({"everywhere": everywhere or {}, "spaces": {
            self.HQ: {"folder": "/srv/hq", "name": "Home", "tasks": {"auto_accept": True}},
            "spOther": {"folder": self.folder, "name": "app", "tasks": {"merge": "ask"}}}})

    def add(self, title, **kw):
        return self.run_cmd(self.commands.cmd_add, title=title, **kw)

    def work(self, n, title):
        """Its agent's work: a worktree with one commit of its own, Working (as AutoAccept.worktree_task, on a task added here)."""
        wt = os.path.join(self.tmp, f"wt{n}")
        self.git(self.folder, "worktree", "add", "-q", "-b", f"task/{n}", wt, "main")
        start = self.git(wt, "rev-parse", "HEAD")
        with open(os.path.join(wt, f"task{n}.txt"), "w") as f:
            f.write(f"{title}\n")
        self.git(wt, "add", "-A")
        self.git(wt, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", title)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(n).update(state="running", started=1, mode="worktree", worktree=wt, branch=f"task/{n}", base="main", start=start)
            s.dirty = True
        return wt

    def test_inheritance_space_own_by_id_then_everywhere_then_off(self):
        from herdr_task.settings import auto_accept_default as dflt
        self.assertEqual(dflt(self.HQ, {}), (False, None))  # Herdr's default: off
        hq = {self.HQ: {"folder": "/srv/hq", "tasks": {"auto_accept": True}}}
        self.assertEqual(dflt(self.HQ, {"spaces": hq}), (True, "space"))
        # another space, even one in the same folder, keeps Everywhere's (never matched by folder)
        same = {**hq, "spB": {"folder": "/srv/hq"}}
        self.assertEqual(dflt("spB", {"spaces": same}), (False, None))
        self.assertEqual(dflt(None, {"spaces": hq}), (False, None))
        # Everywhere's on: every space gets it, unless it turns it off itself
        every = {"everywhere": {"tasks": {"auto_accept": True}}, "spaces": {**same, self.HQ: {"tasks": {"auto_accept": False}}}}
        self.assertEqual((dflt("spB", every), dflt(self.HQ, every)), ((True, "everywhere"), (False, "space")))
        # a value a machine set before machine scope went still applies under a space's own; a pushed copy names its
        # spaces by their bare ids ("vm/sp1" here is sp1 there)
        self.assertEqual(dflt("spB", {"machines": {"local": {"tasks": {"auto_accept": True}}}}), (True, "machine"))
        self.assertEqual(dflt("vm/sp1", {"here": "vm", "spaces": {"sp1": {"tasks": {"auto_accept": True}}}}), (True, "space"))
        # anything but true/false is no choice
        self.assertEqual(dflt(self.HQ, {"spaces": {self.HQ: {"tasks": {"auto_accept": "yes"}}}}), (False, None))

    def test_new_task_in_the_space_is_accepted_by_itself_and_merged(self):
        self.hq_on()
        out = self.add("Bigger card", space=self.HQ)
        self.assertEqual(out["auto_accept"]["by"], "space")
        self.assertEqual(out["accept_default"], self.HQ)
        wt = self.work(1, "Bigger card")
        self.say_ready(1, self.now + 10)
        self.assertEqual(self.status(1), ("working", "Accepting by itself"))  # SHEP-3's own words
        report = self.tick_at(self.now + 20)
        self.assertEqual(report["auto_accepted"], [{"ref": "APP-1", "how": "merged"}])
        t = self.task(1)
        self.assertEqual((t["state"], t.get("merged"), t.get("accepted_by")), ("done", True, "auto"))
        self.assertEqual(self.on_main().count("Bigger card"), 1)
        self.assertFalse(os.path.isdir(wt))

    def test_only_that_space_never_its_folder_or_others(self):
        """A task of another space working in this same folder, and one with no space, wait for the person's Accept."""
        self.hq_on()
        self.add("For HQ", space=self.HQ)
        out = self.add("For app", space="spOther")
        self.assertNotIn("auto_accept", out)
        self.assertEqual(out["accept_default"], "spOther")
        for n, title in ((1, "For HQ"), (2, "For app")):
            self.work(n, title)
            self.say_ready(n, self.now)
        self.tick_at(self.now + 1)
        self.assertEqual((self.task(1)["state"], self.task(2)["state"]), ("done", "ready"))
        self.assertEqual(self.status(2), ("ready", None))
        self.assertNotIn("For app", self.on_main())

    def test_a_task_can_opt_out_when_added_or_later(self):
        self.hq_on()
        out = self.add("Not this one", space=self.HQ, no_auto_accept=True)
        self.assertNotIn("auto_accept", out)
        self.assertEqual(out["accept_default"], "task")
        self.add("Changed my mind", space=self.HQ)
        self.assertNotIn("auto_accept", self.auto(2, off=True))  # its menu's Accept when ready, off
        # started later (the space still on): neither comes back
        self.run_cmd(self.commands.cmd_start, id="1", space=self.HQ)
        self.run_cmd(self.commands.cmd_start, id="2", space=self.HQ)
        for n, title in ((1, "Not this one"), (2, "Changed my mind")):
            self.work(n, title)
            self.say_ready(n, self.now)
        self.tick_at(self.now + 1)
        self.assertEqual([self.status(n) for n in (1, 2)], [("ready", None), ("ready", None)])
        self.assertNotIn("auto_accept", self.task(1))
        self.assertNotIn("auto_accept", self.task(2))

    def test_existing_tasks_and_ones_added_while_off_are_left_alone(self):
        self.settings({"spaces": {self.HQ: {"tasks": {"auto_accept": False}}}})
        self.add("Added while off", space=self.HQ)
        self.add("Added before SHEP-5", space=self.HQ)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(2).pop("accept_default")  # as a task from before this: never decided
            s.dirty = True
        self.hq_on()
        for n in (1, 2):
            self.run_cmd(self.commands.cmd_start, id=str(n), space=self.HQ)
            self.assertNotIn("auto_accept", self.task(n))
        self.assertNotIn("accept_default", self.task(2))
        # the next one added gets it
        self.assertEqual(self.add("Added after", space=self.HQ)["auto_accept"]["by"], "space")

    def test_space_known_only_when_it_starts_queues_or_is_scheduled(self):
        """Added with no space (a plain shell): decided by the space it starts in, once."""
        self.hq_on()
        self.assertEqual(self.add("No space yet")["accept_default"], "pending")
        self.assertNotIn("auto_accept", self.task(1))
        self.run_cmd(self.commands.cmd_start, id="1", space=self.HQ)
        self.assertEqual((self.task(1)["accept_default"], self.task(1)["auto_accept"]["by"]), (self.HQ, "space"))
        # queued for the scheduler: the queue's space decides (here the space's default is off, and stays decided)
        self.add("Queued elsewhere")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(2).update(state="queued", queued_at=1, queue={"argv": ["claude"], "space": "spOther"})
            s.dirty = True
        self.tick_at(self.now)
        self.assertEqual((self.task(2)["state"], self.task(2)["accept_default"]), ("running", "spOther"))
        self.assertNotIn("auto_accept", self.task(2))
        # scheduled from a space (add --at): its kept space decides at once
        out = self.add("Later", **{"in_": "6h"})
        self.assertEqual((out["state"], out["accept_default"]), ("scheduled", "sp1"))

    def test_kept_across_restarts_and_a_later_change_of_the_setting(self):
        """The choice is kept on the task in its list on disk: a restart (each tick reads the list fresh), the setting
        turned off, or the settings file gone, leave a task added while on to accept by itself."""
        self.hq_on()
        self.add("Survives", space=self.HQ)
        self.work(1, "Survives")
        self.settings({"spaces": {self.HQ: {"tasks": {"auto_accept": False}}}})
        os.remove(os.path.join(self.tmp, "settings.json"))
        for i in range(3):
            self.assertNotIn("auto_accepted", self.tick_at(self.now + i))  # Working: nothing yet
        self.say_ready(1, self.now + 10)
        self.assertEqual(self.tick_at(self.now + 20)["auto_accepted"], [{"ref": "APP-1", "how": "merged"}])
        # and one added now (the setting gone) waits for the person
        self.assertNotIn("auto_accept", self.add("After", space=self.HQ))

    def test_failing_checks_still_stop_it_and_it_stays_ready(self):
        """SHEP-3's safeguards: failing checks (attention), a pull request's checks running, a question: not accepted."""
        self.hq_on()
        self.add("Careful", space=self.HQ)
        self.work(1, "Careful")
        self.say_ready(1, self.now)
        for extra in ({"attention": "Checks failing: test", "attention_at": 1},
                      {"pr": {"number": 4, "url": "u", "repo": "o/r", "wait": "Checks are still running.", "checked": self.now + 10 ** 9}}):
            with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
                t = s.find(1)
                for k in ("pr", "attention", "attention_at"):
                    t.pop(k, None)
                t.update(state="ready", **extra)
                s.dirty = True
            self.tick_at(self.now + 1)
            t = self.task(1)
            self.assertEqual(t["state"], "ready", extra)
            self.assertNotIn("tried", t["auto_accept"], extra)
            self.assertEqual(t.get("attention"), extra.get("attention"))
        self.assertNotIn("Careful", self.on_main())

    def test_an_automation_run_in_the_space_gets_it(self):
        from unittest import mock
        import herdr_task.automations as automations
        self.hq_on()
        with mock.patch.object(automations, "begin", lambda s, t, argv, space, parent=None: t.update(state="running")), \
                mock.patch.object(automations, "worker_argv", lambda s, t, space: ["claude"]), \
                mock.patch.object(automations, "queue_reason", lambda s, t: None):
            with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
                hq = automations.fire(s, {"id": "a1", "title": "Nightly", "prompt": "p", "space": self.HQ}, "schedule")
                other = automations.fire(s, {"id": "a2", "title": "Other", "prompt": "p", "space": "spOther"}, "schedule")
                self.assertEqual(hq["auto_accept"]["by"], "space")
                self.assertNotIn("auto_accept", other)

    def test_the_assistant_is_told_for_its_own_space_only(self):
        import herdr_task.assistant_settings as a
        self.hq_on()
        line = lambda sp: next(r for r in a.rows(sp, None, (False, "", "")) if r["key"] == "auto_accept")
        self.assertEqual((line(self.HQ)["value"], line(self.HQ)["by"]), ("on", "space"))
        self.assertEqual((line("spOther")["value"], line("spOther")["by"]), ("off", None))


class CursorAgent(unittest.TestCase):
    """SHEP-2: Cursor Agent (cursor-agent) as a task's worker: started, labelled and resumed as itself, never as Codex or
    Claude Code; reviewed by another CLI (it has no read-only mode in every version); told it reports no status."""

    def setUp(self):
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import settings, takeover
        self.settings, self.mock = settings, mock
        d = tempfile.mkdtemp()
        self.checks = os.path.join(d, "cli-check.json")
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": "ready"}}}, f)
        with open(os.path.join(d, "settings.json"), "w") as f:
            json.dump({"everywhere": {"tasks": {"review_rounds": 2}}}, f)
        for p in (mock.patch.object(settings, "SETTINGS", os.path.join(d, "settings.json")),
                  mock.patch.object(takeover, "CLI_CHECK", self.checks),
                  mock.patch.object(settings.shutil, "which", lambda name: f"/usr/bin/{name}")):
            p.start()
            self.addCleanup(p.stop)

    def test_start_argv_and_key(self):
        s = self.settings
        # SHEP-9: Auto (Cursor's Auto-review) unless another mode is chosen; Ask (manual) and Full access kept as chosen
        self.assertEqual(s.argv_for({"agent": "cursor"}), ["cursor-agent", "--auto-review"])
        self.assertEqual(s.argv_for({"agent": "cursor", "perm": "auto"}), ["cursor-agent", "--auto-review"])
        self.assertEqual(s.argv_for({"agent": "cursor", "model": "gpt-5", "effort": "high", "fast": True, "perm": "manual"}),
                         ["cursor-agent", "--model", "gpt-5"])
        self.assertEqual(s.argv_for({"agent": "cursor", "perm": "full"}), ["cursor-agent", "--force"])
        self.assertEqual(s.agent_argv("cursor"), ["cursor-agent"])
        for word in ("cursor-agent", "/home/x/.local/bin/cursor-agent", "agent"):
            self.assertEqual(s.agent_key([word, "--model", "gpt-5"]), "cursor")
        self.assertEqual(s.agent_key(["codex", "--no-daemon"]), "codex")
        self.assertEqual(s.agent_key(["pi"]), "pi")
        # the task's own --agent cursor starts from Cursor's own defaults, not Settings' Claude model
        pick = s.worker_pick(Store([]), {"agent": "cursor"})
        self.assertEqual(pick, {"agent": "cursor"})
        self.assertEqual(s.worker_argv(Store([]), {"agent": "cursor", "model": "sonnet-4"}),
                         ["cursor-agent", "--model", "sonnet-4", "--auto-review"])

    def test_cursor_never_asks_less_than_settings_worker(self):
        """SHEP-9: a task's --agent cursor starts on Auto, but Settings' worker set to ask more (Claude's Ask, Plan...)
        keeps Cursor on Ask: never more access than chosen."""
        s = self.settings
        for perm, want in (("manual", ["cursor-agent"]), ("plan", ["cursor-agent"]), ("acceptEdits", ["cursor-agent"]),
                           ("auto", ["cursor-agent", "--auto-review"]), ("bypassPermissions", ["cursor-agent", "--auto-review"]),
                           (None, ["cursor-agent", "--auto-review"])):
            with self.mock.patch.object(s, "settings_for", lambda st, sp, perm=perm: {"worker": {"agent": "claude", "model": "opus", "perm": perm}}):
                self.assertEqual(s.worker_argv(Store([]), {"agent": "cursor"}), want, perm)
        # Settings' own Cursor worker: its mode as saved (Ask stays Ask)
        with self.mock.patch.object(s, "settings_for", lambda st, sp: {"worker": {"agent": "cursor", "perm": "manual"}}):
            self.assertEqual(s.worker_argv(Store([]), {}), ["cursor-agent"])
        with self.mock.patch.object(s, "settings_for", lambda st, sp: {"worker": {"agent": "cursor", "perm": None}}):
            self.assertEqual(s.worker_argv(Store([]), {}), ["cursor-agent", "--auto-review"])

    def test_resume_argv(self):
        from herdr_task import launch, revive
        self.assertEqual(launch.resume_argv(["cursor-agent", "--force"], "C1"), ["cursor-agent", "--force", "--resume", "C1"])
        # a crash's revive: from its own word on, without the old chat or first message, then that chat again
        argv = ["sh", "-c", "x", "herdr-low", "/bin/zsh", "-lic", '"$@"', "/bin/zsh", "cursor-agent", "--model", "gpt-5",
                "--force", "--resume", "OLD", "Do the task"]
        kind, base = revive.base_argv(argv)
        self.assertEqual((kind, base), ("cursor", ["cursor-agent", "--model", "gpt-5", "--force"]))
        self.assertEqual(revive.resume_argv(kind, base, "C2", "carry on"), ["cursor-agent", "--model", "gpt-5", "--force", "--resume", "C2", "carry on"])
        self.assertEqual(revive.base_argv(["agent", "--continue", "--workspace", "/w"]), ("cursor", ["agent", "--workspace", "/w"]))
        # Claude and Codex are read as before
        self.assertEqual(revive.base_argv(["claude", "--resume", "S", "--model", "opus"]), ("claude", ["claude", "--model", "opus"]))
        self.assertEqual(revive.base_argv(["codex", "resume", "S", "-m", "gpt-5"]), ("codex", ["codex", "-m", "gpt-5"]))

    def test_session_and_transcript(self):
        from herdr_task import sessions
        sid = "11111111-2222-3333-4444-555555555555"
        home = tempfile.mkdtemp()
        t = os.path.join(home, "projects", "Users-x-repo", "agent-transcripts", sid)
        os.makedirs(t)
        open(os.path.join(t, sid + ".jsonl"), "w").close()
        with self.mock.patch.dict(os.environ, {"CURSOR_CONFIG_DIR": home}):
            self.assertEqual(sessions.log_by_session("cursor", sid), os.path.join(t, sid + ".jsonl"))
            self.assertIsNone(sessions.log_by_session("cursor", "22222222-2222-3333-4444-555555555555"))
            self.assertIsNone(sessions.log_by_session("cursor", "*"))
            flat = os.path.join(os.path.dirname(t), sid + ".jsonl")
            with open(flat, "w"):
                pass
            self.assertIsNone(sessions.log_by_session("cursor", sid))  # two paths for one id are ambiguous
            os.unlink(flat)
            os.symlink(os.path.join(t, sid + ".jsonl"), flat)
            self.assertEqual(sessions.log_by_session("cursor", sid), os.path.join(t, sid + ".jsonl"))
            # its chat's store held open names the session
            with self.mock.patch.object(sessions, "kids", lambda pid: []), \
                    self.mock.patch.object(sessions.os.path, "isdir", lambda p: False if p.startswith("/proc") else os.path.isdir(p)), \
                    self.mock.patch.object(sessions.shutil, "which", lambda n: "/usr/sbin/lsof"), \
                    self.mock.patch.object(sessions, "run", lambda argv: subprocess.CompletedProcess(argv, 0, f"p1\nn/w\nn/h/.cursor/chats/ab12/{sid}/store.db\n", "")):
                self.assertEqual(sessions.session_of(1), (sid, os.path.join(t, sid + ".jsonl")))
        # a Cursor agent with no session is never matched to a Claude Code log by its folder
        self.assertIsNone(sessions.find_log({"agent": "cursor", "at": 1}, "SHEP-2", ["/x"]))

    def test_reviewer_is_another_cli(self):
        t = {"id": 1, "title": "x", "mode": "worktree"}
        r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["cursor-agent", "--force"]) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "claude")
        self.assertTrue(r["value"]["command"].startswith("claude --permission-mode plan"))
        a = next(x for x in self.settings.task_settings(Store([t]), t, argv=["cursor-agent", "--force"]) if x["label"] == "Agent")
        self.assertEqual(a["value"]["agent"], "cursor")
        # a Reviewer set to Cursor: another CLI, read-only, says why
        t = {"id": 2, "title": "y", "mode": "worktree", "reviewer": "cursor", "reviewer_model": "gpt-5"}
        r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "codex")
        self.assertIsNone(r["value"]["model"])
        self.assertIn("Cursor can't review read-only", r["text"])

    def test_brief_says_it_reports_no_status(self):
        from herdr_task import launch
        ask = launch.cursor_line(["cursor-agent"])
        self.assertIn("Cursor can't tell Herdr", ask)
        self.assertIn("Ask mode", ask)
        self.assertNotIn("Ask mode", launch.cursor_line(["cursor-agent", "--force"]))
        auto = launch.cursor_line(["cursor-agent", "--auto-review"])
        self.assertIn("Auto-review", auto)
        self.assertIn("waits for the person's yes", auto)
        self.assertNotIn("Ask mode", auto)
        # own_argv leaves Cursor's argv as it is: no Claude --settings, no Codex -c hooks
        self.assertEqual(launch.own_argv(["cursor-agent", "--model", "gpt-5"]), ["cursor-agent", "--model", "gpt-5"])

    def test_cli_names(self):
        from herdr_task import feedback, output
        self.assertEqual(self.settings.CLI_NAMES["cursor"], "Cursor")
        self.assertEqual(feedback.environment("cursor")["agent"].split(" ")[0], "Cursor")
        self.assertEqual(output.subagent({"address": "t2", "agent": "cursor-agent"})["agent"], "cursor")
        self.assertEqual(output.subagent({"address": "t2", "agent": "codex"})["agent"], "codex")


class DeliveryProfiles(unittest.TestCase):
    """SHEP-7: a space's delivery profile for its tasks: Merge (as before) or Open PR (its pull request opened, assigned,
    approved by Jarbas Local for its exact head, then handed to the person, never merged). AutoAccept's real task list on
    disk and real worktrees; GitHub is a fake (no real pull request is touched): every gh call is recorded, and `pr merge`
    fails the test."""
    ROBO = "spRobo"   # the roboflow/roboflow space
    HQ = "spHQ"       # joão HQ
    setUp_auto, run_cmd, task, git = AutoAccept.setUp, Scheduled.run_cmd, Scheduled.task, AutoAccept.git
    tick_at, status, auto, on_main, work = AutoAccept.tick_at, AutoAccept.status, AutoAccept.auto, AutoAccept.on_main, SpaceAutoAccept.work

    def setUp(self):
        self.setUp_auto()
        from unittest import mock
        import herdr_task.delivery as delivery
        import herdr_task.github as github
        import herdr_task.settings as settings
        self.delivery, self.settings_mod = delivery, settings
        delivery._login.clear()
        self.calls = []
        import herdr_task.review as review
        self.review = review
        # SHEP-15: draft, decision (GitHub's reviewDecision), reviews (REST rows), offline (every read fails)
        self.gh_state = {"login": "joao", "pr": None, "state": "open", "head": None, "assignees": ["someone"], "comments": [],
                         "draft": False, "decision": "", "reviews": [], "offline": False}

        def gh(*args, cwd=None):
            self.calls.append(args)
            st = self.gh_state
            if st["offline"]:
                return False, "", "error connecting to api.github.com"
            if args[:2] == ("pr", "view") and st["pr"] and args[2] == str(st["pr"]) and args[-1] == review.VIEW:
                return True, json.dumps({"state": st["state"].upper(), "isDraft": st["draft"], "headRefOid": st["head"],
                                         "reviewDecision": st["decision"], "mergedAt": "x" if st["state"] == "merged" else None,
                                         "mergeCommit": {"oid": "m" * 40} if st["state"] == "merged" else None,
                                         "url": f"https://github.com/o/r/pull/{st['pr']}"}), ""
            if args[:2] == ("api", "--paginate") and args[2].startswith(f"repos/o/r/pulls/{st['pr']}/reviews"):
                return True, "\n".join(json.dumps(r) for r in st["reviews"]), ""
            if args[:2] == ("api", "user"):
                return True, st["login"], ""
            if args[0] == "pr" and args[1] == "merge":
                raise AssertionError("Herdr merged an Open PR task's pull request")
            if args[0] == "api" and st["pr"] and args[1] == f"repos/o/r/pulls/{st['pr']}":
                return True, json.dumps({"state": "closed" if st["state"] != "open" else "open", "merged_at": "x" if st["state"] == "merged" else None,
                                         "head": {"sha": st["head"]}, "html_url": f"https://github.com/o/r/pull/{st['pr']}",
                                         "assignees": [{"login": a} for a in st["assignees"]]}), ""
            if args[:2] == ("api", "--paginate"):
                return True, "\n".join(json.dumps(c) for c in st["comments"]), ""
            if args[:2] == ("pr", "edit"):
                st["assignees"] += args[args.index("--add-assignee") + 1].split(",")
                return True, "", ""
            return False, "", "not faked"

        def pr_open(s, t, repo, summary=None, *, head=None):
            # opens (once) and "pushes": GitHub's head is the branch's commit now
            st = self.gh_state
            st["pr"] = st["pr"] or 7
            st["head"] = self.git(t["worktree"], "rev-parse", "HEAD")
            t["pr"] = {"number": st["pr"], "url": f"https://github.com/o/r/pull/{st['pr']}", "repo": repo}
            return t["pr"]
        for mod, name, value in ((delivery, "gh", gh), (github, "gh", gh), (github, "github", lambda s: "o/r"),
                                 (github, "pr_open", pr_open), (review, "gh", gh),
                                 (review, "now", lambda: self.clock if self.clock is not None else int(__import__("time").time() * 1000))):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def settings(self, d):
        with open(os.path.join(self.tmp, "settings.json"), "w") as f:
            json.dump(d, f)

    def spaces(self, everywhere=None, robo=None):
        """João's two spaces: joão HQ merges, roboflow opens a PR for João, approved by Jarbas Local."""
        self.settings({"everywhere": everywhere or {}, "spaces": {
            self.HQ: {"folder": "/srv/hq", "tasks": {"delivery": "merge", "auto_accept": True}},
            self.ROBO: {"folder": self.folder, "tasks": robo or {"delivery": "open_pr", "pr_assign": "joao",
                                                                  "pr_review": "jarbas-local", "pr_next": "Find a human reviewer"}}}})

    def briefed(self, n, space):
        """Its brief made (as begin()'s launch does): its delivery kept on it."""
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(n)
            self.settings_mod.keep_delivery(t, space)
            block = self.settings_mod.settings_block(s, t, space, ["claude"])
            s.dirty = True
        return block

    def ready(self, n, **kw):
        return self.run_cmd(self.commands.cmd_ready, id=str(n), summary=kw.pop("summary", "It works"), details=None, proof=None,
                            agents_md=None, blocked=kw.pop("blocked", None), **kw)

    def verdict(self, head, word="APPROVED", login="joao", n=7):
        self.gh_state["comments"].append({"id": len(self.gh_state["comments"]) + 1, "user": login, "url": f"https://github.com/o/r/pull/{n}#c",
                                          "body": f"[Jarbas Local João] — **{word}** at `{head[:12]}`\n\nGist: https://gist.github.com/joao/abc\n"
                                                  f"<!-- brains:jarbas-local:o/r#{n}:{head} -->"})

    def open_pr_task(self, title="Fix login", n=1):
        self.spaces()
        self.add(title, space=self.ROBO)
        wt = self.work(n, title)
        self.briefed(n, self.ROBO)
        return wt

    def add(self, title, **kw):
        return self.run_cmd(self.commands.cmd_add, title=title, **kw)

    def head(self, wt):
        return self.git(wt, "rev-parse", "HEAD")

    def commit(self, wt, name):
        with open(os.path.join(wt, name), "w") as f:
            f.write(name)
        self.git(wt, "add", "-A")
        self.git(wt, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", name)

    # ---- settings: per space, inherited, a task's own, kept from its brief ----

    def test_profile_by_space_id_everywhere_and_a_task_override(self):
        dfor = self.settings_mod.delivery_for
        self.assertEqual(dfor("sp1", None, {})["mode"], "merge")  # Herdr's default
        d = {"spaces": {self.ROBO: {"folder": "/x", "tasks": {"delivery": "open_pr", "pr_assign": "joao, @ana", "pr_review": "jarbas-local"}},
                        "spSameFolder": {"folder": "/x"}}}
        p = dfor(self.ROBO, None, d)
        self.assertEqual((p["mode"], p["assign"], p["review"], p["by"]["delivery"]), ("open_pr", ["joao", "ana"], "jarbas-local", "space"))
        # another space, even in the same folder, keeps Everywhere's (read by the space's id, never its folder)
        self.assertEqual(dfor("spSameFolder", None, d)["mode"], "merge")
        # Everywhere's for every space without its own; a space can still set merge for itself
        e = {"everywhere": {"tasks": {"delivery": "open_pr"}}, "spaces": {self.HQ: {"tasks": {"delivery": "merge"}}}}
        self.assertEqual((dfor("spB", None, e)["by"]["delivery"], dfor(self.HQ, None, e)["mode"]), ("everywhere", "merge"))
        # a task's own --set wins over its space's; an unknown value is no choice (Merge stands)
        self.assertEqual(dfor(self.ROBO, {"set": {"delivery": "merge"}}, d)["mode"], "merge")
        self.assertEqual(dfor("spB", None, {"everywhere": {"tasks": {"delivery": "yolo", "pr_review": "x"}}})["mode"], "merge")
        t = {}
        self.settings_mod.set_task(t, "delivery", "open pr")
        self.settings_mod.set_task(t, "delivery.assign", "none")
        self.settings_mod.set_task(t, "delivery.review", "jarbas")
        self.assertEqual(t["set"], {"delivery": "open_pr", "pr_assign": "", "pr_review": "jarbas-local"})
        self.assertEqual(dfor(self.ROBO, t, d)["assign"], [])  # its own "nobody" over the space's
        with self.assertRaises(self.Fail):
            self.settings_mod.set_task(t, "delivery", "deploy")
        with self.assertRaises(self.Fail):
            self.settings_mod.set_task(t, "delivery.assign", "not a login!")

    def test_brief_captures_it_and_a_later_change_or_an_older_task_keeps_its_own(self):
        self.spaces()
        self.add("Fix login", space=self.ROBO)
        block = self.briefed(1, self.ROBO)
        self.assertIn("- Merge: never: this task's delivery is Open PR", block)
        line = next(x for x in block.splitlines() if x.startswith("- Delivery:"))
        for words in ("open PR, never merge", "assigns it to @joao", "/jarbas-review local iterate", "exact head",
                      "--blocked", "Find a human reviewer", "this space's setting", "request reviewers"):
            self.assertIn(words, line)
        # the space set back to merge: the briefed task keeps Open PR
        self.spaces(robo={"delivery": "merge"})
        self.assertEqual(self.settings_mod.delivery_of(self.task(1))["mode"], "open_pr")
        # joão HQ's tasks: no Delivery line, the Merge line as before
        self.spaces()
        self.add("HQ chore", space=self.HQ)
        hq = self.briefed(2, self.HQ)
        self.assertNotIn("Delivery", hq)
        self.assertIn("- Merge: ask the person first", hq)
        # a task running from before profiles (never briefed with one) keeps merging, whatever its space says now
        self.add("Older", space=self.ROBO)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(3).update(state="running", started=1)
            s.dirty = True
        self.assertEqual(self.settings_mod.delivery_of(self.task(3))["mode"], "merge")

    # ---- ready: opened, assigned, approved for the exact head, handed off ----

    def test_ready_waits_for_jarbas_approval_of_the_exact_head_then_hands_off_never_merged(self):
        wt = self.open_pr_task()
        h1 = self.head(wt)
        # first ready: the pull request opens and is assigned (João added, nobody taken off); no verdict yet: Working
        with self.assertRaises(self.Fail) as e:
            self.ready(1)
        self.assertIn("/jarbas-review local iterate", str(e.exception))
        self.assertIn("https://github.com/o/r/pull/7", str(e.exception))
        t = self.task(1)
        self.assertEqual((t["state"], t["handoff"]["pr"], t["handoff"]["tries"]), ("running", 7, 1))
        self.assertEqual(self.gh_state["assignees"], ["someone", "joao"])
        # what is never an approval: another account's APPROVED, an older head's, a verdict that isn't APPROVED
        self.verdict(h1, login="mallory")
        self.commit(wt, "jarbas-fix")  # Jarbas's iterate repaired and pushed: a new head
        h2 = self.head(wt)
        self.verdict(h1)  # approved, but the older head
        with self.assertRaises(self.Fail):
            self.ready(1)
        self.assertEqual(self.task(1)["state"], "running")
        self.assertEqual(sum(1 for c in self.calls if c[:2] == ("pr", "edit")), 1)  # assigned once, not again
        self.verdict(h2, "REQUEST CHANGES")
        with self.assertRaises(self.Fail) as e:
            self.ready(1)
        self.assertIn("don't start it over", str(e.exception))
        # approved at the exact head: handed off. Merge says right away and auto-accept... nothing merges
        self.gh_state["comments"] = []
        self.verdict(h2)
        out = self.ready(1)
        self.assertEqual(out["state"], "ready")
        self.assertNotIn("auto_merge", out)
        self.assertEqual((out["handoff"]["verdict"], out["handoff"]["head"]), ("APPROVED", h2))
        self.assertNotIn("Fix login", self.on_main())
        self.assertNotIn(("pr", "merge"), [c[:2] for c in self.calls])

    def test_no_merge_however_it_is_asked(self):
        self.open_pr_task()
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(1)
            t.update(state="ready", ready_at=1, auto_merge="auto", pr={"number": 7, "repo": "o/r"})
            self.assertEqual(self.commands.merge_now(s, t), self.delivery.NO_MERGE)
            s.dirty = True
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_merge, id="1")
        self.tick_at(self.now)  # the tick's auto-merge goes through merge_now: refused
        self.assertNotEqual(self.task(1).get("merged"), True)
        self.assertNotIn(("pr", "merge"), [c[:2] for c in self.calls])

    def test_accept_takes_the_handoff_not_a_merge_and_refuses_a_moved_head(self):
        wt = self.open_pr_task()
        with self.assertRaises(self.Fail):
            self.ready(1)
        self.verdict(self.head(wt))
        self.ready(1)
        # someone pushed to the pull request since: Accept refuses (its approval was for another head)
        real = self.gh_state["head"]
        self.gh_state["head"] = "f" * 40
        with self.assertRaises(SystemExit):
            self.run_cmd(self.commands.cmd_accept, id="1")
        self.assertEqual(self.task(1)["state"], "ready")
        self.gh_state["head"] = real
        out = self.run_cmd(self.commands.cmd_accept, id="1")
        # SHEP-15: its pull request open, it isn't done: Awaiting review (an ongoing state), never merged
        self.assertEqual(out["accepted"], "awaiting")
        t = self.task(1)
        self.assertEqual((t["state"], bool(t.get("handed_off")), t.get("merged")), ("awaiting", True, None))
        self.assertNotIn("Fix login", self.on_main())
        self.assertNotIn(("pr", "merge"), [c[:2] for c in self.calls])

    def test_blocked_handoff_and_bounded_tries(self):
        wt = self.open_pr_task()
        for i in range(self.delivery.MAX_TRIES):
            with self.assertRaises(self.Fail):
                self.ready(1)
        with self.assertRaises(self.Fail) as e:
            self.ready(1)
        self.assertIn("Don't run the review again", str(e.exception))
        out = self.ready(1, blocked="Jarbas stopped after four rounds on the cache design")
        self.assertEqual((out["state"], out["handoff"]["blocked"]), ("ready", "Jarbas stopped after four rounds on the cache design"))
        self.assertIsNone(out["handoff"].get("verdict"))
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            e = self.commands.evidence(s, s.find(1))
        self.assertEqual((e["merges"], e["delivery"], e["pr"]["number"]), (False, "open_pr", 7))
        self.assertEqual(e["handoff"]["next"], "Find a human reviewer")
        self.assertTrue(e["handoff"]["current"])
        # --blocked is only for Open PR
        self.spaces()
        self.add("HQ chore", space=self.HQ)
        self.work(2, "HQ chore")
        self.briefed(2, self.HQ)
        with self.assertRaises(self.Fail):
            self.ready(2, blocked="nope")
        self.assertTrue(os.path.isdir(wt))

    def test_auto_accept_never_takes_a_handoff(self):
        # Accept when ready on everywhere: a roboflow task isn't armed; turned on by hand is refused
        self.spaces(everywhere={"tasks": {"auto_accept": True}})
        out = self.add("Fix login", space=self.ROBO)
        self.assertNotIn("auto_accept", out)
        with self.assertRaises(self.Fail):
            self.auto(1)
        # joão HQ's tasks still get it
        self.assertEqual(self.add("HQ chore", space=self.HQ)["auto_accept"]["by"], "space")
        # one armed before its delivery was known: the tick never accepts it, and says why
        wt = self.work(1, "Fix login")
        self.briefed(1, self.ROBO)
        with self.assertRaises(self.Fail):
            self.ready(1)
        self.verdict(self.head(wt))
        self.ready(1)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["auto_accept"] = {"at": 1}
            s.dirty = True
        report = self.tick_at(self.now + 50)
        self.assertNotIn("auto_accepted", report)
        t = self.task(1)
        self.assertEqual(t["state"], "ready")
        self.assertIn("Open PR", t["auto_accept"]["failed"])

    def test_merge_profile_unchanged(self):
        """joão HQ (Merge): ready never reads GitHub for a verdict, and Accept merges as before."""
        self.spaces()
        self.add("HQ chore", space=self.HQ)
        self.work(1, "HQ chore")
        self.briefed(1, self.HQ)
        self.ready(1)
        self.assertFalse([c for c in self.calls if c[:2] == ("api", "--paginate") or c[:2] == ("pr", "edit")])
        self.assertNotIn("handoff", self.task(1))


class ExistingOpenPR(unittest.TestCase):
    """A real worktree pushes to its explicit base branch, which is already the head of a PR."""
    ROBO, HQ = DeliveryProfiles.ROBO, DeliveryProfiles.HQ
    setUp_auto, run_cmd, task, git = DeliveryProfiles.setUp_auto, DeliveryProfiles.run_cmd, DeliveryProfiles.task, DeliveryProfiles.git
    setUp = DeliveryProfiles.setUp
    spaces, settings, briefed = DeliveryProfiles.spaces, DeliveryProfiles.settings, DeliveryProfiles.briefed
    add, head, commit, ready, verdict = DeliveryProfiles.add, DeliveryProfiles.head, DeliveryProfiles.commit, DeliveryProfiles.ready, DeliveryProfiles.verdict
    target = "joao/fix/existing-pr"

    def worktree(self):
        import herdr_task.github as github
        from unittest import mock

        self.spaces()
        self.remote = os.path.join(self.tmp, "remote.git")
        self.github_url = "https://github.com/o/r.git"
        self.git(self.folder, "init", "-q", "--bare", self.remote)
        self.git(self.folder, "remote", "add", "origin", self.remote)
        self.git(self.folder, "switch", "-c", self.target)
        self.commit(self.folder, "original-pr-work")
        self.git(self.folder, "push", "origin", self.target)
        self.git(self.folder, "switch", "main")
        self.add("Update an existing pull request", space=self.ROBO, base=self.target)
        wt = os.path.join(self.tmp, "worker")
        branch = "joao/fix/worker-changes"
        self.git(self.folder, "worktree", "add", "-q", "-b", branch, wt, self.target)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1).update(state="running", started=self.now - 1000, worktree=wt, branch=branch, start=self.head(wt))
            s.dirty = True
        self.briefed(1, self.ROBO)
        self.git(self.folder, "remote", "set-url", "origin", self.github_url)
        self.gh_state.update(pr=7, head=self.head(wt))
        self.pulls = [7]
        self.pr_base, self.head_repo = "main", "o/r"
        self.listed_base = None
        orig_gh = github.gh

        def gh(*args, cwd=None):
            if args[:2] == ("repo", "view"):
                self.calls.append(args)
                return True, "o/r", ""
            if args[:2] == ("api", "repos/o/r/pulls/7"):
                self.calls.append(args)
                return True, json.dumps(self.pull(7)), ""
            if args[:2] == ("api", "--paginate") and args[2].startswith("repos/o/r/pulls?"):
                self.calls.append(args)
                rows = [self.pull(n) for n in self.pulls]
                if self.listed_base:
                    for row in rows:
                        row["base"]["ref"] = self.listed_base
                return True, "\n".join(json.dumps(row) for row in rows), ""
            return orig_gh(*args, cwd=cwd)

        for mod in (github, self.delivery):
            p = mock.patch.object(mod, "gh", gh)
            p.start()
            self.addCleanup(p.stop)
        no_open = mock.patch.object(github, "pr_open", side_effect=AssertionError("Tried to open a second PR"))
        no_open.start()
        self.addCleanup(no_open.stop)
        return wt

    def pull(self, number):
        st = self.gh_state
        return {"number": number, "state": st["state"], "html_url": f"https://github.com/o/r/pull/{number}",
                "head": {"ref": self.target, "sha": st["head"], "repo": {"full_name": self.head_repo}},
                "base": {"ref": self.pr_base, "repo": {"full_name": "o/r"}},
                "assignees": [{"login": a} for a in st["assignees"]]}

    def push(self, wt, remote="origin"):
        self.git(self.folder, "remote", "set-url", remote, self.remote)
        self.git(wt, "push", remote, f"HEAD:refs/heads/{self.target}")
        self.git(self.folder, "remote", "set-url", remote, self.github_url)
        self.gh_state["head"] = self.head(wt)

    def test_already_pushed_runs_delivery_and_accepts_to_awaiting(self):
        wt = self.worktree()
        self.commit(wt, "first-fix")
        self.push(wt)
        with self.assertRaisesRegex(self.Fail, "waits for Jarbas Local"):
            self.ready(1)
        self.assertEqual(self.gh_state["assignees"], ["someone", "joao"])
        self.verdict(self.head(wt))
        out = self.ready(1)
        self.assertEqual((out["state"], out["handoff"]["head"]), ("ready", self.head(wt)))
        self.assertNotIn("nothing_to_merge", self.task(1))
        self.assertEqual(self.run_cmd(self.commands.cmd_accept, id="1")["accepted"], "awaiting")
        self.assertEqual(self.task(1)["awaiting"]["pr"], 7)
        self.assertEqual(self.git(self.remote, "for-each-ref", "--format=%(refname)", "refs/heads"), f"refs/heads/{self.target}")

    def test_head_movement_requires_another_exact_approval(self):
        wt = self.worktree()
        self.commit(wt, "first-fix")
        self.push(wt)
        old_head = self.head(wt)
        self.verdict(old_head)
        self.ready(1)
        self.gh_state["head"] = "f" * 40
        with self.assertRaises(SystemExit):
            self.run_cmd(self.commands.cmd_accept, id="1")
        with self.assertRaisesRegex(self.Fail, "must match the task's commit"):
            self.ready(1, blocked="Review couldn't finish")
        self.assertEqual(self.task(1)["state"], "running")
        self.commit(wt, "second-fix")
        self.push(wt)
        with self.assertRaisesRegex(self.Fail, "waits for Jarbas Local"):
            self.ready(1)
        self.assertIsNone(self.task(1)["handoff"].get("verdict"))
        self.verdict(self.head(wt))
        self.ready(1)
        self.assertEqual(self.run_cmd(self.commands.cmd_accept, id="1")["accepted"], "awaiting")

    def test_wrong_or_ambiguous_target_has_no_assignment_or_handoff(self):
        wt = self.worktree()
        self.commit(wt, "first-fix")
        self.push(wt)
        self.pulls = [7, 8]
        with self.assertRaisesRegex(self.Fail, "found 2"):
            self.ready(1, blocked="Ambiguous target")
        self.pulls = []
        with self.assertRaisesRegex(self.Fail, "found 0"):
            self.ready(1)
        self.pulls = [7]
        self.head_repo = "fork/r"
        with self.assertRaisesRegex(self.Fail, "repository and branches"):
            self.ready(1)
        self.head_repo = "o/r"
        self.listed_base = "stale-base"
        with self.assertRaisesRegex(self.Fail, "expected repository and branches"):
            self.ready(1)
        self.listed_base = None
        for state in ("closed", "merged", ""):
            with self.subTest(state=state):
                self.gh_state["state"] = state
                with self.assertRaises(self.Fail):
                    self.ready(1)
        self.assertEqual(self.gh_state["assignees"], ["someone"])
        self.assertNotIn("pr", self.task(1))

    def test_wrong_push_remote_and_wrong_push_url_are_refused(self):
        wt = self.worktree()
        self.commit(wt, "first-fix")
        self.git(self.folder, "remote", "add", "other", self.remote)
        self.push(wt, "other")
        with self.assertRaisesRegex(self.Fail, "needs to be on origin"):
            self.ready(1)
        self.git(self.folder, "remote", "remove", "other")
        self.git(self.folder, "remote", "set-url", "origin", self.remote)
        # First reset the scratch remote so the next git push records a real update on origin.
        self.git(self.remote, "update-ref", f"refs/heads/{self.target}", self.task(1)["start"])
        self.push(wt)
        self.git(self.folder, "remote", "set-url", "--push", "origin", "git@github.com:wrong/r.git")
        with self.assertRaisesRegex(self.Fail, "fetch and push URLs"):
            self.ready(1)
        self.assertEqual(self.gh_state["assignees"], ["someone"])

    def test_empty_task_that_only_fast_forwards_does_not_adopt(self):
        wt = self.worktree()
        self.git(self.folder, "switch", self.target)
        self.commit(self.folder, "somebody-elses-work")
        self.push(self.folder)
        self.git(self.folder, "switch", "main")
        self.git(wt, "merge", "--ff-only", f"origin/{self.target}")
        self.assertEqual(self.ready(1)["state"], "ready")
        self.assertTrue(self.task(1)["nothing_to_merge"])
        self.assertNotIn("pr", self.task(1))
        self.assertEqual(self.run_cmd(self.commands.cmd_accept, id="1")["accepted"], "done")
        self.assertEqual(self.gh_state["assignees"], ["someone"])

    def test_missing_start_cannot_finish_a_detected_existing_pr_update(self):
        wt = self.worktree()
        self.commit(wt, "first-fix")
        self.push(wt)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1).pop("start")
            s.dirty = True
        with self.assertRaisesRegex(self.Fail, "verify the task's work"):
            self.ready(1)
        self.assertNotIn("pr", self.task(1))
        self.assertEqual(self.gh_state["assignees"], ["someone"])

    def test_tick_does_not_treat_the_push_as_a_merge(self):
        from herdr_task.github import own_work

        wt = self.worktree()
        self.commit(wt, "first-fix")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            self.assertEqual(own_work(s, s.find(1)), self.head(wt))
        self.push(wt)
        self.git(self.folder, "branch", "-f", self.target, f"origin/{self.target}")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            self.tick.facts(s, s.find(1), {"done": []})
        self.assertEqual(self.task(1)["state"], "running")
        with self.assertRaisesRegex(self.Fail, "waits for Jarbas Local"):
            self.ready(1)


class AwaitingReview(unittest.TestCase):
    """SHEP-15: the person's Accept of an Open PR hand-off whose pull request is open moves it to Awaiting review (an
    ongoing state), its review a signal read on GitHub by the tick, until GitHub says it merged or the person marks it
    Done. DeliveryProfiles' real task list, real worktrees and fake GitHub (any `pr merge` fails the test)."""
    ROBO, HQ = DeliveryProfiles.ROBO, DeliveryProfiles.HQ
    setUp = DeliveryProfiles.setUp
    setUp_auto, run_cmd, task, git = AutoAccept.setUp, Scheduled.run_cmd, Scheduled.task, AutoAccept.git
    tick_at, status, auto, on_main, work = AutoAccept.tick_at, AutoAccept.status, AutoAccept.auto, AutoAccept.on_main, SpaceAutoAccept.work
    settings, spaces, briefed, ready, verdict = (DeliveryProfiles.settings, DeliveryProfiles.spaces, DeliveryProfiles.briefed,
                                                 DeliveryProfiles.ready, DeliveryProfiles.verdict)
    open_pr_task, add, head, commit = DeliveryProfiles.open_pr_task, DeliveryProfiles.add, DeliveryProfiles.head, DeliveryProfiles.commit

    def accepted(self, title="Fix login", n=1):
        """An Open PR task handed off approved by Jarbas Local, then taken by the person: Awaiting review."""
        wt = self.open_pr_task(title, n)
        with self.assertRaises(self.Fail):
            self.ready(n)
        self.verdict(self.head(wt))
        self.ready(n)
        out = self.run_cmd(self.commands.cmd_accept, id=str(n))
        self.assertEqual(out["accepted"], "awaiting")
        return wt

    def signal(self, n=1):
        return self.task(n).get("pr_review") or {}

    def reads(self):
        return [c for c in self.calls if c[:2] == ("pr", "view")]

    def no_merge(self):
        self.assertNotIn(("pr", "merge"), [c[:2] for c in self.calls])

    def at(self, minutes):
        return self.now + int(minutes * 60000)

    def test_accept_moves_to_awaiting_review_and_only_the_merge_finishes_it(self):
        wt = self.accepted()
        t = self.task(1)
        self.assertEqual((t["state"], t["awaiting"]["pr"], t["awaiting"]["head"]), ("awaiting", 7, self.head(wt)))
        self.assertTrue(os.path.isdir(wt))  # its worktree stays while it waits
        self.assertNotIn("done_at", t)
        self.assertEqual(self.status(1), ("awaiting", "Checking GitHub"))
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            v = self.commands.view(s, s.find(1))
        self.assertEqual(v["status_text"], "Awaiting review")
        self.assertIn("Awaiting review", self.commands.line(v))
        # GitHub: open, no review rule on its base (no decision), no review yet; Jarbas Local's APPROVED comment is no
        # GitHub approval
        report = self.tick_at(self.at(0))
        r = self.signal()
        self.assertEqual((r["state"], r["text"], r["source"], r["decision"], r["fails"]),
                         ("awaiting_approval", "Awaiting approval", "reviews", None, 0))
        self.assertEqual(report["review_changed"], [{"ref": self.ref(1), "review": "awaiting_approval"}])
        # read again only when due
        n = len(self.reads())
        self.tick_at(self.at(1))
        self.assertEqual(len(self.reads()), n)
        # a person approves its head on GitHub: Approved, still ongoing (approval alone never finishes it)
        self.gh_state["reviews"] = [{"user": "ana", "state": "APPROVED", "commit": self.gh_state["head"], "at": "2026-11-18T10:00:00Z"}]
        self.tick_at(self.at(3))
        r = self.signal()
        self.assertEqual((r["state"], r["approvers"], self.task(1)["state"]), ("approved", ["ana"], "awaiting"))
        self.assertEqual(self.status(1), ("awaiting", "Approved"))
        # merged on GitHub (by someone, never Herdr): done, merged; its worktree goes
        self.gh_state["state"] = "merged"
        report = self.tick_at(self.at(6))
        t = self.task(1)
        self.assertEqual((t["state"], t["merged"], t["pr_review"]["state"]), ("done", True, "merged"))
        self.assertIn(1, report["done"])
        self.assertFalse(os.path.isdir(wt))
        self.no_merge()

    def ref(self, n):
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            return s.ref(s.find(n))

    def done(self, n):
        """The person's Done (herdr-task done)."""
        with self.redirect(self.io.StringIO()):
            self.commands.cmd_state(self.argparse.Namespace(folder=self.folder, json=True, id=str(n)), "done")

    def test_signal_counts_only_the_latest_review_of_the_current_head(self):
        sig = self.review.signal
        head, old = "h" * 40, "o" * 40
        v = {"state": "OPEN", "headRefOid": head, "reviewDecision": "", "isDraft": False}
        rv = lambda who, st, c=head, at="2026-11-18T10:00:00Z": {"user": who, "state": st, "commit": c, "at": at}
        # nothing, or only comments: awaiting approval
        self.assertEqual(sig(v, [], head)["state"], "awaiting_approval")
        self.assertEqual(sig(v, [rv("ana", "COMMENTED")], head)["state"], "awaiting_approval")
        # an approval of an older head (no rule dismisses it on GitHub): never counted, said as stale
        s1 = sig(v, [rv("ana", "APPROVED", old)], head)
        self.assertEqual((s1["state"], s1["stale_approvals"]), ("awaiting_approval", 1))
        # the latest approval of the head counts; a comment after it changes nothing
        s2 = sig(v, [rv("ana", "APPROVED", old, "2026-11-18T09:00:00Z"), rv("ana", "APPROVED", head, "2026-11-18T10:00:00Z"),
                     rv("ana", "COMMENTED", head, "2026-11-18T11:00:00Z")], head)
        self.assertEqual((s2["state"], s2["approvers"], s2["stale_approvals"]), ("approved", ["ana"], 0))
        # dismissed since: gone
        self.assertEqual(sig(v, [rv("ana", "APPROVED", head, "2026-11-18T10:00:00Z"), rv("ana", "DISMISSED", head, "2026-11-18T11:00:00Z")],
                             head)["state"], "awaiting_approval")
        # anyone asking for changes outweighs an approval
        s3 = sig(v, [rv("ana", "APPROVED"), rv("bo", "CHANGES_REQUESTED", old)], head)
        self.assertEqual((s3["state"], s3["requesters"]), ("changes_requested", ["bo"]))
        # who asked for changes then approved the head: approved
        self.assertEqual(sig(v, [rv("bo", "CHANGES_REQUESTED", old, "2026-11-18T09:00:00Z"), rv("bo", "APPROVED", head)], head)["state"], "approved")
        # GitHub's own decision, where its base has a review rule, is the answer (no reviews read for it)
        for decision, want in (("APPROVED", "approved"), ("CHANGES_REQUESTED", "changes_requested"), ("REVIEW_REQUIRED", "awaiting_approval")):
            out = sig({**v, "reviewDecision": decision}, None, head)
            self.assertEqual((out["state"], out["source"], out["decision"]), (want, "decision", decision))
        # draft, closed, merged
        self.assertEqual(sig({**v, "isDraft": True}, None, head)["state"], "draft")
        self.assertEqual(sig({**v, "state": "CLOSED"}, None, head)["state"], "closed")
        self.assertEqual(sig({**v, "state": "MERGED", "mergedAt": "x"}, None, head)["state"], "merged")
        # its head moved since the hand-off: said so
        self.assertTrue(sig(v, [], old)["head_moved"])
        self.assertFalse(sig(v, [], head)["head_moved"])

    def test_decision_from_github_reads_no_reviews_and_a_moved_head_drops_an_old_approval(self):
        wt = self.accepted()
        handed = self.head(wt)
        self.gh_state["decision"] = "APPROVED"
        self.tick_at(self.at(0))
        self.assertEqual((self.signal()["state"], self.signal()["source"]), ("approved", "decision"))
        self.assertFalse([c for c in self.calls if c[:2] == ("api", "--paginate") and "/reviews" in c[2]])
        # no rule on its base: an approval of the handed-off head, then someone pushes: the old approval doesn't count
        self.gh_state["decision"] = ""
        self.gh_state["reviews"] = [{"user": "ana", "state": "APPROVED", "commit": handed, "at": "2026-11-18T10:00:00Z"}]
        self.tick_at(self.at(3))
        self.assertEqual(self.signal()["state"], "approved")
        self.gh_state["head"] = "f" * 40
        self.tick_at(self.at(6))
        r = self.signal()
        self.assertEqual((r["state"], r["head_moved"], r["head"], r["stale_approvals"]), ("awaiting_approval", True, "f" * 40, 1))
        self.assertEqual(self.task(1)["state"], "awaiting")
        # draft: said so, still ongoing
        self.gh_state["draft"] = True
        self.tick_at(self.at(9))
        self.assertEqual((self.signal()["state"], self.task(1)["state"]), ("draft", "awaiting"))
        self.no_merge()

    def test_github_out_of_reach_backs_off_and_says_unavailable_only_once_it_lasts(self):
        self.accepted()
        self.gh_state["reviews"] = [{"user": "ana", "state": "APPROVED", "commit": self.gh_state["head"], "at": "2026-11-18T10:00:00Z"}]
        self.tick_at(self.at(0))
        self.assertEqual(self.signal()["state"], "approved")
        self.gh_state["offline"] = True
        tries = []
        t0 = self.at(3)
        clock = t0
        for _ in range(self.review.UNAVAILABLE_AFTER):
            self.tick_at(clock)
            r = self.signal()
            tries.append((r["fails"], r["next"] - clock))
            clock = r["next"]
        # 1, 2, 4 minutes apart; a blip keeps the last state, then it says unavailable (and what it was)
        self.assertEqual(tries, [(1, 60000), (2, 120000), (3, 240000)])
        r = self.signal()
        self.assertEqual((r["state"], r["was"], self.task(1)["state"]), ("unavailable", "approved", "awaiting"))
        self.assertIn("error connecting", r["error"])
        # never more often than its next try; bounded: at most RETRY_MAX apart
        n = len(self.calls)
        self.tick_at(r["next"] - 1)
        self.assertEqual(len(self.calls), n)
        for _ in range(8):
            self.tick_at(self.signal()["next"])
        self.assertEqual(self.signal()["next"] - self.signal()["checked"], self.review.RETRY_MAX)
        # back online: its real state again
        self.gh_state["offline"] = False
        self.tick_at(self.signal()["next"])
        r = self.signal()
        self.assertEqual((r["state"], r["fails"], r.get("was"), r["error"]), ("approved", 0, None, None))
        self.no_merge()

    def test_closed_stays_visible_and_only_the_persons_done_ends_it(self):
        wt = self.accepted()
        self.gh_state["state"] = "closed"
        self.tick_at(self.at(0))
        t = self.task(1)
        self.assertEqual((t["state"], t["pr_review"]["state"], t["pr_review"]["text"]), ("awaiting", "closed", "Closed without merging"))
        self.assertEqual(self.status(1), ("awaiting", "Closed without merging"))
        self.assertEqual(t["pr_review"]["next"] - t["pr_review"]["checked"], self.review.CLOSED_EVERY)
        # reopened: tracked again
        self.gh_state["state"] = "open"
        self.tick_at(t["pr_review"]["next"])
        self.assertEqual(self.signal()["state"], "awaiting_approval")
        # the person's Done: done, never merged; its worktree goes as the hand-off's Accept used to take it
        self.done(1)
        t = self.task(1)
        self.assertEqual((t["state"], t.get("merged"), t["done_by"], t["pr_review"]["state"]), ("done", None, "person", "awaiting_approval"))
        self.assertFalse(os.path.isdir(wt))
        # a Done task's pull request is never read again
        n = len(self.reads())
        self.tick_at(self.at(60))
        self.assertEqual(len(self.reads()), n)
        self.no_merge()

    def test_accept_of_an_already_merged_pull_request_is_done_merged(self):
        wt = self.open_pr_task()
        with self.assertRaises(self.Fail):
            self.ready(1)
        self.verdict(self.head(wt))
        self.ready(1)
        self.gh_state["state"] = "merged"
        out = self.run_cmd(self.commands.cmd_accept, id="1")
        self.assertEqual(out["accepted"], "handoff")
        t = self.task(1)
        self.assertEqual((t["state"], t["merged"]), ("done", True))
        self.assertNotIn("awaiting", t)

    def test_dependents_start_after_the_accept_as_before_and_reopen_clears_it(self):
        self.accepted()
        self.add("After it", space=self.ROBO, after="1")
        from herdr_task.queues import waiting_for
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            self.assertEqual(waiting_for(s, s.find(2)), [])
        args = self.argparse.Namespace(folder=self.folder, json=True, id="1")
        with self.redirect(self.io.StringIO()):
            self.commands.cmd_state(args, "reopen")
        t = self.task(1)
        self.assertEqual(t["state"], "running")
        self.assertFalse({"awaiting", "pr_review", "handoff", "handed_off"} & set(t))

    def legacy(self, n, title, done_gap=12, pr_state="open", **extra):
        """A task SHEP-7's Accept marked Done at once (handed_off and done_at a moment apart), its pull request #n."""
        self.add(title, space=self.ROBO)
        self.briefed(n, self.ROBO)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(n).update(state="done", mode="worktree", started=1, accepted_at=1000, handed_off=2000, done_at=2000 + done_gap,
                             ended_at=3000, handoff={"pr": 7, "repo": "o/r", "url": "https://github.com/o/r/pull/7", "head": "c" * 40,
                                                     "review": "jarbas-local", "verdict": "APPROVED"}, **extra)
            s.dirty = True
        return self.task(n)

    def test_an_older_done_handoff_of_an_open_pull_request_moves_to_awaiting_review_once(self):
        self.spaces()
        self.gh_state.update(pr=7, head="c" * 40)
        before = {n: self.legacy(n, title, **kw) for n, title, kw in (
            (1, "Like ROBO-9", {}),
            (2, "Done by hand later", {"done_gap": 3600000}),
            (3, "Merged since", {"merged": True}),
            (4, "Archived like ROBO-9", {"archived": 5000}))}
        # GitHub out of reach: nothing changes, asked again later
        self.gh_state["offline"] = True
        self.tick_at(self.at(0))
        self.assertEqual({n: self.task(n) for n in before}, before)
        self.gh_state["offline"] = False
        self.tick_at(self.at(0.5))
        self.assertEqual(self.task(1)["state"], "done")  # not due yet (backoff)
        report = {"started": [], "done": [], "attention": [], "fired": []}
        self.clock = self.at(2)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            self.tick.tick_store(s, report)
        self.assertEqual(sorted(report["awaiting_adopted"]), sorted([self.ref(1), self.ref(4)]))
        t = self.task(1)
        self.assertEqual((t["state"], t["awaiting"]["legacy"], t["awaiting"]["legacy_done_at"], t["awaiting"]["since"]),
                         ("awaiting", True, 2012, 2000))
        self.assertNotIn("done_at", t)
        a = self.task(4)
        self.assertEqual((a["state"], a.get("archived")), ("awaiting", None))
        # a Done made by hand, or a merged one, is left exactly as it was
        self.assertEqual(self.task(2), before[2])
        self.assertEqual(self.task(3), before[3])
        # its review is read like any other
        self.tick_at(self.at(3))
        self.assertEqual(self.signal(1)["state"], "awaiting_approval")

    def test_an_older_done_handoff_whose_pull_request_closed_stays_done(self):
        self.spaces()
        self.gh_state.update(pr=7, head="c" * 40, state="closed")
        before = self.legacy(1, "Closed since")
        self.tick_at(self.at(0))
        self.tick_at(self.at(60))
        self.assertEqual(self.task(1), before)
        # asked once, whatever process ticks next (the scheduler or the window's tick): kept on its list, not the task
        self.assertEqual(len(self.reads()), 1)
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            self.assertEqual(s.data["awaiting_legacy"], {"1": self.review.SETTLED})

    def test_news_says_it_awaits_review_and_when_the_signal_changes(self):
        self.accepted()
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            t = s.find(1)
            v, event, _ = self.news.news_state(s, t, [])
            self.assertEqual((v["status"], event), ("awaiting", "awaiting"))
            self.assertIn("is awaiting review: pull request #7 Checking GitHub", self.news.news_line(s, t, v, event))
        self.gh_state["decision"] = "CHANGES_REQUESTED"
        self.tick_at(self.at(0))
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            t = s.find(1)
            v, _, _ = self.news.news_state(s, t, [])
            line = self.news.news_line(s, t, v, "review")
        self.assertIn('event="review"', line)
        self.assertIn("review changed: pull request #7 Changes requested https://github.com/o/r/pull/7", line)

    def test_show_and_list_say_the_signal(self):
        self.accepted()
        self.gh_state["reviews"] = [{"user": "ana", "state": "APPROVED", "commit": "0" * 40, "at": "2026-11-18T10:00:00Z"}]
        self.tick_at(self.at(0))
        args = self.argparse.Namespace(folder=self.folder, json=False, id="1", evidence=False)
        out = self.io.StringIO()
        with self.redirect(out):
            self.commands.cmd_show(args)
        text = out.getvalue()
        self.assertIn("Awaiting review", text)
        self.assertIn("PR #7 · Awaiting approval", text)
        self.assertIn("review: Awaiting approval · no review rule on GitHub: no approval of its head; 1 approval(s) of an older head not counted", text)

    def test_the_scheduler_round_reads_a_list_with_only_awaiting_tasks(self):
        """The scheduler (automations.one_pass) ticks a list with nothing else at work when an awaiting read is due."""
        from unittest import mock
        import herdr_task.automations as au
        import herdr_task.autopilot as ap
        import herdr_task.home as home
        self.accepted()
        side = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, side, True)
        patches = [mock.patch.object(au, "STORE", side), mock.patch.object(au, "SEEN", os.path.join(side, ".seen.json")),
                   mock.patch.object(ap, "autopilot_pass", lambda r: None), mock.patch.object(home, "home_pass", lambda r: None),
                   mock.patch.object(au, "automations_pass", lambda *a: None)]
        patches += [mock.patch.object(au, n, lambda *a, **k: None) for n in (
            "retry_pass", "archive_pass", "news_pass", "end_done_pass", "memory_guard", "backup_pass", "cli_check_pass", "machines_pass")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.clock = self.at(0)
        au.one_pass({"started": [], "done": [], "attention": [], "fired": []})
        self.assertEqual(self.signal()["state"], "awaiting_approval")
        # not due: the round leaves the list alone
        n = len(self.reads())
        self.clock = self.at(1)
        au.one_pass({"started": [], "done": [], "attention": [], "fired": []})
        self.assertEqual(len(self.reads()), n)

    def test_merge_delivery_and_no_pr_cases_are_unchanged(self):
        """joão HQ (Merge): Accept merges as before, never Awaiting review; a hand-off blocked with no pull request is done."""
        self.spaces()
        self.add("HQ chore", space=self.HQ)
        self.work(1, "HQ chore")
        self.briefed(1, self.HQ)
        self.ready(1)
        out = self.run_cmd(self.commands.cmd_accept, id="1")
        self.assertEqual(out["accepted"], "merged")
        self.assertEqual((self.task(1)["state"], self.task(1)["merged"]), ("done", True))
        self.assertNotIn("awaiting", self.task(1))
        # Open PR, handed off blocked without a pull request (GitHub out of reach): done at Accept, as before
        self.add("Blocked", space=self.ROBO)
        self.work(2, "Blocked")
        self.briefed(2, self.ROBO)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(2).update(state="ready", ready_at=1, ready_turns={}, handoff={"blocked": "GitHub was down"})
            s.dirty = True
        out = self.run_cmd(self.commands.cmd_accept, id="2")
        self.assertEqual((out["accepted"], self.task(2)["state"]), ("handoff", "done"))


class BranchUpdates(unittest.TestCase):
    """SHEP-10: a branch update of a pull request the person named (herdr-task add --update-pr): the person's ask is its
    Accept, so the tick accepts it by itself once Herdr reads it clean on GitHub, in a Merge space and an Open PR space
    alike, and never changes either space's settings. A real throwaway repo with a real bare "origin" the worker pushes
    to (normal pushes, a force push in one test); GitHub is a fake that reads the pull request's head from that origin.
    Every gh call is recorded; a `pr merge` or `pr edit` fails the test (Herdr never merges or edits the pull request)."""
    ROBO, HQ = DeliveryProfiles.ROBO, DeliveryProfiles.HQ
    setUp_auto, run_cmd, task, git = AutoAccept.setUp, Scheduled.run_cmd, Scheduled.task, AutoAccept.git
    tick_at, status, settings, spaces = AutoAccept.tick_at, AutoAccept.status, DeliveryProfiles.settings, DeliveryProfiles.spaces
    ready = DeliveryProfiles.ready
    PASSED = [{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS", "startedAt": "1"}]

    def setUp(self):
        self.setUp_auto()
        from unittest import mock
        import herdr_task.branch_update as bu
        import herdr_task.settings as settings
        self.bu, self.settings_mod = bu, settings
        self.origin = os.path.join(self.tmp, "origin.git")
        subprocess.run(["git", "clone", "-q", "--bare", self.folder, self.origin], check=True)
        self.git(self.folder, "remote", "add", "origin", self.origin)
        # the pull request's branch: one commit of its own, pushed; then main moves on (it is behind)
        self.clone = os.path.join(self.tmp, "clone")
        subprocess.run(["git", "clone", "-q", self.origin, self.clone], check=True)
        self.git(self.clone, "checkout", "-q", "-b", "feat")
        self.commit(self.clone, "feat.txt")
        self.git(self.clone, "push", "-q", "origin", "feat")
        self.git(self.clone, "checkout", "-q", "main")
        self.commit(self.clone, "main.txt")
        self.git(self.clone, "push", "-q", "origin", "main")
        self.git(self.clone, "checkout", "-q", "feat")
        self.pr = {"number": 7, "state": "OPEN", "headRefName": "feat", "baseRefName": "main", "isCrossRepository": False,
                   "mergeable": "MERGEABLE", "checks": list(self.PASSED), "url": "https://github.com/o/r/pull/7"}
        self.calls = []

        def gh(*args, cwd=None):
            self.calls.append(args)
            if args[:2] in (("pr", "merge"), ("pr", "edit"), ("pr", "ready")):
                raise AssertionError(f"Herdr touched the pull request: {args}")
            if args[:2] == ("repo", "view"):
                return True, "o/r", ""
            if args[:2] == ("api", "repos/o/r/branches/main"):
                return True, self.ref("main"), ""
            if args[:2] == ("pr", "view") and args[2] == str(self.pr["number"]):
                p = self.pr
                return True, json.dumps({"number": p["number"], "state": p["state"], "url": p["url"], "headRefName": p["headRefName"],
                                         "baseRefName": p["baseRefName"], "headRefOid": self.ref(p["headRefName"]),
                                         "isCrossRepository": p["isCrossRepository"], "mergeable": p["mergeable"],
                                         "statusCheckRollup": p["checks"]}), ""
            if args[:2] == ("pr", "view"):
                return False, "", "no pull requests found"
            return False, "", "not faked"
        p = mock.patch.object(bu, "gh", gh)
        p.start()
        self.addCleanup(p.stop)

    def ref(self, branch):
        return self.git(self.origin, "rev-parse", f"refs/heads/{branch}")

    def commit(self, wt, name):
        with open(os.path.join(wt, name), "w") as f:
            f.write(name)
        self.git(wt, "add", "-A")
        self.git(wt, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", name)

    def update(self, n=1, space=None, **kw):
        """The Assistant's add for "update #7 with main", then its worker started (as begin() would)."""
        out = self.run_cmd(self.commands.cmd_add, title="Update #7 with main", prompt="Bring main in.", update_pr="7",
                           space=space, **kw)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(n)
            self.settings_mod.keep_delivery(t, space)
            block = self.settings_mod.settings_block(s, t, space, ["claude"])
            t.update(state="running", started=1)
            s.dirty = True
        return out, block

    def merge_and_push(self):
        """The worker's update: main merged in and pushed with a normal push."""
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "-c", "user.name=T", "-c", "user.email=t@example.com", "merge", "-q", "--no-edit", "origin/main")
        self.git(self.clone, "push", "-q", "origin", "feat")

    def settings_now(self):
        with open(os.path.join(self.tmp, "settings.json")) as f:
            return f.read()

    # ---- what add keeps and what the brief says ----

    def test_add_reads_the_pull_request_and_its_brief_says_how(self):
        self.spaces()
        before = self.settings_now()
        out, block = self.update(space=self.ROBO)
        t = self.task(1)
        bu = t["branch_update"]
        self.assertEqual((t["mode"], bu["pr"], bu["repo"], bu["branch"], bu["base"], bu["how"]), ("here", 7, "o/r", "feat", "main", "merge"))
        self.assertEqual((bu["from"], bu["base_at"]), (self.ref("feat"), self.ref("main")))
        self.assertEqual((t["auto_accept"]["by"], t["accept_default"], t["set"]["proof"]), ("branch-update", "task", "off"))
        self.assertFalse(t.get("worktree") or t.get("branch"))
        # the Open PR space's Delivery never applies: no hand-off, nothing merged, and the how is in the brief
        self.assertNotIn("- Delivery:", block)
        self.assertIn("- Merge: never: you update pull request #7's own branch", block)
        line = next(x for x in block.splitlines() if x.startswith("- Branch update:"))
        for words in ("https://github.com/o/r/pull/7", "`feat`", "`git merge origin/main`", "never a rebase", "normal `git push`, never force",
                      "gh pr checks 7 --watch", "accepted by itself", "Never merge the pull request", "touch no other branch",
                      "set by the assistant for this task"):
            self.assertIn(words, line)
        self.assertEqual(self.settings_now(), before)  # no space's setting changed

    def test_rebase_only_when_asked_and_it_asks_before_a_force_push(self):
        self.spaces()
        _, block = self.update(space=self.HQ, rebase=True)
        self.assertEqual(self.task(1)["branch_update"]["how"], "rebase")
        line = next(x for x in block.splitlines() if x.startswith("- Branch update:"))
        self.assertIn("rebase `feat` onto `origin/main`, as the person asked", line)
        self.assertIn("ask the person in your chat (question tool) before any `--force-with-lease`", line)
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_add, title="Plain", rebase=True)  # --rebase alone is no branch update

    def test_refused_for_a_closed_fork_other_repo_or_unknown_pull_request_and_with_a_worktree(self):
        cases = [({"state": "MERGED"}, "7", "merged"), ({"isCrossRepository": True}, "7", "fork"),
                 ({}, "https://github.com/x/y/pull/7", "x/y"), ({}, "8", "couldn't read"), ({}, "seven", "number or link")]
        for change, ref, words in cases:
            with self.subTest(words=words):
                self.pr.update({"state": "OPEN", "isCrossRepository": False, **change})
                with self.assertRaises(self.Fail) as e:
                    self.run_cmd(self.commands.cmd_add, title="Update", update_pr=ref)
                self.assertIn(words, str(e.exception).lower())
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_add, title="Update", update_pr="7", worktree=True)
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            self.assertEqual(s.data["tasks"], [])  # nothing added by a refusal

    # ---- accepted by itself when clean, in both delivery profiles ----

    def test_clean_update_is_accepted_by_itself_in_a_merge_and_an_open_pr_space(self):
        # roboflow: Open PR, Accept when ready off; joão HQ: Merge, and its Accept when ready off here too
        self.spaces()
        self.settings({"spaces": {self.HQ: {"folder": "/srv/hq", "tasks": {"delivery": "merge", "auto_accept": False}},
                                  self.ROBO: {"folder": self.folder, "tasks": {"delivery": "open_pr", "pr_assign": "joao",
                                                                               "pr_review": "jarbas-local"}}}})
        before = self.settings_now()
        for n, space in ((1, self.ROBO), (2, self.HQ)):
            with self.subTest(space=space):
                self.pr["checks"] = [{"name": "test", "status": "IN_PROGRESS", "conclusion": "", "startedAt": "1"}]
                self.update(n, space=space)
                self.merge_and_push()
                # checks still run: ready waits (Working), nothing accepted
                with self.assertRaises(self.Fail) as e:
                    self.ready(n)
                self.assertIn("checks still run", str(e.exception))
                self.assertEqual(self.task(n)["state"], "running")
                self.pr["checks"] = list(self.PASSED)
                out = self.ready(n)
                self.assertEqual(out["state"], "ready")
                c = self.task(n)["branch_update"]["check"]
                self.assertTrue(c["clean"], c)
                self.assertIn("contains main", c["line"])
                self.assertEqual(self.status(n), ("working", "Accepting by itself"))
                # a fresh list read from disk each tick, as after a restart
                report = self.tick_at(int(__import__("time").time() * 1000) + n)
                self.assertEqual(report.get("auto_accepted"), [{"ref": f"APP-{n}", "how": "done"}])
                t = self.task(n)
                self.assertEqual((t["state"], t.get("accepted_by"), t.get("merged")), ("done", "auto", None))
                self.assertNotIn("handoff", t)
                self.assertNotIn("pr", t)
                # the news says what Herdr found
                with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
                    line = __import__("herdr_task.news", fromlist=["x"]).news_line(s, t, {}, "done")
                self.assertIn("(auto-accept) · Branch update checked: pull request #7", line)
                # the next one starts from main moved on again
                self.git(self.clone, "checkout", "-q", "main")
                self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
                self.commit(self.clone, f"main{n}.txt")
                self.git(self.clone, "push", "-q", "origin", "main")
                self.git(self.clone, "checkout", "-q", "feat")
        self.assertEqual(self.settings_now(), before)
        # Herdr itself pushed nothing and never touched the pull request beyond reading it
        self.assertFalse([c for c in self.calls if c[0] == "pr" and c[1] != "view"])
        # a normal task in the Open PR space is still never accepted by itself
        self.run_cmd(self.commands.cmd_add, title="Feature", space=self.ROBO)
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_auto_accept, id="3", off=False)

    # ---- anything not clean waits for the person, saying why ----

    def attempt(self, n, prepare, after_ready=None):
        self.update(n, space=self.ROBO)
        prepare()
        self.ready(n)
        if after_ready:
            after_ready()
        report = self.tick_at(int(__import__("time").time() * 1000) + n)
        t = self.task(n)
        self.assertEqual(t["state"], "ready")
        self.assertNotIn("auto_accepted", report)
        self.assertEqual(self.status(n)[0], "ready")  # the person's Accept now
        return report["auto_accept_failed"][0]["why"], t

    def test_failing_checks_conflicts_a_missing_base_a_force_push_or_a_moved_head_wait_for_the_person(self):
        self.spaces()

        def failing():
            self.merge_and_push()
            self.pr["checks"] = [{"name": "lint", "status": "COMPLETED", "conclusion": "FAILURE", "startedAt": "1"}]

        def conflicting():
            self.merge_and_push()
            self.pr["mergeable"] = "CONFLICTING"

        def not_merged():
            self.commit(self.clone, "other.txt")  # pushed, but main never came in
            self.git(self.clone, "push", "-q", "origin", "feat")

        def forced():
            self.git(self.clone, "fetch", "-q", "origin")
            self.git(self.clone, "-c", "user.name=T", "-c", "user.email=t@example.com", "rebase", "-q", "origin/main")
            self.git(self.clone, "push", "-q", "--force-with-lease", "origin", "feat")

        def moved():
            self.commit(self.clone, "later.txt")
            self.git(self.clone, "push", "-q", "origin", "feat")
        cases = [(failing, None, "checks failing: lint"), (conflicting, None, "conflicts with main"),
                 (not_merged, None, "doesn't contain main"), (forced, None, "history was rewritten"),
                 (self.merge_and_push, moved, "moved to")]
        for n, (prepare, after, words) in enumerate(cases, 1):
            with self.subTest(words=words):
                self.pr.update(checks=list(self.PASSED), mergeable="MERGEABLE")
                why, t = self.attempt(n, prepare, after)
                self.assertIn(words, why)
                self.assertEqual(t["auto_accept"]["failed"], why)
                # the person's own Accept still takes it: done, nothing merged
                self.run_cmd(self.commands.cmd_accept, id=str(n), agent=None, argv=None)
                self.assertEqual(self.task(n)["state"], "done")
                # back to a pull request behind main for the next case
                self.git(self.clone, "checkout", "-q", "main")
                self.git(self.clone, "pull", "-q", "--no-rebase", "origin", "main")
                self.commit(self.clone, f"next{n}.txt")
                self.git(self.clone, "push", "-q", "origin", "main")
                self.git(self.clone, "checkout", "-q", "feat")
                self.git(self.clone, "reset", "-q", "--hard", "origin/feat")

    def test_unpushed_work_refuses_ready_and_no_auto_accept_keeps_it_for_the_person(self):
        self.spaces()
        self.update(1, space=self.HQ, no_auto_accept=True)
        self.assertNotIn("auto_accept", self.task(1))
        # the worker merged in the folder's own copy of the branch but didn't push it
        self.git(self.folder, "fetch", "-q", "origin")
        self.git(self.folder, "checkout", "-q", "-b", "feat", "origin/feat")
        self.git(self.folder, "-c", "user.name=T", "-c", "user.email=t@example.com", "merge", "-q", "--no-edit", "origin/main")
        with self.assertRaises(self.Fail) as e:
            self.ready(1)
        self.assertIn("push it (a normal `git push`, never force)", str(e.exception))
        self.git(self.folder, "push", "-q", "origin", "feat")
        self.assertEqual(self.ready(1)["state"], "ready")
        self.assertTrue(self.task(1)["branch_update"]["check"]["clean"])
        self.assertNotIn("auto_accepted", self.tick_at(int(__import__("time").time() * 1000)))
        self.assertEqual(self.status(1)[0], "ready")

    def test_every_assistant_reads_the_branch_update_rule_from_its_template(self):
        """The rule lives in templates/assistant.md, the one prompt every space's Assistant (Claude, Codex or Cursor)
        starts from, after any restart; herdr-task carries the rest (the brief, the checks, the accept)."""
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            tpl = f.read()
        for words in ("--update-pr 280", "Only the pull requests they named in that message", "add `--rebase` only when the person says rebase",
                      "Their ask is its Accept", "whatever the space's Delivery or Accept when ready, which you never change for it",
                      "A conflict, a failing check or a rewritten history waits for the person", "is a normal task they accept as usual"):
            self.assertIn(words, tpl)


class ReadyPullRequestBranch(unittest.TestCase):
    """Real Git delivery with a task worktree and a second clone acting as GitHub's Update branch."""
    setUp_auto, run_cmd, add, task, git = AutoAccept.setUp, Scheduled.run_cmd, Scheduled.add, Scheduled.task, AutoAccept.git
    worktree_task = AutoAccept.worktree_task

    def setUp(self):
        from unittest import mock
        self.setUp_auto()
        from herdr_task import github
        self.mock, self.github = mock, github
        self.branch, self.pr_branch = "task/1", "task/1"
        self.origin = os.path.join(self.tmp, "origin.git")
        self.clone = os.path.join(self.tmp, "other-clone")
        self.git(self.folder, "init", "-q", "--bare", "--initial-branch=main", self.origin)
        self.git(self.folder, "remote", "add", "origin", self.origin)
        self.git(self.folder, "push", "-q", "origin", "main")
        self.wt = self.worktree_task("Fix delivery", 1)
        self.git(self.folder, "clone", "-q", self.origin, self.clone)
        self.pr = {"number": 7, "url": "https://github.com/o/r/pull/7", "repo": "o/r"}
        self.calls = []
        for mod, name, value in ((github, "gh", self.gh), (github, "github", lambda s: "o/r"),
                                 (self.commands, "github", lambda s: "o/r")):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def gh(self, *args, **kwargs):
        self.calls.append(args)
        if args[:2] == ("pr", "list"):
            return True, "[]", ""
        if args[:2] == ("pr", "view"):
            if args[-1] == ".state":
                return True, "OPEN", ""
            if args[-1] == ".body":
                return True, "Existing description", ""
            return True, json.dumps({"state": "OPEN", "headRefOid": self.remote_head()}), ""
        if args[:2] == ("pr", "create"):
            return True, self.pr["url"], ""
        return False, "", "not faked"

    def configure(self, **changes):
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1).update(changes)
            s.dirty = True

    def head(self):
        return self.git(self.wt, "rev-parse", "HEAD")

    def remote_head(self):
        return self.git(self.origin, "rev-parse", f"refs/heads/{self.pr_branch}")

    def commit(self, folder, name):
        Path(folder, name).write_text(name)
        self.git(folder, "add", name)
        self.git(folder, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", name)

    def ready(self):
        return self.run_cmd(self.commands.cmd_ready, id="1", summary="Keep the PR up to date.", details=None,
                            proof=None, agents_md=None)

    def track_pr(self, target=None):
        pr = dict(self.pr)
        if target:
            self.pr_branch = pr["branch"] = target
        self.git(self.wt, "push", "-q", "origin", f"{self.branch}:refs/heads/{self.pr_branch}")
        self.git(self.clone, "fetch", "-q", "origin")
        self.git(self.clone, "checkout", "-q", "-b", self.pr_branch, f"origin/{self.pr_branch}")
        self.configure(pr=pr)

    def update_branch(self):
        self.git(self.clone, "checkout", "-q", "main")
        self.commit(self.clone, "updated-base.txt")
        self.git(self.clone, "push", "-q", "origin", "main")
        self.git(self.clone, "checkout", "-q", self.pr_branch)
        self.git(self.clone, "-c", "user.name=Test", "-c", "user.email=test@example.com", "merge", "-q", "--no-edit", "main")
        self.git(self.clone, "push", "-q", "origin", self.pr_branch)
        return self.remote_head()

    def test_fetched_github_update_is_kept_and_ready_records_its_head(self):
        self.track_pr()
        worker = self.head()
        updated = self.update_branch()
        self.git(self.wt, "fetch", "-q", "origin")
        self.assertEqual(self.git(self.wt, "rev-parse", f"origin/{self.branch}"), updated)
        self.assertEqual(self.head(), worker)
        self.ready()
        self.assertEqual(self.remote_head(), updated, "Ready rewound the pull request after the worker fetched")
        self.assertEqual(self.head(), updated)
        self.assertEqual((self.task(1)["head"], self.task(1)["pr"]["number"]), (updated, 7))

    def test_new_branch_push_equality_noop_and_local_ahead_push(self):
        self.git(self.wt, "config", "remote.origin.mirror", "true")
        with self.mock.patch.object(self.github, "git", wraps=self.github.git) as git_calls:
            self.ready()
            self.assertEqual(self.remote_head(), self.head())
            self.assertEqual(self.git(self.wt, "rev-parse", "--abbrev-ref", "@{upstream}"), f"origin/{self.branch}")
            git_calls.reset_mock()
            self.ready()
            self.assertFalse(any("push" in c.args[1:] for c in git_calls.call_args_list))
            self.commit(self.wt, "more-work.txt")
            self.ready()
            self.assertEqual(self.remote_head(), self.head())
            pushes = [c.args for c in git_calls.call_args_list if "push" in c.args[1:]]
            self.assertEqual(len(pushes), 1)
            self.assertFalse(any(arg.startswith(("--force", "+")) for arg in pushes[0][2:]))

    def test_continued_pr_uses_its_remote_branch_without_a_tracking_fetch(self):
        self.track_pr("feature")
        updated = self.update_branch()
        self.assertNotEqual(self.git(self.wt, "rev-parse", "origin/feature"), updated)
        self.ready()
        self.assertEqual(self.head(), updated)
        self.commit(self.wt, "follow-up.txt")
        self.ready()
        self.assertEqual(self.remote_head(), self.head())
        self.assertEqual(self.git(self.origin, "branch", "--list", self.branch), "")
        self.assertEqual(self.task(1)["pr"]["branch"], "feature")

    def test_diverged_branches_are_left_intact(self):
        self.track_pr()
        self.commit(self.wt, "local.txt")
        local = self.head()
        self.commit(self.clone, "remote.txt")
        self.git(self.clone, "push", "-q", "origin", self.pr_branch)
        remote = self.remote_head()
        with self.assertRaisesRegex(self.Fail, "diverged.*Fetch and reconcile"):
            self.ready()
        self.assertEqual((self.head(), self.remote_head()), (local, remote))
        self.assertEqual((self.task(1)["state"], self.task(1)["pr"]), ("running", self.pr))

    def test_remote_that_advances_after_inspection_cannot_be_rewound(self):
        self.track_pr()
        self.commit(self.wt, "local.txt")
        local = self.head()
        newer = []
        real_git = self.github.git

        def git(wt, *args):
            if "push" in args:
                self.commit(self.clone, "raced.txt")
                self.git(self.clone, "push", "-q", "origin", self.pr_branch)
                newer.append(self.remote_head())
                self.git(self.wt, "fetch", "-q", "origin")
            return real_git(wt, *args)

        with self.mock.patch.object(self.github, "git", git), self.assertRaises(SystemExit):
            self.ready()
        self.assertEqual(len(newer), 1)
        self.assertEqual((self.head(), self.remote_head()), (local, newer[0]))
        self.assertEqual(self.task(1)["state"], "running")
        self.assertIn("non-fast-forward", self.task(1)["attention"])

    def test_behind_worktree_preserves_ignored_files_that_block_the_merge(self):
        self.track_pr()
        local, updated = self.head(), self.update_branch()
        exclude = Path(self.folder, ".git", "info", "exclude")
        exclude.write_text("updated-base.txt\n")
        collision = Path(self.wt, "updated-base.txt")
        collision.write_text("local ignored work")
        with self.assertRaisesRegex(self.Fail, "Couldn't fast-forward"):
            self.ready()
        self.assertEqual(collision.read_text(), "local ignored work")
        self.assertEqual((self.head(), self.remote_head()), (local, updated))

    def test_behind_worktree_on_another_branch_is_left_alone(self):
        self.track_pr()
        local, updated = self.head(), self.update_branch()
        self.git(self.wt, "checkout", "-q", "-b", "different-branch")
        with self.assertRaisesRegex(self.Fail, "Check out task/1 in its task worktree"):
            self.ready()
        self.assertEqual((self.head(), self.remote_head()), (local, updated))
        self.assertEqual(self.git(self.wt, "rev-parse", self.branch), local)

    def test_unreadable_remote_refuses_before_push(self):
        self.track_pr()
        local = self.head()
        self.git(self.wt, "remote", "set-url", "--push", "origin", os.path.join(self.tmp, "missing.git"))
        with self.mock.patch.object(self.github, "git", wraps=self.github.git) as git_calls:
            with self.assertRaisesRegex(self.Fail, "Couldn't read origin's task/1.*Check remote access"):
                self.ready()
        self.assertFalse(any("push" in c.args[1:] for c in git_calls.call_args_list))
        self.assertEqual((self.head(), self.remote_head()), (local, local))

    def test_local_review_requires_the_reconciled_head_on_every_retry(self):
        self.track_pr()
        old, updated = self.head(), self.update_branch()
        self.git(self.wt, "fetch", "-q", "origin")
        review = {"result": "report", "at": 2, "head": old}
        self.configure(review_gate=True, brief_review={"on": True, "rounds": 3}, reviews=[review])
        for _ in range(2):
            with self.assertRaisesRegex(self.Fail, f"final commit {updated[:7]}.*isn't reviewed"):
                self.ready()
            self.assertEqual((self.task(1)["state"], self.task(1)["head"]), ("running", updated))
        self.configure(reviews=[review, {**review, "head": updated}])
        self.assertEqual(self.ready()["state"], "ready")
        self.assertEqual(self.task(1)["pr"]["ready_head"], updated)

    def test_tracked_pr_handoff_requires_approval_of_the_reconciled_head(self):
        from herdr_task import delivery
        self.track_pr()
        old, updated = self.head(), self.update_branch()
        self.configure(set={"delivery": "open_pr", "pr_review": "jarbas-local"},
                       handoff={"pr": 7, "head": old, "verdict": "APPROVED"})
        approved, asked = {old}, []

        def gate(review, repo, number, head):
            asked.append(head)
            return {"verdict": "APPROVED", "url": "review"} if head in approved else {}

        def facts(repo, number):
            return {"state": "open", "head": self.remote_head(), "assignees": []}

        with self.mock.patch.object(delivery, "pr_facts", facts), self.mock.patch.object(delivery, "gate_verdict", gate):
            with self.assertRaisesRegex(self.Fail, f"approval of its exact head {updated[:7]}"):
                self.ready()
            t = self.task(1)
            self.assertEqual((t["state"], t["head"], t["handoff"].get("verdict")), ("running", updated, None))
            approved.add(updated)
            t = self.ready()
        self.assertEqual(asked, [updated, updated])
        self.assertEqual((t["state"], t["handoff"]["head"], t["handoff"]["verdict"]), ("ready", updated, "APPROVED"))

    def test_accept_will_not_merge_a_pr_that_moves_after_ready(self):
        self.track_pr()
        updated = self.update_branch()
        self.ready()
        self.commit(self.clone, "after-ready.txt")
        self.git(self.clone, "push", "-q", "origin", self.pr_branch)
        with self.mock.patch.object(self.commands, "pr_view", lambda t: {"state": "OPEN", "headRefOid": self.remote_head()}):
            with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
                result = self.commands.merge_now(s, s.find(1))
        self.assertIn("moved after Ready", result)
        self.assertEqual(self.task(1)["pr"]["ready_head"], updated)
        self.assertNotIn(("pr", "merge"), [c[:2] for c in self.calls])


class MouseReports(unittest.TestCase):
    """SHEP-13: mouse reports Codex typed into its own box ("[<65;101;61M": a wheel move whose ESC reached it apart
    from the rest) are no one's draft: messages to it aren't held for them, and they're deleted before a send instead
    of going out in front of it. Words in the box (a draft, reports among them or not) are never touched."""

    R1, R2 = "[<65;101;61M", "[<64;101;61M"

    def setUp(self):
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import news, machines
        self.news, self.machines, self.mock = news, machines, mock
        self.store = tempfile.mkdtemp()
        p = mock.patch.object(news, "HELD", os.path.join(self.store, ".held.json"))
        p.start()
        self.addCleanup(p.stop)

    def codex(self, box, app="codex", on_quiet="", on_keys=""):
        """A Codex terminal as hc sees it: its box, the keys pressed, what was sent. on_quiet / on_keys: a report
        landing while hc waits for quiet before the F12 / the next keys."""
        t = {"box": box, "keys": [], "sent": [], "on_quiet": on_quiet, "on_keys": on_keys}
        rec = {"address": "t1", "state": "live", "status": {"app": app, "state": "idle"}, "labels": {"herdr.agent": app}}
        screen = lambda: f"  history\n\n› {t['box']}\n\n  GPT-6.2-Sol low · ~/proj\n  ← for agents · ? for shortcuts\n"

        def hc(argv, **kw):
            out = ""
            if argv[:2] == ["hc", "get"]:
                out = json.dumps(rec)
            elif argv[:2] == ["hc", "read"]:
                out = screen()
            elif argv[:2] == ["hc", "keys"]:
                keys = argv[3:]
                if keys == ["f12"]:
                    t["box"] += t["on_quiet"]
                    t["on_quiet"] = ""
                else:
                    t["box"] += t["on_keys"]
                    t["on_keys"] = ""
                t["keys"].append(keys)
                for k in keys:
                    if k == "backspace":
                        t["box"] = t["box"][:-1]
            elif argv[:2] == ["hc", "send"]:
                t["sent"].append(t["box"] + argv[3])
                t["box"] = ""
            return subprocess.CompletedProcess(argv, 0, out, "")

        t["hc"], t["rec"] = hc, rec
        n, mock = self.news, self.mock
        for p in (mock.patch.object(n, "run", hc), mock.patch.object(n, "guard", lambda a: None),
                  mock.patch.object(n.subprocess, "run", hc),
                  mock.patch.object(n, "hc_json", lambda *a: rec if a[0] == "get" else None),
                  mock.patch.object(n, "screen_raw", lambda address, there=None: "\x1b[1;1H" + screen().replace("\n", "\r\n"))):
            p.start()
            self.addCleanup(p.stop)
        return t

    def test_reports_alone_are_no_draft(self):
        n = self.news
        self.assertEqual(n.typing("t1", self.codex(self.R1 + self.R2)["rec"]), None)
        self.assertEqual(n.typing("t1", self.codex("fix the login bug" + self.R1)["rec"]), "input")
        self.assertEqual(n.typing("t1", self.codex(self.R1 + "please review")["rec"]), "input")
        self.assertEqual(n.typing("t1", self.codex("see [<b>] tag")["rec"]), "input")
        # another CLI's box: as it was (only Codex types reports)
        self.assertEqual(n.typing("t1", self.codex(self.R1, app="claude")["rec"]), "input")

    def test_settle_deletes_reports_alone_after_quiet(self):
        t = self.codex(self.R1 + self.R2, on_quiet=self.R2)
        self.assertTrue(self.news.settle("t1"))
        self.assertEqual(t["box"], "")
        # the wait for quiet first, then the box as it is then (the report that came meanwhile too)
        self.assertEqual(t["keys"][0], ["f12"])
        self.assertEqual(t["keys"][1], ["end"] + ["backspace"] * len(self.R1 + self.R2 + self.R2))

    def test_settle_never_touches_words(self):
        for box in ("fix the login bug" + self.R1, self.R1 + "please review", "see [<b>] tag", "[<65;101;61"):
            t = self.codex(box)
            ok = self.news.settle("t1")
            self.assertEqual(t["box"], box)
            self.assertFalse(any("backspace" in k for k in t["keys"]), box)
            self.assertEqual(ok, not self.news.REPORTS.search(box), box)

    def test_settle_other_clis_and_no_box(self):
        t = self.codex(self.R1, app="claude")
        self.assertTrue(self.news.settle("t1"))
        self.assertEqual((t["box"], t["keys"]), (self.R1, []))
        t = self.codex(self.R1)
        t["rec"]["status"]["app"] = "codex"
        with self.mock.patch.object(self.news, "codex_box", lambda s: None):
            self.assertTrue(self.news.settle("t1"))
        self.assertEqual(t["keys"], [])

    def test_codex_box(self):
        b = self.news.codex_box
        self.assertEqual(b("x\n› [<65;1;1M\n\n  model · ~\n  ? for shortcuts"), "[<65;1;1M")
        self.assertEqual(b("› a long one\n  that wraps\n\n  model"), "a long onethat wraps")
        self.assertIsNone(b("› old message\n" + "\n".join(f"line {i}" for i in range(9))))
        self.assertIsNone(b("no box here"))

    def test_send_or_hold_sends_clean_words(self):
        t = self.codex(self.R1 + self.R2)
        self.assertEqual(self.news.send_or_hold("t1", "<herdr-assistant>hi</herdr-assistant>", "news"), "sent")
        self.assertEqual(t["sent"], ["<herdr-assistant>hi</herdr-assistant>"])
        t = self.codex("my draft" + self.R1)
        self.assertEqual(self.news.send_or_hold("t1", "hi", "news"), "held")
        self.assertEqual((t["sent"], t["box"]), ([], "my draft" + self.R1))

    def test_held_message_goes_once_reports_are_gone(self):
        n = self.news
        t = self.codex(self.R1)
        n.hold("t1", "later", "news")
        n.held_pass({})
        self.assertEqual(t["sent"], ["later"])

    def test_remote_tell(self):
        """tell-assistant to another machine's Assistant: its loop no longer waits a minute and gives up."""
        t = self.codex(self.R1 + self.R2)
        with self.mock.patch.object(self.machines, "_hops", lambda names, hows, inner: inner), \
                self.mock.patch.object(self.machines.subprocess, "run", t["hc"]), \
                self.mock.patch.object(self.machines, "guard", lambda a: None), \
                self.mock.patch.object(self.machines.time, "sleep", lambda s: None):
            self.assertTrue(self.machines._deliver(["vmb"], ["herdr-core"], "t1", "<herdr-assistant>hi</herdr-assistant>"))
        self.assertEqual(t["sent"], ["<herdr-assistant>hi</herdr-assistant>"])

    def test_remote_tell_reads_no_codex_history(self):
        """SHEP-14: herdr-core reads a full-screen app's history by scrolling it, with wheel reports at its screen's
        middle: the very "[<65;101;61M" Codex types into its box. After a tell-assistant send, only its screen is read."""
        t = self.codex("")
        reads = []

        def hc(argv, **kw):
            if argv[:2] == ["hc", "read"]:
                reads.append(argv[argv.index("--lines") + 1] if "--lines" in argv else "0")
            return t["hc"](argv, **kw)

        with self.mock.patch.object(self.machines, "_hops", lambda names, hows, inner: inner), \
                self.mock.patch.object(self.machines.subprocess, "run", hc), \
                self.mock.patch.object(self.machines, "guard", lambda a: None), \
                self.mock.patch.object(self.machines.time, "sleep", lambda s: None):
            self.assertTrue(self.machines._deliver(["vmb"], ["herdr-core"], "t1", "<herdr-assistant>hi</herdr-assistant>"))
        self.assertTrue(reads)
        self.assertEqual(set(reads), {"0"})

    def test_history_lines(self):
        n = self.news
        self.assertEqual(n.history_lines(self.codex("")["rec"], 40), 0)
        self.assertEqual(n.history_lines({"foreground": {"name": "codex"}}, 40), 0)
        self.assertEqual(n.history_lines({"status": {"app": "claude"}}, 40), 40)
        self.assertEqual(n.history_lines(None, 40), 40)


class AwaitingDeploy(unittest.TestCase):
    """SHEP-16: a roboflow/roboflow Open PR hand-off whose pull request merged moves to Awaiting deploy, followed on
    GitHub until the deploys its section lists are verified on master, its section says plainly none, or the person's
    Done. AwaitingReview's real task list and worktrees; GitHub is a fake (no workflow is ever dispatched for real: the
    dispatch is a recorded fixture). The workflows' dispatch headers and the PR template are roboflow/roboflow master's
    (test/fixtures/roboflow-deploy)."""
    ROBO, HQ = DeliveryProfiles.ROBO, DeliveryProfiles.HQ
    setUp_review = AwaitingReview.setUp
    setUp_auto, run_cmd, task, git = AutoAccept.setUp, Scheduled.run_cmd, Scheduled.task, AutoAccept.git
    tick_at, status, auto, on_main, work = AutoAccept.tick_at, AutoAccept.status, AutoAccept.auto, AutoAccept.on_main, SpaceAutoAccept.work
    settings, spaces, briefed, ready, verdict = (DeliveryProfiles.settings, DeliveryProfiles.spaces, DeliveryProfiles.briefed,
                                                 DeliveryProfiles.ready, DeliveryProfiles.verdict)
    open_pr_task, add, head, commit = DeliveryProfiles.open_pr_task, DeliveryProfiles.add, DeliveryProfiles.head, DeliveryProfiles.commit
    accepted, at, ref, done = AwaitingReview.accepted, AwaitingReview.at, AwaitingReview.ref, AwaitingReview.done
    FIX = os.path.join(ROOT, "test", "fixtures", "roboflow-deploy")
    MC, MASTER, OLD = "m" * 40, "a" * 40, "0" * 40
    ROBO9 = ("## Github Actions Required to Deploy\n\nList exactly which deploys this change needs. The Deploy PR workflow reads "
             "this section as the\ndeploy list, so an example left here is deployed to staging.\n\n<!--\n    Deploy Admin\n-->\n\n"
             "functions:light-v2-agent,functions:light-v2-asyncTask,functions:light-v2-workflowEvals\n\nDeploy Hosting\n\nAPI\n\n"
             "### Infrastructure impact\n\nNone.\n")
    INDEX = ('addfn_httpv2("light.v2.agent", x)\naddfn_pubsubv2(\n  "light.v2.asyncTask", y)\naddfn_httpv2("light.v2.workflowEvals", z)\n'
             'addfn_httpv2("light.v2.api", a)\naddfn_httpv2("light.v2.query", q)\n')

    def setUp(self):
        self.setUp_review()
        from unittest import mock
        import herdr_task.deploy as deploy
        self.deploy = deploy
        self.files = {}
        for f in os.listdir(self.FIX):
            with open(os.path.join(self.FIX, f)) as fh:
                self.files[(".github/" + f) if f.endswith(".md") else (".github/workflows/" + f)] = fh.read()
        self.files["app/functions/index.js"] = self.INDEX
        self.fixture = dict(self.files)
        self.dep = {"base": "master", "body": self.ROBO9, "merged_at": "2026-11-18T12:00:00Z", "master": self.MASTER,
                    "anc": {(self.MC, self.MASTER)}, "runs": {}, "parents": {}, "posts": [], "return_id": True, "post_error": None,
                    "offline": False, "next_id": 9000}
        review_gh = self.review.gh

        def gh(*args, cwd=None):
            d, st = self.dep, self.gh_state
            if d["offline"] or st["offline"]:
                self.calls.append(args)
                return False, "", "error connecting to api.github.com"
            if args[:2] == ("pr", "view") and args[-1].startswith("number,state,baseRefName"):
                self.calls.append(args)
                merged = st["state"] == "merged"
                return True, json.dumps({"number": st["pr"], "state": "MERGED" if merged else st["state"].upper(), "baseRefName": d["base"],
                                         "headRefName": "task/1", "headRefOid": st["head"], "mergeCommit": {"oid": self.MC} if merged else None,
                                         "mergedAt": d["merged_at"] if merged else None, "body": d["body"],
                                         "url": f"https://github.com/o/r/pull/{st['pr']}"}), ""
            if args[:2] == ("pr", "list"):
                self.calls.append(args)
                return True, json.dumps(d["parents"].get(args[args.index("--head") + 1], [])), ""
            if args[0] == "api" and "/compare/" in args[1]:
                self.calls.append(args)
                a, b = args[1].split("/compare/")[1].split("...")
                b = d["master"] if b == "master" else b
                return True, "identical" if a == b else "ahead" if (a, b) in d["anc"] else "diverged", ""
            if args[0] == "api" and args[1] == "repos/o/r/commits/master":
                return True, d["master"], ""
            if args[0] == "api" and "/contents/" in args[1]:
                path = args[1].split("/contents/")[1].split("?")[0]
                return (True, self.files[path], "") if path in self.files else (False, "", "HTTP 404: Not Found")
            if args[0] == "api" and "/actions/workflows/" in args[1] and "/runs?" in args[1]:
                self.calls.append(args)
                f = args[1].split("/actions/workflows/")[1].split("/")[0]
                return True, "\n".join(json.dumps(r) for r in d["runs"].get(f, [])), ""
            if args[:3] == ("api", "-X", "POST"):
                self.calls.append(args)
                f = args[3].split("/actions/workflows/")[1].split("/")[0]
                fields = dict(a.split("=", 1) for a in args[4:] if "=" in a)
                inputs = {k[len("inputs["):-1]: v for k, v in fields.items() if k.startswith("inputs[")}
                d["posts"].append({"file": f, "ref": fields["ref"], "inputs": inputs})
                if d["post_error"]:
                    return False, "", d["post_error"]
                rid = d["next_id"] = d["next_id"] + 1
                self.gh_run(f, self.title(f, inputs), d["master"], "queued", rid=rid)
                return True, (json.dumps({"workflow_run_id": rid, "run_url": "x", "html_url": f"https://github.com/o/r/actions/runs/{rid}"})
                              if d["return_id"] else ""), ""
            return review_gh(*args, cwd=cwd)
        for mod, name, value in ((deploy, "gh", gh), (deploy, "CONFIGS", {"o/r": {**deploy.ROBOFLOW, "repo": "o/r"}}),
                                 (deploy, "now", lambda: self.clock if self.clock is not None else int(__import__("time").time() * 1000))):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    # ---- the fake GitHub's runs ----

    def iso(self, ms):
        import datetime
        return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def title(self, f, inputs):
        """The run's title as the workflow's run-name makes it (prod, EU not skipped)."""
        tag = "[Prod + EU Prod]" if inputs.get("environment") == "prod" and inputs.get("skip_eu") != "true" else "[Staging + EU Staging]"
        sfx = {"both": "", "hosting": " (hosting only)", "functions": " (functions only)"}
        return {"deploy-function.yaml": f"{tag} Deploy {inputs.get('deploy_only')}",
                "deploy-api.yaml": f"{tag} Deploy API{sfx.get(inputs.get('deploy_target'), '')}",
                "deploy-hosting.yaml": f"{tag} Deploy Hosting"}[f]

    def gh_run(self, f, title, head, status="completed", conclusion=None, actor="joao", rid=None, at=None):
        d = self.dep
        rid = rid or (d.__setitem__("next_id", d["next_id"] + 1) or d["next_id"])
        r = {"id": rid, "title": title, "head_sha": head, "head_branch": "master", "status": status, "conclusion": conclusion,
             "created": self.iso(at or self.clock or 0), "url": f"https://github.com/o/r/actions/runs/{rid}", "actor": actor,
             "event": "workflow_dispatch"}
        d["runs"].setdefault(f, []).insert(0, r)
        return r

    def finish_runs(self, conclusion="success"):
        for rs in self.dep["runs"].values():
            for r in rs:
                if r["status"] != "completed":
                    r.update(status="completed", conclusion=conclusion)

    def merged(self):
        """Accepted (Awaiting review), then merged on GitHub: Awaiting deploy at the next tick."""
        wt = self.accepted()
        self.gh_state["state"] = "merged"
        report = self.tick_at(self.at(0))
        return wt, report

    def rec(self, n=1):
        return self.task(n).get("deploy") or {}

    def deploy_cmd(self, n=1, yes=False, only=None, ok=True):
        try:
            return self.run_cmd(self.commands.cmd_deploy, id=str(n), yes=yes, only=only)
        except SystemExit:
            if ok:
                raise
            return None

    def targets(self, n=1):
        return {x["key"]: x["status"] for x in self.rec(n).get("targets") or []}

    # ---- the flow ----

    def test_merged_on_master_waits_for_its_deploys_dispatched_by_the_person_and_verified_on_github(self):
        wt, report = self.merged()
        t = self.task(1)
        self.assertEqual((t["state"], t["merged"], self.rec()["state"]), ("deploying", True, "unknown"))
        self.assertNotIn(1, report["done"])
        self.assertFalse(os.path.isdir(wt))  # the merge took its worktree, as before
        self.assertEqual(self.status(1), ("deploying", "Checking GitHub"))
        # read: landed on master at its merge commit; ROBO-9's section is the plan, template prose and comments not
        self.tick_at(self.at(1))
        d = self.rec()
        self.assertEqual((d["state"], d["landing"]["state"], d["landing"]["sha"], d["plan"]["state"]), ("ready", "landed", self.MC, "ready"))
        self.assertEqual(self.targets(), {"function:light-v2-agent": "ready", "function:light-v2-asyncTask": "ready",
                                          "function:light-v2-workflowEvals": "ready", "hosting": "ready", "api:functions": "ready",
                                          "api:hosting": "ready"})
        self.assertNotIn("Deploy Admin", json.dumps(d["targets"]))  # the template's commented example is no target
        # the preview: exact workflows, ref, environment and inputs; nothing sent
        out = self.deploy_cmd()
        self.assertTrue(out["preview"]["enabled"])
        units = {u["file"]: u for u in out["preview"]["units"]}
        self.assertEqual(units["deploy-function.yaml"]["inputs"], {"environment": "prod", "force": "false", "skip_eu": "false",
                                                                   "deploy_only": "functions:light-v2-agent,functions:light-v2-asyncTask,functions:light-v2-workflowEvals"})
        self.assertEqual(units["deploy-api.yaml"]["inputs"], {"environment": "prod", "force": "false", "skip_eu": "false", "deploy_target": "both"})
        self.assertEqual(units["deploy-hosting.yaml"]["inputs"], {"environment": "prod", "skip_eu": "false"})
        self.assertEqual({u["ref"] for u in units.values()}, {"master"})
        self.assertEqual(self.dep["posts"], [])
        # someone's newer run of another function, a run of its function before the landing, an EU-skipped one and a
        # staging one: none counts
        self.gh_run("deploy-function.yaml", "[Prod + EU Prod] Deploy functions:light-v2-query", self.MASTER, conclusion="success")
        self.gh_run("deploy-function.yaml", "[Prod + EU Prod] Deploy functions:light-v2-agent", self.OLD, conclusion="success")
        self.gh_run("deploy-function.yaml", "[Prod — EU SKIPPED] Deploy functions:light-v2-agent", self.MASTER, conclusion="success")
        self.gh_run("deploy-function.yaml", "[Staging + EU Staging] Deploy functions:light-v2-agent", self.MASTER, conclusion="success")
        self.tick_at(self.at(7))
        self.assertEqual(set(self.targets().values()), {"ready"})
        # the person's --yes: one dispatch per workflow, on master, to prod; submitted is not passed
        out = self.deploy_cmd(yes=True)
        self.assertEqual(sorted(p["file"] for p in self.dep["posts"]), ["deploy-api.yaml", "deploy-function.yaml", "deploy-hosting.yaml"])
        self.assertEqual({(p["ref"], p["inputs"]["environment"]) for p in self.dep["posts"]}, {("master", "prod")})
        self.assertTrue(all(p["inputs"].get("force", "false") == "false" and p["inputs"].get("skip_eu") == "false" for p in self.dep["posts"]))
        self.assertTrue(all(x["ok"] and x["run_id"] and x["ref_sha"] == self.MASTER for x in out["sent"]))
        self.assertEqual(set(self.targets().values()), {"submitted"})
        self.assertEqual(self.task(1)["state"], "deploying")
        # a second --yes now sends nothing: every target is submitted or running
        self.assertIsNone(self.deploy_cmd(yes=True, ok=False))
        self.assertEqual(len(self.dep["posts"]), 3)
        # GitHub: queued, then running; the function run fails: failed, its run linked; still deploying
        self.tick_at(self.at(8))
        self.assertEqual(set(self.targets().values()), {"running"})
        self.assertEqual(self.rec()["state"], "running")
        fn = next(r for r in self.dep["runs"]["deploy-function.yaml"] if r["status"] != "completed")
        fn.update(status="completed", conclusion="failure")
        self.tick_at(self.at(9))
        d = self.rec()
        self.assertEqual((d["state"], self.targets()["function:light-v2-agent"]), ("running", "failed"))
        self.assertEqual(next(x for x in d["targets"] if x["key"] == "function:light-v2-agent")["run"]["url"], fn["url"])
        self.finish_runs()
        self.tick_at(self.at(10))
        self.assertEqual((self.rec()["state"], self.targets()["hosting"], self.targets()["api:functions"]), ("failed", "success", "success"))
        # a retry dispatches only what failed (the three functions' run), then it passes: done
        self.deploy_cmd(yes=True)
        self.assertEqual([p["file"] for p in self.dep["posts"][3:]], ["deploy-function.yaml"])
        self.finish_runs()
        report = self.tick_at(self.at(12))
        t = self.task(1)
        self.assertEqual((t["state"], t["deploy"]["state"], t["deploy"]["text"]), ("done", "success", "Deployed"))
        self.assertIn(1, report["done"])
        self.assertTrue(all(x["run"]["by"] == "herdr" for x in t["deploy"]["targets"]))

    def test_a_deploy_someone_else_ran_counts_by_its_title_and_head_and_says_so(self):
        self.dep["body"] = "## Github Actions Required to Deploy\n\nDeploy Hosting\n\n## Docs\n"
        self.merged()
        self.tick_at(self.at(1))
        self.assertEqual(self.targets(), {"hosting": "ready"})
        # someone deploys hosting with notice from a newer master holding the landing commit
        newer = "b" * 40
        self.dep["anc"].add((self.MC, newer))
        self.gh_run("frontend-refresh-notice.yaml", "[Prod + EU Prod] Deploy Hosting with Notice · dataset: toast", newer, conclusion="success", actor="ana")
        self.tick_at(self.at(7))
        t = self.task(1)
        self.assertEqual((t["state"], t["deploy"]["targets"][0]["run"]["by"], t["deploy"]["targets"][0]["run"]["actor"]), ("done", "other", "ana"))
        self.assertEqual(self.dep["posts"], [])

    def test_stacked_pull_request_waits_for_the_merge_that_lands_it_on_master(self):
        # ROBO-9: merged into a feature branch, not master: waiting, never deployable, nothing dispatched
        self.dep.update(base="joao/evals/agent-experience-bundle", anc=set())
        parent = {"number": 19700, "state": "OPEN", "baseRefName": "master", "headRefOid": "f" * 40, "mergeCommit": None, "mergedAt": None,
                  "url": "https://github.com/o/r/pull/19700"}
        self.dep["parents"]["joao/evals/agent-experience-bundle"] = [parent]
        self.dep["anc"].add((self.MC, "f" * 40))
        self.merged()
        self.tick_at(self.at(1))
        d = self.rec()
        self.assertEqual((d["state"], d["landing"]["state"], d["landing"]["via"]["pr"]), ("waiting", "waiting", 19700))
        self.assertIn("waits for #19700", d["landing"]["why"])
        self.assertEqual(set(self.targets().values()), {"waiting"})
        out = self.deploy_cmd()
        self.assertFalse(out["preview"]["enabled"])
        self.assertIsNone(self.deploy_cmd(yes=True, ok=False))
        self.assertEqual(self.dep["posts"], [])
        # a run on master now (before the stack landed) deploys old code: never counted
        self.gh_run("deploy-hosting.yaml", "[Prod + EU Prod] Deploy Hosting", self.MASTER, conclusion="success")
        # the parent squash-merges into master: its merge commit (not a descendant of the child's) is the landing
        landed = "c" * 40
        parent.update(state="MERGED", mergeCommit={"oid": landed}, mergedAt="2026-11-18T14:00:00Z")
        self.dep.update(master=landed)
        self.tick_at(self.at(12))
        d = self.rec()
        self.assertEqual((d["state"], d["landing"]["sha"], d["landing"]["via"]["pr"]), ("ready", landed, 19700))
        self.assertEqual(self.targets()["hosting"], "ready")  # the old run still doesn't count
        self.deploy_cmd(yes=True)
        self.assertEqual({p["ref"] for p in self.dep["posts"]}, {"master"})
        self.finish_runs()
        self.tick_at(self.at(14))
        self.assertEqual(self.task(1)["state"], "done")

    def test_a_merged_parent_that_never_held_it_is_no_landing(self):
        self.dep.update(base="feat/x", anc=set())
        self.dep["parents"]["feat/x"] = [{"number": 5, "state": "MERGED", "baseRefName": "master", "headRefOid": "e" * 40,
                                          "mergeCommit": {"oid": "d" * 40}, "mergedAt": "x", "url": "u"}]
        self.merged()
        self.tick_at(self.at(1))
        d = self.rec()
        self.assertEqual((d["state"], d["landing"]["state"]), ("waiting", "waiting"))
        self.assertIn("nothing merges feat/x into master yet", d["landing"]["why"])

    def test_explicit_none_finishes_and_a_missing_or_unclear_section_never_does(self):
        self.dep["body"] = "## Github Actions Required to Deploy\n\nNone.\n\n## Docs\n"
        self.merged()
        report = self.tick_at(self.at(1))
        t = self.task(1)
        self.assertEqual((t["state"], t["deploy"]["state"], t["deploy"]["text"]), ("done", "none", "No deploy needed"))
        self.assertIn(1, report["done"])

    def test_unavailable_or_unclear_plans_stay_until_the_persons_done(self):
        for body, state in (("## Description\n\nno deploy section here\n", "unavailable"),
                            ("## Github Actions Required to Deploy\n\nYOUR_ANSWER\n", "unavailable"),
                            ("## Github Actions Required to Deploy\n\n<!-- nothing -->\n\n## Docs\n", "unavailable"),
                            ("## Github Actions Required to Deploy\n\nProbably the API, if the routes moved\n", "manual"),
                            ("## Github Actions Required to Deploy\n\nDeploy Rules (firestore) before API\n", "manual")):
            self.dep["body"] = body
            d = {"repo": "o/r", "pr": 7, "targets": [], "dispatches": []}
            self.gh_state.update(pr=7, state="merged", head="h" * 40)
            self.deploy.refresh(d, self.deploy.GitHub("o/r"))
            self.assertEqual(d["state"], state, body)
            self.assertFalse(self.deploy.preview(d)["enabled"], body)
        self.gh_state.update(pr=None, state="open")
        self.dep["body"] = "## Github Actions Required to Deploy\n\n\n## Docs\n"
        self.merged()
        for m in (1, 20, 60):
            self.tick_at(self.at(m))
        t = self.task(1)
        self.assertEqual((t["state"], t["deploy"]["state"]), ("deploying", "unavailable"))
        self.assertIn("empty", t["deploy"]["plan"]["why"])
        self.done(1)
        t = self.task(1)
        self.assertEqual((t["state"], t["done_by"], t["deploy"]["state"]), ("done", "person", "unavailable"))
        self.assertEqual(self.dep["posts"], [])

    def test_dispatch_rereads_github_and_refuses_what_changed(self):
        self.merged()
        self.tick_at(self.at(1))
        # the section edited after the plan was read: an unclear line now; --yes re-reads it and sends nothing
        self.dep["body"] = self.ROBO9.replace("API\n", "API, and maybe universe\n")
        out = self.deploy_cmd(yes=True, ok=False)
        self.assertIsNone(out)
        self.assertEqual(self.dep["posts"], [])
        self.assertEqual(self.rec()["state"], "manual")
        self.assertIn("maybe universe", " ".join(self.rec()["plan"]["unclear"]))
        # put back, but the workflow on master changed its inputs: unverified, never dispatched
        self.dep["body"] = self.ROBO9
        self.files[".github/workflows/deploy-hosting.yaml"] = self.files[".github/workflows/deploy-hosting.yaml"].replace(
            "      skip_eu:\n", "      deploy_everything:\n        type: boolean\n        default: true\n      skip_eu:\n")
        self.assertIsNone(self.deploy_cmd(yes=True, ok=False))
        self.assertEqual(self.dep["posts"], [])
        self.assertEqual(self.targets()["hosting"], "unverified")
        # master's head no longer holds the landing (a force push): refused
        self.files[".github/workflows/deploy-hosting.yaml"] = self.fixture[".github/workflows/deploy-hosting.yaml"]
        self.dep["master"] = "9" * 40
        self.dep["anc"].add((self.MC, self.MASTER))
        self.assertIsNone(self.deploy_cmd(yes=True, ok=False))
        self.assertEqual(self.dep["posts"], [])

    def test_a_dispatch_without_a_run_id_or_with_a_lost_answer_is_never_sent_twice_nor_given_another_run(self):
        self.dep["body"] = "## Github Actions Required to Deploy\n\nDeploy Hosting\n"
        self.merged()
        self.tick_at(self.at(1))
        # GitHub took it but said nothing back (an older API): submitted; its run is the one of its title by João after it
        self.dep["return_id"] = False
        self.clock = self.at(2)
        self.deploy_cmd(yes=True)
        self.assertEqual(self.targets()["hosting"], "submitted")
        self.assertEqual(len(self.dep["posts"]), 1)
        mine = self.dep["runs"]["deploy-hosting.yaml"][0]
        mine.update(status="in_progress")
        # Ana's own Deploy Hosting a moment later: not Herdr's
        self.gh_run("deploy-hosting.yaml", "[Prod + EU Prod] Deploy Hosting", self.MASTER, status="queued", actor="ana", at=self.at(2.5))
        self.tick_at(self.at(3))
        x = self.rec()["dispatches"][-1]
        self.assertEqual(x["run_id"], mine["id"])
        # a POST whose answer was lost (no HTTP refusal): submitted; --yes again sends nothing while it is looked for
        self.dep["runs"].clear()
        self.dep["post_error"] = "Post https://api.github.com/...: net/http: timeout awaiting response headers"
        self.dep["return_id"] = True
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(1)
            t["deploy"]["dispatches"] = []
            t["deploy"]["targets"][0]["status"] = "ready"
            s.dirty = True
        self.assertIsNone(self.deploy_cmd(yes=True, ok=False))
        self.assertEqual(len(self.dep["posts"]), 2)
        self.tick_at(self.at(4))
        self.assertEqual(self.targets()["hosting"], "submitted")
        self.dep["post_error"] = None
        self.assertIsNone(self.deploy_cmd(yes=True, ok=False))
        self.assertEqual(len(self.dep["posts"]), 2)

    def test_github_out_of_reach_backs_off_and_keeps_what_it_was(self):
        self.merged()
        self.tick_at(self.at(1))
        self.dep["offline"] = True
        for m in (7, 8, 10):
            self.tick_at(self.at(m))
        d = self.rec()
        self.assertEqual((d["text"], d["was"], d["fails"], d["state"]), ("GitHub unavailable", "ready", 3, "ready"))
        self.assertEqual(d["next"], self.at(14))  # again after 1, 2, 4 minutes
        self.assertEqual(self.task(1)["state"], "deploying")
        self.dep["offline"] = False
        self.tick_at(self.at(60))
        self.assertEqual((self.rec()["text"], self.rec().get("was")), ("Ready to deploy", None))

    def test_other_repos_finish_at_the_merge_as_before(self):
        from unittest import mock
        with mock.patch.object(self.deploy, "CONFIGS", {}):
            wt, report = self.merged()
        t = self.task(1)
        self.assertEqual((t["state"], t["merged"], "deploy" in t), ("done", True, False))
        self.assertIn(1, report["done"])

    def test_show_list_and_news_say_it(self):
        self.merged()
        self.tick_at(self.at(1))
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            t = s.find(1)
            v = self.commands.view(s, t)
            news = self.news.news_line(s, t, v, "deploy")
        self.assertEqual(v["status_text"], "Awaiting deploy")
        self.assertIn("PR #7 · Ready to deploy · 0 of 6 passed", self.commands.line(v))
        self.assertIn("Ready to deploy", news)
        txt = "\n".join(self.deploy.lines(v["deploy"]))
        for w in ("landed on master at mmmmmmm", "light-v2-agent: not run yet · Deploy Function on master to prod",
                  "https://github.com/o/r/actions/workflows/deploy-hosting.yaml"):
            self.assertIn(w, txt)

    # ---- the parts ----

    def test_plan_reads_only_what_the_section_says(self):
        plan = self.deploy.plan
        fns = self.deploy.functions_at(self.INDEX)
        sec = lambda *ls: "\n".join(ls)
        items = lambda p: [(a, b) for a, b, _ in p["items"]]
        self.assertEqual(items(plan(sec("`functions:light-v2-agent, functions:light.v2.asyncTask`", "- API (hosting only)"), fns)),
                         [("function", "light-v2-agent"), ("function", "light-v2-asyncTask"), ("api", "hosting")])
        for none in ("None.", "N/A", "No deploy needed", "none"):
            self.assertEqual(plan(none, fns)["state"], "none", none)
        for unclear in ("None, but API later", "Deploy API if the routes moved", "functions:light-v2-agent=10",
                        "functions:light-v2-api", "functions:universe-v2-server", "light-v2-agent", "Deploy functions"):
            self.assertEqual(plan(unclear, fns)["state"], "manual", unclear)
        self.assertEqual(plan(sec("None", "API"), fns)["state"], "manual")
        # the conventions' mapping: light-v2-api with the API workflow is the API's
        p = plan(sec("functions:light-v2-api", "API"), fns)
        self.assertEqual((p["state"], items(p)), ("ready", [("api", "functions"), ("api", "hosting")]))
        # a function not registered where it landed: unverified
        p = plan("functions:light-v2-nope", fns)
        self.assertEqual((p["state"], p["items"]), ("manual", [("function", "light-v2-nope", False)]))
        # a workflow Herdr never runs: a manual step
        self.assertEqual(items(plan("Deploy Rules", fns)), [("manual", "deploy-rules.yaml")])
        for missing in (None, "", "YOUR_ANSWER"):
            self.assertEqual(plan(missing, fns)["state"], "unavailable")
        tpl = self.deploy.template_lines(self.files[".github/pull_request_template.md"])
        self.assertEqual(plan(self.deploy.deploy_section(self.files[".github/pull_request_template.md"]), fns, tpl)["state"], "unavailable")

    def test_master_workflows_match_what_herdr_sends_and_a_change_unverifies_them(self):
        chk = self.deploy.check_workflow
        for key, w in self.deploy.WORKFLOWS.items():
            self.assertIsNone(chk(key, self.files[".github/workflows/" + w["file"]]), key)
        fn = self.files[".github/workflows/deploy-function.yaml"]
        self.assertIn("deploy_only", chk("function", fn.replace("      deploy_only:", "      only:")))
        self.assertIn("prod", chk("function", fn.replace("          - prod\n", "")))
        self.assertIn("run titles", chk("function", fn.replace("'[Prod + EU Prod]'", "'[Production]'")))
        self.assertIn("requires", chk("function", fn.replace("      force:", "      ticket:\n        required: true\n      force:")))
        self.assertIn("no workflow_dispatch", chk("function", fn.replace("workflow_dispatch", "workflow_call")))

    def test_run_titles_name_the_target_in_prod_only(self):
        cov = self.deploy.run_covers
        f = "deploy-function.yaml"
        self.assertTrue(cov("function", "light-v2-agent", "[Prod + EU Prod] Deploy functions:light-v2-query,functions:light.v2.Agent=50", f))
        self.assertFalse(cov("function", "light-v2-agent", "[Prod + EU Prod] Deploy functions:light-v2-agentx", f))
        self.assertFalse(cov("function", "light-v2-agent", "[Prod — EU SKIPPED] Deploy functions:light-v2-agent", f))
        self.assertFalse(cov("function", "light-v2-agent", "[EU Prod] Deploy functions:light-v2-agent", f))
        a = "deploy-api.yaml"
        self.assertTrue(cov("api", "hosting", "[Prod + EU Prod] Deploy API", a))
        self.assertTrue(cov("api", "hosting", "[Prod + EU Prod] Deploy API (hosting only)", a))
        self.assertFalse(cov("api", "functions", "[Prod + EU Prod] Deploy API (hosting only)", a))
        self.assertTrue(cov("hosting", None, "[Prod + EU Prod] Deploy Hosting with Notice · models: modal", "frontend-refresh-notice.yaml"))
        self.assertFalse(cov("hosting", None, "[Prod + EU Prod] Publish Refresh Notice", "frontend-refresh-notice.yaml"))
        self.assertFalse(cov("hosting", None, "[Prod + EU Prod] Deploy Hosting", "deploy-admin.yaml"))


class AssistantTaskProvider(unittest.TestCase):
    """Exercise the task commands and scheduler with a scratch repo and fake hc terminals."""

    run_cmd = Scheduled.run_cmd
    add = Scheduled.add
    task = Scheduled.task
    tick_at = Scheduled.tick_at

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import automations, commands, launch, settings, tick
        self.mock, self.settings, self.automations = mock, settings, automations
        begin = commands.begin
        Scheduled.setUp(self)
        self.folder = os.path.realpath(self.folder)
        self.terminals, self.runs = {}, []
        self.source = "sp-assistant"
        self.dest = "sp-target"

        def metadata(*args):
            if args[0] == "get":
                return self.terminals.get(args[1])
            if args[0] == "ls":
                return {"terminals": list(self.terminals.values())}
            self.fail(f"Unexpected read: {args}")

        def run(args, **kw):
            self.assertEqual(args[:2], ["hc", "run"])
            self.runs.append(args)
            return subprocess.CompletedProcess(args, 0, '{"address": "t-worker"}', "")

        for target, key, value in [
            (commands, "begin", begin), (tick, "begin", begin), (automations, "begin", begin),
            (commands, "worker_argv", settings.worker_argv), (tick, "worker_argv", settings.worker_argv),
            (commands, "caller_space", launch.caller_space), (commands, "sandbox", mock.Mock(sandboxed=lambda argv: False)),
            (launch, "hc_json", metadata), (launch, "run", run),
            (launch, "track", lambda *args: None), (launch, "low_priority", lambda argv, name: argv),
        ]:
            patch = mock.patch.object(target, key, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.write_settings({"everywhere": {"worker": {"agent": "claude", "model": "opus", "effort": "high", "perm": "manual"}}})

    def write_settings(self, config):
        with open(self.settings.SETTINGS, "w") as f:
            json.dump(config, f)

    def caller(self, cli, addr="t-assistant", **fields):
        self.terminals[addr] = {"address": addr, "state": "live", "labels": {
            "herdr.role": "coordinator", "herdr.agent": cli, "herdr.coordinator.space": self.source,
            "herdr.coordinator.tab": "tb-assistant"}, **fields}
        os.environ["HC_TERMINAL_ID"] = addr
        return addr

    def start(self, id, **kwargs):
        return self.run_cmd(self.commands.cmd_start, id=id, **kwargs)

    def worker(self, id):
        return self.task(id)["agents"][-1]

    def shown_agent(self, id):
        shown = self.run_cmd(self.commands.cmd_show, id=id)
        return next(line for line in shown["settings"] if line["label"] == "Agent")

    def test_codex_cursor_claude_and_pi_launch_as_the_assistant(self):
        for reported, wanted in [("codex", "codex"), ("agent", "cursor"), ("claude-code", "claude"), ("pi", "pi")]:
            with self.subTest(cli=reported):
                addr = self.caller(reported)
                task = self.add("From the Assistant", here=True, space=self.dest)
                self.start(task["id"], now=True)
                self.assertEqual(self.worker(task["id"])["agent"], wanted)
                self.assertEqual(self.worker(task["id"])["parent"], addr)
                self.assertIn(f"herdr.task.space={self.dest}", self.runs[-1])
                self.assertIn("herdr.coordinator=tb-assistant", self.runs[-1])

    def test_provider_captured_at_add_survives_switch_and_shell_start(self):
        addr = self.caller("codex")
        task = self.add("Added before a switch", here=True)
        self.caller("cursor", addr="t-new")
        next_task = self.add("Added after a switch", here=True)
        os.environ.pop("HC_TERMINAL_ID")
        self.assertEqual(self.shown_agent(task["id"])["by"], "assistant")
        self.start(task["id"], now=True)
        self.assertEqual(self.worker(task["id"])["agent"], "codex")
        self.assertEqual(self.worker(task["id"])["parent"], addr)
        self.start(next_task["id"], now=True)
        self.assertEqual(self.worker(next_task["id"])["agent"], "cursor")

    def test_uses_live_foreground_over_a_stale_provider_label(self):
        self.caller("claude", foreground={"name": "codex"})
        task = self.add("After a switch", here=True)
        self.start(task["id"], now=True)
        self.assertEqual(self.worker(task["id"])["agent"], "codex")

    def test_cursor_bridge_in_an_assistant_template(self):
        self.caller(None, template="assistant", foreground={"name": "python3",
                    "argv": ["python3", "/tools/herdr-task", "cursor-chat"]})
        task = self.add("Cursor bridge", here=True)
        self.start(task["id"], now=True)
        self.assertEqual(self.worker(task["id"])["argv"], ["cursor-agent"])

    def test_validated_launch_parent_can_request_first_start(self):
        task = self.add("From a service", here=True)
        addr = self.caller("codex")
        os.environ.pop("HC_TERMINAL_ID")
        started = self.start(task["id"], now=True, parent=addr)
        self.assertEqual(started["space"], self.source)
        self.assertEqual(self.worker(task["id"])["agent"], "codex")
        self.assertEqual(self.worker(task["id"])["parent"], addr)

    def test_shell_workers_and_unavailable_assistants_use_the_worker_default(self):
        live = self.caller("codex")
        self.caller("cursor", "t-worker", template="assistant", labels={"herdr.role": "helper", "herdr.agent": "cursor"})
        self.caller("codex", "t-dead", state="finished")
        self.caller("codex", "t-shell", foreground={"name": "zsh", "argv": ["zsh", "-l"]})
        for caller, parent in [("", None), ("t-worker", live), ("t-shell", None), ("", "t-dead"), ("", "t-missing")]:
            with self.subTest(caller=caller, parent=parent):
                os.environ["HC_TERMINAL_ID"] = caller
                task = self.add("Ordinary path", here=True, prompt="herdr.agent=codex", space=self.dest)
                self.start(task["id"], now=True, space=self.dest, parent=parent)
                self.assertEqual(self.worker(task["id"])["agent"], "claude")
        os.environ.pop("HC_TERMINAL_ID")
        task = self.add("From the Tasks panel", here=True, space=self.source)
        self.start(task["id"], now=True, space=self.source)
        self.assertEqual(self.worker(task["id"])["parent"], live)
        self.assertEqual(self.worker(task["id"])["agent"], "claude")

    def test_settings_keep_only_chosen_providers_model_effort_and_permissions(self):
        self.write_settings({
            "everywhere": {"worker": {"agent": "codex", "model": "gpt-5", "effort": "medium", "perm": "read-only"}},
            "spaces": {self.dest: {"folder": self.folder, "worker": {"agent": "claude", "model": "opus", "perm": "plan"}}},
        })
        self.caller("codex")
        task = self.add("Settings from a different repository's space", here=True, space=self.dest)
        with self.mock.patch.object(self.settings, "codex_auto_supported", return_value=False):
            self.start(task["id"], now=True)
        codex = self.worker(task["id"])["argv"]
        self.assertEqual(codex, ["codex", "--no-daemon", "-m", "gpt-5", "-c", 'model_reasoning_effort="medium"',
                                 "-c", 'service_tier="default"', "-s", "read-only", "-a", "on-request"])
        self.assertEqual(self.shown_agent(task["id"])["text"], "codex, model gpt-5, effort medium")
        self.caller("agent")
        task = self.add("Cursor's Ask when the default asks", here=True, space=self.dest)
        self.start(task["id"], now=True)
        self.assertEqual(self.worker(task["id"])["argv"], ["cursor-agent"])

    def test_explicit_agent_and_argv_win_and_show_what_will_run(self):
        self.caller("codex")
        task = self.add("Explicit task agent", here=True, agent="claude", model="sonnet")
        self.start(task["id"], now=True)
        self.assertIn("sonnet", self.worker(task["id"])["argv"])
        self.assertEqual(self.shown_agent(task["id"])["by"], "task")

        task = self.add("Explicit start agent", here=True, model="gpt-5")
        self.start(task["id"], now=True, agent="cursor")
        self.assertEqual(self.worker(task["id"])["argv"], ["cursor-agent"])
        self.assertEqual(self.shown_agent(task["id"])["by"], "task")

        task = self.add("Explicit argv", here=True)
        self.start(task["id"], in_="1h", argv='["/tools/codex","-m","gpt-5"]')
        queued = self.task(task["id"])
        self.assertEqual(queued["queue"]["argv"], ["/tools/codex", "-m", "gpt-5", "--no-daemon"])
        self.assertEqual(self.shown_agent(task["id"])["by"], "task")
        self.start(task["id"], now=True)
        self.assertEqual(self.worker(task["id"])["argv"], queued["queue"]["argv"])
        self.assertEqual(self.shown_agent(task["id"])["by"], "task")

    def test_scheduled_add_and_queue_keep_normalized_argv_after_switch(self):
        self.write_settings({"everywhere": {"worker": {"argv": ["codex", "-m", "gpt-5"]}}})
        self.caller("codex")
        scheduled = self.add("Scheduled before a switch", here=True, in_="1h")
        self.caller("cursor", addr="t-other")
        queued = self.add("Dependency queue", here=True, after=scheduled["ref"])
        self.start(queued["id"])
        self.assertEqual(self.task(queued["id"])["state"], "queued")
        self.write_settings({"everywhere": {"worker": {"agent": "claude"}}})
        os.environ.pop("HC_TERMINAL_ID")
        due = self.task(scheduled["id"])["scheduled_for"]
        self.assertEqual(self.tick_at(due), [scheduled["ref"]])
        self.assertEqual(self.worker(scheduled["id"])["argv"], ["codex", "-m", "gpt-5", "--no-daemon"])
        self.run_cmd(lambda args: self.commands.cmd_state(args, "done"), id=scheduled["id"])
        self.assertEqual(self.tick_at(due + 1), [queued["ref"]])
        self.assertEqual(self.worker(queued["id"])["agent"], "cursor")

    def test_edit_schedules_task_with_the_initiating_assistants_provider(self):
        task = self.add("Schedule from the Assistant", here=True)
        self.caller("cursor")
        self.run_cmd(self.commands.cmd_edit, id=task["id"], in_="1h")
        os.environ.pop("HC_TERMINAL_ID")
        self.assertEqual(self.tick_at(self.task(task["id"])["scheduled_for"]), [task["ref"]])
        self.assertEqual(self.worker(task["id"])["argv"], ["cursor-agent"])

    def test_branch_update_uses_the_assistants_provider(self):
        self.caller("codex")
        plan = {"pr": 42, "branch": "feature", "base": "main", "base_at": "a" * 40, "how": "merge"}
        with self.mock.patch.object(self.commands.branch_update, "plan", return_value=plan):
            task = self.add("Bring the named PR up to date", update_pr="42")
        self.start(task["id"], now=True)
        self.assertEqual(self.worker(task["id"])["agent"], "codex")
        self.assertEqual(self.task(task["id"])["mode"], "here")

    def test_existing_queue_and_resumed_worker_keep_their_argv(self):
        scheduled = self.add("Old queued task", here=True, in_="1h")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(scheduled["id"])["queue"]["argv"] = ["claude", "--model", "haiku"]
            s.dirty = True
        self.caller("codex")
        self.start(scheduled["id"], now=True)
        old = self.worker(scheduled["id"])["argv"]
        self.assertEqual(old, ["claude", "--model", "haiku"])
        with self.mock.patch.object(self.commands, "just_started", lambda t: None):
            self.run_cmd(self.commands.cmd_resume, id=scheduled["id"], space=self.dest)
        self.assertEqual(self.worker(scheduled["id"])["argv"], old)

    def test_legacy_schedule_without_argv_keeps_default_permissions(self):
        self.write_settings({
            "everywhere": {"worker": {"agent": "codex", "model": "gpt-5", "perm": "full"}},
            "spaces": {self.dest: {"folder": self.folder, "worker": {"agent": "claude", "model": "opus", "perm": "manual"}}},
        })
        scheduled = self.add("Old schedule without argv", here=True, space=self.dest, agent="codex", in_="1h")
        self.assertNotIn("argv", self.task(scheduled["id"])["queue"])
        self.caller("cursor")
        self.start(scheduled["id"], now=True)
        self.assertEqual(self.worker(scheduled["id"])["argv"], ["codex", "--no-daemon", "-c", 'service_tier="default"'])

    def test_rule_agent_wins_and_background_rules_are_independent(self):
        addr = self.caller("codex")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            rule = {"id": 1, "title": "Rule", "mode": "here", "space": self.dest, "parent": addr}
            scheduled = self.automations.fire(s, rule, "every")
            self.assertEqual(scheduled["agents"][-1]["agent"], "claude")
            self.assertNotIn("assistant", scheduled)
            s.data["automations"] = [rule]
        with self.mock.patch.object(self.automations, "ensure_scheduler", lambda **kw: None):
            self.run_cmd(self.automations.cmd_auto, auto="run-now", id="1")
            self.assertEqual(self.worker(2)["agent"], "codex")
            with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
                s.data["automations"][0]["agent"] = "cursor"
                s.dirty = True
            self.run_cmd(self.automations.cmd_auto, auto="run-now", id="1")
            self.assertEqual(self.worker(3)["agent"], "cursor")
