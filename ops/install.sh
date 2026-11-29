#!/usr/bin/env sh
# POSIX installer for Crapload CLI:
#   curl -fsSL https://<domain>/install.sh | sh
set -eu

CRAPLOAD_VERSION="${CRAPLOAD_VERSION:-latest}"
CRAPLOAD_INSTALL_DIR="${CRAPLOAD_INSTALL_DIR:-$HOME/.crapload}"
CRAPLOAD_REPO="${CRAPLOAD_REPO:-https://github.com/spaceCabbage/crapload.git}"
FROM_GIT="${CRAPLOAD_FROM_GIT:-1}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: install.sh [OPTIONS]

Install the Crapload CLI directly from GitHub (default) or PyPI via uv / Python >=3.13.

Options:
  --version <ver>   Install a specific tag/branch/version (default: latest / main)
  --dir <path>      Install directory for fallback venv (default: ~/.crapload)
  --repo <url>      Git repository URL (default: https://github.com/spaceCabbage/crapload.git)
  --from-git        Install directly from git repository (default)
  --from-pypi       Install from PyPI package index instead of GitHub
  --dry-run         Print installation commands without executing
  -h, --help        Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --version)
      CRAPLOAD_VERSION="${2:-}"
      [ -n "$CRAPLOAD_VERSION" ] || { echo "ERROR: --version requires a value" >&2; exit 1; }
      shift
      ;;
    --dir)
      CRAPLOAD_INSTALL_DIR="${2:-}"
      [ -n "$CRAPLOAD_INSTALL_DIR" ] || { echo "ERROR: --dir requires a value" >&2; exit 1; }
      shift
      ;;
    --repo)
      CRAPLOAD_REPO="${2:-}"
      [ -n "$CRAPLOAD_REPO" ] || { echo "ERROR: --repo requires a value" >&2; exit 1; }
      shift
      ;;
    --from-git)
      FROM_GIT=1
      ;;
    --from-pypi)
      FROM_GIT=0
      ;;
    --dry-run)
      DRY_RUN=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

if [ -t 1 ]; then
  C_BOLD='\033[1m'
  C_GREEN='\033[32m'
  C_CYAN='\033[36m'
  C_YELLOW='\033[33m'
  C_RESET='\033[0m'
else
  C_BOLD=''
  C_GREEN=''
  C_CYAN=''
  C_YELLOW=''
  C_RESET=''
fi

run_step() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

printf '%bCrapload Installer%b\n' "$C_BOLD" "$C_RESET"

# 1. Verify Python >= 3.13
PYTHON_BIN=""
for candidate in python3.14 python3.13 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)' 2>/dev/null; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ] && ! command -v uv >/dev/null 2>&1; then
  printf '%bERROR:%b Python >= 3.13 or uv is required.\n' "$C_YELLOW" "$C_RESET" >&2
  exit 1
fi

if [ "$FROM_GIT" -eq 1 ]; then
  PKG_SPEC="git+${CRAPLOAD_REPO}"
  if [ "$CRAPLOAD_VERSION" != "latest" ]; then
    PKG_SPEC="${PKG_SPEC}@${CRAPLOAD_VERSION}"
  fi
elif [ "$CRAPLOAD_VERSION" = "latest" ]; then
  PKG_SPEC="crapload"
else
  PKG_SPEC="crapload==${CRAPLOAD_VERSION}"
fi

# 2. Install via uv tool install (preferred) or isolated venv fallback
if command -v uv >/dev/null 2>&1; then
  printf '%b->%b Installing %s via uv...\n' "$C_CYAN" "$C_RESET" "$PKG_SPEC"
  if [ -n "$PYTHON_BIN" ]; then
    run_step uv tool install --force --python "$PYTHON_BIN" "$PKG_SPEC"
  else
    run_step uv tool install --force --python ">=3.13" "$PKG_SPEC"
  fi
else
  printf '%b->%b Installing %s into %s/venv...\n' "$C_CYAN" "$C_RESET" "$PKG_SPEC" "$CRAPLOAD_INSTALL_DIR"
  VENV_DIR="${CRAPLOAD_INSTALL_DIR}/venv"
  run_step mkdir -p "$CRAPLOAD_INSTALL_DIR" "$HOME/.local/bin"
  run_step "$PYTHON_BIN" -m venv "$VENV_DIR"
  run_step "${VENV_DIR}/bin/pip" install --upgrade pip
  run_step "${VENV_DIR}/bin/pip" install --upgrade "$PKG_SPEC"
  run_step ln -sf "${VENV_DIR}/bin/crapload" "$HOME/.local/bin/crapload"
fi

# 3. Check optional tools
printf '\n%bEnvironment checks:%b\n' "$C_BOLD" "$C_RESET"
for tool in bun docker git; do
  if command -v "$tool" >/dev/null 2>&1; then
    printf '  %b[OK]%b   %s\n' "$C_GREEN" "$C_RESET" "$tool"
  else
    printf '  %b[WARN]%b %s not found (optional)\n' "$C_YELLOW" "$C_RESET" "$tool"
  fi
done

printf '\n%bDone! Next steps:%b\n' "$C_GREEN" "$C_RESET"
printf '  export PATH="$HOME/.local/bin:$PATH"\n'
printf '  crapload new my-app\n'
printf '  cd my-app\n'
printf '  crapload dev\n'
