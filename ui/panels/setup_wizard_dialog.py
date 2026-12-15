"""Project setup wizard (docs/design/SETUP_WIZARD_DESIGN.md).

Six steps, each a set of named cards (preset-first; exact values only in
a folded *Fine-tune*): what you are making → voices → reading style →
listen → scenes → sound and finish. Pure UI over ``engine.project_setup``;
the dialog applies the setup to the project itself (like Apply Settings)
and emits ``applied`` / ``undone`` so MainWindow saves and refreshes.

Things that need the rest of the app go out as signals / callables:
``play`` (a voice reference or a sample), ``sample_requested`` (MainWindow
runs a *preview* generation — never the batch, never stored on a Scene),
``load_model_requested``, ``add_voice_requested`` and
``open_batch_requested`` (opens Generate All Scenes; nothing starts by
itself).
"""
from __future__ import annotations

import copy
import os
from typing import Any, Callable, Dict, List, Optional, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QScrollArea, QStackedWidget, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from engine.eq import TONE_ORDER, TONE_PRESETS
from engine.mastering import DYNAMICS_PRESETS, PRESETS
from engine.project_setup import (
    FREEDOM_LEVELS, KIND_ORDER, PROJECT_KINDS, READING_STYLES,
    SCENES_ALL, SCENES_CHOSEN, SCENES_WITHOUT_AUDIO, STYLE_ORDER,
    SetupChoices, apply_setup, choices_for_kind, choices_from_project,
    has_audio, plan_setup, style_is_custom, style_values, summary,
    undo_setup,
)

DIALOG_QSS = """
QDialog#SetupWizard { background: #141414; }
QLabel { color: #E8E8E8; }
QLabel#Muted { color: #8C8C8C; }
QLabel#Title { color: #FFFFFF; font-size: 16px; font-weight: 600; }
QLabel#Step { color: #8C8C8C; }
QLabel#Done { color: #7CC48A; }
QLabel#Warn { color: #E0A040; }
QListWidget#Steps { background: #181818; border: none; color: #C8C8C8;
                    outline: none; }
QListWidget#Steps::item { padding: 8px 10px; border-radius: 6px; }
QListWidget#Steps::item:selected { background: #262626; color: #FFFFFF; }
QFrame#Card { background: #1C1C1C; border: 1px solid #333333;
              border-radius: 8px; }
QFrame#Card:hover { border-color: #5A5A5A; }
QFrame#Card[selected="true"] { border: 2px solid #B7A6F0;
                               background: #211F2A; }
QLabel#CardTitle { color: #FFFFFF; font-weight: 600; }
QLabel#CardNote { color: #9A9A9A; }
QFrame#Row { background: #1C1C1C; border: 1px solid #2E2E2E;
             border-radius: 6px; }
QTableWidget { background: #181818; border: 1px solid #333333;
               gridline-color: #262626; color: #E8E8E8; }
"""
LOUDNESS_ORDER = ("audiobook", "podcast", "streaming")
STEP_TITLES = ("What are you making?", "Voices", "Reading style", "Listen",
               "Scenes", "Sound and finish")
NEIGHBOUR = {"calm": "lively", "lively": "calm", "conversational": "calm",
             "bedtime": "calm", "documentary": "calm",
             "dramatic": "lively"}
SPEEDS = ("Very Slow", "Slow", "Normal", "Fast", "Very Fast")
PITCHES = ("Low", "Normal", "High")
EXPRESSIONS = (("Expressive Low", "Subtle"), ("Normal", "Natural"),
               ("Expressive High", "Animated"))
EMOTIONS = (None, "Elation", "Sadness", "Anger", "Contentment", "Fear",
            "Enthusiasm", "Amusement", "Determination", "Affection",
            "Contemplation", "Surprise", "Awe", "Longing")


