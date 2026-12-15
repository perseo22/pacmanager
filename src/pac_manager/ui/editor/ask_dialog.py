"""ASK prompt dialog (P5-09).

Shows a dialog with all unique <ASK:> prompts for the session,
masked when the variable is secret, cancel aborts, values cached
for the session only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from pac_manager.ui.dialog_utils import configure_dialog  # noqa: E402
from pac_manager.ui.widgets import set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.model import Connection

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AskPrompt:
    """A single ASK prompt with its description."""

    key: str  # The variable name (e.g., "MY_VAR")
    prompt: str  # The prompt text from <ASK:prompt>
    secret: bool  # Whether the input should be masked


class AskDialog(Adw.Dialog):  # type: ignore[misc]
    """Dialog for collecting <ASK:> prompt values."""

    def __init__(
        self,
        parent: Gtk.Window,
        prompts: list[AskPrompt],
        on_submit: Callable[[dict[str, str]], None] | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 500)
        self.set_title(_("Enter Values"))

        self._prompts = prompts
        self._on_submit = on_submit
        self._on_cancel = on_cancel
        self._entries: dict[str, Gtk.Entry | Gtk.PasswordEntry] = {}

        self._build_ui()

    def _build_ui(self) -> None:
        """Build the dialog UI."""
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Title
        title = Gtk.Label()
        title.set_markup(f"<b><big>{_('The following values are required to connect:')}</big></b>")
        title.set_halign(Gtk.Align.START)
        title.set_wrap(True)
        content.append(title)

        # Description
        desc = Gtk.Label()
        desc.set_label(
            _("These values will be used for variable substitution during this session only.")
        )
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        content.append(desc)

        # Prompts list
        self._prompts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.append(self._prompts_box)

        for prompt in self._prompts:
            self._add_prompt_row(prompt)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", self._on_cancel_clicked)
        buttons.append(cancel_btn)

        self._submit_btn = Gtk.Button(label=_("Connect"))
        self._submit_btn.add_css_class("suggested-action")
        self._submit_btn.connect("clicked", self._on_submit_clicked)
        buttons.append(self._submit_btn)

        content.append(buttons)

        self.set_child(content)

    def _add_prompt_row(self, prompt: AskPrompt) -> None:
        """Add a row for a single prompt."""
        row = Adw.PreferencesRow()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        row.set_child(box)

        # Label with prompt text
        label = Gtk.Label()
        label.set_markup(f"<b>{GLib.markup_escape_text(prompt.prompt)}</b>")
        label.set_halign(Gtk.Align.START)
        label.set_wrap(True)
        box.append(label)

        # Entry or password entry
        if prompt.secret:
            entry = Gtk.PasswordEntry()
            entry.set_show_peek_icon(True)
            set_placeholder(entry, _("Enter value (hidden)"))
        else:
            entry = Gtk.Entry()
            set_placeholder(entry, _("Enter value"))
        # Store entry for value retrieval
        self._entries[prompt.key] = entry

        box.append(entry)
        self._prompts_box.append(row)

    def _on_submit_clicked(self, _button: Gtk.Button) -> None:
        """Handle submit button click."""
        values = {}
        for key, entry in self._entries.items():
            text = entry.get_text()
            values[key] = text

        if self._on_submit:
            self._on_submit(values)

        self.close()

    def _on_cancel_clicked(self, _button: Gtk.Button) -> None:
        """Handle cancel button click."""
        if self._on_cancel:
            self._on_cancel()

        self.close()

    def get_values(self) -> dict[str, str]:
        """Get the entered values."""
        values = {}
        for key, entry in self._entries.items():
            values[key] = entry.get_text()
        return values


def show_ask_dialog(
    parent: Gtk.Window,
    prompts: list[AskPrompt],
    on_submit: Callable[[dict[str, str]], None] | None = None,
    on_cancel: Callable[[], None] | None = None,
) -> None:
    """Show the ASK prompt dialog."""
    dialog = AskDialog(parent, prompts, on_submit, on_cancel)
    dialog.present(parent)


# --- Helper functions for extracting ASK prompts ---

_ASK_TOKEN_RE = re.compile(r"<ASK:([^>]+)>")
_ASK_SECRET_RE = re.compile(r"<ASK:([^>]+)>", re.IGNORECASE)


def extract_ask_prompts(text: str) -> list[tuple[str, str, bool]]:
    """Extract all unique <ASK:> prompts from text.

    Returns:
        List of (key, prompt_text, is_secret) tuples.
        The key is a normalized version of the prompt for deduplication.
    """
    prompts = []
    seen: set[str] = set()

    for match in _ASK_TOKEN_RE.finditer(text):
        prompt_text = match.group(1)
        # Create a key from the prompt for deduplication
        key = prompt_text.strip().lower().replace(" ", "_")
        if key in seen:
            continue
        seen.add(key)

        # Check if this looks like a secret (contains password, passphrase, secret, etc.)
        secret_keywords = ["password", "passphrase", "secret", "token", "key"]
        is_secret = any(kw in prompt_text.lower() for kw in secret_keywords)

        prompts.append((key, prompt_text, is_secret))

    return prompts


def collect_all_ask_prompts(connection: Connection) -> list[AskPrompt]:
    """Collect all unique ASK prompts from a connection's configuration.

    Scans: command, expect rules, pre/post commands, proxy command, etc.
    """
    all_prompts: list[AskPrompt] = []
    seen_keys: set[str] = set()

    def add_from_text(text: str | None) -> None:
        if not text:
            return
        for key, prompt_text, is_secret in extract_ask_prompts(text):
            if key in seen_keys:
                continue
            seen_keys.add(key)
            all_prompts.append(AskPrompt(key=key, prompt=prompt_text, secret=is_secret))

    # Connection command (for custom command type)
    if connection.type.value == "command":
        # The command is in options.extra_args or host
        for arg in connection.options.extra_args:
            add_from_text(arg)
        add_from_text(connection.host)

    # Expect rules
    if connection.expect and connection.expect.enabled:
        for rule in connection.expect.rules:
            add_from_text(rule.expect)
            add_from_text(rule.send)

    # Pre/post commands
    for cmd in connection.commands.pre:
        add_from_text(cmd)
    for cmd in connection.commands.post:
        add_from_text(cmd)

    # Proxy command
    if connection.proxy and connection.proxy.type.value == "command":
        add_from_text(connection.proxy.command)

    return all_prompts
