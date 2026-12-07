import ipaddress
import json
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import key

from rbs import folderlist, pairing_code
from rbs import state as st
from rbs.keeper import endpoint, folders, render, start, watch
from rbs.sender import folders as sender_folders
from rbs.sender import store

NEW = "new.example.org:51821"
OTHER = "other.example.org:51822"
NOW = 10_000


@pytest.fixture
def saved(tmp_path, state):
    st.save(state, key(2), key(3), "test password", tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    "value",
    (
        "LocalHost.:1",
        "127.3.2.1:1",
        "127.1:1",
        "169.254.1.1:2",
        f"{ipaddress.IPv4Address(0xE0010203)}:3",
        "0.0.0.0:4",
        "10.254.0.200:5",
        "bad host:1",
        "example.org:65536",
        "example.org:²",
    ),
)
def test_addresses_refused_by_the_shared_parser(value):
    with pytest.raises(ValueError):
        pairing_code.parse_endpoint(value)
    with pytest.raises(st.StateError):
        store.parse_endpoint(value)


def test_current_saved_address_remains_usable(state, saved):
    legacy = replace(state, endpoint="127.0.0.1:42")
    st.save_endpoint(saved, legacy)
    assert st.load(saved) == legacy


def test_announcements_are_saved_once_and_limited(saved, state):
    lines = []

    def announce(value, stamp, address="192.0.2.9"):
        endpoint.announce(saved, value, stamp, lines.append, lambda host: address)

    announce(NEW, NOW, "169.254.0.1")
    assert not (saved / endpoint.FILE).exists()
    announce(NEW, NOW)
    assert endpoint.load(saved).next == NEW
    assert (saved / endpoint.FILE).stat().st_mode & 0o777 == 0o600
    announce(NEW, NOW + 1)
    announce(OTHER, NOW + 3599)
    assert endpoint.load(saved).next == NEW
    assert len(lines) == 1
    announce(state.endpoint, NOW + 3599)
    assert not endpoint.load(saved).next
    announce(OTHER, NOW + 3600, None)
    assert endpoint.load(saved).next == OTHER
    assert st.load(saved) == state


def test_override_is_saved_once_and_invalid_values_leave_the_address_in_use(saved, state):
    lines = []

    def apply(value, address):
        return endpoint.apply_override(saved, state, value, lambda host: address, lines.append)

    assert apply(NEW, "192.0.2.9").effective(state.endpoint) == NEW
    assert apply("", None).effective(state.endpoint) == NEW
    assert apply(NEW, "192.0.2.9").last_override == NEW
    assert len(lines) == 1
    assert apply(OTHER, "127.0.0.1").effective(state.endpoint) == NEW
    assert apply(OTHER, "192.0.2.10").effective(state.endpoint) == NEW
    assert len(lines) == 2
    assert st.load(saved) == state


def test_start_checks_the_resolved_override_address(state, monkeypatch):
    monkeypatch.setattr(watch, "resolve", lambda *args: "::ffff:127.0.0.1")
    calls = []
    assert start.set_endpoint(state, calls.append, address_record=endpoint.Addresses()) != 0
    assert not calls


class Tunnel:
    def __init__(self, path, state):
        self.path, self.state = path, state
        self.shake = NOW
        self.targets = []
        self.resolved = {state.host: "192.0.2.1", "new.example.org": "192.0.2.2"}
        endpoint.save(path, endpoint.Addresses(next=NEW, announced_at=NOW))
        self.start(NOW)

    def start(self, now):
        saved = st.load(self.path)
        self.watcher = watch.Watcher(
            saved.host,
            saved.endpoint.rpartition(":")[2],
            userspace=False,
            timing=watch.Timing(reapply=180),
            now=now,
            handshake=lambda: self.shake,
            lookup=self.resolved.get,
            set_endpoint=lambda target: self.targets.append(target) or True,
            reapply=lambda: None,
            restart=lambda: None,
            say=lambda line: None,
            addresses=lambda: endpoint.load(self.path),
            promote=lambda target: endpoint.promote(self.path, target),
            allowed_address=lambda address: endpoint.resolved_allowed(
                address, saved, endpoint.load(self.path)
            ),
        )

    def step(self, seconds):
        self.watcher.step(NOW + seconds)


