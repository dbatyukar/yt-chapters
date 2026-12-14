#!/usr/bin/env bash
# yt-chapters installer for Linux and macOS.
#
#   ./install.sh                     isolated environment, latest dependencies (default)
#   ./install.sh --system-packages   reuse Python packages already installed in the system
#                                    (torch first of all); only missing ones are installed
#   ./install.sh --update            upgrade yt-chapters and all dependencies
#   ./install.sh --uninstall
#
# Works from a git checkout or piped from the web:
#   curl -LsSf https://raw.githubusercontent.com/dbatyukar/yt-chapters/main/install.sh | bash
set -euo pipefail

REPO="git+https://github.com/dbatyukar/yt-chapters.git"
PREFIX="${YT_CHAPTERS_HOME:-$HOME/.local/share/yt-chapters}"
BIN_DIR="${YT_CHAPTERS_BIN:-$HOME/.local/bin}"
VENV="$PREFIX/venv"
PYTHON=""
MODE=install
SYSTEM=0

usage() {
    echo "usage: install.sh [--system-packages] [--python PY] [--update | --uninstall]"
    echo "env: YT_CHAPTERS_HOME (default ~/.local/share/yt-chapters), YT_CHAPTERS_BIN (default ~/.local/bin)"
    exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --system-packages) SYSTEM=1 ;;
        --python) PYTHON="$2"; shift ;;
        --update) MODE=update ;;
        --uninstall) MODE=uninstall ;;
        -h|--help) usage ;;
        *) echo "unknown option: $1" >&2; usage 1 ;;
    esac
    shift
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

if [[ $MODE == uninstall ]]; then
    rm -rf "$PREFIX"
    rm -f "$BIN_DIR/yt-chapters"
    say "removed $PREFIX and $BIN_DIR/yt-chapters (models stay in ~/.cache/gigaam)"
    exit 0
fi

# source: this checkout if we are run from one, otherwise the GitHub repository
SRC="$REPO"
if [[ -n "${BASH_SOURCE[0]:-}" && -f "$(dirname "${BASH_SOURCE[0]}")/pyproject.toml" ]]; then
    HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    grep -q '^name = "yt-chapters"' "$HERE/pyproject.toml" && SRC="$HERE"
fi

# external tools the pipeline calls
for t in ffmpeg ffprobe; do
    command -v "$t" >/dev/null || die "$t not found; install ffmpeg with your package manager first"
done
command -v deno >/dev/null || command -v node >/dev/null || command -v bun >/dev/null ||
    warn "no JavaScript runtime (deno, node or bun): yt-dlp needs one for YouTube, see https://github.com/yt-dlp/yt-dlp/wiki/EJS"

HAVE_UV=0
command -v uv >/dev/null && HAVE_UV=1

# 1. virtual environment
if [[ ! -x "$VENV/bin/python" ]]; then
    mkdir -p "$PREFIX"
    if [[ $SYSTEM == 1 ]]; then
        PY="${PYTHON:-$(command -v python3 || true)}"
        [[ -n "$PY" ]] || die "python3 not found"
        say "creating $VENV on $PY with access to system packages"
        if [[ $HAVE_UV == 1 ]]; then
            uv venv -q --system-site-packages --python "$PY" "$VENV"
        else
            "$PY" -m venv --system-site-packages "$VENV"
        fi
    elif [[ $HAVE_UV == 1 ]]; then
        # gigaam pins onnxruntime, which lags behind the newest Python; 3.12 is safe
        say "creating $VENV (Python ${PYTHON:-3.12}, downloaded by uv if needed)"
        uv venv -q --python "${PYTHON:-3.12}" "$VENV"
    else
        PY="${PYTHON:-$(command -v python3 || true)}"
        [[ -n "$PY" ]] || die "python3 not found (or install uv: https://docs.astral.sh/uv/)"
        say "creating $VENV on $PY (uv not found, using venv + pip)"
        "$PY" -m venv "$VENV"
    fi
fi
"$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' ||
    die "Python 3.10+ is required in $VENV"

# 2. packages
extra="[torch]"
if [[ $SYSTEM == 1 ]] && "$VENV/bin/python" -c 'import torch' 2>/dev/null; then
    say "using system torch $("$VENV/bin/python" -c 'import torch; print(torch.__version__)')"
    extra=""
fi
if [[ "$SRC" == git+* ]]; then spec="yt-chapters$extra @ $SRC"; else spec="$SRC$extra"; fi

say "installing $spec"
if [[ $HAVE_UV == 1 ]]; then
    up=()
    # --upgrade: newest versions; --reinstall-package: pick up new commits of yt-chapters
    [[ $MODE == update ]] && up=(--upgrade --refresh --reinstall-package yt-chapters)
    # auto: torch wheels matching the installed NVIDIA driver (or CPU wheels without one)
    # gigaam pins onnxruntime/onnx 1.23/1.19 (no wheels for Python 3.14+); they are only
    # used for ONNX export, which yt-chapters does not need, so the pins are relaxed
    overrides="$(mktemp)"
    trap 'rm -f "$overrides"' EXIT
    printf 'onnxruntime>=1.23\nonnx>=1.19\n' > "$overrides"
    VIRTUAL_ENV="$VENV" uv pip install -q --torch-backend auto --overrides "$overrides" \
        "${up[@]}" "$spec"
else
    "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info >= (3, 14))' ||
        die "Python 3.14+ needs uv (https://docs.astral.sh/uv/) or --python python3.12"
    up=()
    [[ $MODE == update ]] && up=(--upgrade --upgrade-strategy eager)
    "$VENV/bin/pip" install -q --upgrade pip
    "$VENV/bin/pip" install -q "${up[@]}" "$spec"
    [[ $MODE == update ]] && "$VENV/bin/pip" install -q --force-reinstall --no-deps "$SRC"
fi

# 3. command
mkdir -p "$BIN_DIR"
ln -sf "$VENV/bin/yt-chapters" "$BIN_DIR/yt-chapters"
say "installed: $("$BIN_DIR/yt-chapters" --version)"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) warn "$BIN_DIR is not in PATH; add it to your shell profile" ;;
esac
