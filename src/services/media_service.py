"""Photos attached to cases: validation, safe resizing and storage in the case folder.

Rules:
  * Only JPEG, PNG and WebP, recognized by their content (the first bytes), not by extension.
  * Input file up to 25 MB and at most 60 megapixels: the size is read from the header
    BEFORE decoding, so a "bomb" image does not fill the memory.
  * The longer side is reduced to 1600 px keeping the ratio. Saved as JPEG (quality 85);
    a PNG/WebP with transparency is saved as PNG so as not to lose it.
  * Re-encoding discards the EXIF metadata (including the phone's GPS location). The useful part
    (dimensions, size, original name and SHA-256 hash) is kept in `chat_attachments`.
  * Destination: `<photo folder>/<case_id>/<uuid>.<ext>`. The stored path is relative and is always
    resolved and checked inside the photo folder (no `../`). It is written to a temporary
    file and renamed at the end: a half-written photo is never left behind.

Uses QImage (PySide6, already shipped with the app); needs no QApplication.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QImageWriter

from ..models.workshop_case import ChatAttachment
from ..storage.database import Database

log = logging.getLogger(__name__)

MimeType = Literal["image/jpeg", "image/png", "image/webp"]

MAX_INPUT_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 60_000_000
MAX_SIDE_PX = 1600
JPEG_QUALITY = 85
MAX_CAPTION = 300
_EXTENSIONS: dict[str, str] = {"image/jpeg": "jpg", "image/png": "png"}


class MediaError(ValueError):
    """The image is not accepted (type, size, damaged file or invalid path). The message is for the user."""


def sniff_mime(data: bytes) -> MimeType | None:
    """Real type from the file signature."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


@dataclass(frozen=True)
class ProcessedImage:
    data: bytes
    mime_type: MimeType
    width: int
    height: int


