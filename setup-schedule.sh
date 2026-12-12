#!/usr/bin/env bash
# Install an encrypted credential and a per-user timer without root access.
set +x
set -eo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
root=$PWD
configdir="${XDG_CONFIG_HOME:-$HOME/.config}"
units="$configdir/systemd/user"
data="$configdir/newsbot"
mkdir -p "$units" "$data"
if [[ -f .env ]]; then
    source ./.env
fi
if [[ -z "${DISCORD_BOT_TOKEN:-}" ]]; then
    read -r -s -p "Discord bot token: " DISCORD_BOT_TOKEN
    printf '\n'
    export DISCORD_BOT_TOKEN
fi
: "${DISCORD_JOBS_CHANNEL_ID:?Set the jobs channel ID in .env}"
.venv/bin/python -u -m newsbot.check_discord
tmp=$(mktemp -d "$data/setup.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
printf %s "$DISCORD_BOT_TOKEN" | systemd-creds encrypt --user --name=discord.token - "$tmp/token.cred"
unset DISCORD_BOT_TOKEN
cat > "$tmp/newsbot.service" <<EOF
[Unit]
Description=Collect, evaluate and post news and junior jobs

[Service]
Type=oneshot
WorkingDirectory=$root
Environment=DISCORD_NEWS_CHANNEL_ID=$DISCORD_NEWS_CHANNEL_ID
Environment=DISCORD_JOBS_CHANNEL_ID=$DISCORD_JOBS_CHANNEL_ID
LoadCredentialEncrypted=discord.token:$data/token.cred
ExecStart="$root/.venv/bin/python" -u -m newsbot.cycle
TimeoutStartSec=3h
UMask=0077
EOF
cat > "$tmp/newsbot.timer" <<'EOF'
[Unit]
Description=Run Newsbot every four hours

[Timer]
OnCalendar=*-*-* 00/4:00:00
Persistent=true
Unit=newsbot.service

[Install]
WantedBy=timers.target
EOF
systemd-analyze --user verify "$tmp/newsbot.service" "$tmp/newsbot.timer"
mv "$tmp/token.cred" "$data/"
mv "$tmp/newsbot.service" "$tmp/newsbot.timer" "$units/"
systemctl --user daemon-reload
systemctl --user enable --now newsbot.timer
systemctl --user list-timers newsbot.timer --no-pager
