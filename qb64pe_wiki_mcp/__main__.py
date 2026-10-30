"""
Entry point for running the QB64-PE MCP server directly.
Usage: python -m qb64pe_wiki_mcp
"""

from .server import main
import asyncio

if __name__ == "__main__":
    asyncio.run(main())
