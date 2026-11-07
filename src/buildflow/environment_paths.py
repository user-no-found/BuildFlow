"""Resolve the shared user configuration directory without loading tools."""
import os
from pathlib import Path
from .contracts import BuildError


def config_directory() -> Path:
    """Use XDG_CONFIG_HOME or the user's .config directory on either host."""
    configured = os.environ.get("XDG_CONFIG_HOME")
    path = Path(configured).expanduser() if configured else Path.home() / ".config"
    if not path.is_absolute():
        raise BuildError("XDG_CONFIG_HOME 必须是绝对路径")
    return path / "buildflow"
