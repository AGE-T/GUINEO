"""Pronunciation dictionary dialogs
(docs/design/PRONUNCIATION_AND_TEXT_CHECK_DESIGN.md §1.4).

* ``AddWordDialog`` — one word: Say as, Match, where (this project / all
  my projects), ▶ Listen (a preview generation of the reading).
* ``PronunciationDialog`` — the whole dictionary: This project · My
  dictionary · Packs & check (pack cards, check level cards, ignored
  words).

Nothing here touches Scene text: the dictionary acts at generation time
in the engine, and the main window stores the result.
"""
from __future__ import annotations

import copy
from typing import Any, Callable, Dict, List, Optional, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QPushButton, QRadioButton, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from engine.pronunciation import (
    MATCH_LABELS, MATCH_MODES, MATCH_START, PACK_ORDER, PACKS,
    normalise_entry,
)
from engine.text_check import LEVELS
from ui.panels.setup_wizard_dialog import DIALOG_QSS, CardGroup, ChoiceCard

SCOPE_PROJECT = "project"
SCOPE_MINE = "mine"


def _muted(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("Muted")
    lab.setWordWrap(True)
    return lab


TABLE_ROW_H = 36
TABLE_EDITOR_QSS = """
QTableWidget QLineEdit {
    padding: 2px 6px; margin: 0px; border-radius: 3px; min-height: 0px;
}
QTableWidget QComboBox {
    padding: 2px 6px; margin: 0px 4px; border-radius: 3px; min-height: 24px;
}
"""


def _match_combo(current: str = MATCH_START) -> QComboBox:
    combo = QComboBox()
    for m in MATCH_MODES:
        combo.addItem(MATCH_LABELS[m], m)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    return combo


class AddWordDialog(QDialog):
    """Add or change one word."""
    listen_requested = Signal(str, str)     # key, text

    def __init__(self, word: str = "", say: str = "",
                 match: str = MATCH_START, scope: str = SCOPE_PROJECT,
                 can_listen: bool = True, play: Optional[Callable] = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pronunciation")
        self.setMinimumWidth(440)
        self._play = play
        self._samples: Dict[str, str] = {}
        self._n = 0
        v = QVBoxLayout(self)
        v.addWidget(_muted("How should this word be read? The text stays "
                           "as it is; the reading is used whenever audio is "
                           "generated."))
        form = QFormLayout()
        self.word_edit = QLineEdit(word)
        self.say_edit = QLineEdit(say)
        self.say_edit.setPlaceholderText("e.g. á-cé-iksz, doktor, ájfón")
        self.match_combo = _match_combo(match)
        self.match_combo.setToolTip(
            "Word start keeps Hungarian suffixes: ACX-et → á-cé-ikszet.")
        form.addRow("Word in the text", self.word_edit)
        say_row = QHBoxLayout()
        say_row.addWidget(self.say_edit, 1)
        self.listen_btn = QPushButton("▶ Listen")
        self.listen_btn.setEnabled(can_listen)
        self.listen_btn.setToolTip(
            "Generate a short sample of the reading (needs the model)."
            if can_listen else "Load the model to listen.")
        self.listen_btn.clicked.connect(self._on_listen)
        say_row.addWidget(self.listen_btn)
        form.addRow("Read it as", say_row)
        form.addRow("Match", self.match_combo)
        v.addLayout(form)
        scope_row = QHBoxLayout()
        self.project_rb = QRadioButton("This project")
        self.mine_rb = QRadioButton("All my projects")
        (self.mine_rb if scope == SCOPE_MINE else self.project_rb
         ).setChecked(True)
        scope_row.addWidget(QLabel("Use in:"))
        scope_row.addWidget(self.project_rb)
        scope_row.addWidget(self.mine_rb)
        scope_row.addStretch(1)
        v.addLayout(scope_row)
        self.status = _muted("")
        v.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_ok)
        buttons.rejected.connect(self.reject)
        self._ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        v.addWidget(buttons)
        self.word_edit.textChanged.connect(self._update_ok)
        self.say_edit.textChanged.connect(self._update_ok)
        self._update_ok()
        (self.say_edit if word else self.word_edit).setFocus()

    def _update_ok(self) -> None:
        self._ok.setEnabled(bool(self.word_edit.text().strip()
                                 and self.say_edit.text().strip()))

    def _on_listen(self) -> None:
        say = self.say_edit.text().strip()
        if not say:
            return
        self._n += 1
        self.status.setText("Generating a sample…")
        self.listen_requested.emit("dict{0}".format(self._n),
                                   say.rstrip(".!?") + ".")

    def sample_ready(self, key: str, path: str) -> None:
        self._samples[key] = path
        self.status.setText("Playing the sample.")
        if self._play is not None:
            self._play(path)

    def sample_failed(self, key: str, message: str) -> None:
        self.status.setText("No sample: " + message)

    def sample_paths(self) -> List[str]:
        return list(self._samples.values())

    def _on_ok(self) -> None:
        if self.entry() is not None:
            self.accept()

    def entry(self) -> Optional[Dict[str, str]]:
        return normalise_entry({"word": self.word_edit.text(),
                                "say": self.say_edit.text(),
                                "match": self.match_combo.currentData()})

    def scope(self) -> str:
        return SCOPE_MINE if self.mine_rb.isChecked() else SCOPE_PROJECT


class _EntryTable(QWidget):
    """Word · Read it as · Match · Note, editable."""

    def __init__(self, entries: Sequence[Dict[str, Any]], parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["Word", "Read it as", "Match", "Note"])
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 140)
        self.table.verticalHeader().setVisible(False)
        # Rows tall enough for an editor, and compact editors inside the
        # cells: the theme's input padding (6px 8px) and rounding squeezed
        # the cell editor and the Match combo into a thin pill whose text
        # was cut off (user report 2026-12-15).
        self.table.verticalHeader().setDefaultSectionSize(TABLE_ROW_H)
        self.table.setStyleSheet(TABLE_EDITOR_QSS)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        fm = _match_combo().fontMetrics()
        self.table.setColumnWidth(2, max(
            fm.horizontalAdvance(MATCH_LABELS[m]) for m in MATCH_MODES) + 96)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        v.addWidget(self.table, 1)
        row = QHBoxLayout()
        add = QPushButton("Add word")
        add.clicked.connect(lambda: self.add_entry({}, edit=True))
        rem = QPushButton("Remove")
        rem.clicked.connect(self._remove)
        row.addWidget(add)
        row.addWidget(rem)
        row.addStretch(1)
        self.count = _muted("")
        row.addWidget(self.count)
        v.addLayout(row)
        for e in entries:
            self.add_entry(e)
        self._update_count()

    def add_entry(self, e: Dict[str, Any], edit: bool = False) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(e.get("word", "")))
        self.table.setItem(r, 1, QTableWidgetItem(e.get("say", "")))
        self.table.setCellWidget(r, 2, _match_combo(
            e.get("match", MATCH_START)))
        self.table.setItem(r, 3, QTableWidgetItem(e.get("note", "")))
        self._update_count()
        if edit:
            self.table.setCurrentCell(r, 0)
            self.table.editItem(self.table.item(r, 0))

    def _remove(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()},
                      reverse=True)
        for r in rows:
            self.table.removeRow(r)
        self._update_count()

    def _update_count(self) -> None:
        n = self.table.rowCount()
        self.count.setText("{0} word{1}".format(n, "" if n == 1 else "s"))

    def entries(self) -> List[Dict[str, str]]:
        out = []
        for r in range(self.table.rowCount()):
            def txt(c):
                it = self.table.item(r, c)
                return it.text() if it is not None else ""
            combo = self.table.cellWidget(r, 2)
            e = normalise_entry({"word": txt(0), "say": txt(1),
                                 "match": combo.currentData() if combo
                                 else MATCH_START, "note": txt(3)})
            if e:
                out.append(e)
        return out


