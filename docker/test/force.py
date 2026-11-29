"""Test use only: runs inside the Sender during scripts/integration-pairing.sh and breaks one
thing for the Keeper called NAME, as soon as pairing has made it, so a failed pairing can be
checked for a full roll-back. usage: force.py <smb-password|writable-share|host-key> <name>"""

import json
import os
import subprocess
import sys
import time

mode, name = sys.argv[1], sys.argv[2]
APP = "/appdata"
OTHER_HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOtherOtherOtherOtherOtherOtherOtherOtherOth"


def keeper():
    try:
        for k in json.load(open(f"{APP}/keepers.json"))["keepers"]:
            if k["name"] == name:
                return k
    except (OSError, ValueError):
        pass
    return None


def sh(cmd, text=None):
    return subprocess.run(cmd, input=text, text=True, capture_output=True, check=False)


deadline = time.time() + 240
while time.time() < deadline:
    k = keeper()
    if k is None:
        time.sleep(0.2)
        continue
    if mode == "smb-password":
        if k["smb_user"] in sh(["pdbedit", "-L"]).stdout:
            time.sleep(1)
            sh(["smbpasswd", "-s", k["smb_user"]], "wrong-one\nwrong-one\n")
            break
    elif mode == "writable-share":
        conf = open("/etc/samba/smb.conf").read()
        if f"[{k['share']}]" in conf:
            os.makedirs("/tmp/wshare", exist_ok=True)
            open("/tmp/wshare/gocryptfs.diriv", "wb").write(b"0123456789abcdef")
            os.chmod("/tmp/wshare", 0o777)
            head, _, tail = conf.partition(f"[{k['share']}]")
            tail = tail.replace("path = /enc", "path = /tmp/wshare", 1)
            tail = tail.replace("read only = yes", "read only = no", 1)
            open("/etc/samba/smb.conf", "w").write(head + f"[{k['share']}]" + tail)
            sh(["smbcontrol", "smbd", "reload-config"])
            break
    elif mode == "host-key":
        data = json.load(open(f"{APP}/keepers.json"))
        for item in data["keepers"]:
            if item["name"] == name:
                item["ssh_host_key"] = OTHER_HOST_KEY
        json.dump(data, open(f"{APP}/keepers.json.tmp", "w"))
        os.replace(f"{APP}/keepers.json.tmp", f"{APP}/keepers.json")
        break
