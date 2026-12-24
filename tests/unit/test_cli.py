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


# ---------------------------------------------------------------------------
# P2-15: launcher quick actions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flag", "action"),
    [
        ("--new-local-shell", "new-local-shell"),
        ("--quick-connect", "quick-connect"),
        ("--new-connection", "new-connection"),
        ("--preferences", "preferences"),
    ],
)
def test_quick_action_flag_maps_to_an_app_action(flag: str, action: str) -> None:
    """Each launcher action flag becomes a forwardable app-action request."""
    namespace = cli.build_parser("pac").parse_args([flag])
    command = cli.forwarded_command(namespace)

    assert command.action == action
    assert not command.is_empty
    assert command.start_uuid is None
    assert command.open_cluster is None


@pytest.mark.parametrize(
    ("flag", "action"),
    [
        ("--new-local-shell", "new-local-shell"),
        ("--quick-connect", "quick-connect"),
        ("--new-connection", "new-connection"),
        ("--preferences", "preferences"),
    ],
)
def test_quick_action_flags_survive_forwarding(flag: str, action: str) -> None:
    """They are forwardable: a second launch must not be rejected (P2-14)."""
    received: list[cli.ForwardedCommand] = []
    dispatcher = cli.CommandLineDispatcher(received.append, error=lambda message: None)

    assert dispatcher.forwarded([flag]) == 0
    assert received == [cli.ForwardedCommand(action=action)]


def test_no_action_flag_means_no_action() -> None:
    namespace = cli.build_parser("pac").parse_args(["--start-uuid", "abc"])
    assert cli.forwarded_command(namespace).action is None


def test_only_the_first_action_flag_wins() -> None:
    namespace = cli.build_parser("pac").parse_args(["--quick-connect", "--preferences"])
    assert cli.forwarded_command(namespace).action == "quick-connect"


# ---------------------------------------------------------------------------
# P2-16: opening a connection file from the desktop
# ---------------------------------------------------------------------------


def test_positional_path_becomes_an_open_request(tmp_path: Path) -> None:
    """``Exec=pac %F`` delivers the file through the positional uuid slot."""
    connection_file = tmp_path / "export.yml"
    connection_file.write_text("version: 5\n")

    namespace = cli.build_parser("pac").parse_args([str(connection_file)])
    command = cli.forwarded_command(namespace)

    assert command.open_path == str(connection_file)
    assert command.uuid is None
    assert not command.is_empty


def test_positional_connection_id_is_not_a_file(tmp_path: Path) -> None:
    """A hex id must keep being treated as a connection id."""
    identifier = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    namespace = cli.build_parser("pac").parse_args([identifier])
    command = cli.forwarded_command(namespace)

    assert command.uuid == identifier
    assert command.open_path is None


def test_missing_positional_path_is_still_an_id(tmp_path: Path) -> None:
    """A path that does not exist must not silently become an import request."""
    missing = str(tmp_path / "nope.yml")
    namespace = cli.build_parser("pac").parse_args([missing])
    command = cli.forwarded_command(namespace)

    assert command.uuid == missing
    assert command.open_path is None


def test_is_openable_file() -> None:
    assert cli.is_openable_file("") is False
    assert cli.is_openable_file("a1b2c3d4e5f60718293a4b5c6d7e8f90") is False
    assert cli.is_openable_file("/definitely/not/a/file") is False


def test_directory_positional_is_not_a_file(tmp_path: Path) -> None:
    namespace = cli.build_parser("pac").parse_args([str(tmp_path)])
    assert cli.forwarded_command(namespace).open_path is None


