"""Atomic physical write lock (.loki/write_lock.json) with TTL deadlock recovery."""

from __future__ import annotations
import json, os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from .plugin_api import load_config

class LockConflictError(RuntimeError):
    def __init__(self, message: str, lock_info: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.lock_info = lock_info or {}

def lock_path(root: Path) -> Path:
    return Path(root).resolve() / ".loki" / "write_lock.json"

def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

def read_lock(root: Path) -> dict[str, Any] | None:
    lp = lock_path(root)
    if not lp.is_file():
        return None
    try:
        data = json.loads(lp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"task_id": "CORRUPT", "corrupt": True}
    except (OSError, json.JSONDecodeError):
        return {"task_id": "CORRUPT", "corrupt": True}

def lock_status(root: Path, now: datetime | None = None) -> dict[str, Any]:
    info = read_lock(root)
    if info is None:
        return {"locked": False, "stale": False, "remaining_seconds": 0, "lock": None}
    exp = _parse_iso(info.get("expires_at"))
    if info.get("corrupt") or exp is None:
        return {"locked": True, "stale": True, "remaining_seconds": 0, "lock": info}
    remaining = int((exp - (now or datetime.now(timezone.utc))).total_seconds())
    return {"locked": True, "stale": remaining <= 0, "remaining_seconds": max(0, remaining), "lock": info}

def acquire_lock(root: Path, task_id: str, holder: str = "loki", branch: str = "", worktree: str = "", reason: str = "", ttl_minutes: int | float | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    ttl = float(load_config(root).get("lock_ttl_minutes", 90) if ttl_minutes is None else ttl_minutes)
    lp, recovered_stale = lock_path(root), False
    lp.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        now = datetime.now(timezone.utc)
        payload: dict[str, Any] = {
            "task_id": task_id, "holder": holder, "branch": branch, "worktree": worktree,
            "pid": os.getpid(), "acquired_at": now.isoformat(),
            "expires_at": (now + timedelta(minutes=ttl)).isoformat(),
            "reason": reason, "recovered_stale": recovered_stale,
        }
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            st = lock_status(root, now=now)
            info = st["lock"] or {}
            if st["locked"] and not st["stale"]:
                raise LockConflictError(f"Lock held by task={info.get('task_id')} branch={info.get('branch') or '-'} ({st['remaining_seconds']}s left)", info) from None
            lp.unlink(missing_ok=True)
            recovered_stale = True
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return payload
    raise LockConflictError("Write lock race conflict after stale recovery", lock_status(root).get("lock") or {})

def release_lock(root: Path, task_id: str | None = None, force: bool = False) -> dict[str, Any]:
    lp, info = lock_path(root), read_lock(root)
    if info is None:
        return {"released": False, "existed": False, "forced": force, "lock": None}
    if not force and task_id is not None and info.get("task_id") != task_id:
        raise LockConflictError(f"Lock held by task={info.get('task_id')}, cannot release for task={task_id}", info)
    lp.unlink(missing_ok=True)
    return {"released": True, "existed": True, "forced": force, "lock": info}
