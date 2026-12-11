"""Mailbox: university mailing lists, career-centre newsletters and saved-search alerts from one
IMAP folder, read-only. Each email is split into separate opportunities (see newsletter.py)."""

from __future__ import annotations

import logging
from typing import Iterable

from pydantic import BaseModel, Field

from scout.core.sdk import Context, Item, Reader, Source, source

from .newsletter import split_newsletter
from .reader import MailboxReader
from .schema import Record
from .sway import fetch_sway_html, sway_ids

log = logging.getLogger(__name__)


@source("mailbox")
class Mailbox(Source):
    Record = Record

    class Params(BaseModel):
        folder: str = Field("opps", description="Mailbox folder to read (read-only; mail is never marked as read)")
        host: str | None = Field(None, description="IMAP server; default $IMAP_HOST")
        port: int = Field(993, description="IMAP SSL port")
        user: str | None = Field(None, description="Login; default $IMAP_USER")
        password_env: str = Field("IMAP_PASSWORD", description="Name of the environment variable holding the app password")
        since_days: int = Field(14, description="How far back to read")
        max_messages: int = Field(200, description="Newest messages to read per run")
        sway_urls: list[str] = Field(default_factory=list,
                                     description="Sway newsletters to fetch directly, e.g. back issues (links inside emails are followed automatically)")

    def reader(self) -> Reader:
        p = self.params
        return MailboxReader(p.folder, host=p.host, port=p.port, user=p.user, password_env=p.password_env,
                             since_days=p.since_days, max_messages=p.max_messages)

    def fetch_target(self, folder: str, ctx: Context) -> Iterable[dict]:
        done: set[str] = set()
        for msg in self.messages(folder, ctx):
            yield from self.records_from_message(uid=msg["uid"], subject=msg["subject"], sender=msg["sender"],
                                                 sent=msg["sent"], html=msg["html"], text=msg["text"])
            for sid in sway_ids(msg["html"], msg["text"]):
                if sid not in done:
                    done.add(sid)
                    yield from self.sway_records(ctx, sid, sender=msg["sender"], sent=msg["sent"])
        for url in self.params.sway_urls:
            yield from self.sway_records(ctx, url)

    def messages(self, folder: str, ctx: Context) -> Iterable[dict]:
        try:
            yield from super().fetch_target(folder, ctx)
        except RuntimeError as exc:                   # no IMAP login: fine when only sway_urls are listed
            if not self.params.sway_urls:
                raise
            log.warning("mailbox skipped: %s", exc)

    def sway_records(self, ctx: Context, url_or_id: str, sender: str | None = None,
                     sent: str | None = None) -> Iterable[dict]:
        try:
            title, html = fetch_sway_html(ctx.http, url_or_id)
        except Exception as exc:                      # one dead link must not lose the rest of the run
            log.warning("sway %s: %s", url_or_id, exc)
            return
        yield from self.records_from_message(uid=f"sway:{url_or_id}", subject=title, sender=sender,
                                             sent=sent, html=html, text=None)

    def records_from_message(self, uid: str, subject: str, sender: str | None, sent: str | None,
                             html: str | None, text: str | None) -> Iterable[dict]:
        for section in split_newsletter(html, text):
            yield {"folder": self.params.folder, "message_uid": uid, "subject": subject, "sender": sender,
                   "sent": sent, "title": section.title, "url": section.url, "text": section.text}

    def to_item(self, r: Record) -> Item:
        return Item.new(url=r.url, title=r.title, source=f"{self.instance_name}:{r.folder}", org=r.sender or None,
                        description=f"{r.text}\n\nFrom: {r.subject}".strip())
