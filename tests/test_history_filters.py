"""Generation History: the Scene list belongs to the selected Project."""

import os
import sys
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from PySide6.QtWidgets import QApplication, QMessageBox      # noqa: E402

from ui.panels.history_view import HistoryViewDialog         # noqa: E402

_app = QApplication.instance() or QApplication([])


def entry(i, project, scene):
    return types.SimpleNamespace(
        id=str(i), timestamp="20261223_00{0:04d}".format(i), project=project,
        scene_name=scene, scene_id=scene, speaker=None, character_id=None,
        voice_name="V", output_duration=1.0, output_path="")


class TestHistoryFilters(unittest.TestCase):
    def setUp(self):
        self.dialog = HistoryViewDialog([
            entry(1, "Book", "01 Intro"), entry(2, "Book", "02 One"),
            entry(3, "FUZES", "Test"), entry(4, "FUZES", "02 One"),
            entry(5, None, "Loose")])
        self.addCleanup(self.dialog.deleteLater)
        self.projects = self.dialog._project_filter
        self.scenes = self.dialog._scene_filter

    def names(self, combo):
        return [combo.itemText(i) for i in range(combo.count())]

    def choose(self, combo, name):
        combo.setCurrentIndex(combo.findText(name))

    def rows(self):
        return sorted(e.id for e in self.dialog._filtered)

    def test_scenes_follow_the_project(self):
        self.assertEqual(self.names(self.scenes),
                         ["(all)", "01 Intro", "02 One", "Loose", "Test"])
        self.choose(self.projects, "FUZES")
        self.assertEqual(self.names(self.scenes), ["(all)", "02 One", "Test"])
        self.assertEqual(self.rows(), ["3", "4"])
        self.choose(self.projects, "(all)")
        self.assertEqual(len(self.names(self.scenes)), 5)

    def test_a_scene_of_the_other_project_is_dropped(self):
        self.choose(self.projects, "Book")
        self.choose(self.scenes, "01 Intro")
        self.assertEqual(self.rows(), ["1"])
        self.choose(self.projects, "FUZES")
        self.assertEqual(self.scenes.currentText(), "(all)")
        self.assertEqual(self.rows(), ["3", "4"])

    def test_a_scene_both_have_stays_chosen(self):
        self.choose(self.scenes, "02 One")
        self.choose(self.projects, "FUZES")
        self.assertEqual(self.scenes.currentText(), "02 One")
        self.assertEqual(self.rows(), ["4"])

    def test_deleting_does_not_repeat_the_lists(self):
        self.choose(self.projects, "FUZES")
        self.choose(self.scenes, "Test")
        self.dialog._table.selectRow(0)
        with mock.patch.object(
                QMessageBox, "question",
                return_value=QMessageBox.StandardButton.Yes):
            self.dialog._on_delete()
        self.assertEqual(self.names(self.projects), ["(all)", "Book", "FUZES"])
        self.assertEqual(self.names(self.scenes), ["(all)", "02 One"])
        self.assertEqual(self.rows(), ["4"])


if __name__ == "__main__":
    unittest.main()
