"""
SpeechStudio — Right Panel (P3.50: one panel, no tabs).

RightPanel paints the surface (background, border, rounded corners):
    header       title, source of the shown value, "apply to other scenes"
    scope strip  what a change applies to (scene / block)
    scroll area  ControlsView: setup, voice, emotion, style, prosody,
                 insert, generation, details
    footer       Generate, always in view

The FRIENDLY tab is retired: the setup wizard does the project-wide part,
and what was worth keeping (voice card and warning, short chips, AI
freedom levels) is in the one view now. Every value has exactly one
widget, so nothing has to be synchronised any more. The children are
transparent and there is exactly one scroll area.
"""

from __future__ import annotations
from typing import Optional

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QSizePolicy,
    QScrollArea, QLabel, QFrame, QToolButton,
)

from ui.panels.control_panel import (
    CHIP_QSS, CHIP_HEIGHT, EmotionButtons, Fold, GenerationSection,
    ProsodySection, PromptPreviewSection, SfxSection, StyleButtons,
    VoiceSection,
)
from ui.design_tokens import Colors, Typography
from ui.icon_registry import IconRegistry
from ui.theme import Palette


class RightPanel(QWidget):
    """Right Control Panel with Friendly + Advanced tabs.

    The RightPanel owns the visual surface (background, border, rounded
    corners). All child widgets are transparent — they don't paint their
    own backgrounds, so the parent's rounded corners are never painted over.
    """

    # Forward ALL signals from the embedded ControlPanel.
    emotion_changed = Signal(str)
    style_changed = Signal(str)
    speed_changed = Signal(str)
    pitch_changed = Signal(str)
    delivery_changed = Signal(str)
    sfx_inserted = Signal(str, str)
    pause_inserted = Signal(str)
    parameters_changed = Signal()
    voice_changed = Signal(str)
    import_voice_requested = Signal()
    create_voice_requested = Signal()
    transcript_changed = Signal(str)
    voice_library_requested = Signal()
    generate_requested = Signal()
    # Source indicator signal: emitted when the effective source changes.
    # Carries (property_name, source_label) e.g. ("emotion", "Inline Token")
    source_changed = Signal(str, str)
    # Block override signal: emitted when user edits a control while a block
    # is selected. Carries (property_name, value).
    block_override_changed = Signal(str, str)
    # Apply settings to scenes (SCENE_SETTINGS_APPLY_DESIGN.md).
    apply_to_scenes_requested = Signal()
    setup_wizard_requested = Signal()
    # Scope strip: back to the whole Scene / make a block of the selection.
    scope_clear_requested = Signal()
    make_block_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("RightPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._active_block_id = None  # Set by MainWindow when a block is selected
        # Width is controlled by MainWindow via setFixedWidth(400).
        self.setStyleSheet(
            "QWidget#RightPanel {{"
            "  background-color: {bg};"
            "  border: 1px solid {border};"
            "  border-radius: 12px;"
            "}}".format(bg=Colors.bg_surface, border=Colors.border_subtle))

        layout = QVBoxLayout(self)
        # Keeps the children off the border and inside the rounded corners.
        layout.setContentsMargins(1, 1, 1, 8)
        layout.setSpacing(0)

        # --- Header ---
        header = QWidget()
        header.setObjectName("PanelHeader")
        header.setFixedHeight(44)
        header.setStyleSheet(
            "QWidget#PanelHeader {{ background-color: transparent;"
            "  border-bottom: 1px solid {0}; }}".format(Colors.border_subtle))
        tab_layout = QHBoxLayout(header)
        tab_layout.setContentsMargins(16, 0, 12, 0)
        tab_layout.setSpacing(8)
        title = QLabel("VOICE & DELIVERY")
        title.setFont(Typography.label_caps())
        title.setStyleSheet(
            f"color: {Colors.text_primary}; background: transparent;")
        tab_layout.addWidget(title)
        tab_layout.addStretch()
        # Where the shown voice comes from (set_source_indicator).
        self._source_label = QLabel("")
        self._source_label.setFont(Typography.metadata_sm())
        self._source_label.setStyleSheet(
            f"color: {Colors.text_secondary}; background: transparent;")
        tab_layout.addWidget(self._source_label)
        # Apply settings to scenes: copy these settings to other Scenes.
        self._apply_scenes_btn = QToolButton()
        self._apply_scenes_btn.setObjectName("ApplyToScenesButton")
        self._apply_scenes_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_scenes_btn.setToolTip(
            "Apply these settings to other scenes\u2026")
        self._apply_scenes_btn.setAccessibleName("Apply settings to scenes")
        icon = IconRegistry.icon("content_copy", size=18,
                                 color=Colors.text_secondary)
        if icon and not icon.isNull():
            self._apply_scenes_btn.setIcon(icon)
            self._apply_scenes_btn.setIconSize(QSize(18, 18))
        else:
            self._apply_scenes_btn.setText("\u21e8")
        self._apply_scenes_btn.setFixedSize(28, 28)
        self._apply_scenes_btn.setStyleSheet(
            "QToolButton#ApplyToScenesButton { background: transparent; "
            "border: none; border-radius: 6px; }"
            "QToolButton#ApplyToScenesButton:hover { background: "
            "rgba(255,255,255,0.08); }")
        self._apply_scenes_btn.clicked.connect(
            self.apply_to_scenes_requested.emit)
        tab_layout.addWidget(self._apply_scenes_btn)
        layout.addWidget(header)

        # --- What a change applies to ---
        self._scope = ScopeStrip()
        self._scope.clear_requested.connect(self.scope_clear_requested.emit)
        self._scope.make_block_requested.connect(
            self.make_block_requested.emit)
        layout.addWidget(self._scope)

        # --- The controls ---
        self._controls = ControlsView()
        self._scroll = self._make_scroll_area(self._controls)
        layout.addWidget(self._scroll, 1)

        # --- Generate, always in view ---
        footer = QWidget()
        footer.setObjectName("PanelFooter")
        footer.setStyleSheet(
            "QWidget#PanelFooter {{ background-color: transparent;"
            "  border-top: 1px solid {0}; }}".format(Colors.border_subtle))
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(15, 12, 15, 6)
        self._generate_btn = QPushButton("\u25b6  GENERATE")
        self._generate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._generate_btn.setToolTip(
            "Generate the text of the editor (Ctrl+Enter).")
        self._generate_btn.setFixedHeight(40)
        self._generate_btn.setFont(Typography.cta_main())
        self._generate_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #F97316, stop:1 #EA580C);
                color: white;
                border: none;
                border-radius: 10px;
            }}
            QPushButton:hover {{ background: #FB8A3C; }}
            QPushButton:disabled {{
                background: {Colors.bg_raised};
                color: {Colors.text_disabled};
            }}
        """)
        self._generate_btn.clicked.connect(
            lambda: self.generate_requested.emit())
        foot.addWidget(self._generate_btn)
        layout.addWidget(footer)

        # P3.51: dims the settings while they are locked. Clicks and the
        # wheel go through (the controls below are disabled).
        self._lock_veil = QFrame(self)
        self._lock_veil.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._lock_veil.setStyleSheet(
            "background: rgba(20, 20, 20, 0.62); border: none;")
        self._lock_veil.hide()

        # --- Signals of the controls → this wrapper ---
        c = self._controls
        for name in ("emotion_changed", "style_changed", "speed_changed",
                     "pitch_changed", "delivery_changed", "sfx_inserted",
                     "pause_inserted", "parameters_changed", "voice_changed",
                     "import_voice_requested", "create_voice_requested",
                     "voice_library_requested", "setup_wizard_requested"):
            getattr(c, name).connect(getattr(self, name).emit)

    def _make_scroll_area(self, content: QWidget) -> QScrollArea:
        """The one vertical scroll area of the panel.

        The scroll area is transparent (parent's surface shows through).
        Horizontal scroll is always off. The content widget resizes to
        the viewport width.
        """
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setLineWidth(0)
        # CRITICAL: set transparent background on the scroll area AND its
        # viewport. Without this, the scroll area paints a default light
        # gray background (r=239) that appears as thin stripes at the edges.
        scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget {"
            "  background: transparent;"
            "  border: none;"
            "}"
            "QScrollBar:vertical {"
            "  background: transparent;"
            "  width: 14px;"
            "  border: none;"
            "  margin: 2px;"
            "}"
            "QScrollBar::handle:vertical {"
            "  background: #2E2E2E;"
            "  border-radius: 5px;"
            "  min-height: 30px;"
            "}"
            "QScrollBar::handle:vertical:hover {"
            "  background: #4a4a4a;"
            "}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {"
            "  height: 0; width: 0;"
            "}"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {"
            "  background: transparent;"
            "}"
        )
        # Also explicitly set the viewport to transparent
        scroll.viewport().setAutoFillBackground(False)
        scroll.viewport().setStyleSheet("background: transparent;")
        # Content must fit the viewport — never wider.
        content.setMinimumWidth(0)
        content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        scroll.setWidget(content)
        return scroll

    # ------------------------------------------------------------------
    # Public API — forwarded to the controls
    # ------------------------------------------------------------------
    def get_emotion(self): return self._controls.get_emotion()
    def get_style(self): return self._controls.get_style()
    def get_speed(self): return self._controls.get_speed()
    def get_pitch(self): return self._controls.get_pitch()
    def get_delivery(self): return self._controls.get_delivery()
    def get_parameters(self): return self._controls.get_parameters()
    def get_selected_voice_id(self): return self._controls.get_selected_voice_id()

    def set_emotion(self, emotion): self._controls.set_emotion(emotion)
    def set_style(self, style): self._controls.set_style(style)
    def set_speed(self, value): self._controls.set_speed(value)
    def set_pitch(self, value): self._controls.set_pitch(value)
    def set_delivery(self, value): self._controls.set_delivery(value)
    def set_parameters(self, params): self._controls.set_parameters(params)

    def set_setup_summary(self, text) -> None:
        """Setup wizard summary (None = not set up yet)."""
        self._controls.set_setup_summary(text)

    def set_selected_voice_id(self, voice_id):
        self._controls.set_selected_voice_id(voice_id)

    def set_voice_info(self, voice):
        self._controls.set_voice_info(voice)

    def voice_warning_kind(self) -> str:
        """P3.47 #2: the default-voice warning state."""
        return self._controls.voice_warning_kind()

    def populate_voices(self, voices):
        self._controls.populate_voices(voices)

    def set_inheritance_mode(self, mode, source=""):
        self._controls.set_inheritance_mode(mode, source)

    def batch_update(self):
        return self._controls.batch_update()

    def set_locked(self, reason: str = "") -> None:
        """P3.51: the Scene is being generated, so its settings cannot
        change ("" frees them). Scrolling and reading still work."""
        locked = bool(reason)
        self._controls.setEnabled(not locked)
        self._scope.setEnabled(not locked)
        self._lock_veil.setToolTip(reason)
        self._lock_veil.setVisible(locked)
        self._place_veil()

    def _place_veil(self) -> None:
        if self._lock_veil.isVisibleTo(self):
            top = self._scope.geometry().top()
            self._lock_veil.setGeometry(
                0, top, self.width(),
                self._scroll.geometry().bottom() - top + 1)
            self._lock_veil.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_veil()

    def set_generate_enabled(self, enabled):
        self._generate_btn.setEnabled(enabled)

    def set_reference_validation(self, warnings):
        self._controls.set_reference_validation(warnings)

    def update_reference_audio(self, voice):
        self._controls.update_reference_audio(voice)

    def update_prompt_preview(self, prompt: str, warnings: list) -> None:
        self._controls.update_prompt_preview(prompt, warnings)

    def set_source_indicator(self, property_name: str, source: str) -> None:
        """Update the source indicator label (Section 16/38).

        Args:
            property_name: e.g. "voice"
            source: e.g. "Character: Anna", or "" (the scope of emotion,
                style and prosody is on the scope strip)
        """
        if source:
            self._source_label.setText("{0}: {1}".format(property_name.capitalize(), source))
        else:
            self._source_label.setText("")

    def set_scope(self, info: Optional[dict]) -> None:
        """Show what a change applies to (display only). None = the whole
        Scene; else NarrationEditor.block_scope_info()."""
        self._scope.show_scope(info)

    def set_block_scope(self, block_id: Optional[str]) -> None:
        """Tell the Right Panel which Narration Block is currently selected.

        When a block is selected, control changes emit block_override_changed
        instead of the normal emotion_changed/style_changed/etc. signals.
        When no block is selected (block_id=None), controls operate on the
        global default as usual.
        """
        self._active_block_id = block_id


class ScopeStrip(QFrame):
    """APPLIES TO: whole Scene / a block / a block with a text selection.

    It only shows the scope and never decides it. The height is the same
    in every state, so the controls below do not move.
    """

    clear_requested = Signal()
    make_block_requested = Signal()

    SCENE, BLOCK, PARTIAL = "scene", "block", "partial"
    _COLORS = {  # text, background, border
        SCENE: ("#B8B8B8", "transparent", Colors.border_subtle),
        BLOCK: ("#d0bcff", "rgba(208, 188, 255, 0.10)",
                "rgba(208, 188, 255, 0.45)"),
        PARTIAL: ("#F59E0B", "rgba(245, 158, 11, 0.10)",
                  "rgba(245, 158, 11, 0.45)"),
    }
    _OWN = {"delivery": "expression"}   # the panel's word for it

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ScopeStrip")
        self.setFixedHeight(56)
        self.setToolTip(
            "What a change of emotion, style and prosody applies to.\n"
            "The voice and the generation settings always belong to the "
            "Scene.")
        row = QHBoxLayout(self)
        row.setContentsMargins(15, 6, 12, 6)
        row.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        self._title = _ElidedLabel()
        self._note = _ElidedLabel()
        col.addWidget(self._title)
        col.addWidget(self._note)
        row.addLayout(col, 1)
        self._btn = QPushButton()
        self._btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn.setFixedHeight(28)
        self._btn.clicked.connect(self._on_button)
        row.addWidget(self._btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.state = None
        self.show_scope(None)

    def show_scope(self, info: Optional[dict]) -> None:
        if info is None:
            state = self.SCENE
            title = "Applies to: Whole scene"
            note = "Blocks with their own setting keep it."
        elif info["partial"]:
            state = self.PARTIAL
            title = "Applies to: {0} \u2014 all of it".format(info["name"])
            note = "Not only to the selected words."
            self._btn.setText("Make a block")
            self._btn.setToolTip(
                "Make a separate block of the selected words, then change "
                "only that. (Esc drops the selection.)")
        else:
            state = self.BLOCK
            title = "Applies to: {0} \u00b7 \u201c{1}\u201d".format(
                info["name"], info["snippet"])
            own = ", ".join(self._OWN.get(p, p) for p in info["own"])
            note = ("Own settings: " + own if own
                    else "No own settings, follows the scene.")
            self._btn.setText("Whole scene")
            self._btn.setToolTip("Change the whole scene instead (Esc).")
        self._title.set_full_text(title)
        self._note.set_full_text(note)
        self._btn.setVisible(state != self.SCENE)
        if state == self.state:
            return
        self.state = state
        text, bg, border = self._COLORS[state]
        self.setStyleSheet(
            "QFrame#ScopeStrip {{ background: {0}; border: none; "
            "border-bottom: 1px solid {1}; }}".format(bg, border))
        self._title.setStyleSheet(
            "color: {0}; background: transparent; font-size: 12px; "
            "font-weight: 600;".format(text))
        self._note.setStyleSheet(
            "color: #A0A0A0; background: transparent; font-size: 11px;")
        self._btn.setStyleSheet(
            "QPushButton {{ background: transparent; color: {0}; "
            "border: 1px solid {1}; border-radius: 8px; padding: 0px 10px; "
            "font-size: 12px; }}"
            "QPushButton:hover, QPushButton:focus {{ border-color: {0}; }}"
            .format(text, border))

    def _on_button(self) -> None:
        if self.state == self.PARTIAL:
            self.make_block_requested.emit()
        else:
            self.clear_requested.emit()


class _ElidedLabel(QLabel):
    """One line that ends in "…" instead of widening the panel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Fixed)
        self.full_text = ""

    def set_full_text(self, text: str) -> None:
        self.full_text = text
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self.full_text, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._elide()


class ControlsView(QWidget):
    """The content of the panel. Not a scroll area: RightPanel wraps it."""

    emotion_changed = Signal(str)
    style_changed = Signal(str)
    speed_changed = Signal(str)
    pitch_changed = Signal(str)
    delivery_changed = Signal(str)
    sfx_inserted = Signal(str, str)
    pause_inserted = Signal(str)
    parameters_changed = Signal()
    voice_changed = Signal(str)
    import_voice_requested = Signal()
    create_voice_requested = Signal()
    voice_library_requested = Signal()
    setup_wizard_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._batch_update_depth = 0
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 14, 8, 14)
        layout.setSpacing(18)

        # --- Project setup: the project-wide choices ---
        setup = QHBoxLayout()
        setup.setSpacing(12)
        self._setup_text = QLabel()
        self._setup_text.setWordWrap(True)
        self._setup_text.setStyleSheet(
            "color: #B8B8B8; background: transparent; font-size: 12px;")
        self._setup_btn = QPushButton("Project setup\u2026")
        self._setup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._setup_btn.setToolTip(
            "Project setup: voices, reading style, scenes and sound.")
        self._setup_btn.setFixedHeight(CHIP_HEIGHT)
        self._setup_btn.setStyleSheet(
            CHIP_QSS.replace("padding: 0px 6px", "padding: 0px 12px"))
        self._setup_btn.clicked.connect(
            lambda: self.setup_wizard_requested.emit())
        setup.addWidget(self._setup_text, 1)
        setup.addWidget(self._setup_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(setup)
        self.set_setup_summary(None)

        # --- Inheritance banner ---
        self._inheritance_banner = QLabel("")
        self._inheritance_banner.setWordWrap(True)
        self._inheritance_banner.setVisible(False)
        self._inheritance_banner.setStyleSheet(
            "QLabel {{ background-color: {0}; color: {1}; "
            "border: 1px solid {2}; border-radius: 8px; "
            "padding: 8px 10px; }}".format(
                Palette.BG_SURFACE, Palette.TEXT_PRIMARY, Palette.BORDER))
        layout.addWidget(self._inheritance_banner)

        self._voice_section = VoiceSection()
        self._voice_section.voice_changed.connect(self.voice_changed.emit)
        self._voice_section.import_voice_requested.connect(
            self.import_voice_requested.emit)
        self._voice_section.create_voice_requested.connect(
            self.create_voice_requested.emit)
        self._voice_section.browse_requested.connect(
            self.voice_library_requested.emit)
        layout.addWidget(self._section("VOICE", self._voice_section))

        self._emotion_buttons = EmotionButtons()
        self._emotion_buttons.emotion_changed.connect(
            self.emotion_changed.emit)
        layout.addWidget(self._section("EMOTION", self._emotion_buttons))

        self._style_buttons = StyleButtons()
        self._style_buttons.style_changed.connect(self.style_changed.emit)
        layout.addWidget(self._section("STYLE", self._style_buttons))

        self._prosody = ProsodySection()
        self._prosody.speed_changed.connect(self.speed_changed.emit)
        self._prosody.pitch_changed.connect(self.pitch_changed.emit)
        self._prosody.delivery_changed.connect(self.delivery_changed.emit)
        layout.addWidget(self._section("PROSODY", self._prosody))

        self._sfx = SfxSection()
        self._sfx.sfx_inserted.connect(self.sfx_inserted.emit)
        self._sfx.pause_inserted.connect(self.pause_inserted.emit)
        layout.addWidget(self._section("INSERT AT CURSOR", self._sfx))

        self._generation = GenerationSection()
        self._generation.parameters_changed.connect(
            self.parameters_changed.emit)
        self._sfx.allow_sfx_changed.connect(self._generation.set_allow_sfx)
        layout.addWidget(self._section("GENERATION", self._generation))

        # --- Details: read-only information, folded ---
        from ui.panels.reference_audio import ReferenceAudioPanel
        self._reference_audio = ReferenceAudioPanel()
        self._preview = PromptPreviewSection()
        details = QWidget()
        dv = QVBoxLayout(details)
        dv.setContentsMargins(0, 0, 0, 0)
        dv.setSpacing(6)
        dv.addWidget(Fold("Reference audio", self._reference_audio))
        dv.addWidget(Fold("Prompt preview", self._preview))
        layout.addWidget(self._section("DETAILS", details))
        layout.addStretch()

    def _section(self, title: str, content: QWidget) -> QWidget:
        """A caps title over a card."""
        section = QWidget()
        v = QVBoxLayout(section)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        header = QLabel(title)
        header.setFont(Typography.label_caps())
        header.setStyleSheet(
            f"color: {Colors.text_secondary}; background: transparent;")
        v.addWidget(header)
        card = QFrame()
        card.setObjectName("SectionCard")
        card.setStyleSheet(
            "QFrame#SectionCard {{ background-color: {0};"
            "  border: 1px solid {1}; border-radius: 12px; }}".format(
                Colors.bg_surface_alt, Colors.border_subtle))
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 14, 14, 14)
        content.setMinimumWidth(0)
        cv.addWidget(content)
        v.addWidget(card)
        return section

    # --- Access methods ---
    def set_setup_summary(self, text) -> None:
        """The project setup line (None = not set up yet)."""
        self._setup_text.setText(
            "Project setup: " + text if text else
            "Voices, reading style and sound of the whole project in a few "
            "steps.")

    def get_emotion(self): return self._emotion_buttons.get_selected()
    def get_style(self): return self._style_buttons.get_selected()
    def get_speed(self): return self._prosody.get_speed()
    def get_pitch(self): return self._prosody.get_pitch()
    def get_delivery(self): return self._prosody.get_delivery()
    def get_parameters(self): return self._generation.get_parameters()

    def set_emotion(self, emotion): self._emotion_buttons.set_selected(emotion)
    def set_style(self, style): self._style_buttons.set_selected(style)
    def set_speed(self, value): self._prosody.set_speed(value)
    def set_pitch(self, value): self._prosody.set_pitch(value)
    def set_delivery(self, value): self._prosody.set_delivery(value)

    def set_parameters(self, params):
        self._generation.set_parameters(params)
        self._sfx.set_allow_sfx(params.allow_sfx)

    def populate_voices(self, voices): self._voice_section.populate_voices(voices)
    def set_voice_info(self, voice): self._voice_section.set_voice_info(voice)
    def voice_warning_kind(self): return self._voice_section.voice_warning_kind()
    def get_selected_voice_id(self): return self._voice_section.get_selected_voice_id()
    def set_selected_voice_id(self, voice_id): self._voice_section.set_selected_voice_id(voice_id)

    def update_prompt_preview(self, prompt, warnings):
        self._preview.update_prompt(prompt, warnings)

    def set_inheritance_mode(self, mode, source=""):
        if not mode:
            self._inheritance_banner.setVisible(False)
            self._inheritance_banner.setText("")
            return
        text = "Inheriting from: {0}".format(source or mode)
        self._inheritance_banner.setText(text)
        self._inheritance_banner.setVisible(True)

    def batch_update(self):
        class _Ctx:
            def __init__(self, panel):
                self._panel = panel
            def __enter__(self):
                self._panel._batch_update_depth += 1
            def __exit__(self, *args):
                if self._panel._batch_update_depth > 0:
                    self._panel._batch_update_depth -= 1
                if self._panel._batch_update_depth == 0:
                    self._panel.parameters_changed.emit()
        return _Ctx(self)

    def update_reference_audio(self, voice): self._reference_audio.update_voice(voice)
    def set_reference_validation(self, warnings): self._reference_audio.set_validation_warnings(warnings)
