"""GUINEO Voice Profile manager (P3.43 unified management screen).

This is THE single authoritative Voice Profile management screen
(P3.43 §2/§3): a list/detail workflow over the authoritative
``VoiceProfile`` + ``VoiceManager`` data.

LEFT — the Voice Profile list: avatar, name, speaker metadata summary,
reference-audio availability badge per row; full keyboard navigation
(currentItemChanged drives the detail pane exactly like a mouse click,
P3.43 §20).

RIGHT — the selected profile's authoritative information (avatar, name,
gender, age, mood, description, tags, reference audio, duration, sample
rate, channels, transcript, validation state) with the actions
Play / Replace Reference / Edit / Export / Delete.

FOOTER — Create Voice Profile / Import Voice Profile (both open the
single shared editor, ``VoiceImportDialog``).

All mutations go through the Engine facade; the dialog subscribes to
VOICE_CHANGED and refreshes itself (and every other dependent selector
refreshes through the same authoritative notification, P3.43 §6/§25).
Deleting a profile is dependency-aware: a scanner callback reports the
Characters/Scenes that reference the profile, and a clearer callback
clears those references after an explicit confirmation (P3.43 §11).

Legacy note (P3.43 §12): the previous chained-QInputDialog import and
name-only create flows lived here; they are retired — Create/Import both
route into the shared editor. The class keeps its historical internal
name (VoiceLibraryDialog) for import-path compatibility; the user-facing
concept is "Voice Profiles".
"""

from __future__ import annotations
from typing import Callable, List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QFileDialog, QMessageBox,
    QFrame, QPlainTextEdit, QWidget,
)

from ui.theme import Palette
from ui.feedback import FeedbackDialog
from ui.icon_registry import IconRegistry
from ui.typography import IconColor, IconSize
from ui.widgets.avatar import AvatarLabel
from engine.models import VoiceProfile
from engine.events import EventType

_SEARCH_ROLE = Qt.ItemDataRole.UserRole + 1

DIALOG_QSS = """
QDialog#VoiceProfiles { background: #141414; }
QWidget#Side { background: #181818; }
QLabel { color: #E8E8E8; }
QLabel#Title { color: #FFFFFF; font-size: 16px; font-weight: 600; }
QLabel#Name { color: #FFFFFF; font-size: 20px; font-weight: 600; }
QLabel#Body { color: #C8C8C8; }
QLabel#Muted { color: #8C8C8C; }
QLabel#Warn { color: #E0A040; }
QFrame#Card { background: #1C1C1C; border: 1px solid #333333;
              border-radius: 8px; }
QListWidget#Voices { background: transparent; border: none; outline: none; }
QListWidget#Voices::item { border-radius: 6px; border: none; }
QListWidget#Voices::item:hover { background: #202020; }
QListWidget#Voices::item:selected { background: #2A2835; }
QPlainTextEdit { background: #161616; border: 1px solid #2A2A2A;
                 border-radius: 6px; color: #D0D0D0; }
QPushButton#Danger { color: #E06060; }
QPushButton#Danger:disabled { color: #6A4A4A; }
"""


