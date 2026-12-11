"""Send a Notice to an ntfy topic: one HTTP POST, the title and tags as headers, a tap opens the posting."""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from scout.core.sdk import Context, Notice, Notifier, notifier

PRIORITY = {"low": "2", "default": "3", "high": "4"}


@notifier("ntfy")
class Ntfy(Notifier):
    class Params(BaseModel):
        topic: str = Field(description="Your topic: a name nobody can guess, e.g. scout-8f3k2q")
        server: str = Field("https://ntfy.sh", description="The ntfy server")
        token_env: str = Field("NTFY_TOKEN", description="Environment variable holding an access token, if the topic needs one")

    def send(self, notice: Notice, ctx: Context) -> None:
        headers = {"Title": notice.title, "Priority": PRIORITY.get(notice.priority, "3")}
        if notice.tags:
            headers["Tags"] = ",".join(notice.tags)
        if notice.url:
            headers["Click"] = notice.url
        token = os.environ.get(self.params.token_env)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        # Header values must be latin-1; ntfy reads RFC 2047 encoded words for anything else.
        headers = {k: v if v.isascii() else f"=?UTF-8?B?{_b64(v)}?=" for k, v in headers.items()}
        ctx.http.post(f"{self.params.server.rstrip('/')}/{self.params.topic}", content=notice.body.encode(), headers=headers)


def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode()).decode()
