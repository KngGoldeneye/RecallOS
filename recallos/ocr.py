"""Local OCR through Windows OCR, Apple Vision or Tesseract."""

import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image

# A 4K screen full of text takes over a minute, and several times that on a slow computer.
TIMEOUT = 900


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
    # Windows OCR is the fallback: it misreads codes, for example "seat 21A" as "seat 2 IA".
    if sys.platform == "win32" and not tesseract_path():
        try:
            _windows_engine()
            return "windows"
        except OcrError:
            pass
    return "tesseract"


def tesseract_path() -> str | None:
    if found := shutil.which("tesseract"):
        return found
    # The Windows installer does not add itself to PATH.
    for base in ("ProgramFiles", "LOCALAPPDATA"):
        for folder in ("Tesseract-OCR", "Programs/Tesseract-OCR"):
            path = Path(os.environ.get(base, "")) / folder / "tesseract.exe"
            if path.is_file():
                return str(path)
    return None


def problem(choice: str) -> str:
    """Why text cannot be read, or ''."""
    name = engine(choice)
    if name == "tesseract" and not tesseract_path():
        return "Tesseract is not installed (see README)"
    if name == "windows":
        try:
            _windows_engine()
        except OcrError as e:
            return str(e)
    return ""


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG", compress_level=1)
    return buffer.getvalue()


def read(image: Image.Image, choice: str = "auto", language: str = "eng",
         scale: float = 1.0) -> str:
    """The text in a picture of a screen with this display scaling (1.5 = 150%)."""
    image = _enlarge(image, scale)
    name = engine(choice)
    if name == "windows":
        text = _windows(image)
    else:
        text = _apple(image) if name == "apple" else _tesseract(image, language)
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if any(c.isalnum() for c in line))


def _enlarge(image: Image.Image, scale: float) -> Image.Image:
    """Bring text to the size it has at 200%: at 100% it is too small to be read well."""
    if scale >= 2:
        return image
    factor = 2 / scale
    return image.resize((round(image.width * factor), round(image.height * factor)),
                        Image.LANCZOS)


def _tesseract(image: Image.Image, language: str) -> str:
    exe = tesseract_path()
    if not exe:
        raise OcrError("Tesseract is not installed")
    image = image.convert("L")
    try:
        done = subprocess.run(
            [exe, "stdin", "stdout", "-l", language],
            input=png_bytes(image), capture_output=True, timeout=TIMEOUT,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # stay light in the background
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
        )
    except subprocess.TimeoutExpired as e:
        raise OcrError("Tesseract timed out") from e
    if done.returncode:
        raise OcrError(done.stderr.decode(errors="replace").strip() or "Tesseract failed")
    return done.stdout.decode(errors="replace")


def _windows_engine():
    try:
        from winrt.windows.media.ocr import OcrEngine
    except ImportError as e:
        raise OcrError("Windows OCR needs Windows 10 or later and the winrt packages") from e
    found = OcrEngine.try_create_from_user_profile_languages()
    if found is None:
        raise OcrError("Windows has no OCR for your languages; add one under Settings > Time &"
                       " language > Language & region, or install Tesseract")
    return found


def _windows(image: Image.Image) -> str:
    recognizer = _windows_engine()
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    limit = OcrEngine.max_image_dimension
    image = image.convert("RGBA")
    if max(image.size) > limit:
        image.thumbnail((limit, limit))
    writer = DataWriter()
    writer.write_bytes(image.tobytes("raw", "BGRA"))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, image.width, image.height)
    try:
        result = recognizer.recognize_async(bitmap).get()
    except OSError as e:
        raise OcrError(f"Windows OCR failed: {e}") from e
    return "\n".join(line.text for line in result.lines)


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
