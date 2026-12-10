"""
Threads posting via Meta's official Threads API (graph.threads.net).

Posts are TEXT or IMAGE+TEXT here (no video upload) — the post text is
expected to already be adapted for Threads by ai_adapter.adapt_post_for_threads().
When an article image is available it's uploaded to GitHub (same public-hosting
trick used by instagram_publisher.py) and posted as an IMAGE container with the
adapted text as its caption; otherwise a plain TEXT post is published.

Flow:
  1. (If an image is given) upload it to GitHub via github_uploader, get a
     public URL, rewritten to raw.githubusercontent.com when small enough.
  2. Create a Threads media container: POST /{threads_user_id}/threads with
     media_type=IMAGE (image_url + text) or media_type=TEXT (text only).
  3. Poll GET /{container_id}?fields=status,error_message until FINISHED.
  4. Publish: POST /{threads_user_id}/threads_publish with creation_id.
  5. Delete the GitHub image asset (if GITHUB_MEDIA_DELETE_AFTER_PUBLISH=1).

Setup required (one-time, cannot be done from code):
  - Create a Meta app with the "Threads" use case
    (https://developers.facebook.com/documentation/development/create-an-app/threads-use-case).
  - Get a Threads user access token with threads_basic + threads_content_publish
    scopes for the account you want to post as — use get_threads_token.py.
  - Set THREADS_USER_ID / THREADS_ACCESS_TOKEN (and _RU for the second
    account) in .env.

Docs: https://developers.facebook.com/docs/threads
"""
import asyncio
import logging
import os

from config import (
    THREADS_ACCESS_TOKEN,
    THREADS_USER_ID,
)
from meta_graph import GraphClient, GraphEndpoint, cleanup_uploads, make_session, upload_public

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.threads.net/v1.0"

ENDPOINT = GraphEndpoint(
    name="Threads",
    base=GRAPH_API_BASE,
    create_path="threads",
    publish_path="threads_publish",
    status_fields="status,error_message",
    error_statuses=frozenset({"ERROR", "EXPIRED"}),
    poll_interval=3,
    poll_timeout=180,   # images take a bit longer than text
    post_as_json=False,
)

# Threads text posts are capped at 500 characters (emoji count as UTF-8
# byte-groups, but a plain character cap is a safe conservative margin).
_TEXT_MAX_LEN = 480


def _truncate_text(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= _TEXT_MAX_LEN:
        return text
    return text[:_TEXT_MAX_LEN - 1].rstrip() + "…"


async def publish_post(
    text: str,
    *,
    image_path: str | None = None,
    user_id: str | None = None,
    access_token: str | None = None,
) -> str:
    """
    Publish a Threads post.

    If *image_path* points to an existing file, it's uploaded and published
    as an IMAGE post with *text* as the caption. Otherwise a plain TEXT post
    is published. Pass *user_id* / *access_token* to publish to a non-default
    account; otherwise defaults to THREADS_USER_ID / THREADS_ACCESS_TOKEN.
    Returns the published Threads media ID on success.
    """
    uid = user_id or THREADS_USER_ID
    tok = access_token or THREADS_ACCESS_TOKEN
    if not (uid and tok):
        raise RuntimeError(
            "Threads credentials not configured. "
            "Set THREADS_USER_ID and THREADS_ACCESS_TOKEN in .env"
        )
    has_image = bool(image_path and os.path.exists(image_path))
    if not (text or "").strip() and not has_image:
        raise RuntimeError("Threads post text is empty")

    image_repo_path: str | None = None
    try:
        async with make_session(ENDPOINT) as session:
            client = GraphClient(ENDPOINT, uid, tok, session)
            payload: dict = {"media_type": "TEXT", "text": _truncate_text(text)}
            if has_image:
                logger.info("Uploading image to GitHub...")
                image_url, image_repo_path = await upload_public(image_path)
                logger.info("Public image URL: %s", image_url)
                payload.update({"media_type": "IMAGE", "image_url": image_url})
                logger.info("Creating Threads image container...")
            else:
                logger.info("Creating Threads text container...")
            media_id = await client.publish(payload)
            logger.info("Published Threads post, media_id=%s", media_id)
            return media_id
    finally:
        if image_repo_path is not None:
            await cleanup_uploads([image_repo_path])
