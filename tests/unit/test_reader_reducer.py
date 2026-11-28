"""Pure MVI unit tests for the manga reader reducer (no Qt required)."""

from __future__ import annotations

from nelmantrans.application.dtos import JobPriority, TranslatedPageArtifact
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    GlossaryCategory,
    GlossaryEntry,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.presentation.reader.effects import (
    EditBoxEffect,
    ShowToastEffect,
    SwitchChapterSchedulerEffect,
    TranslatePageEffect,
)
from nelmantrans.presentation.reader.intents import (
    EditBoxIntent,
    GlossaryLoadedIntent,
    LoadChapterIntent,
    NextPageIntent,
    PageTranslationCompletedIntent,
    PageTranslationFailedIntent,
    PrevPageIntent,
    RetranslateCurrentPageIntent,
    SetPeekOriginalIntent,
    SwitchModeIntent,
    ToggleSidebarIntent,
)
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import PageStatus, ReaderMode, ReaderState


def test_load_chapter_schedules_high_and_two_prefetch_pages() -> None:
    s0 = ReaderState()
    s1, fx1 = reduce_reader(
        s0,
        LoadChapterIntent(
            series_id="s1",
            series_title="Manga A",
            chapter_id="c1",
            chapter_label="Ch. 1",
            page_images=(b"p0", b"p1", b"p2", b"p3"),
        ),
    )

    assert s1.current_index == 0
    assert s1.pages[0].status == PageStatus.TRANSLATING
    assert s1.pages[1].status == PageStatus.TRANSLATING
    assert s1.pages[2].status == PageStatus.TRANSLATING
    assert s1.pages[3].status == PageStatus.IDLE

    assert any(isinstance(e, SwitchChapterSchedulerEffect) and e.chapter_id == "c1" for e in fx1)
    tr_effects = [e for e in fx1 if isinstance(e, TranslatePageEffect)]
    assert [(e.page_index, e.priority) for e in tr_effects] == [
        (0, JobPriority.HIGH),
        (1, JobPriority.PREFETCH),
        (2, JobPriority.PREFETCH),
    ]


def test_navigation_peek_sidebar_edit_and_retranslate_transitions() -> None:
    s0, _ = reduce_reader(
        ReaderState(),
        LoadChapterIntent("s1", "Manga", "c1", "Ch.1", (b"p0", b"p1")),
    )

    # Complete page 0 (including detected boxes & dimensions for bubble hit-testing)
    det_box = DetectedBox(id=1, bbox=BoundingBox(20, 30, 80, 90))
    art0 = TranslatedPageArtifact(
        page_hash=s0.pages[0].page_hash,
        rendered_image_bytes=b"tr-p0",
        detection=DetectionOutput(boxes=(det_box,), image_width=400, image_height=600),
        translation=PageTranslationResult(
            page_hash=s0.pages[0].page_hash,
            boxes=(TranslatedBox(id=1, box_type=TextBoxType.DIALOGUE, src="jp", vi="Xin chào"),),
            summary="Mở đầu",
        ),
    )
    s1, _ = reduce_reader(s0, PageTranslationCompletedIntent(0, art0))
    assert s1.pages[0].status == PageStatus.READY
    assert s1.pages[0].detected_boxes == (det_box,)
    assert s1.pages[0].image_size == (400, 600)
    assert s1.chapter_summary == "Mở đầu"

    # Peek original & sidebar
    s2, _ = reduce_reader(s1, SetPeekOriginalIntent(True))
    assert s2.peek_original is True
    s3, _ = reduce_reader(s2, ToggleSidebarIntent())
    assert s3.sidebar_open is True

    # Manual edit emits EditBoxEffect
    s4, fx_edit = reduce_reader(s3, EditBoxIntent(0, 1, "Chào cậu"))
    assert len(fx_edit) == 1
    assert isinstance(fx_edit[0], EditBoxEffect)
    assert fx_edit[0].new_vi_text == "Chào cậu"

    # Retranslate Pro emits high_quality=True
    s5, fx_re = reduce_reader(s4, RetranslateCurrentPageIntent())
    assert s5.pages[0].status == PageStatus.TRANSLATING
    tr_re = [e for e in fx_re if isinstance(e, TranslatePageEffect)]
    assert len(tr_re) == 1 and tr_re[0].high_quality is True and tr_re[0].force_retranslate is True

    # Next page resets peek_original, Prev page at 0 shows boundary toast
    s6, _ = reduce_reader(s5, NextPageIntent())
    assert s6.current_index == 1
    assert s6.peek_original is False

    s7, fx_prev = reduce_reader(s1, PrevPageIntent())
    assert s7.current_index == 0
    assert any(isinstance(e, ShowToastEffect) for e in fx_prev)


