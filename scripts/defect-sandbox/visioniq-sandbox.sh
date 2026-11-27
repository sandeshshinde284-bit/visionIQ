#!/bin/sh
# VisionIQ DEFECT test room: the entry point of a project's test-room image (S11-02).
#
# Started by the cloud_run_job runner (src/VisionIQ.Intelligence/app/defect/cloud_runner.py) with
# the recipe as arguments. Any image can be a test room if it has sh, curl, tar, timeout and
# setpriv, and runs this script as root. The contract:
#
#   in    VISIONIQ_SANDBOX_BUCKET, VISIONIQ_SANDBOX_PREFIX  where input.tar.gz is, and results go
#         VISIONIQ_SANDBOX_TOKEN    read/create objects under that prefix only, about an hour
#         VISIONIQ_SANDBOX_TIMEOUT  seconds the command may run
#         VISIONIQ_SANDBOX_BASE     optional: the fix run's whole workspace (an object name);
#                                   input.tar.gz then holds only what differs from it
#   out   log.txt, output.tar.gz (the .visioniq-out folder), and result.json LAST:
#         {"exit_code": <int or null>, "timed_out": <bool>}
#
# The command runs as an unprivileged user (VISIONIQ_SANDBOX_UID, default 10001) without the
# token, so code under test can neither read it nor write a result of its own. Storage is reached
# through the private Google APIs address, so the room needs no internet.
set -u

bucket=${VISIONIQ_SANDBOX_BUCKET:?}
prefix=${VISIONIQ_SANDBOX_PREFIX:?}
limit=${VISIONIQ_SANDBOX_TIMEOUT:?}
token=${VISIONIQ_SANDBOX_TOKEN:?}
vip=${VISIONIQ_SANDBOX_GOOGLE_VIP:-199.36.153.8}
uid=${VISIONIQ_SANDBOX_UID:-10001}
home=${VISIONIQ_SANDBOX_HOME:-/home/sandbox}
work=/workspace
api=https://storage.googleapis.com
max_log=524288
scratch=$(mktemp -d)

fail() { echo "visioniq-sandbox: $1" >&2; exit 3; }
encoded() { printf '%s' "$prefix$1" | sed 's#/#%2F#g'; }
gcs() {
  curl -fsS --retry 3 --resolve "storage.googleapis.com:443:$vip" \
    -H "Authorization: Bearer $token" "$@"
}
upload() {
  gcs -X POST -H "Content-Type: application/octet-stream" --data-binary "@$2" \
    "$api/upload/storage/v1/b/$bucket/o?uploadType=media&name=$(encoded "$1")" >/dev/null
}

mkdir -p "$work" "$home" || fail "workspace could not be created"
base=${VISIONIQ_SANDBOX_BASE:-}
if [ -n "$base" ]; then
  gcs -o "$scratch/base.tar.gz" \
    "$api/storage/v1/b/$bucket/o/$(printf '%s' "$base" | sed 's#/#%2F#g')?alt=media" \
    || fail "base could not be downloaded"
  tar -xzf "$scratch/base.tar.gz" -C "$work" || fail "base could not be unpacked"
  rm -f "$scratch/base.tar.gz"
fi
gcs -o "$scratch/input.tar.gz" "$api/storage/v1/b/$bucket/o/$(encoded input.tar.gz)?alt=media" \
  || fail "input could not be downloaded"
tar -xzf "$scratch/input.tar.gz" -C "$work" || fail "input could not be unpacked"
rm -f "$scratch/input.tar.gz"
if [ -f "$work/.visioniq-deleted" ]; then
  while IFS= read -r gone; do
    case "$gone" in "" | /* | *..*) continue ;; esac
    rm -f -- "$work/$gone"
  done <"$work/.visioniq-deleted"
  rm -f "$work/.visioniq-deleted"
fi
chown -R "$uid:$uid" "$work" "$home" || fail "workspace could not be handed over"

cd "$work" || fail "workspace missing"
timeout --kill-after=15 "$limit" \
  env -u VISIONIQ_SANDBOX_TOKEN HOME="$home" \
  setpriv --reuid="$uid" --regid="$uid" --clear-groups -- "$@" \
  >"$scratch/log.txt" 2>&1
code=$?

timed_out=false
case $code in 124 | 137) timed_out=true ;; esac
if [ "$timed_out" = true ]; then exit_code=null; else exit_code=$code; fi

if [ "$(wc -c <"$scratch/log.txt")" -gt "$max_log" ]; then
  half=$((max_log / 2))
  { head -c "$half" "$scratch/log.txt"; printf '\n[... log truncated ...]\n'
    tail -c "$half" "$scratch/log.txt"; } >"$scratch/log.short"
  mv "$scratch/log.short" "$scratch/log.txt"
fi
upload log.txt "$scratch/log.txt" || fail "log could not be uploaded"

if [ -d "$work/.visioniq-out" ]; then
  tar -czf "$scratch/output.tar.gz" -C "$work/.visioniq-out" . \
    && upload output.tar.gz "$scratch/output.tar.gz" || fail "reports could not be uploaded"
fi

printf '{"exit_code": %s, "timed_out": %s}\n' "$exit_code" "$timed_out" >"$scratch/result.json"
upload result.json "$scratch/result.json" || fail "result could not be uploaded"
rm -rf "$scratch"
exit 0
