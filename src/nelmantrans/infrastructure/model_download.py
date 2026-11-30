"""Download the comic-text-detector ONNX model: streamed, SHA-256 verified, atomically installed."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile

import httpx

MODEL_URL = (
    "https://github.com/zyddnys/manga-image-translator/releases/download/"
    "beta-0.3/comictextdetector.pt.onnx"
)
MODEL_SIZE = 94669756
MODEL_SHA256 = "1a86ace74961413cbd650002e7bb4dcec4980ffa21b2f19b86933372071d718f"

_CHUNK = 1024 * 1024


class ModelDownloadError(RuntimeError):
    """Download failed, was cancelled, or produced bytes with the wrong hash."""


def download_model(
    dest: Path,
    *,
    url: str = MODEL_URL,
    sha256: str = MODEL_SHA256,
    client: httpx.Client | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> Path:
    """Fetch url into dest; dest only ever appears complete and verified."""
    part: Path | None = None
    own_client = client is None
    http = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0, read=60.0))
    digest = hashlib.sha256()

    def check_cancelled() -> None:
        if is_cancelled is not None and is_cancelled():
            raise ModelDownloadError("Đã hủy tải model")

    try:
        check_cancelled()
        dest.parent.mkdir(parents=True, exist_ok=True)
        # The OS reclaims the streamed bytes if the app exits during a stalled read.
        with TemporaryFile(dir=dest.parent) as download, http.stream("GET", url) as response:
            if response.status_code != 200:
                raise ModelDownloadError(f"HTTP {response.status_code} khi tải model")
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            for chunk in response.iter_bytes(_CHUNK):
                check_cancelled()
                download.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if on_progress is not None:
                    on_progress(done, total or done)
            check_cancelled()
            if digest.hexdigest() != sha256:
                raise ModelDownloadError("Model tải về bị lỗi (SHA-256 không khớp)")

            download.seek(0)
            with NamedTemporaryFile(
                mode="wb", dir=dest.parent, prefix=f"{dest.name}-", suffix=".part", delete=False,
            ) as verified:
                part = Path(verified.name)
                while chunk := download.read(_CHUNK):
                    check_cancelled()
                    verified.write(chunk)
            check_cancelled()
            os.replace(part, dest)
        return dest
    except httpx.HTTPError as exc:
        raise ModelDownloadError(f"Lỗi mạng khi tải model: {type(exc).__name__}") from exc
    except OSError as exc:
        raise ModelDownloadError(
            "Không thể lưu model. Hãy kiểm tra dung lượng và quyền ghi"
        ) from exc
    finally:
        if part is not None:
            with suppress(OSError):
                part.unlink(missing_ok=True)
        if own_client:
            http.close()
