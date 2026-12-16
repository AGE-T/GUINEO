"""
GUINEO P3.49 — Scene chain pre-flight window ("Generate All Scenes").

Lists the project's Scenes in sidebar order with a checkbox and the
readiness from ``ui.scene_chain.scene_readiness``. Scenes that cannot
run (empty text, invalid Block ranges) are unchecked and disabled.
Warnings (no / deleted default voice, deleted Character voice) are shown
and confirmed once on Start; they never block. COMPLETE Scenes are
checked by default (user decision: they get new versions).

2026-12-16: "Continue where it stopped" (on by default) — a Scene whose
text is unchanged since its last run only generates the parts without
audio; a complete Scene is skipped. Off = every part again, as new
versions (the original behaviour).
"""

from __future__ import annotations

from typing import List

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from ui.scene_chain import BLOCK, OK, WARN

_LEVEL_COLORS = {OK: "#10B981", WARN: "#F59E0B", BLOCK: "#EF4444"}
_LEVEL_MARK = {OK: "✔", WARN: "⚠", BLOCK: "⛔"}


class SceneChainDialog(QDialog):
    """Pre-flight: choose Scenes, see problems, Start or Cancel."""

    COL_CHECK, COL_SCENE, COL_STATUS, COL_READY = range(4)

    def __init__(self, rows, parent=None):
        """``rows``: list of ``(scene, readiness)`` in sidebar order."""
        super().__init__(parent)
        self.setWindowTitle("Generate All Scenes")
        # The theme leaves QDialog transparent; give it the app surface
        # (same as the Assemble window).
        from ui.theme import Palette
        self.setObjectName("SceneChainDialog")
        self.setStyleSheet(
            "QDialog#SceneChainDialog {{ background-color: {0}; }}".format(
                Palette.BG_BASE))
        self.setModal(True)
        self.resize(760, 460)
        self._rows = list(rows)

        lay = QVBoxLayout(self)
        intro = QLabel(
            "The checked Scenes are generated one after another, each "
            "with its own saved settings. Earlier audio is never "
            "overwritten.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.resume_check = QCheckBox(
            "Continue where it stopped — skip parts that already have audio")
        self.resume_check.setChecked(True)
        self.resume_check.setToolTip(
            "On: a complete Scene is skipped and a stopped Scene only "
            "generates its missing parts. A Scene whose text changed "
            "since its last run is generated in full.\n"
            "Off: every part of every checked Scene is generated again "
            "(new versions).")
        lay.addWidget(self.resume_check)

        self.table = QTableWidget(len(self._rows), 4, self)
        self.table.setHorizontalHeaderLabels(["", "Scene", "Status",
                                              "Readiness"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_CHECK,
                                 QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_SCENE,
                                 QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_STATUS,
                                 QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_READY, QHeaderView.ResizeMode.Stretch)
        for i, (scene, ready) in enumerate(self._rows):
            check = QTableWidgetItem()
            flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
            if not ready.runnable:
                flags = Qt.ItemFlag.ItemIsUserCheckable   # disabled
            check.setFlags(flags)
            check.setCheckState(Qt.CheckState.Checked if ready.runnable
                                else Qt.CheckState.Unchecked)
            self.table.setItem(i, self.COL_CHECK, check)
            self.table.setItem(i, self.COL_SCENE,
                               QTableWidgetItem(scene.name))
            self.table.setItem(i, self.COL_STATUS, QTableWidgetItem(
                (scene.status or "draft").replace("_", " ").upper()))
            ready_item = QTableWidgetItem(
                "{0}  {1}".format(_LEVEL_MARK[ready.level], ready.summary))
            ready_item.setForeground(QColor(_LEVEL_COLORS[ready.level]))
            ready_item.setToolTip(ready.summary)
            self.table.setItem(i, self.COL_READY, ready_item)
        self.table.itemChanged.connect(lambda *_: self._update_summary())
        lay.addWidget(self.table, 1)

        row = QHBoxLayout()
        self._all_btn = QPushButton("Check all")
        self._all_btn.clicked.connect(lambda: self._set_all(True))
        self._none_btn = QPushButton("Uncheck all")
        self._none_btn.clicked.connect(lambda: self._set_all(False))
        row.addWidget(self._all_btn)
        row.addWidget(self._none_btn)
        row.addStretch(1)
        self.summary_label = QLabel("")
        row.addWidget(self.summary_label)
        lay.addLayout(row)

        # Text check (information only; never blocks the run).
        self.text_check_label = QLabel("")
        self.text_check_label.setObjectName("Muted")
        self.text_check_label.setWordWrap(True)
        self.text_check_label.setVisible(False)
        lay.addWidget(self.text_check_label)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel)
        self.start_btn = self.buttons.addButton(
            "Start", QDialogButtonBox.ButtonRole.AcceptRole)
        self.start_btn.setProperty("accent", "true")
        self.buttons.accepted.connect(self._on_start)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self._update_summary()

    def set_text_check_line(self, line: str) -> None:
        """'Text check: 12 findings in 4 scenes.' — shown only when there
        are findings; the run is never blocked by it."""
        show = bool(line) and "no findings" not in line
        self.text_check_label.setVisible(show)
        if show:
            self.text_check_label.setText(
                "\u26a0 " + line + " They are underlined in each scene's "
                "text \u2014 you can still start.")

    # ------------------------------------------------------------------
    def _checked_rows(self):
        out = []
        for i in range(self.table.rowCount()):
            item = self.table.item(i, self.COL_CHECK)
            if item.checkState() == Qt.CheckState.Checked \
                    and self._rows[i][1].runnable:
                out.append(i)
        return out

    def _set_all(self, on: bool) -> None:
        for i, (_scene, ready) in enumerate(self._rows):
            if ready.runnable:
                self.table.item(i, self.COL_CHECK).setCheckState(
                    Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _update_summary(self) -> None:
        rows = self._checked_rows()
        parts = sum(self._rows[i][1].part_estimate for i in rows)
        warn = sum(1 for i in rows if self._rows[i][1].level == WARN)
        text = "{0} Scene(s), about {1} block(s)".format(len(rows), parts)
        if warn:
            text += " — {0} with warnings".format(warn)
        self.summary_label.setText(text)
        self.start_btn.setEnabled(bool(rows))

    def resume_enabled(self) -> bool:
        return self.resume_check.isChecked()

    def selected_scene_ids(self) -> List[str]:
        return [self._rows[i][0].id for i in self._checked_rows()]

    def warning_rows(self):
        return [self._rows[i] for i in self._checked_rows()
                if self._rows[i][1].level == WARN]

    def _on_start(self) -> None:
        warned = self.warning_rows()
        if warned:
            names = "\n".join("  • {0}: {1}".format(s.name, r.summary)
                              for s, r in warned[:10])
            if len(warned) > 10:
                names += "\n  • … and {0} more".format(
                    len(warned) - 10)
            answer = QMessageBox.question(
                self, "Generate All Scenes",
                "{0} checked Scene(s) are not fully set up:\n\n{1}\n\n"
                "Start anyway?".format(len(warned), names),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.accept()
