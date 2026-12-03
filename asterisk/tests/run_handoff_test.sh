#!/usr/bin/env bash
# Hand-off: 1001 dials 100, asks for a person, gateway says next=queue, queue rings 2001 (auto-answer client), both talk.
# Needs: Asterisk (install.sh), helpdesk :8080, gateway :8090 (Piper is enough).
set -euo pipefail
cd "$(dirname "$0")/.."; [ -f .env ] && . ./.env
ROOT="$(cd .. && pwd)"
mkwav() { (cd "$ROOT" && uv run python -c "
import wave
from voice_agent.speech import Speaker
sp=Speaker(); pcm=b'\0'*(8000*2*7)+sp.say('Can I talk to a person please?','en')
pcm+=b'\0'*max(0,8000*2*27-len(pcm))+sp.say('Hi engineer, my laptop cannot connect to the VPN.','en')
w=wave.open('/tmp/human.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(pcm); w.close()
pcm=sp.say('Hello, this is the engineer. How can I help you?','en')
w=wave.open('/tmp/engineer.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(pcm); w.close()" 2>/dev/null); }
# caller: asks for a person at 7 s, then talks to the engineer at 27 s; engineer: speaks 1 s after answering
[ -f /tmp/human.wav ] && [ -f /tmp/engineer.wav ] || mkwav
OLD=$(curl -s localhost:8090/calls | python3 -c "import json,sys; print(' '.join(c['uuid'] for c in json.load(sys.stdin)))")
QL=/var/log/asterisk/queue_log; BEFORE=$(wc -l < $QL)
python3 tests/sipanswer.py --password "${SIP_PASS_2001:-change-me-2001}" --wav /tmp/engineer.wav --rec /tmp/engineer_heard.wav --max-seconds 100 > /tmp/engineer.log 2>&1 &
EP=$!; sleep 2
python3 tests/sipcall.py --user 1001 --password "${SIP_PASS_1001:-change-me-1001}" --dial 100 --wav /tmp/human.wav --seconds 50 --rec /tmp/caller_heard.wav
wait $EP || true
echo "--- engineer client"; cat /tmp/engineer.log
echo "--- queue_log (new lines)"; tail -n +$((BEFORE+1)) $QL
echo "--- gateway /calls (this call)"; OLD="$OLD" python3 -c "import json,os,sys,urllib.request; cs=[c for c in json.load(urllib.request.urlopen('http://127.0.0.1:8090/calls')) if c['uuid'] not in os.environ['OLD'].split()]; c=cs[0]; print(json.dumps({k:c.get(k) for k in ('uuid','language','turns','next_step')},indent=1))"
for f in /tmp/caller_heard.wav /tmp/engineer_heard.wav; do echo "--- $f"; ffmpeg -i $f -af volumedetect -f null - 2>&1 | grep -E "mean_volume|max_volume"; done
R=$(ls -t /var/spool/asterisk/monitor/*.wav | head -1); echo "--- recording $R"; ffprobe -v error -show_entries format=duration -of csv=p=0 "$R"
grep -q CONNECT <(tail -n +$((BEFORE+1)) $QL) && echo "PASS: CONNECT in queue_log" || { echo "FAIL: no CONNECT"; exit 1; }
echo "--- what each side heard (Whisper)"; (cd "$ROOT" && uv run python asterisk/tests/transcribe.py /tmp/engineer_heard.wav /tmp/caller_heard.wav 2>/dev/null)
