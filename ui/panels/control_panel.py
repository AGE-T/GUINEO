"""
SpeechStudio — the sections of the right panel.

Voice, Emotion, Style, Prosody, Insert (pauses + sound effects), Generation
and Prompt Preview. ui/panels/right_panel.py puts them together.
"""

from __future__ import annotations
import os
from typing import Optional, List

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QLabel,
    QComboBox, QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QCheckBox,
    QToolButton, QSizePolicy, QFrame,
)

from ui.theme import Palette
from ui.typography import Typography
from engine.higgs_tokens import (
    EMOTIONS, STYLES, SFX_TOKENS,
    SPEED_OPTIONS, PITCH_OPTIONS, DELIVERY_OPTIONS,
)
from engine.models import GenerationParameters, VoiceProfile
from engine.models import PARAM_LIMITS
from engine.project_setup import FREEDOM_LEVELS as ENGINE_FREEDOM_LEVELS

# P3.49: tooltips match the limits/defaults in engine.models.PARAM_LIMITS.
TEMP_TIP = ("Controls generation randomness.\nLower = steadier. Higher = more "
            "varied, more risk of noise.\nRecommended: 0.6 to 1.0 (default 1.0)."
            "\nMaximum 1.5.")
TOP_P_TIP = ("Nucleus sampling: keeps the most likely codes up to this share "
             "of probability.\nRecommended: 0.8 to 0.95 (default 0.95).")
TOP_K_TIP = ("Limits how many candidate codes are considered.\nRecommended: "
             "30 to 80 (default 80).\nMaximum 300 — above that Top P already "
             "removes the rest.")
MAX_TOKENS_TIP = ("Ceiling for one output (generation stops by itself when "
                  "the speech ends).\n25 tokens = 1 second: 1024 ≈ 41 s, "
                  "2048 ≈ 82 s, 4096 ≈ 164 s.\nRecommended: 2048 (default)."
                  " Maximum 4096.")


# ----------------------------------------------------------------------
# Shared look of the right panel (P3.50: one panel, no tabs)
# ----------------------------------------------------------------------
CHIP_QSS = """
    QToolButton, QPushButton {
        background-color: #1A1A1A;
        color: #B8B8B8;
        border: 1px solid #333333;
        border-radius: 8px;
        padding: 0px 6px;
        font-size: 12px;
    }
    QToolButton:hover, QPushButton:hover {
        border-color: #6B5F8A;
        color: #F0F0F0;
    }
    QToolButton:focus, QPushButton:focus { border-color: #d0bcff; }
    QToolButton:checked, QPushButton:checked {
        background-color: rgba(208, 188, 255, 0.18);
        color: #d0bcff;
        border: 1px solid #d0bcff;
        font-weight: 600;
    }
    QToolButton:pressed, QPushButton:pressed {
        background-color: rgba(208, 188, 255, 0.26);
    }
"""
CAPTION_QSS = "color: #A0A0A0; background: transparent; font-size: 12px;"
NOTE_QSS = "color: #8C8C8C; background: transparent; font-size: 11px;"
CHIP_HEIGHT = 30
LABEL_WIDTH = 74


