"""Unified CLI entrypoint and 2-second battle-status dashboard for Loki."""

from __future__ import annotations
import argparse, copy, json, sys
from pathlib import Path
from typing import Any
from .dispatch import dispatch_task, poll_conversation, read_fuse, record_failure
from .lock import LockConflictError, acquire_lock, lock_status, release_lock
from .memory import PIN_MARKER, archive_all, list_pending_decisions, resolve_decisions
from .plugin_api import DEFAULT_CONFIG, find_repo_root, load_config
from .timeline import TimelineError, list_timelines, prune_timeline, read_last_history, weave_timeline
from .verify import run_verify

_TPL_DIR = Path(__file__).resolve().parent.parent / "templates"
_GITIGNORE_ENTRIES = (".loki/worktrees/", ".loki/runtime/", ".loki/write_lock.json")
_DEFAULT_AGENTS = "# AGENTS.md\n\n接棒前先在仓库根目录运行 `loki status` 与 `loki verify --fast`，遵循 `.loki/project.json` 与四张热账本。\n"
_DEFAULT_DOCS = {
    "PROJECT_COLLABORATION.md": f"# PROJECT_COLLABORATION（协作约定）\n\n{PIN_MARKER}\n\n- 遵循单写隔离与只读核验。\n",
    "PROJECT_CURRENT.md": f"# PROJECT_CURRENT（当前状态）\n\n- `handoff_head`: `BOOTSTRAP`\n\n{PIN_MARKER}\n\n### 初始化\n- 已接入 Loki。\n",
    "PROJECT_DECISIONS.md": f"# PROJECT_DECISIONS（决策台账）\n\n{PIN_MARKER}\n",
    "PROJECT_RESEARCH.md": f"# PROJECT_RESEARCH（研究与顾问结论）\n\n{PIN_MARKER}\n",
    "DECISIONS_PENDING.md": f"# DECISIONS_PENDING（待拍板决策收件箱）\n\n{PIN_MARKER}\n\n（当前无待拍板决策。）\n",
}

def _emit(data: Any, as_json: bool, lines: list[str] | None = None) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2) if as_json else "\n".join(lines or [str(data)]))

def _cmd_status(root: Path, as_json: bool) -> None:
    cfg = load_config(root)
    v, ls, tls, pend, fuse, last = run_verify(root, "fast", cfg), lock_status(root), list_timelines(root), list_pending_decisions(root, cfg), read_fuse(root), read_last_history(root)
    by_name = {c["name"]: c for c in v["checks"]}
    git_d, hf = by_name.get("git_repo", {}).get("detail", "-"), by_name.get("handoff_freshness", {})
    fused_ids = [k for k, rec in fuse.items() if rec.get("status") == "FUSED"]
    payload = {
        "project": cfg["project_name"], "root": str(root), "git": git_d, "lock": ls, "timelines": tls,
        "pending_decisions": {"count": len(pend), "ids": [p["id"] for p in pend]}, "fuse": fuse, "fused_ids": fused_ids,
        "handoff": {"state": hf.get("evidence_state", "UNKNOWN"), "detail": hf.get("detail", ""), "stale": v["handoff_stale"], "behind": v["handoff_behind"]},
        "last_history": last, "verify": {"evidence_state": v["evidence_state"], "business_success": v["business_success"], "elapsed_ms": v["elapsed_ms"]},
    }
    lk_s = f"LOCKED task={ls['lock'].get('task_id')} ({ls['remaining_seconds']}s left){' [STALE]' if ls['stale'] else ''}" if ls["locked"] else "UNLOCKED"
    tl_s = ", ".join(f"{t['task_id']}({t['branch']}{'*' if t['dirty'] else ''})" for t in tls) or "none"
    pend_s = f"[RED] {len(pend)} ({', '.join(p['id'] for p in pend)})" if pend else "0"
    fuse_s = f"[FUSED] {', '.join(fused_ids)}" if fused_ids else (f"RETRY({len(fuse)})" if fuse else "none")
    last_s = f"{last.get('action')} {last.get('task_id')} ({last.get('verify_state', last.get('branch', ''))})" if last else "none"
    _emit(payload, as_json, [
        f"=== LOKI STATUS | {cfg['project_name']} | {git_d} ===",
        f"Write Lock : {lk_s}", f"Timelines  : {tl_s}", f"Pending    : {pend_s}",
        f"Fuse Alert : {fuse_s}", f"Handoff    : [{hf.get('evidence_state', '?')}] {hf.get('detail', '')}",
        f"Last Event : {last_s} | fast={v['elapsed_ms']}ms",
    ])

