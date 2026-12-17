"""Find and fetch images referenced by a Teams chat message."""

import base64
import logging
import re
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urlsplit

import httpx
from mcp.types import ImageContent

from .graph import GraphClient, ImageTooLarge

MAX_IMAGE_BYTES = 3_000_000
MAX_IMAGES_PER_MESSAGE = 5
MAX_IMAGES_PER_CALL = 10
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
log = logging.getLogger("teams-mcp")


class _ImageSources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            src = dict(attrs).get("src")
            if src:
                self.sources.append(src)


def image_paths(message: dict, chat_id: str) -> list[tuple[str, bool]]:
    """Return trusted Graph paths with a flag for file attachments."""
    message_id = message["id"]
    message_path = GraphClient.message_path(chat_id, message_id)
    parser = _ImageSources()
    parser.feed((message.get("body") or {}).get("content") or "")
    parser.close()
    paths: list[tuple[str, bool]] = []
    prefix = f"/v1.0/chats/{chat_id}/messages/{message_id}/"
    for src in parser.sources:
        try:
            url = urlsplit(src)
        except ValueError:
            continue
        path = unquote(url.path)
        if url.scheme or url.netloc:
            if url.scheme != "https" or url.netloc.lower() != "graph.microsoft.com":
                continue
            if not path.startswith(prefix):
                continue
            path = path.removeprefix(prefix)
        match = re.fullmatch(r"(?:\.{1,2}/)?hostedContents/([A-Za-z0-9_+=/-]+)/\$value", path)
        if match:
            hosted_id = quote(match[1], safe="")
            paths.append((f"{message_path}/hostedContents/{hosted_id}/$value", False))

    for attachment in message.get("attachments") or []:
        if attachment.get("contentType") != "reference":
            continue
        if not (attachment.get("name") or "").lower().endswith(IMAGE_EXTENSIONS):
            continue
        url = attachment.get("contentUrl")
        if url:
            share_id = base64.urlsafe_b64encode(url.encode()).decode("ascii").rstrip("=")
            paths.append((f"/shares/u!{share_id}/driveItem/content", True))
    return list(dict.fromkeys(paths))


async def add_message_images(
    graph: GraphClient, chat_id: str, message: dict, row: dict, images: list[ImageContent]
) -> None:
    paths = image_paths(message, chat_id)
    limit = min(MAX_IMAGES_PER_MESSAGE, MAX_IMAGES_PER_CALL - len(images))
    count = skipped = needs_permission = 0
    for path, attachment in paths:
        if count >= limit:
            skipped += 1
            continue
        try:
            data, mime = await graph.image_bytes(path, MAX_IMAGE_BYTES)
        except ImageTooLarge:
            skipped += 1
            continue
        except Exception as error:
            # Exceptions may contain sharing links or preauthenticated URLs.
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            reason = "needs_permission" if attachment and status in (401, 403) else type(error).__name__
            log.warning("Teams image download failed for message %s: %s", message["id"], reason)
            needs_permission += reason == "needs_permission"
            skipped += 1
            continue
        if not data or len(data) > MAX_IMAGE_BYTES or mime not in IMAGE_TYPES:
            skipped += 1
            continue
        images.append(ImageContent(type="image", data=base64.b64encode(data).decode("ascii"), mimeType=mime))
        count += 1

    row["image_count"] = count
    if skipped:
        row["images_skipped"] = skipped
    if needs_permission:
        row["image_skip_reasons"] = {"needs_permission": needs_permission}
