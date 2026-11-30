"""Pure startup dependency checks: which warnings a user should see for their chosen backend."""

from __future__ import annotations

from pathlib import Path

AGY_MISSING_TITLE = "Chưa cài Antigravity CLI (agy)"
AGY_MISSING_MESSAGE = (
    "Phương thức dịch nâng cao này cần lệnh 'agy' trên PATH. Cài agy rồi mở lại ứng dụng, "
    "hoặc chuyển về Gemini API trong Cài đặt → Dịch."
)
MODEL_MISSING_TITLE = "Thiếu model nhận diện chữ"


def startup_warnings(
    *,
    backend: str,
    model_present: bool,
    cli_present: bool,
    model_path: Path,
    model_auto_download: bool = False,
) -> tuple[tuple[str, str], ...]:
    """Return (title, message) warnings; agy is only required when it is the active backend."""
    warnings: list[tuple[str, str]] = []
    if not model_present and not model_auto_download:
        warnings.append((
            MODEL_MISSING_TITLE,
            f"Không tìm thấy ONNX model tại {model_path}. Đặt comictextdetector.pt.onnx vào đó "
            "hoặc đặt biến môi trường NELMANTRANS_MODEL_PATH.",
        ))
    if backend == "agy_cli" and not cli_present:
        warnings.append((AGY_MISSING_TITLE, AGY_MISSING_MESSAGE))
    return tuple(warnings)
