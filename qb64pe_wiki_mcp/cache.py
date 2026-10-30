"""SQLite cache and full-text index for wiki pages."""

import sqlite3
import time
from pathlib import Path

from .config import CACHE_MAX_AGE_SECONDS


class WikiCache:
    """SQLite cache for wiki pages, categories, and keyword names."""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self) -> None:
        self.conn.executescript(
            """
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
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def get_page(self, title: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM pages WHERE title = ? COLLATE NOCASE", (title,)
        ).fetchone()
        if row and time.time() - row["fetched_at"] < CACHE_MAX_AGE_SECONDS:
            return dict(row)
        return None

    def store_page(
        self,
        title: str,
        content: str,
        syntax: str,
        description: str,
        url: str,
    ) -> None:
        # UPSERT fires the FTS update trigger, keeping the external-content index in sync.
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO pages (title, content, syntax, description, url, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(title) DO UPDATE SET
                    content = excluded.content,
                    syntax = excluded.syntax,
                    description = excluded.description,
                    url = excluded.url,
                    fetched_at = excluded.fetched_at
                """,
                (title, content, syntax, description, url, time.time()),
            )

    def store_category(self, title: str, category: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO page_categories (title, category) VALUES (?, ?)",
                (title, category),
            )

    def list_all_keywords(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT title FROM pages ORDER BY title COLLATE NOCASE"
        ).fetchall()
        return [row["title"] for row in rows]

    def list_by_category(self, category: str) -> list[str]:
        rows = self.conn.execute(
            """
            SELECT DISTINCT title FROM page_categories
            WHERE category LIKE ?
            ORDER BY title COLLATE NOCASE
            """,
            (f"%{category}%",),
        ).fetchall()
        return [row["title"] for row in rows]

    def search_fts(self, query: str, limit: int = 20) -> list[dict]:
        """Search fresh cached pages, falling back to LIKE for invalid FTS syntax."""
        cutoff = time.time() - CACHE_MAX_AGE_SECONDS
        try:
            rows = self.conn.execute(
                """
                SELECT pages_fts.title,
                       snippet(pages_fts, 1, '>>>', '<<<', '...', 40) AS snippet,
                       pages_fts.rank AS rank
                FROM pages_fts
                JOIN pages ON pages.rowid = pages_fts.rowid
                WHERE pages_fts MATCH ? AND pages.fetched_at > ?
                ORDER BY pages_fts.rank
                LIMIT ?
                """,
                (query, cutoff, limit),
            ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.OperationalError:
            rows = self.conn.execute(
                """
                SELECT title, SUBSTR(content, 1, 200) AS snippet, 0 AS rank
                FROM pages
                WHERE fetched_at > ?
                  AND (content LIKE ? OR title LIKE ?)
                ORDER BY title COLLATE NOCASE
                LIMIT ?
                """,
                (cutoff, f"%{query}%", f"%{query}%", limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def fuzzy_match(self, keyword: str, limit: int = 10) -> list[str]:
        """Find exact or partial title matches among cached pages."""
        row = self.conn.execute(
            "SELECT title FROM pages WHERE title = ? COLLATE NOCASE", (keyword,)
        ).fetchone()
        if row:
            return [row["title"]]

        row = self.conn.execute(
            "SELECT title FROM pages WHERE title = ? COLLATE NOCASE", (f"_{keyword}",)
        ).fetchone()
        if row:
            return [row["title"]]

        rows = self.conn.execute(
            """
            SELECT title FROM pages
            WHERE title LIKE ? COLLATE NOCASE
            ORDER BY LENGTH(title)
            LIMIT ?
            """,
            (f"%{keyword}%", limit),
        ).fetchall()
        return [row["title"] for row in rows]

    def page_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS cnt FROM pages").fetchone()
        return row["cnt"] if row else 0

    def store_keyword_list(self, keywords: list[str]) -> None:
        """Replace the cached keyword list from the wiki's alphabetical index."""
        now = time.time()
        with self.conn:
            self.conn.execute("DELETE FROM keyword_list")
            self.conn.executemany(
                "INSERT INTO keyword_list (title, fetched_at) VALUES (?, ?)",
                ((keyword, now) for keyword in keywords),
            )

    def get_keyword_list(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT title FROM keyword_list ORDER BY title COLLATE NOCASE"
        ).fetchall()
        return [row["title"] for row in rows]

    def keyword_list_age(self) -> float | None:
        row = self.conn.execute(
            "SELECT MIN(fetched_at) AS oldest FROM keyword_list"
        ).fetchone()
        if row and row["oldest"]:
            return time.time() - row["oldest"]
        return None

