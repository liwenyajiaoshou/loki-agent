"""Git worktree timeline isolation, rollback refs, weave merge, and zero-trace prune."""

from __future__ import annotations
import json, re, shutil, subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .lock import acquire_lock, read_lock, release_lock
from .plugin_api import load_config
from .verify import run_verify

_TASK_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class TimelineError(RuntimeError):
    pass

def _valid_id(task_id: str) -> str:
    if not task_id or not _TASK_RE.fullmatch(task_id) or ".." in task_id or task_id == ".":
        raise TimelineError(f"Invalid task_id: {task_id!r}")
    return task_id

def _git(root: Path, *args: str, check: bool = True) -> tuple[bool, str, str]:
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise TimelineError((p.stderr or p.stdout or f"git {' '.join(args)} failed").strip())
    return p.returncode == 0, p.stdout.strip(), p.stderr.strip()

def _has_ref(root: Path, ref: str) -> bool:
    return _git(root, "show-ref", "--verify", "--quiet", ref, check=False)[0]

def _append_history(root: Path, record: dict[str, Any]) -> dict[str, Any]:
    p = Path(root).resolve() / ".loki" / "runtime" / "history.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), **record}, ensure_ascii=False) + "\n")
    return record

def read_last_history(root: Path) -> dict[str, Any] | None:
    p = Path(root).resolve() / ".loki" / "runtime" / "history.jsonl"
    for line in reversed(p.read_text(encoding="utf-8").splitlines()) if p.is_file() else []:
        if line.strip():
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                pass
    return None

def _cleanup(root: Path, task_id: str, force: bool, keep_rollback: bool = False) -> tuple[bool, bool, bool, bool]:
    branch, rb_ref, wt_path = f"loki/{task_id}", f"refs/loki/rollback/{task_id}", root / ".loki" / "worktrees" / task_id
    rm_wt = wt_path.exists()
    if rm_wt:
        _git(root, "worktree", "remove", *(["--force"] if force else []), str(wt_path), check=not force)
        shutil.rmtree(wt_path, ignore_errors=True) if force else None
    _git(root, "worktree", "prune", check=False)
    has_br, has_rb = _has_ref(root, f"refs/heads/{branch}"), _has_ref(root, rb_ref)
    _git(root, "branch", "-D" if force else "-d", branch, check=not force) if has_br else None
    _git(root, "update-ref", "-d", rb_ref, check=False) if (has_rb and not keep_rollback) else None
    _git(root, "config", "--local", "--unset", f"loki.{task_id}.base", check=False)
    info = read_lock(root)
    released = bool(release_lock(root, task_id=task_id)["released"]) if info and info.get("task_id") == task_id else False
    return rm_wt, has_br, has_rb and not keep_rollback, released

def open_timeline(root: Path, task_id: str, holder: str = "loki", reason: str = "", base_branch: str | None = None, ttl_minutes: int | float | None = None) -> dict[str, Any]:
    _valid_id(task_id)
    root, branch, wt_rel, rb_ref = Path(root).resolve(), f"loki/{task_id}", f".loki/worktrees/{task_id}", f"refs/loki/rollback/{task_id}"
    wt_path = root / wt_rel
    lock_info = acquire_lock(root, task_id, holder=holder, branch=branch, worktree=wt_rel, reason=reason, ttl_minutes=ttl_minutes)
    ref_ok = False
    try:
        ok_b, cur_b, _ = _git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
        base = base_branch or (cur_b if ok_b and cur_b and cur_b != "HEAD" else str(load_config(root).get("default_branch", "main")))
        _, base_head, _ = _git(root, "rev-parse", "--verify", f"{base}^{{commit}}")
        if wt_path.exists() or _has_ref(root, f"refs/heads/{branch}"):
            raise TimelineError(f"Timeline already exists for task={task_id}")
        _git(root, "update-ref", rb_ref, base_head)
        ref_ok = True
        wt_path.parent.mkdir(parents=True, exist_ok=True)
        _git(root, "worktree", "add", "-b", branch, str(wt_path), base_head)
        _git(root, "config", "--local", f"loki.{task_id}.base", base, check=False)
        return {"task_id": task_id, "branch": branch, "base_branch": base, "base_head": base_head, "rollback_ref": rb_ref, "worktree": str(wt_path), "worktree_rel": wt_rel, "lock": lock_info}
    except Exception as exc:
        _git(root, "update-ref", "-d", rb_ref, check=False) if ref_ok else None
        release_lock(root, task_id=task_id, force=True)
        raise exc if isinstance(exc, TimelineError) else TimelineError(str(exc)) from exc

