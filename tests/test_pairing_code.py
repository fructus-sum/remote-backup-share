import base64

import pytest
from conftest import key

from rbs import pairing_code as pc

NOW = 1_800_000_000


def make(**changes) -> pc.Code:
    fields = {
        "endpoint": "home.example.org:51820",
        "sender_pub": key(1),
        "bootstrap_key": key(2),
        "bootstrap_psk": key(3),
        "keeper_addr": "10.254.0.2",
        "sender_addr": "10.254.0.1",
        "token": "t" * 32,
        "expires": NOW + pc.LIFETIME_SECONDS,
    }
    fields.update(changes)
    return pc.Code(**fields)


def test_round_trip_is_one_clean_line():
    text = pc.encode(make())
    assert text.startswith("RBS1-")
    assert text.isascii() and not any(c.isspace() for c in text)
    assert pc.decode(text, NOW) == make()
    # Chat programs often wrap or pad what is pasted.
    assert pc.decode(f"  {text[:50]}\n{text[50:]} ", NOW) == make()


def test_a_changed_letter_is_caught():
    text = pc.encode(make())
    mid = len(text) // 2
    other = "A" if text[mid] != "A" else "B"
    with pytest.raises(pc.CodeError, match="damaged"):
        pc.decode(text[:mid] + other + text[mid + 1 :], NOW)


def test_cut_off_or_extended_codes_are_caught():
    text = pc.encode(make())
    for bad in (text[:-3], text[:40], text + "AAAA"):
        with pytest.raises(pc.CodeError, match="damaged|not right"):
            pc.decode(bad, NOW)


def test_not_a_code_and_other_versions():
    for bad in ("", "hello", "RBS1-", "RBS1-!!!!", "x" * 5000):
        with pytest.raises(pc.CodeError, match="not right|damaged"):
            pc.decode(bad, NOW)
    with pytest.raises(pc.CodeError, match="different version"):
        pc.decode("RBS2-" + pc.encode(make())[5:], NOW)


def test_a_code_without_its_start_says_so():
    text = pc.encode(make())
    for cut in range(1, len(pc.PREFIX) + 1):  # "BS1-...", "S1-...", "1-...", "-...", "..."
        with pytest.raises(pc.CodeError, match="missing its start"):
            pc.decode(text[cut:], NOW)
    # Without a sound code behind it, it is still just not right.
    with pytest.raises(pc.CodeError, match="not right"):
        pc.decode(text[5:-3], NOW)
    with pytest.raises(pc.CodeError, match="not right"):
        pc.decode("eyJhIjoxfQ", NOW)


def test_expiry():
    text = pc.encode(make())
    assert pc.decode(text, NOW + pc.LIFETIME_SECONDS - 1)
    with pytest.raises(pc.CodeError, match="run out"):
        pc.decode(text, NOW + pc.LIFETIME_SECONDS)


def test_every_field_is_checked_even_with_a_good_checksum():
    for change in (
        {"endpoint": "no-port"},
        {"endpoint": "bad host:1"},
        {"sender_pub": "short"},
        {"bootstrap_key": base64.b64encode(b"x" * 31).decode()},
        {"keeper_addr": "300.1.1.1"},
        {"keeper_addr": "10.254.0.1"},
        {"token": "short"},
        {"token": 5},
        {"expires": "soon"},
        {"expires": True},
        {"sender_addr": 5},
    ):
        with pytest.raises(pc.CodeError, match="damaged"):
            pc.decode(pc.encode(make(**change)), NOW)


def test_token_hash_is_stable_and_not_the_token():
    assert pc.token_hash("abc") == pc.token_hash("abc")
    assert pc.token_hash("abc") != "abc" and len(pc.token_hash("abc")) == 64
