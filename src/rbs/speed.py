"""The speed limit setting, shared by the Keeper (incoming) and the Sender (outgoing)."""

from __future__ import annotations

from collections.abc import Callable

from rbs.state import StateError

SETTING = "MAX_TRANSFER_SPEED_MBPS"


def parse_speed(value: str | None) -> int | None:
    """The most megabits per second, or None for no limit."""
    text = (value or "").strip()
    if not text:
        return None
    if not text.isascii() or not text.isdigit() or int(text) > 10000:
        raise StateError(
            f"{SETTING} must be a whole number of megabits per second, "
            "such as 20, or empty for no limit."
        )
    return int(text) or None


def quietly(command: list[str]) -> list[str]:
    """The command with its error text hidden: clearing a cap that is not there is not a problem,
    but `tc` would still print an error that users see in the log."""
    return ["sh", "-c", 'exec "$@" 2>/dev/null', "sh", *command]


def apply_limit(
    mbps: int | None,
    commands: list[list[str]],
    runner: Callable,
    log: Callable[[str], None],
    *,
    limited: str,
    unlimited: str,
    failed: str,
) -> None:
    """Run `commands` (the first clears any old cap and may fail). If the host cannot do it,
    say so and carry on: backups never stop because of this."""
    runner(quietly(commands[0]), check=False)
    try:
        for command in commands[1:]:
            runner(command)
    except (StateError, OSError):
        runner(quietly(commands[0]), check=False)
        log(failed)
        return
    log(limited.format(mbps=mbps) if mbps else unlimited)
