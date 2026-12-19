"""Minimal task capsule builder, ConversationService dispatch/fallback, and 2-round fuse."""

from __future__ import annotations
import json, os, re, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .lock import LockConflictError, release_lock
from .plugin_api import load_config
from .timeline import open_timeline

_SLICE_RE = re.compile(r"^(.+?):(\d+)-(\d+)$")

def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()

def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}

def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def _extract_snippet(base: Path, spec: str) -> tuple[str, dict[str, Any]]:
    m = _SLICE_RE.match(spec)
    rel, start, end = (m.group(1).strip(), int(m.group(2)), int(m.group(3))) if m else (spec.strip(), 1, 60)
    norm, fp = Path(rel).as_posix().lstrip("./"), base / Path(rel).as_posix().lstrip("./")
    if not fp.resolve().is_relative_to(base.resolve()) or not fp.is_file():
        return norm, {"path": norm, "exists": False, "range": "", "total_lines": 0, "truncated": False, "content": ""}
    lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
    s, e = max(1, start), min(len(lines), max(start, end)) if lines else 0
    chunk = lines[s - 1 : e] if e >= s > 0 else []
    return norm, {"path": norm, "exists": True, "range": f"{s}-{e}" if e else "0-0", "total_lines": len(lines), "truncated": (not m) and len(lines) > 60, "content": "\n".join(chunk)}

