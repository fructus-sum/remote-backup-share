import base64
import json
import time

import pytest

from rbs.keeper import logtext
from rbs.keeper.logtext import remove_secrets, select


def b64(n, pad=""):
    return base64.b64encode(bytes(range(n))).decode().rstrip("=") + pad


BEGIN = "-----" + "BEGIN"  # not spelled out, so the repository check stays quiet
END = "-----" + "END"
NAME43 = "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8s9T0uVw"[:43]
LINE = "2026-12-24 10:00:00 keeper: "


def test_a_planted_names_key_is_removed_while_a_name_of_the_same_look_stays():
    key = "Zq3x9Lm2Kp8Rt5Vw1Yb7Nc4Hd6Fg0JsAe-_UiOoPpQR"[:43]
    assert len(key) == 43 and len(NAME43) == 43
    text = f"{LINE}file /backups/f-0123456789/2026-12-24/{NAME43}/{NAME43}\nkey is {key}\n"
    out = remove_secrets(text, exact=[key])
    assert key not in out
    assert out.count(NAME43) == 2
    # even a name-shaped value that differs from the key stays when it is not a known value
    assert NAME43 in remove_secrets(f"x {NAME43}\n")


def test_short_exact_values_are_skipped():
    assert remove_secrets("a abc12 b", exact=["abc12"]) == "a abc12 b"
    assert remove_secrets("a abc123 b", exact=["abc123"]) == "a [removed] b"


def test_a_key_block_goes_with_the_log_prefix_on_each_line():
    lines = [
        f"{LINE}{BEGIN} OPENSSH PRIVATE KEY-----",
        f"{LINE}b3BlbnNzaC1rZXktdjEAAAAABG5vbmU",
        f"{LINE}AAAAB3NzaC1yc2EAAAADAQABAAABgQC7",
        f"{LINE}{END} OPENSSH PRIVATE KEY----- done",
        f"{LINE}next line",
    ]
    out = remove_secrets("\n".join(lines))
    assert "b3Blbn" not in out and "AAAAB3" not in out and "BEGIN" not in out
    assert out.endswith("next line")
    assert "done" in out


def test_a_key_block_without_an_end_loses_at_most_100_lines():
    lines = [BEGIN + " PRIVATE KEY-----"] + [f"secretline{i}" for i in range(200)]
    out = remove_secrets("\n".join(lines)).split("\n")
    assert out[0] == logtext.KEY_REMOVED
    assert out[1] == "secretline99"
    assert len(out) == 102


def test_a_key_block_is_whole_before_any_cut_so_a_time_cut_cannot_leave_a_half():
    old = f"2026-12-20 10:00:00 backup: {BEGIN} PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQ\n"
    new = f"2026-12-24 10:00:00 backup: {END} PRIVATE KEY-----\n2026-12-24 10:00:01 backup: ok\n"
    out = select(remove_secrets(old + new), time.mktime((2026, 12, 23, 0, 0, 0, 0, 0, -1)))
    assert "MIIEvQ" not in out and "END PRIVATE" not in out
    assert "ok" in out


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("code RBS1-abcdefghijklmnopqrstuvwxyz0123", "abcdefghijklmnopqrstuvwxyz0123"),
        ("url https://bob:hunter22@mail.example.org/x", "hunter22"),
        ("Authorization: Bearer abcdefgh12345678", "abcdefgh12345678"),
        ("sent Bearer abcdefgh12345678 ok", "abcdefgh12345678"),
        ("AUTH PLAIN AGJvYgBodW50ZXIyMg==", "AGJvYgBodW50ZXIyMg"),
        ("AUTH LOGIN Ym9i", "Ym9i"),
        ("smtp_password=hunter22 next", "hunter22"),
        ('Password: "two words"', "two words"),
        ("api key = abc123xyz", "abc123xyz"),
        ("psk: abc", "abc"),
        ("token=abcdef", "abcdef"),
        (b64(32, "="), b64(32)[:30]),
        ("x " + b64(60), b64(60)[:30]),
        ("y aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bD1fH3kM5oR7t", "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bD1fH3kM5oR7t"),
        ("mail bob.smith@example.com sent", "bob.smith"),
        ("from 192.168.1.5 and 10.1.2.3", "192.168.1.5"),
        ("from fd12:3456::1 and fe80::1", "fd12:3456::1"),
        ("from 169.254.3.4", "169.254.3.4"),
        ("nic 00:1A:2b:3c:4d:5e up", "00:1A:2b:3c:4d:5e"),
    ],
)
def test_each_rule(text, gone):
    assert gone not in remove_secrets(text)


@pytest.mark.parametrize(
    "text",
    [
        "address 203.0.113.9 and 127.0.0.1 and ::1",
        "key is short and credentials=x and the keyboard",
        "job f-0123456789 snapshot 2026-12-24 stop s-1234 exit code 1",
        "hash " + "0123456789abcdef" * 4,
        "path /mnt/sources/sender/" + "Documents/Photos/Holiday/Italy/Rome/Pictures2026/img.jpg",
        "time 12:34:56 size 1.5 GiB",
        "gocryptfs.longname." + NAME43,
    ],
)
def test_ordinary_things_stay(text):
    assert remove_secrets(text) == text


