"""Integration tests for SQLite library bookmarks, reading progress, and page cache counts."""

from __future__ import annotations

from pathlib import Path

from nelmantrans.domain.catalog_models import MangaSeries, ReadingProgress
from nelmantrans.domain.models import PageTranslationResult
from nelmantrans.infrastructure.storage.sqlite_repositories import SqliteMangaRepository


def test_sqlite_bookmarks_reading_history_and_cache_counts(tmp_path: Path) -> None:
    db_path = tmp_path / "library.db"
    with SqliteMangaRepository(db_path) as repo:
        s1 = MangaSeries(
            series_id="s1",
            title="One Piece",
            author="Oda",
            status="ongoing",
            original_language="ja",
            available_languages=("ja", "en"),
            cover_url="https://uploads.mangadex.org/covers/s1/c.jpg.512.jpg",
            tags=("Action", "Adventure"),
            year=1997,
        )
        assert repo.is_bookmarked("s1") is False
        repo.save_bookmark(s1)
        assert repo.is_bookmarked("s1") is True
        assert repo.list_bookmarks() == (s1,)

        repo.remove_bookmark("s1")
        assert repo.is_bookmarked("s1") is False
        assert repo.list_bookmarks() == ()

        # Reading history ordering (most recent first)
        p1 = ReadingProgress("s1", "One Piece", "c1", "Ch. 1", page_index=5, total_pages=20)
        p2 = ReadingProgress("s2", "Frieren", "c9", "Ch. 9", page_index=12, total_pages=24)
        repo.save_reading_progress(p1)
        repo.save_reading_progress(p2)
        loaded = repo.get_reading_progress("s1")
        assert loaded is not None and loaded.page_index == 5
        history = repo.list_reading_history(limit=10)
        assert len(history) == 2
        assert {h.series_id for h in history} == {"s1", "s2"}

        # Count cached page hashes
        repo.save_translation(PageTranslationResult(page_hash="h_a"))
        repo.save_translation(PageTranslationResult(page_hash="h_b"))
        assert repo.count_cached_pages(("h_a", "h_b", "h_missing")) == 2
        assert repo.count_cached_pages(()) == 0
