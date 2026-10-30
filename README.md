# QB64-PE Documentation MCP Server

A lightweight, **zero-Node.js** MCP server that gives AI coding agents access to the
[QB64 Phoenix Edition Wiki](https://qb64phoenix.com/qb64wiki/index.php/Main_Page).

## Features

- **3 tools only** — simple, focused, no bloat
- **Python + stdio transport** — no Node.js, no npm
- **SQLite cache with FTS5** — fast local full-text search
- **MediaWiki API** — live data from the official QB64-PE wiki
- **Auto-indexing** — builds and refreshes keyword index automatically

## Tools

| Tool | Purpose | Example Input |
| ------ | --------- | --------------- |
| `search_keyword` | Look up a specific keyword | `{"keyword": "_SNDRAW"}` |
| `list_keywords` | List all keywords or by category | `{"category": "Sound"}` |
| `search_docs` | Full-text search across all docs | `{"query": "dynamic array TYPE"}` |

## Installation

```bash
# Clone or download this directory
cd qb64pe-wiki-mcp

# Create a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate   # Linux/Mac
# .venv\\Scripts\\activate  # Windows

# Install in editable mode (recommended for development)
pip install -e .

# Or install dependencies directly
pip install mcp httpx beautifulsoup4
```

## Usage with Claude Desktop

Add to `~/.config/claude/claude_desktop_config.json` (Linux)
or `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS):

```json
{
    "mcpServers": {
        "qb64pe-docs": {
            "command": "/path/to/qb64pe-wiki-mcp/.venv/bin/python",
            "args": ["-m", "qb64pe_wiki_mcp"],
            "cwd": "/path/to/qb64pe-wiki-mcp"
        }
    }
}
```

## Usage with Cursor IDE

Add to `.cursor/mcp.json` in your project:

```json
{
    "mcpServers": {
        "qb64pe-docs": {
            "command": "python",
            "args": ["-m", "qb64pe_wiki_mcp"],
            "cwd": "/path/to/qb64pe-wiki-mcp"
        }
    }
}
```

## Usage Standalone (for testing)

```bash
# Run the server directly (communicates over stdio)
python -m qb64pe_wiki_mcp

# Or test with the MCP inspector
npx @modelcontextprotocol/inspector python -m qb64pe_wiki_mcp
```

## Cache

Pages are cached in `~/.qb64pe-wiki-mcp/wiki_cache.db` (SQLite with FTS5).
The cache refreshes automatically after 24 hours.

Set `QB64PE_WIKI_MCP_CACHE_DIR` environment variable to change the cache location.

## Requirements

- Python 3.11+
- `mcp` — Model Context Protocol SDK
- `httpx` — async HTTP client
- `beautifulsoup4` — HTML parsing

## License

MIT
