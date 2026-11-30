"""Unit tests for natural sorting of local manga page filenames."""

from __future__ import annotations

from pathlib import Path

from nelmantrans.composition.main import load_images_from_dir


def test_load_images_from_dir_uses_natural_numeric_sort(tmp_path: Path) -> None:
    names = ["10.png", "2.jpg", "1.png", "11.webp", "3.jpeg"]
    for name in names:
        (tmp_path / name).write_bytes(name.encode("utf-8"))
    imgs = load_images_from_dir(tmp_path)
    assert [b.decode("utf-8") for b in imgs] == [
        "1.png",
        "2.jpg",
        "3.jpeg",
        "10.png",
        "11.webp",
    ]

    sub = tmp_path / "prefixed"
    sub.mkdir()
    for name in ["page_10.png", "page_2.png", "page_1.png", "001_cover.jpg", "credits.png"]:
        (sub / name).write_bytes(name.encode("utf-8"))
    imgs_sub = load_images_from_dir(sub)
    assert [b.decode("utf-8") for b in imgs_sub] == [
        "001_cover.jpg",
        "credits.png",
        "page_1.png",
        "page_2.png",
        "page_10.png",
    ]
