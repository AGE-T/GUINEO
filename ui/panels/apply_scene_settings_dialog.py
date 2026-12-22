"""Copy settings from a scene (SCENE_SETTINGS_APPLY_DESIGN.md): the second
page of the Project setup window (it was a dialog of its own).

Left: the source Scene (the active one = what the right panel shows, or
another one from the list) and its setting groups, each with a checkbox and its value. Right: the other
Scenes with what would change, a badge (has audio / no audio / block
overrides / no change / locked) and a checkbox. Apply copies only the
ticked groups to the ticked Scenes; Undo restores them exactly. The
panel changes the Scene objects through ``engine.scene_settings_apply``
and tells the caller through ``applied`` / ``undone`` so it can save.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from engine.scene_settings_apply import (
    DEFAULT_GROUPS, GROUP_DELIVERY, GROUP_GENERATION, GROUP_LABELS,
    GROUP_ORDER, GROUP_SEED, GROUP_VOICE, ScenePlan, apply_settings,
    describe_change, plan_apply, read_value, undo_apply,
)

PANEL_QSS = """
QLabel { color: #E8E8E8; }
QLabel#Muted { color: #8C8C8C; }
QLabel#Title { color: #FFFFFF; font-size: 16px; font-weight: 600; }
QLabel#GroupValue { color: #A0A0A0; }
QLabel#Done { color: #7CC48A; }
QFrame#Group { background: #1C1C1C; border: 1px solid #333333;
               border-radius: 8px; }
