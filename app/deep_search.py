from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence, Set
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import Settings
from .utils import collapse

try:  # the package was renamed; support both installs
    from ddgs import DDGS  # type: ignore
except Exception:  # pragma: no cover
    try:
        from duckduckgo_search import DDGS  # type: ignore
    except Exception:
        DDGS = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
]

STEP_HINTS = (
    "step", "first", "then", "next", "finally", "use", "equip", "press",
    "hold", "activate", "defeat", "unlock", "collect", "follow", "select",
    "open", "talk", "return", "complete", "upgrade", "craft",
)
CONCRETE_HINTS = (
    "settings", "sensitivity", "dpi", "fov", "ads", "graphics", "resolution",
    "loadout", "build", "gear", "rune", "talent", "weapon", "damage",
    "recoil", "ammo", "patch", "nerf", "buff", "counter", "rotation",
    "ability", "skill", "cooldown", "boss", "quest", "level",
)


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str


@dataclass
class FetchedPage:
    url: str
    title: str
    text: str


@dataclass
class DeepSearchResult:
    queries: List[str] = field(default_factory=list)
    hits: List[SearchHit] = field(default_factory=list)
    pages: List[FetchedPage] = field(default_factory=list)
    context: str = ""
    highlights: List[str] = field(default_factory=list)
    sources: List[dict] = field(default_factory=list)