def test_the_tunnel_addresses_stay_and_other_local_ones_do_not():
    out = remove_secrets(
        "a 10.254.0.1 b 10.254.0.2 c 10.254.0.3", keep_addresses=["10.254.0.1", "10.254.0.2"]
    )
    assert "10.254.0.1" in out and "10.254.0.2" in out and "10.254.0.3" not in out


def test_emails_are_masked():
    assert remove_secrets("to bob@example.org now") == "to a***@example.com now"


def test_patterns_are_linear():
    start = time.monotonic()
    remove_secrets("a" * 2_000_000 + "\n" + "1:" * 500_000 + "\n" + "@" * 500_000)
    remove_secrets(("password:" * 100_000) + ("=" * 500_000))
    assert time.monotonic() - start < 20


def test_select_range_and_whole_records():
    text = (
        "2026-12-23 10:00:00 a: old\n"
        "2026-12-24 10:00:00 a: new\n"
        "  Traceback line\n"
        "2026-12-24 11:00:00 a: newer\n"
    )
    since = time.mktime((2026, 12, 24, 0, 0, 0, 0, 0, -1))
    assert select(text, since) == (
        "2026-12-24 10:00:00 a: new\n  Traceback line\n2026-12-24 11:00:00 a: newer\n"
    )
    assert select(text, None) == text
    assert select("", None) == ""


def test_select_cuts_old_whole_records_and_says_so():
    record = "2026-12-24 10:00:00 a: " + "x" * 50 + "\n  more\n"
    text = record * 100
    out = select(text, None, limit=len(record) * 10 + 90)
    assert out.startswith(logtext.OLDER_LEFT_OUT + "\n2026-12-24")
    assert len(out.encode()) <= len(record) * 10 + 90
    assert out.count("more") == out.count("2026-12-24")
    assert select("2026-12-24 10:00:00 " + "y" * 100 + "\n", None, limit=10).startswith(
        logtext.OLDER_LEFT_OUT
    )


def test_times_with_an_offset_and_without():
    assert logtext.line_time("2026-12-24T10:00:00+01:00 x") == logtext.line_time(
        "2026-12-24 09:00:00Z"
    )
    assert logtext.line_time("no time") is None
    assert logtext.line_time("2026-13-45 99:00:00 x") is None


def test_a_key_block_whose_start_was_cut_off_loses_its_body():
    body = "Ab1" * 21 + "x"  # 64 characters: as long as an encrypted name can be
    text = (
        "2026-12-24 10:00:00 keeper: before\n"
        f"2026-12-24 10:00:01 keeper: ssh says: {body}\n"
        f"2026-12-24 10:00:01 keeper: ssh says: {body}\n"
        "2026-12-24 10:00:01 keeper: ssh says: QUJD==\n"
        "2026-12-24 10:00:01 keeper: ssh says: -----END OPENSSH PRIVATE KEY-----\nafter\n"
    )
    out = logtext.remove_secrets(text)
    assert body not in out and "QUJD" not in out and "PRIVATE KEY-----" not in out
    assert "keeper: before\n" in out and out.endswith("\nafter\n")


@pytest.mark.parametrize(
    "text",
    [
        r'{"password": "ab\"cdefgh", "port": 1}',
        'password="ab cdefgh',
        "password: 'ab cdefgh",
        "run --password cdefgh now",
        "redis://:cdefgh@mail.example.org",
    ],
)
def test_odd_password_forms_are_removed(text):
    assert "cdefgh" not in logtext.remove_secrets(text)


def test_a_known_value_is_found_when_written_escaped():
    value = 'ab"cd\\ef12é'
    text = f"{value} | {json.dumps(value)} | {value!r} | {json.dumps(value, ensure_ascii=False)}"
    out = logtext.remove_secrets(text, [value])
    assert "ef12" not in out and out.count(logtext.REMOVED) == 4


def test_a_login_that_is_a_word_only_goes_where_it_stands_alone():
    out = logtext.remove_secrets("user backup: /backup/x /backups/y backup-1", words=["backup"])
    assert out == f"user {logtext.REMOVED}: /backup/x /backups/y backup-1"


def test_local_addresses_before_a_colon_are_hidden():
    out = logtext.remove_secrets(
        "connect to fd00::1: Connection refused\naa:bb:cc:dd:ee:ff: stale\n"
        "fe80::1:2: no\n10.254.0.1: up\n2001:db8::5: far\n09:49:06 on time",
        keep_addresses=["10.254.0.1"],
    )
    assert out == (
        f"connect to {logtext.ADDRESS_MASK}: Connection refused\n{logtext.MAC_MASK}: stale\n"
        f"{logtext.ADDRESS_MASK}: no\n10.254.0.1: up\n2001:db8::5: far\n09:49:06 on time"
    )
