"""Offline unit tests for Loki v0.1.2: dual line/byte thresholds and section-scoped hot archiving.

Directly motivated by real-world scenarios where a short ledger (~94 lines) can still
bloat past ~40 KB of UTF-8 text and a research summary section can grow beyond safe context budgets.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from loki.cli import main as cli_main
from loki.memory import PIN_MARKER, POINTER_MARKER, archive_all, archive_ledger
from loki.verify import run_verify


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(root: Path, extra_cfg: dict | None = None) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@loki.local")
    _git(root, "config", "user.name", "Loki Tester")
    cfg = {
        "schema_version": 1,
        "project_name": "complex_ref_test",
        "default_branch": "main",
        "archive_dir": "docs/archive",
        "archive_order": "oldest_first",
        "hot_ledger_max_lines": 150,
        "hot_ledger_max_bytes": 20480,
        "hot_ledger_sections": {},
        "ledgers": {
            "collaboration": "docs/PROJECT_COLLABORATION.md",
            "current": "docs/PROJECT_CURRENT.md",
            "decisions": "docs/PROJECT_DECISIONS.md",
            "research": "docs/PROJECT_RESEARCH.md",
            "pending_decisions": "docs/DECISIONS_PENDING.md",
        },
    }
    if extra_cfg:
        cfg.update(extra_cfg)
    (root / ".loki").mkdir(parents=True, exist_ok=True)
    (root / ".loki" / "project.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "PROJECT_COLLABORATION.md").write_text(f"# Collab\n{PIN_MARKER}\n- ok\n", encoding="utf-8")
    (root / "docs" / "PROJECT_CURRENT.md").write_text(f"# Current\n- `handoff_head`: `BOOTSTRAP`\n{PIN_MARKER}\n- ok\n", encoding="utf-8")
    (root / "docs" / "PROJECT_DECISIONS.md").write_text(f"# Decisions\n{PIN_MARKER}\n- ok\n", encoding="utf-8")
    (root / "docs" / "PROJECT_RESEARCH.md").write_text(f"# Research\n{PIN_MARKER}\n- ok\n", encoding="utf-8")
    (root / "docs" / "DECISIONS_PENDING.md").write_text(f"# Pending\n{PIN_MARKER}\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "init")


class TestV012DualBudgetAndSectionScope(unittest.TestCase):
    def test_few_lines_huge_bytes_caught_by_verify_and_archived(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root)

            # 12 entries (~26 lines total, well below 150 lines) but > 24 KB UTF-8 bytes
            blocks = [f"### 2026-12-{i:02d} 阶段记录\n" + ("详细实证与反例汇总内容。" * 65) for i in range(1, 13)]
            cur_text = f"# Current\n- `handoff_head`: `BOOTSTRAP`\n{PIN_MARKER}\n\n" + "\n\n".join(blocks) + "\n"
            cur_path = root / "docs" / "PROJECT_CURRENT.md"
            cur_path.write_text(cur_text, encoding="utf-8")
            self.assertLessEqual(len(cur_text.splitlines()), 150)
            self.assertGreater(len(cur_text.encode("utf-8")), 20480)

            # 1) verify --fast MUST flag hot_ledgers FAILED despite <= 150 lines
            v_before = run_verify(root, mode="fast")
            by_name = {c["name"]: c for c in v_before["checks"]}
            self.assertEqual(by_name["hot_ledgers"]["evidence_state"], "FAILED")
            self.assertIn("KB", by_name["hot_ledgers"]["detail"])

            # 2) dry-run previews without modifying file
            dry = archive_all(root, dry_run=True)
            self.assertEqual(dry["archived_count"], 1)
            self.assertEqual(cur_path.read_text(encoding="utf-8"), cur_text)

            # 3) real archive trims under 20 KB, preserves pin, appends oldest blocks to cold archive
            real = archive_all(root, dry_run=False)
            self.assertEqual(real["archived_count"], 1)
            cur_res = next(r for r in real["results"] if r["path"] == "docs/PROJECT_CURRENT.md")
            self.assertTrue(cur_res["archived"])
            self.assertGreater(cur_res["bytes_before"], 20480)
            self.assertLessEqual(cur_res["bytes_after"], 20480)
            self.assertGreater(cur_res["moved_blocks"], 0)
            arch_file = root / cur_res["archive_file"]
            self.assertTrue(arch_file.is_file())
            self.assertIn("2026-12-01 阶段记录", arch_file.read_text(encoding="utf-8"))
            new_hot = cur_path.read_text(encoding="utf-8")
            self.assertIn(PIN_MARKER, new_hot)
            self.assertIn(POINTER_MARKER, new_hot)
            self.assertIn("2026-12-12 阶段记录", new_hot)

            # 4) verify --fast turns OK after archiving
            v_after = run_verify(root, mode="fast")
            by_name_after = {c["name"]: c for c in v_after["checks"]}
            self.assertEqual(by_name_after["hot_ledgers"]["evidence_state"], "OK")

    def test_section_scoped_hot_summary_preserves_downstream_reference_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root, extra_cfg={
                "archive_order": "newest_first",
                "hot_ledger_max_bytes": 10240,
                "hot_ledger_sections": {"research": "## 接棒摘要"},
            })
            res_path = root / "docs" / "PROJECT_RESEARCH.md"
            huge_ref_table = "## 结论变更（新记录放在前面）\n\n" + "\n".join(
                f"| 2026-12-28 | K{i:02d} | 历史参考记录保留不可改动 {'详情' * 80} |" for i in range(1, 35)
            ) + "\n"
            self.assertGreater(len(huge_ref_table.encode("utf-8")), 15000)

            # Case A: Small "## 接棒摘要" + huge downstream table -> verify OK, archive no-op
            res_path.write_text(
                f"# 研究台账\n\n> 索引栏\n\n## 接棒摘要\n\n**2026-12-29 最新条** 简短有效。\n\n{huge_ref_table}",
                encoding="utf-8",
            )
            v_ok = run_verify(root, mode="fast")
            self.assertEqual({c["name"]: c for c in v_ok["checks"]}["hot_ledgers"]["evidence_state"], "OK")
            self.assertEqual(archive_all(root)["archived_count"], 0)

            # Case B: Bloated "## 接棒摘要" (>10KB, newest-on-top) -> trims ONLY "## 接棒摘要"
            summary_items = [f"**2026-12-{29 - i:02d} · 专题 {i:02d}** " + ("接棒摘要正文内容。" * 60) for i in range(10)]
            res_path.write_text(
                "# 研究台账\n\n> 顶部索引栏必须完整保留\n\n## 接棒摘要\n\n"
                + "\n\n".join(summary_items)
                + "\n\n"
                + huge_ref_table,
                encoding="utf-8",
            )
            v_fail = run_verify(root, mode="fast")
            self.assertEqual({c["name"]: c for c in v_fail["checks"]}["hot_ledgers"]["evidence_state"], "FAILED")

            arch = archive_all(root, dry_run=False)
            self.assertEqual(arch["archived_count"], 1)
            r_res = next(r for r in arch["results"] if r["path"] == "docs/PROJECT_RESEARCH.md")
            self.assertEqual(r_res["section"], "## 接棒摘要")
            self.assertLessEqual(r_res["bytes_after"], 10240)

            updated = res_path.read_text(encoding="utf-8")
            self.assertIn("> 顶部索引栏必须完整保留", updated)
            self.assertIn("## 接棒摘要", updated)
            self.assertIn("**2026-12-29 · 专题 00**", updated)
            self.assertIn(huge_ref_table, updated)

            arch_text = (root / r_res["archive_file"]).read_text(encoding="utf-8")
            self.assertIn("**2026-12-20 · 专题 09**", arch_text)
            self.assertNotIn("结论变更", arch_text)

            v_pass = run_verify(root, mode="fast")
            self.assertEqual({c["name"]: c for c in v_pass["checks"]}["hot_ledgers"]["evidence_state"], "OK")

    def test_cli_max_bytes_override_and_missing_section_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_repo(root, extra_cfg={"hot_ledger_sections": {"research": "## 不存在的区块"}})
            res_path = root / "docs" / "PROJECT_RESEARCH.md"
            orig = res_path.read_text(encoding="utf-8")
            out = archive_ledger(root, "docs/PROJECT_RESEARCH.md", max_bytes=10, section_heading="## 不存在的区块")
            self.assertFalse(out["archived"])
            self.assertEqual(res_path.read_text(encoding="utf-8"), orig)

            # CLI --max-bytes=0 disables byte cap without error
            rc = cli_main(["--root", str(root), "archive", "--dry-run", "--max-bytes", "0"])
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
