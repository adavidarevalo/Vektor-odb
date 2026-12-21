"""Workshop cases and chat photos: switching cars without mixing data, image validation and
degradation when the model has no vision. All with the simulated provider (no network or tokens)."""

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
    """Insert an APP1/EXIF segment (with a "GPS location") right after the SOI."""
    payload = b"Exif\x00\x00" + b"GPS-LATITUDE-19.4326" * 4
    segment = b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload
    return jpeg[:2] + segment + jpeg[2:]


class _Spy(MockAIProvider):
    """Simulated provider that stores what reaches the transport (to see which photos were really sent)."""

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
        # --- car A: connect, ask with a photo ---------------------------------------------
        a = self.cases.on_vehicle_identified(VIN_A).case
        conv_a = self._conversation(a.id, VIN_A)
        photo_a = self.media.store_bytes(a.id, _photo(color=(200, 0, 0)), "bujia_a.jpg")
        copilot.ask(conv_a, "¿Cómo ves la bujía del cilindro 2?", attachments=[photo_a])
        self.cases.link_conversation(conv_a)
        self.cases.update_notes(a.id, "Cliente reporta tirones en frío")
        pending_a = self.media.store_bytes(a.id, _photo(color=(0, 0, 200)), "sin_enviar.jpg")

        # --- save and switch to car B -------------------------------------------------------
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
        # The photo that traveled with B is B's: nothing from A in B's context.
        self.assertEqual([img["attachment_id"] for img in copilot.images_sent()], [photo_b.id])

        # --- back to car A ------------------------------------------------------------------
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
        # The restored file is exactly the stored one.
        self.assertEqual(hashlib.sha256(self.media.read(photos[0])).hexdigest(), photos[0].sha256)

        # Continue A's chat: the history re-sends its photo (and not B's).
        copilot.ask(conv_a, "¿Y comparada con la nueva?")
        self.assertEqual([img["attachment_id"] for img in copilot.images_sent()], [photo_a.id])

    def test_connecting_other_vin_pauses_active_case(self) -> None:
        first = self.cases.create_case(plate="ABC-123")
        self.assertEqual(self.cases.on_vehicle_identified(VIN_A).case.id, first.id)   # the VIN is assigned to it
        switch = self.cases.on_vehicle_identified(VIN_B)
        self.assertTrue(switch.switched and switch.created)
        self.assertEqual(self.db.get_case(first.id).status, "paused")               # type: ignore[union-attr]
        back = self.cases.on_vehicle_identified(VIN_A)
        self.assertEqual(back.case.id, first.id)                                     # resumes, does not duplicate

    def test_new_case_with_same_plate_resumes_instead_of_duplicating(self) -> None:
        first = self.cases.on_vehicle_identified(VIN_A).case
        self.cases.update_details(first.id, plate="HO3-OHE", customer="Angel")
        self.cases.save_and_close_current()
        again, created = self.cases.open_or_create(plate="ho3 ohe", customer="Angel")
        self.assertFalse(created)
        self.assertEqual(again.id, first.id)
        self.assertEqual(self.cases.active_case_id, first.id)
        self.assertEqual(len(self.db.list_cases()), 1)
        # Same customer, another plate: it is another car of the customer → new case.
        other, created = self.cases.open_or_create(plate="XYZ-999", customer="Angel")
        self.assertTrue(created)
        self.assertNotEqual(other.id, first.id)
        # A resolved case is not reopened: the car came back with another problem.
        self.cases.set_status(first.id, "resolved")
        _new, created = self.cases.open_or_create(plate="HO3-OHE")
        self.assertTrue(created)

    def test_case_opened_before_connecting_merges_with_existing_vin_case(self) -> None:
        old = self.cases.on_vehicle_identified(VIN_A).case
        conv_old = self._conversation(old.id, VIN_A)
        self.cases.link_conversation(conv_old)
        self.cases.update_notes(old.id, "Ruido al frenar")
        self.cases.save_and_close_current(checkpoint_from(dtcs=["P0300"]))
        # The technician opens a new case (without VIN) and then connects the SAME car.
        fresh = self.cases.create_case(customer="Angel")
        conv_new = self._conversation(fresh.id, VIN_A)
        self.cases.link_conversation(conv_new)
        photo = self.media.store_bytes(fresh.id, _photo(), "freno.jpg")
        self.cases.update_notes(fresh.id, "Pastillas al 20 %")
        switch = self.cases.on_vehicle_identified(VIN_A)
        self.assertEqual((switch.case.id, switch.merged_from), (old.id, fresh.id))
        self.assertIsNone(self.db.get_case(fresh.id))
        self.assertEqual(self.cases.active_case_id, old.id)
        state = self.cases.restore_case_state(old.id)
        self.assertEqual([c.conversation.id for c in state.conversations], [conv_old, conv_new])
        self.assertEqual([a.id for a in state.pending_attachments], [photo.id])
        self.assertEqual(self.media.read(state.pending_attachments[0])[:2], b"\xff\xd8")
        self.assertIn("Ruido al frenar", state.case.notes)
        self.assertIn("Pastillas al 20 %", state.case.notes)
        self.assertEqual(state.case.customer, "Angel")
        self.assertEqual(state.case.status, "open")
        self.assertEqual(len(self.db.list_cases()), 1)

    def test_merge_rejects_different_vins_and_checkpoint_keeps_everything(self) -> None:
        a = self.cases.on_vehicle_identified(VIN_A).case
        b = self.cases.on_vehicle_identified(VIN_B).case
        with self.assertRaises(CaseError):
            self.cases.merge_into(a.id, b.id)
        session = self.db.create_session(VIN_B, "parked", "ISO 15765-4", None)
        checkpoint = checkpoint_from(snapshot_json="{}", dtcs=["P0171"], session_id=session, sample_count=1234,
                                     module_dtcs=["ABS (7D1): C1234 · Activo · testigo"])
        saved = self.cases.save_and_close_current(checkpoint)
        assert saved is not None and saved.checkpoint is not None
        self.assertEqual(saved.checkpoint.module_dtcs, ["ABS (7D1): C1234 · Activo · testigo"])
        self.assertEqual((saved.checkpoint.session_id, saved.checkpoint.sample_count), (session, 1234))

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
        # A resolved case is not resumed on its own: the same VIN opens a new one.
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


