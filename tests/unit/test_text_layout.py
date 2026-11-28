"""Unit tests for Vietnamese text wrapping and auto-fitting layout."""

from __future__ import annotations

from nelmantrans.infrastructure.renderers.adaptive_renderer import (
    fit_vietnamese_text,
    load_comic_font,
)


def test_loaded_font_covers_full_vietnamese_diacritics() -> None:
    font = load_comic_font(20)
    notdef = bytes(font.getmask("\uffff"))
    vn_chars = "ăâđêôơưĂÂĐÊÔƠƯáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
    missing = [ch for ch in vn_chars if bytes(font.getmask(ch)) == notdef]
    assert not missing, f"Selected font missing Vietnamese glyphs: {missing}"


def test_fit_vietnamese_text_wraps_diacritics_within_box_bounds() -> None:
    sample = "Cơ mà tìm được việc làm thêm ngon lành đúng là chẳng dễ chút nào..."
    layout = fit_vietnamese_text(sample, max_width=140, max_height=110)

    assert len(layout.lines) >= 2
    assert layout.max_line_width <= 140
    assert layout.total_height <= 110
    assert layout.font_size >= 11


def test_fit_vietnamese_text_handles_empty_and_long_token() -> None:
    empty_layout = fit_vietnamese_text("   ", max_width=100, max_height=100)
    assert empty_layout.lines == ()

    long_word = fit_vietnamese_text("AAAAAAAAAAAAAAAAAAAAAAAAAA", max_width=60, max_height=100)
    assert len(long_word.lines) >= 2
    assert long_word.max_line_width <= 60


def test_fit_vietnamese_text_overflow_chooses_min_font_not_max() -> None:
    sample = "Một câu thoại khá dài vượt quá khung chữ nhỏ hẹp của ô bong bóng"
    layout = fit_vietnamese_text(
        sample,
        max_width=60,
        max_height=40,
        min_font_size=11,
        max_font_size=24,
    )
    assert layout.font_size == 11

    # Property check across varied box sizes: if no font fits, total_height matches min_font_size
    texts = (
        "Ngắn",
        "Đây là một đoạn thoại tiếng Việt vừa phải",
        "Lời thoại cực kỳ dài không thể nào nhét lọt vào trong một ô nhỏ xíu được đâu anh ơi",
    )
    for w in (50, 90, 140, 220):
        for h in (30, 60, 110):
            for txt in texts:
                chosen = fit_vietnamese_text(
                    txt, max_width=w, max_height=h, min_font_size=11, max_font_size=22
                )
                min_only = fit_vietnamese_text(
                    txt, max_width=w, max_height=h, min_font_size=11, max_font_size=11
                )
                fits = chosen.total_height <= max(16, h) and chosen.max_line_width <= max(16, w)
                if not fits:
                    assert chosen.font_size == 11
                    assert chosen.total_height <= min_only.total_height
