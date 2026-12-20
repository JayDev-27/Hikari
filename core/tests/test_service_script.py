"""Tests for scripts/hikari-service.sh with a fake macOS launchctl."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "hikari-service.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="shell helper tests run with Git Bash or POSIX bash",
)


BASH = shutil.which("bash") or "bash"  # resolved once: some tests run the script with a reduced PATH


def write_executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


def setup_fake_mac(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "core").mkdir()
    shutil.copy2(SCRIPT, repo / "scripts" / "hikari-service.sh")
    (repo / "core" / ".env").write_text("HIKARI_TELEGRAM_TOKEN=super-secret-token\n")

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    write_executable(fake_bin / "uname", "#!/usr/bin/env bash\necho Darwin\n")
    uv = fake_bin / "uv"
    write_executable(uv, "#!/usr/bin/env bash\nexit 0\n")
    state = tmp_path / "launchctl-state"
    state.mkdir()
    write_executable(
        fake_bin / "launchctl",
        """#!/usr/bin/env bash
set -euo pipefail
state="${FAKE_LAUNCHCTL_STATE:?}"
case "${1:-}" in
  print)
    label="${2##*/}"
    if [[ -f "$state/$label" ]]; then
      printf 'gui/501/%s = {\\n\\tstate = running\\n\\tpid = 4242\\n}\\n' "$label"
    else
      exit 1
    fi
    ;;
  bootstrap)
    plist="${3:?}"
    label="$(basename "$plist" .plist)"
    printf '%s updated\\n' "$plist" > "$state/$label"
    ;;
  bootout)
    label="${2##*/}"
    rm -f "$state/$label"
    ;;
  enable)
    ;;
  *)
    echo "unexpected launchctl command: $*" >&2
    exit 1
    ;;
esac
""",
    )

    home = tmp_path / "home"
    home.mkdir()
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["FAKE_LAUNCHCTL_STATE"] = str(state)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
    return repo, home, env


def run_script(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, str(repo / "scripts" / "hikari-service.sh"), *args],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_install_writes_safe_plists_and_is_idempotent(tmp_path: Path) -> None:
    repo, home, env = setup_fake_mac(tmp_path)
    uv = Path(env["PATH"].split(os.pathsep)[0]) / "uv"
    plist_dir = home / "Library" / "LaunchAgents"
    log_dir = home / "Library" / "Logs" / "Hikari"
    core_plist = plist_dir / "com.hikari.core.plist"
    bridge_plist = plist_dir / "com.hikari.bridge.plist"

    first = run_script(repo, env, "install")
    assert first.returncode == 0, first.stderr
    second = run_script(repo, env, "install")
    assert second.returncode == 0, second.stderr

    for plist, binary in ((core_plist, "hikari-core"), (bridge_plist, "hikari-bridge")):
        text = plist.read_text()
        assert f"<string>{binary}</string>" in text
        assert f"<string>{uv}</string>" in text
        assert f"<string>{repo / 'core'}</string>" in text
        assert "<key>RunAtLoad</key>\n  <true/>" in text
        assert "<key>KeepAlive</key>\n  <true/>" in text
        assert str(log_dir / f"{binary}.out.log") in text
        assert str(log_dir / f"{binary}.err.log") in text
        assert "super-secret-token" not in text

    status = run_script(repo, env, "status")
    assert status.returncode == 0, status.stderr
    assert "com.hikari.core: running (pid 4242)" in status.stdout
    assert "com.hikari.bridge: running (pid 4242)" in status.stdout

    restart = run_script(repo, env, "restart")
    assert restart.returncode == 0, restart.stderr
    assert "Restarted" in restart.stdout

    uninstall = run_script(repo, env, "uninstall")
    assert uninstall.returncode == 0, uninstall.stderr
    assert not core_plist.exists()
    assert not bridge_plist.exists()
    assert "not installed" in run_script(repo, env, "status").stdout


def test_install_requires_uv_and_restart_requires_install(tmp_path: Path) -> None:
    repo, _home, env = setup_fake_mac(tmp_path)
    env_without_uv = dict(env)
    # the fakes (uname, launchctl, …) except uv, then system tools (dirname, …): no uv anywhere on PATH
    fake_bin = Path(env["PATH"].split(os.pathsep)[0])
    no_uv_bin = tmp_path / "bin-no-uv"
    no_uv_bin.mkdir()
    for tool in fake_bin.iterdir():
        if tool.name != "uv":
            (no_uv_bin / tool.name).symlink_to(tool)
    env_without_uv["PATH"] = os.pathsep.join([str(no_uv_bin), "/usr/bin", "/bin"])
    env_without_uv["HIKARI_UV"] = ""

    no_uv = run_script(repo, env_without_uv, "install")
    assert no_uv.returncode == 1
    assert "uv was not found" in no_uv.stderr

    no_install = run_script(repo, env, "restart")
    assert no_install.returncode == 1
    assert "not installed" in no_install.stderr
