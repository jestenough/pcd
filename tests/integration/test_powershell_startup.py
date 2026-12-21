from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from pcd_cli.environment import Platform
from pcd_cli.integrations.shell import ConfiguredShell, Shell, ShellChange
from pcd_cli.integrations.shells.powershell import PowerShellDriver

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("shell", [Shell.POWERSHELL, Shell.PWSH])
def test_installer_upgrades_old_powershell_bootstrap(tmp_path: Path, shell: Shell) -> None:
    profile = tmp_path / "profile.ps1"
    profile.write_text(
        "# User settings\n"
        "# >>> pcd shell integration >>>\n"
        f"pcd shell init {shell.value} | Out-String | Invoke-Expression\n"
        "# <<< pcd shell integration <<<\n"
        "# More user settings\n",
        encoding="utf-8",
    )
    integration = ConfiguredShell.for_path(shell, profile, Platform.WINDOWS)

    assert integration.install() is ShellChange.CHANGED
    assert integration.install() is ShellChange.UNCHANGED
    updated = profile.read_text(encoding="utf-8")
    assert updated.startswith("# User settings\n")
    assert updated.endswith("# More user settings\n")
    assert "try {" in updated
    assert "Set-ExecutionPolicy does not unblock executables" in updated


@pytest.mark.skipif(os.name != "nt", reason="Real Windows PowerShell startup behavior")
@pytest.mark.parametrize("shell", [Shell.POWERSHELL, Shell.PWSH])
@pytest.mark.parametrize("outcome", ["success", "exit_error", "launch_error", "missing"])
def test_powershell_bootstrap_handles_launch_failures(
    tmp_path: Path, shell: Shell, outcome: str
) -> None:
    executable = shutil.which(f"{shell.value}.exe")
    if executable is None:
        pytest.skip(f"{shell.value} is not installed")
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    if outcome == "launch_error":
        # A native launch failure uses the same ApplicationFailedException as App Control.
        (binary_dir / "pcd.exe").write_bytes(b"not a Windows executable")
    elif outcome != "missing":
        (binary_dir / "pcd.cmd").write_text(
            "@echo off\n"
            'echo called>>"%PCD_CALLS%"\n'
            'if "%_PCD_COMPLETE%"=="powershell_complete" (echo plain& echo sample& echo _& exit /b 0)\n'
            "echo wrapper-ready\n"
            f"exit /b {0 if outcome == 'success' else 7}\n",
            encoding="utf-8",
        )
    environment = os.environ.copy()
    path_key = next(key for key in environment if key.casefold() == "path")
    environment[path_key] = str(binary_dir)
    calls = tmp_path / "calls"
    environment["PCD_CALLS"] = str(calls)
    environment["PCD_TRACK_CD"] = "1" if outcome == "success" else "0"
    environment.pop("_PCD_COMPLETE", None)
    script = (
        "$ErrorActionPreference = 'Continue'\n"
        "$global:LASTEXITCODE = 10\n"
        + PowerShellDriver(shell, Platform.WINDOWS).startup_command()
        + '\nWrite-Output "startup=$global:LASTEXITCODE tracking=$global:__pcdTrackCd"\n'
        + "if (Test-Path $env:PCD_CALLS) { throw 'pcd started during profile load' }\n"
        + "Write-Output 'profile-continued'\n"
        + "pcd --version\n"
        + 'Write-Output "exit=$global:LASTEXITCODE"\n'
        + 'Write-Output "preference=$ErrorActionPreference"\n'
    )
    if outcome == "success":
        script += "(TabExpansion2 'pcd sam' 7).CompletionMatches.CompletionText\n"

    result = subprocess.run(
        [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "profile-continued" in result.stdout
    assert "preference=Continue" in result.stdout
    assert not result.stderr
    if outcome == "success":
        assert "startup=10 tracking=True" in result.stdout
        assert "sample" in result.stdout
        assert calls.read_text().splitlines() == ["called", "called"]
    else:
        assert "startup=10 tracking=False" in result.stdout
    if outcome in ("success", "exit_error"):
        assert "wrapper-ready" in result.stdout
        assert f"exit={0 if outcome == 'success' else 7}" in result.stdout
        assert "could not launch" not in result.stdout
    else:
        assert "could not launch" in result.stdout
        assert "Windows App Control" in result.stdout
        assert "exit=1" in result.stdout
        assert "wrapper-ready" not in result.stdout


def test_posix_bootstrap_does_not_suggest_windows_policy_changes() -> None:
    command = PowerShellDriver(Shell.PWSH, Platform.LINUX).startup_command()

    assert "could not launch" in command
    assert "Windows App Control" not in command
