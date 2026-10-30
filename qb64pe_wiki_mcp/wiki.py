"""MediaWiki API client and HTML parser."""

import logging
import re
from typing import Any
from urllib.parse import quote, unquote

import httpx
from bs4 import BeautifulSoup

from .cache import WikiCache
from .config import HTTP_TIMEOUT, USER_AGENT, WIKI_API_URL, WIKI_BASE_URL

logger = logging.getLogger("qb64pe-wiki-mcp")


class WikiClient:
    """Fetch pages and search results from the QB64-PE MediaWiki instance."""

    def __init__(
        self,
        cache: WikiCache,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.cache = cache
        self.client = httpx.AsyncClient(
            timeout=HTTP_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            verify=True,
            transport=transport,
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _api_get(self, params: dict[str, Any]) -> dict:
        request_params = {**params, "format": "json"}
        response = await self.client.get(WIKI_API_URL, params=request_params)
        response.raise_for_status()
        return response.json()

    async def fetch_category_members(self, category: str) -> list[str]:
        """Fetch all pages in a MediaWiki category and cache their membership."""
        titles: list[str] = []
        continuation = None

        while True:
            params: dict[str, Any] = {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": f"Category:{category}",
                "cmlimit": "500",
                "cmtype": "page",
            }
            if continuation:
                params["cmcontinue"] = continuation

            data = await self._api_get(params)
            members = data.get("query", {}).get("categorymembers", [])
            for member in members:
                title = member.get("title", "")
                if title:
                    titles.append(title)
                    self.cache.store_category(title, category)

            continuation_data = data.get("continue", {})
            continuation = continuation_data.get("cmcontinue")
            if not continuation:
                break

        return titles

    def _parse_page_html(self, html: str) -> tuple[str, str, str]:
        """Extract clean page text, syntax, and description from HTML."""
        soup = BeautifulSoup(html, "html.parser")

        def is_navigation_class(classes: str | list[str] | None) -> bool:
            class_names = classes if isinstance(classes, list) else (classes or "").split()
            return any(
                item in class_names
                for item in ("mw-editsection", "toc", "navbox", "mw-headline-anchor")
            )

        for tag in soup.find_all(
            ["div", "span", "table"], class_=is_navigation_class
        ):
            tag.decompose()

        section_content: dict[str, list[str]] = {}
        current_heading = "_intro"

        for element in soup.find_all(True):
            if element.name in ("h1", "h2", "h3", "h4"):
                current_heading = element.get_text(strip=True).lower()
                section_content.setdefault(current_heading, [])
            elif element.name in ("p", "pre", "code", "li", "dd", "dt"):
                text = element.get_text(separator=" ", strip=True)
                if text:
                    section_content.setdefault(current_heading, []).append(text)

        syntax = ""
        description = ""
        for heading, content in section_content.items():
            if not syntax and "syntax" in heading:
                syntax = "\n".join(content)
            if not description and "description" in heading:
                description = "\n".join(content)

        full_text = soup.get_text(separator="\n", strip=True)
        full_text = re.sub(r"\n{3,}", "\n\n", full_text)
        return full_text, syntax, description

    async def fetch_page(self, title: str) -> dict | None:
        """Fetch one page, reusing a fresh cached copy when available."""
        cached = self.cache.get_page(title)
        if cached:
            return cached

        try:
            data = await self._api_get(
                {
                    "action": "parse",
                    "page": title,
                    "prop": "text|categories",
                    "disabletoc": "true",
                }
            )
        except httpx.HTTPError as error:
            logger.warning("Failed to fetch page %r: %s", title, error)
            return None

        parse_data = data.get("parse")
        if not parse_data:
            return None

        html = parse_data.get("text", {}).get("*", "")
        if not html:
            return None

        page_title = parse_data.get("title", title)
        content, syntax, description = self._parse_page_html(html)
        page_url = f"{WIKI_BASE_URL}/{quote(page_title.replace(' ', '_'), safe='/:_()')}"

        for category in parse_data.get("categories", []):
            category_title = category.get("*", "")
            if category_title:
                self.cache.store_category(page_title, category_title)

        self.cache.store_page(page_title, content, syntax, description, page_url)
        return {
            "title": page_title,
            "content": content,
            "syntax": syntax,
            "description": description,
            "url": page_url,
        }

    async def wiki_search(self, query: str, limit: int = 20) -> list[dict]:
        """Search the wiki and return titles, snippets, and URLs."""
        try:
            data = await self._api_get(
                {
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "srlimit": str(limit),
                    "srprop": "snippet|titlesnippet|sectionsnippet",
                }
            )
        except httpx.HTTPError as error:
            logger.warning("Wiki search failed: %s", error)
            return []

        results = []
        for item in data.get("query", {}).get("search", []):
            title = item.get("title", "")
            snippet = BeautifulSoup(item.get("snippet", ""), "html.parser").get_text(
                separator=" ", strip=True
            )
            page_url = f"{WIKI_BASE_URL}/{quote(title.replace(' ', '_'), safe='/:_()')}"
            results.append({"title": title, "snippet": snippet, "url": page_url})
        return results

    async def fetch_keyword_index(self) -> list[str]:
        """Fetch keyword names from the wiki's alphabetical reference page."""
        try:
            data = await self._api_get(
                {
                    "action": "parse",
                    "page": "Keyword_Reference_-_Alphabetical",
                    "prop": "text",
                    "disabletoc": "true",
                }
            )
        except httpx.HTTPError as error:
            logger.warning("Failed to fetch keyword index: %s", error)
            return []

        parse_data = data.get("parse")
        if not parse_data:
            return []

        html = parse_data.get("text", {}).get("*", "")
        if not html:
            return []

        soup = BeautifulSoup(html, "html.parser")
        keywords = set()

        for link in soup.find_all("a", href=True):
            href = link.get("href", "")
            if "/index.php/" not in href:
                continue

            title = unquote(href.split("/index.php/")[-1].split("#", 1)[0])
            if title and not any(
                title.startswith(prefix)
                for prefix in (
                    "Main_Page",
                    "Category:",
                    "File:",
                    "Help:",
                    "Template:",
                    "Special:",
                    "User:",
                    "Talk:",
                )
            ):
                keywords.add(title)

        return sorted(keywords)

