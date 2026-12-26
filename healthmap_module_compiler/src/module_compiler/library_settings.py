"""Per-user UI settings only; never used by the compilation pipeline."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import tempfile


@dataclass(frozen=True)
class LibrarySettings:
    enabled: bool = False
    directory: str = ""


def settings_path():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "WiRED" / "ModuleCompiler" / "settings.json"


def validate(settings):
    if "\x00" in settings.directory:
        return "The shared asset directory path is invalid."
    if not settings.enabled:
        return None
    if not settings.directory:
        return "Enter a directory path before enabling the library."
    try:
        directory = Path(settings.directory)
        if not directory.is_absolute():
            return "Enter an absolute directory path."
        if not directory.exists():
            return "The shared asset directory does not exist or is unavailable."
        if not directory.is_dir():
            return "The shared asset path must be a directory."
        if not os.access(directory, os.R_OK | os.X_OK):
            return "The shared asset directory is not readable."
    except (OSError, ValueError):
        return "The shared asset directory is invalid or unavailable."
    return None


class SettingsStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or type(data.get("enabled")) is not bool
                    or not isinstance(data.get("directory"), str)
                    or "\x00" in data["directory"]):
                raise ValueError("Invalid settings")
            return LibrarySettings(data["enabled"], data["directory"]), None
        except FileNotFoundError:
            return LibrarySettings(), None
        except (OSError, ValueError, UnicodeError):
            return LibrarySettings(), "Saved library settings could not be read; the library is disabled."

    def save(self, settings):
        error = validate(settings)
        if error:
            return error
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".settings-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"enabled": settings.enabled, "directory": settings.directory},
                          stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except (OSError, ValueError, UnicodeError):
            return "Library settings could not be saved. Previous saved settings have been preserved."
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        return None
