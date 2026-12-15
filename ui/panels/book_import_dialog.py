"""Book Import preview dialog (design: docs/design/BOOK_IMPORT_DESIGN.md §5).

Shows one row per future Scene (chapter) of a parsed book. The user can
include/skip rows, rename them, merge a chapter with the next one, split
a chapter at one of its headings, and choose the destination (new
Project or the current one). Accepting returns the edited chapter list;
the main window creates the Scenes.
"""
from __future__ import annotations

import os
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QPushButton, QRadioButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from engine.book_sources import (
    CLEANUPS, apply_cleanups, cleanup_counts, default_cleanups,
)
from engine.book_import import (
    BookChapter, book_title, merge_short_chapters, merge_with_next,
    parse_book,
    split_chapter, chapter_text,
)

#: Measured generation speed on the reference GPU (P3.49 §7.4): seconds of
#: compute per second of audio. Used only for the rough estimate line.
GENERATION_RTF = 1.85

COL_INCLUDE, COL_NO, COL_NAME, COL_CHARS, COL_MIN, COL_START = range(6)


def _hours(minutes: float) -> str:
    h, m = divmod(int(round(minutes)), 60)
    return "{0} h {1:02d} min".format(h, m) if h else "{0} min".format(m)


class BookImportDialog(QDialog):
    """Preview and edit the chapter split before creating Scenes."""

    def __init__(self, text: str, source_path: str, parent=None,
                 has_current_project: bool = False,
                 current_project_name: str = "",
                 kind: str = "markdown", notes=None, title: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Import Book")
        self.setMinimumSize(900, 600)
        # B5: the converted source; the clean-ups chosen below make
        # self._text (what is split and imported).
        self._raw = text
        self._kind = kind
        self._counts = cleanup_counts(text)
        self._cleanups = default_cleanups(text, kind)
        self._text, _ = apply_cleanups(text, self._cleanups)
        self._source_path = source_path
        self._chapters: List[BookChapter] = []
        self._filling = False

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        src = QLabel("Source: {0}".format(os.path.basename(source_path)))
        src.setToolTip(source_path)
        layout.addWidget(src)

        # Destination
        dest = QHBoxLayout()
        self._new_project_rb = QRadioButton("New Project:")
        # B5: a .docx / .epub names the project after its own title
        # (metadata), not after its first heading.
        self._project_name = QLineEdit(
            title or (book_title(text) if kind == "markdown" else "")
            or os.path.splitext(os.path.basename(source_path))[0])
        self._current_project_rb = QRadioButton(
            "Add to current Project ({0})".format(current_project_name)
            if current_project_name else "Add to current Project")
        self._new_project_rb.setChecked(True)
        self._current_project_rb.setEnabled(has_current_project)
        self._new_project_rb.toggled.connect(self._project_name.setEnabled)
        dest.addWidget(self._new_project_rb)
        dest.addWidget(self._project_name, 1)
        dest.addSpacing(16)
        dest.addWidget(self._current_project_rb)
        layout.addLayout(dest)

        # Options
        opts = QHBoxLayout()
        self._pause_cb = QCheckBox("Long pause after headings")
        self._pause_cb.setChecked(True)
        self._pause_cb.setToolTip(
            "Adds {long_pause} after each chapter / section heading so the "
            "title is followed by a clear pause.")
        self._merge_cb = QCheckBox("Merge chapters shorter than ~1 minute "
                                   "into the next one")
        self._merge_cb.setChecked(True)
        self._merge_cb.toggled.connect(self._reparse)
        opts.addWidget(self._pause_cb)
        opts.addSpacing(16)
        opts.addWidget(self._merge_cb)
        opts.addStretch()
        layout.addLayout(opts)
        self._wizard_cb = QCheckBox("Set up voices and style after the "
                                    "import (setup wizard)")
        self._wizard_cb.setChecked(True)
        layout.addWidget(self._wizard_cb)

        # B5: conversion notes and clean-up options (each with its count,
        # each switchable off; shown only when it finds something).
        for note in notes or []:
            lab = QLabel("Note: " + note)
            lab.setObjectName("Muted")
            lab.setWordWrap(True)
            layout.addWidget(lab)
        self._cleanup_cbs = {}
        clean = QHBoxLayout()
        clean.addWidget(QLabel("Clean-up:"))
        for c in CLEANUPS:
            n = self._counts.get(c.key, 0)
            if not n:
                continue
            cb = QCheckBox("{0} ({1})".format(c.label, n))
            cb.setToolTip(c.note)
            cb.setChecked(c.key in self._cleanups)
            cb.toggled.connect(self._on_cleanup_toggled)
            self._cleanup_cbs[c.key] = cb
            clean.addWidget(cb)
        if not self._cleanup_cbs:
            none = QLabel("nothing to clean in this source")
            none.setObjectName("Muted")
            clean.addWidget(none)
        clean.addStretch()
        layout.addLayout(clean)

        # Table
        self._table = QTableWidget(0, 6)
        self._table.setHorizontalHeaderLabels(
            ["", "#", "Scene name", "Chars", "Minutes", "Starts with"])
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (COL_INCLUDE, COL_NO, COL_CHARS, COL_MIN):
            hdr.setSectionResizeMode(
                col, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(COL_START, QHeaderView.ResizeMode.Interactive)
        self._table.setColumnWidth(COL_START, 260)
        self._table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._table, 1)

        # Row actions
        row = QHBoxLayout()
        self._merge_btn = QPushButton("Merge with next")
        self._merge_btn.clicked.connect(self._on_merge)
        self._split_btn = QPushButton("Split at heading…")
        self._split_btn.clicked.connect(self._on_split)
        self._reset_btn = QPushButton("Reset")
        self._reset_btn.clicked.connect(self._reparse)
        for b in (self._merge_btn, self._split_btn, self._reset_btn):
            row.addWidget(b)
        row.addStretch()
        layout.addLayout(row)

        self._totals = QLabel()
        layout.addWidget(self._totals)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(90)
        cancel.clicked.connect(self.reject)
        self._import_btn = QPushButton("Import")
        self._import_btn.setMinimumWidth(110)
        self._import_btn.setDefault(True)
        self._import_btn.clicked.connect(self._on_accept)
        buttons.addWidget(cancel)
        buttons.addWidget(self._import_btn)
        layout.addLayout(buttons)

        self._reparse()

    # ------------------------------------------------------------------
    # Results
    # ------------------------------------------------------------------
    @property
    def chapters(self) -> List[BookChapter]:
        return self._chapters

    def kept_chapters(self) -> List[BookChapter]:
        return [c for c in self._chapters if not c.skip]

    def cleaned_text(self) -> str:
        """The text that is split and imported (after the clean-ups)."""
        return self._text

    def cleanups(self) -> List[str]:
        return list(self._cleanups)

    def source_kind(self) -> str:
        return self._kind

    def _on_cleanup_toggled(self, _on: bool) -> None:
        self._cleanups = [c.key for c in CLEANUPS
                          if c.key in self._cleanup_cbs
                          and self._cleanup_cbs[c.key].isChecked()]
        self._text, _ = apply_cleanups(self._raw, self._cleanups)
        self._reparse()

    def pause_after_headings(self) -> bool:
        return self._pause_cb.isChecked()

    def open_setup_wizard(self) -> bool:
        return self._wizard_cb.isChecked()

    def new_project_name(self) -> Optional[str]:
        """The new Project's name, or None when adding to the current."""
        if self._current_project_rb.isChecked():
            return None
        return self._project_name.text().strip()

    # ------------------------------------------------------------------
    # Table
    # ------------------------------------------------------------------
    def _reparse(self) -> None:
        self._chapters = parse_book(self._text)
        if self._merge_cb.isChecked():
            merge_short_chapters(self._chapters)
        self._fill()

    def _fill(self) -> None:
        self._filling = True
        try:
            self._table.setRowCount(len(self._chapters))
            number = 0
            for r, ch in enumerate(self._chapters):
                inc = QTableWidgetItem()
                inc.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                             | Qt.ItemFlag.ItemIsEnabled
                             | Qt.ItemFlag.ItemIsSelectable)
                inc.setCheckState(Qt.CheckState.Unchecked if ch.skip
                                  else Qt.CheckState.Checked)
                self._table.setItem(r, COL_INCLUDE, inc)
                if not ch.skip:
                    number += 1
                self._set_ro(r, COL_NO, "{0:02d}".format(number)
                             if not ch.skip else "—")
                name = QTableWidgetItem(ch.title)
                self._table.setItem(r, COL_NAME, name)
                self._set_ro(r, COL_CHARS, "{0:,}".format(ch.chars)
                             .replace(",", " "), right=True)
                self._set_ro(r, COL_MIN, "{0:.1f}".format(ch.minutes),
                             right=True)
                start = " ".join(chapter_text(ch, False).split())[:120]
                self._set_ro(r, COL_START, start)
        finally:
            self._filling = False
        self._update_totals()

    def _set_ro(self, r, c, text, right=False):
        it = QTableWidgetItem(text)
        it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        if right:
            it.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(r, c, it)

    def _update_totals(self) -> None:
        kept = self.kept_chapters()
        minutes = sum(c.minutes for c in kept)
        chars = sum(c.chars for c in kept)
        self._totals.setText(
            "{0} Scenes · {1:,} characters · ≈ {2} of audio · "
            "generation ≈ {3} (at ~{4}× real time on the GPU)".format(
                len(kept), chars, _hours(minutes),
                _hours(minutes * GENERATION_RTF), GENERATION_RTF)
            .replace(",", " "))
        self._import_btn.setEnabled(bool(kept))

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling:
            return
        r = item.row()
        if not 0 <= r < len(self._chapters):
            return
        ch = self._chapters[r]
        if item.column() == COL_INCLUDE:
            ch.skip = item.checkState() != Qt.CheckState.Checked
            self._fill()
        elif item.column() == COL_NAME:
            ch.title = item.text().strip() or ch.title

    def _selected(self) -> Optional[int]:
        rows = self._table.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def _on_merge(self) -> None:
        r = self._selected()
        if r is None or r >= len(self._chapters) - 1:
            return
        merge_with_next(self._chapters, r)
        self._fill()
        self._table.selectRow(r)

    def _on_split(self) -> None:
        r = self._selected()
        if r is None:
            return
        ch = self._chapters[r]
        options = [(i, s.heading) for i, s in enumerate(ch.sections)
                   if i > 0 and s.heading]
        if not options:
            return
        labels = ["{0}. {1}".format(n + 1, h)
                  for n, (_i, h) in enumerate(options)]
        choice, ok = QInputDialog.getItem(
            self, "Split chapter", "Start a new Scene at heading:",
            labels, 0, False)
        if not ok:
            return
        split_chapter(self._chapters, r, options[labels.index(choice)][0])
        self._fill()
        self._table.selectRow(r + 1)

    def _on_accept(self) -> None:
        if self._new_project_rb.isChecked() and not self.new_project_name():
            self._project_name.setFocus()
            return
        if self.kept_chapters():
            self.accept()
