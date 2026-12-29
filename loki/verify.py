"""Read-only fast/full concurrent verifier with 3-layer status and handoff staleness check."""

from __future__ import annotations
import concurrent.futures, json, re, subprocess, time
from pathlib import Path
from typing import Any
from .lock import lock_status
from .memory import DEFAULT_MAX_BYTES, HOT_LEDGER_KEYS, list_pending_decisions, measure_hot_scope
from .plugin_api import STATE_DEFAULTS, CheckResult, load_config, load_plugin_checks, normalize_check_result

_HANDOFF_RE = re.compile(r"handoff_head[`\"'\s]*[:：]\s*[`\"']?([A-Za-z0-9_./-]+)[`\"']?")
_STATE_PRIORITY = ("FAILED", "MISSING_EVIDENCE", "STALE", "SANDBOX_OUT_OF_SCOPE", "OK")

def _git(root: Path, *args: str, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0, p.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False, ""

def _agg(values: list[bool | str]) -> bool | str:
    return False if any(v is False for v in values) else ("UNKNOWN" if any(v == "UNKNOWN" for v in values) else True)

def _mk(name: str, state: str, detail: str, t0: float, *, ex: Any = None, va: Any = None, bs: Any = None) -> CheckResult:
    d_ex, d_va, d_bs = STATE_DEFAULTS[state]
    return CheckResult(name, "fast", d_ex if ex is None else ex, d_va if va is None else va, d_bs if bs is None else bs, state, detail, (time.perf_counter() - t0) * 1000)

def _read_handoff_head(root: Path, cfg: dict[str, Any]) -> str | None:
    meta = root / ".loki" / "runtime" / "handoff_meta.json"
    if meta.is_file():
        try:
            if head := json.loads(meta.read_text(encoding="utf-8")).get("handoff_head"):
                return str(head).strip()
        except (OSError, json.JSONDecodeError):
            pass
    cur = root / cfg["ledgers"]["current"]
    m = _HANDOFF_RE.search(cur.read_text(encoding="utf-8")) if cur.is_file() else None
    return m.group(1).strip() if m else None

def _check_handoff(root: Path, cfg: dict[str, Any], ok_hd: bool, head_sha: str, meta: dict[str, Any]) -> CheckResult:
    t0, h_head = time.perf_counter(), _read_handoff_head(root, cfg)
    if not ok_hd or not h_head:
        return _mk("handoff_freshness", "MISSING_EVIDENCE", "git HEAD unavailable" if not ok_hd else "handoff_head not recorded", t0)
    if h_head.upper() == "BOOTSTRAP":
        return _mk("handoff_freshness", "OK", "bootstrap (unanchored)", t0)
    if len(h_head) >= 7 and head_sha.startswith(h_head):
        return _mk("handoff_freshness", "OK", f"fresh at {head_sha[:8]}", t0)
    ok_log, log_out = _git(root, "log", "--oneline", f"{h_head}..HEAD")
    summaries = [l for l in log_out.splitlines() if l.strip()] if ok_log else []
    ok_ref, ref_sha = _git(root, "rev-parse", f"{h_head}^{{commit}}")
    if ok_ref and ref_sha == head_sha:
        return _mk("handoff_freshness", "OK", f"fresh at {head_sha[:8]}", t0)
    if ok_log and summaries:
        meta.update(handoff_stale=True, handoff_behind=len(summaries), handoff_summaries=summaries[:5])
        return _mk("handoff_freshness", "STALE", f"behind {len(summaries)} commit(s): {'; '.join(summaries[:3])}", t0)
    meta["handoff_stale"] = True
    return _mk("handoff_freshness", "STALE", f"diverged or unknown handoff_head: {h_head}", t0, va=False)

def _builtin_checks(root: Path, cfg: dict[str, Any]) -> tuple[list[CheckResult], dict[str, Any]]:
    meta: dict[str, Any] = {"handoff_stale": False, "handoff_behind": 0, "handoff_summaries": [], "pending_decisions": 0}
    ledgers, limit = cfg.get("ledgers", {}), int(cfg.get("hot_ledger_max_lines", 150))
    raw_b, sections = cfg.get("hot_ledger_max_bytes", DEFAULT_MAX_BYTES), cfg.get("hot_ledger_sections") or {}
    b_lim = int(raw_b) if raw_b is not None and int(raw_b) > 0 else None
    t0 = time.perf_counter()
    ok_st, st_out = _git(root, "status", "--porcelain=v1", "-b")
    ok_hd, head_sha = _git(root, "rev-parse", "HEAD") if ok_st else (False, "")
    lines = st_out.splitlines()
    branch = lines[0][3:].split("...")[0] if lines and lines[0].startswith("## ") else "unknown"
    c_git = _mk("git_repo", "OK", f"branch={branch} head={head_sha[:8] if ok_hd else 'UNBORN'} dirty={max(0, len(lines) - 1)}", t0) if ok_st else _mk("git_repo", "MISSING_EVIDENCE", "not a git repository", t0)
    t0, ls = time.perf_counter(), lock_status(root)
    info = ls["lock"] or {}
    c_lock = (
        _mk("write_lock", "OK", "unlocked", t0) if not ls["locked"]
        else _mk("write_lock", "FAILED", "corrupt lock file", t0) if info.get("corrupt")
        else _mk("write_lock", "STALE", f"stale lock task={info.get('task_id')}", t0, va=False) if ls["stale"]
        else _mk("write_lock", "OK", f"locked task={info.get('task_id')} ({ls['remaining_seconds']}s left)", t0)
    )
    t0, missing, over = time.perf_counter(), [], []
    for k in HOT_LEDGER_KEYS:
        rel, sec = ledgers.get(k), sections.get(k)
        if not rel or not (root / rel).is_file():
            missing.append(rel or k)
        else:
            cnt, b_cnt = measure_hot_scope((root / rel).read_text(encoding="utf-8").splitlines(), sec)
            if cnt > limit or (b_lim is not None and b_cnt > b_lim):
                over.append(f"{rel}({cnt}L/{b_cnt/1024:.1f}KB)")
    ok_label = f"4/4 within {limit}L/{b_lim/1024:.0f}KB" if b_lim else f"4/4 within {limit} lines"
    c_led = (
        _mk("hot_ledgers", "MISSING_EVIDENCE", f"missing: {', '.join(missing)}", t0) if missing
        else (_mk("hot_ledgers", "FAILED", f"over limit: {', '.join(over)}", t0, va=True) if over
              else _mk("hot_ledgers", "OK", ok_label, t0))
    )
    t0, pend_rel = time.perf_counter(), ledgers.get("pending_decisions", "docs/DECISIONS_PENDING.md")
    if not (root / pend_rel).is_file():
        c_pend = _mk("pending_decisions", "MISSING_EVIDENCE", f"missing {pend_rel}", t0)
    else:
        meta["pending_decisions"] = len(list_pending_decisions(root, cfg))
        c_pend = _mk("pending_decisions", "OK", f"{meta['pending_decisions']} pending", t0)
    return [c_git, c_lock, c_led, c_pend, _check_handoff(root, cfg, ok_hd, head_sha, meta)], meta

def _exec_plugin(item: dict[str, Any], root: Path, cfg: dict[str, Any]) -> CheckResult:
    t0 = time.perf_counter()
    try:
        raw = item["fn"](root, cfg)
    except Exception as exc:
        raw = exc
    return normalize_check_result(item["name"], item["tier"], raw, (time.perf_counter() - t0) * 1000)

def run_verify(root: Path, mode: str = "fast", cfg: dict[str, Any] | None = None, timeout_sec: float = 5.0) -> dict[str, Any]:
    t_start, root = time.perf_counter(), Path(root).resolve()
    cfg = cfg or load_config(root)
    results, meta = _builtin_checks(root, cfg)
    selected = [p for p in load_plugin_checks(root, cfg) if mode == "full" or p["tier"] == "fast"]
    if selected and mode == "full":
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(selected)))
        try:
            futs = [(p, pool.submit(_exec_plugin, p, root, cfg)) for p in selected]
            deadline = time.monotonic() + timeout_sec
            for p, fut in futs:
                try:
                    results.append(fut.result(timeout=max(0.01, deadline - time.monotonic())))
                except concurrent.futures.TimeoutError:
                    results.append(normalize_check_result(p["name"], p["tier"], TimeoutError(f"exceeded {timeout_sec}s"), timeout_sec * 1000))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    elif selected:
        results.extend(_exec_plugin(p, root, cfg) for p in selected)
    states = {r.evidence_state for r in results}
    return {
        "mode": mode, "root": str(root), "exists": _agg([r.exists for r in results]),
        "valid": _agg([r.valid for r in results]), "business_success": _agg([r.business_success for r in results]),
        "evidence_state": next((s for s in _STATE_PRIORITY if s in states), "OK"),
        **meta, "elapsed_ms": round((time.perf_counter() - t_start) * 1000, 2),
        "checks": [r.to_dict() for r in results],
    }
