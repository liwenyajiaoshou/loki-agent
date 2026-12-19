"""Hot ledger cold/hot archiving (<=150 lines) and pending decision resolution."""

from __future__ import annotations
import re
from datetime import date
from pathlib import Path
from typing import Any
from .plugin_api import load_config

PIN_MARKER = "<!-- loki:pin-end -->"
POINTER_MARKER = "<!-- loki:archive-pointer -->"
HOT_LEDGER_KEYS = ("collaboration", "current", "decisions", "research")
ARCHIVE_ORDERS = ("oldest_first", "newest_first")
_HEAD_RE = re.compile(r"^###\s+([A-Za-z0-9_-]+)\s*\|\s*(.+?)\s*$")
_FIELD_RE = re.compile(r"^\s*[-*]\s*\*{0,2}(问题|推荐|不做后果|最晚时点)\*{0,2}\s*[：:]\s*(.*)$")
_FIELD_MAP = {"问题": "problem", "推荐": "recommendation", "不做后果": "consequence", "最晚时点": "deadline"}

def _trim(lines: list[str]) -> list[str]:
    idx = [i for i, l in enumerate(lines) if l.strip()]
    return lines[idx[0] : idx[-1] + 1] if idx else []

def _split_pin(lines: list[str]) -> tuple[list[str], list[str]]:
    if (i := next((i for i, l in enumerate(lines) if PIN_MARKER in l), None)) is not None:
        return lines[: i + 1], lines[i + 1 :]
    for prefix in ("## ", "### "):
        if (i := next((i for i, l in enumerate(lines) if l.startswith(prefix)), None)) is not None:
            return lines[:i], lines[i:]
    return (lines[:1], lines[1:]) if lines and lines[0].startswith("# ") else ([], lines)

def _split_blocks(body: list[str]) -> tuple[list[str], list[list[str]], bool]:
    clean = [l for l in body if POINTER_MARKER not in l]
    prefix, sep = ("### ", True) if any(l.startswith("### ") for l in clean) else (("- ", False) if any(l.startswith("- ") for l in clean) else ("", False))
    if not prefix:
        return [], [[l] for l in clean if l.strip()], False
    lead, blocks, cur = [], [], None
    for line in clean:
        if line.startswith(prefix):
            blocks.append(_trim(cur)) if cur is not None else None
            cur = [line]
        else:
            (lead if cur is None else cur).append(line)
    if cur is not None:
        blocks.append(_trim(cur))
    return _trim(lead), blocks, sep

def _render_hot(pin: list[str], lead: list[str], blocks: list[list[str]], sep: bool, pointer: str) -> list[str]:
    out = list(pin) + (([""] if pin and pin[-1].strip() else []) + lead if lead else [])
    for i, blk in enumerate(blocks):
        out.extend(([""] if out and out[-1].strip() and (i == 0 or sep) else []) + blk)
    return out + ([""] if out and out[-1].strip() else []) + [pointer]

def archive_ledger(root: Path, rel_path: str | Path, max_lines: int = 150, archive_dir: str = "docs/archive", dry_run: bool = False, month: str | None = None, archive_order: str = "oldest_first") -> dict[str, Any]:
    if archive_order not in ARCHIVE_ORDERS:
        raise ValueError(f"Invalid archive_order: {archive_order!r}; expected one of {ARCHIVE_ORDERS}")
    root, rel = Path(root).resolve(), Path(rel_path).as_posix()
    path = root / rel
    res = {"path": rel, "archived": False, "dry_run": dry_run, "lines_before": 0, "lines_after": 0, "moved_blocks": 0, "archive_file": None}
    if not path.is_file():
        return res
    lines = path.read_text(encoding="utf-8").splitlines()
    res.update(lines_before=len(lines), lines_after=len(lines))
    if len(lines) <= max_lines:
        return res
    pin, body = _split_pin(lines)
    lead, blocks, sep = _split_blocks(body)
    ym = month or date.today().strftime("%Y-%m")
    arch_rel = (Path(archive_dir) / ym / path.name).as_posix()
    pointer = f"{POINTER_MARKER} 冷归档索引：`{arch_rel}`"
    moved, hot = [], _render_hot(pin, lead, blocks, sep, pointer)
    while blocks and (len(hot) > max_lines or not moved):
        moved.append(blocks.pop(0 if archive_order == "oldest_first" else -1))
        hot = _render_hot(pin, lead, blocks, sep, pointer)
    if not moved:
        return res
    if not dry_run:
        arch_abs = root / arch_rel
        arch_abs.parent.mkdir(parents=True, exist_ok=True)
        chunk = ("\n\n" if sep else "\n").join("\n".join(b) for b in moved) + "\n"
        mode, head = ("a", "\n") if arch_abs.exists() else ("w", f"# Archive: {path.name} ({ym})\n\n")
        with arch_abs.open(mode, encoding="utf-8") as fh:
            fh.write(head + chunk)
        path.write_text("\n".join(hot) + "\n", encoding="utf-8")
    return {**res, "archived": True, "lines_after": len(hot), "moved_blocks": len(moved), "archive_file": arch_rel}

