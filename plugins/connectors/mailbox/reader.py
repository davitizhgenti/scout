"""MailboxReader: messages from one IMAP folder, read-only (mail is never marked as read)."""

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Iterable

from opp.core.plugin import Context


class MailboxReader:
    """One dict per message in `folder` from the last `since_days`: {uid, subject, sender, sent,
    html, text}. Host and user fall back to $IMAP_HOST and $IMAP_USER; the password is read from
    the environment variable named by `password_env`."""

    def __init__(self, folder: str, *, host: str | None = None, port: int = 993, user: str | None = None,
                 password_env: str = "IMAP_PASSWORD", since_days: int = 14, max_messages: int = 200):
        self.folder, self.host, self.port, self.user = folder, host, port, user
        self.password_env, self.since_days, self.max_messages = password_env, since_days, max_messages

    def targets(self) -> list[str]:
        return [self.folder]

    def read(self, folder: str, ctx: Context) -> Iterable[dict]:
        from imap_tools import AND, MailBox

        host = self.host or os.environ.get("IMAP_HOST")
        user = self.user or os.environ.get("IMAP_USER")
        password = os.environ.get(self.password_env)
        if not (host and user and password):
            raise RuntimeError(f"imap needs a host, a user and ${self.password_env}")
        since = date.today() - timedelta(days=self.since_days)
        with MailBox(host, self.port).login(user, password) as mailbox:
            mailbox.folder.set(folder, readonly=True)
            for msg in mailbox.fetch(AND(date_gte=since), mark_seen=False, bulk=True,
                                     limit=self.max_messages, reverse=True):
                yield {"uid": msg.uid or "", "subject": msg.subject,
                       "sender": msg.from_values.name if msg.from_values else msg.from_,
                       "sent": msg.date.isoformat() if msg.date else None, "html": msg.html, "text": msg.text}
