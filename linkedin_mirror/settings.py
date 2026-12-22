"""Read settings from an environment file without executing it.

The systemd units load the same file with ``EnvironmentFile=``. Commands run by
hand use this module after ``sudo``: root can read a file the service user
cannot, then the command drops privileges before doing any work.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SETTINGS_PATH = Path("/etc/linkedin-mirror/environment")

SETTING_NAMES = frozenset(
    {
        "LINKEDIN_ORGANIZATION_URN",
        "MIRROR_TOKEN",
        "MIRROR_STATE_DIR",
        "MIRROR_USER",
        "MIRROR_GROUPS",
        "WORDPRESS_PATH",
        "WORDPRESS_AUTHOR_ID",
        "WORDPRESS_CATEGORY_ID",
        "WORDPRESS_TAG_ID",
        "WP_CLI",
        "WP_CLI_CACHE_DIR",
        "OMIT_TRAILING_PERSON_TAGS",
    }
)

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "'": "'"}


class SettingsError(ValueError):
    """A settings problem that can be explained without printing the file."""


@dataclass(frozen=True)
class LoadedSettings:
    values: dict[str, str]
    file_values: dict[str, str]
    path: Path
    used_file: bool


def load_settings(
    path: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    as_root: bool | None = None,
) -> LoadedSettings:
    """Load a settings file and let existing environment values win.

    ``path`` is the default systemd environment file unless ``--config`` named
    another one. A missing default file is allowed when the environment
    already has the settings; an explicitly named file must exist.

    The same goes for a default file this user cannot read. systemd reads
    ``EnvironmentFile=`` as root, so a unit may run with every setting it needs
    and no access to the file they came from.
    """
    environment = os.environ if environ is None else environ
    explicit = path is not None
    settings_path = DEFAULT_SETTINGS_PATH if path is None else Path(path)
    root = os.geteuid() == 0 if as_root is None else as_root

    file_values: dict[str, str] = {}
    used_file = False
    try:
        with settings_path.open("r", encoding="utf-8", newline="") as handle:
            if root:
                _check_file(settings_path, handle.fileno())
            text = handle.read()
        file_values = _parse(text, settings_path)
        used_file = True
    except FileNotFoundError:
        if explicit:
            raise SettingsError(f"Settings file {settings_path} does not exist.") from None
    except PermissionError:
        if explicit or root:
            raise SettingsError(f"Cannot read {settings_path}: permission denied. Run it with sudo.") from None
    except IsADirectoryError:
        raise SettingsError(f"Cannot read {settings_path}: it is a directory.") from None
    except UnicodeDecodeError:
        raise SettingsError(f"Cannot read {settings_path}: it is not valid UTF-8.") from None
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise SettingsError(f"Cannot read {settings_path}: {detail}.") from None

    values = {name: environment[name] for name in SETTING_NAMES if name in environment}
    for name, value in file_values.items():
        values[name] = environment[name] if name in environment else value

    return LoadedSettings(values=values, file_values=file_values, path=settings_path, used_file=used_file)


def _check_file(path: Path, descriptor: int) -> None:
    metadata = os.fstat(descriptor)
    if not stat.S_ISREG(metadata.st_mode):
        raise SettingsError(f"Refusing {path}: it must be a regular file.")
    if metadata.st_uid != 0 or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise SettingsError(f"Refusing {path}: it must be owned by root and not writable by group or others.")


def _parse(text: str, path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if "=" not in line:
            raise _bad_line(path, number)
        raw_name, raw_value = line.split("=", 1)
        name = raw_name.strip()
        if not _KEY.fullmatch(name):
            raise _bad_line(path, number)
        values[name] = _value(raw_value.strip(), path, number)
    return values


def _value(raw: str, path: Path, number: int) -> str:
    if not raw or raw[0] not in ("'", '"'):
        return raw
    quote = raw[0]
    result: list[str] = []
    index = 1
    while index < len(raw):
        character = raw[index]
        if character == quote:
            if raw[index + 1 :].strip():
                raise _bad_line(path, number)
            return "".join(result)
        if quote == '"' and character == "\\":
            index += 1
            if index >= len(raw):
                raise _bad_line(path, number)
            escaped = raw[index]
            result.append(_ESCAPES.get(escaped, "\\" + escaped))
        else:
            result.append(character)
        index += 1
    raise _bad_line(path, number)


def _bad_line(path: Path, number: int) -> SettingsError:
    return SettingsError(f"Refusing {path}: line {number} is not KEY=value, a quoted value, or a comment.")