def test_a_stale_handshake_cannot_promote_the_new_address(saved, state):
    tunnel = Tunnel(saved, state)
    tunnel.step(180)
    tunnel.step(195)
    assert tunnel.targets == ["192.0.2.1:51820", "192.0.2.2:51821"]
    tunnel.shake = NOW + 195
    tunnel.step(196)
    assert st.load(saved) == state
    tunnel.shake += 1
    tunnel.step(197)
    assert st.load(saved).endpoint == NEW
    record = endpoint.load(saved)
    assert record.alternate == state.endpoint and not record.next
    assert set(json.loads((saved / "keeper.json").read_text())) == {
        "format",
        "endpoint",
        "sender_pub",
        "sender_addr",
        "keeper_addr",
        "share",
        "smb_user",
        "remote_screen_key",
    }


@pytest.mark.parametrize("answer", [None, "10.254.0.17"])
def test_failed_or_disallowed_lookup_never_sets_the_next_address(saved, state, answer):
    tunnel = Tunnel(saved, state)
    tunnel.resolved["new.example.org"] = answer
    tunnel.step(180)
    tunnel.step(195)
    tunnel.shake = NOW + 196
    tunnel.step(197)
    assert all(target == "192.0.2.1:51820" for target in tunnel.targets)
    assert st.load(saved) == state


def test_both_dead_addresses_keep_alternating(saved, state):
    tunnel = Tunnel(saved, state)
    for seconds in range(180, 240, 15):
        tunnel.step(seconds)
    assert tunnel.targets == ["192.0.2.1:51820", "192.0.2.2:51821"] * 2
    assert st.load(saved) == state


def test_restart_in_the_middle_retries_without_promoting_an_unproven_address(saved, state):
    tunnel = Tunnel(saved, state)
    tunnel.step(180)
    tunnel.step(195)
    tunnel.start(NOW + 199)
    tunnel.step(199)
    assert st.load(saved) == state
    assert tunnel.targets[-1] == "192.0.2.1:51820"
    tunnel.step(214)
    tunnel.shake = NOW + 215
    tunnel.step(216)
    assert st.load(saved).endpoint == NEW


def test_short_outage_keeps_the_current_address(saved, state):
    tunnel = Tunnel(saved, state)
    tunnel.step(0)
    tunnel.step(180)
    tunnel.shake = NOW + 187
    tunnel.step(195)
    assert tunnel.targets == ["192.0.2.1:51820"] * 2
    assert st.load(saved) == state and endpoint.load(saved).next == NEW


def test_firewall_drops_sender_traffic_before_accepting_lan_traffic(state):
    output = render.render_nft(state).split("chain output", 1)[1]
    drop = output.index(f'ip daddr {state.sender_addr} oifname != "wg0" drop')
    assert drop < output.index("ct state established,related accept")
    assert drop < output.index('oifname != "wg0" accept')


def test_sender_confirmation_is_saved_only_when_it_changes(tmp_path, monkeypatch):
    keeper = SimpleNamespace(id="keeper")
    address = sender_folders.SenderAddress(tmp_path, NEW)
    assert address.reply(keeper.id, OTHER) == {"format": 1, "endpoint": NEW}
    assert address.status([keeper]) == ({"keeper": False}, True)
    address.reply(keeper.id, NEW)
    assert address.status([keeper]) == ({"keeper": True}, False)
    fresh = sender_folders.SenderAddress(tmp_path, NEW)
    assert fresh.status([keeper]) == ({"keeper": True}, False)

    def unexpected_write(*args):
        pytest.fail("The confirmation did not change")

    monkeypatch.setattr(st, "write_atomic", unexpected_write)
    fresh.reply(keeper.id, NEW)


