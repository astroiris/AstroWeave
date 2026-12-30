"""AstroWeave equipment-control workspace."""

from pathlib import Path

VERSION = "1.0.0"
ASSETS = Path(__file__).with_name("assets")


def portable_settings():
    """The marker in a portable Windows build isolates its settings."""
    package = Path(__file__).resolve().parent
    folder = package.parent.parent
    if package.parent.name == "app" and (folder / "AstroWeave.portable").is_file():
        return folder / "AstroWeave.ini"
    return None
