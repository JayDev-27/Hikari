#!/usr/bin/env bash
# Build the self-contained core runtime that ships inside Hikari.app (M8 sidecar; DECISIONS 2026-12-10).
#
#   scripts/build_core_runtime.sh [--force] [--out DIR]
#
# Produces DIR (default build/core-runtime/hikari-core/):
#   python/           python-build-standalone CPython 3.12 (installed by uv), with the core and every locked
#                     dependency of `uv sync --extra speech` (no dev group) in its own site-packages; no venv,
#                     so the folder can move anywhere (it ends up in Hikari.app/Contents/Resources/).
#   bin/hikari-core   launcher: sets PYTHONHOME and runs `python -m hikari_core`. core_supervisor.rs prefers it.
#   BUILD-INFO        what went in (Python version, lock hash), read by the up-to-date check below.
#
# Needs uv (build machine only; the built app doesn't). Never copies model weights: the core downloads Hima-ASR,
# Kokoro and the turn-taking models into the Hugging Face cache on first run, and pulls the Ollama model.
# Re-runs are skipped while core/uv.lock, core/pyproject.toml, core/hikari_core/ and this script are unchanged.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/build/core-runtime/hikari-core"
FORCE=0
PY_VERSION="3.12"
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1 ;;
    --out) OUT="$2"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$(uname -s)" != "Darwin" ] || [ "$(uname -m)" != "arm64" ]; then
  echo "build_core_runtime: Apple silicon macOS only (MLX speech engines)" >&2
  exit 1
fi
command -v uv >/dev/null || { echo "build_core_runtime: needs uv (https://docs.astral.sh/uv/)" >&2; exit 1; }

# Fingerprint of everything that goes into the runtime.
STAMP="$( { cat "$ROOT/core/uv.lock" "$ROOT/core/pyproject.toml" "$0";
           find "$ROOT/core/hikari_core" -type f \( -name '*.py' -o -name '*.json' -o -name '*.md' \) | LC_ALL=C sort | xargs cat; } \
         | shasum -a 256 | cut -c1-16)"
if [ "$FORCE" = 0 ] && [ -x "$OUT/bin/hikari-core" ] && grep -q "^stamp=$STAMP$" "$OUT/BUILD-INFO" 2>/dev/null; then
  echo "core runtime up to date ($OUT, $(du -sh "$OUT" | cut -f1))"
  exit 0
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/hikari-core-runtime.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/hikari-core"
mkdir -p "$STAGE/bin"

echo "→ python-build-standalone CPython $PY_VERSION (via uv)"
uv python install --quiet --install-dir "$WORK/pythons" --no-bin "$PY_VERSION"
PYDIR="$(find "$WORK/pythons" -maxdepth 1 -type d -name "cpython-$PY_VERSION*-macos-aarch64-none" | head -1)"
[ -n "$PYDIR" ] || { echo "build_core_runtime: uv didn't install CPython $PY_VERSION" >&2; exit 1; }
mv "$PYDIR" "$STAGE/python"
PY="$STAGE/python/bin/python$PY_VERSION"
rm -f "$STAGE/python/lib/python$PY_VERSION/EXTERNALLY-MANAGED"
FULL_VERSION="$("$PY" -c 'import platform; print(platform.python_version())')"

echo "→ locked dependencies (uv sync --extra speech, no dev group)"
uv export --quiet --project "$ROOT/core" --frozen --no-dev --extra speech --no-emit-project --no-hashes \
  --format requirements-txt -o "$WORK/requirements.txt"
# --link-mode copy: real files, not hardlinks/clones into uv's cache.
uv pip install --quiet --python "$PY" --link-mode copy -r "$WORK/requirements.txt"
uv pip install --quiet --python "$PY" --link-mode copy --no-deps --reinstall "$ROOT/core"

