#!/usr/bin/env python3
"""
QB64-PE Documentation MCP Server
A lightweight MCP server providing QB64 Phoenix Edition keyword documentation
to AI coding agents via the Model Context Protocol.

Requires: pip install mcp httpx beautifulsoup4

Tools:
  - search_keyword  : Look up a specific QB64-PE keyword by exact or fuzzy name
  - list_keywords   : List all keywords, optionally filtered by category
  - search_docs     : Full-text search across all QB64-PE wiki documentation

Uses the MediaWiki API at https://qb64phoenix.com/qb64wiki/api.php
with a local SQLite cache for fast repeated lookups.
"""

import asyncio
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

# =====================================================================================================================
# Configuration
# =====================================================================================================================

WIKI_API_URL = "https://qb64phoenix.com/qb64wiki/api.php"
WIKI_BASE_URL = "https://qb64phoenix.com/qb64wiki/index.php"
CACHE_DIR = Path(os.environ.get("QB64PE_WIKI_MCP_CACHE_DIR", Path.home() / ".qb64pe-wiki-mcp"))
CACHE_DB = CACHE_DIR / "wiki_cache.db"
CACHE_MAX_AGE_SECONDS = 86400  # 24 hours before a page is considered stale
HTTP_TIMEOUT = 30.0
REQUEST_DELAY = 0.5  # Delay between requests to avoid rate limiting
USER_AGENT = "QB64PE-Wiki-MCP-Server/1.0 (Python; MCP; +https://qb64phoenix.com)"

# Categories to index (matches the wiki's organization)
KEYWORD_CATEGORIES = [
    "Keywords",
    "QB64_specific",
    "QBasic_specific",
    "OpenGL",
    "Sound",
    "Graphics",
    "File_I/O",
    "Keyboard_Input",
    "Mathematical_Functions",
    "String_Functions",
    "Memory",
    "Metacommands",
    "Data_Types",
]

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("qb64pe-wiki-mcp")

# =====================================================================================================================
# SQLite Cache Layer
# =====================================================================================================================


