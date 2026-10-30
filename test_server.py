"""Network-free tests for the QB64-PE wiki MCP server."""

import tempfile
import unittest
from pathlib import Path

import httpx
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
)

from qb64pe_wiki_mcp.cache import WikiCache
from qb64pe_wiki_mcp.server import create_server
from qb64pe_wiki_mcp.tools import TOOLS
from qb64pe_wiki_mcp.wiki import WikiClient


class WikiCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache = WikiCache(Path(self.temp_dir.name) / "wiki_cache.db")

    def tearDown(self):
        self.cache.close()
        self.temp_dir.cleanup()

    def test_store_and_retrieve_page_case_insensitively(self):
        self.cache.store_page(
            "PRINT",
            "Displays output",
            "PRINT expression",
            "Writes text to the screen.",
            "https://example.invalid/PRINT",
        )

        page = self.cache.get_page("print")
        self.assertIsNotNone(page)
        self.assertEqual(page["syntax"], "PRINT expression")

    def test_updating_a_page_replaces_its_fts_content(self):
        self.cache.store_page("PRINT", "numeric array", "", "", "https://example.invalid/PRINT")
        self.cache.store_page("PRINT", "string vector", "", "", "https://example.invalid/PRINT")

        self.assertEqual(self.cache.search_fts("numeric"), [])
        self.assertEqual(
            [result["title"] for result in self.cache.search_fts("vector")],
            ["PRINT"],
        )

    def test_stale_pages_are_excluded_from_local_search(self):
        self.cache.store_page("PRINT", "numeric array", "", "", "https://example.invalid/PRINT")
        with self.cache.conn:
            self.cache.conn.execute("UPDATE pages SET fetched_at = 0 WHERE title = 'PRINT'")

        self.assertIsNone(self.cache.get_page("PRINT"))
        self.assertEqual(self.cache.search_fts("numeric"), [])


class WikiClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache = WikiCache(Path(self.temp_dir.name) / "wiki_cache.db")

        def responder(request: httpx.Request) -> httpx.Response:
            action = request.url.params.get("action")
            if action == "query" and request.url.params.get("list") == "search":
                return httpx.Response(
                    200,
                    json={
                        "query": {
                            "search": [
                                {
                                    "title": "PRINT",
                                    "snippet": "Displays <b>text</b> output",
                                }
                            ]
                        }
                    },
                )

            if request.url.params.get("page") == "Keyword_Reference_-_Alphabetical":
                return httpx.Response(
                    200,
                    json={
                        "parse": {
                            "text": {
                                "*": (
                                    '<a href="/qb64wiki/index.php/_PRINT">_PRINT</a>'
                                    '<a href="/qb64wiki/index.php/Category:Keywords">'
                                    "Category:Keywords</a>"
                                )
                            }
                        }
                    },
                )

            return httpx.Response(
                200,
                json={
                    "parse": {
                        "title": "PRINT",
                        "text": {
                            "*": (
                                "<h2>Syntax</h2><pre>PRINT expression</pre>"
                                "<h2>Description</h2><p>Displays text output.</p>"
                            )
                        },
                        "categories": [{"*": "Keywords"}],
                    }
                },
            )

        self.wiki = WikiClient(
            self.cache,
            transport=httpx.MockTransport(responder),
        )

    async def asyncTearDown(self):
        await self.wiki.close()
        self.cache.close()
        self.temp_dir.cleanup()

    async def test_fetch_page_parses_and_caches_wiki_response(self):
        page = await self.wiki.fetch_page("PRINT")

        self.assertIsNotNone(page)
        self.assertEqual(page["title"], "PRINT")
        self.assertIn("PRINT expression", page["syntax"])
        self.assertIn("Displays text output", page["description"])
        self.assertEqual(self.cache.list_by_category("Keywords"), ["PRINT"])

        cached_page = await self.wiki.fetch_page("PRINT")
        self.assertEqual(cached_page["content"], page["content"])

    async def test_wiki_search_strips_html_from_snippets(self):
        results = await self.wiki.wiki_search("print", limit=3)

        self.assertEqual(results[0]["title"], "PRINT")
        self.assertEqual(results[0]["snippet"], "Displays text output")

    async def test_keyword_index_filters_category_pages(self):
        keywords = await self.wiki.fetch_keyword_index()

        self.assertEqual(keywords, ["_PRINT"])


class ToolSurfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache = WikiCache(Path(self.temp_dir.name) / "wiki_cache.db")
        self.wiki = WikiClient(
            self.cache,
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={})
            ),
        )

    async def asyncTearDown(self):
        await self.wiki.close()
        self.cache.close()
        self.temp_dir.cleanup()

    def test_server_exposes_the_three_core_tools(self):
        self.assertEqual(
            {tool.name for tool in TOOLS},
            {"search_keyword", "list_keywords", "search_docs"},
        )

    async def test_mcp_handlers_use_sdk_parameter_and_result_types(self):
        app = create_server(self.cache, self.wiki)

        list_entry = app.get_request_handler("tools/list")
        self.assertIsNotNone(list_entry)
        self.assertIs(list_entry.params_type, PaginatedRequestParams)
        list_result = await list_entry.handler(None, PaginatedRequestParams())
        self.assertIsInstance(list_result, ListToolsResult)
        self.assertEqual(len(list_result.tools), 3)

        call_entry = app.get_request_handler("tools/call")
        self.assertIsNotNone(call_entry)
        self.assertIs(call_entry.params_type, CallToolRequestParams)
        call_result = await call_entry.handler(
            None,
            CallToolRequestParams(name="unknown", arguments={}),
        )
        self.assertIsInstance(call_result, CallToolResult)


if __name__ == "__main__":
    unittest.main()

