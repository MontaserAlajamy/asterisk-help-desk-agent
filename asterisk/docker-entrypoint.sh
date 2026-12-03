#!/usr/bin/env bash
# Render the config from the environment (passwords never live in the image), make a TLS cert for WSS, run Asterisk.
set -euo pipefail
mkdir -p /etc/asterisk/keys /var/spool/asterisk/monitor
if [ ! -f /etc/asterisk/keys/asterisk.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=${WSS_HOST:-localhost}" \
    -keyout /etc/asterisk/keys/asterisk.key -out /etc/asterisk/keys/asterisk.pem 2>/dev/null
fi
[ -d /var/lib/asterisk/sounds/en ] || ln -sfn /usr/share/asterisk/sounds/en /var/lib/asterisk/sounds/en
# escape a value for the replacement side of sed s|...|...|: backslash, the | delimiter and &
esc() { printf '%s' "$1" | sed -e 's/[\\|&]/\\&/g'; }
p1001=$(esc "${SIP_PASS_1001:?set SIP_PASS_1001}")
p2001=$(esc "${SIP_PASS_2001:?set SIP_PASS_2001}")
pweb=$(esc "${SIP_PASS_WEBRTC:?set SIP_PASS_WEBRTC}")
thost=$(esc "${TRUNK_HOST:-}")
tuser=$(esc "${TRUNK_USER:-}")
tpass=$(esc "${TRUNK_PASS:-}")
for f in /opt/callcentre/etc/*.conf; do
  sed -e "s|@@SIP_PASS_1001@@|${p1001}|g" -e "s|@@SIP_PASS_2001@@|${p2001}|g" \
      -e "s|@@SIP_PASS_WEBRTC@@|${pweb}|g" -e "s|@@TRUNK_HOST@@|${thost}|g" \
      -e "s|@@TRUNK_USER@@|${tuser}|g" -e "s|@@TRUNK_PASS@@|${tpass}|g" "$f" > "/etc/asterisk/$(basename "$f")"
done
# On a cloud VM (private address behind a public/Elastic IP): tell PJSIP and ICE the public address, or calls connect
# without audio. EXTERNAL_IP = the public IP, LOCAL_NET = the VPC range (e.g. 172.31.0.0/16).
if [ -n "${EXTERNAL_IP:-}" ]; then
  nat="external_media_address=${EXTERNAL_IP}\nexternal_signaling_address=${EXTERNAL_IP}\nlocal_net=${LOCAL_NET:-172.16.0.0/12}"
  sed -i -e "s|^protocol=udp$|protocol=udp\n${nat}|" -e "s|^protocol=wss$|protocol=wss\n${nat}|" /etc/asterisk/pjsip.conf
  # the source address of the default route (host networking: the VM's private address, not a Docker bridge)
  private_ip=$(ip route get 1 | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
  printf '\n[ice_host_candidates]\n%s => %s\n' "$private_ip" "$EXTERNAL_IP" >> /etc/asterisk/rtp.conf
fi
chown -R asterisk:asterisk /etc/asterisk /var/spool/asterisk /var/lib/asterisk /var/log/asterisk /var/run/asterisk 2>/dev/null || true
exec asterisk -f -U asterisk -G asterisk
