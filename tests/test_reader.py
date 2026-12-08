import datetime as dt
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notch.reader import Links, NotchReader, ProjectInput, Reader

DEMO = Path(__file__).resolve().parents[1] / "demo" / "make_toy_notebook.py"


def load_toy():
    spec = importlib.util.spec_from_file_location("make_toy_notebook", DEMO)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReaderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "toy"
        load_toy().build(self.root, dt.datetime.now(dt.timezone.utc).date())

    def tearDown(self):
        self.tmp.cleanup()

    async def test_browse_follow_link_and_back(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            first = app.current
            self.assertTrue(first.startswith("rover-"))  # newest entry: the long hallway notes
            await pilot.press("right")
            self.assertIsInstance(app.focused, Reader)
            for _ in range(40):
                await pilot.press("down")
            self.assertIsInstance(app.focused, Links)
            await pilot.press("enter")
            await pilot.pause()
            self.assertNotEqual(app.current, first)
            self.assertEqual(app.history, [first])
            await pilot.press("backspace")
            await pilot.pause()
            self.assertEqual(app.current, first)

    async def test_search_and_project(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.press("slash", "w", "i", "n", "d", "u", "p")
            await pilot.pause()
            self.assertEqual(len(app.shown_entries), 1)
            self.assertIn("windup", app.book.by_id[app.current].body)
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(len(app.shown_entries), len(app.book.entries))
            await pilot.press("p", "down", "enter")
            await pilot.pause()
            self.assertIsNotNone(app.project)
            self.assertTrue(all(entry.project == app.project for entry in app.shown_entries))

    async def test_write_new_entry(self):
        env = {"NB_DIR": str(self.root), "NOTCH_NO_SYNC": "1", "NOTCH_AUTHOR": "tester"}
        with mock.patch.dict(os.environ, env):
            app = NotchReader(self.root)
            async with app.run_test(size=(120, 34)) as pilot:
                before = len(app.book.entries)
                await pilot.press("n")
                self.assertTrue(app.composing)
                await pilot.press("q", "u", "i", "e", "t", "space", "t", "e", "s", "t")  # letters type, never quit
                self.assertTrue(app.composing)
                await pilot.press("escape")  # first esc only warns when there is text
                self.assertTrue(app.composing)
                await pilot.press("ctrl+s")
                await pilot.pause()
                self.assertFalse(app.composing)
                self.assertEqual(len(app.book.entries), before + 1)
                new = app.book.by_id[app.current]
                self.assertEqual((new.body.strip(), new.author, new.entry_type), ("quiet test", "tester", "note"))

                await pilot.press("n", "x", "escape", "escape")  # second esc discards
                self.assertFalse(app.composing)
                self.assertEqual(len(app.book.entries), before + 1)

    async def test_form_tab_order_and_project_completion(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.press("n")
            order = []
            for _ in range(4):
                await pilot.press("tab")
                order.append(app.focused.id)
            self.assertEqual(order, ["f-project", "f-type", "f-tags", "f-text"])
            field = app.query_one(ProjectInput)
            field.focus()
            field.value = ""
            await pilot.press("s", "o")
            await pilot.pause(0.2)
            await pilot.press("tab")  # takes the suggestion
            self.assertEqual((field.value, app.focused.id), ("sourdough", "f-project"))
            await pilot.press("tab")  # then moves on
            self.assertEqual(app.focused.id, "f-type")


if __name__ == "__main__":
    unittest.main()
