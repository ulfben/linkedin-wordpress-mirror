"""Print the identity and environment after one real privilege drop."""

import json
import os
import sys

from linkedin_mirror.privileges import drop_privileges


def main() -> int:
    settings = json.loads(sys.argv[1])
    identity = drop_privileges(settings)
    regained = False
    try:
        os.seteuid(0)
        regained = True
    except OSError:
        pass
    old_umask = os.umask(0)
    os.umask(old_umask)
    print(
        json.dumps(
            {
                "uid": os.getuid(),
                "euid": os.geteuid(),
                "resuid": os.getresuid(),
                "gid": os.getgid(),
                "egid": os.getegid(),
                "resgid": os.getresgid(),
                "groups": os.getgroups(),
                "expected_groups": list(identity.groups),
                "cwd": os.getcwd(),
                "umask": old_umask,
                "regained": regained,
                "environment": dict(os.environ),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
