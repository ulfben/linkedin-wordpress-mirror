"""Give up root before a command touches the queue, WP-CLI or the filesystem.

The order is deliberate. Supplementary groups must be set before the group ID,
and the group ID before the user ID: after ``setuid`` the process no longer has
the privilege to change any of them. ``setuid`` from root sets the real,
effective and saved user ID together, so a later ``seteuid(0)`` cannot succeed.
The checks at the end prove that all three IDs changed and that no root group
was left behind.
"""

from __future__ import annotations

import grp
import os
import pwd
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

DEFAULT_USER = "linkedin-mirror"
SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
WORKER_UMASK = 0o027


class PrivilegeError(RuntimeError):
    """A service identity that cannot be adopted safely."""


@dataclass(frozen=True)
class Identity:
    user: str
    uid: int
    gid: int
    groups: tuple[int, ...]
    home: str


def resolve_identity(user_name: str, group_names: Iterable[str]) -> Identity:
    """Look up the service user and its exact supplementary groups."""
    if not user_name:
        raise PrivilegeError("MIRROR_USER must name a service user.")
    try:
        account = pwd.getpwnam(user_name)
    except KeyError:
        raise PrivilegeError(f"Unknown service user: {user_name}") from None
    if account.pw_uid == 0:
        raise PrivilegeError("MIRROR_USER must not be root.")
    if account.pw_gid == 0:
        raise PrivilegeError("The service user's primary group must not have ID 0.")

    try:
        own_groups = os.getgrouplist(account.pw_name, account.pw_gid)
    except OSError as exc:
        raise PrivilegeError(f"Cannot list the groups for {user_name}: {exc}") from None
    if 0 in own_groups:
        raise PrivilegeError(f"The service user {user_name} belongs to the root group.")

    extra_groups = []
    for name in group_names:
        try:
            group = grp.getgrnam(name)
        except KeyError:
            raise PrivilegeError(f"Unknown service group: {name}") from None
        if group.gr_gid == 0:
            raise PrivilegeError(f"MIRROR_GROUPS must not include a group with ID 0: {name}")
        extra_groups.append(group.gr_gid)

    groups = tuple(dict.fromkeys([*own_groups, *extra_groups]))
    if 0 in groups:
        raise PrivilegeError("The service groups must not include a group with ID 0.")
    return Identity(account.pw_name, account.pw_uid, account.pw_gid, groups, account.pw_dir)


def drop_privileges(settings: Mapping[str, str]) -> Identity:
    """Become MIRROR_USER and replace the caller's environment."""
    if os.geteuid() != 0:
        raise PrivilegeError("Privilege dropping is only available when started as root.")

    user_name = settings.get("MIRROR_USER", DEFAULT_USER)
    identity = resolve_identity(user_name, _group_names(settings.get("MIRROR_GROUPS", "")))
    clean_environment = {
        **settings,
        "HOME": identity.home,
        "USER": identity.user,
        "LOGNAME": identity.user,
        "PATH": SAFE_PATH,
    }

    try:
        os.chdir("/")
        os.setgroups(list(identity.groups))
        os.setgid(identity.gid)
        os.setuid(identity.uid)
    except OSError as exc:
        raise PrivilegeError(f"Cannot become {identity.user}: {exc}") from None

    _verify(identity)
    os.environ.clear()
    os.environ.update(clean_environment)
    os.umask(WORKER_UMASK)
    return identity


def _group_names(value: str) -> list[str]:
    return [name.strip() for name in value.split(",") if name.strip()]


def _verify(identity: Identity) -> None:
    if os.getresuid() != (identity.uid, identity.uid, identity.uid):
        raise PrivilegeError("Root could still be regained after changing user.")
    if os.getresgid() != (identity.gid, identity.gid, identity.gid):
        raise PrivilegeError("The service group did not take effect.")
    if sorted(os.getgroups()) != sorted(identity.groups):
        raise PrivilegeError("The service user's supplementary groups did not take effect.")
