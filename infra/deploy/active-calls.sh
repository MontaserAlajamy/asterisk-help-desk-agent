#!/bin/bash
# Publish AiSupportLine/ActiveCalls (dimension InstanceId) for the idle auto-stop alarm. Run every minute by the
# ai-support-line-active-calls timer (installed by deploy.sh), as root: it needs IMDS and the docker socket.
set -euo pipefail
. /etc/ai-support-line/upload.env # AWS_REGION
container=ai-support-line-asterisk-1
if [ "$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null)" != true ]; then
  calls=0 # Asterisk is down: nobody can be on a call
else
  # "N active calls" in the output of: core show channels count
  calls=$(docker exec "$container" asterisk -rx 'core show channels count' | awk '/active call/ {print $1; exit}')
  [[ "$calls" =~ ^[0-9]+$ ]] || { echo "could not read the active call count" >&2; exit 1; }
fi
# Grace period after boot: report at least 1 for the whole idle window, so readings from before the last stop
# can never make the alarm stop a server that was just started.
grace_min=${IDLE_GRACE_MINUTES:-120}
up_min=$(awk '{print int($1 / 60)}' /proc/uptime)
if [ "$up_min" -lt "$grace_min" ] && [ "$calls" -lt 1 ]; then calls=1; fi
token=$(curl -fsS -X PUT -H "X-aws-ec2-metadata-token-ttl-seconds: 60" http://169.254.169.254/latest/api/token)
id=$(curl -fsS -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/instance-id)
aws cloudwatch put-metric-data --region "$AWS_REGION" --namespace AiSupportLine --metric-name ActiveCalls \
  --dimensions "InstanceId=$id" --unit Count --value "$calls"