def test_background_prefetch_failure_is_silent_while_current_page_failure_toasts() -> None:
    s0, _ = reduce_reader(
        ReaderState(),
        LoadChapterIntent("s1", "Manga", "c1", "Ch.1", (b"p0", b"p1")),
    )

    # Prefetch error on page 1 -> no toast
    s1, fx1 = reduce_reader(s0, PageTranslationFailedIntent(1, "network"))
    assert s1.pages[1].status == PageStatus.ERROR
    assert not any(isinstance(e, ShowToastEffect) for e in fx1)

    # Error on visible page 0 -> emits toast
    s2, fx2 = reduce_reader(s1, PageTranslationFailedIntent(0, "timeout"))
    assert s2.pages[0].status == PageStatus.ERROR
    assert any(isinstance(e, ShowToastEffect) for e in fx2)

    # Switch to double mode & update glossary
    s3, _ = reduce_reader(s2, SwitchModeIntent(ReaderMode.DOUBLE))
    assert len(s3.visible_pages) == 2
    s4, _ = reduce_reader(
        s3,
        GlossaryLoadedIntent(
            (GlossaryEntry(src="麻美", vi="Asami", category=GlossaryCategory.CHARACTER),)
        ),
    )
    assert len(s4.glossary) == 1


def _find_large_bytes(obj: object, limit: int = 65536) -> list[int]:
    sizes: list[int] = []
    if isinstance(obj, bytes):
        if len(obj) > limit:
            sizes.append(len(obj))
    elif isinstance(obj, (tuple, list, set)):
        for x in obj:
            sizes.extend(_find_large_bytes(x, limit))
    elif isinstance(obj, dict):
        for v in obj.values():
            sizes.extend(_find_large_bytes(v, limit))
    elif hasattr(obj, "__dataclass_fields__"):
        for k in obj.__dataclass_fields__:
            sizes.extend(_find_large_bytes(getattr(obj, k), limit))
    return sizes


def test_reader_state_keeps_no_large_bytes_and_ignores_stale_chapter_events() -> None:
    from nelmantrans.presentation.reader.image_store import PageImageStore

    img_store = PageImageStore(max_bytes=120_000)
    big = b"A" * 80_000
    big2 = b"B" * 80_000
    img_store.put_original("h1", big)
    img_store.put_original("h2", big2)
    # h1 evicted due to 120KB byte cap
    assert img_store.get_original("h1") is None
    assert img_store.get_original("h2") == big2

    s0, _ = reduce_reader(
        ReaderState(),
        LoadChapterIntent("s1", "Manga", "cA", "Ch.1", (big,)),
    )
    assert _find_large_bytes(s0) == []

    # Switch to chapter B, then receive stale completion/failure from chapter A
    s1, _ = reduce_reader(
        s0,
        LoadChapterIntent("s1", "Manga", "cB", "Ch.2", (big,)),
    )
    assert s1.chapter_id == "cB"
    s2, fx_err = reduce_reader(
        s1,
        PageTranslationFailedIntent(0, "old error", chapter_id="cA", generation=1),
    )
    assert s2 == s1
    assert fx_err == ()
    assert s2.pages[0].status == PageStatus.TRANSLATING
