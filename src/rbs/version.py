"""The version of this program. The one source is pyproject.toml; the installed package
carries it."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _version


def get_version() -> str:
    try:
        return _version("rbs")
    except PackageNotFoundError:
        return "unknown"


def banner() -> str:
    return f"Remote Backup Share {get_version()}"
