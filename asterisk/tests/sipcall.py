#!/usr/bin/env python3
"""Tiny stdlib SIP softphone for tests: REGISTER, INVITE, play a WAV (8 kHz mono 16-bit) over RTP/PCMU, record what we
hear, BYE. Usage: sipcall.py --user 1001 --password X --dial 100 --wav /tmp/caller.wav --seconds 40 --rec /tmp/heard.wav"""
import argparse, hashlib, random, re, socket, struct, time, wave, threading

def lin2ulaw(s):
    BIAS, CLIP = 0x84, 32635
    sign = 0x80 if s < 0 else 0
    s = min(abs(s), CLIP) + BIAS
    exp = 7
    m = 0x4000
    while exp > 0 and not (s & m):
        exp -= 1; m >>= 1
    return ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0F)) & 0xFF

def ulaw2lin(u):
    u = ~u & 0xFF
    t = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4)
    return (0x84 - t) if (u & 0x80) else (t - 0x84)

def digest(user, pw, realm, nonce, method, uri):
    h1 = hashlib.md5(f"{user}:{realm}:{pw}".encode()).hexdigest()
    h2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    return hashlib.md5(f"{h1}:{nonce}:{h2}".encode()).hexdigest()

class Sip:
    def __init__(a, host, port, user, pw, lport=5070):
        a.host, a.port, a.user, a.pw = host, port, user, pw
        a.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); a.s.bind(("127.0.0.1", lport)); a.s.settimeout(5)
        a.lport, a.callid, a.cseq, a.tag = lport, f"{random.getrandbits(48):x}@sipcall", 0, f"{random.getrandbits(32):x}"

    def msg(a, method, uri, to, extra="", body="", auth="", callid=None, totag="", cseq=None):
        if cseq is None: a.cseq += 1
        else: pass
        h = (f"{method} {uri} SIP/2.0\r\nVia: SIP/2.0/UDP 127.0.0.1:{a.lport};branch=z9hG4bK{random.getrandbits(40):x};rport\r\n"
             f"Max-Forwards: 70\r\nFrom: <sip:{a.user}@{a.host}>;tag={a.tag}\r\nTo: <{to}>{totag}\r\n"
             f"Call-ID: {callid or a.callid}\r\nCSeq: {cseq or a.cseq} {method}\r\nContact: <sip:{a.user}@127.0.0.1:{a.lport}>\r\n"
             f"User-Agent: sipcall-test\r\n{auth}{extra}Content-Length: {len(body)}\r\n\r\n{body}")
        a.s.sendto(h.encode(), (a.host, a.port))

    def recv(a, want_final=True):
        while True:
            d, _ = a.s.recvfrom(65535); t = d.decode(errors="replace")
            code = re.match(r"SIP/2.0 (\d+)", t)
            if code and want_final and int(code.group(1)) < 200: continue
            return t

    def authed(a, method, uri, to, extra="", body="", callid=None):
        a.msg(method, uri, to, extra, body, callid=callid); r = a.recv()
        if r.startswith("SIP/2.0 401") or r.startswith("SIP/2.0 407"):
            realm = re.search(r'realm="([^"]+)"', r).group(1); nonce = re.search(r'nonce="([^"]+)"', r).group(1)
            hdr = "Proxy-Authorization" if " 407" in r[:12] else "Authorization"
            if method == "INVITE": a.msg("ACK", uri, to, callid=callid, cseq=a.cseq)  # ack the failure
            dg = digest(a.user, a.pw, realm, nonce, method, uri)
            auth = f'{hdr}: Digest username="{a.user}", realm="{realm}", nonce="{nonce}", uri="{uri}", response="{dg}", algorithm=MD5\r\n'
            a.msg(method, uri, to, extra, body, auth=auth, callid=callid); r = a.recv()
        return r

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1"); p.add_argument("--port", type=int, default=5060)
    p.add_argument("--user", required=True); p.add_argument("--password", required=True)
    p.add_argument("--dial", required=True); p.add_argument("--wav", required=True)
    p.add_argument("--seconds", type=float, default=40); p.add_argument("--rec", default="/tmp/heard.wav")
    p.add_argument("--lport", type=int, default=5070)
    a = p.parse_args()
    sip = Sip(a.host, a.port, a.user, a.password, a.lport)
    uri = f"sip:{a.host}"
    r = sip.authed("REGISTER", uri, f"sip:{a.user}@{a.host}", "Expires: 300\r\n")
    print("REGISTER ->", r.splitlines()[0]); assert " 200" in r.splitlines()[0]
    rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); rtp.bind(("127.0.0.1", 0)); rtp.settimeout(0.01)
    rport = rtp.getsockname()[1]
    sdp = (f"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\nm=audio {rport} RTP/AVP 0 101\r\n"
           "a=rtpmap:0 PCMU/8000\r\na=rtpmap:101 telephone-event/8000\r\na=sendrecv\r\n")
    ruri = f"sip:{a.dial}@{a.host}"; cid = f"inv{random.getrandbits(40):x}@sipcall"
    r = sip.authed("INVITE", ruri, ruri, "Content-Type: application/sdp\r\n", sdp, callid=cid)
    print("INVITE ->", r.splitlines()[0]); assert " 200" in r.splitlines()[0], r
    totag = re.search(r"^To:.*?(;tag=[^\r\n;>]+)", r, re.M | re.I | re.S); totag = totag.group(1) if totag else ""
    m = re.search(r"m=audio (\d+)", r); ip = re.search(r"c=IN IP4 (\S+)", r).group(1); dest = (ip, int(m.group(1)))
    sip.msg("ACK", ruri, ruri, callid=cid, totag=totag, cseq=sip.cseq)
    wf = wave.open(a.wav); pcm = wf.readframes(wf.getnframes()); assert wf.getframerate() == 8000
    samples = struct.unpack(f"<{len(pcm)//2}h", pcm)
    ulaw = bytes(lin2ulaw(x) for x in samples)
    heard = bytearray(); seq, ts, ssrc = random.getrandbits(15), 0, random.getrandbits(32)
    t0 = time.time(); n = 0; end = t0 + a.seconds
    while time.time() < end:
        due = t0 + n * 0.02
        if time.time() >= due:
            chunk = ulaw[n*160:(n+1)*160]
            chunk = chunk + b"\xff" * (160 - len(chunk))  # silence after the wav
            rtp.sendto(struct.pack("!BBHII", 0x80, 0 if n else 0x80, (seq + n) & 0xFFFF, (ts + n*160) & 0xFFFFFFFF, ssrc) + chunk, dest)
            n += 1
        try:
            d, _ = rtp.recvfrom(2048)
            if len(d) > 12 and (d[1] & 0x7F) == 0: heard += d[12:]
        except socket.timeout: pass
    sip.msg("BYE", ruri, ruri, callid=cid, totag=totag)
    try: print("BYE ->", sip.recv().splitlines()[0])
    except socket.timeout: print("BYE: no reply")
    out = wave.open(a.rec, "wb"); out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
    out.writeframes(struct.pack(f"<{len(heard)}h", *[ulaw2lin(b) for b in heard])); out.close()
    print(f"heard {len(heard)/8000:.1f} s of audio from the call -> {a.rec}")
if __name__ == "__main__":
    main()
