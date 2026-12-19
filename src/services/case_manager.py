"""Ciclo de vida de los casos de taller: crear, guardar y cambiar de carro, restaurar.

El caso ACTIVO se guarda en `settings` (clave `active_case_id`), así la app y el CLI comparten el
mismo. Todo lo que pasa mientras un caso está activo se cuelga de él en el momento:
  * sesiones grabadas            → `sessions.case_id`            (link_session)
  * conversaciones con la IA     → `ai_conversations.case_id`    (link_conversation)
  * fotos                        → `chat_attachments.case_id`    (MediaService)
  * notas del taller             → `diagnostic_cases.notes`      (update_notes)
  * consultas sin red            → `ai_offline_queue.case_id`    (OfflineQueue)

`save_and_close_current()` consolida el punto de control y deja la app sin caso activo;
`switch_to_vehicle()` abre (o crea) el caso del auto pedido. Nada de esto toca el adaptador:
detener el muestreo y limpiar la vista es trabajo de la UI/CLI antes de llamar aquí.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from ..models.vehicle import utcnow
from ..models.workshop_case import (
    CaseCheckpoint,
    CaseConversation,
    CaseState,
    CaseStatus,
    ChatAttachment,
    DiagnosticCase,
)
from ..storage.database import Database

ACTIVE_CASE_SETTING = "active_case_id"
MAX_NOTES = 20_000


class CaseError(ValueError):
    """Operación de caso inválida; el mensaje es para el usuario."""


@dataclass(frozen=True)
class VehicleSwitch:
    """Resultado de conectar un auto: qué caso quedó activo y si cambió respecto al anterior."""

    case: DiagnosticCase
    switched: bool          # el VIN conectado no era el del caso activo: se pausó ese y se abrió otro
    created: bool           # el caso es nuevo
    previous: DiagnosticCase | None = None


def _clean(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    return value or None


def _vin(value: str | None) -> str | None:
    value = (value or "").strip().upper()
    if not value:
        return None
    if len(value) != 17:
        raise CaseError(f"El VIN debe tener 17 caracteres (tiene {len(value)}).")
    return value


class CaseManager:
    def __init__(self, db: Database) -> None:
        self._db = db

    # ------------------------------------------------------------------ caso activo
    @property
    def active_case_id(self) -> int | None:
        raw = self._db.get_setting(ACTIVE_CASE_SETTING)
        if raw is None or not raw.isdigit():
            return None
        if self._db.get_case(int(raw)) is None:          # el caso se borró de la base
            self._db.delete_setting(ACTIVE_CASE_SETTING)
            return None
        return int(raw)

    def active_case(self) -> DiagnosticCase | None:
        case_id = self.active_case_id
        return self._db.get_case(case_id) if case_id is not None else None

    def _activate(self, case_id: int) -> DiagnosticCase:
        case = self._require(case_id)
        if case.status != "open":
            self._db.update_case(case_id, status="open")
        self._db.set_setting(ACTIVE_CASE_SETTING, str(case_id))
        return self._require(case_id)

    def _require(self, case_id: int) -> DiagnosticCase:
        case = self._db.get_case(case_id)
        if case is None:
            raise CaseError(f"El caso #{case_id} no existe.")
        return case

    # ------------------------------------------------------------------ crear / editar
    def create_case(self, vin: str | None = None, plate: str | None = None, customer: str | None = None,
                    title: str = "", activate: bool = True) -> DiagnosticCase:
        """Caso nuevo (pausa el activo si había otro)."""
        case_id = self._db.create_case(_vin(vin), _clean(plate), _clean(customer), _clean(title) or "")
        if activate:
            current = self.active_case_id
            if current is not None and current != case_id:
                self._pause(current, None)
            return self._activate(case_id)
        return self._require(case_id)

    def update_details(self, case_id: int, *, plate: str | None = None, customer: str | None = None,
                       title: str | None = None) -> DiagnosticCase:
        fields: dict[str, object] = {}
        if plate is not None:
            fields["plate"] = _clean(plate)
        if customer is not None:
            fields["customer"] = _clean(customer)
        if title is not None:
            fields["title"] = _clean(title) or ""
        self._require(case_id)
        self._db.update_case(case_id, **fields)
        return self._require(case_id)

    def update_notes(self, case_id: int, notes: str) -> None:
        """Auto-guardado de las notas del taller (se llama en cada cambio, con un pequeño retardo en la UI)."""
        self._require(case_id)
        self._db.update_case(case_id, notes=notes[:MAX_NOTES])

    def set_status(self, case_id: int, status: CaseStatus) -> DiagnosticCase:
        self._require(case_id)
        self._db.update_case(case_id, status=status)
        if status != "open" and self.active_case_id == case_id:
            self._db.delete_setting(ACTIVE_CASE_SETTING)
        return self._require(case_id)

    # ------------------------------------------------------------------ enlaces en tiempo real
    def ensure_active(self, vin: str | None = None) -> DiagnosticCase:
        """El caso activo; si no hay, abre el del VIN (o uno nuevo). Lo usa todo lo que guarda datos."""
        case = self.active_case()
        if case is not None:
            return case
        return self.on_vehicle_identified(vin).case if vin else self.create_case()

    def link_session(self, session_id: int, case_id: int | None = None) -> None:
        target = case_id if case_id is not None else self.active_case_id
        if target is not None:
            self._db.link_session_to_case(session_id, target)
            self._db.update_case(target)

    def link_conversation(self, conversation_id: int, case_id: int | None = None) -> None:
        target = case_id if case_id is not None else self.active_case_id
        if target is not None:
            self._db.set_conversation_case(conversation_id, target)
            self._remember_conversation(target, conversation_id)

    def _remember_conversation(self, case_id: int, conversation_id: int) -> None:
        case = self._require(case_id)
        checkpoint = case.checkpoint or CaseCheckpoint()
        checkpoint.conversation_id = conversation_id
        self._db.update_case(case_id, checkpoint_json=checkpoint.model_dump_json())

    def on_vehicle_identified(self, vin: str | None) -> VehicleSwitch:
        """Al conectar un auto. Sin VIN: sigue el caso activo (o abre uno). Con VIN:
        * el caso activo no tiene VIN → se le asigna (es el auto que el técnico registró antes de conectar);
        * es el mismo VIN → nada cambia;
        * es otro VIN → se pausa el activo y se retoma el último caso no resuelto de ese VIN, o se crea uno."""
        vin = _vin(vin) if vin and len(vin.strip()) == 17 else None
        current = self.active_case()
        if vin is None:
            if current is not None:
                return VehicleSwitch(current, switched=False, created=False)
            return VehicleSwitch(self.create_case(), switched=False, created=True)
        if current is not None and current.vin is None:
            self._db.update_case(current.id, vin=vin)
            return VehicleSwitch(self._require(current.id), switched=False, created=False)
        if current is not None and current.vin == vin:
            return VehicleSwitch(current, switched=False, created=False)
        if current is not None:
            self._pause(current.id, None)
        resumable = [c for c in self._db.find_cases(vin) if c.vin == vin and c.status != "resolved"]
        if resumable:
            return VehicleSwitch(self._activate(resumable[0].id), switched=current is not None, created=False,
                                 previous=current)
        return VehicleSwitch(self.create_case(vin=vin), switched=current is not None, created=True, previous=current)

    # ------------------------------------------------------------------ guardar y cambiar
    def _pause(self, case_id: int, checkpoint: CaseCheckpoint | None, status: CaseStatus = "paused") -> None:
        case = self._require(case_id)
        merged = case.checkpoint or CaseCheckpoint()
        if checkpoint is not None:
            update = checkpoint.model_dump(exclude_unset=True)
            merged = merged.model_copy(update=update)
        sessions = self._db.case_session_ids(case_id)
        if sessions and merged.session_id is None:
            merged.session_id = sessions[-1]
        fields: dict[str, object] = {"checkpoint_json": merged.model_dump_json()}
        if case.status != "resolved" or status == "resolved":
            fields["status"] = status
        self._db.update_case(case_id, **fields)

    def save_and_close_current(self, checkpoint: CaseCheckpoint | None = None,
                               status: CaseStatus = "paused") -> DiagnosticCase | None:
        """Consolida el punto de control del caso activo y lo deja en pausa (o resuelto). Devuelve ese caso."""
        case_id = self.active_case_id
        if case_id is None:
            return None
        if status == "open":
            raise CaseError("Al guardar y cambiar de carro el caso queda «en pausa» o «resuelto».")
        self._pause(case_id, checkpoint, status)
        self._db.delete_setting(ACTIVE_CASE_SETTING)
        return self._require(case_id)

    def find(self, query: str) -> list[DiagnosticCase]:
        """`12` o `#12` = número de caso; si no, VIN (o su final), placa, cliente o título."""
        text = query.strip().lstrip("#")
        if text.isdigit() and len(text) < 9:
            case = self._db.get_case(int(text))
            return [case] if case is not None else []
        return self._db.find_cases(text)

    def switch_to_vehicle(self, query: str | int, checkpoint: CaseCheckpoint | None = None,
                          create_if_missing: bool = True) -> CaseState:
        """Guarda el caso activo y abre el pedido (número de caso, VIN, placa o cliente). Si el texto es un
        VIN sin casos, crea uno nuevo para ese VIN."""
        matches = self.find(str(query))
        if not matches:
            text = str(query).strip().upper()
            if create_if_missing and len(text) == 17 and text.isalnum():
                self.save_and_close_current(checkpoint)
                return self.restore_case_state(self.create_case(vin=text).id)
            raise CaseError(f"No hay ningún caso que coincida con «{query}».")
        exact = [c for c in matches if str(c.id) == str(query).lstrip("#")]
        open_matches = [c for c in matches if c.status != "resolved"]
        target = (exact or open_matches or matches)[0]
        if len({c.vin or c.id for c in (open_matches or matches)}) > 1 and not exact:
            names = "; ".join(f"#{c.id} {c.label}" for c in matches[:5])
            raise CaseError(f"«{query}» coincide con varios autos: {names}. Usa el número de caso.")
        if self.active_case_id != target.id:
            self.save_and_close_current(checkpoint)
        self._activate(target.id)
        return self.restore_case_state(target.id)

    # ------------------------------------------------------------------ restaurar / listar
    def restore_case_state(self, case_id: int) -> CaseState:
        case = self._require(case_id)
        attachments = self._db.case_attachments(case_id)
        by_message: dict[int, list[ChatAttachment]] = {}
        for attachment in attachments:
            if attachment.message_id is not None:
                by_message.setdefault(attachment.message_id, []).append(attachment)
        conversations = []
        for record in self._db.case_conversations(case_id):
            messages = [message for message, _content in self._db.get_ai_messages(record.id)]
            conversations.append(CaseConversation(
                conversation=record, messages=messages,
                attachments={m.id: by_message[m.id] for m in messages if m.id is not None and m.id in by_message},
                card_json=self._db.get_conversation_card_json(record.id)))
        last_check = None
        if case.vin:
            checks = self._db.diagnostic_checks(case.vin, limit=1)
            last_check = checks[-1] if checks else None
        return CaseState(case=case, conversations=conversations,
                         pending_attachments=[a for a in attachments if a.message_id is None],
                         session_ids=self._db.case_session_ids(case_id), last_check=last_check)

    def list_recent_cases(self, limit: int = 20, include_resolved: bool = True) -> list[DiagnosticCase]:
        return self._db.list_cases(limit, include_resolved)


def checkpoint_from(snapshot_json: str | None = None, dtcs: Sequence[str] = (), mil_on: bool | None = None,
                    odometer_km: float | None = None, session_id: int | None = None,
                    conversation_id: int | None = None) -> CaseCheckpoint:
    """Punto de control con sólo los campos conocidos (los demás conservan lo guardado antes)."""
    values: dict[str, object] = {"dtcs": sorted(set(dtcs)), "saved_at": utcnow()}
    if snapshot_json:
        json.loads(snapshot_json)                       # que sea JSON válido
        values["snapshot_json"] = snapshot_json
    for key, value in (("mil_on", mil_on), ("odometer_km", odometer_km), ("session_id", session_id),
                       ("conversation_id", conversation_id)):
        if value is not None:
            values[key] = value
    return CaseCheckpoint.model_validate(values)
