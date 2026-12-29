"""Agents take tasks in board order, and the pinger gives work only to free agents."""

import json
import sys
import time

from harness import Bus, HERE_SCREENS, box, cases
from world import Held


class Queue(Bus):
    def queue(self, title="the work", group="g", *args, brief="-", instructions="Read the test.\nReturn the result."):
        return self.ok("task", "add", "--from", "boss", "--owner", group, "--pri", "P1", "--brief", brief, *args, title,
                       stdin=instructions if brief == "-" else None)

    def tasks(self):
        return json.loads((self.root / "board.json").read_text())["tasks"]

    def aged(self):
        self.ok("ping", "--to", "g")
        self.set_clock(self.now + 121)

    def test_two_at_once_take_distinct_tasks_with_whole_briefs(self):
        brief = self.dir / "steps.md"
        brief.write_text("Read the test.\n\n\tReturn the result.\n")
        self.queue("first", "g", "--files", "shop/src/cart.py", brief=str(brief))
        self.ok("task", "add", "--from", "boss", "--owner", "g", "--pri", "P1", "--brief", "-", "second", stdin="Step one\nStep two")
        brief.unlink()
        self.assertEqual(self.inbox("g"), [])
        self.assertEqual(self.inbox("a"), [])
        first = self.begin("task", "next", "--me", "a")
        second = self.begin("task", "next", "--me", "b")
        first_out, second_out = first.communicate()[0], second.communicate()[0]
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        tasks = self.tasks()
        self.assertEqual({(t["owner"], t["status"]) for t in tasks.values()}, {("a", "doing"), ("b", "doing")})
        output = {"a": first_out, "b": second_out}
        file_out, stdin_out = (output[tasks[tid]["owner"]] for tid in ("T1", "T2"))
        self.assertIn("T1", file_out)
        self.assertIn("Read the test.\n\n        Return the result.\n", file_out)
        self.assertIn("files: shop/src/cart.py", file_out)
        self.assertIn("T2", stdin_out)
        self.assertIn("Step one\nStep two", stdin_out)

    def test_next_repeats_work_and_prints_the_next_step_after_done(self):
        self.queue("first")
        self.queue("waiting piece", "g", "--after", "T1")
        self.assertIn("claimed", self.ok("task", "next", "--me", "a"))
        repeated = self.ok("task", "next", "--me", "a")
        self.assertIn("already doing", repeated)
        self.assertIn("Read the test.\nReturn the result.", repeated)
        self.assertIn("T2 waiting piece waits for T1", self.ok("task", "next", "--me", "b"))
        done = self.ok("task", "update", "T1", "--from", "a", "--status", "done")
        self.assertIn(f"Next for you: T2 P1 waiting piece. Take it: {self.tool} task next", done)
        self.assertIn("Next for you: T2 P1", self.ok("read", "--me", "b"))
        self.assertEqual(self.tasks()["T2"]["owner"], "g")
        self.assertEqual(self.inbox("g"), [])

    def test_missing_invalid_and_oversized_briefs_never_enter_the_queue(self):
        path = self.dir / "brief.md"
        args = ("task", "add", "--from", "boss", "--owner", "g", "--pri", "P1", "--brief")
        missing = self.run_bus(*args, str(path), "missing")
        self.assertIn("brief file that exists", missing.stderr)
        path.write_bytes(b"\xff")
        invalid = self.run_bus(*args, str(path), "invalid")
        self.assertIn("must be UTF-8", invalid.stderr)
        oversized = self.run_bus(*args, "-", "large", stdin="é" * (32 * 1024 + 1))
        self.assertIn("must fit in 64 KiB", oversized.stderr)
        self.assertEqual([missing.returncode, invalid.returncode, oversized.returncode], [1, 1, 1])
        self.assertFalse((self.root / "board.json").exists())

    def test_dropping_a_dependency_tells_the_queued_task_creator(self):
        self.ok("task", "add", "--from", "a", "--owner", "a", "--pri", "P1", "first")
        self.queue("after T1", "g", "--after", "T1")
        self.ok("task", "update", "T1", "--from", "a", "--status", "dropped")
        self.assertIn("task update T2 --after none", self.inbox("boss")[-1]["text"])
        self.assertEqual(self.inbox("g"), [])

    def test_read_prioritizes_waiting_mail_and_manual_doing_points_to_next(self):
        self.queue()
        self.ok("send", "--to", "a", "--from", "boss", "Read this first")
        read = self.ok("read", "--me", "a")
        self.assertLess(read.index("Read this first"), read.index("When you are through with this, next for you: T1"))
        update = self.run_bus("task", "update", "T1", "--from", "a", "--status", "doing")
        self.assertEqual(update.returncode, 1)
        self.assertIn(f"{self.tool} task next", update.stderr)

    def test_returning_a_task_to_the_group_opens_it_and_tells_the_former_owner(self):
        self.queue()
        self.ok("task", "next", "--me", "a")
        self.ok("task", "update", "T1", "--from", "boss", "--owner", "g")
        self.assertEqual((self.tasks()["T1"]["status"], self.tasks()["T1"]["owner"]), ("open", "g"))
        self.assertIn("stop there", self.inbox("a")[-1]["text"])
        for view in (("board",), ("who",), ("now",)):
            self.assertIn("open for g", self.ok(*view))
        self.assertEqual(self.inbox("g"), [])

    def test_a_config_collision_does_not_hide_a_named_agents_mail(self):
        self.queue()
        self.cfg["agents"]["g"] = {"pane": None}
        self.save()
        self.ok("task", "add", "--from", "boss", "--owner", "g", "--pri", "P0", "named work")
        self.ok("task", "update", "T2", "--from", "boss", "--status", "done")
        self.assertEqual([m["topic"] for m in self.inbox("g")], ["T2", "T2"])
        self.assertIn("No open task for you", self.ok("task", "next", "--me", "a"))

    def test_a_named_open_task_keeps_the_agent_for_that_work(self):
        self.queue()
        self.ok("task", "add", "--from", "boss", "--owner", "a", "--pri", "P0", "current work", "--no-bell")
        self.assertIn("next for you: T2 P0", self.ok("read", "--me", "a"))
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_next_follows_board_priority_and_has_no_herdr_requirement(self):
        self.cfg["agents"]["a"].update(pane=None, ping=False)
        self.save()
        self.queue("group choice")
        self.ok("task", "add", "--from", "boss", "--owner", "a", "--pri", "P0", "--no-bell", "own choice")
        self.assertIn("T2 P0", self.ok("task", "next", "--me", "a"))
        self.assertEqual(self.tasks()["T1"]["owner"], "g")
        self.assertIn("No open task for you", self.ok("task", "next", "--me", "boss"))

    def test_pingers_take_group_order_even_when_watching_a_broader_group(self):
        self.cfg["groups"] = {"g": ["a", "b"], "queue": ["b", "a"]}
        self.save()
        self.queue("choose b", "queue")
        self.aged()
        first, second = (self.begin("ping", "--to", "g") for _ in range(2))
        outcomes = [p.communicate() for p in (first, second)]
        self.assertIn("GAVE T1 from queue", outcomes[0][0] + outcomes[1][0])
        self.assertEqual((sum(len(self.inbox(name)) for name in ("a", "b")), self.tasks()["T1"]["owner"]), (1, "b"))
        self.assertIn("task show T1", self.inbox("b")[0]["text"])

    def passes_over(self, reason):
        self.queue()
        if reason == "working":
            self.state["agents"][0]["agent_status"] = "working"
        elif reason == "focused":
            self.state["agents"][0]["focused"] = True
        elif reason == "draft":
            self.state["screens"]["w1:p1"] = box("my note")
        elif reason == "dialog":
            self.state["agents"][0]["agent_status"] = "blocked"
        elif reason == "subagents":
            self.state["swarm"] = [{"rows": [{"name": "a", "own": "owned", "pane": "w1:p1", "subs": 2}]}]
        elif reason == "ping-off":
            self.cfg["agents"]["a"]["ping"] = False
        self.save()
        if reason == "new mail":
            self.ok("send", "--to", "a", "--from", "boss", "a different assignment")
        elif reason == "asking":
            self.ok("ask", "--from", "a", "--to", "boss", "may I finish the old work?")
        self.aged()
        self.assertIn("GAVE T1", self.ok("ping", "--to", "g"))
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_no_bell_mail_does_not_hold_back_work(self):
        self.queue()
        self.ok("send", "--to", "a", "--from", "boss", "--no-bell", "for later")
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "a")

    def plant_turn(self, failed=False, agent=0):
        digit = str(agent + 1)
        session = "-".join(digit * size for size in (8, 4, 4, 4, 12))
        self.state["agents"][agent]["agent_session"]["value"] = session
        self.save()
        chat = self.dir / "home/.claude/projects/test" / f"{session}.jsonl"
        chat.parent.mkdir(parents=True, exist_ok=True)
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 1000))
        answered = {"type": "assistant", "message": {"model": "m", "content": []}}
        rows = [{"type": "user", "message": {"role": "user", "content": "a line"}}, answered]
        if failed:
            rows.append({**answered, "isApiErrorMessage": True, "message": {"model": "<synthetic>", "content": []}})
        chat.write_text("".join(json.dumps({"timestamp": at, **row}) + "\n" for row in rows))

    def test_add_offers_to_an_idle_agent_without_a_watcher(self):
        self.plant_turn()
        self.assertIn("GAVE T1", self.queue())
        self.assertEqual(self.tasks()["T1"]["owner"], "a")
        self.assertEqual(self.inbox("g"), [])

    def codex_pane(self, *, old=True, background=False, omitted=0, without_pane=False):
        session = "-".join("9" * size for size in (8, 4, 4, 4, 12))
        self.state["agents"][0].update(agent="codex", agent_session={"agent": "codex", "kind": "id", "value": session})
        self.state["screens"]["w1:p1"] = (HERE_SCREENS / "codex-empty.ansi").read_text()
        self.save()
        chat = self.dir / "home/.codex/sessions/2026/12/28" / f"rollout-{session}.jsonl"
        chat.parent.mkdir(parents=True)
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - (1000 if old else 0)))
        read = {"type": "item_completed", "item": {"type": "CommandExecution", "exit_code": 0,
                 "command": ["/bin/zsh", "-lc", "agent-bus read --me a"]}}
        sessions = {"1": {"status": "Running"}} if background else {}
        rows = [("event_msg", {"type": "task_started", "turn_id": "one"}),
                ("event_msg", read), ("response_item", {"type": "message", "role": "assistant"}),
                ("event_msg", {"type": "task_complete", "turn_id": "one"}),
                ("world_state", {"full": True, "state": {"command_sessions": {"sessions": sessions, "omitted": omitted}}})]
        chat.write_text("".join(json.dumps({"timestamp": at, "type": kind, "payload": payload}) + "\n" for kind, payload in rows))
        self.world.held.append(Held(self.world, chat, True))
        self.ok("read", "--me", "a", env={"CODEX_THREAD_ID": session})
        if without_pane:
            self.ok("join", "a", "--pane", "none", "--codex", session)

    def test_an_idle_codex_pane_gets_work_on_enqueue(self):
        self.codex_pane()
        self.assertIn("GAVE T1", self.queue())
        self.assertEqual(self.tasks()["T1"]["owner"], "a")

    def test_a_codex_pane_gets_work_after_the_idle_interval(self):
        self.codex_pane(old=False, omitted=40)
        self.queue()
        self.assertEqual(self.tasks()["T1"]["owner"], "g")
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "a")

    def test_codex_with_a_running_background_command_is_passed_over(self):
        self.codex_pane(background=True, omitted=40)
        self.queue()
        self.assertEqual(self.tasks()["T1"]["owner"], "g")
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def takes_work_with_omitted_commands(self, without_pane):
        self.codex_pane(omitted=40, without_pane=without_pane)
        self.assertIn("GAVE T1", self.queue())
        self.assertEqual(self.tasks()["T1"]["owner"], "a")

    def test_quiet_enqueue_stays_available_for_an_agent_to_take(self):
        self.plant_turn()
        self.queue("quiet work", "g", "--no-bell")
        self.aged()
        self.assertNotIn("GAVE T1", self.ok("ping", "--to", "g"))
        self.assertEqual(self.tasks()["T1"]["owner"], "g")
        self.assertEqual(self.bells(), [])
        self.assertIn("claimed", self.ok("task", "next", "--me", "b"))

    def test_the_group_lead_can_take_work_and_is_excluded_from_idle_notices(self):
        self.ok("join", "a", "--leads", "g")
        self.state["agents"][1]["agent_status"] = "working"
        self.save()
        self.queue()
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "g")
        self.assertIn("claimed", self.ok("task", "next", "--me", "a"))
        self.ok("task", "update", "T1", "--from", "a", "--status", "done")
        self.state["agents"][1]["agent_status"] = "idle"
        self.save()
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual([m["text"] for m in self.inbox("a")], ["b idle for 2 min, nothing open for them"])

    def test_mail_is_read_even_when_the_config_is_damaged(self):
        self.queue()
        self.ok("send", "--to", "a", "--from", "boss", "Keep working")
        for content in ("{", json.dumps({**self.cfg, "groups": ["g"]}), json.dumps({**self.cfg, "groups": {"g": "a"}})):
            (self.root / "config.json").write_text(content)
            read = self.ok("read", "--me", "a", "--keep")
            self.assertIn("Keep working", read)
            self.assertNotIn("task next", read)

    def handout_after(self, *change):
        self.queue()
        self.aged()
        script = """import contextlib, importlib.machinery, importlib.util, io, sys
change = sys.argv[2:]
loader = importlib.machinery.SourceFileLoader("bus", sys.argv[1])
bus = importlib.util.module_from_spec(importlib.util.spec_from_loader("bus", loader))
loader.exec_module(bus)
update = bus.cmd_task_update
def change_board_first(args):
    bus.cmd_task_update = update
    changed = bus.build_parser().parse_args(change)
    with contextlib.redirect_stdout(io.StringIO()):
        changed.run(changed)
    return update(args)
bus.cmd_task_update = change_board_first
print(bus.Pinger("g", False).run())
"""
        result = self.world.run([sys.executable, "-c", script, str(self.tool), *change], env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("FAILED", result.stdout, result.stderr)
        return result.stdout

    def test_a_task_blocked_during_the_offer_stays_with_its_group(self):
        said = self.handout_after("task", "update", "T1", "--from", "boss", "--status", "blocked")
        self.assertEqual((self.tasks()["T1"]["owner"], self.tasks()["T1"]["status"]), ("g", "blocked"), (said, self.tasks()))

    def test_named_work_that_arrives_during_the_offer_takes_precedence(self):
        self.handout_after("task", "add", "--from", "boss", "--owner", "a", "--pri", "P0", "current work", "--no-bell")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_mail_that_arrives_during_the_offer_takes_precedence(self):
        self.handout_after("send", "--to", "a", "--from", "boss", "another assignment")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_a_question_asked_during_the_offer_takes_precedence(self):
        self.handout_after("ask", "--from", "a", "--to", "boss", "May I finish the old work?")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_a_lead_named_during_the_offer_is_passed_over(self):
        self.handout_after("join", "a", "--leads", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_reassigning_and_opening_offer_the_task_without_a_watcher(self):
        self.ok("task", "add", "--from", "boss", "--owner", "b", "--pri", "P1", "--no-bell", "the existing work")
        self.plant_turn()
        result = self.ok("task", "update", "T1", "--from", "boss", "--owner", "g", "--brief", "-", stdin="Take over")
        self.assertIn("GAVE T1", result)
        self.assertIn("Instructions:\nTake over\n", self.ok("task", "show", "T1"))
        self.ok("read", "--me", "a")
        self.queue("after T1", "g", "--after", "T1")
        self.assertEqual(self.tasks()["T2"]["status"], "blocked")
        self.ok("read", "--me", "b")
        self.plant_turn(agent=1)
        result = self.ok("task", "update", "T1", "--from", "a", "--status", "done")
        self.assertIn("GAVE T2", result)
        self.assertEqual(self.tasks()["T2"]["owner"], "b")
        self.assertEqual(self.inbox("g"), [])

    def test_a_failed_model_request_holds_back_work(self):
        self.plant_turn(failed=True)
        self.queue()
        self.assertEqual(self.tasks()["T1"]["owner"], "g")
        self.aged()
        self.ok("ping", "--to", "g")
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_an_agent_already_reported_silent_does_not_get_more_work(self):
        self.plant_turn()
        self.aged()
        memory = self.root / "a/ping.json"
        data = json.loads(memory.read_text())
        data["silent"] = {"stretch": data["stretch"]}
        memory.write_text(json.dumps(data))
        self.assertIn("GAVE T1", self.queue())
        self.assertEqual(self.tasks()["T1"]["owner"], "b")

    def test_a_led_agent_cannot_block_without_naming_a_wait(self):
        self.ok("join", "boss", "--leads", "g")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", "review")
        before = self.tasks()["T1"]
        result = self.run_bus("task", "update", "T1", "--from", "a", "--status", "blocked", "--note", "waiting")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--on", result.stderr)
        self.assertIn("--after", result.stderr)
        self.assertEqual(self.tasks()["T1"], before)

    def test_a_persons_decision_waits_on_the_lead(self):
        self.ok("join", "boss", "--leads", "g")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", "decision")
        result = self.run_bus("task", "update", "T1", "--from", "a", "--status", "blocked", "--on", "you", "--note", "Say YES")
        self.assertEqual(result.returncode, 1)
        self.assertIn("name the lead", result.stderr)
        self.assertEqual(self.tasks()["T1"]["status"], "open")

    def test_a_progress_letter_does_not_release_a_wait_or_prevent_other_work(self):
        self.ok("join", "boss", "--leads", "g")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P0", "first review")
        self.ok("task", "update", "T1", "--from", "a", "--status", "blocked", "--on", "b", "--note", "review")
        self.assertTrue(any("T1" in letter["text"] for letter in self.inbox("b")))
        self.ok("send", "--from", "b", "--to", "a", "--topic", "T1", "I am working on it")
        self.ok("read", "--me", "a")
        self.queue("other work")
        self.assertIn("T2", self.ok("task", "next", "--me", "a"))
        self.assertEqual(self.tasks()["T1"]["status"], "blocked")
        self.ok("task", "update", "T1", "--from", "b", "--status", "open")
        self.assertEqual(self.tasks()["T1"]["status"], "open")
        self.assertIn("T2", self.ok("task", "next", "--me", "a"))
        self.assertTrue(any("T1" in letter["text"] and "open" in letter["text"] for letter in self.inbox("a")))

    def test_the_lead_hears_again_about_idle_agents_without_a_queue(self):
        self.ok("join", "boss", "--leads", "g")
        self.ok("ping", "--to", "g")
        self.set_clock(self.now + 120)
        self.ok("ping", "--to", "g")
        first = self.inbox("boss")
        self.assertEqual(len(first), 1)
        self.assertIn("a", first[0]["text"])
        self.assertIn("b", first[0]["text"])
        self.ok("read", "--me", "boss")
        self.set_clock(self.now + 600)
        self.ok("ping", "--to", "g")
        self.assertEqual(len(self.inbox("boss")), 2)

    def test_waiting_letters_are_batched_and_only_read_letters_count(self):
        self.ok("join", "boss", "--leads", "g")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P0", "first review")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P0", "second review")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P0", "third review")
        for tid in ("T1", "T2", "T3"):
            self.ok("task", "update", tid, "--from", "a", "--status", "blocked", "--on", "b", "--note", "Say READY")
        self.assertEqual(len(self.inbox("boss")), 1)
        self.assertIn("notice unread", self.ok("now"))
        self.assertEqual(len([m for m in self.inbox("b") if m["topic"] == "TASK WAIT"]), 3)
        self.assertNotEqual(self.run_bus("answer", "T1", "--from", "a", "READY").returncode, 0)
        self.assertNotEqual(self.run_bus("answer", "T1", "--from", "b", "working").returncode, 0)
        self.set_clock(self.now + 60)
        self.ok("ping", "--to", "g")
        self.assertEqual(len(self.inbox("boss")), 2)
        self.assertIn("T2", self.inbox("boss")[-1]["text"])
        self.assertIn("T3", self.inbox("boss")[-1]["text"])
        self.ok("read", "--me", "boss")
        self.ok("read", "--me", "b")
        self.assertNotIn("notice unread", self.ok("now"))
        self.ok("answer", "T1", "--from", "b", "READY")
        self.assertEqual(self.tasks()["T1"]["status"], "open")
        self.assertEqual(self.tasks()["T2"]["status"], "blocked")
        self.set_clock(self.now + 900)
        self.ok("ping", "--to", "g")
        self.assertEqual(len(self.inbox("boss")), 3)
        self.assertIn("T2", self.inbox("boss")[-1]["text"])
        self.assertNotIn("T1", self.inbox("boss")[-1]["text"])

    def test_an_unread_wait_in_a_persons_pane_stays_pending(self):
        self.ok("join", "boss", "--leads", "g", "--quiet-pane", "w1:p2")
        self.cfg["agents"]["boss"]["pane"] = "w1:p2"
        self.save()
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P0", "first review")
        self.ok("task", "update", "T1", "--from", "a", "--status", "blocked", "--on", "boss", "--note", "review")
        self.assertIn("boss (1)", self.ok("now"))
        self.ok("read", "--me", "boss", "--keep")
        self.assertIn("boss (1)", self.ok("now"))
        self.set_clock(self.now + 900)
        self.ok("ping", "--to", "g")
        self.assertEqual(self.bells(), [])
        self.assertIn("boss (2)", self.ok("now"))
        self.ok("read", "--me", "boss")
        self.assertNotIn("notice unread", self.ok("now"))

    def test_a_dependency_owner_cannot_skip_other_dependencies(self):
        self.ok("join", "boss", "--leads", "g")
        for owner in ("b", "boss"):
            self.ok("task", "add", "--owner", owner, "--from", owner, "--pri", "P1", f"work for {owner}")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", "--after", "T1,T2", "finish")
        self.assertNotEqual(self.run_bus("task", "update", "T3", "--from", "b", "--status", "open").returncode, 0)
        self.assertEqual(self.tasks()["T3"]["after"], ["T1", "T2"])
        self.ok("task", "update", "T1", "--from", "b", "--status", "done")
        self.assertEqual(self.tasks()["T3"]["status"], "blocked")
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", "--after", "T2", "can go early")
        self.ok("task", "update", "T4", "--from", "boss", "--status", "open")
        self.assertEqual(self.tasks()["T4"]["after"], [])
        self.ok("task", "update", "T2", "--from", "boss", "--status", "done")
        self.assertEqual(self.tasks()["T3"]["status"], "open")

    def test_lead_batch_keeps_a_wait_that_ends_before_dispatch(self):
        self.ok("join", "boss", "--leads", "g")
        for title in ("first review", "second review"):
            self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", title)
        for tid in ("T1", "T2"):
            self.ok("task", "update", tid, "--from", "a", "--status", "blocked", "--on", "b", "--note", "review")
        self.ok("task", "update", "T2", "--from", "b", "--status", "open")
        self.assertEqual(len(self.inbox("boss")), 1)
        self.assertIn("Wait notice awaiting dispatch: boss (1)", self.ok("now"))
        self.set_clock(self.now + 60)
        self.ok("ping", "--to", "g")
        self.assertEqual(len(self.inbox("boss")), 2)
        self.assertIn("T2", self.inbox("boss")[-1]["text"])
        self.assertIn("wait ended", self.inbox("boss")[-1]["text"])

    def test_lead_batch_keeps_each_wait_when_one_task_blocks_twice_in_a_second(self):
        self.ok("join", "boss", "--leads", "g")
        for title in ("first review", "second review"):
            self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", title)
        self.ok("task", "update", "T1", "--from", "a", "--status", "blocked", "--on", "b", "--note", "start batch")
        self.ok("task", "update", "T2", "--from", "a", "--status", "blocked", "--on", "b", "--note", "review first")
        self.ok("task", "update", "T2", "--from", "b", "--status", "open")
        self.ok("task", "update", "T2", "--from", "a", "--status", "blocked", "--on", "boss", "--note", "decide second")
        self.assertIn("Wait notice awaiting dispatch: boss (2)", self.ok("now"))
        self.set_clock(self.now + 60)
        self.ok("ping", "--to", "g")
        self.assertEqual(len(self.inbox("boss")), 2)
        letter = self.inbox("boss")[-1]["text"]
        self.assertIn("review first (wait ended)", letter)
        self.assertIn("decide second", letter)
        self.assertNotIn("decide second (wait ended)", letter)

    def test_status_shows_a_legacy_wait_even_without_a_queue(self):
        self.ok("task", "add", "--owner", "a", "--from", "a", "--pri", "P1", "review")
        self.ok("task", "update", "T1", "--from", "a", "--status", "blocked", "--note", "old manual hold")
        self.ok("join", "boss", "--leads", "g")
        self.ok("ping", "--to", "g")
        self.assertRegex(self.ok("now", "--group", "g").splitlines()[0], r"0 working, 1 waiting.*nobody named.*1 free")
        self.assertIn("T1 waits for: nobody named since", self.ok("who"))
        self.assertIn("waits for: nobody named", self.inbox("boss")[0]["text"])


cases(Queue, "does_not_assign_to_an_agent_who_is", Queue.passes_over, {
    name.replace("-", "_").replace(" ", "_"): (name,)
    for name in ("working", "focused", "draft", "dialog", "asking", "subagents", "ping-off", "new mail")
})
cases(Queue, "takes_work_with_omitted_commands", Queue.takes_work_with_omitted_commands,
      {"in_a_pane": (False,), "without_a_pane": (True,)})
