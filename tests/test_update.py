"""Exercise the real update command against two disposable local Git repositories."""
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def git(folder, *args):
    return subprocess.check_output(["git", "-C", folder, *args], text=True).strip()


@pytest.mark.parametrize("failure", ["none", "health", "install", "both_unhealthy"])
def test_update_restores_exact_revision_and_service(tmp_path, failure):
    origin, app = tmp_path / "origin", tmp_path / "app"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "user.name", "Koi test")
    git(origin, "config", "user.email", "test@example.invalid")
    installer = origin / "install.sh"
    installer.write_text('touch "$TEST_DIR/old-installer-ran"\nexit 1\n')
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "working")
    before = git(origin, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", "--no-local", str(origin), str(app))
    # Exercise the real installer's checkout step, without any host installation.
    source = (ROOT / "install.sh").read_text()
    checkout = source[source.index('  if [ -n "${KOI_INSTALL_REV'):source.index('  $SUDO chmod 755')]
    installer.write_text('''set -eu
PREFIX="$TEST_DIR/app"
SUDO=""
die() { exit 1; }
[[ $KOI_INSTALL_REV = "$AFTER" && $KOI_NO_START = 1 ]]
''' + checkout + '''
echo new > "$TEST_DIR/service"
[[ $FAILURE != install ]]
''')
    git(origin, "commit", "-qam", "candidate")
    after = git(origin, "rev-parse", "HEAD")
    (tmp_path / "service").write_text("original\n")
    (tmp_path / "healthy").write_text("stale\n")
    script = (ROOT / "bin/koi-pond").read_text().replace("APP=/opt/koi-pond", 'APP="$TEST_DIR/app"')
    script = script.replace("STATE=/var/lib/koi-pond", 'STATE="$TEST_DIR"').replace(
        "unit=/etc/systemd/system/koi-pond.service", 'unit="$TEST_DIR/service"')
    (tmp_path / "cli").write_text(script)
    for name, code in {
        "sudo": 'exec "$@"',
        "journalctl": "exit 0",
        "sleep": "exit 0",
        "python3": 'touch "$TEST_DIR/alert"',
        "systemctl": '''
if [[ $1 == start ]]; then
    current=$(git -C "$TEST_DIR/app" rev-parse HEAD)
    echo "$current" >> "$TEST_DIR/started"
    if [[ $FAILURE == none || ( $current == "$BEFORE" && $FAILURE != both_unhealthy ) ]]; then
        echo fresh > "$TEST_DIR/healthy"
    fi
fi
exit 0''',
    }.items():
        file = tmp_path / name
        file.write_text("#!/bin/bash\n" + code + "\n")
        file.chmod(0o755)
    env = dict(PATH=f"{tmp_path}:{os.environ['PATH']}", TEST_DIR=str(tmp_path),
               BEFORE=before, AFTER=after, FAILURE=failure)
    result = subprocess.run(["bash", "cli", "update"], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=15)
    expected = after if failure == "none" else before
    assert result.returncode == int(failure != "none"), result.stderr
    assert git(app, "rev-parse", "HEAD") == expected
    assert (tmp_path / "started").read_text().splitlines()[-1] == expected
    assert (tmp_path / "service").read_text().strip() == ("new" if failure == "none" else "original")
    assert not (tmp_path / "old-installer-ran").exists()
    assert (tmp_path / "alert").exists() == (failure in ("health", "install"))
    if failure == "both_unhealthy":
        assert "could not be verified" in result.stderr
    else:
        assert f"Running {expected}" in result.stdout