def _cmd_init(root: Path, name: str | None, as_json: bool) -> None:
    proj, created, updated, skipped = name or root.name, [], [], []
    cfg = json.loads((_TPL_DIR / "project.json").read_text(encoding="utf-8")) if (_TPL_DIR / "project.json").is_file() else copy.deepcopy(DEFAULT_CONFIG)
    cfg.update(project_name=proj, display_name=cfg.get("display_name") or proj)
    agents_txt = (_TPL_DIR / "AGENTS.md").read_text(encoding="utf-8") if (_TPL_DIR / "AGENTS.md").is_file() else _DEFAULT_AGENTS
    targets = [(".loki/project.json", json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"), *((f"docs/{f}", (_TPL_DIR / f).read_text(encoding="utf-8") if (_TPL_DIR / f).is_file() else txt) for f, txt in _DEFAULT_DOCS.items()), ("AGENTS.md", agents_txt)]
    for rel, content in targets:
        dst = root / rel
        if dst.exists():
            skipped.append(rel)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")
        created.append(rel)
    gi, gi_existed = root / ".gitignore", (root / ".gitignore").exists()
    raw = gi.read_text(encoding="utf-8") if gi_existed else ""
    add = [e for e in _GITIGNORE_ENTRIES if e not in {l.strip() for l in raw.splitlines() if l.strip()}]
    if add:
        gi.write_text(raw + ("" if not raw or raw.endswith("\n") else "\n") + "\n".join(add) + "\n", encoding="utf-8")
        (updated if gi_existed else created).append(".gitignore")
    else:
        skipped.append(".gitignore")
    _emit({"root": str(root), "project_name": proj, "created": created, "updated": updated, "skipped": skipped}, as_json, [f"Initialized loki for {proj}: created={len(created)} updated={len(updated)} skipped={len(skipped)}"])

def _add(sub: Any, name: str, common: Any, specs: list[tuple[Any, ...]]) -> Any:
    sp = sub.add_parser(name, parents=[common])
    [sp.add_argument(*flags, **kw) for *flags, kw in specs]
    return sp

def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    p = argparse.ArgumentParser(prog="loki", description="Loki multi-agent collaboration & timeline kernel")
    for grp, d_root, d_json in ((common, argparse.SUPPRESS, argparse.SUPPRESS), (p, None, False)):
        grp.add_argument("--root", default=d_root)
        grp.add_argument("--json", action="store_true", default=d_json)
    sub = p.add_subparsers(dest="cmd", required=True)
    _add(sub, "status", common, [])
    _add(sub, "verify", common, [("--fast", {"dest": "mode", "action": "store_const", "const": "fast", "default": "fast"}), ("--full", {"dest": "mode", "action": "store_const", "const": "full"})])
    lsub = _add(sub, "lock", common, []).add_subparsers(dest="lock_cmd", required=True)
    _add(lsub, "status", common, [])
    _add(lsub, "acquire", common, [("task_id", {}), ("--holder", {"default": "loki"}), ("--branch", {"default": ""}), ("--worktree", {"default": ""}), ("--reason", {"default": ""}), ("--ttl", {"type": float, "default": None})])
    _add(lsub, "release", common, [("--task", {"default": None}), ("--force", {"action": "store_true"})])
    _add(sub, "archive", common, [("--dry-run", {"action": "store_true"}), ("--limit", {"type": int, "default": None}), ("--max-bytes", {"type": int, "default": None})])
    _add(sub, "decide", common, [("--list", {"action": "store_true"}), ("--all-recommended", {"action": "store_true"}), ("--note", {"default": ""}), ("pairs", {"nargs": "*"})])
    _add(sub, "dispatch", common, [("task_id", {}), ("--goal", {"required": True}), ("--files", {"action": "append", "default": []}), ("--test-cmd", {"default": None}), ("--assert", {"dest": "assertions", "action": "append", "default": []}), ("--holder", {"default": "executor"}), ("--ttl", {"type": float, "default": None}), ("--no-auto", {"action": "store_true"})])
    _add(sub, "fail", common, [("task_id", {}), ("--reason", {"required": True}), ("--conflict", {"action": "store_true"})])
    _add(sub, "weave", common, [("task_id", {}), ("--skip-verify", {"action": "store_true"}), ("--verify-mode", {"choices": ("fast", "full"), "default": "fast"}), ("--keep-rollback", {"action": "store_true"})])
    _add(sub, "prune", common, [("task_id", {}), ("--force", {"action": "store_true", "default": True})])
    _add(sub, "poll", common, [("conversation_id", {}), ("--timeout", {"type": float, "default": 5.0})])
    _add(sub, "init", common, [("--name", {"default": None})])
    return p

def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    root, as_json = Path(args.root).resolve() if args.root else find_repo_root(), bool(args.json)
    try:
        if args.cmd == "status":
            _cmd_status(root, as_json)
        elif args.cmd == "init":
            _cmd_init(root, args.name, as_json)
        elif args.cmd == "verify":
            res = run_verify(root, mode=args.mode)
            _emit(res, as_json, [f"[{res['evidence_state']}] mode={res['mode']} exists={res['exists']} valid={res['valid']} ok={res['business_success']} ({res['elapsed_ms']}ms)", *[f"  - [{c['evidence_state']}] {c['name']}: {c['detail']}" for c in res["checks"]]])
            return 0 if res["business_success"] is not False else 1
        elif args.cmd == "lock":
            _emit(lock_status(root) if args.lock_cmd == "status" else (acquire_lock(root, args.task_id, args.holder, args.branch, args.worktree, args.reason, args.ttl) if args.lock_cmd == "acquire" else release_lock(root, args.task, args.force)), as_json)
        elif args.cmd == "archive":
            res = archive_all(root, max_lines=args.limit, max_bytes=args.max_bytes, dry_run=args.dry_run)
            _emit(res, as_json, [f"archived={res['archived_count']} limit={res['max_lines']}L/{res['max_bytes'] or 'off'}B dry_run={res['dry_run']}"])
        elif args.cmd == "decide":
            if args.list or (not args.all_recommended and not args.pairs):
                items = list_pending_decisions(root)
                _emit({"pending": items}, as_json, [f"{i['id']} | {i['title']} | 推荐={i['recommendation']}" for i in items] or ["No pending decisions."])
            else:
                pairs = dict(p.split("=", 1) for p in args.pairs if "=" in p)
                if len(pairs) != len(args.pairs):
                    raise ValueError("Each decision must use ID=VALUE format")
                res = resolve_decisions(root, pairs, note=args.note, all_recommended=args.all_recommended)
                _emit(res, as_json, [f"resolved={len(res['resolved'])} remaining={res['remaining_count']}"])
        elif args.cmd == "dispatch":
            res = dispatch_task(root, args.task_id, args.goal, args.files, args.test_cmd, args.assertions, args.holder, not args.no_auto, args.ttl)
            _emit(res, as_json, [f"dispatched task={res['task_id']} branch={res['timeline']['branch']} mode={res['dispatch']['mode']}", res["prompt"]])
        elif args.cmd == "fail":
            res = record_failure(root, args.task_id, args.reason, conflict=args.conflict)
            _emit(res, as_json, [f"task={res['task_id']} status={res['status']} round={res['rounds']}/{res['max_rounds']} lock_released={res['lock_released']}", *([res["advisor_prompt"]] if res.get("advisor_prompt") else [])])
        elif args.cmd == "weave":
            res = weave_timeline(root, args.task_id, args.skip_verify, args.verify_mode, args.keep_rollback)
            _emit(res, as_json, [f"weaved task={res['task_id']} -> {res['base_branch']} ({res['merge_strategy']}) head={res['head'][:8]}"])
        elif args.cmd == "prune":
            res = prune_timeline(root, args.task_id, force=args.force)
            _emit(res, as_json, [f"pruned task={res['task_id']} branch={res['branch']} lock_released={res['lock_released']}"])
        elif args.cmd == "poll":
            res = poll_conversation(args.conversation_id, timeout=args.timeout)
            if as_json:
                _emit(res, True)
            elif res["ok"]:
                _emit(res, False, [f"conversation={res['conversation_id']} run_state={res['run_state'] or 'UNKNOWN'} title={res['title'] or '-'} update_time={res['update_time'] or '-'}", *([f"summary={res['summary']}"] if res.get("summary") else [])])
            else:
                print(f"ERROR: {res['error']}\nHINT: {res['hint']}", file=sys.stderr)
            return 0 if res["ok"] else 2
        return 0
    except (LockConflictError, TimelineError, ValueError) as exc:
        print(json.dumps({"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False) if as_json else f"ERROR: {exc}", file=sys.stdout if as_json else sys.stderr)
        return 2
