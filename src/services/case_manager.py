"""Workshop case life cycle: create, save and switch car, restore.

The ACTIVE case is stored in `settings` (key `active_case_id`), so the app and the CLI share the
same one. Everything that happens while a case is active is attached to it right away:
  * recorded sessions            → `sessions.case_id`            (link_session)
  * AI conversations             → `ai_conversations.case_id`    (link_conversation)
  * photos                       → `chat_attachments.case_id`    (MediaService)
  * workshop notes               → `diagnostic_cases.notes`      (update_notes)
  * offline queries              → `ai_offline_queue.case_id`    (OfflineQueue)

`save_and_close_current()` consolidates the checkpoint and leaves the app without an active case;
`switch_to_vehicle()` opens (or creates) the case of the requested car. A car has a single open or paused case:
`open_or_create()` and `on_vehicle_identified()` resume (or merge with `merge_into()`) the existing one. None of this
touches the adapter: stopping the sampling and clearing the view is the UI/CLI's job before calling here.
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
    """Invalid case operation; the message is for the user."""


@dataclass(frozen=True)
class VehicleSwitch:
    """Result of connecting a car: which case became active and whether it changed from the previous one."""

    case: DiagnosticCase
    switched: bool          # the connected VIN was not the active case's: that one was paused and another opened
    created: bool           # the case is new
    previous: DiagnosticCase | None = None
    merged_from: int | None = None   # the active case was for the same car as another: it was merged into that one and deleted


def _clean(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    return value or None


def _key(value: str | None) -> str:
    """Comparable plate or customer: "ho3-ohe" == "HO3 OHE"."""
    return "".join(ch for ch in (value or "").upper() if ch.isalnum())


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

    # ------------------------------------------------------------------ active case
    @property
    def active_case_id(self) -> int | None:
        raw = self._db.get_setting(ACTIVE_CASE_SETTING)
        if raw is None or not raw.isdigit():
            return None
        if self._db.get_case(int(raw)) is None:          # the case was deleted from the database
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

    # ------------------------------------------------------------------ create / edit
    def create_case(self, vin: str | None = None, plate: str | None = None, customer: str | None = None,
                    title: str = "", activate: bool = True) -> DiagnosticCase:
        """New case (pauses the active one if there was another)."""
        case_id = self._db.create_case(_vin(vin), _clean(plate), _clean(customer), _clean(title) or "")
        if activate:
            current = self.active_case_id
            if current is not None and current != case_id:
                self._pause(current, None)
            return self._activate(case_id)
        return self._require(case_id)

    def find_duplicate(self, vin: str | None = None, plate: str | None = None, customer: str | None = None,
                       exclude: int | None = None) -> DiagnosticCase | None:
        """The UNRESOLVED case of the same car: same VIN; otherwise same plate; and only if neither VIN nor plate was
        given, same customer (a customer may have several cars, so the customer alone is not enough if there is a plate)."""
        vin, plate_key, customer_key = _vin(vin), _key(plate), _key(customer)
        candidates = [c for c in self._db.list_cases(500, include_resolved=False) if c.id != exclude]
        if vin:
            same = [c for c in candidates if c.vin == vin]
            if same:
                return same[0]
        if plate_key:
            same = [c for c in candidates if _key(c.plate) == plate_key and (not vin or c.vin in (None, vin))]
            return same[0] if same else None
        if customer_key and not vin:
            same = [c for c in candidates if _key(c.customer) == customer_key]
            return same[0] if len(same) == 1 else None
        return None

    def open_or_create(self, vin: str | None = None, plate: str | None = None, customer: str | None = None,
                       title: str = "") -> tuple[DiagnosticCase, bool]:
        """"Start new case" without duplicating: if there is already an open or paused case for the same car (VIN or
        plate), it is resumed (filling in a missing plate/customer). Returns (case, was_created)."""
        existing = self.find_duplicate(vin, plate, customer)
        if existing is None:
            return self.create_case(vin, plate, customer, title), True
        fields: dict[str, object] = {}
        if not existing.plate and _clean(plate):
            fields["plate"] = _clean(plate)
        if not existing.customer and _clean(customer):
            fields["customer"] = _clean(customer)
        if not existing.vin and _vin(vin):
            fields["vin"] = _vin(vin)
        if not existing.title and _clean(title):
            fields["title"] = _clean(title)
        if fields:
            self._db.update_case(existing.id, **fields)
        current = self.active_case_id
        if current is not None and current != existing.id:
            self._pause(current, None)
        return self._activate(existing.id), False

    def merge_into(self, source_id: int, target_id: int) -> DiagnosticCase:
        """Merge two cases of the same car: sessions, chats, photos and notes of `source_id` move to `target_id` and
        `source_id` is deleted. The most recent checkpoint is kept."""
        source, target = self._require(source_id), self._require(target_id)
        if source.id == target.id:
            raise CaseError("Elige dos casos distintos para unirlos.")
        if source.vin and target.vin and source.vin != target.vin:
            raise CaseError(f"Los casos #{source.id} y #{target.id} son de autos distintos (VIN diferente).")
        fields: dict[str, object] = {}
        for name in ("vin", "plate", "customer", "title"):
            if not getattr(target, name) and getattr(source, name):
                fields[name] = getattr(source, name)
        notes = [n.strip() for n in (target.notes, source.notes) if n.strip()]
        if source.notes.strip() and source.notes.strip() not in target.notes:
            fields["notes"] = (f"\n\n— Del caso #{source.id} —\n".join(notes))[:MAX_NOTES]
        newer = max((c for c in (target.checkpoint, source.checkpoint) if c is not None),
                    key=lambda c: c.saved_at, default=None)
        if newer is not None and newer is not target.checkpoint:
            fields["checkpoint_json"] = newer.model_dump_json()
        if source.status == "open" or target.status == "open":
            fields["status"] = "open"
        elif target.status == "resolved" and source.status != "resolved":
            fields["status"] = source.status
        was_active = self.active_case_id == source.id
        self._db.merge_case_rows(source.id, target.id)
        if fields:
            self._db.update_case(target.id, **fields)
        if was_active:
            self._db.set_setting(ACTIVE_CASE_SETTING, str(target.id))
        return self._require(target.id)

    def delete_case(self, case_id: int) -> list[str]:
        """Delete the case (leaving no active case if it was the active one). Returns the photos to delete from disk."""
        self._require(case_id)
        was_active = self.active_case_id == case_id
        paths = self._db.delete_case(case_id)
        if was_active:
            self._db.delete_setting(ACTIVE_CASE_SETTING)
        return paths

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
        """Auto-save of the workshop notes (called on every change, with a short delay in the UI)."""
        self._require(case_id)
        self._db.update_case(case_id, notes=notes[:MAX_NOTES])

    def set_status(self, case_id: int, status: CaseStatus) -> DiagnosticCase:
        self._require(case_id)
        self._db.update_case(case_id, status=status)
        if status != "open" and self.active_case_id == case_id:
            self._db.delete_setting(ACTIVE_CASE_SETTING)
        return self._require(case_id)

    # ------------------------------------------------------------------ real-time links
    def ensure_active(self, vin: str | None = None) -> DiagnosticCase:
        """The active case; if there is none, open the VIN's one (or a new one). Used by everything that stores data."""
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

    def previous_case_for(self, vin: str | None) -> DiagnosticCase | None:
        """The stored case of that VIN worth offering when it is connected: one that is not the active case, open or
        paused ones first (the most recent) and, if there are only resolved ones, the last resolved. ``None`` if the
        car has no cases, or if its case is already the active one (there is nothing to ask)."""
        vin = _vin(vin) if vin and len(vin.strip()) == 17 else None
        if vin is None:
            return None
        current = self.active_case()
        if current is not None and current.vin == vin:
            return None
        cases = [c for c in self._db.find_cases(vin) if c.vin == vin and (current is None or c.id != current.id)]
        pending = [c for c in cases if c.status != "resolved"]
        options = pending or cases
        return options[0] if options else None

    def on_vehicle_identified(self, vin: str | None, resume: bool | None = None) -> VehicleSwitch:
        """When a car is connected. Without VIN: keep the active case (or open one). With VIN:
        * the active case has no VIN → it is assigned (it is the car the technician registered before connecting);
        * it is the same VIN → nothing changes;
        * it is another VIN → the active one is paused and that VIN's last unresolved case is resumed, or one is created.
        ``resume``: ``None`` (automatic) only resumes an open or paused case; ``True`` (the user chose to go
        back) resumes the one offered by :meth:`previous_case_for`, even if resolved; ``False`` never resumes
        or merges: a new case is started with that VIN (or the active one without a VIN takes it)."""
        vin = _vin(vin) if vin and len(vin.strip()) == 17 else None
        current = self.active_case()
        if vin is None:
            if current is not None:
                return VehicleSwitch(current, switched=False, created=False)
            return VehicleSwitch(self.create_case(), switched=False, created=True)
        if current is not None and current.vin is None:
            # The technician opened the case before connecting. If that car already had a case, do not duplicate: merge.
            twin = self.find_duplicate(vin=vin, exclude=current.id) if resume is not False else None
            if twin is not None:
                merged = self.merge_into(current.id, twin.id)
                return VehicleSwitch(self._activate(merged.id), switched=False, created=False,
                                     merged_from=current.id)
            self._db.update_case(current.id, vin=vin)
            return VehicleSwitch(self._require(current.id), switched=False, created=False)
        if current is not None and current.vin == vin:
            return VehicleSwitch(current, switched=False, created=False)
        if current is not None:
            self._pause(current.id, None)
        candidate = self.previous_case_for(vin) if resume is not False else None
        if resume is None and candidate is not None and candidate.status == "resolved":
            candidate = None                              # a resolved one is only reopened if the user chooses it
        if candidate is not None:
            return VehicleSwitch(self._activate(candidate.id), switched=current is not None, created=False,
                                 previous=current)
        return VehicleSwitch(self.create_case(vin=vin), switched=current is not None, created=True, previous=current)

    # ------------------------------------------------------------------ save and switch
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
                               status: CaseStatus = "paused", vin: str | None = None) -> DiagnosticCase | None:
        """Consolidate the active case's checkpoint and leave it paused (or resolved). Returns that case.
        ``vin``: the connected car's; if the case did not have a VIN yet it is stored, so the car is recognized the
        next time it is connected."""
        case_id = self.active_case_id
        if case_id is None:
            return None
        if status == "open":
            raise CaseError("Al guardar y cambiar de carro el caso queda «en pausa» o «resuelto».")
        current_vin = _vin(vin) if vin and len(vin.strip()) == 17 else None
        if current_vin is not None and self._require(case_id).vin is None:
            self._db.update_case(case_id, vin=current_vin)
        self._pause(case_id, checkpoint, status)
        self._db.delete_setting(ACTIVE_CASE_SETTING)
        return self._require(case_id)

    def find(self, query: str) -> list[DiagnosticCase]:
        """`12` or `#12` = case number; otherwise VIN (or its ending), plate, customer or title."""
        text = query.strip().lstrip("#")
        if text.isdigit() and len(text) < 9:
            case = self._db.get_case(int(text))
            return [case] if case is not None else []
        return self._db.find_cases(text)

    def switch_to_vehicle(self, query: str | int, checkpoint: CaseCheckpoint | None = None,
                          create_if_missing: bool = True) -> CaseState:
        """Save the active case and open the requested one (case number, VIN, plate or customer). If the text is a
        VIN without cases, create a new one for that VIN."""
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
            names = "; ".join(f"#{c.id} {c.label}" if c.plate else c.label for c in matches[:5])
            raise CaseError(f"«{query}» coincide con varios autos: {names}. Usa el número de caso.")
        if self.active_case_id != target.id:
            self.save_and_close_current(checkpoint)
        self._activate(target.id)
        return self.restore_case_state(target.id)

    # ------------------------------------------------------------------ restore / list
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
                    conversation_id: int | None = None, module_dtcs: Sequence[str] | None = None,
                    sample_count: int | None = None) -> CaseCheckpoint:
    """Checkpoint with only the known fields (the others keep what was stored before)."""
    values: dict[str, object] = {"dtcs": sorted(set(dtcs)), "saved_at": utcnow()}
    if snapshot_json:
        json.loads(snapshot_json)                       # must be valid JSON
        values["snapshot_json"] = snapshot_json
    if module_dtcs is not None:
        values["module_dtcs"] = list(module_dtcs)
    for key, value in (("mil_on", mil_on), ("odometer_km", odometer_km), ("session_id", session_id),
                       ("conversation_id", conversation_id), ("sample_count", sample_count)):
        if value is not None:
            values[key] = value
    return CaseCheckpoint.model_validate(values)
