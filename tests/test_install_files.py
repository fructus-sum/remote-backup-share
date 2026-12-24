"""The install files: the Compose examples in the README and the Unraid templates."""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from test_repo_hygiene import _personal_words, scan

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
TEMPLATES = ROOT / "templates" / "unraid"
REPO_URL = "https://github.com/fructus-sum/remote-backup-share"


# --- a reader for the small part of YAML the examples use ---------------------------------------


def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def parse_yaml(text: str):
    """Mappings, lists of plain values, quoted or plain values and whole-line comments."""
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        assert "\t" not in raw, "tabs are not allowed in YAML"
        lines.append((len(raw) - len(raw.lstrip(" ")), stripped))

    def block(i: int, indent: int):
        if lines[i][1].startswith("- "):
            items = []
            while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("- "):
                items.append(_scalar(lines[i][1][2:]))
                i += 1
            return items, i
        mapping = {}
        while i < len(lines) and lines[i][0] == indent:
            found = re.fullmatch(r"([A-Za-z_][\w.-]*):(?:\s+(.*))?", lines[i][1])
            assert found, f"not a mapping line: {lines[i][1]!r}"
            key, value = found[1], found[2]
            assert key not in mapping, f"{key} is there twice"
            i += 1
            if value:
                mapping[key] = _scalar(value)
            elif i < len(lines) and lines[i][0] > indent:
                mapping[key], i = block(i, lines[i][0])
            else:
                mapping[key] = None
        return mapping, i

    value, end = block(0, lines[0][0])
    assert end == len(lines), f"stopped at {lines[end][1]!r}"
    return value


def compose_examples() -> dict[str, tuple[str, dict]]:
    out = {}
    for block in re.findall(r"```yaml\n(.*?)```", README, re.S):
        data = parse_yaml(block)
        ((name, service),) = data["services"].items()
        out[name] = (block, service)
    return out


def template(name: str) -> ET.Element:
    return ET.parse(TEMPLATES / f"{name}.xml").getroot()


def configs(root: ET.Element, kind: str) -> list[ET.Element]:
    return [c for c in root.findall("Config") if c.get("Type") == kind]


# --- the tests ----------------------------------------------------------------------------------


def test_the_readme_has_a_compose_example_for_each_container():
    examples = compose_examples()
    assert set(examples) == {"rbs-sender", "rbs-keeper"}
    assert examples["rbs-sender"][1]["image"] == "ghcr.io/fructus-sum/rbs-sender:latest"
    assert examples["rbs-keeper"][1]["image"] == "ghcr.io/fructus-sum/rbs-keeper:latest"


def test_the_sender_example_has_what_the_sender_needs():
    text, svc = compose_examples()["rbs-sender"]
    assert set(svc["cap_add"]) == {"NET_ADMIN", "SYS_ADMIN"}
    assert set(svc["devices"]) == {"/dev/fuse:/dev/fuse", "/dev/net/tun:/dev/net/tun"}
    assert "51820:51820/udp" in svc["ports"] and "8080:8080" in svc["ports"]
    assert set(svc["environment"]) == {
        "TZ",
        "SENDER_ENDPOINT",
        "SENDER_PASSWORD",
        "MAX_TRANSFER_SPEED_MBPS",
    }
    assert "/path/to/your/files:/data/files:ro" in svc["volumes"]
    assert any(v.endswith(":/appdata") for v in svc["volumes"])
    assert svc["restart"] == "unless-stopped"
    # the port line says what the left number is for, and that the endpoint must follow it
    assert "left number" in text and "SENDER_ENDPOINT" in text.split("51820:51820/udp")[0]
    assert "First start only" in text


def test_the_apparmor_line_is_only_a_marked_comment():
    for name in ("rbs-sender", "rbs-keeper"):
        text, svc = compose_examples()[name]
        assert "security_opt" not in svc
        assert "# Only on hosts that use AppArmor" in text
        assert "#   - apparmor=unconfined" in text