class ResumeOnConnectTests(_Base):
    """Save the case with the connected car's VIN and offer to go back to it the next time it is connected."""

    def test_saving_stores_the_connected_vin(self) -> None:
        case = self.cases.create_case(plate="ABC-123")
        saved = self.cases.save_and_close_current(vin=VIN_A.lower())
        assert saved is not None
        self.assertEqual(saved.vin, VIN_A)
        self.assertEqual(saved.id, case.id)
        self.assertIsNone(self.cases.active_case_id)

    def test_saving_keeps_an_existing_vin(self) -> None:
        self.cases.create_case(vin=VIN_A)
        saved = self.cases.save_and_close_current(vin=VIN_B)
        assert saved is not None
        self.assertEqual(saved.vin, VIN_A)

    def test_previous_case_is_offered_and_resumed(self) -> None:
        old = self.cases.create_case(vin=VIN_A)
        self.cases.save_and_close_current()
        offered = self.cases.previous_case_for(VIN_A)
        assert offered is not None
        self.assertEqual(offered.id, old.id)
        switch = self.cases.on_vehicle_identified(VIN_A, resume=True)
        self.assertEqual(switch.case.id, old.id)
        self.assertEqual(switch.case.status, "open")
        self.assertIsNone(self.cases.previous_case_for(VIN_A))     # already the active one: nothing to ask

    def test_declining_starts_a_new_case_and_keeps_the_old(self) -> None:
        old = self.cases.create_case(vin=VIN_A)
        self.cases.save_and_close_current()
        switch = self.cases.on_vehicle_identified(VIN_A, resume=False)
        self.assertTrue(switch.created)
        self.assertNotEqual(switch.case.id, old.id)
        self.assertEqual(switch.case.vin, VIN_A)
        kept = self.db.get_case(old.id)
        assert kept is not None
        self.assertEqual(kept.status, "paused")

    def test_declining_does_not_merge_a_case_opened_before_connecting(self) -> None:
        old = self.cases.create_case(vin=VIN_A)
        self.cases.save_and_close_current()
        fresh = self.cases.create_case(plate="XYZ-9")              # opened before connecting, without VIN
        switch = self.cases.on_vehicle_identified(VIN_A, resume=False)
        self.assertEqual(switch.case.id, fresh.id)
        self.assertEqual(switch.case.vin, VIN_A)
        self.assertIsNone(switch.merged_from)
        self.assertIsNotNone(self.db.get_case(old.id))

    def test_resolved_case_is_offered_when_it_is_the_only_one(self) -> None:
        old = self.cases.create_case(vin=VIN_A)
        self.cases.save_and_close_current(status="resolved")
        offered = self.cases.previous_case_for(VIN_A)
        assert offered is not None
        self.assertEqual(offered.id, old.id)
        self.assertIsNone(self.cases.previous_case_for(VIN_B))
        self.assertIsNone(self.cases.previous_case_for("corto"))
        reopened = self.cases.on_vehicle_identified(VIN_A, resume=True)     # the user chose to go back
        self.assertEqual(reopened.case.id, old.id)
        self.assertEqual(reopened.case.status, "open")


class CaseNameTests(_Base):
    def test_plate_first_else_case_number(self) -> None:
        with_plate = self.cases.create_case(vin=VIN_A, plate="ABC-123", customer="Ana")
        self.assertEqual(with_plate.short_label, "ABC-123")
        self.assertTrue(with_plate.label.startswith("ABC-123 · "))
        self.assertTrue(with_plate.label.endswith(" · Ana"))
        without = self.cases.create_case(customer="Luis")
        self.assertEqual(without.short_label, f"Caso #{without.id}")
        self.assertEqual(without.label, f"Caso #{without.id} · Luis")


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
            self.media.store_bytes(999, _photo())                 # nonexistent case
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
        self.assertEqual(copilot.images_sent(), [])                          # no image traveled
        last_user = copilot.sent[-1][-1]["content"]
        self.assertTrue(any("no puede verla" in str(b.get("text", "")) for b in last_user))
        self.assertTrue(any("no puede ver imágenes" in str(b.get("text", "")) for b in last_user))
        self.assertEqual(len(result.completion.notices), 1)
        self.assertIn("no puede ver imágenes", result.completion.notices[0])
        stored = self.db.get_attachments([photo.id])[0]
        self.assertIsNotNone(stored.message_id)                              # stayed in the case history
        self.assertTrue(self.media.resolve(stored.file_path).exists())
        # If a model with vision is used later, the same photo does travel.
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
