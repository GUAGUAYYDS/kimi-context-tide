import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "tide.py"
spec = importlib.util.spec_from_file_location("tide_v05", SCRIPT)
tide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tide)
KIMI_WORK_PYTHON = Path(os.environ.get(
    "KIMI_WORK_PYTHON",
    r"D:\KimiData\daimon-share\daimon\runtime\python\.venv\Scripts\python.exe",
))

SUMMARY = "\n".join([
    "## 1. 任务与目标", "打牌",
    "## 2. 硬约束与偏好", "无",
    "## 3. 已验证的事实与规则", "无",
    "## 4. 失败尝试与报错特征", "无",
    "## 5. 未决假设与下一步", "无",
    "## 6. 要保留的资源与承诺", "无",
    "## 7. 牌局状态提示", "先现读 SpireLink（默认 127.0.0.1:15527，以现读配置为准）；旧牌面数值不可信。",
])


class TideV05Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.home = self.base / "home"
        self.wire = self.home / "sessions" / "wd_a" / "conv-test-1" / "agents" / "main" / "wire.jsonl"
        self.wire.parent.mkdir(parents=True)
        self.probe = self.base / "game-probe.txt"
        self.probe.write_text("running", encoding="utf-8")
        self.records = [
            {"type": "config.update", "modelAlias": "k3d2-flash"},
        ]
        self.write_wire()
        self.old_env = dict(os.environ)
        os.environ["TIDE_STORE_DIR"] = str(self.store)
        os.environ["KIMI_CODE_HOME"] = str(self.home)
        os.environ["TIDE_GAME_PROBE_FILE"] = str(self.probe)
        os.environ["TIDE_WATCH_INTERVAL"] = "0.1"
        os.environ["TIDE_GAME_POLL_INTERVAL"] = "0.15"
        os.environ.pop("TIDE_GAME_CHECK", None)
        os.environ.pop("TIDE_DISABLE_WATCHER", None)
        os.environ["TIDE_KERNEL_CHECK"] = "0"
        self.pids = []

    def tearDown(self):
        try:
            if (self.store / "state.json").exists():
                st = tide.load_state(self.store)
                for sid, a in list(st.get("armed", {}).items()):
                    pid = a.get("watchPid")
                    if pid:
                        self.pids.append(pid)
                        tide._terminate_watcher(pid, sid)
                        tide.disarm(self.store, sid, "test-cleanup")
            for pid in self.pids:
                if tide.process_alive(pid):
                    # If it is still our watcher, disarming by its sid kills it.
                    for sid in ("conv-test-1", "conv-other"):
                        tide._terminate_watcher(pid, sid)
            time.sleep(0.05)
        finally:
            os.environ.clear()
            os.environ.update(self.old_env)
            self.tmp.cleanup()

    def write_wire(self):
        self.wire.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in self.records), encoding="utf-8")

    def append(self, *rows):
        with self.wire.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def card_turn(self, turn=1, text="继续打牌", command="curl -s http://127.0.0.1:15527/api/v1/singleplayer/state"):
        self.append(
            {"type": "turn.prompt", "turnId": turn, "input": [{"type": "text", "text": text}]},
            {"type": "context.append_loop_event", "event": {"type": "tool.call", "turnId": str(turn), "name": "Bash", "args": {"command": command}}},
        )

    def normal_readme_turn(self, turn=2):
        self.append(
            {"type": "turn.prompt", "turnId": turn, "input": [{"type": "text", "text": "帮我读一下 README，不要动任何东西"}]},
            {"type": "context.append_loop_event", "event": {"type": "tool.call", "turnId": str(turn), "name": "Bash", "args": {"command": "grep -n SlayTheSpire2.exe README.md"}}},
        )

    def arm(self, sid="conv-test-1"):
        tide.set_armed(self.store, sid, str(self.base / "workspace"), self.wire, True)

    def hook(self, event, sid="conv-test-1", **extra):
        return tide.hook_main({"hook_event_name": event, "session_id": sid, "cwd": str(self.base / "workspace"), **extra})

    def wait(self, predicate, seconds=5.0):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    # ------------------------------------------------------------------ gates

    def test_unarmed_hooks_are_zero_action_even_over_200k_and_card_words(self):
        self.records.append({"type": "usage.record", "model": "k3d2-flash", "usage": {"inputOther": 210000, "inputCacheRead": 0, "inputCacheCreation": 0, "output": 100}})
        self.write_wire()
        self.card_turn()
        self.assertIsNone(self.hook("UserPromptSubmit", prompt=[{"type": "text", "text": "继续打牌"}]))
        self.assertIsNone(self.hook("PreCompact", trigger="auto", token_count=210000))
        self.assertIsNone(self.hook("PostCompact", trigger="auto", estimated_token_count=20000))
        self.assertIsNone(self.hook("Stop", transcript_path=str(self.wire)))
        self.assertFalse(self.store.exists(), "unarmed hooks must not even create the store")

    def test_arm_refuses_without_explicit_request_or_without_game(self):
        with self.assertRaises(ValueError):
            tide.set_armed(self.store, "conv-test-1", str(self.base), self.wire, False)
        self.probe.write_text("exited", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.arm()
        state = tide.load_state(self.store)
        self.assertNotIn("conv-test-1", state.get("armed", {}))
        self.assertFalse(state.get("live", {}))

    def test_arm_refuses_unpatched_or_mismatched_kernel_on_disk(self):
        bad_kernel = self.base / "bad-kernel"
        bad_kernel.mkdir()
        (bad_kernel / "kernel-bundle.mjs").write_text("stock kernel", encoding="utf-8")
        (bad_kernel / "tide-kernel-policy.mjs").write_bytes(
            (ROOT / "kernel" / "tide-kernel-policy.mjs").read_bytes()
        )
        os.environ["TIDE_KERNEL_DIR"] = str(bad_kernel)
        os.environ["TIDE_KERNEL_CHECK"] = "1"
        report = tide.kernel_adapter_status()
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason"], "kernel-adapter-hash-mismatch")
        with self.assertRaises(ValueError):
            self.arm()
        report = tide.status_report({"wire": str(self.wire), "session_id": "conv-test-1"})
        self.assertFalse(report["kernelAdapter"]["ok"])
        self.assertFalse(report["armed"])

    def test_infer_session_id_real_layout_and_cli_arm_without_flag(self):
        self.assertEqual(tide.infer_session_id(self.wire), "conv-test-1")
        env = dict(os.environ)
        st = subprocess.run([sys.executable, str(SCRIPT), "status", "--wire", str(self.wire), "--json"], encoding="utf-8", capture_output=True, env=env)
        self.assertEqual(st.returncode, 0, st.stderr)
        self.assertEqual(json.loads(st.stdout)["sessionId"], "conv-test-1")
        armed = subprocess.run([sys.executable, str(SCRIPT), "arm", "--wire", str(self.wire), "--cwd", str(self.base), "--user-requested"], encoding="utf-8", capture_output=True, env=env)
        self.assertEqual(armed.returncode, 0, armed.stderr)
        info = json.loads(armed.stdout)
        self.assertEqual(info["sessionId"], "conv-test-1")
        self.assertTrue(info["armed"])
        self.assertIsInstance(info["watchPid"], int)
        self.pids.append(info["watchPid"])
        off = subprocess.run([sys.executable, str(SCRIPT), "disarm", "--wire", str(self.wire)], encoding="utf-8", capture_output=True, env=env)
        self.assertEqual(off.returncode, 0, off.stderr)
        self.assertTrue(self.wait(lambda: not tide.process_alive(info["watchPid"]), 4))

    # ------------------------------------------------------ card detection

    def test_detection_ignores_mentions_and_accepts_real_bridge_calls(self):
        for text in [
            "grep -n SlayTheSpire2.exe README.md",
            "Get-Content README.md | Select-String 15527",
            "cat docs.md  # /api/v1/singleplayer/state 15527 is mentioned in prose",
            "python -c \"print(open('README.md', encoding='utf-8').read())\"",
        ]:
            self.assertFalse(tide.is_card_signal_call("Bash", {"command": text}), text)
        for text in [
            "curl -s http://127.0.0.1:15527/api/v1/singleplayer/state",
            "python sts2_h.py brief",
            "cd somewhere && python play/sts2_play.py --brief",
            "python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:15527/state').read())\"",
        ]:
            self.assertTrue(tide.is_card_signal_call("Bash", {"command": text}), text)
        self.assertTrue(tide.is_card_signal_call("mcp__sts2__play", {}))
        self.assertTrue(tide.is_card_signal_call("Read", {"path": "README.md"}) is False)
        # The actual 0.4 false positive: a normal verification turn that grep-read README.
        self.normal_readme_turn()
        self.write_wire()
        self.assertFalse(tide.detect_card_turn(self.wire)["active"])
        self.card_turn(turn=3)
        self.assertTrue(tide.detect_card_turn(self.wire)["active"])

    def test_detection_accepts_python_heredoc_importing_sts2_play_helpers(self):
        # Real 2026-12-25 false negative: a heredoc has no .py path or URL in
        # its command text, only `import sts2_play_fast as f` + helper calls.
        for text in [
            "python - <<'EOF'\nimport sys, time\nsys.path.insert(0, r'D:\\tmp')\nimport sts2_play_fast as f\nf.p('痛击', 'AXEBOT_0')\nEOF",
            "python -c \"import sts2_play as s; print(s.get_brief())\"",
            "python - <<'PY'\nimport sts2_play_util as u\ns = u.s\ns.post({'action': 'choose_map_node', 'index': 0})\nPY",
        ]:
            self.assertTrue(tide.is_card_signal_call("Bash", {"command": text}), text)
        for text in [
            "grep -n 'import sts2_play_fast as f' README.md",
            "cat docs.md | grep play_card",
            "python -c \"print(open('README.md', encoding='utf-8').read())\"",
        ]:
            self.assertFalse(tide.is_card_signal_call("Bash", {"command": text}), text)

    def test_write_json_retries_transient_replace_denial(self):
        path = self.base / "retry-state.json"
        path.write_text("{}", encoding="utf-8")
        real_replace = tide.os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("simulated reader holding state.json")
            return real_replace(src, dst)

        tide.os.replace = flaky_replace
        try:
            tide.write_json(path, {"ok": 1})
        finally:
            tide.os.replace = real_replace
        self.assertEqual(calls["n"], 3)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"ok": 1})

    def test_control_phrases_are_short_and_explicit(self):
        for text, expected in [
            ("开启潮汐", "arm"), ("开启潮汐插件", "arm"), ("打开潮汐", "arm"), ("开一下潮汐", "arm"),
            ("关闭潮汐", "disarm"), ("关闭潮汐插件", "disarm"), ("把潮汐关掉", "disarm"),
            ("确认潮汐状态", "status"), ("确认一下潮汐现在关没关", "status"), ("查一下潮汐", "status"),
            ("潮汐现在关没关", "status"), ("潮汐状态", "status"),
        ]:
            self.assertEqual(tide.classify_control_prompt(text), expected, text)
        for text in ["怎么开启潮汐插件", "开启潮汐的功能是什么", "我想聊聊潮汐", "继续打牌"]:
            self.assertIsNone(tide.classify_control_prompt(text), text)

    def test_find_wire_explicit_unmatched_sid_never_falls_back_to_another_conversation(self):
        other = self.home / "sessions" / "wd_other" / "conv-other" / "agents" / "main" / "wire.jsonl"
        other.parent.mkdir(parents=True)
        other.write_text(json.dumps({"cwd": str(self.base)}) + "\n", encoding="utf-8")
        got = tide.find_wire({"session_id": "conv-new-not-created-yet", "cwd": str(self.base)}, tide.load_state(self.store))
        self.assertIsNone(got)
        self.assertEqual(tide.find_wire({"session_id": "conv-other"}, tide.load_state(self.store)).resolve(), other.resolve())

    # ------------------------------------------------------------ watcher

    def test_watcher_heartbeat_tracks_card_then_regular_turn_and_exit_disarms(self):
        self.write_wire()
        self.card_turn(turn=1)
        self.arm()
        pid = tide.start_watcher(self.store, "conv-test-1", self.wire)
        self.assertIsInstance(pid, int)
        self.pids.append(pid)
        self.assertTrue(self.wait(lambda: bool(tide.load_state(self.store).get("live", {}).get("conv-test-1", {}).get("cardActive")), 5))
        report = tide.status_report({"wire": str(self.wire), "session_id": "", "cwd": str(self.base)})
        self.assertEqual(report["sessionId"], "conv-test-1")
        self.assertTrue(report["leaseFresh"])
        self.assertTrue(report["effectiveCardTide"])
        # A normal turn that reads a README mentioning the game is NOT card play.
        self.normal_readme_turn(turn=2)
        self.assertTrue(self.wait(lambda: tide.load_state(self.store).get("live", {}).get("conv-test-1", {}).get("cardActive") is False, 5))
        # The game exits: watcher must write armed=false/game-exited and die, without another hook.
        self.probe.write_text("exited", encoding="utf-8")
        self.assertTrue(self.wait(lambda: "conv-test-1" not in tide.load_state(self.store).get("armed", {}), 5))
        self.assertTrue(self.wait(lambda: not tide.process_alive(pid), 4))
        state = tide.load_state(self.store)
        self.assertEqual(state["lastDisarmBySession"]["conv-test-1"]["reason"], "game-exited")
        self.assertNotIn("conv-test-1", state.get("live", {}))

    def test_watcher_is_only_spawned_by_arm_and_user_disarm_stops_it(self):
        self.assertFalse(self.store.exists())
        self.assertFalse(tide.process_alive(999999))
        self.card_turn()
        self.arm()
        pid = tide.start_watcher(self.store, "conv-test-1", self.wire)
        self.pids.append(pid)
        self.assertTrue(self.wait(lambda: bool(tide.load_state(self.store).get("live", {}).get("conv-test-1")), 5))
        self.assertTrue(tide.disarm(self.store, "conv-test-1", "user-requested"))
        self.assertTrue(self.wait(lambda: not tide.process_alive(pid), 4))
        self.assertEqual(tide.load_state(self.store)["lastDisarmBySession"]["conv-test-1"]["reason"], "user-requested")
        self.assertFalse(tide.load_state(self.store).get("live", {}))

    def test_arm_waits_for_live_and_revokes_authorization_on_timeout(self):
        """A launcher that never produces a fresh live lease must not be reported as armed."""
        self.write_wire()
        self.card_turn()
        os.environ["TIDE_ARM_CONFIRM_TIMEOUT"] = "0.25"

        class NeverHeartbeats:
            pid = 999999

            def poll(self):
                return 0

        saved = tide.subprocess.Popen
        tide.subprocess.Popen = lambda *a, **k: NeverHeartbeats()
        try:
            started = time.time()
            out = self.hook("UserPromptSubmit", prompt="开启潮汐")
            elapsed = time.time() - started
        finally:
            tide.subprocess.Popen = saved
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("没有开启", text)
        self.assertIn("已撤销授权", text)
        self.assertGreaterEqual(elapsed, 0.2)
        state = tide.load_state(self.store)
        self.assertNotIn("conv-test-1", state.get("armed", {}))
        self.assertNotIn("conv-test-1", state.get("live", {}))
        self.assertEqual(state.get("lastDisarmBySession", {}).get("conv-test-1", {}).get("reason"), "watcher-failed")

    @unittest.skipUnless(KIMI_WORK_PYTHON.is_file(), "Kimi Work venv launcher python not present")
    def test_watcher_registers_real_pid_when_spawned_through_venv_launcher(self):
        """The real Kimi Work sys.executable is a venv shim: Popen.pid != os.getpid()."""
        self.write_wire()
        self.card_turn()
        self.arm()
        launched = []
        real_popen = tide.subprocess.Popen

        def recording(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            launched.append(proc.pid)
            return proc

        tide.subprocess.Popen = recording
        try:
            pid = tide.start_watcher(self.store, "conv-test-1", self.wire, executable=str(KIMI_WORK_PYTHON))
        finally:
            tide.subprocess.Popen = real_popen
        self.assertIsInstance(pid, int)
        self.pids.append(pid)
        state = tide.load_state(self.store)
        armed = state["armed"]["conv-test-1"]
        live = state["live"]["conv-test-1"]
        self.assertEqual(armed["watchPid"], live["pid"])
        self.assertEqual(live["pid"], pid)
        self.assertTrue(tide.process_alive(pid))
        self.assertTrue(tide._watcher_identity_ok(pid, "conv-test-1"))
        self.assertTrue(live["cardActive"])
        self.assertTrue(self.wait(lambda: bool(tide.load_state(self.store).get("live", {}).get("conv-test-1", {}).get("cardActive")), 5))
        self.assertTrue(launched, "watcher was not spawned")
        self.assertNotEqual(launched[0], pid, "venv launcher shim pid must not be stored as watchPid")
        self.assertTrue(tide.disarm(self.store, "conv-test-1", "test-venv-shim-cleanup"))
        self.assertTrue(self.wait(lambda: not tide.process_alive(pid), 5))

    def test_terminate_watcher_refuses_unrelated_python_pid(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        try:
            self.assertFalse(tide._terminate_watcher(proc.pid, "conv-test-1"))
            self.assertFalse(tide._terminate_watcher(proc.pid, ""))
            self.assertIsNone(proc.poll(), "unrelated process must still be alive")
        finally:
            proc.kill()
            proc.wait(timeout=5)

    # --------------------------------------- natural language switch path

    def test_natural_language_arm_status_disarm_without_model_guessing(self):
        self.write_wire()
        self.card_turn()
        # game not running: the direct hook must refuse and leave no arm
        self.probe.write_text("exited", encoding="utf-8")
        refused = self.hook("UserPromptSubmit", prompt="开启潮汐")
        self.assertIn("没有开启", refused["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("conv-test-1", tide.load_state(self.store).get("armed", {}))
        self.probe.write_text("running", encoding="utf-8")
        opened = self.hook("UserPromptSubmit", prompt="开启潮汐")
        self.assertIn("已开启", opened["hookSpecificOutput"]["additionalContext"])
        state = tide.load_state(self.store)
        self.assertIn("conv-test-1", state["armed"])
        pid = state["armed"]["conv-test-1"].get("watchPid")
        self.pids.append(pid)
        self.assertTrue(self.wait(lambda: bool(tide.load_state(self.store).get("live", {}).get("conv-test-1", {}).get("heartbeatAt")), 5))
        status = self.hook("UserPromptSubmit", prompt="确认一下潮汐现在关没关")
        self.assertIn("armed=true", status["hookSpecificOutput"]["additionalContext"])
        closed = self.hook("UserPromptSubmit", prompt="关闭潮汐")
        self.assertIn("已关闭", closed["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("conv-test-1", tide.load_state(self.store).get("armed", {}))
        self.assertTrue(self.wait(lambda: not tide.process_alive(pid), 4))
        # a prose question is not an authorization command
        self.store.joinpath("state.json").unlink(missing_ok=True)
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="怎么开启潮汐插件"))
        self.assertFalse((self.store / "state.json").exists())
        # an ordinary card prompt after a stored ledger must NOT return additionalContext
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="继续打牌"))

    def test_no_automatic_summary_reinjection(self):
        # Put a valid old ledger in the workspace, arm without spawning a watcher.
        os.environ["TIDE_DISABLE_WATCHER"] = "1"
        self.arm()
        tide.save_ledger(self.store, {
            "id": "ledger-old", "updatedAt": tide.now_ms(), "updatedAtIso": tide.iso_now(),
            "source": "armed-card-compaction-auto", "cwd": str(self.base / "workspace"),
            "summary": SUMMARY, "tokensBefore": 200000, "tokensAfter": 20000,
            "wirePath": str(self.wire), "wireArchive": None,
        })
        # Also put a global self ledger (what the 0.4 code used to prefer).
        (self.store / "self-latest.json").write_text(json.dumps({
            "id": "self-old", "updatedAt": tide.now_ms(), "updatedAtIso": tide.iso_now(),
            "source": "manual-structured-ledger", "cwd": str(self.base), "summary": SUMMARY,
        }, ensure_ascii=False), encoding="utf-8")
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="继续打牌"))
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="继续打牌"))
        # explicit read command still exposes the latest ledger (no auto injection).
        out = subprocess.run([sys.executable, str(SCRIPT), "ledger", "--cwd", str(self.base / "workspace")], encoding="utf-8", capture_output=True, env=dict(os.environ))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("## 1. 任务与目标", out.stdout)

    # -------------------------------------------------------------- commit

    def _commit(self, *extra):
        f = self.base / "summary.md"
        f.write_text(SUMMARY, encoding="utf-8")
        return subprocess.run([sys.executable, str(SCRIPT), "commit", "--summary-file", str(f), "--cwd", str(self.base), *extra],
                              encoding="utf-8", capture_output=True, env=dict(os.environ))

    def test_commit_refuses_unarmed_or_game_exited_and_accepts_armed_live_game(self):
        os.environ["TIDE_DISABLE_WATCHER"] = "1"
        bad = self._commit("--session-id", "conv-test-1")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("没有手动 arm", bad.stderr)
        self.assertFalse((self.store / "workspaces").exists())
        self.arm()
        self.probe.write_text("exited", encoding="utf-8")
        bad = self._commit("--session-id", "conv-test-1")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("不在运行", bad.stderr)
        self.assertFalse((self.store / "workspaces").exists())
        self.probe.write_text("running", encoding="utf-8")
        good = self._commit("--wire", str(self.wire))
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn('"ok": true', good.stdout)
        self.assertTrue(any((self.store / "workspaces").iterdir()))

    # --------------------------------------------------------- plugin shape

    def test_plugin_shape_keeps_guardrails_and_four_hooks(self):
        manifest = json.loads((ROOT / "kimi.plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "0.5.3")
        self.assertNotIn("SessionHeartbeat", [h["event"] for h in manifest["hooks"]])
        self.assertEqual([h["event"] for h in manifest["hooks"]], ["UserPromptSubmit", "PreCompact", "PostCompact", "Stop"])
        skill = (ROOT / "skills" / "kimi-context-tide" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("disable-model-invocation: true", skill)
        self.assertIn("15,000", skill)
        self.assertIn("200,000", skill)


if __name__ == "__main__":
    unittest.main(verbosity=2)
