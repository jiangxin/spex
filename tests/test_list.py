import json
from pathlib import Path

import common as common_mod
import pytest
from common import Spec, SpecMeta, get_todo_progress, load_meta
from config import ProjectContext
from list import (  # noqa: A004
    _wrap_text,
    collect_specs,
    filter_specs,
    format_json_output,
    format_output,
    format_verbose_output,
    main,
    parse_prompt_log,
)


def _make_meta(spec_dir, created_at="2026-05-20T10:00:00+08:00",
               prompts=None):
    """Create a meta.json file in spec_dir."""
    if prompts is None:
        prompts = ["some prompt text"]
    spec_dir.mkdir(parents=True, exist_ok=True)
    data = {"created_at": created_at, "prompts": prompts}
    (spec_dir / "meta.json").write_text(
        json.dumps(data), encoding="utf-8"
    )


def _make_prompt_log(spec_dir, timestamp="2026-05-20T10:00:00+08:00",
                     prompt="some prompt text"):
    """Create a prompt.log file in spec_dir."""
    spec_dir.mkdir(parents=True, exist_ok=True)
    content = f'**[{timestamp}]**\n\n```prompt\n    {prompt}\n```\n'
    (spec_dir / "prompt.log").write_text(content, encoding="utf-8")


def _make_todo(spec_dir, tasks):
    """Create a todo.json file in spec_dir."""
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "todo.json").write_text(
        json.dumps(tasks), encoding="utf-8"
    )


def _task(task_id, completed=True):
    return {
        "id": task_id,
        "name": f"Task {task_id}",
        "details": "details",
        "completed_at": "2026-01-01T00:00:00+08:00" if completed else "",
        "commit_title": "abc: done" if completed else "",
    }


class TestLoadMeta:
    def test_normal_read(self, tmp_path):
        spec = tmp_path / "my-topic"
        _make_meta(spec, "2026-05-24T20:00:00+08:00", ["hello world"])

        result = load_meta(spec)

        assert result.created_at == "2026-05-24T20:00:00+08:00"
        assert result.prompts == ["hello world"]

    def test_missing_file(self, tmp_path):
        assert load_meta(tmp_path / "nonexistent") is None

    def test_invalid_json(self, tmp_path):
        spec = tmp_path / "bad"
        spec.mkdir(parents=True)
        (spec / "meta.json").write_text("not json", encoding="utf-8")

        assert load_meta(spec) is None

    def test_empty_prompts(self, tmp_path):
        spec = tmp_path / "empty"
        _make_meta(spec, "2026-05-24T20:00:00+08:00", [])

        result = load_meta(spec)

        assert result.created_at == "2026-05-24T20:00:00+08:00"
        assert result.prompts == []

    def test_missing_fields(self, tmp_path):
        from common import SpecMeta

        spec = tmp_path / "minimal"
        spec.mkdir(parents=True)
        (spec / "meta.json").write_text("{}", encoding="utf-8")

        result = load_meta(spec)

        assert isinstance(result, SpecMeta)
        assert result.name == ""
        assert result.prompts == []


class TestParsePromptLog:
    def test_normal_parse(self, tmp_path):
        spec = tmp_path / "my-topic"
        _make_prompt_log(spec, "2026-05-20T18:00:00+08:00", "hello world")

        ts, prompt = parse_prompt_log(spec / "prompt.log")

        assert ts == "2026-05-20T18:00:00+08:00"
        assert prompt == "hello world"

    def test_missing_file(self, tmp_path):
        ts, prompt = parse_prompt_log(tmp_path / "nonexistent" / "prompt.log")

        assert ts == ""
        assert prompt == ""

    def test_multiline_prompt(self, tmp_path):
        spec = tmp_path / "my-topic"
        spec.mkdir(parents=True)
        content = (
            "**[2026-05-20T10:00:00+08:00]**\n\n"
            "```prompt\n"
            "    line one\n"
            "    line two\n"
            "```\n"
        )
        (spec / "prompt.log").write_text(content, encoding="utf-8")

        ts, prompt = parse_prompt_log(spec / "prompt.log")

        assert ts == "2026-05-20T10:00:00+08:00"
        assert prompt == "line one line two"


class TestGetTodoProgress:
    def test_all_done(self, tmp_path):
        spec = tmp_path / "t"
        _make_todo(spec, [_task("1"), _task("2")])

        assert get_todo_progress(spec) == (2, 2)

    def test_partial(self, tmp_path):
        spec = tmp_path / "t"
        _make_todo(spec, [_task("1"), _task("2", completed=False)])

        assert get_todo_progress(spec) == (1, 2)

    def test_missing_file(self, tmp_path):
        assert get_todo_progress(tmp_path / "no-topic") == (0, 0)