def test_address_service_uses_the_same_permissions_as_folders(tmp_path, monkeypatch):
    keeper = SimpleNamespace(id="keeper", addr="10.254.0.2", ssh_host_key="")
    monkeypatch.setattr(store, "load", lambda directory: [keeper])
    monkeypatch.setattr(
        sender_folders,
        "ThreadingHTTPServer",
        lambda addr, handler: SimpleNamespace(handler=handler),
    )
    blocked = set()
    allowed = sender_folders.keeper_allowed(tmp_path, lambda keepers: blocked)
    folder_list = sender_folders.Folders(tmp_path)
    folder_list.ready = True
    server = sender_folders.make_server(folder_list, allowed, "10.254.0.1")
    handler = server.handler.__new__(server.handler)
    handler.client_address = (keeper.addr, 0)
    replies = []
    handler._send = lambda code, body: replies.append((code, body))

    def get():
        handler.do_GET()
        return replies[-1]

    handler.path = folderlist.PATH
    assert get() == (200, folderlist.payload([]))
    handler.path = "/v1/sender?have=new.example.org%3A51821"
    assert get() == (200, {"format": 1})
    blocked.add(keeper.id)
    assert get()[0] == 403
    handler.path = folderlist.PATH
    assert get()[0] == 403


def test_keeper_ignores_old_sender_and_only_checks_after_a_recent_handshake(
    saved, state, monkeypatch
):
    calls = []
    response = SimpleNamespace(
        status=404, read=lambda size: b'{"format":1}', getheader=lambda name, default: default
    )
    conn = SimpleNamespace(
        request=lambda method, path: calls.append((method, path)),
        getresponse=lambda: response,
        close=lambda: None,
    )
    monkeypatch.setattr(folders.http.client, "HTTPConnection", lambda *a, **k: conn)
    monkeypatch.setattr(folders.time, "time", lambda: NOW)
    monkeypatch.setattr(watch, "handshake_time", lambda: NOW - 200)
    folders.sync_sender(saved, state)
    assert not calls
    monkeypatch.setattr(watch, "handshake_time", lambda: NOW - 10)
    folders.sync_sender(saved, state)
    assert calls == [("GET", "/v1/sender?have=home.example.org%3A51820")]
    assert not (saved / endpoint.FILE).exists()
    response.status = 200
    response.read = lambda size: json.dumps({"format": 1, "endpoint": NEW}).encode()
    monkeypatch.setattr(watch, "resolve", lambda *a: "192.0.2.2")
    folders.sync_sender(saved, state)
    assert endpoint.load(saved).next == NEW
    folders.sync_sender(saved, state)
    assert parse_qs(urlsplit(calls[-1][1]).query) == {"have": [NEW]}


def test_custom_tunnel_subnet_is_checked_after_lookup(saved, state):
    custom = replace(state, sender_addr="10.24.0.1", keeper_addr="10.24.0.2")
    st.save_endpoint(saved, custom)
    endpoint.announce(
        saved, NEW, NOW, lambda line: None, lambda host: "10.24.0.200", "10.24.0.0/24"
    )
    record = endpoint.load(saved)
    assert record.tunnel_subnet == "10.24.0.0/24"
    assert not record.next
    assert not endpoint.resolved_allowed("::ffff:10.24.0.200", custom, record)


def test_promotion_can_finish_after_the_pairing_file_write_fails(saved, state, monkeypatch):
    tunnel = Tunnel(saved, state)
    tunnel.step(180)
    tunnel.step(195)
    tunnel.shake = NOW + 196

    def write_fails(*args):
        raise OSError("write failed")

    with monkeypatch.context() as patch:
        patch.setattr(st, "save_endpoint", write_fails)
        with pytest.raises(OSError):
            tunnel.step(197)
    record = endpoint.load(saved)
    assert record.effective(state.endpoint) == NEW and record.alternate == state.endpoint
    assert st.load(saved) == state
    tunnel.start(NOW + 198)
    tunnel.step(198)
    assert st.load(saved).endpoint == NEW


def test_new_handshake_from_the_old_address_does_not_promote(saved, state):
    tunnel = Tunnel(saved, state)
    tunnel.step(180)
    tunnel.step(195)
    tunnel.watcher.peer_address = lambda: "192.0.2.1:51820"
    tunnel.shake = NOW + 196
    tunnel.step(197)
    assert st.load(saved) == state
    tunnel.watcher.peer_address = lambda: "192.0.2.2:51821"
    tunnel.shake = NOW + 198
    tunnel.step(199)
    assert st.load(saved).endpoint == NEW
