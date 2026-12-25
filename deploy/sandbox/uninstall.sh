#!/bin/sh
# Removes what install.sh added, but not nerdctl and Kata: other programs may use them. Run with sudo.
set -eu
[ "$(id -u)" = 0 ] || { echo "run this with sudo" >&2; exit 1; }
systemctl disable --now consuly-sandbox || true
rm -f /etc/systemd/system/consuly-sandbox.service
rm -rf /usr/local/lib/consuly-sandbox /run/consuly-sandbox
systemctl daemon-reload
nerdctl="/usr/local/bin/nerdctl --namespace consuly-sandbox"
for id in $($nerdctl ps --all --quiet); do $nerdctl rm --force "$id"; done
for id in $($nerdctl images --quiet | sort -u); do $nerdctl rmi --force "$id"; done
/usr/local/bin/nerdctl namespace remove consuly-sandbox || true
if getent group consuly-sandbox >/dev/null; then groupdel consuly-sandbox; fi
echo "Removed. nerdctl and Kata are still in /usr/local/bin and /opt/kata."