QCheckBox { color: #E8E8E8; font-weight: 600; }
QTableWidget { background: #181818; border: 1px solid #333333;
               border-radius: 8px; gridline-color: transparent;
               color: #E8E8E8; }
QTableWidget::item { padding: 4px 6px; border-bottom: 1px solid #262626; }
QPushButton#Link { background: transparent; border: none; color: #B7A6F0;
                   padding: 0 4px; }
QPushButton#Link:hover { text-decoration: underline; }
"""

BADGE_COLORS = {"audio": "#E0A040", "none": "#8C8C8C", "override": "#8C8C8C",
                "same": "#6A6A6A", "locked": "#E06060"}
COL_CHECK, COL_SCENE, COL_BADGE = 0, 1, 2


class ApplySceneSettingsPanel(QWidget):
    """Copy one Scene's settings to other Scenes."""

    applied = Signal(dict)      # the undo snapshot
    undone = Signal(dict)       # the snapshot that was restored
    close_requested = Signal()

    def __init__(self, source_scene, scenes: Sequence[object],
                 locked: Optional[Dict[str, str]] = None,
                 voice_name: Optional[Callable[[str], str]] = None,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("ApplySceneSettingsPanel")
        self.setStyleSheet(PANEL_QSS)
        self._source = source_scene
        self._scenes = list(scenes)
        self._locked = dict(locked or {})
        self._voice_name = voice_name or (lambda v: v)
        self._plans: List[ScenePlan] = []
        self._snapshot: Optional[dict] = None
        self._checked: Dict[str, bool] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(10)
        title = QLabel("Copy settings from a scene")
        title.setObjectName("Title")
        root.addWidget(title)

        body = QHBoxLayout()
        body.setSpacing(12)
        # Left: groups
        left = QVBoxLayout()
        left.setSpacing(8)
        src = QLabel("Copy from")
        src.setObjectName("Muted")
        left.addWidget(src)
        self._source_combo = QComboBox()
        self._source_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._source_combo.setMinimumContentsLength(12)
        if source_scene not in self._scenes:
            self._scenes.insert(0, source_scene)
        for i, s in enumerate(self._scenes):
            name = getattr(s, "name", "") or "Scene {0}".format(i + 1)
            self._source_combo.addItem(
                name + (" (open now)" if s is source_scene else ""))
        self._source_combo.setCurrentIndex(self._scenes.index(source_scene))
        self._source_combo.currentIndexChanged.connect(self._on_source)
        left.addWidget(self._source_combo)
        self._group_values: Dict[str, QLabel] = {}
        self._group_boxes: Dict[str, QCheckBox] = {}
        for g in GROUP_ORDER:
            frame = QFrame()
            frame.setObjectName("Group")
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(10, 8, 10, 8)
            fl.setSpacing(2)
            cb = QCheckBox(GROUP_LABELS[g])
            cb.setChecked(g in DEFAULT_GROUPS)
            cb.toggled.connect(self.refresh)
            val = QLabel(self._group_value(g))
            val.setObjectName("GroupValue")
            val.setWordWrap(True)
            fl.addWidget(cb)
            fl.addWidget(val)
            left.addWidget(frame)
            self._group_boxes[g] = cb
            self._group_values[g] = val
        keep = QLabel("Block overrides (a block's Character voice, its own "
                      "emotion or style) and generated audio stay as they "
                      "are.")
        keep.setObjectName("Muted")
        keep.setWordWrap(True)
        left.addWidget(keep)
        left.addStretch(1)
        left_w = QWidget()
        left_w.setLayout(left)
        left_w.setFixedWidth(250)
        body.addWidget(left_w)

        # Right: scenes
        right = QVBoxLayout()
        right.setSpacing(6)
        top = QHBoxLayout()
        self._count = QLabel()
        top.addWidget(self._count)
        top.addStretch(1)
        sel = QLabel("Select:")
        sel.setObjectName("Muted")
        top.addWidget(sel)
        for text, mode in (("all", "all"), ("no audio", "noaudio"),
                           ("none", "none")):
            b = QPushButton(text)
            b.setObjectName("Link")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, m=mode: self.select(m))
            top.addWidget(b)
        right.addLayout(top)
        self._table = QTableWidget(0, 3)
        self._table.horizontalHeader().setVisible(False)
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection)
        self._table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setWordWrap(True)
        self._table.setShowGrid(False)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(COL_SCENE, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_BADGE,
                                QHeaderView.ResizeMode.ResizeToContents)
        self._table.setColumnWidth(COL_CHECK, 34)
        self._table.itemChanged.connect(self._on_item_changed)
        right.addWidget(self._table, 1)
        body.addLayout(right, 1)
        root.addLayout(body, 1)

        # Footer
        foot = QHBoxLayout()
        self._note = QLabel()
        self._note.setObjectName("Muted")
        self._note.setWordWrap(True)
        foot.addWidget(self._note, 1)
        self._undo_btn = QPushButton("Undo")
        self._undo_btn.setVisible(False)
        self._undo_btn.clicked.connect(self.undo)
        self._close_btn = QPushButton("Cancel")
        self._close_btn.clicked.connect(self.close_requested.emit)
        self._apply_btn = QPushButton("Apply")
        self._apply_btn.setObjectName("PrimaryAction")
        self._apply_btn.clicked.connect(self.apply)
        foot.addWidget(self._undo_btn)
        foot.addWidget(self._close_btn)
        foot.addWidget(self._apply_btn)
        root.addLayout(foot)
        self.refresh()

    # ------------------------------------------------------------------
    def _group_value(self, g: str) -> str:
        s = self._source
        if g == GROUP_VOICE:
            v = read_value(s, "voice_profile_id")
            return self._voice_name(v) if v else "No voice"
        if g == GROUP_DELIVERY:
            parts = [read_value(s, "emotion") or "No emotion",
                     read_value(s, "style") or "no style",
                     "speed " + str(read_value(s, "speed")),
                     "pitch " + str(read_value(s, "pitch")),
                     str(read_value(s, "delivery"))]
            return " · ".join(parts)
        if g == GROUP_GENERATION:
            return ("temp {0:g} · top_p {1:g} · top_k {2} · tokens {3} · "
                    "silence {4:g} s").format(
                        read_value(s, "temperature"), read_value(s, "top_p"),
                        read_value(s, "top_k"),
                        read_value(s, "max_new_tokens"),
                        read_value(s, "append_silence"))
        if g == GROUP_SEED:
            seed = read_value(s, "seed")
            return "Random" if seed is None else "{0} (fixed)".format(seed)
        return ""

    def _on_source(self, index: int) -> None:
        if self._snapshot is not None or not (
                0 <= index < len(self._scenes)):
            return
        self._source = self._scenes[index]
        for g, lab in self._group_values.items():
            lab.setText(self._group_value(g))
        self.refresh()

    def groups(self) -> List[str]:
        return [g for g in GROUP_ORDER if self._group_boxes[g].isChecked()]

    def plans(self) -> List[ScenePlan]:
        return list(self._plans)

    def chosen_ids(self) -> List[str]:
        return [p.scene_id for p in self._plans
                if p.will_change and self._checked.get(p.scene_id, True)]

    def refresh(self, *_args) -> None:
        if self._snapshot is None:      # after Apply the rows stay as they were
            self._plans = plan_apply(self._source, self._scenes,
                                     self.groups(), self._locked)
        t = self._table
        t.blockSignals(True)
        t.setRowCount(len(self._plans))
        for row, p in enumerate(self._plans):
            chk = QTableWidgetItem()
            flags = Qt.ItemFlag.ItemIsEnabled
            if p.will_change and self._snapshot is None:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            chk.setFlags(flags)
            on = p.will_change and self._checked.get(p.scene_id, True)
            chk.setCheckState(Qt.CheckState.Checked if on
                              else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, p.scene_id)
            t.setItem(row, COL_CHECK, chk)
            if p.locked:
                detail = p.lock_reason or "locked"
            elif p.changes:
                vn = self._voice_name
                detail = " · ".join(describe_change(f, o, n, vn)
                                    for f, o, n in p.changes)
                if p.overrides:
                    detail += " · {0} block{1} keep their own".format(
                        p.overrides, "" if p.overrides == 1 else "s")
            else:
                detail = "already matches"
            item = QTableWidgetItem("{0}\n{1}".format(p.name, detail))
            item.setToolTip(detail)
            if not p.will_change:
                item.setForeground(QColor("#8C8C8C"))
            t.setItem(row, COL_SCENE, item)
            if p.locked:
                badge, key = "locked", "locked"
            elif not p.changes:
                badge, key = "no change", "same"
            elif p.has_audio:
                badge, key = "has audio", "audio"
            elif p.overrides:
                badge, key = "{0} override{1}".format(
                    p.overrides, "" if p.overrides == 1 else "s"), \
                    "override"
            else:
                badge, key = "no audio", "none"
            b = QTableWidgetItem(badge)
            b.setForeground(QColor(BADGE_COLORS[key]))
            b.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            t.setItem(row, COL_BADGE, b)
            t.setRowHeight(row, 46)
        t.blockSignals(False)
        self._update_footer()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != COL_CHECK:
            return
        sid = item.data(Qt.ItemDataRole.UserRole)
        self._checked[sid] = item.checkState() == Qt.CheckState.Checked
        self._update_footer()

    def select(self, mode: str) -> None:
        if self._snapshot is not None:
            return
        for p in self._plans:
            if mode == "all":
                self._checked[p.scene_id] = True
            elif mode == "none":
                self._checked[p.scene_id] = False
            else:                                   # no audio
                self._checked[p.scene_id] = not p.has_audio
        self.refresh()

    def _update_footer(self) -> None:
        total = len(self._plans)
        changing = sum(1 for p in self._plans if p.will_change)
        chosen = self.chosen_ids()
        by_id = {p.scene_id: p for p in self._plans}
        with_audio = sum(1 for sid in chosen if by_id[sid].has_audio)
        locked = sum(1 for p in self._plans if p.locked)
        if self._snapshot is not None:
            return
        self._count.setText("{0} scene{1} · {2} will change".format(
            total, "" if total == 1 else "s", changing))
        notes = []
        if not self.groups():
            notes.append("Tick at least one setting group.")
        if with_audio:
            notes.append("{0} scene{1} with audio will be marked "
                         "“settings changed”; the audio stays."
                         .format(with_audio, "" if with_audio == 1 else "s"))
        if locked:
            notes.append("{0} locked while generating.".format(locked))
        self._note.setText("  ".join(notes))
        n = len(chosen)
        self._apply_btn.setText("Apply to {0} scene{1}".format(
            n, "" if n == 1 else "s") if n else "Apply")
        self._apply_btn.setEnabled(n > 0)

    # ------------------------------------------------------------------
    def apply(self) -> Optional[dict]:
        ids = self.chosen_ids()
        if not ids or self._snapshot is not None:
            return None
        snap = apply_settings(self._source, self._scenes, self.groups(), ids,
                              self._locked)
        self._snapshot = snap
        n = len(snap["changed"])
        for cb in self._group_boxes.values():
            cb.setEnabled(False)
        self._source_combo.setEnabled(False)
        self._apply_btn.setVisible(False)
        self._undo_btn.setVisible(True)
        self._close_btn.setText("Close")
        self._note.setObjectName("Done")
        self._note.style().unpolish(self._note)
        self._note.style().polish(self._note)
        self._note.setText("Applied to {0} scene{1}.".format(
            n, "" if n == 1 else "s"))
        self.applied.emit(snap)
        self.refresh()
        return snap

    def undo(self) -> int:
        if self._snapshot is None:
            return 0
        snap, self._snapshot = self._snapshot, None
        n = undo_apply(self._scenes, snap)
        for cb in self._group_boxes.values():
            cb.setEnabled(True)
        self._source_combo.setEnabled(True)
        self._undo_btn.setVisible(False)
        self._apply_btn.setVisible(True)
        self._close_btn.setText("Cancel")
        self._note.setObjectName("Muted")
        self._note.style().unpolish(self._note)
        self._note.style().polish(self._note)
        self.undone.emit(snap)
        self.refresh()
        self._note.setText("Undone — {0} scene{1} restored.".format(
            n, "" if n == 1 else "s"))
        return n

    @property
    def snapshot(self) -> Optional[dict]:
        return self._snapshot