class VoiceLibraryDialog(QDialog):
    """The unified Voice Profile management screen.

    Args:
        engine: the Engine (facade operations + VOICE_CHANGED events).
        parent: parent widget.
        dependency_scanner: optional ``voice_id -> List[str]`` callback
            returning human-readable descriptions of the Characters /
            Scenes that reference the profile (delete safety, P3.43 §11).
        reference_clearer: optional ``voice_id -> None`` callback invoked
            AFTER a confirmed delete to clear the references reported by
            the scanner (prevents dangling Character/Scene ids).
    """

    voice_selected = Signal(str)  # voice_id (double-click / Select action)

    def __init__(self, engine, parent=None,
                 dependency_scanner: Optional[Callable[[str], List[str]]] = None,
                 reference_clearer: Optional[Callable[[str], None]] = None,
                 delete_blocked: Optional[Callable[[], str]] = None):
        super().__init__(parent)
        # P3.51: why nothing can be deleted now ("" = it can).
        self._delete_blocked = delete_blocked
        self._engine = engine
        self._dependency_scanner = dependency_scanner
        self._reference_clearer = reference_clearer
        self._selected_voice_id: Optional[str] = None
        self._playing_id: Optional[str] = None

        self.setWindowTitle("Voice Profiles")
        self.resize(940, 600)
        self.setMinimumSize(780, 480)
        self._build_ui()
        self._refresh()

        # Refresh from the authoritative state on every mutation — the
        # manager stays live while the shared editor (a child modal)
        # changes the data underneath it (P3.43 §6/§28).
        if self._engine is not None:
            self._engine.subscribe(EventType.VOICE_CHANGED,
                                   self._on_engine_voice_changed)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.setObjectName("VoiceProfiles")
        self.setStyleSheet(DIALOG_QSS)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # --- Left: search, the Voice Profile list, new / import ---
        side = QWidget()
        side.setObjectName("Side")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        side.setFixedWidth(290)
        left = QVBoxLayout(side)
        left.setContentsMargins(12, 16, 12, 14)
        left.setSpacing(10)
        head = QHBoxLayout()
        header = QLabel("Voice Profiles")
        header.setObjectName("Title")
        self._count_label = self._muted("")
        head.addWidget(header, 1)
        head.addWidget(self._count_label)
        left.addLayout(head)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search by name, mood or tag")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_filter)
        left.addWidget(self._search)

        self._list = QListWidget()
        self._list.setObjectName("Voices")
        self._list.setAlternatingRowColors(False)
        self._list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # currentItemChanged covers BOTH mouse and keyboard selection —
        # the detail pane can never go stale after keyboard navigation
        # (P3.43 §20).
        self._list.currentItemChanged.connect(self._on_current_item_changed)
        self._list.itemDoubleClicked.connect(self._on_item_double_clicked)
        left.addWidget(self._list, 1)

        # Empty state (shown when there are no profiles at all).
        self._empty_label = self._muted(
            "No voice profiles yet.\n"
            "Create or import your first voice profile below.")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.addWidget(self._empty_label)

        # Create / Import (the single shared editor).
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self._button(
            "New voice…", "Create a new, empty voice profile",
            self._on_create), 1)
        footer.addWidget(self._button(
            "Import…", "Import a voice profile from a reference WAV",
            self._on_import), 1)
        left.addLayout(footer)
        layout.addWidget(side)

        # --- Right: the selected profile ---
        right = QVBoxLayout()
        right.setContentsMargins(20, 16, 20, 14)
        right.setSpacing(12)

        # Who it is
        top = QHBoxLayout()
        top.setSpacing(14)
        self._detail_avatar = AvatarLabel(size=64)
        if self._engine is not None:
            self._detail_avatar.set_app_root(self._engine.app_root)
        top.addWidget(self._detail_avatar, 0, Qt.AlignmentFlag.AlignTop)
        who = QVBoxLayout()
        who.setSpacing(3)
        self._name_label = QLabel("(no profile selected)")
        self._name_label.setObjectName("Name")
        self._name_label.setWordWrap(True)
        self._description_label = QLabel()
        self._description_label.setObjectName("Body")
        self._description_label.setWordWrap(True)
        self._tags_label = self._muted("")
        who.addWidget(self._name_label)
        who.addWidget(self._description_label)
        who.addWidget(self._tags_label)
        who.addStretch(1)
        top.addLayout(who, 1)
        self._edit_btn = self._button(
            "Edit…", "Name, details, transcript, avatar and reference "
            "audio", self._on_edit)
        top.addWidget(self._edit_btn, 0, Qt.AlignmentFlag.AlignTop)
        right.addLayout(top)

        # Its sample: play, facts (only the known ones), transcript
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 14)
        cl.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(10)
        self._play_btn = self._button(
            "Play sample", "Play the reference audio of this profile",
            self._on_play)
        self._play_btn.setEnabled(False)
        self._play_btn.setMinimumWidth(124)
        self._set_play_button(False)
        row.addWidget(self._play_btn)
        self._ref_status_label = self._muted("")
        row.addWidget(self._ref_status_label, 1)
        self._replace_btn = self._button(
            "Replace…", "Replace the reference WAV of this profile "
            "(validated before the old one is touched)",
            self._on_replace_reference)
        row.addWidget(self._replace_btn)
        cl.addLayout(row)
        facts = QHBoxLayout()
        facts.setSpacing(26)
        self._facts = {}
        for attr, caption in (("_gender_label", "Gender"),
                              ("_age_label", "Age"),
                              ("_mood_label", "Mood"),
                              ("_duration_label", "Length"),
                              ("_sr_label", "Sample rate"),
                              ("_channels_label", "Channels")):
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(1)
            value = QLabel()
            bl.addWidget(self._muted(caption))
            bl.addWidget(value)
            facts.addWidget(box)
            setattr(self, attr, value)
            self._facts[value] = box
        facts.addStretch(1)
        cl.addLayout(facts)
        self._warnings_label = QLabel("")
        self._warnings_label.setObjectName("Warn")
        self._warnings_label.setWordWrap(True)
        cl.addWidget(self._warnings_label)
        cl.addWidget(self._muted("What is said in the sample"))
        # Read-only view — editing belongs to the single editor.
        self._transcript_view = QPlainTextEdit()
        self._transcript_view.setReadOnly(True)
        self._transcript_view.setPlaceholderText(
            "No transcript. Edit… adds one.")
        cl.addWidget(self._transcript_view, 1)
        right.addWidget(card, 1)

        # Actions on the profile (left) and on the window (right)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._export_btn = self._button(
            "Export…", "Export this voice profile (metadata, reference "
            "WAV, transcript, avatar)", self._on_export)
        bottom.addWidget(self._export_btn)
        self._delete_btn = self._button(
            "Delete…", "Delete this voice profile (asks first and lists "
            "where it is used)", self._on_delete)
        self._delete_btn.setObjectName("Danger")
        self._delete_btn.setEnabled(False)
        bottom.addWidget(self._delete_btn)
        bottom.addStretch(1)
        bottom.addWidget(self._button("Close", "", self.accept))
        self._select_btn = self._button(
            "Use this voice", "Make it the voice of the open scene",
            self._on_select)
        self._select_btn.setProperty("accent", "true")
        self._select_btn.setEnabled(False)
        bottom.addWidget(self._select_btn)
        right.addLayout(bottom)
        layout.addLayout(right, 1)

        # Follows the player, so "Stop" turns back when the sample ends.
        self._play_poll = QTimer(self)
        self._play_poll.setInterval(250)
        self._play_poll.timeout.connect(self._on_play_poll)
        self._play_ticks = 0

    def _button(self, text: str, tip: str, slot) -> QPushButton:
        b = QPushButton(text)
        b.setAutoDefault(False)
        if tip:
            b.setToolTip(tip)
        b.clicked.connect(lambda _c=False: slot())
        return b

    @staticmethod
    def _muted(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("Muted")
        label.setWordWrap(True)
        return label

    def _set_fact(self, label: QLabel, text: str) -> None:
        """A fact nobody filled in is not shown at all."""
        label.setText(text)
        self._facts[label].setVisible(bool(text))

    def _set_play_button(self, playing: bool) -> None:
        self._play_btn.setText("Stop" if playing else "Play sample")
        icon = IconRegistry.icon("stop" if playing else "play_arrow",
                                 size=IconSize.SM, color=IconColor.WHITE)
        if icon is not None and not icon.isNull():
            self._play_btn.setIcon(icon)

    def _on_play_poll(self) -> None:
        self._play_ticks += 1
        try:
            state = self._engine.get_playback_state()
        except Exception:
            state = "stopped"
        # A moment for the player to start.
        if self._playing_id is not None and (
                state == "playing" or self._play_ticks < 6):
            return
        self._play_poll.stop()
        self._playing_id = None
        self._set_play_button(False)

    def _apply_filter(self, *_args) -> None:
        words = self._search.text().casefold().split()
        shown = 0
        for i in range(self._list.count()):
            item = self._list.item(i)
            text = item.data(_SEARCH_ROLE) or ""
            hide = not all(w in text for w in words)
            item.setHidden(hide)
            shown += not hide
        total = self._list.count()
        self._count_label.setText(
            "{0} of {1}".format(shown, total) if words else
            str(total) if total else "")

    # ------------------------------------------------------------------
    # Data refresh
    # ------------------------------------------------------------------
    def _refresh(self) -> None:
        """Reload the voice list from the authoritative state."""
        self._list.blockSignals(True)
        self._list.clear()
        voices: List[VoiceProfile] = []
        if self._engine is not None:
            voices = self._engine.list_voices()
        for v in voices:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, v.id)
            item.setData(_SEARCH_ROLE, " ".join(
                [v.name or "", v.gender or "", v.age_range or "",
                 v.mood or "", v.description or ""]
                + list(v.tags or [])).casefold())
            item.setSizeHint(_row_widget_size())
            self._list.addItem(item)
            self._list.setItemWidget(item, _VoiceRowWidget(
                v, self._engine.app_root if self._engine is not None else None))
        self._list.blockSignals(False)

        has_profiles = bool(voices)
        self._empty_label.setVisible(not has_profiles)
        self._list.setVisible(has_profiles)
        self._search.setVisible(has_profiles)
        self._apply_filter()

        # Restore the selection if the profile still exists, else clear.
        selected_still_exists = any(
            v.id == self._selected_voice_id for v in voices)
        if self._selected_voice_id is not None and selected_still_exists:
            self._select_by_id(self._selected_voice_id)
            self._show_voice_info(self._selected_voice_id)
        elif has_profiles:
            # First profile becomes the selection (silent programmatic
            # selection — display only, never a mutation, P3.43 §29).
            self._select_by_id(voices[0].id)
            self._show_voice_info(voices[0].id)
        else:
            self._selected_voice_id = None
            self._clear_info()

    def _select_by_id(self, voice_id: str) -> None:
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == voice_id:
                self._list.blockSignals(True)
                self._list.setCurrentItem(item)
                self._list.blockSignals(False)
                self._list.scrollToItem(item)
                return

    def _on_engine_voice_changed(self, event) -> None:
        """VOICE_CHANGED → refresh from the authoritative state."""
        self._refresh()

    # ------------------------------------------------------------------
    # Selection (mouse AND keyboard — one path, P3.43 §20)
    # ------------------------------------------------------------------
    def _on_current_item_changed(self, current, previous) -> None:
        if current is None:
            return
        voice_id = current.data(Qt.ItemDataRole.UserRole)
        self._show_voice_info(voice_id)

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        # Double-click = the quick "select and close" path (legacy
        # contract kept — the primary management path is the detail pane).
        self._show_voice_info(item.data(Qt.ItemDataRole.UserRole))
        self._on_select()

    def _show_voice_info(self, voice_id: str) -> None:
        self._selected_voice_id = voice_id
        for b in (self._select_btn, self._delete_btn, self._edit_btn,
                  self._export_btn, self._replace_btn):
            b.setEnabled(True)
        self._set_play_button(self._playing_id == voice_id)
        if self._engine is None:
            return
        voice = self._engine.get_voice(voice_id)
        if voice is None:
            self._clear_info()
            return

        # Header
        self._detail_avatar.set_voice(voice)
        self._name_label.setText(voice.name)
        for label, text in ((self._description_label, voice.description),
                            (self._tags_label, " · ".join(voice.tags or []))):
            label.setText(text or "")
            label.setVisible(bool(text))
        self._set_fact(self._gender_label, voice.gender or "")
        self._set_fact(self._age_label, voice.age_range or "")
        self._set_fact(self._mood_label, voice.mood or "")

        # Reference audio
        has = bool(voice.has_reference)
        self._set_fact(self._duration_label, "{0:.1f} s".format(
            voice.duration) if has else "")
        self._set_fact(self._sr_label, "{0} Hz".format(
            voice.sample_rate) if has else "")
        self._set_fact(self._channels_label, {1: "Mono", 2: "Stereo"}.get(
            voice.channels, str(voice.channels)) if has else "")
        self._play_btn.setEnabled(has)
        self._ref_status_label.setText(
            "" if has else "Missing reference audio — add one to use this "
            "profile for voice cloning")
        self._ref_status_label.setObjectName("Muted" if has else "Warn")
        self._ref_status_label.style().unpolish(self._ref_status_label)
        self._ref_status_label.style().polish(self._ref_status_label)
        self._replace_btn.setText("Replace…" if has else "Add sample…")

        # Validation (authoritative)
        warnings = self._engine.validate_voice_profile(voice_id)
        self._warnings_label.setText(
            "\n".join("- {0}".format(w) for w in warnings or []))
        self._warnings_label.setVisible(bool(warnings))

        # Transcript
        self._transcript_view.setPlainText(voice.reference_transcript or "")

    def _clear_info(self) -> None:
        self._selected_voice_id = None
        for b in (self._select_btn, self._delete_btn, self._edit_btn,
                  self._export_btn, self._replace_btn):
            b.setEnabled(False)
        self._play_btn.setEnabled(False)
        self._detail_avatar.set_voice(None)
        self._name_label.setText("(no profile selected)")
        for lbl in (self._description_label, self._tags_label):
            lbl.setText("")
        for lbl in self._facts:
            self._set_fact(lbl, "")
        self._set_play_button(False)
        self._ref_status_label.setText("")
        self._warnings_label.setText("")
        self._warnings_label.setVisible(False)
        self._transcript_view.setPlainText("")

    # ------------------------------------------------------------------
    # Actions — all through the Engine facade (P3.43 §25)
    # ------------------------------------------------------------------
    def _on_create(self) -> None:
        """Create: the shared editor in CREATE mode (empty profile)."""
        if self._engine is None:
            return
        from ui.panels.voice_import_dialog import VoiceImportDialog
        dialog = VoiceImportDialog(
            mode=VoiceImportDialog.MODE_CREATE, engine=self._engine,
            parent=self)
        dialog.exec()
        # VOICE_CHANGED refreshes the list; select the new profile.
        if dialog.applied_profile_id():
            self._selected_voice_id = dialog.applied_profile_id()
            self._refresh()

    def _on_import(self) -> None:
        """Import: the shared editor in IMPORT mode (reference WAV)."""
        if self._engine is None:
            return
        from ui.panels.voice_import_dialog import VoiceImportDialog
        dialog = VoiceImportDialog(
            mode=VoiceImportDialog.MODE_IMPORT, engine=self._engine,
            parent=self)
        dialog.exec()
        if dialog.applied_profile_id():
            self._selected_voice_id = dialog.applied_profile_id()
            self._refresh()

    def _on_edit(self) -> None:
        """Edit: the shared editor in EDIT mode (existing profile, stable id)."""
        if self._engine is None or not self._selected_voice_id:
            return
        voice = self._engine.get_voice(self._selected_voice_id)
        if voice is None:
            return
        from ui.panels.voice_import_dialog import VoiceImportDialog
        dialog = VoiceImportDialog(
            mode=VoiceImportDialog.MODE_EDIT, engine=self._engine,
            profile=voice, parent=self)
        dialog.exec()
        self._refresh()

    def _on_play(self) -> None:
        """Play / stop the reference audio through the shared engine player."""
        if self._engine is None or not self._selected_voice_id:
            return
        if self._playing_id == self._selected_voice_id:
            self._engine.stop_playback()
            self._playing_id = None
            self._play_poll.stop()
            self._set_play_button(False)
            return
        path = self._engine.voice_reference_path(self._selected_voice_id)
        if not path:
            return
        self._engine.play_audio(path)
        self._playing_id = self._selected_voice_id
        self._set_play_button(True)
        self._play_ticks = 0
        self._play_poll.start()

    def _on_replace_reference(self) -> None:
        """Replace the reference WAV (validated before the swap)."""
        if self._engine is None or not self._selected_voice_id:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Select New Reference WAV", "", "WAV Files (*.wav)")
        if not path:
            return
        try:
            # Empty transcript → the existing transcript is preserved.
            self._engine.import_voice_reference(
                self._selected_voice_id, path, "")
            self._show_voice_info(self._selected_voice_id)
        except Exception as exc:
            QMessageBox.critical(
                self, "Replace Reference Audio",
                "The reference audio was not replaced:\n{0}".format(exc))

    def _on_export(self) -> None:
        """Export the selected voice profile to a folder."""
        if self._engine is None or not self._selected_voice_id:
            QMessageBox.information(
                self, "Export Voice Profile",
                "Select a voice profile to export first.")
            return
        voice = self._engine.get_voice(self._selected_voice_id)
        voice_name = voice.name if voice else self._selected_voice_id
        export_dir = QFileDialog.getExistingDirectory(
            self, "Select Export Folder (a subfolder '{0}' will be created)"
            .format(self._selected_voice_id))
        if not export_dir:
            return
        try:
            path = self._engine.export_voice_profile(
                self._selected_voice_id, export_dir)
            FeedbackDialog.information(
                self, "Export Voice Profile",
                "Voice profile '{0}' exported".format(voice_name),
                "Location: {0}\n\n"
                "The exported folder contains the profile metadata, "
                "reference WAV, transcript and avatar.".format(path))
        except Exception as exc:
            QMessageBox.critical(
                self, "Export Voice Profile",
                "Failed to export voice profile:\n{0}".format(exc))

    def _on_delete(self) -> None:
        """Delete the selected profile — dependency-aware (P3.43 §11)."""
        if self._engine is None or not self._selected_voice_id:
            return
        voice_id = self._selected_voice_id
        voice = self._engine.get_voice(voice_id)
        if voice is None:
            return
        reason = self._delete_blocked() if self._delete_blocked else ""
        if reason:
            QMessageBox.information(self, "Delete Voice Profile", reason)
            return

        dependencies: List[str] = []
        if self._dependency_scanner is not None:
            try:
                dependencies = list(self._dependency_scanner(voice_id) or [])
            except Exception:
                dependencies = []

        if dependencies:
            message = (
                "Delete voice profile '{0}'?\n\n"
                "This profile is referenced by:\n{1}\n\n"
                "Deleting it will CLEAR these voice assignments."
                .format(voice.name,
                        "\n".join("- {0}".format(d) for d in dependencies)))
        else:
            message = ("Are you sure you want to delete '{0}'?\n"
                       "This cannot be undone.".format(voice.name))

        reply = QMessageBox.question(
            self, "Delete Voice Profile", message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self._engine.delete_voice(voice_id)
        except Exception as exc:
            QMessageBox.critical(
                self, "Delete Voice Profile",
                "Failed to delete voice profile:\n{0}".format(exc))
            return
        # Clear the references AFTER a successful delete (never silently
        # leave dangling Character/Scene ids, P3.43 §11).
        if dependencies and self._reference_clearer is not None:
            try:
                self._reference_clearer(voice_id)
            except Exception as exc:
                logger_warn("Failed to clear voice references: {0}".format(exc))
        self._selected_voice_id = None
        self._clear_info()
        self._refresh()

    def _on_select(self) -> None:
        """Select the current profile and close the dialog."""
        if self._selected_voice_id:
            self.voice_selected.emit(self._selected_voice_id)
            self.accept()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def done(self, result: int) -> None:
        self._play_poll.stop()
        # Unsubscribe from the engine before closing so the event bus
        # never keeps a reference to a destroyed dialog.
        if self._engine is not None:
            try:
                self._engine.unsubscribe(EventType.VOICE_CHANGED,
                                         self._on_engine_voice_changed)
            except Exception:
                pass
        if self._playing_id is not None and self._engine is not None:
            try:
                self._engine.stop_playback()
            except Exception:
                pass
            self._playing_id = None
        super().done(result)


def logger_warn(text: str) -> None:
    from engine.logger import get_logger
    get_logger("voice_library").warning("%s", text)


def _row_widget_size():
    from PySide6.QtCore import QSize
    return QSize(0, 54)


class _VoiceRowWidget(QWidget):
    """One Voice Profile row in the manager list.

    Shows avatar + name + speaker-metadata summary + a reference
    availability dot. Entirely passive (transparent for mouse events →
    the QListWidget handles selection, including keyboard navigation).
    """

    def __init__(self, voice: VoiceProfile, app_root: Optional[str] = None):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(10)

        self._avatar = AvatarLabel(size=36)
        if app_root:
            self._avatar.set_app_root(app_root)
        self._avatar.set_voice(voice)
        layout.addWidget(self._avatar)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        name = QLabel(voice.name)
        name.setStyleSheet(
            "color: {0}; font-size: 13px; font-weight: bold; "
            "background: transparent; border: none;".format(
                Palette.TEXT_PRIMARY))
        text_col.addWidget(name)

        meta_parts = []
        if voice.gender:
            meta_parts.append(voice.gender)
        if voice.age_range:
            meta_parts.append(voice.age_range)
        if voice.duration > 0:
            meta_parts.append("{0:.1f}s".format(voice.duration))
        meta = QLabel(" · ".join(meta_parts))
        meta.setStyleSheet(
            "color: {0}; font-size: 12px; background: transparent; "
            "border: none;".format(Palette.TEXT_SECONDARY))
        text_col.addWidget(meta)
        layout.addLayout(text_col, 1)

        if voice.has_reference:
            return
        # Only what needs attention gets a mark.
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet("background-color: #F59E0B; border-radius: 4px; "
                          "border: none;")
        dot.setToolTip("No reference audio")
        layout.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
