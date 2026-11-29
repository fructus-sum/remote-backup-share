"""A small WebSocket (RFC 6455) server side, standard library only.

`accept_key` answers the handshake. `Parser` turns the bytes a browser sends into whole messages:
frames must be masked, control frames are short and never split, a split text or binary message
is put back together, and the sizes are limited. `encode` makes the frames the server sends
(never masked). A broken stream raises `ProtocolError` with the close code to send.
"""

from __future__ import annotations

import base64
import hashlib
import struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONT, TEXT, BINARY, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
MAX_MESSAGE = 16 * 1024  # a whole message, after joining its parts
MAX_CONTROL = 125

OK, GOING_AWAY, PROTOCOL, BAD_DATA, TOO_BIG = 1000, 1001, 1002, 1007, 1009


class ProtocolError(Exception):
    def __init__(self, code: int, message: str = ""):
        super().__init__(message or str(code))
        self.code = code


def key_ok(key: str) -> bool:
    """A handshake key is 16 random bytes in base64."""
    try:
        return len(base64.b64decode(key, validate=True)) == 16
    except ValueError:
        return False


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")  # noqa: S324 - the protocol's own use


def encode(opcode: int, payload: bytes = b"") -> bytes:
    """One unmasked, unfragmented frame, as a server sends it."""
    head = bytes([0x80 | opcode])
    size = len(payload)
    if size < 126:
        head += bytes([size])
    elif size < 65536:
        head += bytes([126]) + struct.pack(">H", size)
    else:
        head += bytes([127]) + struct.pack(">Q", size)
    return head + payload


def close_frame(code: int = OK) -> bytes:
    return encode(CLOSE, struct.pack(">H", code))


class Parser:
    """Feed it bytes as they arrive; it returns the complete messages as (opcode, payload).

    Messages are TEXT (valid UTF-8, checked), BINARY, and the control frames CLOSE, PING and
    PONG. After a CLOSE nothing more is read."""

    def __init__(self, max_message: int = MAX_MESSAGE):
        self.max_message = max_message
        self._buf = b""
        self._kind = 0  # the opcode of a message that is still being put together
        self._parts: list[bytes] = []
        self._size = 0
        self.closed = False

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        out: list[tuple[int, bytes]] = []
        self._buf += data
        while not self.closed:
            frame = self._frame()
            if frame is None:
                break
            message = self._accept(*frame)
            if message is not None:
                out.append(message)
        if len(self._buf) > self.max_message + 14 + 4:
            raise ProtocolError(TOO_BIG, "too much data")
        return out

    def _frame(self) -> tuple[bool, int, bytes] | None:
        buf = self._buf
        if len(buf) < 2:
            return None
        first, second = buf[0], buf[1]
        fin, rsv, opcode = bool(first & 0x80), first & 0x70, first & 0x0F
        if rsv:
            raise ProtocolError(PROTOCOL, "reserved bits")
        if not second & 0x80:
            raise ProtocolError(PROTOCOL, "unmasked frame")
        size, pos = second & 0x7F, 2
        if size == 126:
            if len(buf) < 4:
                return None
            size, pos = struct.unpack(">H", buf[2:4])[0], 4
        elif size == 127:
            if len(buf) < 10:
                return None
            size, pos = struct.unpack(">Q", buf[2:10])[0], 10
        if opcode >= 0x8 and (size > MAX_CONTROL or not fin):
            raise ProtocolError(PROTOCOL, "bad control frame")
        if size > self.max_message:
            raise ProtocolError(TOO_BIG, "frame too big")
        if len(buf) < pos + 4 + size:
            return None
        mask = buf[pos : pos + 4]
        body = bytearray(buf[pos + 4 : pos + 4 + size])
        for i in range(size):
            body[i] ^= mask[i % 4]
        self._buf = buf[pos + 4 + size :]
        return fin, opcode, bytes(body)

    def _accept(self, fin: bool, opcode: int, body: bytes) -> tuple[int, bytes] | None:
        if opcode in (CLOSE, PING, PONG):
            if opcode == CLOSE:
                self.closed = True
            return opcode, body
        if opcode in (TEXT, BINARY):
            if self._kind:
                raise ProtocolError(PROTOCOL, "new message before the last one ended")
            self._kind = opcode
        elif opcode == CONT:
            if not self._kind:
                raise ProtocolError(PROTOCOL, "continuation with nothing to continue")
        else:
            raise ProtocolError(PROTOCOL, "unknown frame type")
        self._size += len(body)
        if self._size > self.max_message:
            raise ProtocolError(TOO_BIG, "message too big")
        self._parts.append(body)
        if not fin:
            return None
        kind, data = self._kind, b"".join(self._parts)
        self._kind, self._parts, self._size = 0, [], 0
        if kind == TEXT:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ProtocolError(BAD_DATA, "text is not UTF-8") from exc
        return kind, data