class WikiCache:
    """Simple SQLite cache for wiki pages with full-text search."""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS pages (
                title       TEXT PRIMARY KEY,
                content     TEXT NOT NULL,
                syntax      TEXT DEFAULT '',
                description TEXT DEFAULT '',
                url         TEXT DEFAULT '',
                fetched_at  REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS page_categories (
                title    TEXT NOT NULL,
                category TEXT NOT NULL,
                PRIMARY KEY (title, category)
            );

            CREATE TABLE IF NOT EXISTS keyword_index (
                title TEXT PRIMARY KEY,
                indexed_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS keyword_list (
                title TEXT PRIMARY KEY,
                fetched_at REAL NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
                title, content, syntax, description,
                content='pages',
                content_rowid='rowid'
            );

            CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
                INSERT INTO pages_fts(rowid, title, content, syntax, description)
                VALUES (new.rowid, new.title, new.content, new.syntax, new.description);
            END;

            CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
                INSERT INTO pages_fts(pages_fts, rowid, title, content, syntax, description)
                VALUES ('delete', old.rowid, old.title, old.content, old.syntax, old.description);
            END;

            CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
                INSERT INTO pages_fts(pages_fts, rowid, title, content, syntax, description)
                VALUES ('delete', old.rowid, old.title, old.content, old.syntax, old.description);
                INSERT INTO pages_fts(rowid, title, content, syntax, description)
                VALUES (new.rowid, new.title, new.content, new.syntax, new.description);
            END;
        """)
        self.conn.commit()

    def get_page(self, title: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM pages WHERE title = ? COLLATE NOCASE", (title,)
        ).fetchone()
        if row and (time.time() - row["fetched_at"]) < CACHE_MAX_AGE_SECONDS:
            return dict(row)
        return None

    def store_page(self, title: str, content: str, syntax: str, description: str, url: str):
        self.conn.execute(
            """INSERT OR REPLACE INTO pages (title, content, syntax, description, url, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (title, content, syntax, description, url, time.time()),
        )
        self.conn.commit()

    def store_category(self, title: str, category: str):
        self.conn.execute(
            "INSERT OR IGNORE INTO page_categories (title, category) VALUES (?, ?)",
            (title, category),
        )
        self.conn.commit()

    def list_all_keywords(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT title FROM pages ORDER BY title COLLATE NOCASE"
        ).fetchall()
        return [r["title"] for r in rows]

    def list_by_category(self, category: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT title FROM page_categories WHERE category LIKE ? ORDER BY title COLLATE NOCASE",
            (f"%{category}%",),
        ).fetchall()
        return [r["title"] for r in rows]

    def search_fts(self, query: str, limit: int = 20) -> list[dict]:
        # FTS5 search with snippet extraction
        try:
            rows = self.conn.execute(
                """SELECT title, snippet(pages_fts, 1, '>>>', '<<<', '...', 40) AS snippet,
                          rank
                   FROM pages_fts
                   WHERE pages_fts MATCH ?
                   ORDER BY rank
                   LIMIT ?""",
                (query, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            # Fallback to LIKE search if FTS query syntax is invalid
            rows = self.conn.execute(
                """SELECT title, SUBSTR(content, 1, 200) AS snippet, 0 AS rank
                   FROM pages
                   WHERE content LIKE ? OR title LIKE ?
                   ORDER BY title COLLATE NOCASE
                   LIMIT ?""",
                (f"%{query}%", f"%{query}%", limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def fuzzy_match(self, keyword: str, limit: int = 10) -> list[str]:
        """Find keywords that partially match the input."""
        # Try exact first
        row = self.conn.execute(
            "SELECT title FROM pages WHERE title = ? COLLATE NOCASE", (keyword,)
        ).fetchone()
        if row:
            return [row["title"]]

        # Try with underscore prefix (QB64-PE specific keywords)
        row = self.conn.execute(
            "SELECT title FROM pages WHERE title = ? COLLATE NOCASE", (f"_{keyword}",)
        ).fetchone()
        if row:
            return [row["title"]]

        # Try LIKE match
        rows = self.conn.execute(
            """SELECT title FROM pages
               WHERE title LIKE ? COLLATE NOCASE
               ORDER BY LENGTH(title)
               LIMIT ?""",
            (f"%{keyword}%", limit),
        ).fetchall()
        return [r["title"] for r in rows]

    def get_index_age(self) -> float | None:
        row = self.conn.execute(
            "SELECT MIN(indexed_at) as oldest FROM keyword_index"
        ).fetchone()
        if row and row["oldest"]:
            return time.time() - row["oldest"]
        return None

    def mark_indexed(self, title: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO keyword_index (title, indexed_at) VALUES (?, ?)",
            (title, time.time()),
        )
        self.conn.commit()

    def page_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) as cnt FROM pages").fetchone()
        return row["cnt"] if row else 0

    def store_keyword_list(self, keywords: list[str]):
        """Store the keyword list from the index page."""
        self.conn.execute("DELETE FROM keyword_list")
        for kw in keywords:
            self.conn.execute(
                "INSERT INTO keyword_list (title, fetched_at) VALUES (?, ?)",
                (kw, time.time())
            )
        self.conn.commit()

    def get_keyword_list(self) -> list[str]:
        """Get the cached keyword list from the index page."""
        rows = self.conn.execute(
            "SELECT title FROM keyword_list ORDER BY title COLLATE NOCASE"
        ).fetchall()
        return [r["title"] for r in rows]

    def keyword_list_age(self) -> float | None:
        """Get the age of the cached keyword list."""
        row = self.conn.execute(
            "SELECT MIN(fetched_at) as oldest FROM keyword_list"
        ).fetchone()
        if row and row["oldest"]:
            return time.time() - row["oldest"]
        return None


# =====================================================================================================================
# MediaWiki API Client
# =====================================================================================================================


class WikiClient:
    """Fetches pages from the QB64-PE MediaWiki instance."""

    def __init__(self, cache: WikiCache, verify_ssl: bool = False):
        self.cache = cache
        self.client = httpx.AsyncClient(
            timeout=HTTP_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            verify=verify_ssl,
        )

    async def close(self):
        await self.client.aclose()

    async def _api_get(self, params: dict) -> dict:
        params["format"] = "json"
        resp = await self.client.get(WIKI_API_URL, params=params)
        resp.raise_for_status()
        return resp.json()

    async def fetch_all_page_titles(self) -> list[str]:
        """Get all page titles from the wiki using allpages enumeration."""
        titles = []
        apcontinue = None

        while True:
            params: dict[str, Any] = {
                "action": "query",
                "list": "allpages",
                "aplimit": "500",
                "apnamespace": "0",
            }
            if apcontinue:
                params["apcontinue"] = apcontinue

            data = await self._api_get(params)
            pages = data.get("query", {}).get("allpages", [])
            for p in pages:
                title = p.get("title", "")
                # Filter out non-keyword pages (talk pages, user pages, etc.)
                if title and not any(
                    title.startswith(prefix)
                    for prefix in ["Talk:", "User:", "Template:", "Category:", "File:", "Help:", "MediaWiki:"]
                ):
                    titles.append(title)

            if "continue" in data and "apcontinue" in data["continue"]:
                apcontinue = data["continue"]["apcontinue"]
            else:
                break

        return titles

    async def fetch_category_members(self, category: str) -> list[str]:
        """Get all pages in a category."""
        titles = []
        cmcontinue = None

        while True:
            params: dict[str, Any] = {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": f"Category:{category}",
                "cmlimit": "500",
                "cmtype": "page",
            }
            if cmcontinue:
                params["cmcontinue"] = cmcontinue

            data = await self._api_get(params)
            members = data.get("query", {}).get("categorymembers", [])
            for m in members:
                titles.append(m.get("title", ""))
                self.cache.store_category(m.get("title", ""), category)

            if "continue" in data and "cmcontinue" in data["continue"]:
                cmcontinue = data["continue"]["cmcontinue"]
            else:
                break

        return titles

    def _parse_page_html(self, html: str) -> tuple[str, str, str]:
        """Extract clean text, syntax block, and description from parsed HTML."""
        soup = BeautifulSoup(html, "html.parser")

        # Remove edit links, table of contents, navigation
        for tag in soup.find_all(["div", "span", "table"], class_=lambda c: c and any(
            x in (c if isinstance(c, str) else " ".join(c))
            for x in ["mw-editsection", "toc", "navbox", "mw-headline-anchor"]
        )):
            tag.decompose()

        # Extract syntax section
        syntax = ""
        description = ""
        current_section = ""

        for element in soup.children if isinstance(soup, Tag) else [soup]:
            pass  # handled below

        # Walk through all elements looking for section headers
        all_elements = list(soup.descendants) if soup else []
        section_content: dict[str, list[str]] = {}
        current_heading = "_intro"

        for el in soup.find_all(True):
            if el.name in ("h1", "h2", "h3", "h4"):
                heading_text = el.get_text(strip=True)
                current_heading = heading_text.lower()
                section_content.setdefault(current_heading, [])
            elif el.name in ("p", "pre", "code", "li", "dd", "dt"):
                text = el.get_text(separator=" ", strip=True)
                if text:
                    section_content.setdefault(current_heading, []).append(text)

        # Extract syntax
        for key in section_content:
            if "syntax" in key:
                syntax = "\n".join(section_content[key])
                break

        # Extract description
        for key in section_content:
            if "description" in key:
                description = "\n".join(section_content[key])
                break

        # Full content as clean text
        full_text = soup.get_text(separator="\n", strip=True)

        # Clean up excessive whitespace
        full_text = re.sub(r"\n{3,}", "\n\n", full_text)

        return full_text, syntax, description

    async def fetch_page(self, title: str) -> dict | None:
        """Fetch a single page, using cache if available."""
        # Check cache first
        cached = self.cache.get_page(title)
        if cached:
            return cached

        try:
            data = await self._api_get({
                "action": "parse",
                "page": title,
                "prop": "text|categories",
                "disabletoc": "true",
            })
        except (httpx.HTTPError, httpx.TimeoutException) as e:
            logger.warning(f"Failed to fetch page '{title}': {e}")
            return None

        parse_data = data.get("parse")
        if not parse_data:
            return None

        html = parse_data.get("text", {}).get("*", "")
        if not html:
            return None

        content, syntax, description = self._parse_page_html(html)
        url = f"{WIKI_BASE_URL}/{title.replace(' ', '_')}"

        # Store categories
        for cat in parse_data.get("categories", []):
            cat_title = cat.get("*", "")
            if cat_title:
                self.cache.store_category(title, cat_title)

        # Cache the page
        self.cache.store_page(title, content, syntax, description, url)
        self.cache.mark_indexed(title)

        return {
            "title": title,
            "content": content,
            "syntax": syntax,
            "description": description,
            "url": url,
        }

    async def wiki_search(self, query: str, limit: int = 20) -> list[dict]:
        """Use MediaWiki's built-in search API."""
        try:
            data = await self._api_get({
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": str(limit),
                "srprop": "snippet|titlesnippet|sectionsnippet",
            })
        except (httpx.HTTPError, httpx.TimeoutException) as e:
            logger.warning(f"Wiki search failed: {e}")
            return []

        results = []
        for item in data.get("query", {}).get("search", []):
            title = item.get("title", "")
            snippet = BeautifulSoup(
                item.get("snippet", ""), "html.parser"
            ).get_text(strip=True)
            results.append({
                "title": title,
                "snippet": snippet,
                "url": f"{WIKI_BASE_URL}/{title.replace(' ', '_')}",
            })

        return results

    async def fetch_keyword_index(self) -> list[str]:
        """Fetch the keyword index page and extract all keyword names."""
        try:
            data = await self._api_get({
                "action": "parse",
                "page": "Keyword_Reference_-_Alphabetical",
                "prop": "text",
                "disabletoc": "true",
            })
        except (httpx.HTTPError, httpx.TimeoutException) as e:
            logger.warning(f"Failed to fetch keyword index: {e}")
            return []

        parse_data = data.get("parse")
        if not parse_data:
            return []

        html = parse_data.get("text", {}).get("*", "")
        if not html:
            return []

        soup = BeautifulSoup(html, "html.parser")
        keywords = set()

        # Find all links in the page
        for link in soup.find_all("a", href=True):
            href = link.get("href", "")
            # Extract page title from href
            # Format: /qb64wiki/index.php/Keyword_Name
            if "/index.php/" in href:
                title = href.split("/index.php/")[-1]
                # Remove URL fragment (#anchor)
                title = title.split("#")[0]
                # URL decode
                from urllib.parse import unquote
                title = unquote(title)
                # Filter out special pages
                if title and not any(
                    title.startswith(prefix)
                    for prefix in ["Main_Page", "Category:", "File:", "Help:", "Template:", "Special:", "User:", "Talk:"]
                ):
                    keywords.add(title)

        return sorted(keywords)

    async def ensure_index(self, force: bool = False):
        """Build or refresh the keyword index from the wiki.

        Note: This is optional - the server is fetch-on-demand by default.
        Use this to pre-warm the cache if desired.
        """
        index_age = self.cache.get_index_age()
        page_count = self.cache.page_count()

        # Skip if index is fresh enough and has content
        if not force and index_age is not None and index_age < CACHE_MAX_AGE_SECONDS and page_count > 50:
            logger.info(f"Index is fresh ({page_count} pages, {index_age:.0f}s old). Skipping rebuild.")
            return

        logger.info("Building keyword index from QB64-PE wiki...")

        # Fetch all page titles
        all_titles = await self.fetch_all_page_titles()
        logger.info(f"Found {len(all_titles)} pages in wiki")

        # Also fetch category memberships
        for cat in KEYWORD_CATEGORIES:
            try:
                members = await self.fetch_category_members(cat)
                logger.info(f"  Category '{cat}': {len(members)} pages")
            except Exception as e:
                logger.warning(f"  Failed to fetch category '{cat}': {e}")

        # Fetch pages in batches (don't hammer the server)
        fetched = 0
        for title in all_titles:
            if self.cache.get_page(title):
                fetched += 1
                continue
            try:
                await self.fetch_page(title)
                fetched += 1
                if fetched % 50 == 0:
                    logger.info(f"  Fetched {fetched}/{len(all_titles)} pages...")
                # Be polite to the server
                await asyncio.sleep(REQUEST_DELAY)
            except Exception as e:
                logger.warning(f"  Failed to fetch '{title}': {e}")

        logger.info(f"Index complete: {fetched} pages cached")


# =====================================================================================================================
# Tool Handlers
# =====================================================================================================================

# Global instances (initialized in main)
_cache: WikiCache | None = None
_wiki: WikiClient | None = None


def get_cache() -> WikiCache:
    global _cache
    if _cache is None:
        _cache = WikiCache(CACHE_DB)
    return _cache


def get_wiki() -> WikiClient:
    global _wiki
    if _wiki is None:
        _wiki = WikiClient(get_cache(), verify_ssl=False)
    return _wiki


# Tool definitions
TOOLS = [
    Tool(
        name="search_keyword",
        description=(
            "Look up a specific QB64-PE keyword by name. Returns the keyword's syntax, "
            "description, usage examples, and related keywords. Use this when you know "
            "the exact or approximate keyword name (e.g., '_SNDRAW', 'DIM', 'PRINT', "
            "'_DYNAMIC', 'TYPE'). Handles underscore-prefixed QB64-specific keywords "
            "automatically."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "keyword": {
                    "type": "string",
                    "description": (
                        "The QB64-PE keyword to look up. Can be exact (e.g., '_SNDRAW') "
                        "or partial (e.g., 'SNDRAW' will also find '_SNDRAW'). "
                        "Case-insensitive."
                    ),
                }
            },
            "required": ["keyword"],
        },
    ),
    Tool(
        name="list_keywords",
        description=(
            "List all QB64-PE keywords, optionally filtered by category. "
            "Categories include: Keywords, Sound, Graphics, File_I/O, "
            "Keyboard_Input, Mathematical_Functions, String_Functions, Memory, "
            "Metacommands, Data_Types, QB64_specific, QBasic_specific, OpenGL. "
            "Returns keyword names only (use search_keyword to get details)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": (
                        "Optional category filter. If omitted, returns all keywords. "
                        "Examples: 'Sound', 'Graphics', 'Memory', 'QB64_specific'"
                    ),
                }
            },
            "required": [],
        },
    ),
    Tool(
        name="search_docs",
        description=(
            "Full-text search across all QB64-PE documentation. Use this when you "
            "don't know the exact keyword name, or when searching for a concept, "
            "technique, or code pattern. Returns matching pages with relevant snippets. "
            "Examples: 'dynamic array in TYPE', 'play sound file', 'binary file access'."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query. Can be natural language or keyword-based.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default: 10, max: 30).",
                    "default": 10,
                },
            },
            "required": ["query"],
        },
    ),
]