def archive_all(root: Path, cfg: dict[str, Any] | None = None, max_lines: int | None = None, dry_run: bool = False, archive_order: str | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    cfg = cfg or load_config(root)
    order = str(cfg.get("archive_order", "oldest_first") if archive_order is None else archive_order)
    if order not in ARCHIVE_ORDERS:
        raise ValueError(f"Invalid archive_order: {order!r}; expected one of {ARCHIVE_ORDERS}")
    limit = int(cfg.get("hot_ledger_max_lines", 150) if max_lines is None else max_lines)
    arch_dir, ledgers = str(cfg.get("archive_dir", "docs/archive")), cfg.get("ledgers", {})
    results = [archive_ledger(root, ledgers[k], limit, arch_dir, dry_run, archive_order=order) for k in HOT_LEDGER_KEYS if k in ledgers]
    return {"max_lines": limit, "dry_run": dry_run, "archive_order": order, "archived_count": sum(r["archived"] for r in results), "results": results}

def _parse_pending(text: str) -> tuple[list[str], list[dict[str, Any]]]:
    pin, body = _split_pin(text.splitlines())
    header, items, cur = list(pin), [], None
    for line in body:
        if m := _HEAD_RE.match(line):
            items.append({**cur, "_raw": _trim(cur["_raw"])}) if cur else None
            cur = {"id": m.group(1), "title": m.group(2), "problem": "", "recommendation": "", "consequence": "", "deadline": "", "_raw": [line]}
        elif cur is not None:
            cur["_raw"].append(line)
            if fm := _FIELD_RE.match(line):
                cur[_FIELD_MAP[fm.group(1)]] = fm.group(2).strip()
        elif not pin:
            header.append(line)
    if cur:
        items.append({**cur, "_raw": _trim(cur["_raw"])})
    return header, items

def list_pending_decisions(root: Path, cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    root = Path(root).resolve()
    p = root / (cfg or load_config(root))["ledgers"]["pending_decisions"]
    return [] if not p.is_file() else [{k: v for k, v in it.items() if k != "_raw"} for it in _parse_pending(p.read_text(encoding="utf-8"))[1]]

def resolve_decisions(root: Path, resolutions: dict[str, str], note: str = "", all_recommended: bool = False, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    cfg, res_map = cfg or load_config(root), dict(resolutions or {})
    p_path, dec_rel = root / cfg["ledgers"]["pending_decisions"], cfg["ledgers"]["decisions"]
    if not p_path.is_file():
        return {"resolved": [], "remaining_count": 0, "unknown_ids": list(res_map), "decisions_file": dec_rel}
    header, items = _parse_pending(p_path.read_text(encoding="utf-8"))
    unknown = [k for k in res_map if k not in {it["id"] for it in items}]
    resolved, remaining, blocks, today = [], [], [], date.today().isoformat()
    for it in items:
        choice = res_map.get(it["id"]) or ((f"采纳推荐：{it['recommendation']}" if it["recommendation"] else "采纳推荐") if all_recommended else None)
        if choice is None:
            remaining.append(it)
            continue
        resolved.append({"id": it["id"], "title": it["title"], "decision": choice})
        lines = [f"### {today} | {it['id']} | {it['title']}", f"- **结论**：{choice}"]
        lines += ([f"- **问题**：{it['problem']}"] if it["problem"] else []) + ([f"- **备注**：{note}"] if note else [])
        blocks.append("\n".join(lines))
    if blocks:
        dec_path = root / dec_rel
        dec_path.parent.mkdir(parents=True, exist_ok=True)
        prefix = dec_path.read_text(encoding="utf-8").rstrip() if dec_path.exists() else f"# PROJECT_DECISIONS（决策台账）\n\n{PIN_MARKER}"
        dec_path.write_text(prefix + "\n\n" + "\n\n".join(blocks) + "\n", encoding="utf-8")
        tail = [l for it in remaining for l in ("", *it["_raw"])] if remaining else ["", "（当前无待拍板决策。）"]
        p_path.write_text("\n".join(header + tail) + "\n", encoding="utf-8")
    return {"resolved": resolved, "remaining_count": len(remaining), "unknown_ids": unknown, "decisions_file": dec_rel}
