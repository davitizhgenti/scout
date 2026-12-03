"""Mailbox: university mailing lists, career-centre newsletters and saved-search alerts from one
IMAP folder, read-only. Each email is split into separate opportunities (see newsletter.py)."""

from __future__ import annotations

from typing import Iterable

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Context, Reader
from opp.core.registry import source

from .newsletter import split_newsletter
from .reader import MailboxReader
from .schema import Record


@source("mailbox")
class Mailbox(Feed):
    Record = Record

    class Params(BaseModel):
        folder: str = Field("opps", description="Mailbox folder to read (read-only; mail is never marked as read)")
        host: str | None = Field(None, description="IMAP server; default $IMAP_HOST")
        port: int = Field(993, description="IMAP SSL port")
        user: str | None = Field(None, description="Login; default $IMAP_USER")
        password_env: str = Field("IMAP_PASSWORD", description="Name of the environment variable holding the app password")
        since_days: int = Field(14, description="How far back to read")
        max_messages: int = Field(200, description="Newest messages to read per run")

    def reader(self) -> Reader:
        p = self.params
        return MailboxReader(p.folder, host=p.host, port=p.port, user=p.user, password_env=p.password_env,
                             since_days=p.since_days, max_messages=p.max_messages)

    def fetch_target(self, folder: str, ctx: Context) -> Iterable[dict]:
        for msg in super().fetch_target(folder, ctx):
            yield from self.records_from_message(uid=msg["uid"], subject=msg["subject"], sender=msg["sender"],
                                                 sent=msg["sent"], html=msg["html"], text=msg["text"])

    def records_from_message(self, uid: str, subject: str, sender: str | None, sent: str | None,
                             html: str | None, text: str | None) -> Iterable[dict]:
        for section in split_newsletter(html, text):
            yield {"folder": self.params.folder, "message_uid": uid, "subject": subject, "sender": sender,
                   "sent": sent, "title": section.title, "url": section.url, "text": section.text}

    def to_item(self, r: Record) -> Item:
        return Item.new(url=r.url, title=r.title, source=f"{self.instance_name}:{r.folder}", org=r.sender or None,
                        description=f"{r.text}\n\nFrom: {r.subject}".strip())
