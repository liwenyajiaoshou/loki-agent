"""Offline positive & negative tests for Loki v0.1.1 polish items."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from loki import __version__
from loki.dispatch import auto_dispatch, poll_conversation
from loki.lock import lock_status
from loki.memory import PIN_MARKER, POINTER_MARKER, archive_all, archive_ledger
from loki.plugin_api import DEFAULT_CONFIG
from loki.timeline import TimelineError, open_timeline, prune_timeline, weave_timeline

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_LOKI = REPO_ROOT / "bin" / "loki"
TEMPLATES_DIR = REPO_ROOT / "templates"
SKILL_FILE = REPO_ROOT / "skills" / "loki-controller" / "SKILL.md"


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True, check=check)


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(root), *args], check=check)


def _init_git(root: Path) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Loki Tester")
    _git(root, "config", "user.email", "tester@loki.local")


class TestPolish1InitAndWeaveGuard(unittest.TestCase):
    def test_init_empty_repo_and_non_destructive_existing_gitignore_and_agents(self) -> None:
        self.assertEqual(__version__, "0.1.1")
        with tempfile.TemporaryDirectory() as td:
            # 1. Empty repo: creates .gitignore (3 entries) + AGENTS.md matching template
            empty = Path(td) / "empty_proj"
            empty.mkdir()
            _init_git(empty)
            res = json.loads(_run([str(BIN_LOKI), "init", "--json"], cwd=empty).stdout)
            self.assertIn(".gitignore", res["created"])
            self.assertIn("AGENTS.md", res["created"])
            self.assertEqual(res["updated"], [])
            gi_lines = (empty / ".gitignore").read_text(encoding="utf-8").splitlines()
            for entry in (".loki/worktrees/", ".loki/runtime/", ".loki/write_lock.json"):
                self.assertIn(entry, gi_lines)
            self.assertEqual((empty / "AGENTS.md").read_text(encoding="utf-8"), (TEMPLATES_DIR / "AGENTS.md").read_text(encoding="utf-8"))

            # Idempotent re-init does not duplicate .gitignore lines
            res2 = json.loads(_run([str(BIN_LOKI), "init", "--json"], cwd=empty).stdout)
            self.assertEqual(res2["created"], [])
            self.assertEqual(res2["updated"], [])
            gi_lines2 = (empty / ".gitignore").read_text(encoding="utf-8").splitlines()
            self.assertEqual(gi_lines2, gi_lines)

            # 2. Existing .gitignore (partial + custom rules, no trailing newline) & existing AGENTS.md
            existing = Path(td) / "existing_proj"
            existing.mkdir()
            _init_git(existing)
            (existing / ".gitignore").write_text("__pycache__/\n.loki/runtime/\n*.log", encoding="utf-8")
            custom_agents = "# Custom Repo AGENTS\n\nDo not overwrite me.\n"
            (existing / "AGENTS.md").write_text(custom_agents, encoding="utf-8")

            res3 = json.loads(_run([str(BIN_LOKI), "init", "--json"], cwd=existing).stdout)
            self.assertIn("AGENTS.md", res3["skipped"])
            self.assertIn(".gitignore", res3["updated"])
            self.assertEqual((existing / "AGENTS.md").read_text(encoding="utf-8"), custom_agents)

            gi_after = (existing / ".gitignore").read_text(encoding="utf-8").splitlines()
            self.assertIn("__pycache__/", gi_after)
            self.assertIn("*.log", gi_after)
            self.assertEqual(gi_after.count(".loki/runtime/"), 1)
            self.assertEqual(gi_after.count(".loki/worktrees/"), 1)
            self.assertEqual(gi_after.count(".loki/write_lock.json"), 1)

    def test_weave_blocked_when_main_workspace_dirty_or_has_untracked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "dirty_guard"
            root.mkdir()
            _init_git(root)
            _run([str(BIN_LOKI), "init"], cwd=root)
            (root / "app.py").write_text("v = 1\n", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-m", "chore: init")

            tl = open_timeline(root, "T_DIRTY")
            wt = Path(tl["worktree"])
            (wt / "feature.py").write_text("ok = True\n", encoding="utf-8")
            _git(wt, "add", "feature.py")
            _git(wt, "commit", "-m", "feat: add feature")

            # Case A: modified tracked file in main workspace blocks weave & preserves everything
            (root / "app.py").write_text("v = 999  # unsaved work\n", encoding="utf-8")
            with self.assertRaises(TimelineError) as ctx_mod:
                weave_timeline(root, "T_DIRTY")
            self.assertIn("Main workspace", str(ctx_mod.exception))
            self.assertEqual((root / "app.py").read_text(encoding="utf-8"), "v = 999  # unsaved work\n")
            self.assertTrue(wt.is_dir())
            self.assertTrue(lock_status(root)["locked"])

            # Restore tracked file, test Case B: untracked file in main workspace also blocks weave
            _git(root, "checkout", "--", "app.py")
            untracked = root / "scratch_note.txt"
            untracked.write_text("keep me\n", encoding="utf-8")
            with self.assertRaises(TimelineError):
                weave_timeline(root, "T_DIRTY")
            self.assertTrue(untracked.is_file())
            self.assertTrue(wt.is_dir())
            self.assertTrue(lock_status(root)["locked"])

            # Once main workspace is clean, weave succeeds cleanly
            untracked.unlink()
            res = weave_timeline(root, "T_DIRTY")
            self.assertEqual(res["merge_strategy"], "ff-only")
            self.assertTrue((root / "feature.py").is_file())
            self.assertFalse(lock_status(root)["locked"])


class TestPolish2ModelProjectIdAndPoll(unittest.TestCase):
    def test_default_model_config_across_all_files(self) -> None:
        expected = "default"
        self.assertEqual(DEFAULT_CONFIG["dispatch"]["default_model"], expected)
        for rel in (".loki/project.json", "templates/project.json", "examples/complex_ref/.loki/project.json"):
            data = json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
            self.assertEqual(data["dispatch"]["default_model"], expected, f"mismatch in {rel}")

    def test_missing_project_id_degrades_without_request_and_poll_loopback_and_failures(self) -> None:
        requests_seen: list[dict[str, object]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                requests_seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                if self.path == "/product.v1.ConversationService/CreateConversation":
                    payload = {"conversationId": "conv-created-1"}
                elif self.path == "/product.v1.ConversationService/GetConversation":
                    cid = body.get("conversationId")
                    if cid == "conv-nested":
                        payload = {"conversation": {"id": cid, "annotations": {"title": "Loki: T1"}, "state": {"runState": "RUN_STATE_IDLE", "summary": "All tests passed", "updateTime": "2026-12-15T06:00:00Z"}}}
                    else:
                        payload = {"conversationId": cid, "runState": "RUN_STATE_RUNNING", "summary": "Running tests", "title": "Loki: T2", "updateTime": "2026-12-15T06:05:00Z"}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            # 1. Missing ANTIGRAVITY_PROJECT_ID -> clean fallback_prompt with ZERO HTTP requests
            env_no_proj = {"ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}", "ANTIGRAVITY_CSRF_TOKEN": "tok-1", "ANTIGRAVITY_PROJECT_ID": ""}
            with mock.patch.dict(os.environ, env_no_proj, clear=False):
                fb = auto_dispatch({"task_id": "T_NOPROJ"}, "single line task", enable_auto=True)
            self.assertEqual(fb["mode"], "fallback_prompt")
            self.assertFalse(fb["dispatched"])
            self.assertEqual(fb["reason"], "env_missing")
            self.assertEqual(len(requests_seen), 0)

            # 2. All three env vars set -> dispatches with default_model == default
            env_full = {**env_no_proj, "ANTIGRAVITY_PROJECT_ID": "proj-ok"}
            with mock.patch.dict(os.environ, env_full, clear=False):
                ok_disp = auto_dispatch({"task_id": "T_OK"}, "single line task", enable_auto=True)
            self.assertTrue(ok_disp["dispatched"])
            self.assertEqual(requests_seen[-1]["body"]["model"], "default")
            self.assertEqual(requests_seen[-1]["body"]["projectId"], "proj-ok")

            # 3. poll_conversation nested & top-level + CLI `loki poll --json`
            with mock.patch.dict(os.environ, env_no_proj, clear=False):
                p1 = poll_conversation("conv-nested")
                p2 = poll_conversation("conv-top")
            self.assertTrue(p1["ok"])
            self.assertEqual(p1["run_state"], "RUN_STATE_IDLE")
            self.assertEqual(p1["summary"], "All tests passed")
            self.assertEqual(p1["title"], "Loki: T1")
            self.assertEqual(p1["update_time"], "2026-12-15T06:00:00Z")
            self.assertTrue(p2["ok"])
            self.assertEqual(p2["run_state"], "RUN_STATE_RUNNING")
            self.assertEqual(p2["summary"], "Running tests")

            cli_env = {**os.environ, **env_no_proj, "PYTHONPATH": str(REPO_ROOT)}
            proc_ok = _run([sys.executable, "-m", "loki", "poll", "conv-nested", "--json"], env=cli_env)
            self.assertEqual(proc_ok.returncode, 0)
            cli_data = json.loads(proc_ok.stdout)
            self.assertTrue(cli_data["ok"])
            self.assertEqual(cli_data["run_state"], "RUN_STATE_IDLE")

            # 4. Missing env -> poll_conversation returns ok=False & CLI exits 2
            env_missing = {**os.environ, "ANTIGRAVITY_LS_ADDRESS": "", "ANTIGRAVITY_CSRF_TOKEN": "", "PYTHONPATH": str(REPO_ROOT)}
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_LS_ADDRESS": "", "ANTIGRAVITY_CSRF_TOKEN": ""}, clear=False):
                p_miss = poll_conversation("conv-nested")
            self.assertFalse(p_miss["ok"])
            self.assertEqual(p_miss["error"], "env_missing")
            self.assertTrue(p_miss["hint"])
            proc_miss = _run([sys.executable, "-m", "loki", "poll", "conv-nested"], env=env_missing, check=False)
            self.assertEqual(proc_miss.returncode, 2)
            self.assertIn("ERROR:", proc_miss.stderr)
            self.assertIn("HINT:", proc_miss.stderr)
        finally:
            server.shutdown()
            server.server_close()

        # 5. Disconnected / closed port -> clean failure without crash & CLI exits 2
        env_dead = {**os.environ, "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}", "ANTIGRAVITY_CSRF_TOKEN": "tok-1", "PYTHONPATH": str(REPO_ROOT)}
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{port}", "ANTIGRAVITY_CSRF_TOKEN": "tok-1"}, clear=False):
            p_dead = poll_conversation("conv-nested", timeout=1.0)
        self.assertFalse(p_dead["ok"])
        self.assertTrue(p_dead["error"])
        self.assertTrue(p_dead["hint"])
        proc_dead = _run([sys.executable, "-m", "loki", "poll", "conv-nested", "--timeout", "1", "--json"], env=env_dead, check=False)
        self.assertEqual(proc_dead.returncode, 2)
        self.assertFalse(json.loads(proc_dead.stdout)["ok"])


class TestPolish3SkillAntiConflictRule(unittest.TestCase):
    def test_skill_frontmatter_and_body_declare_project_json_yield_rule(self) -> None:
        text = SKILL_FILE.read_text(encoding="utf-8")
        parts = text.split("---\n", 2)
        self.assertEqual(len(parts), 3)
        frontmatter, body = parts[1], parts[2]
        self.assertIn(".loki/project.json", frontmatter)
        self.assertIn("yield", frontmatter.lower())
        self.assertIn("防冲突铁律", body)
        self.assertIn(".loki/project.json", body)
        self.assertIn("让位", body)
        self.assertIn("loki poll", body)
        self.assertIn("ANTIGRAVITY_PROJECT_ID", body)


class TestPolish4ArchiveOrder(unittest.TestCase):
    def test_newest_first_archive_order_and_invalid_order_raises(self) -> None:
        self.assertEqual(DEFAULT_CONFIG["archive_order"], "oldest_first")
        for rel in (".loki/project.json", "templates/project.json"):
            self.assertEqual(json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))["archive_order"], "oldest_first")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".loki").mkdir()
            (root / "docs").mkdir()
            (root / ".loki" / "project.json").write_text(
                json.dumps({"project_name": "rev", "hot_ledger_max_lines": 40, "archive_order": "newest_first"}, indent=2),
                encoding="utf-8",
            )
            # Build a newest-at-top ledger: Entry 030 (newest) down to Entry 001 (oldest)
            blocks = [f"### Entry {i:03d}\n- line a {i}\n- line b {i}" for i in range(30, 0, -1)]
            content = f"# RESEARCH\n\nPinned summary.\n\n{PIN_MARKER}\n\n" + "\n\n".join(blocks) + "\n"
            (root / "docs" / "PROJECT_RESEARCH.md").write_text(content, encoding="utf-8")
            (root / "docs" / "PROJECT_COLLABORATION.md").write_text(f"# C\n\n{PIN_MARKER}\n", encoding="utf-8")
            (root / "docs" / "PROJECT_CURRENT.md").write_text(f"# U\n\n{PIN_MARKER}\n", encoding="utf-8")
            (root / "docs" / "PROJECT_DECISIONS.md").write_text(f"# D\n\n{PIN_MARKER}\n", encoding="utf-8")

            res = archive_all(root)
            self.assertEqual(res["archive_order"], "newest_first")
            self.assertEqual(res["archived_count"], 1)
            r_res = next(r for r in res["results"] if r["path"].endswith("PROJECT_RESEARCH.md"))
            self.assertTrue(r_res["archived"])
            self.assertLessEqual(r_res["lines_after"], 40)

            hot_text = (root / "docs" / "PROJECT_RESEARCH.md").read_text(encoding="utf-8")
            arch_text = (root / r_res["archive_file"]).read_text(encoding="utf-8")
            # Top newest entries stay hot; bottom oldest entries rolled into cold archive
            self.assertIn(PIN_MARKER, hot_text)
            self.assertEqual(hot_text.count(POINTER_MARKER), 1)
            self.assertIn("### Entry 030", hot_text)
            self.assertIn("### Entry 029", hot_text)
            self.assertNotIn("### Entry 001", hot_text)
            self.assertIn("### Entry 001", arch_text)
            self.assertIn("### Entry 002", arch_text)
            self.assertNotIn("### Entry 030", arch_text)

            # Negative tests: invalid archive_order raises ValueError
            with self.assertRaises(ValueError):
                archive_ledger(root, "docs/PROJECT_RESEARCH.md", archive_order="random_order")
            with self.assertRaises(ValueError):
                archive_all(root, archive_order="invalid_mode")


if __name__ == "__main__":
    unittest.main()
