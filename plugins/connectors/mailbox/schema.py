from __future__ import annotations

from pydantic import Field

from scout.core.sdk import Record as Base


class Record(Base):
    """One opportunity section cut out of one email."""

    folder: str = Field(description="Mailbox folder it was read from")
    message_uid: str = Field("", description="IMAP uid of the email within the folder")
    subject: str = Field("", description="Email subject")
    sender: str | None = Field(None, description="Sender display name")
    sent: str | None = Field(None, description="Time the email was sent, ISO 8601")
    title: str = Field(description="Section heading, list item or first sentence")
    url: str = Field(description="First meaningful link in the section")
    text: str = Field("", description="Section text")
