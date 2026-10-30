# QB64-PE Documentation MCP Server

A lightweight, **zero-Node.js** MCP server that gives AI coding agents access to the
[QB64 Phoenix Edition Wiki](https://qb64phoenix.com/qb64wiki/index.php/Main_Page).

## Features

- **3 focused tools** for keyword lookup, listing, and documentation search
- **Python + stdio transport** — no Node.js or npm required
- **SQLite cache with FTS5** for fresh local page search
- **MediaWiki API** for live search and fetch-on-demand page retrieval

## Tools

| Tool | Purpose | Example Input |
| ------ | --------- | --------------- |
| `search_keyword` | Look up a specific keyword | `{"keyword": "_SNDRAW"}` |
| `list_keywords` | List all keywords or by category | `{"category": "Sound"}` |
| `search_docs` | Search documentation by concept | `{"query": "dynamic array TYPE"}` |

## Installation

```bash
# Clone or download this directory
cd qb64pe-wiki-mcp

# Create a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate   # Linux/Mac
# .venv\Scripts\activate  # Windows

# Install the package and its console command
pip install -e .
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

## Usage standalone

After installation, run the server directly over stdio:

```bash
qb64pe-wiki-mcp
```

You can also run it through Python:

```bash
python -m qb64pe_wiki_mcp
```

## Tests

Run the network-free unit tests with the standard library:

```bash
python -m unittest discover -v
```

## Cache

The server stores pages in `~/.qb64pe-wiki-mcp/wiki_cache.db` (SQLite with FTS5).
A cached page is reused for 24 hours. When a tool fetches a page after that window,
the server refreshes it from the wiki. Expired pages are omitted from local full-text
results; `search_docs` also queries the live wiki. The alphabetical keyword list has
its own 24-hour refresh interval.

Set `QB64PE_WIKI_MCP_CACHE_DIR` to change the cache directory. HTTPX verifies the
wiki's TLS certificate using the system certificate store.

## Requirements

- Python 3.11+
- `mcp` — Model Context Protocol SDK
- `httpx` — async HTTP client
- `beautifulsoup4` — HTML parsing
