"""Regression tests: every command changes exactly the line it is meant to change.

Reported problem (Nov 2026): after some key combinations
  * a new empty line lost its vertical lines ("│"), and
  * commands acted on the wrong line (cursor on line 3, Ctrl+Q deleted line 2).

Root causes found by the stress test at the end of this file:
  1. Empty lines between explanation lines (e.g. after Enter at the end of an
     explanation) were not kept in the tree model, so the next command that
     re-draws the tree silently dropped them and every following line moved up.
  2. An explanation that starts on the line below a name without explanation was
     pulled up into the name line (one line less).
  3. Ctrl+Q on a branch row also removed the empty line above it.
  4. Enter on an empty line / at the end of an explanation started the new line
     without the vertical lines.
  5. Ctrl+Q / Alt+Enter on an empty line inside an explanation used the empty
     line above the branch instead of the one under the cursor.

Run from the project root:  python -m pytest tests
"""
import os
import random
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PROJECT_ROOT, "main"))

import treemodel as tm  # noqa: E402

try:
    from PySide6.QtCore import QPoint, QSettings, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
except ImportError:                                     # pragma: no cover
    QApplication = None

if QApplication is not None:
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        "nodeon_app_integrity", os.path.join(PROJECT_ROOT, "main", "main.py"))
    app_module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(app_module)

MK = "➡️"
EXAMPLE = os.path.join(PROJECT_ROOT, "data", "example_project_tree.txt")

TREE = ("root/\n"
        "│\n"
        "├── a/                              ➡️ first\n"
        "│   │                               ➡️ second\n"
        "│   │                               ➡️ third\n"
        "│   ├── a1\n"
        "│   │\n"
        "│   └── a2\n"
        "│\n"
        "├── b                               ➡️ one\n"
        "│                                   ➡️ two\n"
        "│\n"
        "└── c")


def canon(text):
    return tm.render(tm.parse(text)[0], preserve_columns=True)[0]


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
class ModelLineCountTests(unittest.TestCase):
    """Re-drawing the tree must never add or remove lines."""

    def test_random_empty_lines_are_all_kept(self):
        base = TREE.split("\n")
        rnd = random.Random(7)
        for _ in range(800):
            lines = list(base)
            for _ in range(rnd.randint(1, 4)):
                lines.insert(rnd.randint(1, len(lines)),
                             rnd.choice(["", "│", "│   │", "    ", "│       │"]))
            text = "\n".join(lines)
            out = canon(text)
            self.assertEqual(len(out.split("\n")), len(lines), text)
            self.assertEqual(canon(out), out)                  # stable

    def test_empty_line_between_explanation_lines_is_kept(self):
        text = TREE.replace("➡️ second\n", "➡️ second\n│   │\n")
        self.assertEqual(canon(text), text)

    def test_explanation_starting_below_the_name_stays_there(self):
        text = "root/\n├── a\n│                                       ➡️ below\n└── b"
        self.assertEqual(canon(text), text)

    def test_delete_branch_row_keeps_the_empty_line_above(self):
        for name in ("c", "a2", "b"):
            doc, lm = tm.parse(TREE)
            line = next(i for i, n in enumerate(lm.nodes)
                        if n is not None and n.name == name and lm.kinds[i] == tm.KIND_NODE)
            node = lm.nodes[line]
            before = len(TREE.split("\n"))
            tm.delete_row(doc, tm.KIND_NODE, node)
            out = tm.render(doc, preserve_columns=True)[0].split("\n")
            removed = 1 + max(0, len(node.comment) - 1)
            self.assertEqual(len(out), before - removed, name)

    def test_delete_and_insert_empty_line_inside_explanation(self):
        text = TREE.replace("➡️ second\n", "➡️ second\n│   │\n")
        doc, lm = tm.parse(text)
        gap_line = text.split("\n").index("│   │", 4)
        self.assertIn(gap_line, lm.comment_gap_at)
        node, k = lm.nodes[gap_line], lm.comment_gap_at[gap_line]
        tm.insert_comment_gap(node, k)
        self.assertEqual(tm.render(doc, preserve_columns=True)[0],
                         text.replace("│   │\n", "│   │\n│   │\n", 1))
        tm.delete_row(doc, tm.KIND_GAP, node, comment_gap_index=k)
        tm.delete_row(doc, tm.KIND_GAP, node, comment_gap_index=k)
        self.assertEqual(tm.render(doc, preserve_columns=True)[0], TREE)

    def test_delete_explanation_line_keeps_empty_line_above_it(self):
        text = TREE.replace("➡️ second\n", "➡️ second\n│   │\n")
        doc, lm = tm.parse(text)
        line = text.split("\n").index("│   │                               ➡️ third")
        tm.delete_row(doc, tm.KIND_COMMENT, lm.nodes[line], comment_index=2)
        out = tm.render(doc, preserve_columns=True)[0].split("\n")
        self.assertEqual(len(out), len(text.split("\n")) - 1)
        self.assertNotIn("third", "\n".join(out))