class DeepSearch:
    """Internal, keyless DeepSearch: query expansion, free search, page extraction.

    Runs before the agent reasons, so answers are grounded in live guides,
    wikis and patch notes instead of model memory.
    """

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        self._search_sem = asyncio.Semaphore(3)

    # -- public API ----------------------------------------------------
    async def run(
        self,
        *,
        game: str = "",
        topic: str = "",
        question: str = "",
        extra_query: Optional[str] = None,
        exclude_urls: Optional[Iterable[str]] = None,
        quick: bool = False,
    ) -> DeepSearchResult:
        result = DeepSearchResult()
        result.queries = self.build_queries(game, topic, question, extra_query)
        if quick:
            # A follow-up loop must stay cheap: one targeted query, two pages.
            result.queries = result.queries[:1]
        excluded = {self._norm_url(url) for url in (exclude_urls or []) if url}

        seen: Set[str] = set()
        search_results = await asyncio.gather(
            *(self._search(query) for query in result.queries),
            return_exceptions=True,
        )
        for query_hits in search_results:
            if isinstance(query_hits, BaseException) or not query_hits:
                continue
            for hit in query_hits:
                key = self._norm_url(hit.url)
                if not key or key in seen or key in excluded:
                    continue
                seen.add(key)
                result.hits.append(hit)

        page_budget = 2 if quick else max(1, self.settings.max_pages)
        top_hits = result.hits[: page_budget * 2]
        result.pages = await self._fetch_pages([hit.url for hit in top_hits[:page_budget]])
        result.context, result.highlights = self._build_context(result.pages, result.hits)
        result.sources = self._build_sources(result.pages, result.hits)
        log.info(
            "deepsearch: %d queries, %d hits, %d pages, %d context chars",
            len(result.queries),
            len(result.hits),
            len(result.pages),
            len(result.context),
        )
        return result

    def build_queries(
        self,
        game: str,
        topic: str,
        question: str,
        extra_query: Optional[str] = None,
    ) -> List[str]:
        subject = collapse(" ".join(part for part in (game, topic) if part)) or collapse(question)
        candidates: List[str] = []
        if extra_query:
            candidates.append(collapse(extra_query))
        if question:
            candidates.append(collapse(f"{game} {topic} {question}"))
        if subject:
            candidates.append(f"{subject} guide walkthrough")
            candidates.append(f"{subject} step by step tutorial")
            if self.settings.reddit_search:
                candidates.append(f"{subject} site:reddit.com")
            candidates.append(f"{subject} best settings loadout build")
            candidates.append(f"{subject} tips guide")
        if game:
            if self.settings.reddit_search:
                candidates.append(f"{game} {topic} reddit walkthrough".strip())
            candidates.append(f"{game} latest patch notes update")
            candidates.append(f"{game} tier list meta")
        queries: List[str] = []
        for query in candidates:
            query = collapse(query)
            if len(query) < 4 or query in queries:
                continue
            queries.append(query)
            if len(queries) >= max(1, self.settings.max_search_queries):
                break
        return queries

    # -- search --------------------------------------------------------
    async def _search(self, query: str) -> List[SearchHit]:
        async with self._search_sem:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._search_sync, query),
                    timeout=self.settings.search_timeout,
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("search failed for %r: %s", query, exc)
                from .diagnostics import record

                record("search", exc)
                return []

    def _search_sync(self, query: str, max_results: Optional[int] = None) -> List[SearchHit]:
        max_results = max(1, max_results or self.settings.max_search_results_per_query)
        hits: List[SearchHit] = []
        if DDGS is not None:
            try:
                with DDGS() as ddgs:  # type: ignore[operator]
                    for row in ddgs.text(
                        query,
                        region="wt-wt",
                        safesearch="moderate",
                        max_results=max_results,
                    ):
                        url = str(row.get("href") or row.get("url") or "").strip()
                        title = collapse(str(row.get("title") or ""))
                        snippet = collapse(str(row.get("body") or row.get("snippet") or ""))
                        if url:
                            hits.append(SearchHit(title=title or url, url=url, snippet=snippet))
                        if len(hits) >= max_results:
                            break
            except Exception as exc:  # noqa: BLE001
                log.debug("ddgs text search failed for %r: %s", query, exc)
        if not hits:
            hits = self._search_html_sync(query, max_results)
        if not hits:
            hits = self._search_bing_sync(query, max_results)
        return hits

    def _search_html_sync(self, query: str, max_results: int) -> List[SearchHit]:
        hits: List[SearchHit] = []
        try:
            response = httpx.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query, "kl": "wt-wt"},
                headers={
                    "User-Agent": random.choice(USER_AGENTS),
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=self.settings.search_timeout,
                follow_redirects=True,
            )
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            for node in soup.select("div.result"):
                link = node.select_one("a.result__a")
                if link is None:
                    continue
                url = self._clean_ddg_url(link.get("href", ""))
                if not url:
                    continue
                snippet_node = node.select_one(".result__snippet")
                hits.append(
                    SearchHit(
                        title=collapse(link.get_text(" ")) or url,
                        url=url,
                        snippet=collapse(snippet_node.get_text(" ")) if snippet_node else "",
                    )
                )
                if len(hits) >= max_results:
                    break
        except Exception as exc:  # noqa: BLE001
            log.debug("html search failed for %r: %s", query, exc)
        return hits

    def _search_bing_sync(self, query: str, max_results: int) -> List[SearchHit]:
        """Last-resort keyless search: Bing's HTML results page."""
        hits: List[SearchHit] = []
        try:
            response = httpx.get(
                "https://www.bing.com/search",
                params={"q": query, "setlang": "en", "cc": "us"},
                headers={
                    "User-Agent": random.choice(USER_AGENTS),
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=self.settings.search_timeout,
                follow_redirects=True,
            )
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            for node in soup.select("li.b_algo"):
                link = node.select_one("h2 a")
                if link is None:
                    continue
                url = str(link.get("href") or "").strip()
                if not url.startswith("http"):
                    continue
                snippet_node = node.select_one(".b_caption p") or node.select_one("p")
                hits.append(
                    SearchHit(
                        title=collapse(link.get_text(" ")) or url,
                        url=url,
                        snippet=collapse(snippet_node.get_text(" ")) if snippet_node else "",
                    )
                )
                if len(hits) >= max_results:
                    break
        except Exception as exc:  # noqa: BLE001
            log.debug("bing search failed for %r: %s", query, exc)
        return hits

    @staticmethod
    def _reddit_readable_url(url: str) -> str:
        return (
            url.replace("://www.reddit.com", "://old.reddit.com")
            .replace("://reddit.com", "://old.reddit.com")
            .replace("://np.reddit.com", "://old.reddit.com")
            .replace("://m.reddit.com", "://old.reddit.com")
        )

    @staticmethod
    def _clean_ddg_url(href: str) -> str:
        href = (href or "").strip()
        if not href:
            return ""
        if href.startswith("//"):
            href = "https:" + href
        try:
            parsed = urlparse(href)
        except Exception:
            return ""
        if "uddg=" in (parsed.query or ""):
            values = parse_qs(parsed.query).get("uddg") or []
            if values:
                return unquote(values[0])
        if parsed.scheme not in {"http", "https"}:
            return ""
        return href

    @staticmethod
    def _norm_url(url: str) -> str:
        try:
            parsed = urlparse((url or "").strip())
        except Exception:
            return ""
        if parsed.scheme not in {"http", "https"}:
            return ""
        host = (parsed.netloc or "").lower().lstrip("www.")
        path = (parsed.path or "/").rstrip("/")
        return f"{host}{path}"

    # -- fetch / extract ----------------------------------------------
    async def _fetch_pages(self, urls: Sequence[str]) -> List[FetchedPage]:
        if not urls:
            return []
        semaphore = asyncio.Semaphore(4)

        async def fetch(url: str) -> Optional[FetchedPage]:
            async with semaphore:
                try:
                    return await asyncio.wait_for(
                        self._fetch_page(url),
                        timeout=self.settings.fetch_timeout + 14,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.debug("fetch failed for %s: %s", url, exc)
                    from .diagnostics import record

                    record("fetch", f"{url}: {exc}")
                    return None

        results = await asyncio.gather(*(fetch(url) for url in urls))
        return [page for page in results if page is not None and page.text]

    async def _fetch_page(self, url: str) -> Optional[FetchedPage]:
        if "reddit.com" in url:
            # Reddit blocks plain bot fetches; old.reddit serves clean HTML.
            url = self._reddit_readable_url(url)
        errors: List[str] = []
        for attempt, user_agent in enumerate(USER_AGENTS[:2]):
            try:
                return await self._fetch_direct(url, user_agent, mobile=attempt == 1)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"attempt{attempt}: {exc}")
        try:
            return await self._fetch_reader(url)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"reader: {exc}")
        from .diagnostics import record

        record("fetch.failed", f"{url} ({'; '.join(errors)[:180]})")
        return None

    async def _fetch_direct(
        self,
        url: str,
        user_agent: str,
        mobile: bool = False,
    ) -> Optional[FetchedPage]:
        headers = {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        }
        if not mobile:
            headers["sec-ch-ua"] = '"Chromium";v="131", "Not_A Brand";v="24"'
            headers["sec-ch-ua-mobile"] = "?0"
            headers["sec-ch-ua-platform"] = '"Windows"'
        response = await self.client.get(
            url,
            headers=headers,
            timeout=self.settings.fetch_timeout,
            follow_redirects=True,
        )
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type and "text" not in content_type:
            return None
        if len(response.content) > 3_000_000:
            return None
        title, text = _extract_text(response.text)
        if len(text) < 200:
            return None
        return FetchedPage(url=url, title=title or url, text=text[: self.settings.max_chars_per_page])

    async def _fetch_reader(self, url: str) -> Optional[FetchedPage]:
        """Keyless reader fallback (r.jina.ai) for pages that block bots."""
        response = await self.client.get(
            f"https://r.jina.ai/{url}",
            headers={
                "User-Agent": random.choice(USER_AGENTS),
                "Accept": "text/plain",
            },
            timeout=self.settings.fetch_timeout + 10,
            follow_redirects=True,
        )
        response.raise_for_status()
        text = response.text or ""
        if len(text) < 200:
            return None
        lines = [collapse(line) for line in text.splitlines()]
        kept = [line for line in lines if len(line) >= 30]
        if not kept:
            return None
        from .diagnostics import record

        record("fetch.reader", url)
        return FetchedPage(url=url, title=url, text="\n".join(kept)[: self.settings.max_chars_per_page])

    def _build_context(
        self,
        pages: Sequence[FetchedPage],
        hits: Sequence[SearchHit] = (),
    ) -> tuple[str, List[str]]:
        blocks: List[str] = []
        highlights: List[str] = []
        used = 0
        fetched_urls = set()
        for index, page in enumerate(pages, start=1):
            header = f"--- SOURCE {index}: {page.title} ({page.url}) ---\n"
            body = page.text
            room = self.settings.max_context_chars - used - len(header)
            if room <= 200:
                break
            block = header + body[:room]
            blocks.append(block)
            used += len(block)
            fetched_urls.add(self._norm_url(page.url))
            highlights.extend(_score_lines(body, limit=10))

        # When a site blocks scraping, its search snippet still carries the
        # concrete fact, so the answer is never left without sources.
        snippet_lines: List[str] = []
        for hit in hits:
            if used >= self.settings.max_context_chars - 200:
                break
            if self._norm_url(hit.url) in fetched_urls or not hit.snippet:
                continue
            line = f"--- SNIPPET: {hit.title} ({hit.url}) ---\n{hit.snippet}"
            room = self.settings.max_context_chars - used
            snippet_lines.append(line[:room])
            used += len(line[:room])
            highlights.extend(_score_lines(hit.snippet, limit=3))
        if snippet_lines:
            blocks.append("\n\n".join(snippet_lines))
        return "\n\n".join(blocks), _dedupe(highlights)[:40]

    @staticmethod
    def _build_sources(pages: Sequence[FetchedPage], hits: Sequence[SearchHit]) -> List[dict]:
        sources: List[dict] = []
        seen: Set[str] = set()
        for page in pages:
            key = DeepSearch._norm_url(page.url)
            if not key or key in seen:
                continue
            seen.add(key)
            sources.append({"title": page.title[:200], "url": page.url})
        for hit in hits:
            if len(sources) >= 8:
                break
            key = DeepSearch._norm_url(hit.url)
            if not key or key in seen:
                continue
            seen.add(key)
            sources.append({"title": hit.title[:200], "url": hit.url})
        return sources


