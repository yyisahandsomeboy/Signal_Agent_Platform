#!/bin/sh
# Launch DeepSeek Harness (tui / headless / web) wired to Signal_Agent_Platform MCP.
set -eu
umask 077
export DSH_TELEMETRY_DISABLED=1

project=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
known_dsh_app="$HOME/Desktop/LuoYu/Project/Deepseek_harness/app"
known_node_bin="$HOME/.local/opt/node-v24.22.3-linux-x64/bin"
if [ -d "$known_node_bin" ]; then PATH="$known_node_bin:$PATH"; export PATH; fi
if [ -z "${DSH_HOME:-}" ] && [ -d "$known_dsh_app/state" ]; then
  DSH_HOME="$known_dsh_app/state"; export DSH_HOME
fi

if [ -n "${DSH_BIN:-}" ]; then harness=$DSH_BIN
elif command -v dsh >/dev/null 2>&1; then harness=$(command -v dsh)
elif [ -x "$known_dsh_app/node_modules/.bin/dsh" ]; then harness="$known_dsh_app/node_modules/.bin/dsh"
else echo 'Set DSH_BIN to the installed DeepSeek Harness executable.' >&2; exit 69; fi

python_bin=$(command -v "${SIGNAL_PYTHON:-python3}")
api_url="${SIGNAL_PLATFORM_API:-http://127.0.0.1:18765}"
mode=${1:-tui}
if [ "$#" -gt 0 ]; then shift; fi

rendered=$("$python_bin" -B - "$project" "$api_url" "$mode" <<'PY'
import hashlib, json, os, pathlib, sys, tempfile

root = pathlib.Path(sys.argv[1])
text = (root / "dsh/platform.cordis.patch.yml.in").read_text(encoding="utf-8")
if sys.argv[3] == "headless":
    text += "\n- id: credentials\n  disabled: false\n- id: authorization\n  disabled: false\n- id: deepseek-account\n  disabled: false\n"
for key, value in {
    "__PYTHON__": sys.executable,
    "__MCP_SERVER__": str(root / "core/mcp_server.py"),
    "__API__": sys.argv[2],
    "__AUDIT__": str(root / "dsh/.runtime/tool-events.jsonl"),
}.items():
    text = text.replace('"' + key + '"', json.dumps(value, ensure_ascii=False))
folder = root / "dsh/.runtime"
folder.mkdir(mode=0o700, exist_ok=True)
target = folder / ("platform-" + hashlib.sha256(text.encode()).hexdigest()[:16] + ".cordis.patch.yml")
with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as fh:
    fh.write(text)
os.replace(fh.name, target)
print(target)
PY
)

cd "$project/dsh"
case "$mode" in
  tui) exec "$harness" --profile "${SIGNAL_DSH_TUI_PROFILE:-dsh-tui}" --patch "$rendered" "$@" ;;
  headless) exec "$harness" --profile headless --patch "$rendered" "$@" ;;
  web) exec "$harness" web --patch "$rendered" --no-open "$@" ;;
  *) echo 'Usage: launch_dsh.sh {tui|headless|web} [DSH arguments...]' >&2; exit 64 ;;
esac