class PronunciationDialog(QDialog):
    """Project → Pronunciation Dictionary…"""

    def __init__(self, settings: Dict[str, Any],
                 my_entries: Sequence[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pronunciation Dictionary")
        self.setStyleSheet(DIALOG_QSS)          # the wizard's cards
        self.resize(720, 520)
        self._settings = copy.deepcopy(settings)
        v = QVBoxLayout(self)
        v.addWidget(_muted(
            "How words are read when audio is generated. The book and the "
            "scene text are never changed. A change applies to the next "
            "generation; audio that already exists stays as it is."))
        self.tabs = QTabWidget()
        self.project_table = _EntryTable(self._settings.get("entries", []))
        self.mine_table = _EntryTable(my_entries)
        self.tabs.addTab(self.project_table, "This project")
        self.tabs.addTab(self.mine_table, "My dictionary (all projects)")
        self.tabs.addTab(self._build_packs(), "Packs && check")
        v.addWidget(self.tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)

    def _build_packs(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.addWidget(QLabel("Built-in packs"))
        self._pack_boxes: Dict[str, QCheckBox] = {}
        packs = self._settings.get("packs", [])
        for key in PACK_ORDER:
            p = PACKS[key]
            box = QCheckBox("{0} — {1}".format(p["label"], p["note"]).replace("&", "&&"))
            box.setChecked(key in packs)
            box.setToolTip(", ".join("{0} → {1}".format(
                e["word"], e["say"]) for e in p["entries"]))
            self._pack_boxes[key] = box
            v.addWidget(box)
        v.addSpacing(8)
        v.addWidget(QLabel("Text check"))
        self.level_cards = CardGroup(columns=2)
        for key, info in LEVELS.items():
            self.level_cards.add(ChoiceCard(key, info["label"],
                                            info["note"]))
        self.level_cards.set_current(self._settings.get("check_level",
                                                        "essential"))
        v.addWidget(self.level_cards)
        v.addSpacing(8)
        v.addWidget(QLabel("Ignored words"))
        self.ignore_list = QListWidget()
        self.ignore_list.addItems(self._settings.get("ignore", []))
        self.ignore_list.setMaximumHeight(110)
        v.addWidget(self.ignore_list)
        unignore = QPushButton("Check these again")
        unignore.clicked.connect(lambda: [
            self.ignore_list.takeItem(self.ignore_list.row(i))
            for i in self.ignore_list.selectedItems()])
        row = QHBoxLayout()
        row.addWidget(unignore)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)
        return page

    def settings(self) -> Dict[str, Any]:
        out = copy.deepcopy(self._settings)
        out["entries"] = self.project_table.entries()
        out["packs"] = [k for k in PACK_ORDER
                        if self._pack_boxes[k].isChecked()]
        out["check_level"] = self.level_cards.current() or "essential"
        out["ignore"] = [self.ignore_list.item(i).text()
                         for i in range(self.ignore_list.count())]
        return out

    def my_entries(self) -> List[Dict[str, str]]:
        return self.mine_table.entries()
