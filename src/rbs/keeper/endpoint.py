"""The Sender addresses this Keeper holds, separate from the pairing file."""

from __future__ import annotations

import fcntl
import ipaddress
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from rbs import pairing_code
from rbs import state as st

FILE = "endpoint.json"
CHANGE_SECONDS = 3600


@dataclass(frozen=True)
class Addresses:
    next: str = ""
    alternate: str = ""
    override: str = ""
    last_override: str = ""
    announced_at: float = 0
    checked: str = ""
    tunnel_subnet: str = ""

    def effective(self, saved: str) -> str:
        return self.override or self.checked or saved

    def fallback(self, saved: str) -> str:
        current = self.effective(saved)
        return next(
            (value for value in (self.next, self.alternate, saved) if value and value != current),
            "",
        )


def load(directory: Path) -> Addresses:
    try:
        data = json.loads((directory / FILE).read_text(encoding="utf-8"))
        if data.pop("format") != 1:
            return Addresses()
        record = Addresses(**data)
        for field in ("next", "alternate", "override", "checked"):
            value = getattr(record, field)
            if value and pairing_code.parse_endpoint(value) != value:
                return Addresses()
        if not isinstance(record.last_override, str) or not isinstance(
            record.announced_at, (int, float)
        ):
            return Addresses()
        if record.tunnel_subnet:
            ipaddress.IPv4Network(record.tunnel_subnet)
        return record
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return Addresses()


def save(directory: Path, record: Addresses) -> None:
    st.write_atomic(directory / FILE, json.dumps({"format": 1, **asdict(record)}) + "\n")


@contextmanager
def locked(directory: Path) -> Iterator[None]:
    # The folder and tunnel workers can both write endpoint.json.
    with (directory / "endpoint.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def reported_subnet(value: str, state: st.KeeperState) -> ipaddress.IPv4Network | None:
    try:
        network = ipaddress.IPv4Network(value)
    except ValueError:
        return None
    if (
        network.prefixlen <= 29
        and network.is_private
        and str(network.network_address + 1) == state.sender_addr
        and ipaddress.IPv4Address(state.keeper_addr) in network
    ):
        return network
    return None


def subnet(state: st.KeeperState, record: Addresses) -> ipaddress.IPv4Network:
    if record.tunnel_subnet:
        known = reported_subnet(record.tunnel_subnet, state)
        if known:
            return known
    # Until the Sender reports its subnet, the pairing gives us a minimum size and two addresses.
    sender = int(ipaddress.IPv4Address(state.sender_addr))
    keeper = int(ipaddress.IPv4Address(state.keeper_addr))
    host_bits = max(3, (sender ^ keeper).bit_length())
    return ipaddress.IPv4Network((sender, 32 - host_bits), strict=False)


def resolved_allowed(address: str, state: st.KeeperState, record: Addresses) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return pairing_code.address_allowed(ip, subnet(state, record))


def parse(value: object, state: st.KeeperState, record: Addresses) -> str:
    return pairing_code.parse_endpoint(value, subnet(state, record))


def announce(
    directory: Path,
    value: object,
    now: float,
    say: Callable[[str], None],
    lookup: Callable[[str], str | None],
    tunnel_subnet: str = "",
) -> None:
    with locked(directory):
        state = st.load(directory)
        record = load(directory)
        network = reported_subnet(tunnel_subnet, state)
        if network and str(network) != record.tunnel_subnet:
            record = replace(record, tunnel_subnet=str(network))
            save(directory, record)
        current = record.effective(state.endpoint)
        if value == current:
            if record.next:
                save(directory, replace(record, next=""))
            return
        try:
            proposed = parse(value, state, record)
        except ValueError:
            return
        if proposed == record.next or (
            record.announced_at and now - record.announced_at < CHANGE_SECONDS
        ):
            return
        address = lookup(proposed.rpartition(":")[0])
        if address and not resolved_allowed(address, state, record):
            return
        save(directory, replace(record, next=proposed, alternate="", announced_at=now))
    say(
        f"The Sender has a new address, {proposed}. "
        "It will be used if the current one stops working."
    )


def apply_override(
    directory: Path,
    state: st.KeeperState,
    value: str,
    lookup: Callable[[str], str | None],
    say: Callable[[str], None],
) -> Addresses:
    record = load(directory)
    if not value or value == record.last_override:
        return record
    try:
        proposed = parse(value, state, record)
        address = lookup(proposed.rpartition(":")[0])
        if address and not resolved_allowed(address, state, record):
            raise ValueError
    except ValueError:
        updated = replace(record, last_override=value)
        message = "The Sender address in SENDER_ADDRESS is not usable, so it was ignored."
    else:
        updated = replace(record, override=proposed, alternate="", last_override=value)
        message = f"Using the Sender address from SENDER_ADDRESS, {proposed}."
    try:
        save(directory, updated)
    except OSError:
        say("Could not save the Sender address from SENDER_ADDRESS.")
        return record
    say(message)
    return updated


def promote(directory: Path, target: str) -> bool:
    with locked(directory):
        state = st.load(directory)
        record = load(directory)
        current = record.effective(state.endpoint)
        if target != current and target != record.fallback(state.endpoint):
            return False
        if target != current or record.override == target:
            try:
                alternate = parse(current if target != current else state.endpoint, state, record)
            except ValueError:
                alternate = ""
            if alternate == target:
                alternate = record.alternate
            # Keep the choice and fallback together. If keeper.json cannot be written yet,
            # the confirmed address remains effective and the watcher can retry the update.
            save(
                directory,
                replace(
                    record,
                    next="" if record.next == target else record.next,
                    alternate=alternate,
                    override="",
                    checked=target,
                ),
            )
        # Re-pairing can overlap this write. A restart follows re-pairing.
        if state.endpoint != target:
            st.save_endpoint(directory, replace(state, endpoint=target))
        return True
