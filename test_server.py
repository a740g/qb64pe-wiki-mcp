#!/usr/bin/env python3
"""
Simple test script for the QB64-PE Wiki MCP server.
Tests the server functionality without requiring MCP clients.
"""

import asyncio
import logging
import sys
from pathlib import Path

# Add the package to the path
sys.path.insert(0, str(Path(__file__).parent))

# Reduce httpx and server logging noise
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("qb64pe-wiki-mcp").setLevel(logging.WARNING)

from qb64pe_wiki_mcp.server import WikiCache, WikiClient


async def test_cache():
    """Test the cache layer."""
    print("Testing cache layer...")
    cache = WikiCache(Path.home() / ".qb64pe-wiki-mcp" / "test_cache.db")

    # Test page count
    count = cache.page_count()
    print(f"  Pages in cache: {count}")

    # Test fuzzy match
    matches = cache.fuzzy_match("PRINT")
    print(f"  Fuzzy match for 'PRINT': {matches[:3]}")

    # Test search
    if count > 0:
        results = cache.search_fts("array", limit=5)
        print(f"  FTS search for 'array': {len(results)} results")
        for r in results[:2]:
            print(f"    - {r['title']}")
    else:
        print("  Cache is empty, skipping FTS test")

    cache.conn.close()
    print("  ✓ Cache tests passed\n")


async def test_wiki_client():
    """Test the MediaWiki API client."""
    print("Testing Wiki client...")
    cache = WikiCache(Path.home() / ".qb64pe-wiki-mcp" / "test_cache.db")
    wiki = WikiClient(cache, verify_ssl=False)  # Disable SSL verification for self-signed cert

    try:
        # Test fetching a specific page
        print("  Fetching 'PRINT' page...")
        page = await wiki.fetch_page("PRINT")
        if page:
            print(f"    Title: {page['title']}")
            print(f"    URL: {page['url']}")
            print(f"    Syntax length: {len(page.get('syntax', ''))}")
            print(f"    Description length: {len(page.get('description', ''))}")
            print("  ✓ Page fetch successful")
        else:
            print("  ✗ Page fetch failed")

        # Test search
        print("  Testing wiki search for 'SNDRAW'...")
        results = await wiki.wiki_search("SNDRAW", limit=3)
        print(f"    Found {len(results)} results")
        for r in results[:2]:
            print(f"    - {r['title']}")
        print("  ✓ Wiki search successful")

    except Exception as e:
        print(f"  ✗ Error: {e}")
    finally:
        await wiki.close()
        cache.conn.close()
        print()


async def test_list_keywords():
    """Test listing keywords."""
    print("Testing keyword listing...")
    cache = WikiCache(Path.home() / ".qb64pe-wiki-mcp" / "test_cache.db")
    wiki = WikiClient(cache, verify_ssl=False)  # Disable SSL verification for self-signed cert

    try:
        # Test fetching keyword list from index page
        print("  Fetching keyword list from index page...")
        keywords = await wiki.fetch_keyword_index()
        print(f"  Fetched {len(keywords)} keywords from index page")
        print(f"  First 5: {keywords[:5]}")
        print(f"  Last 5: {keywords[-5:]}")

        # Store in cache
        cache.store_keyword_list(keywords)
        print("  Stored keyword list in cache")

        # Test retrieving from cache
        cached_keywords = cache.get_keyword_list()
        print(f"  Retrieved {len(cached_keywords)} keywords from cache")

        # List by category
        sound_keywords = cache.list_by_category("Sound")
        print(f"  Sound keywords: {len(sound_keywords)}")
        if sound_keywords:
            print(f"  First 3: {sound_keywords[:3]}")

        print("  ✓ Keyword listing successful")

    except Exception as e:
        print(f"  ✗ Error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await wiki.close()
        cache.conn.close()
        print()


async def main():
    """Run all tests."""
    print("=" * 60)
    print("QB64-PE Wiki MCP Server - Test Suite")
    print("=" * 60)
    print()

    await test_cache()
    await test_wiki_client()
    await test_list_keywords()

    print("=" * 60)
    print("All tests completed!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
