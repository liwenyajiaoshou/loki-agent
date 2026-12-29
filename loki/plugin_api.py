"""Config loader and read-only check plugin protocol for Loki."""

from __future__ import annotations
import copy, importlib.util, json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

EVIDENCE_STATES = ("OK", "MISSING_EVIDENCE", "SANDBOX_OUT_OF_SCOPE", "STALE", "FAILED")
STATE_DEFAULTS: dict[str, tuple[Any, Any, Any]] = {
    "OK": (True, True, True), "MISSING_EVIDENCE": (False, False, False),
    "SANDBOX_OUT_OF_SCOPE": ("UNKNOWN", "UNKNOWN", "UNKNOWN"),
    "STALE": (True, True, False), "FAILED": (True, False, False),
}
DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1, "project_name": "", "display_name": "", "default_branch": "main",
    "docs_dir": "docs", "archive_dir": "docs/archive", "archive_order": "oldest_first", "hot_ledger_max_lines": 150, "hot_ledger_max_bytes": 20480, "hot_ledger_sections": {},
    "lock_ttl_minutes": 90, "fuse_max_rounds": 2,
    "default_test_cmd": "python3 -m unittest discover -s tests -p 'test_*.py'",
    "ledgers": {
        "collaboration": "docs/PROJECT_COLLABORATION.md", "current": "docs/PROJECT_CURRENT.md",
        "decisions": "docs/PROJECT_DECISIONS.md", "research": "docs/PROJECT_RESEARCH.md",
        "pending_decisions": "docs/DECISIONS_PENDING.md",
    },
    "checks_module": None,
    "dispatch": {"default_model": "default", "auto_conversation_service": True, "sandbox_guardrail": True},
}
@dataclass
class CheckResult:
    name: str
    tier: str
    exists: bool | str
    valid: bool | str
    business_success: bool | str
    evidence_state: str
    detail: str = ""
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "duration_ms": round(float(self.duration_ms), 2)}

def find_repo_root(start: str | Path | None = None) -> Path:
    cur = Path(start or Path.cwd()).resolve()
    return next((p for p in (cur, *cur.parents) if (p / ".loki" / "project.json").is_file() or (p / ".git").exists()), cur)

def load_config(root: Path) -> dict[str, Any]:
    root, cfg = Path(root).resolve(), copy.deepcopy(DEFAULT_CONFIG)
    cfg_file = root / ".loki" / "project.json"
    if cfg_file.is_file():
        for k, v in json.loads(cfg_file.read_text(encoding="utf-8")).items():
            cfg[k] = {**cfg[k], **v} if isinstance(v, dict) and isinstance(cfg.get(k), dict) else v
    cfg["project_name"] = cfg.get("project_name") or root.name
    return cfg

def load_plugin_checks(root: Path, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    root = Path(root).resolve()
    mod_path = (root / cfg["checks_module"]) if cfg.get("checks_module") else (root / ".loki" / "checks.py")
    if not mod_path.is_file():
        return []
    spec = importlib.util.spec_from_file_location(f"loki_checks_{abs(hash(str(mod_path)))}", mod_path)
    if not spec or not spec.loader:
        return []
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = mod.get_checks(root, cfg) if callable(getattr(mod, "get_checks", None)) else getattr(mod, "CHECKS", [])
    return [
        {"name": getattr(x, "__name__", "check"), "tier": "full", "fn": x} if callable(x)
        else {"name": str(x.get("name", "check")), "tier": str(x.get("tier", "full")), "fn": x["fn"]}
        for x in (raw or []) if callable(x) or (isinstance(x, dict) and callable(x.get("fn")))
    ]

def normalize_check_result(name: str, tier: str, raw: Any, elapsed_ms: float) -> CheckResult:
    ms = round(float(elapsed_ms), 2)
    if isinstance(raw, PermissionError):
        return CheckResult(name, tier, "UNKNOWN", "UNKNOWN", "UNKNOWN", "SANDBOX_OUT_OF_SCOPE", str(raw) or "permission denied", ms)
    if isinstance(raw, Exception):
        return CheckResult(name, tier, "UNKNOWN", "UNKNOWN" if isinstance(raw, TimeoutError) else False, False, "FAILED", f"{type(raw).__name__}: {raw}", ms)
    if isinstance(raw, CheckResult):
        st = raw.evidence_state if raw.evidence_state in EVIDENCE_STATES else "FAILED"
        return CheckResult(raw.name or name, raw.tier or tier, raw.exists, raw.valid, raw.business_success, st, raw.detail, round(float(raw.duration_ms), 2) if raw.duration_ms else ms)
    if isinstance(raw, dict):
        st = str(raw.get("evidence_state") or ("OK" if raw.get("business_success", True) else "FAILED"))
        st = st if st in EVIDENCE_STATES else "FAILED"
        ex, va, bs = STATE_DEFAULTS[st]
        return CheckResult(name, tier, raw.get("exists", ex), raw.get("valid", va), raw.get("business_success", bs), st, str(raw.get("detail", "")), ms)
    if isinstance(raw, bool):
        return CheckResult(name, tier, True, True, raw, "OK" if raw else "FAILED", "", ms)
    return CheckResult(name, tier, "UNKNOWN", False, False, "FAILED", f"unsupported return: {type(raw).__name__}", ms)
