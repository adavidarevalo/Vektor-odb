"""Casos de taller y fotos en el chat: cambiar de carro sin mezclar datos, validación de imágenes y
degradación cuando el modelo no tiene visión. Todo con el proveedor simulado (sin red ni tokens)."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from typing import Any

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QImageWriter
from vektor_obd.ai.base_provider import MAX_CONTEXT_IMAGES, CompletionResult, Message, TextCallback
from vektor_obd.ai.claude_client import _for_claude
from vektor_obd.ai.deepseek_client import DeepSeekClient
from vektor_obd.ai.kimi_client import KimiClient
from vektor_obd.ai.mock_provider import MockAIProvider
from vektor_obd.ai.offline_queue import OfflineQueue
from vektor_obd.ai.openai_compat import OpenAICompatibleClient
from vektor_obd.config import AIConfig, AIProviderName
from vektor_obd.services import media_service
from vektor_obd.services.case_manager import CaseError, CaseManager, checkpoint_from
from vektor_obd.services.media_service import MediaError, MediaService, process_image, sniff_mime
from vektor_obd.storage.database import Database

VIN_A = "KMHD84LF0GU000001"
VIN_B = "1HGCV2F3XLA012345"


def _encode(image: QImage, fmt: bytes) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert QImageWriter(buffer, fmt).write(image)
    return bytes(buffer.data().data())


def _photo(width: int = 4000, height: int = 3000, fmt: bytes = b"jpeg", color: tuple[int, int, int] = (180, 40, 40)
           ) -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(*color))
    return _encode(image, fmt)


def _with_exif(jpeg: bytes) -> bytes:
    """Inserta un segmento APP1/EXIF (con una «ubicación GPS») justo después del SOI."""
    payload = b"Exif\x00\x00" + b"GPS-LATITUDE-19.4326" * 4
    segment = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    return jpeg[:2] + segment + jpeg[2:]


class _Spy(MockAIProvider):
    """Simulado que guarda lo que llega al transporte (para ver qué fotos se enviaron de verdad)."""

    def __init__(self, db: Database, provider: AIProviderName = "claude", force_offline: bool = False) -> None:
        super().__init__(db, AIConfig(), force_offline=force_offline, chunk_delay_s=0, provider=provider)
        self.sent: list[list[Message]] = []

    def _stream(self, messages: list[Message], structured: bool, on_text: TextCallback) -> CompletionResult:
        self.sent.append(messages)
        return super()._stream(messages, structured, on_text)

    def images_sent(self) -> list[dict[str, Any]]:
        return [b for m in self.sent[-1] if isinstance(m["content"], list) for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "image"]


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp / "t.db")
        self.cases = CaseManager(self.db)
        self.media = MediaService(self.db, self.tmp / "cases_media")

    def tearDown(self) -> None:
        self.db.close()

    def _copilot(self, provider: AIProviderName = "claude", force_offline: bool = False) -> _Spy:
        copilot = _Spy(self.db, provider, force_offline)
        copilot.media = self.media
        return copilot

    def _conversation(self, case_id: int, vin: str) -> int:
        return self.db.create_conversation(None, vin, "mock-claude", f"Auto {vin[-4:]}", "{}", case_id=case_id)


class SwitchCarTests(_Base):
    def test_a_to_b_and_back_restores_chat_and_photos_without_mixing(self) -> None:
        copilot = self._copilot()
        # --- auto A: conecta, pregunta con una foto ---------------------------------------
        a = self.cases.on_vehicle_identified(VIN_A).case
        conv_a = self._conversation(a.id, VIN_A)
        photo_a = self.media.store_bytes(a.id, _photo(color=(200, 0, 0)), "bujia_a.jpg")
        copilot.ask(conv_a, "¿Cómo ves la bujía del cilindro 2?", attachments=[photo_a])
        self.cases.link_conversation(conv_a)
        self.cases.update_notes(a.id, "Cliente reporta tirones en frío")
        pending_a = self.media.store_bytes(a.id, _photo(color=(0, 0, 200)), "sin_enviar.jpg")

        # --- guardar y cambiar al auto B ----------------------------------------------------
        saved = self.cases.save_and_close_current(checkpoint_from(dtcs=["P0302", "P0300"], mil_on=True,
                                                                  conversation_id=conv_a))
        self.assertIsNotNone(saved)
        assert saved is not None
        self.assertEqual(saved.status, "paused")
        self.assertIsNone(self.cases.active_case_id)
        b = self.cases.on_vehicle_identified(VIN_B)
        self.assertTrue(b.created)
        conv_b = self._conversation(b.case.id, VIN_B)
        photo_b = self.media.store_bytes(b.case.id, _photo(color=(0, 200, 0)), "fuga_b.jpg")
        copilot.ask(conv_b, "¿Esa mancha es aceite?", attachments=[photo_b])
        self.cases.link_conversation(conv_b)
        # La foto que viajó con B es la de B: nada de A en el contexto de B.
        self.assertEqual([img["attachment_id"] for img in copilot.images_sent()], [photo_b.id])

        # --- volver al auto A ---------------------------------------------------------------
        state = self.cases.switch_to_vehicle(VIN_A)
        self.assertEqual(state.case.id, a.id)
        self.assertEqual(self.cases.active_case_id, a.id)
        self.assertEqual(self.db.get_case(b.case.id).status, "paused")          # type: ignore[union-attr]
        self.assertEqual(state.case.notes, "Cliente reporta tirones en frío")
        assert state.case.checkpoint is not None
        self.assertEqual(state.case.checkpoint.dtcs, ["P0300", "P0302"])
        conversation = state.active_conversation
        assert conversation is not None
        self.assertEqual(conversation.conversation.id, conv_a)
        self.assertEqual([c.conversation.id for c in state.conversations], [conv_a])
        texts = [m.text for m in conversation.messages]
        self.assertIn("¿Cómo ves la bujía del cilindro 2?", texts)
        self.assertNotIn("¿Esa mancha es aceite?", texts)
        photos = [p for group in conversation.attachments.values() for p in group]
        self.assertEqual([p.id for p in photos], [photo_a.id])
        self.assertEqual([p.id for p in state.pending_attachments], [pending_a.id])
        # El archivo restaurado es exactamente el guardado.
        self.assertEqual(hashlib.sha256(self.media.read(photos[0])).hexdigest(), photos[0].sha256)

        # Seguir el chat de A: el historial reenvía su foto (y no la de B).
        copilot.ask(conv_a, "¿Y comparada con la nueva?")
        self.assertEqual([img["attachment_id"] for img in copilot.images_sent()], [photo_a.id])

    def test_connecting_other_vin_pauses_active_case(self) -> None:
        first = self.cases.create_case(plate="ABC-123")
        self.assertEqual(self.cases.on_vehicle_identified(VIN_A).case.id, first.id)   # se le asigna el VIN
        switch = self.cases.on_vehicle_identified(VIN_B)
        self.assertTrue(switch.switched and switch.created)
        self.assertEqual(self.db.get_case(first.id).status, "paused")               # type: ignore[union-attr]
        back = self.cases.on_vehicle_identified(VIN_A)
        self.assertEqual(back.case.id, first.id)                                     # retoma, no duplica

    def test_find_by_plate_customer_and_case_number(self) -> None:
        case = self.cases.create_case(plate="ABC-123", customer="Taller Don Pedro")
        self.cases.save_and_close_current()
        self.assertEqual(self.cases.switch_to_vehicle("abc 123").case.id, case.id)
        self.cases.save_and_close_current()
        self.assertEqual(self.cases.switch_to_vehicle("donpedro").case.id, case.id)
        self.assertEqual(self.cases.switch_to_vehicle(f"#{case.id}").case.id, case.id)
        with self.assertRaises(CaseError):
            self.cases.switch_to_vehicle("NOEXISTE")

    def test_sessions_and_resolved_status(self) -> None:
        case = self.cases.on_vehicle_identified(VIN_A).case
        session_id = self.db.create_session(None, "parked", None, None)
        self.cases.link_session(session_id)
        self.assertEqual(self.db.case_session_ids(case.id), [session_id])
        resolved = self.cases.save_and_close_current(status="resolved")
        assert resolved is not None
        self.assertEqual(resolved.status, "resolved")
        # Un caso resuelto no se retoma solo: el mismo VIN abre uno nuevo.
        again = self.cases.on_vehicle_identified(VIN_A)
        self.assertTrue(again.created)
        self.assertNotEqual(again.case.id, case.id)

    def test_offline_queue_keeps_case_and_photos(self) -> None:
        case = self.cases.on_vehicle_identified(VIN_A).case
        conv = self._conversation(case.id, VIN_A)
        photo = self.media.store_bytes(case.id, _photo(), "conector.jpg")
        queue = OfflineQueue(self.db)
        job_id = queue.enqueue_question(conv, None, "¿Está sulfatado?", "sin red", "claude", case.id, [photo])
        job = queue.pending()[0]
        self.assertEqual((job.id, job.case_id, job.attachment_ids), (job_id, case.id, [photo.id]))

        class _Factory:
            def get(_self, _provider: str) -> _Spy:
                return spy

        spy = _Spy(self.db)
        report = queue.flush(_Factory(), media=self.media)  # type: ignore[arg-type]
        self.assertEqual(len(report.done), 1)
        self.assertEqual([img["attachment_id"] for img in spy.images_sent()], [photo.id])
        self.assertIsNotNone(self.db.get_attachments([photo.id])[0].message_id)


class MediaTests(_Base):
    def test_resizes_long_side_and_keeps_ratio(self) -> None:
        for fmt in (b"jpeg", b"png", b"webp"):
            result = process_image(_photo(4000, 3000, fmt))
            self.assertEqual((result.width, result.height), (1600, 1200), fmt)
            self.assertEqual(result.mime_type, "image/jpeg")
        small = process_image(_photo(800, 600))
        self.assertEqual((small.width, small.height), (800, 600))

    def test_transparency_kept_as_png(self) -> None:
        image = QImage(300, 200, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        self.assertEqual(process_image(_encode(image, b"png")).mime_type, "image/png")

    def test_strips_exif(self) -> None:
        original = _with_exif(_photo(1000, 800))
        self.assertIn(b"GPS-LATITUDE", original)
        self.assertNotIn(b"GPS-LATITUDE", process_image(original).data)

    def test_rejects_bad_input(self) -> None:
        for data in (b"", b"GIF89a" + b"\x00" * 100, b"%PDF-1.7 no es foto", b"\x89PNG\r\n\x1a\nroto"):
            with self.assertRaises(MediaError):
                process_image(data)
        self.assertEqual(sniff_mime(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertIsNone(sniff_mime(b"<svg xmlns=..."))
        fake = self.tmp / "foto.jpg"
        fake.write_text("no soy una imagen")
        case = self.cases.create_case()
        with self.assertRaises(MediaError):
            self.media.store_file(case.id, fake)

    def test_size_limit(self) -> None:
        old = media_service.MAX_INPUT_BYTES
        media_service.MAX_INPUT_BYTES = 1000
        try:
            with self.assertRaises(MediaError):
                process_image(_photo(400, 300))
        finally:
            media_service.MAX_INPUT_BYTES = old

    def test_storage_layout_and_path_traversal(self) -> None:
        case = self.cases.create_case()
        stored = self.media.store_bytes(case.id, _photo(), "../../etc/passwd")
        self.assertRegex(stored.file_path, rf"^{case.id}/[0-9a-f]{{32}}\.jpg$")
        self.assertEqual(stored.original_name, "passwd")
        path = self.media.resolve(stored.file_path)
        self.assertTrue(path.is_file())
        self.assertEqual(stored.size_bytes, path.stat().st_size)
        for bad in ("../t.db", "/etc/passwd", f"{case.id}/../../t.db", ""):
            with self.assertRaises(MediaError):
                self.media.resolve(bad)
        with self.assertRaises(MediaError):
            self.media.store_bytes(999, _photo())                 # caso inexistente
        self.assertTrue(self.media.discard(stored.id))
        self.assertFalse(path.exists())


class VisionTests(_Base):
    def test_provider_vision_flags(self) -> None:
        cfg = AIConfig()
        self.assertFalse(DeepSeekClient("k", self.db, cfg).supports_vision)                    # deepseek-v4-pro
        self.assertTrue(DeepSeekClient("k", self.db, cfg, model="deepseek-flash").supports_vision)
        self.assertTrue(KimiClient("k", self.db, cfg).supports_vision)                         # kimi-k3.1-pro
        self.assertFalse(KimiClient("k", self.db, cfg, model="moonshot-v1-8k").supports_vision)
        self.assertTrue(self._copilot("claude").supports_vision)
        self.assertFalse(self._copilot("deepseek").supports_vision)

    def test_no_vision_degrades_with_notice_and_keeps_photo(self) -> None:
        case = self.cases.on_vehicle_identified(VIN_A).case
        conv = self._conversation(case.id, VIN_A)
        photo = self.media.store_bytes(case.id, _photo(), "tablero.jpg")
        copilot = self._copilot("deepseek")
        result = copilot.ask(conv, "¿Qué testigo es ese?", attachments=[photo])
        self.assertEqual(copilot.images_sent(), [])                          # no viajó ninguna imagen
        last_user = copilot.sent[-1][-1]["content"]
        self.assertTrue(any("no puede verla" in str(b.get("text", "")) for b in last_user))
        self.assertTrue(any("no puede ver imágenes" in str(b.get("text", "")) for b in last_user))
        self.assertEqual(len(result.completion.notices), 1)
        self.assertIn("no puede ver imágenes", result.completion.notices[0])
        stored = self.db.get_attachments([photo.id])[0]
        self.assertIsNotNone(stored.message_id)                              # quedó en el historial del caso
        self.assertTrue(self.media.resolve(stored.file_path).exists())
        # Si después se usa un modelo con visión, la misma foto sí viaja.
        claude = self._copilot("claude")
        claude.ask(conv, "Ahora sí, mírala")
        self.assertEqual([img["attachment_id"] for img in claude.images_sent()], [photo.id])

    def test_missing_file_is_reported_not_fatal(self) -> None:
        case = self.cases.create_case()
        conv = self._conversation(case.id, VIN_A)
        photo = self.media.store_bytes(case.id, _photo())
        self.media.resolve(photo.file_path).unlink()
        result = self._copilot().ask(conv, "¿Y esto?", attachments=[photo])
        self.assertTrue(any("ya no están en disco" in n for n in result.completion.notices))

    def test_only_recent_images_are_resent(self) -> None:
        case = self.cases.create_case()
        conv = self._conversation(case.id, VIN_A)
        copilot = self._copilot()
        for i in range(MAX_CONTEXT_IMAGES + 2):
            copilot.ask(conv, f"foto {i}", attachments=[self.media.store_bytes(case.id, _photo(200, 150))])
        self.assertEqual(len(copilot.images_sent()), MAX_CONTEXT_IMAGES)

    def test_wire_formats(self) -> None:
        blocks = [{"type": "text", "text": "mira"},
                  {"type": "image", "media_type": "image/jpeg", "data": "QUJD", "attachment_id": 1}]
        claude = _for_claude([{"role": "user", "content": blocks}])[0]["content"]
        self.assertEqual(claude[1], {"type": "image",
                                     "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}})
        openai = OpenAICompatibleClient._to_openai([{"role": "user", "content": blocks}], False)
        self.assertEqual(openai[1]["content"][1],
                         {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}})
        plain = OpenAICompatibleClient._to_openai([{"role": "user", "content": [{"type": "text", "text": "hola"}]}],
                                                  False)
        self.assertEqual(plain[1]["content"], "hola")


class MigrationTests(unittest.TestCase):
    def test_v13_adds_tables_and_columns(self) -> None:
        db = Database(":memory:")
        tables = {r[0] for r in db._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"diagnostic_cases", "chat_attachments"} <= tables)
        for table in ("sessions", "ai_conversations", "ai_offline_queue"):
            columns = {r[1] for r in db._conn.execute(f"PRAGMA table_info({table})")}
            self.assertIn("case_id", columns, table)
        db.close()


if __name__ == "__main__":
    unittest.main()