async def _handle_search_keyword(wiki: WikiClient, cache: WikiCache, args: dict) -> list[TextContent]:
    keyword = args.get("keyword", "").strip()
    if not keyword:
        return [TextContent(type="text", text="Error: 'keyword' parameter is required.")]

    # Try fuzzy matching in cache first
    matches = cache.fuzzy_match(keyword)

    if not matches:
        # Try fetching directly from wiki
        page = await wiki.fetch_page(keyword)
        if not page:
            # Try with underscore prefix
            page = await wiki.fetch_page(f"_{keyword}")
        if not page:
            # Fall back to wiki search
            search_results = await wiki.wiki_search(keyword, limit=5)
            if search_results:
                suggestions = "\n".join(
                    f"  - {r['title']}: {r['snippet']}" for r in search_results
                )
                return [TextContent(
                    type="text",
                    text=f"Keyword '{keyword}' not found. Did you mean one of these?\n\n{suggestions}",
                )]
            return [TextContent(type="text", text=f"Keyword '{keyword}' not found in QB64-PE documentation.")]
        matches = [page["title"]]

    # Fetch the best match
    best_title = matches[0]
    page = cache.get_page(best_title)
    if not page:
        page = await wiki.fetch_page(best_title)

    if not page:
        return [TextContent(type="text", text=f"Failed to retrieve page for '{best_title}'.")]

    # Format the response
    parts = [f"# {page['title']}\n"]
    parts.append(f"**URL:** {page['url']}\n")

    if page.get("syntax"):
        parts.append(f"## Syntax\n```\n{page['syntax']}\n```\n")

    if page.get("description"):
        parts.append(f"## Description\n{page['description']}\n")

    # Include full content if syntax/description were empty
    if not page.get("syntax") and not page.get("description"):
        content = page.get("content", "")
        # Truncate very long pages
        if len(content) > 4000:
            content = content[:4000] + "\n\n... (truncated, visit URL for full content)"
        parts.append(f"## Content\n{content}\n")
    else:
        # Still include the rest of the content
        content = page.get("content", "")
        if len(content) > 6000:
            content = content[:6000] + "\n\n... (truncated, visit URL for full content)"
        parts.append(f"## Full Documentation\n{content}\n")

    # Show other matches if any
    if len(matches) > 1:
        others = ", ".join(matches[1:6])
        parts.append(f"\n**See also:** {others}")

    return [TextContent(type="text", text="\n".join(parts))]


