"""Notch reader: browse the notebook as a list of entries beside the entry being read.

Prototype. Read-only: it never writes to the notebook.
Run with: NB_DIR=<notebook> python -m notch.reader
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.suggester import SuggestFromList
from textual.widget import Widget
from textual.content import Content
from textual.events import DescendantBlur, DescendantFocus, Resize
from textual.markup import escape
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import ContentSwitcher, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .cli import (
    AGENT_AUTHORS, ENTRY_TYPE_DESCRIPTIONS, ID_RE, Entry, NotchError, add_entry, current_repo, current_type,
    daily_files, iter_entries, last_sync, local_today, most_used_spellings, notebook_dir, notebook_remote,
    remote_update_notice, repo_projects, sync_notebook,
)

READ_WIDTH = 80  # longest line in the entry pane, for comfortable reading
WATCH_INTERVAL = 2.0  # seconds between looks at the daily files, for entries written elsewhere on this machine
SYNC_EVERY = 30 * 60  # while open, sync when the notebook's last sync (by anything on this machine) is this old

# One theme, walnut: a warm charcoal built in OKLCH around one hue (55-85°), with
# low chroma for large areas and one soft amber accent. No pure black or white,
# and the foreground stops short of the brightest, so long reading stays easy.
# Text comes in three strengths, each plainly apart from the next on every fill
# it sits on (WCAG ratios; APCA agrees on the order):
#   foreground   what is read: 12:1 or more on the background, 8:1 on any fill
#   text-muted   labels and details: 7:1 or more on the background, 4.5:1 on any fill
#   notch-faint  placeholders and hints, meant to look unwritten: 3.3:1 or more on a field
# tests/test_reader.py holds the theme to these numbers.
# Fills, darkest to lightest: background, surface (bars, fields), panel (hover,
# dividers, the focused field, quiet selection), notch-selection (the focused
# row). primary is the accent.
THEMES = [
    Theme(
        name="walnut",
        primary="#e0b07c",
        secondary="#b3aa9e",
        accent="#e0b07c",
        foreground="#e8e1d6",
        background="#201d1a",
        surface="#2a2623",
        panel="#36312d",
        dark=True,
        variables={"text-muted": "#b3aa9e", "notch-faint": "#8c8378", "notch-selection": "#443a30"},
    ),
]


def day_label(day: dt.date, today: dt.date) -> Content:
    """'Tue  8 Dec', with 'today' or 'yesterday' after it so the dates line up."""
    label = f"{day:%a} {day.day:>2} {day:%b}"
    if day.year != today.year:
        label += f" {day.year}"
    relative = {today: "today", today - dt.timedelta(days=1): "yesterday"}.get(day)
    content = Content.styled(label, "bold $primary")
    if relative:
        content = Content.assemble(content, Content.styled(f"  {relative}", "$text-muted"))
    return content


@dataclass
class Notebook:
    root: Path
    entries: list[Entry] = field(default_factory=list)  # newest first
    by_id: dict[str, Entry] = field(default_factory=dict)
    mentions: dict[str, list[str]] = field(default_factory=dict)  # id -> ids its text refers to
    mentioned_by: dict[str, list[str]] = field(default_factory=dict)  # id -> ids that refer to it
    spellings: dict[str, str] = field(default_factory=dict)  # casefolded project -> its most used spelling

    @classmethod
    def load(cls, root: Path) -> "Notebook":
        book = cls(root)
        oldest_first = iter_entries(root)
        book.entries = list(reversed(oldest_first))
        book.by_id = {entry.entry_id: entry for entry in book.entries}
        book.spellings = most_used_spellings((entry.project for entry in oldest_first), str.casefold)
        for entry in book.entries:
            seen: list[str] = []
            for found in ID_RE.findall(entry.body):
                if found in book.by_id and found != entry.entry_id and found not in seen:
                    seen.append(found)
            book.mentions[entry.entry_id] = seen
            for target in seen:
                book.mentioned_by.setdefault(target, []).append(entry.entry_id)
        return book

    def spelling(self, project: str) -> str:
        """A project's name as most entries spell it: names that differ only in case are one project."""
        return self.spellings.get(project.casefold(), project)

    def projects(self) -> list[tuple[str, int, dt.date]]:
        """Projects with their entry count and latest date, most recently active first."""
        info: dict[str, tuple[int, dt.date]] = {}
        for entry in self.entries:
            day = entry.local.date()
            count, latest = info.get(entry.project.casefold(), (0, day))
            info[entry.project.casefold()] = (count + 1, max(latest, day))
        rows = [(self.spellings[key], count, latest) for key, (count, latest) in info.items()]
        return sorted(rows, key=lambda row: row[2], reverse=True)


def files_signature(root: Path) -> tuple[tuple[str, int, int], ...]:
    """Each daily file's name, size and modification time: it changes whenever an entry is written or pulled."""
    signature = []
    for path in daily_files(root):
        try:
            stat = path.stat()
        except OSError:
            continue
        signature.append((str(path), stat.st_size, stat.st_mtime_ns))
    return tuple(signature)


def matches(entry: Entry, terms: list[str]) -> bool:
    kinds = {entry.entry_type, current_type(entry.entry_type)}  # "finding" also finds an old "result"
    haystack = " ".join([entry.body, entry.author, entry.project, entry.entry_id, *kinds, *entry.tags]).casefold()
    return all(term in haystack for term in terms)


