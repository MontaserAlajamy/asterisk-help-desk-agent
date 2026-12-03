#!/usr/bin/env python3
"""Engineer softphone for tests: REGISTER as 2001, auto-answer incoming INVITEs (180 + 200 with SDP), play a WAV over
RTP/PCMU, record what it hears, answer OPTIONS, handle BYE and re-REGISTER.
Usage: sipanswer.py --user 2001 --password X --wav /tmp/engineer.wav --rec /tmp/engineer_heard.wav --max-seconds 120
Writes the recording when the call ends (BYE) or at --max-seconds; exits after one call (--calls N for more)."""
import argparse, random, re, socket, struct, sys, time, wave
sys.path.insert(0, __import__("os").path.dirname(__file__))
from sipcall import Sip, lin2ulaw, ulaw2lin

def hdr(t, name):
    m = re.search(rf"^{name}:[ \t]*(.*?)\r?$", t, re.M | re.I); return m.group(1).strip() if m else ""

def reply(sip, t, addr, code, text, extra="", body="", totag=None):
    vias = "".join(f"Via: {v}\r\n" for v in re.findall(r"^Via:[ \t]*(.*?)\r?$", t, re.M | re.I))
    to = hdr(t, "To")
    if totag and "tag=" not in to: to += f";tag={totag}"
    rr = "".join(f"Record-Route: {v}\r\n" for v in re.findall(r"^Record-Route:[ \t]*(.*?)\r?$", t, re.M | re.I))
    ct = "Content-Type: application/sdp\r\n" if body else ""
    m = (f"SIP/2.0 {code} {text}\r\n{vias}{rr}From: {hdr(t,'From')}\r\nTo: {to}\r\nCall-ID: {hdr(t,'Call-ID')}\r\n"
         f"CSeq: {hdr(t,'CSeq')}\r\nContact: <sip:{sip.user}@127.0.0.1:{sip.lport}>\r\n{extra}{ct}Content-Length: {len(body)}\r\n\r\n{body}")
    sip.s.sendto(m.encode(), addr)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=5060)
    p.add_argument("--user", default="2001"); p.add_argument("--password", required=True)
    p.add_argument("--wav", required=True); p.add_argument("--rec", default="/tmp/engineer_heard.wav")
    p.add_argument("--lport", type=int, default=5071); p.add_argument("--max-seconds", type=float, default=120)
    p.add_argument("--ring", type=float, default=1.0, help="seconds of 180 Ringing before 200")
    p.add_argument("--speak-after", type=float, default=1.0); p.add_argument("--calls", type=int, default=1)
    a = p.parse_args()
    sip = Sip(a.host, a.port, a.user, a.password, a.lport); sip.s.settimeout(0.02)
    sip.s.settimeout(5)
    r = sip.authed("REGISTER", f"sip:{a.host}", f"sip:{a.user}@{a.host}", "Expires: 300\r\n")
    print("REGISTER ->", r.splitlines()[0], flush=True); assert " 200" in r.splitlines()[0]
    wf = wave.open(a.wav); assert wf.getframerate() == 8000
    pcm = wf.readframes(wf.getnframes()); ulaw = bytes(lin2ulaw(x) for x in struct.unpack(f"<{len(pcm)//2}h", pcm))
    rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rtp.bind(("127.0.0.1", 0)); rtp.settimeout(0.005)
    rport = rtp.getsockname()[1]
    sdp = (f"v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\nm=audio {rport} RTP/AVP 0 101\r\n"
           "a=rtpmap:0 PCMU/8000\r\na=rtpmap:101 telephone-event/8000\r\na=sendrecv\r\n")
    sip.s.settimeout(0.005)
    heard = bytearray(); dest = None; incall = False; ringing_until = None; pending = None
    t_start = time.time(); t_ans = n = 0; done = 0
    seq, ssrc = random.getrandbits(15), random.getrandbits(32); mytag = f"{random.getrandbits(32):x}"
    while time.time() - t_start < a.max_seconds and done < a.calls:
        try:
            d, addr = sip.s.recvfrom(65535); t = d.decode(errors="replace"); first = t.splitlines()[0]
            if first.startswith("INVITE"):
                print("INVITE from", hdr(t, "From"), flush=True)
                reply(sip, t, addr, 180, "Ringing", totag=mytag)
                pending = (t, addr); ringing_until = time.time() + a.ring
                mm = re.search(r"m=audio (\d+)", t); ip = re.search(r"c=IN IP4 (\S+)", t).group(1)
                dest = (ip, int(mm.group(1)))
            elif first.startswith("ACK"):
                print("ACK received: call up", flush=True)
            elif first.startswith("BYE"):
                reply(sip, t, addr, 200, "OK"); print("BYE received", flush=True)
                incall = False; done += 1; heard_end = True
                if done < a.calls: heard = heard
            elif first.startswith("CANCEL"):
                reply(sip, t, addr, 200, "OK"); print("CANCEL", flush=True); pending = None; incall = False
            elif first.startswith(("OPTIONS", "NOTIFY")):
                reply(sip, t, addr, 200, "OK")
        except socket.timeout: pass
        if pending and time.time() >= ringing_until:
            reply(sip, pending[0], pending[1], 200, "OK", body=sdp, totag=mytag)
            print("answered 200 OK", flush=True)
            pending = None; incall = True; t_ans = time.time(); n = 0
        if incall:
            while t_ans + a.speak_after + n * 0.02 <= time.time():
                chunk = ulaw[n*160:(n+1)*160]; chunk += b"\xff" * (160 - len(chunk))
                rtp.sendto(struct.pack("!BBHII", 0x80, 0, (seq + n) & 0xFFFF, (n*160) & 0xFFFFFFFF, ssrc) + chunk, dest); n += 1
        try:
            while True:
                d, _ = rtp.recvfrom(2048)
                if len(d) > 12 and (d[1] & 0x7F) == 0 and incall: heard += d[12:]
        except socket.timeout: pass
    out = wave.open(a.rec, "wb"); out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
    out.writeframes(struct.pack(f"<{len(heard)}h", *[ulaw2lin(b) for b in heard])); out.close()
    print(f"engineer heard {len(heard)/8000:.1f} s of audio -> {a.rec}", flush=True)
if __name__ == "__main__": main()
