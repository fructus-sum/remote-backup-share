import re

from rbs import logs


def test_a_line_has_a_time_then_the_side_then_the_message(capsys):
    logs.log("sender", "Hello.")
    out = capsys.readouterr().out
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d sender: Hello\.\n", out)


def test_routine_lines_are_dropped_and_others_are_kept_and_labelled(capsys):
    lines = [
        "Decrypting master key\n",
        "Filesystem mounted and ready.\n",
        "smbd version 4.22.11 started.\n",
        "Copyright Someone and the Samba Team 1992-2025\n",
        "conn_force_tdis: Forcing close of share 'k-1' (wire_id=0x1)\n",
        "\n",
        "Fusermount: something odd happened\n",
    ]
    logs.relay("sender", "encrypted view", lines)
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1
    assert out[0].endswith(" sender: encrypted view says: Fusermount: something odd happened")


def test_a_child_without_output_is_left_alone():
    child = object()
    assert logs.watch_output(child, "sender", "file share") is child
