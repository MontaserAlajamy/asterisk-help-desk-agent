#!/bin/bash
# Deploy (or update) the AI support line on its EC2 server. Run as root on the server, from the project checkout:
#   sudo DOMAIN=voice.example.com BUCKET=<recordings bucket> bash infra/deploy/deploy.sh
# It reads the keys from SSM Parameter Store through the server's IAM role (nothing secret is passed in), writes .env
# (mode 600), the browser phone's config, the IMDS guard, the recording upload and active-call timers, and starts
# Asterisk + gateway/agent + Postgres + Caddy with docker compose. Logs go to CloudWatch (/ai-support-line).
# Safe to run again.
set -euo pipefail
: "${DOMAIN:?set DOMAIN}" "${BUCKET:?set BUCKET}"
PREFIX=${SSM_PREFIX:-/ai-support-line}
cd "$(dirname "$0")/../.."

imds() { curl -fsS -H "X-aws-ec2-metadata-token: $TOKEN" "http://169.254.169.254/latest/$1"; }
TOKEN=$(curl -fsS -X PUT -H "X-aws-ec2-metadata-token-ttl-seconds: 300" http://169.254.169.254/latest/api/token)
export AWS_REGION=$(imds meta-data/placement/region)
EXTERNAL_IP=$(imds meta-data/public-ipv4)
MAC=$(imds meta-data/mac)
LOCAL_NET=$(imds "meta-data/network/interfaces/macs/$MAC/vpc-ipv4-cidr-block")

# IMDS guard (same unit as user_data.sh): host-network containers running as non-root cannot reach 169.254.169.254
cat > /etc/systemd/system/ai-support-line-imds-guard.service <<'UNIT'
[Unit]
Description=Reject instance metadata (IMDS) for non-root users
Before=docker.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -C OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT 2>/dev/null || iptables -I OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT'
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable ai-support-line-imds-guard.service
iptables -C OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT 2>/dev/null ||
  iptables -I OUTPUT -d 169.254.169.254 -m owner ! --uid-owner 0 -j REJECT

if ! command -v aws >/dev/null; then   # AWS CLI v2 (not in Ubuntu 24.04's archive)
  curl -fsSL -o /tmp/awscli.zip https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip
  (cd /tmp && rm -rf aws && unzip -q awscli.zip && ./aws/install --update)
fi

param() { aws ssm get-parameter --region "$AWS_REGION" --with-decryption --name "$PREFIX/$1" --query Parameter.Value --output text; }
umask 077
{
  echo "OPENROUTER_API_KEY=$(param openrouter-api-key)"
  echo "ELEVENLABS_API_KEY=$(param elevenlabs-api-key)"
  echo "POSTGRES_PASSWORD=$(param postgres-password)"
  echo "SIP_PASS_1001=$(param sip-pass-1001)"
  echo "SIP_PASS_2001=$(param sip-pass-2001)"
  echo "SIP_PASS_WEBRTC=$(param sip-pass-webrtc)"
  echo "WSS_HOST=$DOMAIN"
  echo "DOMAIN=$DOMAIN"
  echo "EXTERNAL_IP=$EXTERNAL_IP"
  echo "LOCAL_NET=$LOCAL_NET"
  echo "AWS_REGION=$AWS_REGION"
} > .env
if grep -Eq '=(set-me|change-me)$' .env; then
  echo "a key in SSM is still a placeholder ('set-me' or 'change-me'): $(grep -E '=(set-me|change-me)$' .env | cut -d= -f1 | tr '\n' ' ')" >&2
  exit 1
fi

# The page's "Call the agent" button. Demo only: the WebRTC account can call the AI line and the engineers queue
# (no trunk, no outside numbers); the server is started on demand and stops itself when idle.
umask 022
cat > src/helpdesk/web/phone-config.js <<JS
window.PHONE_CONFIG = {
  wss: "wss://$DOMAIN/ws",
  domain: "$DOMAIN",
  user: "3001",
  password: "$(param sip-pass-webrtc)",
  extension: "100",
};
JS

# Recordings: a host folder, moved to S3 every minute and flushed at shutdown.
mkdir -p /srv/ai-support-line/recordings /etc/ai-support-line
printf 'BUCKET=%s\nAWS_REGION=%s\nIDLE_GRACE_MINUTES=%s\n' "$BUCKET" "$AWS_REGION" "${IDLE_GRACE_MINUTES:-120}" > /etc/ai-support-line/upload.env
install -m 755 infra/deploy/upload-recordings.sh /usr/local/bin/ai-support-line-upload
cat > /etc/systemd/system/ai-support-line-recordings.service <<UNIT
[Unit]
Description=Move finished call recordings to S3
[Service]
Type=oneshot
ExecStart=/usr/local/bin/ai-support-line-upload
UNIT
cat > /etc/systemd/system/ai-support-line-recordings.timer <<UNIT
[Unit]
Description=Move finished call recordings to S3 every minute
[Timer]
OnBootSec=2min
OnUnitActiveSec=1min
[Install]
WantedBy=timers.target
UNIT
cat > /etc/systemd/system/ai-support-line-recordings-flush.service <<UNIT
[Unit]
Description=Move all call recordings to S3 at shutdown
After=network-online.target docker.service
Wants=network-online.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=/usr/local/bin/ai-support-line-upload --all
TimeoutStopSec=300
[Install]
WantedBy=multi-user.target
UNIT

# Active calls, every minute: the idle alarm stops the server after var.auto_stop_idle_minutes without a call.
install -m 755 infra/deploy/active-calls.sh /usr/local/bin/ai-support-line-active-calls
cat > /etc/systemd/system/ai-support-line-active-calls.service <<UNIT
[Unit]
Description=Publish the number of active calls to CloudWatch (AiSupportLine/ActiveCalls)
[Service]
Type=oneshot
ExecStart=/usr/local/bin/ai-support-line-active-calls
UNIT
cat > /etc/systemd/system/ai-support-line-active-calls.timer <<UNIT
[Unit]
Description=Publish the number of active calls every minute
[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now ai-support-line-recordings.timer ai-support-line-recordings-flush.service \
  ai-support-line-active-calls.timer

COMPOSE=(docker compose -p ai-support-line -f docker-compose.yml -f infra/deploy/docker-compose.aws.yml)
docker builder prune -af --filter until=24h >/dev/null 2>&1 || true   # a 20 GB disk fills after a few builds
"${COMPOSE[@]}" build
"${COMPOSE[@]}" up -d --wait db
# Keep the database password equal to SSM (POSTGRES_PASSWORD only applies to a new volume; this makes rotation work).
# Sent on stdin over the container's local socket, so it never appears in a process list.
printf "ALTER USER helpdesk PASSWORD '%s';\n" "$(param postgres-password)" |
  "${COMPOSE[@]}" exec -T db psql -q -v ON_ERROR_STOP=1 -U helpdesk -d helpdesk >/dev/null
"${COMPOSE[@]}" up -d --remove-orphans
"${COMPOSE[@]}" ps
for i in $(seq 1 60); do curl -fsS http://127.0.0.1:8090/healthz >/dev/null 2>&1 && break; sleep 3; done
curl -fsS http://127.0.0.1:8090/healthz && echo
docker image prune -f >/dev/null 2>&1 || true   # images replaced by this build
echo "deployed: https://$DOMAIN (public IP $EXTERNAL_IP)"
