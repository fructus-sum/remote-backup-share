"""Downloads a Keeper's logs like a browser would, for the web integration test.

usage: logs_client.py BASE JAR KEEPER_ID RANGE OUT_DIR
Prints "STATUS <code>", "TYPE <content type>" and "FILE <content disposition>". A zip is unpacked
to OUT_DIR (only its two known members) with "MEMBERS <names>"; a page is printed as it is.
"""

import http.client
import io
import re
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlencode, urlsplit

base, jar, keeper, wanted, out = sys.argv[1:]
parts = urlsplit(base)
cookie = Path(jar).read_text().strip()
path = f"/logs/{keeper}"


def ask(method: str, body: str | None = None):
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=240)
    headers = {"Host": parts.netloc, "Cookie": cookie, "Origin": base}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body, headers)
    reply = conn.getresponse()
    return reply, reply.read()


_, page = ask("GET")
token = re.search(rb'name="token" value="([^"]+)"', page)
fields = {"action": "download", "range": wanted, "token": token[1].decode() if token else ""}
reply, data = ask("POST", urlencode(fields))
print("STATUS", reply.status)
print("TYPE", reply.getheader("Content-Type"))
print("FILE", reply.getheader("Content-Disposition"))
if reply.getheader("Content-Type") == "application/zip":
    archive = zipfile.ZipFile(io.BytesIO(data))
    print("MEMBERS", " ".join(sorted(archive.namelist())))
    Path(out).mkdir(parents=True, exist_ok=True)
    for name in ("keeper.txt", "backup-program.txt"):
        (Path(out) / name).write_bytes(archive.read(name))
else:
    print(data.decode("utf-8", "replace"))
