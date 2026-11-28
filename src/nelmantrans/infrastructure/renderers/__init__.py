"""Image rendering adapters for Vietnamese manga typesetting."""

from nelmantrans.infrastructure.renderers.adaptive_renderer import (
    AdaptiveRendererConfig,
    FittedTextLayout,
    OpenCvPillowRenderer,
    fit_vietnamese_text,
)

__all__ = [
    "AdaptiveRendererConfig",
    "FittedTextLayout",
    "OpenCvPillowRenderer",
    "fit_vietnamese_text",
]
