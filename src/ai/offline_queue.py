"""Persistent queue (SQLite) of copilot queries made while offline.

When `analyze` or `chat` fail because of the network (AIOfflineError), the snapshot is frozen as it
was and stored with the question and the requested PROVIDER (claude/deepseek/kimi) in
`ai_offline_queue` with status `pending`. `flush()` processes them in order once the connection is back,
each with its own provider; if the network is still down it stops without losing anything, and if that
provider no longer has a key the job stays pending (no attempt counted) until one is configured.

Each job also stores the CASE and the ids of the PHOTOS that went with the query: when processed they
are read again from the case folder (if one no longer exists, the query goes out with a note).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..models.diagnostics import OfflinePromptJob
from ..models.workshop_case import ChatAttachment
from ..storage.database import Database
from .base_provider import (
    AIOfflineError,
    AIRequestError,
    AIUnavailableError,
    AnalysisResult,
    BaseAIProvider,
    ChatResult,
    TextCallback,
)
from .provider_factory import ProviderFactory

if TYPE_CHECKING:
    from ..services.media_service import MediaService

MAX_ATTEMPTS = 3


@dataclass
class FlushReport:
    done: list[tuple[OfflinePromptJob, AnalysisResult | ChatResult]] = field(default_factory=list)
    failed: list[tuple[OfflinePromptJob, str]] = field(default_factory=list)
    still_pending: int = 0
    stopped_offline: bool = False
    # Jobs waiting for their provider's key: {provider: notice}.
    unavailable: dict[str, str] = field(default_factory=dict)


class OfflineQueue:
    def __init__(self, db: Database) -> None:
        self._db = db

    def enqueue_analysis(self, snapshot_json: str, session_id: int | None, question: str | None, error: str,
                         provider: str = "claude", case_id: int | None = None,
                         attachments: Sequence[ChatAttachment] = ()) -> int:
        return self._db.enqueue_ai_job("analyze", session_id, None, question, snapshot_json, error, provider,
                                       case_id, [a.id for a in attachments])

    def enqueue_question(self, conversation_id: int, session_id: int | None, question: str, error: str,
                         provider: str = "claude", case_id: int | None = None,
                         attachments: Sequence[ChatAttachment] = ()) -> int:
        return self._db.enqueue_ai_job("chat", session_id, conversation_id, question, None, error, provider,
                                       case_id, [a.id for a in attachments])

    def pending(self) -> list[OfflinePromptJob]:
        return self._db.list_ai_jobs("pending")

    def list(self, limit: int = 50) -> list[OfflinePromptJob]:
        return self._db.list_ai_jobs(None, limit)

    def flush(
        self,
        providers: ProviderFactory,
        on_job_start: Callable[[OfflinePromptJob], None] | None = None,
        on_text: TextCallback | None = None,
        media: MediaService | None = None,
    ) -> FlushReport:
        self._db.reset_stuck_ai_jobs()
        report = FlushReport()
        jobs = self.pending()
        for index, job in enumerate(jobs):
            try:
                copilot = providers.get(job.provider)
            except (AIUnavailableError, ValueError) as exc:
                report.unavailable.setdefault(job.provider, str(exc))
                report.still_pending += 1
                continue
            copilot.media = media
            if on_job_start is not None:
                on_job_start(job)
            self._db.update_ai_job(job.id, "processing")
            try:
                result = self._run(copilot, job, on_text or (lambda _: None))
            except AIOfflineError as exc:
                self._db.update_ai_job(job.id, "pending", error=str(exc), count_attempt=True)
                report.stopped_offline = True
                report.still_pending += len(jobs) - index
                return report
            except AIRequestError as exc:
                final = job.attempts + 1 >= MAX_ATTEMPTS
                self._db.update_ai_job(job.id, "failed" if final else "pending", error=str(exc), count_attempt=True)
                if final:
                    report.failed.append((job, str(exc)))
                else:
                    report.still_pending += 1
                continue
            self._db.update_ai_job(job.id, "done", result_conversation_id=result.conversation_id, count_attempt=True)
            report.done.append((job, result))
        return report

    def _run(self, copilot: BaseAIProvider, job: OfflinePromptJob, on_text: TextCallback) -> AnalysisResult | ChatResult:
        attachments = self._db.get_attachments(job.attachment_ids)
        if job.kind == "analyze":
            if not job.snapshot_json:
                raise AIRequestError("Trabajo sin snapshot")
            vehicle = json.loads(job.snapshot_json).get("vehicle", {})
            session = self._db.get_session(job.session_id) if job.session_id else None
            title = conversation_title(vehicle, job.session_id)
            return copilot.analyze(job.snapshot_json, session_id=job.session_id, vin=session.vin if session else None,
                                   title=title, question=job.question, on_text=on_text, attachments=attachments,
                                   case_id=job.case_id)
        if job.conversation_id is None or not job.question:
            raise AIRequestError("Trabajo de chat sin conversación o pregunta")
        return copilot.ask(job.conversation_id, job.question, on_text, attachments=attachments)


def conversation_title(vehicle: dict[str, object], session_id: int | None) -> str:
    name = " ".join(str(vehicle[k]) for k in ("year", "make", "model") if vehicle.get(k)) or "Vehículo"
    return f"{name} — sesión #{session_id}" if session_id else name
