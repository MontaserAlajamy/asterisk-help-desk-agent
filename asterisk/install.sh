#!/usr/bin/env bash
# Idempotent: copies asterisk/etc/* into /etc/asterisk (secrets from .env), makes a self-signed WSS cert, restarts Asterisk.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
[ -f "$HERE/.env" ] && set -a && . "$HERE/.env" && set +a
SIP_PASS_1001="${SIP_PASS_1001:-change-me-1001}"
SIP_PASS_2001="${SIP_PASS_2001:-change-me-2001}"
SIP_PASS_WEBRTC="${SIP_PASS_WEBRTC:-change-me-webrtc}"
command -v asterisk >/dev/null || { echo "install asterisk first: apt-get install -y asterisk"; exit 1; }
mkdir -p /etc/asterisk/keys /var/spool/asterisk/monitor
if [ ! -f /etc/asterisk/keys/asterisk.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=${WSS_HOST:-localhost}" \
    -keyout /etc/asterisk/keys/asterisk.key -out /etc/asterisk/keys/asterisk.pem 2>/dev/null
fi
# Debian ships the English prompts under /usr/share/asterisk/sounds but Asterisk looks in /var/lib/asterisk/sounds
[ -d /var/lib/asterisk/sounds/en ] || ln -sfn /usr/share/asterisk/sounds/en /var/lib/asterisk/sounds/en
chown -R asterisk:asterisk /etc/asterisk/keys /var/spool/asterisk/monitor 2>/dev/null || true
chmod 640 /etc/asterisk/keys/asterisk.key
for f in "$HERE"/etc/*.conf; do
  b="$(basename "$f")"
  [ -f "/etc/asterisk/$b" ] && [ ! -f "/etc/asterisk/$b.orig" ] && cp "/etc/asterisk/$b" "/etc/asterisk/$b.orig"
  sed -e "s|@@SIP_PASS_1001@@|$SIP_PASS_1001|g" -e "s|@@SIP_PASS_2001@@|$SIP_PASS_2001|g" \
      -e "s|@@SIP_PASS_WEBRTC@@|$SIP_PASS_WEBRTC|g" -e "s|@@TRUNK_HOST@@|${TRUNK_HOST:-}|g" \
      -e "s|@@TRUNK_USER@@|${TRUNK_USER:-}|g" -e "s|@@TRUNK_PASS@@|${TRUNK_PASS:-}|g" "$f" > "/etc/asterisk/$b"
  chown asterisk:asterisk "/etc/asterisk/$b" 2>/dev/null || true; chmod 640 "/etc/asterisk/$b"
done
if pgrep -x asterisk >/dev/null; then asterisk -rx "core restart now" >/dev/null 2>&1 || true; sleep 3; fi
pgrep -x asterisk >/dev/null || { (service asterisk restart >/dev/null 2>&1 || asterisk -U asterisk -G asterisk) ; sleep 3; }
asterisk -rx "pjsip show endpoints" | head -20
