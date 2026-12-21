"""Casos de taller: un caso agrupa todo lo de UN auto en una visita (sesiones, chat con la IA, fotos y notas).

El flujo de taller multi-vehículo es «guardar y cambiar de carro»: el caso activo se pausa con un
punto de control (último snapshot, códigos y notas), la vista se limpia y se abre otro caso. Al
volver, `CaseState` trae todo lo necesario para seguir donde se quedó, incluido el chat con sus fotos.

`VehicleProfile` (VIN decodificado) vive en `models.vehicle` y se reexporta aquí por comodidad.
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
    """Lo que se consolida al pausar un caso: basta para saber cómo quedó el auto sin reconectarlo."""

    saved_at: datetime = Field(default_factory=utcnow)
    snapshot_json: str | None = None          # último TelemetrySnapshot compacto (si se capturó)
    dtcs: list[str] = Field(default_factory=list)
    module_dtcs: list[str] = Field(default_factory=list)   # «ABS (7D1): C1234 · Activo» del último escaneo
    sample_count: int | None = None           # lecturas guardadas en la sesión del punto de control
    mil_on: bool | None = None
    odometer_km: float | None = None
    session_id: int | None = None             # última sesión grabada del caso
    conversation_id: int | None = None        # conversación con la IA abierta al pausar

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
    vehicle_name: str | None = None           # «2016 HYUNDAI Elantra» si el VIN está decodificado
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def short_label(self) -> str:
        """Cómo se nombra el caso de un vistazo: la placa; sin placa, «Caso #N»."""
        return self.plate or f"Caso #{self.id}"

    @property
    def label(self) -> str:
        """Nombre en listas y mensajes: placa (o «Caso #N» si no tiene) · vehículo · cliente."""
        vehicle = self.vehicle_name or self.title or (f"VIN …{self.vin[-6:]}" if self.vin else None)
        parts = [self.short_label, *(p for p in (vehicle, self.customer) if p)]
        return " · ".join(parts)


class ChatAttachment(BaseModel):
    """Foto adjunta al chat. `file_path` es relativo a la carpeta de fotos (`<caso>/<uuid>.<ext>`)."""

    id: int
    case_id: int
    message_id: int | None = None             # None = guardada en el caso pero todavía no enviada a la IA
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
    attachments: dict[int, list[ChatAttachment]] = Field(default_factory=dict)   # message_id → fotos
    card_json: str | None = None


class CaseState(BaseModel):
    """Todo lo de un caso para restaurarlo en la app (o mostrarlo en el CLI)."""

    case: DiagnosticCase
    conversations: list[CaseConversation] = Field(default_factory=list)
    pending_attachments: list[ChatAttachment] = Field(default_factory=list)
    session_ids: list[int] = Field(default_factory=list)
    last_check: dict[str, Any] | None = None  # última revisión de códigos del VIN (diagnostic_checks)

    @property
    def active_conversation(self) -> CaseConversation | None:
        wanted = self.case.checkpoint.conversation_id if self.case.checkpoint else None
        for conv in self.conversations:
            if conv.conversation.id == wanted:
                return conv
        return self.conversations[-1] if self.conversations else None
