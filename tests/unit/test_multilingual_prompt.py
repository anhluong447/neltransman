"""Unit tests for multilingual source_language prompt adaptation and PageInput forwarding."""

from __future__ import annotations

from pathlib import Path

from nelmantrans.application.dtos import PageInput
from nelmantrans.domain.models import BoundingBox, DetectedBox, TranslationContext
from nelmantrans.infrastructure.translators.agy_cli_translator import (
    build_manga_translation_prompt,
)


def test_prompt_adapts_by_source_language_and_reading_direction() -> None:
    boxes = (DetectedBox(id=1, bbox=BoundingBox(10, 10, 50, 50)),)

    en_ctx = TranslationContext(
        series_id="s1",
        series_title="English Scan",
        chapter_id="c1",
        chapter_label="Ch. 1",
        page_index=0,
        source_language="en",
        reading_direction="rtl",
    )
    en_prompt = build_manga_translation_prompt(
        image_path=Path("page.jpg"),
        boxes=boxes,
        context=en_ctx,
    )
    assert "tiếng Anh" in en_prompt
    assert "phải sang trái" in en_prompt

    ko_ctx = TranslationContext(
        series_id="s2",
        series_title="Korean Manhwa",
        chapter_id="c2",
        chapter_label="Ch. 2",
        page_index=1,
        source_language="ko",
        reading_direction="ltr",
    )
    ko_prompt = build_manga_translation_prompt(
        image_path=Path("page.jpg"),
        boxes=boxes,
        context=ko_ctx,
    )
    assert "tiếng Hàn" in ko_prompt
    assert "trái sang phải" in ko_prompt


def test_page_input_defaults_and_custom_source_language() -> None:
    p = PageInput(
        series_id="s1",
        series_title="Manga",
        chapter_id="c1",
        chapter_label="Ch.1",
        page_index=0,
        image_bytes=b"abc",
        source_language="zh",
        reading_direction="ltr",
    )
    assert p.source_language == "zh"
    assert p.reading_direction == "ltr"
