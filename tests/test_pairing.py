import json
import time
from pathlib import Path

import pytest
from conftest import key

from rbs import pairing_code as pc
from rbs import state as st
from rbs.sender import pairing, render, store

NET = store.Network.parse(None, None)
ENDPOINT = "home.example.org:51820"
HOST = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGhvc3Rob3N0aG9zdGhvc3Rob3N0aG9zdGhvc3Rob3N0"
NAMES = "n" * 43
T0 = 1_800_000_000.0
_n = iter(range(10, 250))


@pytest.fixture
def app(tmp_path):
    st.write_atomic(tmp_path / "wg" / "public.key", key(1) + "\n")
    st.write_atomic(tmp_path / "wg" / "private.key", key(9) + "\n")
    return tmp_path


def invite(app, name="Sam", at=T0):
    n = next(_n)
    return pairing.invite(
        name, app, NET, ENDPOINT, now=lambda: at,
        genkey=lambda: key(n), pubkey=lambda private: key(n + 100),
        genpsk=lambda: key(n + 50), token=lambda: f"token-{n}-" + "x" * 30,
    )  # fmt: skip


class Fake:
    """A pairing context with the outside world replaced."""

    def __init__(self, app, tests=lambda keeper: None):
        self.reloads = 0
        self.events: list[str] = []
        self.at = T0 + 10
        self.ctx = pairing.Context(
            directory=app, net=NET, endpoint=ENDPOINT, reload=self.reload, tests=tests,
            now=lambda: self.at, genpsk=lambda: key(77), screen_key=self.screen_key,
            sleep=lambda seconds: self.events.append(f"sleep {seconds}"),
        )  # fmt: skip

    def reload(self):
        self.reloads += 1
        self.events.append("reload")

    @staticmethod
    def screen_key(path: Path) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("PRIVATE")
        path.with_name(path.name + ".pub").write_text("ssh-ed25519 AAAA")
        return "ssh-ed25519 " + HOST.split()[1]


def start_body(code_text, **changes):
    code = pc.decode(code_text, T0)
    body = {"token": code.token, "wg_public": key(60), "ssh_host_key": HOST, "names_key": NAMES}
    body.update(changes)
    return body


def started(app, fake, name="Sam"):
    text, entry = invite(app, name)
    reply = pairing.handle_start(fake.ctx, start_body(text), entry.addr)
    return text, entry, reply


# --- making a code ----------------------------------------------------------------------------


def test_invite_saves_only_a_hash_and_reserves_an_address(app):
    text, entry = invite(app)
    code = pc.decode(text, T0)
    assert code.keeper_addr == entry.addr == "10.254.0.2"
    assert code.expires == T0 + 24 * 3600 == entry.expires
    saved = (app / "pairing" / f"{entry.id}.json").read_text()
    assert code.token not in saved and code.bootstrap_key not in saved
    assert json.loads(saved)["token_hash"] == pc.token_hash(code.token)
    assert oct((app / "pairing" / f"{entry.id}.json").stat().st_mode & 0o777) == "0o600"
    # A second code gets the next address; a hand-added Keeper skips both.
    assert invite(app, "Pat")[1].addr == "10.254.0.3"
    keeper, _, _ = store.add_keeper("Hand", app, NET, ENDPOINT, "ssh-ed25519 AAAA",
        genkey=lambda: key(5), pubkey=lambda p: key(6), genpsk=lambda: key(7))  # fmt: skip
    assert keeper.addr == "10.254.0.4"


def test_invite_refuses_a_used_name(app):
    invite(app)
    with pytest.raises(st.StateError, match="already exists"):
        invite(app)
    with pytest.raises(st.StateError, match="1 to 64"):
        invite(app, "bad\nname")


def test_waiting_peer_and_firewall_follow_the_entry(app):
    text, entry = invite(app)
    waiting, addrs = pairing.live_entries(app, T0 + 5)
    conf = render.render_wg_conf(key(9), NET, [], None, waiting)
    assert f"PublicKey = {entry.bootstrap_pub}" in conf
    assert f"PresharedKey = {entry.bootstrap_psk}" in conf
    assert f"AllowedIPs = {entry.addr}/32" in conf and "Endpoint" not in conf
    nft = render.render_nft(NET, [], addrs)
    assert f"ip saddr {{ {entry.addr} }} tcp dport 7480 accept" in nft
    assert "7480" not in render.render_nft(NET, [], [])
    # Once it has run out, neither the peer nor the port is open.
    waiting, addrs = pairing.live_entries(app, T0 + 24 * 3600)
    assert waiting == [] and addrs == []


def test_expiry_removes_entries_and_takes_back_unfinished_keepers(app):
    fake = Fake(app)
    _, e1 = invite(app, "One")
    _, e2, reply = started(app, fake, "Two")
    assert reply.status == 200 and store.load(app)
    assert pairing.expire(app, T0 + 60) is False
    # The unfinished one is taken back and its code waits again.
    assert pairing.expire(app, T0 + 10 + pairing.STARTED_WINDOW_SECONDS + 1) is True
    assert store.load(app) == [] and not list((app / "screen").glob("*.key"))
    again = {w.id: w for w in store.load_waiting(app)}
    assert again[e2.id].state == "waiting" and again[e2.id].keeper_id == ""
    # Past 24 hours everything goes.
    assert pairing.expire(app, T0 + 24 * 3600) is True
    assert store.load_waiting(app) == [] and e1.id