class TestFormatOutput:
    def test_empty_list(self):
        assert format_output([]) == ""

    def test_sort_descending(self):
        p = Path("/tmp")
        specs = [
            Spec(name="older", path=p,
                  meta=SpecMeta(created_at="2026-05-01T10:00:00+08:00",
                                 prompts=["old"]),
                  done=1, total=2),
            Spec(name="newer", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["new"]),
                  done=0, total=1),
        ]
        output = format_output(specs)
        lines = output.splitlines()
        assert "newer" in lines[0]
        assert "older" in lines[1]

    def test_spec_name_truncation(self):
        p = Path("/tmp")
        long_name = "a" * 40
        topics = [
            Spec(name=long_name, path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["test"]),
                  done=0, total=1),
        ]
        output = format_output(topics)
        assert "..." in output
        assert len(output.splitlines()[0]) <= 80

    def test_line_width_limit(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["x" * 200]),
                  done=1, total=3),
        ]
        output = format_output(topics)
        for line in output.splitlines():
            assert len(line) <= 80

    def test_narrow_output_keeps_mode_and_alignment(self):
        p = Path("/tmp")
        specs = [
            Spec(name="list", path=p,
                  meta=SpecMeta(created_at="2026-05-21T10:00:00+08:00",
                                 task_mode="software", prompts=["x"]),
                  done=0, total=1),
            Spec(name="show", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 task_mode="general", prompts=["y"]),
                  done=1, total=1),
        ]
        output = format_output(specs, max_width=28)
        lines = output.splitlines()
        assert len(lines) == 2
        for line in lines:
            assert common_mod.display_width(line) <= 28
        assert "[software]" in output
        assert "[general]" in output
        # Both name columns must start at the same display offset.
        offsets = []
        for line, name in zip(lines, ["list", "show"]):
            start = line.index(name)
            offsets.append(common_mod.display_width(line[:start]))
        assert offsets[0] == offsets[1]

    def test_prompt_column_keeps_two_separator_columns(self):
        # The layout uses exactly two spaces before the prompt, so the
        # description budget must not subtract a third column.
        p = Path("/tmp")
        desc = "d" * 40
        specs = [
            Spec(name="n" * 38, path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 task_mode="software", prompts=[desc],
                                 description=desc),
                  done=1, total=2),
        ]
        output = format_output(specs)
        line = output.splitlines()[0]
        # 80 - (icon 3 + space + progress 5 + space + mode 10 + space
        #       + name 38 + two separator spaces) leaves 20 columns, i.e.
        # 17 description chars plus the ellipsis (one more than before).
        assert "d" * 17 in line
        assert "d" * 18 not in line
        assert common_mod.display_width(line) <= 80

    def test_whole_line_clamped_at_tiny_width(self):
        p = Path("/tmp")
        specs = [
            Spec(name="list", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 task_mode="software", prompts=["x"]),
                  done=0, total=1),
        ]
        output = format_output(specs, max_width=12)
        lines = output.splitlines()
        assert lines
        for line in lines:
            assert common_mod.display_width(line) <= 12


class TestCollectTopics:
    def test_collects_from_dirs(self, tmp_path):
        specs = tmp_path / "specs"
        topic = specs / "my-topic"
        _make_meta(topic, "2026-05-20T10:00:00+08:00", ["hello"])
        _make_todo(topic, [_task("1", completed=False)])

        result = collect_specs([specs])

        assert len(result) == 1
        assert isinstance(result[0], Spec)
        assert result[0].name == "my-topic"
        assert result[0].done == 0
        assert result[0].total == 1
        assert result[0].prompt == "hello"

    def test_prefers_meta_over_prompt_log(self, tmp_path):
        specs = tmp_path / "specs"
        topic = specs / "my-topic"
        _make_meta(topic, "2026-05-24T20:00:00+08:00", ["from meta"])
        _make_prompt_log(topic, "2026-05-20T10:00:00+08:00", "from log")

        result = collect_specs([specs])

        assert len(result) == 1
        assert result[0].created_at == "2026-05-24T20:00:00+08:00"
        assert result[0].prompt == "from meta"

    def test_skips_dirs_without_meta(self, tmp_path):
        specs = tmp_path / "specs"
        topic = specs / "old-topic"
        _make_prompt_log(topic, "2026-05-20T10:00:00+08:00", "legacy prompt")

        result = collect_specs([specs])

        assert len(result) == 0

    def test_workdir_stored(self, tmp_path):
        specs = tmp_path / "specs"
        topic = specs / "my-topic"
        topic.mkdir(parents=True)
        data = {
            "created_at": "2026-05-24T20:00:00+08:00",
            "prompts": ["test"],
            "workdir": "/home/user/project-a",
        }
        (topic / "meta.json").write_text(
            json.dumps(data), encoding="utf-8"
        )

        result = collect_specs([specs])

        assert result[0].workdir == "/home/user/project-a"


class TestFormatOutputRepoPrefix:
    def test_show_repo_false(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["x"], workdir="/foo/bar"),
                  done=0, total=1),
        ]
        output = format_output(topics, show_repo=False)
        assert "[bar]" not in output
        assert "[software]" in output

    def test_show_repo_true_short_name(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["x"], workdir="/foo/bar"),
                  done=0, total=1),
        ]
        output = format_output(topics, show_repo=True)
        assert "[bar]" in output

    def test_show_repo_true_long_name(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["x"],
                                 workdir="/foo/my-very-long-project-name"),
                  done=0, total=1),
        ]
        output = format_output(topics, show_repo=True)
        assert "[my-very-..." in output

    def test_show_repo_alignment(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-21T10:00:00+08:00",
                                 prompts=["x"], workdir="/foo/ab"),
                  done=0, total=1),
            Spec(name="topic-b", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["y"],
                                 workdir="/foo/longername"),
                  done=1, total=1),
        ]
        output = format_output(topics, show_repo=True)
        lines = output.splitlines()
        # Both lines should have the icon at the same column position
        icon_pos_0 = lines[0].index("\U0001f527")
        icon_pos_1 = lines[1].index("✅")
        assert icon_pos_0 == icon_pos_1


