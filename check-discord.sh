#!/usr/bin/env bash
# Run from any directory. Keep the hidden token prompt outside the log.
set +x
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 1
log=discord-check.log
seconds=30
if [[ ${1:-} == --send-test ]]; then
    log=discord-send-test.log
    seconds=90
fi
printf 'Discord check started. Results go to %s/%s\n' "$PWD" "$log" | tee "$log"
if [[ -f .env ]]; then
    source ./.env || exit 1
fi

printf 'Starting Python...\n' | tee -a "$log"
timeout "$seconds" .venv/bin/python -u -m newsbot.check_discord "$@" 2>&1 | tee -a "$log"
status=${PIPESTATUS[0]}
if [[ $status == 124 ]]; then
    printf 'Check timed out after %s seconds.\n' "$seconds" | tee -a "$log"
fi
printf 'Exit status: %s\n' "$status" | tee -a "$log"
exit "$status"
