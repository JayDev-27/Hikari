#!/bin/bash
# A/V sync regression check (§2.5: lips within ±40 ms of the audio heard).
# Launches the dev app with VITE_AVSYNC=1, which plays a calibrated burst turn
# (audible: ~6 s of short "a" buzzes) and logs an AVSYNC {json} line; prints it,
# quits the app, and exits 0 on pass / 1 on fail / 2 on no result.
#   pnpm -F desktop avsync             # WebAudio's reported output latency
#   pnpm -F desktop avsync --mic       # microphone hears the bursts (issue #28)
#   pnpm -F desktop avsync --mic --mic-device=BlackHole   # label or device id
# In mic mode, grant microphone permission on first use; the acoustic result is
# the pass/fail number and the reported-latency result is shown beside it. A
# macOS loopback device (BlackHole, Loopback) is an audio input too, so it works
# with --mic-device and gives the cleanest headphone measurement. Leave the
# stage's own mic closed (default push-to-talk) so it doesn't share the device.
cd "$(dirname "$0")/.." || exit 2

want_mic=0
mic_device=""
while [ $# -gt 0 ]; do
  case "$1" in
    --mic|-m) want_mic=1; shift ;;
    --mic-device=*) want_mic=1; mic_device="${1#--mic-device=}"; shift ;;
    --mic-device)
      want_mic=1
      if [ $# -ge 2 ]; then mic_device="$2"; shift 2; else shift; fi
      ;;
    *) shift ;;
  esac
done
[ "${AVSYNC_MIC:-}" = "1" ] && want_mic=1

log=$(mktemp -t hikari-avsync)
pkill -f "target/(debug|release)/desktop" 2>/dev/null
# shellcheck disable=SC1091
[ -f "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"
export VITE_AVSYNC=1
if [ "$want_mic" = 1 ]; then
  export VITE_AVSYNC_MIC=1
  [ -n "$mic_device" ] && export VITE_AVSYNC_MIC_DEVICE="$mic_device"
fi
pnpm tauri dev >"$log" 2>&1 &
runner=$!
result=""
for _ in $(seq 1 120); do
  result=$(grep -m1 -o 'AVSYNC {.*}' "$log")
  [ -n "$result" ] && break
  grep -q "avsync probe failed" "$log" && break
  sleep 1
done
pkill -f "target/debug/desktop" 2>/dev/null
kill "$runner" 2>/dev/null
wait "$runner" 2>/dev/null
if [ -z "$result" ]; then
  echo "no AVSYNC result; log: $log"
  grep -E "ERROR|probe failed|microphone" "$log" | tail -5
  exit 2
fi
echo "$result"
# Human-readable line beside the raw JSON: in mic mode the acoustic number is
# the headline and the reported-latency number is shown for comparison.
summary=$(node -e '
  try {
    const r = JSON.parse(process.argv[1].replace(/^AVSYNC /, ""));
    if (typeof r.meanMs !== "number") process.exit(0);
    const fmt = (label, x) => `${label} ${x.meanMs} ms (${x.pass ? "pass" : "fail"})`;
    if (r.reported) {
      console.log(fmt("reported:", r.reported));
      console.log(fmt("mic:     ", r));
      if (Number.isFinite(r.acoustic?.delayVsReportedMs)) {
        console.log(`mic heard bursts ${r.acoustic.delayVsReportedMs} ms later than WebAudio reported`);
      }
    } else {
      console.log(fmt("offset:  ", r));
    }
  } catch {}
' "$result" 2>/dev/null)
[ -n "$summary" ] && echo "$summary"
rm -f "$log"
case "$result" in 'AVSYNC {"pass":true'*) echo "✓ A/V sync within tolerance"; exit 0 ;; *) echo "✗ A/V sync out of tolerance"; exit 1 ;; esac
