"""Tests for the CLI and single-instance forwarding (P0-04)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from pac_manager import cli


@pytest.fixture
def valid_config(tmp_path: Path) -> Path:
    path = tmp_path / "pac.yml"
    path.write_text(
        """
version: 5
connections:
  - id: "a1b2"
    kind: connection
    parent: null
    position: 0
    name: "prod-web-01"
    type: ssh
  - id: "g0"
    kind: group
    parent: null
    position: 1
    name: "Production"
""".lstrip(),
        encoding="utf-8",
    )
    return path


def run_capture(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_version_prints_exactly(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["--version"])
    assert raised.value.code == 0
    assert capsys.readouterr().out == "PAC Manager 5.0.0\n"


def test_unknown_option_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_capture(["--definitely-not-an-option"], capsys)
    assert code == cli.EXIT_USAGE
    assert "usage: pac" in err
    assert "error:" in err


@pytest.mark.parametrize("geometry", ["wide", "800x600+", "800*600", "800x600+0"])
def test_invalid_geometry_exits_two(geometry: str, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_capture(["--geometry", geometry], capsys)
    assert code == cli.EXIT_USAGE
    assert "error:" in err


def test_invalid_log_level_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_capture(["--log-level", "loud"], capsys)
    assert code == cli.EXIT_USAGE
    assert "invalid choice" in err


def test_no_ui_valid_config_exits_zero(
    valid_config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run_capture(["--no-ui", "--config", str(valid_config)], capsys)
    assert (code, out, err) == (cli.EXIT_OK, "", "")


def test_no_ui_missing_config_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, _ = run_capture(["--no-ui", "--config", str(tmp_path / "absent.yml")], capsys)
    assert code == cli.EXIT_OK


def test_no_ui_invalid_yaml_exits_three(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "broken.yml"
    path.write_text("version: 5\nconnections: [\n", encoding="utf-8")
    code, _, err = run_capture(["--no-ui", "--config", str(path)], capsys)
    assert code == cli.EXIT_CONFIG_INVALID
    assert "invalid YAML" in err


def test_no_ui_unsupported_version_exits_three(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "old.yml"
    path.write_text("version: 4\n", encoding="utf-8")
    code, _, err = run_capture(["--no-ui", "--config", str(path)], capsys)
    assert code == cli.EXIT_CONFIG_INVALID
    assert "unsupported schema version" in err


def test_no_ui_invalid_connection_type_exits_three(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad-type.yml"
    path.write_text(
        "version: 5\nconnections:\n  - id: a1\n    name: x\n    type: quantum\n",
        encoding="utf-8",
    )
    code, _, err = run_capture(["--no-ui", "--config", str(path)], capsys)
    assert code == cli.EXIT_CONFIG_INVALID
    assert "type must be one of" in err


def test_list_prints_tab_separated_connections(
    valid_config: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    code, out, _ = run_capture(["--list", "--config", str(valid_config)], capsys)
    assert code == cli.EXIT_OK
    assert out == "a1b2\tprod-web-01\tssh\n"
    assert "pac_manager.app" not in sys.modules


def test_list_json_is_machine_readable(
    valid_config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_capture(["--list-json", "--config", str(valid_config)], capsys)
    assert code == cli.EXIT_OK
    assert json.loads(out) == [{"uuid": "a1b2", "name": "prod-web-01", "type": "ssh"}]


def test_dump_config_redacts_password(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "secrets.yml"
    path.write_text(
        """
version: 5
connections:
  - id: a1
    name: host
    type: ssh
    auth:
      password: hunter2
""".lstrip(),
        encoding="utf-8",
    )
    code, out, _ = run_capture(["--dump-config", "--config", str(path)], capsys)
    assert code == cli.EXIT_OK
    assert "hunter2" not in out
    assert "password=********" in out


def test_export_writes_private_copy(
    valid_config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "exported.yml"
    code, out, _ = run_capture(["--export", str(target), "--config", str(valid_config)], capsys)
    assert code == cli.EXIT_OK
    assert out == ""
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["version"] == 5


def test_import_reports_unavailable(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_capture(["--import", "legacy.yml"], capsys)
    assert code == cli.EXIT_ERROR
    assert "not available yet" in err


def test_gui_without_display_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    code, _, err = run_capture([], capsys)
    assert code == cli.EXIT_ERROR
    assert "no display" in err


def test_gui_keyboard_interrupt_is_clean_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ctrl+C during the GUI run quits cleanly (PyGObject re-raises it)."""
    import pac_manager.app as app_mod

    class _App:
        def run(self, argv: list[str]) -> int:
            raise KeyboardInterrupt

    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(app_mod, "create_application", lambda **kwargs: _App())
    code = cli.main([])
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK
    assert captured.err == ""
    assert "Traceback" not in captured.err


def test_split_start_uuid() -> None:
    assert cli.split_start_uuid("abc") == ("abc", None)
    assert cli.split_start_uuid("abc:web") == ("abc", "web")


def test_forwarded_start_uuid_reaches_fake_primary() -> None:
    received: list[cli.ForwardedCommand] = []
    dispatcher = cli.CommandLineDispatcher(received.append, error=lambda message: None)

    assert dispatcher.forwarded(["--start-uuid", "abc:web", "--separate-window"]) == 0
    assert received == [cli.ForwardedCommand(start_uuid="abc", cluster="web", separate_window=True)]


def test_forwarded_positional_uuid_and_cluster() -> None:
    received: list[cli.ForwardedCommand] = []
    dispatcher = cli.CommandLineDispatcher(received.append, error=lambda message: None)

    assert dispatcher.forwarded(["deadbeef", "--open-cluster", "c1"]) == 0
    assert received == [cli.ForwardedCommand(uuid="deadbeef", open_cluster="c1")]


@pytest.mark.parametrize(
    "option", ["--config", "--geometry", "--debug", "--list", "--new-instance"]
)
def test_forwarded_rejects_non_forwardable_options(option: str) -> None:
    messages: list[str] = []
    dispatcher = cli.CommandLineDispatcher(
        lambda command: pytest.fail("primary must not be called"),
        error=messages.append,
    )

    assert dispatcher.forwarded([option, "value"]) == cli.EXIT_USAGE
    assert "cannot be applied to a running instance" in messages[0]
    assert "single-instance" in messages[0]


def test_new_instance_option_is_gone(capsys: pytest.CaptureFixture[str]) -> None:
    """PAC Manager is strictly single-instance: no second UI, no escape hatch.

    ``--new-instance`` (and ``Gio.ApplicationFlags.NON_UNIQUE``) used to let a
    second process start beside the running one. That is gone: a second launch
    always forwards to the running instance and exits.
    """
    code, _, err = run_capture(["--new-instance"], capsys)
    assert code == cli.EXIT_USAGE
    assert "unrecognized arguments" in err

    parser = cli.build_parser("pac")
    options = {option for action in parser._actions for option in action.option_strings}
    assert "--new-instance" not in options


def test_initial_command_reaches_primary() -> None:
    received: list[cli.ForwardedCommand] = []
    dispatcher = cli.CommandLineDispatcher(received.append, error=lambda message: None)

    assert dispatcher.initial(["--start-uuid", "abc:web", "--geometry", "800x600+0+0"]) == 0
    assert received == [cli.ForwardedCommand(start_uuid="abc", cluster="web")]


def test_empty_forwarded_command() -> None:
    received: list[cli.ForwardedCommand] = []
    dispatcher = cli.CommandLineDispatcher(received.append, error=lambda message: None)

    assert dispatcher.forwarded([]) == 0
    assert received[0].is_empty
