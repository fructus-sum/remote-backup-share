import subprocess
import time

from rbs import speed
from rbs.keeper import start, watch
from rbs.sender import start as sender_start

T = watch.Timing(
    check=30, healthy=180, refresh=300, reapply=180, backoff_first=30, backoff_max=300, log_gap=300
)


class Rig:
    """A watcher with fake outside actions."""

    def __init__(self, userspace=False, timing=T):
        self.shake: int | None = 0
        self.address: str | None = "192.0.2.1"
        self.sets: list[str] = []
        self.reapplied = 0
        self.restarted = 0
        self.lines: list[str] = []
        self.set_ok = True
        self.w = watch.Watcher(
            "home.example.org",
            "51820",
            userspace=userspace,
            timing=timing,
            now=1000,
            handshake=lambda: self.shake,
            lookup=lambda host: self.address,
            set_endpoint=self._set,
            reapply=self._reapply,
            restart=self._restart,
            say=self.lines.append,
        )

    def _set(self, target):
        self.sets.append(target)
        return self.set_ok

    def _reapply(self):
        self.reapplied += 1

    def _restart(self):
        self.restarted += 1

    def run(self, start_at, seconds, shake=None):
        """Step every 30 s; `shake` keeps the handshake fresh (a number: its age)."""
        for t in range(start_at, start_at + seconds, 30):
            if shake is not None:
                self.shake = t - shake
            self.w.step(t)


def test_a_fresh_handshake_is_healthy_and_says_nothing():
    r = Rig()
    r.run(1000, 600, shake=10)
    assert r.lines == []
    assert r.reapplied == 0


def test_the_name_is_looked_up_at_once_and_then_every_five_minutes_only_when_it_changed():
    r = Rig()
    r.run(1000, 100, shake=10)
    assert r.sets == ["192.0.2.1:51820"]
    r.run(1100, 600, shake=10)
    assert r.sets == ["192.0.2.1:51820"]  # same address: nothing to set
    r.address = "192.0.2.9"
    r.run(1700, 400, shake=10)
    assert r.sets[-1] == "192.0.2.9:51820"


def test_losing_contact_is_said_once_and_recovery_names_the_time_away():
    r = Rig()
    r.run(1000, 100, shake=10)
    r.run(1100, 1000)  # the handshake stops at 1090
    lost = [x for x in r.lines if x.startswith("Lost contact")]
    assert len(lost) == 1
    assert lost[0].endswith("Trying again.")
    r.shake = 2100
    r.w.step(2100)
    assert r.lines[-1] == "Back in contact with the Sender after 17 minutes."


def test_recovery_looks_the_name_up_again_with_back_off_then_sets_the_peer_up_again():
    r = Rig()
    r.run(1000, 100, shake=10)
    r.sets.clear()
    r.address = "192.0.2.50"
    times = []
    for t in range(1100, 2300, 30):
        before = len(r.sets)
        r.w.step(t)
        if len(r.sets) > before:
            times.append(t)
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert r.sets[0] == "192.0.2.50:51820"
    assert gaps[:4] == [30, 60, 120, 240]  # doubling
    assert max(gaps) <= 300  # never gives up, never waits longer than this
    assert r.reapplied >= 1
    assert r.reapplied < 6  # not every round


def test_no_handshake_ever_is_measured_from_when_the_watcher_started():
    r = Rig()
    r.shake = 0
    r.w.step(1100)
    assert r.lines == []
    r.w.step(1200)
    assert r.lines and r.lines[0].startswith("Lost contact")


def test_a_failed_lookup_keeps_the_last_address_and_says_so_once_per_outage():
    r = Rig()
    r.run(1000, 100, shake=10)
    r.address = None
    r.sets.clear()
    r.run(1100, 900)
    said = [x for x in r.lines if "could not be looked up" in x]
    assert said == ["The Sender's name could not be looked up; using its last address."]
    assert set(r.sets) == {"192.0.2.1:51820"}
    r.address = "192.0.2.1"
    r.shake = 2000
    r.w.step(2000)
    r.w.refresh(2000, force=False)  # a lookup that works again
    r.address = None  # a second outage says it again
    r.shake = 0
    r.w.started = 0
    r.run(2030, 700)
    assert len([x for x in r.lines if "could not be looked up" in x]) == 2


def test_recovery_lines_are_rate_limited():
    r = Rig()
    r.run(1000, 100, shake=10)
    r.run(1100, 3000)
    steps = [x for x in r.lines if x.startswith("Looking up")]
    assert 1 <= len(steps) <= 3000 // 300 + 1


def test_a_dead_builtin_wireguard_is_started_again_only_in_userspace_mode():
    r = Rig(userspace=True)
    r.run(1000, 100, shake=10)
    r.shake = None
    r.w.step(1100)
    assert r.restarted == 1
    assert any("Starting it again" in x for x in r.lines)
    k = Rig(userspace=False)
    k.run(1000, 100, shake=10)
    k.shake = None
    k.w.step(1100)
    assert k.restarted == 0


