"""One way to write a line to the container log: a time, who is speaking, then the message."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any


def stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# Where a line is also kept, besides the container log. Empty unless a program (the Keeper) puts
# its own saver here: the Sender's lines are only printed.
SAVERS: list[Callable[[str], None]] = []


def log(side: str, message: str) -> None:
    line = f"{stamp()} {side}: {message}"
    print(line, flush=True)
    for save in SAVERS:  # after the print; a saver never breaks the program
        try:
            save(line)
        except Exception:
            pass


# --- the helper programs' own output ---------------------------------------------------------
# Lines they print on every start or stop and that say nothing new. Only these are hidden: any
# other line (a warning, an error, anything unexpected) is shown, labelled with the program.

ROUTINE = tuple(
    re.compile(pattern)
    for pattern in (
        # the encrypted view (gocryptfs)
        r"^Using config file at custom location ",
        r"^passfile: reading from file ",
        r"^Decrypting master key$",
        r'^The option "-allow_other" is set\.',
        r"^Filesystem mounted and ready\.$",
        r"^InoMap: opening spillMap ",
        r"^ctlsock: Accept error: .*use of closed network connection$",
        # the file share (smbd)
        r"^smbd version \S+ started\.$",
        r"^Copyright .* and the Samba Team ",
        r"^INFO: Profiling turned OFF",
        r"^conn_force_tdis(_done)?: (Forcing|Closing) (close of )?share ",
    )
)


def is_routine(line: str) -> bool:
    return not line.strip() or any(pattern.search(line) for pattern in ROUTINE)


def relay(side: str, label: str, lines: Iterable[str]) -> None:
    """Log each line a helper program prints, except the routine ones."""
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not is_routine(line):
            log(side, f"{label} says: {line}")


def watch_output(child: Any, side: str, label: str) -> Any:
    """Read a helper program's output on a thread and log it through `relay`. Returns `child`."""
    stream = getattr(child, "stdout", None)
    if stream is not None:
        threading.Thread(target=relay, args=(side, label, stream), daemon=True).start()
    return child