class TestDescriptionDisplay:
    def test_description_shown_over_prompt(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["old prompt"],
                                 description="Better description"),
                  done=0, total=1),
        ]
        output = format_output(topics)
        assert "Better description" in output
        assert "old prompt" not in output

    def test_prompt_fallback_when_no_description(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["fallback prompt"]),
                  done=0, total=1),
        ]
        output = format_output(topics)
        assert "fallback prompt" in output

    def test_prompt_fallback_when_description_missing(self):
        p = Path("/tmp")
        topics = [
            Spec(name="topic-a", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["shown prompt"]),
                  done=0, total=1),
        ]
        output = format_output(topics)
        assert "shown prompt" in output

    def test_collect_specs_includes_description(self, tmp_path):
        specs = tmp_path / "specs"
        topic = specs / "my-topic"
        topic.mkdir(parents=True)
        _make_meta(topic)
        spec = topic / "spec.md"
        spec.write_text(
            '---\ndescription: "From spec"\n---\n\n# Spec',
            encoding="utf-8",
        )
        topics = collect_specs([specs])
        assert topics[0].description == "From spec"


class TestVerboseOutput:
    def test_level1_brackets_and_description(self, tmp_path):
        spec_dir = tmp_path / "topic"
        spec_dir.mkdir()
        (spec_dir / "spec.md").write_text(
            '---\ndescription: "Full description text here"\n---\n',
            encoding="utf-8",
        )
        topics = [
            Spec(name="my-topic", path=spec_dir,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["old prompt"],
                                 description="Full description text here"),
                  done=1, total=3),
        ]
        output = format_verbose_output(topics, verbosity=1)
        lines = output.splitlines()
        assert "(1/3)" in lines[0]
        assert "topic" in lines[0]
        assert lines[1] == "    Full description text here"

    def test_level1_prompt_fallback(self, tmp_path):
        spec_dir = tmp_path / "topic"
        spec_dir.mkdir()
        topics = [
            Spec(name="my-topic", path=spec_dir,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["fallback prompt"]),
                  done=0, total=1),
        ]
        output = format_verbose_output(topics, verbosity=1)
        lines = output.splitlines()
        assert "(0/1)" in lines[0]
        assert "topic" in lines[0]
        assert lines[1] == "    fallback prompt"

    def test_level1_blank_line_between_topics(self, tmp_path):
        dir1 = tmp_path / "t1"
        dir1.mkdir()
        dir2 = tmp_path / "t2"
        dir2.mkdir()
        (dir1 / "spec.md").write_text(
            '---\ndescription: "D1"\n---\n', encoding="utf-8",
        )
        (dir2 / "spec.md").write_text(
            '---\ndescription: "D2"\n---\n', encoding="utf-8",
        )
        topics = [
            Spec(name="topic-a", path=dir1,
                  meta=SpecMeta(created_at="2026-05-21T10:00:00+08:00",
                                 prompts=["p1"], description="D1"),
                  done=0, total=1),
            Spec(name="topic-b", path=dir2,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["p2"], description="D2"),
                  done=1, total=1),
        ]
        output = format_verbose_output(topics, verbosity=1)
        assert "\n\n" in output

    def test_level1_word_wrap(self, tmp_path):
        spec_dir = tmp_path / "topic"
        spec_dir.mkdir()
        long_desc = "word " * 20  # 100 chars
        (spec_dir / "spec.md").write_text(
            f'---\ndescription: "{long_desc.strip()}"\n---\n',
            encoding="utf-8",
        )
        topics = [
            Spec(name="my-topic", path=spec_dir,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 description=long_desc.strip()),
                  done=0, total=1),
        ]
        output = format_verbose_output(topics, verbosity=1)
        lines = output.splitlines()
        # format_spec doesn't wrap -- description is raw from spec front-matter
        assert any("word word" in line for line in lines[1:])

    def test_level2_shows_steps(self, tmp_path):
        spec_dir = tmp_path / "topic"
        spec_dir.mkdir()
        (spec_dir / "spec.md").write_text(
            '---\ndescription: "Desc"\n---\n', encoding="utf-8",
        )
        _make_todo(spec_dir, [
            _task("step-1", completed=True),
            _task("step-2", completed=False),
        ])
        topics = [
            Spec(name="my-topic", path=spec_dir,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["some prompt"],
                                 description="Desc"),
                  done=1, total=2),
        ]
        output = format_verbose_output(topics, verbosity=2)
        lines = output.splitlines()
        assert "(1/2)" in lines[0]
        assert lines[1] == "    Desc"
        assert lines[2] == ""
        assert "step-1/2:" in lines[3]
        assert "step-2/2:" in lines[4]

    def test_level2_no_steps_when_no_todo(self, tmp_path):
        spec_dir = tmp_path / "topic"
        spec_dir.mkdir()
        (spec_dir / "spec.md").write_text(
            '---\ndescription: "Desc"\n---\n', encoding="utf-8",
        )
        topics = [
            Spec(name="my-topic", path=spec_dir,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["p"], description="Desc"),
                  done=0, total=0),
        ]
        output = format_verbose_output(topics, verbosity=2)
        lines = output.splitlines()
        assert len(lines) == 2
        assert "step-" not in output

    def test_level3_hint_message(self, tmp_path):
        spec_dir = tmp_path / "topic"
        spec_dir.mkdir()
        topics = [
            Spec(name="my-topic", path=spec_dir,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["p"], description="D"),
                  done=0, total=1),
        ]
        output = format_verbose_output(topics, verbosity=3)
        assert "spex show" in output
        assert "my-topic" not in output