# --- /pair/start ------------------------------------------------------------------------------


def test_start_makes_the_keeper_and_swaps_the_peer(app):
    fake = Fake(app)
    text, entry, reply = started(app, fake)
    assert reply.status == 200
    keeper = store.load(app)[0]
    assert keeper.addr == entry.addr and keeper.public_key == key(60)
    assert keeper.ssh_host_key == HOST and keeper.names_key == NAMES
    assert reply.body["smb_password"] == keeper.smb_password
    assert reply.body["share"] == keeper.share == keeper.smb_user
    assert reply.body["preshared_key"] == keeper.preshared_key == key(77)
    assert reply.body["remote_screen_key"] == keeper.remote_screen_key
    assert store.screen_key_path(keeper.id, app).read_text() == "PRIVATE"
    assert not list((app / "screen").glob("new-*"))
    # The one-time peer is off, the permanent peer is on, the port stays open for now.
    assert pairing.live_entries(app, fake.at)[0] == []
    assert pairing.live_entries(app, fake.at)[1] == [entry.addr]
    assert fake.reloads == 0
    reply.after()
    assert fake.reloads == 1


def test_the_swap_waits_so_the_reply_can_arrive_first(app):
    # The swap cuts the one-time tunnel. Done at once, it can drop a reply that was written but
    # not yet delivered: the Keeper then times out ("The Sender's pairing service did not
    # answer.") and the code is blocked until the started entry is rolled back.
    fake = Fake(app)
    text, entry, reply = started(app, fake)
    assert fake.events == []
    reply.after()
    assert fake.events == [f"sleep {pairing.SWAP_DELAY_SECONDS}", "reload"]
    assert pairing.SWAP_DELAY_SECONDS >= 1


def test_replies_go_out_in_one_write_without_nagle(app):
    server = pairing.make_server(Fake(app).ctx, "127.0.0.1", 0)
    try:
        handler = server.RequestHandlerClass
        assert handler.wbufsize != 0 and handler.disable_nagle_algorithm is True
    finally:
        server.server_close()


def test_start_refuses_bad_callers_and_fields(app):
    fake = Fake(app)
    text, entry = invite(app)
    good = start_body(text)
    cases = [
        (403, dict(good, token="y" * 30), entry.addr),
        (403, {k: v for k, v in good.items() if k != "token"}, entry.addr),
        (403, dict(good, token=5), entry.addr),
        (403, good, "10.254.0.9"),  # not the reserved address
        (400, dict(good, wg_public="short"), entry.addr),
        (400, dict(good, wg_public=5), entry.addr),
        (400, dict(good, ssh_host_key="ssh-ed25519 AAAA\nssh-rsa BBBB"), entry.addr),
        (400, dict(good, ssh_host_key="ssh-ed25519 AAAA x"), entry.addr),
        (400, dict(good, names_key="short"), entry.addr),
        (400, dict(good, names_key="n" * 500), entry.addr),
        (400, dict(good, wg_public=entry.bootstrap_pub), entry.addr),
    ]
    for status, body, client in cases:
        with pytest.raises(pairing.Refused) as exc:
            pairing.handle_start(fake.ctx, body, client)
        assert exc.value.status == status, body
    assert store.load(app) == [] and fake.reloads == 0
    fake.at = entry.expires + 1
    with pytest.raises(pairing.Refused) as exc:
        pairing.handle_start(fake.ctx, good, entry.addr)
    assert exc.value.status == 410


def test_start_twice_is_refused(app):
    fake = Fake(app)
    text, entry, _ = started(app, fake)
    with pytest.raises(pairing.Refused) as exc:
        pairing.handle_start(fake.ctx, start_body(text, wg_public=key(61)), entry.addr)
    assert exc.value.status == 409 and len(store.load(app)) == 1


def test_a_failing_swap_takes_everything_back(app):
    fake = Fake(app)
    fake.ctx.reload = lambda: (_ for _ in ()).throw(OSError("boom"))
    text, entry, reply = started(app, fake)
    reply.after()
    assert store.load(app) == [] and not list((app / "screen").glob("*.key"))
    assert store.load_waiting(app)[0].state == "waiting"


# --- /pair/result -----------------------------------------------------------------------------


def result_body(text, **changes):
    body = {"token": pc.decode(text, T0).token, "ok": True, "posix": True,
            "results": {"handshake": True}}  # fmt: skip
    body.update(changes)
    return body


def test_result_pass_uses_the_code_up(app):
    seen = []
    fake = Fake(app, tests=lambda keeper: seen.append(keeper.name))
    text, entry, reply = started(app, fake)
    reply.after()
    fake.reloads = 0
    done = pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    assert done.body == {"ok": True} and seen == ["Sam"]
    assert [w.state for w in store.load_waiting(app)] == ["done"]
    assert store.load(app)[0].posix is True
    done.after()
    assert fake.reloads == 1
    # The code cannot be used again to start a pairing.
    with pytest.raises(pairing.Refused) as exc:
        pairing.handle_start(fake.ctx, start_body(text), entry.addr)
    assert exc.value.status == 409


