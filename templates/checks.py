"""Project-specific 20% read-only checks plugin starter template for Loki.

Usage:
  1. Copy this file to `<repo>/.loki/checks.py`.
  2. Set `"checks_module": ".loki/checks.py"` in `<repo>/.loki/project.json`.
  3. Run `loki verify --fast` (fast checks only) or `loki verify --full` (all checks).

Plugin discipline (strictly read-only):
  - Zero disk writes, zero external network calls, zero plaintext secret reads.
  - Never guess readiness when local ignored artifacts or restricted paths are absent:
    use `MISSING_EVIDENCE` (missing local evidence) or `SANDBOX_OUT_OF_SCOPE` (UNKNOWN).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from loki.plugin_api import CheckResult


def check_project_readme(root: Path, cfg: dict[str, Any]) -> CheckResult:
    """Fast-tier example: verify basic repository entry documentation exists."""
    readme = root / "README.md"
    if not readme.is_file():
        return CheckResult(
            name="project_readme",
            tier="fast",
            exists=False,
            valid=False,
            business_success=False,
            evidence_state="MISSING_EVIDENCE",
            detail="README.md not found at repository root",
        )
    has_content = bool(readme.read_text(encoding="utf-8", errors="replace").strip())
    return CheckResult(
        name="project_readme",
        tier="fast",
        exists=True,
        valid=has_content,
        business_success=has_content,
        evidence_state="OK" if has_content else "FAILED",
        detail="README.md present and non-empty" if has_content else "README.md is empty",
    )


def check_local_artifact(root: Path, cfg: dict[str, Any]) -> CheckResult:
    """Full-tier example: verify an optional git-ignored runtime artifact without guessing."""
    artifact = root / ".loki" / "runtime" / "last_report.json"
    if not artifact.is_file():
        return CheckResult(
            name="local_artifact",
            tier="full",
            exists=False,
            valid=False,
            business_success=False,
            evidence_state="MISSING_EVIDENCE",
            detail=f"{artifact.relative_to(root).as_posix()} absent (unverified local state)",
        )
    try:
        payload = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return CheckResult(
            name="local_artifact",
            tier="full",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail=f"invalid json: {exc}",
        )
    ok = isinstance(payload, dict) and bool(payload.get("ok"))
    return CheckResult(
        name="local_artifact",
        tier="full",
        exists=True,
        valid=isinstance(payload, dict),
        business_success=ok,
        evidence_state="OK" if ok else "FAILED",
        detail="local report verified" if ok else "local report reports ok=false",
    )


def get_checks(root: Path, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Return read-only check descriptors consumed by `loki verify`."""
    return [
        {"name": "project_readme", "tier": "fast", "fn": check_project_readme},
        {"name": "local_artifact", "tier": "full", "fn": check_local_artifact},
    ]
