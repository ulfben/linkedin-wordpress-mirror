import grp
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from linkedin_mirror.privileges import DEFAULT_USER, PrivilegeError, resolve_identity

SERVICE_USER = DEFAULT_USER
EXTRA_GROUP = "www-data"
REPO_ROOT = Path(__file__).resolve().parent.parent


def sudo_is_ready() -> bool:
    if os.geteuid() == 0 or not shutil.which("sudo"):
        return False
    result = subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False)
    return result.returncode == 0


def test_identity_is_ready() -> bool:
    if not sudo_is_ready():
        return False
    try:
        pwd.getpwnam(SERVICE_USER)
        grp.getgrnam(EXTRA_GROUP)
    except KeyError:
        return False
    return True


class IdentityLookupTests(unittest.TestCase):
    def test_unknown_user_is_refused(self):
        with self.assertRaisesRegex(PrivilegeError, "Unknown service user"):
            resolve_identity("linkedin-mirror-no-such-user", [])

    def test_unknown_group_is_refused(self):
        current = pwd.getpwuid(os.getuid()).pw_name
        with self.assertRaisesRegex(PrivilegeError, "Unknown service group"):
            resolve_identity(current, ["linkedin-mirror-no-such-group"])

    def test_user_id_zero_is_refused(self):
        with self.assertRaisesRegex(PrivilegeError, "must not be root"):
            resolve_identity("root", [])

    def test_group_id_zero_is_refused(self):
        current = pwd.getpwuid(os.getuid()).pw_name
        with self.assertRaisesRegex(PrivilegeError, "ID 0"):
            resolve_identity(current, ["root"])


@unittest.skipUnless(test_identity_is_ready(), "needs sudo and the linkedin-mirror test account")
class RootCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp(prefix="lwm-privileges-")
        self.addCleanup(subprocess.run, ["sudo", "-n", "rm", "-rf", self.temp], check=False)
        Path(self.temp).chmod(0o777)
        self.user = pwd.getpwnam(SERVICE_USER)

    def sudo(self, *args, **kwargs):
        return subprocess.run(["sudo", "-n", *args], check=True, **kwargs)

    def root_settings(self, values: dict[str, str], name: str = "environment") -> Path:
        path = Path(self.temp) / name
        path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
        path.chmod(0o600)
        self.sudo("chown", "root:root", str(path))
        return path

    def test_the_drop_sets_exact_ids_groups_environment_and_umask(self):
        extra_gid = grp.getgrnam(EXTRA_GROUP).gr_gid
        settings = {
            "MIRROR_USER": SERVICE_USER,
            "MIRROR_GROUPS": EXTRA_GROUP,
            "MIRROR_STATE_DIR": self.temp,
            "A_SETTING": "kept",
        }
        result = subprocess.run(
            [
                "sudo",
                "-n",
                "env",
                "CALLER_LEAK=should-not-survive",
                sys.executable,
                "-m",
                "tests.privilege_probe",
                json.dumps(settings),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        probe = json.loads(result.stdout)
        expected_groups = set(os.getgrouplist(SERVICE_USER, self.user.pw_gid))
        expected_groups.add(extra_gid)
        self.assertEqual(probe["resuid"], [self.user.pw_uid] * 3)
        self.assertEqual(probe["resgid"], [self.user.pw_gid] * 3)
        self.assertEqual(sorted(probe["groups"]), sorted(expected_groups))
        self.assertEqual(probe["cwd"], "/")
        self.assertEqual(probe["umask"], 0o027)
        self.assertFalse(probe["regained"])
        self.assertEqual(
            set(probe["environment"]),
            {*settings, "HOME", "USER", "LOGNAME", "PATH"},
        )
        self.assertEqual(probe["environment"]["A_SETTING"], "kept")
        self.assertEqual(probe["environment"]["USER"], SERVICE_USER)
        self.assertEqual(probe["environment"]["LOGNAME"], SERVICE_USER)
        self.assertNotIn("CALLER_LEAK", probe["environment"])

    def test_a_queue_created_by_sudo_belongs_to_the_service_user(self):
        state = Path(self.temp) / "state"
        config = self.root_settings(
            {
                "LINKEDIN_ORGANIZATION_URN": "urn:li:organization:123",
                "MIRROR_STATE_DIR": state,
                "MIRROR_USER": SERVICE_USER,
            }
        )
        result = subprocess.run(
            ["sudo", "-n", sys.executable, "-m", "linkedin_mirror", "status", "--config", str(config)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        queue_path = state / "queue.sqlite3"
        state_owner, state_mode = self.sudo(
            "stat", "-c", "%u %a", str(state), capture_output=True, text=True
        ).stdout.split()
        queue_owner, queue_mode = self.sudo(
            "stat", "-c", "%u %a", str(queue_path), capture_output=True, text=True
        ).stdout.split()
        self.assertEqual(int(state_owner), self.user.pw_uid)
        self.assertEqual(int(state_mode, 8), 0o700)
        self.assertEqual(int(queue_owner), self.user.pw_uid)
        self.assertEqual(int(queue_mode, 8), 0o600)

    def test_an_unsafe_settings_file_is_refused_before_work(self):
        state = Path(self.temp) / "state"
        mode_path = self.root_settings(
            {
                "LINKEDIN_ORGANIZATION_URN": "urn:li:organization:123",
                "MIRROR_STATE_DIR": state,
                "MIRROR_USER": SERVICE_USER,
            },
            name="unsafe-mode",
        )
        self.sudo("chmod", "666", str(mode_path))
        result = subprocess.run(
            ["sudo", "-n", sys.executable, "-m", "linkedin_mirror", "status", "--config", str(mode_path)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not writable by group or others", result.stderr)
        self.assertFalse(state.exists())

        owner_path = Path(self.temp) / "unsafe-owner"
        owner_path.write_text(
            "LINKEDIN_ORGANIZATION_URN=urn:li:organization:123\n"
            f"MIRROR_STATE_DIR={state}\n"
            f"MIRROR_USER={SERVICE_USER}\n",
            encoding="utf-8",
        )
        owner_path.chmod(0o600)
        result = subprocess.run(
            ["sudo", "-n", sys.executable, "-m", "linkedin_mirror", "status", "--config", str(owner_path)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("owned by root", result.stderr)
        self.assertFalse(state.exists())

    def test_each_unsafe_identity_stops_before_the_command(self):
        cases = (
            ("unknown user", {"MIRROR_USER": "linkedin-mirror-no-such-user"}, "Unknown service user"),
            ("unknown group", {"MIRROR_USER": SERVICE_USER, "MIRROR_GROUPS": "no-such-group"}, "Unknown service group"),
            ("root user", {"MIRROR_USER": "root"}, "must not be root"),
            ("root group", {"MIRROR_USER": SERVICE_USER, "MIRROR_GROUPS": "root"}, "ID 0"),
        )
        for index, (name, values, message) in enumerate(cases):
            with self.subTest(name=name):
                config = self.root_settings(
                    {
                        "LINKEDIN_ORGANIZATION_URN": "urn:li:organization:123",
                        "MIRROR_STATE_DIR": Path(self.temp) / f"state-{index}",
                        **values,
                    },
                    name=f"environment-{index}",
                )
                result = subprocess.run(
                    ["sudo", "-n", sys.executable, "-m", "linkedin_mirror", "status", "--config", str(config)],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=60,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((Path(self.temp) / f"state-{index}").exists())


if __name__ == "__main__":
    unittest.main()
