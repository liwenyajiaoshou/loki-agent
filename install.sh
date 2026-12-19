#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
BIN_SRC="${REPO_DIR}/bin/loki"
SKILL_SRC="${REPO_DIR}/skills/loki-controller"

PREFIX="${HOME}/.local/bin"
SKILL_DIR="${HOME}/.gemini/antigravity/skills"
DRY_RUN=0
UNINSTALL=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Install or uninstall global symlinks for the Loki CLI and loki-controller Skill.

Options:
  --prefix <dir>      Directory for `loki` symlink (default: ~/.local/bin)
  --skill-dir <dir>   Directory for `loki-controller` Skill symlink
                      (default: ~/.gemini/antigravity/skills)
  --dry-run           Print planned actions without modifying the filesystem
  --uninstall         Remove symlinks previously installed from this repository
  -h, --help          Show this help message and exit
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)
      [ $# -ge 2 ] || { echo "ERROR: --prefix requires a directory argument" >&2; exit 2; }
      PREFIX="$2"
      shift 2
      ;;
    --prefix=*)
      PREFIX="${1#*=}"
      shift
      ;;
    --skill-dir)
      [ $# -ge 2 ] || { echo "ERROR: --skill-dir requires a directory argument" >&2; exit 2; }
      SKILL_DIR="$2"
      shift 2
      ;;
    --skill-dir=*)
      SKILL_DIR="${1#*=}"
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

PREFIX="${PREFIX%/}"
SKILL_DIR="${SKILL_DIR%/}"
BIN_DST="${PREFIX}/loki"
SKILL_DST="${SKILL_DIR}/loki-controller"

link_one() {
  local src="$1"
  local dst="$2"
  local label="$3"

  if [ -L "$dst" ]; then
    local existing
    existing="$(readlink "$dst")"
    if [ "$existing" = "$src" ]; then
      echo "[SKIP] ${label} already linked: ${dst} -> ${src}"
      return 0
    fi
    echo "[ERROR] ${label} symlink points elsewhere: ${dst} -> ${existing} (refusing to overwrite)" >&2
    return 1
  elif [ -e "$dst" ]; then
    echo "[ERROR] ${label} exists and is not a symlink: ${dst} (refusing to overwrite)" >&2
    return 1
  fi

  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[DRY-RUN] mkdir -p \"$(dirname "$dst")\""
    echo "[DRY-RUN] ln -s \"${src}\" \"${dst}\""
  else
    mkdir -p "$(dirname "$dst")"
    ln -s "$src" "$dst"
    echo "[OK] ${label} linked: ${dst} -> ${src}"
  fi
}

unlink_one() {
  local src="$1"
  local dst="$2"
  local label="$3"

  if [ -L "$dst" ]; then
    local existing
    existing="$(readlink "$dst")"
    if [ "$existing" != "$src" ]; then
      echo "[ERROR] ${label} symlink points elsewhere: ${dst} -> ${existing} (refusing to remove)" >&2
      return 1
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "[DRY-RUN] rm \"${dst}\""
    else
      rm "$dst"
      echo "[OK] ${label} removed: ${dst}"
    fi
  elif [ -e "$dst" ]; then
    echo "[ERROR] ${label} exists and is not a symlink: ${dst} (refusing to remove)" >&2
    return 1
  else
    echo "[SKIP] ${label} not installed: ${dst}"
  fi
}

if [ "$UNINSTALL" -eq 1 ]; then
  echo "Uninstalling Loki symlinks (dry_run=${DRY_RUN})..."
  unlink_one "$BIN_SRC" "$BIN_DST" "CLI"
  unlink_one "$SKILL_SRC" "$SKILL_DST" "Skill"
  echo "Done."
  exit 0
fi

[ -f "$BIN_SRC" ] || { echo "ERROR: missing CLI entrypoint: ${BIN_SRC}" >&2; exit 1; }
[ -x "$BIN_SRC" ] || { echo "ERROR: CLI entrypoint is not executable: ${BIN_SRC}" >&2; exit 1; }
[ -f "${SKILL_SRC}/SKILL.md" ] || { echo "ERROR: missing Skill file: ${SKILL_SRC}/SKILL.md" >&2; exit 1; }

echo "Installing Loki symlinks from ${REPO_DIR} (dry_run=${DRY_RUN})..."
link_one "$BIN_SRC" "$BIN_DST" "CLI"
link_one "$SKILL_SRC" "$SKILL_DST" "Skill"

if [ "$DRY_RUN" -eq 1 ]; then
  echo "Dry-run complete: no filesystem changes made."
else
  echo ""
  echo "Verification:"
  echo "  ${BIN_DST} status"
  echo "  ${BIN_DST} verify --fast"
  case ":${PATH:-}:" in
    *":${PREFIX}:"*) ;;
    *)
      echo ""
      echo "Note: ${PREFIX} is not currently in PATH. Add to your shell profile:"
      echo "  export PATH=\"${PREFIX}:\$PATH\""
      ;;
  esac
fi
