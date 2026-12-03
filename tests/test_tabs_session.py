"""Tests for tabs, recent files, reopening the last files and locating moved files.

Requirements (Dec 2026):
  * Several trees open in ONE window, one tab per tree (like PyCharm); opening a
    file - also by double-click / a second start of Nodeon - adds a tab there.
  * "Recent" button next to "Open" with the last opened files.
  * At the next start the files that were open are opened again.
  * A file that was moved or renamed outside Nodeon: a message with
    "Locate file…" opens the file dialog to pick its new place.

Run from the project root:  python -m pytest tests
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_PY = os.path.join(PROJECT_ROOT, "main", "main.py")

try:
    from PySide6.QtCore import QSettings, Qt, QMimeData, QUrl, QPointF
    from PySide6.QtGui import QDropEvent, QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:                                     # pragma: no cover
    QApplication = None

if QApplication is not None:
    import importlib.util
    _spec = importlib.util.spec_from_file_location("nodeon_app_tabs", MAIN_PY)
    app_module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(app_module)


def tree(name):
    return f"{name}/\n│\n├── src/                              ➡️ code\n│   └── main.py\n└── README.md\n"


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class _ShellTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls._orig = {
            "QSettings": app_module.QSettings,
            "exec": app_module.QMessageBox.exec,
            "question": app_module.QMessageBox.question,
            "critical": app_module.QMessageBox.critical,
            "open_one": app_module.QFileDialog.getOpenFileName,
            "open_many": app_module.QFileDialog.getOpenFileNames,
        }
        cls._orig_env = os.environ.get(app_module.DEFAULT_COLOURS_ENV)
        cls._orig_save_name = app_module.QFileDialog.getSaveFileName

    @classmethod
    def tearDownClass(cls):
        app_module.QSettings = cls._orig["QSettings"]
        app_module.QMessageBox.exec = cls._orig["exec"]
        app_module.QMessageBox.question = cls._orig["question"]
        app_module.QMessageBox.critical = cls._orig["critical"]
        app_module.QFileDialog.getOpenFileName = cls._orig["open_one"]
        app_module.QFileDialog.getOpenFileNames = cls._orig["open_many"]
        if cls._orig_env is None:
            os.environ.pop(app_module.DEFAULT_COLOURS_ENV, None)
        else:
            os.environ[app_module.DEFAULT_COLOURS_ENV] = cls._orig_env

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nodeon-tabs-")
        ini = os.path.join(self.dir, "settings.ini")
        app_module.QSettings = lambda *a: QSettings(ini, QSettings.Format.IniFormat)
        os.environ[app_module.DEFAULT_COLOURS_ENV] = os.path.join(self.dir, "colours.json")
        self.questions = []      # answers for "Save changes?" (FIFO)
        self.boxes = []          # texts of message boxes that were shown
        self.box_answers = []    # button texts to click in custom message boxes (FIFO)
        self.criticals = []
        test = self

        def question(parent, title, text, *a, **k):
            test.boxes.append(text)
            answer = test.questions.pop(0)
            return getattr(app_module.QMessageBox.StandardButton, answer)

        def box_exec(box):
            test.boxes.append(box.text() + " | " + box.informativeText())
            want = test.box_answers.pop(0) if test.box_answers else None
            if want and want.endswith("+check"):           # tick "Don't ask again"
                want = want[:-len("+check")]
                box.checkBox().setChecked(True)
            test.last_buttons = [b.text() for b in box.buttons()]
            test.last_check = box.checkBox().text() if box.checkBox() else None
            for b in box.buttons():
                if want is not None and b.text() == want:
                    b.click()
                    break
            return 0

        def critical(parent, title, text, *a, **k):
            test.criticals.append(text)
            return app_module.QMessageBox.StandardButton.Ok

        app_module.QMessageBox.question = staticmethod(question)
        app_module.QMessageBox.exec = box_exec
        app_module.QMessageBox.critical = staticmethod(critical)
        self.windows = []

    def tearDown(self):
        for w in self.windows:
            try:
                for p in w.pages():
                    p.editor.document().setModified(False)
                w.close()
                w.deleteLater()
            except RuntimeError:
                pass
        QTest.qWait(5)

    # helpers ---------------------------------------------------------------
    def make(self, name, text=None):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text if text is not None else tree(name.split(".")[0]))
        return path

    def shell(self, restore=True, extra=None):
        w = app_module.TabbedWindow()
        self.windows.append(w)
        w.show()
        w.activateWindow()
        QTest.qWait(10)
        if restore:
            w.restore_session(extra)
        return w

    def names(self, w):
        return [w.tabbar.tabText(i) for i in range(w.tabbar.count())]

    def key(self, w, key, mods=None):
        w.activateWindow()
        ed = w.current().editor
        ed.setFocus()
        QTest.keyClick(ed, key, mods if mods is not None else Qt.KeyboardModifier.NoModifier)
        QTest.qWait(5)

    def restart(self, w):
        w.close()
        self.assertFalse(w.isVisible())
        return self.shell()


# --------------------------------------------------------------------------- #
class TabTests(_ShellTest):
    def test_start_without_files_shows_one_untitled_tab(self):
        w = self.shell()
        self.assertEqual(self.names(w), ["Untitled"])
        self.assertEqual(w.windowTitle(), "Untitled[*] — Nodeon")
        self.assertIs(w.tabbar.parent().parent(), w.current())   # tabs sit above the tree

    def test_every_file_gets_its_own_tab_in_the_same_window(self):
        a, b, c = self.make("a.txt"), self.make("b.txt"), self.make("c.txt")
        w = self.shell()
        w.open_paths([a])
        self.assertEqual(self.names(w), ["a.txt"])               # Untitled tab reused
        w.open_paths([b, c])
        self.assertEqual(self.names(w), ["a.txt", "b.txt", "c.txt"])
        self.assertEqual(w.current().path, c)
        self.assertEqual(w.windowTitle(), "c.txt[*] — Nodeon")
        self.assertEqual(w.tabbar.tabToolTip(0), a)
        self.assertEqual(len(QApplication.topLevelWidgets()
                             and [x for x in QApplication.topLevelWidgets()
                                  if isinstance(x, app_module.TabbedWindow) and x.isVisible()]), 1)

    def test_opening_an_open_file_again_shows_its_tab(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a, b])
        w.open_paths([os.path.join(self.dir, ".", "a.txt")])
        self.assertEqual(self.names(w), ["a.txt", "b.txt"])
        self.assertEqual(w.current().path, a)

    def test_open_dialog_can_open_several_files(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        app_module.QFileDialog.getOpenFileNames = staticmethod(lambda *x, **k: ([a, b], ""))
        self.key(w, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.names(w), ["a.txt", "b.txt"])

    def test_new_and_drop_open_new_tabs(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a])
        self.key(w, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.names(w), ["a.txt", "Untitled"])
        w.current().editor.openFileRequested.emit(b)            # file dropped on the text
        self.assertEqual(self.names(w), ["a.txt", "b.txt"])     # the new Untitled was reused
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(self.make("c.txt"))])
        ev = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime,
                        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        w.dropEvent(ev)                                          # dropped on the window
        self.assertEqual(self.names(w), ["a.txt", "b.txt", "c.txt"])

    def test_tabs_are_independent(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        w.activate(pa)
        cur = pa.editor.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        pa.editor.setTextCursor(cur)
        QTest.keyClicks(pa.editor, "XYZ")
        self.assertIn("XYZ", pa.editor.toPlainText())
        self.assertNotIn("XYZ", pb.editor.toPlainText())
        self.assertEqual(self.names(w), ["● a.txt", "b.txt"])    # modified marker
        self.key(w, Qt.Key.Key_1, Qt.KeyboardModifier.AltModifier)   # collapse all in a
        self.assertTrue(pa.editor.collapsed_headers())
        self.assertFalse(pb.editor.collapsed_headers())
        w.activate(pb)
        self.key(w, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)   # undo only in b
        self.assertIn("XYZ", pa.editor.toPlainText())

    def test_keyboard_switches_tabs(self):
        paths = [self.make(f"{n}.txt") for n in "abc"]
        w = self.shell()
        w.open_paths(paths)
        w.activate(w.page(0))
        self.key(w, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(w.current().path, paths[1])
        self.key(w, Qt.Key.Key_PageDown, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(w.current().path, paths[2])
        self.key(w, Qt.Key.Key_PageDown, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(w.current().path, paths[0])             # wraps around
        self.key(w, Qt.Key.Key_PageUp, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(w.current().path, paths[2])
        self.key(w, Qt.Key.Key_Backtab,
                 Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(w.current().path, paths[1])

    def test_only_the_shown_tab_reacts_to_shortcuts(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        self.key(w, Qt.Key.Key_1, Qt.KeyboardModifier.AltModifier)    # b is shown
        self.assertTrue(pb.editor.collapsed_headers())
        self.assertFalse(pa.editor.collapsed_headers())

    def test_moving_tabs_keeps_tab_and_tree_together(self):
        paths = [self.make(f"{n}.txt") for n in "abc"]
        w = self.shell()
        w.open_paths(paths)
        w.tabbar.moveTab(0, 2)
        self.assertEqual(self.names(w), ["b.txt", "c.txt", "a.txt"])
        self.assertEqual([p.path for p in w.pages()], [paths[1], paths[2], paths[0]])
        w.tabbar.setCurrentIndex(2)
        self.assertEqual(w.current().path, paths[0])
        self.assertEqual(w.settings.value("session/files"), [paths[1], paths[2], paths[0]])

    def test_close_tab_asks_to_save_and_last_tab_becomes_untitled(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        QTest.keyClicks(pb.editor, "changed")
        self.questions = ["Cancel"]
        self.key(w, Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.names(w), ["a.txt", "● b.txt"])    # Cancel keeps it
        self.questions = ["Discard"]
        self.key(w, Qt.Key.Key_F4, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.names(w), ["a.txt"])
        with open(b, encoding="utf-8") as f:
            self.assertNotIn("changed", f.read())                # discarded
        w.close_page(w.current())
        self.assertEqual(self.names(w), ["Untitled"])            # never an empty window
        self.assertTrue(w.tabbar.isVisible())

    def test_close_tab_with_save(self):
        a = self.make("a.txt")
        w = self.shell()
        (pa,) = w.open_paths([a])
        cur = pa.editor.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        pa.editor.setTextCursor(cur)
        QTest.keyClicks(pa.editor, "Z")
        self.questions = ["Save"]
        self.assertTrue(w.close_page(pa))
        with open(a, encoding="utf-8") as f:
            self.assertIn("README.mdZ", f.read())

    def test_tab_context_menu_close_others(self):
        paths = [self.make(f"{n}.txt") for n in "abc"]
        w = self.shell()
        pages = w.open_paths(paths)
        w.close_others(pages[1])
        self.assertEqual(self.names(w), ["b.txt"])
        w.close_others(None)                                     # close all
        self.assertEqual(self.names(w), ["Untitled"])

    def test_view_settings_are_shared_by_all_tabs(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        pb.a_dark.trigger()
        dark = pb.a_dark.isChecked()
        self.assertEqual(pa.a_dark.isChecked(), dark)
        self.assertEqual(pa.editor.theme.dark, dark)
        pb.a_legend.trigger()
        self.assertEqual(pa.legend.isVisibleTo(pa), pb.legend.isVisibleTo(pb))
        self.assertEqual(pa.a_legend.isChecked(), pb.a_legend.isChecked())
        self.key(w, Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(pa.editor.font_size(), pb.editor.font_size())

    def test_failed_open_does_not_leave_a_tab(self):
        a = self.make("a.txt")
        binary = os.path.join(self.dir, "bin.txt")
        with open(binary, "wb") as f:
            f.write(b"\x00\x01\x02 not text")
        w = self.shell()
        w.open_paths([a, binary])
        self.assertEqual(self.names(w), ["a.txt"])
        self.assertTrue(any("does not look like a text file" in t for t in self.criticals))

    def test_save_as_renames_the_tab(self):
        a = self.make("a.txt")
        w = self.shell()
        (pa,) = w.open_paths([a])
        new = os.path.join(self.dir, "renamed.txt")
        app_module.QFileDialog.getSaveFileName = staticmethod(lambda *x, **k: (new, ""))
        try:
            self.assertTrue(pa.save_as())
        finally:
            app_module.QFileDialog.getSaveFileName = self._orig_save_name
        self.assertEqual(self.names(w), ["renamed.txt"])
        self.assertEqual(w.windowTitle(), "renamed.txt[*] — Nodeon")


class TabStressTests(_ShellTest):
    """Random tab operations; after every step tabs, pages, title and the saved
    session must agree."""

    def check(self, w, where):
        n = w.tabbar.count()
        self.assertEqual(n, w.stack.count(), where)
        self.assertGreaterEqual(n, 1, where)
        self.assertIs(w.stack.currentWidget(), w.page(w.tabbar.currentIndex()), where)
        self.assertTrue(w.current().isAncestorOf(w.tabbar), where)
        self.assertTrue(w.tabbar.isVisible(), where)
        for i, page in enumerate(w.pages()):
            name = os.path.basename(page.path) if page.path else "Untitled"
            mod = page.editor.document().isModified()
            self.assertEqual(w.tabbar.tabText(i), ("● " if mod else "") + name, where)
        paths = [p.path for p in w.pages() if p.path]
        self.assertEqual(len(paths), len(set(paths)), where)       # no file twice
        saved = w.settings.value("session/files", [])
        saved = [saved] if isinstance(saved, str) else list(saved or [])
        self.assertEqual(saved, paths, where)
        name = os.path.basename(w.current().path) if w.current().path else "Untitled"
        self.assertEqual(w.windowTitle(), f"{name}[*] — Nodeon", where)

    def test_random_tab_operations(self):
        import random
        files = [self.make(f"f{i}.txt") for i in range(6)]
        rnd = random.Random(3)
        w = self.shell()
        log = []
        for step in range(250):
            op = rnd.choice(["open", "open", "open_many", "close", "switch", "move", "new",
                             "type", "key_next", "key_prev", "undo_all", "ctrl_q"])
            if op == "open":
                w.open_paths([rnd.choice(files)])
            elif op == "open_many":
                w.open_paths(rnd.sample(files, 3))
            elif op == "close":
                page = w.page(rnd.randrange(w.tabbar.count()))
                page.editor.document().setModified(False)
                w.close_page(page)
            elif op == "switch":
                w.tabbar.setCurrentIndex(rnd.randrange(w.tabbar.count()))
            elif op == "move" and w.tabbar.count() > 1:
                w.tabbar.moveTab(rnd.randrange(w.tabbar.count()), rnd.randrange(w.tabbar.count()))
            elif op == "new":
                w.new_tab()
            elif op == "type":
                QTest.keyClicks(w.current().editor, "x")
            elif op == "key_next":
                self.key(w, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
            elif op == "key_prev":
                self.key(w, Qt.Key.Key_PageUp, Qt.KeyboardModifier.ControlModifier)
            elif op == "undo_all":
                w.current().editor.document().setModified(False)
            elif op == "ctrl_q":
                self.key(w, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
            log.append(f"{step}: {op}")
            self.check(w, "\n".join(log[-6:]))


# --------------------------------------------------------------------------- #
class RecentTests(_ShellTest):
    def test_recent_button_next_to_open_lists_last_files(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a, b])
        page = w.current()
        labels = [x._label for x in page.findChildren(app_module.ActionButton)]
        self.assertEqual(labels[:3], ["Open", "Recent", "Save"])
        menu = page.recent_button_menu
        menu.aboutToShow.emit()
        paths = [x.data() for x in menu.actions() if isinstance(x.data(), str)]
        self.assertEqual(paths, [b, a])
        self.assertIn("Clear list", [x.text() for x in menu.actions()])

    def test_recent_entry_opens_in_a_new_tab(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a, b])
        w.close_page(w.find_page(a))
        self.assertEqual(self.names(w), ["b.txt"])
        menu = w.current().recent_button_menu
        menu.aboutToShow.emit()
        next(x for x in menu.actions() if x.data() == a).trigger()
        self.assertEqual(self.names(w), ["b.txt", "a.txt"])

    def test_clear_recent_list(self):
        a = self.make("a.txt")
        w = self.shell()
        w.open_paths([a])
        w.current().a_clear_recent.trigger()
        self.assertEqual(w.current().recent_paths_in_menu(), [])

    def test_missing_recent_file_is_marked_and_can_be_located(self):
        a = self.make("a.txt")
        w = self.shell()
        w.open_paths([a])
        w.close_page(w.current())
        moved = os.path.join(self.dir, "moved", "a-renamed.txt")
        os.makedirs(os.path.dirname(moved))
        os.rename(a, moved)
        page = w.current()
        page.recent_menu.aboutToShow.emit()
        entry = next(x for x in page.recent_menu.actions() if x.data() == a)
        self.assertIn("(not found)", entry.text())
        self.box_answers = ["Locate file…"]
        app_module.QFileDialog.getOpenFileName = staticmethod(lambda *x, **k: (moved, ""))
        entry.trigger()
        self.assertEqual(self.names(w), ["a-renamed.txt"])
        self.assertIn("was not found", self.boxes[-1])
        w.current().recent_menu.aboutToShow.emit()
        recent = w.current().recent_paths_in_menu()
        self.assertEqual(recent[0], moved)                       # replaced in the list
        self.assertNotIn(a, recent)


# --------------------------------------------------------------------------- #
class SessionTests(_ShellTest):
    def test_open_files_are_opened_again_at_the_next_start(self):
        paths = [self.make(f"{n}.txt") for n in "abc"]
        w = self.shell()
        pages = w.open_paths(paths)
        w.activate(pages[1])
        cur = QTextCursor(pages[1].editor.document().findBlockByNumber(3))
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        pages[1].editor.setTextCursor(cur)
        w.new_tab()                                              # Untitled: not remembered
        w.activate(pages[1])
        w2 = self.restart(w)
        self.assertEqual(self.names(w2), ["a.txt", "b.txt", "c.txt"])
        self.assertEqual(w2.current().path, paths[1])
        self.assertEqual(w2.current().editor.textCursor().blockNumber(), 3)

    def test_session_is_saved_right_away_not_only_at_exit(self):
        paths = [self.make(f"{n}.txt") for n in "ab"]
        w = self.shell()
        w.open_paths(paths)
        fresh = app_module.QSettings("Nodeon", "Nodeon")
        self.assertEqual(fresh.value("session/files"), paths)

    def test_command_line_file_opens_in_addition_to_the_session(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a])
        w.close()
        w2 = self.shell(extra=[b])
        self.assertEqual(self.names(w2), ["a.txt", "b.txt"])
        self.assertEqual(w2.current().path, b)

    def test_unsaved_changes_are_asked_for_when_closing(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        QTest.keyClicks(pa.editor, "Q")
        self.box_answers = ["Cancel"]
        w.close()
        self.assertTrue(w.isVisible())                           # Cancel keeps Nodeon open
        self.box_answers = ["Don't save"]
        w.close()
        self.assertFalse(w.isVisible())
        w2 = self.shell()
        self.assertEqual(self.names(w2), ["a.txt", "b.txt"])     # both open again

    def test_missing_file_locate(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        with open(app_module.MainWindow.marks_path(a), "w", encoding="utf-8") as f:
            f.write('{"version": 1}')
        w = self.shell()
        w.open_paths([a, b])
        w.close()
        new = os.path.join(self.dir, "elsewhere", "a2.txt")
        os.makedirs(os.path.dirname(new))
        os.rename(a, new)
        self.box_answers = ["Locate file…"]
        seen = {}

        def pick(parent, title, start, filt):
            seen["start"] = start
            return new, ""
        app_module.QFileDialog.getOpenFileName = staticmethod(pick)
        w2 = self.shell()
        self.assertIn("“a.txt” was not found", self.boxes[0])
        self.assertIn(a, self.boxes[0])
        self.assertEqual(seen["start"], a)                      # starts where it was
        self.assertEqual(self.names(w2), ["a2.txt", "b.txt"])
        self.assertTrue(os.path.isfile(app_module.MainWindow.marks_path(new)))  # marks kept
        w2.current().recent_menu.aboutToShow.emit()
        recent = w2.current().recent_paths_in_menu()
        self.assertIn(new, recent)
        self.assertNotIn(a, recent)
        self.assertEqual(w2.settings.value("session/files"), [new, b])

    def test_missing_file_skip_asks_again_next_time(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a, b])
        w.close()
        os.remove(a)
        self.box_answers = ["Skip"]
        w2 = self.shell()
        self.assertEqual(self.names(w2), ["b.txt"])
        w2.close()
        self.box_answers = ["Skip"]
        self.boxes.clear()
        w3 = self.shell()
        self.assertEqual(len(self.boxes), 1)                     # asked again
        self.assertIn("a.txt", self.boxes[0])
        self.assertEqual(self.names(w3), ["b.txt"])

    def test_missing_file_remove_from_list(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        w.open_paths([a, b])
        w.close()
        os.remove(a)
        self.box_answers = ["Remove from list"]
        w2 = self.shell()
        self.assertEqual(self.names(w2), ["b.txt"])
        self.assertNotIn(a, w2.current().recent_paths_in_menu())
        w2.close()
        self.boxes.clear()
        self.shell()
        self.assertEqual(self.boxes, [])                         # not asked again

    def test_locate_cancelled_counts_as_skip(self):
        a = self.make("a.txt")
        w = self.shell()
        w.open_paths([a])
        w.close()
        os.remove(a)
        self.box_answers = ["Locate file…"]
        app_module.QFileDialog.getOpenFileName = staticmethod(lambda *x, **k: ("", ""))
        w2 = self.shell()
        self.assertEqual(self.names(w2), ["Untitled"])
        self.assertEqual(w2.settings.value("session/files"), [a])

    def test_damaged_session_values_do_not_break_the_start(self):
        a = self.make("a.txt")
        s = app_module.QSettings("Nodeon", "Nodeon")
        s.setValue("session/files", a)                           # a single string
        s.setValue("session/cursors", "garbage")
        s.setValue("session/current", "x")
        s.sync()
        w = self.shell()
        self.assertEqual(self.names(w), ["a.txt"])


# --------------------------------------------------------------------------- #
class CloseQuestionTests(_ShellTest):
    """Closing Nodeon with unsaved trees: one question for all of them, with
    'Don't ask again' = always save all when closing."""

    def edit(self, page, text="EDIT"):
        cur = page.editor.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        page.editor.setTextCursor(cur)
        QTest.keyClicks(page.editor, text)

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_nothing_changed_no_question(self):
        a = self.make("a.txt")
        w = self.shell()
        w.open_paths([a])
        w.close()
        self.assertFalse(w.isVisible())
        self.assertEqual(self.boxes, [])

    def test_one_question_lists_all_unsaved_trees(self):
        a, b, c = self.make("a.txt"), self.make("b.txt"), self.make("c.txt")
        w = self.shell()
        pa, pb, pc = w.open_paths([a, b, c])
        self.edit(pa)
        self.edit(pc)
        self.box_answers = ["Cancel"]
        w.close()
        self.assertEqual(len(self.boxes), 1)                     # ONE question
        self.assertIn("these 2 trees", self.boxes[0])
        self.assertIn("• a.txt", self.boxes[0])
        self.assertIn("• c.txt", self.boxes[0])
        self.assertNotIn("b.txt", self.boxes[0])
        self.assertEqual([t for t in self.last_buttons if t in ("Save all", "Don't save")],
                         ["Save all", "Don't save"])
        self.assertIn("Don't ask again", self.last_check)
        self.assertTrue(w.isVisible())                           # Cancel: stays open
        self.assertTrue(pa.editor.document().isModified())
        self.assertNotIn("EDIT", self.read(a))

    def test_save_all_saves_every_tree(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        self.edit(pa, "AAA")
        self.edit(pb, "BBB")
        self.box_answers = ["Save all"]
        w.close()
        self.assertFalse(w.isVisible())
        self.assertIn("AAA", self.read(a))
        self.assertIn("BBB", self.read(b))
        self.assertFalse(w.settings.value("save_all_on_close", False, type=bool))

    def test_dont_save_closes_without_saving(self):
        a = self.make("a.txt")
        w = self.shell()
        (pa,) = w.open_paths([a])
        self.edit(pa)
        self.box_answers = ["Don't save+check"]                  # checkbox ignored here
        w.close()
        self.assertFalse(w.isVisible())
        self.assertIn("Save the changes to “a.txt”", self.boxes[0])
        self.assertNotIn("EDIT", self.read(a))
        self.assertFalse(w.settings.value("save_all_on_close", False, type=bool))

    def test_dont_ask_again_saves_automatically_next_time(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        pa, pb = w.open_paths([a, b])
        self.edit(pa, "FIRST")
        self.box_answers = ["Save+check"]
        w.close()
        self.assertIn("FIRST", self.read(a))
        self.assertTrue(w.settings.value("save_all_on_close", False, type=bool))
        w2 = self.shell()                                        # next start
        self.boxes.clear()
        self.edit(w2.find_page(a), "SECOND")
        self.edit(w2.find_page(b), "THIRD")
        w2.close()
        self.assertFalse(w2.isVisible())
        self.assertEqual(self.boxes, [])                         # not asked any more
        self.assertIn("SECOND", self.read(a))
        self.assertIn("THIRD", self.read(b))

    def test_settings_can_switch_automatic_saving_off_again(self):
        a = self.make("a.txt")
        w = self.shell()
        (pa,) = w.open_paths([a])
        w.settings.setValue("save_all_on_close", True)
        seen = {}
        orig = app_module.SettingsDialog.exec

        def fake_exec(dlg):
            seen["shown"] = dlg.save_on_close.isVisibleTo(dlg)
            seen["checked"] = dlg.save_on_close.isChecked()
            dlg.save_on_close.setChecked(False)
            return int(app_module.QDialog.DialogCode.Accepted)
        app_module.SettingsDialog.exec = fake_exec
        try:
            pa.open_settings()
        finally:
            app_module.SettingsDialog.exec = orig
        self.assertTrue(seen["shown"])
        self.assertTrue(seen["checked"])
        self.assertFalse(w.settings.value("save_all_on_close", True, type=bool))
        self.edit(pa)
        self.box_answers = ["Cancel"]
        w.close()
        self.assertEqual(len(self.boxes), 1)                     # asked again
        self.assertTrue(w.isVisible())

    def test_untitled_tree_save_as_cancelled_keeps_nodeon_open(self):
        a = self.make("a.txt")
        w = self.shell()
        (pa,) = w.open_paths([a])
        untitled = w.new_tab()
        self.edit(untitled)
        self.edit(pa, "SAVED")
        self.box_answers = ["Save all"]
        app_module.QFileDialog.getSaveFileName = staticmethod(lambda *x, **k: ("", ""))
        try:
            w.close()
        finally:
            app_module.QFileDialog.getSaveFileName = self._orig_save_name
        self.assertTrue(w.isVisible())                           # not everything was saved
        self.assertIs(w.current(), untitled)                     # shows the tree to save

    def test_untitled_tree_save_as(self):
        w = self.shell()
        page = w.current()
        self.edit(page, "NEW")
        target = os.path.join(self.dir, "new-tree.txt")
        self.box_answers = ["Save"]
        app_module.QFileDialog.getSaveFileName = staticmethod(lambda *x, **k: (target, ""))
        try:
            w.close()
        finally:
            app_module.QFileDialog.getSaveFileName = self._orig_save_name
        self.assertFalse(w.isVisible())
        self.assertIn("NEW", self.read(target))
        w2 = self.shell()
        self.assertEqual(self.names(w2), ["new-tree.txt"])       # remembered for next start


class TitleBarTests(_ShellTest):
    """Windows draws the title bar; Nodeon asks for a dark one with the dark theme
    before the window is shown (checked here with a stand-in for the Windows call)."""

    def setUp(self):
        super().setUp()
        self.calls = []
        self._orig_supported = app_module.title_bar_supported
        self._orig_dwm = app_module._dwm_set_dark
        app_module.title_bar_supported = lambda: True
        app_module._dwm_set_dark = lambda hwnd, dark: self.calls.append((hwnd, dark)) or True

    def tearDown(self):
        app_module.title_bar_supported = self._orig_supported
        app_module._dwm_set_dark = self._orig_dwm
        super().tearDown()

    def test_title_bar_follows_the_theme_from_the_start(self):
        s = app_module.QSettings("Nodeon", "Nodeon")
        s.setValue("dark", True)
        s.sync()
        w = self.shell()
        hwnd = int(w.winId())
        self.assertIn((hwnd, True), self.calls)                  # dark right at the start
        page = w.current()
        self.assertFalse(page.testAttribute(Qt.WidgetAttribute.WA_NativeWindow))  # tabs untouched
        self.calls.clear()
        page.a_dark.trigger()                                    # light theme
        self.assertIn((hwnd, False), self.calls)
        self.calls.clear()
        page.a_dark.trigger()                                    # dark again
        self.assertIn((hwnd, True), self.calls)

    def test_dialogs_get_the_dark_title_bar_too(self):
        s = app_module.QSettings("Nodeon", "Nodeon")
        s.setValue("dark", True)
        s.sync()
        w = self.shell()
        self.calls.clear()
        dlg = app_module.SettingsDialog(w, app_module.tm.FormatOptions(), True, False)
        dlg.show()
        QTest.qWait(10)
        self.assertIn((int(dlg.winId()), True), self.calls)
        dlg.close()

    def test_problem_with_the_windows_call_never_stops_nodeon(self):
        def broken(hwnd, dark):
            raise OSError("no dwmapi")
        app_module._dwm_set_dark = broken
        w = self.shell()
        w.current().a_dark.trigger()
        self.assertTrue(w.isVisible())


# --------------------------------------------------------------------------- #
class SingleInstanceTests(_ShellTest):
    def test_second_start_sends_files_to_the_running_window(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        w = self.shell()
        name = f"nodeon-test-{os.getpid()}-{time.monotonic_ns()}"
        server = app_module.InstanceServer(w.receive_paths, name=name)
        try:
            self.assertTrue(server.listening)
            self.assertTrue(app_module.send_to_running_instance([a, b], name=name))
            for _ in range(100):
                QTest.qWait(10)
                if w.tabbar.count() == 2:
                    break
            self.assertEqual(self.names(w), ["a.txt", "b.txt"])
            self.assertTrue(app_module.send_to_running_instance([], name=name))  # just show
            QTest.qWait(50)
            self.assertEqual(self.names(w), ["a.txt", "b.txt"])
        finally:
            server.close()
        self.assertFalse(app_module.send_to_running_instance([a], name=name, timeout_ms=200))

    def test_garbage_message_is_ignored(self):
        w = self.shell()
        name = f"nodeon-test-g-{os.getpid()}-{time.monotonic_ns()}"
        server = app_module.InstanceServer(w.receive_paths, name=name)
        try:
            from PySide6.QtNetwork import QLocalSocket
            sock = QLocalSocket()
            sock.connectToServer(name)
            self.assertTrue(sock.waitForConnected(500))
            sock.write(b"\xff not json")
            sock.flush()
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            QTest.qWait(50)
            self.assertEqual(self.names(w), ["Untitled"])
        finally:
            server.close()


@unittest.skipUnless(sys.platform.startswith("linux") and QApplication is not None,
                     "starts real processes (Linux, off-screen)")
class SingleInstanceProcessTests(unittest.TestCase):
    """End to end: two real starts of main.py - the second one ends right away and
    its file appears as a tab in the first one."""

    def test_second_process_hands_over_its_file(self):
        home = tempfile.mkdtemp(prefix="nodeon-home-")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HOME=home,
                   XDG_CONFIG_HOME=os.path.join(home, "config"),
                   NODEON_COLORS_FILE=os.path.join(home, "colours.json"))
        env.pop(app_module.SINGLE_INSTANCE_ENV, None)
        a, b = os.path.join(home, "a.txt"), os.path.join(home, "b.txt")
        for p in (a, b):
            with open(p, "w", encoding="utf-8") as f:
                f.write(tree("x"))
        first = subprocess.Popen([sys.executable, MAIN_PY, a], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        conf = os.path.join(home, "config", "Nodeon", "Nodeon.conf")
        try:
            deadline = time.time() + 15
            while time.time() < deadline and not (os.path.isfile(conf) and "a.txt" in open(conf).read()):
                time.sleep(0.1)
            self.assertIsNone(first.poll(), "the first Nodeon stopped")
            second = subprocess.run([sys.executable, MAIN_PY, b], env=env, timeout=20,
                                    capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            deadline = time.time() + 10
            files = ""
            while time.time() < deadline:
                files = open(conf).read() if os.path.isfile(conf) else ""
                if "b.txt" in files:
                    break
                time.sleep(0.1)
            self.assertIn("a.txt", files)
            self.assertIn("b.txt", files)                        # opened in the first one
            self.assertIsNone(first.poll())
        finally:
            first.kill()
            out, _ = first.communicate()
        self.assertNotIn("Traceback", out)


if __name__ == "__main__":
    unittest.main()
