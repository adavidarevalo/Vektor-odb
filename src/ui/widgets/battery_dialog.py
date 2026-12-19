"""Asistente de la prueba de batería y carga: 4 pasos, cada uno se mide cuando el usuario está listo."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...services.battery_test import STEP_HELP, STEP_LABELS, BatteryVerdict, Step, StepResult, evaluate
from ..theme import STATE_FG, State
from .common import muted

GRADE_STATE: dict[str, State] = {"bien": "ok", "atención": "warn", "mal": "crit", "sin_dato": "na"}
STEPS: tuple[Step, ...] = ("rest", "crank", "idle", "rev")

Runner = Callable[[Step, Callable[[StepResult], None], Callable[[BaseException], None], Callable[[float], None]],
                  None]


class BatteryDialog(QDialog):
    def __init__(self, run_step: Runner, save: Callable[[BatteryVerdict], None], make: str | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Prueba de batería y carga")
        self.setMinimumWidth(640)
        self._run_step = run_step
        self._save = save
        self._make = make
        self._results: dict[Step, StepResult] = {}
        self._busy = False

        root = QVBoxLayout(self)
        root.addWidget(muted("Haz los pasos en orden. Con el motor encendido, estaciónate en un lugar ventilado y "
                             "con el freno de mano puesto.", dim=False))
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        self._buttons: dict[Step, QPushButton] = {}
        self._labels: dict[Step, QLabel] = {}
        self._bars: dict[Step, QProgressBar] = {}
        for row, step in enumerate(STEPS):
            title = QLabel(f"<b>{row + 1}. {STEP_LABELS[step]}</b><br><span style='font-size:9pt'>"
                           f"{STEP_HELP[step]}</span>")
            title.setWordWrap(True)
            button = QPushButton("Medir")
            button.clicked.connect(lambda _=False, s=step: self._measure(s))
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setMaximumWidth(120)
            bar.setTextVisible(False)
            result = QLabel("—")
            result.setWordWrap(True)
            grid.addWidget(title, row * 2, 0, 1, 3)
            grid.addWidget(button, row * 2 + 1, 0)
            grid.addWidget(result, row * 2 + 1, 1)
            grid.addWidget(bar, row * 2 + 1, 2)
            self._buttons[step], self._labels[step], self._bars[step] = button, result, bar
        root.addLayout(grid)
        self.verdict = QLabel("")
        self.verdict.setWordWrap(True)
        self.verdict.setStyleSheet("font-size:11.5pt; font-weight:600;")
        root.addWidget(self.verdict)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.save_button = QPushButton("Guardar resultado")
        self.save_button.setObjectName("Primary")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self._save_clicked)
        close = QPushButton("Cerrar")
        close.clicked.connect(self.reject)
        actions.addWidget(self.save_button)
        actions.addWidget(close)
        root.addLayout(actions)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in self._buttons.values():
            button.setEnabled(not busy)
        self.save_button.setEnabled(not busy and bool(self._results))

    def _measure(self, step: Step) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self._labels[step].setText("Midiendo…" + (" ¡Enciende el motor ahora!" if step == "crank" else ""))
        self._bars[step].setValue(0)
        self._run_step(step, lambda r: self._done(step, r), lambda e: self._failed(step, e),
                       lambda f: self._bars[step].setValue(int(f * 100)))

    def _done(self, step: Step, result: StepResult) -> None:
        self._bars[step].setValue(100)
        if not result.voltages:
            self._labels[step].setText("No se obtuvo ninguna lectura de voltaje. Repite el paso.")
            self._set_busy(False)
            return
        self._results[step] = result
        verdict = evaluate(self._results, self._make)
        item = next(i for i in verdict.items if i.step == step)
        rpm = f" · {result.avg_rpm} rpm" if result.avg_rpm else ""
        self._labels[step].setText(f"<span style='color:{STATE_FG[GRADE_STATE[item.grade]]}'>{item.text}</span>"
                                   f"<span style='font-size:9pt'> ({len(result.voltages)} lecturas{rpm})</span>")
        self._show_verdict(verdict)
        self._buttons[step].setText("Repetir")
        self._set_busy(False)

    def _failed(self, step: Step, exc: BaseException) -> None:
        self._labels[step].setText(f"<span style='color:{STATE_FG['crit']}'>No se pudo medir: "
                                   f"{exc or type(exc).__name__}</span>")
        self._set_busy(False)

    def _show_verdict(self, verdict: BatteryVerdict) -> None:
        self.verdict.setText(f"<span style='color:{STATE_FG[GRADE_STATE[verdict.overall]]}'>{verdict.summary}</span>")

    def _save_clicked(self) -> None:
        self._save(evaluate(self._results, self._make))
        self.accept()
