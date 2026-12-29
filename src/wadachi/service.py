"""Run wadachi in the background: systemd user timers on Linux, launchd agents on macOS.

Short runs on a timer, not a program that stays up: a run that fails is simply followed by the next.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

PASSED = ("WADACHI_OPEN", "WADACHI_STORE", "WADACHI_REX", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GROK_HOME")


def jobs(dump_minutes: int | None) -> dict[str, tuple[list[str], int]]:
    """name -> (arguments, seconds between runs)"""
    found = {"open": (["open", "--save"], 60)}
    if dump_minutes:
        found["dump"] = (["dump"], dump_minutes * 60)
    return found


def _quote(text: str, dollar: str = "$$") -> str:
    if "\n" in text:
        raise ValueError("a path with a line break cannot be put in a unit file")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", dollar) + '"'


def systemd(name: str, args: list[str], seconds: int, env: dict[str, str]) -> dict[Path, bytes]:
    where = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "systemd/user"
    # $ is special in ExecStart only.
    lines = "".join(f"Environment={_quote(f'{k}={v}', '$')}\n" for k, v in env.items())
    service = (f"[Unit]\nDescription=wadachi {' '.join(args)}\n\n[Service]\nType=oneshot\n{lines}"
               f"ExecStart={' '.join(map(_quote, [sys.executable, '-m', 'wadachi', *args]))}\n"
               "Nice=15\nIOSchedulingClass=idle\nUMask=0077\nTimeoutStartSec=30min\n")
    timer = (f"[Unit]\nDescription=wadachi {' '.join(args)}\n\n[Timer]\nOnActiveSec=5s\nOnBootSec=1min\n"
             f"OnUnitInactiveSec={seconds}s\nAccuracySec=5s\n\n[Install]\nWantedBy=timers.target\n")
    return {where / f"wadachi-{name}.service": service.encode(), where / f"wadachi-{name}.timer": timer.encode()}


def launchd(name: str, args: list[str], seconds: int, env: dict[str, str]) -> dict[Path, bytes]:
    label = f"wadachi.{name}"
    log = str(Path.home() / f"Library/Logs/wadachi-{name}.log")
    plist = {"Label": label, "ProgramArguments": [sys.executable, "-m", "wadachi", *args],
             "StartInterval": seconds, "RunAtLoad": True, "ProcessType": "Background", "Umask": 0o077,
             "StandardOutPath": log, "StandardErrorPath": log}
    if env:
        plist["EnvironmentVariables"] = env
    return {Path.home() / f"Library/LaunchAgents/{label}.plist": plistlib.dumps(plist)}


def files(dump_minutes: int | None, platform: str = sys.platform) -> dict[Path, bytes]:
    env = {k: os.environ[k] for k in PASSED if os.environ.get(k)}
    make = launchd if platform == "darwin" else systemd
    out: dict[Path, bytes] = {}
    for name, (args, seconds) in jobs(dump_minutes).items():
        out |= make(name, args, seconds, env)
    return out


def _run(*command: str, check: bool = True) -> int:
    run = subprocess.run(command, capture_output=True, text=True)
    if check and run.returncode:
        raise OSError(f"{command[0]} {command[1]} failed: {run.stderr.strip()[:200]}")
    return run.returncode


def _works() -> None:
    # The service gets neither this folder nor PYTHONPATH.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    run = subprocess.run([sys.executable, "-m", "wadachi", "open", "--help"], env=env, cwd="/", capture_output=True)
    if run.returncode:
        raise OSError(f"{sys.executable} cannot run this wadachi by itself; install it first, with pip or pipx")


def install(dump_minutes: int | None = None) -> list[Path]:
    _works()
    written = files(dump_minutes)
    for path, data in written.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if sys.platform == "darwin":
        (Path.home() / "Library/Logs").mkdir(parents=True, exist_ok=True)
        for path in written:
            _run("launchctl", "bootout", f"gui/{os.getuid()}/{path.stem}", check=False)
            _run("launchctl", "bootstrap", f"gui/{os.getuid()}", str(path))
    else:
        _run("systemctl", "--user", "daemon-reload")
        for path in written:
            if path.suffix == ".timer":
                _run("systemctl", "--user", "enable", "--now", path.name)
    return list(written)


def uninstall() -> list[Path]:
    """Stops the background runs. What they wrote stays."""
    gone = []
    for path in files(1):
        if not path.exists():
            continue
        if path.suffix == ".plist":
            _run("launchctl", "bootout", f"gui/{os.getuid()}/{path.stem}", check=False)
        elif path.suffix == ".timer":
            _run("systemctl", "--user", "disable", "--now", path.name, check=False)
        path.unlink()
        gone.append(path)
    if gone and sys.platform != "darwin":
        _run("systemctl", "--user", "daemon-reload", check=False)
    return gone
