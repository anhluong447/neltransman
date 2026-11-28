"""Composition Root wiring infrastructure adapters into application use cases and MVI stores."""

from __future__ import annotations

import os
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    RetranslatePageUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.infrastructure.catalog import MangaDexApiClient, MangaDexClientConfig
from nelmantrans.infrastructure.detectors import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
    FileSomAnnotator,
)
from nelmantrans.infrastructure.renderers import OpenCvPillowRenderer
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.infrastructure.translators import AgyCliTranslator, AgyTranslatorConfig
from nelmantrans.presentation.app import AppSettings, AppState, AppStore
from nelmantrans.presentation.reader.state import ReaderState
from nelmantrans.presentation.reader.store import ReaderStore

_REPO_ROOT = Path(__file__).resolve().parents[3]


def resolve_default_data_dir(*, repo_root: Path | None = None) -> Path:
    """Resolve user-writable data dir (preserves repo ./data in editable checkouts)."""
    env_dir = os.environ.get("NELMANTRANS_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    root = _REPO_ROOT if repo_root is None else Path(repo_root)
    if (root / "pyproject.toml").exists():
        return root / "data"
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
        return base / "NelManTrans"
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "nelmantrans"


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
        self.som_annotator = FileSomAnnotator(self.config.work_dir)
        self.translator = AgyCliTranslator(AgyTranslatorConfig(work_dir=self.config.work_dir))
        self.renderer = OpenCvPillowRenderer()

        self.translate_use_case = TranslatePageUseCase(
            detector=self.detector,
            som_annotator=self.som_annotator,
            translator=self.translator,
            renderer=self.renderer,
            translation_cache=self.repository,
            glossary_repo=self.repository,
            detection_cache=self.repository,
        )
        self.retranslate_use_case = RetranslatePageUseCase(self.translate_use_case)
        self.edit_box_use_case = EditBoxTranslationUseCase(
            detector=self.detector,
            renderer=self.renderer,
            translation_cache=self.repository,
            detection_cache=self.repository,
        )
        self.glossary_use_case = UpdateGlossaryUseCase(self.repository)
        self.search_use_case = SearchMangaUseCase(self.catalog)
        self.detail_use_case = GetMangaDetailUseCase(self.catalog, self.repository)
        self.load_chapter_use_case = LoadRemoteChapterUseCase(self.catalog)
        self.library_use_case = ManageLibraryUseCase(self.repository)

        saved_raw = self.repository.get_app_settings()
        initial_settings = AppSettings(
            default_source_language=saved_raw.get("default_source_language", "all"),
            prefer_high_quality=saved_raw.get("prefer_high_quality", "0") == "1",
            default_reader_mode=saved_raw.get("default_reader_mode", "single"),
        )

        self.scheduler = PrefetchScheduler(self.translate_use_case)
        self.reader_store = ReaderStore(
            scheduler=self.scheduler,
            edit_box_use_case=self.edit_box_use_case,
            glossary_use_case=self.glossary_use_case,
            ui_invoker=ui_invoker,
            initial_state=ReaderState(prefer_high_quality=initial_settings.prefer_high_quality),
        )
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
                }
            ),
            direction_getter=self.repository.get_series_reading_direction,
            direction_saver=self.repository.save_series_reading_direction,
        )
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.app_store.shutdown(wait=True)
        self.reader_store.shutdown(wait=True)
        self.scheduler.shutdown(wait=True)
        self.translator.close()
        self.catalog.close()
        self.repository.close()
