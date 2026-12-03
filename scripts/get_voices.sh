#!/usr/bin/env bash
# Download the Piper voices (English + Arabic) into models/. Whisper downloads itself on first run.
set -euo pipefail
cd "$(dirname "$0")/.." && mkdir -p models && cd models
for v in en/en_US/lessac/medium/en_US-lessac-medium ar/ar_JO/kareem/medium/ar_JO-kareem-medium; do
  n=$(basename "$v")
  [ -f "$n.onnx" ] || curl -sSfL -o "$n.onnx" "https://huggingface.co/rhasspy/piper-voices/resolve/main/$v.onnx"
  [ -f "$n.onnx.json" ] || curl -sSfL -o "$n.onnx.json" "https://huggingface.co/rhasspy/piper-voices/resolve/main/$v.onnx.json"
done
echo "voices ready in $(pwd)"
