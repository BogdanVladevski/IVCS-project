#!/usr/bin/env bash
# =============================================================================
#  Automate the backups with a systemd timer (the modern cron).
#
#    ./backup/install-timer.sh            install + start: backup every 10 minutes
#    ./backup/install-timer.sh remove     uninstall
#
#  Useful commands afterwards:
#    systemctl --user list-timers phoenix-backup.timer     when does it run next?
#    journalctl --user -u phoenix-backup.service -n 30     what did the last runs print?
#    systemctl --user start phoenix-backup.service         run it right now
# =============================================================================
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
dir=$HOME/.config/systemd/user

if [ "${1:-}" = remove ]; then
  systemctl --user disable --now phoenix-backup.timer 2>/dev/null || true
  rm -f "$dir/phoenix-backup.service" "$dir/phoenix-backup.timer"
  systemctl --user daemon-reload
  echo ">> timer removed"; exit 0
fi

mkdir -p "$dir"
cat > "$dir/phoenix-backup.service" <<EOF
[Unit]
Description=Operation Phoenix: back up the shop database to the KVM backup VM

[Service]
Type=oneshot
WorkingDirectory=$here
ExecStart=$here/backup/backup.sh
EOF

cat > "$dir/phoenix-backup.timer" <<EOF
[Unit]
Description=Operation Phoenix: database backup every 10 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=10min
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now phoenix-backup.timer
echo ">> installed. Next runs:"
systemctl --user list-timers phoenix-backup.timer --no-pager