def test_forwardable_options_and_forward_parser_stay_in_sync() -> None:
    """Every option the forward parser accepts must be declared forwardable.

    The two drifted once already (P2-15): the flags were added to the main
    parser and ``_FORWARDABLE_OPTIONS`` but not to ``build_forward_parser``,
    so a forwarded quick action was rejected with exit 2. This pins them
    together.
    """
    parser = cli.build_forward_parser("pac")
    accepted = {
        option
        for action in parser._actions
        for option in action.option_strings
        if option.startswith("--")
    }
    undeclared = sorted(accepted - cli._FORWARDABLE_OPTIONS)
    assert undeclared == [], f"forward parser accepts non-forwardable options: {undeclared}"

    # ... and every declared action flag has a parser to land in.
    missing = sorted(
        flag
        for flag in cli._FORWARDABLE_OPTIONS
        if flag.startswith("--")
        and flag not in accepted
        and flag not in {"--config", "--debug", "--list", "--geometry", "--log-level"}
    )
    assert missing == [], f"forwardable options missing from the forward parser: {missing}"


# -- --migrate-secrets (headless backend switch) ---------------------------

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import SecretBackend  # noqa: E402
from pac_manager.secrets.encrypted_store import (  # noqa: E402
    cryptography_available,
    get_encrypted_store,
    reset_encrypted_stores,
)


def _write_config(path: Path, backend: SecretBackend) -> None:
    """Create a minimal valid config pinned to *backend* (and close it again
    so the CLI can take the file lock)."""
    store = ConfigStore(path)
    store.load()
    store.config.settings.secrets.backend = backend
    store.save()
    store.close()


def _read_backend(path: Path) -> str:
    store = ConfigStore(path)
    store.load()
    try:
        return str(store.config.settings.secrets.backend)
    finally:
        store.close()


def _fake_password(prompt: str = "Master password: ") -> str:
    return "master-pw"


def _wrong_password(prompt: str = "Master password: ") -> str:
    return "WRONG"


@pytest.mark.skipif(not cryptography_available(), reason="cryptography extra not installed")
def test_migrate_secrets_encrypted_to_none_copies_and_switches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_encrypted_stores()
    try:
        path = tmp_path / "pac.yml"
        _write_config(path, SecretBackend.ENCRYPTED)

        enc = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
        enc.setup("master-pw")
        enc.set("pac-manager/aaa/password", "s3cret")
        enc.set("pac-manager/bbb/key_passphrase", "kp")
        enc.lock()  # force the master-password prompt path

        monkeypatch.setattr(cli, "_ask_master_password", _fake_password)
        code = cli.main(["--config", str(path), "--migrate-secrets", "none"])
        out, err = capsys.readouterr()

        assert code == cli.EXIT_OK, err
        assert "migrated 2/2" in out
        assert _read_backend(path) == "none"
    finally:
        reset_encrypted_stores()


@pytest.mark.skipif(not cryptography_available(), reason="cryptography extra not installed")
def test_migrate_secrets_wrong_master_password_leaves_backend(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_encrypted_stores()
    try:
        path = tmp_path / "pac.yml"
        _write_config(path, SecretBackend.ENCRYPTED)

        enc = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
        enc.setup("master-pw")
        enc.set("pac-manager/aaa/password", "s3cret")
        enc.lock()

        monkeypatch.setattr(cli, "_ask_master_password", _wrong_password)
        code = cli.main(["--config", str(path), "--migrate-secrets", "none"])
        _, err = capsys.readouterr()

        assert code == cli.EXIT_ERROR
        assert "incorrect master password" in err
        assert _read_backend(path) == "encrypted"  # unchanged
    finally:
        reset_encrypted_stores()


def test_migrate_secrets_same_backend_is_a_noop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "pac.yml"
    _write_config(path, SecretBackend.ENCRYPTED)

    code = cli.main(["--config", str(path), "--migrate-secrets", "encrypted"])
    out, _ = capsys.readouterr()

    assert code == cli.EXIT_OK
    assert "nothing to do" in out
    assert _read_backend(path) == "encrypted"


def test_migrate_secrets_missing_config_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["--config", str(tmp_path / "nope.yml"), "--migrate-secrets", "none"])
    _, err = capsys.readouterr()
    assert code == cli.EXIT_ERROR
    assert "nothing to migrate" in err
    # It must not have invented a config file.
    assert not (tmp_path / "nope.yml").exists()
