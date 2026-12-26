from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS series (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    artist TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'pt-BR',
    reading_direction TEXT NOT NULL DEFAULT 'rtl',
    tags_json TEXT NOT NULL DEFAULT '[]',
    anilist_id INTEGER,
    cover_path TEXT,
    source_info TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL,
    number TEXT NOT NULL,
    volume TEXT,
    title TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT 'local',
    folder_path TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    volume TEXT,
    format TEXT NOT NULL,
    preset_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    original_size INTEGER NOT NULL DEFAULT 0,
    kosync_hash TEXT NOT NULL DEFAULT '',
    page_count INTEGER NOT NULL DEFAULT 0,
    chapter_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS opds_feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    username TEXT NOT NULL DEFAULT '',
    password TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_presets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reading_progress (
    series_id INTEGER NOT NULL,
    chapter_id INTEGER NOT NULL,
    page_index INTEGER NOT NULL DEFAULT 0,
    total_pages INTEGER NOT NULL DEFAULT 1,
    percent REAL NOT NULL DEFAULT 0.0,
    mode TEXT NOT NULL DEFAULT 'rtl',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (series_id, chapter_id),
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS kosync_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kosync_progress (
    username TEXT NOT NULL,
    document TEXT NOT NULL,
    progress TEXT NOT NULL,
    percentage REAL NOT NULL DEFAULT 0.0,
    device TEXT NOT NULL DEFAULT '',
    device_id TEXT NOT NULL DEFAULT '',
    timestamp INTEGER NOT NULL,
    PRIMARY KEY (username, document),
    FOREIGN KEY (username) REFERENCES kosync_users(username) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS imported_hashes (
    fingerprint TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    series_id INTEGER,
    chapter_id INTEGER,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS export_targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS series_watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id INTEGER NOT NULL,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    work_id TEXT NOT NULL,
    work_title TEXT NOT NULL DEFAULT '',
    last_checked_at TEXT,
    latest_remote_chapter TEXT NOT NULL DEFAULT '',
    new_chapters_count INTEGER NOT NULL DEFAULT 0,
    new_chapters_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE(series_id, source_type, source_id, work_id),
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plugin_settings (
    plugin_id TEXT PRIMARY KEY,
    settings_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plugin_repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS libraries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    default_direction TEXT NOT NULL DEFAULT 'rtl',
    root_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL DEFAULT '#f97316',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS series_categories (
    series_id INTEGER NOT NULL,
    category_id INTEGER NOT NULL,
    PRIMARY KEY (series_id, category_id),
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reading_lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reading_list_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reading_list_id INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    series_id INTEGER NOT NULL,
    chapter_id INTEGER,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (reading_list_id) REFERENCES reading_lists(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL DEFAULT '#f97316',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_reading_progress (
    profile_id INTEGER NOT NULL DEFAULT 1,
    series_id INTEGER NOT NULL,
    chapter_id INTEGER NOT NULL,
    page_index INTEGER NOT NULL DEFAULT 0,
    total_pages INTEGER NOT NULL DEFAULT 1,
    percent REAL NOT NULL DEFAULT 0.0,
    mode TEXT NOT NULL DEFAULT 'rtl',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, series_id, chapter_id),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reading_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER NOT NULL DEFAULT 1,
    series_id INTEGER NOT NULL,
    chapter_id INTEGER NOT NULL,
    read_date TEXT NOT NULL,
    pages_read INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    UNIQUE(profile_id, chapter_id, read_date),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS volume_covers (
    series_id INTEGER NOT NULL,
    volume TEXT NOT NULL,
    cover_path TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (series_id, volume),
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS profile_favorites (
    profile_id INTEGER NOT NULL DEFAULT 1,
    series_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, series_id),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER NOT NULL DEFAULT 1,
    series_id INTEGER NOT NULL,
    chapter_id INTEGER NOT NULL,
    page_index INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chapters_series ON chapters(series_id);
CREATE INDEX IF NOT EXISTS idx_exports_series ON exports(series_id);
"""


def _chapter_sort_key(row: dict[str, Any]) -> tuple[float, str, int]:
    num_str = str(row.get("number") or "").strip()
    try:
        return (float(num_str), num_str, int(row["id"]))
    except ValueError:
        return (float("inf"), num_str.lower(), int(row["id"]))


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        now = _utc_now()
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Lightweight migrations for existing DBs
            exp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(exports)").fetchall()}
            if "original_size" not in exp_cols:
                conn.execute("ALTER TABLE exports ADD COLUMN original_size INTEGER NOT NULL DEFAULT 0")
            if "kosync_hash" not in exp_cols:
                conn.execute("ALTER TABLE exports ADD COLUMN kosync_hash TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_exports_kosync ON exports(kosync_hash)")

            ser_cols = {r["name"] for r in conn.execute("PRAGMA table_info(series)").fetchall()}
            if "library_id" not in ser_cols:
                conn.execute("ALTER TABLE series ADD COLUMN library_id INTEGER NOT NULL DEFAULT 1")
            if "status" not in ser_cols:
                conn.execute("ALTER TABLE series ADD COLUMN status TEXT NOT NULL DEFAULT 'unknown'")
            if "chapters_per_volume" not in ser_cols:
                conn.execute("ALTER TABLE series ADD COLUMN chapters_per_volume INTEGER NOT NULL DEFAULT 8")
            if "expected_volumes" not in ser_cols:
                conn.execute("ALTER TABLE series ADD COLUMN expected_volumes INTEGER")
            if "expected_chapters" not in ser_cols:
                conn.execute("ALTER TABLE series ADD COLUMN expected_chapters INTEGER")

            # Ensure default Library (id=1) & default Profile (id=1)
            conn.execute(
                """
                INSERT OR IGNORE INTO libraries (id, name, description, default_direction, root_path, created_at)
                VALUES (1, 'Biblioteca Principal', 'Biblioteca padrão de mangás e quadrinhos.', 'rtl', '', ?)
                """,
                (now,),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO profiles (id, name, color, created_at)
                VALUES (1, 'Principal', '#f97316', ?)
                """,
                (now,),
            )
            # Migrate legacy reading_progress rows into profile_reading_progress (profile 1)
            conn.execute(
                """
                INSERT OR IGNORE INTO profile_reading_progress
                    (profile_id, series_id, chapter_id, page_index, total_pages, percent, mode, updated_at)
                SELECT 1, series_id, chapter_id, page_index, total_pages, percent, mode, updated_at
                FROM reading_progress
                """
            )

    # ---- Series ----

    def create_series(
        self,
        title: str,
        author: str = "",
        artist: str = "",
        description: str = "",
        language: str = "pt-BR",
        reading_direction: str = "rtl",
        tags: list[str] | None = None,
        anilist_id: int | None = None,
        cover_path: str | None = None,
        source_info: str = "",
        status: str = "unknown",
        library_id: int = 1,
    ) -> dict[str, Any]:
        now = _utc_now()
        tags_json = json.dumps(tags or [], ensure_ascii=False)
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO series (
                    title, author, artist, description, language,
                    reading_direction, tags_json, anilist_id, cover_path,
                    source_info, status, library_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title.strip(),
                    author.strip(),
                    artist.strip(),
                    description.strip(),
                    language.strip() or "pt-BR",
                    reading_direction,
                    tags_json,
                    anilist_id,
                    cover_path,
                    source_info,
                    status or "unknown",
                    library_id or 1,
                    now,
                    now,
                ),
            )
            series_id = int(cur.lastrowid)
        return self.get_series(series_id)  # type: ignore[return-value]

    def find_series_by_title(self, title: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id FROM series WHERE lower(title) = lower(?) LIMIT 1",
                (title.strip(),),
            ).fetchone()
        if not row:
            return None
        return self.get_series(int(row["id"]))

    def list_series(
        self,
        query: str | None = None,
        library_id: int | None = None,
        category_id: int | None = None,
        tag: str | None = None,
        language: str | None = None,
        status: str | None = None,
        read_status: str | None = None,
        favorite_only: bool = False,
        sort: str = "updated_desc",
        profile_id: int = 1,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT
                s.*,
                (SELECT COUNT(*) FROM chapters c WHERE c.series_id = s.id) AS chapter_count,
                (SELECT COUNT(*) FROM exports e WHERE e.series_id = s.id) AS export_count,
                (SELECT COALESCE(SUM(c.page_count), 0) FROM chapters c WHERE c.series_id = s.id) AS total_pages,
                (SELECT COUNT(*) FROM profile_reading_progress rp WHERE rp.series_id = s.id AND rp.profile_id = ? AND rp.percent >= 99.0) AS read_chapters_count,
                (SELECT COUNT(*) FROM profile_reading_progress rp WHERE rp.series_id = s.id AND rp.profile_id = ? AND rp.percent > 0.0) AS started_chapters_count,
                EXISTS(SELECT 1 FROM profile_favorites pf WHERE pf.series_id = s.id AND pf.profile_id = ?) AS is_favorite
            FROM series s
        """
        params: list[Any] = [profile_id, profile_id, profile_id]
        clauses: list[str] = []

        if query and query.strip():
            q = f"%{query.strip()}%"
            clauses.append("(s.title LIKE ? OR s.author LIKE ? OR s.tags_json LIKE ?)")
            params.extend([q, q, q])
        if library_id is not None:
            clauses.append("s.library_id = ?")
            params.append(library_id)
        if category_id is not None:
            clauses.append("EXISTS (SELECT 1 FROM series_categories sc WHERE sc.series_id = s.id AND sc.category_id = ?)")
            params.append(category_id)
        if tag and tag.strip():
            clauses.append("s.tags_json LIKE ?")
            params.append(f"%{tag.strip()}%")
        if language and language.strip():
            clauses.append("lower(s.language) = lower(?)")
            params.append(language.strip())
        if status and status.strip():
            clauses.append("lower(s.status) = lower(?)")
            params.append(status.strip())
        if favorite_only:
            clauses.append("EXISTS (SELECT 1 FROM profile_favorites pf WHERE pf.series_id = s.id AND pf.profile_id = ?)")
            params.append(profile_id)

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        order_map = {
            "updated_desc": "s.updated_at DESC, s.id DESC",
            "title_asc": "lower(s.title) ASC, s.id ASC",
            "title_desc": "lower(s.title) DESC, s.id DESC",
            "chapters_desc": "chapter_count DESC, lower(s.title) ASC",
            "created_desc": "s.created_at DESC, s.id DESC",
        }
        sql += " ORDER BY " + order_map.get(sort, order_map["updated_desc"])

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            cat_rows = conn.execute("SELECT series_id, category_id FROM series_categories").fetchall()

        cat_map: dict[int, list[int]] = {}
        for cr in cat_rows:
            cat_map.setdefault(int(cr["series_id"]), []).append(int(cr["category_id"]))

        items: list[dict[str, Any]] = []
        for r in rows:
            hydrated = self._hydrate_series(dict(r), cat_map.get(int(r["id"]), []))
            if read_status and read_status != "all" and hydrated["read_status"] != read_status:
                continue
            items.append(hydrated)
        return items

    def get_series(self, series_id: int, profile_id: int = 1) -> dict[str, Any] | None:
        sql = """
            SELECT
                s.*,
                (SELECT COUNT(*) FROM chapters c WHERE c.series_id = s.id) AS chapter_count,
                (SELECT COUNT(*) FROM exports e WHERE e.series_id = s.id) AS export_count,
                (SELECT COALESCE(SUM(c.page_count), 0) FROM chapters c WHERE c.series_id = s.id) AS total_pages,
                (SELECT COUNT(*) FROM profile_reading_progress rp WHERE rp.series_id = s.id AND rp.profile_id = ? AND rp.percent >= 99.0) AS read_chapters_count,
                (SELECT COUNT(*) FROM profile_reading_progress rp WHERE rp.series_id = s.id AND rp.profile_id = ? AND rp.percent > 0.0) AS started_chapters_count,
                EXISTS(SELECT 1 FROM profile_favorites pf WHERE pf.series_id = s.id AND pf.profile_id = ?) AS is_favorite
            FROM series s
            WHERE s.id = ?
        """
        with self.connect() as conn:
            row = conn.execute(sql, (profile_id, profile_id, profile_id, series_id)).fetchone()
            if not row:
                return None
            cat_rows = conn.execute(
                "SELECT category_id FROM series_categories WHERE series_id = ?",
                (series_id,),
            ).fetchall()
        cats = [int(c["category_id"]) for c in cat_rows]
        return self._hydrate_series(dict(row), cats)

    def update_series(self, series_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "author",
            "artist",
            "description",
            "language",
            "reading_direction",
            "status",
            "library_id",
            "tags",
            "anilist_id",
            "cover_path",
            "source_info",
            "chapters_per_volume",
            "expected_volumes",
            "expected_chapters",
        }
        updates: list[str] = []
        params: list[Any] = []
        for k, v in fields.items():
            if k not in allowed or v is None:
                continue
            if k == "tags":
                updates.append("tags_json = ?")
                params.append(json.dumps(v, ensure_ascii=False))
            else:
                updates.append(f"{k} = ?")
                params.append(v)
        if not updates:
            return self.get_series(series_id)
        updates.append("updated_at = ?")
        params.append(_utc_now())
        params.append(series_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE series SET {', '.join(updates)} WHERE id = ?", params)
        return self.get_series(series_id)

    def delete_series(self, series_id: int) -> bool:
        with self.connect() as conn:
            conn.execute("DELETE FROM imported_hashes WHERE series_id = ?", (series_id,))
            cur = conn.execute("DELETE FROM series WHERE id = ?", (series_id,))
            return cur.rowcount > 0

    def _hydrate_series(self, row: dict[str, Any], categories: list[int] | None = None) -> dict[str, Any]:
        try:
            row["tags"] = json.loads(row.pop("tags_json", "[]"))
        except json.JSONDecodeError:
            row["tags"] = []
        cover = row.get("cover_path")
        row["has_cover"] = bool(cover and Path(cover).exists())
        row["categories"] = categories or []
        row["library_id"] = int(row.get("library_id") or 1)
        row["status"] = str(row.get("status") or "unknown")
        row["is_favorite"] = bool(row.get("is_favorite", False))
        row["chapters_per_volume"] = int(row.get("chapters_per_volume") or 8)
        row["expected_volumes"] = int(row["expected_volumes"]) if row.get("expected_volumes") is not None else None
        row["expected_chapters"] = int(row["expected_chapters"]) if row.get("expected_chapters") is not None else None

        ch_cnt = int(row.get("chapter_count") or 0)
        read_cnt = int(row.get("read_chapters_count") or 0)
        started_cnt = int(row.pop("started_chapters_count", 0) or 0)
        row["read_chapters_count"] = read_cnt
        if ch_cnt > 0 and read_cnt >= ch_cnt:
            row["read_status"] = "completed"
        elif started_cnt > 0 or read_cnt > 0:
            row["read_status"] = "reading"
        else:
            row["read_status"] = "unread"
        return row

    # ---- Chapters ----

    def create_chapter(
        self,
        series_id: int,
        number: str,
        folder_path: str,
        page_count: int,
        size_bytes: int,
        title: str = "",
        volume: str | None = None,
        source_name: str = "local",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO chapters (
                    series_id, number, volume, title, source_name,
                    folder_path, page_count, size_bytes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    series_id,
                    str(number).strip(),
                    volume.strip() if volume else None,
                    title.strip(),
                    source_name.strip() or "local",
                    folder_path,
                    page_count,
                    size_bytes,
                    now,
                ),
            )
            chap_id = int(cur.lastrowid)
            conn.execute("UPDATE series SET updated_at = ? WHERE id = ?", (now, series_id))
        return self.get_chapter(chap_id)  # type: ignore[return-value]

    def list_chapters(self, series_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM chapters WHERE series_id = ?",
                (series_id,),
            ).fetchall()
        items = [dict(r) for r in rows]
        items.sort(key=_chapter_sort_key)
        return items

    def get_chapter(self, chapter_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
        return dict(row) if row else None

    def get_chapters_by_ids(self, chapter_ids: list[int]) -> list[dict[str, Any]]:
        if not chapter_ids:
            return []
        placeholders = ",".join("?" for _ in chapter_ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM chapters WHERE id IN ({placeholders})",
                chapter_ids,
            ).fetchall()
        by_id = {int(r["id"]): dict(r) for r in rows}
        return [by_id[cid] for cid in chapter_ids if cid in by_id]

    def delete_chapter(self, chapter_id: int) -> dict[str, Any] | None:
        chap = self.get_chapter(chapter_id)
        if not chap:
            return None
        with self.connect() as conn:
            conn.execute("DELETE FROM imported_hashes WHERE chapter_id = ?", (chapter_id,))
            conn.execute("DELETE FROM chapters WHERE id = ?", (chapter_id,))
        return chap

    def update_chapter_stats(self, chapter_id: int, page_count: int, size_bytes: int) -> dict[str, Any] | None:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                "UPDATE chapters SET page_count = ?, size_bytes = ? WHERE id = ?",
                (page_count, size_bytes, chapter_id),
            )
            chap = conn.execute("SELECT series_id FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
            if chap:
                conn.execute("UPDATE series SET updated_at = ? WHERE id = ?", (now, int(chap["series_id"])))
        return self.get_chapter(chapter_id)

    # ---- Exports ----

    def create_export(
        self,
        series_id: int,
        title: str,
        fmt: str,
        preset_id: str,
        file_path: str,
        file_size: int,
        page_count: int,
        chapter_ids: list[int],
        volume: str | None = None,
        original_size: int = 0,
        kosync_hash: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO exports (
                    series_id, title, volume, format, preset_id,
                    file_path, file_size, original_size, kosync_hash,
                    page_count, chapter_ids_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    series_id,
                    title.strip(),
                    volume.strip() if volume else None,
                    fmt,
                    preset_id,
                    file_path,
                    file_size,
                    original_size,
                    kosync_hash,
                    page_count,
                    json.dumps(chapter_ids),
                    now,
                ),
            )
            exp_id = int(cur.lastrowid)
        return self.get_export(exp_id)  # type: ignore[return-value]

    def list_exports(self, series_id: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT e.*, s.title AS series_title
            FROM exports e
            JOIN series s ON s.id = e.series_id
        """
        params: list[Any] = []
        if series_id is not None:
            sql += " WHERE e.series_id = ?"
            params.append(series_id)
        sql += " ORDER BY e.created_at DESC, e.id DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._hydrate_export(dict(r)) for r in rows]

    def get_export(self, export_id: int) -> dict[str, Any] | None:
        sql = """
            SELECT e.*, s.title AS series_title
            FROM exports e
            JOIN series s ON s.id = e.series_id
            WHERE e.id = ?
        """
        with self.connect() as conn:
            row = conn.execute(sql, (export_id,)).fetchone()
        return self._hydrate_export(dict(row)) if row else None

    def find_export_by_kosync_hash(self, doc_hash: str) -> dict[str, Any] | None:
        sql = """
            SELECT e.*, s.title AS series_title
            FROM exports e
            JOIN series s ON s.id = e.series_id
            WHERE e.kosync_hash = ?
            LIMIT 1
        """
        with self.connect() as conn:
            row = conn.execute(sql, (doc_hash,)).fetchone()
        return self._hydrate_export(dict(row)) if row else None

    def update_export_file_meta(self, export_id: int, file_size: int, kosync_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE exports SET file_size = ?, kosync_hash = ? WHERE id = ?",
                (int(file_size), str(kosync_hash), export_id),
            )
        return self.get_export(export_id)

    def delete_export(self, export_id: int) -> dict[str, Any] | None:
        exp = self.get_export(export_id)
        if not exp:
            return None
        with self.connect() as conn:
            conn.execute("DELETE FROM exports WHERE id = ?", (export_id,))
        return exp

    def _hydrate_export(self, row: dict[str, Any]) -> dict[str, Any]:
        try:
            row["chapter_ids"] = json.loads(row.pop("chapter_ids_json", "[]"))
        except json.JSONDecodeError:
            row["chapter_ids"] = []
        row["file_name"] = Path(row["file_path"]).name
        orig = int(row.get("original_size") or 0)
        size = int(row.get("file_size") or 0)
        row["savings_percent"] = round((1.0 - (size / orig)) * 100.0, 1) if orig > 0 else 0.0
        return row

    # ---- Custom Presets ----

    def save_custom_preset(self, preset_id: str, name: str, config: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO custom_presets (id, name, config_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (preset_id, name.strip(), json.dumps(config, ensure_ascii=False), now),
            )
        return self.get_custom_preset(preset_id)  # type: ignore[return-value]

    def list_custom_presets(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM custom_presets ORDER BY created_at DESC").fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            cfg = json.loads(r["config_json"])
            cfg["id"] = r["id"]
            cfg["name"] = r["name"]
            cfg["is_custom"] = True
            results.append(cfg)
        return results

    def get_custom_preset(self, preset_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM custom_presets WHERE id = ?", (preset_id,)).fetchone()
        if not row:
            return None
        cfg = json.loads(row["config_json"])
        cfg["id"] = row["id"]
        cfg["name"] = row["name"]
        cfg["is_custom"] = True
        return cfg

    def delete_custom_preset(self, preset_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM custom_presets WHERE id = ?", (preset_id,))
            return cur.rowcount > 0

    # ---- Reading Progress (Multi-Profile Web Reader & History) ----

    def upsert_reading_progress(
        self,
        series_id: int,
        chapter_id: int,
        page_index: int,
        total_pages: int,
        mode: str = "rtl",
        profile_id: int = 1,
    ) -> dict[str, Any]:
        now = _utc_now()
        today = now[:10]
        pct = round(min(100.0, ((page_index + 1) / max(1, total_pages)) * 100.0), 1)
        pages_reached = max(1, page_index + 1)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO profile_reading_progress (profile_id, series_id, chapter_id, page_index, total_pages, percent, mode, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, series_id, chapter_id) DO UPDATE SET
                    page_index = excluded.page_index,
                    total_pages = excluded.total_pages,
                    percent = excluded.percent,
                    mode = excluded.mode,
                    updated_at = excluded.updated_at
                """,
                (profile_id, series_id, chapter_id, page_index, total_pages, pct, mode, now),
            )
            conn.execute(
                """
                INSERT INTO reading_history (profile_id, series_id, chapter_id, read_date, pages_read, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, chapter_id, read_date) DO UPDATE SET
                    pages_read = MAX(reading_history.pages_read, excluded.pages_read),
                    updated_at = excluded.updated_at
                """,
                (profile_id, series_id, chapter_id, today, pages_reached, now),
            )
        return self.get_reading_progress(series_id, chapter_id, profile_id=profile_id)  # type: ignore[return-value]

    def mark_chapter_read(self, chapter_id: int, read: bool = True, profile_id: int = 1) -> dict[str, Any] | None:
        chap = self.get_chapter(chapter_id)
        if not chap:
            return None
        sid = int(chap["series_id"])
        total = max(1, int(chap.get("page_count") or 1))
        if read:
            return self.upsert_reading_progress(sid, chapter_id, total - 1, total, mode="rtl", profile_id=profile_id)
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM profile_reading_progress WHERE profile_id = ? AND series_id = ? AND chapter_id = ?",
                (profile_id, sid, chapter_id),
            )
        return {"series_id": sid, "chapter_id": chapter_id, "read": False}

    def mark_series_read(self, series_id: int, read: bool = True, profile_id: int = 1) -> int:
        chapters = self.list_chapters(series_id)
        if not read:
            with self.connect() as conn:
                conn.execute(
                    "DELETE FROM profile_reading_progress WHERE profile_id = ? AND series_id = ?",
                    (profile_id, series_id),
                )
            return len(chapters)
        for ch in chapters:
            total = max(1, int(ch.get("page_count") or 1))
            self.upsert_reading_progress(series_id, int(ch["id"]), total - 1, total, mode="rtl", profile_id=profile_id)
        return len(chapters)

    def get_reading_progress(self, series_id: int, chapter_id: int, profile_id: int = 1) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM profile_reading_progress WHERE profile_id = ? AND series_id = ? AND chapter_id = ?",
                (profile_id, series_id, chapter_id),
            ).fetchone()
        return dict(row) if row else None

    def list_series_progress(self, series_id: int, profile_id: int = 1) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM profile_reading_progress WHERE profile_id = ? AND series_id = ? ORDER BY updated_at DESC",
                (profile_id, series_id),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- KOReader Sync Protocol (kosync) ----

    def create_kosync_user(self, username: str, password_hash: str) -> bool:
        now = _utc_now()
        try:
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO kosync_users (username, password_hash, created_at) VALUES (?, ?, ?)",
                    (username.strip(), password_hash.strip(), now),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def verify_kosync_user(self, username: str, password_hash: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT password_hash FROM kosync_users WHERE username = ?",
                (username.strip(),),
            ).fetchone()
        return bool(row and row["password_hash"] == password_hash.strip())

    def upsert_kosync_progress(
        self,
        username: str,
        document: str,
        progress: str,
        percentage: float,
        device: str,
        device_id: str,
        timestamp: int,
    ) -> dict[str, Any]:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO kosync_progress (username, document, progress, percentage, device, device_id, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username, document) DO UPDATE SET
                    progress = excluded.progress,
                    percentage = excluded.percentage,
                    device = excluded.device,
                    device_id = excluded.device_id,
                    timestamp = excluded.timestamp
                """,
                (username, document, progress, percentage, device, device_id, timestamp),
            )
        return self.get_kosync_progress(username, document)  # type: ignore[return-value]

    def get_kosync_progress(self, username: str, document: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM kosync_progress WHERE username = ? AND document = ?",
                (username, document),
            ).fetchone()
        return dict(row) if row else None

    def list_all_kosync_progress(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    kp.*,
                    e.id AS matched_export_id,
                    e.series_id AS matched_series_id,
                    COALESCE(e.title, '') AS export_title,
                    COALESCE(s.title, '') AS series_title,
                    s.cover_path AS matched_cover_path
                FROM kosync_progress kp
                LEFT JOIN exports e ON e.id = (
                    SELECT e2.id FROM exports e2
                    WHERE e2.kosync_hash = kp.document
                    ORDER BY e2.created_at DESC
                    LIMIT 1
                )
                LEFT JOIN series s ON s.id = e.series_id
                ORDER BY kp.timestamp DESC
                """
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            cover = item.pop("matched_cover_path", None)
            item["has_cover"] = bool(cover and Path(cover).exists())
            results.append(item)
        return results

    # ---- Watch Folder & Local Import Deduplication ----

    def has_imported_hash(self, fingerprint: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM imported_hashes WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return row is not None

    def has_active_imported_hash(self, fingerprint: str) -> bool:
        """Return True only if the fingerprint was imported AND its target chapter/series still exists."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT series_id, chapter_id FROM imported_hashes WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
            if not row:
                return False
            chap_id = row["chapter_id"]
            ser_id = row["series_id"]
            if chap_id is not None:
                exists = conn.execute("SELECT 1 FROM chapters WHERE id = ?", (int(chap_id),)).fetchone()
                if exists:
                    return True
                conn.execute("DELETE FROM imported_hashes WHERE fingerprint = ?", (fingerprint,))
                return False
            if ser_id is not None:
                exists = conn.execute("SELECT 1 FROM series WHERE id = ?", (int(ser_id),)).fetchone()
                if exists:
                    return True
                conn.execute("DELETE FROM imported_hashes WHERE fingerprint = ?", (fingerprint,))
                return False
        return True

    def record_imported_hash(
        self,
        fingerprint: str,
        source_path: str,
        series_id: int | None = None,
        chapter_id: int | None = None,
    ) -> None:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO imported_hashes (fingerprint, source_path, series_id, chapter_id, imported_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (fingerprint, source_path, series_id, chapter_id, now),
            )

    # ---- Export Targets (USB / Local Sync Folders) ----

    def create_export_target(self, name: str, path: str) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO export_targets (name, path, created_at) VALUES (?, ?, ?)",
                (name.strip(), str(Path(path).expanduser()), now),
            )
            tid = int(cur.lastrowid)
        return self.get_export_target(tid)  # type: ignore[return-value]

    def list_export_targets(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM export_targets ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["exists"] = Path(d["path"]).exists()
            out.append(d)
        return out

    def get_export_target(self, target_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM export_targets WHERE id = ?", (target_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["exists"] = Path(d["path"]).exists()
        return d

    def delete_export_target(self, target_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM export_targets WHERE id = ?", (target_id,))
            return cur.rowcount > 0

    # ---- OPDS Feeds ----

    def create_opds_feed(
        self,
        name: str,
        url: str,
        username: str = "",
        password: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO opds_feeds (name, url, username, password, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name.strip(), url.strip(), username.strip(), password, now),
            )
            feed_id = int(cur.lastrowid)
        return self.get_opds_feed(feed_id)  # type: ignore[return-value]

    def list_opds_feeds(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM opds_feeds ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_opds_feed(self, feed_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM opds_feeds WHERE id = ?", (feed_id,)).fetchone()
        return dict(row) if row else None

    def delete_opds_feed(self, feed_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM opds_feeds WHERE id = ?", (feed_id,))
            return cur.rowcount > 0

    # ---- Series Update Watches (Arr-lite Monitor) ----

    def create_series_watch(
        self,
        series_id: int,
        source_type: str,
        source_id: str,
        work_id: str,
        work_title: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO series_watches (series_id, source_type, source_id, work_id, work_title, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_id, source_type, source_id, work_id) DO UPDATE SET
                    work_title = excluded.work_title
                """,
                (series_id, source_type, source_id, work_id, work_title.strip(), now),
            )
            wid = int(cur.lastrowid) if cur.lastrowid else 0
            if not wid:
                row = conn.execute(
                    """
                    SELECT id FROM series_watches
                    WHERE series_id = ? AND source_type = ? AND source_id = ? AND work_id = ?
                    """,
                    (series_id, source_type, source_id, work_id),
                ).fetchone()
                wid = int(row["id"])
        return self.get_series_watch(wid)  # type: ignore[return-value]

    def list_series_watches(self, series_id: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT w.*, s.title AS series_title
            FROM series_watches w
            JOIN series s ON s.id = w.series_id
        """
        params: list[Any] = []
        if series_id is not None:
            sql += " WHERE w.series_id = ?"
            params.append(series_id)
        sql += " ORDER BY w.new_chapters_count DESC, w.created_at DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._hydrate_watch(dict(r)) for r in rows]

    def get_series_watch(self, watch_id: int) -> dict[str, Any] | None:
        sql = """
            SELECT w.*, s.title AS series_title
            FROM series_watches w
            JOIN series s ON s.id = w.series_id
            WHERE w.id = ?
        """
        with self.connect() as conn:
            row = conn.execute(sql, (watch_id,)).fetchone()
        return self._hydrate_watch(dict(row)) if row else None

    def update_series_watch_result(
        self,
        watch_id: int,
        latest_remote_chapter: str,
        new_chapters: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE series_watches
                SET last_checked_at = ?, latest_remote_chapter = ?,
                    new_chapters_count = ?, new_chapters_json = ?
                WHERE id = ?
                """,
                (now, latest_remote_chapter, len(new_chapters), json.dumps(new_chapters, ensure_ascii=False), watch_id),
            )
        return self.get_series_watch(watch_id)

    def delete_series_watch(self, watch_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM series_watches WHERE id = ?", (watch_id,))
            return cur.rowcount > 0

    def _hydrate_watch(self, row: dict[str, Any]) -> dict[str, Any]:
        try:
            row["new_chapters"] = json.loads(row.pop("new_chapters_json", "[]"))
        except json.JSONDecodeError:
            row["new_chapters"] = []
        return row

    # ---- Dashboard Summary ("Continue Reading" + Real Savings) ----

    def get_dashboard_summary(self, profile_id: int = 1) -> dict[str, Any]:
        with self.connect() as conn:
            counts = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM series) AS total_series,
                    (SELECT COUNT(*) FROM chapters) AS total_chapters,
                    (SELECT COALESCE(SUM(page_count), 0) FROM chapters) AS total_pages,
                    (SELECT COUNT(*) FROM exports) AS total_exports,
                    (SELECT COALESCE(SUM(original_size), 0) FROM exports WHERE original_size > 0) AS total_original_bytes,
                    (SELECT COALESCE(SUM(file_size), 0) FROM exports WHERE original_size > 0) AS total_exported_bytes
                """
            ).fetchone()

            web_rows = conn.execute(
                """
                SELECT
                    rp.series_id, rp.chapter_id, rp.page_index, rp.total_pages, rp.percent, rp.mode, rp.updated_at,
                    s.title AS series_title, s.cover_path,
                    c.number AS chapter_number, c.title AS chapter_title
                FROM profile_reading_progress rp
                JOIN series s ON s.id = rp.series_id
                JOIN chapters c ON c.id = rp.chapter_id
                WHERE rp.profile_id = ?
                ORDER BY rp.updated_at DESC
                LIMIT 10
                """,
                (profile_id,),
            ).fetchall()

        orig_bytes = int(counts["total_original_bytes"] or 0)
        exp_bytes = int(counts["total_exported_bytes"] or 0)
        saved_bytes = max(0, orig_bytes - exp_bytes)
        avg_savings = round((saved_bytes / orig_bytes) * 100.0, 1) if orig_bytes > 0 else 0.0

        continue_items: list[dict[str, Any]] = []
        for r in web_rows:
            d = dict(r)
            cover = d.pop("cover_path", None)
            continue_items.append(
                {
                    "source": "web",
                    "series_id": int(d["series_id"]),
                    "series_title": d["series_title"],
                    "chapter_id": int(d["chapter_id"]),
                    "label": f"Cap. {d['chapter_number']}" + (f" — {d['chapter_title']}" if d["chapter_title"] else ""),
                    "percent": float(d["percent"]),
                    "page_index": int(d["page_index"]),
                    "total_pages": int(d["total_pages"]),
                    "has_cover": bool(cover and Path(cover).exists()),
                    "updated_at": d["updated_at"],
                }
            )

        # Merge KOReader kosync activity matched to KomaHub exports (already joined in SQL)
        for k in self.list_all_kosync_progress()[:8]:
            if k.get("matched_export_id") is None or k.get("matched_series_id") is None:
                continue
            continue_items.append(
                {
                    "source": "koreader",
                    "series_id": int(k["matched_series_id"]),
                    "series_title": k["series_title"],
                    "export_id": int(k["matched_export_id"]),
                    "label": f"{k['export_title']} ({k.get('device') or 'KOReader'})",
                    "percent": round(float(k.get("percentage") or 0.0) * 100.0, 1),
                    "has_cover": bool(k.get("has_cover")),
                    "updated_at": datetime.fromtimestamp(int(k["timestamp"]), tz=timezone.utc).isoformat(),
                }
            )

        continue_items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)

        return {
            "total_series": int(counts["total_series"]),
            "total_chapters": int(counts["total_chapters"]),
            "total_pages": int(counts["total_pages"]),
            "total_exports": int(counts["total_exports"]),
            "total_original_bytes": orig_bytes,
            "total_exported_bytes": exp_bytes,
            "total_saved_bytes": saved_bytes,
            "average_savings_percent": avg_savings,
            "continue_reading": continue_items[:8],
        }

    # ---- Per-Plugin Settings & User Plugin Repositories ----

    def get_plugin_settings(self, plugin_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT settings_json FROM plugin_settings WHERE plugin_id = ?",
                (plugin_id,),
            ).fetchone()
        if not row:
            return {}
        try:
            return json.loads(row["settings_json"])
        except json.JSONDecodeError:
            return {}

    def save_plugin_settings(self, plugin_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO plugin_settings (plugin_id, settings_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(plugin_id) DO UPDATE SET
                    settings_json = excluded.settings_json,
                    updated_at = excluded.updated_at
                """,
                (plugin_id, json.dumps(settings, ensure_ascii=False), now),
            )
        return self.get_plugin_settings(plugin_id)

    def create_plugin_repo(self, name: str, url: str) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO plugin_repos (name, url, created_at) VALUES (?, ?, ?)",
                (name.strip(), url.strip(), now),
            )
            rid = int(cur.lastrowid)
        return self.get_plugin_repo(rid)  # type: ignore[return-value]

    def list_plugin_repos(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM plugin_repos ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_plugin_repo(self, repo_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM plugin_repos WHERE id = ?", (repo_id,)).fetchone()
        return dict(row) if row else None

    def delete_plugin_repo(self, repo_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM plugin_repos WHERE id = ?", (repo_id,))
            return cur.rowcount > 0

    # ---- Generic App Key-Value (e.g., Watch Automation Config) ----

    def get_kv(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_kv WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except json.JSONDecodeError:
            return default

    def set_kv(self, key: str, value: Any) -> Any:
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_kv (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )
        return value

    # ---- Multi-Libraries ----

    def list_libraries(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT l.*, (SELECT COUNT(*) FROM series s WHERE s.library_id = l.id) AS series_count
                FROM libraries l ORDER BY l.id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def create_library(self, name: str, description: str = "", default_direction: str = "rtl", root_path: str = "") -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO libraries (name, description, default_direction, root_path, created_at) VALUES (?, ?, ?, ?, ?)",
                (name.strip(), description.strip(), default_direction, root_path.strip(), now),
            )
            lid = int(cur.lastrowid)
        return self.get_library(lid)  # type: ignore[return-value]

    def get_library(self, library_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT l.*, (SELECT COUNT(*) FROM series s WHERE s.library_id = l.id) AS series_count
                FROM libraries l WHERE l.id = ?
                """,
                (library_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_library(self, library_id: int) -> bool:
        if library_id == 1:
            return False
        with self.connect() as conn:
            conn.execute("UPDATE series SET library_id = 1 WHERE library_id = ?", (library_id,))
            cur = conn.execute("DELETE FROM libraries WHERE id = ?", (library_id,))
            return cur.rowcount > 0

    # ---- Categories / Collections ----

    def list_categories(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*, (SELECT COUNT(*) FROM series_categories sc WHERE sc.category_id = c.id) AS series_count
                FROM categories c ORDER BY lower(c.name) ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def create_category(self, name: str, color: str = "#f97316") -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO categories (name, color, created_at) VALUES (?, ?, ?)",
                (name.strip(), color.strip() or "#f97316", now),
            )
            cid = int(cur.lastrowid)
        return self.get_category(cid)  # type: ignore[return-value]

    def get_category(self, category_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT c.*, (SELECT COUNT(*) FROM series_categories sc WHERE sc.category_id = c.id) AS series_count
                FROM categories c WHERE c.id = ?
                """,
                (category_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_category(self, category_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
            return cur.rowcount > 0

    def set_series_categories(self, series_id: int, category_ids: list[int]) -> list[int]:
        with self.connect() as conn:
            conn.execute("DELETE FROM series_categories WHERE series_id = ?", (series_id,))
            for cid in set(category_ids):
                conn.execute(
                    "INSERT OR IGNORE INTO series_categories (series_id, category_id) VALUES (?, ?)",
                    (series_id, int(cid)),
                )
            rows = conn.execute(
                "SELECT category_id FROM series_categories WHERE series_id = ?",
                (series_id,),
            ).fetchall()
        return [int(r["category_id"]) for r in rows]

    # ---- Ordered Reading Lists ----

    def list_reading_lists(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT rl.*, (SELECT COUNT(*) FROM reading_list_items i WHERE i.reading_list_id = rl.id) AS item_count
                FROM reading_lists rl ORDER BY rl.created_at DESC
                """
            ).fetchall()
            if not rows:
                return []
            list_ids = [int(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in list_ids)
            item_rows = conn.execute(
                f"""
                SELECT
                    i.*, s.title AS series_title, s.cover_path,
                    COALESCE(c.number, '') AS chapter_number,
                    COALESCE(c.title, '') AS chapter_title
                FROM reading_list_items i
                JOIN series s ON s.id = i.series_id
                LEFT JOIN chapters c ON c.id = i.chapter_id
                WHERE i.reading_list_id IN ({placeholders})
                ORDER BY i.position ASC, i.id ASC
                """,
                list_ids,
            ).fetchall()

        items_by_list: dict[int, list[dict[str, Any]]] = {lid: [] for lid in list_ids}
        for ir in item_rows:
            d = dict(ir)
            cover = d.pop("cover_path", None)
            d["has_cover"] = bool(cover and Path(cover).exists())
            items_by_list[int(d["reading_list_id"])].append(d)

        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["items"] = items_by_list.get(int(r["id"]), [])
            result.append(d)
        return result

    def create_reading_list(self, name: str, description: str = "") -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO reading_lists (name, description, created_at) VALUES (?, ?, ?)",
                (name.strip(), description.strip(), now),
            )
            rl_id = int(cur.lastrowid)
        return self.get_reading_list(rl_id)  # type: ignore[return-value]

    def get_reading_list(self, list_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT rl.*, (SELECT COUNT(*) FROM reading_list_items i WHERE i.reading_list_id = rl.id) AS item_count
                FROM reading_lists rl WHERE rl.id = ?
                """,
                (list_id,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["items"] = self.list_reading_list_items(list_id)
        return d

    def delete_reading_list(self, list_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM reading_lists WHERE id = ?", (list_id,))
            return cur.rowcount > 0

    def list_reading_list_items(self, list_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    i.*, s.title AS series_title, s.cover_path,
                    COALESCE(c.number, '') AS chapter_number,
                    COALESCE(c.title, '') AS chapter_title
                FROM reading_list_items i
                JOIN series s ON s.id = i.series_id
                LEFT JOIN chapters c ON c.id = i.chapter_id
                WHERE i.reading_list_id = ?
                ORDER BY i.position ASC, i.id ASC
                """,
                (list_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            cover = d.pop("cover_path", None)
            d["has_cover"] = bool(cover and Path(cover).exists())
            out.append(d)
        return out

    def add_reading_list_item(
        self,
        list_id: int,
        series_id: int,
        chapter_id: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            max_pos = conn.execute(
                "SELECT COALESCE(MAX(position), -1) FROM reading_list_items WHERE reading_list_id = ?",
                (list_id,),
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO reading_list_items (reading_list_id, position, series_id, chapter_id, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (list_id, int(max_pos) + 1, series_id, chapter_id, note.strip(), now),
            )
        return self.get_reading_list(list_id)  # type: ignore[return-value]

    def reorder_reading_list_items(self, list_id: int, item_ids: list[int]) -> dict[str, Any] | None:
        with self.connect() as conn:
            for pos, iid in enumerate(item_ids):
                conn.execute(
                    "UPDATE reading_list_items SET position = ? WHERE id = ? AND reading_list_id = ?",
                    (pos, int(iid), list_id),
                )
        return self.get_reading_list(list_id)

    def remove_reading_list_item(self, list_id: int, item_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM reading_list_items WHERE id = ? AND reading_list_id = ?",
                (item_id, list_id),
            )
            return cur.rowcount > 0

    # ---- Multi-User Local Profiles ----

    def list_profiles(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def create_profile(self, name: str, color: str = "#f97316") -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO profiles (name, color, created_at) VALUES (?, ?, ?)",
                (name.strip(), color.strip() or "#f97316", now),
            )
            pid = int(cur.lastrowid)
        return self.get_profile(pid)  # type: ignore[return-value]

    def get_profile(self, profile_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        return dict(row) if row else None

    def delete_profile(self, profile_id: int) -> bool:
        if profile_id == 1:
            return False
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            return cur.rowcount > 0

    # ---- Recent Updates Timeline & Reading Stats ----

    def list_recent_updates(self, limit: int = 30, library_id: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT
                c.id AS chapter_id, c.series_id, c.number, c.volume, c.title AS chapter_title,
                c.page_count, c.size_bytes, c.source_name, c.created_at,
                s.title AS series_title, s.cover_path, s.library_id
            FROM chapters c
            JOIN series s ON s.id = c.series_id
        """
        params: list[Any] = []
        if library_id is not None:
            sql += " WHERE s.library_id = ?"
            params.append(library_id)
        sql += " ORDER BY c.created_at DESC, c.id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            cover = d.pop("cover_path", None)
            d["has_cover"] = bool(cover and Path(cover).exists())
            out.append(d)
        return out

    def get_reading_stats(self, profile_id: int = 1) -> dict[str, Any]:
        with self.connect() as conn:
            daily_rows = conn.execute(
                """
                SELECT read_date, SUM(pages_read) AS pages, COUNT(DISTINCT chapter_id) AS chapters
                FROM reading_history
                WHERE profile_id = ?
                GROUP BY read_date
                ORDER BY read_date DESC
                LIMIT 14
                """,
                (profile_id,),
            ).fetchall()

            history_rows = conn.execute(
                """
                SELECT
                    h.read_date, h.pages_read, h.updated_at,
                    h.series_id, h.chapter_id,
                    s.title AS series_title, c.number AS chapter_number, c.title AS chapter_title
                FROM reading_history h
                JOIN series s ON s.id = h.series_id
                JOIN chapters c ON c.id = h.chapter_id
                WHERE h.profile_id = ?
                ORDER BY h.updated_at DESC
                LIMIT 25
                """,
                (profile_id,),
            ).fetchall()

            totals = conn.execute(
                """
                SELECT
                    COALESCE(SUM(pages_read), 0) AS total_pages_read,
                    COUNT(DISTINCT read_date) AS active_days
                FROM reading_history
                WHERE profile_id = ?
                """,
                (profile_id,),
            ).fetchone()

            completed_ch = conn.execute(
                "SELECT COUNT(*) FROM profile_reading_progress WHERE profile_id = ? AND percent >= 99.0",
                (profile_id,),
            ).fetchone()[0]

        series_list = self.list_series(profile_id=profile_id)
        completed_series = sum(1 for s in series_list if s["read_status"] == "completed")
        reading_series = sum(1 for s in series_list if s["read_status"] == "reading")

        return {
            "profile_id": profile_id,
            "total_pages_read": int(totals["total_pages_read"] or 0),
            "active_days": int(totals["active_days"] or 0),
            "completed_chapters": int(completed_ch or 0),
            "completed_series": completed_series,
            "reading_series": reading_series,
            "daily": [dict(r) for r in reversed(daily_rows)],
            "recent_history": [dict(r) for r in history_rows],
        }

    # ---- v1.2: Chapter Edit, Tankōbon Volume Builder & Volume Covers ----

    def update_chapter(
        self,
        chapter_id: int,
        number: str | None = None,
        title: str | None = None,
        volume: str | None = None,
        clear_volume: bool = False,
    ) -> dict[str, Any] | None:
        chap = self.get_chapter(chapter_id)
        if not chap:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if number is not None and number.strip():
            updates.append("number = ?")
            params.append(number.strip())
        if title is not None:
            updates.append("title = ?")
            params.append(title.strip())
        if clear_volume:
            updates.append("volume = NULL")
        elif volume is not None:
            v = volume.strip()
            updates.append("volume = ?")
            params.append(v if v else None)
        if updates:
            params.append(chapter_id)
            with self.connect() as conn:
                conn.execute(f"UPDATE chapters SET {', '.join(updates)} WHERE id = ?", params)
                conn.execute("UPDATE series SET updated_at = ? WHERE id = ?", (_utc_now(), chap["series_id"]))
        return self.get_chapter(chapter_id)

    def set_volume_cover(self, series_id: int, volume: str, cover_path: str) -> dict[str, Any]:
        vol_key = volume.strip()
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO volume_covers (series_id, volume, cover_path, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(series_id, volume) DO UPDATE SET
                    cover_path = excluded.cover_path,
                    updated_at = excluded.updated_at
                """,
                (series_id, vol_key, cover_path, now),
            )
            conn.execute("UPDATE series SET updated_at = ? WHERE id = ?", (now, series_id))
        return {"series_id": series_id, "volume": vol_key, "cover_path": cover_path, "updated_at": now}

    def get_volume_cover(self, series_id: int, volume: str) -> dict[str, Any] | None:
        vol_key = volume.strip()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM volume_covers WHERE series_id = ? AND volume = ?",
                (series_id, vol_key),
            ).fetchone()
            if not row and vol_key.isdigit():
                # Fallback matching "1" vs "01"
                alt = f"{int(vol_key):02d}" if len(vol_key) == 1 else str(int(vol_key))
                row = conn.execute(
                    "SELECT * FROM volume_covers WHERE series_id = ? AND volume = ?",
                    (series_id, alt),
                ).fetchone()
        return dict(row) if row else None

    def list_volume_covers(self, series_id: int) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM volume_covers WHERE series_id = ?", (series_id,)).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            if d.get("cover_path") and Path(d["cover_path"]).exists():
                out[str(d["volume"])] = d
        return out

    def auto_assign_volumes(
        self,
        series_id: int,
        chapters_per_volume: int = 8,
        start_volume: int = 1,
        overwrite_existing: bool = True,
    ) -> list[dict[str, Any]]:
        chapters = self.list_chapters(series_id)
        n = max(1, int(chapters_per_volume))
        now = _utc_now()
        with self.connect() as conn:
            conn.execute(
                "UPDATE series SET chapters_per_volume = ?, updated_at = ? WHERE id = ?",
                (n, now, series_id),
            )
            for idx, ch in enumerate(chapters):
                if not overwrite_existing and ch.get("volume"):
                    continue
                vol_num = start_volume + (idx // n)
                vol_label = f"{vol_num:02d}"
                conn.execute("UPDATE chapters SET volume = ? WHERE id = ?", (vol_label, int(ch["id"])))
        return self.list_chapters(series_id)

    def get_series_volumes(self, series_id: int) -> dict[str, Any] | None:
        series = self.get_series(series_id)
        if not series:
            return None
        chapters = self.list_chapters(series_id)
        exports = self.list_exports(series_id=series_id)
        vol_covers = self.list_volume_covers(series_id)
        cpv = int(series.get("chapters_per_volume") or 8)

        # Compute smart suggested chapters-per-volume if AniList expected_volumes & expected_chapters exist
        suggested_cpv = cpv
        exp_v = series.get("expected_volumes")
        exp_c = series.get("expected_chapters")
        if exp_v and exp_c and exp_v > 0 and exp_c >= exp_v:
            suggested_cpv = max(1, min(30, round(exp_c / exp_v)))

        exports_by_vol: dict[str, list[dict[str, Any]]] = {}
        for e in exports:
            v = str(e.get("volume") or "").strip()
            if v:
                exports_by_vol.setdefault(v, []).append(e)

        grouped: dict[str, list[dict[str, Any]]] = {}
        unassigned: list[dict[str, Any]] = []
        order: list[str] = []
        for ch in chapters:
            v = str(ch.get("volume") or "").strip()
            if not v:
                unassigned.append(ch)
                continue
            if v not in grouped:
                grouped[v] = []
                order.append(v)
            grouped[v].append(ch)

        def _vol_sort(v_label: str) -> tuple[float, str]:
            try:
                return (float(v_label), v_label)
            except ValueError:
                return (float("inf"), v_label.lower())

        order.sort(key=_vol_sort)
        volumes_out: list[dict[str, Any]] = []
        for v_label in order:
            ch_list = grouped[v_label]
            first_num = ch_list[0]["number"]
            last_num = ch_list[-1]["number"]
            ch_range = f"Cap. {first_num}" if first_num == last_num else f"Caps. {first_num}–{last_num}"
            ch_cnt = len(ch_list)
            missing = max(0, cpv - ch_cnt)
            has_custom = v_label in vol_covers
            first_ch_id = int(ch_list[0]["id"])
            cover_url = (
                f"/api/series/{series_id}/volumes/{v_label}/cover?t={vol_covers[v_label]['updated_at']}"
                if has_custom
                else f"/api/chapters/{first_ch_id}/pages/0"
            )
            ready = exports_by_vol.get(v_label) or []
            if not ready and v_label.isdigit():
                alt = str(int(v_label)) if len(v_label) > 1 else f"{int(v_label):02d}"
                ready = exports_by_vol.get(alt) or []
            volumes_out.append(
                {
                    "volume": v_label,
                    "title": f"{series['title']} - Vol. {v_label}",
                    "chapter_range": ch_range,
                    "chapter_count": ch_cnt,
                    "target_chapters": cpv,
                    "is_complete": ch_cnt >= cpv,
                    "missing_to_close": missing,
                    "fill_percent": min(100, round((ch_cnt / max(1, cpv)) * 100)),
                    "page_count": sum(int(c.get("page_count") or 0) for c in ch_list),
                    "size_bytes": sum(int(c.get("size_bytes") or 0) for c in ch_list),
                    "has_custom_cover": has_custom,
                    "cover_url": cover_url,
                    "chapter_ids": [int(c["id"]) for c in ch_list],
                    "chapters": ch_list,
                    "ready_exports": ready,
                }
            )

        return {
            "series_id": series_id,
            "series_title": series["title"],
            "chapters_per_volume": cpv,
            "suggested_chapters_per_volume": suggested_cpv,
            "expected_volumes": exp_v,
            "expected_chapters": exp_c,
            "total_chapters": len(chapters),
            "unassigned_count": len(unassigned),
            "unassigned_chapters": unassigned,
            "volumes": volumes_out,
        }

    # ---- v1.2: Per-Profile Favorites & Page Bookmarks ----

    def set_series_favorite(self, series_id: int, favorite: bool = True, profile_id: int = 1) -> bool:
        now = _utc_now()
        with self.connect() as conn:
            if favorite:
                conn.execute(
                    "INSERT OR IGNORE INTO profile_favorites (profile_id, series_id, created_at) VALUES (?, ?, ?)",
                    (profile_id, series_id, now),
                )
            else:
                conn.execute(
                    "DELETE FROM profile_favorites WHERE profile_id = ? AND series_id = ?",
                    (profile_id, series_id),
                )
        return favorite

    def create_bookmark(
        self,
        series_id: int,
        chapter_id: int,
        page_index: int,
        note: str = "",
        profile_id: int = 1,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO bookmarks (profile_id, series_id, chapter_id, page_index, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (profile_id, series_id, chapter_id, max(0, int(page_index)), note.strip(), now),
            )
            bid = int(cur.lastrowid)
        items = self.list_bookmarks(profile_id=profile_id, bookmark_id=bid)
        return items[0]

    def list_bookmarks(
        self,
        profile_id: int = 1,
        series_id: int | None = None,
        chapter_id: int | None = None,
        bookmark_id: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT
                b.*, s.title AS series_title, s.cover_path,
                c.number AS chapter_number
            FROM bookmarks b
            JOIN series s ON s.id = b.series_id
            JOIN chapters c ON c.id = b.chapter_id
            WHERE b.profile_id = ?
        """
        params: list[Any] = [profile_id]
        if series_id is not None:
            sql += " AND b.series_id = ?"
            params.append(series_id)
        if chapter_id is not None:
            sql += " AND b.chapter_id = ?"
            params.append(chapter_id)
        if bookmark_id is not None:
            sql += " AND b.id = ?"
            params.append(bookmark_id)
        sql += " ORDER BY b.created_at DESC, b.id DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            cov = d.pop("cover_path", None)
            d["has_cover"] = bool(cov and Path(cov).exists())
            out.append(d)
        return out

    def delete_bookmark(self, bookmark_id: int, profile_id: int = 1) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM bookmarks WHERE id = ? AND profile_id = ?",
                (bookmark_id, profile_id),
            )
            return cur.rowcount > 0