def quick_search_sync(query: str, max_results: int = 5) -> List[dict]:
    """Blocking keyless search used by the ADK agent's follow-up tool."""
    from .config import get_settings

    searcher = DeepSearch(get_settings(), None)  # type: ignore[arg-type]
    hits = searcher._search_sync(query, max_results)
    return [{"title": hit.title, "url": hit.url, "snippet": hit.snippet} for hit in hits[:max_results]]


def _extract_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    title = collapse(soup.title.get_text(" ")) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "aside", "svg", "iframe"]):
        tag.decompose()
    root = soup.body or soup
    for selector in ("main", "article"):
        node = soup.select_one(selector)
        if node is not None and len(node.get_text(strip=True)) > 600:
            root = node
            break
    raw_text = root.get_text("\n")
    lines = [collapse(line) for line in raw_text.splitlines()]
    kept = [line for line in lines if len(line) >= 30]
    if not kept:
        kept = [line for line in lines if line]
    return title, "\n".join(kept)


def _score_lines(text: str, limit: int = 10) -> List[str]:
    scored: List[tuple[float, int, str]] = []
    for index, line in enumerate(text.splitlines()):
        score = _line_score(line)
        if score <= 0:
            continue
        scored.append((score, index, line))
    scored.sort(key=lambda item: (-item[0], item[1]))
    picked = sorted(scored[:limit], key=lambda item: item[1])
    return [line for _, _, line in picked]


def _line_score(line: str) -> float:
    line = collapse(line)
    if len(line) < 25 or len(line) > 420:
        return 0.0
    low = line.lower()
    score = 0.0
    if re.search(r"\d", line):
        score += 1.5
    if re.match(r"^(?:\d+[.)]|[-*•]|step\b|first\b|then\b|next\b|finally\b)", low):
        score += 2.0
    for hint in STEP_HINTS:
        if hint in low:
            score += 1.2
            break
    for hint in CONCRETE_HINTS:
        if hint in low:
            score += 1.0
            break
    if low.count(",") > 6:
        score -= 0.5
    if low.endswith(":"):
        score += 0.5
    return score


def _dedupe(items: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for item in items:
        key = item.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item.strip())
    return out
