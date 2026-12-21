"""Workshop cases: a case groups everything about ONE car in a visit (sessions, AI chat, photos and notes).

The multi-vehicle shop flow is "save and switch car": the active case is paused with a
checkpoint (last snapshot, codes and notes), the view is cleared and another case is opened. When
coming back, `CaseState` brings everything needed to resume, including the chat with its photos.

`VehicleProfile` (decoded VIN) lives in `models.vehicle` and is re-exported here for convenience.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .diagnostics import ChatMessage, ConversationRecord
from .vehicle import VehicleProfile, utcnow

__all__ = [
    "CASE_STATUS_LABELS",
    "CaseCheckpoint",
    "CaseConversation",
    "CaseState",
    "CaseStatus",
    "ChatAttachment",
    "ChatMessage",
    "DiagnosticCase",
    "VehicleProfile",
]

CaseStatus = Literal["open", "paused", "resolved"]
CASE_STATUS_LABELS: dict[str, str] = {"open": "abierto", "paused": "en pausa", "resolved": "resuelto"}


class CaseCheckpoint(BaseModel):
    """What is consolidated when pausing a case: enough to know the car's condition without reconnecting it."""

    saved_at: datetime = Field(default_factory=utcnow)
    snapshot_json: str | None = None          # last compact TelemetrySnapshot (if one was captured)
    dtcs: list[str] = Field(default_factory=list)
    module_dtcs: list[str] = Field(default_factory=list)   # "ABS (7D1): C1234 · Activo" from the last scan
    sample_count: int | None = None           # readings stored in the checkpoint's session
    mil_on: bool | None = None
    odometer_km: float | None = None
    session_id: int | None = None             # last recorded session of the case
    conversation_id: int | None = None        # AI conversation open when pausing

    @property
    def dtc_count(self) -> int:
        return len(self.dtcs)


class DiagnosticCase(BaseModel):
    id: int
    vin: str | None = None
    plate: str | None = None
    customer: str | None = None
    title: str = ""
    status: CaseStatus = "open"
    notes: str = ""
    checkpoint: CaseCheckpoint | None = None
    vehicle_name: str | None = None           # "2016 HYUNDAI Elantra" if the VIN is decoded
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def short_label(self) -> str:
        """How the case is named at a glance: the plate; without a plate, "Caso #N"."""
        return self.plate or f"Caso #{self.id}"

    @property
    def label(self) -> str:
        """Name in lists and messages: plate (or "Caso #N" if there is none) · vehicle · customer."""
        vehicle = self.vehicle_name or self.title or (f"VIN …{self.vin[-6:]}" if self.vin else None)
        parts = [self.short_label, *(p for p in (vehicle, self.customer) if p)]
        return " · ".join(parts)


class ChatAttachment(BaseModel):
    """Photo attached to the chat. `file_path` is relative to the photo folder (`<case>/<uuid>.<ext>`)."""

    id: int
    case_id: int
    message_id: int | None = None             # None = saved in the case but not sent to the AI yet
    file_path: str
    mime_type: Literal["image/jpeg", "image/png", "image/webp"]
    width: int
    height: int
    size_bytes: int
    sha256: str
    original_name: str = ""
    caption: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class CaseConversation(BaseModel):
    conversation: ConversationRecord
    messages: list[ChatMessage]
    attachments: dict[int, list[ChatAttachment]] = Field(default_factory=dict)   # message_id → photos
    card_json: str | None = None


class CaseState(BaseModel):
    """Everything about a case needed to restore it in the app (or show it in the CLI)."""

    case: DiagnosticCase
    conversations: list[CaseConversation] = Field(default_factory=list)
    pending_attachments: list[ChatAttachment] = Field(default_factory=list)
    session_ids: list[int] = Field(default_factory=list)
    last_check: dict[str, Any] | None = None  # last code check of the VIN (diagnostic_checks)

    @property
    def active_conversation(self) -> CaseConversation | None:
        wanted = self.case.checkpoint.conversation_id if self.case.checkpoint else None
        for conv in self.conversations:
            if conv.conversation.id == wanted:
                return conv
        return self.conversations[-1] if self.conversations else None
