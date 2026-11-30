import sqlite3
from pathlib import Path

import pytest

from nelmantrans.infrastructure.storage.sqlite_repositories import SqliteMangaRepository


@pytest.mark.parametrize(
    ("table", "version", "columns", "values"),
    [
        ("page_detections", 4, "boxes_json,image_width,image_height", "'[]',23,42"),
        (
            "page_translations",
            6,
            "boxes_json,summary,glossary_updates_json,model_used,warnings_json",
            "'[]','original','[]','model','[]'",
        ),
    ],
)
@pytest.mark.parametrize("reopened", [False, True])
def test_recover_stranded_migration(
    tmp_path: Path,
    table: str,
    version: int,
    columns: str,
    values: str,
    reopened: bool,
) -> None:
    path = tmp_path / "cache.db"
    stage = f"{table}_v{version}"
    with SqliteMangaRepository(path):
        pass
    with sqlite3.connect(path) as db:
        for key in ("missing", "shared"):
            db.execute(f"INSERT INTO {table}(page_hash,{columns}) VALUES (?,{values})", (key,))
        db.execute(f"ALTER TABLE {table} RENAME TO {stage}")
        db.execute(f"PRAGMA user_version = {version - 1}")
        if reopened:
            create_sql = db.execute(
                "SELECT sql FROM sqlite_master WHERE name=?", (stage,)
            ).fetchone()[0]
            db.execute(create_sql.replace(f'"{stage}"', table, 1))
            db.execute(f"INSERT INTO {table}(page_hash,{columns}) VALUES ('shared',{values})")
            db.execute(f"UPDATE {table} SET boxes_json='[1]'")
            db.execute("PRAGMA user_version = 6")
    for _ in range(2):
        with SqliteMangaRepository(path), sqlite3.connect(path) as db:
            assert db.execute(
                f"SELECT page_hash,boxes_json FROM {table} ORDER BY page_hash"
            ).fetchall() == [("missing", "[]"), ("shared", "[1]" if reopened else "[]")]
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (stage,)).fetchone()


@pytest.mark.parametrize(
    ("table", "version", "old_cols"),
    [
        ("page_detections", 4, "boxes_json,mask_png_bytes,image_width,image_height,updated_at"),
        (
            "page_translations",
            6,
            "boxes_json,summary,glossary_updates_json,model_used,warnings_json,"
            "pipeline_version,model_tier,source_language,reading_direction,status,updated_at",
        ),
    ],
)
@pytest.mark.parametrize("blocked_action", [sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_DROP_TABLE])
def test_failed_schema_write_rolls_back_cache_migration(
    tmp_path: Path,
    monkeypatch,
    table: str,
    version: int,
    old_cols: str,
    blocked_action: int,
) -> None:
    path = tmp_path / "legacy.db"
    connect = sqlite3.connect
    with connect(path) as db:
        db.execute(f"CREATE TABLE {table}(page_hash PRIMARY KEY,{old_cols})")
        db.execute(
            f"INSERT INTO {table} VALUES ({','.join('?' for _ in old_cols.split(','))},?)",
            ("original", *["1" for _ in old_cols.split(",")]),
        )
        db.execute(f"PRAGMA user_version={version - 1}")

    def deny_write(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_authorizer(
            lambda action, *_: (
                sqlite3.SQLITE_DENY if action == blocked_action else sqlite3.SQLITE_OK
            )
        )
        return conn

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", deny_write)
        with pytest.raises(sqlite3.DatabaseError):
            SqliteMangaRepository(path)
    with connect(path) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [
            (table,)
        ]
        assert db.execute(f"SELECT page_hash FROM {table}").fetchone() == ("original",)
        assert db.execute("PRAGMA user_version").fetchone()[0] == version - 1
    with SqliteMangaRepository(path), connect(path) as db:
        assert db.execute(f"SELECT page_hash FROM {table}").fetchone() == ("original",)
