import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from notch import cli

REAL_GIT_CONTEXT = cli.git_context


class NotchCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.env = patch.dict(
            os.environ,
            {
                "NB_DIR": self.tmp.name,
                "NOTCH_AUTHOR": "andrew",
                "HOME": self.home.name,
                "USERPROFILE": self.home.name,  # Path.home() on Windows
                "CLAUDE_CONFIG_DIR": "",
                "CODEX_HOME": "",
                "XDG_CONFIG_HOME": str(Path(self.home.name) / ".config"),
                "XDG_CACHE_HOME": str(Path(self.home.name) / ".cache"),
                "NOTCH_NO_UPDATE_CHECK": "1",
                "NOTCH_MODEL": "",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git = patch.object(cli, "git_context", return_value=None)
        self.git.start()
        self.addCleanup(self.git.stop)
        self.zone = patch.object(cli, "local_tz", return_value=dt.timezone.utc)  # output must not depend on the host
        self.zone.start()
        self.addCleanup(self.zone.stop)

    def today_file(self, machine="luna"):
        return Path(self.tmp.name) / "entries" / machine / f"{cli.utc_today().isoformat()}.txt"

    def run_cli(self, *argv):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_quoted_entry_does_not_split_into_a_duplicate(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        first = cli.add_entry(project="skewGP", entry_type="note", tags="", entry="original")
        quoted = cli.iter_entries(root)[0].text
        second = cli.add_entry(project="skewGP", entry_type="note", tags="", entry=f"Quoting:\n{quoted}tail text")

        entries = list(cli.iter_entries(root))

        self.assertEqual([e.entry_id for e in entries], [first, second])
        self.assertIn(f"---\n> [", entries[1].text)
        self.assertTrue(entries[1].text.endswith("tail text\n"))

    def test_search_project_is_case_insensitive(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        (root / "2026-06-24.txt").write_text(
            "---\n[10:00] andrew | MicroStruct-20260624-luna-001 | MicroStruct | note | \nupper\n\n"
            "---\n[10:01] codex | microstruct-20260624-luna-001 | microstruct | note | \nlower\n",
            encoding="utf-8",
        )

        code, out, _ = self.run_cli("search", "--project", "MICROSTRUCT")

        self.assertEqual(code, 0)
        self.assertIn("upper", out)
        self.assertIn("lower", out)

    def test_add_reuses_most_used_project_spelling(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="MicroStruct", entry_type="note", tags="", entry="one")
        cli.add_entry(project="MicroStruct", entry_type="note", tags="", entry="two")

        code, out, err = self.run_cli("add", "--project", "microstruct", "--entry", "three")

        today = cli.utc_today().strftime("%Y%m%d")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), f"MicroStruct-{today}-luna-003")
        self.assertIn("using existing project name 'MicroStruct'", err)
        self.assertEqual([p for p, _ in cli.recent_projects(root)], ["MicroStruct"])

    def test_show_accepts_multiple_ids_and_lists_backlinks(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        first = cli.add_entry(project="skewGP", entry_type="todo", tags="", entry="check seeds")
        second = cli.add_entry(project="skewGP", entry_type="finding", tags="", entry=f"Seeds fine; closes {first}.")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry=f"Unrelated {first}0 lookalike.")

        code, out, _ = self.run_cli("show", first, second)

        self.assertEqual(code, 0)
        self.assertIn("check seeds", out)
        self.assertIn("Seeds fine", out)
        self.assertIn(f"-> referenced by: {second} (finding)\n", out)
        self.assertEqual(out.count("referenced by"), 1)

    def test_show_reports_missing_ids_after_printing_found_ones(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        entry_id = cli.add_entry(project="skewGP", entry_type="note", tags="", entry="present")

        code, out, err = self.run_cli("show", entry_id, "skewGP-20990101-luna-001")

        self.assertEqual(code, 2)
        self.assertIn("present", out)
        self.assertIn("entry not found: skewGP-20990101-luna-001", err)

    def test_search_brief_limit_and_all_words(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="alpha is bimodal\nsecond line")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="bimodal only")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="Bimodal ALPHA again\nmore detail")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="latest alpha bimodal")

        code, out, _ = self.run_cli("search", "bimodal", "alpha", "--brief", "--limit", "2")

        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("skewGP-", lines[0])
        self.assertEqual(lines[1], "  Bimodal ALPHA again")
        self.assertEqual(lines[3], "  latest alpha bimodal")
        self.assertNotIn("more detail", out)

    def test_since_accepts_iso_date(self):
        self.assertEqual(cli.parse_since("2026-11-16"), dt.date(2026, 11, 16))
        with self.assertRaises(cli.NotchError):
            cli.parse_since("last week")

    def test_add_writes_git_line_and_parser_reads_it(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        with patch.object(cli, "git_context", return_value="notch main@abc1234 dirty"):
            cli.add_entry(project="skewGP", entry_type="note", tags="", entry="headline\nbody")

        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("| skewGP | note | \ngit: notch main@abc1234 dirty\nheadline\n", text)
        entry = cli.iter_entries(root)[0]
        self.assertEqual(entry.git, "notch main@abc1234 dirty")
        self.assertEqual(entry.headline, "headline")
        self.assertEqual(entry.body, "headline\nbody")

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_git_context_reports_repo_branch_commit_and_dirty(self):
        repo = Path(self.tmp.name) / "work"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        (repo / "f.txt").write_text("a\n", encoding="utf-8")
        subprocess.run([*git, "add", "f.txt"], check=True)
        subprocess.run([*git, "commit", "-qm", "init"], check=True)
        sha = subprocess.run([*git, "rev-parse", "--short", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        notebook = Path(self.tmp.name)

        self.assertEqual(REAL_GIT_CONTEXT(notebook, cwd=repo), f"work main@{sha}")
        (repo / "f.txt").write_text("b\n", encoding="utf-8")
        self.assertEqual(REAL_GIT_CONTEXT(notebook, cwd=repo), f"work main@{sha} dirty")
        self.assertIsNone(REAL_GIT_CONTEXT(repo, cwd=repo))
        self.assertIsNone(REAL_GIT_CONTEXT(notebook, cwd=notebook))

    def test_add_generates_machine_scoped_ids(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")

        first = cli.add_entry(project="skewGP", entry_type="note", tags="exp3", entry="first")
        second = cli.add_entry(project="skewGP", entry_type="note", tags="exp3", entry="second")

        today = cli.utc_today().strftime("%Y%m%d")
        self.assertEqual(first, f"skewGP-{today}-luna-001")
        self.assertEqual(second, f"skewGP-{today}-luna-002")

    def test_parser_allows_markdown_rule_inside_entry(self):
        text = (
            "---\n"
            "[14:32] andrew | skewGP-20260624-luna-001 | skewGP | note | exp3\n"
            "before\n"
            "---\n"
            "after\n"
        )

        entries = cli.parse_entries(text, date=dt.date(2026, 6, 24), path=Path("x"))

        self.assertEqual(len(entries), 1)
        self.assertIn("---\nafter", entries[0].text)

    def test_parser_skips_invalid_hand_edited_tags(self):
        text = (
            "---\n"
            "[14:32] andrew | bad-20260624-luna-001 | bad | note | bad tag\n"
            "invalid\n"
            "---\n"
            "[14:33] andrew | good-20260624-luna-001 | good | note | ok\n"
            "valid\n"
        )

        entries = cli.parse_entries(text, date=dt.date(2026, 6, 24), path=Path("x"))

        self.assertEqual([entry.project for entry in entries], ["good"])

    def test_parser_skips_invalid_hand_edited_type(self):
        text = (
            "---\n"
            "[14:32] andrew | bad-20260624-luna-001 | bad | custom | tag\n"
            "invalid\n"
        )

        entries = cli.parse_entries(text, date=dt.date(2026, 6, 24), path=Path("x"))

        self.assertEqual(entries, [])

    def test_legacy_types_still_read_and_are_found_under_the_type_they_merged_into(self):
        self.write_day(
            "2026-01-05",
            ("one-20260105-luna-001", "result", "an old result"),
            ("one-20260105-luna-002", "question", "an old question"),
            ("one-20260105-luna-003", "finding", "a finding"),
            ("one-20260105-luna-004", "decision", "a decision"),
        )

        types = [entry.entry_type for entry in cli.iter_entries(Path(self.tmp.name))]
        self.assertEqual(types, ["result", "question", "finding", "decision"])  # kept as written
        _, findings, _ = self.run_cli("search", "--type", "finding", "--brief")
        self.assertIn("an old result", findings)
        self.assertIn("a finding", findings)
        self.assertNotIn("an old question", findings)
        _, todos, _ = self.run_cli("search", "--type", "question", "--brief")  # the old name still searches
        self.assertIn("an old question", todos)
        self.assertNotIn("a decision", todos)

    def test_add_saves_a_legacy_type_as_the_type_it_merged_into(self):
        (Path(self.tmp.name) / ".machine-id").write_text("luna\n", encoding="utf-8")

        code, _, err = self.run_cli("add", "--project", "one", "--type", "result", "--entry", "measured")
        self.assertEqual(code, 0)
        self.assertIn("type 'result' is now 'finding'", err)
        code, _, err = self.run_cli("add", "--project", "one", "--type", "decision", "--entry", "chosen")
        self.assertEqual((code, err), (0, ""))

        text = self.today_file().read_text(encoding="utf-8")
        self.assertIn("| one | finding |", text)
        self.assertIn("| one | decision |", text)
        self.assertNotIn("| result |", text)

    def test_add_rejects_an_unknown_type_and_names_the_current_ones(self):
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()) as err:
            cli.main(["add", "--project", "one", "--type", "custom", "--entry", "x"])

        self.assertIn("choose note, finding, decision, todo, status or digest", err.getvalue())
        self.assertNotIn("result", err.getvalue())

    def test_add_separates_entries_with_blank_line(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")

        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="first")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="second")

        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("first\n\n---\n", text)

    def test_parser_trims_inter_entry_spacer_from_entry_text(self):
        text = (
            "---\n"
            "[14:32] andrew | one-20260624-luna-001 | one | note | tag\n"
            "first\n"
            "\n"
            "---\n"
            "[14:33] andrew | two-20260624-luna-001 | two | note | tag\n"
            "second\n"
        )

        entries = cli.parse_entries(text, date=dt.date(2026, 6, 24), path=Path("x"))

        self.assertEqual(entries[0].text, "---\n[14:32] andrew | one-20260624-luna-001 | one | note | tag\nfirst\n")

    def test_show_prints_matching_entry(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        entry_id = cli.add_entry(project="skewGP", entry_type="finding", tags="exp3", entry="found it")

        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(["show", entry_id])

        self.assertEqual(code, 0)
        self.assertIn("found it", out.getvalue())

    def test_global_author_applies_to_add_subcommand(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")

        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(["--author", "gpt-5-codex", "add", "--project", "skewGP", "--entry", "from global"])

        self.assertEqual(code, 0)
        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("gpt-5-codex |", text)

    def test_add_message_alias_still_writes_entry(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")

        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(["add", "--project", "skewGP", "--message", "legacy inline text"])

        self.assertEqual(code, 0)
        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("legacy inline text", text)

    def test_add_reports_nb_dir_file_without_traceback(self):
        nb_file = Path(self.tmp.name) / "not-a-directory"
        nb_file.write_text("", encoding="utf-8")
        err = StringIO()

        with patch.dict(os.environ, {"NB_DIR": str(nb_file)}, clear=False), redirect_stderr(err):
            code = cli.main(["add", "--project", "skewGP", "--entry", "entry"])

        self.assertEqual(code, 2)
        self.assertIn("notch:", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_editor_failure_reports_without_traceback(self):
        err = StringIO()

        with patch.dict(os.environ, {"EDITOR": "false"}, clear=False), patch("sys.stdin.isatty", return_value=True), redirect_stderr(err):
            code = cli.main(["add", "--project", "skewGP"])

        self.assertEqual(code, 2)
        self.assertIn("editor exited with status", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_add_subcommand_author_overrides_global_author(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")

        out = StringIO()
        with redirect_stdout(out):
            code = cli.main([
                "--author",
                "gpt-5-codex",
                "add",
                "--project",
                "skewGP",
                "--author",
                "claude-opus-5-5",
                "--entry",
                "from subcommand",
            ])

        self.assertEqual(code, 0)
        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("claude-opus-5-5 |", text)

    def test_search_filters_metadata_tag(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="skewGP", entry_type="note", tags="exp3", entry="match")
        cli.add_entry(project="skewGP", entry_type="note", tags="other", entry="exp3 only in entry")

        out = StringIO()
        with redirect_stdout(out):
            code = cli.main(["search", "--tag", "exp3"])

        self.assertEqual(code, 0)
        self.assertIn("match", out.getvalue())
        self.assertNotIn("exp3 only in entry", out.getvalue())

    def test_search_tag_ignores_case_and_separator(self):
        root = Path(self.tmp.name)
        (root / "2026-06-24.txt").write_text(
            "---\n[10:00] andrew | one-20260624-luna-001 | one | note | nca_style\nunderscore\n\n"
            "---\n[10:01] andrew | one-20260624-luna-002 | one | note | NCA-Style\nmixed case\n\n"
            "---\n[10:02] andrew | one-20260624-luna-003 | one | note | nca\nother tag\n",
            encoding="utf-8",
        )

        code, out, _ = self.run_cli("search", "--tag", "nca-style")

        self.assertEqual(code, 0)
        self.assertIn("underscore", out)
        self.assertIn("mixed case", out)
        self.assertNotIn("other tag", out)

    def test_add_reuses_existing_tag_spelling_and_drops_repeats(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="one", entry_type="note", tags="nca-style", entry="first")
        cli.add_entry(project="one", entry_type="note", tags="nca-style", entry="second")

        cli.add_entry(project="one", entry_type="note", tags="NCA_style, nca-style, New_Tag, new-tag", entry="third")

        latest = list(cli.iter_entries(root))[-1]
        self.assertEqual(latest.tags, ("nca-style", "New_Tag"))

    def write_day(self, date, *entries):
        """Write raw entries, given as (id, type, body) or (id, type, extra_line, body), to a day file."""
        blocks = []
        for entry_id, entry_type, *rest in entries:
            extra = f"{rest[0]}\n" if len(rest) == 2 else ""
            blocks.append(f"---\n[10:00] andrew | {entry_id} | one | {entry_type} | exp\n{extra}{rest[-1]}\n")
        (Path(self.tmp.name) / f"{date}.txt").write_text("\n".join(blocks), encoding="utf-8")

    def digest_fixture(self):
        # 2026-W02 has a digest; 2026-W03 and 2026-W04 do not.
        self.write_day("2026-01-05", ("one-20260105-luna-001", "finding", "week two finding"))
        self.write_day(
            "2026-01-12",
            ("one-20260112-luna-001", "result", "week three result"),
            ("one-20260112-luna-002", "digest", "covers: 2026-W02",
             "Digest one 2026-W02: found the thing (one-20260105-luna-001).\nState:\n- stable"),
        )
        self.write_day("2026-01-19", ("one-20260119-luna-001", "todo", "week four todo"))

    def test_add_digest_writes_covers_line_without_git(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        self.write_day("2026-01-05", ("one-20260105-luna-001", "finding", "week two finding"))

        with patch.object(cli, "git_context", return_value="repo main@abc1234"):
            cli.add_entry(project="one", entry_type="digest", tags="", covers="2026-W02",
                          entry="Digest one 2026-W02: found it (one-20260105-luna-001).")

        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("| one | digest | \ncovers: 2026-W02\nDigest one", text)
        self.assertNotIn("git:", text)
        digest = list(cli.iter_entries(root))[-1]
        self.assertEqual(digest.covers, "2026-W02")
        self.assertTrue(digest.body.startswith("Digest one 2026-W02"))

    def test_add_digest_validates_week_and_citations(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        self.write_day("2026-01-05", ("one-20260105-luna-001", "finding", "week two finding"))
        add = lambda **kw: cli.add_entry(project="one", entry_type="digest", tags="", **kw)

        with self.assertRaisesRegex(cli.NotchError, "need --covers"):
            add(entry="Digest")
        with self.assertRaisesRegex(cli.NotchError, "not over yet"):
            add(entry="Digest", covers=cli.format_week(cli.utc_today()))
        with self.assertRaisesRegex(cli.NotchError, "unknown entry IDs: one-20260105-luna-009"):
            add(entry="Digest (one-20260105-luna-001, one-20260105-luna-009)", covers="2026-W02")
        with self.assertRaisesRegex(cli.NotchError, "only for --type digest"):
            cli.add_entry(project="one", entry_type="note", tags="", entry="x", covers="2026-W02")

    def test_catchup_prints_digest_recent_entries_and_undigested_weeks(self):
        self.digest_fixture()

        code, out, _ = self.run_cli("catchup", "ONE")

        self.assertEqual(code, 0)
        self.assertIn("== Latest digest: 2026-W02 ==", out)
        self.assertIn("State:\n- stable", out)
        self.assertIn("== Entries since 2026-01-12: 2 ==", out)
        self.assertIn("  week three result", out)
        self.assertIn("  week four todo", out)
        self.assertNotIn("week two finding", out)
        self.assertIn("== Undigested weeks: 2026-W03 (1 entry), 2026-W04 (1 entry) ==", out)
        self.assertIn("`notch digest-prep one 2026-W03`", out)
        self.assertIn("== Tags in use:", out)

        code, out, _ = self.run_cli("catchup", "one", "--limit", "1")
        self.assertIn("(1 older entry not listed; notch search --project one --since 2026-01-12 --brief)", out)
        self.assertNotIn("week three result", out)

    def test_digest_prep_requires_week_order_and_prints_material(self):
        self.digest_fixture()

        code, _, err = self.run_cli("digest-prep", "one", "2026-W04")
        self.assertEqual(code, 2)
        self.assertIn("digest earlier weeks first (2026-W03)", err)

        code, out, _ = self.run_cli("digest-prep", "one", "2026-W03")
        self.assertEqual(code, 0)
        self.assertIn("DIGEST TASK: one 2026-W03 (2026-01-12 to 2026-01-18), 1 entry", out)
        self.assertIn("Digest one 2026-W03: <the week's bottom line", out)
        self.assertIn("notch add --project one --type digest --covers 2026-W03", out)
        self.assertIn("== Previous digest ==\n---\n[2026-01-12 10:00] andrew | one-20260112-luna-002", out)
        self.assertIn("week three result", out)
        self.assertNotIn("week four todo", out)

    def test_add_reads_entry_from_stdin_and_reports_digest_length(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        self.write_day("2026-01-05", ("one-20260105-luna-001", "finding", "week two finding"))
        text = "Digest one 2026-W02: it's \"quoted\" (one-20260105-luna-001).\n"

        with patch("sys.stdin", StringIO(text)):
            code, out, err = self.run_cli("add", "-p", "one", "-t", "digest", "--covers", "2026-W02", "--entry", "-")

        self.assertEqual(code, 0)
        self.assertEqual(list(cli.iter_entries(root))[-1].body, text.strip())
        self.assertIn(f"digest is {len(text.strip()) - len('one-20260105-luna-001')} characters without cited IDs", err)

    def test_digest_prep_warns_about_mixed_project_spellings(self):
        self.write_day(
            "2026-01-05",
            ("one-20260105-luna-001", "finding", "lower"),
        )
        (Path(self.tmp.name) / "2026-01-06.txt").write_text(
            "---\n[10:00] andrew | One-20260106-luna-001 | One | note | \nupper\n", encoding="utf-8"
        )

        code, out, _ = self.run_cli("digest-prep", "one", "2026-W02")

        self.assertEqual(code, 0)
        self.assertIn("more than one project spelling (One, one)", out)

    def test_info_shows_notebook_location_and_update_reminder(self):
        out = StringIO()

        with redirect_stdout(out):
            code = cli.main(["info"])

        self.assertEqual(code, 0)
        self.assertIn(f"Notebook dir: {self.tmp.name}", out.getvalue())
        self.assertIn("Update with:  notch update", out.getvalue())
        self.assertIn("Notch is not set up on this machine", out.getvalue())

    def test_update_check_reports_no_update(self):
        out = StringIO()

        cli.save_config({"name": "andrew"})
        with (
            patch("notch.cli.local_update_check", return_value=None),
            patch.object(cli.shutil, "which", return_value=None),
            redirect_stdout(out),
        ):
            code = cli.main(["update", "--check"])
            old_name = cli.main(["update-check"])

        self.assertEqual((code, old_name), (0, 0))
        self.assertIn("notch is up to date.", out.getvalue())

    def test_local_update_check_uses_cwd_source_checkout(self):
        source = Path(self.tmp.name)
        (source / "src" / "notch").mkdir(parents=True)
        (source / "pyproject.toml").write_text("[project]\nname = \"notch\"\n", encoding="utf-8")
        (source / "src" / "notch" / "cli.py").write_text("# newer\n", encoding="utf-8")

        with patch("notch.cli.Path.cwd", return_value=source):
            with patch("notch.cli.notch_distribution", return_value=object()):
                with patch("notch.cli.local_source_dir", return_value=Path("/installed/notch")):
                    with patch("notch.cli.installed_at_time", return_value=1.0):
                        with patch("notch.cli.source_updated_time", return_value=2.0):
                            update = cli.local_update_check()

        self.assertIsNotNone(update)
        self.assertEqual(update.source_dir.resolve(), source.resolve())

    def test_tui_requires_tty(self):
        err = StringIO()

        with patch("sys.stdin.isatty", return_value=False), redirect_stderr(err):
            code = cli.main(["tui"])

        self.assertEqual(code, 2)
        self.assertIn("tui requires an interactive terminal", err.getvalue())

    def test_default_command_opens_tui(self):
        with patch("notch.cli.offer_update", return_value=False), patch(
            "notch.cli.interactive_terminal", return_value=True
        ):
            with patch("notch.cli.cmd_tui", return_value=17) as cmd_tui:
                code = cli.main([])

        self.assertEqual(code, 17)
        cmd_tui.assert_called_once()

    def test_tui_opens_the_reader_with_the_given_author(self):
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True):
            with patch("notch.reader.main", return_value=0) as run_reader:
                code = cli.main(["--author", "claude-opus-5-5", "tui"])

        self.assertEqual(code, 0)
        run_reader.assert_called_once_with(author="claude-opus-5-5")

    def test_default_command_without_terminal_prints_help(self):
        with patch("notch.cli.interactive_terminal", return_value=False), patch("notch.cli.cmd_tui") as cmd_tui:
            code, out, _ = self.run_cli()

        self.assertEqual(code, 0)
        self.assertIn("catchup", out)
        cmd_tui.assert_not_called()

    def test_add_without_terminal_reads_stdin_instead_of_editor(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        with patch.dict(os.environ, {"EDITOR": "false"}, clear=False), patch("sys.stdin", StringIO("")):
            code, _, err = self.run_cli("add", "-p", "one")
        self.assertEqual(code, 2)
        self.assertIn("no entry text", err)

        with patch("sys.stdin", StringIO("piped text\n")):
            code, _, _ = self.run_cli("add", "-p", "one")
        self.assertEqual(code, 0)
        self.assertEqual(cli.iter_entries(root)[0].body, "piped text")

    def test_add_notes_new_project(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="alpha", entry_type="note", tags="", entry="first")

        _, _, err = self.run_cli("add", "-p", "alhpa", "--entry", "typo")
        self.assertIn("started new project 'alhpa' (recent: alpha)", err)
        _, _, err = self.run_cli("add", "-p", "ALPHA", "--entry", "same project")
        self.assertNotIn("started new project", err)

    def test_imports_without_posix_only_modules(self):
        # Windows has no termios, tty, or fcntl; notch must still start there.
        code = "import sys\nfor name in ('termios', 'tty', 'fcntl'): sys.modules[name] = None\nimport notch.cli"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_git_runs_without_prompts_unless_at_a_terminal(self):
        with patch.dict(os.environ, {"SSH_ASKPASS": "/usr/bin/ksshaskpass"}), patch.object(cli.subprocess, "run") as run:
            cli.run_git(Path(self.tmp.name), "fetch")
            options = run.call_args.kwargs
            self.assertEqual(options["stdin"], subprocess.DEVNULL)
            self.assertTrue(options["start_new_session"])
            self.assertEqual(options["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(options["env"]["GCM_INTERACTIVE"], "never")
            self.assertNotIn("SSH_ASKPASS", options["env"])
            with patch.object(cli, "interactive_git", True):
                cli.run_git(Path(self.tmp.name), "fetch")
            self.assertNotIn("start_new_session", run.call_args.kwargs)

    def test_unset_machine_offers_setup_and_writes_nothing(self):
        home = Path(self.home.name)
        with patch.dict(os.environ, {"NB_DIR": ""}):
            code, out, _ = self.run_cli("catchup", "someproject")
            self.assertEqual(code, 0)
            self.assertIn("Notch is not set up on this machine", out)
            self.assertNotIn("No notch project", out)
            code, _, err = self.run_cli("add", "-p", "one", "--entry", "x")
            self.assertEqual(code, 2)
            self.assertIn("not set up", err)
        self.assertFalse((home / "Documents" / "notch-notebook").exists())

    def test_ignore_all_stops_offering_new_repos(self):
        with patch.object(cli, "current_repo", return_value=("widget", "widget")):
            code, out, _ = self.run_cli("catchup")
            self.assertIn("Ask the user once", out)
            self.run_cli("ignore", "--all")
            code, out, _ = self.run_cli("catchup")
            self.assertEqual(code, 0)
            self.assertIn("No notch project for repo widget", out)
            self.assertNotIn("Ask the user", out)
            self.run_cli("ignore", "--all", "--undo")
            code, out, _ = self.run_cli("catchup")
            self.assertIn("Ask the user once", out)

    def test_agents_must_name_their_model_as_author(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "NOTCH_AUTHOR"}
        with patch.dict(os.environ, {**env, "CLAUDECODE": "1"}, clear=True), patch("sys.stdin", StringIO("")):
            code, _, err = self.run_cli("add", "-p", "one", "--entry", "x")
            self.assertEqual(code, 2)
            self.assertIn("who is writing? Pass --author", err)
            code, _, err = self.run_cli("add", "-p", "one", "--author", "claude", "--entry", "x")
            self.assertEqual(code, 2)
            self.assertIn("'claude' names a product, not a model", err)
            code, out, err = self.run_cli("add", "-p", "one", "--author", "claude-opus-5-5", "--entry", "x")
            self.assertEqual(code, 0, err)
            # Instructions written before 0.4 pass the product and the model separately.
            code, out, err = self.run_cli("add", "-p", "one", "--author", "claude", "--model", "Claude Opus 5.5", "--entry", "y")
            self.assertEqual(code, 0, err)
        entries = cli.iter_entries(root)
        self.assertEqual([(entry.author, entry.model) for entry in entries], [("claude-opus-5-5", None)] * 2)
        with patch.dict(os.environ, {**env, "NOTCH_AUTHOR": "Andrew"}, clear=True):
            self.assertEqual(cli.resolve_author(None, None), ("Andrew", None))

    def test_search_caps_full_output_but_not_brief(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        for idx in range(cli.SEARCH_FULL_LIMIT + 5):
            cli.add_entry(project="one", entry_type="note", tags="", entry=f"entry {idx:02d}")

        _, out, _ = self.run_cli("search", "-p", "one")
        self.assertTrue(out.startswith(f"(showing the {cli.SEARCH_FULL_LIMIT} most recent of 25 matches;"))
        self.assertNotIn("entry 04\n", out)
        self.assertIn("entry 24\n", out)

        _, out, _ = self.run_cli("search", "-p", "one", "--brief")
        self.assertEqual(out.count("\n  entry "), 25)

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_interactive_defaults_to_project_from_repository_subdirectory(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        checkout = root / "checkout"
        subprocess.run(["git", "init", "-q", str(checkout)], check=True)
        subprocess.run(
            ["git", "-C", str(checkout), "remote", "add", "origin", "/repositories/instrumentation.git"],
            check=True,
        )
        subdirectory = checkout / "src"
        subdirectory.mkdir()
        with patch.object(cli, "git_context", return_value="instrumentation main@abc1234"):
            cli.add_entry(project="calibration", entry_type="note", tags="", entry="record the measurements")
        cli.add_entry(project="documentation", entry_type="note", tags="", entry="review the manual")

        with chdir(subdirectory):
            with patch.object(cli, "prompt_key", return_value=""), redirect_stdout(StringIO()):
                self.assertEqual(cli.select_project(root), "calibration")

    def test_update_installs_from_the_source_then_refreshes_agents_quietly(self):
        source = Path(self.tmp.name)
        update = cli.UpdateCheck(source_dir=source, installed_at=1.0, source_updated_at=2.0)
        (source / "pyproject.toml").write_text('[project]\nname = "notch"\nversion = "9.9.9"\n', encoding="utf-8")
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            out = "notch 9.9.9\n" if command[1:] == ["--version"] else ""
            return subprocess.CompletedProcess(command, 0, out, "")

        out = StringIO()
        with patch("notch.cli.local_update_check", return_value=update), patch.object(cli.subprocess, "run", run), \
                patch.object(cli.shutil, "which", return_value="/bin/notch"), redirect_stdout(out):
            code = cli.main(["update"])

        self.assertEqual(code, 0)
        self.assertEqual(calls[0], ["uv", "tool", "install", "--force", "--reinstall-package", "notch", str(source)])
        self.assertIn(["/bin/notch", "setup", "--agents-only"], calls)
        self.assertIn("→ 9.9.9", out.getvalue())
        self.assertIn("Agent skills refreshed.", out.getvalue())
        self.assertNotIn("How notch works", out.getvalue())

    def test_plain_notch_offers_the_update_then_opens_the_new_reader(self):
        update = cli.Update("notch 9.9.9", "b" * 40)
        with patch("notch.cli.available_update", return_value=update), \
                patch("notch.cli.interactive_terminal", return_value=True), \
                patch("notch.cli.prompt_yes_no", return_value=True) as ask, \
                patch("notch.cli.run_update", return_value=0) as run_update, \
                patch("notch.cli.reopen_notch", return_value=0) as reopen, \
                patch("notch.cli.cmd_tui") as cmd_tui, redirect_stdout(StringIO()):
            code = cli.main([])

        self.assertEqual(code, 0)
        self.assertEqual(ask.call_args.kwargs, {"default": True})
        run_update.assert_called_once_with(update)
        reopen.assert_called_once()
        cmd_tui.assert_not_called()

    def test_declining_opens_the_reader_and_is_not_asked_again_for_that_update(self):
        update = cli.Update("notch 9.9.9", "b" * 40)
        out = StringIO()
        with patch("notch.cli.available_update", return_value=update), \
                patch("notch.cli.interactive_terminal", return_value=True), \
                patch("notch.cli.prompt_yes_no", return_value=False) as ask, \
                patch("notch.cli.cmd_tui", return_value=42), redirect_stdout(out):
            first = cli.main([])
            second = cli.main([])
            self.assertIsNone(cli.user_update_notice())  # the open reader does not nag either

        self.assertEqual((first, second), (42, 42))
        self.assertEqual(ask.call_count, 1)
        self.assertIn("Notch 9.9.9 is available.", out.getvalue())

    def test_recent_projects_uses_last_entry_order(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="alpha", entry_type="note", tags="", entry="first")
        cli.add_entry(project="beta", entry_type="note", tags="", entry="second")
        cli.add_entry(project="alpha", entry_type="note", tags="", entry="third")

        self.assertEqual([project for project, _ in cli.recent_projects(root)], ["alpha", "beta"])

    def test_interactive_reprompts_invalid_new_project(self):
        out = StringIO()
        err = StringIO()
        with patch("builtins.input", side_effect=["0", "bad project", "good-project", "", "", ""]), redirect_stdout(out), redirect_stderr(err):
            with patch("notch.cli.read_entry_from_terminal", return_value="entry"):
                code = cli.main(["cli"])

        self.assertEqual(code, 0)
        self.assertIn("project must use only", err.getvalue())

    def test_interactive_validates_tags_before_entry(self):
        out = StringIO()
        err = StringIO()
        with patch("builtins.input", side_effect=["0", "good-project", "", "bad tag"]), redirect_stdout(out), redirect_stderr(err):
            with patch("notch.cli.read_entry_from_terminal") as entry:
                code = cli.main(["cli"])

        self.assertEqual(code, 2)
        self.assertIn("tag must use only", err.getvalue())
        entry.assert_not_called()

    def test_interactive_accepts_global_author(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")

        out = StringIO()
        with patch("builtins.input", side_effect=["0", "skewGP", "", "agent", ""]), redirect_stdout(out):
            with patch("notch.cli.read_entry_from_terminal", return_value="agent note"):
                code = cli.main(["--author", "codex", "cli"])

        self.assertEqual(code, 0)
        self.assertIn("skewGP-", out.getvalue())
        self.assertIn("[", (self.today_file()).read_text(encoding="utf-8"))
        self.assertIn("codex |", (self.today_file()).read_text(encoding="utf-8"))

    def test_interactive_selects_existing_project_and_type(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        cli.add_entry(project="skewGP", entry_type="note", tags="", entry="existing")

        out = StringIO()
        with patch("builtins.input", side_effect=["1", "2", "exp3", ""]), redirect_stdout(out):
            with patch("notch.cli.read_entry_from_terminal", return_value="found"):
                code = cli.main(["cli"])

        self.assertEqual(code, 0)
        text = (self.today_file()).read_text(encoding="utf-8")
        self.assertIn("| skewGP | finding | exp3", text)

    def test_read_entry_from_terminal_ends_on_dot_line(self):
        out = StringIO()
        with patch("builtins.input", side_effect=["first", "", "second", "."]), redirect_stdout(out):
            entry = cli.read_entry_from_terminal()

        self.assertEqual(entry, "first\n\nsecond")

    def test_interactive_can_cancel_at_preview(self):
        out = StringIO()
        with patch("builtins.input", side_effect=["0", "skewGP", "", "agent", "n"]), redirect_stdout(out):
            with patch("notch.cli.read_entry_from_terminal", return_value="agent note"):
                code = cli.main(["cli"])

        self.assertEqual(code, 1)
        self.assertEqual(list(Path(self.tmp.name).glob("*.txt")), [])

    def test_escape_cancels_key_prompt(self):
        out = StringIO()
        with patch("notch.cli.interactive_terminal", return_value=True), redirect_stdout(out):
            with patch("notch.cli.read_char", return_value="\x1b"):
                with self.assertRaises(cli.Cancelled):
                    cli.prompt_key("Choice", valid_keys=["1"])

    def test_ctrl_c_cancels_key_prompt(self):
        out = StringIO()
        with patch("notch.cli.interactive_terminal", return_value=True), redirect_stdout(out):
            with patch("notch.cli.read_char", return_value="\x03"):
                with self.assertRaises(KeyboardInterrupt):
                    cli.prompt_key("Choice", valid_keys=["1"])

    def test_escape_cancels_line_prompt(self):
        out = StringIO()
        with patch("notch.cli.interactive_terminal", return_value=True), redirect_stdout(out):
            with patch("notch.cli.read_char", return_value="\x1b"):
                with self.assertRaises(cli.Cancelled):
                    cli.prompt("Tags")

    def test_eof_cancels_cleanly(self):
        out = StringIO()
        with patch("builtins.input", side_effect=EOFError), redirect_stdout(out):
            code = cli.main(["cli"])

        self.assertEqual(code, 130)
        self.assertIn("cancelled", out.getvalue())


if __name__ == "__main__":
    unittest.main()


GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


class SharedNotebookTests(unittest.TestCase):
    """Per-machine files, UTC, model lines, digests, sync, setup, and migration."""

    run_cli = NotchCliTests.run_cli
    today_file = NotchCliTests.today_file
    write_day = NotchCliTests.write_day
    digest_fixture = NotchCliTests.digest_fixture

    def setUp(self):
        NotchCliTests.setUp(self)
        self.git_env = patch.dict(os.environ, GIT_ENV)
        self.git_env.start()
        self.addCleanup(self.git_env.stop)

    def add(self, **kw):
        kw.setdefault("project", "one")
        kw.setdefault("entry_type", "note")
        kw.setdefault("tags", "")
        kw.setdefault("entry", "text")
        return cli.add_entry(**kw)

    def test_add_writes_to_machine_folder_and_reads_old_layout_too(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        (root / "2026-01-05.txt").write_text("---\n[09:00] andrew | one-20260105-old-001 | one | note | \nold\n")
        (root / "entries" / "sol").mkdir(parents=True)
        (root / "entries" / "sol" / "2026-01-05.txt").write_text(
            "---\n[08:00] sam | one-20260105-sol-001 | one | note | \nfrom sol\n"
        )

        entry_id = self.add(entry="new")

        self.assertTrue(entry_id.startswith(f"one-{cli.utc_today():%Y%m%d}-luna-"))
        self.assertIn("new", self.today_file().read_text(encoding="utf-8"))
        bodies = [entry.body for entry in cli.iter_entries(root)]
        self.assertEqual(bodies, ["from sol", "old", "new"])  # sorted by date, then time

    def test_add_uses_utc_time(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        fixed = cli.dt.datetime(2026, 3, 1, 23, 30, tzinfo=cli.dt.timezone.utc)
        with patch.object(cli, "utc_now", return_value=fixed):
            entry_id = self.add()
        self.assertEqual(entry_id, "one-20260301-luna-001")
        self.assertIn("[23:30] andrew", (root / "entries" / "luna" / "2026-03-01.txt").read_text(encoding="utf-8"))

    def test_entries_are_shown_in_local_time(self):
        root = Path(self.tmp.name)
        (root / "entries" / "luna").mkdir(parents=True)
        (root / "entries" / "luna" / "2026-03-02.txt").write_text(
            "---\n[04:30] andrew | one-20260302-luna-001 | one | note | \nlate night\n", encoding="utf-8"
        )
        (root / "2026-03-01.txt").write_text(  # notch 0.1 layout: written in local time already
            "---\n[20:00] andrew | one-20260301-old-001 | one | note | \nevening\n", encoding="utf-8"
        )
        mountain = dt.timezone(dt.timedelta(hours=-7))
        now = dt.datetime(2026, 3, 2, 5, 0, tzinfo=dt.timezone.utc)  # 22:00 on 03-01 in UTC-7
        with patch.object(cli, "local_tz", return_value=mountain), patch.object(cli, "utc_now", return_value=now):
            _, shown, _ = self.run_cli("show", "one-20260302-luna-001")
            _, today, _ = self.run_cli("today")
            _, since, _ = self.run_cli("search", "--since", "2026-03-01", "--brief")
            _, recent, _ = self.run_cli("search", "--since", "0d", "--brief")
            _, projects, _ = self.run_cli("projects")

        self.assertIn("[2026-03-01 21:30] andrew | one-20260302-luna-001", shown)
        self.assertIn("late night", today)
        self.assertIn("evening", today)
        self.assertIn("[2026-03-01 20:00] andrew | one-20260301-old-001", since)
        self.assertIn("one-20260302-luna-001", recent)
        self.assertIn("last 2026-03-01", projects)
        stored = (root / "entries" / "luna" / "2026-03-02.txt").read_text(encoding="utf-8")
        self.assertIn("[04:30] andrew", stored)  # display only; files keep UTC

    def test_model_line_round_trips(self):
        root = Path(self.tmp.name)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        with patch.object(cli, "git_context", return_value="repo main@abc1234"):
            self.add(entry="headline", model="claude-opus-5-5")
        entry = cli.iter_entries(root)[0]
        self.assertEqual((entry.git, entry.model, entry.body), ("repo main@abc1234", "claude-opus-5-5", "headline"))
        self.assertIn("git: repo main@abc1234\nmodel: claude-opus-5-5\nheadline", entry.text)
        with self.assertRaisesRegex(cli.NotchError, "model must use"):
            self.add(model="bad model")

        code, _, err = self.run_cli("add", "-p", "one", "--author", "andrew", "--model", "local-llm-7b", "--entry", "x")
        self.assertEqual(code, 0, err)
        self.assertEqual(cli.iter_entries(root)[-1].model, "local-llm-7b")  # kept when the author is not a product

    def test_digest_waits_for_grace_period(self):
        self.digest_fixture()  # W03 = 2026-01-12..18
        with patch.object(cli, "utc_today", return_value=cli.dt.date(2026, 1, 20)):  # Tuesday after W03
            entries = cli.iter_entries(Path(self.tmp.name))
            self.assertEqual(cli.undigested_weeks(entries), [])
            with self.assertRaisesRegex(cli.NotchError, "can be digested from 2026-01-21"):
                cli.require_closed_week("2026-W03")
        with patch.object(cli, "utc_today", return_value=cli.dt.date(2026, 1, 21)):
            self.assertEqual(cli.undigested_weeks(cli.iter_entries(Path(self.tmp.name))), ["2026-W03"])

    def test_second_digest_for_a_week_needs_replace(self):
        self.digest_fixture()  # W02 already has a digest
        (Path(self.tmp.name) / ".machine-id").write_text("luna\n", encoding="utf-8")
        text = "Digest one 2026-W02: again (one-20260105-luna-001)."
        with self.assertRaisesRegex(cli.NotchError, "already has a digest .*--replace"):
            self.add(entry_type="digest", covers="2026-W02", entry=text)
        self.add(entry_type="digest", covers="2026-W02", entry=text, replace=True)

    def test_min_version_blocks_writes(self):
        root = Path(self.tmp.name)
        (root / "notch.toml").write_text('min_version = "99.0.0"\n', encoding="utf-8")
        with self.assertRaisesRegex(cli.NotchError, "needs notch 99.0.0 or newer"):
            self.add()

    def test_migrate_splits_old_files_by_machine(self):
        root = Path(self.tmp.name)
        (root / "2026-01-05.txt").write_text(
            "---\n[09:00] andrew | one-20260105-luna-001 | one | note | \nfirst\n\n"
            "---\n[09:30] sam | my-proj-20260105-sol-ab12-001 | my-proj | finding | x\nsecond\n---\nnot a boundary\n\n"
            "---\n[10:00] andrew | one-20260105-luna-002 | one | bogus | \nbad type kept\n"
        )
        before = [entry.entry_id for entry in cli.iter_entries(root)]

        code, out, _ = self.run_cli("migrate")

        self.assertEqual(code, 0, out)
        self.assertFalse((root / "2026-01-05.txt").exists())
        luna = (root / "entries" / "luna" / "2026-01-05.txt").read_text(encoding="utf-8")
        sol = (root / "entries" / "sol-ab12" / "2026-01-05.txt").read_text(encoding="utf-8")
        self.assertIn("bad type kept", luna)
        self.assertIn("second\n---\nnot a boundary", sol)
        self.assertEqual(sorted(entry.entry_id for entry in cli.iter_entries(root)), sorted(before))
        self.assertIn("nothing to migrate", self.run_cli("migrate")[1])

    def test_catchup_finds_repo_project_or_asks(self):
        self.write_day("2026-01-05", ("one-20260105-luna-001", "finding", "git: Repo main@abc1234", "from repo"))
        with patch.object(cli, "current_repo", return_value=("repo", "repo-clone")):
            code, out, _ = self.run_cli("catchup")
            self.assertEqual(code, 0)
            self.assertIn("from repo", out)
            self.assertEqual(cli.repo_default_project(Path(self.tmp.name)), "one")
        with patch.object(cli, "current_repo", return_value=("other", "other")):
            code, out, _ = self.run_cli("catchup")
            self.assertIn("== No notch project for repo other ==", out)
            self.assertIn("notch ignore", out)
            code, _, err = self.run_cli("add", "--entry", "x")
            self.assertEqual(code, 2)
            self.assertIn("nothing is logged from repo other", err)
            self.run_cli("ignore")
            code, out, _ = self.run_cli("catchup")
            self.assertIn("logging is off for repo other", out)
            self.run_cli("ignore", "--undo")
            self.assertIn("No notch project", self.run_cli("catchup")[1])

    def test_projects_lists_repos_and_authors(self):
        self.write_day("2026-01-05", ("one-20260105-luna-001", "note", "git: repo main@abc1234", "x"))
        code, out, _ = self.run_cli("projects")
        self.assertEqual(code, 0)
        self.assertIn("one  1 entry, last 2026-01-05, repos: repo, authors: andrew", out)

    def make_clone(self, remote, name, machine):
        path = Path(self.home.name) / name
        subprocess.run(["git", "clone", "-q", str(remote), str(path)], check=True, capture_output=True)
        (path / ".machine-id").write_text(f"{machine}\n", encoding="utf-8")
        (path / ".gitignore").write_text(".machine-id\n.notch.lock\n", encoding="utf-8")
        return path

    def test_sync_between_two_machines_never_conflicts(self):
        remote = Path(self.home.name) / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        a = self.make_clone(remote, "a", "luna")
        b = self.make_clone(remote, "b", "sol")

        with patch.dict(os.environ, {"NOTCH_NO_SYNC": "1"}):
            with patch.dict(os.environ, {"NB_DIR": str(a)}):
                self.add(entry="from a")
                self.assertIsNone(cli.sync_notebook(a))
            with patch.dict(os.environ, {"NB_DIR": str(b)}):
                self.add(entry="from b")  # same day, written before b has pulled a's entry
                self.assertIsNone(cli.sync_notebook(b))
                self.assertEqual(sorted(entry.body for entry in cli.iter_entries(b)), ["from a", "from b"])
            with patch.dict(os.environ, {"NB_DIR": str(a)}):
                self.assertIsNone(cli.sync_notebook(a))
                self.assertEqual(sorted(entry.body for entry in cli.iter_entries(a)), ["from a", "from b"])
                self.add(entry="a again")
                self.assertIsNone(cli.sync_notebook(a))
            with patch.dict(os.environ, {"NB_DIR": str(b)}):
                self.add(entry="b again")  # both tracking the remote and diverged: rebase, no conflict
                self.assertIsNone(cli.sync_notebook(b))
                self.assertEqual(len(cli.iter_entries(b)), 4)
        self.assertEqual(cli.last_sync(a)[1], "ok")

    def test_sync_reports_unreachable_remote(self):
        root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "remote", "add", "origin", str(root / "missing.git")], check=True)
        (root / ".machine-id").write_text("luna\n", encoding="utf-8")
        with patch.dict(os.environ, {"NOTCH_NO_SYNC": "1"}):
            self.add()
        error = cli.sync_notebook(root)
        self.assertIn("fetch failed: fatal:", error)
        notice = cli.sync_if_stale(root)  # attempted moments ago: reports the stored failure
        self.assertIn("Notebook sync failed", notice)

    def test_setup_configures_machine_and_agent_instructions(self):
        home = Path(self.home.name)
        notebook = home / "nb"
        claude_md = home / ".claude" / "CLAUDE.md"
        claude_md.parent.mkdir(parents=True)
        claude_md.write_text("# Mine\n\nkeep this\n", encoding="utf-8")
        (home / ".codex").mkdir()
        with patch.dict(os.environ, {"NB_DIR": ""}):
            code, out, _ = self.run_cli("setup", "--name", "Andrew", "--notebook", str(notebook))
            self.assertEqual(code, 0, out)
            self.assertEqual(cli.notebook_dir(), notebook.resolve())
            self.assertEqual(cli.load_config()["name"], "Andrew")
            machine = (notebook / ".machine-id").read_text(encoding="utf-8").strip()
            self.assertTrue(machine.startswith("Andrew-"))
            self.assertIn("min_version", (notebook / "notch.toml").read_text(encoding="utf-8"))
            self.assertIn(".machine-id", (notebook / ".gitignore").read_text(encoding="utf-8"))
            claude_skill = home / ".claude" / "skills" / "notch" / "SKILL.md"
            self.assertEqual(claude_skill.read_text(encoding="utf-8"), cli.packaged_skill())
            text = claude_md.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# Mine\n\nkeep this\n\n<!-- notch:begin"))
            self.assertIn("`notch` skill", text)
            self.assertIn("`claude-opus-5-5`", text)
            codex_instructions = (home / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("notch guide", codex_instructions)
            self.assertIn("`gpt-5-codex`", codex_instructions)
            codex_skill = home / ".agents" / "skills" / "notch" / "SKILL.md"
            self.assertEqual(codex_skill.read_text(encoding="utf-8"), cli.packaged_skill())
            self.assertIn("How notch works", out)

            codex_skill.write_text("previous version", encoding="utf-8")
            self.assertIn(
                "The Notch integration for Codex is out of date. Run `notch setup --agents-only`.",
                cli.update_notices(notebook),
            )
            code, out, _ = self.run_cli("setup")  # rerun keeps everything
            self.assertEqual(code, 0, out)
            self.assertNotIn("How notch works", out)  # the explainer is for the first run only
            self.assertEqual(claude_md.read_text(encoding="utf-8"), text)
            self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), codex_instructions)
            self.assertEqual(codex_skill.read_text(encoding="utf-8"), cli.packaged_skill())
            self.assertEqual((notebook / ".machine-id").read_text(encoding="utf-8").strip(), machine)
            self.assertIn("(unchanged)", out)
            self.assertEqual(cli.update_notices(notebook), [])

    def test_detected_agents_the_user_did_not_choose_are_offered_once_and_never_nagged(self):
        home = Path(self.home.name)
        notebook = home / "nb"
        (home / ".claude").mkdir()
        (home / ".codex").mkdir()
        with patch.dict(os.environ, {"NB_DIR": ""}), patch.object(cli.shutil, "which", return_value=None):
            code, out, err = self.run_cli("setup", "--name", "Andrew", "--notebook", str(notebook), "--agent", "claude")
            self.assertEqual(code, 0, err)
            self.assertIn("Codex: found, not set up (add it with `notch setup --agents-only --agent codex`)", out)
            self.assertEqual(cli.update_notices(notebook), [])

            code, out, err = self.run_cli("setup")  # a rerun keeps the user's choice
            self.assertEqual(code, 0, err)
            self.assertFalse((home / ".codex" / "AGENTS.md").exists())
            self.assertFalse((home / ".agents").exists())
            self.assertIn("Claude Code:", out)

            code, out, _ = self.run_cli("info")
            self.assertIn("Agents:       Claude Code (set up), Codex (not set up)", out)
            self.assertNotIn("Notices", out)

            claude_skill = home / ".claude" / "skills" / "notch" / "SKILL.md"
            claude_skill.write_text("previous version", encoding="utf-8")
            self.assertEqual(
                cli.update_notices(notebook),
                ["The Notch integration for Claude Code is out of date. Run `notch setup --agents-only`."],
            )
            code, out, err = self.run_cli("setup", "--agents-only")
            self.assertEqual(code, 0, err)
            self.assertEqual(claude_skill.read_text(encoding="utf-8"), cli.packaged_skill())
            self.assertFalse((home / ".codex" / "AGENTS.md").exists())
            self.assertEqual(cli.update_notices(notebook), [])

            code, _, err = self.run_cli("setup", "--agents-only", "--agent", "codex")  # opting in later
            self.assertEqual(code, 0, err)
            self.run_cli("setup", "--agents-only")
            self.assertEqual(
                [configuration.author for configuration, status in cli.agent_statuses() if status == "set up"],
                ["claude", "codex"],
            )

    def test_setup_updates_the_active_codex_home_and_preserves_override_instructions(self):
        home = Path(self.home.name)
        codex_home = home / "codex-profile"
        codex_home.mkdir()
        override_path = codex_home / "AGENTS.override.md"
        override_path.write_text("# Profile instructions\n", encoding="utf-8")

        with patch.dict(os.environ, {"CODEX_HOME": "~/codex-profile", "NB_DIR": ""}):
            code, out, _ = self.run_cli("setup", "--notebook", str(home / "notebook"))

        self.assertEqual(code, 0, out)
        self.assertFalse((home / ".codex").exists())
        self.assertIn("notch catchup", (codex_home / "AGENTS.md").read_text(encoding="utf-8"))
        override = override_path.read_text(encoding="utf-8")
        self.assertTrue(override.startswith("# Profile instructions\n"))
        self.assertIn("notch catchup", override)
        self.assertEqual((home / ".agents" / "skills" / "notch" / "SKILL.md").read_text(encoding="utf-8"), cli.packaged_skill())

    def test_setup_detects_antigravity_on_path(self):
        home = Path(self.home.name)
        with patch.object(cli.shutil, "which", side_effect=lambda name: "/bin/agy" if name == "agy" else None):
            code, out, err = self.run_cli("setup", "--agents-only")

        self.assertEqual(code, 0, err)
        self.assertIn("Antigravity", out)
        self.assertFalse((home / ".claude").exists())
        self.assertFalse((home / ".codex").exists())
        google_directory = home / ".gemini"
        instructions = (google_directory / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("notch catchup", instructions)
        self.assertIn("`gemini-3-pro`", instructions)
        skill = google_directory / "config" / "skills" / "notch" / "SKILL.md"
        self.assertEqual(skill.read_text(encoding="utf-8"), cli.packaged_skill())

    def test_setup_can_select_agents_without_initializing_or_syncing_the_notebook(self):
        home = Path(self.home.name)
        (home / ".codex").mkdir()
        with (
            patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "~/claude-profile"}),
            patch.object(cli, "notebook_remote") as notebook_remote,
        ):
            code, out, err = self.run_cli("setup", "--agents-only", "--agent", "claude", "--agent", "antigravity")

        self.assertEqual(code, 0, err)
        self.assertIn("Claude Code", out)
        profile = home / "claude-profile"
        self.assertIn("`claude-opus-5-5`", (profile / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertEqual((profile / "skills" / "notch" / "SKILL.md").read_text(encoding="utf-8"), cli.packaged_skill())
        self.assertTrue((home / ".gemini" / "AGENTS.md").is_file())
        self.assertFalse((home / ".codex" / "AGENTS.md").exists())
        self.assertFalse(cli.config_path().exists())
        self.assertFalse((Path(self.tmp.name) / ".machine-id").exists())
        notebook_remote.assert_not_called()

    def test_agent_setup_preserves_existing_instructions_and_continues_after_a_failure(self):
        home = Path(self.home.name)
        claude_instructions = home / ".claude" / "CLAUDE.md"
        claude_instructions.parent.mkdir()
        incomplete = f"Existing instructions.\n\n{cli.BLOCK_BEGIN}\n"
        claude_instructions.write_text(incomplete)
        google_instructions = home / ".gemini" / "AGENTS.md"
        google_instructions.parent.mkdir()
        prefix = "# Personal instructions\n\n"
        suffix = "\n\n\n# Additional instructions\n"
        google_instructions.write_text(f"{prefix}{cli.BLOCK_BEGIN}\nOld instructions\n{cli.BLOCK_END}{suffix}")

        code, out, err = self.run_cli("setup", "--agents-only", "--agent", "claude", "--agent", "antigravity")

        self.assertEqual(code, 1)
        self.assertIn("Claude Code setup failed", err)
        self.assertEqual(claude_instructions.read_text(encoding="utf-8"), incomplete)
        self.assertIn("Antigravity", out)
        instructions = google_instructions.read_text(encoding="utf-8")
        self.assertTrue(instructions.startswith(prefix))
        self.assertTrue(instructions.endswith(suffix))
        self.assertIn("`gemini-3-pro`", instructions)
        self.assertEqual(instructions.count(cli.BLOCK_BEGIN), 1)

    def test_guide_prints_skill_without_frontmatter(self):
        code, out, _ = self.run_cli("guide")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("# Notch"))

    def test_remote_check_names_the_version_once_per_interval(self):
        info = {"url": "https://example.invalid/notch", "vcs_info": {"vcs": "git", "commit_id": "a" * 40}}
        listing = f"{'b' * 40}\tHEAD\n{'c' * 40}\trefs/tags/v0.5.3\n{'b' * 40}\trefs/tags/v0.5.3^{{}}\n"
        latest = subprocess.CompletedProcess([], 0, listing, "")
        with patch.dict(os.environ, {"NOTCH_NO_UPDATE_CHECK": ""}), patch.object(cli, "install_info", return_value=info), \
                patch.object(cli, "local_update_check", return_value=None):
            with patch.object(cli, "run_git", return_value=latest) as git:
                update = cli.available_update()
                notices = cli.update_notices(Path(self.tmp.name))
            command = cli.install_command(None)
        self.assertEqual(git.call_count, 1)
        self.assertEqual((update.what, update.key), ("notch 0.5.3", "b" * 40))
        self.assertIn("Notch 0.5.3 is available. Ask the user before running `notch update`.", notices)
        self.assertEqual(command, ["uv", "tool", "install", "--force", "git+https://example.invalid/notch"])

    def test_a_requested_update_check_asks_the_remote_every_time(self):
        info = {"url": "https://example.invalid/notch", "vcs_info": {"vcs": "git", "commit_id": "a" * 40}}
        same = subprocess.CompletedProcess([], 0, f"{'a' * 40}\tHEAD\n", "")
        newer = subprocess.CompletedProcess([], 0, f"{'b' * 40}\tHEAD\n{'b' * 40}\trefs/tags/v9.9.9\n", "")
        with patch.dict(os.environ, {"NOTCH_NO_UPDATE_CHECK": ""}), patch.object(cli, "install_info", return_value=info), \
                patch.object(cli, "local_update_check", return_value=None):
            with patch.object(cli, "run_git", return_value=same):
                self.assertEqual(cli.available_update(), None)  # cached for six hours from here
            with patch.object(cli, "run_git", return_value=newer) as git:
                self.assertIsNone(cli.available_update())  # an unasked check keeps the cached answer
                git.assert_not_called()
                code, out, _ = self.run_cli("update", "--check")
                _, old_name, _ = self.run_cli("update-check")
        self.assertEqual(code, 0)
        self.assertEqual(git.call_count, 2)
        self.assertIn("Notch 9.9.9 is available.", out)
        self.assertIn("Notch 9.9.9 is available.", old_name)

    def test_a_reinstall_does_not_reuse_the_previous_installs_answer(self):
        old = {"url": "https://example.invalid/notch", "vcs_info": {"vcs": "git", "commit_id": "a" * 40}}
        new = {"url": "https://example.invalid/notch", "vcs_info": {"vcs": "git", "commit_id": "c" * 40}}
        b_head = subprocess.CompletedProcess([], 0, f"{'b' * 40}\tHEAD\n", "")
        c_head = subprocess.CompletedProcess([], 0, f"{'c' * 40}\tHEAD\n", "")
        with patch.dict(os.environ, {"NOTCH_NO_UPDATE_CHECK": ""}), patch.object(cli, "local_update_check", return_value=None):
            with patch.object(cli, "install_info", return_value=old), patch.object(cli, "run_git", return_value=b_head):
                self.assertIsNotNone(cli.available_update())  # b is newer than a, and cached
            with patch.object(cli, "install_info", return_value=new), patch.object(cli, "run_git", return_value=c_head) as git:
                self.assertIsNone(cli.available_update())  # c installed since: b is not offered
        git.assert_called_once()

    def test_migrate_commits_tracked_and_untracked_old_files(self):
        root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitignore").write_text(".notch.lock\n.machine-id\n")
        (root / "2026-01-05.txt").write_text("---\n[09:00] andrew | one-20260105-luna-001 | one | note | \ntracked\n")
        subprocess.run(["git", "-C", str(root), "add", "2026-01-05.txt", ".gitignore"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "old"], check=True)
        (root / "2026-01-06.txt").write_text("---\n[09:00] andrew | one-20260106-luna-001 | one | note | \nuntracked\n")

        code, out, _ = self.run_cli("migrate")

        self.assertEqual(code, 0)
        self.assertIn("committed", out)
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True)
        self.assertEqual(status.stdout, "")
        self.assertEqual(len(cli.iter_entries(root)), 2)
