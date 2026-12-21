from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

if os.name != "nt":
    import pty

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX CLI workflow tests")


def _pcd_executable() -> Path:
    return Path(sys.executable).with_name("pcd")


def _environment(tmp_path: Path) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "HOME": str(tmp_path / "home"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "PATH": f"{_pcd_executable().parent}{os.pathsep}{environment['PATH']}",
            "SHELL": "/bin/bash",
        }
    )
    Path(environment["HOME"]).mkdir(exist_ok=True)
    return environment


def test_cli_discovers_and_lists_project(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    (root / "repo/.git").mkdir(parents=True)
    environment = _environment(tmp_path)

    initialized = subprocess.run(
        [_pcd_executable(), "init"],
        cwd=root,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    listed = subprocess.run(
        [_pcd_executable(), "list"],
        cwd=root,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    listed_json = subprocess.run(
        [_pcd_executable(), "list", "--json"],
        cwd=root,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert initialized.returncode == 0
    assert "Added root" in initialized.stdout
    assert listed.returncode == 0
    assert listed.stdout == (
        f"NAME  {'PATH':<{len(str(root / 'repo'))}}  SOURCE   STATUS\n"
        f"repo  {root / 'repo'}  scanned  available\n"
    )
    assert listed.stderr == ""
    assert listed_json.returncode == 0
    assert listed_json.stderr == ""
    assert json.loads(listed_json.stdout) == [
        {
            "name": "repo",
            "path": str(root / "repo"),
            "source": "discovered",
            "status": "available",
        }
    ]


@pytest.mark.parametrize("history_writable", [False, True])
def test_bash_wrapper_changes_parent_shell_directory(
    tmp_path: Path, history_writable: bool
) -> None:
    root = tmp_path / "projects"
    repo = root / "repo"
    (repo / ".git").mkdir(parents=True)
    environment = _environment(tmp_path)
    subprocess.run([_pcd_executable(), "init"], cwd=root, env=environment, check=True)
    if not history_writable:
        Path(environment["XDG_STATE_HOME"]).write_text("not a directory", encoding="utf-8")

    # Older Bash versions warn about completion during init, independently of navigation.
    result = subprocess.run(
        [
            "bash",
            "-c",
            '{ eval "$("$1" shell init bash)"; } 2> "$2"; pcd repo && pwd',
            "pcd-test",
            str(_pcd_executable()),
            str(tmp_path / "shell-init.stderr"),
        ],
        cwd=root,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert result.stdout == f"{repo}\n"
    if history_writable:
        assert result.stderr == ""
    else:
        assert result.stderr.startswith("Warning: could not write usage history: ")
        assert len(result.stderr.splitlines()) == 1
        assert environment["XDG_STATE_HOME"] in result.stderr


def test_config_edit_keeps_terminal_attached_through_bash_wrapper(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    marker = tmp_path / "editor-opened"
    editor = tmp_path / "editor"
    editor.write_text(
        "#!/bin/sh\n"
        "if [ -t 0 ] && [ -t 1 ] && [ -t 2 ]; then\n"
        '    : > "$PCD_TEST_MARKER"\n'
        "    exit 0\n"
        "fi\n"
        "exit 91\n",
        encoding="utf-8",
    )
    editor.chmod(0o755)
    environment["EDITOR"] = str(editor)
    environment["PCD_TEST_MARKER"] = str(marker)
    master_fd, slave_fd = pty.openpty()  # type: ignore[attr-defined, name-defined, unused-ignore]

    try:
        result = subprocess.run(
            [
                "bash",
                "-c",
                'eval "$("$1" shell init bash)"; pcd config edit',
                "pcd-test",
                str(_pcd_executable()),
            ],
            env=environment,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            check=False,
            timeout=10,
        )
    finally:
        os.close(slave_fd)
        os.close(master_fd)

    assert result.returncode == 0
    assert marker.is_file()


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_shell_init_status_and_navigation_work_in_each_shell(tmp_path: Path, shell: str) -> None:
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is not installed")
    root = tmp_path / "projects"
    repo = root / "repo"
    (repo / ".git").mkdir(parents=True)
    subprocess.run([_pcd_executable(), "init"], cwd=root, env=_environment(tmp_path), check=True)
    environment = _environment(tmp_path)
    environment.pop("PCD_WRAPPER", None)
    environment.pop("PCD_SHELL", None)
    environment["SHELL"] = executable
    initialize = (
        f"command pcd shell init {shell} | source"
        if shell == "fish"
        else f'eval "$(command pcd shell init {shell})"'
    )
    result = subprocess.run(
        [
            executable,
            "-c",
            f"{initialize}; command pcd shell status; pcd shell status; pcd repo; pwd; command pcd shell status",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    status_lines = [
        line for line in result.stdout.splitlines() if line.startswith("Invoked through wrapper:")
    ]
    assert status_lines == [
        "Invoked through wrapper: no",
        f"Invoked through wrapper: yes ({shell})",
        "Invoked through wrapper: no",
    ]
    assert str(repo) in result.stdout.splitlines()


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_installed_shell_integration_runs_and_uninstalls(tmp_path: Path, shell: str) -> None:
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is not installed")
    environment = _environment(tmp_path)
    environment.pop("ZDOTDIR", None)
    environment.pop("_PCD_COMPLETE", None)
    root = tmp_path / "projects"
    repo = root / "repo"
    (repo / ".git").mkdir(parents=True)
    subprocess.run([_pcd_executable(), "init"], cwd=root, env=environment, check=True)

    config = (
        Path(environment["XDG_CONFIG_HOME"]) / "fish" / "config.fish"
        if shell == "fish"
        else Path(environment["HOME"]) / (".bashrc" if shell == "bash" else ".zshrc")
    )
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("# user settings\n", encoding="utf-8")
    installed = subprocess.run(
        [_pcd_executable(), "shell", "install", shell],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert installed.returncode == 0, installed.stderr
    assert "# user settings\n" in config.read_text(encoding="utf-8")
    assert "# >>> pcd shell integration >>>" in config.read_text(encoding="utf-8")

    source = 'source "$1"' if shell != "fish" else "source $argv[1]"
    result = subprocess.run(
        [executable, "-c", f"{source}; pcd repo; pwd", "pcd-test", str(config)]
        if shell != "fish"
        else [executable, "-c", f"{source}; pcd repo; pwd", str(config)],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == str(repo)

    removed = subprocess.run(
        [_pcd_executable(), "shell", "uninstall", shell],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert removed.returncode == 0, removed.stderr
    assert config.read_text(encoding="utf-8") == "# user settings\n"


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_installed_profile_starts_pcd_only_on_completion(tmp_path: Path, shell: str) -> None:
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is not installed")
    env = _environment(tmp_path)
    env.pop("_PCD_COMPLETE", None)
    env.pop("ZDOTDIR", None)
    real = _pcd_executable()
    target = tmp_path / "sample"
    target.mkdir()
    subprocess.run([real, "add", str(target)], env=env, check=True)
    subprocess.run([real, "shell", "install", shell], env=env, check=True)

    calls = tmp_path / "calls"
    shim = tmp_path / "pcd"
    shim.write_text(
        '#!/bin/sh\necho "${_PCD_COMPLETE:-cli}" >> "$CALLS"\nexec "$REAL" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o700)
    env.update(PATH=f"{tmp_path}:{env['PATH']}", REAL=str(real), CALLS=str(calls))
    # Exercise the registered completer without an interactive terminal. Zsh's
    # display widgets require ZLE, so capture the candidates passed to them.
    commands = {
        "bash": """
            set -eu
            source ~/.bashrc
            source ~/.bashrc
            [[ ! -e $CALLS ]]
            if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4) )); then
                exit 44
            fi
            complete -p pcd
            COMP_WORDS=(pcd sam)
            COMP_CWORD=1
            _pcd_completion pcd
            echo "${COMPREPLY[@]}"
        """,
        "zsh": """
            autoload -Uz compinit
            # Ignore insecure completion directories without prompting on CI.
            compinit -i || exit 1
            set -eu
            source ~/.zshrc
            source ~/.zshrc
            [[ ! -e $CALLS ]]
            words=(pcd sam)
            CURRENT=2
            compadd() { print -l -- "$completions[@]"; }
            _describe() { print -l -- "$completions_with_descriptions[@]"; }
            ${_comps[pcd]}
        """,
        "fish": """
            source "$XDG_CONFIG_HOME/fish/config.fish"
            source "$XDG_CONFIG_HOME/fish/config.fish"
            test ! -e "$CALLS"; or exit 1
            complete -C "pcd sam"
        """,
    }
    result = subprocess.run(
        [executable, "-c", commands[shell]],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if shell == "bash" and result.returncode == 44:
        assert not calls.exists()
        pytest.skip("Bash completion requires 4.4 or newer")
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert "sample" in result.stdout
    assert calls.read_text().splitlines() == [f"{shell}_complete"]


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_shell_wrapper_discovers_exact_miss_and_preserves_cwd_on_failure(
    tmp_path: Path, shell: str
) -> None:
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is not installed")
    environment = _environment(tmp_path)
    environment.pop("_PCD_COMPLETE", None)
    root = tmp_path / "projects"
    root.mkdir()
    subprocess.run([_pcd_executable(), "init"], cwd=root, env=environment, check=True)
    repo = root / "new repo"
    (repo / ".git").mkdir(parents=True)

    initialize = (
        "command pcd shell init fish | source"
        if shell == "fish"
        else f'eval "$(command pcd shell init {shell})"'
    )
    if shell == "fish":
        commands = (
            'pcd "new repo"; printf "hit=%s\\n" $status; pwd; '
            'pcd missing; printf "miss=%s\\n" $status; pwd'
        )
    else:
        commands = (
            'pcd "new repo"; printf "hit=%s\\n" "$?"; pwd; '
            'pcd missing; printf "miss=%s\\n" "$?"; pwd'
        )
    result = subprocess.run(
        [executable, "-c", f"{initialize}; {commands}"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["hit=0", str(repo), "miss=3", str(repo)]
    assert "Project not found: missing" in result.stderr


def test_learn_jump_and_resume_in_new_bash_session(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    root = tmp_path / "projects"
    repo = root / "acme" / "api"
    subdir = repo / "service" / "tests"
    ordinary = tmp_path / "customer files"
    (repo / ".git").mkdir(parents=True)
    subdir.mkdir(parents=True)
    ordinary.mkdir()
    environment.update(REPO=str(repo), WORK=str(subdir), OTHER=str(ordinary))
    subprocess.run([_pcd_executable(), "init"], cwd=root, env=environment, check=True)
    init = 'eval "$(command pcd shell init bash --track-cd)"'
    scripts = [
        'pcd acme api; test "$PWD" = "$REPO"; cd "$WORK"; cd "$OTHER"; test "$PWD" = "$OTHER"',
        'pcd refresh; pcd refresh; pcd api; test "$PWD" = "$REPO"; '
        'pcd "customer files"; test "$PWD" = "$OTHER"; '
        'pcd api --resume; test "$PWD" = "$WORK"',
    ]
    for script in scripts:
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-ec", init + "\n" + script],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr


def test_seven_project_jumps_then_five_tracked_visits(tmp_path: Path) -> None:
    from pcd_cli.visits import DirectoryVisits

    env = _environment(tmp_path)
    target = tmp_path / "checkout"
    target.mkdir()
    env.update(TARGET=str(target), START=str(tmp_path), PCD_TRACK_CD="0")
    subprocess.run([_pcd_executable(), "add", str(target)], env=env, check=True)
    store = DirectoryVisits(Path(env["XDG_STATE_HOME"]) / "pcd-cli" / "directories.sqlite3")

    for options, jump, count, expected in [
        ("", "pcd checkout", 7, 7),
        ("--track-cd", 'cd "$TARGET"', 5, 12),
    ]:
        script = (
            f'eval "$(command pcd shell init bash {options})"\n'
            f"for ((i=0; i<{count}; i++)); do {jump}; "
            'test "$PWD" = "$TARGET"; cd "$START"; done'
        )
        subprocess.run(
            ["bash", "--noprofile", "--norc", "-ec", script],
            cwd=tmp_path,
            env=env,
            check=True,
            timeout=60,
        )
        assert store.usage()[target].count == expected


@pytest.mark.parametrize("failure", ["lookup", "before_visit", "after_commit"])
def test_interactive_bash_worker_failure_records_once(tmp_path: Path, failure: str) -> None:
    import sqlite3
    from contextlib import closing

    env = _environment(tmp_path)
    target = tmp_path / 'repo with "quotes"'
    target.mkdir()
    real = _pcd_executable()
    subprocess.run([real, "add", str(target), "--name", "repo"], env=env, check=True)
    shim = tmp_path / "pcd"
    shim.write_text(
        """#!/bin/bash
if [[ $1 == --internal-bash-worker ]]; then
    IFS= read -r line || exit 1
    [[ $FAILURE != lookup ]] || exit 1
    if [[ $FAILURE == before_visit ]]; then
        exec 0<&-
        printf '%s\\n' "$TARGET"
        exit 1
    fi
    printf '%s\\n' "$TARGET"
    IFS= read -r line || exit 1
    cd -- "$TARGET" && "$REAL" _visit
    exit 1
fi
printf '%s\\n' "$1" >> "$CALLS"
exec "$REAL" "$@"
""",
        encoding="utf-8",
    )
    shim.chmod(0o700)
    calls = tmp_path / "calls"
    env.update(
        PATH=f"{tmp_path}:{env['PATH']}",
        REAL=str(real),
        TARGET=str(target),
        FAILURE=failure,
        CALLS=str(calls),
        PCD_BASH_WORKER="1",
    )
    result = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "--noediting",
            "-ic",
            'eval "$(command pcd shell init bash --track-cd)"; pcd repo && '
            '[[ "$PWD" == "$TARGET" ]] && _pcd_record_visit',
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    log = calls.read_text().splitlines()
    assert log.count("repo") == int(failure == "lookup")
    assert log.count("_visit") == int(failure != "after_commit")
    assert ("visit acknowledgement lost" in result.stderr) == (failure == "after_commit")
    (history,) = tmp_path.rglob("directories.sqlite3")
    with closing(sqlite3.connect(history)) as db:
        assert db.execute("SELECT path,count FROM visits").fetchall() == [(str(target), 1)]
