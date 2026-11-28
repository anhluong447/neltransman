"""Local text detector and Set-of-Mark annotator adapters."""

from nelmantrans.infrastructure.detectors.comic_text_detector import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
)
from nelmantrans.infrastructure.detectors.som_annotator import (
    FileSomAnnotator,
    annotate_som,
    compute_som_badge_rect,
)

__all__ = [
    "ComicTextDetectorConfig",
    "ComicTextDetectorOnnx",
    "FileSomAnnotator",
    "annotate_som",
    "compute_som_badge_rect",
]
