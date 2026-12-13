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
    clears: list[list[str]],
    attempts: list[list[list[str]]],
    runner: Callable,
    log: Callable[[str], None],
    *,
    limited: str,
    unlimited: str,
    failed: str,
) -> None:
    """Clear any old cap with `clears` (they may fail when there is none), then try each
    attempt (a list of `tc` commands) in turn: kernels differ in which `tc` parts they have.
    The first that works wins. If none does, say so and carry on: backups never stop because
    of this. No `tc` error text reaches the log."""

    def clear() -> None:
        for command in clears:
            runner(quietly(command), check=False)

    clear()
    for attempt in attempts:
        try:
            for command in attempt:
                runner(quietly(command))
        except (StateError, OSError):
            clear()
            continue
        log(limited.format(mbps=mbps))
        return
    if attempts:
        log(failed)
    else:
        log(unlimited)
