"""MCP tool schemas and handlers for wiki documentation."""

import logging
import re
from typing import Any

from mcp.types import TextContent, Tool

from .cache import WikiCache
from .config import CACHE_MAX_AGE_SECONDS, WIKI_BASE_URL
from .wiki import WikiClient

logger = logging.getLogger("qb64pe-wiki-mcp")

TOOLS = [
    Tool(
        name="search_keyword",
        description=(
            "Look up a QB64-PE keyword by exact or approximate name. Returns the page "
            "syntax, description, and documentation text. Handles underscore-prefixed "
            "QB64-specific keywords automatically."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "keyword": {
                    "type": "string",
                    "description": (
                        "The QB64-PE keyword to look up, such as '_SNDRAW' or 'PRINT'. "
                        "A partial name such as 'SNDRAW' can also find '_SNDRAW'."
                    ),
                }
            },
            "required": ["keyword"],
        },
    ),
    Tool(
        name="list_keywords",
        description=(
            "List QB64-PE keyword names, optionally filtered by wiki category. "
            "Returns names only; use search_keyword to get documentation."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": (
                        "Optional category filter, for example 'Sound', 'Graphics', "
                        "or 'Memory'."
                    ),
                }
            },
            "required": [],
        },
    ),
    Tool(
        name="search_docs",
        description=(
            "Search QB64-PE documentation for a concept, technique, or code pattern. "
            "Returns matching page titles and snippets. Uses the live wiki and fresh "
            "local full-text results when available."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "A natural-language or keyword-based search query.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of results (default: 10, maximum: 30).",
                    "default": 10,
                },
            },
            "required": ["query"],
        },
    ),
]


async def _handle_search_keyword(
    wiki: WikiClient, cache: WikiCache, args: dict[str, Any]
) -> list[TextContent]:
    raw_keyword = args.get("keyword", "")
    keyword = raw_keyword.strip() if isinstance(raw_keyword, str) else ""
    if not keyword:
        return [TextContent(type="text", text="Error: 'keyword' parameter is required.")]

    matches = cache.fuzzy_match(keyword)
    if not matches:
        page = await wiki.fetch_page(keyword)
        if not page:
            page = await wiki.fetch_page(f"_{keyword}")
        if not page:
            search_results = await wiki.wiki_search(keyword, limit=5)
            if search_results:
                suggestions = "\n".join(
                    f"  - {result['title']}: {result['snippet']}"
                    for result in search_results
                )
                return [
                    TextContent(
                        type="text",
                        text=(
                            f"Keyword '{keyword}' not found. "
                            f"Did you mean one of these?\n\n{suggestions}"
                        ),
                    )
                ]
            return [
                TextContent(
                    type="text",
                    text=f"Keyword '{keyword}' not found in QB64-PE documentation.",
                )
            ]
        matches = [page["title"]]

    best_title = matches[0]
    page = cache.get_page(best_title) or await wiki.fetch_page(best_title)
    if not page:
        return [
            TextContent(
                type="text",
                text=f"Failed to retrieve page for '{best_title}'.",
            )
        ]

    parts = [f"# {page['title']}\n", f"**URL:** {page['url']}\n"]

    if page.get("syntax"):
        parts.append(f"## Syntax\n~~~qb64\n{page['syntax']}\n~~~\n")
    if page.get("description"):
        parts.append(f"## Description\n{page['description']}\n")

    content = page.get("content", "")
    max_content_length = 6000 if page.get("syntax") or page.get("description") else 4000
    if len(content) > max_content_length:
        content = content[:max_content_length] + "\n\n... (truncated, visit URL for full content)"
    heading = "Full Documentation" if page.get("syntax") or page.get("description") else "Content"
    parts.append(f"## {heading}\n{content}\n")

    if len(matches) > 1:
        parts.append(f"\n**See also:** {', '.join(matches[1:6])}")

    return [TextContent(type="text", text="\n".join(parts))]


