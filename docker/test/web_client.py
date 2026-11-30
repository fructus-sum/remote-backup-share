"""A tiny browser stand-in for the web integration test (runs in a throw-away container).

usage: web_client.py BASE JAR METHOD PATH [key=value ...] [--token-from PATH] [--header Name:Value]
Prints "STATUS <code>", "TIME <seconds>", "COOKIE <set-cookie or ->", "LOCATION <...>", a blank
line, then the page. The cookie is kept in the file JAR. `--token-from PATH` first reads that
page and sends its form token as `token`.

WebSocket (the remote screen): web_client.py BASE JAR WS KEEPER_ID [options] [step ...]
  --ticket-from PAGE   read the one-time ticket from this page first (default /screen/KEEPER_ID)
  --ticket T           use this ticket as it is (to try a used or made-up one)
  --origin O | --no-origin | --no-cookie
Prints "WSSTATUS <code>" and "TICKET <ticket>"; when the upgrade works it plays the steps:
  send:TEXT (\\r, \\n, \\e and \\xHH are understood)   expect:TEXT (waits up to 20 s for it on the
  screen)   sleep:SECONDS   close
then prints "EXPECT <ok|fail> TEXT", "CLOSED <reason>" for a close message, and "SCREEN", then
the last of the screen's text with the control codes removed.
"""

import http.client
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit


def ws_main(base, jar, keeper, rest) -> int:
    import base64
    import json
    import os
    import select
    import socket
    import struct

    opts = {"origin": None, "cookie": True, "ticket": None, "from": f"/screen/{keeper}"}
    steps = []
    while rest:
        item = rest.pop(0)
        if item == "--ticket-from":
            opts["from"] = rest.pop(0)
        elif item == "--ticket":
            opts["ticket"] = rest.pop(0)
        elif item == "--origin":
            opts["origin"] = rest.pop(0)
        elif item == "--no-origin":
            opts["origin"] = ""
        elif item == "--no-cookie":
            opts["cookie"] = False
        else:
            steps.append(item)
    parts = urlsplit(base)
    cookie_file = Path(jar)
    cookie = cookie_file.read_text().strip() if cookie_file.exists() else ""
    ticket = opts["ticket"]
    if ticket is None:
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
        conn.request("GET", opts["from"], headers={"Host": parts.netloc, "Cookie": cookie})
        page = conn.getresponse().read().decode("utf-8")
        found = re.search(r'data-ticket="([^"]+)"', page)
        ticket = found[1] if found else "none"
    print(f"TICKET {ticket}")
    sock = socket.create_connection((parts.hostname, parts.port), timeout=20)
    origin = f"http://{parts.netloc}" if opts["origin"] is None else opts["origin"]
    lines = [
        f"GET /screen/{keeper}/ws?t={ticket} HTTP/1.1", f"Host: {parts.netloc}",
        "Upgrade: websocket", "Connection: Upgrade", "Sec-WebSocket-Version: 13",
        f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}",
    ]  # fmt: skip
    if origin:
        lines.append(f"Origin: {origin}")
    if cookie and opts["cookie"]:
        lines.append(f"Cookie: {cookie}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, buf = data.partition(b"\r\n\r\n")
    code = head.split(b" ")[1].decode() if b" " in head else "0"
    print(f"WSSTATUS {code}")
    if code != "101":
        return 0

    def frame(opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        hdr = (
            bytes([0x80 | opcode, 0x80 | n])
            if n < 126
            else bytes([0x80 | opcode, 0x80 | 126]) + struct.pack(">H", n)
        )
        return hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    screen, closed = b"", []

    def read_frames(wait):
        nonlocal buf, screen
        ready, _, _ = select.select([sock], [], [], wait)
        ended = False
        if ready:
            chunk = sock.recv(65536)
            if chunk:
                buf += chunk
            else:
                ended = True  # still read what arrived before the end (e.g. with the handshake)
        while len(buf) >= 2:
            op, n, pos = buf[0] & 0x0F, buf[1] & 0x7F, 2
            if n == 126:
                if len(buf) < 4:
                    break
                n, pos = struct.unpack(">H", buf[2:4])[0], 4
            elif n == 127:
                if len(buf) < 10:
                    break
                n, pos = struct.unpack(">Q", buf[2:10])[0], 10
            if len(buf) < pos + n:
                break
            body, buf = buf[pos : pos + n], buf[pos + n :]
            if op == 2:
                screen += body
            elif op == 1:
                try:
                    closed.append(json.loads(body).get("closed", "?"))
                except ValueError:
                    pass
            elif op == 8:
                closed.append("(close frame)")
                return False
        if ended:
            closed.append("(connection ended)")
        return not ended

    def text():
        plain = re.sub(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>]", b" ", screen)
        return plain.decode("utf-8", "replace")

    alive = True
    key_map = {}
    for step in steps:
        kind, _, arg = step.partition(":")
        if kind == "send":
            raw = arg.replace("\\e", "\\x1b").encode().decode("unicode_escape").encode("latin-1")
            sock.sendall(frame(2, raw))
        elif kind == "key":  # the bytes the key bar's button sends, read from the served script
            if not key_map:
                conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
                conn.request("GET", "/static/screen.js", headers={"Cookie": cookie})
                script = conn.getresponse().read().decode("utf-8")
                key_map.update(json.loads(re.search(r"var keys=(\{.*?\});", script)[1]))
            sock.sendall(frame(2, key_map[arg].encode()))
        elif kind == "sleep":
            end = time.time() + float(arg)
            while time.time() < end and alive:
                alive = read_frames(0.2)
        elif kind == "expect":
            end = time.time() + 20
            while arg not in text() and time.time() < end and alive:
                alive = read_frames(0.3)
            print(f"EXPECT {'ok' if arg in text() else 'fail'} {arg}")
        elif kind == "close":
            sock.sendall(frame(8, struct.pack(">H", 1000)))
            end = time.time() + 5
            while alive and time.time() < end:
                alive = read_frames(0.3)
    read_frames(0.5)
    for reason in closed:
        print(f"CLOSED {reason}")
    print("SCREEN")
    print(re.sub(r"[ \t]+", " ", text())[-3000:])
    return 0


def main() -> int:
    if len(sys.argv) > 4 and sys.argv[3] == "WS":
        return ws_main(sys.argv[1], sys.argv[2], sys.argv[4], sys.argv[5:])
    base, jar, method, path, *rest = sys.argv[1:]
    form, headers, token_from = {}, {}, None
    while rest:
        item = rest.pop(0)
        if item == "--token-from":
            token_from = rest.pop(0)
        elif item == "--header":
            name, _, value = rest.pop(0).partition(":")
            headers[name.strip()] = value.strip()
        else:
            key, _, value = item.partition("=")
            form[key] = value
    parts = urlsplit(base)
    cookie_file = Path(jar)
    cookie = cookie_file.read_text().strip() if cookie_file.exists() else ""

    def request(m, p, body=None, extra=None):
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
        head = {"Host": parts.netloc, **(extra or {})}
        if cookie:
            head["Cookie"] = cookie
        if body is not None:
            head["Content-Type"] = "application/x-www-form-urlencoded"
        start = time.time()
        conn.request(m, p, body, head)
        reply = conn.getresponse()
        return reply, reply.read().decode("utf-8"), time.time() - start

    if token_from:
        _, page, _ = request("GET", token_from)
        found = re.search(r'name="token" value="([^"]+)"', page)
        if found:
            form["token"] = found[1]
    body = urlencode(form) if method == "POST" else None
    reply, page, took = request(method, path, body, headers)
    set_cookie = reply.getheader("Set-Cookie")
    if set_cookie:
        pair = set_cookie.split(";")[0]
        cookie_file.write_text("" if pair.endswith("=") else pair)
    print(f"STATUS {reply.status}")
    print(f"TIME {took:.2f}")
    print(f"COOKIE {set_cookie or '-'}")
    print(f"LOCATION {reply.getheader('Location') or '-'}")
    print()
    print(page)
    return 0


sys.exit(main())