class TestBuildParser:
    """Test argparse-based argument parsing for ``spex list``."""

    def _parse(self, argv):
        from list import _build_parser  # noqa: A004

        return _build_parser().parse(argv)

    def test_no_flags(self):
        args = self._parse([])
        assert args.archives is False
        assert args.all_projects is False
        assert args.verbose == 0

    def test_archives_flag(self):
        args = self._parse(["--archives"])
        assert args.archives is True

    def test_all_projects_flag(self):
        args = self._parse(["--all-projects"])
        assert args.all_projects is True

    def test_single_v(self):
        args = self._parse(["-v"])
        assert args.verbose == 1

    def test_double_v(self):
        args = self._parse(["-vv"])
        assert args.verbose == 2

    def test_verbose_long(self):
        args = self._parse(["--verbose"])
        assert args.verbose == 1

    def test_multiple_v_flags(self):
        args = self._parse(["-v", "-v"])
        assert args.verbose == 2

    def test_combined_flags(self):
        args = self._parse(["--archives", "-vv", "--all-projects"])
        assert args.archives is True
        assert args.all_projects is True
        assert args.verbose == 2

    def test_json_flag(self):
        args = self._parse(["--json"])
        assert args.json is True

    def test_json_default_false(self):
        args = self._parse([])
        assert args.json is False

    def test_json_with_archives(self):
        args = self._parse(["--json", "--archives"])
        assert args.json is True
        assert args.archives is True

    def test_details_default_false(self):
        args = self._parse([])
        assert args.details is False

    def test_details_flag(self):
        args = self._parse(["--details"])
        assert args.details is True

    def test_details_with_read_only(self):
        args = self._parse(["--details", "--read-only"])
        assert args.details is True
        assert args.read_only is True

    def test_must_done_flag(self):
        args = self._parse(["--must-done"])
        assert args.must_done is True
        assert args.must_undone is False

    def test_must_undone_flag(self):
        args = self._parse(["--must-undone"])
        assert args.must_undone is True
        assert args.must_done is False

    def test_must_done_undone_mutually_exclusive(self):
        with pytest.raises(SystemExit):
            self._parse(["--must-done", "--must-undone"])

    def test_unknown_flag_exits(self):
        with pytest.raises(SystemExit):
            self._parse(["--unknown"])

    def test_help_exits(self, capsys):
        with pytest.raises(SystemExit):
            self._parse(["-h"])
        help_text = " ".join(capsys.readouterr().out.split())
        assert "pending final hooks" in help_text.split("--must-undone-or-locked")[-1]

    def test_patterns_positional(self):
        args = self._parse(["foo", "bar"])
        assert args.patterns == ["foo", "bar"]

    def test_no_patterns_default(self):
        args = self._parse([])
        assert args.patterns == []


class TestJsonOutput:
    def test_json_empty_topics(self):
        assert format_json_output([]) == "[]"
        assert format_json_output([], details=True) == "[]"

    def test_json_single_topic(self):
        p = Path("/tmp/my-topic")
        topics = [
            Spec(name="my-topic", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["test"]),
                  done=0, total=1),
        ]
        result = json.loads(format_json_output(topics))
        assert result == [{"spec_name": "my-topic", "spec_path": "/tmp/my-topic"}]

    def test_json_multiple_topics_sorted(self):
        p = Path("/tmp")
        topics = [
            Spec(name="older", path=p / "older",
                  meta=SpecMeta(created_at="2026-05-01T10:00:00+08:00",
                                 prompts=["old"]),
                  done=0, total=1),
            Spec(name="newer", path=p / "newer",
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["new"]),
                  done=0, total=1),
        ]
        result = json.loads(format_json_output(topics))
        assert result[0]["spec_name"] == "newer"
        assert result[1]["spec_name"] == "older"

    def test_json_only_required_fields(self):
        p = Path("/tmp/my-topic")
        topics = [
            Spec(name="my-topic", path=p,
                  meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                                 prompts=["test"],
                                 description="Some description"),
                  done=1, total=2),
        ]
        result = json.loads(format_json_output(topics))
        for obj in result:
            assert set(obj.keys()) == {"spec_name", "spec_path"}


