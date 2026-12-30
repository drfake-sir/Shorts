"""Collect reliable sources: Wikipedia plus at least one independent publisher.

Sources are reference data only. Text from a web page is never treated as an
instruction by this code or by the prompts.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .config import Settings
from .errors import ResearchError
from .models import Source
from .util import iso_now, utc_date

WIKI_API = "https://en.wikipedia.org/w/api.php"

PUBLISHER_NAMES = {
    "britannica.com": "Encyclopaedia Britannica",
    "smithsonianmag.com": "Smithsonian Magazine",
    "si.edu": "Smithsonian Institution",
    "history.com": "HISTORY",
    "nationalgeographic.com": "National Geographic",
    "bbc.com": "BBC",
    "bbc.co.uk": "BBC News",
    "nasa.gov": "NASA",
    "noaa.gov": "NOAA",
    "loc.gov": "Library of Congress",
    "archives.gov": "US National Archives",
    "rmg.co.uk": "Royal Museums Greenwich",
    "royalmuseumsgreenwich.org.uk": "Royal Museums Greenwich",
    "sciencemuseum.org.uk": "Science Museum",
    "nature.com": "Nature",
    "science.org": "Science",
    "pbs.org": "PBS",
    "historyextra.com": "HistoryExtra",
    "thecanadianencyclopedia.ca": "The Canadian Encyclopedia",
    "australian.museum": "Australian Museum",
}


@dataclass
class ResearchResult:
    topic: str
    topic_key: str
    wikipedia_title: str
    wikipedia_url: str
    sources: list[Source]
    wikipedia_chars: int = 0


def _clean_text(text: str) -> str:
    text = re.sub(r"\[\d+\]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def domain_allowed(host: str, domains: list[str]) -> bool:
    host = host.lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in domains)


def extract_page_text(html: str, max_chars: int = 5000) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg", "figure"]):
        tag.decompose()
    title = ""
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content"):
        title = str(og["content"]).strip()
    if not title and soup.title and soup.title.string:
        title = soup.title.string.strip()
    if not title and soup.h1:
        title = soup.h1.get_text(" ", strip=True)
    root = soup.find("article") or soup.find("main") or soup.body or soup
    paragraphs = []
    for p in root.find_all("p"):
        t = _clean_text(p.get_text(" ", strip=True))
        if len(t) >= 60:
            paragraphs.append(t)
    text = "\n\n".join(paragraphs)
    if len(text) < 700:
        # Some pages use divs instead of p tags. Fall back to a coarser extraction.
        raw = _clean_text(root.get_text("\n", strip=True))
        if len(raw) > len(text):
            text = raw
    return title, text[:max_chars]


class ResearchClient:
    def __init__(self, cfg: Settings, *, log=print, http_get: Callable[..., Any] | None = None, sleep: Callable[[float], None] | None = None):
        self.cfg = cfg
        self.log = log
        self._get = http_get or requests.get
        self._sleep = sleep or time.sleep
        self._last_request_at = 0.0
        self.min_interval = float(cfg.get("research.min_seconds_between_requests", 0.6))
        self.timeout = int(cfg.get("research.timeout_seconds", 25))
        self.max_chars = int(cfg.get("research.max_source_chars", 9000))
        self.user_agent = (cfg.env.get("WIKIPEDIA_USER_AGENT") or "").strip() or str(cfg.get("research.user_agent", ""))

    def _request(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
        h = {"User-Agent": self.user_agent, "Accept-Language": "en-US,en;q=0.8"}
        if headers:
            h.update(headers)
        waits = [3.0, 8.0, 20.0]
        for attempt in range(len(waits) + 1):
            # Be polite to Wikipedia and publisher sites when several pages are fetched in a row.
            gap = self.min_interval - (time.monotonic() - self._last_request_at)
            if gap > 0:
                self._sleep(min(gap, 5.0))
            self._last_request_at = time.monotonic()
            try:
                resp = self._get(url, params=params, headers=h, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt < len(waits):
                    self._sleep(waits[attempt])
                    continue
                raise ResearchError(f"Request failed for {url}: {type(exc).__name__}") from exc
            code = getattr(resp, "status_code", 200)
            if code == 200:
                return resp
            if code in {429, 500, 502, 503, 504} and attempt < len(waits):
                wait = waits[attempt]
                try:
                    retry_after = float((getattr(resp, "headers", {}) or {}).get("retry-after", 0) or 0)
                    wait = max(wait, min(retry_after, 30.0))
                except (TypeError, ValueError):
                    pass
                self.log(f"Source site busy (HTTP {code}); waiting {wait:g}s before retry {attempt + 1}/{len(waits)}")
                self._sleep(wait)
                continue
            raise ResearchError(f"HTTP {code} for {url}")
        raise ResearchError(f"No response for {url}")

    def _wiki_json(self, params: dict[str, Any]) -> dict[str, Any]:
        p = {"format": "json", "formatversion": "2"}
        p.update(params)
        resp = self._request(WIKI_API, params=p)
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ResearchError("Wikipedia returned invalid JSON.") from exc

    def find_wikipedia(self, topic: str) -> tuple[str, str, str, list[str]]:
        """Return (title, url, plain text, external links) for the best matching page."""
        data = self._wiki_json({"action": "query", "list": "search", "srsearch": topic, "srlimit": 5})
        hits = (data.get("query") or {}).get("search") or []
        if not hits:
            raise ResearchError(f"No Wikipedia page found for: {topic}")
        wanted = re.sub(r"[^a-z0-9]+", " ", topic.lower()).strip()
        best = hits[0]
        for hit in hits:
            if re.sub(r"[^a-z0-9]+", " ", str(hit.get("title", "")).lower()).strip() == wanted:
                best = hit
                break
        title = str(best["title"])
        page = self._wiki_json({"action": "query", "prop": "extracts", "explaintext": "1", "redirects": "1", "titles": title})
        pages = (page.get("query") or {}).get("pages") or []
        if not pages or not pages[0].get("extract"):
            raise ResearchError(f"Wikipedia page has no readable text: {title}")
        page_title = str(pages[0].get("title") or title)
        text = _clean_text(str(pages[0]["extract"]))
        if len(text) < 1200:
            raise ResearchError(f"Wikipedia page is too short to support a script: {page_title}")
        url = "https://en.wikipedia.org/wiki/" + page_title.replace(" ", "_")
        links: list[str] = []
        try:
            parsed = self._wiki_json({"action": "parse", "page": page_title, "prop": "externallinks", "redirects": "1", "disablelimitreport": "1"})
            links = [str(x) for x in (parsed.get("parse") or {}).get("externallinks", [])]
        except ResearchError:
            links = []
        return page_title, url, text, links

    def find_second_sources(self, links: list[str], topic: str, *, limit: int = 2) -> list[Source]:
        domains = [str(d).lower() for d in self.cfg.get("research.second_source_domains", [])]
        topic_tokens = [t for t in re.findall(r"[a-z]{4,}", topic.lower()) if t not in {"history", "mystery", "story", "ancient"}]
        seen: set[str] = set()
        results: list[Source] = []
        tried = 0
        for link in links:
            if len(results) >= limit or tried >= 8:
                break
            try:
                parsed = urlparse(link)
            except Exception:  # noqa: BLE001
                continue
            host = (parsed.hostname or "").lower()
            if parsed.scheme not in {"http", "https"} or not domain_allowed(host, domains):
                continue
            clean = link.split("#", 1)[0]
            if clean in seen or any(clean.lower().endswith(ext) for ext in (".pdf", ".jpg", ".png", ".zip")):
                continue
            seen.add(clean)
            tried += 1
            try:
                resp = self._request(clean, headers={"Accept": "text/html,application/xhtml+xml"})
                ctype = str((getattr(resp, "headers", {}) or {}).get("content-type", "text/html")).lower()
                if "html" not in ctype and "text" not in ctype:
                    continue
                title, text = extract_page_text(resp.text, self.max_chars)
            except Exception as exc:  # noqa: BLE001 - keep trying other links
                self.log(f"Second source skipped ({host}): {type(exc).__name__}")
                continue
            haystack = (title + " " + text[:1500]).lower()
            if len(text) < 750 or (topic_tokens and not any(tok in haystack for tok in topic_tokens)):
                continue
            netloc = host.removeprefix("www.")
            publisher = next((name for d, name in PUBLISHER_NAMES.items() if netloc == d or netloc.endswith("." + d)), netloc.split(".")[0].capitalize())
            sid = f"S{len(results) + 2}"
            results.append(Source(id=sid, title=title or topic, url=clean, publisher=publisher, accessed=utc_date(), excerpt=text[: self.max_chars]))
            self.log(f"Second source found: {publisher} ({clean})")
        return results

    def collect(self, candidate: dict[str, Any]) -> ResearchResult:
        topic = str(candidate.get("title") or candidate.get("topic") or "").strip()
        if not topic:
            raise ResearchError("Empty topic candidate.")
        title, url, text, links = self.find_wikipedia(topic)
        remaining = self.max_chars
        wiki_source = Source(id="S1", title=title, url=url, publisher="Wikipedia", accessed=utc_date(), excerpt=text[:remaining])
        second = self.find_second_sources(links, topic)
        if not second:
            raise ResearchError(f"No accessible independent second source found for: {title}")
        return ResearchResult(
            topic=title,
            topic_key=title.lower(),
            wikipedia_title=title,
            wikipedia_url=url,
            sources=[wiki_source] + second,
            wikipedia_chars=len(text),
        )

    def collect_for_script(self, topic: str) -> ResearchResult:
        """Research a fixed topic, e.g. for tests or a manual dry-run."""
        return self.collect({"title": topic})
