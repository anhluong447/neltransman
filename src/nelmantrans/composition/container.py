"""Composition Root wiring infrastructure adapters into application use cases and MVI stores."""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.diagnostic_context import log_event
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    RetranslatePageUseCase,
    TranslateBatchUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.composition.env_loader import load_gemini_env
from nelmantrans.composition.paths import resolve_default_data_dir as resolve_default_data_dir
from nelmantrans.infrastructure.catalog import MangaDexApiClient, MangaDexClientConfig
from nelmantrans.infrastructure.detectors import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
    FileSomAnnotator,
)
from nelmantrans.infrastructure.detectors.bubble_detector import LocalBubbleDetector
from nelmantrans.infrastructure.ocr import ChromeLensOcrAdapter
from nelmantrans.infrastructure.renderers import OpenCvPillowRenderer
from nelmantrans.infrastructure.renderers.font_registry import (
    DEFAULT_FONT_ID,
    get_font_options,
)
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.infrastructure.translators import (
    AgyCliTranslator,
    AgyTranslatorConfig,
    GeminiApiConfig,
    GeminiApiTranslator,
)
from nelmantrans.presentation.app import AppSettings, AppState, AppStore, ThemeMode
from nelmantrans.presentation.reader.state import ReaderState
from nelmantrans.presentation.reader.store import ReaderStore

_REPO_ROOT = Path(__file__).resolve().parents[3]
_LOG = logging.getLogger(__name__)


def resolve_default_model_path(*, repo_root: Path | None = None) -> Path:
    """Resolve detector ONNX path (env override -> checkout models/ -> user data dir models/)."""
    env_model = os.environ.get("NELMANTRANS_MODEL_PATH", "").strip()
    if env_model:
        return Path(env_model)
    root = _REPO_ROOT if repo_root is None else Path(repo_root)
    if (root / "pyproject.toml").exists():
        return root / "models" / "comictextdetector.pt.onnx"
    return resolve_default_data_dir(repo_root=root) / "models" / "comictextdetector.pt.onnx"


def resolve_or_create_bridge_token(work_dir: Path) -> str:
    """Return the persistent per-installation bridge token stored under work_dir."""
    work_dir.mkdir(parents=True, exist_ok=True)
    token_file = work_dir / "bridge_token.txt"
    if token_file.exists():
        existing = token_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    token = secrets.token_urlsafe(24)
    token_file.write_text(token, encoding="utf-8")
    return token


@dataclass(frozen=True)
class AppConfig:
    """Application runtime configuration."""

    db_path: Path = field(default_factory=lambda: resolve_default_data_dir() / "nelmantrans.db")
    work_dir: Path = field(default_factory=lambda: resolve_default_data_dir() / "work")
    cover_cache_dir: Path = field(default_factory=lambda: resolve_default_data_dir() / "covers")
    detector_model_path: Path = field(default_factory=resolve_default_model_path)
    bridge_host: str = "127.0.0.1"
    bridge_port: int = 18765


