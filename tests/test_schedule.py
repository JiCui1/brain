import plistlib
from pathlib import Path

from brain import schedule


def _plist(tmp_path):
    content = schedule.build_plist(
        tmp_path / "brain",
        Path("/opt/homebrew/bin/uv"),
        Path("/work/brain"),
        "/usr/bin:/opt/homebrew/bin",
    )
    return plistlib.loads(content)


def test_build_plist_uses_absolute_paths(tmp_path):
    plist = _plist(tmp_path)

    assert plist["Label"] == "com.brain.sync"
    assert plist["ProgramArguments"] == [
        "/opt/homebrew/bin/uv", "--directory", "/work/brain", "run", "brain", "sync",
    ]
    assert plist["StandardOutPath"] == str(tmp_path / "brain" / "logs" / "sync.log")
    assert plist["StandardErrorPath"] == str(tmp_path / "brain" / "logs" / "sync.log")


def test_build_plist_sets_path_with_homebrew_and_system_dirs(tmp_path):
    plist = _plist(tmp_path)

    assert plist["EnvironmentVariables"] == {"PATH": "/usr/bin:/opt/homebrew/bin"}
    assert list(plist) == [
        "Label", "ProgramArguments", "EnvironmentVariables", "StartCalendarInterval",
        "StandardOutPath", "StandardErrorPath",
    ]


def test_launch_path_adds_homebrew_and_system_dirs_without_duplicates():
    path = schedule.launch_path("/Users/me/.local/bin:/usr/bin:/opt/homebrew/bin")

    assert path.split(":") == [
        "/Users/me/.local/bin", "/usr/bin", "/opt/homebrew/bin", "/usr/local/bin",
        "/bin", "/usr/sbin", "/sbin",
    ]


def test_build_plist_runs_every_half_hour_on_weekdays(tmp_path):
    intervals = _plist(tmp_path)["StartCalendarInterval"]

    times = [(hour, minute) for hour in range(8, 19) for minute in (0, 30)]
    expected = [
        {"Weekday": day, "Hour": hour, "Minute": minute}
        for day in range(1, 6)
        for hour, minute in times
    ]
    assert len(times) == 22
    assert len(intervals) == 110
    assert intervals == expected


def test_build_plist_window_is_weekdays_08_00_to_18_30(tmp_path):
    intervals = _plist(tmp_path)["StartCalendarInterval"]

    assert {slot["Weekday"] for slot in intervals} == {1, 2, 3, 4, 5}
    assert not any(slot["Weekday"] in (0, 6, 7) for slot in intervals)
    for day in range(1, 6):
        slots = [(s["Hour"], s["Minute"]) for s in intervals if s["Weekday"] == day]
        assert len(slots) == 22
        assert slots[0] == (8, 0)
        assert slots[-1] == (18, 30)
        assert all((8, 0) <= slot <= (18, 30) for slot in slots)
        assert all(minute in (0, 30) for _, minute in slots)


def test_schedule_install_status_and_remove(tmp_path, monkeypatch, capsys):
    brain_home = tmp_path / "brain"
    launcher_home = tmp_path / "home"
    monkeypatch.setenv("BRAIN_HOME", str(brain_home))
    monkeypatch.setenv("HOME", str(launcher_home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr("brain.schedule.shutil.which", lambda name: "/usr/local/bin/uv")
    monkeypatch.setattr("sys.argv", ["brain", "schedule", "install"])

    from brain.cli import main

    main()
    output = capsys.readouterr().out
    path = launcher_home / "Library" / "LaunchAgents" / "com.brain.sync.plist"
    assert path.exists()
    installed = plistlib.loads(path.read_bytes())
    assert len(installed["StartCalendarInterval"]) == 110
    assert installed["EnvironmentVariables"]["PATH"].split(":") == [
        "/usr/bin", "/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/sbin", "/sbin",
    ]
    assert f"launchctl bootstrap gui/$(id -u) {path}" in output

    monkeypatch.setattr("sys.argv", ["brain", "schedule", "status"])
    main()
    assert "installed=True" in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", ["brain", "schedule", "remove"])
    main()
    output = capsys.readouterr().out
    assert not path.exists()
    assert f"launchctl bootout gui/$(id -u) {path}" in output