def test_the_timing_can_be_shortened_for_tests_and_ignores_nonsense():
    t = watch.Timing.from_env(
        {"RBS_TEST_TUNNEL_CHECK_SECONDS": "1", "RBS_TEST_TUNNEL_HEALTHY_SECONDS": "x"}
    )
    assert t.check == 1
    assert t.healthy == 180


def test_a_lookup_that_takes_too_long_counts_as_failed(monkeypatch):
    monkeypatch.setattr(watch.socket, "getaddrinfo", lambda *a, **k: time.sleep(3))
    began = time.monotonic()
    assert watch.resolve("slow.example", timeout=0.2) is None
    assert time.monotonic() - began < 2


def test_a_lookup_returns_an_address(monkeypatch):
    monkeypatch.setattr(
        watch.socket, "getaddrinfo", lambda *a, **k: [(2, 2, 17, "", ("192.0.2.7", 0))]
    )
    assert watch.resolve("x.example") == "192.0.2.7"
    assert watch.with_port("192.0.2.7", "51820") == "192.0.2.7:51820"
    assert watch.with_port("2001:db8::1", "51820") == "[2001:db8::1]:51820"


def test_the_endpoint_is_always_set_as_an_address(state, monkeypatch):
    calls = []
    monkeypatch.setattr(watch, "resolve", lambda host, timeout=5: "192.0.2.7")
    start.set_endpoint(state, lambda cmd, check=True: calls.append(cmd) or 0)
    assert calls[0][-1] == "192.0.2.7:51820"


def test_an_unresolved_name_does_not_stop_the_start(state, monkeypatch, capsys):
    monkeypatch.setattr(watch, "resolve", lambda host, timeout=5: None)
    assert start.set_endpoint(state, lambda *a, **k: pytest_fail()) != 0
    assert "could not be looked up" in capsys.readouterr().out


def pytest_fail():
    raise AssertionError("wg must not be called")


def test_the_supervisor_starts_a_dead_worker_again_and_logs_it(capsys):
    started = []

    class Child:
        def wait(self):
            return -9

    def launch():
        started.append(1)
        return Child()

    sleeps = []
    watch.supervise_worker(start=launch, sleep=sleeps.append, rounds=3)
    assert len(started) == 3
    assert (
        capsys.readouterr().out.count("The tunnel watcher stopped (exit -9). Starting it again.")
        == 3
    )
    assert all(5 <= s <= 60 for s in sleeps)


def test_the_supervisor_survives_a_worker_that_cannot_start(capsys):
    def launch():
        raise OSError("no")

    watch.supervise_worker(start=launch, sleep=lambda s: None, rounds=2)
    assert capsys.readouterr().out.count("could not be started") == 2


def test_the_worker_survives_a_failing_check(state, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(watch.st, "load", lambda d: state)
    monkeypatch.setattr(watch.Watcher, "step", lambda self, now: 1 / 0)
    watch.run_worker(tmp_path, once=True)
    assert "will try again (ZeroDivisionError)" in capsys.readouterr().out


def test_the_handshake_reader(monkeypatch):
    def fake(out, code=0):
        return lambda *a, **k: subprocess.CompletedProcess(a, code, out, "")

    monkeypatch.setattr(watch.subprocess, "run", fake("KEY\t1700000000\n"))
    assert watch.handshake_time() == 1700000000
    monkeypatch.setattr(watch.subprocess, "run", fake("KEY\t0\n"))
    assert watch.handshake_time() == 0
    monkeypatch.setattr(watch.subprocess, "run", fake("", 1))
    assert watch.handshake_time() is None


def test_the_sender_starts_a_dead_builtin_wireguard_again(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        sender_start.proc.WG_SOCKET.__class__, "unlink", lambda self, missing_ok=False: None
    )
    monkeypatch.setattr(
        sender_start, "wireguard_up", lambda d, n, u: calls.append(("up", u)) or "userspace"
    )
    monkeypatch.setattr(
        sender_start,
        "apply_keepers",
        lambda d, n, reload_samba: calls.append(("apply", reload_samba)),
    )
    monkeypatch.delenv("MAX_TRANSFER_SPEED_MBPS", raising=False)
    sender_start.restart_wireguard(tmp_path, None, lambda cmd, check=True: calls.append(cmd) or 0)
    assert calls == [
        ["ip", "link", "del", "wg0"],
        ("up", True),
        speed.quietly(["tc", "qdisc", "del", "dev", "wg0", "root"]),
        speed.quietly(["tc", "qdisc", "del", "dev", "wg0", "clsact"]),
        ("apply", False),
    ]
