"""Notch reader: browse the notebook as a list of entries beside the entry being read.

Prototype. Read-only: it never writes to the notebook.
Run with: NB_DIR=<notebook> python -m notch.reader
"""

from __future__ import annotations

import datetime as dt
import re
import sys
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
from textual.events import DescendantFocus, Resize
from textual.markup import escape
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import ContentSwitcher, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .cli import (
    AGENT_AUTHORS, ENTRY_TYPE_DESCRIPTIONS, ID_RE, Entry, NotchError, add_entry, current_repo, iter_entries,
    local_today, notebook_dir, repo_projects,
)

READ_WIDTH = 80  # longest line in the entry pane, for comfortable reading

# Two themes, both wood: walnut (dark) and birch (light). Built in OKLCH around
# one warm hue (55-80°), with low chroma for large areas and a single, softened
# accent. No pure black or white. Body text is clear but below maximum contrast
# (WCAG ~12.5:1, APCA Lc 84-93); muted text and the accent stay at 4.5:1 or more
# on every background they appear on, the selection included.
# Roles: background, surface (bars, hover), panel (dividers, quiet selection),
# notch-selection (the focused row), foreground, text-muted, primary (the accent).
THEMES = [
    Theme(
        name="walnut",
        primary="#e2ae75",
        secondary="#b6a695",
        accent="#e2ae75",
        foreground="#e6dbc8",
        background="#1e1813",
        surface="#261f19",
        panel="#342a23",
        dark=True,
        variables={"text-muted": "#b6a695", "notch-selection": "#3f3224"},
    ),
    Theme(
        name="birch",
        primary="#964c20",
        secondary="#695749",
        accent="#964c20",
        foreground="#3b2b21",
        background="#f8f3e9",
        surface="#f0e8dc",
        panel="#e6dbca",
        dark=False,
        variables={"text-muted": "#695749", "notch-selection": "#e7d7c7"},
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

    @classmethod
    def load(cls, root: Path) -> "Notebook":
        book = cls(root)
        book.entries = list(reversed(iter_entries(root)))
        book.by_id = {entry.entry_id: entry for entry in book.entries}
        for entry in book.entries:
            seen: list[str] = []
            for found in ID_RE.findall(entry.body):
                if found in book.by_id and found != entry.entry_id and found not in seen:
                    seen.append(found)
            book.mentions[entry.entry_id] = seen
            for target in seen:
                book.mentioned_by.setdefault(target, []).append(entry.entry_id)
        return book

    def projects(self) -> list[tuple[str, int, dt.date]]:
        """Projects with their entry count and latest date, most recently active first."""
        info: dict[str, tuple[int, dt.date]] = {}
        for entry in self.entries:
            count, latest = info.get(entry.project, (0, entry.date))
            info[entry.project] = (count + 1, max(latest, entry.date))
        return sorted(((name, count, latest) for name, (count, latest) in info.items()), key=lambda row: row[2], reverse=True)


def matches(entry: Entry, terms: list[str]) -> bool:
    haystack = " ".join([entry.body, entry.author, entry.project, entry.entry_type, entry.entry_id, *entry.tags]).casefold()
    return all(term in haystack for term in terms)


AGENT_PREFIXES = ("claude", "gpt", "gemini", "codex", "llama", "mistral", "qwen", "deepseek")


def is_agent(entry: Entry) -> bool:
    author = entry.author.casefold()
    return bool(entry.model) or author in AGENT_AUTHORS or author.startswith(AGENT_PREFIXES)


def short_author(entry: Entry) -> str:
    """An agent by its family name (claude-sonnet-5-5 -> claude); a person by their name."""
    return entry.author.split("-")[0] if is_agent(entry) else entry.author


def line_to(content: Content, width: int) -> Content:
    return content.truncate(max(1, width), ellipsis=True)


class Index(OptionList):
    """The list of entries, grouped under day headings."""

    BINDINGS = [
        Binding("right", "app.read", show=False),
        Binding("enter", "app.read", show=False),  # a click only highlights, so the list keeps focus
    ]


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
    """The entry type as a row of words: ←→ or a click chooses."""

    TYPES = list(ENTRY_TYPE_DESCRIPTIONS)  # note, finding, result, todo, question, status
    BINDINGS = [Binding("left", "move(-1)", show=False), Binding("right", "move(1)", show=False)]
    value: reactive[str] = reactive("note")

    def render(self) -> Content:
        parts = []
        for name in self.TYPES:
            if name == self.value:
                parts.append(Content.styled(f" {name} ", "bold $foreground on $notch-selection"))
            else:
                parts.append(Content.from_markup(f"[@click=pick('{name}')] {name} [/]").stylize("$text-muted"))
        return Content(" ").join(parts)

    def action_move(self, step: int) -> None:
        self.value = self.TYPES[(self.TYPES.index(self.value) + step) % len(self.TYPES)]

    def action_pick(self, name: str) -> None:
        self.value = name
        self.focus()


class ProjectInput(Input):
    """The project field. Typing shows an existing project name in grey; tab takes it."""

    BINDINGS = [Binding("tab", "complete_or_next", show=False)]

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


class Composer(Vertical):
    """Writing a new entry: project, type and tags above the text."""

    def compose(self) -> ComposeResult:
        with Vertical(id="form"):
            yield Static(Content.styled("New entry", "bold $primary"), id="form-title")
            with Horizontal(classes="field"):
                yield Static("Project", classes="label")
                yield ProjectInput(id="f-project", compact=True)
            with Horizontal(classes="field"):
                yield Static("Type", classes="label")
                yield TypePicker(id="f-type")
            with Horizontal(classes="field"):
                yield Static("Tags", classes="label")
                yield Input(id="f-tags", placeholder="comma separated, optional", compact=True)
            yield TextArea(id="f-text", soft_wrap=True, tab_behavior="focus", show_line_numbers=False, compact=True)
            yield Static(id="f-status")

    def start(self, project: str, projects: list[str]) -> None:
        field = self.query_one("#f-project", Input)
        field.value = project
        field.suggester = SuggestFromList(projects, case_sensitive=False)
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
        options = [Option(self.row("All Projects", total, None), id="")]
        options += [Option(self.row(name, count, latest), id=name) for name, count, latest in self.projects]
        with Vertical(id="picker"):
            yield Static(Content.styled("Show project", "bold"), id="picker-title")
            yield OptionList(*options, id="picker-list")

    @staticmethod
    def row(name: str, count: int, latest: dt.date | None) -> Content:
        when = f"last {latest.day} {latest:%b}" if latest else ""
        return Content.assemble(
            Content(f"{name:<20}"),
            Content.styled(f"{count:>4} entries   {when}", "$text-muted"),
        )

    def on_mount(self) -> None:
        picker = self.query_one("#picker-list", OptionList)
        ids = [""] + [name for name, _, _ in self.projects]
        picker.highlighted = ids.index(self.current or "")

    @on(OptionList.OptionSelected)
    def chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id or "")

    def on_click(self, event) -> None:
        if event.widget is self:  # a click outside the box closes it
            self.dismiss(None)


class NotchReader(App[None]):
    TITLE = "notch"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: $background; color: $foreground; }

    /* Clickable text: no underline at rest, a soft block under the mouse. */
    #where, #footer {
        link-style: none;
        link-color: $foreground;
        link-background: transparent;
        link-style-hover: none;
        link-color-hover: $foreground;
        link-background-hover: $panel;
    }

    /* Text sits 2 columns from both edges of the list; the scrollbar's column counts as space. */
    #list-head { height: 1; margin: 1 0 0 0; padding: 0 2; }
    #where { width: 1fr; }
    #count { width: auto; color: $text-muted; }

    #main { height: 1fr; }

    #left { width: 42%; min-width: 36; border-right: vkey $panel; }
    #search { display: none; height: 1; border: none; margin: 1 2 0 2; padding: 0 0; background: $panel; color: $foreground; }
    #search.open { display: block; }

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
    OptionList > .option-list--option-hover { background: $surface; }
    OptionList > .option-list--option-highlighted { background: $panel; color: $foreground; text-style: none; }
    OptionList:focus > .option-list--option-highlighted { background: $notch-selection; color: $foreground; text-style: none; }

    Index { height: 1fr; padding: 1 0 1 1; }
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
    #form Input { width: 1fr; background: $surface; color: $foreground; padding: 0 1; }
    #form Input:focus { background: $panel; }
    #form Input > .input--placeholder, #form Input > .input--suggestion { color: $text-muted; }
    TypePicker { width: 1fr; height: 1; link-style: none; link-color: $text-muted; link-background-hover: $panel; link-color-hover: $foreground; link-style-hover: none; }
    TypePicker:focus { background: $surface; }
    #f-text { height: 1fr; margin-top: 1; padding: 1 2; background: $surface; color: $foreground; }
    #f-text:focus { background: $surface; }
    #f-text > .text-area--cursor-line { background: $surface; }
    #f-text > .text-area--cursor { background: $primary; color: $background; }
    #f-status { height: 1; margin-top: 1; }

    #footer { height: 1; padding: 0 2; background: $surface; color: $text-muted; }

    ProjectPicker { align: center middle; background: $background 70%; }
    #picker { width: 60; height: auto; max-height: 80%; padding: 1 3; background: $surface; border: round $panel; }
    #picker-list { height: auto; max-height: 20; margin-top: 1; padding: 0; background: $surface; }
    """

    BINDINGS = [
        Binding("q", "quit", show=False),
        Binding("ctrl+c", "force_quit", show=False, priority=True),
        Binding("slash", "search", show=False),
        Binding("p", "pick_project", show=False),
        Binding("t", "next_theme", show=False),
        Binding("backspace", "back", show=False),
        Binding("escape", "escape", show=False),
        Binding("n", "new_entry", show=False),
        Binding("ctrl+s", "save_entry", show=False, priority=True),
    ]

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.book = Notebook.load(root)
        self.project: str | None = self.default_project(root)
        self.query_text = ""
        self.current: str | None = None
        self.history: list[str] = []
        self.shown_entries: list[Entry] = []
        self.discard_armed = False

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return {"notch-selection": THEMES[0].variables["notch-selection"]}

    def default_project(self, root: Path) -> str | None:
        """The current repo's project, if it has entries; otherwise all projects."""
        try:
            repo = current_repo(root)
        except Exception:
            return None
        if repo is None:
            return None
        projects = repo_projects(self.book.entries, repo)
        return projects[0] if projects else None

    # ---- layout -------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="main"):
            with Vertical(id="left"):
                with Horizontal(id="list-head"):
                    yield Static(id="where")
                    yield Static(id="count")
                yield Input(placeholder="search", id="search")
                yield Index(id="index")
            with ContentSwitcher(id="right", initial="reader"):
                with Reader(id="reader"):
                    with Vertical(id="page"):
                        yield Static(id="meta")
                        yield Static(id="body")
                        yield Links(id="links")
                yield Composer(id="composer")
        yield Static(id="footer")

    def on_mount(self) -> None:
        for theme in THEMES:
            self.register_theme(theme)
        self.theme = "walnut"
        self.rebuild()
        self.query_one(Index).focus()

    # ---- list ---------------------------------------------------------------

    def filtered(self) -> list[Entry]:
        terms = self.query_text.casefold().split()
        return [
            entry for entry in self.book.entries
            if (self.project is None or entry.project.casefold() == self.project.casefold())
            and (not terms or matches(entry, terms))
        ]

    def rebuild(self, select: str | None = None) -> None:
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
        """Date, project·author, ID, git and the like, then tags; the entry text follows."""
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
        if entry.tags:
            lines.append(Content.styled(" ".join(f"#{tag}" for tag in entry.tags), "$primary"))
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
                self.project = target.project
            self.query_text = ""
            search = self.query_one("#search", Input)
            search.value = ""
            search.remove_class("open")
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
        search = self.query_one("#search", Input)
        search.add_class("open")
        search.focus()

    @on(Input.Changed, "#search")
    def search_changed(self, event: Input.Changed) -> None:
        self.query_text = event.value
        self.rebuild()

    @on(Input.Submitted, "#search")
    def search_done(self, event: Input.Submitted) -> None:
        if not event.value.strip():
            event.input.remove_class("open")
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
        search = self.query_one("#search", Input)
        search.remove_class("open")
        projects = [name for name, _, _ in self.book.projects()]
        project = self.project or (projects[0] if projects else "")
        self.discard_armed = False
        self.query_one("#right", ContentSwitcher).current = "composer"
        self.query_one(Index).can_focus = False
        self.query_one(Composer).start(project, projects)
        self.refresh_footer()

    def close_composer(self) -> None:
        self.query_one("#right", ContentSwitcher).current = "reader"
        index = self.query_one(Index)
        index.can_focus = True
        index.focus()
        self.refresh_footer()

    def action_save_entry(self) -> None:
        composer = self.query_one(Composer)
        if notebook_dir().resolve() != self.book.root.resolve():
            composer.complain("notch's notebook is not the one shown here; not saved")
            return
        try:
            entry_id = add_entry(**composer.values())
        except NotchError as exc:
            composer.complain(str(exc))
            return
        self.book = Notebook.load(self.book.root)
        new = self.book.by_id[entry_id]
        if self.project and new.project.casefold() != self.project.casefold():
            self.project = new.project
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
        if self.focused is search or (search.has_class("open") and self.focused is self.query_one(Index)):
            search.value = ""
            search.remove_class("open")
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

    def action_next_theme(self) -> None:
        names = [theme.name for theme in THEMES]
        self.theme = names[(names.index(self.theme) + 1) % len(names)] if self.theme in names else names[0]
        self.notify(f"theme: {self.theme}", timeout=1.5)

    # ---- header and footer ---------------------------------------------------

    def refresh_header(self) -> None:
        where = escape(self.project or "All Projects")
        self.query_one("#where", Static).update(Content.from_markup(f"[@click=app.pick_project()][b]{where}[/b][/]"))
        shown = len(self.shown_entries)
        self.query_one("#count", Static).update(f"{shown} entr{'y' if shown == 1 else 'ies'}")

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        self.refresh_footer()

    def refresh_footer(self) -> None:
        focused = self.focused
        if self.composing:
            completing = isinstance(focused, ProjectInput) and focused.suggesting
            keys = [("ctrl+s", "save", "app.save_entry"), ("tab", "complete" if completing else "next field", None),
                    ("esc", "cancel", "app.escape")]
        elif isinstance(focused, Input):
            keys = [("", "type to filter", None), ("enter", "done", None), ("esc", "clear", "app.escape")]
        elif isinstance(focused, (Reader, Links)):
            keys = [("↑↓", "scroll", None)]
            if self.history:
                keys.append(("bksp", "back", "app.back"))
            keys += [("n", "new entry", "app.new_entry"), ("q", "quit", "app.quit")]
        else:
            keys = [("↑↓", "browse", None), ("/", "search", "app.search"), ("p", "project", "app.pick_project"),
                    ("n", "new entry", "app.new_entry"), ("t", "theme", "app.next_theme"), ("q", "quit", "app.quit")]
        parts = []
        for key, label, action in keys:
            text = f"[b $foreground]{escape(key)}[/] {escape(label)}" if key else escape(label)
            parts.append(f"[@click={action}()] {text} [/]" if action else f" {text} ")
        self.query_one("#footer", Static).update(Content.from_markup("  ".join(parts)))


def set_terminal_title(title: str) -> None:
    """Name the terminal window or tab; most terminals honour OSC 0."""
    if sys.__stdout__ and sys.__stdout__.isatty():
        sys.__stdout__.write(f"\x1b]0;{title}\x07")
        sys.__stdout__.flush()


def main() -> int:
    try:
        root = notebook_dir()
    except NotchError as exc:
        print(f"notch: {exc}")
        return 1
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[22;0t")  # save the terminal's title, restored on exit
        set_terminal_title("Notch")
    try:
        NotchReader(root).run()
    finally:
        if sys.stdout.isatty():
            sys.stdout.write("\x1b[23;0t")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