def test_the_keeper_example_has_what_the_keeper_needs():
    text, svc = compose_examples()["rbs-keeper"]
    assert set(svc["cap_add"]) == {"NET_ADMIN", "SYS_ADMIN", "DAC_READ_SEARCH"}
    assert svc["devices"] == ["/dev/net/tun:/dev/net/tun"]
    assert "ports" not in svc and svc["restart"] == "unless-stopped"
    assert set(svc["environment"]) == {
        "TZ",
        "RBS_PAIRING_CODE",
        "KEEPER_LIMIT_GB",
        "MAX_TRANSFER_SPEED_MBPS",
        "ALLOW_LOG_DOWNLOAD",
    }
    targets = {v.split(":")[1] for v in svc["volumes"]}
    assert targets == {
        "/etc/backup-controller", "/var/lib/backup-controller", "/var/log/backup-controller",
        "/backups", "/var/lib/rbs",
    }  # fmt: skip
    assert "First start only" in text


def test_the_readme_describes_the_address_change_order():
    flat = re.sub(r"\s+", " ", README)
    announce = "set the new `SENDER_ENDPOINT` and restart the Sender"
    confirm = "Wait for every Keeper to confirm"
    change = "before changing your router or port"
    assert flat.index(announce) < flat.index(confirm) < flat.index(change)
    assert "templates/unraid/rbs-sender.xml" in README or "rbs-sender.xml" in README
    assert "docs/restore.md" in README


@pytest.mark.parametrize("name", ["rbs-sender", "rbs-keeper"])
def test_the_template_is_well_formed_and_generic(name):
    root = template(name)
    assert root.tag == "Container" and root.findtext("Name") == name
    assert root.findtext("Repository") == f"ghcr.io/fructus-sum/{name}:latest"
    assert root.findtext("Support") == REPO_URL and root.findtext("Project") == REPO_URL
    assert root.findtext("Privileged") == "false"
    assert root.findtext("Network") == "bridge"
    assert len(root.findtext("Overview")) > 40
    for field in root.findall("Config"):
        assert len(field.get("Description", "")) > 30, field.get("Name")
    text = (TEMPLATES / f"{name}.xml").read_text(encoding="utf-8")
    assert scan(f"templates/unraid/{name}.xml", text, _personal_words()) == []
    assert "apparmor" not in text.lower()  # Unraid does not use AppArmor


def test_the_first_start_fields_are_marked_and_masked():
    for name, var in (("rbs-sender", "SENDER_PASSWORD"), ("rbs-keeper", "RBS_PAIRING_CODE")):
        field = next(c for c in configs(template(name), "Variable") if c.get("Target") == var)
        assert field.get("Mask") == "true" and field.get("Required") == "false"
        assert "First start only" in field.get("Description")
        assert "remove" in field.get("Description")


def test_the_wireguard_port_is_its_own_field():
    root = template("rbs-sender")
    (port,) = [c for c in configs(root, "Port") if c.get("Name") == "WireGuard port (UDP)"]
    assert port.get("Target") == "51820" and port.get("Default") == "51820"
    assert port.get("Mode") == "udp" and port.text == "51820"
    assert "Change it if 51820 is already used on this NAS or router" in port.get("Description")
    assert "same number in SENDER_ENDPOINT" in port.get("Description")


def _extra(root: ET.Element, option: str) -> set[str]:
    return set(re.findall(rf"--{option}[= ](\S+)", root.findtext("ExtraParams")))


@pytest.mark.parametrize("name", ["rbs-sender", "rbs-keeper"])
def test_the_compose_example_and_the_template_agree(name):
    _, svc = compose_examples()[name]
    root = template(name)
    assert svc["image"] == root.findtext("Repository")
    assert _extra(root, "cap-add") == set(svc["cap_add"])
    assert _extra(root, "device") == {d.split(":")[0] for d in svc["devices"]}
    assert "--restart=unless-stopped" in root.findtext("ExtraParams")
    assert {c.get("Target") for c in configs(root, "Variable")} == set(svc["environment"])
    ports = set()
    for p in svc.get("ports", []):
        host, rest = p.split(":")
        container, _, proto = rest.partition("/")
        ports.add((host, container, proto or "tcp"))
    assert {(c.text, c.get("Target"), c.get("Mode")) for c in configs(root, "Port")} == ports
    mounts = set()
    for v in svc["volumes"]:
        parts = v.split(":")
        mounts.add((parts[1], parts[2] if len(parts) > 2 else "rw"))
    assert {(c.get("Target"), c.get("Mode")) for c in configs(root, "Path")} == mounts
    if name == "rbs-sender":
        assert root.findtext("WebUI") == "http://[IP]:[PORT:8080]/"
