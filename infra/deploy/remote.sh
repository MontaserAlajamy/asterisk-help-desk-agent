#!/bin/bash
# From an admin machine (AWS CLI signed in, Terraform state reachable): deploy or update the server through SSM Run
# Command (no SSH, no port 22).
#   infra/deploy/remote.sh <domain>      e.g. voice.example.com, or <ip-with-dashes>.sslip.io with no DNS of your own
# Reads instance id and buckets from the Terraform outputs. The repo is private, so the code travels as a tarball of
# this checkout through the private artifacts bucket (code/ expires after a day); the server downloads it with its
# own IAM role (s3:GetObject on code/*), so no link or secret appears in the Run Command history.
set -euo pipefail
DOMAIN=${1:?usage: infra/deploy/remote.sh <domain>   (e.g. voice.example.com or <ip-with-dashes>.sslip.io)}
cd "$(dirname "$0")/../terraform"
ID=$(terraform output -raw instance_id)
BUCKET=$(terraform output -raw recordings_bucket)
CODE_BUCKET=$(terraform output -raw artifacts_bucket)
ALARM=$(terraform output -raw idle_alarm)
IP=$(terraform output -raw public_ip)

resolved=$(python3 -c 'import socket,sys
try: print(socket.gethostbyname(sys.argv[1]))
except OSError: print("")' "$DOMAIN")
if [ "$resolved" != "$IP" ]; then
  echo "warning: $DOMAIN resolves to '${resolved:-nothing}', not to the server's address $IP." >&2
  echo "         Caddy cannot get a certificate until it does. With no DNS record, use: ${IP//./-}.sslip.io" >&2
fi

state=$(aws ec2 describe-instances --instance-ids "$ID" --query 'Reservations[0].Instances[0].State.Name' --output text)
if [ "$state" = stopped ]; then
  aws ec2 start-instances --instance-ids "$ID" >/dev/null
  aws ec2 wait instance-running --instance-ids "$ID"
  # the idle alarm is still in ALARM from the last stop: reset it so the server stops again once idle
  aws cloudwatch put-metric-data --namespace AiSupportLine --metric-name ActiveCalls --dimensions "InstanceId=$ID" \
    --unit Count --value 1   # "in use" first, so old zero readings cannot stop the server again at once
  aws cloudwatch set-alarm-state --alarm-name "$ALARM" --state-value OK --state-reason "started by remote.sh"
fi
echo "waiting for $ID to be online in SSM..."
for _ in $(seq 1 60); do
  ping=$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$ID" \
    --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null || true)
  [ "$ping" = Online ] && break
  sleep 10
done
[ "$ping" = Online ] || { echo "$ID is not online in SSM after 10 minutes" >&2; exit 1; }

tgz=$(mktemp "${TMPDIR:-/tmp}/ai-support-line.XXXXXX")
trap 'rm -f "$tgz"' EXIT
tar -C ../.. --exclude=.git --exclude=web/config.js --exclude=.venv --exclude=out --exclude=models --exclude=.env \
  --exclude=phone-config.js --exclude=infra/terraform --exclude=__pycache__ --exclude=.pytest_cache \
  --exclude=.ruff_cache -czf "$tgz" .
aws s3 cp --only-show-errors "$tgz" "s3://$CODE_BUCKET/code/ai-support-line.tgz"

# The build can take longer than one Run Command call survives, so the deploy runs detached on the server
# (log /var/log/ai-support-line-deploy.log, exit code in .rc) and short commands poll it.
script=$(cat <<EOF
set -eo pipefail
cloud-init status --wait >/dev/null || true
if ! command -v aws >/dev/null; then
  curl -fsSL -o /tmp/awscli.zip https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip
  (cd /tmp && rm -rf aws && unzip -q awscli.zip && ./aws/install --update)
fi
mkdir -p /opt/ai-support-line
cd /opt/ai-support-line
aws s3 cp --only-show-errors "s3://$CODE_BUCKET/code/ai-support-line.tgz" - | tar -xz
rm -f /var/log/ai-support-line-deploy.rc
nohup bash -c 'DOMAIN=$DOMAIN BUCKET=$BUCKET bash infra/deploy/deploy.sh > /var/log/ai-support-line-deploy.log 2>&1; echo \$? > /var/log/ai-support-line-deploy.rc' >/dev/null 2>&1 &
EOF
)
run() { # run a short shell command on the server, print its output
  local c cid st
  c="echo $(printf '%s' "$1" | base64 | tr -d '\n') | base64 -d | bash"
  cid=$(aws ssm send-command --instance-ids "$ID" --document-name AWS-RunShellScript --timeout-seconds 600 \
    --parameters "$(python3 -c 'import json,sys;print(json.dumps({"commands":[sys.argv[1]],"executionTimeout":["600"]}))' "$c")" \
    --query Command.CommandId --output text)
  while :; do
    st=$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$ID" --query Status --output text 2>/dev/null || echo Pending)
    case $st in Success | Failed | Cancelled | TimedOut) break ;; esac
    sleep 5
  done
  aws ssm get-command-invocation --command-id "$cid" --instance-id "$ID" --query StandardOutputContent --output text
}
echo "deploy on $ID ($IP) for https://$DOMAIN"
run "$script" >/dev/null
rc=""
for _ in $(seq 1 120); do # up to 30 minutes
  sleep 15
  rc=$(run "cat /var/log/ai-support-line-deploy.rc 2>/dev/null")
  rc=${rc//[[:space:]]/}
  [ -n "$rc" ] && break
done
run "tail -40 /var/log/ai-support-line-deploy.log"
[ "$rc" = 0 ]
