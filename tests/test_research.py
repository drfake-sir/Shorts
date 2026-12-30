from __future__ import annotations

from shorts.research import WIKI_API, ResearchClient


class FakeResponse:
    status_code = 200

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def test_wikipedia_requests_use_the_real_api(cfg):
    calls = []

    def http_get(url, *, params=None, headers=None, timeout=None):
        calls.append((url, params))
        assert url == WIKI_API
        if params.get("list") == "search":
            return FakeResponse({"query": {"search": [{"title": "Mary Celeste"}]}})
        if params.get("prop") == "extracts":
            return FakeResponse({"query": {"pages": [{"title": "Mary Celeste", "extract": "x" * 2000}]}})
        return FakeResponse({"parse": {"externallinks": []}})

    client = ResearchClient(cfg, log=lambda *_: None, http_get=http_get)
    title, url, text, _links = client.find_wikipedia("Mary Celeste")
    assert title == "Mary Celeste"
    assert url == "https://en.wikipedia.org/wiki/Mary_Celeste"
    assert len(text) >= 1200
    assert calls and calls[0][0] == WIKI_API