class TestFilterTopics:
    def _topic(self, name):
        return Spec(
            name=name, path=Path("/tmp") / name,
            meta=SpecMeta(created_at="2026-05-20T10:00:00+08:00",
                           prompts=["test"]),
            done=0, total=1,
        )

    def test_no_patterns_returns_all(self):
        topics = [self._topic("alpha"), self._topic("beta")]
        result = filter_specs(topics, [])
        assert len(result) == 2

    def test_substring_match(self):
        topics = [self._topic("list-json-output")]
        result = filter_specs(topics, ["json"])
        assert len(result) == 1

    def test_substring_no_match(self):
        topics = [self._topic("list-json-output")]
        result = filter_specs(topics, ["xyz"])
        assert len(result) == 0

    def test_glob_match_star(self):
        topics = [self._topic("list-json-output")]
        result = filter_specs(topics, ["*-json-*"])
        assert len(result) == 1

    def test_glob_match_question(self):
        topics = [self._topic("list")]
        result = filter_specs(topics, ["lis?"])
        assert len(result) == 1

    def test_regex_match(self):
        topics = [self._topic("list-json-output")]
        result = filter_specs(topics, ["^list-.*output$"])
        assert len(result) == 1

    def test_regex_no_match(self):
        topics = [self._topic("list-json-output")]
        result = filter_specs(topics, ["^xyz"])
        assert len(result) == 0

    def test_multiple_patterns_or_logic(self):
        topics = [
            self._topic("list-json-output"),
            self._topic("e2e-test-create"),
            self._topic("other-topic"),
        ]
        result = filter_specs(topics, ["json", "test"])
        assert len(result) == 2
        names = {t.name for t in result}
        assert names == {"list-json-output", "e2e-test-create"}

    def test_invalid_regex_skipped(self):
        topics = [self._topic("list-json-output")]
        result = filter_specs(topics, ["^[invalid"])
        assert len(result) == 0


