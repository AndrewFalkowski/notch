import datetime as dt
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from textual.color import Color
from textual.widgets import Static

from notch.cli import add_entry
from notch.reader import THEMES, ButtonBar, Index, short_author, Links, NotchReader, ProjectField, ProjectInput, ProjectMenu, Reader, TypePicker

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
        no_update_check = mock.patch.dict(os.environ, {"NOTCH_NO_UPDATE_CHECK": "1", "NOTCH_NO_SYNC": "1"})
        no_update_check.start()
        self.addCleanup(no_update_check.stop)

    def tearDown(self):
        self.tmp.cleanup()

    async def test_reader_shows_a_newer_notch_as_a_notification(self):
        notice = "A newer notch is available (aaaaaaa -> bbbbbbb). Update with: uv tool install --force git+x"
        with mock.patch("notch.reader.remote_update_notice", return_value=notice) as check:
            app = NotchReader(self.root, "andrew")
            async with app.run_test(size=(120, 34)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertEqual([n.message for n in app._notifications], [notice])
        check.assert_called_once_with(for_agent=False)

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
            self.assertEqual(app.query_one("#search").value, "")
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

    async def test_project_field_lists_the_projects_while_it_has_focus(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.press("n")
            box, field, menu = app.query_one(ProjectField), app.query_one(ProjectInput), app.query_one(ProjectMenu)
            self.assertFalse(box.has_class("open"))  # writing starts in the text, with the list out of the way
            start, tags_at = field.value, app.query_one("#f-tags").region

            await pilot.press("tab")
            await pilot.pause()
            names = [option.id for option in menu.options]
            self.assertTrue(box.has_class("open"))
            self.assertEqual(sorted(names), ["orbits", "rover", "sourdough"])
            self.assertEqual(names[menu.highlighted], start)
            self.assertEqual((menu.region.y, menu.region.height), (field.region.y + 1, 3))  # hangs under the field
            self.assertEqual(app.query_one("#f-tags").region, tags_at)  # and moves nothing in the form

            await pilot.press("down")  # ↑↓ put a project in the field; the list stays whole
            self.assertNotEqual(field.value, start)
            self.assertEqual((field.value, len(menu.options)), (names[menu.highlighted], 3))
            await pilot.press("up", "up")  # and stop at the ends
            self.assertEqual(field.value, names[0])

            await pilot.press("s", "o")  # typing replaces a name that was filled in, and narrows the list
            self.assertEqual(field.value, "so")
            await pilot.pause(0.2)
            self.assertEqual([option.id for option in menu.options], ["sourdough"])
            await pilot.press("x")  # to nothing: this name would start a project
            await pilot.pause(0.2)
            self.assertEqual([(option.id, option.disabled) for option in menu.options], [(None, True)])
            await pilot.press("down")
            self.assertEqual(field.value, "sox")

            await pilot.press("enter")  # done with the field
            await pilot.pause()
            self.assertEqual(app.focused.id, "f-type")
            self.assertFalse(box.has_class("open"))

    async def test_footer_buttons_fill_under_the_mouse_and_hints_do_not(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            bar = app.query_one("#footer", ButtonBar)
            texts = [text.plain for text, _ in bar.items]
            column = lambda i: 1 + bar.columns()[i] + 1  # padding, the item's place, into the item
            button = texts.index(" n new entry ")
            self.assertEqual(texts[-1], " q quit ")
            await pilot.hover("#footer", offset=(column(button), 1))
            self.assertEqual(bar.hovered, button)
            await pilot.click("#footer", offset=(column(button), 1))
            await pilot.pause()
            self.assertTrue(app.composing)

            texts = [text.plain for text, _ in bar.items]
            hint = next(i for i, (_, action) in enumerate(bar.items) if action is None)  # tab next field
            await pilot.hover("#footer", offset=(column(hint), 1))
            self.assertIsNone(bar.hovered)

    async def test_an_entry_written_elsewhere_appears_without_moving_the_reader(self):
        env = {"NB_DIR": str(self.root), "NOTCH_NO_SYNC": "1", "NOTCH_AUTHOR": "tester"}
        with mock.patch.dict(os.environ, env):
            app = NotchReader(self.root)
            async with app.run_test(size=(120, 34)) as pilot:
                await pilot.pause()
                await pilot.press("down", "down")
                reading = app.current
                before = len(app.book.entries)
                new_id = add_entry(project="rover", entry_type="note", tags="", entry="written in another terminal")
                app.watch_files()  # the change is seen, then reloaded once it holds still
                self.assertEqual(len(app.book.entries), before)
                app.watch_files()
                await pilot.pause()
                self.assertEqual(len(app.book.entries), before + 1)
                self.assertIn(new_id, [entry.entry_id for entry in app.shown_entries])
                self.assertEqual(app.current, reading)
                self.assertEqual(app.query_one(Index).highlighted_option.id, reading)

    async def test_r_syncs_and_the_footer_says_so(self):
        with mock.patch.dict(os.environ, {"NOTCH_NO_SYNC": ""}), \
                mock.patch("notch.reader.notebook_remote", return_value=True), \
                mock.patch("notch.reader.last_sync", return_value=(time.time(), "ok")), \
                mock.patch("notch.reader.sync_notebook", return_value=None) as sync:
            app = NotchReader(self.root)
            async with app.run_test(size=(120, 34)) as pilot:
                await pilot.pause()
                sync.assert_not_called()  # synced recently: opening does not sync again
                labels = [text.plain for text, _ in app.query_one("#footer", ButtonBar).items]
                self.assertEqual(labels[-2:], [" r sync ", " q quit "])
                await pilot.press("r")
                await app.workers.wait_for_complete()
                await pilot.pause()
                sync.assert_called_once()
                self.assertEqual([n.message for n in app._notifications], ["Synced."])

    async def test_opening_syncs_when_the_last_sync_is_half_an_hour_old(self):
        with mock.patch.dict(os.environ, {"NOTCH_NO_SYNC": ""}), \
                mock.patch("notch.reader.notebook_remote", return_value=True), \
                mock.patch("notch.reader.last_sync", return_value=(time.time() - 31 * 60, "ok")), \
                mock.patch("notch.reader.sync_notebook", return_value="pull failed: no network") as sync:
            app = NotchReader(self.root)
            async with app.run_test(size=(120, 34)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.pause()
                sync.assert_called_once()
                self.assertEqual([n.title for n in app._notifications], ["Sync failed: pull failed: no network"])

    async def test_quit_sits_at_the_right_and_reading_keeps_the_list_keys(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            bar = app.query_one("#footer", ButtonBar)
            last = bar.items[-1][0]
            self.assertEqual(last.plain, " q quit ")
            self.assertEqual(bar.columns()[-1] + last.cell_length, bar.size.width)
            listing = [text.plain for text, _ in bar.items]
            await pilot.press("right")
            self.assertIsInstance(app.focused, Reader)
            self.assertEqual([text.plain for text, _ in bar.items], listing)

    async def test_search_stays_until_cleared_and_arrows_reach_it(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            search = app.query_one("#search")
            self.assertTrue(search.display)
            await pilot.press("up")  # from the first entry
            self.assertIs(app.focused, search)
            await pilot.press("w", "i", "n", "d", "down")
            self.assertIsInstance(app.focused, Index)
            await pilot.press("right")  # read: the search stays in force
            self.assertEqual((search.value, len(app.shown_entries)), ("wind", 1))
            await pilot.press("escape", "escape")  # back to the list, then clear
            self.assertEqual(search.value, "")
            self.assertEqual(len(app.shown_entries), len(app.book.entries))

    async def test_the_x_in_the_search_field_clears_it(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            clear = app.query_one("#clear-search", ButtonBar)
            self.assertFalse(clear.display)
            await pilot.press("slash", "w", "i", "n", "d", "enter")
            await pilot.pause()
            self.assertTrue(clear.display)
            self.assertEqual(len(app.shown_entries), 1)
            await pilot.click("#clear-search", offset=(1, 0))
            await pilot.pause()
            self.assertEqual(app.query_one("#search").value, "")
            self.assertEqual(len(app.shown_entries), len(app.book.entries))
            self.assertFalse(clear.display)

    async def test_clicking_a_listed_project_takes_it(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.press("n")
            await pilot.click("#f-project")
            await pilot.pause()
            field, menu = app.query_one(ProjectInput), app.query_one(ProjectMenu)
            self.assertTrue(app.query_one(ProjectField).has_class("open"))
            wanted = menu.options[2].id
            self.assertNotEqual(field.value, wanted)
            await pilot.click("#project-menu", offset=(3, 2))
            await pilot.pause()
            self.assertEqual((field.value, app.focused.id), (wanted, "f-type"))
            self.assertFalse(app.query_one(ProjectField).has_class("open"))

    async def test_type_picker_saves_a_decision(self):
        self.assertEqual(TypePicker.TYPES, ["note", "finding", "decision", "todo", "status"])
        env = {"NB_DIR": str(self.root), "NOTCH_NO_SYNC": "1", "NOTCH_AUTHOR": "tester"}
        with mock.patch.dict(os.environ, env):
            app = NotchReader(self.root)
            async with app.run_test(size=(120, 34)) as pilot:
                await pilot.press("n", "g", "o", "tab", "tab", "right", "right", "ctrl+s")
                await pilot.pause()
                new = app.book.by_id[app.current]
                self.assertEqual((new.body.strip(), new.entry_type), ("go", "decision"))
                self.assertIn("decision", app.query_one("#meta", Static).content.plain.splitlines()[-1])

    async def test_old_types_read_as_the_types_they_merged_into(self):
        app = NotchReader(self.root)
        async with app.run_test(size=(120, 34)) as pilot:
            old = next(entry for entry in app.book.entries if entry.entry_type == "result")
            app.action_jump(old.entry_id)
            await pilot.pause()
            kind_and_tags = app.query_one("#meta", Static).content.plain.splitlines()[-1]
            self.assertEqual(kind_and_tags, "finding  #starter #rise")
            await pilot.press("escape", "slash", *"finding")
            await pilot.pause()
            self.assertIn(old.entry_id, [entry.entry_id for entry in app.shown_entries])


def contrast(one: str, other: str) -> float:
    """WCAG 2 contrast ratio of two colours."""
    def luminance(colour: str) -> float:
        parts = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in Color.parse(colour).normalized]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    lighter, darker = sorted((luminance(one), luminance(other)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


class AuthorTests(unittest.TestCase):
    def test_the_list_names_an_agent_by_its_family_and_openai_models_as_openai(self):
        def entry(author):
            return mock.Mock(author=author, model="")
        cases = {"claude-opus-5-5": "claude", "gemini-3-pro": "gemini", "gpt-5-codex": "openai",
                 "codex-mini": "openai", "chatgpt-5": "openai", "andrew": "andrew"}
        for author, shown in cases.items():
            with self.subTest(author=author):
                self.assertEqual(short_author(entry(author)), shown)


class ThemeTests(unittest.TestCase):
    def test_each_strength_of_text_keeps_its_contrast_on_every_fill(self):
        for theme in THEMES:
            with self.subTest(theme=theme.name):
                muted, faint = theme.variables["text-muted"], theme.variables["notch-faint"]
                fills = [theme.background, theme.surface, theme.panel, theme.variables["notch-selection"]]
                self.assertGreaterEqual(contrast(theme.foreground, theme.background), 12)
                self.assertGreaterEqual(contrast(muted, theme.background), 7)
                for fill in fills:
                    self.assertGreaterEqual(contrast(theme.foreground, fill), 8)
                    self.assertGreaterEqual(contrast(muted, fill), 4.5)
                    self.assertGreaterEqual(contrast(theme.primary, fill), 5.4)
                for field in (theme.surface, theme.panel):  # a hint must look unwritten, yet be readable
                    self.assertGreaterEqual(contrast(faint, field), 3.3)
                    self.assertLessEqual(contrast(faint, field), contrast(muted, field) - 2)


if __name__ == "__main__":
    unittest.main()
