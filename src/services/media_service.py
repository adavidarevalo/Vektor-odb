"""Fotos adjuntas a los casos: validación, redimensionado seguro y guardado en la carpeta del caso.

Reglas:
  * Sólo JPEG, PNG y WebP, reconocidos por su contenido (los primeros bytes), no por la extensión.
  * Archivo de entrada de hasta 25 MB y como mucho 60 megapíxeles: el tamaño se lee de la cabecera
    ANTES de decodificar, así una imagen «bomba» no llena la memoria.
  * El lado mayor se reduce a 1600 px manteniendo la proporción. Se guarda como JPEG (calidad 85);
    un PNG/WebP con transparencia se guarda como PNG para no perderla.
  * Al re-codificar se descartan los metadatos EXIF (incluida la ubicación GPS del teléfono). Lo útil
    (medidas, tamaño, nombre original y huella SHA-256) queda en `chat_attachments`.
  * Destino: `<carpeta de fotos>/<case_id>/<uuid>.<ext>`. La ruta guardada es relativa y siempre se
    resuelve y comprueba dentro de la carpeta de fotos (nada de `../`). Se escribe en un archivo
    temporal y se renombra al final: nunca queda una foto a medias.

Usa QImage (PySide6, que la app ya trae); no necesita QApplication.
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
    """La imagen no se acepta (tipo, tamaño, archivo dañado o ruta inválida). El mensaje es para el usuario."""


def sniff_mime(data: bytes) -> MimeType | None:
    """Tipo real por la firma del archivo."""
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
    """Valida y re-codifica una imagen en memoria (sin EXIF, lado mayor ≤ 1600 px)."""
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
    reader.setAutoTransform(True)              # respeta la orientación del teléfono antes de quitar el EXIF
    size = reader.size()
    if not size.isValid() or size.width() <= 0 or size.height() <= 0:
        raise MediaError("La imagen está dañada o no se puede leer.")
    if size.width() * size.height() > MAX_PIXELS:
        raise MediaError(f"La imagen es demasiado grande ({size.width()}×{size.height()} px).")
    longest = max(size.width(), size.height())
    if longest > MAX_SIDE_PX:
        # Decodificar ya reducida ahorra memoria con fotos de 48 MP.
        scale = MAX_SIDE_PX / longest
        reader.setScaledSize(QSize(max(1, round(size.width() * scale)), max(1, round(size.height() * scale))))
    image = reader.read()
    if image.isNull():
        raise MediaError(f"La imagen está dañada o no se puede leer ({reader.errorString()}).")
    if max(image.width(), image.height()) > MAX_SIDE_PX:     # setScaledSize no aplica tras rotar en algunos casos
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
    """Guarda y recupera las fotos de los casos."""

    def __init__(self, db: Database, root: Path) -> None:
        self._db = db
        self.root = Path(root)

    def resolve(self, relative: str) -> Path:
        """Ruta absoluta de una foto guardada; rechaza cualquier ruta fuera de la carpeta de fotos."""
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
        """Imagen pegada desde el portapapeles (Ctrl+V)."""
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
        """Borra una foto que todavía no se envió (registro y archivo)."""
        removed = self._db.delete_attachment(attachment_id)
        if removed is None:
            return False
        try:
            self.resolve(removed.file_path).unlink(missing_ok=True)
        except MediaError:
            pass
        return True


    def purge(self, case_id: int, relative_paths: list[str]) -> int:
        """Quita del disco las fotos de un caso borrado y su carpeta si quedó vacía."""
        removed = 0
        for relative in relative_paths:
            try:
                path = self.resolve(relative)
                if path.exists():
                    path.unlink()
                    removed += 1
            except (MediaError, OSError):
                log.warning("No se pudo borrar una foto del caso #%s", case_id)
        folder = self.root / str(case_id)
        try:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass
        return removed


def media_root(data_dir: Path) -> Path:
    return Path(data_dir) / "cases_media"