def test_a_repeated_result_gets_ok_again_and_changes_nothing(app):
    seen = []
    fake = Fake(app, tests=lambda keeper: seen.append(keeper.name))
    text, entry, reply = started(app, fake)
    reply.after()
    first = pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    first.after()
    keepers, waiting, reloads = store.load(app), store.load_waiting(app), fake.reloads
    again = pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    assert again.status == 200 and again.body == {"ok": True} and again.after is None
    assert seen == ["Sam"]  # the Sender's tests did not run again
    assert store.load(app) == keepers and store.load_waiting(app) == waiting
    assert fake.reloads == reloads
    with pytest.raises(pairing.Refused):  # another address cannot use it
        pairing.handle_result(fake.ctx, result_body(text), "10.254.0.9")


def test_a_done_entry_keeps_its_address_open_for_a_short_window_only(app):
    fake = Fake(app)
    text, entry, reply = started(app, fake)
    pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    waiting, addrs = pairing.live_entries(app, T0 + 60)
    assert waiting == [] and addrs == [entry.addr]
    assert pairing.expire(app, T0 + 60) is False
    late = T0 + 10 + pairing.STARTED_WINDOW_SECONDS + 1  # the short window is over
    assert pairing.live_entries(app, late) == ([], [])
    fake.at = late
    with pytest.raises(pairing.Refused) as exc:
        pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    assert exc.value.status == 403
    assert pairing.expire(app, late) is True
    assert store.load_waiting(app) == [] and len(store.load(app)) == 1  # the Keeper stays
    fake2 = Fake(app)
    text2, entry2 = invite(app, "Ann")
    pairing.handle_start(fake2.ctx, start_body(text2, wg_public=key(61)), entry2.addr)
    pairing.handle_result(fake2.ctx, result_body(text2), entry2.addr)
    with pytest.raises(st.StateError):  # a finished pairing is not a waiting code to cancel
        pairing.cancel_and_apply(app, entry2.id, lambda: True)
    assert len(store.load(app)) == 2


def test_result_failure_from_the_keeper_rolls_back(app):
    fake = Fake(app)
    text, entry, reply = started(app, fake)
    reply.after()
    fake.reloads = 0
    done = pairing.handle_result(
        fake.ctx, result_body(text, ok=False, step="The share is not read-only."), entry.addr
    )
    assert done.body == {"ok": False, "step": "The share is not read-only."}
    assert len(store.load(app)) == 1  # the reply goes out first, then it is taken back
    done.after()
    assert store.load(app) == [] and not list((app / "screen").glob("*.key"))
    assert store.load_waiting(app)[0].state == "waiting" and fake.reloads == 1
    # The same code starts again.
    again = pairing.handle_start(fake.ctx, start_body(text, wg_public=key(62)), entry.addr)
    assert again.status == 200 and store.load(app)[0].public_key == key(62)


def test_result_failure_from_the_sender_tests_rolls_back(app):
    fake = Fake(app, tests=lambda keeper: "The Sender could not open the remote screen.")
    text, entry, reply = started(app, fake)
    done = pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    assert done.body["ok"] is False and "remote screen" in done.body["step"]
    done.after()
    assert store.load(app) == [] and store.load_waiting(app)[0].state == "waiting"


def test_result_needs_a_started_pairing_and_good_fields(app):
    fake = Fake(app)
    text, entry = invite(app)
    with pytest.raises(pairing.Refused) as exc:  # not started
        pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    assert exc.value.status == 409
    pairing.handle_start(fake.ctx, start_body(text), entry.addr)
    bad = [
        result_body(text, ok="yes"),
        result_body(text, step="a\nb"),
        result_body(text, step="s" * 600),
        result_body(text, posix="yes"),
        result_body(text, results=[1]),
        result_body(text, results={"Bad Name": True}),
        result_body(text, results={"handshake": "ok"}),
        result_body(text, results={f"t{i}": True for i in range(30)}),
    ]
    for body in bad:
        with pytest.raises(pairing.Refused) as exc:
            pairing.handle_result(fake.ctx, body, entry.addr)
        assert exc.value.status in (400, 403), body
    with pytest.raises(pairing.Refused):
        pairing.handle_result(fake.ctx, result_body(text), "10.254.0.9")
    assert len(store.load(app)) == 1  # nothing above changed anything


def test_remove_deletes_the_screen_key_and_stored_keys(app):
    fake = Fake(app)
    text, entry, reply = started(app, fake)
    pairing.handle_result(fake.ctx, result_body(text), entry.addr)
    keeper = store.load(app)[0]
    assert store.screen_key_path(keeper.id, app).exists()
    store.remove_keeper(keeper.id, app)
    assert not store.screen_key_path(keeper.id, app).exists()
    assert store.load(app) == []


def test_body_limit_is_small():
    assert pairing.MAX_BODY <= 8192
    assert time.time() > 0
