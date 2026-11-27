"""Opens the Keeper's remote screen over SSH on a pseudo terminal, presses q and reports how
it ended. Test use only.

usage: ssh_pty.py KEY_FILE USER@HOST [REMOTE_COMMAND...]

REMOTE_COMMAND is what an SSH client would ask to run instead; the forced command must
ignore it. Prints the screen's text (control codes removed) and a last line EXIT=<code>."""

import fcntl
import os
import pty
import re
import select
import struct
import sys
import termios
import time

key, target, *asked = sys.argv[1:]
argv = [
    "ssh", "-tt", "-i", key, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
    "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
    "-o", "LogLevel=ERROR", target, *asked,
]  # fmt: skip
pid, fd = pty.fork()
if pid == 0:
    os.environ["TERM"] = "xterm"
    os.execvp("ssh", argv)
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))

seen = b""


def pump(seconds: float) -> None:
    global seen
    end = time.time() + seconds
    while time.time() < end:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if ready:
            try:
                data = os.read(fd, 65536)
            except OSError:
                return
            if not data:
                return
            seen += data


pump(8)
try:
    os.write(fd, b"q")
except OSError:
    pass
pump(4)
code = None
for _ in range(20):
    done, status = os.waitpid(pid, os.WNOHANG)
    if done:
        code = os.waitstatus_to_exitcode(status)
        break
    time.sleep(0.25)
if code is None:
    os.kill(pid, 9)
    os.waitpid(pid, 0)
    code = "still-running-killed"
text = re.sub(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>]", b" ", seen)
print(text.decode("utf-8", "replace"))
print(f"EXIT={code}")
