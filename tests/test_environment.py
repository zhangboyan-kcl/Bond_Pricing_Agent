import os
from pathlib import Path
from shutil import copyfile, which
import subprocess
from tempfile import TemporaryDirectory
import unittest


SETUP = Path(__file__).resolve().parents[1] / "scripts" / "setup_environment.sh"


@unittest.skipUnless(which("bash"), "Bash is required for the cloud environment setup")
class EnvironmentSetupTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)
        self.repo = self.workspace / "sample checkout"
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        self.setup = scripts / SETUP.name
        copyfile(SETUP, self.setup)
        (self.repo / "requirements.txt").write_text("", encoding="utf-8")
        bootstrap = self.executable("base-python", '''
printf 'base %s\n' "$*" >> "$SETUP_TRACE"
test "$*" = "-m venv .venv" || exit 3
mkdir -p .venv/bin
cp "$SETUP_VENV_FIXTURE" .venv/bin/python
chmod +x .venv/bin/python
''')
        venv = self.executable("venv-python", '''
printf 'venv %s\n' "$*" >> "$SETUP_TRACE"
test -f requirements.txt || exit 4
if [[ "$*" == *" check" ]]; then
    exit "${SETUP_CHECK_EXIT:-0}"
fi
''')
        self.trace = self.workspace / "trace"
        self.env = {
            "PATH": os.environ["PATH"],
            "BOND_SETUP_PYTHON": str(bootstrap),
            "SETUP_TRACE": str(self.trace),
            "SETUP_VENV_FIXTURE": str(venv),
        }

    def executable(self, name, body):
        path = self.workspace / name
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(0o700)
        return path

    def run_setup(self, **env):
        return subprocess.run(
            ["bash", "--noprofile", "--norc", str(self.setup)],
            cwd=self.workspace, env={**self.env, **env}, capture_output=True, text=True, timeout=20,
        )

    def test_fresh_shell_creates_venv_and_always_installs_through_it(self):
        expected_venv_calls = [
            "venv -I -",
            "venv -I -m pip --require-virtualenv --disable-pip-version-check --no-cache-dir install -r requirements.txt",
            "venv -I -m pip --require-virtualenv --disable-pip-version-check check",
        ]
        for _ in range(2):
            result = self.run_setup()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.trace.read_text().splitlines(), ["base -m venv .venv", *expected_venv_calls, *expected_venv_calls],
        )

    def test_setup_propagates_dependency_check_failure(self):
        result = self.run_setup(SETUP_CHECK_EXIT="9")
        self.assertEqual(result.returncode, 9)
