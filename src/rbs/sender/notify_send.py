"""Sending one notification by email, ntfy or Telegram (standard library only).

Nothing here logs, and no exception text ever leaves it: a send either works or raises
`Failure` with one of the fixed messages below (and at most a numeric reply code). The secrets
(mail password, ntfy access key, Telegram bot key) are never part of a message.

Every destination is checked first: nothing goes into the private tunnel or to this machine, and
unencrypted sending is only allowed to an address on the home network. Certificates are always
checked, no proxy is used and redirects are not followed.
"""

from __future__ import annotations

import ipaddress
import json
import smtplib
import socket
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit

NO_SERVER = "Could not find the server."
UNREACHABLE = "Could not reach the server."
BAD_CERTIFICATE = "The server's certificate could not be checked."
NO_SECURE = "The mail server does not offer a secure connection."
SIGN_IN = "The server did not accept the sign-in."
NOT_ACCEPTED = "The server did not accept the message."
NOT_ALLOWED = "That address is not allowed."
OTHER = "Something went wrong while sending."

TELEGRAM = "https://api.telegram.org"
SOCKET_SECONDS = 10.0
TOTAL_SECONDS = 30.0
MAX_REPLY = 65536

_LAN = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


class Failure(Exception):
    """A message could not be sent. `str()` is one of the fixed texts above."""

    def __init__(self, category: str, code: int | None = None):
        super().__init__(category)
        self.category = category
        self.code = code


class StillSending(Failure):
    """The time limit passed, but the attempt carries on in the background and may still get
    through. `outcome()` says how it ended: None while it runs, True when it was sent, else the
    `Failure`. A retry looks at this first, so a message that got through late is not sent twice."""

    def __init__(self, thread: threading.Thread, failure: list[Failure]):
        super().__init__(UNREACHABLE)
        self._thread = thread
        self._failure = failure

    def outcome(self) -> bool | Failure | None:
        if self._thread.is_alive():
            return None
        return self._failure[0] if self._failure else True


class PlainNotAllowed(Failure):
    """Unencrypted sending to an address that is not on the home network."""

    def __init__(self):
        super().__init__(NOT_ALLOWED)


