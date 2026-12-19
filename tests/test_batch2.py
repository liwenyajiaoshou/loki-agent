"""Offline end-to-end tests for Loki Batch 2 (timeline, dispatch, fuse, CLI)."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from loki.dispatch import auto_dispatch, build_capsule, clear_fuse, dispatch_task, format_single_line_prompt, read_fuse, record_failure
from loki.lock import LockConflictError, acquire_lock, lock_status, release_lock
from loki.memory import PIN_MARKER
from loki.timeline import TimelineError, list_timelines, open_timeline, prune_timeline, read_last_history, weave_timeline


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=check)


def _init_repo(root: Path, with_sample_code: bool = True) -> str:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Loki Tester")
    _git(root, "config", "user.email", "tester@loki.local")
    (root / ".gitignore").write_text(".loki/write_lock.json\n.loki/worktrees/\n.loki/runtime/\n", encoding="utf-8")
    (root / ".loki").mkdir(parents=True, exist_ok=True)
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / ".loki" / "project.json").write_text(
        json.dumps({"project_name": "demo", "default_branch": "main", "hot_ledger_max_lines": 150, "fuse_max_rounds": 2}, indent=2),
        encoding="utf-8",
    )
    (root / "docs" / "PROJECT_COLLABORATION.md").write_text(f"# COLLAB\n\n{PIN_MARKER}\n\n- rule 1\n", encoding="utf-8")
    (root / "docs" / "PROJECT_CURRENT.md").write_text(f"# CURRENT\n\n- `handoff_head`: `BOOTSTRAP`\n\n{PIN_MARKER}\n\n### init\n- ready\n", encoding="utf-8")
    (root / "docs" / "PROJECT_DECISIONS.md").write_text(f"# DECISIONS\n\n{PIN_MARKER}\n", encoding="utf-8")
    (root / "docs" / "PROJECT_RESEARCH.md").write_text(f"# RESEARCH\n\n{PIN_MARKER}\n", encoding="utf-8")
    (root / "docs" / "DECISIONS_PENDING.md").write_text(f"# PENDING\n\n{PIN_MARKER}\n\n（当前无待拍板决策。）\n", encoding="utf-8")
    if with_sample_code:
        (root / "src").mkdir(exist_ok=True)
        (root / "src" / "app.py").write_text("\n".join(f"line_{i} = {i}" for i in range(1, 91)) + "\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "chore: init demo repo")
    return _git(root, "rev-parse", "HEAD").stdout.strip()


class TestTimelineWeaveAndPrune(unittest.TestCase):
    def test_dispatch_worktree_isolation_and_weave_ff_and_noff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_head = _init_repo(root)

            # Invalid task_id rejected before touching lock; invalid base_branch rolls back lock
            with self.assertRaises(TimelineError):
                open_timeline(root, "../escape")
            self.assertFalse(lock_status(root)["locked"])
            with self.assertRaises(TimelineError):
                open_timeline(root, "T_NOBRANCH", base_branch="nonexistent-branch")
            self.assertFalse(lock_status(root)["locked"])

            # 1. Dispatch opens isolated worktree + lock + rollback ref
            disp = dispatch_task(root, "T01", "Add feature X", files=["src/app.py:1-10"], auto=False)
            wt = Path(disp["timeline"]["worktree"])
            self.assertTrue(wt.is_dir())
            self.assertTrue(lock_status(root)["locked"])
            self.assertEqual(_git(root, "rev-parse", "refs/loki/rollback/T01").stdout.strip(), base_head)
            self.assertEqual(len(list_timelines(root)), 1)

            # Lock conflict must NOT touch git
            with self.assertRaises(LockConflictError):
                open_timeline(root, "T02")
            self.assertFalse((root / ".loki" / "worktrees" / "T02").exists())
            self.assertNotEqual(_git(root, "show-ref", "--verify", "refs/heads/loki/T02", check=False).returncode, 0)

            # Edit inside worktree; main workspace stays completely untouched
            (wt / "src" / "feature.py").write_text("VALUE = 42\n", encoding="utf-8")
            self.assertFalse((root / "src" / "feature.py").exists())
            self.assertEqual(_git(root, "status", "--porcelain").stdout.strip(), "")

            # Dirty worktree blocks weave and keeps lock
            with self.assertRaises(TimelineError):
                weave_timeline(root, "T01")
            self.assertTrue(lock_status(root)["locked"])
            self.assertTrue(wt.is_dir())

            # Commit in worktree and weave back to main (ff-only)
            _git(wt, "add", "src/feature.py")
            _git(wt, "commit", "-m", "feat: add feature X")
            # Seed a round-1 failure to ensure weave clears fuse counter
            record_failure(root, "T01", "minor lint issue")
            self.assertIn("T01", read_fuse(root))

            wres = weave_timeline(root, "T01")
            self.assertEqual(wres["merge_strategy"], "ff-only")
            self.assertEqual(wres["verify_state"], "OK")
            self.assertTrue(wres["lock_released"])
            self.assertTrue((root / "src" / "feature.py").is_file())
            self.assertFalse(wt.exists())
            self.assertFalse(lock_status(root)["locked"])
            self.assertEqual(list_timelines(root), [])
            self.assertNotIn("T01", read_fuse(root))
            self.assertNotEqual(_git(root, "show-ref", "--verify", "refs/heads/loki/T01", check=False).returncode, 0)
            self.assertNotEqual(_git(root, "show-ref", "--verify", "refs/loki/rollback/T01", check=False).returncode, 0)
            last = read_last_history(root)
            self.assertIsNotNone(last)
            self.assertEqual(last["action"], "weave")
            self.assertEqual(last["task_id"], "T01")

            # 2. Diverged main -> weave falls back to clean --no-ff merge
            tl2 = open_timeline(root, "T02", reason="diverged test")
            wt2 = Path(tl2["worktree"])
            (root / "src" / "main_side.py").write_text("MAIN = 1\n", encoding="utf-8")
            _git(root, "add", "src/main_side.py")
            _git(root, "commit", "-m", "chore: advance main")
            (wt2 / "src" / "branch_side.py").write_text("BRANCH = 2\n", encoding="utf-8")
            _git(wt2, "add", "src/branch_side.py")
            _git(wt2, "commit", "-m", "feat: branch side")

            wres2 = weave_timeline(root, "T02")
            self.assertEqual(wres2["merge_strategy"], "no-ff")
            self.assertTrue((root / "src" / "branch_side.py").is_file())
            self.assertTrue((root / "src" / "main_side.py").is_file())
            self.assertFalse(lock_status(root)["locked"])

    def test_weave_blocked_when_verify_fails_keeps_worktree_and_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_repo(root)
            tl = open_timeline(root, "T_FAIL_VER")
            wt = Path(tl["worktree"])
            # Delete a required hot ledger inside worktree to make fast verify fail
            (wt / "docs" / "PROJECT_RESEARCH.md").unlink()
            _git(wt, "add", "-A")
            _git(wt, "commit", "-m", "break ledger")

            with self.assertRaises(TimelineError):
                weave_timeline(root, "T_FAIL_VER")
            self.assertTrue(wt.is_dir())
            self.assertTrue(lock_status(root)["locked"])
            # Cleanup via prune
            prune_timeline(root, "T_FAIL_VER", force=True)
            self.assertFalse(lock_status(root)["locked"])

    def test_prune_zero_trace_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_head = _init_repo(root)
            disp = dispatch_task(root, "T_BAD", "Experimental bad change", files=["src/app.py"], auto=False)
            wt = Path(disp["timeline"]["worktree"])

            # Make both committed and uncommitted bad edits in worktree
            (wt / "src" / "app.py").write_text("BROKEN\n", encoding="utf-8")
            _git(wt, "add", "src/app.py")
            _git(wt, "commit", "-m", "bad commit")
            (wt / "src" / "trash.tmp").write_text("untracked\n", encoding="utf-8")

            pres = prune_timeline(root, "T_BAD", force=True)
            self.assertTrue(pres["removed_worktree"])
            self.assertTrue(pres["removed_branch"])
            self.assertTrue(pres["removed_rollback"])
            self.assertTrue(pres["lock_released"])
            self.assertFalse(wt.exists())
            self.assertFalse(lock_status(root)["locked"])
            self.assertEqual(_git(root, "rev-parse", "HEAD").stdout.strip(), base_head)
            self.assertEqual(_git(root, "status", "--porcelain").stdout.strip(), "")
            self.assertNotEqual(_git(root, "show-ref", "--verify", "refs/heads/loki/T_BAD", check=False).returncode, 0)
            self.assertNotEqual(_git(root, "show-ref", "--verify", "refs/loki/rollback/T_BAD", check=False).returncode, 0)
            self.assertEqual(read_last_history(root)["action"], "prune")


class TestCapsuleFuseAndConversationService(unittest.TestCase):
    def test_capsule_slicing_guardrails_and_zero_newline_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_repo(root)
            cap = build_capsule(
                root, "T_CAP", "Line1 goal\nLine2 goal\r\nLine3",
                ["src/app.py:5-8", "src/app.py", "src/new_file.py"],
                root, "loki/T_CAP", test_cmd="python3 -m unittest", assertions=["pass\nall", "zero\r\nerrors"],
            )
            self.assertEqual(cap["allowed_files"], ["src/app.py", "src/new_file.py"])
            self.assertTrue(Path(cap["capsule_path"]).is_file())
            self.assertEqual(cap["snippets"][0]["range"], "5-8")
            self.assertEqual(cap["snippets"][0]["content"].splitlines(), ["line_5 = 5", "line_6 = 6", "line_7 = 7", "line_8 = 8"])
            self.assertEqual(cap["snippets"][1]["range"], "1-60")
            self.assertTrue(cap["snippets"][1]["truncated"])
            self.assertFalse(cap["snippets"][2]["exists"])
            self.assertTrue(any("白名单" in g for g in cap["guardrails"]))
            self.assertTrue(any("外网" in g for g in cap["guardrails"]))

            prompt = format_single_line_prompt(cap)
            self.assertNotIn("\n", prompt)
            self.assertNotIn("\r", prompt)
            self.assertIn("T_CAP", prompt)
            self.assertIn("src/app.py,src/new_file.py", prompt)
            self.assertIn("沙箱护栏=", prompt)

    def test_two_round_auto_fuse_and_conflict_immediate_fuse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_repo(root)
            disp = dispatch_task(root, "T_FUSE", "Fix parser", files=["src/app.py:1-5"], auto=False)
            wt = Path(disp["timeline"]["worktree"])

            # Round 1: RETRY, lock remains held
            r1 = record_failure(root, "T_FUSE", "AssertionError in test_a\nline2")
            self.assertFalse(r1["fused"])
            self.assertEqual(r1["status"], "RETRY")
            self.assertEqual(r1["rounds"], 1)
            self.assertFalse(r1["lock_released"])
            self.assertEqual(r1["advisor_prompt"], "")
            self.assertTrue(lock_status(root)["locked"])

            # Round 2: FUSED, lock auto-released, worktree preserved, single-line advisor prompt
            r2 = record_failure(root, "T_FUSE", "Still failing on edge case")
            self.assertTrue(r2["fused"])
            self.assertEqual(r2["status"], "FUSED")
            self.assertEqual(r2["rounds"], 2)
            self.assertTrue(r2["lock_released"])
            self.assertFalse(lock_status(root)["locked"])
            self.assertTrue(wt.is_dir())
            adv = r2["advisor_prompt"]
            self.assertNotIn("\n", adv)
            self.assertNotIn("\r", adv)
            self.assertIn("顾问接棒", adv)
            self.assertIn("T_FUSE", adv)
            self.assertIn("loki/T_FUSE", adv)
            self.assertIn("R1:AssertionError in test_a line2", adv)
            self.assertIn("R2:Still failing on edge case", adv)
            self.assertIn("src/app.py", adv)
            self.assertTrue(clear_fuse(root, "T_FUSE"))
            self.assertNotIn("T_FUSE", read_fuse(root))
            prune_timeline(root, "T_FUSE", force=True)

            # Conflict triggers immediate fuse on round 1
            dispatch_task(root, "T_CONF", "Refactor core", files=["src/app.py"], auto=False)
            rc = record_failure(root, "T_CONF", "Two conflicting architecture designs", conflict=True)
            self.assertTrue(rc["fused"])
            self.assertEqual(rc["status"], "FUSED")
            self.assertTrue(rc["lock_released"])
            self.assertFalse(lock_status(root)["locked"])
            self.assertIn("架构分歧", rc["advisor_prompt"])
            self.assertNotIn("\n", rc["advisor_prompt"])
            prune_timeline(root, "T_CONF", force=True)

    def test_conversation_service_loopback_mock_and_graceful_fallback(self) -> None:
        received: list[dict[str, object]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                resp = json.dumps({"conversationId": "conv-123"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _init_repo(root)
                cap = build_capsule(root, "T_CS", "Goal", ["src/app.py:1-5"], root, "loki/T_CS")
                prompt = format_single_line_prompt(cap)

                # 1. Success via local loopback ConversationService
                env = {"ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}", "ANTIGRAVITY_CSRF_TOKEN": "tok-xyz", "ANTIGRAVITY_PROJECT_ID": "proj-9"}
                with mock.patch.dict(os.environ, env, clear=False):
                    res = auto_dispatch(cap, prompt, enable_auto=True)
                self.assertEqual(res["mode"], "conversation_service")
                self.assertTrue(res["dispatched"])
                self.assertEqual(res["response"]["conversationId"], "conv-123")
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0]["path"], "/product.v1.ConversationService/CreateConversation")
                self.assertEqual(received[0]["headers"]["connect-protocol-version"], "1")
                self.assertEqual(received[0]["headers"]["x-antigravity-csrf-token"], "tok-xyz")
                self.assertEqual(received[0]["body"]["projectId"], "proj-9")
                self.assertEqual(received[0]["body"]["prompt"], [{"text": prompt}])
                self.assertEqual(received[0]["body"]["tags"], ["loki", "T_CS"])

                # 2. Missing env -> fallback_prompt
                with mock.patch.dict(os.environ, {"ANTIGRAVITY_LS_ADDRESS": "", "ANTIGRAVITY_CSRF_TOKEN": ""}, clear=False):
                    fb1 = auto_dispatch(cap, prompt, enable_auto=True)
                self.assertEqual(fb1["mode"], "fallback_prompt")
                self.assertEqual(fb1["reason"], "env_missing")
                self.assertNotIn("\n", fb1["prompt"])

                # 3. Auto disabled -> fallback_prompt
                with mock.patch.dict(os.environ, env, clear=False):
                    fb2 = auto_dispatch(cap, prompt, enable_auto=False)
                self.assertEqual(fb2["mode"], "fallback_prompt")
                self.assertEqual(fb2["reason"], "auto_disabled")
        finally:
            server.shutdown()
            server.server_close()

        # 4. Closed port -> graceful fallback without exception
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}", "ANTIGRAVITY_CSRF_TOKEN": "tok-xyz", "ANTIGRAVITY_PROJECT_ID": "proj-9"}, clear=False):
            fb3 = auto_dispatch({"task_id": "T_CS", "worktree": "/tmp"}, "single line prompt", enable_auto=True)
        self.assertEqual(fb3["mode"], "fallback_prompt")
        self.assertFalse(fb3["dispatched"])
        self.assertNotEqual(fb3["reason"], "env_missing")
        self.assertNotIn("\n", fb3["prompt"])


class TestCLIEndToEnd(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        repo_root = Path(__file__).resolve().parent.parent
        env = {**os.environ, "PYTHONPATH": str(repo_root)}
        return subprocess.run([sys.executable, "-m", "loki", *args], capture_output=True, text=True, env=env)

    def test_full_cli_lifecycle_init_status_verify_lock_archive_decide_dispatch_fail_weave_prune(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _git(root, "init", "-b", "main")
            _git(root, "config", "user.name", "Loki CLI")
            _git(root, "config", "user.email", "cli@loki.local")
            (root / ".gitignore").write_text(".loki/write_lock.json\n.loki/worktrees/\n.loki/runtime/\n", encoding="utf-8")

            # 1. init (creates 7 files incl. AGENTS.md and skips complete .gitignore; second run skips all 8)
            p_init = self._run_cli("init", "--root", str(root), "--name", "cli-demo", "--json")
            self.assertEqual(p_init.returncode, 0, p_init.stderr)
            d_init = json.loads(p_init.stdout)
            self.assertEqual(len(d_init["created"]), 7)
            self.assertEqual(d_init["skipped"], [".gitignore"])
            p_init2 = self._run_cli("init", "--root", str(root), "--json")
            self.assertEqual(len(json.loads(p_init2.stdout)["skipped"]), 8)

            (root / "docs" / "DECISIONS_PENDING.md").write_text(
                f"# PENDING\n\n{PIN_MARKER}\n\n"
                "### P01 | Enable cache\n- **问题**：加速核验\n- **推荐**：开启\n- **不做后果**：慢\n- **最晚时点**：本周\n\n"
                "### P02 | Use strict mode\n- **问题**：统一口径\n- **推荐**：采用\n- **不做后果**：分歧\n- **最晚时点**：明日\n",
                encoding="utf-8",
            )
            (root / "app.py").write_text("x = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: bootstrap via loki init")

            # 2. status (< 2s) and verify --fast / --full
            t0 = time.perf_counter()
            p_st = self._run_cli("status", "--root", str(root), "--json")
            elapsed = time.perf_counter() - t0
            self.assertEqual(p_st.returncode, 0, p_st.stderr)
            self.assertLess(elapsed, 2.0)
            st_data = json.loads(p_st.stdout)
            self.assertEqual(st_data["project"], "cli-demo")
            self.assertEqual(st_data["pending_decisions"]["count"], 2)

            p_vf = self._run_cli("verify", "--root", str(root), "--fast", "--json")
            self.assertEqual(p_vf.returncode, 0, p_vf.stderr)
            self.assertTrue(json.loads(p_vf.stdout)["business_success"])
            p_vfull = self._run_cli("verify", "--root", str(root), "--full", "--json")
            self.assertEqual(p_vfull.returncode, 0)

            # 3. decide --list, explicit ID=VALUE, and --all-recommended
            p_dl = self._run_cli("decide", "--root", str(root), "--list", "--json")
            self.assertEqual(len(json.loads(p_dl.stdout)["pending"]), 2)
            p_d1 = self._run_cli("decide", "--root", str(root), "P01=采纳", "--note", "ok", "--json")
            self.assertEqual(json.loads(p_d1.stdout)["remaining_count"], 1)
            p_d2 = self._run_cli("decide", "--root", str(root), "--all-recommended", "--json")
            self.assertEqual(json.loads(p_d2.stdout)["remaining_count"], 0)

            # 4. archive --dry-run and real archive
            (root / "docs" / "PROJECT_COLLABORATION.md").write_text(
                f"# COLLAB\n\n{PIN_MARKER}\n" + "\n".join(f"- rule {i}" for i in range(180)) + "\n",
                encoding="utf-8",
            )
            p_ar_dry = self._run_cli("archive", "--root", str(root), "--dry-run", "--limit", "50", "--json")
            self.assertEqual(json.loads(p_ar_dry.stdout)["archived_count"], 1)
            p_ar = self._run_cli("archive", "--root", str(root), "--limit", "50", "--json")
            self.assertEqual(json.loads(p_ar.stdout)["archived_count"], 1)
            _git(root, "add", ".")
            _git(root, "commit", "-m", "docs: decide and archive")

            # 5. lock acquire / status / conflict / release
            self.assertEqual(self._run_cli("lock", "acquire", "L1", "--root", str(root), "--reason", "test", "--json").returncode, 0)
            self.assertEqual(self._run_cli("lock", "acquire", "L2", "--root", str(root), "--json").returncode, 2)
            self.assertTrue(json.loads(self._run_cli("lock", "status", "--root", str(root), "--json").stdout)["locked"])
            self.assertEqual(self._run_cli("lock", "release", "--root", str(root), "--task", "L1", "--json").returncode, 0)

            # 6. dispatch -> commit -> weave
            p_dp = self._run_cli("dispatch", "CLI1", "--root", str(root), "--goal", "Update app", "--files", "app.py:1-5", "--no-auto", "--json")
            self.assertEqual(p_dp.returncode, 0, p_dp.stderr)
            dp_data = json.loads(p_dp.stdout)
            wt = Path(dp_data["timeline"]["worktree"])
            (wt / "app.py").write_text("x = 99\n", encoding="utf-8")
            _git(wt, "add", "app.py")
            _git(wt, "commit", "-m", "feat: x=99")
            p_wv = self._run_cli("weave", "CLI1", "--root", str(root), "--json")
            self.assertEqual(p_wv.returncode, 0, p_wv.stderr)
            self.assertEqual((root / "app.py").read_text(encoding="utf-8").strip(), "x = 99")

            # 7. dispatch -> fail x2 (fused) -> status shows FUSED -> prune
            self.assertEqual(self._run_cli("dispatch", "CLI2", "--root", str(root), "--goal", "Try risky", "--files", "app.py", "--no-auto").returncode, 0)
            self.assertEqual(self._run_cli("fail", "CLI2", "--root", str(root), "--reason", "err1", "--json").returncode, 0)
            p_f2 = self._run_cli("fail", "CLI2", "--root", str(root), "--reason", "err2", "--json")
            self.assertTrue(json.loads(p_f2.stdout)["fused"])
            p_st2 = self._run_cli("status", "--root", str(root))
            self.assertEqual(p_st2.returncode, 0)
            self.assertIn("[FUSED] CLI2", p_st2.stdout)
            p_pr = self._run_cli("prune", "CLI2", "--root", str(root), "--force", "--json")
            self.assertEqual(p_pr.returncode, 0, p_pr.stderr)
            self.assertTrue(json.loads(p_pr.stdout)["removed_worktree"])


if __name__ == "__main__":
    unittest.main()
