"""Project → Re-import Book… (Book Import B4,
docs/design/BOOK_IMPORT_DESIGN.md §6).

Shows what a changed source would do to the project, one row per
chapter, before anything changes:

* unchanged — audio kept (also when you edited the scene in the app);
* changed — the scene gets the new text (ticked);
* new — a new scene after its predecessor (ticked);
* edited in both — the book changed AND you edited the scene: kept
  unless you tick it;
* not found — the chapter's start is gone; the scene is kept as is.

Nothing is deleted. Apply is undoable from the result message.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from engine.book_manifest import (
    ST_CHANGED, ST_CONFLICT, ST_MISSING, ST_NEW, ST_UNCHANGED, ReimportPlan,
)

_TICKABLE = (ST_CHANGED, ST_NEW, ST_CONFLICT)


class BookReimportDialog(QDialog):
    def __init__(self, plan: ReimportPlan, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.setWindowTitle("Re-import Book")
        self.resize(760, 520)
        v = QVBoxLayout(self)
        intro = QLabel(
            "Source: {0}\nThe book is split the same way as at the import. "
            "Unchanged chapters keep their audio; ticked chapters get the "
            "new text and need regenerating. Nothing is deleted."
            .format(plan.source_path or "?"))
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        v.addWidget(intro)
        self.hide_unchanged = QCheckBox("Show only what changes")
        self.hide_unchanged.setChecked(True)
        self.hide_unchanged.toggled.connect(self._filter)
        v.addWidget(self.hide_unchanged)
        self.table = QTableWidget(len(plan.rows), 3)
        self.table.setHorizontalHeaderLabels(["Scene", "What happens",
                                              "Characters"])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection)
        for i, r in enumerate(plan.rows):
            name = QTableWidgetItem(r.name)
            if r.status in _TICKABLE:
                name.setFlags(name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                name.setCheckState(Qt.CheckState.Checked if r.apply
                                   else Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, name)
            self.table.setItem(i, 1, QTableWidgetItem(r.label))
            if r.status in (ST_CHANGED, ST_CONFLICT):
                chars = "{0:,} → {1:,}".format(r.old_chars, r.new_chars)
            elif r.status == ST_NEW:
                chars = "{0:,}".format(r.new_chars)
            elif r.status == ST_MISSING:
                chars = "{0:,}".format(r.old_chars)
            else:
                chars = ""
            self.table.setItem(i, 2, QTableWidgetItem(chars.replace(",", " ")))
        self.table.itemChanged.connect(self._on_item_changed)
        v.addWidget(self.table, 1)
        self.summary = QLabel("")
        v.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.apply_btn = buttons.addButton(
            "Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        self.apply_btn.setProperty("accent", "true")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(buttons)
        v.addLayout(row)
        self._filter()
        self._update_summary()

    def _on_item_changed(self, item) -> None:
        if item.column() != 0:
            return
        r = self.plan.rows[item.row()]
        if r.status in _TICKABLE:
            r.apply = item.checkState() == Qt.CheckState.Checked
            self._update_summary()

    def _filter(self) -> None:
        only = self.hide_unchanged.isChecked()
        for i, r in enumerate(self.plan.rows):
            self.table.setRowHidden(i, only and r.status == ST_UNCHANGED)

    def _update_summary(self) -> None:
        n_text = sum(1 for r in self.plan.rows
                     if r.apply and r.status in (ST_CHANGED, ST_CONFLICT))
        n_new = sum(1 for r in self.plan.rows
                    if r.apply and r.status == ST_NEW)
        self.summary.setText(
            "{0}. Apply: {1} scene text{2} replaced, {3} new scene{4}."
            .format(self.plan.summary().capitalize(), n_text,
                    "" if n_text == 1 else "s", n_new,
                    "" if n_new == 1 else "s"))
        self.apply_btn.setEnabled(bool(n_text or n_new))
