"""Keeps personal details and secrets out of the repository.

Scans every git-tracked file. Personal names are never written here: they are read from the
optional, untracked file `.git/info/personal-words` (one word per line). Without that file
the name check is skipped.
"""

import ipaddress
import re
import subprocess
from pathlib import Path

# Tokens are assembled so this file does not trip its own scan.
_BEGIN = "-----" + "BEGIN"
_PRIVATE_KEY = re.compile(_BEGIN + r" [A-Z ]*PRIVATE" + " KEY")
_WG_KEY = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/=])")
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,})")
_ALLOWED_MAIL_DOMAINS = ("example.org", "example.com", "users.noreply.github.com")
_IPV4 = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.])")
_LAN = "10.20." + "30."
_AI_CASE_SENSITIVE = re.compile(r"\b" + "A" + "I" + r"\b")
_TOOLS = ("cla" + "ude", "anthr" + "opic", "co" + "dex", "chat" + "gpt")
_NAMED = re.compile(r"\b(?:" + "|".join(_TOOLS) + r")\b", re.IGNORECASE)


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _tracked() -> list[tuple[str, str]]:
    root = Path(_git("rev-parse", "--show-toplevel").strip())
    out = []
    for rel in _git(
        "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    ).split("\0"):
        if not rel:
            continue
        try:
            if rel.endswith(".png"):
                out.append((rel, _png_text((root / rel).read_bytes())))
            else:
                out.append((rel, (root / rel).read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue
    return out


def _png_text(data: bytes) -> str:
    """The text a PNG carries (its metadata chunks). The compressed picture itself is left out:
    read as text it is random bytes, which match the checks by chance."""
    out, pos = [], 8
    while pos + 8 <= len(data):
        size = int.from_bytes(data[pos : pos + 4], "big")
        kind = data[pos + 4 : pos + 8]
        if kind not in (b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"):
            out.append(data[pos + 8 : pos + 8 + size].decode("utf-8", "ignore"))
        pos += 12 + size
    return "\n".join(out)


def _personal_words() -> list[str]:
    path = Path(_git("rev-parse", "--git-path", "info/personal-words").strip())
    if not path.is_file():
        return []
    words = [w.strip().lower() for w in path.read_text().splitlines()]
    return [re.sub(r"[^a-z]", "", w) for w in words if w and not w.startswith("#")]


def scan(rel: str, text: str, words: list[str]) -> list[str]:
    """Return the problems found in one file."""
    problems = []
    if _PRIVATE_KEY.search(text):
        problems.append("a private key")
    if not rel.startswith("tests/") and _WG_KEY.search(text):
        problems.append("a WireGuard-style key")
    for m in _EMAIL.finditer(text):
        domain = m.group(1).lower()
        if not any(domain == d or domain.endswith("." + d) for d in _ALLOWED_MAIL_DOMAINS):
            problems.append(f"an email address at {domain}")
    for m in _IPV4.finditer(text):
        if m.group(1).startswith(_LAN):
            problems.append("the owner's LAN range")
            continue
        try:
            ip = ipaddress.ip_address(m.group(1))
        except ValueError:
            continue
        if ip.is_global:
            problems.append(f"a public IP address ({m.group(1)})")
    if _NAMED.search(text) or _AI_CASE_SENSITIVE.search(text):
        problems.append("a product or tool mention")
    letters = re.sub(r"[^a-z]", "", text.lower())
    for word in words:
        if word and word in letters:
            problems.append("a name from .git/info/personal-words")
    return problems


def test_repo_has_no_personal_details_or_secrets():
    words = _personal_words()
    found = []
    for rel, text in _tracked():
        if rel == "tests/test_repo_hygiene.py":
            continue
        for problem in scan(rel, text, words):
            found.append(f"{rel}: {problem}")
    assert not found, "\n".join(found)


def test_the_scan_catches_what_it_should():
    key = "A" * 43 + "="
    assert scan("a.txt", _BEGIN + " OPENSSH PRIVATE" + " KEY-----", [])
    assert scan("src/a.py", f"k = {key}", [])
    assert not scan("tests/a.py", f"k = {key}", [])
    assert scan("a.txt", "me@gmail" + ".com", [])
    assert not scan("a.txt", "me@example.org and rbs-remote@10.254.0.2", [])
    assert scan("a.txt", "host " + _LAN + "19", [])
    assert scan("a.txt", "host 8.8.8.8", [])
    assert not scan("a.txt", "host 10.254.0.1 and 203.0.113.5 and 172.20.0.2", [])
    assert scan("a.txt", "made by Cl" + "aude", [])
    assert scan("a.txt", "an " + "A" + "I helper", [])
    assert scan("a.txt", "Some Na-me", ["some" + "name"])
    assert not scan("a.txt", "plain text", ["some" + "name"])


def test_png_metadata_is_checked():
    def chunk(kind: bytes, body: bytes) -> bytes:
        return len(body).to_bytes(4, "big") + kind + body + b"\0\0\0\0"

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IDAT", b"x@-cqu.sunt") + chunk(b"tEXt", b"x@private.net")
    text = _png_text(png)
    assert "private.net" in text and "cqu.sunt" not in text
