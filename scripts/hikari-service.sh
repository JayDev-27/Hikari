#!/usr/bin/env bash
# Run Hikari's core and phone bridge at login with macOS LaunchAgents.
# Usage: scripts/hikari-service.sh {install|uninstall|status|logs|restart}
set -euo pipefail

readonly CORE_LABEL="com.hikari.core"
readonly BRIDGE_LABEL="com.hikari.bridge"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd -P)"
CORE_DIR="$REPO_ROOT/core"
PLIST_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs/Hikari"
DOMAIN="gui/$(id -u)"
UV_PATH="${HIKARI_UV:-}"

usage() {
  cat <<'EOF'
Usage: scripts/hikari-service.sh <command>

Commands:
  install    Write both LaunchAgents and start the core and phone bridge now.
  uninstall  Stop both services and remove their LaunchAgents (keeps logs).
  status     Show whether the core and phone bridge are installed and running.
  logs       Follow both services' stdout and stderr logs.
  restart    Stop and start both services again.

The bridge reads its tokens from core/.env; they are never copied into a plist.
EOF
}

require_macos() {
  if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "hikari-service: this helper uses macOS LaunchAgents and only runs on macOS." >&2
    exit 1
  fi
  if ! command -v launchctl >/dev/null 2>&1; then
    echo "hikari-service: launchctl was not found on this Mac." >&2
    exit 1
  fi
}

xml_escape() {
  printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

plist_path() {
  printf '%s/%s.plist\n' "$PLIST_DIR" "$1"
}

write_plist() {
  local label="$1" binary="$2" name="$3" uv="$4"
  local plist tmp uv_xml core_xml path_xml out_xml err_xml
  plist="$(plist_path "$label")"
  tmp="$plist.tmp.$$"
  uv_xml="$(xml_escape "$uv")"
  core_xml="$(xml_escape "$CORE_DIR")"
  path_xml="$(xml_escape "$(dirname "$uv"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")"
  out_xml="$(xml_escape "$LOG_DIR/$name.out.log")"
  err_xml="$(xml_escape "$LOG_DIR/$name.err.log")"

  cat >"$tmp" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${uv_xml}</string>
    <string>--directory</string>
    <string>${core_xml}</string>
    <string>run</string>
    <string>${binary}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${core_xml}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${out_xml}</string>
  <key>StandardErrorPath</key>
  <string>${err_xml}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${path_xml}</string>
  </dict>
</dict>
</plist>
EOF
  mv -f "$tmp" "$plist"
}

is_loaded() {
  launchctl print "$DOMAIN/$1" >/dev/null 2>&1
}

bootout_service() {
  local label="$1"
  if is_loaded "$label"; then
    launchctl bootout "$DOMAIN/$label" >/dev/null 2>&1 || true
  fi
}

bootstrap_service() {
  local label="$1" plist
  plist="$(plist_path "$label")"
  bootout_service "$label"
  launchctl enable "$DOMAIN/$label" >/dev/null 2>&1 || true
  # launchd can briefly refuse a bootstrap right after a bootout; retry once.
  if ! launchctl bootstrap "$DOMAIN" "$plist"; then
    sleep 1
    launchctl bootstrap "$DOMAIN" "$plist"
  fi
}

service_status_line() {
  local label="$1" plist info pid
  plist="$(plist_path "$label")"
  if is_loaded "$label"; then
    info="$(launchctl print "$DOMAIN/$label" 2>/dev/null || true)"
    pid="$(printf '%s\n' "$info" | awk '/pid = / { print $3; exit }')"
    if [[ -n "$pid" ]]; then
      printf '%s: running (pid %s)\n' "$label" "$pid"
    else
      printf '%s: loaded (not running)\n' "$label"
    fi
  elif [[ -f "$plist" ]]; then
    printf '%s: installed (not loaded)\n' "$label"
  else
    printf '%s: not installed\n' "$label"
  fi
}

cmd_install() {
  require_macos
  if [[ -z "$UV_PATH" ]]; then
    UV_PATH="$(command -v uv || true)"
  fi
  if [[ -z "$UV_PATH" || ! -x "$UV_PATH" ]]; then
    echo "hikari-service: uv was not found. Install uv or set HIKARI_UV to its absolute path." >&2
    exit 1
  fi
  UV_PATH="$(cd "$(dirname "$UV_PATH")" && pwd -P)/$(basename "$UV_PATH")"
  if [[ ! -f "$CORE_DIR/.env" ]]; then
    echo "warning: $CORE_DIR/.env is missing; the bridge reads HIKARI_TELEGRAM_TOKEN / HIKARI_WHATSAPP_TOKEN from it." >&2
  fi
  mkdir -p "$PLIST_DIR" "$LOG_DIR"
  touch "$LOG_DIR/hikari-core.out.log" "$LOG_DIR/hikari-core.err.log" \
    "$LOG_DIR/hikari-bridge.out.log" "$LOG_DIR/hikari-bridge.err.log"
  write_plist "$CORE_LABEL" "hikari-core" "hikari-core" "$UV_PATH"
  write_plist "$BRIDGE_LABEL" "hikari-bridge" "hikari-bridge" "$UV_PATH"
  bootstrap_service "$CORE_LABEL"
  bootstrap_service "$BRIDGE_LABEL"
  echo "Installed and started the core and phone bridge at login."
  echo "Logs: $LOG_DIR"
  cmd_status
}

cmd_uninstall() {
  require_macos
  local label
  for label in "$CORE_LABEL" "$BRIDGE_LABEL"; do
    bootout_service "$label"
    rm -f "$(plist_path "$label")"
  done
  echo "Stopped both services and removed their LaunchAgents. Logs remain in $LOG_DIR."
}

cmd_status() {
  require_macos
  local label
  echo "Hikari login services"
  for label in "$CORE_LABEL" "$BRIDGE_LABEL"; do
    service_status_line "$label"
  done
}

cmd_logs() {
  require_macos
  mkdir -p "$LOG_DIR"
  touch "$LOG_DIR/hikari-core.out.log" "$LOG_DIR/hikari-core.err.log" \
    "$LOG_DIR/hikari-bridge.out.log" "$LOG_DIR/hikari-bridge.err.log"
  exec tail -n "${HIKARI_SERVICE_LOG_LINES:-50}" -f \
    "$LOG_DIR/hikari-core.out.log" "$LOG_DIR/hikari-core.err.log" \
    "$LOG_DIR/hikari-bridge.out.log" "$LOG_DIR/hikari-bridge.err.log"
}

cmd_restart() {
  require_macos
  local label
  for label in "$CORE_LABEL" "$BRIDGE_LABEL"; do
    if [[ ! -f "$(plist_path "$label")" ]]; then
      echo "hikari-service: $label is not installed. Run 'scripts/hikari-service.sh install' first." >&2
      exit 1
    fi
  done
  bootstrap_service "$CORE_LABEL"
  bootstrap_service "$BRIDGE_LABEL"
  echo "Restarted the core and phone bridge."
  cmd_status
}

if [[ $# -ne 1 ]]; then
  usage
  exit 2
fi

case "$1" in
  install) cmd_install ;;
  uninstall) cmd_uninstall ;;
  status) cmd_status ;;
  logs) cmd_logs ;;
  restart) cmd_restart ;;
  -h|--help|help) usage ;;
  *)
    echo "hikari-service: unknown command '$1'" >&2
    usage >&2
    exit 2
    ;;
esac
