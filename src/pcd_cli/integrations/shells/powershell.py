"""Windows PowerShell 5.1 and PowerShell 7+ integration backend."""

import os
from pathlib import Path
from textwrap import dedent, indent

from pcd_cli.environment import Platform
from pcd_cli.integrations.shells.base import StartupDriver
from pcd_cli.integrations.shells.common import (
    Shell,
    SHELL_CD_EXIT_CODE,
    SHELL_MODE_ENV,
    SHELL_WRAPPER_ENV,
)
from pcd_cli.integrations.shells.features import optional_features, recorder


class PowerShellDriver(StartupDriver):
    def config_path(self, home: Path) -> Path:
        match self.platform:
            case Platform.LINUX | Platform.MACOS:
                if self.shell is Shell.PWSH:
                    config_home = Path(
                        os.environ.get("XDG_CONFIG_HOME") or home / ".config"
                    ).expanduser()
                    return config_home / "powershell" / "Microsoft.PowerShell_profile.ps1"
                if self.shell is Shell.POWERSHELL:
                    return (
                        home
                        / "Documents"
                        / "WindowsPowerShell"
                        / "Microsoft.PowerShell_profile.ps1"
                    )
                raise ValueError(f"Unsupported PowerShell on POSIX: {self.shell}")
            case Platform.WINDOWS:
                from pcd_cli.integrations.shells import windows_registry

                result = windows_registry.read(
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                    "Personal",
                )
                if result is None:
                    documents = home / "Documents"
                else:
                    value, _value_type = result
                    documents = Path(os.path.expandvars(str(value)))

                if self.shell is Shell.POWERSHELL:
                    return documents / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1"
                if self.shell is Shell.PWSH:
                    return documents / "PowerShell" / "Microsoft.PowerShell_profile.ps1"
                raise ValueError(f"Unsupported PowerShell: {self.shell}")

    def reload_command(self, path: Path) -> str:
        escaped = str(path).replace("'", "''")
        return f". '{escaped}'"

    def startup_command(self) -> str:
        # Install the definitions once, but honor the profile's tracking setting
        # on each startup, including before the first call to pcd.
        tracking = optional_features(self.shell, track_cd=True)
        return (
            self.render()
            + """if ("$env:PCD_TRACK_CD".Trim() -in '1', 'true', 't', 'yes', 'y', 'on') {\n"""
            + indent(tracking, "    ")
            + "}"
        )

    def installation_issue(self) -> str | None:
        if self.platform is not Platform.WINDOWS:
            return None

        from pcd_cli.integrations.shells.powershell_policy import installation_issue

        return installation_issue(self.shell)

    def render(self) -> str:
        from click import Command
        from click.shell_completion import PowerShellComplete

        from pcd_cli.entrypoint import _COMMANDS

        completion = PowerShellComplete(Command("pcd"), {}, "pcd", "_PCD_COMPLETE").source()
        warning = "pcd: could not launch pcd. "
        if self.platform is Platform.WINDOWS:
            warning += (
                "If Windows App Control blocked pcd.exe, use an approved installation or "
                "contact your administrator. Set-ExecutionPolicy does not unblock executables. "
                "See docs/windows.rst (Application Control). "
            )

        commands = ", ".join(f"'{name}'" for name in sorted(_COMMANDS))
        wrapper = dedent(
            f"""\
        function pcd {{
            [CmdletBinding()]
            param(
                [Parameter(ValueFromRemainingArguments = $true)]
                [string[]] $PcdArguments
            )

            $previousWrapper = $env:{SHELL_WRAPPER_ENV}
            $env:{SHELL_WRAPPER_ENV} = '{self.shell.value}'
            try {{
                $pcdExecutable = __pcdExecutablePath
                if ($env:_PCD_COMPLETE) {{
                    & $pcdExecutable @PcdArguments
                    return
                }}

                $previousShellMode = $env:{SHELL_MODE_ENV}
                $env:{SHELL_MODE_ENV} = '1'
                try {{
                    $output = $null
                    if ($null -ne $PcdArguments -and $PcdArguments.Count -eq 1 -and $PcdArguments[0] -notlike '-*' -and
                        $PcdArguments[0] -cnotin @({commands})) {{
                        $output = __pcdWorkerRequest $pcdExecutable 'lookup' $PcdArguments[0]
                    }}
                    if ($output) {{
                        $code = {SHELL_CD_EXIT_CODE}
                    }} else {{
                        $output = & $pcdExecutable @PcdArguments
                        $code = $LASTEXITCODE
                    }}
                }} finally {{
                    $env:{SHELL_MODE_ENV} = $previousShellMode
                }}

                if ($code -eq {SHELL_CD_EXIT_CODE}) {{
                    $beforeChange = $PWD.Path
                    $global:__pcdLastDirectory = $beforeChange
                    $previousExecutable = $global:__pcdVisitExecutable
                    $global:__pcdVisitExecutable = $pcdExecutable
                    try {{
                        Set-Location -LiteralPath ([string] $output) -ErrorAction Stop
                        if (-not $global:__pcdTrackCd) {{
                            $global:__pcdLastDirectory = $beforeChange
                        }}
                        __pcdRecordVisit
                    }} catch {{
                        Write-Error -ErrorRecord $_ -ErrorAction Continue
                        $global:LASTEXITCODE = 1
                        return
                    }} finally {{
                        $global:__pcdVisitExecutable = $previousExecutable
                    }}
                    $global:LASTEXITCODE = 0
                    return
                }}
                if ($null -ne $output) {{
                    Write-Output $output
                }}
                $global:LASTEXITCODE = $code
            }} catch [System.Management.Automation.ApplicationFailedException],
                    [System.Management.Automation.CommandNotFoundException] {{
                $global:LASTEXITCODE = 1
                Write-Warning ("{warning}" + $_.Exception.Message)
            }} finally {{
                $env:{SHELL_WRAPPER_ENV} = $previousWrapper
            }}
        }}

        """
        )
        return recorder(self.shell) + wrapper + completion