def project_row(name: str, count: int, latest: dt.date | None) -> Content:
    """A project in a list of projects: its name, then how much is in it and how recently."""
    when = f"last {latest.day} {latest:%b}" if latest else ""
    return Content.assemble(Content(f"{name:<20}"), Content.styled(f"{count:>4} entries   {when}", "$text-muted"))


AGENT_PREFIXES = ("claude", "gpt", "chatgpt", "openai", "gemini", "codex", "llama", "mistral", "qwen", "deepseek")


def is_agent(entry: Entry) -> bool:
    author = entry.author.casefold()
    return bool(entry.model) or author in AGENT_AUTHORS or author.startswith(AGENT_PREFIXES)


# OpenAI's models go by several family names; the list shows them all as openai, as claude and gemini show theirs.
OPENAI_FAMILIES = {"gpt", "codex", "chatgpt", "openai"}


def short_author(entry: Entry) -> str:
    """An agent by its family name (claude-sonnet-5-5 -> claude, gpt-5-codex -> openai); a person by their name."""
    if not is_agent(entry):
        return entry.author
    family = entry.author.split("-")[0]
    return "openai" if family.casefold() in OPENAI_FAMILIES else family


def line_to(content: Content, width: int) -> Content:
    return content.truncate(max(1, width), ellipsis=True)


class SearchBox(Input):
    """The search field over the list; down goes back to the list."""

    BINDINGS = [Binding("down", "app.browse", show=False)]


class Index(OptionList):
    """The list of entries, grouped under day headings."""

    BINDINGS = [
        Binding("right", "app.read", show=False),
        Binding("enter", "app.read", show=False),  # a click only highlights, so the list keeps focus
        Binding("up", "up_or_search", show=False),
    ]

    def action_up_or_search(self) -> None:
        """Up from the first entry goes to the search field above the list."""
        first = next((i for i, option in enumerate(self.options) if not option.disabled), None)
        if self.highlighted is None or self.highlighted == first:
            self.app.action_search()
        else:
            self.action_cursor_up()


class Links(OptionList):
    """Entries the current one refers to, and those that refer to it."""

    BINDINGS = [
        Binding("left", "app.browse", show=False),
        Binding("up", "up_or_leave", show=False),
    ]

    def action_up_or_leave(self) -> None:
        first = next((idx for idx, option in enumerate(self.options) if not option.disabled), None)
        if self.highlighted is None or self.highlighted == first:
            self.app.query_one(Reader).focus()
        else:
            self.action_cursor_up()


class Reader(VerticalScroll):
    """The entry being read. Down past the end moves into its links."""

    BINDINGS = [
        Binding("left", "app.browse", show=False),
        Binding("down", "down_or_links", show=False),
    ]

    def action_down_or_links(self) -> None:
        links = self.app.query_one(Links)
        if self.scroll_y >= self.max_scroll_y and links.option_count and links.display:
            links.focus()
            if links.highlighted is None:
                links.action_first()
        else:
            self.scroll_down()


class TypePicker(Widget, can_focus=True):
    """The entry type as a row of chips: ←→ or a click chooses."""

    TYPES = list(ENTRY_TYPE_DESCRIPTIONS)  # note, finding, decision, todo, status
    BINDINGS = [Binding("left", "move(-1)", show=False), Binding("right", "move(1)", show=False)]
    value: reactive[str] = reactive("note")

    def render(self) -> Content:
        chosen = "bold $background on $primary" if self.has_focus else "bold $foreground on $notch-selection"
        parts = []
        for name in self.TYPES:
            if name == self.value:
                parts.append(Content.styled(f" {name} ", chosen))
            else:
                parts.append(Content.from_markup(f"[@click=pick('{name}')] {name} [/]").stylize("$text-muted on $surface"))
        return Content(" ").join(parts)

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()

    def action_move(self, step: int) -> None:
        self.value = self.TYPES[(self.TYPES.index(self.value) + step) % len(self.TYPES)]

    def action_pick(self, name: str) -> None:
        self.value = name
        self.focus()


class ProjectInput(Input):
    """Where the project name is typed. An existing name shows ahead of the cursor, dimmed; tab takes it."""

    BINDINGS = [
        Binding("tab", "complete_or_next", show=False),
        Binding("down", "choose(1)", show=False),
        Binding("up", "choose(-1)", show=False),
    ]

    @property
    def suggesting(self) -> bool:
        return self.cursor_at_end and len(self._suggestion) > len(self.value)

    def watch__suggestion(self) -> None:
        self.call_after_refresh(self.app.refresh_footer)  # the footer says "tab complete" while one shows

    def action_complete_or_next(self) -> None:
        if self.suggesting:
            self.value = self._suggestion
            self.cursor_position = len(self.value)
        else:
            self.screen.focus_next()

    def action_choose(self, step: int) -> None:
        self.query_ancestor(ProjectField).move(step)


class ProjectMenu(OptionList, can_focus=False):
    """The projects to choose from. It never takes focus: the keys stay with the field above it."""


