"""Transcribe 8 kHz WAVs with the gateway's Whisper (proof of who heard what). Usage: uv run python transcribe.py a.wav b.wav"""
import sys
import wave, numpy as np
from faster_whisper import WhisperModel
m=WhisperModel("small",device="cpu",compute_type="int8")
for f in sys.argv[1:]:
    w=wave.open(f); a=np.frombuffer(w.readframes(w.getnframes()),dtype=np.int16).astype(np.float32)/32768
    a=np.interp(np.arange(0,len(a),0.5),np.arange(len(a)),a).astype(np.float32)  # 8k->16k
    segs,_=m.transcribe(a,language="en")
    print(f,[(round(s.start,1),s.text.strip()) for s in segs])