async def _handle_list_keywords(wiki: WikiClient, cache: WikiCache, args: dict) -> list[TextContent]:
    category = args.get("category", "").strip()

    if category:
        keywords = cache.list_by_category(category)
        if not keywords:
            # Try fetching the category from wiki (on-demand)
            try:
                members = await wiki.fetch_category_members(category)
                keywords = members
            except Exception:
                pass

        if not keywords:
            available_cats = sorted(set(
                r["category"]
                for r in cache.conn.execute(
                    "SELECT DISTINCT category FROM page_categories"
                ).fetchall()
            ))
            cats_str = ", ".join(available_cats[:20]) if available_cats else "(none cached yet)"
            return [TextContent(
                type="text",
                text=f"No keywords found in category '{category}'.\n\nAvailable categories: {cats_str}\n\nTip: Use search_keyword to fetch specific pages on-demand.",
            )]

        header = f"# QB64-PE Keywords — Category: {category}\n\n"
        header += f"**Count:** {len(keywords)}\n\n"
        keyword_list = "\n".join(f"- {kw}" for kw in keywords)
        return [TextContent(type="text", text=header + keyword_list)]
    else:
        # Try to get keyword list from cache first
        keywords = cache.get_keyword_list()

        # If cache is empty or stale, fetch from index page (lightweight)
        list_age = cache.keyword_list_age()
        if not keywords or (list_age and list_age > CACHE_MAX_AGE_SECONDS):
            logger.info("Fetching keyword list from index page...")
            try:
                keywords = await wiki.fetch_keyword_index()
                cache.store_keyword_list(keywords)
                logger.info(f"Fetched and cached {len(keywords)} keywords from index page")
            except Exception as e:
                logger.warning(f"Failed to fetch keyword index: {e}")
                # Fall back to cached pages if index fetch fails
                if not keywords:
                    keywords = cache.list_all_keywords()

        header = f"# All QB64-PE Keywords\n\n"
        header += f"**Total count:** {len(keywords)}\n\n"

        if not keywords:
            header += "No keywords available. Check network connection.\n\n"
            return [TextContent(type="text", text=header)]

        # Group alphabetically
        groups: dict[str, list[str]] = {}
        for kw in keywords:
            first = kw[0].upper() if kw else "?"
            if first == "_" and len(kw) > 1:
                first = f"_{kw[1].upper()}"
            groups.setdefault(first, []).append(kw)

        parts = [header]
        for letter in sorted(groups.keys()):
            parts.append(f"## {letter}")
            parts.append(", ".join(groups[letter]))
            parts.append("")

        parts.append("\n*Note: This list is from the keyword index page. Use search_keyword to fetch full documentation for specific keywords.*")

        return [TextContent(type="text", text="\n".join(parts))]


