"""SQLite storage: captures, full-text index (FTS5) and vector index (sqlite-vec)."""

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import sqlite_vec

SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,              -- first seen (unix time)
    last_ts REAL NOT NULL,         -- last seen unchanged
    app TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    url_source TEXT NOT NULL DEFAULT '',   -- browser | history | ocr
    file_path TEXT NOT NULL DEFAULT '',
    app_path TEXT NOT NULL DEFAULT '',
    shot TEXT NOT NULL,            -- file name inside shots/, or '' once the picture was deleted
    text TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    stage INTEGER NOT NULL DEFAULT 0,      -- 0 captured, 1 text read, 2 embedded
    vision_done INTEGER NOT NULL DEFAULT 0,
    areas TEXT NOT NULL DEFAULT '',        -- parts of the screenshot, as JSON; see daemon.parts
    front_known INTEGER NOT NULL DEFAULT 0,  -- 1 if the first part is the active window
    front_chars INTEGER NOT NULL DEFAULT 0,  -- length of the text in the first part
    verified INTEGER NOT NULL DEFAULT 0    -- 1 if the browser said that it is not private
);
CREATE INDEX IF NOT EXISTS captures_ts ON captures(ts);
CREATE INDEX IF NOT EXISTS captures_stage ON captures(stage);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    capture_id INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_capture ON chunks(capture_id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    title, app, link, text, tokenize = 'porter unicode61'
);
"""


class Store:
    """One connection. Use one Store per thread."""

    def __init__(self, path: Path, shots: Path):
        self.shots = shots
        path.touch(mode=0o600)
        self.con = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode = WAL")
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.execute("PRAGMA secure_delete = ON")  # overwrite deleted text
        self.con.executescript(SCHEMA)
        with self.tx():  # databases from before these columns existed
            have = {r["name"] for r in self.con.execute("PRAGMA table_info(captures)")}
            for name, kind in (("areas", "TEXT NOT NULL DEFAULT ''"),
                               ("front_known", "INTEGER NOT NULL DEFAULT 0"),
                               ("front_chars", "INTEGER NOT NULL DEFAULT 0"),
                               ("verified", "INTEGER NOT NULL DEFAULT 0")):
                if name not in have:
                    self.con.execute(f"ALTER TABLE captures ADD COLUMN {name} {kind}")
        self.con.execute("INSERT INTO fts(fts, rank) VALUES ('secure-delete', 1)")
        self.has_vec = False
        try:
            self.con.enable_load_extension(True)
            sqlite_vec.load(self.con)
            self.con.enable_load_extension(False)
            self.has_vec = True
        except (AttributeError, sqlite3.Error):
            pass  # this Python's SQLite can't load extensions: keyword search only

    def close(self):
        self.con.close()

    @contextmanager
    def tx(self):
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield self.con
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    # --- meta ---
    def meta(self, key: str) -> str | None:
        row = self.con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, key: str, value):
        self.con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))

    # --- writing ---
    def add_capture(self, ts: float, shot: str, ctx, areas=(), front_known=False) -> int:
        return self.con.execute(
            "INSERT INTO captures(ts, last_ts, app, title, url, url_source, file_path, app_path,"
            " shot, areas, front_known, verified) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, ts, ctx.app, ctx.title, ctx.url, ctx.url_source, ctx.file_path, ctx.app_path,
             shot, json.dumps(list(areas)), int(front_known), int(ctx.normal)),
        ).lastrowid

    def touch(self, capture_id: int, ts: float):
        self.con.execute("UPDATE captures SET last_ts = ? WHERE id = ?", (ts, capture_id))

    def set_url(self, capture_id: int, url: str, url_source: str):
        self.con.execute("UPDATE captures SET url = ?, url_source = ? WHERE id = ?",
                         (url, url_source, capture_id))

    def set_text(self, capture_id: int, text: str, url: str, url_source: str,
                 front_chars: int = 0):
        with self.tx():
            self.con.execute(
                "UPDATE captures SET text = ?, url = ?, url_source = ?, front_chars = ?, stage = 1"
                " WHERE id = ?",
                (text, url, url_source, front_chars, capture_id),
            )
            self._index(capture_id)

    def set_description(self, capture_id: int, description: str):
        """Save the vision model's description; the capture is then embedded again."""
        with self.tx():
            self.con.execute(
                "UPDATE captures SET description = ?, vision_done = 1,"
                " stage = CASE WHEN ? = '' THEN stage ELSE min(stage, 1) END WHERE id = ?",
                (description, description, capture_id),
            )
            self._index(capture_id)

    def _index(self, capture_id: int):
        self.con.execute("DELETE FROM fts WHERE rowid = ?", (capture_id,))
        self.con.execute(
            "INSERT INTO fts(rowid, title, app, link, text) SELECT id, title, app,"
            " url || ' ' || file_path, text || char(10) || description"
            " FROM captures WHERE id = ?",
            (capture_id,),
        )

    def set_embeddings(self, capture_id: int, model: str, chunks: list[str], vectors: list):
        with self.tx():
            # It may have been forgotten while the model was working.
            if not self.con.execute(
                "SELECT 1 FROM captures WHERE id = ?", (capture_id,)
            ).fetchone():
                return
            if vectors:
                self._ensure_vec(model, len(vectors[0]))
            self._drop_chunks([capture_id])
            for chunk, vector in zip(chunks, vectors, strict=True):
                rowid = self.con.execute(
                    "INSERT INTO chunks(capture_id, text) VALUES (?, ?)", (capture_id, chunk)
                ).lastrowid
                self.con.execute(
                    "INSERT INTO vec(rowid, embedding) VALUES (?, ?)",
                    (rowid, sqlite_vec.serialize_float32(vector)),
                )
            self.con.execute("UPDATE captures SET stage = 2 WHERE id = ?", (capture_id,))

    def _ensure_vec(self, model: str, dim: int):
        if self.meta("embed_model") is None:
            self.con.execute(
                f"CREATE VIRTUAL TABLE vec USING vec0(embedding float[{int(dim)}]"
                " distance_metric=cosine)"
            )
            self._set_meta("embed_model", model)
            self._set_meta("embed_dim", dim)

    def reset_embeddings(self):
        with self.tx():
            self.con.execute("DELETE FROM chunks")
            if self.meta("embed_model") is not None:
                self.con.execute("DROP TABLE vec")
            self.con.execute("DELETE FROM meta WHERE key IN ('embed_model', 'embed_dim')")
            self.con.execute("UPDATE captures SET stage = 1 WHERE stage = 2")

    def _drop_chunks(self, ids: list[int]):
        for cid in ids:
            if self.meta("embed_model") is not None:
                for (chunk,) in self.con.execute(
                    "SELECT id FROM chunks WHERE capture_id = ?", (cid,)
                ).fetchall():
                    self.con.execute("DELETE FROM vec WHERE rowid = ?", (chunk,))
            self.con.execute("DELETE FROM chunks WHERE capture_id = ?", (cid,))

    def delete(self, ids: list[int]) -> int:
        """Remove captures, their index entries and their screenshots."""
        if not ids:
            return 0
        if not self.has_vec and self.meta("embed_model") is not None:
            raise RuntimeError("sqlite-vec cannot be loaded, so vectors cannot be deleted")
        count = 0
        for start in range(0, len(ids), 100):  # in small steps, so that recording can go on
            some, shots = ids[start : start + 100], []
            with self.tx():
                self._drop_chunks(some)
                for cid in some:
                    row = self.con.execute(
                        "SELECT shot FROM captures WHERE id = ?", (cid,)).fetchone()
                    if row:
                        count += 1
                        if row[0]:
                            shots.append(row[0])
                        self.con.execute("DELETE FROM fts WHERE rowid = ?", (cid,))
                        self.con.execute("DELETE FROM captures WHERE id = ?", (cid,))
            for shot in shots:
                self._remove_shot(self.shots / shot)
        self.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return count

    def oldest_beyond(self, max_bytes: float) -> list[int]:
        """The oldest captures, as many as must go for the screenshots to fit in max_bytes."""
        sizes = self.picture_sizes()
        excess, ids = sum(sizes.values()) - max_bytes, []
        for cid, shot in self.con.execute(
                "SELECT id, shot FROM captures WHERE shot != '' ORDER BY last_ts"):
            if excess <= 0:
                break
            excess -= sizes.get(shot, 0)
            ids.append(cid)
        return ids

    def picture_sizes(self) -> dict[str, int]:
        """File name -> bytes."""
        sizes = {}
        for file in self.shots.iterdir():
            try:
                sizes[file.name] = file.stat().st_size
            except FileNotFoundError:
                pass  # just deleted by the daemon
        return sizes

    def pictures(self, before: float | None = None, app: str | None = None) -> list[tuple]:
        """Pictures that are no longer needed for search, as (capture id, file, app, last seen).

        Captures whose text has not been read yet are left out.
        """
        sql, args = "shot != '' AND stage > 0", []
        if before is not None:
            sql, args = sql + " AND last_ts < ?", [*args, before]
        if app:
            sql, args = sql + " AND instr(lower(app), lower(?)) > 0", [*args, app]
        return [tuple(r) for r in self.con.execute(
            f"SELECT id, shot, app, last_ts FROM captures WHERE {sql}", args)]

    def delete_pictures(self, pictures: list[tuple]):
        """Delete only the pictures. The captures stay, with their text."""
        for start in range(0, len(pictures), 500):  # in small steps, so that recording can go on
            some = pictures[start : start + 500]
            with self.tx():
                self.con.executemany(
                    "UPDATE captures SET shot = '', vision_done = 1 WHERE id = ?",
                    [(p[0],) for p in some])
            for _, shot, *_ in some:
                self._remove_shot(self.shots / shot)

    @staticmethod
    def _remove_shot(path: Path) -> bool:
        try:
            path.unlink(missing_ok=True)
        except PermissionError:
            # Windows refuses while the daemon or a viewer has it open: remove_orphans() will
            # get it later.
            return False
        return True

    def remove_orphans(self) -> bool:
        """Delete screenshots that no capture refers to. False if some could not be deleted."""
        limit = time.time() - 60  # newer ones may be about to be added
        files = []
        for file in self.shots.iterdir():
            try:
                if file.stat().st_mtime < limit:
                    files.append(file)
            except FileNotFoundError:
                pass  # just deleted by someone else
        known = {r[0] for r in self.con.execute("SELECT shot FROM captures")}
        return all([self._remove_shot(f) for f in files if f.name not in known])

    # --- reading ---
    def get(self, capture_id: int):
        return self.con.execute("SELECT * FROM captures WHERE id = ?", (capture_id,)).fetchone()

    @staticmethod
    def _where(start, end, app) -> tuple[str, list]:
        """Captures that were on screen at some point in [start, end)."""
        sql, args = "1", []
        if start is not None:
            sql, args = sql + " AND c.last_ts >= ?", [*args, start]
        if end is not None:
            sql, args = sql + " AND c.ts < ?", [*args, end]
        if app:
            sql, args = sql + " AND instr(lower(c.app), lower(?)) > 0", [*args, app]
        return sql, args

    def select_ids(self, start=None, end=None, app=None) -> list[int]:
        where, args = self._where(start, end, app)
        return [r[0] for r in self.con.execute(f"SELECT id FROM captures c WHERE {where}", args)]

    def recent(self, limit, start=None, end=None, app=None) -> list[int]:
        where, args = self._where(start, end, app)
        return [r[0] for r in self.con.execute(
            f"SELECT id FROM captures c WHERE stage > 0 AND {where} ORDER BY ts DESC LIMIT ?",
            [*args, limit])]

    def keyword(self, words: list[str], limit, start=None, end=None, app=None) -> list[int]:
        terms = [t for w in words for t in re.findall(r"\w+", w)]
        if not terms:
            return []
        where, args = self._where(start, end, app)
        match = " OR ".join(f'"{t}"' for t in terms)
        return [r[0] for r in self.con.execute(
            "SELECT c.id FROM fts JOIN captures c ON c.id = fts.rowid"
            f" WHERE fts MATCH ? AND {where} ORDER BY bm25(fts, 4, 2, 3, 1) LIMIT ?",
            [match, *args, limit])]

    def semantic(self, vector, limit, start=None, end=None,
                 app=None) -> list[tuple[int, str, float]]:
        """Nearest captures as (id, best matching chunk, distance), closest first."""
        if not self.has_vec or self.meta("embed_dim") != str(len(vector)):
            return []
        where, args = self._where(start, end, app)
        scope = "" if where == "1" else (
            " AND rowid IN (SELECT k.id FROM chunks k JOIN captures c ON c.id = k.capture_id"
            f" WHERE {where})")
        rows = self.con.execute(
            "SELECT k.capture_id, k.text, v.distance FROM (SELECT rowid AS rid, distance FROM vec"
            f" WHERE embedding MATCH ? AND k = ?{scope}) v"
            " JOIN chunks k ON k.id = v.rid ORDER BY v.distance",
            [sqlite_vec.serialize_float32(vector), min(limit * 4, 4000), *args],
        )
        best: dict[int, tuple] = {}
        for row in rows:
            best.setdefault(row[0], tuple(row))
        return list(best.values())[:limit]

    def stats(self) -> dict:
        row = self.con.execute(
            "SELECT count(*) n, min(ts) first, max(last_ts) last,"
            " coalesce(sum(stage = 0), 0) unread, coalesce(sum(stage = 1), 0) unembedded"
            " FROM captures").fetchone()
        return dict(row)
