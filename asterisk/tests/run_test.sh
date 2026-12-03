#!/usr/bin/env bash
# Real SIP call 1001 -> 100 into the gateway. Needs: Asterisk installed (install.sh), gateway on :8090, /tmp/caller.wav.
set -euo pipefail
cd "$(dirname "$0")/.."; [ -f .env ] && . ./.env
[ -f /tmp/caller.wav ] || (cd .. && uv run python -c "from voice_agent.speech import Speaker; import wave; pcm=Speaker().say('Hi, my laptop cannot connect to the VPN','en'); w=wave.open('/tmp/caller.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(pcm); w.close()")
python3 tests/sipcall.py --user 1001 --password "${SIP_PASS_1001:-change-me-1001}" --dial 100 --wav /tmp/caller.wav --seconds 30 --rec /tmp/heard.wav
curl -s localhost:8090/calls | python3 -m json.tool | head -n 30
R=$(ls -t /var/spool/asterisk/monitor/*.wav | head -1); echo "recording $R"
ffprobe -v error -show_entries format=duration -of csv=p=0 "$R"; ffmpeg -i "$R" -af volumedetect -f null - 2>&1 | grep -E "mean_volume|max_volume"
tail -n 3 /var/log/asterisk/queue_log