echo "→ trimming"
SP="$STAGE/python/lib/python$PY_VERSION/site-packages"
STD="$STAGE/python/lib/python$PY_VERSION"
# Parts of the standard library and packages the core never imports at run time (~150 MB).
rm -rf "$STD/test" "$STD/idlelib" "$STD/tkinter" "$STD/turtledemo" "$STD/ensurepip" "$STD/lib2to3" \
       "$STD/lib-dynload/_tkinter"*.so "$STD"/config-*/libpython*.a \
       "$STAGE/python/lib/libtcl"* "$STAGE/python/lib/libtk"* "$STAGE/python/lib/tcl"* "$STAGE/python/lib/tk"* \
       "$STAGE/python/lib/itcl"* "$STAGE/python/lib/thread"* "$STAGE/python/lib/pkgconfig" \
       "$STAGE/python/share" "$STAGE/python/include"
rm -rf "$SP"/torch/include "$SP"/torch/share/cmake "$SP"/torch/bin/protoc* "$SP"/torch/test \
       "$SP"/onnxruntime/tools "$SP"/onnxruntime/transformers "$SP"/onnxruntime/datasets \
       "$SP"/mlx/include "$SP"/mlx/share "$SP"/pip "$SP"/pip-* "$SP"/setuptools/_vendor/*/tests
find "$STAGE" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$SP" -mindepth 2 -type d -name tests -prune -exec rm -rf {} +
find "$STAGE" -name '*.pyc' -delete
# Scripts in python/bin hard-code the build path in their #! line; the app only runs the interpreter.
find "$STAGE/python/bin" -type f ! -name "python$PY_VERSION" -delete
find "$STAGE/python/bin" -type l -delete

echo "→ bytecode"
# unchecked-hash: valid regardless of file times (the bundler doesn't keep them), and Python never rewrites them
# (it mustn't write into a signed .app; the launcher also sets PYTHONDONTWRITEBYTECODE).
"$PY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$STD" "$SP" >/dev/null 2>&1 || true

cat > "$STAGE/bin/hikari-core" <<'LAUNCHER'
#!/bin/sh
# Hikari's core, bundled (scripts/build_core_runtime.sh). Arguments go to `hikari-core` (see core/README.md).
HERE="$(cd "$(dirname "$0")/.." && pwd -P)"
export PYTHONHOME="$HERE/python"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
unset PYTHONPATH VIRTUAL_ENV
export HIKARI_BUNDLED=1
exec "$HERE/python/bin/python3.12" -s -m hikari_core "$@"
LAUNCHER
chmod +x "$STAGE/bin/hikari-core"

cat > "$STAGE/BUILD-INFO" <<INFO
stamp=$STAMP
python=$FULL_VERSION
built=$(date -u +%Y-%m-%dT%H:%M:%SZ)
packages=$(grep -cv '^\s*#' "$WORK/requirements.txt")
INFO

echo "→ smoke test"
# With an empty environment, as a GUI app's child gets (no uv, no repo on PATH).
env -i HOME="$HOME" PATH=/usr/bin:/bin "$STAGE/bin/hikari-core" --help >/dev/null
env -i HOME="$HOME" PATH=/usr/bin:/bin PYTHONHOME="$STAGE/python" "$PY" -s -c \
  'import hikari_core.server, kokoro, mlx_whisper, mlx.core, onnxruntime, misaki.en, en_core_web_sm, espeakng_loader'
# Hindi goes through espeak-ng, which silently ignores a data path of 160+ bytes (engines/espeak_path.py).
env -i HOME="$HOME" PATH=/usr/bin:/bin PYTHONHOME="$STAGE/python" "$PY" -s -c '
from hikari_core.engines.espeak_path import ensure_short
ensure_short()
from kokoro import KPipeline
assert KPipeline(lang_code="h", repo_id="hexgrad/Kokoro-82M", model=False).g2p("नमस्ते")[0]' >"$WORK/hindi.log" 2>&1 \
  || { tail -5 "$WORK/hindi.log" >&2; echo "build_core_runtime: Hindi G2P (espeak-ng) failed in the built runtime" >&2; exit 1; }

mkdir -p "$(dirname "$OUT")"
rm -rf "$OUT"
mv "$STAGE" "$OUT"
echo "core runtime ready: $OUT ($(du -sh "$OUT" | cut -f1), Python $FULL_VERSION)"