def check_address(
    host: str,
    *,
    plain: bool,
    subnet: ipaddress.IPv4Network,
    keepers: Iterable[str] = (),
    resolve: Callable = socket.getaddrinfo,
) -> None:
    """Refuse a destination that could reach the tunnel or this machine; with `plain` (no
    encryption) every address must also be on the home network."""
    try:
        found = resolve(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise Failure(NO_SERVER) from exc
    if not found:
        raise Failure(NO_SERVER)
    known = set(keepers)
    for entry in found:
        ip = ipaddress.ip_address(entry[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if (
            ip in subnet
            or str(ip) in known
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or ip.is_reserved
        ):
            raise Failure(NOT_ALLOWED)
        if plain and not any(ip in net for net in _LAN):
            raise PlainNotAllowed()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the 3xx then raises HTTPError: the token is never sent on


def categorise(exc: BaseException) -> Failure:
    """The fixed text for an exception from sending. Its own text is never used."""
    if isinstance(exc, Failure):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        return Failure(SIGN_IN if exc.code in (401, 403) else NOT_ACCEPTED, exc.code)
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        return categorise(reason) if isinstance(reason, BaseException) else Failure(UNREACHABLE)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return Failure(SIGN_IN, exc.smtp_code)
    if isinstance(exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)):
        return Failure(UNREACHABLE)
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return Failure(NOT_ACCEPTED)
    if isinstance(exc, smtplib.SMTPResponseException):
        return Failure(NOT_ACCEPTED, exc.smtp_code)
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return Failure(SIGN_IN)  # no sign-in offered (STARTTLS is checked before it is used)
    if isinstance(exc, socket.gaierror):
        return Failure(NO_SERVER)
    if isinstance(exc, ssl.SSLCertVerificationError):
        return Failure(BAD_CERTIFICATE)
    if isinstance(exc, OSError):  # includes time-outs and other encryption faults
        return Failure(UNREACHABLE)
    return Failure(OTHER)


class Transport:
    """Sends with saved settings. `check(host, plain)` refuses a destination; `telegram_url`
    is only changed by tests."""

    def __init__(
        self,
        check: Callable[[str, bool], None],
        telegram_url: str = TELEGRAM,
        total_seconds: float = TOTAL_SECONDS,
    ):
        self.check = check
        self.telegram_url = telegram_url
        self.total_seconds = total_seconds

    def send(self, method: str, settings: dict, subject: str, title: str, body: str) -> None:
        if method == "email":
            self._bounded(lambda: self._email(settings, subject, body))
        elif method == "ntfy":
            self._bounded(lambda: self._ntfy(settings, title, body))
        else:
            self._bounded(lambda: self._telegram(settings, f"{title}\n\n{body}"))

    def find_chats(self, token: str) -> list[tuple[str, str]]:
        """The chats that wrote to the bot lately, as (chat number, name), newest first."""
        found: list[dict] = []
        self._bounded(
            lambda: found.append(self._bot(token, "getUpdates", {"offset": -10, "limit": 10}))
        )
        updates = found[0].get("result")
        chats: dict[str, str] = {}
        for update in reversed(updates if isinstance(updates, list) else []):
            if not isinstance(update, dict):
                continue
            for kind in ("message", "channel_post", "my_chat_member"):
                item = update.get(kind)
                chat = item.get("chat") if isinstance(item, dict) else None
                if not isinstance(chat, dict) or type(chat.get("id")) is not int:
                    continue
                parts = (chat.get("first_name"), chat.get("last_name"))
                name = chat.get("title") or " ".join(p for p in parts if isinstance(p, str))
                chats.setdefault(str(chat["id"]), str(name or chat.get("username") or "")[:60])
        return list(chats.items())

    def _bounded(self, work: Callable[[], None]) -> None:
        """Run `work` with an overall time limit; after it the attempt is left behind."""
        failure: list[Failure] = []

        def run() -> None:
            try:
                work()
            except Exception as exc:
                failure.append(categorise(exc))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(self.total_seconds)
        if thread.is_alive():
            raise StillSending(thread, failure)
        if failure:
            raise failure[0]

    def _email(self, s: dict, subject: str, body: str) -> None:
        security = s["security"]
        self.check(s["server"], security == "none")
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = s["from"]
        message["To"] = s["to"]
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain=s["from"].rpartition("@")[2])
        message.set_content(body + "\n")
        context = ssl.create_default_context()
        if security == "ssl":
            server = smtplib.SMTP_SSL(
                s["server"], s["port"], context=context, timeout=SOCKET_SECONDS
            )
        else:
            server = smtplib.SMTP(s["server"], s["port"], timeout=SOCKET_SECONDS)
        try:
            server.ehlo()
            if security == "starttls":
                if not server.has_extn("starttls"):
                    raise Failure(NO_SECURE)
                server.starttls(context=context)
                server.ehlo()
            if s["user"] and s["password"]:
                if security == "none":
                    raise Failure(NO_SECURE)  # never sign in without encryption
                server.login(s["user"], s["password"])
            server.send_message(message)
        finally:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                server.close()

    def _ntfy(self, s: dict, title: str, body: str) -> None:
        url = urlsplit(s["server"])
        plain = url.scheme != "https"
        if plain and url.hostname == "ntfy.sh":
            raise Failure(NOT_ALLOWED)
        self.check(url.hostname or "", plain)
        headers = {"Authorization": f"Bearer {s['token']}"} if s["token"] else {}
        data = {"topic": s["topic"], "title": title, "message": body, "priority": 3}
        self._post(s["server"] + "/", data, headers)

    def _telegram(self, s: dict, text: str) -> None:
        data = {"chat_id": s["chat"], "text": text, "disable_web_page_preview": True}
        self._bot(s["token"], "sendMessage", data)

    def _bot(self, token: str, call: str, data: dict) -> dict:
        self.check(urlsplit(self.telegram_url).hostname or "", False)
        raw = self._post(f"{self.telegram_url}/bot{token}/{call}", data, {})
        try:
            answer = json.loads(raw)
        except ValueError as exc:
            raise Failure(NOT_ACCEPTED) from exc
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            raise Failure(NOT_ACCEPTED)
        return answer

    def _post(self, url: str, data: dict, headers: dict[str, str]) -> bytes:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirect,
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        request = urllib.request.Request(  # noqa: S310 - the scheme is checked when saved
            url,
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        try:
            with opener.open(request, timeout=SOCKET_SECONDS) as reply:
                return reply.read(MAX_REPLY)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise
