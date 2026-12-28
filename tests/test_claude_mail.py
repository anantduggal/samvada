"""Claude Code's command-hook protocol, with a private inbox and virtual clock."""
import fcntl
import io
import json
import os
import shutil
import subprocess

from harness import Bus, REPO, cases
from test_direct import ONE, TWO, Session


class ClaudeMail(Bus):
    def setUp(self):
        super().setUp()
        self.claude = Session(self, ONE)
        self.settings = self.dir / "home/.claude/settings.json"
        self.settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "existing"}]}]},
                                             "keepMe": True}))
        self.session = ONE
        self.state["agents"][0].update(agent="claude", agent_session={"value": ONE})
        self.status("idle")
        self.save()

    def join(self, pane=True, answer="yes"):
        self.ok("join", "a", "--here", "--pane", "w1:p1" if pane else "none", "--claude-hooks", answer,
                env={"CLAUDE_CODE_SESSION_ID": self.session})

    def status(self, status, session=None, pid=None):
        if session:
            self.session = session
        info = json.loads(self.claude.about.read_text())
        info.update(status=status, sessionId=self.session, pid=pid or os.getpid(),
                    procStart="Wed Dec 23 00:00:00 2026", statusUpdatedAt=1)
        self.claude.about.write_text(json.dumps(info))

    def hook(self, event, source=None, session=None, **details):
        data = {"session_id": session or self.session, "hook_event_name": event, **details}
        if source:
            data["source"] = source
        return self.begin("wait", "--claude-hook", stdin=io.StringIO(json.dumps(data)))

    def expect_wake(self, proc, count):
        self.assertFalse(any("w1:p1" in bell for bell in self.bells()))
        self.assertEqual((self.claude.got, self.claude.chat.read_text()), ([], ""))
        out, err = proc.communicate(timeout=3)
        self.assertEqual((proc.returncode, out), (2, ""))
        self.assertIn(f"{count} unread for a", err)
        self.assertFalse(any("w1:p1" in bell for bell in self.bells()))
        self.assertEqual((self.claude.got, self.claude.chat.read_text()), ([], ""))

    def notices(self, pane):
        self.join(pane)
        hooks = json.loads(self.settings.read_text())
        self.assertTrue(hooks["keepMe"])
        self.assertEqual(hooks["hooks"]["Stop"][0]["hooks"][0]["command"], "existing")
        for event in ("Stop", "SessionStart"):
            hook = hooks["hooks"][event][-1]["hooks"][0]
            self.assertTrue(hook["asyncRewake"])
            self.assertGreater(hook["timeout"], 600)
        for words in (("send", "--to", "a", "--from", "b", "ordinary"),
                      ("send", "--to", "a", "--urgent", "--from", "b", "urgent"),
                      ("task", "add", "--owner", "a", "--from", "b", "--pri", "P1", "a task"),
                      ("broadcast", "--to", "g", "--from", "b", "a broadcast")):
            proc = self.hook("Stop")
            self.world.sleep(0)
            self.ok(*words)
            self.expect_wake(proc, 1)
            self.ok("read", "--me", "a")

    def test_busy_mail_waits_for_stop_urgent_mail_wakes_at_the_next_tool(self):
        self.join()
        self.status("busy")
        waiter = self.hook("SessionStart", "startup")
        self.world.sleep(0)
        for flags in ((), ("--urgent",), ()):
            self.ok("send", "--to", "a", "--from", "b", *flags, "work")
            self.world.sleep(5)
        self.world.sleep(585)
        self.assertIsNone(waiter.returncode)
        self.assertEqual(self.hook("PostToolUse", agent_id="subagent").communicate(timeout=2), ("", ""))
        urgent = self.hook("PostToolUseFailure")
        out, err = urgent.communicate(timeout=2)
        self.assertEqual((urgent.returncode, err), (0, ""))
        self.assertIn("3 unread for a", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.hook("PostToolUse").communicate(timeout=2), ("", ""))
        self.status("idle")
        self.expect_wake(waiter, 3)
        # Ignoring the reminder must not create an infinite loop of Stop hooks.
        later = self.hook("Stop")
        self.world.sleep(2)
        self.assertIsNone(later.returncode)
        self.ok("send", "--to", "a", "--from", "b", "new work")
        self.expect_wake(later, 4)

    def test_resume_clear_compact_and_a_killed_wait_rearm(self):
        self.join(False)
        for source, session in (("startup", ONE), ("resume", ONE), ("clear", TWO), ("compact", TWO)):
            self.status("idle", session)
            waiter = self.hook("SessionStart", source)
            self.world.sleep(0)
            second = self.hook("Stop")
            self.assertEqual(second.communicate(timeout=2), ("", ""))
            self.assertEqual(second.returncode, 0)
            if source == "compact":
                waiter.terminate()
                waiter = self.hook("Stop")
            self.ok("send", "--to", "a", "--from", "b", source)
            self.expect_wake(waiter, 1)
            self.ok("read", "--me", "a")

    def test_opt_out_keeps_the_existing_delivery_and_never_edits_settings(self):
        original = self.settings.read_bytes()
        self.join(answer="no")
        self.assertEqual(self.settings.read_bytes(), original)
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.assertEqual(len(self.claude.got), 1)
        waiter = self.hook("Stop")
        self.assertEqual(waiter.communicate(timeout=2), ("", ""))
        self.assertEqual(waiter.returncode, 0)

    def test_the_last_agent_to_opt_out_removes_only_its_claude_hook_group(self):
        before = json.loads(self.settings.read_text())
        self.join()
        other = Session(self, TWO)
        self.ok("join", "b", "--here", "--claude-hooks", "yes", env={"CLAUDE_CODE_SESSION_ID": other.id})
        installed = json.loads(self.settings.read_text())
        self.join(answer="no")
        self.assertEqual(json.loads(self.settings.read_text()), installed)
        self.ok("join", "b", "--here", "--claude-hooks", "no", env={"CLAUDE_CODE_SESSION_ID": other.id})
        self.assertEqual(json.loads(self.settings.read_text()), before)

    def test_another_bus_keeps_shared_hooks_until_its_last_agent_opts_out(self):
        before = json.loads(self.settings.read_text())
        self.join()
        second_bus = {"AGENT_BUS_ROOT": str(self.dir / "second bus")}
        self.ok("init", env=second_bus)
        other = Session(self, TWO)
        second_bus["CLAUDE_CODE_SESSION_ID"] = other.id
        self.ok("join", "b", "--here", "--claude-hooks", "yes", env=second_bus)
        installed = json.loads(self.settings.read_text())
        self.join(answer="no")
        self.assertEqual(json.loads(self.settings.read_text()), installed)
        self.ok("join", "b", "--here", "--claude-hooks", "no", env=second_bus)
        self.assertEqual(json.loads(self.settings.read_text()), before)

    def test_opt_out_does_not_recreate_a_removed_profile(self):
        other = self.dir / "alternate"
        other.mkdir()
        env = {"CLAUDE_CONFIG_DIR": str(other), "CLAUDE_CODE_SESSION_ID": self.session}
        self.ok("join", "a", "--here", "--claude-hooks", "yes", env=env)
        (other / "settings.json").unlink()
        other.rmdir()
        self.ok("join", "a", "--here", "--claude-hooks", "no", env=env)
        self.assertFalse(other.exists())

    def test_opt_out_does_not_touch_hooks_installed_in_another_profile(self):
        before = json.loads(self.settings.read_text())
        other = self.dir / "alternate"
        env = {"CLAUDE_CONFIG_DIR": str(other), "CLAUDE_CODE_SESSION_ID": TWO}
        self.join()
        self.ok("join", "b", "--here", "--claude-hooks", "yes", env=env)
        alternate = other / "settings.json"
        installed = alternate.read_bytes()
        self.join(answer="no")
        self.assertEqual(json.loads(self.settings.read_text()), before)
        self.assertEqual(alternate.read_bytes(), installed)

    def test_reenrollment_after_the_executable_moves_retires_its_old_hook_group(self):
        before = json.loads(self.settings.read_text())
        self.join()
        moved = self.dir / "moved-agent-bus"
        shutil.copy(self.tool, moved)
        self.tool = moved
        self.join()
        hooks = json.loads(self.settings.read_text())["hooks"]
        self.assertEqual(len(hooks["Stop"]), 2)  # the existing custom group and the updated Samvada group
        self.assertIn(str(moved), hooks["Stop"][-1]["hooks"][0]["command"])
        self.join(answer="no")
        self.assertEqual(json.loads(self.settings.read_text()), before)

    def test_switching_profiles_retires_the_original_group_after_its_last_agent_leaves(self):
        before = json.loads(self.settings.read_text())
        self.join()
        other = Session(self, TWO)
        second = {"CLAUDE_CODE_SESSION_ID": other.id}
        self.ok("join", "b", "--here", "--claude-hooks", "yes", env=second)
        shared = self.settings.read_bytes()
        first_new = {"CLAUDE_CONFIG_DIR": str(self.dir / "alternate"), "CLAUDE_CODE_SESSION_ID": self.session}
        second_new = {**first_new, **second}
        self.ok("join", "a", "--here", "--claude-hooks", "yes", env=first_new)
        self.assertEqual(self.settings.read_bytes(), shared)
        self.ok("join", "b", "--here", "--claude-hooks", "yes", env=second_new)
        self.assertEqual(json.loads(self.settings.read_text()), before)
        self.ok("join", "a", "--here", "--claude-hooks", "no", env=first_new)
        self.ok("join", "b", "--here", "--claude-hooks", "no", env=second_new)
        self.assertEqual(json.loads((self.dir / "alternate/settings.json").read_text())["hooks"], {})

    def test_urgent_mail_to_a_closed_opted_in_chat_does_not_start_python(self):
        self.join()
        self.claude.about.unlink()
        self.ok("send", "--urgent", "--to", "a", "--from", "b", "while closed")
        self.assertFalse((self.root / "a/claude-urgent").exists())
        self.assertEqual(len(self.inbox("a")), 1)

    def test_a_valid_hook_prunes_a_closed_chats_flag_and_leaves_a_live_one(self):
        self.join()
        self.status("busy")
        other = Session(self, TWO, state="busy")
        self.ok("join", "b", "--here", "--claude-hooks", "yes", env={"CLAUDE_CODE_SESSION_ID": other.id})
        self.ok("send", "--urgent", "--to", "a", "--from", "b", "open chat")
        self.ok("send", "--urgent", "--to", "b", "--from", "a", "soon closed")
        other.about.unlink()
        closed, live = self.root / "b/claude-urgent", self.root / "a/claude-urgent"
        self.assertTrue(closed.exists())
        self.assertTrue(live.exists())
        unjoined = ONE.replace("1", "3")
        self.assertEqual(self.hook("PostToolUse", session=unjoined).communicate(timeout=3), ("", ""))
        self.assertFalse(closed.exists())
        self.assertTrue(live.exists())

    def test_urgent_mail_does_not_create_a_flag_for_a_dead_pid_with_a_stale_record(self):
        self.join()
        pid = os.getpid()
        kill = self.world.kill

        def only_a_is_dead(asked, signal):
            if asked == pid:
                raise ProcessLookupError
            return kill(asked, signal)

        self.world.kill = only_a_is_dead
        self.ok("send", "--urgent", "--to", "a", "--from", "b", "after its process exited")
        self.assertTrue(self.claude.about.exists())
        self.assertFalse((self.root / "a/claude-urgent").exists())

    def test_clear_can_start_listening_before_the_old_waiter_exits(self):
        self.join(False)
        old = self.hook("SessionStart", "startup")
        self.world.sleep(0)
        self.status("idle", TWO)
        new = self.hook("SessionStart", "clear")
        self.world.sleep(0)
        self.ok("send", "--to", "a", "--from", "b", "after clear")
        self.expect_wake(new, 1)
        self.assertEqual(old.communicate(timeout=2), ("", ""))
        self.assertEqual(old.returncode, 0)
        self.ok("read", "--me", "a")
        self.status("idle", TWO, pid=os.getpid() + 1)
        resumed = self.hook("SessionStart", "resume")
        self.ok("send", "--to", "a", "--from", "b", "resumed clear")
        self.expect_wake(resumed, 1)

    def test_disabled_hooks_use_the_existing_delivery(self):
        self.join()
        self.hook("Stop")
        self.world.sleep(0)
        settings = json.loads(self.settings.read_text())
        settings["disableAllHooks"] = True
        self.settings.write_text(json.dumps(settings))
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.assertEqual(len(self.claude.got), 1)

    def test_a_process_without_a_loaded_hook_uses_regular_delivery(self):
        self.join()
        self.hook("PostToolUse").communicate(timeout=2)
        self.status("idle", pid=os.getpid() + 1)
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.assertEqual(len(self.claude.got), 1)

    def test_first_mail_waits_for_the_newly_installed_hook(self):
        self.status("busy")
        self.join()
        self.assertIn("its hook", self.ok("send", "--to", "a", "--from", "b", "during activation"))
        self.assertEqual((self.bells(), self.claude.got), ([], []))
        self.status("idle")
        self.expect_wake(self.hook("Stop"), 1)

    def test_first_turn_without_a_callback_uses_regular_delivery_afterwards(self):
        self.status("busy")
        self.join(False)
        self.assertIn("its hook", self.ok("send", "--to", "a", "--from", "b", "during activation"))
        self.assertEqual(self.claude.got, [])
        info = json.loads(self.claude.about.read_text())
        self.claude.about.write_text(json.dumps({**info, "status": "idle", "statusUpdatedAt": 2}))
        self.world.sleep(15)
        self.assertEqual(len(self.claude.got), 1)
        self.assertIn("1 unread for a", self.claude.got[0])

    def test_sender_with_another_claude_profile_uses_the_recipients_hook(self):
        self.join()
        waiter = self.hook("Stop")
        self.world.sleep(0)
        other = self.dir / "other-profile"
        other.mkdir()
        sent = self.ok("send", "--to", "a", "--from", "b", "work", env={"CLAUDE_CONFIG_DIR": str(other)})
        self.assertIn("its hook", sent)
        self.expect_wake(waiter, 1)

    def test_local_project_can_disable_hooks_in_a_running_session(self):
        self.join()
        folder = self.dir / "project"
        (folder / ".claude").mkdir(parents=True)
        (folder / "src").mkdir()
        subprocess.run(["git", "init", str(folder)], capture_output=True, check=True, timeout=5)
        info = json.loads(self.claude.about.read_text())
        self.claude.about.write_text(json.dumps({**info, "cwd": str(folder / "src")}))
        self.hook("Stop")
        self.world.sleep(0)
        (folder / ".claude/settings.local.json").write_text('{"disableAllHooks": true}')
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.assertEqual(len(self.claude.got), 1)

    def test_shared_project_settings_in_the_starting_folder_can_disable_hooks(self):
        self.join()
        folder = self.dir / "project"
        start = folder / "src"
        (start / ".claude").mkdir(parents=True)
        subprocess.run(["git", "init", str(folder)], capture_output=True, check=True, timeout=5)
        info = json.loads(self.claude.about.read_text())
        self.claude.about.write_text(json.dumps({**info, "cwd": str(start)}))
        self.hook("Stop")
        self.world.sleep(0)
        (start / ".claude/settings.json").write_text('{"disableAllHooks": true}')
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.assertEqual(len(self.claude.got), 1)

    def test_a_quiet_pane_cannot_claim_another_names_mail(self):
        self.join()
        waiter = self.hook("Stop")
        self.world.sleep(0)
        self.ok("join", "boss", "--quiet-pane", "w1:p1")
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.world.sleep(2)
        self.assertIsNone(waiter.poll())
        self.assertEqual(self.claude.got, [])

    def test_a_renamed_pane_cannot_claim_mail_for_its_old_name(self):
        self.join()
        waiter = self.hook("Stop")
        self.world.sleep(0)
        self.state["agents"][0]["name"] = "new-agent"
        self.save()
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.world.sleep(2)
        self.assertIsNone(waiter.poll())
        self.assertEqual(self.claude.got, [])

    def test_an_explicit_bell_repeats_the_reminder_without_an_inbox_copy(self):
        self.join()
        waiter = self.hook("Stop")
        self.ok("send", "--to", "a", "--from", "b", "work")
        self.expect_wake(waiter, 1)
        waiter = self.hook("Stop")
        self.world.sleep(0)
        self.ok("bell", "--to", "a")
        self.expect_wake(waiter, 1)
        self.assertEqual(len(self.inbox("a")), 1)

    def test_an_idle_session_with_a_dead_listener_gets_regular_delivery(self):
        self.join(False)
        waiter = self.hook("Stop")
        self.world.sleep(0)
        waiter.terminate()
        self.assertIn("read by a", self.ok("send", "--to", "a", "--from", "b", "after the listener died"))
        self.assertEqual(len(self.claude.got), 1)

    def test_a_listener_killed_after_send_leaves_one_fallback_bell(self):
        self.join(False)
        self.status("busy")
        waiter = self.hook("Stop")
        self.world.sleep(0)
        self.assertIn("its hook", self.ok("send", "--to", "a", "--from", "b", "while it still listens"))
        waiter.terminate()
        self.status("idle")
        self.world.sleep(20)
        self.assertEqual(len(self.claude.got), 1)
        self.assertIn("1 unread for a", self.claude.got[0])

    def test_a_hook_receipt_prevents_a_second_wake_from_the_fallback_bell(self):
        self.join(False)
        self.ok("send", "--to", "a", "--from", "b", "during activation")
        self.expect_wake(self.hook("Stop"), 1)
        self.world.sleep(20)
        self.assertEqual((self.claude.got, self.bells()), ([], []))

    def own_busy_wait(self, foreign=None):
        self.join(answer="no")
        self.status("busy")
        lock = str((self.root / "a/wait.lock").resolve())
        if foreign is not None:
            self.foreign_wait_lock(foreign)
        waiter = self.begin("wait", "--me", "a", env={"CLAUDE_CODE_SESSION_ID": self.session})
        file_users = self.world.file_users
        ps = self.world.programs["ps"]

        def users(path):
            for pid, writing in file_users(path):
                yield (str(waiter.pid) if path == lock and writing else pid), writing
            if path == lock and foreign is not None:
                yield "2", True

        def processes(args, *rest):
            code, out, err = ps(args, *rest)
            if "-axo" in args:
                out += f"{waiter.pid} {os.getpid()} Wed Dec 23 00:00:00 2026 python3\n"
            return code, out, err

        self.world.file_users = users
        self.world.programs["ps"] = processes
        self.world.sleep(0)
        return waiter

    def assert_own_wait_gets_mail(self, waiter):
        self.ok("send", "--to", "a", "--from", "b", "while waiting")
        self.assertEqual((self.claude.got, self.bells()), ([], []))
        out, err = waiter.communicate(timeout=3)
        self.assertEqual((waiter.returncode, err), (0, ""))
        self.assertIn("1 unread for a", out)
        self.assertEqual((self.claude.got, self.bells()), ([], []))

    def test_a_legacy_wait_reads_mail_without_a_chat_line_or_pane_bell(self):
        self.assert_own_wait_gets_mail(self.own_busy_wait())

    def test_a_foreign_shared_wait_cannot_mask_a_busy_chats_own_wait(self):
        self.assert_own_wait_gets_mail(self.own_busy_wait(fcntl.LOCK_SH))

    def test_a_foreign_exclusive_lock_cannot_claim_a_wait_that_has_not_locked(self):
        self.own_busy_wait(fcntl.LOCK_EX)
        self.assertIn("read by a", self.ok("send", "--to", "a", "--from", "b", "while the wait cannot lock"))
        self.assertEqual(len(self.claude.got), 1)
        self.assertEqual(self.bells(), [])

    def foreign_wait_lock(self, how=fcntl.LOCK_SH):
        lock = self.root / "a/wait.lock"
        lock.parent.mkdir(exist_ok=True)
        handle = lock.open("w")
        self.addCleanup(handle.close)
        fcntl.flock(handle, how)

    def foreign_wait_does_not_hide_claude_mail(self, pane):
        self.join(pane=pane, answer="no")
        self.foreign_wait_lock()
        self.assertIn("read by a", self.ok("send", "--to", "a", "--from", "b", "while somebody else waits"))
        self.assertEqual(len(self.claude.got), 1)
        self.assertEqual(self.bells(), [])

    def test_a_foreign_wait_does_not_hide_mail_for_claude_without_a_pane(self):
        self.foreign_wait_does_not_hide_claude_mail(pane=False)

    def test_a_foreign_wait_does_not_hide_mail_for_claude_in_a_pane(self):
        self.foreign_wait_does_not_hide_claude_mail(pane=True)

    def test_a_foreign_wait_does_not_hide_a_bell_for_an_unregistered_pane(self):
        self.claude.about.unlink()
        self.foreign_wait_lock()
        self.assertIn("bell rung on w1:p1", self.ok("send", "--to", "a", "--from", "b", "while somebody else waits"))
        self.assertEqual(len(self.bells()), 1)

    def test_a_foreign_wait_does_not_hide_a_registered_claude_bell_from_the_pinger(self):
        self.join(pane=False, answer="no")
        self.foreign_wait_lock()
        socket = json.loads(self.claude.about.read_text())["messagingSocketPath"]

        def denied(_):
            raise PermissionError

        self.world.sockets[socket] = denied
        said = self.ok("send", "--to", "a", "--from", "b", "relay for Claude", env={"CODEX_THREAD_ID": TWO})
        self.assertIn("NOT WOKEN", said)
        self.assertTrue((self.root / "a/bell_wanted").exists())

    def test_the_shell_skips_python_until_urgent_mail_needs_a_reminder(self):
        self.join()
        self.status("busy")
        settings = json.loads(self.settings.read_text())
        command = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        self.assertIn("then exec ", command)
        command = command[:command.index("then exec ")] + "then printf launched; fi; done; exit 0"
        def shell():
            return subprocess.check_output(["/bin/sh", "-c", command], env=self.env, text=True, timeout=3)

        self.assertEqual(shell(), "")
        self.ok("send", "--to", "a", "--from", "b", "regular inbox mail")
        self.assertEqual(shell(), "")
        self.ok("send", "--to", "a", "--from", "b", "--urgent", "urgent inbox mail")
        self.assertEqual(shell(), "launched")
        out, _ = self.hook("PostToolUse").communicate(timeout=2)
        self.assertIn("2 unread for a", out)
        self.assertEqual(shell(), "")
        self.ok("send", "--to", "a", "--from", "b", "--urgent", "still unread when leaving")
        self.assertEqual(shell(), "launched")
        self.join(answer="no")
        self.assertEqual(shell(), "")

    def test_adjacent_codex_still_gets_its_pane_bell(self):
        self.join()
        self.state["agents"][1]["agent"] = "codex"
        self.state["screens"]["w1:p2"] = (REPO / "tests/screens/codex-empty.ansi").read_text()
        self.save()
        waiter = self.hook("Stop")
        self.ok("broadcast", "--to", "g", "--from", "boss", "both need this")
        self.expect_wake(waiter, 1)
        bell, = self.bells()
        self.assertIn("w1:p2", bell)

    def test_unjoined_session_cannot_claim_mail_and_no_bell_stays_quiet(self):
        self.join()
        wrong = self.hook("Stop", session=TWO)
        self.assertEqual(wrong.communicate(timeout=2), ("", ""))
        waiter = self.hook("Stop")
        self.ok("send", "--urgent", "--no-bell", "--to", "a", "--from", "b", "quiet")
        self.world.sleep(2)
        self.assertIsNone(waiter.returncode)
        self.assertEqual(self.hook("PostToolUse").communicate(timeout=2), ("", ""))
        self.ok("send", "--to", "a", "--from", "b", "normal")
        self.expect_wake(waiter, 2)


cases(ClaudeMail, "mail_never_enters_the_claude_chat", ClaudeMail.notices, {"pane": (True,), "no_pane": (False,)})