class ProjectField(Vertical):
    """The project field. While it has focus the projects are listed under it, over the form.

    Typing narrows the list to the names that contain what was typed; ↑↓ or a click
    puts a project in the field. A name that is not in the list starts a new project.
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.projects: list[tuple[str, int, dt.date]] = []

    def compose(self) -> ComposeResult:
        yield ProjectInput(id="f-project", compact=True)
        yield ProjectMenu(id="project-menu")

    def set(self, project: str, projects: list[tuple[str, int, dt.date]]) -> None:
        self.projects = projects
        field = self.query_one(ProjectInput)
        field.suggester = SuggestFromList([name for name, _, _ in projects], case_sensitive=False)
        self.put(project)

    def put(self, project: str) -> None:
        """Set the field without narrowing the list to that name."""
        field = self.query_one(ProjectInput)
        with field.prevent(Input.Changed):
            field.value = project
        field.cursor_position = len(project)

    def list_projects(self, containing: str = "") -> None:
        field, menu = self.query_one(ProjectInput), self.query_one(ProjectMenu)
        wanted = containing.casefold()
        shown = [row for row in self.projects if wanted in row[0].casefold()]
        menu.clear_options()
        if shown:
            menu.add_options([Option(project_row(*row), id=row[0]) for row in shown])
        elif containing.strip():
            menu.add_option(Option(Content.styled("a new project", "$text-muted"), disabled=True))
        names = [name.casefold() for name, _, _ in shown]
        menu.highlighted = names.index(field.value.casefold()) if field.value.casefold() in names else None
        self.set_class(bool(menu.option_count), "open")

    def move(self, step: int) -> None:
        menu = self.query_one(ProjectMenu)
        names = [option.id for option in menu.options if option.id]
        if not names or not self.has_class("open"):
            return
        at = menu.highlighted
        at = (0 if step > 0 else len(names) - 1) if at is None else min(max(at + step, 0), len(names) - 1)
        menu.highlighted = at
        self.put(names[at])
        self.query_one(ProjectInput).select_all()  # as on arriving in the field: typing now replaces the name

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        self.list_projects()

    def on_descendant_blur(self, event: DescendantBlur) -> None:
        self.remove_class("open")

    @on(Input.Changed)
    def typed(self, event: Input.Changed) -> None:
        if event.input.has_focus:
            self.list_projects(event.value)

    @on(Input.Submitted)
    def entered(self, event: Input.Submitted) -> None:
        event.stop()
        self.screen.focus_next()

    @on(OptionList.OptionSelected)
    def clicked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id:
            self.put(event.option.id)
            self.screen.focus_next()


class Composer(Vertical):
    """Writing a new entry: project, type and tags above the text."""

    def compose(self) -> ComposeResult:
        with Vertical(id="form"):
            yield Static(Content.styled("New entry", "bold $primary"), id="form-title")
            with Horizontal(classes="field"):
                yield Static("Project", classes="label")
                yield ProjectField(id="project-field")
            with Horizontal(classes="field"):
                yield Static("Type", classes="label")
                yield TypePicker(id="f-type")
            with Horizontal(classes="field"):
                yield Static("Tags", classes="label")
                yield Input(id="f-tags", placeholder="topics, comma separated", compact=True)
            yield TextArea(id="f-text", soft_wrap=True, tab_behavior="focus", show_line_numbers=False, compact=True,
                           placeholder="Entry text...")
            yield Static(id="f-status")

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        # :focus-within would do, but Textual does not restyle the label when it changes.
        for field in self.query(".field"):
            field.set_class(field in event.widget.ancestors, "active")

    def start(self, project: str, projects: list[tuple[str, int, dt.date]]) -> None:
        self.query_one(ProjectField).set(project, projects)
        self.query_one("#f-tags", Input).value = ""
        self.query_one(TypePicker).value = "note"
        self.query_one(TextArea).text = ""
        self.query_one("#f-status", Static).update("")
        self.query_one(TextArea).focus()

    def values(self) -> dict[str, str]:
        return {
            "project": self.query_one("#f-project", Input).value.strip(),
            "entry_type": self.query_one(TypePicker).value,
            "tags": self.query_one("#f-tags", Input).value,
            "entry": self.query_one(TextArea).text,
        }

    def complain(self, message: str) -> None:
        self.query_one("#f-status", Static).update(Content.styled(message, "$primary"))


class ProjectPicker(ModalScreen[str | None]):
    """Choose which project the list shows."""

    BINDINGS = [Binding("escape", "dismiss(None)", show=False), Binding("p", "dismiss(None)", show=False)]

    def __init__(self, projects: list[tuple[str, int, dt.date]], current: str | None) -> None:
        super().__init__()
        self.projects = projects
        self.current = current

    def compose(self) -> ComposeResult:
        total = sum(count for _, count, _ in self.projects)
        options = [Option(project_row("All Projects", total, None), id="")]
        options += [Option(project_row(name, count, latest), id=name) for name, count, latest in self.projects]
        with Vertical(id="picker"):
            yield Static(Content.styled("Show project", "bold"), id="picker-title")
            yield OptionList(*options, id="picker-list")

    def on_mount(self) -> None:
        picker = self.query_one("#picker-list", OptionList)
        ids = [""] + [name for name, _, _ in self.projects]
        picker.highlighted = ids.index(self.current) if self.current in ids else 0

    @on(OptionList.OptionSelected)
    def chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id or "")

    def on_click(self, event) -> None:
        if event.widget is self:  # a click outside the box closes it
            self.dismiss(None)


class ButtonBar(Widget):
    """One line of buttons and hints. The button under the mouse fills with the accent; hints do nothing.

    Drawn here rather than with @click markup, because Textual gives every link one colour and the
    footer's keys and labels differ.
    """

    hovered: reactive[int | None] = reactive(None)

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.items: list[tuple[Content, str | None]] = []  # (text at rest, action or None for a hint)
        self.right = 0  # how many of the items, from the end, sit against the right edge
        self.spans: list[tuple[int, int, int]] = []  # (first column, end column, item) of each button

    def show(self, items: list[tuple[Content, str | None]], right: int = 0) -> None:
        self.items = items
        self.right = right
        self.hovered = None
        self.refresh()

    def columns(self) -> list[int]:
        """The first column of each item: the left group from the left edge, the right group against the right."""
        starts, x = [], 0
        split = len(self.items) - self.right
        for i, (text, _) in enumerate(self.items):
            if i == split:
                rest = sum(t.cell_length for t, _ in self.items[split:]) + self.right - 1
                x = max(x, self.size.width - rest)
            starts.append(x)
            x += text.cell_length + 1
        return starts

    def render(self) -> Content:
        starts = self.columns()
        self.spans = [(x, x + text.cell_length, i) for i, (x, (text, action)) in enumerate(zip(starts, self.items)) if action]
        pieces: list[Content] = []
        x = 0
        for i, (start, (text, _)) in enumerate(zip(starts, self.items)):
            pieces.append(Content(" " * (start - x)))
            pieces.append(Content.styled(text.plain, "bold $background on $primary") if i == self.hovered else text)
            x = start + text.cell_length
        return Content.assemble(*pieces)

    def item_at(self, event) -> int | None:
        offset = event.get_content_offset(self)
        if offset is None or offset.y:
            return None
        return next((i for start, end, i in self.spans if start <= offset.x < end), None)

    def on_mouse_move(self, event) -> None:
        self.hovered = self.item_at(event)

    def on_leave(self, event) -> None:
        self.hovered = None

    async def on_click(self, event) -> None:
        i = self.item_at(event)
        if i is not None:
            await self.run_action(self.items[i][1])


class NotchReader(App[None]):
    TITLE = "notch"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: $background; color: $foreground; }

    ButtonBar { height: 1; }

    /* Text sits 2 columns from both edges of the list; the scrollbar's column counts as space. */
    #list-head { height: 1; margin: 1 0 0 0; padding: 0 2 0 1; }  /* the name's button brings its own leading space */
    #where { width: 1fr; }
    #count { width: auto; color: $text-muted; }

    #main { height: 1fr; }

    #left { width: 42%; min-width: 36; border-right: vkey $panel; }
    /* Always there: a quiet field until it is used. A search stays in force, visibly, until cleared with esc. */
    #search-row { height: 1; margin: 1 2 0 2; background: $surface; }
    #search-row:focus-within { background: $panel; }
    #search { width: 1fr; height: 1; border: none; padding: 0 1; background: $surface; color: $foreground; }
    #search:focus { background: $panel; }
    /* The × that clears the search: inside the field's right end, there only while something is typed. */
    #clear-search { width: 3; display: none; background: transparent; color: $text-muted; }
    #clear-search.shown { display: block; }

    /* What a field shows before anything is typed is a hint, not text: plainly dimmer than both. */
    Input > .input--placeholder, Input > .input--suggestion { color: $notch-faint; }
    Input > .input--selection { background: $foreground 22%; color: $foreground; }
    Input > .input--cursor { background: $primary; color: $background; }

    OptionList {
        background: $background;
        border: none;
        scrollbar-size-vertical: 1;
        scrollbar-gutter: stable;
        scrollbar-background: $background;
        scrollbar-background-hover: $background;
        scrollbar-background-active: $background;
        scrollbar-color: $panel;
        scrollbar-color-hover: $text-muted;
        scrollbar-color-active: $primary;
    }
    OptionList:focus { background-tint: transparent; }
    OptionList > .option-list--option-disabled { color: $foreground; }
    OptionList > .option-list--option-hover { background: $panel; }
    OptionList > .option-list--option-highlighted { background: $panel; color: $foreground; text-style: none; }
    OptionList:focus > .option-list--option-highlighted { background: $notch-selection; color: $foreground; text-style: none; }

    Index { width: 100%; height: 1fr; padding: 1 0 1 1; }  /* 100%, not 1fr: an fr width would shrink by the search box's margins */
    Index > .option-list--option { padding: 0 1; }

    #right { width: 1fr; }
    #reader {
        padding: 1 0 1 4;  /* Textual draws the scrollbar inside the padding, so the right-hand space is a margin on the text */
        align-horizontal: center;
        scrollbar-size-vertical: 1;
        scrollbar-gutter: stable;
        scrollbar-background: $background;
        scrollbar-background-hover: $background;
        scrollbar-background-active: $background;
        scrollbar-color: $panel;
        scrollbar-color-hover: $text-muted;
        scrollbar-color-active: $primary;
    }
    #reader:focus { background-tint: transparent; }
    #page { height: auto; max-width: 83; padding: 0 3 0 0; }  /* 80 columns of text, then space before the scrollbar */
    #body { margin: 1 0 2 0; }
    #body { link-style: underline; link-color: $primary; link-style-hover: underline; link-color-hover: $primary; link-background-hover: $panel; }
    Links { height: auto; padding: 0; margin-bottom: 1; background: $background; }
    Links > .option-list--option { padding: 0; }
    Links { scrollbar-gutter: auto; overflow-y: hidden; }

    #composer { padding: 1 0 1 4; align-horizontal: center; }
    #form { max-width: 84; height: 1fr; padding: 0 4 0 0; }
    #form-title { margin-bottom: 1; }
    .field { height: 1; margin-bottom: 1; }
    .label { width: 10; color: $text-muted; }
    .field.active .label { color: $primary; }  /* the field being written to */
    #form Input { width: 1fr; background: $surface; color: $foreground; padding: 0 1; }
    #form Input:focus { background: $panel; }
    TypePicker { width: 1fr; height: 1; link-style: none; link-color: $text-muted; link-background: $surface; link-background-hover: $notch-selection; link-color-hover: $foreground; link-style-hover: none; }

    /* The project list hangs under its field, over the rest of the form, and takes no room in it. */
    #project-field { width: 1fr; height: 1; }
    ProjectMenu {
        display: none;
        overlay: screen;
        constrain: none inside;
        height: auto;
        max-height: 8;
        padding: 0;
        background: $panel;
        scrollbar-gutter: auto;
        scrollbar-background: $panel;
        scrollbar-background-hover: $panel;
        scrollbar-background-active: $panel;
        scrollbar-color: $text-muted;
    }
    #project-field.open ProjectMenu { display: block; }
    ProjectMenu > .option-list--option { padding: 0 1; }
    ProjectMenu > .option-list--option-disabled { color: $text-muted; }
    ProjectMenu > .option-list--option-hover { background: $notch-selection; }
    ProjectMenu > .option-list--option-highlighted { background: $notch-selection; color: $foreground; text-style: none; }
    #f-text { height: 1fr; margin-top: 1; padding: 1 2; background: $surface; color: $foreground; }
    #f-text:focus { background: $surface; }
    #f-text > .text-area--cursor-line { background: $surface; }
    #f-text > .text-area--cursor { background: $primary; color: $background; }
    #f-text > .text-area--placeholder { color: $notch-faint; }
    #f-status { height: 1; margin-top: 1; }

    /* The footer shares the background: terminals that paint their padding in the last row's colour then show no band. */
    /* The buttons sit in the middle of a three-row band, clear of the list above and the window's edge below. */
    #footer { height: 3; padding: 1 1; background: $background; color: $text-muted; }

    ProjectPicker { align: center middle; background: $background 70%; }
    #picker { width: 60; height: auto; max-height: 80%; padding: 1 3; background: $surface; border: round $panel; }
    #picker-list { height: auto; max-height: 20; margin-top: 1; padding: 0; background: $surface; }
    """

    BINDINGS = [
        Binding("q", "quit", show=False),
        Binding("ctrl+c", "force_quit", show=False, priority=True),
        Binding("slash", "search", show=False),
        Binding("p", "pick_project", show=False),
        Binding("backspace", "back", show=False),
        Binding("escape", "escape", show=False),
        Binding("n", "new_entry", show=False),
        Binding("r", "sync", show=False),
        Binding("ctrl+s", "save_entry", show=False, priority=True),
    ]

    def __init__(self, root: Path, author: str | None = None) -> None:
        super().__init__()
        self.author = author  # None: the configured name
        self.book = Notebook.load(root)
        self.project: str | None = self.default_project(root)
        self.query_text = ""
        self.current: str | None = None
        self.history: list[str] = []
        self.shown_entries: list[Entry] = []
        self.discard_armed = False
        self.seen_files = files_signature(root)  # what the shown notebook was loaded from
        self.changed_files: tuple[tuple[str, int, int], ...] | None = None  # a change waiting to settle
        self.syncing = False

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return {name: THEMES[0].variables[name] for name in ("notch-faint", "notch-selection")}

    def default_project(self, root: Path) -> str | None:
        """The current repo's project, if it has entries; otherwise all projects."""
        try:
            repo = current_repo(root)
        except Exception:
            return None
        if repo is None:
            return None
        projects = repo_projects(self.book.entries, repo)
        return self.book.spelling(projects[0]) if projects else None

    # ---- layout -------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="main"):
            with Vertical(id="left"):
                with Horizontal(id="list-head"):
                    yield ButtonBar(id="where")
                    yield Static(id="count")
                with Horizontal(id="search-row"):
                    yield SearchBox(placeholder="Search...", id="search")
                    yield ButtonBar(id="clear-search")
                yield Index(id="index")
            with ContentSwitcher(id="right", initial="reader"):
                with Reader(id="reader"):
                    with Vertical(id="page"):
                        yield Static(id="meta")
                        yield Static(id="body")
                        yield Links(id="links")
                yield Composer(id="composer")
        yield ButtonBar(id="footer")

    def on_mount(self) -> None:
        self.query_one("#clear-search", ButtonBar).show([(Content(" × "), "app.clear_search")])
        for theme in THEMES:
            self.register_theme(theme)
        self.theme = "walnut"
        self.rebuild()
        self.query_one(Index).focus()
        self.run_worker(self.check_for_update, thread=True, exit_on_error=False)
        self.set_interval(WATCH_INTERVAL, self.watch_files)
        self.set_interval(60, self.sync_when_due)
        self.sync_when_due()

    def check_for_update(self) -> None:
        """Ask the remote for a newer notch off the UI thread, so a slow network never delays the reader."""
        notice = remote_update_notice(for_agent=False)
        if notice:
            self.call_from_thread(self.notify, notice, title="Update available", timeout=20)

    # ---- keeping up with the notebook -----------------------------------------

    def watch_files(self) -> None:
        """Reload once the daily files have changed and then held still for one more look."""
        now = files_signature(self.book.root)
        if now == self.seen_files:
            self.changed_files = None
        elif now == self.changed_files:
            self.reload()
        else:
            self.changed_files = now  # mid-write, perhaps: wait for the next look

    def reload(self) -> None:
        """Read the notebook again and show it, keeping the entry, the list's place and the reading place."""
        self.seen_files = files_signature(self.book.root)
        self.changed_files = None
        old = self.book
        self.book = Notebook.load(self.book.root)
        index = self.query_one(Index)
        reader = self.query_one(Reader)
        current = self.current
        before = index.highlighted
        list_top, read_top = index.scroll_y, reader.scroll_y
        same_links = current in self.book.by_id and (
            old.mentions.get(current) == self.book.mentions.get(current)
            and old.mentioned_by.get(current) == self.book.mentioned_by.get(current)
        )
        self.rebuild(select=current, redraw=not same_links)
        if self.current != current:
            return
        if not same_links:
            reader.scroll_to(y=read_top, animate=False, immediate=True)
        if list_top and before is not None and index.highlighted is not None:
            # Rows added above move the entry down; scroll with it, so the list stays still under the eye.
            index.scroll_to(y=list_top + index.highlighted - before, animate=False, immediate=True)
        elif not list_top:
            index.scroll_to(y=0, animate=False, immediate=True)

    def sync_when_due(self) -> None:
        if os.environ.get("NOTCH_NO_SYNC") or self.syncing:
            return
        previous = last_sync(self.book.root)
        if previous is None or time.time() - previous[0] >= SYNC_EVERY:
            self.start_sync(quiet=True)

    def action_sync(self) -> None:
        if self.syncing:
            return
        self.start_sync(quiet=False)

    def start_sync(self, quiet: bool) -> None:
        self.syncing = True
        self.refresh_footer()
        self.run_worker(lambda: self.sync(quiet), thread=True, exit_on_error=False, group="sync")

    def sync(self, quiet: bool) -> None:
        """Commit, pull and push off the UI thread; the pulled files then show up like any other change."""
        root = self.book.root
        try:
            if os.environ.get("NOTCH_NO_SYNC"):
                error, message = None, "Reloaded. Sync is off here (NOTCH_NO_SYNC)."
            elif not notebook_remote(root):
                error, message = None, "Reloaded. This notebook has no remote to sync with."
            else:
                error, message = sync_notebook(root), "Synced."
        except Exception as exc:  # a failed sync must never take the reader down
            error, message = str(exc), ""
        self.call_from_thread(self.synced, error, message, quiet)

    def synced(self, error: str | None, message: str, quiet: bool) -> None:
        self.syncing = False
        if files_signature(self.book.root) != self.seen_files:
            self.reload()
        self.refresh_footer()
        if error:
            self.notify(f"Entries from other machines may be missing. `notch sync` in a shell shows more.",
                        title=f"Sync failed: {error}", severity="warning", timeout=10)
        elif not quiet:
            self.notify(message, timeout=3)

    # ---- list ---------------------------------------------------------------

    def filtered(self) -> list[Entry]:
        terms = self.query_text.casefold().split()
        return [
            entry for entry in self.book.entries
            if (self.project is None or entry.project.casefold() == self.project.casefold())
            and (not terms or matches(entry, terms))
        ]

    def rebuild(self, select: str | None = None, redraw: bool = True) -> None:
        """Refill the list for the current project and search, keeping the selection when it is still shown."""
        index = self.query_one(Index)
        self.shown_entries = self.filtered()
        width = (index.scrollable_content_region.width or 40) - 2  # less the option's own padding
        today = local_today()
        options: list[Option] = []
        day = None
        for entry in self.shown_entries:
            local = entry.local
            if local.date() != day:
                day = local.date()
                if options:
                    options.append(Option("", disabled=True))
                options.append(Option(day_label(day, today), disabled=True))
            options.append(Option(self.row(entry, width), id=entry.entry_id))
        index.clear_options()
        index.add_options(options)

        wanted = select or self.current
        ids = [entry.entry_id for entry in self.shown_entries]
        if wanted not in ids:
            wanted = ids[0] if ids else None
        if wanted:
            index.highlighted = index.get_option_index(wanted)
        if redraw or wanted != self.current:
            self.show(wanted)
        self.refresh_header()

    def row(self, entry: Entry, width: int) -> Content:
        """One line: '11:30·project·author the first words', with the words in bright text."""
        details = [f"{entry.local:%H:%M}"]
        if self.project is None:
            details.append(entry.project)
        details.append(short_author(entry))
        row = Content.assemble(Content.styled("·".join(details), "$text-muted"), Content(f" {entry.headline}"))
        return line_to(row, width)

    @on(OptionList.OptionHighlighted, "#index")
    def highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id:
            self.show(event.option.id)

    def on_resize(self, event: Resize) -> None:
        self.call_after_refresh(self.rebuild)

    # ---- reading ------------------------------------------------------------

    def show(self, entry_id: str | None) -> None:
        meta = self.query_one("#meta", Static)
        body = self.query_one("#body", Static)
        links = self.query_one(Links)
        if entry_id is None:
            self.current = None
            meta.update(Content.styled(self.empty_message(), "$text-muted"))
            body.update("")
            links.clear_options()
            links.display = False
            return
        entry = self.book.by_id[entry_id]
        self.current = entry_id
        meta.update(self.meta_content(entry))
        body.update(self.body_content(entry))
        self.fill_links(entry)
        self.query_one(Reader).scroll_home(animate=False)

    def empty_message(self) -> str:
        if self.query_text:
            return f"Nothing matches “{self.query_text}”."
        return "No entries yet."

    def meta_content(self, entry: Entry) -> Content:
        """Date, project·author, ID, git and the like, then the type and tags; the entry text follows."""
        lines = [
            Content.styled(f"{entry.local:%A %-d %B %Y, %H:%M}", "bold"),
            Content.assemble(Content(entry.project), Content.styled("·", "$text-muted"), Content(entry.author)),
            Content.styled(entry.entry_id, "$text-muted"),
        ]
        if entry.git:
            lines.append(Content.styled(f"git {entry.git}", "$text-muted"))
        if entry.covers:
            lines.append(Content.styled(f"covers {entry.covers}", "$text-muted"))
        if entry.model and entry.model != entry.author:
            lines.append(Content.styled(f"model {entry.model}", "$text-muted"))
        kind = Content(current_type(entry.entry_type))  # what the entry is, then what it is about
        tags = Content.styled(" ".join(f"#{tag}" for tag in entry.tags), "$primary")
        lines.append(Content.assemble(kind, "  ", tags) if entry.tags else kind)
        return Content("\n").join(lines)

    def body_content(self, entry: Entry) -> Content:
        """The entry text, with references to other entries as links and search terms marked."""
        pieces: list[Content] = []
        text = entry.body.rstrip()
        last = 0
        for match in ID_RE.finditer(text):
            pieces.append(Content(text[last:match.start()]))
            ref = match.group(0)
            if ref in self.book.by_id:
                pieces.append(Content.from_markup(f"[@click=app.jump('{ref}')]{ref}[/]"))
            else:
                pieces.append(Content.styled(ref, "$text-muted"))
            last = match.end()
        pieces.append(Content(text[last:]))
        content = Content.assemble(*pieces)
        for term in self.query_text.split():
            content = content.highlight_regex(re.compile(re.escape(term), re.IGNORECASE), style="reverse")
        return content

    def fill_links(self, entry: Entry) -> None:
        links = self.query_one(Links)
        links.clear_options()
        outgoing = self.book.mentions.get(entry.entry_id, [])
        incoming = self.book.mentioned_by.get(entry.entry_id, [])
        width = self.query_one("#page").content_region.width or READ_WIDTH
        options: list[Option] = []
        for title, refs in (("Refers to", outgoing), ("Referenced by", incoming)):
            if not refs:
                continue
            if options:
                options.append(Option("", disabled=True))
            options.append(Option(Content.styled(title, "bold $primary"), disabled=True))
            options += [Option(self.link_row(ref, width), id=ref) for ref in refs]
        links.add_options(options)
        links.display = bool(options)

    def link_row(self, ref: str, width: int) -> Content:
        other = self.book.by_id[ref]
        when = f"{other.local.day:>2} {other.local:%b}"
        row = Content.assemble(Content.styled(f"{when}   ", "$text-muted"), Content(other.headline))
        return line_to(row, width)

    @on(OptionList.OptionSelected, "#links")
    def link_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.action_jump(event.option.id)

    # ---- actions ------------------------------------------------------------

    def action_read(self) -> None:
        if self.current:
            self.query_one(Reader).focus()

    def action_browse(self) -> None:
        self.query_one(Index).focus()

    def action_jump(self, entry_id: str, remember: bool = True) -> None:
        """Open another entry, widening the list if it is filtered out."""
        if entry_id not in self.book.by_id:
            return
        if remember and self.current and self.current != entry_id:
            self.history.append(self.current)
        if entry_id not in {entry.entry_id for entry in self.shown_entries}:
            target = self.book.by_id[entry_id]
            if self.project and target.project.casefold() != self.project.casefold():
                self.project = self.book.spelling(target.project)
            self.query_text = ""
            with self.prevent(Input.Changed):
                self.query_one("#search", Input).value = ""
            self.query_one("#clear-search").remove_class("shown")
            self.rebuild(select=entry_id)
        else:
            index = self.query_one(Index)
            index.highlighted = index.get_option_index(entry_id)
        self.show(entry_id)
        self.query_one(Reader).focus()
        self.refresh_footer()

    def action_back(self) -> None:
        if self.focused is self.query_one("#search", Input):
            return
        if self.history:
            self.action_jump(self.history.pop(), remember=False)
        else:
            self.bell()

    def action_search(self) -> None:
        self.query_one("#search", Input).focus()

    @on(Input.Changed, "#search")
    def search_changed(self, event: Input.Changed) -> None:
        self.query_text = event.value
        self.query_one("#clear-search", ButtonBar).set_class(bool(event.value), "shown")
        self.rebuild()

    def action_clear_search(self) -> None:
        self.query_one("#search", Input).value = ""

    @on(Input.Submitted, "#search")
    def search_done(self, event: Input.Submitted) -> None:
        self.query_one(Index).focus()

    # ---- writing ------------------------------------------------------------

    @property
    def composing(self) -> bool:
        switcher = self.query("#right")
        return bool(switcher) and switcher.first(ContentSwitcher).current == "composer"

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """While writing, letter keys belong to the form: only save, escape and ctrl+c act."""
        if self.composing:
            return action in {"save_entry", "escape", "force_quit", "focus_next", "focus_previous"}
        return action != "save_entry"

    def action_force_quit(self) -> None:
        self.exit()

    def action_new_entry(self) -> None:
        projects = self.book.projects()
        project = self.project or (projects[0][0] if projects else "")
        self.discard_armed = False
        self.query_one("#right", ContentSwitcher).current = "composer"
        self.query_one(Index).can_focus = False
        self.query_one("#search", Input).can_focus = False
        self.query_one(Composer).start(project, projects)
        self.refresh_footer()

    def close_composer(self) -> None:
        self.query_one("#right", ContentSwitcher).current = "reader"
        index = self.query_one(Index)
        index.can_focus = True
        self.query_one("#search", Input).can_focus = True
        index.focus()
        self.refresh_footer()

    def action_save_entry(self) -> None:
        composer = self.query_one(Composer)
        if notebook_dir().resolve() != self.book.root.resolve():
            composer.complain("notch's notebook is not the one shown here; not saved")
            return
        try:
            entry_id = add_entry(**composer.values(), author=self.author)
        except NotchError as exc:
            composer.complain(str(exc))
            return
        self.book = Notebook.load(self.book.root)
        new = self.book.by_id[entry_id]
        if self.project and new.project.casefold() != self.project.casefold():
            self.project = self.book.spelling(new.project)
        self.query_text = ""
        self.close_composer()
        self.rebuild(select=entry_id)
        self.notify("Notched.", timeout=2)

    def action_escape(self) -> None:
        if self.composing:
            if self.query_one(TextArea).text.strip() and not self.discard_armed:
                self.discard_armed = True
                self.query_one(Composer).complain("Press esc again to discard this entry.")
                return
            self.close_composer()
            return
        search = self.query_one("#search", Input)
        if self.focused is search or (search.value and self.focused is self.query_one(Index)):
            search.value = ""
            self.query_one(Index).focus()
        elif self.focused is not self.query_one(Index):
            self.action_browse()

    def action_pick_project(self) -> None:
        def chosen(name: str | None) -> None:
            if name is None:
                return
            self.project = name or None
            self.rebuild()
            self.query_one(Index).focus()

        self.push_screen(ProjectPicker(self.book.projects(), self.project), chosen)

    # ---- header and footer ---------------------------------------------------

    def refresh_header(self) -> None:
        where = escape(self.project or "All Projects")
        self.query_one("#where", ButtonBar).show([(Content.from_markup(f" [b]{where}[/b] "), "app.pick_project")])
        shown = len(self.shown_entries)
        self.query_one("#count", Static).update(f"{shown} {'Entry' if shown == 1 else 'Entries'}")

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        self.refresh_footer()

    def sync_key(self) -> tuple[str, str, str | None]:
        return ("r", "syncing…", None) if self.syncing else ("r", "sync", "app.sync")

    def refresh_footer(self) -> None:
        focused = self.focused
        right: list[tuple[str, str, str | None]] = []
        if self.composing:
            completing = isinstance(focused, ProjectInput) and focused.suggesting
            keys = [("ctrl+s", "save", "app.save_entry"), ("tab", "complete" if completing else "next field", None),
                    ("esc", "cancel", "app.escape")]
            if isinstance(focused, ProjectInput):
                keys.insert(0, ("↑↓", "choose project", None))
            elif isinstance(focused, TypePicker):
                keys.insert(0, ("←→", "choose type", None))
        elif isinstance(focused, Input):
            keys = [("", "type to filter", None), ("enter", "done", None), ("esc", "clear", "app.escape")]
        else:  # the list or the entry: the same keys work in both, so the same keys show
            keys = [("bksp", "back", "app.back")] if self.history and isinstance(focused, (Reader, Links)) else []
            keys += [("/", "search", "app.search"), ("p", "project", "app.pick_project"),
                     ("n", "new entry", "app.new_entry"), self.sync_key()]
            right = [("q", "quit", "app.quit")]
        items = []
        for key, label, action in keys + right:
            if action:  # a button: the key in the accent, the label in full text
                items.append((Content.from_markup(f" [b $primary]{escape(key)}[/] [$foreground]{escape(label)}[/] "), action))
            else:  # a hint: muted, and does nothing when clicked
                items.append((Content(f" {key} {label} " if key else f" {label} "), None))
        self.query_one("#footer", ButtonBar).show(items, right=len(right))


def set_terminal_title(title: str) -> None:
    """Name the terminal window or tab; most terminals honour OSC 0."""
    if sys.__stdout__ and sys.__stdout__.isatty():
        sys.__stdout__.write(f"\x1b]0;{title}\x07")
        sys.__stdout__.flush()


def main(author: str | None = None) -> int:
    try:
        root = notebook_dir()
    except NotchError as exc:
        print(f"notch: {exc}")
        return 1
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[22;0t")  # save the terminal's title, restored on exit
        set_terminal_title("Notch")
    try:
        NotchReader(root, author).run()
    finally:
        if sys.stdout.isatty():
            sys.stdout.write("\x1b[23;0t")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