def build_capsule(root: Path, task_id: str, goal: str, files: list[str] | str | None, worktree: str | Path, branch: str, test_cmd: str | None = None, assertions: list[str] | str | None = None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    root, wt = Path(root).resolve(), Path(worktree).resolve()
    cfg = cfg or load_config(root)
    specs = [p.strip() for item in ([files] if isinstance(files, str) else list(files or [])) for p in str(item).split(",") if p.strip()]
    pairs = [_extract_snippet(wt if wt.is_dir() else root, sp) for sp in specs]
    allowed = list(dict.fromkeys(norm for norm, _ in pairs))
    asserts = [assertions.strip()] if isinstance(assertions, str) and assertions.strip() else [str(a).strip() for a in (assertions or []) if str(a).strip()]
    cmd = str(cfg.get("default_test_cmd", "")) if test_cmd is None else test_cmd
    guardrails = [
        f"仅在隔离 worktree `{wt}`（分支 `{branch}`）内操作，严禁改动主目录或越界目录",
        f"仅允许修改白名单文件：{', '.join(allowed) or '(以目标限定)'}",
        f"仅运行指定离线测试命令（`{cmd or '无'}`），严禁外网请求与未授权端口探测",
        "完成后仅在当前分支干净提交，不合并主分支、不 push",
    ] if (cfg.get("dispatch") or {}).get("sandbox_guardrail", True) else []
    cap_path = root / ".loki" / "runtime" / "capsules" / f"{task_id}.json"
    capsule = {
        "schema_version": 1, "task_id": task_id, "created_at": datetime.now(timezone.utc).isoformat(),
        "project": cfg.get("project_name", root.name), "goal": goal, "worktree": str(wt), "branch": branch,
        "allowed_files": allowed, "snippets": [s for _, s in pairs], "test_cmd": cmd,
        "assertions": asserts, "guardrails": guardrails, "capsule_path": str(cap_path),
    }
    _write_json(cap_path, capsule)
    return capsule

def format_single_line_prompt(capsule: dict[str, Any]) -> str:
    parts = [
        f"[LOKI派单] task={capsule['task_id']}", f"branch={capsule['branch']}", f"worktree={capsule['worktree']}",
        f"目标={capsule['goal']}", f"白名单={','.join(capsule.get('allowed_files') or []) or '无'}",
        f"胶囊={capsule.get('capsule_path', '')}", f"测试={capsule.get('test_cmd') or '无'}",
    ]
    parts += ([f"断言={'; '.join(capsule['assertions'])}"] if capsule.get("assertions") else [])
    parts += ([f"沙箱护栏={'; '.join(capsule['guardrails'])}"] if capsule.get("guardrails") else [])
    return _one_line(" | ".join(parts))

def _cs_post(addr: str, csrf: str, method: str, body: dict[str, Any], timeout: float = 5.0) -> tuple[str, int, Any]:
    base = addr.rstrip("/") if addr.startswith(("http://", "https://")) else f"http://{addr.rstrip('/')}"
    url = f"{base}/product.v1.ConversationService/{method}"
    headers = {"Content-Type": "application/json", "Connect-Protocol-Version": "1", "x-antigravity-csrf-token": csrf}
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return url, getattr(resp, "status", 200), json.loads(raw) if raw.strip().startswith(("{", "[")) else {"raw": raw}

def auto_dispatch(capsule: dict[str, Any], prompt: str, cfg: dict[str, Any] | None = None, enable_auto: bool = True) -> dict[str, Any]:
    clean = _one_line(prompt)
    cfg_auto = bool(((cfg or {}).get("dispatch") or {}).get("auto_conversation_service", True))
    if not (enable_auto and cfg_auto):
        return {"mode": "fallback_prompt", "dispatched": False, "reason": "auto_disabled", "prompt": clean}
    addr, csrf, proj = (os.environ.get(k, "").strip() for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_PROJECT_ID"))
    if not (addr and csrf and proj):
        return {"mode": "fallback_prompt", "dispatched": False, "reason": "env_missing", "prompt": clean}
    model = str(((cfg or {}).get("dispatch") or {}).get("default_model", "default"))
    body = {"title": f"Loki: {capsule['task_id']}", "model": model, "projectId": proj, "tags": ["loki", capsule["task_id"]], "prompt": [{"text": clean}]}
    try:
        url, status, parsed = _cs_post(addr, csrf, "CreateConversation", body)
        return {"mode": "conversation_service", "dispatched": True, "endpoint": url, "status": status, "response": parsed, "prompt": clean}
    except Exception as exc:
        return {"mode": "fallback_prompt", "dispatched": False, "reason": f"{type(exc).__name__}: {exc}", "prompt": clean}

def poll_conversation(conversation_id: str, timeout: float = 5.0) -> dict[str, Any]:
    cid = str(conversation_id or "").strip()
    if not cid:
        return {"ok": False, "conversation_id": cid, "error": "empty conversation_id", "hint": "Pass a valid conversation_id from loki dispatch."}
    addr, csrf = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip(), os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not (addr and csrf):
        return {"ok": False, "conversation_id": cid, "error": "env_missing", "hint": "Set ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN before polling."}
    try:
        _, _, parsed = _cs_post(addr, csrf, "GetConversation", {"conversationId": cid}, timeout=timeout)
        conv = parsed.get("conversation") if isinstance(parsed, dict) and isinstance(parsed.get("conversation"), dict) else (parsed if isinstance(parsed, dict) else {})
        st = conv.get("state") if isinstance(conv.get("state"), dict) else {}
        ann = conv.get("annotations") if isinstance(conv.get("annotations"), dict) else {}
        return {
            "ok": True, "conversation_id": cid, "run_state": st.get("runState") or conv.get("runState") or conv.get("run_state") or (conv.get("state") if isinstance(conv.get("state"), str) else ""),
            "summary": st.get("summary") or conv.get("summary") or "", "title": ann.get("title") or conv.get("title") or "",
            "update_time": st.get("updateTime") or conv.get("updateTime") or conv.get("update_time") or "", "conversation": parsed,
        }
    except Exception as exc:
        return {"ok": False, "conversation_id": cid, "error": f"{type(exc).__name__}: {exc}", "hint": "Verify ANTIGRAVITY_LS_ADDRESS is reachable and ANTIGRAVITY_CSRF_TOKEN is valid."}

def dispatch_task(root: Path, task_id: str, goal: str, files: list[str] | str | None = None, test_cmd: str | None = None, assertions: list[str] | str | None = None, holder: str = "executor", auto: bool = True, ttl_minutes: int | float | None = None) -> dict[str, Any]:
    root, cfg = Path(root).resolve(), load_config(Path(root).resolve())
    tl = open_timeline(root, task_id, holder=holder, reason=goal, ttl_minutes=ttl_minutes)
    cap = build_capsule(root, task_id, goal, files, tl["worktree"], tl["branch"], test_cmd=test_cmd, assertions=assertions, cfg=cfg)
    prompt = format_single_line_prompt(cap)
    return {"task_id": task_id, "timeline": tl, "capsule": cap, "prompt": prompt, "dispatch": auto_dispatch(cap, prompt, cfg=cfg, enable_auto=auto)}

def read_fuse(root: Path) -> dict[str, Any]:
    return _read_json(Path(root).resolve() / ".loki" / "runtime" / "fuse.json")

def clear_fuse(root: Path, task_id: str) -> bool:
    p, data = Path(root).resolve() / ".loki" / "runtime" / "fuse.json", read_fuse(root)
    if data.pop(task_id, None) is None:
        return False
    _write_json(p, data)
    return True

def record_failure(root: Path, task_id: str, reason: str, conflict: bool = False, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    cfg, data, now = cfg or load_config(root), read_fuse(root), datetime.now(timezone.utc).isoformat()
    max_rounds = int(cfg.get("fuse_max_rounds", 2))
    entry = dict(data.get(task_id) or {"task_id": task_id, "rounds": 0, "reasons": [], "conflict": False})
    rounds = int(entry.get("rounds", 0)) + 1
    reasons = [*list(entry.get("reasons") or []), {"round": rounds, "reason": _one_line(reason), "conflict": bool(conflict), "at": now}]
    is_conflict = bool(entry.get("conflict") or conflict)
    fused = is_conflict or rounds >= max_rounds
    cap = _read_json(root / ".loki" / "runtime" / "capsules" / f"{task_id}.json")
    branch, files = cap.get("branch") or f"loki/{task_id}", cap.get("allowed_files") or []
    lock_released, advisor_prompt = False, ""
    if fused:
        try:
            lock_released = bool(release_lock(root, task_id=task_id)["released"])
        except LockConflictError:
            lock_released = False
        summary = "; ".join(f"R{r['round']}:{r['reason']}" for r in reasons)
        trigger = "架构分歧" if conflict else f"连续{rounds}轮失败"
        advisor_prompt = _one_line(f"顾问接棒 | 任务={task_id} | 分支={branch} | 触发={trigger} | 失败摘要={summary} | 涉及文件={','.join(files) or '见分支diff'} | 写锁已自动释放且worktree现场已保留，请只读排查并给出收敛方案。")
    entry.update(rounds=rounds, reasons=reasons, conflict=is_conflict, status="FUSED" if fused else "RETRY", fused=fused, max_rounds=max_rounds, lock_released=lock_released, advisor_prompt=advisor_prompt, **({"fused_at": now} if fused else {}))
    data[task_id] = entry
    _write_json(root / ".loki" / "runtime" / "fuse.json", data)
    return entry
