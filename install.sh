#!/usr/bin/env bash
set -euo pipefail

# FormNote one-click symlink installer
# Links:
#   bin/formnote    -> ${FORMNOTE_BIN_DIR:-$HOME/.local/bin}/formnote
#   skill/formnote  -> ${FORMNOTE_SKILLS_DIR:-$HOME/.agents/skills}/formnote

resolve_path() {
  local target="$1"
  local dir
  local hops=0
  while [ -L "$target" ]; do
    hops=$((hops + 1))
    [ "$hops" -le 40 ] || return 1
    dir="$(cd -P "$(dirname "$target")" 2>/dev/null && pwd)" || return 1
    target="$(readlink "$target")"
    case "$target" in
      /*) ;;
      *) target="$dir/$target" ;;
    esac
  done
  if [ -d "$target" ]; then
    (cd -P "$target" 2>/dev/null && pwd)
  elif [ -e "$target" ]; then
    dir="$(cd -P "$(dirname "$target")" 2>/dev/null && pwd)" || return 1
    printf '%s/%s\n' "$dir" "$(basename "$target")"
  else
    return 1
  fi
}

SELF_REAL="$(resolve_path "${BASH_SOURCE[0]}")"
REPO_ROOT="$(cd -P "$(dirname "$SELF_REAL")" && pwd)"

CLI_SRC="$REPO_ROOT/bin/formnote"
SKILL_SRC="$REPO_ROOT/skill/formnote"

BIN_DIR="${FORMNOTE_BIN_DIR:-$HOME/.local/bin}"
SKILLS_DIR="${FORMNOTE_SKILLS_DIR:-$HOME/.agents/skills}"
# Strip trailing slash unless root "/"
[ "$BIN_DIR" != "/" ] && BIN_DIR="${BIN_DIR%/}"
[ "$SKILLS_DIR" != "/" ] && SKILLS_DIR="${SKILLS_DIR%/}"

CLI_DST="$BIN_DIR/formnote"
SKILL_DST="$SKILLS_DIR/formnote"

usage() {
  cat <<'EOF'
Usage: ./install.sh [--check | --uninstall | --help]

Idempotent symlink deployment for FormNote global CLI and Agent Skill.

Options:
  (default)     Create/update symlinks for bin/formnote and skill/formnote
  --check       Verify both symlinks exist, point to this repo, and CLI is executable
  --uninstall   Remove symlinks pointing to this repo (never deletes non-repo files)
  -h, --help    Show this help message

Environment variables:
  FORMNOTE_BIN_DIR     Target directory for CLI symlink (default: $HOME/.local/bin)
  FORMNOTE_SKILLS_DIR  Target directory for Skill symlink (default: $HOME/.agents/skills)
EOF
}

path_contains_dir() {
  local dir="$1"
  local dir_real=""
  dir_real="$(resolve_path "$dir" 2>/dev/null || true)"
  local old_ifs="$IFS"
  IFS=':'
  local entry entry_real
  for entry in ${PATH:-}; do
    [ -z "$entry" ] && continue
    [ "$entry" != "/" ] && entry="${entry%/}"
    if [ "$entry" = "$dir" ]; then
      IFS="$old_ifs"
      return 0
    fi
    if [ -n "$dir_real" ]; then
      entry_real="$(resolve_path "$entry" 2>/dev/null || true)"
      if [ -n "$entry_real" ] && [ "$entry_real" = "$dir_real" ]; then
        IFS="$old_ifs"
        return 0
      fi
    fi
  done
  IFS="$old_ifs"
  return 1
}

warn_if_not_in_path() {
  if ! path_contains_dir "$BIN_DIR"; then
    cat <<EOF

[WARN] "$BIN_DIR" is not currently in your PATH.
       Add the following line to your shell profile (~/.bashrc or ~/.zshrc):
         export PATH="$BIN_DIR:\$PATH"
       Then restart your shell or run: source ~/.bashrc
EOF
  fi
}

verify_sources() {
  if [ ! -f "$CLI_SRC" ]; then
    echo "[ERROR] Missing CLI entrypoint: $CLI_SRC" >&2
    return 1
  fi
  if [ ! -x "$CLI_SRC" ]; then
    echo "[ERROR] CLI entrypoint is not executable: $CLI_SRC" >&2
    return 1
  fi
  if [ ! -d "$SKILL_SRC" ] || [ ! -f "$SKILL_SRC/SKILL.md" ]; then
    echo "[ERROR] Missing Agent Skill directory or SKILL.md: $SKILL_SRC" >&2
    return 1
  fi
  return 0
}

check_no_non_symlink_conflict() {
  local dst="$1"
  local label="$2"
  if [ -e "$dst" ] && [ ! -L "$dst" ]; then
    echo "[ERROR] Refusing to overwrite existing non-symlink $label at: $dst" >&2
    echo "        Move or remove it manually, then re-run ./install.sh." >&2
    return 1
  fi
  return 0
}

do_install() {
  verify_sources

  local conflict=0
  check_no_non_symlink_conflict "$CLI_DST" "CLI target" || conflict=1
  check_no_non_symlink_conflict "$SKILL_DST" "Skill target" || conflict=1
  if [ "$conflict" -ne 0 ]; then
    return 1
  fi

  mkdir -p "$BIN_DIR" "$SKILLS_DIR"
  ln -sfn "$CLI_SRC" "$CLI_DST"
  ln -sfn "$SKILL_SRC" "$SKILL_DST"

  echo "[OK] Linked CLI:   $CLI_DST -> $CLI_SRC"
  echo "[OK] Linked Skill: $SKILL_DST -> $SKILL_SRC"

  warn_if_not_in_path
  return 0
}

check_one_link() {
  local dst="$1"
  local expected_src="$2"
  local label="$3"

  if [ ! -L "$dst" ]; then
    if [ -e "$dst" ]; then
      echo "[FAIL] $label exists but is not a symlink: $dst" >&2
    else
      echo "[FAIL] $label symlink is missing: $dst" >&2
    fi
    return 1
  fi

  local resolved_dst resolved_src
  resolved_src="$(resolve_path "$expected_src" 2>/dev/null || true)"
  resolved_dst="$(resolve_path "$dst" 2>/dev/null || true)"

  if [ -z "$resolved_dst" ]; then
    echo "[FAIL] $label symlink is broken: $dst -> $(readlink "$dst")" >&2
    return 1
  fi

  if [ "$resolved_dst" != "$resolved_src" ]; then
    echo "[FAIL] $label symlink points elsewhere: $dst -> $resolved_dst (expected $resolved_src)" >&2
    return 1
  fi

  echo "[OK] $label: $dst -> $resolved_dst"
  return 0
}

do_check() {
  local status=0

  if ! verify_sources; then
    status=1
  fi
  check_one_link "$CLI_DST" "$CLI_SRC" "CLI" || status=1
  check_one_link "$SKILL_DST" "$SKILL_SRC" "Skill" || status=1

  if [ "$status" -eq 0 ]; then
    warn_if_not_in_path
    echo "FormNote symlink health check passed."
  else
    echo "FormNote symlink health check failed." >&2
  fi
  return "$status"
}

uninstall_one_link() {
  local dst="$1"
  local expected_src="$2"
  local label="$3"

  if [ ! -L "$dst" ]; then
    if [ -e "$dst" ]; then
      echo "[SKIP] $label is not a symlink (preserved): $dst"
    else
      echo "[SKIP] $label not installed: $dst"
    fi
    return 0
  fi

  local resolved_src resolved_dst raw_target
  resolved_src="$(resolve_path "$expected_src" 2>/dev/null || true)"
  resolved_dst="$(resolve_path "$dst" 2>/dev/null || true)"
  raw_target="$(readlink "$dst")"

  if [ -n "$resolved_src" ] && { [ "$resolved_dst" = "$resolved_src" ] || [ "$raw_target" = "$expected_src" ]; }; then
    rm "$dst"
    echo "[OK] Removed $label symlink: $dst"
  else
    echo "[SKIP] $label symlink points to another target (preserved): $dst -> $raw_target"
  fi
  return 0
}

do_uninstall() {
  uninstall_one_link "$CLI_DST" "$CLI_SRC" "CLI"
  uninstall_one_link "$SKILL_DST" "$SKILL_SRC" "Skill"
  return 0
}

MODE="install"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --install)
      MODE="install"
      ;;
    --check)
      MODE="check"
      ;;
    --uninstall)
      MODE="uninstall"
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

case "$MODE" in
  install)
    do_install
    ;;
  check)
    do_check
    ;;
  uninstall)
    do_uninstall
    ;;
esac
