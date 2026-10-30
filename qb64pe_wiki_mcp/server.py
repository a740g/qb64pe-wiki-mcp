#!/usr/bin/env python3
"""MCP server entry points and dependency wiring."""

import asyncio
import logging

from mcp.server import Server
from mcp.server.stdio import stdio_server

from .cache import WikiCache
from .config import CACHE_DB, CACHE_DIR
from .tools import TOOLS, dispatch_tool
from .wiki import WikiClient

logger = logging.getLogger("qb64pe-wiki-mcp")


def create_server(cache: WikiCache, wiki: WikiClient) -> Server:
    """Create an MCP server wired to the cache and wiki client."""
    app = Server("qb64pe-docs")

    async def handle_list_tools(ctx, params):
        return {"tools": TOOLS}

    async def handle_call_tool(ctx, params):
        arguments = params.arguments or {}
        content = await dispatch_tool(wiki, cache, params.name, arguments)
        return {"content": content}

    app.add_request_handler("tools/list", None, handle_list_tools)
    app.add_request_handler("tools/call", None, handle_call_tool)
    return app


async def main() -> None:
    """Run the QB64-PE documentation MCP server over stdio."""
    logging.basicConfig(level=logging.INFO)
    logger.info("Starting QB64-PE Documentation MCP Server...")
    logger.info("Cache directory: %s", CACHE_DIR)

    cache = WikiCache(CACHE_DB)
    wiki = WikiClient(cache)
    app = create_server(cache, wiki)

    logger.info(
        "Cache has %d pages. Pages are fetched on demand.",
        cache.page_count(),
    )

    try:
        async with stdio_server() as (read_stream, write_stream):
            await app.run(
                read_stream,
                write_stream,
                app.create_initialization_options(),
            )
    finally:
        try:
            await wiki.close()
        finally:
            cache.close()


def run() -> None:
    """Synchronous entry point used by the installed console script."""
    asyncio.run(main())


if __name__ == "__main__":
    run()

