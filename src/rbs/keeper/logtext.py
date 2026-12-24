"""What is taken out of a log before the Sender's owner may download it, and how it is cut.

`remove_secrets` runs on a whole text first (so a secret is never cut in half and left); then
`select` keeps the time range asked for and the newest whole lines that fit. Every pattern is
bounded and runs in one pass, so a hostile log cannot make it slow.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

REMOVED = "[removed]"
KEY_REMOVED = "[private key removed]"
EMAIL_MASK = "a***@example.com"
ADDRESS_MASK = "[local address]"
MAC_MASK = "[device address]"
MIN_SECRET = 6  # a shorter exact value would eat ordinary words
PEM_LINES = 100  # at most, when a key block has no end
NAME_LENGTHS = frozenset({22, 43, 64, 86, 107, 128, 150, 171, 192, 214, 235})
OLDER_LEFT_OUT = "[Older lines were left out because the log is very long.]"
MAX_BYTES = 10 * 1024 * 1024

_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_END = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_KEY_LINE = re.compile(
    r"(?:^|\s)[A-Za-z0-9+/]{16,76}={0,2}\s*$|(?:^|[\s:])[A-Za-z0-9+/]{1,75}={1,2}\s*$"
)
_RBS_CODE = re.compile(r"RBS1-[A-Za-z0-9_-]{20,}")
_URL_LOGIN = re.compile(r"(?<=://)[^\s/:@\[\]]{0,100}:[^\s/@]{1,300}@")
_AUTHORIZATION = re.compile(
    r"(?i)(\bauthorization[\"']?[ \t]{0,3}[:=][ \t]{0,3})"
    r"(?:(?:bearer|basic|digest)[ \t]+)?[^\s,;\"']{1,500}"
)
_BEARER = re.compile(r"(?i)(\bbearer[ \t]+)[A-Za-z0-9._~+/=-]{8,500}")
_AUTH_LINE = re.compile(r"(?i)(\bAUTH[ \t]+(?:PLAIN|LOGIN)[ \t]+)[^\s]{1,500}")
_KEYWORD = re.compile(
    r"(?i)(?<![A-Za-z])"
    r"(password|passwd|passphrase|pwd|secret|token|api[ _-]?key|private[ _-]?key|psk)"
    r"([\"']?[ \t]{0,3}[:=][ \t]{0,3})"
    r"(\"(?:[^\"\\\n]|\\.){0,500}\"|'(?:[^'\\\n]|\\.){0,500}'"
    r"|[\"'][^\n]{1,500}|[^\s\"',;]{1,500})"  # a quote with no end: the rest of the line
)
_OPTION = re.compile(r"(?i)(--?(?:password|passwd|passphrase|secret|token)[ \t]+)[^\s]{1,500}")
_BASE64 = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")
_LONG_RUN = re.compile(r"[A-Za-z0-9_-]{32,}")
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,10}"
)
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d])")
_IPV6 = re.compile(
    r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?!:?[0-9A-Fa-f]|::)"
)
_MAC = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?!:?[0-9A-Fa-f]|::)")
_LOCAL_NETS = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
)
_LOCAL_NETS6 = tuple(ipaddress.ip_network(net) for net in ("fc00::/7", "fe80::/10"))


def _remove_exact(text: str, values: Iterable[str]) -> str:
    """Each value as it is, and as a program would write it with its quotes escaped."""
    forms: set[str] = set()
    for value in values:
        if len(value) >= MIN_SECRET:
            forms |= {value, repr(value)[1:-1], json.dumps(value)[1:-1]}
            forms.add(json.dumps(value, ensure_ascii=False)[1:-1])
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, REMOVED)
    return text


def _remove_words(text: str, values: Iterable[str]) -> str:
    """Values that may be ordinary words (a login name): only where they stand alone, so a
    login `backup` does not break `/backups/`."""
    for value in values:
        if len(value) >= MIN_SECRET:
            text = re.sub(rf"(?<![\w/-]){re.escape(value)}(?![\w/-])", REMOVED, text)
    return text


def _drop_key_body(out: list[str]) -> None:
    """The lines before an END whose BEGIN was already cut off: key text only, PEM_LINES at most."""
    for _ in range(PEM_LINES):
        if not out or not _KEY_LINE.search(out[-1]):
            return
        out.pop()


def _remove_key_blocks(text: str) -> str:
    """Private-key blocks, also when every line starts with a log prefix. A block with no end
    loses at most PEM_LINES lines."""
    if "PRIVATE KEY-----" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    count, i = len(lines), 0
    while i < count:
        begin = _BEGIN.search(lines[i])
        if not begin:
            orphan = _END.search(lines[i])
            if orphan:
                _drop_key_body(out)
                out.append(lines[i][: orphan.start()] + KEY_REMOVED + lines[i][orphan.end() :])
            else:
                out.append(lines[i])
            i += 1
            continue
        head = lines[i][: begin.start()] + KEY_REMOVED
        end = _END.search(lines[i], begin.end())
        if end:
            out.append(head + lines[i][end.end() :])
            i += 1
            continue
        for j in range(i + 1, min(count, i + PEM_LINES)):
            end = _END.search(lines[j])
            if end:
                out.append(head + lines[j][end.end() :])
                i = j + 1
                break
        else:
            out.append(head)
            i = min(count, i + PEM_LINES)
    return "\n".join(out)


def _base64_run(match: re.Match[str]) -> str:
    run = match.group(0)
    return REMOVED if "+" in run or run.endswith("=") else run


def _long_run(match: re.Match[str]) -> str:
    run = match.group(0)
    if len(run) in NAME_LENGTHS:  # a name the encrypted view made
        return run
    mixed = (
        any(c.isdigit() for c in run)
        and any("a" <= c <= "z" for c in run)
        and any("A" <= c <= "Z" for c in run)
    )
    return REMOVED if mixed else run


def _address(addresses: frozenset[str], match: re.Match[str]) -> str:
    text, colon = match.group(0), ""
    if text.endswith(":") and not text.endswith("::"):  # "fd00::1: Connection refused"
        text, colon = text[:-1], ":"
    if text in addresses:
        return text + colon
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return text + colon
    nets = _LOCAL_NETS if ip.version == 4 else _LOCAL_NETS6
    return (ADDRESS_MASK if any(ip in net for net in nets) else text) + colon


def remove_secrets(
    text: str,
    exact: Iterable[str] = (),
    keep_addresses: Iterable[str] = (),
    words: Iterable[str] = (),
) -> str:
    """`text` with secrets taken out, in this order: the exact values we know, private-key
    blocks, pairing codes, logins in addresses and after Authorization, a value after a word
    like password, long base64, other long mixed strings, then email addresses, local network
    addresses (except `keep_addresses`) and device addresses."""
    text = _remove_exact(text, exact)
    text = _remove_words(text, words)
    text = _remove_key_blocks(text)
    text = _RBS_CODE.sub(REMOVED, text)
    text = _URL_LOGIN.sub(REMOVED + "@", text)
    text = _AUTHORIZATION.sub(lambda m: m.group(1) + REMOVED, text)
    text = _BEARER.sub(lambda m: m.group(1) + REMOVED, text)
    text = _AUTH_LINE.sub(lambda m: m.group(1) + REMOVED, text)
    text = _KEYWORD.sub(lambda m: m.group(1) + m.group(2) + REMOVED, text)
    text = _OPTION.sub(lambda m: m.group(1) + REMOVED, text)
    text = _BASE64.sub(_base64_run, text)
    text = _LONG_RUN.sub(_long_run, text)
    text = _EMAIL.sub(EMAIL_MASK, text)
    kept = frozenset(keep_addresses)
    text = _IPV4.sub(lambda m: _address(kept, m), text)
    text = _IPV6.sub(lambda m: _address(kept, m), text)
    return _MAC.sub(MAC_MASK, text)


# --- the time range and the size ------------------------------------------------------------

_TIME = re.compile(
    r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:[.,]\d{1,9})?(Z|[+-]\d\d(?::?\d\d)?)?"
)


def line_time(line: str) -> float | None:
    """The time a line starts with (UTC seconds), or None. A time without an offset is local."""
    match = _TIME.match(line)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
    zone = match.group(7)
    try:
        if zone is None:
            return datetime(year, month, day, hour, minute, second).timestamp()
        if zone == "Z":
            offset = timedelta(0)
        else:
            digits = zone[1:].replace(":", "")
            offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:] or 0))
            offset = -offset if zone[0] == "-" else offset
        tz = timezone(offset)
        return datetime(year, month, day, hour, minute, second, tzinfo=tz).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def select(text: str, since: float | None, limit: int = MAX_BYTES) -> str:
    """The lines from `since` on (None: all), then the newest whole records that fit in `limit`
    bytes, with one first line saying older ones were left out. A line with no time belongs to
    the line before it."""
    if not text:
        return ""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    times = [line_time(line) for line in lines]
    if since is not None:
        kept_lines: list[str] = []
        kept_times: list[float | None] = []
        inside = False
        for line, when in zip(lines, times, strict=True):
            if when is not None:
                inside = when >= since
            if inside:
                kept_lines.append(line)
                kept_times.append(when)
        lines, times = kept_lines, kept_times
    sizes = [len(line.encode("utf-8", "replace")) + 1 for line in lines]
    if sum(sizes) <= limit:
        return "".join(line + "\n" for line in lines)
    budget = limit - len(OLDER_LEFT_OUT.encode("utf-8")) - 1
    start, total = len(lines), 0
    while start > 0 and total + sizes[start - 1] <= budget:
        start -= 1
        total += sizes[start]
    boundary = next((i for i in range(start, len(lines)) if times[i] is not None), None)
    if boundary is not None and boundary != start:
        start = boundary  # not in the middle of a record
    kept = lines[start:]
    return OLDER_LEFT_OUT + "\n" + "".join(line + "\n" for line in kept)
