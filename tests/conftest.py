import base64

import pytest

from rbs.state import KeeperState


def key(n: int) -> str:
    return base64.b64encode(bytes([n]) * 32).decode()


@pytest.fixture
def state() -> KeeperState:
    return KeeperState(
        endpoint="home.example.org:51820",
        sender_pub=key(1),
        sender_addr="10.254.0.1",
        keeper_addr="10.254.0.2",
        share="k-ab12",
        smb_user="k-ab12",
        remote_screen_key="ssh-ed25519 " + base64.b64encode(b"x" * 40).decode(),
    )
