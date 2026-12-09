"""macOS launchd schedule helpers."""

from __future__ import annotations

import os
import plistlib
import shutil
from pathlib import Path

LABEL = "com.brain.sync"
START = (8, 0)
END = (18, 30)
EVERY_MINUTES = 30
WEEKDAYS = range(1, 6)  # launchd: 1=Monday ... 5=Friday
# launchd starts agents with only the system dirs on PATH; add Homebrew so tools
# such as the ``basecamp`` CLI are found by scheduled syncs.
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")


def plist_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def calendar_intervals() -> list[dict[str, int]]:
    """Return one launchd calendar slot per weekday and time in the sync window."""
    start = START[0] * 60 + START[1]
    end = END[0] * 60 + END[1]
    return [
        {"Weekday": day, "Hour": minute // 60, "Minute": minute % 60}
        for day in WEEKDAYS
        for minute in range(start, end + 1, EVERY_MINUTES)
    ]


def launch_path(current: str | None = None) -> str:
    """Return the PATH for the launchd agent: current PATH, Homebrew, then system dirs."""
    current = os.environ.get("PATH", "") if current is None else current
    dirs = [*current.split(os.pathsep), *EXTRA_PATH, *SYSTEM_PATH]
    return os.pathsep.join(dict.fromkeys(entry for entry in dirs if entry))


def build_plist(home: Path, uv_path: Path, repo_path: Path, path: str) -> bytes:
    """Build a launchd agent that runs the local sync during weekday working hours."""
    log_path = home / "logs" / "sync.log"
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [
                str(uv_path),
                "--directory",
                str(repo_path),
                "run",
                "brain",
                "sync",
            ],
            "EnvironmentVariables": {"PATH": path},
            "StartCalendarInterval": calendar_intervals(),
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        },
        fmt=plistlib.FMT_XML,
        sort_keys=False,
    )


def install(home: Path, repo_path: Path | None = None) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv was not found on PATH")
    home = home.resolve()
    target = plist_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    (home / "logs").mkdir(parents=True, exist_ok=True)
    target.write_bytes(
        build_plist(
            home,
            Path(uv).resolve(),
            (repo_path or _repo_path()).resolve(),
            launch_path(),
        )
    )
    return target


def remove() -> Path:
    target = plist_path()
    if target.exists():
        target.unlink()
    return target


def bootstrap_command(path: Path) -> str:
    return f"launchctl bootstrap gui/$(id -u) {path}"


def bootout_command(path: Path) -> str:
    return f"launchctl bootout gui/$(id -u) {path}"


def _repo_path() -> Path:
    return Path(__file__).resolve().parents[2]