class _WheelGuard(QObject):
    """The wheel scrolls the panel, it never changes a value by accident:
    a combo or number box takes it only after it was clicked."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and not obj.hasFocus():
            event.ignore()
            return True
        return False


def guard_wheel(*widgets) -> None:
    for w in widgets:
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        w.installEventFilter(_WheelGuard(w))


def caption(text: str, tip: str = "") -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(CAPTION_QSS)
    if tip:
        label.setToolTip(tip)
    return label


class Fold(QWidget):
    """A header that opens and closes the widget under it."""

    def __init__(self, title: str, content: QWidget, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.button = QToolButton()
        self.button.setText(title)
        self.button.setCheckable(True)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setArrowType(Qt.ArrowType.RightArrow)
        self.button.setStyleSheet(
            "QToolButton { background: transparent; border: none; "
            "color: #B8B8B8; font-size: 12px; padding: 4px 0px; }"
            "QToolButton:hover, QToolButton:focus { color: #d0bcff; }")
        self.content = content
        content.setVisible(False)
        self.button.toggled.connect(self._on_toggled)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(content)

    def _on_toggled(self, is_open: bool) -> None:
        self.button.setArrowType(Qt.ArrowType.DownArrow if is_open
                                 else Qt.ArrowType.RightArrow)
        self.content.setVisible(is_open)


class Segmented(QWidget):
    """One row of buttons, exactly one of them on.

    ``set_value`` is silent; ``changed`` fires on a real click only
    (P3.39: a display update must never look like a user choice).
    """

    changed = Signal(object)

    def __init__(self, options, value=None, off_value=None, parent=None):
        """off_value: a click on the active button goes back to this one
        (None = it stays on)."""
        super().__init__(parent)
        self._off_value = off_value
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.buttons = {}
        self._value = value
        for val, text, tip in options:
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setMinimumWidth(10)
            btn.setFixedHeight(CHIP_HEIGHT)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(CHIP_QSS.replace("padding: 0px 6px",
                                               "padding: 0px 2px"))
            btn.clicked.connect(lambda _=False, v=val: self._on_clicked(v))
            row.addWidget(btn, 1)
            self.buttons[val] = btn
        self.set_value(value)

    def value(self):
        return self._value

    def set_value(self, value) -> None:
        if value not in self.buttons:
            return
        self._value = value
        for val, btn in self.buttons.items():
            btn.setChecked(val == value)

    def _on_clicked(self, value) -> None:
        was = self._value
        if value == was and self._off_value is not None:
            value = self._off_value
        self.set_value(value)
        if value != was:
            self.changed.emit(value)


class EmotionButtons(QWidget):
    """The 21 emotions + Neutral. The common ones are in view, the rest
    open with "More emotions". At most one is selected."""

    emotion_changed = Signal(str)  # emotion name ("" = none)

    COMMON = ("Elation", "Sadness", "Anger", "Contentment", "Fear",
              "Enthusiasm", "Surprise", "Affection")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._buttons = {}
        self._build_ui()

    def _chip(self, text: str, tip: str) -> QToolButton:
        btn = QToolButton()
        btn.setText(text)
        btn.setToolTip(tip)
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding,
                          QSizePolicy.Policy.Fixed)
        btn.setMinimumWidth(10)
        btn.setFixedHeight(CHIP_HEIGHT)
        btn.setStyleSheet(CHIP_QSS)
        return btn

    def _grid(self, buttons) -> QGridLayout:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        for i, btn in enumerate(buttons):
            grid.addWidget(btn, i // 3, i % 3)
        return grid

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._neutral_btn = self._chip(
            "Neutral", "No emotion token: the model reads the text plainly.")
        self._neutral_btn.setChecked(True)
        self._neutral_btn.clicked.connect(self._on_neutral)
        for emo in EMOTIONS:
            btn = self._chip(emo.name, "{0}\n{1}\nToken: <|emotion:{2}|>"
                             .format(emo.name, emo.description, emo.tag))
            btn.clicked.connect(lambda _=False, b=btn: self._on_clicked(b))
            self._buttons[emo.name] = btn
        layout.addLayout(self._grid(
            [self._neutral_btn] + [self._buttons[n] for n in self.COMMON]))
        self._more_box = QWidget()
        self._more_box.setLayout(self._grid(
            [b for n, b in self._buttons.items() if n not in self.COMMON]))
        self._more = Fold("More emotions", self._more_box)
        layout.addWidget(self._more)

    def _on_neutral(self) -> None:
        had = any(b.isChecked() for b in self._buttons.values())
        self.set_selected(None)
        if had:
            self.emotion_changed.emit("")

    def _on_clicked(self, button) -> None:
        # A click on the selected button switches it off.
        name = next(n for n, b in self._buttons.items() if b is button)
        name = name if button.isChecked() else ""
        self.set_selected(name)
        self.emotion_changed.emit(name)

    def get_selected(self) -> Optional[str]:
        for name, btn in self._buttons.items():
            if btn.isChecked():
                return name
        return None

    def set_selected(self, emotion_name: Optional[str]) -> None:
        """Show the selected emotion. SIGNAL-SILENT (P3.39 token-integrity
        audit): only a real click emits ``emotion_changed``; an emission
        here made scene loads and block selections look like user picks and
        wrote hidden overrides."""
        if emotion_name and emotion_name not in self._buttons:
            return
        for name, btn in self._buttons.items():
            btn.setChecked(name == emotion_name)
        self._neutral_btn.setChecked(not emotion_name)
        # A selected emotion is never invisible behind the closed fold.
        hidden = bool(emotion_name) and emotion_name not in self.COMMON
        self._more.button.setText(
            "More emotions \u00b7 " + emotion_name if hidden
            else "More emotions")


class StyleButtons(QWidget):
    """None + the 3 styles, exactly one active."""

    style_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._seg = Segmented(
            [("", "None", "No style token.")]
            + [(s.name, s.name, "Token: <|style:{0}|>".format(s.tag))
               for s in STYLES], "", off_value="")
        self._buttons = {k: b for k, b in self._seg.buttons.items() if k}
        self._seg.changed.connect(self.style_changed.emit)
        layout.addWidget(self._seg)

    def get_selected(self) -> Optional[str]:
        return self._seg.value() or None

    def set_selected(self, style_name: Optional[str]) -> None:
        """SIGNAL-SILENT, see :meth:`EmotionButtons.set_selected`."""
        self._seg.set_value(style_name or "")


class ProsodySection(QWidget):
    """Style-independent delivery: speed, pitch, expression."""

    speed_changed = Signal(str)
    pitch_changed = Signal(str)
    delivery_changed = Signal(str)

    # engine name -> short button text (the tooltip has the full meaning)
    _SHORT = {"Very Slow": "Slower", "Very Fast": "Faster",
              "Expressive Low": "Low", "Expressive High": "High"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(8)
        self.grid.setColumnMinimumWidth(0, LABEL_WIDTH)
        self.grid.setColumnStretch(1, 1)
        self._speed = self._row("Speed", SPEED_OPTIONS)
        self._pitch = self._row("Pitch", PITCH_OPTIONS)
        # Low -> High, as in the other rows.
        self._delivery = self._row("Expression", DELIVERY_OPTIONS[::-1])
        self._speed.changed.connect(self.speed_changed.emit)
        self._pitch.changed.connect(self.pitch_changed.emit)
        self._delivery.changed.connect(self.delivery_changed.emit)

    def _row(self, title: str, options) -> Segmented:
        seg = Segmented([(o.name, self._SHORT.get(o.name, o.name),
                          "{0}: {1}".format(o.name, o.effect))
                         for o in options], "Normal")
        self.add_row(title, seg)
        return seg

    def add_row(self, title: str, widget: QWidget) -> None:
        r = self.grid.rowCount()
        self.grid.addWidget(caption(title), r, 0)
        self.grid.addWidget(widget, r, 1)

    def get_speed(self) -> str:
        return self._speed.value()

    def get_pitch(self) -> str:
        return self._pitch.value()

    def get_delivery(self) -> str:
        return self._delivery.value()

    # Setters are silent (presets, Scene load, block display).
    def set_speed(self, value: str) -> None:
        self._speed.set_value(value)

    def set_pitch(self, value: str) -> None:
        self._pitch.set_value(value)

    def set_delivery(self, value: str) -> None:
        self._delivery.set_value(value)


class SfxSection(QWidget):
    """What can be inserted at the cursor: pauses and sound effects."""

    sfx_inserted = Signal(str, str)  # sfx_name, onomatopoeia
    pause_inserted = Signal(str)     # "pause" or "long_pause"
    allow_sfx_changed = Signal(bool)

    _PAUSE_TIP = (
        "Insert a {0} pause at the cursor (<|prosody:{1}|>, about {2}).\n"
        "The real length depends on the model and the context; a lower\n"
        "temperature (0.3-0.7) makes the two pauses differ more.")

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        for text, kind, word, length in (
                ("Pause", "pause", "short", "400-700 ms"),
                ("Long pause", "long_pause", "long", "700-1500 ms")):
            btn = self._chip(text, self._PAUSE_TIP.format(word, kind, length))
            btn.clicked.connect(
                lambda _=False, k=kind: self.pause_inserted.emit(k))
            row.addWidget(btn, 1)
        layout.addLayout(row)
        grid = QGridLayout()
        grid.setSpacing(6)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        for i, sfx in enumerate(SFX_TOKENS):
            btn = self._chip(sfx.name, "{0}\nSuggested: {1}\nToken: "
                             "<|sfx:{2}|>".format(sfx.name, sfx.onomatopoeia,
                                                  sfx.tag))
            btn.clicked.connect(lambda _=False, s=sfx: self.sfx_inserted.emit(
                s.name, s.onomatopoeia))
            grid.addWidget(btn, i // 3, i % 3)
        layout.addLayout(grid)
        self._allow_sfx_btn = QCheckBox("Use sound effects")
        self._allow_sfx_btn.setChecked(True)
        self._allow_sfx_btn.setToolTip(
            "Off: the inserted effects are read as plain words, without the "
            "sound.")
        self._allow_sfx_btn.toggled.connect(self.allow_sfx_changed.emit)
        layout.addSpacing(4)
        layout.addWidget(self._allow_sfx_btn)

    def _chip(self, text: str, tip: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setToolTip(tip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setMinimumWidth(10)
        btn.setFixedHeight(CHIP_HEIGHT)
        btn.setStyleSheet(CHIP_QSS)
        return btn

    def set_allow_sfx(self, on: bool) -> None:
        self._allow_sfx_btn.blockSignals(True)
        self._allow_sfx_btn.setChecked(bool(on))
        self._allow_sfx_btn.blockSignals(False)


class GenerationSection(QWidget):
    """How freely the model reads (preset), seed, auto play; the raw
    sampling values are folded under Fine-tune."""

    parameters_changed = Signal()

    _FREEDOM_NOTES = {
        "strict": "Even and predictable, little variation.",
        "focused": "Calm, with small variations.",
        "balanced": "Livelier than Recommended.",
        "expressive": "Strong variation; listen to the result.",
        "wild": "Unpredictable; mistakes are likely.",
    }
    # (label, temperature, top_p, top_k, note): the app default, then the
    # setup wizard's levels (one table, engine/project_setup.py).
    _D = GenerationParameters()
    FREEDOM_LEVELS = [("Recommended", _D.temperature, _D.top_p, _D.top_k,
                       "The default: natural reading.")]
    for _key, _label, _t, _p, _k in ENGINE_FREEDOM_LEVELS:
        FREEDOM_LEVELS.append((_label, _t, _p, _k, _FREEDOM_NOTES[_key]))
    del _D, _key, _label, _t, _p, _k
    CUSTOM = "Custom (fine-tuned)"

    _SEED_TIP = (
        "Random generation seed. Leave empty for random.\n\n"
        "The same seed and voice make the same choices again. Without a\n"
        "voice profile the voice itself still changes every time, so\n"
        "always select a voice for repeatable results.")
    _SILENCE_TIP = ("Adds silence to the end of the WAV.\n"
                    "Useful for playback compatibility.\n"
                    "Recommended: 0.5 seconds")

    def __init__(self, parent=None):
        super().__init__(parent)
        # P3.25 (audit SS-H06): the Allow SFX flag travels on
        # GenerationParameters; the authoritative in-panel value lives here
        # and round-trips through get/set_parameters (its check box is in
        # the Insert section).
        self._allow_sfx: bool = True
        self._build_ui()
        self._set_defaults(GenerationParameters())

    def _number(self, cls, key_range, step, tip, decimals=None):
        spin = cls()
        spin.setRange(*key_range)
        spin.setSingleStep(step)
        if decimals is not None:
            spin.setDecimals(decimals)
        spin.setCorrectionMode(cls.CorrectionMode.CorrectToPreviousValue)
        spin.setToolTip(tip)
        spin.setMinimumHeight(CHIP_HEIGHT)
        spin.valueChanged.connect(self._on_value)
        return spin

    def _grid(self) -> QGridLayout:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        grid.setColumnMinimumWidth(0, LABEL_WIDTH)
        grid.setColumnStretch(1, 1)
        return grid

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        grid = self._grid()
        self._freedom = QComboBox()
        self._freedom.setMinimumHeight(CHIP_HEIGHT)
        for label, *_rest in self.FREEDOM_LEVELS:
            self._freedom.addItem(label)
        self._freedom.addItem(self.CUSTOM)
        self._freedom.setToolTip(
            "How freely the model may read the text. The exact values are "
            "under Fine-tune.")
        self._freedom.currentIndexChanged.connect(self._on_freedom)
        self._freedom_note = QLabel()
        self._freedom_note.setStyleSheet(NOTE_QSS)
        self._freedom_note.setWordWrap(True)
        self._seed = QLineEdit()
        self._seed.setMinimumHeight(CHIP_HEIGHT)
        self._seed.setPlaceholderText("Random")
        self._seed.setToolTip(self._SEED_TIP)
        self._seed.textChanged.connect(lambda: self.parameters_changed.emit())
        self._auto_play = QCheckBox("Play when ready")
        self._auto_play.setToolTip(
            "Automatically plays audio after completion.")
        self._auto_play.stateChanged.connect(
            lambda v: self.parameters_changed.emit())
        grid.addWidget(caption("AI freedom"), 0, 0)
        grid.addWidget(self._freedom, 0, 1)
        grid.addWidget(self._freedom_note, 1, 1)
        grid.addWidget(caption("Seed", self._SEED_TIP), 2, 0)
        grid.addWidget(self._seed, 2, 1)
        grid.addWidget(self._auto_play, 3, 1)
        layout.addLayout(grid)

        box = QWidget()
        fine = self._grid()
        box.setLayout(fine)
        self._temperature = self._number(
            QDoubleSpinBox, PARAM_LIMITS["temperature"], 0.05, TEMP_TIP, 2)
        self._top_p = self._number(
            QDoubleSpinBox, PARAM_LIMITS["top_p"], 0.05, TOP_P_TIP, 2)
        self._top_k = self._number(
            QSpinBox, PARAM_LIMITS["top_k"], 10, TOP_K_TIP)
        self._max_tokens = self._number(
            QSpinBox, PARAM_LIMITS["max_new_tokens"], 256, MAX_TOKENS_TIP)
        self._silence = self._number(
            QDoubleSpinBox, (0.0, 5.0), 0.1, self._SILENCE_TIP, 1)
        self._silence.setSuffix(" s")
        for r, (text, w) in enumerate((
                ("Temperature", self._temperature), ("Top P", self._top_p),
                ("Top K", self._top_k), ("Max tokens", self._max_tokens),
                ("End silence", self._silence))):
            fine.addWidget(caption(text, w.toolTip()), r, 0)
            fine.addWidget(w, r, 1)
        self._normalize = QCheckBox("Normalize output")
        self._normalize.setToolTip(
            "Adjusts loudness to -18 LUFS.\nDoes not change spoken content.\n"
            "For final exports only.")
        self._normalize.stateChanged.connect(
            lambda v: self.parameters_changed.emit())
        fine.addWidget(self._normalize, 5, 1)
        self._fine = Fold("Fine-tune", box)
        layout.addWidget(self._fine)
        guard_wheel(self._freedom, self._temperature, self._top_p,
                    self._top_k, self._max_tokens, self._silence)

    # AI freedom preset <-> raw values ---------------------------------
    def _on_value(self, _v) -> None:
        self._show_freedom()
        self.parameters_changed.emit()

    def _on_freedom(self, index: int) -> None:
        if not 0 <= index < len(self.FREEDOM_LEVELS):
            self._fine.button.setChecked(True)     # Custom = the raw values
            self._show_note()
            return
        _label, temp, top_p, top_k, _note = self.FREEDOM_LEVELS[index]
        spins = ((self._temperature, temp), (self._top_p, top_p),
                 (self._top_k, top_k))
        for spin, value in spins:
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._show_note()
        self.parameters_changed.emit()             # once, not three times

    def _show_freedom(self) -> None:
        """Name the raw values (Custom when they match no preset)."""
        now = (round(self._temperature.value(), 2),
               round(self._top_p.value(), 2), self._top_k.value())
        index = next((i for i, lv in enumerate(self.FREEDOM_LEVELS)
                      if (lv[1], lv[2], lv[3]) == now),
                     len(self.FREEDOM_LEVELS))
        self._freedom.blockSignals(True)
        self._freedom.setCurrentIndex(index)
        self._freedom.blockSignals(False)
        self._show_note()

    def _show_note(self) -> None:
        i = self._freedom.currentIndex()
        self._freedom_note.setText(
            self.FREEDOM_LEVELS[i][4] if i < len(self.FREEDOM_LEVELS)
            else "Your own values, see Fine-tune.")

    def set_allow_sfx(self, on: bool) -> None:
        if bool(on) != self._allow_sfx:
            self._allow_sfx = bool(on)
            self.parameters_changed.emit()

    def _set_defaults(self, params: GenerationParameters) -> None:
        self._temperature.setValue(params.temperature)
        self._top_p.setValue(params.top_p)
        self._top_k.setValue(params.top_k)
        self._max_tokens.setValue(params.max_new_tokens)
        self._silence.setValue(params.append_silence)
        self._auto_play.setChecked(params.auto_play)
        self._normalize.setChecked(params.normalize_output)
        # P3.25 (audit SS-M03): a seed of None must CLEAR the field.
        if params.seed is not None:
            self._seed.setText(str(params.seed))
        else:
            self._seed.clear()
        self._allow_sfx = bool(params.allow_sfx)
        self._show_freedom()

    def get_parameters(self) -> GenerationParameters:
        seed_text = self._seed.text().strip()
        try:
            seed = int(seed_text) if seed_text else None
        except (ValueError, TypeError):
            seed = None  # Invalid seed text → random (None)
        return GenerationParameters(
            temperature=float(self._temperature.value()),
            top_p=float(self._top_p.value()),
            top_k=int(self._top_k.value()),
            max_new_tokens=int(self._max_tokens.value()),
            seed=seed,
            append_silence=float(self._silence.value()),
            auto_play=self._auto_play.isChecked(),
            normalize_output=self._normalize.isChecked(),
            allow_sfx=self._allow_sfx,
        )

    def set_parameters(self, params: GenerationParameters) -> None:
        self._set_defaults(params)


class VoiceSection(QWidget):
    """Voice of the Scene: avatar, selector, facts, warning."""

    voice_changed = Signal(str)  # voice_id
    import_voice_requested = Signal()
    create_voice_requested = Signal()
    browse_requested = Signal()  # the lightweight voice picker

    # P3.47 #2 — wording of the default-voice warning.
    VOICE_WARNING_TEXT = {
        "missing": ("No default voice for this Scene. Lines without a "
                    "Character voice will get a random voice."),
        "deleted": ("This Scene's voice no longer exists. Lines without a "
                    "Character voice will get a random voice."),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._voice_id = None
        self._voice_warning_kind = ""
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(10)
        self._avatar = QLabel("?")
        self._avatar.setFixedSize(40, 40)
        self._avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._avatar.setStyleSheet(
            "background: #2A2A2A; color: #d0bcff; border-radius: 20px; "
            "font-size: 15px; font-weight: 600;")
        col = QVBoxLayout()
        col.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        self._voice_combo = QComboBox()
        self._voice_combo.setMinimumHeight(CHIP_HEIGHT)
        self._voice_combo.setMinimumWidth(60)
        self._voice_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._voice_combo.setToolTip("The voice that reads this Scene.")
        self._voice_combo.currentIndexChanged.connect(self._on_combo)
        guard_wheel(self._voice_combo)
        self._browse_btn = QPushButton("Browse\u2026")
        self._browse_btn.setToolTip(
            "Pick a voice with search and listening.")
        self._browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._browse_btn.setFixedHeight(CHIP_HEIGHT)
        self._browse_btn.setStyleSheet(
            CHIP_QSS.replace("padding: 0px 6px", "padding: 0px 10px"))
        self._browse_btn.clicked.connect(
            lambda: self.browse_requested.emit())
        top.addWidget(self._voice_combo, 1)
        top.addWidget(self._browse_btn)
        self._info_label = QLabel("No voice selected")
        self._info_label.setStyleSheet(NOTE_QSS)
        self._info_label.setWordWrap(True)
        col.addLayout(top)
        col.addWidget(self._info_label)
        row.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignTop)
        row.addLayout(col, 1)
        layout.addLayout(row)

        self._voice_warning = QFrame()
        self._voice_warning.setObjectName("VoiceWarning")
        self._voice_warning.setStyleSheet(
            "QFrame#VoiceWarning { background: rgba(245, 158, 11, 0.10); "
            "border: 1px solid rgba(245, 158, 11, 0.45); "
            "border-radius: 8px; }")
        warn = QVBoxLayout(self._voice_warning)
        warn.setContentsMargins(12, 10, 12, 10)
        warn.setSpacing(8)
        self._voice_warning_label = QLabel("")
        self._voice_warning_label.setWordWrap(True)
        self._voice_warning_label.setStyleSheet(
            "color: #F59E0B; background: transparent; font-size: 12px;")
        self._voice_warning_btn = QPushButton("Select voice")
        self._voice_warning_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._voice_warning_btn.setFixedHeight(28)
        self._voice_warning_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #F59E0B; "
            "border: 1px solid #F59E0B; border-radius: 8px; "
            "padding: 0px 12px; font-size: 12px; }"
            "QPushButton:hover { background: rgba(245, 158, 11, 0.18); }")
        self._voice_warning_btn.clicked.connect(
            lambda: self.browse_requested.emit())
        warn.addWidget(self._voice_warning_label)
        warn.addWidget(self._voice_warning_btn, 0,
                       Qt.AlignmentFlag.AlignLeft)
        self._voice_warning.setVisible(False)
        layout.addWidget(self._voice_warning)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        for text, tip, signal in (
                ("Import voice\u2026", "Import a reference WAV as a new voice",
                 self.import_voice_requested),
                ("New voice\u2026", "Create a new empty voice profile",
                 self.create_voice_requested)):
            btn = QPushButton(text)
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(CHIP_HEIGHT)
            btn.setStyleSheet(CHIP_QSS)
            btn.clicked.connect(lambda _=False, s=signal: s.emit())
            btns.addWidget(btn, 1)
        layout.addLayout(btns)

    def _on_combo(self, *_a) -> None:
        self._voice_id = self._voice_combo.currentData()
        self.voice_changed.emit(self._voice_id)

    def populate_voices(self, voices: List[VoiceProfile]) -> None:
        """Rebuild the voice dropdown while preserving the current selection."""
        current_id = self._voice_combo.currentData()
        self._voice_combo.blockSignals(True)
        self._voice_combo.clear()
        self._voice_combo.addItem("(No voice)", None)
        for v in voices:
            self._voice_combo.addItem(v.name, v.id)
        self._select(current_id)
        self._voice_combo.blockSignals(False)

    def _select(self, voice_id) -> None:
        index = 0
        for i in range(self._voice_combo.count()):
            if voice_id is not None \
                    and self._voice_combo.itemData(i) == voice_id:
                index = i
                break
        self._voice_combo.setCurrentIndex(index)

    def get_selected_voice_id(self) -> Optional[str]:
        return self._voice_combo.currentData()

    def set_selected_voice_id(self, voice_id: Optional[str]) -> None:
        """Programmatically select a voice by id without firing signals."""
        self._voice_id = voice_id
        self._voice_combo.blockSignals(True)
        self._select(voice_id)
        self._voice_combo.blockSignals(False)

    def set_voice_info(self, voice: Optional[VoiceProfile]) -> None:
        """Callers set the voice id first, then the info; a None profile
        with an id means that the profile was deleted (P3.47 #2)."""
        self._avatar.setPixmap(QPixmap())
        if voice is None:
            self._info_label.setText("No voice selected")
            self._avatar.setText("?")
            kind = "deleted" if self._voice_id else "missing"
        else:
            facts = [voice.gender] if voice.gender else []
            if voice.duration > 0:
                facts.append("{0:.1f} s".format(voice.duration))
            if voice.sample_rate > 0:
                facts.append("{0} Hz".format(voice.sample_rate))
            self._info_label.setText(" \u00b7 ".join(facts))
            pixmap = self._avatar_pixmap(voice)
            if pixmap is not None:
                self._avatar.setText("")
                self._avatar.setPixmap(pixmap)
            else:
                self._avatar.setText((voice.name or "?")[0].upper())
            kind = ""
        self._voice_warning_kind = kind
        self._voice_warning_label.setText(
            self.VOICE_WARNING_TEXT.get(kind, ""))
        self._voice_warning.setVisible(bool(kind))

    @staticmethod
    def _avatar_pixmap(voice):
        from ui.widgets.avatar import _preview_candidates, make_rounded_pixmap
        for path in _preview_candidates(voice, os.getcwd()):
            pixmap = make_rounded_pixmap(path, 40, voice.name)
            if pixmap is not None:
                return pixmap
        return None

    def voice_warning_kind(self) -> str:
        """"" (voice OK), "missing" or "deleted"."""
        return self._voice_warning_kind


class PromptPreviewSection(QWidget):
    """Read-only preview of the final prompt with tokens."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self._preview = QTextEdit()
        self._preview.setReadOnly(True)
        self._preview.setFont(Typography.mono_data())
        self._preview.setPlaceholderText("Prompt preview will appear here...")
        self._preview.setFixedHeight(140)
        layout.addWidget(self._preview)
        self._warnings_label = QLabel("")
        self._warnings_label.setFont(Typography.metadata_sm())
        self._warnings_label.setStyleSheet("color: %s;" % Palette.WARNING)
        self._warnings_label.setWordWrap(True)
        self._warnings_label.setVisible(False)
        layout.addWidget(self._warnings_label)
        copy_btn = QPushButton("Copy")
        copy_btn.setToolTip("Copy the final prompt to clipboard")
        copy_btn.setFixedHeight(CHIP_HEIGHT)
        copy_btn.setStyleSheet(
            CHIP_QSS.replace("padding: 0px 6px", "padding: 0px 14px"))
        copy_btn.clicked.connect(self._copy_prompt)
        layout.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignLeft)

    def _copy_prompt(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self._preview.toPlainText())

    def update_prompt(self, prompt: str, warnings: list) -> None:
        self._preview.setPlainText(prompt)
        if warnings:
            self._warnings_label.setText("Warnings: " + "; ".join(warnings))
        else:
            self._warnings_label.setText("")
        self._warnings_label.setVisible(bool(warnings))
