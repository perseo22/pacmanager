"""Toast and notification system (P2-10).

Provides consistent feedback channel:
- ``toast(text, action_label, callback)`` — transient message with optional action
- ``notify(title, body)`` — system notification (only when window inactive)
- ``error_dialog(title, message, details)`` — error dialog with details expander
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gio  # noqa: E402

from pac_manager.ui.dialog_utils import alert_dialog  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.ui.main_window import PacManagerWindow

log = logging.getLogger(__name__)


class FeedbackManager:
    """Manages toasts and notifications for a window."""

    def __init__(self, window: PacManagerWindow) -> None:
        self._window = window
        self._toast_overlay: Adw.ToastOverlay | None = None

    def set_toast_overlay(self, overlay: Adw.ToastOverlay) -> None:
        """Set the toast overlay (called once during window construction)."""
        self._toast_overlay = overlay

    def toast(
        self,
        text: str,
        *,
        action_label: str | None = None,
        callback: Callable[[], None] | None = None,
        timeout: int = 3,
    ) -> Adw.Toast | None:
        """Show a toast message with optional action.

        Args:
            text: The message to display.
            action_label: Optional label for an action button.
            callback: Optional callback when action is triggered.
            timeout: Toast timeout in seconds (default 3).

        Returns:
            The created toast, or None if no overlay available.
        """
        if self._toast_overlay is None:
            log.warning("No toast overlay available, cannot show toast: %s", text)
            return None

        toast = Adw.Toast.new(text)
        toast.set_timeout(timeout)

        if action_label and callback:

            def on_action_triggered(_toast: Adw.Toast) -> None:
                callback()

            toast.set_button_label(action_label)
            toast.connect("button-clicked", on_action_triggered)

        self._toast_overlay.add_toast(toast)
        return toast

    def notify(
        self,
        title: str,
        body: str,
        *,
        priority: int = Gio.NotificationPriority.NORMAL,
    ) -> None:
        """Send a system notification (only when window is inactive).

        Args:
            title: Notification title.
            body: Notification body text.
            priority: Notification priority.
        """
        # Only send notification if window is not active
        if self._window.get_mapped() and self._window.is_active():
            return

        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_priority(priority)

        application = self._window.get_application()
        if isinstance(application, Adw.Application):
            application.send_notification(None, notification)
        else:
            # Fallback: try to get default application
            app = Gio.Application.get_default()
            if app:
                app.send_notification(None, notification)

    def error_dialog(
        self,
        title: str,
        message: str,
        *,
        details: str | None = None,
    ) -> Adw.AlertDialog:
        """Show an error dialog with optional details expander.

        Args:
            title: Dialog title.
            message: Main error message.
            details: Optional detailed text (shown in expander).

        Returns:
            The created dialog (caller should call .present()).
        """
        dialog = alert_dialog(
            title,
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
        )

        if details:
            dialog.set_details(details)

        return dialog

    def question_dialog(
        self,
        title: str,
        message: str,
        *,
        confirm_label: str = _("OK"),
        cancel_label: str = _("Cancel"),
        destructive: bool = False,
    ) -> Adw.AlertDialog:
        """Show a confirmation dialog with yes/no responses.

        Args:
            title: Dialog title.
            message: Question/message.
            confirm_label: Label for confirm button.
            cancel_label: Label for cancel button.
            destructive: Whether confirm action is destructive (red).

        Returns:
            The created dialog (caller should connect to "response" and call .present()).
        """
        dialog = alert_dialog(
            title,
            message,
            [("cancel", cancel_label), ("confirm", confirm_label)],
            suggested_response="confirm",
            close_response="cancel",
            destructive_response="confirm" if destructive else None,
        )
        return dialog

    def show_error(
        self,
        title: str,
        message: str,
        *,
        details: str | None = None,
    ) -> None:
        """Show an error dialog immediately.

        Convenience method that creates and presents an error dialog.

        Args:
            title: Dialog title.
            message: Main error message.
            details: Optional detailed text (shown in expander).
        """
        dialog = self.error_dialog(title, message, details=details)
        dialog.present(self._window)

    def show_question(
        self,
        title: str,
        message: str,
        on_confirm: Callable[[], None],
        *,
        confirm_label: str = _("OK"),
        cancel_label: str = _("Cancel"),
        destructive: bool = False,
    ) -> None:
        """Show a confirmation dialog and call callback on confirm.

        Args:
            title: Dialog title.
            message: Question/message.
            on_confirm: Callback when user confirms.
            confirm_label: Label for confirm button.
            cancel_label: Label for cancel button.
            destructive: Whether confirm action is destructive (red).
        """
        dialog = self.question_dialog(
            title,
            message,
            confirm_label=confirm_label,
            cancel_label=cancel_label,
            destructive=destructive,
        )

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            # No explicit close: Adw.AlertDialog closes itself when a response
            # is activated (and closing inside the response handler re-enters
            # it — see tests/gui/test_alert_dialogs.py).
            if response == "confirm":
                on_confirm()

        dialog.connect("response", on_response)
        dialog.present(self._window)