class ChoiceCard(QFrame):
    """A clickable preset card: title + one-line note."""
    clicked = Signal(str)

    def __init__(self, key: str, title: str, note: str = "",
                 extra: Optional[QWidget] = None, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("Card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("selected", False)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = QLabel(title)
        self.title.setObjectName("CardTitle")
        self.note = QLabel(note)
        self.note.setObjectName("CardNote")
        self.note.setWordWrap(True)
        text.addWidget(self.title)
        if note:
            text.addWidget(self.note)
        lay.addLayout(text, 1)
        if extra is not None:
            lay.addWidget(extra, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_selected(self, on: bool) -> None:
        if bool(self.property("selected")) != bool(on):
            self.setProperty("selected", bool(on))
            self.style().unpolish(self)
            self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)
        super().mousePressEvent(event)


class CardGroup(QWidget):
    """Cards in a grid, one selected."""
    selected = Signal(str)

    def __init__(self, columns: int = 2, parent=None):
        super().__init__(parent)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(8)
        self._cols = columns
        self.cards: Dict[str, ChoiceCard] = {}
        self._key: Optional[str] = None

    def add(self, card: ChoiceCard) -> ChoiceCard:
        n = len(self.cards)
        self._grid.addWidget(card, n // self._cols, n % self._cols)
        self.cards[card.key] = card
        card.clicked.connect(self._on_click)
        return card

    def clear(self) -> None:
        for c in self.cards.values():
            c.setParent(None)
            c.deleteLater()
        self.cards.clear()
        self._key = None

    def _on_click(self, key: str) -> None:
        self.set_current(key)
        self.selected.emit(key)

    def set_current(self, key: Optional[str]) -> None:
        self._key = key
        for k, c in self.cards.items():
            c.set_selected(k == key)

    def current(self) -> Optional[str]:
        return self._key


def _muted(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("Muted")
    lab.setWordWrap(True)
    return lab


class SetupWizardDialog(QDialog):
    applied = Signal(dict)                 # undo snapshot
    undone = Signal(dict)
    sample_requested = Signal(str, str, str, dict)   # key, text, voice, values
    load_model_requested = Signal()
    add_voice_requested = Signal()
    open_batch_requested = Signal()

    def __init__(self, project, voices: Sequence[Dict[str, Any]],
                 active_scene=None, locked: Optional[Dict[str, str]] = None,
                 model_loaded: bool = False,
                 play: Optional[Callable[[str], None]] = None,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("SetupWizard")
        self.setWindowTitle("Project setup")
        self.setStyleSheet(DIALOG_QSS)
        self.resize(900, 620)
        self._project = project
        self._voice_list: List[Dict[str, Any]] = list(voices)
        self._locked = dict(locked or {})
        self._model_loaded = bool(model_loaded)
        self._play = play or (lambda _p: None)
        self._choices: SetupChoices = choices_from_project(project,
                                                          active_scene)
        if not self._choices.narrator_voice_id and self._voice_list:
            self._choices.narrator_voice_id = self._voice_list[0]["id"]
        self._snapshot: Optional[Dict[str, Any]] = None
        self._samples: Dict[str, str] = {}        # style key → wav path
        self._visited = {0}
        self._step = 0

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        side = QWidget()
        side.setFixedWidth(210)
        side.setStyleSheet("background: #181818;")
        sv = QVBoxLayout(side)
        sv.setContentsMargins(12, 16, 12, 16)
        head = QLabel("Project setup")
        head.setObjectName("Title")
        sv.addWidget(head)
        sv.addWidget(_muted(getattr(project, "name", "") or ""))
        sv.addSpacing(8)
        self._steps = QListWidget()
        self._steps.setObjectName("Steps")
        for i, t in enumerate(STEP_TITLES):
            self._steps.addItem(QListWidgetItem("{0}  {1}".format(i + 1, t)))
        self._steps.currentRowChanged.connect(self._on_step_clicked)
        sv.addWidget(self._steps, 1)
        root.addWidget(side)

        main = QVBoxLayout()
        main.setContentsMargins(20, 16, 20, 14)
        main.setSpacing(10)
        self._step_label = QLabel()
        self._step_label.setObjectName("Step")
        self._title = QLabel()
        self._title.setObjectName("Title")
        main.addWidget(self._step_label)
        main.addWidget(self._title)
        self._pages = QStackedWidget()
        for build in (self._build_kind, self._build_voices,
                      self._build_style, self._build_listen,
                      self._build_scenes, self._build_finish):
            page = build()
            scroll = QScrollArea()
            scroll.setWidget(page)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > "
                                 "QWidget { background: transparent; }")
            self._pages.addWidget(scroll)
        main.addWidget(self._pages, 1)
        nav = QHBoxLayout()
        self._back = QPushButton("Back")
        self._back.clicked.connect(self.back)
        self._skip = QPushButton("Skip")
        self._skip.setToolTip("Go on without changing anything here.")
        self._skip.clicked.connect(self.skip)
        self._next = QPushButton("Next")
        self._next.setObjectName("PrimaryAction")
        self._next.setDefault(True)
        self._next.clicked.connect(self.next)
        self._close = QPushButton("Cancel")
        self._close.clicked.connect(self.reject)
        nav.addWidget(self._close)
        nav.addStretch(1)
        nav.addWidget(self._back)
        nav.addWidget(self._skip)
        nav.addWidget(self._next)
        main.addLayout(nav)
        holder = QWidget()
        holder.setLayout(main)
        root.addWidget(holder, 1)
        self._load_choices()
        self.go_to(0)

    # ------------------------------------------------------------------
    # Step 1 — kind
    # ------------------------------------------------------------------
    def _build_kind(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_muted("This only sets good starting choices for the "
                           "next steps — you can change all of them."))
        self._kind_cards = CardGroup(2)
        for k in KIND_ORDER:
            self._kind_cards.add(ChoiceCard(k, PROJECT_KINDS[k]["label"],
                                            PROJECT_KINDS[k]["note"]))
        self._kind_cards.selected.connect(self._on_kind)
        v.addWidget(self._kind_cards)
        form = QFormLayout()
        self._name = QLineEdit(getattr(self._project, "name", "") or "")
        self._name.setPlaceholderText("My audiobook")
        form.addRow("Project name", self._name)
        v.addLayout(form)
        scenes = list(getattr(self._project, "scenes", None) or [])
        chars = list(getattr(self._project, "characters", None) or [])
        with_audio = sum(1 for s in scenes if has_audio(s))
        self._facts = _muted("{0} scene{1} · {2} character{3} · {4} with "
                             "audio".format(len(scenes),
                                            "" if len(scenes) == 1 else "s",
                                            len(chars),
                                            "" if len(chars) == 1 else "s",
                                            with_audio))
        v.addWidget(self._facts)
        v.addStretch(1)
        return page

    def _on_kind(self, key: str) -> None:
        self._choices = choices_for_kind(key, self._choices)
        self._load_choices()

    # ------------------------------------------------------------------
    # Step 2 — voices
    # ------------------------------------------------------------------
    def _build_voices(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_muted("Pick the narrator. ▶ plays the voice's own "
                           "sample."))
        self._voice_cards = CardGroup(3)
        self._voice_cards.selected.connect(self._on_narrator)
        v.addWidget(self._voice_cards)
        add = QPushButton("Add a voice…")
        add.setToolTip("Opens the Voice Library to clone a new voice.")
        add.clicked.connect(self.add_voice_requested.emit)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addStretch(1)
        v.addLayout(row)
        self._chars_title = QLabel("Characters")
        self._chars_title.setObjectName("CardTitle")
        v.addWidget(self._chars_title)
        self._chars_box = QVBoxLayout()
        self._chars_box.setSpacing(4)
        v.addLayout(self._chars_box)
        self._char_combos: Dict[str, QComboBox] = {}
        v.addStretch(1)
        self._fill_voices()
        return page

    def _voice(self, vid: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((x for x in self._voice_list if x["id"] == vid), None)

    def voice_name(self, vid: Optional[str]) -> str:
        x = self._voice(vid)
        return x["name"] if x else (vid or "none")

    def _play_btn(self, path: str) -> QToolButton:
        b = QToolButton()
        b.setText("▶")
        b.setToolTip("Play the voice sample")
        b.setEnabled(bool(path) and os.path.isfile(path))
        b.clicked.connect(lambda _c=False, p=path: self._play(p))
        return b

    def set_voices(self, voices: Sequence[Dict[str, Any]]) -> None:
        self._voice_list = list(voices)
        self._fill_voices()

    def _fill_voices(self) -> None:
        self._voice_cards.clear()
        for x in self._voice_list:
            dur = x.get("duration") or 0
            note = "{0:.0f} s sample".format(dur) if dur else ""
            self._voice_cards.add(ChoiceCard(
                x["id"], x["name"], note,
                self._play_btn(x.get("reference_path", ""))))
        self._voice_cards.set_current(self._choices.narrator_voice_id)
        while self._chars_box.count():
            w = self._chars_box.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._char_combos.clear()
        chars = list(getattr(self._project, "characters", None) or [])
        self._chars_title.setVisible(bool(chars))
        for ch in chars:
            row = QFrame()
            row.setObjectName("Row")
            h = QHBoxLayout(row)
            h.setContentsMargins(10, 4, 6, 4)
            h.addWidget(QLabel(ch.name or ch.id), 1)
            combo = QComboBox()
            combo.addItem("Same as narrator", "")
            for x in self._voice_list:
                combo.addItem(x["name"], x["id"])
            cur = (self._choices.character_voices or {}).get(ch.id, "")
            combo.setCurrentIndex(max(0, combo.findData(cur)))
            combo.currentIndexChanged.connect(
                lambda _i, cid=ch.id, c=combo: self._on_char_voice(cid, c))
            combo.setMinimumWidth(200)
            h.addWidget(combo)
            play = QToolButton()
            play.setText("▶")
            play.setToolTip("Play this character's voice sample")
            play.clicked.connect(
                lambda _c=False, c=combo: self._play_char(c))
            h.addWidget(play)
            self._chars_box.addWidget(row)
            self._char_combos[ch.id] = combo

    def _play_char(self, combo: QComboBox) -> None:
        vid = combo.currentData() or self._choices.narrator_voice_id
        x = self._voice(vid)
        if x and x.get("reference_path"):
            self._play(x["reference_path"])

    def _on_narrator(self, vid: str) -> None:
        self._choices.narrator_voice_id = vid
        self._samples.clear()

    def _on_char_voice(self, cid: str, combo: QComboBox) -> None:
        self._choices.character_voices[cid] = combo.currentData() or ""

    # ------------------------------------------------------------------
    # Step 3 — reading style
    # ------------------------------------------------------------------
    def _build_style(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_muted("How the text is read: pace, expression and "
                           "how freely the model may interpret it."))
        self._style_cards = CardGroup(2)
        for k in STYLE_ORDER:
            self._style_cards.add(ChoiceCard(k, READING_STYLES[k]["label"],
                                             READING_STYLES[k]["note"]))
        self._style_cards.selected.connect(self._on_style)
        v.addWidget(self._style_cards)
        self._style_custom = QLabel()
        self._style_custom.setObjectName("Warn")
        v.addWidget(self._style_custom)
        self._fine_btn = QToolButton()
        self._fine_btn.setText("Fine-tune")
        self._fine_btn.setCheckable(True)
        self._fine_btn.setArrowType(Qt.ArrowType.RightArrow)
        self._fine_btn.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._fine_btn.toggled.connect(self.set_fine_tune_open)
        v.addWidget(self._fine_btn)
        self._fine_box = QWidget()
        form = QFormLayout(self._fine_box)
        form.setContentsMargins(16, 0, 0, 0)
        self._f_speed = QComboBox()
        for s in SPEEDS:
            self._f_speed.addItem(s, s)
        self._f_pitch = QComboBox()
        for s in PITCHES:
            self._f_pitch.addItem(s, s)
        self._f_expr = QComboBox()
        for eng, label in EXPRESSIONS:
            self._f_expr.addItem(label, eng)
        self._f_emotion = QComboBox()
        for e in EMOTIONS:
            self._f_emotion.addItem(e or "None", e)
        self._f_freedom = QComboBox()
        for k, label, *_ in FREEDOM_LEVELS:
            self._f_freedom.addItem(label, k)
        self._f_freedom.setToolTip(
            "How freely the model interprets the text (temperature, "
            "top-p, top-k). Strict = steady, Wild = surprising.")
        form.addRow("Pace", self._f_speed)
        form.addRow("Pitch", self._f_pitch)
        form.addRow("Expression", self._f_expr)
        form.addRow("Emotion", self._f_emotion)
        form.addRow("AI freedom", self._f_freedom)
        for c in (self._f_speed, self._f_pitch, self._f_expr,
                  self._f_emotion, self._f_freedom):
            c.currentIndexChanged.connect(self._on_fine_tune)
        self._fine_box.setVisible(False)
        v.addWidget(self._fine_box)
        v.addStretch(1)
        return page

    def set_fine_tune_open(self, open_: bool) -> None:
        self._fine_btn.blockSignals(True)
        self._fine_btn.setChecked(bool(open_))
        self._fine_btn.blockSignals(False)
        self._fine_btn.setArrowType(Qt.ArrowType.DownArrow if open_
                                    else Qt.ArrowType.RightArrow)
        self._fine_box.setVisible(bool(open_))

    def _on_style(self, key: str) -> None:
        self._choices.style = key
        self._choices.delivery_override = {}
        self._choices.freedom_override = None
        self._samples.clear()
        self._sync_style()

    def _sync_style(self) -> None:
        c = self._choices
        self._style_cards.set_current(c.style)
        vals = style_values(c)
        st = READING_STYLES.get(c.style, READING_STYLES["calm"])
        boxes = ((self._f_speed, vals["speed"]), (self._f_pitch,
                                                  vals["pitch"]),
                 (self._f_expr, vals["delivery"]),
                 (self._f_emotion, vals["emotion"]),
                 (self._f_freedom, c.freedom_override or st["freedom"]))
        for box, val in boxes:
            box.blockSignals(True)
            box.setCurrentIndex(max(0, box.findData(val)))
            box.blockSignals(False)
        self._style_custom.setText(
            "Fine-tuned: “{0}” with your own values.".format(
                st["label"]) if style_is_custom(c) else "")

    def _on_fine_tune(self, *_a) -> None:
        c = self._choices
        st = READING_STYLES.get(c.style, READING_STYLES["calm"])
        over = {"speed": self._f_speed.currentData(),
                "pitch": self._f_pitch.currentData(),
                "delivery": self._f_expr.currentData(),
                "emotion": self._f_emotion.currentData()}
        c.delivery_override = {k: v for k, v in over.items()
                               if st.get(k) != v}
        fr = self._f_freedom.currentData()
        c.freedom_override = None if fr == st["freedom"] else fr
        self._samples.clear()
        self._sync_style()

    # ------------------------------------------------------------------
    # Step 4 — listen
    # ------------------------------------------------------------------
    def _build_listen(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_muted("A short sample with the chosen voice and "
                           "style, and one with a neighbouring style to "
                           "compare. Samples are temporary — they are not "
                           "added to any scene."))
        self._sample_text = QLineEdit(self._first_sentences())
        self._sample_text.setCursorPosition(0)
        self._sample_text.setToolTip(self._sample_text.text())
        self._sample_text.setPlaceholderText("A sentence to read")
        self._sample_text.textEdited.connect(
            lambda _t: self._samples.clear())
        v.addWidget(self._sample_text)
        self._listen_cards = CardGroup(2)
        self._listen_cards.selected.connect(self.listen)   # click = play
        v.addWidget(self._listen_cards)
        self._listen_status = _muted("")
        v.addWidget(self._listen_status)
        self._load_btn = QPushButton("Load model")
        self._load_btn.clicked.connect(self.load_model_requested.emit)
        row = QHBoxLayout()
        row.addWidget(self._load_btn)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)
        return page

    def _first_sentences(self) -> str:
        import re
        for s in getattr(self._project, "scenes", None) or []:
            text = (getattr(s, "text", "") or "").strip()
            text = re.sub(r"\[[^\]]*\]", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                parts = re.split(r"(?<=[.!?…])\s+", text)
                out = parts[0]
                if len(out) < 60 and len(parts) > 1:
                    out += " " + parts[1]
                return out[:240]
        return "The ship slowly left the foggy harbour."

    def _listen_keys(self) -> List[str]:
        a = self._choices.style if self._choices.style in READING_STYLES \
            else "calm"
        return [a, NEIGHBOUR.get(a, "calm")]

    def _fill_listen(self) -> None:
        self._listen_cards.clear()
        for i, k in enumerate(self._listen_keys()):
            label = READING_STYLES[k]["label"]
            if i == 0 and style_is_custom(self._choices):
                label += " (fine-tuned)"
            btn = QToolButton()
            btn.setText("▶")
            btn.setToolTip("Generate (first time) and play")
            btn.clicked.connect(lambda _c=False, key=k: self.listen(key))
            card = ChoiceCard(k, label, "Your choice" if i == 0 else
                              "To compare", btn)
            self._listen_cards.add(card)
        self._listen_cards.set_current(self._listen_keys()[0])
        self._load_btn.setVisible(not self._model_loaded)
        self._listen_status.setText(
            "" if self._model_loaded else
            "The model is not loaded. Load it to hear samples, or skip "
            "this step.")

    def set_model_loaded(self, loaded: bool) -> None:
        self._model_loaded = bool(loaded)
        if self._step == 3:
            self._fill_listen()

    def _values_for(self, key: str) -> Dict[str, Any]:
        if key == self._choices.style:
            return style_values(self._choices)
        c = copy.deepcopy(self._choices)
        c.style, c.delivery_override, c.freedom_override = key, {}, None
        return style_values(c)

    def listen(self, key: str) -> None:
        path = self._samples.get(key)
        if path and os.path.isfile(path):
            self._play(path)
            return
        if not self._model_loaded:
            self._listen_status.setText("Load the model first.")
            return
        text = self._sample_text.text().strip()
        if not text:
            self._listen_status.setText("Type a sentence first.")
            return
        self._listen_status.setText("Generating the {0} sample…".format(
            READING_STYLES.get(key, {}).get("label", key)))
        self.sample_requested.emit(key, text,
                                   self._choices.narrator_voice_id or "",
                                   self._values_for(key))

    def sample_ready(self, key: str, path: str) -> None:
        self._samples[key] = path
        self._listen_status.setText("Playing: {0}".format(
            READING_STYLES.get(key, {}).get("label", key)))
        self._play(path)

    def sample_failed(self, key: str, message: str) -> None:
        self._listen_status.setText("No sample: " + message)

    def sample_paths(self) -> List[str]:
        return list(self._samples.values())

    # ------------------------------------------------------------------
    # Step 5 — scenes
    # ------------------------------------------------------------------
    def _build_scenes(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_muted("Which scenes get the voice and style. Text, "
                           "blocks and their own settings, and finished "
                           "audio are never changed."))
        self._scene_cards = CardGroup(3)
        scenes = list(getattr(self._project, "scenes", None) or [])
        n_free = sum(1 for s in scenes if not has_audio(s))
        self._scene_cards.add(ChoiceCard(
            SCENES_WITHOUT_AUDIO, "Without audio",
            "{0} scene{1} not generated yet".format(
                n_free, "" if n_free == 1 else "s")))
        self._scene_cards.add(ChoiceCard(
            SCENES_ALL, "All scenes", "{0} scene{1}; finished audio is "
            "kept".format(len(scenes), "" if len(scenes) == 1 else "s")))
        self._scene_cards.add(ChoiceCard(SCENES_CHOSEN, "Choose…",
                                         "Tick them in the list"))
        self._scene_cards.selected.connect(self._on_scene_mode)
        v.addWidget(self._scene_cards)
        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(["Scene", "Changes", ""])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(
            QTableWidget.SelectionMode.NoSelection)
        hh = self._table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(self._on_scene_ticked)
        v.addWidget(self._table, 1)
        return page

    def _on_scene_mode(self, mode: str) -> None:
        c = self._choices
        if mode == SCENES_CHOSEN and c.scene_mode != SCENES_CHOSEN:
            plan = plan_setup(self._project, c, self._locked)
            c.scene_ids = [r.scene_id for r in plan.scenes if r.chosen]
        c.scene_mode = mode
        self._fill_scenes()

    def _fill_scenes(self) -> None:
        c = self._choices
        self._scene_cards.set_current(c.scene_mode)
        plan = plan_setup(self._project, c, self._locked, self.voice_name)
        self._table.blockSignals(True)
        self._table.setRowCount(len(plan.scenes))
        for i, r in enumerate(plan.scenes):
            name = QTableWidgetItem(r.name)
            name.setData(Qt.ItemDataRole.UserRole, r.scene_id)
            flags = Qt.ItemFlag.ItemIsEnabled
            if c.scene_mode == SCENES_CHOSEN and not r.locked:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            name.setFlags(flags)
            name.setCheckState(Qt.CheckState.Checked if r.chosen
                               else Qt.CheckState.Unchecked)
            self._table.setItem(i, 0, name)
            ch = QTableWidgetItem(", ".join(r.changes) if r.changes
                                  else "no change")
            ch.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self._table.setItem(i, 1, ch)
            if r.locked:
                badge, color = "locked", "#E06060"
            elif r.will_change and r.has_audio:
                badge, color = "has audio — kept", "#E0A040"
            elif r.will_change:
                badge, color = "will change", "#7CC48A"
            elif r.chosen:
                badge, color = "no change", "#6A6A6A"
            else:
                badge, color = "has audio — skipped" if r.has_audio \
                    else "skipped", "#6A6A6A"
            b = QTableWidgetItem(badge)
            b.setFlags(Qt.ItemFlag.ItemIsEnabled)
            from PySide6.QtGui import QColor
            b.setForeground(QColor(color))
            if r.lock_reason:
                b.setToolTip(r.lock_reason)
            self._table.setItem(i, 2, b)
        self._table.blockSignals(False)

    def _on_scene_ticked(self, item) -> None:
        if item.column() != 0 or self._choices.scene_mode != SCENES_CHOSEN:
            return
        ids = []
        for i in range(self._table.rowCount()):
            it = self._table.item(i, 0)
            if it.checkState() == Qt.CheckState.Checked:
                ids.append(it.data(Qt.ItemDataRole.UserRole))
        self._choices.scene_ids = ids
        self._fill_scenes()

    # ------------------------------------------------------------------
    # Step 6 — sound and finish
    # ------------------------------------------------------------------
    def _build_finish(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        form = QFormLayout()
        form.setSpacing(6)
        self._loud = QComboBox()
        for k in LOUDNESS_ORDER:
            self._loud.addItem(PRESETS[k]["label"], k)
        self._tone = QComboBox()
        for k in TONE_ORDER:
            self._tone.addItem(TONE_PRESETS[k]["label"], k)
        self._dyn = QComboBox()
        for k, label, _v, _n in DYNAMICS_PRESETS:
            self._dyn.addItem(label, k)
        self._loud_note = _muted("")
        self._tone_note = _muted("")
        self._dyn_note = _muted("")
        form.addRow("Loudness", self._loud)
        form.addRow("", self._loud_note)
        form.addRow("Voice tone", self._tone)
        form.addRow("", self._tone_note)
        form.addRow("Dynamics", self._dyn)
        form.addRow("", self._dyn_note)
        for c in (self._loud, self._tone, self._dyn):
            c.currentIndexChanged.connect(self._on_sound)
        v.addLayout(form)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: #2E2E2E;")
        v.addWidget(line)
        self._summary = QLabel()
        self._summary.setWordWrap(True)
        v.addWidget(self._summary)
        self._result = QLabel()
        self._result.setObjectName("Done")
        self._result.setWordWrap(True)
        v.addWidget(self._result)
        row = QHBoxLayout()
        self._undo_btn = QPushButton("Undo")
        self._undo_btn.setVisible(False)
        self._undo_btn.clicked.connect(self.undo)
        self._batch_btn = QPushButton("Open Generate All Scenes…")
        self._batch_btn.setToolTip(
            "Opens the Generate All Scenes window — nothing starts until "
            "you confirm there.")
        self._batch_btn.setVisible(False)
        self._batch_btn.clicked.connect(self.open_batch_requested.emit)
        row.addWidget(self._undo_btn)
        row.addWidget(self._batch_btn)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)
        return page

    def _on_sound(self, *_a) -> None:
        c = self._choices
        c.loudness = self._loud.currentData()
        c.tone = self._tone.currentData()
        c.dynamics = self._dyn.currentData()
        self._fill_finish()

    def _fill_finish(self) -> None:
        c = self._choices
        for box, val in ((self._loud, c.loudness), (self._tone, c.tone),
                         (self._dyn, c.dynamics)):
            box.blockSignals(True)
            box.setCurrentIndex(max(0, box.findData(val)))
            box.blockSignals(False)
        self._loud_note.setText(PRESETS.get(c.loudness, {}).get("note", ""))
        self._tone_note.setText(TONE_PRESETS.get(c.tone, {}).get("note", ""))
        self._dyn_note.setText({k: n for k, _l, _v, n in DYNAMICS_PRESETS}
                               .get(c.dynamics, ""))
        if self._snapshot is None:
            plan = plan_setup(self._project, c, self._locked,
                              self.voice_name)
            self._summary.setText(summary(self._project, c, plan,
                                          self.voice_name))

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def _load_choices(self) -> None:
        c = self._choices
        self._kind_cards.set_current(c.kind)
        self._voice_cards.set_current(c.narrator_voice_id)
        for cid, combo in self._char_combos.items():
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(
                (c.character_voices or {}).get(cid, ""))))
            combo.blockSignals(False)
        self._sync_style()
        self._samples.clear()

    def go_to(self, step: int) -> None:
        step = max(0, min(len(STEP_TITLES) - 1, step))
        self._step = step
        self._visited.add(step)
        self._pages.setCurrentIndex(step)
        self._steps.blockSignals(True)
        self._steps.setCurrentRow(step)
        self._steps.blockSignals(False)
        for i in range(self._steps.count()):
            it = self._steps.item(i)
            mark = "✓" if (i in self._visited and i < step) or (
                self._snapshot is not None) else str(i + 1)
            it.setText("{0}  {1}".format(mark, STEP_TITLES[i]))
        self._step_label.setText("Step {0} of {1}".format(
            step + 1, len(STEP_TITLES)))
        self._title.setText(STEP_TITLES[step])
        if step == 3:
            self._fill_listen()
        elif step == 4:
            self._fill_scenes()
        elif step == 5:
            self._fill_finish()
        last = step == len(STEP_TITLES) - 1
        done = self._snapshot is not None
        self._back.setEnabled(step > 0 and not done)
        self._skip.setVisible(not last and step != 1 and not done)
        self._next.setText("Close" if done else
                           "Apply" if last else "Next")
        self._close.setVisible(not done)

    @property
    def step(self) -> int:
        return self._step

    @property
    def choices(self) -> SetupChoices:
        return self._choices

    def _on_step_clicked(self, row: int) -> None:
        if self._snapshot is not None or row < 0:
            self._steps.blockSignals(True)
            self._steps.setCurrentRow(self._step)
            self._steps.blockSignals(False)
            return
        if row in self._visited or row == self._step + 1:
            self.go_to(row)
        else:
            self._steps.blockSignals(True)
            self._steps.setCurrentRow(self._step)
            self._steps.blockSignals(False)

    def back(self) -> None:
        self.go_to(self._step - 1)

    def skip(self) -> None:
        self.go_to(self._step + 1)

    def next(self) -> None:
        if self._snapshot is not None:
            self.accept()
            return
        if self._step == len(STEP_TITLES) - 1:
            self.apply()
            return
        self.go_to(self._step + 1)

    # ------------------------------------------------------------------
    # Apply / undo
    # ------------------------------------------------------------------
    def plan(self):
        return plan_setup(self._project, self._choices, self._locked,
                          self.voice_name)

    def apply(self) -> Dict[str, Any]:
        if self._snapshot is not None:
            return self._snapshot
        name = self._name.text().strip()
        old_name = getattr(self._project, "name", "")
        plan = self.plan()
        line = summary(self._project, self._choices, plan, self.voice_name)
        snap = apply_setup(self._project, self._choices, self._locked)
        snap["name"] = old_name
        if name and name != old_name:
            self._project.name = name
        self._snapshot = snap
        self._summary.setText(line)
        n = len(snap["changed"])
        self._result.setText(
            "Applied: {0} scene{1}, {2} character voice{3}, Mix & Master "
            "settings.".format(n, "" if n == 1 else "s",
                               len(snap["characters"]),
                               "" if len(snap["characters"]) == 1 else "s"))
        self._undo_btn.setVisible(True)
        self._batch_btn.setVisible(True)
        for w in (self._loud, self._tone, self._dyn):
            w.setEnabled(False)
        self.go_to(self._step)
        self.applied.emit(snap)
        return snap

    def undo(self) -> None:
        snap = self._snapshot
        if snap is None:
            return
        undo_setup(self._project, snap)
        if snap.get("name") is not None:
            self._project.name = snap["name"]
        self._snapshot = None
        self._result.setText("Undone — the project is as it was.")
        self._undo_btn.setVisible(False)
        self._batch_btn.setVisible(False)
        for w in (self._loud, self._tone, self._dyn):
            w.setEnabled(True)
        self.go_to(self._step)
        self._fill_finish()
        self.undone.emit(snap)

    @property
    def snapshot(self) -> Optional[Dict[str, Any]]:
        return self._snapshot
