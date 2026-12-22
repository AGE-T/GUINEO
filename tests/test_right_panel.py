"""P3.50: the right panel is one view (FRIENDLY retired)."""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QScrollArea

app = QApplication.instance() or QApplication([])

from engine.higgs_tokens import DELIVERY_OPTIONS, EMOTIONS, SPEED_OPTIONS
from engine.models import GenerationParameters
from ui.panels.right_panel import RightPanel


class TestRightPanel(unittest.TestCase):
    def setUp(self):
        self.rp = RightPanel()
        self.addCleanup(self.rp.deleteLater)
        self.c = self.rp._controls

    def seen(self, signal):
        out = []
        signal.connect(lambda *a: out.append(a[0] if a else None))
        return out

    def test_one_view_one_scroll_area(self):
        self.assertFalse(hasattr(self.rp, "_friendly"))
        areas = [a for a in self.rp.findChildren(QScrollArea)
                 if type(a) is QScrollArea]
        self.assertEqual(areas, [self.rp._scroll])

    def test_every_token_value_is_reachable(self):
        self.assertEqual(set(self.c._emotion_buttons._buttons),
                         {e.name for e in EMOTIONS})
        self.assertEqual(set(self.c._prosody._speed.buttons),
                         {o.name for o in SPEED_OPTIONS})
        self.assertEqual(set(self.c._prosody._delivery.buttons),
                         {o.name for o in DELIVERY_OPTIONS})

    def test_setters_are_silent_and_clicks_emit_once(self):
        got = {n: self.seen(getattr(self.rp, n + "_changed"))
               for n in ("emotion", "style", "speed", "pitch", "delivery")}
        self.rp.set_emotion("Anger")
        self.rp.set_style("Singing")
        self.rp.set_speed("Fast")
        self.rp.set_pitch("High")
        self.rp.set_delivery("Expressive Low")
        self.assertEqual(sum(got.values(), []), [])
        self.assertEqual(
            (self.rp.get_emotion(), self.rp.get_style(), self.rp.get_speed(),
             self.rp.get_pitch(), self.rp.get_delivery()),
            ("Anger", "Singing", "Fast", "High", "Expressive Low"))
        self.c._prosody._speed.buttons["Very Slow"].click()
        self.c._prosody._speed.buttons["Very Slow"].click()
        self.assertEqual(got["speed"], ["Very Slow"])
        self.assertTrue(
            self.c._prosody._speed.buttons["Very Slow"].isChecked())

    def test_neutral_shows_and_clears(self):
        eb = self.c._emotion_buttons
        self.assertTrue(eb._neutral_btn.isChecked())
        eb._buttons["Fear"].click()
        self.assertFalse(eb._neutral_btn.isChecked())
        got = self.seen(self.rp.emotion_changed)
        eb._neutral_btn.click()
        eb._neutral_btn.click()
        self.assertEqual(got, [""])
        self.assertIsNone(self.rp.get_emotion())
        self.assertTrue(eb._neutral_btn.isChecked())

    def test_hidden_emotion_is_named_on_the_fold(self):
        eb = self.c._emotion_buttons
        self.rp.set_emotion("Pride")
        self.assertIn("Pride", eb._more.button.text())
        self.rp.set_emotion("Fear")
        self.assertEqual(eb._more.button.text(), "More emotions")

    def test_ai_freedom_names_the_values(self):
        g = self.c._generation
        self.assertEqual(g._freedom.currentText(), "Recommended")
        got = self.seen(self.rp.parameters_changed)
        g._freedom.setCurrentText("Strict")
        self.assertEqual(len(got), 1)
        p = self.rp.get_parameters()
        self.assertEqual((p.temperature, p.top_p, p.top_k), (0.5, 0.8, 50))
        g._temperature.setValue(0.9)
        self.assertEqual(g._freedom.currentText(), g.CUSTOM)
        self.rp.set_parameters(GenerationParameters(
            temperature=1.3, top_p=0.95, top_k=300))
        self.assertEqual(g._freedom.currentText(), "Expressive")

    def test_choosing_custom_keeps_the_values(self):
        g = self.c._generation
        before = self.rp.get_parameters()
        g._freedom.setCurrentText(g.CUSTOM)
        self.assertEqual(self.rp.get_parameters(), before)
        self.assertTrue(g._fine.button.isChecked())

    def test_parameters_round_trip(self):
        p = GenerationParameters(
            temperature=0.7, top_p=0.85, top_k=40, max_new_tokens=1024,
            seed=7, append_silence=1.0, normalize_output=True,
            auto_play=False, allow_sfx=False)
        self.rp.set_parameters(p)
        self.assertEqual(self.rp.get_parameters(), p)

    def test_wheel_over_a_closed_field_changes_nothing(self):
        spin = self.c._generation._temperature
        before = spin.value()
        QApplication.sendEvent(spin, QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False))
        self.assertEqual(spin.value(), before)

    def test_generate_button(self):
        got = self.seen(self.rp.generate_requested)
        self.rp._generate_btn.click()
        self.rp.set_generate_enabled(False)
        self.rp._generate_btn.click()
        self.assertEqual(len(got), 1)

    def test_theme_marks_exist(self):
        import re
        from ui.theme import THEMES, generate_qss
        for theme in THEMES.values():
            urls = re.findall(r'url\("([^"]+)"\)', generate_qss(theme))
            self.assertGreaterEqual(len(urls), 4)
            for url in urls:
                self.assertTrue(os.path.isfile(url), url)


if __name__ == "__main__":
    unittest.main()