def weave_timeline(root: Path, task_id: str, skip_verify: bool = False, verify_mode: str = "fast", keep_rollback: bool = False) -> dict[str, Any]:
    _valid_id(task_id)
    root = Path(root).resolve()
    branch, wt_path = f"loki/{task_id}", root / ".loki" / "worktrees" / task_id
    if not wt_path.is_dir() or not _has_ref(root, f"refs/heads/{branch}"):
        raise TimelineError(f"Timeline not found for task={task_id}")
    if _git(wt_path, "status", "--porcelain")[1]:
        raise TimelineError(f"Worktree for task={task_id} has uncommitted changes")
    if _git(root, "status", "--porcelain")[1]:
        raise TimelineError(f"Main workspace has uncommitted changes; commit or stash before weaving task={task_id}")
    verify_res = None if skip_verify else run_verify(wt_path, mode=verify_mode)
    if verify_res is not None and verify_res.get("business_success") is False:
        raise TimelineError(f"Verification failed for task={task_id}: state={verify_res.get('evidence_state')}")
    ok_b, cur_b, _ = _git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    base = _git(root, "config", "--local", "--get", f"loki.{task_id}.base", check=False)[1] or (cur_b if ok_b and cur_b not in ("", "HEAD", branch) else str(load_config(root).get("default_branch", "main")))
    _git(root, "checkout", base) if cur_b != base else None
    strategy = "ff-only"
    if not _git(root, "merge", "--ff-only", branch, check=False)[0]:
        ok_m, _, err_m = _git(root, "merge", "--no-ff", "-m", f"loki: weave {task_id}", branch, check=False)
        if not ok_m:
            _git(root, "merge", "--abort", check=False)
            raise TimelineError(f"Merge failed for task={task_id}: {err_m}")
        strategy = "no-ff"
    _, head_sha, _ = _git(root, "rev-parse", "HEAD")
    released = _cleanup(root, task_id, force=True, keep_rollback=keep_rollback)[3]
    from .dispatch import clear_fuse
    clear_fuse(root, task_id)
    return _append_history(root, {"action": "weave", "task_id": task_id, "branch": branch, "base_branch": base, "head": head_sha, "merge_strategy": strategy, "verified": not skip_verify, "verify_state": verify_res["evidence_state"] if verify_res else "SKIPPED", "lock_released": released})

def prune_timeline(root: Path, task_id: str, force: bool = True) -> dict[str, Any]:
    _valid_id(task_id)
    rm_wt, rm_br, rm_rb, released = _cleanup(Path(root).resolve(), task_id, force=force)
    return _append_history(root, {"action": "prune", "task_id": task_id, "branch": f"loki/{task_id}", "removed_worktree": rm_wt, "removed_branch": rm_br, "removed_rollback": rm_rb, "lock_released": released})

def list_timelines(root: Path) -> list[dict[str, Any]]:
    root = Path(root).resolve()
    ok, out, _ = _git(root, "worktree", "list", "--porcelain", check=False)
    wt_root, items = (root / ".loki" / "worktrees").resolve(), []
    for chunk in (out.split("\n\n") if ok and out else []):
        rec = dict(line.split(" ", 1) for line in chunk.splitlines() if " " in line)
        wt, br_ref = rec.get("worktree", ""), rec.get("branch", "")
        if wt and (br_ref.startswith("refs/heads/loki/") or Path(wt).resolve().parent == wt_root):
            tid = br_ref.removeprefix("refs/heads/loki/") if br_ref.startswith("refs/heads/loki/") else Path(wt).name
            items.append({"task_id": tid, "branch": br_ref.removeprefix("refs/heads/"), "worktree": wt, "head": rec.get("HEAD", "")[:8], "base_branch": _git(root, "config", "--local", "--get", f"loki.{tid}.base", check=False)[1], "dirty": bool(_git(Path(wt), "status", "--porcelain", check=False)[1])})
    return items
