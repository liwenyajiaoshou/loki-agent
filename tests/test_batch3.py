"""Offline end-to-end tests for Loki Batch 3 (templates, complex_ref, install.sh, Skill, guardrails)."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_LOKI = REPO_ROOT / "bin" / "loki"
INSTALL_SH = REPO_ROOT / "install.sh"
TEMPLATES_DIR = REPO_ROOT / "templates"
EXAMPLE_DIR = REPO_ROOT / "examples" / "complex_ref"
SKILL_FILE = REPO_ROOT / "skills" / "loki-controller" / "SKILL.md"


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True, check=check)


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(root), *args], check=check)


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Loki Tester")
    _git(root, "config", "user.email", "tester@loki.local")


class TestInitFromTemplates(unittest.TestCase):
    def test_loki_init_uses_templates_and_passes_status_and_fast_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj_dir = Path(td) / "alpha_app"
            proj_dir.mkdir()
            _init_git_repo(proj_dir)
            (proj_dir / "README.md").write_text("# Alpha App\n", encoding="utf-8")
            (proj_dir / ".gitignore").write_text(".loki/write_lock.json\n.loki/worktrees/\n.loki/runtime/\n", encoding="utf-8")

            init_proc = _run([str(BIN_LOKI), "init", "--json"], cwd=proj_dir)
            init_data = json.loads(init_proc.stdout)
            self.assertEqual(init_data["project_name"], "alpha_app")
            self.assertEqual(len(init_data["created"]), 7)
            self.assertEqual(init_data["skipped"], [".gitignore"])
            self.assertIn("AGENTS.md", init_data["created"])

            # Verify project.json auto-filled project_name and display_name from template
            cfg = json.loads((proj_dir / ".loki" / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["project_name"], "alpha_app")
            self.assertEqual(cfg["display_name"], "alpha_app")

            # Verify every generated ledger matches templates/
            for doc_name in (
                "PROJECT_COLLABORATION.md",
                "PROJECT_CURRENT.md",
                "PROJECT_DECISIONS.md",
                "PROJECT_RESEARCH.md",
                "DECISIONS_PENDING.md",
            ):
                self.assertEqual(
                    (proj_dir / "docs" / doc_name).read_text(encoding="utf-8"),
                    (TEMPLATES_DIR / doc_name).read_text(encoding="utf-8"),
                )

            # Template line-budget check for PROJECT_COLLABORATION.md (<= 45 lines)
            collab_lines = (TEMPLATES_DIR / "PROJECT_COLLABORATION.md").read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(collab_lines), 45)

            # Idempotent re-init skips all 8 files
            reinit = json.loads(_run([str(BIN_LOKI), "init", "--json"], cwd=proj_dir).stdout)
            self.assertEqual(reinit["created"], [])
            self.assertEqual(reinit["updated"], [])
            self.assertEqual(len(reinit["skipped"]), 8)

            _git(proj_dir, "add", ".")
            _git(proj_dir, "commit", "-m", "chore: bootstrap loki")

            # Status and verify --fast must be green immediately after init
            st = json.loads(_run([str(BIN_LOKI), "status", "--json"], cwd=proj_dir).stdout)
            self.assertEqual(st["project"], "alpha_app")
            self.assertEqual(st["pending_decisions"]["count"], 0)
            self.assertEqual(st["verify"]["evidence_state"], "OK")
            self.assertTrue(st["verify"]["business_success"])

            vf = json.loads(_run([str(BIN_LOKI), "verify", "--fast", "--json"], cwd=proj_dir).stdout)
            self.assertEqual(vf["evidence_state"], "OK")
            self.assertIs(vf["exists"], True)
            self.assertIs(vf["valid"], True)
            self.assertIs(vf["business_success"], True)

            # Starter templates/checks.py works cleanly as a 20% plugin
            shutil.copy2(TEMPLATES_DIR / "checks.py", proj_dir / ".loki" / "checks.py")
            cfg["checks_module"] = ".loki/checks.py"
            (proj_dir / ".loki" / "project.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

            vf_plugin = json.loads(_run([str(BIN_LOKI), "verify", "--fast", "--json"], cwd=proj_dir).stdout)
            self.assertEqual(vf_plugin["evidence_state"], "OK")
            by_name = {c["name"]: c for c in vf_plugin["checks"]}
            self.assertEqual(by_name["project_readme"]["evidence_state"], "OK")

            vfull_proc = _run([str(BIN_LOKI), "verify", "--full", "--json"], cwd=proj_dir, check=False)
            self.assertEqual(vfull_proc.returncode, 1)
            vfull = json.loads(vfull_proc.stdout)
            by_name_full = {c["name"]: c for c in vfull["checks"]}
            self.assertEqual(by_name_full["local_artifact"]["evidence_state"], "MISSING_EVIDENCE")


class TestComplexRefExample(unittest.TestCase):
    def test_complex_ref_fast_and_full_three_layer_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "complex_ref"
            shutil.copytree(EXAMPLE_DIR, work)
            _init_git_repo(work)
            (work / ".gitignore").write_text(
                ".loki/write_lock.json\n.loki/worktrees/\n.loki/runtime/\n.local_state/\n",
                encoding="utf-8",
            )

            # Initialize standard 5 docs + AGENTS.md while preserving example's .loki/project.json and .gitignore
            init_data = json.loads(_run([str(BIN_LOKI), "init", "--name", "complex_ref", "--json"], cwd=work).stdout)
            self.assertIn(".loki/project.json", init_data["skipped"])
            self.assertIn(".gitignore", init_data["skipped"])
            self.assertEqual(len(init_data["created"]), 6)

            _git(work, "add", ".")
            _git(work, "commit", "-m", "chore: setup complex_ref example")

            clean_env = {k: v for k, v in os.environ.items() if not k.startswith("COMPLEX_REF_")}

            # 1. --fast: built-in + fast rule_files_baseline -> OK
            fast_proc = _run([str(BIN_LOKI), "verify", "--fast", "--json"], cwd=work, env=clean_env)
            fast = json.loads(fast_proc.stdout)
            self.assertEqual(fast["evidence_state"], "OK")
            self.assertIs(fast["exists"], True)
            self.assertIs(fast["valid"], True)
            self.assertIs(fast["business_success"], True)
            fast_checks = {c["name"]: c for c in fast["checks"]}
            self.assertEqual(fast_checks["rule_files_baseline"]["tier"], "fast")
            self.assertEqual(fast_checks["rule_files_baseline"]["evidence_state"], "OK")

            # 2. --full without local runtime data: simultaneously covers OK + MISSING_EVIDENCE + SANDBOX_OUT_OF_SCOPE
            full_proc = _run([str(BIN_LOKI), "verify", "--full", "--json"], cwd=work, env=clean_env, check=False)
            self.assertEqual(full_proc.returncode, 1)
            full = json.loads(full_proc.stdout)
            checks = {c["name"]: c for c in full["checks"]}

            rule_c = checks["rule_files_baseline"]
            self.assertEqual((rule_c["exists"], rule_c["valid"], rule_c["business_success"], rule_c["evidence_state"]), (True, True, True, "OK"))

            local_c = checks["local_runtime_evidence"]
            self.assertEqual((local_c["exists"], local_c["valid"], local_c["business_success"], local_c["evidence_state"]), (False, False, False, "MISSING_EVIDENCE"))

            ext_c = checks["external_restricted_source"]
            self.assertEqual((ext_c["exists"], ext_c["valid"], ext_c["business_success"], ext_c["evidence_state"]), ("UNKNOWN", "UNKNOWN", "UNKNOWN", "SANDBOX_OUT_OF_SCOPE"))

            # Aggregate 3-layer state reflects MISSING_EVIDENCE over SANDBOX_OUT_OF_SCOPE
            self.assertEqual(full["evidence_state"], "MISSING_EVIDENCE")
            self.assertIs(full["exists"], False)
            self.assertIs(full["valid"], False)
            self.assertIs(full["business_success"], False)

            # 3. Populate local ignored runtime evidence -> local flips to OK, overall becomes SANDBOX_OUT_OF_SCOPE (UNKNOWN)
            (work / ".local_state").mkdir()
            (work / ".local_state" / "daily_evidence.json").write_text(
                json.dumps({"trade_date": "20261215", "sealed": True}, indent=2) + "\n",
                encoding="utf-8",
            )
            env_outside = {**clean_env, "COMPLEX_REF_RESTRICTED_DIR": "/etc"}
            full2_proc = _run([str(BIN_LOKI), "verify", "--full", "--json"], cwd=work, env=env_outside)
            full2 = json.loads(full2_proc.stdout)
            checks2 = {c["name"]: c for c in full2["checks"]}
            self.assertEqual(checks2["local_runtime_evidence"]["evidence_state"], "OK")
            self.assertEqual(checks2["external_restricted_source"]["evidence_state"], "SANDBOX_OUT_OF_SCOPE")
            self.assertEqual(full2["evidence_state"], "SANDBOX_OUT_OF_SCOPE")
            self.assertEqual((full2["exists"], full2["valid"], full2["business_success"]), ("UNKNOWN", "UNKNOWN", "UNKNOWN"))


class TestInstallScript(unittest.TestCase):
    def test_dry_run_install_invoke_from_other_repo_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            prefix = base / "tmp_bin"
            skill_dir = base / "tmp_skills"

            # 1. --dry-run writes nothing to disk
            dry = _run([str(INSTALL_SH), "--prefix", str(prefix), "--skill-dir", str(skill_dir), "--dry-run"])
            self.assertIn("[DRY-RUN]", dry.stdout)
            self.assertFalse(prefix.exists())
            self.assertFalse(skill_dir.exists())

            # 2. Real install into temp directories
            inst = _run([str(INSTALL_SH), "--prefix", str(prefix), "--skill-dir", str(skill_dir)])
            self.assertIn("[OK] CLI linked", inst.stdout)
            self.assertIn("[OK] Skill linked", inst.stdout)

            loki_bin = prefix / "loki"
            skill_link = skill_dir / "loki-controller"
            self.assertTrue(loki_bin.is_symlink())
            self.assertEqual(loki_bin.resolve(), BIN_LOKI.resolve())
            self.assertTrue(skill_link.is_symlink())
            self.assertEqual(skill_link.resolve(), SKILL_FILE.parent.resolve())
            self.assertTrue((skill_link / "SKILL.md").is_file())

            # Idempotent re-install succeeds cleanly
            reinst = _run([str(INSTALL_SH), "--prefix", str(prefix), "--skill-dir", str(skill_dir)])
            self.assertIn("[SKIP] CLI already linked", reinst.stdout)
            self.assertIn("[SKIP] Skill already linked", reinst.stdout)

            # 3. Invoke installed symlink from another temporary Git project
            other_repo = base / "external_proj"
            other_repo.mkdir()
            _init_git_repo(other_repo)
            _run([str(loki_bin), "init"], cwd=other_repo)
            _git(other_repo, "add", ".")
            _git(other_repo, "commit", "-m", "chore: init external_proj")

            st_proc = _run([str(loki_bin), "status", "--json"], cwd=other_repo)
            st = json.loads(st_proc.stdout)
            self.assertEqual(st["project"], "external_proj")
            self.assertEqual(st["verify"]["evidence_state"], "OK")

            vf_proc = _run([str(loki_bin), "verify", "--fast", "--json"], cwd=other_repo)
            vf = json.loads(vf_proc.stdout)
            self.assertEqual(vf["evidence_state"], "OK")
            self.assertIs(vf["business_success"], True)

            # 4. Non-destructive check: refuse to overwrite an existing regular file
            conflict_bin = base / "conflict_bin"
            conflict_bin.mkdir()
            foreign = conflict_bin / "loki"
            foreign.write_text("#!/bin/sh\necho foreign\n", encoding="utf-8")
            bad = _run([str(INSTALL_SH), "--prefix", str(conflict_bin), "--skill-dir", str(base / "s2")], check=False)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("refusing to overwrite", bad.stderr)
            self.assertEqual(foreign.read_text(encoding="utf-8"), "#!/bin/sh\necho foreign\n")

            # 5. Clean uninstall and idempotent re-uninstall
            un = _run([str(INSTALL_SH), "--prefix", str(prefix), "--skill-dir", str(skill_dir), "--uninstall"])
            self.assertIn("[OK] CLI removed", un.stdout)
            self.assertIn("[OK] Skill removed", un.stdout)
            self.assertFalse(loki_bin.exists())
            self.assertFalse(loki_bin.is_symlink())
            self.assertFalse(skill_link.exists())
            self.assertFalse(skill_link.is_symlink())

            reun = _run([str(INSTALL_SH), "--prefix", str(prefix), "--skill-dir", str(skill_dir), "--uninstall"])
            self.assertIn("[SKIP] CLI not installed", reun.stdout)
            self.assertIn("[SKIP] Skill not installed", reun.stdout)


class TestSkillStructure(unittest.TestCase):
    def test_loki_controller_skill_frontmatter_and_three_keywords(self) -> None:
        text = SKILL_FILE.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        parts = text.split("---\n", 2)
        self.assertEqual(len(parts), 3, "SKILL.md must contain YAML frontmatter delimited by ---")
        frontmatter, body = parts[1], parts[2]

        self.assertIn("name: loki-controller", frontmatter)
        self.assertIn("description:", frontmatter)
        for keyword in ("主控交接", "顾问接棒", "顾问记录", "同步主控"):
            self.assertIn(keyword, frontmatter)
            self.assertIn(keyword, body)

        # Verify advisor recording receipt markers
        for marker in ("[已记录]", "[未记录]"):
            self.assertIn(marker, body)

        # Verify bidirectional 主控交接 SOP (new thread vs active controller)
        for token in ("新线程", "在任主控", "loki status", "loki verify --fast", "loki archive", "handoff_head", "git status -s"):
            self.assertIn(token, body)

        # Verify 顾问接棒 & 同步主控 workflows
        for token in ("loki fail", "PROJECT_RESEARCH.md", "loki decide", "PROJECT_DECISIONS.md", "loki weave", "loki prune"):
            self.assertIn(token, body)

        # Verify ConversationService auto-dispatch & single-line fallback documentation
        for token in ("ConversationService", "ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "零换行单行"):
            self.assertIn(token, body)


class TestKernelBudgetAndStdlibOnly(unittest.TestCase):
    def test_kernel_line_budget_and_pure_stdlib_imports(self) -> None:
        kernel_files = sorted((REPO_ROOT / "loki").glob("*.py"))
        self.assertGreater(len(kernel_files), 0)

        total_lines = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in kernel_files)
        self.assertLessEqual(total_lines, 900, f"loki/*.py exceeded 900-line budget: {total_lines}")

        stdlib = set(sys.stdlib_module_names)
        checked_files = [*kernel_files, BIN_LOKI, TEMPLATES_DIR / "checks.py", EXAMPLE_DIR / ".loki" / "checks.py"]
        for py_file in checked_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(top, stdlib | {"loki"}, f"Non-stdlib import {top!r} in {py_file}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        top = node.module.split(".")[0]
                        self.assertIn(top, stdlib | {"loki"}, f"Non-stdlib import {top!r} in {py_file}")


if __name__ == "__main__":
    unittest.main()
