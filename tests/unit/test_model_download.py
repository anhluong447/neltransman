"""First-run model download: verified, atomic, cancellable; detector picks it up afterwards."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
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


def test_parallel_downloads_verify_their_own_partial_files(tmp_path: Path) -> None:
    dest = tmp_path / "m.onnx"

    def finish_another_download(done: int, total: int) -> None:
        if done == total:
            with _client(body=b"second") as second:
                download_model(dest, sha256=_sha(b"second"), client=second)

    with _client(body=b"first") as first:
        download_model(
            dest, sha256=_sha(b"first"), client=first, on_progress=finish_another_download,
        )
    assert dest.read_bytes() == b"first"
    assert list(tmp_path.iterdir()) == [dest]


def test_cancel_after_the_final_chunk_does_not_publish_the_file(tmp_path: Path) -> None:
    cancelled = False

    def cancel(done: int, total: int) -> None:
        nonlocal cancelled
        cancelled = done == total

    with _client(body=b"final") as client, pytest.raises(ModelDownloadError, match="hủy"):
        download_model(
            tmp_path / "m.onnx", sha256=_sha(b"final"), client=client,
            on_progress=cancel, is_cancelled=lambda: cancelled,
        )
    assert list(tmp_path.iterdir()) == []


def test_unwritable_destination_returns_download_error(tmp_path: Path) -> None:
    blocker = tmp_path / "models"
    blocker.write_bytes(b"existing file")
    with _client(body=b"model") as client, pytest.raises(ModelDownloadError, match="lưu model"):
        download_model(blocker / "m.onnx", sha256=_sha(b"model"), client=client)
    assert blocker.read_bytes() == b"existing file"


def test_process_exit_during_network_read_reclaims_the_partial_file(tmp_path: Path) -> None:
    script = """
import sys
import time
from pathlib import Path
import httpx
from nelmantrans.infrastructure.model_download import download_model

class StalledStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"x" * (1024 * 1024)
        time.sleep(60)

dest = Path(sys.argv[1])
marker = Path(sys.argv[2])
with httpx.Client(transport=httpx.MockTransport(
    lambda _: httpx.Response(200, stream=StalledStream())
)) as client:
    download_model(dest, client=client, on_progress=lambda *_: marker.touch())
"""
    dest = tmp_path / "models" / "m.onnx"
    marker = tmp_path / "chunk-written"
    # Kill the interpreter doing the work, not the Windows venv redirector.
    source = Path(__file__).resolve().parents[2] / "src"
    site_packages = Path(httpx.__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (source, site_packages)))}
    child = subprocess.Popen(
        [sys._base_executable, "-c", script, str(dest), str(marker)], env=env,
    )
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.is_file(), "child never wrote the first model chunk"
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert list(dest.parent.iterdir()) == []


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
