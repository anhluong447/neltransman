"""First-run model download: verified, atomic, cancellable; detector picks it up afterwards."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from nelmantrans.infrastructure.detectors import ComicTextDetectorConfig, ComicTextDetectorOnnx
from nelmantrans.infrastructure.model_download import (
    MODEL_SHA256,
    MODEL_SIZE,
    MODEL_URL,
    ModelDownloadError,
    download_model,
)

_PAYLOAD = b"onnx-bytes" * 300_000  # ~3 MB → several 1 MiB chunks


def _client(status: int = 200, body: bytes = _PAYLOAD) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"Content-Length": str(len(body))})

    return httpx.Client(transport=httpx.MockTransport(handler))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_pinned_model_constants() -> None:
    assert MODEL_URL == (
        "https://github.com/zyddnys/manga-image-translator/releases/download/"
        "beta-0.3/comictextdetector.pt.onnx"
    )
    assert MODEL_SIZE == 94669756
    assert MODEL_SHA256 == "1a86ace74961413cbd650002e7bb4dcec4980ffa21b2f19b86933372071d718f"


def test_download_writes_verified_file_and_reports_progress(tmp_path: Path) -> None:
    dest = tmp_path / "models" / "m.onnx"
    calls: list[tuple[int, int]] = []
    with _client() as client:
        out = download_model(
            dest, sha256=_sha(_PAYLOAD), client=client,
            on_progress=lambda done, total: calls.append((done, total)),
        )
    assert out == dest
    assert dest.read_bytes() == _PAYLOAD
    assert not dest.with_name(dest.name + ".part").exists()
    assert calls[-1] == (len(_PAYLOAD), len(_PAYLOAD))
    assert len(calls) >= 2


def test_hash_mismatch_leaves_nothing(tmp_path: Path) -> None:
    dest = tmp_path / "m.onnx"
    with _client() as client, pytest.raises(ModelDownloadError):
        download_model(dest, sha256="0" * 64, client=client)
    assert list(tmp_path.iterdir()) == []


def test_http_error_leaves_nothing(tmp_path: Path) -> None:
    dest = tmp_path / "m.onnx"
    with _client(status=404, body=b"nope") as client, pytest.raises(ModelDownloadError):
        download_model(dest, sha256=_sha(b"nope"), client=client)
    assert list(tmp_path.iterdir()) == []


def test_cancel_mid_download_removes_partial(tmp_path: Path) -> None:
    dest = tmp_path / "m.onnx"
    seen: list[int] = []
    with _client() as client, pytest.raises(ModelDownloadError):
        download_model(
            dest, sha256=_sha(_PAYLOAD), client=client,
            on_progress=lambda done, total: seen.append(done),
            is_cancelled=lambda: bool(seen),
        )
    assert list(tmp_path.iterdir()) == []


def test_failed_download_keeps_existing_file(tmp_path: Path) -> None:
    dest = tmp_path / "m.onnx"
    dest.write_bytes(b"old")
    with _client() as client, pytest.raises(ModelDownloadError):
        download_model(dest, sha256="0" * 64, client=client)
    assert dest.read_bytes() == b"old"


def test_detector_fingerprint_refreshes_when_model_appears(tmp_path: Path) -> None:
    model = tmp_path / "comictextdetector.pt.onnx"
    detector = ComicTextDetectorOnnx(ComicTextDetectorConfig(model_path=model))
    missing_fp = detector.detector_fingerprint
    model.write_bytes(b"x" * 10)
    present_fp = detector.detector_fingerprint
    assert present_fp != missing_fp
    assert detector.detector_fingerprint == present_fp


def test_detector_error_while_model_missing_is_user_readable(tmp_path: Path) -> None:
    detector = ComicTextDetectorOnnx(
        ComicTextDetectorConfig(model_path=tmp_path / "comictextdetector.pt.onnx")
    )
    with pytest.raises(FileNotFoundError) as err:
        detector._ensure_session()
    assert "chưa sẵn sàng" in str(err.value)
