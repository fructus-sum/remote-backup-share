"""Test use only: a stand-in for a Keeper's file-names service, run inside the Sender on the
Sender's own tunnel address. It answers every request with a safety-stop list full of bad
paths, so the web page can be checked for its plain fallback. usage: standin_names.py ADDRESS"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

BAD = {
    "stops": [
        {
            "id": "sender-20261129T170000Z",
            "job": "sender",
            "created": "2026-11-29T17:00:00Z",
            "counts": {"modified": 4, "deleted": 0},
            "paths": [
                "../../etc/passwd",
                "/etc/passwd",
                "a" * 3000,
                "WafNg2dpjPBC7tEHrmJvqw/qCEtV3CPSpitk-pCVwDWYA",
                "<script>alert(1)</script>",
                7,
            ],
        }
    ]
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        data = json.dumps(BAD).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


open("/tmp/standin.pid", "w").write(str(os.getpid()))
HTTPServer((sys.argv[1], 8091), Handler).serve_forever()