class TestMainJsonFlag:
    """Test main() with --json flag."""

    def _setup(self, tmp_path, monkeypatch):
        """Set up specs/archives dirs and monkeypatches."""
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        project_workdir = str(tmp_path / "project-a")
        other_workdir = str(tmp_path / "project-b")

        # Related specs (same workdir as project context)
        _setup_topic(specs / "related-spec", project_workdir)
        _setup_topic(archives / "related-archive", project_workdir)

        # Unrelated specs (different workdir)
        _setup_topic(specs / "other-spec", other_workdir)
        _setup_topic(archives / "other-archive", other_workdir)

        ctx = _make_project_context(project_workdir)

        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(common_mod, "get_archives_dir", lambda _w=None: archives)
        monkeypatch.setattr(common_mod, "get_project_storage", lambda _w=None: ctx)

        return specs, archives

    def test_main_json_output(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--json"])

        out = capsys.readouterr().out
        result = json.loads(out)
        names = [t["spec_name"] for t in result]
        assert "related-spec" in names

    def test_main_json_with_archives(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--json", "--archives"])

        out = capsys.readouterr().out
        result = json.loads(out)
        names = [t["spec_name"] for t in result]
        assert "related-spec" in names
        assert "related-archive" in names

    def test_main_json_ignores_verbose(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--json", "-v"])

        out = capsys.readouterr().out
        # Output should be valid JSON, not verbose text format
        result = json.loads(out)
        assert isinstance(result, list)

    def test_details_requires_json(self):
        with pytest.raises(SystemExit) as exc:
            main(["--details"])
        assert exc.value.code == 2

    def test_main_json_default_shape_unchanged(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["--json"])

        result = json.loads(capsys.readouterr().out)
        assert result
        for obj in result:
            assert set(obj.keys()) == {"spec_name", "spec_path"}

    def test_main_json_details(self, tmp_path, monkeypatch, capsys):
        specs, _ = self._setup(tmp_path, monkeypatch)
        _make_todo(specs / "related-spec", [
            _task("1"), _task("2", completed=False),
        ])

        main(["--json", "--details"])

        result = json.loads(capsys.readouterr().out)
        detail = next(t for t in result if t["spec_name"] == "related-spec")
        assert detail["task_mode"] == "software"
        assert detail["completed_steps"] == 1
        assert detail["total_steps"] == 2
        assert detail["next_step"]["id"] == 2
        for key in ("user_email", "prompts", "remote_url"):
            assert key not in detail

    def test_main_json_details_read_only(self, tmp_path, monkeypatch, capsys):
        """--read-only resolves specs from the configured spex root."""
        specs, _ = self._setup(tmp_path, monkeypatch)
        _make_todo(specs / "related-spec", [
            _task("1"), _task("2", completed=False),
        ])

        ctx = _make_project_context(str(tmp_path / "project-a"))
        ctx.spex_root = str(tmp_path)
        monkeypatch.setattr(
            common_mod, "get_project_storage", lambda _w=None: ctx,
        )

        main(["--json", "--details", "--read-only"])

        result = json.loads(capsys.readouterr().out)
        detail = next(t for t in result if t["spec_name"] == "related-spec")
        assert detail["task_mode"] == "software"
        assert detail["completed_steps"] == 1


class TestMainVerboseMetadata:
    """main() renders metadata in the verbose (non-JSON) views."""

    def _setup(self, tmp_path, monkeypatch):
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        project_workdir = str(tmp_path / "project-a")
        _setup_topic(specs / "related-spec", project_workdir)
        _make_todo(specs / "related-spec", [
            _task("1", completed=False), _task("2", completed=False),
        ])

        ctx = _make_project_context(project_workdir)
        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(
            common_mod, "get_archives_dir", lambda _w=None: archives,
        )
        monkeypatch.setattr(
            common_mod, "get_project_storage", lambda _w=None: ctx,
        )

    def test_verbose_shows_task_mode_and_next_step(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["-v"])

        out = capsys.readouterr().out
        assert "[software]" in out
        assert "Next: step-1/2:" in out

    def test_very_verbose_shows_step_status(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["-vv"])

        out = capsys.readouterr().out
        assert "[Pending]" in out


class TestWrapText:
    def test_short_text_no_wrap(self):
        result = _wrap_text("short text", width=80, indent=4)
        assert result == "    short text"

    def test_long_text_wraps(self):
        text = "word " * 20  # 100 chars
        result = _wrap_text(text.strip(), width=80, indent=4)
        lines = result.splitlines()
        assert len(lines) > 1
        for line in lines:
            assert len(line) <= 80
            assert line.startswith("    ")

    def test_exact_boundary(self):
        text = "a" * 76  # exactly 76 + 4 indent = 80
        result = _wrap_text(text, width=80, indent=4)
        assert result == "    " + text


def _setup_topic(spec_dir, workdir, main_worktree=None):
    """Create a spec directory with meta.json and todo.json."""
    spec_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "created_at": "2026-05-20T10:00:00+08:00",
        "prompts": ["prompt for " + spec_dir.name],
        "workdir": workdir,
        "main_worktree": main_worktree or workdir,
    }
    (spec_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (spec_dir / "todo.json").write_text("[]", encoding="utf-8")


def _make_project_context(top_workdir, main_worktree=None):
    """Create a ProjectContext for testing."""
    tw = Path(top_workdir)
    mw = Path(main_worktree) if main_worktree else tw
    return ProjectContext(
        cwd=tw,
        top_workdir=tw,
        main_worktree=mw,
        remote_url="",
        branch="main",
        user_name="test",
        user_email="test@test.com",
    )


class TestNoSpecsStderr:
    """Test that 'No specs found.' goes to stderr, not stdout."""

    def test_empty_specs_prints_to_stderr(self, tmp_path, monkeypatch, capsys):
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        ctx = _make_project_context(str(tmp_path / "project"))
        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(
            common_mod, "get_archives_dir", lambda _w=None: archives,
        )
        monkeypatch.setattr(
            common_mod, "get_project_storage", lambda _w=None: ctx,
        )

        with pytest.raises(SystemExit) as exc_info:
            main([])
        assert exc_info.value.code == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "No specs found." in captured.err

    def test_empty_verbose_prints_to_stderr(self, tmp_path, monkeypatch, capsys):
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        ctx = _make_project_context(str(tmp_path / "project"))
        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(
            common_mod, "get_archives_dir", lambda _w=None: archives,
        )
        monkeypatch.setattr(
            common_mod, "get_project_storage", lambda _w=None: ctx,
        )

        with pytest.raises(SystemExit) as exc_info:
            main(["-v"])
        assert exc_info.value.code == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "No specs found." in captured.err

    def test_empty_json_prints_empty_array(
        self, tmp_path, monkeypatch, capsys,
    ):
        """--json with no matches: stdout [] and exit 0."""
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        ctx = _make_project_context(str(tmp_path / "project"))
        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(
            common_mod, "get_archives_dir", lambda _w=None: archives,
        )
        monkeypatch.setattr(
            common_mod, "get_project_storage", lambda _w=None: ctx,
        )

        main(["--json"])

        captured = capsys.readouterr()
        assert json.loads(captured.out) == []
        assert "No specs found." not in captured.err


class TestMainFlags:
    """Test main() with --archives, --all-projects, and --all flags."""

    def _setup(self, tmp_path, monkeypatch):
        """Set up specs/archives dirs and monkeypatches."""
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        project_workdir = str(tmp_path / "project-a")
        other_workdir = str(tmp_path / "project-b")

        # Related specs (same workdir as project context)
        _setup_topic(specs / "related-spec", project_workdir)
        _setup_topic(archives / "related-archive", project_workdir)

        # Unrelated specs (different workdir)
        _setup_topic(specs / "other-spec", other_workdir)
        _setup_topic(archives / "other-archive", other_workdir)

        ctx = _make_project_context(project_workdir)

        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(common_mod, "get_archives_dir", lambda _w=None: archives)
        monkeypatch.setattr(common_mod, "get_project_storage", lambda _w=None: ctx)

        return specs, archives

    def test_default_only_related_specs(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main([])

        out = capsys.readouterr().out
        assert "related-spec" in out
        assert "related-archive" not in out
        assert "other-spec" not in out
        assert "other-archive" not in out
        # No [repo] prefix in default mode
        assert "[project-a]" not in out

    def test_archives_includes_related_archives(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["--archives"])

        out = capsys.readouterr().out
        assert "related-spec" in out
        assert "related-archive" in out
        assert "other-spec" not in out
        assert "other-archive" not in out

    def test_all_projects_shows_all_with_repo_prefix(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["--all-projects"])

        out = capsys.readouterr().out
        assert "related-spec" in out
        assert "other-spec" in out
        # Archives not included without --archives
        assert "related-archive" not in out
        assert "other-archive" not in out
        # [repo] prefix visible
        assert "[project-a]" in out
        assert "[project-b]" in out

    def test_all_projects_with_archives(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["--all-projects", "--archives"])

        out = capsys.readouterr().out
        assert "related-spec" in out
        assert "related-archive" in out
        assert "other-spec" in out
        assert "other-archive" in out
        # [repo] prefix visible
        assert "[project-a]" in out
        assert "[project-b]" in out

    def test_main_with_pattern_filter(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        main(["related"])

        out = capsys.readouterr().out
        assert "related-spec" in out
        assert "other-spec" not in out

    def test_no_match_prints_to_stderr(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)

        with pytest.raises(SystemExit) as exc_info:
            main(["nonexistent-pattern-xyz"])
        assert exc_info.value.code == 1

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "No specs found." in captured.err

    def test_no_match_json_prints_empty_array(
        self, tmp_path, monkeypatch, capsys,
    ):
        """Filtered-empty + --json: stdout [] and exit 0."""
        self._setup(tmp_path, monkeypatch)

        main(["--json", "nonexistent-pattern-xyz"])

        captured = capsys.readouterr()
        assert json.loads(captured.out) == []
        assert "No specs found." not in captured.err

    def test_old_all_flag_rejected(
        self, tmp_path, monkeypatch,
    ):
        self._setup(tmp_path, monkeypatch)

        # --all is not a recognized flag; argparse rejects it
        with pytest.raises(SystemExit):
            main(["--all"])


class TestDoneUndoneFilter:
    """Test main() with --must-done and --must-undone flags."""

    def _setup(self, tmp_path, monkeypatch):
        specs = tmp_path / "specs"
        archives = tmp_path / "archives"
        specs.mkdir()
        archives.mkdir()

        project_workdir = str(tmp_path / "project-a")

        _setup_topic(specs / "done-topic", project_workdir)
        _make_todo(specs / "done-topic", [_task("1"), _task("2")])

        _setup_topic(specs / "undone-topic", project_workdir)
        _make_todo(specs / "undone-topic", [
            _task("1"), _task("2", completed=False),
        ])

        ctx = _make_project_context(project_workdir)

        monkeypatch.setattr(common_mod, "get_specs_dir", lambda _w=None: specs)
        monkeypatch.setattr(
            common_mod, "get_archives_dir", lambda _w=None: archives,
        )
        monkeypatch.setattr(
            common_mod, "get_project_storage", lambda _w=None: ctx,
        )

    def test_default_shows_all(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main([])

        out = capsys.readouterr().out
        assert "done-topic" in out
        assert "undone-topic" in out

    def test_prefer_exact_crosses_project_only_for_literal_name(
        self, tmp_path, monkeypatch, capsys,
    ):
        self._setup(tmp_path, monkeypatch)
        remote = tmp_path / "specs" / "foreign-topic"
        _setup_topic(remote, str(tmp_path / "project-b"))
        _make_todo(remote, [_task("1", completed=False)])

        def names(*flags):
            main(["--json", "--must-undone", *flags])
            return [item["spec_name"] for item in json.loads(capsys.readouterr().out)]

        assert names("foreign-topic") == []
        assert names("--prefer-exact", "foreign-topic") == ["foreign-topic"]
        assert names("--prefer-exact", "foreign*") == []
        assert names("--prefer-exact", "") == ["undone-topic"]
        assert names("--prefer-exact", "undone") == ["undone-topic"]

    def test_prefer_exact_uses_status_after_resolving_name(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)
        local = tmp_path / "specs" / "copy-of-foreign-topic"
        remote = tmp_path / "specs" / "foreign-topic"
        _setup_topic(local, str(tmp_path / "project-a"))
        _make_todo(local, [_task("1", completed=False)])
        _setup_topic(remote, str(tmp_path / "project-b"))
        _make_todo(remote, [_task("1")])

        main(["--json", "--must-undone", "--prefer-exact", "foreign-topic"])
        assert json.loads(capsys.readouterr().out) == []
        main(["--json", "--must-done", "--prefer-exact", "foreign-topic"])
        assert [item["spec_name"] for item in json.loads(capsys.readouterr().out)] == [
            "foreign-topic",
        ]

    def test_must_done_only_completed(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--must-done"])

        out = capsys.readouterr().out
        assert "done-topic" in out
        assert "undone-topic" not in out

    def test_must_undone_only_incomplete(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--must-undone"])

        out = capsys.readouterr().out
        assert "undone-topic" in out
        # "done-topic" is a substring of "undone-topic", so check that
        # only "undone-topic" appears by removing it first
        remaining = out.replace("undone-topic", "")
        assert "done-topic" not in remaining

    def test_must_done_with_json(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--must-done", "--json"])

        out = capsys.readouterr().out
        result = json.loads(out)
        names = [t["spec_name"] for t in result]
        assert "done-topic" in names
        assert "undone-topic" not in names

    @pytest.mark.parametrize("pattern", ["topic", "*topic", "^.*topic$", ""])
    def test_completion_lookup_prefers_completed_in_list_order(
        self, tmp_path, monkeypatch, capsys, pattern,
    ):
        self._setup(tmp_path, monkeypatch)
        for name, project, date in [
            ("new-topic", "project-a", "2026-05-21"),
            ("foreign-topic", "project-b", "2026-05-22"),
        ]:
            spec = tmp_path / "specs" / name
            _setup_topic(spec, str(tmp_path / project))
            meta_path = spec / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["created_at"] = date
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            _make_todo(spec, [_task("1")])
        args = ["--json", "--must-done"]
        main([*args, "--", pattern])
        ordinary = json.loads(capsys.readouterr().out)
        assert [spec["spec_name"] for spec in ordinary] == ["new-topic", "done-topic"]

        main([*args, "--include-unfinished-on-miss", "--", pattern])

        assert json.loads(capsys.readouterr().out) == {
            "status": "completed", "specs": ordinary,
        }

    @pytest.mark.parametrize("pattern", ["undone", "missing", ""])
    def test_completion_lookup_on_miss(self, tmp_path, monkeypatch, capsys, pattern):
        self._setup(tmp_path, monkeypatch)
        specs = tmp_path / "specs"
        _make_todo(specs / "done-topic", [])

        main(["--json", "--must-done", "--include-unfinished-on-miss", "--", pattern])

        expected = {"status": "no_match", "specs": []}
        if pattern == "undone":
            expected = {
                "status": "unfinished",
                "specs": [{
                    "spec_name": "undone-topic",
                    "spec_path": str(specs / "undone-topic"),
                    "done": 1,
                    "total": 2,
                }],
            }
        assert json.loads(capsys.readouterr().out) == expected

    @pytest.mark.parametrize("args", [
        ["--must-done", "topic"],
        ["--json", "topic"],
        ["--json", "--must-done"],
        ["--json", "--must-done", "a", "b"],
        ["--json", "--must-done", "--details", "topic"],
    ])
    def test_completion_lookup_rejects_invalid_options(self, capsys, args):
        with pytest.raises(SystemExit) as exc:
            main(["--include-unfinished-on-miss", *args])

        assert exc.value.code == 2
        assert "--include-unfinished-on-miss requires" in capsys.readouterr().err

    def test_must_undone_or_locked_retains_pending_local_specs(
        self, tmp_path, monkeypatch, capsys,
    ):
        from spec_lock import acquire

        self._setup(tmp_path, monkeypatch)
        specs = tmp_path / "specs"
        for name, project in [
            ("locked-topic", "project-a"),
            ("foreign-topic", "project-b"),
        ]:
            spec_dir = specs / name
            _setup_topic(spec_dir, str(tmp_path / project))
            _make_todo(spec_dir, [_task("1")])
            (spec_dir / "todo.json.lock").touch()

        finalizing = specs / "finalizing"
        _setup_topic(finalizing, str(tmp_path / "project-a"))
        _make_todo(finalizing, [_task("1")])
        acquire(finalizing, "apply-one-step")
        main(["--json", "--must-undone-or-locked"])
        result = json.loads(capsys.readouterr().out)
        expected = {"locked-topic", "undone-topic", "finalizing"}
        assert {t["spec_name"] for t in result} == expected

        main(["--json", "--must-undone"])
        result = json.loads(capsys.readouterr().out)
        assert [t["spec_name"] for t in result] == ["undone-topic"]

        main(["--json", "--details", "--must-undone-or-locked"])
        result = json.loads(capsys.readouterr().out)
        assert {t["spec_name"] for t in result} == expected
        undone = next(t for t in result if t["spec_name"] == "undone-topic")
        assert undone["next_step"] is not None
        assert undone["next_step"]["id"] == 2

    def test_must_undone_with_pattern(self, tmp_path, monkeypatch, capsys):
        self._setup(tmp_path, monkeypatch)

        main(["--must-undone", "undone"])

        out = capsys.readouterr().out
        assert "undone-topic" in out

    @pytest.mark.parametrize("started", [False, True])
    def test_batch_finds_pending_final_hook(self, tmp_path, monkeypatch, capsys, started):
        import spec_lock

        self._setup(tmp_path, monkeypatch)
        spec = tmp_path / "specs" / "done-topic"
        action = {"kind": "post-action", "started": started}
        _make_todo(spec, [dict(_task("1"), pending_action=action)])

        def query(*flags):
            main(["--json", "--prefer-exact", *flags, spec.name])
            return json.loads(capsys.readouterr().out)

        lock = None
        for state in ("idle", "held", "taken"):
            if state == "held":
                lock = spec_lock.acquire(spec, "apply")
            elif state == "taken":
                lock = spec_lock.takeover(spec, lock["id"], confirm_stopped=True)
            assert not query("--must-done")
            assert query("--must-undone")
            assert query("--must-undone-or-locked")
            lookup = query("--must-done", "--include-unfinished-on-miss")
            assert lookup["status"] == "unfinished"
            assert lookup["specs"][0]["done"] == 1
            assert common_mod.load_todo(spec)[0]["pending_action"] == action
        spec_lock.release(spec, lock["owner"])
        _make_todo(spec, [_task("1")])
        assert not query("--must-undone-or-locked")
        assert query("--must-done")
