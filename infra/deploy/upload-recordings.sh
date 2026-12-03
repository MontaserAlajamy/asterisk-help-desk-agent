#!/bin/bash
# Move finished call recordings to S3 (s3://<bucket>/recordings/YYYY/MM/DD/<id>.wav). A file still being written
# (changed in the last 2 minutes) is left for the next run. Run by the ai-support-line-recordings timer, and with
# --all by ai-support-line-recordings-flush at shutdown (no call is active then), so nothing stays on the host.
set -euo pipefail
. /etc/ai-support-line/upload.env # BUCKET, AWS_REGION
dir=/srv/ai-support-line/recordings
age=(-mmin +2)
[ "${1:-}" = --all ] && age=()
find "$dir" -maxdepth 1 -type f -name '*.wav' "${age[@]}" -print0 | while IFS= read -r -d '' f; do
  day=$(date -u -r "$f" +%Y/%m/%d)
  aws s3 mv --only-show-errors --region "$AWS_REGION" "$f" "s3://$BUCKET/recordings/$day/$(basename "$f")"
done
