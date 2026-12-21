"""Bash, Zsh, and Fish integration backend."""

import os
import shlex
from pathlib import Path
from textwrap import dedent, indent
from typing import Literal

from pcd_cli.integrations.shells.base import StartupDriver
from pcd_cli.integrations.shells.bash_worker import worker_functions
from pcd_cli.integrations.shells.common import (
    Shell,
    SHELL_CD_EXIT_CODE,
    SHELL_MODE_ENV,
    SHELL_WRAPPER_ENV,
)
from pcd_cli.integrations.shells.features import optional_features, recorder


class UnixDriver(StartupDriver):
    def config_path(self, home: Path) -> Path:
        if self.shell is Shell.BASH:
            return home / ".bashrc"

        if self.shell is Shell.ZSH:
            zdotdir = os.environ.get("ZDOTDIR")
            return (Path(zdotdir).expanduser() if zdotdir else home) / ".zshrc"

        if self.shell is Shell.FISH:
            xdg_config_home = os.environ.get("XDG_CONFIG_HOME")
            config_home = (
                Path(xdg_config_home).expanduser() if xdg_config_home else home / ".config"
            )
            return config_home / "fish" / "config.fish"

        raise ValueError(f"Unsupported Unix shell: {self.shell}")

    def reload_command(self, path: Path) -> str:
        return f"source {shlex.quote(str(path))}"

    def startup_command(self) -> str:
        # The profile can set PCD_TRACK_CD before the managed block on each launch.
        wrapper = self.render()
        tracking = indent(optional_features(self.shell, track_cd=True), "    ")
        if self.shell is Shell.FISH:
            return (
                wrapper
                + """if string match -rqi '^\\s*(1|true|t|yes|y|on)\\s*$' -- "$PCD_TRACK_CD"\n"""
                + tracking
                + "end"
            )
        return (
            wrapper
            + 'case "${PCD_TRACK_CD:-}" in\n'
            + "1|[Tt]|[Tt][Rr][Uu][Ee]|[Yy]|[Yy][Ee][Ss]|[Oo][Nn])\n"
            + tracking
            + "    ;;\nesac"
        )

    def render(self) -> str:
        from click import Command
        from click.shell_completion import BashComplete, FishComplete, ShellComplete, ZshComplete

        cli = Command("pcd")
        if self.shell is Shell.FISH:
            fish = FishComplete(cli, {}, "pcd", "_PCD_COMPLETE")
            # Fish appends a completion on every registration, even for the same function.
            return (
                recorder(self.shell)
                + _fish()
                + f"if not functions -q {fish.func_name}\n"
                + indent(fish.source(), "    ")
                + "end\n"
            )

        if self.shell is Shell.BASH:
            # BashComplete.source() probes bash on PATH. Only the shell loading
            # this profile matters, especially on macOS and in Git Bash.
            completion = ShellComplete.source(BashComplete(cli, {}, "pcd", "_PCD_COMPLETE"))
            guard = (
                "if (( BASH_VERSINFO[0] > 4 || "
                "(BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) )); then"
            )
            wrapper = worker_functions() + _posix("bash")
        elif self.shell is Shell.ZSH:
            completion = ZshComplete(cli, {}, "pcd", "_PCD_COMPLETE").source()
            guard = "if (( $+functions[compdef] )); then"
            wrapper = _posix("zsh")
        else:
            raise ValueError(f"Unsupported Unix shell: {self.shell}")

        return recorder(self.shell) + wrapper + guard + "\n" + indent(completion, "    ") + "fi\n"


def _posix(shell: Literal["bash", "zsh"]) -> str:
    fast_jump = '_pcd_fast_jump "$@" && return 0' if shell == "bash" else ""
    return dedent(
        f"""\
        pcd() {{
            local -x {SHELL_WRAPPER_ENV}={shell}
            if [ -n "${{_PCD_COMPLETE:-}}" ]; then
                command pcd "$@"
                return $?
            fi

            local output code
            {fast_jump}
            if output="$({SHELL_MODE_ENV}=1 command pcd "$@")"; then
                code=0
            else
                code=$?
            fi

            if [ "$code" -eq {SHELL_CD_EXIT_CODE} ]; then
                _pcd_last_directory=$PWD
                builtin cd -- "$output" || return $?
                _pcd_record_visit
                return 0
            fi
            if [ -n "$output" ]; then
                printf '%s\\n' "$output"
            fi
            return "$code"
        }}

        """
    )


def _fish() -> str:
    return dedent(
        f"""\
        function pcd
            if set -q _PCD_COMPLETE
                command env {SHELL_WRAPPER_ENV}=fish pcd $argv
                return $status
            end

            set -l output (command env {SHELL_WRAPPER_ENV}=fish {SHELL_MODE_ENV}=1 pcd $argv)
            set -l code $status
            if test $code -eq {SHELL_CD_EXIT_CODE}
                set -g _pcd_last_directory "$PWD"
                cd -- "$output"
                set -l cd_code $status
                if test $cd_code -eq 0
                    _pcd_record_visit
                end
                return $cd_code
            end
            if test -n "$output"
                printf '%s\\n' $output
            end
            return $code
        end

        """
    )
