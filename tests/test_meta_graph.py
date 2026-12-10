import asyncio

import pytest

import meta_graph
from meta_graph import GraphClient, GraphEndpoint, jsdelivr_to_raw, public_url_for


def test_jsdelivr_to_raw_rewrites_owner_repo_branch_path():
    url = "https://cdn.jsdelivr.net/gh/user/media-repo@main/media/clip_ab12.mp4"
    assert jsdelivr_to_raw(url) == (
        "https://raw.githubusercontent.com/user/media-repo/main/media/clip_ab12.mp4"
    )


def test_jsdelivr_to_raw_leaves_other_urls_untouched():
    assert jsdelivr_to_raw("https://example.com/x.mp4") == "https://example.com/x.mp4"
    assert jsdelivr_to_raw("https://cdn.jsdelivr.net/gh/no-branch") == "https://cdn.jsdelivr.net/gh/no-branch"


def test_public_url_for_respects_octet_limit():
    jsd = "https://cdn.jsdelivr.net/gh/u/r@main/media/a.mp4"
    assert public_url_for(jsd, meta_graph.RAW_GITHUB_OCTET_LIMIT).startswith("https://raw.githubusercontent.com/")
    assert public_url_for(jsd, meta_graph.RAW_GITHUB_OCTET_LIMIT + 1) == jsd


class _Resp:
    def __init__(self, data):
        self._data = data

    async def json(self):
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    """Scripted responses: create → status polls → publish."""

    def __init__(self, statuses):
        self.posts = []
        self._statuses = list(statuses)

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if url.endswith("/threads") or url.endswith("/media"):
            return _Resp({"id": "C1"})
        return _Resp({"id": "M1"})

    def get(self, url, params=None):
        return _Resp({"status": self._statuses.pop(0)})


def _endpoint(**over):
    base = dict(name="T", base="https://g/v1", create_path="threads", publish_path="threads_publish",
                status_fields="status,error_message", error_statuses=frozenset({"ERROR", "EXPIRED"}),
                poll_interval=0, poll_timeout=5, post_as_json=False)
    base.update(over)
    return GraphEndpoint(**base)


def test_graph_client_full_flow_form_encoded():
    session = _FakeSession(["IN_PROGRESS", "FINISHED"])
    client = GraphClient(_endpoint(), "U", "TOK", session)
    media_id = asyncio.run(client.publish({"media_type": "TEXT", "text": "hi"}))
    assert media_id == "M1"
    create_url, create_kwargs = session.posts[0]
    assert create_url == "https://g/v1/U/threads"
    assert create_kwargs["data"]["access_token"] == "TOK"
    publish_url, publish_kwargs = session.posts[1]
    assert publish_url == "https://g/v1/U/threads_publish"
    assert publish_kwargs["data"]["creation_id"] == "C1"


def test_graph_client_json_mode_and_error_status():
    session = _FakeSession(["EXPIRED"])
    client = GraphClient(_endpoint(post_as_json=True), "U", "TOK", session)
    with pytest.raises(RuntimeError, match="EXPIRED"):
        asyncio.run(client.publish({"media_type": "TEXT"}))
    assert "json" in session.posts[0][1]
