"""Offline end-to-end tests for Loki Batch 1 (plugin_api, lock, memory, verify)."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loki import __version__
from loki.lock import LockConflictError, acquire_lock, lock_path, lock_status, read_lock, release_lock
from loki.memory import PIN_MARKER, POINTER_MARKER, archive_all, archive_ledger, list_pending_decisions, resolve_decisions
from loki.plugin_api import CheckResult, EVIDENCE_STATES, find_repo_root, load_config, normalize_check_result
from loki.verify import run_verify


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _init_temp_repo(root: Path, handoff_head: str | None = None) -> str:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Loki Tester")
    _git(root, "config", "user.email", "tester@loki.local")
    (root / ".loki").mkdir(parents=True, exist_ok=True)
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / ".loki" / "project.json").write_text(
        json.dumps({"project_name": "demo", "hot_ledger_max_lines": 150, "lock_ttl_minutes": 90}, indent=2),
        encoding="utf-8",
    )
    (root / "docs" / "PROJECT_COLLABORATION.md").write_text(f"# COLLAB\n\n{PIN_MARKER}\n\n- rule 1\n", encoding="utf-8")
    (root / "docs" / "PROJECT_DECISIONS.md").write_text(
        f"# DECISIONS\n\n{PIN_MARKER}\n\n### 2026-12-01 | D01 | Base\n- **结论**：保留基线\n",
        encoding="utf-8",
    )
    (root / "docs" / "PROJECT_RESEARCH.md").write_text(f"# RESEARCH\n\n{PIN_MARKER}\n\n### R01\n- note\n", encoding="utf-8")
    (root / "docs" / "DECISIONS_PENDING.md").write_text(
        f"# PENDING\n\n{PIN_MARKER}\n\n（当前无待拍板决策。）\n",
        encoding="utf-8",
    )
    (root / "docs" / "PROJECT_CURRENT.md").write_text(
        f"# CURRENT\n\n- `handoff_head`: `{handoff_head or 'BOOTSTRAP'}`\n\n{PIN_MARKER}\n\n### init\n- ready\n",
        encoding="utf-8",
    )
    _git(root, "add", ".")
    _git(root, "commit", "-m", "chore: initial repo")
    return _git(root, "rev-parse", "HEAD")


class TestWriteLock(unittest.TestCase):
    def test_atomic_acquire_conflict_ttl_takeover_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".loki").mkdir()
            self.assertEqual(__version__, "0.1.1")
            self.assertFalse(lock_status(root)["locked"])

            # 1. Acquire lock
            info = acquire_lock(root, "T01", holder="executor", branch="loki/T01", reason="batch1", ttl_minutes=30)
            self.assertEqual(info["task_id"], "T01")
            self.assertFalse(info["recovered_stale"])
            st = lock_status(root)
            self.assertTrue(st["locked"])
            self.assertFalse(st["stale"])
            self.assertGreater(st["remaining_seconds"], 1000)

            # 2. Active conflict raises LockConflictError with lock_info
            with self.assertRaises(LockConflictError) as ctx:
                acquire_lock(root, "T02", holder="other", branch="loki/T02")
            self.assertEqual(ctx.exception.lock_info["task_id"], "T01")

            # 3. Wrong task_id release is blocked; force release works
            with self.assertRaises(LockConflictError):
                release_lock(root, task_id="T99")
            self.assertIsNotNone(read_lock(root))

            # 4. Expired TTL deadlock is automatically taken over and flagged recovered_stale=True
            expired = dict(read_lock(root) or {})
            expired["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            lock_path(root).write_text(json.dumps(expired), encoding="utf-8")
            self.assertTrue(lock_status(root)["stale"])

            taken = acquire_lock(root, "T02", holder="controller", branch="loki/T02", ttl_minutes=15)
            self.assertEqual(taken["task_id"], "T02")
            self.assertTrue(taken["recovered_stale"])
            self.assertFalse(lock_status(root)["stale"])

            # 5. Force release overrides task_id mismatch; double release is safe no-op
            rel = release_lock(root, task_id="OTHER", force=True)
            self.assertTrue(rel["released"])
            self.assertTrue(rel["forced"])
            self.assertFalse(lock_status(root)["locked"])
            self.assertFalse(release_lock(root)["released"])


class TestHotLedgerArchivingAndDecisions(unittest.TestCase):
    def test_four_hot_ledgers_archive_dry_run_pin_and_append_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_temp_repo(root)

            # Exceed 150 lines across all 4 hot ledgers (3 with ### blocks, 1 with - blocks)
            def make_h3_ledger(title: str, count: int) -> str:
                head = f"# {title}\n\nPinned rule line.\n\n{PIN_MARKER}\n\n"
                blocks = [f"### Entry {i:03d}\n- line a {i}\n- line b {i}\n- line c {i}" for i in range(1, count + 1)]
                return head + "\n\n".join(blocks) + "\n"

            def make_bullet_ledger(title: str, count: int) -> str:
                head = f"# {title}\n\nPinned collab.\n\n{PIN_MARKER}\n\n## Rules\n"
                items = [f"- collab item {i:03d}" for i in range(1, count + 1)]
                return head + "\n".join(items) + "\n"

            (root / "docs" / "PROJECT_CURRENT.md").write_text(make_h3_ledger("CURRENT", 40), encoding="utf-8")
            (root / "docs" / "PROJECT_DECISIONS.md").write_text(make_h3_ledger("DECISIONS", 40), encoding="utf-8")
            (root / "docs" / "PROJECT_RESEARCH.md").write_text(make_h3_ledger("RESEARCH", 40), encoding="utf-8")
            (root / "docs" / "PROJECT_COLLABORATION.md").write_text(make_bullet_ledger("COLLAB", 170), encoding="utf-8")

            before_text = (root / "docs" / "PROJECT_DECISIONS.md").read_text(encoding="utf-8")

            # 1. Dry-run makes zero disk modifications
            dry = archive_all(root, dry_run=True)
            self.assertEqual(dry["archived_count"], 4)
            self.assertFalse((root / "docs" / "archive").exists())
            self.assertEqual((root / "docs" / "PROJECT_DECISIONS.md").read_text(encoding="utf-8"), before_text)

            # 2. Real archive trims all 4 ledgers <= 150 lines, preserves pin & pointer
            real = archive_all(root, dry_run=False)
            self.assertEqual(real["archived_count"], 4)
            for r in real["results"]:
                self.assertTrue(r["archived"])
                self.assertLessEqual(r["lines_after"], 150)
                content = (root / r["path"]).read_text(encoding="utf-8")
                self.assertIn(PIN_MARKER, content)
                self.assertEqual(content.count(POINTER_MARKER), 1)
                self.assertLessEqual(len(content.splitlines()), 150)
                self.assertTrue((root / r["archive_file"]).is_file())

            # Verify oldest went to archive and newest stayed hot
            dec_hot = (root / "docs" / "PROJECT_DECISIONS.md").read_text(encoding="utf-8")
            dec_arch_rel = next(r["archive_file"] for r in real["results"] if r["path"].endswith("PROJECT_DECISIONS.md"))
            dec_arch_text = (root / dec_arch_rel).read_text(encoding="utf-8")
            self.assertIn("### Entry 001", dec_arch_text)
            self.assertNotIn("### Entry 001", dec_hot)
            self.assertIn("### Entry 040", dec_hot)

            # 3. Second archive in same month appends without overwriting existing archive
            extra = "\n\n".join(f"### Entry {i:03d}\n- extra a {i}\n- extra b {i}\n- extra c {i}" for i in range(41, 60))
            (root / "docs" / "PROJECT_DECISIONS.md").write_text(dec_hot + "\n" + extra + "\n", encoding="utf-8")
            second = archive_ledger(root, "docs/PROJECT_DECISIONS.md", max_lines=150, month=Path(dec_arch_rel).parent.name)
            self.assertTrue(second["archived"])
            self.assertLessEqual(second["lines_after"], 150)
            dec_hot_2 = (root / "docs" / "PROJECT_DECISIONS.md").read_text(encoding="utf-8")
            self.assertEqual(dec_hot_2.count(POINTER_MARKER), 1)
            dec_arch_2 = (root / dec_arch_rel).read_text(encoding="utf-8")
            self.assertIn("### Entry 001", dec_arch_2)
            self.assertIn("### Entry 020", dec_arch_2)
            self.assertIn("### Entry 059", dec_hot_2)

    def test_pending_decisions_parse_batch_resolve_and_all_recommended(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_temp_repo(root)
            pending_md = (
                f"# DECISIONS_PENDING\n\n{PIN_MARKER}\n\n"
                "### P01 | 是否开启快速核验\n"
                "- **问题**：是否默认启用 200ms 极速核验\n"
                "- **推荐**：默认启用 --fast\n"
                "- **不做后果**：每次接棒慢于 3 秒\n"
                "- **最晚时点**：Batch 1 收口前\n\n"
                "### P02 | 是否允许跨仓写入\n"
                "- **问题**：是否开放写其他目录\n"
                "- **推荐**：严格禁止\n"
                "- **不做后果**：污染平行项目\n"
                "- **最晚时点**：立即\n\n"
                "### P03 | 归档按月切分\n"
                "- 问题：冷归档目录粒度\n"
                "- 推荐：按 YYYY-MM 切分\n"
                "- 不做后果：单文件无限膨胀\n"
                "- 最晚时点：Batch 2 前\n"
            )
            (root / "docs" / "DECISIONS_PENDING.md").write_text(pending_md, encoding="utf-8")

            items = list_pending_decisions(root)
            self.assertEqual([it["id"] for it in items], ["P01", "P02", "P03"])
            self.assertEqual(items[0]["problem"], "是否默认启用 200ms 极速核验")
            self.assertEqual(items[0]["recommendation"], "默认启用 --fast")
            self.assertEqual(items[0]["consequence"], "每次接棒慢于 3 秒")
            self.assertEqual(items[0]["deadline"], "Batch 1 收口前")

            # Batch resolve P01 & P02
            res1 = resolve_decisions(root, {"P01": "采纳", "P02": "驳回（严格禁止）"}, note="Owner 批量拍板")
            self.assertEqual([r["id"] for r in res1["resolved"]], ["P01", "P02"])
            self.assertEqual(res1["remaining_count"], 1)
            self.assertEqual(res1["unknown_ids"], [])

            rem = list_pending_decisions(root)
            self.assertEqual([it["id"] for it in rem], ["P03"])
            dec_text = (root / "docs" / "PROJECT_DECISIONS.md").read_text(encoding="utf-8")
            self.assertIn("### 2026-12-01 | D01 | Base", dec_text)
            self.assertIn("| P01 | 是否开启快速核验", dec_text)
            self.assertIn("- **结论**：采纳", dec_text)
            self.assertIn("- **备注**：Owner 批量拍板", dec_text)
            self.assertIn("| P02 | 是否允许跨仓写入", dec_text)

            # Resolve remaining with --all-recommended
            res2 = resolve_decisions(root, {}, all_recommended=True)
            self.assertEqual([r["id"] for r in res2["resolved"]], ["P03"])
            self.assertEqual(res2["remaining_count"], 0)
            self.assertEqual(list_pending_decisions(root), [])
            dec_text2 = (root / "docs" / "PROJECT_DECISIONS.md").read_text(encoding="utf-8")
            self.assertIn("| P03 | 归档按月切分", dec_text2)
            self.assertIn("采纳推荐：按 YYYY-MM 切分", dec_text2)


class TestVerifyAndPlugins(unittest.TestCase):
    def test_fast_verify_readonly_and_handoff_staleness(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            head1 = _init_temp_repo(root)
            # Anchor handoff_head to head1 and commit it so head2 is ahead, then re-anchor to head2
            (root / "docs" / "PROJECT_CURRENT.md").write_text(
                f"# CURRENT\n\n- `handoff_head`: `{head1}`\n\n{PIN_MARKER}\n",
                encoding="utf-8",
            )
            _git(root, "add", "docs/PROJECT_CURRENT.md")
            _git(root, "commit", "-m", "docs: anchor handoff")
            head2 = _git(root, "rev-parse", "HEAD")

            # Anchored to head1 while HEAD is head2 -> STALE (1 commit behind)
            stale_report = run_verify(root, mode="fast")
            self.assertLess(stale_report["elapsed_ms"], 200.0)
            self.assertTrue(stale_report["handoff_stale"])
            self.assertEqual(stale_report["handoff_behind"], 1)
            self.assertTrue(any("anchor handoff" in s for s in stale_report["handoff_summaries"]))
            hc = next(c for c in stale_report["checks"] if c["name"] == "handoff_freshness")
            self.assertEqual(hc["evidence_state"], "STALE")
            self.assertTrue(hc["exists"])
            self.assertTrue(hc["valid"])
            self.assertFalse(hc["business_success"])
            self.assertFalse(stale_report["business_success"])

            # Add one more commit -> 2 commits behind
            (root / "README.md").write_text("hello\n", encoding="utf-8")
            _git(root, "add", "README.md")
            _git(root, "commit", "-m", "feat: add readme")
            head3 = _git(root, "rev-parse", "HEAD")
            stale2 = run_verify(root, mode="fast")
            self.assertEqual(stale2["handoff_behind"], 2)
            self.assertNotEqual(head2, head3)

            # Update .loki/runtime/handoff_meta.json to head3 -> fresh OK & zero disk writes during verify
            meta_file = root / ".loki" / "runtime" / "handoff_meta.json"
            meta_file.parent.mkdir(parents=True, exist_ok=True)
            meta_file.write_text(json.dumps({"handoff_head": head3}), encoding="utf-8")
            files_before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".git" not in p.parts)
            fresh = run_verify(root, mode="fast")
            files_after = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".git" not in p.parts)
            self.assertEqual(files_before, files_after)
            self.assertFalse(fresh["handoff_stale"])
            self.assertTrue(fresh["exists"])
            self.assertTrue(fresh["valid"])
            self.assertTrue(fresh["business_success"])
            self.assertEqual(fresh["evidence_state"], "OK")
            self.assertLess(fresh["elapsed_ms"], 200.0)

    def test_plugins_concurrent_full_sandbox_vs_missing_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _init_temp_repo(root)
            plugin_code = (
                "import time\n"
                "def fast_ok(root, cfg):\n"
                "    return {'evidence_state': 'OK', 'detail': 'fast plugin ok'}\n"
                "def slow_a(root, cfg):\n"
                "    time.sleep(0.12)\n"
                "    return {'evidence_state': 'OK', 'detail': 'a done'}\n"
                "def slow_b(root, cfg):\n"
                "    time.sleep(0.12)\n"
                "    return {'evidence_state': 'OK', 'detail': 'b done'}\n"
                "def sandbox_blocked(root, cfg):\n"
                "    raise PermissionError('outside sandbox')\n"
                "def missing_artifact(root, cfg):\n"
                "    return {'evidence_state': 'MISSING_EVIDENCE', 'detail': 'no snapshot'}\n"
                "CHECKS = [\n"
                "    {'name': 'fast_ok', 'tier': 'fast', 'fn': fast_ok},\n"
                "    {'name': 'slow_a', 'tier': 'full', 'fn': slow_a},\n"
                "    {'name': 'slow_b', 'tier': 'full', 'fn': slow_b},\n"
                "    {'name': 'sandbox_blocked', 'tier': 'full', 'fn': sandbox_blocked},\n"
                "    {'name': 'missing_artifact', 'tier': 'full', 'fn': missing_artifact},\n"
                "]\n"
            )
            (root / ".loki" / "checks.py").write_text(plugin_code, encoding="utf-8")

            # 1. --fast runs only tier="fast" plugin and stays <200ms
            fast_res = run_verify(root, mode="fast")
            fast_names = [c["name"] for c in fast_res["checks"]]
            self.assertIn("fast_ok", fast_names)
            self.assertNotIn("slow_a", fast_names)
            self.assertLess(fast_res["elapsed_ms"], 200.0)
            self.assertEqual(fast_res["evidence_state"], "OK")

            # 2. --full runs all plugins concurrently & distinguishes SANDBOX_OUT_OF_SCOPE vs MISSING_EVIDENCE
            full_res = run_verify(root, mode="full", timeout_sec=3.0)
            by_name = {c["name"]: c for c in full_res["checks"]}
            self.assertLess(full_res["elapsed_ms"], 230.0)  # 2x 120ms concurrently should finish well below 230ms
            sb = by_name["sandbox_blocked"]
            self.assertEqual(sb["evidence_state"], "SANDBOX_OUT_OF_SCOPE")
            self.assertEqual(sb["exists"], "UNKNOWN")
            self.assertEqual(sb["valid"], "UNKNOWN")
            self.assertEqual(sb["business_success"], "UNKNOWN")

            ms_ev = by_name["missing_artifact"]
            self.assertEqual(ms_ev["evidence_state"], "MISSING_EVIDENCE")
            self.assertIs(ms_ev["exists"], False)
            self.assertIs(ms_ev["valid"], False)
            self.assertIs(ms_ev["business_success"], False)
            self.assertIs(full_res["exists"], False)

            # 3. Only SANDBOX_OUT_OF_SCOPE (no MISSING_EVIDENCE) -> overall exists is "UNKNOWN"
            (root / ".loki" / "checks.py").write_text(
                "def get_checks(root, cfg):\n"
                "    def blocked(r, c):\n"
                "        raise PermissionError('blocked')\n"
                "    return [{'name': 'blocked', 'tier': 'full', 'fn': blocked}]\n",
                encoding="utf-8",
            )
            sb_only = run_verify(root, mode="full")
            self.assertEqual(sb_only["evidence_state"], "SANDBOX_OUT_OF_SCOPE")
            self.assertEqual(sb_only["exists"], "UNKNOWN")
            self.assertEqual(sb_only["valid"], "UNKNOWN")
            self.assertEqual(sb_only["business_success"], "UNKNOWN")

            # 4. Timeout protection in full mode
            (root / ".loki" / "checks.py").write_text(
                "import time\n"
                "def hang(root, cfg):\n"
                "    time.sleep(0.5)\n"
                "    return True\n"
                "CHECKS = [{'name': 'hang', 'tier': 'full', 'fn': hang}]\n",
                encoding="utf-8",
            )
            t0 = time.perf_counter()
            to_res = run_verify(root, mode="full", timeout_sec=0.12)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.35)
            hang_c = next(c for c in to_res["checks"] if c["name"] == "hang")
            self.assertEqual(hang_c["evidence_state"], "FAILED")
            self.assertIs(hang_c["business_success"], False)

    def test_self_bootstrap_and_plugin_api_helpers(self) -> None:
        repo = find_repo_root(Path(__file__).resolve().parent)
        cfg = load_config(repo)
        self.assertEqual(cfg["project_name"], "loki")
        self.assertIn("SANDBOX_OUT_OF_SCOPE", EVIDENCE_STATES)
        perm = normalize_check_result("x", "fast", PermissionError("nope"), 1.23)
        self.assertIsInstance(perm, CheckResult)
        self.assertEqual(perm.evidence_state, "SANDBOX_OUT_OF_SCOPE")
        self.assertEqual(perm.exists, "UNKNOWN")
        rep = run_verify(repo, mode="fast")
        self.assertEqual(rep["evidence_state"], "OK")
        self.assertLess(rep["elapsed_ms"], 200.0)


if __name__ == "__main__":
    unittest.main()
