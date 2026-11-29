"""A tiny browser stand-in for the web integration test (runs in a throw-away container).

usage: web_client.py BASE JAR METHOD PATH [key=value ...] [--token-from PATH] [--header Name:Value]
Prints "STATUS <code>", "TIME <seconds>", "COOKIE <set-cookie or ->", "LOCATION <...>", a blank
line, then the page. The cookie is kept in the file JAR. `--token-from PATH` first reads that
page and sends its form token as `token`.
"""

import http.client
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit


def main() -> int:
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
