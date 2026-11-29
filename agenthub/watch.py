"""Read-only listener watchdog and Windows notifications."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
import math

from .core import HubError

DEFAULT_GRACE_S = 60.0
DEFAULT_INTERVAL_S = 5.0
ALERT = "alert"
RECOVERED = "recovered"


@dataclass(frozen=True)
class Notice:
    """One watchdog notice. kind: ALERT or RECOVERED. outage_s: how long the outage lasted when the notice was made."""

    kind: str
    name: str
    unread: int
    outage_s: float
    oldest_unread: str

    def line(self) -> str:
        """One console line."""
        if self.kind == ALERT:
            return (f"ALERT {self.name} is NOT listening: {self.unread} events wait unread for {self.outage_s:.0f} s "
                    f"(oldest: {self.oldest_unread})")
        return f"RECOVERED {self.name}: the outage of {self.outage_s:.0f} s is over"


class Watchdog:
    """Track continuously observed gaps using elapsed monotonic time."""

    def __init__(self, grace_s=DEFAULT_GRACE_S, clock: Callable[[], float] = time.monotonic):
        HubError.require(math.isfinite(grace_s) and grace_s >= 0, "grace must be finite and nonnegative")
        self.grace_s = grace_s
        self.clock = clock
        self.started: dict[str, float] = {}
        self.alerts: dict[str, Notice] = {}

    def observe(self, gaps: dict[str, tuple[int, str]]) -> list[Notice]:
        now = self.clock()
        notices = []
        for name in self.started.keys() - gaps.keys():
            elapsed = now - self.started.pop(name)
            prior = self.alerts.pop(name, None)
            if prior:
                notices.append(Notice(RECOVERED, name, 0, elapsed, prior.oldest_unread))
        for name, (count, oldest) in gaps.items():
            elapsed = now - self.started.setdefault(name, now)
            if elapsed >= self.grace_s and name not in self.alerts:
                notice = Notice(ALERT, name, count, elapsed, oldest)
                self.alerts[name] = notice
                notices.append(notice)
        return notices


class DesktopAlert:
    """A Windows desktop notification (toast) through PowerShell. On another system: none.
    The text goes through environment variables, so it is never parsed as a command."""

    APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
    SCRIPT = (
        "$ErrorActionPreference = 'Stop'; "
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]"
        " > $null; "
        "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        "$x = $t.GetElementsByTagName('text'); "
        "$x.Item(0).AppendChild($t.CreateTextNode($env:AGENTHUB_TOAST_TITLE)) > $null; "
        "$x.Item(1).AppendChild($t.CreateTextNode($env:AGENTHUB_TOAST_TEXT)) > $null; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:AGENTHUB_TOAST_APP).Show("
        "[Windows.UI.Notifications.ToastNotification]::new($t))"
    )

    @staticmethod
    def available() -> bool:
        return sys.platform == "win32"

    @classmethod
    def command(cls, title: str, text: str) -> tuple[list[str], dict]:
        """The command and its environment (for show() and for a test)."""
        env = dict(os.environ, AGENTHUB_TOAST_TITLE=title, AGENTHUB_TOAST_TEXT=text, AGENTHUB_TOAST_APP=cls.APP_ID)
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", cls.SCRIPT], env

    @classmethod
    def show(cls, title: str, text: str) -> None:
        """Submit a toast and report failures to the caller."""
        argv, env = cls.command(title, text)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(argv, env=env, capture_output=True, check=True, timeout=10, creationflags=flags)
