"""Local text detector, bubble detector, and Set-of-Mark annotator adapters."""

from nelmantrans.infrastructure.detectors.bubble_detector import (
    BubbleOwnership,
    LocalBubbleDetector,
    compute_disjoint_bubble_ownership,
    estimate_bubble_background,
)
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
    "BubbleOwnership",
    "ComicTextDetectorConfig",
    "ComicTextDetectorOnnx",
    "FileSomAnnotator",
    "LocalBubbleDetector",
    "annotate_som",
    "compute_disjoint_bubble_ownership",
    "compute_som_badge_rect",
    "estimate_bubble_background",
]