async def _handle_search_docs(wiki: WikiClient, cache: WikiCache, args: dict) -> list[TextContent]:
    query = args.get("query", "").strip()
    limit = min(args.get("limit", 10), 30)

    if not query:
        return [TextContent(type="text", text="Error: 'query' parameter is required.")]

    results = []

    # Search local cache first (FTS5)
    if cache.page_count() > 10:
        local_results = cache.search_fts(query, limit=limit)
        for r in local_results:
            results.append({
                "title": r["title"],
                "snippet": r.get("snippet", ""),
                "url": f"{WIKI_BASE_URL}/{r['title'].replace(' ', '_')}",
                "source": "cache",
            })

    # Also search the wiki API for potentially uncached results
    wiki_results = await wiki.wiki_search(query, limit=limit)
    seen_titles = {r["title"].lower() for r in results}
    for r in wiki_results:
        if r["title"].lower() not in seen_titles:
            r["source"] = "wiki"
            results.append(r)
            seen_titles.add(r["title"].lower())

    if not results:
        return [TextContent(
            type="text",
            text=f"No results found for '{query}'. Try different search terms or check spelling.",
        )]

    # Format results
    parts = [f"# Search Results for: {query}\n"]
    parts.append(f"**Found:** {len(results)} result(s)\n")

    for i, r in enumerate(results[:limit], 1):
        parts.append(f"### {i}. {r['title']}")
        if r.get("snippet"):
            # Clean up snippet
            snippet = re.sub(r">>>|<<<", "**", r["snippet"])
            parts.append(f"   {snippet}")
        parts.append(f"   🔗 {r['url']}")
        parts.append("")

    parts.append("\n*Use `search_keyword` with a specific keyword name to get full documentation.*")

    return [TextContent(type="text", text="\n".join(parts))]