class AppContainer:
    """Owns concrete dependencies and ensures clean resource shutdown."""

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        ui_invoker: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self.config = config or AppConfig()
        self.config.work_dir.mkdir(parents=True, exist_ok=True)
        self.config.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.cover_cache_dir.mkdir(parents=True, exist_ok=True)

        self.repository = SqliteMangaRepository(self.config.db_path)
        self.catalog = MangaDexApiClient(
            MangaDexClientConfig(cover_cache_dir=self.config.cover_cache_dir)
        )
        self.detector = ComicTextDetectorOnnx(
            ComicTextDetectorConfig(model_path=self.config.detector_model_path)
        )
        self.bubble_detector = LocalBubbleDetector()
        self.som_annotator = FileSomAnnotator(self.config.work_dir)
        self.translator = AgyCliTranslator(AgyTranslatorConfig(work_dir=self.config.work_dir))
        self.ocr = ChromeLensOcrAdapter()
        self.gemini_env = load_gemini_env(
            repo_root=_REPO_ROOT, data_dir=self.config.db_path.parent
        )
        self.gemini_translator = GeminiApiTranslator(
            GeminiApiConfig(
                base_url=self.gemini_env.base_url,
                api_keys=self.gemini_env.api_keys,
                models_priority=self.gemini_env.models_priority,
                active_key_index=self.gemini_env.active_key_index,
            )
        )
        saved_raw = self.repository.get_app_settings()
        reading_direction = saved_raw.get("default_reading_direction", "auto")
        saved_backend = saved_raw.get("translation_backend", "ocr_gemini_api")
        if saved_backend not in ("agy_cli", "ocr_gemini_api"):
            saved_backend = "ocr_gemini_api"
        self._active_backend = saved_backend

        try:
            saved_ocr_batch = int(saved_raw.get("ocr_gemini_batch_size", "3"))
        except ValueError:
            saved_ocr_batch = 3
        if saved_ocr_batch not in (1, 3, 5):
            saved_ocr_batch = 3
        self._ocr_gemini_batch_size = saved_ocr_batch

        self.custom_fonts_dir = self.config.db_path.parent / "fonts"
        saved_font = saved_raw.get("render_font", DEFAULT_FONT_ID)
        self.renderer = OpenCvPillowRenderer(
            font_id=saved_font,
            custom_fonts_dir=self.custom_fonts_dir,
        )
        self._active_font_id = self.renderer.active_font_id

        self.translate_use_case = TranslatePageUseCase(
            detector=self.detector,
            som_annotator=self.som_annotator,
            translator=self.translator,
            renderer=self.renderer,
            translation_cache=self.repository,
            glossary_repo=self.repository,
            detection_cache=self.repository,
            ocr_port=self.ocr,
            ocr_cache=self.repository,
            text_translator=self.gemini_translator,
            backend_provider=self.get_active_backend,
            bubble_detector=self.bubble_detector,
        )
        self.translate_batch_use_case = TranslateBatchUseCase(
            detector=self.detector,
            som_annotator=self.som_annotator,
            translator=self.translator,
            renderer=self.renderer,
            translation_cache=self.repository,
            glossary_repo=self.repository,
            detection_cache=self.repository,
            ocr_port=self.ocr,
            ocr_cache=self.repository,
            text_translator=self.gemini_translator,
            backend_provider=self.get_active_backend,
            bubble_detector=self.bubble_detector,
            ocr_batch_size_provider=self.get_ocr_gemini_batch_size,
        )
        self.retranslate_use_case = RetranslatePageUseCase(self.translate_use_case)
        self.edit_box_use_case = EditBoxTranslationUseCase(
            detector=self.detector,
            renderer=self.renderer,
            translation_cache=self.repository,
            detection_cache=self.repository,
            backend_provider=self.get_active_backend,
        )
        self.glossary_use_case = UpdateGlossaryUseCase(self.repository)
        self.search_use_case = SearchMangaUseCase(self.catalog)
        self.detail_use_case = GetMangaDetailUseCase(self.catalog, self.repository)
        self.load_chapter_use_case = LoadRemoteChapterUseCase(self.catalog)
        self.library_use_case = ManageLibraryUseCase(self.repository)

        try:
            saved_gate = int(saved_raw.get("reader_gate_size", "1"))
        except ValueError:
            saved_gate = 1
        if saved_gate not in (0, 1, 5):
            saved_gate = 1

        initial_settings = AppSettings(
            default_source_language=saved_raw.get("default_source_language", "all"),
            prefer_high_quality=saved_raw.get("prefer_high_quality", "0") == "1",
            default_reader_mode=saved_raw.get("default_reader_mode", "single"),
            theme_mode=ThemeMode.from_saved(saved_raw.get("theme_mode")),
            default_reading_direction=(
                reading_direction if reading_direction in ("rtl", "ltr") else "auto"
            ),
            reduce_motion=saved_raw.get("reduce_motion", "0") == "1",
            translation_backend=saved_backend,
            reader_gate_size=saved_gate,
            ocr_gemini_batch_size=saved_ocr_batch,
        )

        self.scheduler = PrefetchScheduler(
            self.translate_use_case,
            batch_use_case=self.translate_batch_use_case,
        )
        initial_reader_batch = saved_ocr_batch if saved_backend == "ocr_gemini_api" else 5
        self.reader_store = ReaderStore(
            scheduler=self.scheduler,
            edit_box_use_case=self.edit_box_use_case,
            glossary_use_case=self.glossary_use_case,
            ui_invoker=ui_invoker,
            initial_state=ReaderState(
                prefer_high_quality=initial_settings.prefer_high_quality,
                batch_size=initial_reader_batch,
            ),
        )

        def _on_backend_changed(new_backend: str) -> None:
            self.set_active_backend(new_backend)
            self.scheduler.cancel_all()

        self.app_store = AppStore(
            search_use_case=self.search_use_case,
            detail_use_case=self.detail_use_case,
            load_chapter_use_case=self.load_chapter_use_case,
            library_use_case=self.library_use_case,
            glossary_use_case=self.glossary_use_case,
            reader_store=self.reader_store,
            ui_invoker=ui_invoker,
            initial_state=AppState(settings=initial_settings),
            settings_saver=lambda s: self.repository.save_app_settings(
                {
                    "default_source_language": s.default_source_language,
                    "prefer_high_quality": "1" if s.prefer_high_quality else "0",
                    "default_reader_mode": s.default_reader_mode,
                    "theme_mode": s.theme_mode.value,
                    "default_reading_direction": s.default_reading_direction,
                    "reduce_motion": "1" if s.reduce_motion else "0",
                    "translation_backend": s.translation_backend,
                    "reader_gate_size": str(s.reader_gate_size),
                    "ocr_gemini_batch_size": str(s.ocr_gemini_batch_size),
                    "render_font": self._active_font_id,
                }
            ),
            direction_getter=self.repository.get_series_reading_direction,
            direction_saver=self.repository.save_series_reading_direction,
            on_backend_changed=_on_backend_changed,
            on_ocr_batch_size_changed=self.set_ocr_gemini_batch_size,
        )
        self._closed = False

    def get_active_backend(self) -> str:
        return self._active_backend

    def set_active_backend(self, backend: str) -> None:
        self._active_backend = (
            "ocr_gemini_api" if backend == "ocr_gemini_api" else "agy_cli"
        )

    def get_ocr_gemini_batch_size(self) -> int:
        return self._ocr_gemini_batch_size

    def set_ocr_gemini_batch_size(self, batch_size: int) -> None:
        self._ocr_gemini_batch_size = batch_size if batch_size in (1, 3, 5) else 3

    @property
    def active_font_id(self) -> str:
        return self._active_font_id

    def get_font_options(self) -> tuple[tuple[str, str], ...]:
        return get_font_options(self.custom_fonts_dir)

    def set_active_font(
        self,
        font_id: str,
        *,
        on_updated: Callable[[], None] | None = None,
    ) -> str:
        resolved = self.renderer.set_font(font_id, custom_fonts_dir=self.custom_fonts_dir)
        self._active_font_id = resolved
        self.repository.save_app_settings({"render_font": resolved})
        self.reader_store.rerender_loaded_pages(self.renderer.render_page, on_updated=on_updated)
        return resolved

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        failures: list[Exception] = []
        for name, close in (
            ("app_store", self.app_store.shutdown),
            ("reader_store", self.reader_store.shutdown),
            ("scheduler", self.scheduler.shutdown),
            ("translator", self.translator.close),
            ("gemini_translator", self.gemini_translator.close),
            ("ocr", self.ocr.close),
            ("catalog", self.catalog.close),
            ("sqlite", self.repository.close),
        ):
            started = perf_counter()
            try:
                close()
            except Exception as exc:
                failures.append(exc)
                log_event(
                    _LOG, "shutdown.component_failed", level=logging.ERROR, exc_info=True,
                    component_name=name, duration_ms=round((perf_counter() - started) * 1000, 2),
                )
            else:
                log_event(
                    _LOG, "shutdown.component_closed", level=logging.INFO,
                    component_name=name, duration_ms=round((perf_counter() - started) * 1000, 2),
                )
        if failures:
            raise ExceptionGroup("Application cleanup failed", failures)