def process_image(data: bytes) -> ProcessedImage:
    """Validate and re-encode an image in memory (no EXIF, longer side ≤ 1600 px)."""
    if not data:
        raise MediaError("El archivo está vacío.")
    if len(data) > MAX_INPUT_BYTES:
        raise MediaError(f"La imagen pesa {len(data) / 1e6:.1f} MB; el máximo es {MAX_INPUT_BYTES // 1_000_000} MB.")
    mime = sniff_mime(data)
    if mime is None:
        raise MediaError("Formato no admitido: usa una foto JPEG, PNG o WebP.")
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, {"image/jpeg": b"jpeg", "image/png": b"png", "image/webp": b"webp"}[mime])
    reader.setAutoTransform(True)              # honors the phone's orientation before removing the EXIF
    size = reader.size()
    if not size.isValid() or size.width() <= 0 or size.height() <= 0:
        raise MediaError("La imagen está dañada o no se puede leer.")
    if size.width() * size.height() > MAX_PIXELS:
        raise MediaError(f"La imagen es demasiado grande ({size.width()}×{size.height()} px).")
    longest = max(size.width(), size.height())
    if longest > MAX_SIDE_PX:
        # Decoding already reduced saves memory with 48 MP photos.
        scale = MAX_SIDE_PX / longest
        reader.setScaledSize(QSize(max(1, round(size.width() * scale)), max(1, round(size.height() * scale))))
    image = reader.read()
    if image.isNull():
        raise MediaError(f"La imagen está dañada o no se puede leer ({reader.errorString()}).")
    if max(image.width(), image.height()) > MAX_SIDE_PX:     # setScaledSize does not apply after rotating in some cases
        image = image.scaled(MAX_SIDE_PX, MAX_SIDE_PX, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    keep_alpha = image.hasAlphaChannel() and mime != "image/jpeg"
    out_mime: MimeType = "image/png" if keep_alpha else "image/jpeg"
    if not keep_alpha:
        image = image.convertToFormat(QImage.Format.Format_RGB888)
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(out, b"png" if keep_alpha else b"jpeg")
    if not keep_alpha:
        writer.setQuality(JPEG_QUALITY)
    if not writer.write(image):
        raise MediaError(f"No se pudo comprimir la imagen ({writer.errorString()}).")
    return ProcessedImage(bytes(out.data().data()), out_mime, image.width(), image.height())


class MediaService:
    """Stores and retrieves the photos of the cases."""

    def __init__(self, db: Database, root: Path) -> None:
        self._db = db
        self.root = Path(root)

    def resolve(self, relative: str) -> Path:
        """Absolute path of a stored photo; rejects any path outside the photo folder."""
        root = self.root.resolve()
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or path == root:
            raise MediaError("Ruta de imagen inválida.")
        return path

    def _case_dir(self, case_id: int) -> Path:
        if not isinstance(case_id, int) or case_id <= 0:
            raise MediaError("Caso inválido.")
        folder = self.root / str(case_id)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        return folder

    def store_bytes(self, case_id: int, data: bytes, original_name: str = "", caption: str = "") -> ChatAttachment:
        if self._db.get_case(case_id) is None:
            raise MediaError(f"El caso #{case_id} no existe.")
        image = process_image(data)
        folder = self._case_dir(case_id)
        name = f"{uuid.uuid4().hex}.{_EXTENSIONS[image.mime_type]}"
        relative = f"{case_id}/{name}"
        target = self.resolve(relative)
        tmp = folder / f".{name}.tmp"
        try:
            tmp.write_bytes(image.data)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        attachment_id = self._db.add_attachment(
            case_id, relative, image.mime_type, image.width, image.height, len(image.data),
            hashlib.sha256(image.data).hexdigest(), Path(original_name).name[:200], caption.strip()[:MAX_CAPTION])
        return self._db.get_attachments([attachment_id])[0]

    def store_file(self, case_id: int, path: str | os.PathLike[str], caption: str = "") -> ChatAttachment:
        source = Path(path)
        if not source.is_file():
            raise MediaError(f"No existe el archivo {source.name or source}.")
        if source.stat().st_size > MAX_INPUT_BYTES:
            raise MediaError(f"La imagen pesa {source.stat().st_size / 1e6:.1f} MB; "
                             f"el máximo es {MAX_INPUT_BYTES // 1_000_000} MB.")
        return self.store_bytes(case_id, source.read_bytes(), source.name, caption)

    def store_qimage(self, case_id: int, image: QImage, caption: str = "") -> ChatAttachment:
        """Image pasted from the clipboard (Ctrl+V)."""
        if image.isNull():
            raise MediaError("El portapapeles no tiene una imagen.")
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not QImageWriter(buffer, b"png").write(image):
            raise MediaError("No se pudo leer la imagen del portapapeles.")
        return self.store_bytes(case_id, bytes(buffer.data().data()), "portapapeles.png", caption)

    def read(self, attachment: ChatAttachment) -> bytes:
        return self.resolve(attachment.file_path).read_bytes()

    def base64(self, attachment: ChatAttachment) -> str:
        return base64.b64encode(self.read(attachment)).decode("ascii")

    def discard(self, attachment_id: int) -> bool:
        """Delete a photo that has not been sent yet (record and file)."""
        removed = self._db.delete_attachment(attachment_id)
        if removed is None:
            return False
        try:
            self.resolve(removed.file_path).unlink(missing_ok=True)
        except MediaError:
            pass
        return True


    def purge(self, case_id: int, relative_paths: list[str]) -> int:
        """Remove a deleted case's photos from disk, and its folder if left empty."""
        removed = 0
        for relative in relative_paths:
            try:
                path = self.resolve(relative)
                if path.exists():
                    path.unlink()
                    removed += 1
            except (MediaError, OSError):
                log.warning("Could not delete a photo of case #%s", case_id)
        folder = self.root / str(case_id)
        try:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass
        return removed


def media_root(data_dir: Path) -> Path:
    return Path(data_dir) / "cases_media"
