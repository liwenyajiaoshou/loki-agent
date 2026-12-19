"""Read-only 20% plugin reference for complex projects (`complex_ref`).

Demonstrates:
  - `fast` tier: rule/governance baseline verification (`OK` / `MISSING_EVIDENCE` / `FAILED`).
  - `full` tier: git-ignored local runtime evidence check (`MISSING_EVIDENCE` when absent;
    `OK` when valid & sealed) and restricted/external source check (`SANDBOX_OUT_OF_SCOPE`
    with `UNKNOWN` three-layer status when unreachable in sandbox — never guesses ready).

Strictly read-only: zero disk writes, zero network calls, zero plaintext secret reads.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from loki.plugin_api import CheckResult


def check_rule_files_baseline(root: Path, cfg: dict[str, Any]) -> CheckResult:
    """Fast tier: verify core rule/config files exist and are non-empty."""
    env_files = os.environ.get("COMPLEX_REF_RULE_FILES", "").strip()
    required = (
        [p.strip() for p in env_files.split(",") if p.strip()]
        if env_files
        else ["README.md", ".loki/project.json", cfg["ledgers"]["collaboration"]]
    )
    missing = [rel for rel in required if not (root / rel).is_file()]
    if missing:
        return CheckResult(
            name="rule_files_baseline",
            tier="fast",
            exists=False,
            valid=False,
            business_success=False,
            evidence_state="MISSING_EVIDENCE",
            detail=f"missing rule baseline file(s): {', '.join(missing)}",
        )

    empty = [rel for rel in required if not (root / rel).read_text(encoding="utf-8", errors="replace").strip()]
    if empty:
        return CheckResult(
            name="rule_files_baseline",
            tier="fast",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail=f"empty rule baseline file(s): {', '.join(empty)}",
        )

    cfg_path = root / ".loki" / "project.json"
    try:
        parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return CheckResult(
            name="rule_files_baseline",
            tier="fast",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail=f"invalid .loki/project.json: {exc}",
        )
    if not isinstance(parsed, dict) or not parsed.get("checks_module"):
        return CheckResult(
            name="rule_files_baseline",
            tier="fast",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail=".loki/project.json missing checks_module binding",
        )
    return CheckResult(
        name="rule_files_baseline",
        tier="fast",
        exists=True,
        valid=True,
        business_success=True,
        evidence_state="OK",
        detail=f"{len(required)}/{len(required)} rule baseline files verified",
    )


def check_local_runtime_evidence(root: Path, cfg: dict[str, Any]) -> CheckResult:
    """Full tier: inspect git-ignored local runtime snapshot without guessing readiness."""
    raw_dir = os.environ.get("COMPLEX_REF_RUNTIME_DIR", "").strip()
    runtime_dir = (root / raw_dir) if raw_dir and not Path(raw_dir).is_absolute() else (Path(raw_dir) if raw_dir else root / ".local_state")
    evidence_file = runtime_dir / "daily_evidence.json"

    if not evidence_file.exists():
        return CheckResult(
            name="local_runtime_evidence",
            tier="full",
            exists=False,
            valid=False,
            business_success=False,
            evidence_state="MISSING_EVIDENCE",
            detail=f"local ignored runtime evidence absent: {evidence_file.name} (never guess ready)",
        )
    try:
        payload = json.loads(evidence_file.read_text(encoding="utf-8"))
    except PermissionError as exc:
        return CheckResult(
            name="local_runtime_evidence",
            tier="full",
            exists="UNKNOWN",
            valid="UNKNOWN",
            business_success="UNKNOWN",
            evidence_state="SANDBOX_OUT_OF_SCOPE",
            detail=f"permission denied reading runtime evidence: {exc}",
        )
    except (OSError, json.JSONDecodeError) as exc:
        return CheckResult(
            name="local_runtime_evidence",
            tier="full",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail=f"corrupt runtime evidence json: {exc}",
        )

    if not isinstance(payload, dict) or "trade_date" not in payload or "sealed" not in payload:
        return CheckResult(
            name="local_runtime_evidence",
            tier="full",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail="runtime evidence missing required fields (trade_date, sealed)",
        )
    if not bool(payload.get("sealed")):
        return CheckResult(
            name="local_runtime_evidence",
            tier="full",
            exists=True,
            valid=True,
            business_success=False,
            evidence_state="FAILED",
            detail=f"runtime evidence for {payload['trade_date']} is not sealed",
        )
    return CheckResult(
        name="local_runtime_evidence",
        tier="full",
        exists=True,
        valid=True,
        business_success=True,
        evidence_state="OK",
        detail=f"local runtime evidence sealed for {payload['trade_date']}",
    )


def check_external_restricted_source(root: Path, cfg: dict[str, Any]) -> CheckResult:
    """Full tier: report SANDBOX_OUT_OF_SCOPE (UNKNOWN) when external/restricted source is unreachable."""
    raw_dir = os.environ.get("COMPLEX_REF_RESTRICTED_DIR", "").strip()
    if not raw_dir:
        return CheckResult(
            name="external_restricted_source",
            tier="full",
            exists="UNKNOWN",
            valid="UNKNOWN",
            business_success="UNKNOWN",
            evidence_state="SANDBOX_OUT_OF_SCOPE",
            detail="external/restricted source unmounted in offline sandbox; reported as UNKNOWN",
        )

    target = Path(raw_dir)
    resolved = target.resolve() if target.is_absolute() else (root / target).resolve()
    if not resolved.is_relative_to(root.resolve()) and os.environ.get("COMPLEX_REF_ALLOW_EXTERNAL") != "1":
        return CheckResult(
            name="external_restricted_source",
            tier="full",
            exists="UNKNOWN",
            valid="UNKNOWN",
            business_success="UNKNOWN",
            evidence_state="SANDBOX_OUT_OF_SCOPE",
            detail=f"path outside repository sandbox ({raw_dir}); reported as UNKNOWN",
        )

    probe = resolved / "feed_health.json" if resolved.is_dir() else resolved
    try:
        if not probe.exists():
            return CheckResult(
                name="external_restricted_source",
                tier="full",
                exists=False,
                valid=False,
                business_success=False,
                evidence_state="MISSING_EVIDENCE",
                detail=f"feed health fixture absent: {probe.name}",
            )
        payload = json.loads(probe.read_text(encoding="utf-8"))
    except PermissionError as exc:
        return CheckResult(
            name="external_restricted_source",
            tier="full",
            exists="UNKNOWN",
            valid="UNKNOWN",
            business_success="UNKNOWN",
            evidence_state="SANDBOX_OUT_OF_SCOPE",
            detail=f"restricted source unreadable in sandbox: {exc}",
        )
    except (OSError, json.JSONDecodeError) as exc:
        return CheckResult(
            name="external_restricted_source",
            tier="full",
            exists=True,
            valid=False,
            business_success=False,
            evidence_state="FAILED",
            detail=f"invalid feed health json: {exc}",
        )

    healthy = isinstance(payload, dict) and bool(payload.get("healthy"))
    return CheckResult(
        name="external_restricted_source",
        tier="full",
        exists=True,
        valid=isinstance(payload, dict),
        business_success=healthy,
        evidence_state="OK" if healthy else "FAILED",
        detail="feed health fixture verified" if healthy else "feed health reports unhealthy",
    )


def get_checks(root: Path, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Return read-only checks for `complex_ref`."""
    return [
        {"name": "rule_files_baseline", "tier": "fast", "fn": check_rule_files_baseline},
        {"name": "local_runtime_evidence", "tier": "full", "fn": check_local_runtime_evidence},
        {"name": "external_restricted_source", "tier": "full", "fn": check_external_restricted_source},
    ]
