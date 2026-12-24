"""Local OCR through Apple Vision (macOS) or Tesseract."""

import io
import os
import shutil
import subprocess
import sys

from PIL import Image


class OcrError(Exception):
    pass


def engine(choice: str) -> str:
    if choice != "auto":
        return choice
    if sys.platform == "darwin":
        try:
            import Vision  # noqa: F401
            return "apple"
        except ImportError:
            pass
    return "tesseract"


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG", compress_level=1)
    return buffer.getvalue()


def read(image: Image.Image, choice: str = "auto", language: str = "eng") -> str:
    text = _apple(image) if engine(choice) == "apple" else _tesseract(image, language)
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if any(c.isalnum() for c in line))


def _tesseract(image: Image.Image, language: str) -> str:
    exe = shutil.which("tesseract")
    if not exe:
        raise OcrError("Tesseract is not installed")
    image = image.convert("L")
    if image.width <= 2000:  # normal-density screen: text is too small for Tesseract
        image = image.resize((image.width * 2, image.height * 2), Image.LANCZOS)
    try:
        done = subprocess.run(
            [exe, "stdin", "stdout", "-l", language],
            input=png_bytes(image), capture_output=True, timeout=120,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # stay light in the background
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as e:
        raise OcrError("Tesseract timed out") from e
    if done.returncode:
        raise OcrError(done.stderr.decode(errors="replace").strip() or "Tesseract failed")
    return done.stdout.decode(errors="replace")


def _apple(image: Image.Image) -> str:
    try:
        import Vision
        from Foundation import NSData
    except ImportError as e:
        raise OcrError("Apple Vision needs macOS and pyobjc-framework-Vision") from e
    png = png_bytes(image)
    data = NSData.dataWithBytes_length_(png, len(png))
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        raise OcrError(f"Apple Vision failed: {error}")
    return "\n".join(
        str(found.topCandidates_(1)[0].string()) for found in request.results() or []
        if found.topCandidates_(1))
