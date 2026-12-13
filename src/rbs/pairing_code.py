"""The one-time pairing code, shared by the Sender (makes it) and the Keeper (reads it).

Format: `RBS1-` followed by base64url (no padding) of the JSON text of the fields below plus a
6-byte checksum (the start of a SHA-256 of that JSON text). The first four letters say the
version. One line, no spaces.

Fields (all text, except `expires`, which is seconds since 1970 in UTC):

    endpoint        the Sender's public name and port, e.g. "home.example.org:51820"
    sender_pub      the Sender's WireGuard public key
    bootstrap_key   the one-time WireGuard private key for this Keeper
    bootstrap_psk   the one-time preshared key
    keeper_addr     the Keeper's tunnel address (reserved for it)
    sender_addr     the Sender's tunnel address
    token           a random secret that proves the caller holds this code
    expires         when the code stops working (24 hours after it was made)

The code holds one-time secrets: treat it like a password. It works once.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import re
import socket
from dataclasses import asdict, dataclass

PREFIX = "RBS1-"
LIFETIME_SECONDS = 24 * 3600
_CHECK_BYTES = 6
_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
MAX_LENGTH = 2000

BAD = "This pairing code is not right. Copy the whole line again, with nothing added."
DAMAGED = "This pairing code is damaged (a part is missing or was changed). Make a new one."
OLD_VERSION = "This pairing code is from a different version. Make a new one on the Sender."
EXPIRED = "This pairing code has run out (they last 24 hours). Make a new one on the Sender."
MISSING_START = (
    "This pairing code is missing its start: it must begin with RBS1-. "
    "Copy the whole line again, starting at RBS1-."
)


class CodeError(Exception):
    """The code cannot be used. The message is plain language."""


@dataclass(frozen=True)
class Code:
    endpoint: str
    sender_pub: str
    bootstrap_key: str
    bootstrap_psk: str
    keeper_addr: str
    sender_addr: str
    token: str
    expires: int


def key_ok(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return len(base64.b64decode(value, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _check(raw: bytes) -> bytes:
    return hashlib.sha256(raw).digest()[:_CHECK_BYTES]


def encode(code: Code) -> str:
    raw = json.dumps(asdict(code), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return PREFIX + base64.urlsafe_b64encode(raw + _check(raw)).decode("ascii").rstrip("=")


def _sound(body: str) -> bool:
    """True when `body` is the part of a code after the prefix, with its checksum intact."""
    try:
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        return False
    raw, check = blob[:-_CHECK_BYTES], blob[-_CHECK_BYTES:]
    return len(blob) > _CHECK_BYTES and hmac.compare_digest(_check(raw), check)


def decode(text: str, now: float) -> Code:
    """Read and check a code. Raises CodeError (plain message) when it cannot be used."""
    text = "".join((text or "").split())
    if len(text) > MAX_LENGTH:
        raise CodeError(BAD)
    if not text.startswith("RBS"):
        # A whole code with the first letters left behind when it was copied is a common slip.
        for cut in range(1, len(PREFIX) + 1):
            if text.startswith(PREFIX[cut:]) and _sound(text[len(PREFIX) - cut :]):
                raise CodeError(MISSING_START)
        raise CodeError(BAD)
    if not text.startswith(PREFIX):
        raise CodeError(OLD_VERSION)
    body = text[len(PREFIX) :]
    try:
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError) as exc:
        raise CodeError(BAD) from exc
    raw, check = blob[:-_CHECK_BYTES], blob[-_CHECK_BYTES:]
    if len(blob) <= _CHECK_BYTES or not hmac.compare_digest(_check(raw), check):
        raise CodeError(DAMAGED)
    try:
        data = json.loads(raw.decode("utf-8"))
        code = Code(**data)
    except (ValueError, TypeError) as exc:
        raise CodeError(DAMAGED) from exc
    _validate(code)
    if now >= code.expires:
        raise CodeError(EXPIRED)
    return code


DEFAULT_TUNNEL_SUBNET = ipaddress.IPv4Network("10.254.0.0/24")


def address_allowed(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address, subnet: ipaddress.IPv4Network
) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return not (
        address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address in DEFAULT_TUNNEL_SUBNET
        or address in subnet
    )


def parse_endpoint(value: object, subnet: ipaddress.IPv4Network = DEFAULT_TUNNEL_SUBNET) -> str:
    """Check a public name and port. Raises ValueError for an unusable address."""
    text = value.strip() if isinstance(value, str) else ""
    host, sep, port = text.rpartition(":")
    if (
        not sep
        or not _HOST.fullmatch(host)
        or host.rstrip(".").lower() == "localhost"
        or not port.isascii()
        or not port.isdigit()
        or len(port) > 5
        or not 0 < int(port) < 65536
    ):
        raise ValueError(
            "The Sender address must be a public name and port, such as home.example.org:51820."
        )
    try:
        address = ipaddress.ip_address(host.rstrip("."))
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host.rstrip(".")))
        except OSError:
            return text  # a name is checked after lookup
    if not address_allowed(address, subnet):
        raise ValueError("The Sender address cannot be used for the tunnel.")
    return text


def _validate(code: Code) -> None:
    try:
        parse_endpoint(code.endpoint)
        ok = isinstance(code.endpoint, str) and code.endpoint == code.endpoint.strip()
    except ValueError:
        ok = False
    ok = ok and all(key_ok(v) for v in (code.sender_pub, code.bootstrap_key, code.bootstrap_psk))
    ok = ok and isinstance(code.token, str) and bool(_TOKEN.match(code.token))
    ok = ok and isinstance(code.expires, int) and not isinstance(code.expires, bool)
    for addr in (code.keeper_addr, code.sender_addr):
        try:
            if not isinstance(addr, str):
                raise ValueError(addr)
            ipaddress.IPv4Address(addr)
        except ValueError:
            ok = False
    ok = ok and code.keeper_addr != code.sender_addr
    if not ok:
        raise CodeError(DAMAGED)


# The Keeper's pairing tests, in plain words (for the logs on both sides)
CHECK_WORDS = {
    "handshake": "the private tunnel connects",
    "same_keys": "the encryption keys match",
    "share_mounts": "the share opens",
    "share_read_only": "the share is read-only",
    "marker_file": "the Sender's test file can be read",
    "write_refused": "writing to the share is refused",
    "only_share_answers": "only the share answers through the tunnel",
}


def check_words(name: str) -> str:
    return CHECK_WORDS.get(name, name)