# --------------------------------------------------------------------------- #
# Application
# --------------------------------------------------------------------------- #
@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class _AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = tempfile.mkdtemp(prefix="nodeon-integrity-")
        ini = os.path.join(cls.tmp, "settings.ini")
        cls._orig_settings = app_module.QSettings
        app_module.QSettings = lambda *a: QSettings(ini, QSettings.Format.IniFormat)
        cls._orig_env = os.environ.get(app_module.DEFAULT_COLOURS_ENV)
        os.environ[app_module.DEFAULT_COLOURS_ENV] = os.path.join(cls.tmp, "colours.json")
        cls._orig_exec = app_module.QMessageBox.exec
        cls.boxes = []

        def box_exec(box):
            cls.boxes.append(box.text() + " | " + box.informativeText())
            return 0
        app_module.QMessageBox.exec = box_exec

    @classmethod
    def tearDownClass(cls):
        app_module.QSettings = cls._orig_settings
        app_module.QMessageBox.exec = cls._orig_exec
        if cls._orig_env is None:
            os.environ.pop(app_module.DEFAULT_COLOURS_ENV, None)
        else:
            os.environ[app_module.DEFAULT_COLOURS_ENV] = cls._orig_env

    def open(self, text):
        path = os.path.join(self.tmp, f"t{time.monotonic_ns()}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        self.win = app_module.MainWindow(path)
        self.win.show()
        QTest.qWait(20)
        self.ed = self.win.editor
        self.ed.setFocus()
        return path

    def tearDown(self):
        if getattr(self, "win", None) is not None:
            self.ed.document().setModified(False)
            self.win.close()
            self.win.deleteLater()
            QTest.qWait(5)

    def lines(self):
        return self.ed.toPlainText().split("\n")

    def cursor_to(self, line, col=None):
        b = self.ed.document().findBlockByNumber(line)
        cur = QTextCursor(b)
        if col is None:
            cur.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        else:
            cur.setPosition(b.position() + col)
        self.ed.setTextCursor(cur)

    def key(self, key, mods=Qt.KeyboardModifier.NoModifier if QApplication else None):
        QTest.keyClick(self.ed, key, mods)
        QTest.qWait(5)

    def assertConsistent(self):
        self.ed.ensure_parsed()
        self.assertEqual(self.ed.self_check(), [])


class ReportedProblemTests(_AppTest):
    def test_enter_after_explanation_then_delete_line_below(self):
        """The reported case: an empty line typed inside an explanation, then
        Ctrl+Q on a later line deleted the line above the cursor."""
        self.open(TREE)
        self.cursor_to(3)                               # end of "➡️ second"
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.lines()[4], "│   │")       # vertical lines kept
        before = self.lines()
        target = before.index("├── b                               ➡️ one")
        self.cursor_to(target - 2, 0)                   # "│   └── a2"
        self.key(Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        after = self.lines()
        self.assertEqual(len(after), len(before) - 1)
        self.assertNotIn("a2", self.ed.toPlainText())
        self.assertEqual(after[4], "│   │")              # the typed empty line is still there
        self.assertConsistent()

    def test_enter_on_empty_line_keeps_vertical_lines(self):
        self.open(TREE)
        self.cursor_to(6)                               # "│   │" between a1 and a2
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.lines()[6:8], ["│   │", "│   │"])
        self.assertEqual(self.ed.textCursor().blockNumber(), 7)
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)   # Alt+Enter
        self.assertEqual(self.lines()[6:9], ["│   │"] * 3)
        self.assertConsistent()

    def test_alt_enter_and_ctrl_q_on_empty_line_inside_explanation(self):
        text = TREE.replace("➡️ second\n", "➡️ second\n│   │\n")
        self.open(text)
        self.cursor_to(4)
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.lines(), text.replace("│   │\n", "│   │\n│   │\n", 1).split("\n"))
        self.assertEqual(self.ed.textCursor().blockNumber(), 5)
        self.key(Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        self.cursor_to(4)
        self.key(Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.ed.toPlainText(), TREE)
        self.assertConsistent()

    def test_ctrl_q_on_last_child_keeps_empty_line_above(self):
        self.open(TREE)
        self.cursor_to(7, 6)                            # "│   └── a2"
        self.key(Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.lines()[5:8], ["│   └── a1", "│", "│"])
        self.assertEqual(len(self.lines()), len(TREE.split("\n")) - 1)
        self.assertConsistent()

    def test_new_top_level_item_without_name_stays_consistent(self):
        self.open(TREE)
        self.cursor_to(len(self.lines()) - 1)
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.cursor_to(0)                               # root line
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(self.ed, "second-root")
        self.assertConsistent()
        self.assertIn("second-root", self.ed.toPlainText())


class StressTests(_AppTest):
    """Random key combinations; after every step the editor must agree with the
    text, the cursor must be drawn on the line it edits, Alt+Enter must add
    exactly one empty line below the cursor without cutting vertical lines and
    Ctrl+Q must delete exactly the line under the cursor."""

    KEYS = [("Return", "Alt"), ("Return", "Alt"), ("Q", "Ctrl"), ("Q", "Ctrl"),
            ("Z", "Ctrl"), ("Y", "Ctrl"), ("D", "Ctrl"), ("Return", "Ctrl"),
            ("Return", "Ctrl+Shift"), ("Return", ""), ("Backspace", ""), ("Tab", ""),
            ("Backtab", "Shift"), ("Up", "Alt+Shift"), ("Down", "Alt+Shift"),
            ("1", "Alt"), ("2", "Alt"), ("3", "Alt"), ("4", "Alt"), ("Period", "Ctrl"),
            ("Left", "Alt"), ("Right", "Alt"), ("L", "Ctrl+Alt"), ("Up", ""), ("Down", ""),
            ("Delete", "")]

    @staticmethod
    def _mods(text):
        m = Qt.KeyboardModifier.NoModifier
        for part in filter(None, text.split("+")):
            m |= {"Ctrl": Qt.KeyboardModifier.ControlModifier,
                  "Alt": Qt.KeyboardModifier.AltModifier,
                  "Shift": Qt.KeyboardModifier.ShiftModifier}[part]
        return m

    @staticmethod
    def _content(line):
        return line.strip("│├└─ ").replace(MK, "").split()

    def _cuts_vertical_line(self, lines):
        for i in range(1, len(lines) - 1):
            mid = lines[i]
            if mid.strip("│ "):
                continue
            a, b = lines[i - 1], lines[i + 1]
            for c in range(min(len(a), len(b))):
                if a[c] in "│├" and b[c] in "│├└" and (c >= len(mid) or mid[c] != "│"):
                    return f"line {i + 1} cuts the vertical line at column {c}"
        return None

    def run_sequence(self, seed, steps):
        rnd = random.Random(seed)
        with open(EXAMPLE, encoding="utf-8") as f:
            self.open(f.read().rstrip("\n"))
        log = []
        for step in range(steps):
            doc = self.ed.document()
            if rnd.random() < 0.5:
                visible = [i for i in range(doc.blockCount())
                           if doc.findBlockByNumber(i).isVisible()]
                line = rnd.choice(visible)
                self.cursor_to(line, rnd.randint(0, len(doc.findBlockByNumber(line).text())))
            before = self.lines()
            ln = self.ed.textCursor().blockNumber()
            if rnd.random() < 0.15:
                act = rnd.choice(["x", "ab", " "])
                QTest.keyClicks(self.ed, act)
            else:
                k, m = rnd.choice(self.KEYS)
                act = f"{m}+{k}" if m else k
                QTest.keyClick(self.ed, getattr(Qt.Key, f"Key_{k}"), self._mods(m))
            if rnd.random() < 0.3:
                QTest.qWait(250)                       # let the re-read timer fire
            log.append(f"step {step}: line {ln + 1}: {act}")
            where = f"seed {seed}\n" + "\n".join(log[-6:])
            after = self.lines()
            if act == "Alt+Return":
                self.assertEqual(len(after), len(before) + 1, where)
                self.assertIsNone(self._cuts_vertical_line(after), where)
                c = canon("\n".join(before)).split("\n")
                self.assertTrue(any(
                    i > ln and after[i].strip("│ ") == ""
                    and [self._content(x) for x in after[:i] + after[i + 1:]]
                    == [self._content(x) for x in c] for i in range(len(after))), where)
            if act == "Ctrl+Q" and after != before:
                _, lm = tm.parse("\n".join(before))
                node = lm.nodes[ln]
                if not (lm.kinds[ln] == tm.KIND_NODE and node is not None
                        and len(node.comment) > 1):
                    c = canon("\n".join(before)).split("\n")
                    self.assertEqual([self._content(x) for x in after],
                                     [self._content(x) for x in c[:ln] + c[ln + 1:]], where)
            self.ed.ensure_parsed()
            self.assertEqual(self.ed.self_check(), [], where)
            cur = self.ed.textCursor()
            self.assertTrue(cur.block().isVisible(), where)

    def test_random_sequences(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                self.run_sequence(seed, 120)
                self.tearDown()
                self.win = None


class ProblemReportTests(_AppTest):
    def setUp(self):
        self._orig_folder = app_module.report_folder
        self.folder = os.path.join(self.tmp, f"reports-{time.monotonic_ns()}")
        app_module.report_folder = lambda: self.folder
        # Another copy of main.py loaded by other test files may own the call
        # recording; this test needs its own copy to record.
        self._orig_profile = sys.getprofile()
        sys.setprofile(None)
        app_module.RECORDER.start()

    def tearDown(self):
        app_module.report_folder = self._orig_folder
        app_module.RECORDER.stop()
        sys.setprofile(self._orig_profile)
        super().tearDown()

    def test_button_menu_and_shortcut_exist(self):
        self.open(TREE)
        self.assertEqual(self.win.a_report.shortcut().toString(), "F12")
        labels = [b._label for b in self.win.findChildren(app_module.ActionButton)]
        self.assertIn("Report problem", labels)
        help_menu = [m for m in self.win.menuBar().actions() if m.text() == "&Help"][0].menu()
        self.assertIn(self.win.a_report, help_menu.actions())

    def test_report_contains_last_minute(self):
        self.open(TREE)
        self.cursor_to(3)
        self.key(Qt.Key.Key_Return)
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
        QTest.keyClicks(self.ed, "x")
        QTest.qWait(250)
        self.boxes.clear()
        self.key(Qt.Key.Key_F12)
        files = os.listdir(self.folder)
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].startswith("Nodeon-problem-report-"))
        with open(os.path.join(self.folder, files[0]), encoding="utf-8") as f:
            report = f.read()
        for part in ("SELF-CHECK", "OK - no problem found", "USER ACTIONS", "TEXT CHANGES",
                     "FUNCTION CALLS", "CURRENT TEXT", "Insert empty line", "'x'",
                     "insert_spacer", "_enter_keeps_guides", "+│   │"):
            self.assertIn(part, report, part)
        self.assertIn("saved", self.boxes[-1])
        self.assertIn(self.folder, self.boxes[-1])

    def test_errors_are_in_the_report_and_old_entries_are_left_out(self):
        self.open(TREE)
        rec = app_module.RECORDER
        rec.note("key", "very-old-entry")
        t, kind, text = rec.events[-1]
        rec.events[-1] = (t - 120, kind, text)            # two minutes ago
        try:
            raise RuntimeError("simulated failure for the report")
        except RuntimeError:
            rec.note("ERROR", "RuntimeError: simulated failure for the report")
        path = self.win.save_problem_report("test")
        with open(path, encoding="utf-8") as f:
            report = f.read()
        actions = report.split("USER ACTIONS")[1].split("TEXT CHANGES")[0]
        self.assertIn("simulated failure for the report", actions)
        self.assertNotIn("very-old-entry", actions)
        self.assertIn("Reason:        test", report)

    def test_self_check_finds_a_broken_state(self):
        self.open(TREE)
        self.ed.ensure_parsed()
        self.ed._map.kinds[2] = tm.KIND_GAP                # simulate an inconsistent editor
        problems = self.ed.self_check()
        self.assertTrue(any("Line types differ" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