# =====================================================================================================================
# MCP Server Setup
# =====================================================================================================================

# Create the server instance
app = Server("qb64pe-docs")


async def handle_list_tools(ctx, params):
    """Handle list_tools request."""
    return {"tools": TOOLS}


async def handle_call_tool(ctx, params):
    """Handle call_tool request."""
    wiki = get_wiki()
    cache = get_cache()

    name = params.name
    arguments = params.arguments or {}

    if name == "search_keyword":
        result = await _handle_search_keyword(wiki, cache, arguments)
    elif name == "list_keywords":
        result = await _handle_list_keywords(wiki, cache, arguments)
    elif name == "search_docs":
        result = await _handle_search_docs(wiki, cache, arguments)
    else:
        result = [TextContent(type="text", text=f"Unknown tool: {name}")]

    return {"content": result}


# =====================================================================================================================
# Entry Point
# =====================================================================================================================


async def main():
    """Run the QB64-PE MCP server over stdio."""
    logger.info("Starting QB64-PE Documentation MCP Server...")
    logger.info(f"Cache directory: {CACHE_DIR}")

    # Initialize cache and wiki client
    cache = get_cache()
    wiki = get_wiki()

    # Server is fully fetch-on-demand - no pre-indexing
    # Pages are fetched as needed via search_keyword
    logger.info(f"Cache has {cache.page_count()} pages. Server is fetch-on-demand.")

    # Register handlers
    app.add_request_handler("tools/list", None, handle_list_tools)
    app.add_request_handler("tools/call", None, handle_call_tool)

    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())

    await wiki.close()


if __name__ == "__main__":
    asyncio.run(main())
