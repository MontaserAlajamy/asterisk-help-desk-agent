#!/bin/bash
# From an admin machine, once, right after the first `terraform apply` that switched the SSM parameters to write-only
# values: put back the value each parameter had before that apply (SSM keeps the parameter history), so the live
# keys and passwords do not change.
#   infra/deploy/restore-ssm.sh openrouter-api-key elevenlabs-api-key            # API keys: always
#   infra/deploy/restore-ssm.sh sip-pass-1001 sip-pass-2001 sip-pass-webrtc postgres-password start-token   # optional
# Values travel through a pipe, never on a command line or in the terminal.
set -euo pipefail
PREFIX=${SSM_PREFIX:-/ai-support-line}
[ $# -gt 0 ] || { sed -n '2,7p' "$0"; exit 2; }
for n in "$@"; do
  name="$PREFIX/$n"
  v=$(aws ssm get-parameter --name "$name" --query Parameter.Version --output text)
  if [ "$v" -le 1 ]; then echo "$name: no earlier version, left as is"; continue; fi
  aws ssm get-parameter --name "$name:$((v - 1))" --with-decryption --query Parameter.Value --output text |
    tr -d '\n' | aws ssm put-parameter --name "$name" --type SecureString --overwrite --value file:///dev/stdin \
      --query Version --output text >/dev/null
  echo "$name: restored version $((v - 1)) as version $((v + 1))"
done
