"""Shared configuration for the QB64-PE wiki MCP server."""

import os
from pathlib import Path

WIKI_API_URL = "https://qb64phoenix.com/qb64wiki/api.php"
WIKI_BASE_URL = "https://qb64phoenix.com/qb64wiki/index.php"
CACHE_DIR = Path(
    os.environ.get(
        "QB64PE_WIKI_MCP_CACHE_DIR",
        Path.home() / ".qb64pe-wiki-mcp",
    )
)
CACHE_DB = CACHE_DIR / "wiki_cache.db"
CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
HTTP_TIMEOUT = 30.0
USER_AGENT = "QB64PE-Wiki-MCP-Server/1.0 (Python; MCP; +https://qb64phoenix.com)"