async def _handle_list_keywords(
    wiki: WikiClient, cache: WikiCache, args: dict[str, Any]
) -> list[TextContent]:
    raw_category = args.get("category", "")
    category = raw_category.strip() if isinstance(raw_category, str) else ""

    if category:
        keywords = cache.list_by_category(category)
        if not keywords:
            try:
                keywords = await wiki.fetch_category_members(category)
            except Exception as error:
                logger.warning("Failed to fetch category %r: %s", category, error)

        if not keywords:
            available_categories = sorted(
                {
                    row["category"]
                    for row in cache.conn.execute(
                        "SELECT DISTINCT category FROM page_categories"
                    ).fetchall()
                }
            )
            categories_text = (
                ", ".join(available_categories[:20])
                if available_categories
                else "(none cached yet)"
            )
            return [
                TextContent(
                    type="text",
                    text=(
                        f"No keywords found in category '{category}'.\n\n"
                        f"Available categories: {categories_text}\n\n"
                        "Tip: Use search_keyword to fetch specific pages on demand."
                    ),
                )
            ]

        header = f"# QB64-PE Keywords — Category: {category}\n\n"
        header += f"**Count:** {len(keywords)}\n\n"
        return [
            TextContent(
                type="text",
                text=header + "\n".join(f"- {keyword}" for keyword in keywords),
            )
        ]

    keywords = cache.get_keyword_list()
    list_age = cache.keyword_list_age()
    if not keywords or (list_age is not None and list_age > CACHE_MAX_AGE_SECONDS):
        logger.info("Fetching keyword list from index page...")
        try:
            keywords = await wiki.fetch_keyword_index()
            cache.store_keyword_list(keywords)
            logger.info("Fetched and cached %d keywords", len(keywords))
        except Exception as error:
            logger.warning("Failed to fetch keyword index: %s", error)
            if not keywords:
                keywords = cache.list_all_keywords()

    header = f"# All QB64-PE Keywords\n\n**Total count:** {len(keywords)}\n\n"
    if not keywords:
        return [
            TextContent(
                type="text",
                text=header + "No keywords available. Check network connection.\n",
            )
        ]

    groups: dict[str, list[str]] = {}
    for keyword in keywords:
        first = keyword[0].upper() if keyword else "?"
        if first == "_" and len(keyword) > 1:
            first = f"_{keyword[1].upper()}"
        groups.setdefault(first, []).append(keyword)

    parts = [header]
    for letter in sorted(groups):
        parts.extend((f"## {letter}", ", ".join(groups[letter]), ""))

    parts.append(
        "\nThis list comes from the keyword index page. "
        "Use search_keyword for a page's full documentation."
    )
    return [TextContent(type="text", text="\n".join(parts))]


async def _handle_search_docs(
    wiki: WikiClient, cache: WikiCache, args: dict[str, Any]
) -> list[TextContent]:
    raw_query = args.get("query", "")
    query = raw_query.strip() if isinstance(raw_query, str) else ""
    if not query:
        return [TextContent(type="text", text="Error: 'query' parameter is required.")]

    try:
        limit = max(1, min(int(args.get("limit", 10)), 30))
    except (TypeError, ValueError):
        return [TextContent(type="text", text="Error: 'limit' must be an integer.")]

    results = []
    for result in cache.search_fts(query, limit=limit):
        results.append(
            {
                "title": result["title"],
                "snippet": result.get("snippet", ""),
                "url": f"{WIKI_BASE_URL}/{result['title'].replace(' ', '_')}",
            }
        )

    for result in await wiki.wiki_search(query, limit=limit):
        if result["title"].lower() not in {
            item["title"].lower() for item in results
        }:
            results.append(result)

    if not results:
        return [
            TextContent(
                type="text",
                text=f"No results found for '{query}'. Try different search terms or check spelling.",
            )
        ]

    parts = [f"# Search Results for: {query}\n"]
    parts.append(f"**Found:** {len(results)} result(s)\n")
    for index, result in enumerate(results[:limit], 1):
        parts.append(f"### {index}. {result['title']}")
        if result.get("snippet"):
            snippet = re.sub(r">>>|<<<", "**", result["snippet"])
            parts.append(f"   {snippet}")
        parts.append(f"   🔗 {result['url']}")
        parts.append("")

    parts.append(
        "\nUse search_keyword with a specific keyword name to get full documentation."
    )
    return [TextContent(type="text", text="\n".join(parts))]


async def dispatch_tool(
    wiki: WikiClient,
    cache: WikiCache,
    name: str,
    arguments: dict[str, Any],
) -> list[TextContent]:
    """Dispatch a validated MCP tool call to its handler."""
    if name == "search_keyword":
        return await _handle_search_keyword(wiki, cache, arguments)
    if name == "list_keywords":
        return await _handle_list_keywords(wiki, cache, arguments)
    if name == "search_docs":
        return await _handle_search_docs(wiki, cache, arguments)
    return [TextContent(type="text", text=f"Unknown tool: {name}")]

