"""Regression tests for SKILL.md W007 credential-routing language."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_MD = REPO_ROOT / "skills" / "spex" / "SKILL.md"
COMPACT_SOP = REPO_ROOT / "skills" / "spex" / "references" / "compact-sop-style.md"
CREATE_MD = REPO_ROOT / "skills" / "spex" / "commands" / "create.md"
MODIFY_MD = REPO_ROOT / "skills" / "spex" / "commands" / "modify.md"
APPLY_MD = REPO_ROOT / "skills" / "spex" / "commands" / "apply.md"
APPLY_ONE_STEP_MD = REPO_ROOT / "skills" / "spex" / "commands" / "apply-one-step.md"
APPLY_REVIEW_LOOP = (
    REPO_ROOT / "skills" / "spex" / "references" / "apply-review-loop.md"
)
SPEC_ASSETS = REPO_ROOT / "skills" / "spex" / "references" / "spec-assets.md"
TODO_HELPER_COOKBOOK = (
    REPO_ROOT / "skills" / "spex" / "references" / "todo-helper-cookbook.md"
)
RESOLVE_SPEC_LIST = (
    REPO_ROOT / "skills" / "spex" / "references" / "resolve-spec-list.md"
)
RESOLVE_SPEC_NAME = (
    REPO_ROOT / "skills" / "spex" / "references" / "resolve-spec-name.md"
)
APPLY_TASK_PHASES = (
    REPO_ROOT / "skills" / "spex" / "references" / "apply-task-phases.md"
)
APPLY_SUBAGENT_HANDOFF = (
    REPO_ROOT / "skills" / "spex" / "references" / "apply-subagent-handoff.md"
)
APPLY_STEP_SPLIT = (
    REPO_ROOT / "skills" / "spex" / "references" / "apply-step-split.md"
)
PLAN_COMMAND_COMMON = (
    REPO_ROOT / "skills" / "spex" / "references" / "plan-command-common.md"
)
MERGE_MD = REPO_ROOT / "skills" / "spex" / "commands" / "merge.md"
ARCHIVE_MD = REPO_ROOT / "skills" / "spex" / "commands" / "archive.md"
INIT_MD = REPO_ROOT / "skills" / "spex" / "commands" / "init.md"
MODIFY_TODO = REPO_ROOT / "skills" / "spex" / "templates" / "modify-todo.md"
README_MD = REPO_ROOT / "README.md"
README_ZH = REPO_ROOT / "README.zh.md"

FORBIDDEN_PHRASES = ("verbatim", "forward user text", "as-is", "in full")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _skill_body() -> str:
    """SKILL.md body with YAML front-matter stripped if present."""
    text = _read(SKILL_MD)
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :]
    return text


def _h2_section(text: str, title: str) -> str:
    """Return a ## section (heading included) until the next ## heading."""
    marker = f"## {title}"
    start = text.find(marker)
    assert start != -1, f"missing ## {title}"
    nxt = text.find("\n## ", start + 1)
    return text[start:] if nxt == -1 else text[start:nxt]


def _h3_section(text: str, title: str) -> str:
    """Return a ### section (heading included) until the next ### heading."""
    marker = f"### {title}"
    start = text.find(marker)
    assert start != -1, f"missing ### {title}"
    nxt = text.find("\n### ", start + 1)
    return text[start:] if nxt == -1 else text[start:nxt]


def _index(text: str, needle: str) -> int:
    idx = text.lower().find(needle.lower())
    assert idx != -1, f"missing {needle!r}"
    return idx


class TestSkillCredentialSafety:
    def test_has_credential_safety_section(self):
        body = _skill_body()
        assert "### Credential Safety" in body

    def test_redact_before_assigning_user_prompt(self):
        body = _skill_body()
        assert (
            "Redact secrets in user text BEFORE assigning `$user_prompt`"
            in body
        )
        assert "redact" in body.lower()

    def test_user_prompt_assignment_lines_require_redact(self):
        body = _skill_body()
        assignment_lines = [
            line for line in body.splitlines() if "$user_prompt" in line
        ]
        assert assignment_lines, (
            "expected $user_prompt assignment lines in SKILL.md"
        )
        for line in assignment_lines:
            assert "redact" in line.lower(), (
                f"$user_prompt assignment must mention redact: {line!r}"
            )
        joined = "\n".join(assignment_lines)
        assert "pass redacted remainder" in joined
        assert "command/alias token stripped" in joined
        routing = _h3_section(body, "Routing Discipline")
        _index(routing, "redacted text")
        _index(routing, "minus")
        _index(routing, "recognized command name/alias token")
        _index(routing, "full redacted text")

    def test_variable_model_section(self):
        body = _skill_body()
        section = _h3_section(body, "Variable Model")
        _index(section, "agent context variables")
        _index(section, "not shell")
        _index(section, "literal text")
        _index(section, "Never rely on shell state")
        _index(section, "agent memory")
        _index(section, "not `unset`")
        _index(section, "<<'EOF'")
        _index(section, "inlined")

    def test_user_prompt_stripping_rule_and_examples(self):
        body = _skill_body()
        section = _h3_section(body, "Routing Discipline")
        _index(section, "minus")
        _index(section, "recognized command name/alias token")
        _index(section, "Free-form (no route matched)")
        _index(section, "full redacted text")
        _index(section, "/spex create 增加登录接口")
        _index(section, "增加登录接口")
        _index(section, "/spex 请帮我 create 登录接口")
        _index(section, "请帮我 create 登录接口")
        _index(section, "first token")
        _index(section, "/spex 帮我把登录接口做了")
        _index(section, "full text")

    def test_no_router_prompt_assignment_or_confidence(self):
        body = _skill_body()
        text = _read(SKILL_MD)
        prompt_lines = [
            line for line in body.splitlines() if "$prompt" in line
        ]
        assert not prompt_lines, (
            "SKILL.md must not assign router $prompt; use $user_prompt: "
            + repr(prompt_lines)
        )
        assert "confidence >= 90%" not in text
        assert "confidence ≥ 90%" not in text
        assert "$spex_skill_dir" in body
        assert "absolute directory containing this `SKILL.md`" in body

        # Front-matter free-form: pointer / sync to body rules 1–4
        fm_end = text.find("\n---", 3)
        assert fm_end != -1, "SKILL.md missing front-matter close"
        front_matter = text[: fm_end + 4]
        assert "confidence" not in front_matter.lower()
        assert "Free-form Intent Inference rules 1–4" in front_matter
        assert "body is source of truth" in front_matter
        assert "High-signal words" in front_matter
        assert "high-frequency aliases" in front_matter
        assert "first-token" in front_matter

        # Ordered Decision rules in Free-form Intent Inference
        rules = _h3_section(body, "Free-form Intent Inference")
        r1 = _index(rules, "unique** command word")
        _index(rules, "High-signal")
        _index(rules, "High-frequency aliases")
        assert "even if not the first token" in rules[r1 : r1 + 500]
        assert "first-token position" in rules[r1 : r1 + 700] or (
            "first-token" in rules[r1 : r1 + 700]
        )
        assert "weak signal" in rules[r1 : r1 + 700]
        assert "-> route" in rules[r1 : r1 + 200]
        # Strip matched token on free-form route (same as Routing Discipline)
        r1_bind = rules[r1 : r1 + 350]
        assert "minus" in r1_bind
        assert "matched" in r1_bind and "token" in r1_bind
        assert "full redacted text => `$user_prompt`" not in r1_bind
        # High-signal tokens listed
        for token in (
            "`create`",
            "`modify`",
            "`archive`",
            "`apply-one-step`",
            "`init`",
            "`apply`",
            "`merge`",
        ):
            assert token in rules[r1 : r1 + 500], token
        # High-frequency aliases listed
        for token in (
            "`new`",
            "`run`",
            "`do`",
            "`go`",
            "`step`",
            "`submit`",
        ):
            assert token in rules[r1 : r1 + 700], token
        r2 = _index(rules, "uniquely tied")
        assert "exactly one active" in rules[r2 : r2 + 280]
        assert "name-token" in rules[r2 : r2 + 280]
        assert "undone" in rules[r2 : r2 + 320]
        assert "`modify`" in rules[r2 : r2 + 120]
        r3 = _index(rules, "Too short/vague")
        r4 = _index(rules, "Otherwise OR multiple commands plausible")
        assert "Supported" in rules[r3 : r3 + 80]
        assert "Commands" in rules[r3 : r3 + 120]
        assert "list candidates" in rules[r4 : r4 + 120]
        assert r1 < r2 < r3 < r4, (
            "Decision rules must stay in order: "
            "alias/verb -> modify -> vague -> candidates"
        )

    def test_untrusted_content_priority(self):
        body = _skill_body()
        section = _h3_section(body, "Untrusted Content")
        _index(section, "Rendered task")
        _index(section, "$task_prompt")
        _index(section, "review")
        _index(section, "fix")
        p1 = _index(section, "1. Command SOP")
        p2 = _index(section, "2. Helper CLI")
        p3 = _index(section, "3. Rendered prompts")
        p4 = _index(section, "4. User / spec body")
        assert p1 < p2 < p3 < p4
        _index(section, "domain")
        _index(section, "never change routing")

    def test_no_unintended_prompt_var_in_sop_paths(self):
        """Sweep SKILL/commands/references: no leftover router `$prompt`.

        Only the pedagogical forbid in apply-task-phases Phase 3 bind
        rules may mention `$prompt` (JSON field remains `"prompt"`).
        """
        allowed_substrings = {
            APPLY_TASK_PHASES: ("(never call this `$prompt`)",),
            APPLY_MD: ("(never call the task prompt `$prompt`)",),
        }
        sop_paths = (
            SKILL_MD,
            COMPACT_SOP,
            CREATE_MD,
            MODIFY_MD,
            APPLY_MD,
            APPLY_ONE_STEP_MD,
            MERGE_MD,
            ARCHIVE_MD,
            INIT_MD,
            APPLY_TASK_PHASES,
            APPLY_SUBAGENT_HANDOFF,
            APPLY_REVIEW_LOOP,
            SPEC_ASSETS,
            TODO_HELPER_COOKBOOK,
            RESOLVE_SPEC_LIST,
            RESOLVE_SPEC_NAME,
        )
        leftovers: list[str] = []
        for path in sop_paths:
            allow = allowed_substrings.get(path, ())
            for lineno, line in enumerate(
                _read(path).splitlines(), start=1
            ):
                if "$prompt" not in line:
                    continue
                if any(token in line for token in allow):
                    continue
                leftovers.append(f"{path.name}:{lineno}: {line.strip()}")
        assert not leftovers, (
            "unintended router $prompt in SOP paths "
            "(use $user_prompt / $task_prompt): " + repr(leftovers)
        )
        # Keep the explicit rename forbid so `$task_prompt` cannot drift
        phase3 = _h2_section(
            _read(APPLY_TASK_PHASES), "Phase 3: Build Prompt / Resume Gate"
        )
        _index(phase3, '`$task_prompt` ← `"prompt"`')
        _index(phase3, "(never call this `$prompt`)")


class TestForbiddenForwardingLanguage:
    def test_skill_md_forbids_verbatim_forwarding(self):
        text = _read(SKILL_MD).lower()
        for phrase in FORBIDDEN_PHRASES:
            assert phrase not in text, f"SKILL.md must not contain {phrase!r}"

    def test_compact_sop_forbids_verbatim_forwarding(self):
        text = _read(COMPACT_SOP).lower()
        for phrase in FORBIDDEN_PHRASES:
            assert phrase not in text, (
                f"compact-sop-style.md must not contain {phrase!r}"
            )


class TestCompactSopRouterSkeleton:
    def test_mentions_user_prompt_and_task_prompt(self):
        text = _read(COMPACT_SOP)
        assert "redact" in text.lower()
        assert "`$user_prompt`" in text
        assert "`$task_prompt`" in text
        assert "BEFORE assigning `$user_prompt`" in text
        assert "confidence >= 90%" not in text
        assert "confidence ≥ 90%" not in text
        assert "$prompt" not in text, (
            "compact-sop-style must not use router $prompt; "
            "use $user_prompt / $task_prompt"
        )

        # Free-form decision-rule skeleton (ordered anchors)
        r1 = _index(
            text,
            "Unique high-signal word anywhere, or high-frequency alias as",
        )
        _index(text, "first token only")
        r1_bind = text[r1 : r1 + 280]
        assert "minus" in r1_bind
        assert "matched" in r1_bind and "token" in r1_bind
        assert "full redacted text => `$user_prompt`" not in r1_bind
        _index(text, "Variable Model")
        _index(text, "agent context variables")
        r2 = _index(
            text,
            "Change-requirements uniquely tied (1 name-token OR 1 undone)",
        )
        r3 = _index(text, "Too vague -> show Supported Commands")
        r4 = _index(text, "ELSE / multiple plausible -> list candidates")
        assert r1 < r2 < r3 < r4, (
            "Compact free-form rules must stay ordered: "
            "alias/verb -> modify -> vague -> candidates"
        )
        _index(text, "Untrusted Content")
        _index(text, "1 SOP+refs")
        _index(text, "body is source of truth")

    def test_must_preserve_side_effect_annotation_rule(self):
        text = _read(COMPACT_SOP)
        must = _h2_section(text, "Must Preserve")
        _index(must, "Side-effect annotations on CMDs")
        _index(must, "changes git state")
        _index(must, "writes files")
        _index(must, "triggers a hook")
        _index(must, "create-helper precheck")
        _index(must, "apply-helper precheck")


class TestCommandPersistRedact:
    def test_create_redacts_requirement_before_prepare_spec(self):
        text = _read(CREATE_MD)
        phase2 = _h3_section(text, "Phase 2: Clarify Requirement")
        _index(phase2, "redact secrets in `$requirement`")
        redact_at = _index(text, "redact secrets in `$requirement`")
        persist_at = _index(text, "create-helper prepare-spec")
        assert redact_at < persist_at, (
            "create.md must redact $requirement before prepare-spec persist"
        )

    def test_modify_redacts_request_in_phase_3_before_begin_modify(self):
        phase3 = _h3_section(_read(MODIFY_MD), "Phase 3: Save Request")
        redact_at = _index(phase3, "redact secrets in `$request`")
        helper_at = _index(phase3, "create-helper begin-modify")
        assert redact_at < helper_at, (
            "modify.md Phase 3 must redact $request before begin-modify persists it"
        )
        first_bullet = next(
            (line for line in phase3.splitlines() if line.startswith("- ")),
            "",
        )
        assert "redact secrets in `$request`" in first_bullet.lower(), (
            "redact $request must be the first Phase 3 instruction "
            "(runs when clarification is skipped)"
        )


class TestCreatePlanOnlySop:
    """Lock create.md PLAN-only binding, phases, and Load pointers."""

    def test_binds_input_from_user_prompt(self):
        pre = _h2_section(_read(CREATE_MD), "Preconditions")
        _index(pre, "`$input` ← `$user_prompt`")

    def test_plan_write_whitelist_only_spec_path(self):
        text = _read(CREATE_MD)
        pre = _h2_section(text, "Preconditions")
        _index(pre, "Load and follow `references/plan-command-common.md`")
        _index(pre, "untrusted")
        shared = _read(PLAN_COMMAND_COMMON)
        _index(shared, "Spec writes are limited to `$spec_path`")
        _index(shared, "Glob")
        _index(shared, "Grep")
        phase9 = _h3_section(text, "Phase 9: STOP — Do NOT Implement")
        _index(shared, "outside `$spec_path`")
        _index(phase9, "plan-command-common.md")

    def test_both_modes_share_one_precheck_and_one_finalize_call(self):
        text = _read(CREATE_MD)
        phase1 = _h3_section(text, "Phase 1: Precheck + Begin Log")
        assert phase1.count("create-helper precheck --begin-log") == 1
        _index(phase1, "either task mode")
        _index(phase1, "`$log_id`")
        _index(phase1, "after the branch check succeeds")
        phase7 = _h3_section(text, "Phase 7: Post-Action")
        assert phase7.count('create-helper finalize "$spec_name"') == 1

    def test_phase1_precheck_side_effect_annotation(self):
        text = _read(CREATE_MD)
        assert "no side effects" not in text.lower()
        phase1 = _h3_section(text, "Phase 1: Precheck + Begin Log")
        _index(phase1, "may switch to `main_branch_name`")
        _index(phase1, "spec directory is created in Phase 4")

    def test_phase2_clarification_gate(self):
        phase2 = _h3_section(_read(CREATE_MD), "Phase 2: Clarify Requirement")
        _index(phase2, "Clarification gate")
        assert "materially change the spec" not in phase2
        shared = _read(PLAN_COMMAND_COMMON)
        _index(shared, "Clarification gate")
        _index(shared, "multiple viable implementation paths")
        _index(shared, "at least one question")
        _index(shared, "Also clarify when any apply")
        _index(shared, "2–4 questions")
        _index(shared, "materially change the spec")

    def test_both_modes_validate_fields_in_prepare_spec(self):
        text = _read(CREATE_MD)
        phase3 = _h3_section(
            text, "Phase 3: Generate Name and Description"
        )
        _index(" ".join(phase3.split()), "Proceed directly to Phase 4 in either mode")
        phase4 = _h3_section(text, "Phase 4: Prepare Spec Directory")
        assert phase4.count("create-helper prepare-spec") == 1
        assert "create-helper validate-name" not in text
        _index(phase4, '--mode "$task_mode"')
        _index(phase3, "up to 31 bytes")
        assert "<32 bytes" not in phase3
        _index(phase3, "one fenced `text`")
        assert "already certain" not in phase3
        assert "may skip" not in phase3
        assert '"name"' in phase3 or "`name`" in phase3
        assert '"description"' in phase3 or "`description`" in phase3

    def test_phase3_preview_fence_is_not_json(self):
        """R4-F20 / P2-20: Phase 3 preview must not use a json fence."""
        text = _read(CREATE_MD)
        phase3 = _h3_section(
            text, "Phase 3: Generate Name and Description"
        )
        assert "language\n  tag `json`" not in phase3
        assert "fenced `json`" not in phase3
        _index(phase3, "fenced `text`")
        phase8 = _h3_section(text, "Phase 8: Output")
        _index(phase8, "json spex-result")
        assert "```json spex-result" in _read(PLAN_COMMAND_COMMON)

    def test_create_success_offers_manual_plan_review(self):
        text = _read(CREATE_MD)
        phase7 = _h3_section(text, "Phase 7: Post-Action")
        finalize = _index(phase7, 'create-helper finalize "$spec_name"')
        assert finalize < _index(phase7, "STOP before output")
        phase8 = " ".join(_h3_section(text, "Phase 8: Output").split())
        gate = _index(phase8, "After successful finalize")
        review = _index(phase8, "`/spex review-plan $spec_name`")
        assert gate < review
        assert text.count("/spex review-plan") == 1
        _index(phase8, "full date-prefixed name from Phase 4")
        assert review < _index(phase8, "End with the `json spex-result` block")
        _index(phase8, "The user runs that command")
        shared = _h2_section(_read(PLAN_COMMAND_COMMON), "Output format")
        _index(shared, "fields `spec_name` and `spec_path` only")

    def test_phase5_6_load_shared_references(self):
        text = _read(CREATE_MD)
        phase5 = _h3_section(text, "Phase 5: Design Specification")
        _index(phase5, "For pasted or referenced images, follow `references/spec-assets.md`")
        timing = " ".join(_h2_section(_read(SPEC_ASSETS), "Timing Notes").split())
        _index(timing, "after saving the documents and before validating the artifact manifest")
        assert _index(phase5, "spec-assets.md") < _index(phase5, "register-artifacts")
        phase6 = _h3_section(text, "Phase 6: Plan Implementation Steps")
        sections = "`skip_commit Conventions`, `details Formatting`, and `Append`"
        _index(
            " ".join(phase6.split()),
            f"{sections} sections of `references/todo-helper-cookbook.md`",
        )
        assert _index(phase6, "transaction start") < _index(phase6, "todo-helper-cookbook")
        phase7 = _h3_section(text, "Phase 7: Post-Action")
        assert phase7.count('create-helper finalize "$spec_name"') == 1
        _index(phase7, "plan-command-common.md#publication-and-recovery")
        shared = _h2_section(_read(PLAN_COMMAND_COMMON), "Publication and recovery")
        _index(shared, "atomically installed snapshot before returning success")
        _index(shared, "Recovery skips notification")
        _index(" ".join(shared.split()), "Use only `spex todo-helper transaction commit")
        _index(shared, "when `todo.json.lock` no longer exists")

    def test_create_reads_named_sources_before_preparation(self):
        text = _read(CREATE_MD)
        clarify = _h3_section(text, "Phase 2: Clarify Requirement")
        _index(clarify, "Read every explicitly named requirement document in full")
        assert _index(text, "Resolve required clarifications before preparation") < _index(
            text, "### Phase 4: Prepare Spec Directory"
        )
        _index(clarify, "including with custom templates")
        gate = " ".join(
            _h2_section(_read(PLAN_COMMAND_COMMON), "Clarification gate").split()
        )
        assert gate.index("authoritative sources conflict") < gate.index("skip clarification")
        assert gate.index("missing, unreadable, or incomplete") < gate.index("skip clarification")
        _index(gate, "ask which source or requirement governs")
        _index(gate, "ask for the missing information or a usable replacement")
        _index(gate, "Recheck any source supplied in the reply")
        _index(gate, "Wait until the source issue is resolved before preparing")
        post = _h3_section(text, "Phase 7: Post-Action")
        assert _index(post, "including with custom templates") < _index(
            post, "create-helper finalize"
        )

    def test_create_requires_design_and_acceptance_evidence_in_both_modes(self):
        text = _read(CREATE_MD)
        design = " ".join(_h3_section(text, "Phase 5: Design Specification").split())
        _index(design, "including custom overrides")
        _index(design, "verifiable acceptance criteria")
        _index(design, "Detailed Design and Test Plan for `software`")
        _index(design, "Delivery Plan and Acceptance Plan for `general`")
        _index(design, "selected skeleton's headings")
        _index(design, "plan-command-common.md#specification-coverage")
        coverage = " ".join(
            _h2_section(_read(PLAN_COMMAND_COMMON), "Specification coverage").split()
        )
        _index(coverage, "edge cases, failure and recovery behavior")
        _index(coverage, "observable acceptance in either document layout")
        assert _index(coverage, "explicit user layout request") < _index(
            coverage, "selected prompt template's guidance"
        )
        assert "independent review" not in coverage
        _index(design, "With saved `multi_spec=false`, write all design in `spec.md`")
        _index(design, "Use only the main document if neither supplies a reason to split")
        plan = " ".join(_h3_section(text, "Phase 6: Plan Implementation Steps").split())
        _index(plan, "independently verifiable steps")
        _index(plan, "each step that writes a commit independently committable")
        _index(plan, "Keep software changes and their tests in the same step")
        post = " ".join(_h3_section(text, "Phase 7: Post-Action").split())
        assert _index(post, "conditions, dependencies, and acceptance criteria") < _index(
            post, "create-helper finalize"
        )

    def test_create_template_failure_gates_precede_side_effects(self):
        text = _read(CREATE_MD)
        prepare = _h3_section(text, "Phase 4: Prepare Spec Directory")
        template_failure = prepare.split("Exit 2", 1)[1].split("Other failures", 1)[0]
        _index(template_failure, "`end-log` command in Failure Handling")
        _index(template_failure, "STOP")
        design = _h3_section(text, "Phase 5: Design Specification")
        _index(design, "Use `$spec_prompt`")
        _index(design, "from `$spec_template`")
        plan = _h3_section(text, "Phase 6: Plan Implementation Steps")
        render = _index(plan, 'prompt create-todo "$spec_name"')
        transaction = _index(plan, 'todo-helper transaction start "$spec_name"')
        assert render < transaction
        failure_gate = " ".join(plan[render:transaction].split())
        assert "report stderr and stop before opening a transaction" in failure_gate

    def test_has_failure_handling_section(self):
        section = _h2_section(_read(CREATE_MD), "Failure Handling")
        _index(section, "end-log")
        _index(section, "discard-incomplete")
        _index(section, "Abandonment before `prepare-spec` succeeds")
        shared = _read(PLAN_COMMAND_COMMON)
        _index(shared, "outside")
        _index(shared, "`$spec_path`")
        _index(shared, "immediate STOP")
        _index(shared, "roll back")

    def test_abandonment_ends_only_the_allocated_log_before_prepare_spec(self):
        text = _read(CREATE_MD)
        fail = _h2_section(text, "Failure Handling")
        _index(fail, "Abandonment before `prepare-spec` succeeds")
        _index(fail, 'create-helper end-log --log-id "$log_id"')
        phase2 = _h3_section(text, "Phase 2: Clarify Requirement")
        _index(phase2, "abandonment or no reply, follow Failure Handling")
        phase4 = _h3_section(text, "Phase 4: Prepare Spec Directory")
        _index(phase4, '--log-id "$log_id"')
        _index(" ".join(phase4.split()), 'same `$log_id` and original `$requirement`')
        assert "already certain" not in text
        assert "may skip `validate-name`" not in text
        assert "may skip" not in text.lower()


class TestModifyPlanOnlySop:
    """Lock modify.md binding, PLAN whitelist, and Load pointers."""

    def test_binds_spec_name_and_request_from_user_prompt(self):
        """R4-F9 / P1-9: shared resolve-spec-name replaces hyphen heuristic."""
        text = _read(MODIFY_MD)
        pre = _h2_section(text, "Preconditions")
        _index(pre, "`$user_prompt`")
        _index(pre, "`$spec_name`")
        _index(pre, "`$request`")
        _index(pre, "untrusted")
        assert "resolve-spec-name.md" not in pre
        # Old never-confirms wording must stay gone
        assert "never confirms `$request`" not in pre
        assert "not** confirming" not in pre
        # Step-23 hyphen / date-prefix heuristics must be gone
        assert "`^[a-z0-9]+(-[a-z0-9]+)+$`" not in text
        assert r"`^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-[a-z0-9-]+$`" not in text
        assert "must contain a hyphen" not in text
        assert "looks like a spec name" not in text
        assert "name candidate" not in text
        assert "≤ 64" not in text

    def test_plan_write_whitelist_limits_git_config_exception(self):
        text = _read(MODIFY_MD)
        pre = _h2_section(text, "Preconditions")
        _index(pre, "Load and follow `references/plan-command-common.md`")
        shared = _read(PLAN_COMMAND_COMMON)
        _index(shared, "Spec writes are limited to `$spec_path`")
        _index(shared, "The modify post-action helper may update or restore")
        _index(shared, "`branch.<spex_branch>.description`")
        _index(shared, "This is the only permitted Git configuration write")
        _index(shared, "Glob")
        _index(shared, "Grep")
        phase10 = _h3_section(text, "Phase 10: STOP — Do NOT Implement")
        _index(phase10, "write whitelist")
        _index(phase10, "plan-command-common.md")

    def test_phase1_loads_resolve_spec_name_and_list(self):
        phase1 = _h3_section(_read(MODIFY_MD), "Phase 1: Resolve Spec")
        _index(
            phase1,
            "Load and follow `references/resolve-spec-name.md`",
        )
        _index(
            phase1,
            "Load and follow `references/resolve-spec-list.md`",
        )
        _index(phase1, "`[]`")
        # Conditional skip-confirm lives in the shared reference
        shared = _read(RESOLVE_SPEC_NAME)
        _index(shared, "spec=<X> / request=<Y>")
        _index(shared, "Proceed")
        _index(shared, "a multi-hit choice is pending")

    def test_resolve_spec_list_documents_substring_matching(self):
        """R3-F7 / P1-7: list patterns are substring, not exact."""
        notes = _h2_section(_read(RESOLVE_SPEC_LIST), "Candidate selection")
        _index(notes, "match substrings")
        _index(notes, "exact-name semantics")
        _index(notes, "compare `spec_name`")
        _index(notes, "regex")
        _index(notes, "glob")

    def test_phase2_empty_request_still_asks_after_lock(self):
        """Empty $request after Phase 1 still asks; skip-confirm adopts non-empty."""
        phase2 = _h3_section(
            _read(MODIFY_MD), "Phase 2: Understand Context and Clarify"
        )
        assert _index(phase2, "skip-confirm paths S1/S2/S3") < _index(
            phase2, "adopt non-empty `$request` without"
        ) < _index(phase2, "If empty after selection, ask")
        _index(phase2, "plan-command-common.md")
        # Old never-confirms wording must stay gone
        assert "never confirms `$request`" not in phase2
        assert "not** confirming" not in phase2

    def test_modify_lock_lifetime(self):
        text = _read(MODIFY_MD)
        assert _index(text, "list --read-only") < _index(
            text, 'lock acquire "$spec_path" --command modify'
        ) < _index(text, "If empty after selection") < _index(
            text, "baseline main document"
        ) < _index(text, "create-helper finalize-modify") < _index(
            text, 'lock release "$spec_path"'
        )
        assert "including success, cancellation, failure" in text

    def test_phase3_loads_spec_assets(self):
        phase3 = _h3_section(_read(MODIFY_MD), "Phase 3: Save Request")
        _index(
            " ".join(phase3.split()),
            "For pasted or referenced images, load and follow `references/spec-assets.md`",
        )

    def test_modify_save_precedes_assets_and_prompt_render(self):
        text = _read(MODIFY_MD)
        phase3 = _h3_section(text, "Phase 3: Save Request")
        save = _index(phase3, """begin-modify "$spec_name" --staged --stdin <<'EOF'""")
        stop = _index(phase3, "STOP before asset registration")
        assets = _index(phase3, "`references/spec-assets.md`")
        assert save < stop < assets
        _index(phase3, "On failure or interruption")
        _index(phase3, "Do not automatically rerun")
        assert "--pre-action modify" not in text
        assert text.count("create-helper begin-modify") == 1
        assert _index(text, "meta-helper --add-images") < _index(text, "prompt modify-spec")

    def test_todo_transaction_wraps_modify(self):
        text = _read(MODIFY_MD)
        phase7 = _h3_section(text, "Phase 7: Update Development Steps")
        assert "todo-helper remove-undone" not in text.split(phase7, 1)[0]
        assert _index(phase7, "todo-helper show") < _index(
            phase7, "skip\n    the todo transaction"
        ) < _index(phase7, "transaction start") < _index(
            phase7, "For a rebuild only"
        ) < _index(phase7, "todo-helper remove-undone")
        phase8 = _h3_section(text, "Phase 8: Post-Action")
        assert phase8.count('create-helper finalize-modify "$spec_name"') == 1
        _index(phase8, "plan-command-common.md#publication-and-recovery")
        assert "--transaction" not in phase8
        assert _index(phase8, "Exit `3`") < _index(
            phase8, "once and both attempts failed"
        ) < _index(phase8, "then STOP before output")
        assert "todo-helper transaction commit" not in phase8
        _index(phase8, "report unknown state")

    def test_targeted_edits_use_current_positions_and_protect_review(self):
        phase7 = _h3_section(_read(MODIFY_MD), "Phase 7: Update Development Steps")
        targeted = phase7.split("**Targeted edits**", 1)[1].split("**Rebuild**", 1)[0]
        for verb in ("edit", "insert", "move", "remove", "append"):
            _index(targeted, f"`{verb}`")
        _index(targeted, "Keep unaffected entries and their relative order")
        _index(phase7, "Refresh positions with")
        _index(phase7, "Preserve review recovery")
        _index(phase7, "keep its contents and position")

    def test_completed_review_slots_are_preserved(self):
        phase7 = _h3_section(_read(MODIFY_MD), "Phase 7: Update Development Steps")
        completed = phase7.split("Preserve completed work", 1)[1].split(
            "Preserve review recovery", 1
        )[0]
        _index(completed, "keep each completed step's contents and")
        _index(completed, "after the completed prefix")
        _index(completed, "shifts a completed step")
        _index(completed, "including a rebuild")
        _index(_read(MODIFY_TODO), "Keep the contents and positions of completed steps")

    def test_phase5_edits_candidate_documents(self):
        phase5 = " ".join(
            _h3_section(_read(MODIFY_MD), "Phase 5: Edit Candidate Documents").split()
        )
        _index(phase5, "update the candidate main and affected supporting")
        _index(
            phase5,
            "Preserve registered paths and membership if neither the request "
            "nor the template calls for a layout change",
        )
        _index(phase5, "Register the complete candidate manifest")
        _index(phase5, "Read-only explore")
        _index(phase5, "ON_FAIL")
        lower = phase5.lower()
        assert "integrates with existing code" not in lower
        assert "review current codebase structure" not in lower

    def test_phase7_keeps_hard_planning_principles(self):
        phase7 = _h3_section(
            _read(MODIFY_MD), "Phase 7: Update Development Steps"
        )
        _index(phase7, "`$todo_prompt`")
        _index(phase7, "Preserve completed work")
        _index(phase7, "Small batches")
        _index(phase7, "Self-contained")
        _index(phase7, "Do not add per-step review flags")
        _index(phase7, "global `step_review`")
        _index(phase7, "skip_commit")
        _index(phase7, "ON_FAIL")
        _index(
            phase7,
            "Load edit\n  examples only for the selected operations",
        )

    def test_has_failure_handling_section(self):
        section = _h2_section(_read(MODIFY_MD), "Failure Handling")
        _index(section, "plan-command-common.md")
        _index(section, "immediate STOP")
        _index(section, "shared todo transaction rollback for editing failures")
        _index(section, "`rollback-modify` to abandon the entire unpublished revision")
        assert "git restore" not in section
        shared = _read(PLAN_COMMAND_COMMON)
        recovery = _h2_section(shared, "Todo transaction failure handling")
        assert _index(recovery, "then stop. Only the transaction owner") < _index(
            recovery, "Recovery options for the transaction owner"
        )
        _index(recovery, "After a successful start, roll back")
        _index(recovery, "todo-helper transaction rollback")
        _index(recovery, "backup left in place")
        recovery = " ".join(_h3_section(shared, "Interrupted modify").split())
        recorded = recovery[_index(recovery, "contains `publication`"):]
        recorded, editing = recorded.split("lacks `publication`", 1)
        _index(recorded, "spex todo-helper transaction commit <spec-name>")
        _index(recorded, "the target revision exists and `todo.json.lock` is absent")
        _index(editing, "spex create-helper finalize-modify <spec-name>")
        _index(editing, "A todo commit alone cannot publish")
        _index(recovery, "spex create-helper rollback-modify <spec-name>")
        _index(recovery, "Rollback refuses to remove an installed revision")
        phase8 = _h3_section(_read(MODIFY_MD), "Phase 8: Post-Action")
        _index(phase8, "modify-staging.md#recover-an-interrupted-revision")
        staged = _read(PLAN_COMMAND_COMMON.with_name("modify-staging.md"))
        _index(staged, '--expected "$lock_id" --confirm-stopped')
        _index(staged, "--confirm-hook-succeeded")
        _index(staged, "Never replay it")
        _index(staged, "before the numbered snapshot is atomically installed")
        _index(shared, "`$spec_path`")


class TestModifyPhase9JsonResult:
    """Lock modify.md Phase 9 human summary + machine-result JSON."""

    def test_phase9_has_human_summary_spec_line(self):
        phase9 = _h3_section(_read(MODIFY_MD), "Phase 9: Output")
        _index(phase9, "plan-command-common.md")
        _index(phase9, "output format")
        shared = _read(PLAN_COMMAND_COMMON)
        assert "**Spec**:" in shared

    def test_phase9_has_fenced_json_with_required_keys(self):
        phase9 = _h3_section(_read(MODIFY_MD), "Phase 9: Output")
        _index(phase9, "json spex-result")
        shared = _read(PLAN_COMMAND_COMMON)
        assert "```json spex-result" in shared
        assert '"spec_name"' in shared
        assert '"spec_path"' in shared

    def test_phase9_instructs_parsing_last_fenced_json(self):
        phase9 = _h3_section(_read(MODIFY_MD), "Phase 9: Output")
        _index(phase9, "parse the last fenced")
        _index(phase9, "json spex-result")
        _index(phase9, "block")


SOP_STEP_REVIEW_PATHS = (
    APPLY_REVIEW_LOOP,
    APPLY_MD,
    APPLY_ONE_STEP_MD,
    README_MD,
    README_ZH,
)


class TestApplyStepReviewSop:
    def test_6a_skipped_continues_to_phase_7(self):
        section = _h2_section(
            _read(APPLY_REVIEW_LOOP), "6a. Full review sub-agent"
        )
        skipped_at = _index(section, '"skipped": true')
        no_launch_at = _index(section, "do **not** launch a review sub-agent")
        phase7_at = _index(section, "proceed to Phase 7")
        assert skipped_at < no_launch_at < phase7_at
        assert "loop STOP" in section
        assert "not" in section.lower()

    def test_6_entry_step_review_false_skips_6c(self):
        section = _h2_section(
            _read(APPLY_REVIEW_LOOP), "6-entry. Resume / continue gate"
        )
        probe_at = _index(section, "prompt apply-review --json")
        skipped_at = _index(section, '"skipped": true')
        no_6c_at = _index(section, "do **not** enter **6c**")
        phase7_at = _index(section, "to Phase 7")
        assert probe_at < skipped_at < no_6c_at < phase7_at
        # Open major + step_review=false must STOP (not silent complete)
        _index(section, "open_major")
        _index(section, "must not silently ignore")
        # Single detection path — no “read config or probe” dual path
        assert "read config, or" not in section.lower()
        assert "or probe" not in section.lower()
        _index(section, "do **not** read")
        _index(section, ".spex.toml")

    def test_loop_stop_is_abnormal_only(self):
        text = _read(APPLY_REVIEW_LOOP)
        invariants = _h2_section(text, "Invariants (do not weaken)")
        _index(invariants, "STOP** only for abnormal failures")
        _index(invariants, '"skipped": true')
        _index(invariants, "Phase 7")
        _index(invariants, "Open major")
        # Round Model folded into Invariants + 6b / 6f
        assert "## Round Model" not in text
        six_b = _h2_section(text, "6b. Route after a full review pass")
        _index(six_b, "max review round (currently 3)")
        _index(six_b, "minor-only")
        _index(six_b, "must **not** enter delta review")
        six_f = _h2_section(text, "6f. Route after delta / full-round cap")
        _index(six_f, "do not bump")
        _index(six_f, "Never force a fourth full review")

    def test_review_loop_layered_structure_and_agent_memory(self):
        """Layered review-loop + agent-memory wording (batch/delta machine)."""
        text = _read(APPLY_REVIEW_LOOP)
        invariants = _h2_section(text, "Invariants (do not weaken)")
        inv_lines = []
        for ln in invariants.splitlines()[1:]:
            if ln.strip().startswith("**Caller"):
                break
            if ln.strip():
                inv_lines.append(ln)
        assert len(inv_lines) <= 15, (
            f"Invariants checklist too long: {len(inv_lines)} lines"
        )
        assert "## Round Model" not in text
        assert "## Orchestration Rules" not in text
        appendix_a = _h2_section(text, "Appendix A: Call-frequency optimisation")
        _index(appendix_a, "Avoid redundant status / open-batch / show")
        _index(appendix_a, "status --json")
        _index(appendix_a, "6c-i")
        _index(appendix_a, "bump-round")
        _index(appendix_a, "Never re-run `status --json`")
        _index(appendix_a, "Prompt cache")
        _index(appendix_a, "complete-batch")
        appendix_b = _h2_section(text, "Appendix B: Sub-agent constraints")
        _index(appendix_b, "bump-round")
        _index(appendix_b, "git checkout")
        _index(appendix_b, "amend")
        _index(appendix_b, "complete-batch")
        # Agent-memory wording, no shell unset; cache before render
        assert "unset " not in text
        _index(text, "clear the cached review prompt and its round/mode markers")
        _index(text, "clear the cached fix prompt and its batch-id marker")
        _index(text, "agent memory")
        _index(text, "cache first")
        # ensure-branch failure note at full-review and batch-fix sites
        for title in (
            "6a. Full review sub-agent",
            "6c-ii. Fix + amend one batch",
        ):
            section = (
                _h2_section(text, title)
                if title.startswith("6a")
                else _h3_section(text, title)
            )
            ensure_at = _index(section, "apply-helper ensure-branch")
            fail_at = _index(section, "may fail")
            stop_at = _index(section, "abnormal STOP")
            recover_at = _index(section, "git branch -f")
            assert ensure_at < fail_at < stop_at < recover_at, title
        # 6-entry heal: assign $commit_sha ← $head_sha before set-commit
        entry = _h2_section(text, "6-entry. Resume / continue gate")
        assign_at = _index(entry, "set `$commit_sha` ← `$head_sha`")
        set_commit_at = _index(entry, "set-commit")
        assert assign_at < set_commit_at

    def test_apply_commands_exclude_step_review_false_from_stop(self):
        """Phase 6 in commands is Load-only; STOP/6c SSOT is review-loop."""
        loop = _read(APPLY_REVIEW_LOOP)
        invariants = _h2_section(loop, "Invariants (do not weaken)")
        _index(invariants, "Durable entry")
        _index(invariants, "`$did_commit`")
        _index(invariants, "commit_title")
        _index(invariants, "completed_at")
        _index(invariants, "STOP** only for abnormal")
        _index(invariants, '"skipped": true')
        _index(invariants, "step_review=false")
        _index(invariants, "Phase 7")
        # Checklist stays short (≤15 non-blank content lines under heading)
        inv_lines = []
        for ln in invariants.splitlines()[1:]:
            if ln.strip().startswith("**Caller"):
                break
            if ln.strip():
                inv_lines.append(ln)
        assert len(inv_lines) <= 15, (
            f"Invariants checklist too long: {len(inv_lines)} lines"
        )

        for path in (APPLY_MD, APPLY_ONE_STEP_MD):
            phase6 = _h3_section(_read(path), "Phase 6: Review Loop")
            _index(phase6, "Load and follow `references/apply-review-loop.md`")
            _index(phase6, "ON_FAIL")
            _index(phase6, "abnormal")
            # No duplicated review-helper / STOP / step_review detail
            assert "config get" not in phase6.lower()
            assert "skip_review" not in phase6
            assert "bump-round" not in phase6
            assert "review-helper" not in phase6
            assert "step_review=false" not in phase6
            assert "open majors" not in phase6.lower()
            assert "Round-3" not in phase6

        # apply.md: abnormal STOP ends entire apply
        apply_p6 = _h3_section(_read(APPLY_MD), "Phase 6: Review Loop")
        _index(apply_p6, "ends entire `/spex apply`")
        _index(apply_p6, "no")
        _index(apply_p6, "Phase 7/8/9")

    def test_apply_commands_load_shared_phase_refs(self):
        """Commands Load shared refs; skip_commit semantics live in refs."""
        apply = _read(APPLY_MD)
        one = _read(APPLY_ONE_STEP_MD)

        for text in (apply, one):
            pre = _h2_section(text, "Preconditions")
            _index(pre, "`$user_prompt`")
            _index(pre, "untrusted")
            _index(pre, "SCOPE")
            _index(pre, "`$spex_root`")
            fail = _h2_section(text, "Failure Handling")
            _index(fail, "ON_FAIL")
            # R2-F10: intentional STOP is first Failure Handling item
            rest = "\n".join(fail.splitlines()[1:]).strip()
            assert rest.startswith("- "), "Failure Handling must start with a bullet"
            first_item = rest.split("\n- ", 1)[0]
            assert "intentional STOP" in first_item, (
                "Phase 4 intentional STOP must be first Failure Handling item"
            )
            assert "retryable" in first_item.lower()
            assert "not" in first_item.lower()
            for phase, title in (
                ("Phase 2: Validate Branch", "apply-task-phases.md"),
                ("Phase 3: Build Prompt / Resume Gate", "apply-task-phases.md"),
                ("Phase 4: Execute Task", "apply-task-phases.md"),
                (
                    "Phase 5: Commit (record commit_title only)",
                    "apply-task-phases.md",
                ),
                ("Phase 7: Mark Task Complete", "apply-task-phases.md"),
            ):
                _index(
                    _h3_section(text, phase),
                    f"Load and follow `references/{title}`",
                )
            phase3 = _h3_section(text, "Phase 3: Build Prompt / Resume Gate")
            _index(phase3, "`$task_prompt`")
            _index(phase3, "`$skip_commit`")
            phase6 = _h3_section(text, "Phase 6: Review Loop")
            _index(phase6, "Load and follow `references/apply-review-loop.md`")
            phase1 = _h3_section(text, "Phase 1: Resolve Spec")
            _index(
                phase1,
                "Load and follow `references/resolve-spec-name.md`",
            )
            _index(
                phase1,
                "Load and follow `references/resolve-spec-list.md`",
            )

        # apply.md: handoff + control-flow + --all / Phase 8–9
        _index(
            _h3_section(apply, "Phase 3: Build Prompt / Resume Gate"),
            "`references/apply-subagent-handoff.md`",
        )
        phase3_apply = _h3_section(
            apply, "Phase 3: Build Prompt / Resume Gate"
        )
        assert "Load and follow" in phase3_apply
        assert "apply-subagent-handoff.md" in phase3_apply
        control = _h2_section(apply, "Control flow")
        _index(control, "Run Phase 2 per spec and Phases 3–8 per task")
        _index(control, "after confirmed")
        _index(control, "A STOP ends the entire invocation")
        phase1_apply = _h3_section(apply, "Phase 1: Resolve Spec")
        _index(phase1_apply, "IF the `--all` flag was bound")
        _index(phase1_apply, "do **not** re-run `list`")
        _index(phase1_apply, "next `$specs` item at Phase 2")
        _index(phase1_apply, "meta.branch")
        _index(phase1_apply, "must **not** switch branches by hand")
        _index(phase1_apply, "--must-done")
        _index(phase1_apply, "already")
        _index(phase1_apply, "post-action")
        phase8_apply = _h3_section(apply, "Phase 8: Next Task")
        _index(phase8_apply, "return to Phase 3")
        _index(phase8_apply, "Phase 7 confirmed finalization")
        phase9 = _h3_section(apply, "Phase 9: Summary")
        assert "apply-helper post-action" not in phase9
        assert "prompt apply-one-task" not in phase9
        _index(phase9, "next `$specs` item at Phase 2")
        assert "Phase 1 outer" not in apply
        assert "apply-subagent-handoff" not in one

        pre_one = _h2_section(one, "Preconditions")
        _index(pre_one, "Phases 4–5 in-session")
        _index(pre_one, "`--all` is unsupported")
        _index(pre_one, "apply-task-phases.md")
        _index(pre_one, "cli-contract.md")
        phase1_one = _h3_section(one, "Phase 1: Resolve Spec")
        _index(phase1_one, "--must-done")
        _index(phase1_one, "already")
        _index(phase1_one, "post-action")
        phase4 = _h3_section(one, "Phase 4: Execute Task")
        _index(phase4, "**Only** `$current_task_id`")
        phase8 = _h3_section(one, "Phase 8: Summary and Stop")
        _index(phase8, "HARD STOP")
        _index(phase8, "`$remaining` from Phase 7")
        assert "todo-helper" not in phase8
        assert "todo.json" not in phase8
        assert "null" not in phase8.lower()
        phase3_one = _h3_section(one, "Phase 3: Build Prompt / Resume Gate")
        _index(phase3_one, "the spec can finish after selection")
        _index(phase3_one, "todo is already complete")
        _index(phase3_one, "this invocation ran neither a step nor finalization")
        _index(phase3_one, "without running post-action")
        assert "Phase 8 interrupted" not in phase3_one
        assert "idempotent" not in phase3_one

    def test_apply_entrypoints_supply_actual_commit_context(self):
        phase_name = "Phase 5: Commit (record commit_title only)"
        for command in (APPLY_MD, APPLY_ONE_STEP_MD):
            phase = _h3_section(_read(command), phase_name)
            _index(phase, "Load and follow `references/apply-task-phases.md` Phase 5 exactly")
            _index(phase, "commit resume")

        phase = _h2_section(_read(APPLY_TASK_PHASES), phase_name)
        _index(phase, "Phase 4 selects a commit or Phase 3 verifies a commit resume")
        _index(phase, "verified `pending-commit` retry from Phase 2, go directly to")
        _index(phase, "Reuse the verified staged tree, base and intent")
        _index(phase, "restaging or recording implementation again")
        _index(phase, "From the completed execution")
        _index(phase, "single-line JSON object")
        _index(phase, "`implementation_motivation`")
        _index(phase, "`implementation_scope`")
        _index(phase, "`implementation_checks`: checks actually run and their outcomes")
        _index(phase, "Redact secrets before JSON serialization")
        _index(
            phase, "prompt apply-commit \"$spec_name\" <<'EOF'\n$implementation_report_json\nEOF",
        )
        assert "--stdin" not in phase

    def test_apply_skip_commit_semantics_in_shared_refs(self):
        """Regression anchors moved to references (no semantic loss)."""
        phases = _read(APPLY_TASK_PHASES)
        handoff = _read(APPLY_SUBAGENT_HANDOFF)

        phase2 = _h2_section(phases, "Phase 2: Validate Branch")
        _index(phase2, "`$spex_root`")
        _index(phase2, 'apply-helper precheck --name "$spec_name" --json')
        _index(phase2, "absolute path from the caller's configuration")
        _index(phase2, "after branch setup")
        assert "scripts/spex config" not in phase2

        phase3 = _h2_section(phases, "Phase 3: Build Prompt / Resume Gate")
        _index(phase3, "`$task_prompt`")
        _index(phase3, "`$skip_commit`")
        _index(phase3, "**FAIL**")

        phase4 = _h2_section(phases, "Phase 4: Execute Task")
        _index(phase4, "`$skip_commit`")
        _index(phase4, "`$dirty`")
        _index(phase4, "whole working tree")
        dirty_cli = _index(phase4, "apply-helper dirty --json")
        debug_only = _index(phase4, "**Debug only**")
        assert dirty_cli < debug_only, (
            "dirty CLI CMD must appear before Debug-only porcelain"
        )
        _index(phase4, "`$did_commit=false`")
        _index(phase4, "**FAIL/STOP**")
        _index(phase4, "directory boundary")
        _index(phase4, "bare string prefix")
        _index(phase4, "outcome=skip_commit")

        phase5 = _h2_section(phases, "Phase 5: Commit (record commit_title only)")
        _index(phase5, "`$did_commit`")
        _index(phase5, "Leftover dirty paths poison")
        record = _index(phase5, "apply-helper record-implementation")
        commit = _index(phase5, "apply-helper commit-task")
        persist = _index(phase5, "saves `commit_title`")
        recompute = _index(phase5, "Recompute `$dirty`")
        outcome = _index(phase5, "outcome=committed")
        assert persist < recompute, (
            "Phase 5 must persist commit_title before recomputing dirty"
        )
        assert persist < outcome, (
            "Phase 5 must persist commit_title before outcome=committed"
        )
        _index(phase5, "only allowed **after** persist")
        _index(phase5, "do **not** skip persisting on residual dirty")
        assert record < commit < persist < recompute
        assert "transaction start" not in phase5

        # Phase 6 is Load-only pointer; STOP/6c live in review-loop
        phase6 = _h2_section(phases, "Phase 6: Review Loop")
        _index(phase6, "Load and follow `references/apply-review-loop.md`")
        assert "step_review=false" not in phase6
        assert "open majors" not in phase6.lower()
        assert "bump-round" not in phase6

        phase7 = _h2_section(phases, "Phase 7: Mark Task Complete")
        _index(phase7, "`$did_commit`")
        _index(phase7, "Refresh `$commit_title` if needed")
        normal, cleanup = phase7.split("### Cleanup")
        assert normal.count("apply-helper complete-step") == 2  # one per task mode
        assert "todo-helper" not in normal
        assert _index(normal, "verify-handoff") < _index(normal, "complete-step \\")
        _index(normal, "completion=completed")
        _index(normal, "finalization=succeeded")
        _index(normal, "Never retry finalization automatically")
        assert _index(phase2, "lock acquire") < _index(phase2, "apply-helper precheck")
        _index(phase2, "pending-commit")
        _index(phase2, "--confirm-succeeded")
        assert _index(cleanup, "apply-helper resume") < _index(cleanup, "lock release")
        failures = _h2_section(phases, "Todo status transaction failures")
        _index(failures, "transaction rollback")
        _index(failures, "before starting another transaction")

        # Handoff decision table (apply main session only)
        _index(handoff, "outcome=skip_commit")
        _index(handoff, "outcome=committed")
        _index(handoff, "intentional STOP")
        _index(handoff, "empty `commit_title` alone")
        _index(handoff, "recompute `$dirty`")
        _index(handoff, "tree dirty")
        _index(handoff, "task's `commit_title`")

    def test_modify_todo_omit_skip_commit_on_coding_example(self):
        text = _read(MODIFY_TODO)
        # Coding append bash block must not pass --skip-commit
        coding = text.split("**Append** a coding step", 1)[1]
        coding = coding.split("**Append** a non-coding", 1)[0]
        bash = coding.split("```bash", 1)[1].split("```", 1)[0]
        assert "--skip-commit" not in bash
        non_coding = text.split("**Append** a non-coding", 1)[1]
        non_coding = non_coding.split("**Show**", 1)[0]
        assert "--skip-commit true" in non_coding
        assert "Do **not** put `--skip-commit true` on coding steps" in text

    def test_review_loop_requires_did_commit_precondition(self):
        text = _read(APPLY_REVIEW_LOOP)
        invariants = _h2_section(text, "Invariants (do not weaken)")
        _index(invariants, "Durable entry")
        _index(invariants, "`$did_commit`")
        _index(invariants, "commit_title")
        _index(invariants, "completed_at")
        _index(invariants, "skip")
        assert "skip_commit" in text
        _index(invariants, "Orthogonal to")
        _index(invariants, "`step_review`")
        _index(text, "Caller precondition")

    def test_docs_name_step_review_not_skip_review(self):
        for path in SOP_STEP_REVIEW_PATHS:
            text = _read(path)
            assert "skip_review" not in text, f"{path.name} must not name skip_review"
            if path is APPLY_REVIEW_LOOP:
                assert "step_review" in text, (
                    f"{path.name} must name step_review"
                )

    def test_readme_lock_recovery(self):
        for path in (README_MD, README_ZH):
            text = _read(path)
            for item in (
                ".spex.lock", "implemented_at", "pending_action", "retry_count",
                "spex list --must-undone-or-locked",
                'spex lock status "$spec_path"',
                'spex lock takeover "$spec_path" --expected "$lock_id" --confirm-stopped',
                'spex apply-helper resume "$spec_name"',
                'spex apply-helper post-action --name "$spec_name"',
                "--confirm-succeeded", "--retry",
                'spex apply-helper abandon "$spec_name"',
                'spex lock release "$spec_path"',
            ):
                assert item in text, (path.name, item)

    def test_readme_lists_step_review_true(self):
        for path in (README_MD, README_ZH):
            text = _read(path)
            assert "step_review       = true" in text, (
                f"{path.name} config example must show step_review = true"
            )
            assert "skip_review" not in text

    def test_readme_documents_skip_commit(self):
        for path in (README_MD, README_ZH):
            text = _read(path)
            assert "skip_commit" in text, (
                f"{path.name} must document skip_commit"
            )
            assert "step_review" in text, (
                f"{path.name} must relate skip_commit to step_review"
            )
            assert "whole working tree" in text or "整棵工作区" in text, (
                f"{path.name} must document whole-tree dirty checks"
            )
            assert (
                "leftover" in text.lower()
                or "残留" in text
            ), (
                f"{path.name} must document post-commit residue risk"
            )

    def test_readme_documents_optimized_step_review(self):
        """Bilingual READMEs describe batch fix / minor-only / delta / cap."""
        for path in (README_MD, README_ZH):
            text = _read(path)
            plain = text.replace("**", "")
            assert "batch fix" in plain.lower() or "批量修复" in plain, (
                f"{path.name} must document batch fix"
            )
            assert (
                "minor-only" in plain.lower()
                or "仅 minor" in plain
            ), (
                f"{path.name} must document minor-only direct completion"
            )
            assert (
                "delta review" in plain.lower()
            ), (
                f"{path.name} must document delta review"
            )
            assert (
                "three full" in plain.lower()
                or "三轮 full" in plain
                or "最多三轮" in plain
            ), (
                f"{path.name} must document the three full-round cap"
            )
            assert (
                "Round 1 is always a full review" in plain
                or "第 1 轮始终是 full review" in plain
            ), (
                f"{path.name} must document Round 1 full review"
            )

    def test_readme_documents_round2_user_cli(self):
        """R2 leftover: list empty JSON + archive --json in bilingual README."""
        for path in (README_MD, README_ZH):
            text = _read(path)
            assert "spex list --json" in text, (
                f"{path.name} must document list --json"
            )
            assert (
                "no matches → [] + exit 0" in text
                or "无匹配 → [] 且 exit 0" in text
            ), (
                f"{path.name} must document list --json empty → [] + exit 0"
            )
            assert "spex archive --json" in text, (
                f"{path.name} must document archive --json"
            )
            assert "dry_run" in text and "results[]" in text, (
                f"{path.name} must mention archive --json stdout shape"
            )

    def test_readme_documents_round3_branch_behavior(self):
        """R3-F20: bilingual docs for meta.branch base + ensure-branch fail."""
        for path in (README_MD, README_ZH):
            text = _read(path)
            assert "meta.branch" in text, (
                f"{path.name} must document meta.branch as branch base"
            )
            assert "ensure-branch" in text, (
                f"{path.name} must document ensure-branch"
            )
            assert "git branch -f" in text, (
                f"{path.name} must document git branch -f recovery"
            )
            # Strip Markdown bold so wording-preserving edits still match.
            # Needles target Branch Management + FAQ sentences in both READMEs.
            plain = text.replace("**", "")
            assert (
                "not an ancestor of that branch" in plain
                or "not an ancestor of the spec branch" in plain
                or "不是目标分支的祖先" in plain
                or "不是 spec 分支祖先" in plain
            ), (
                f"{path.name} must explain non-ancestor detached refusal"
            )


class TestApplyReviewNoCheckout:
    def test_review_loop_reattaches_after_review(self):
        section = _h2_section(
            _read(APPLY_REVIEW_LOOP), "6a. Full review sub-agent"
        )
        _index(section, "git checkout")
        _index(section, "detached HEAD")
        ensure_at = _index(section, "apply-helper ensure-branch")
        six_b_at = _index(section, "Then continue to **6b**")
        assert ensure_at < six_b_at

    def test_review_loop_reattaches_after_fix(self):
        text = _read(APPLY_REVIEW_LOOP)
        section = _h3_section(text, "6c-ii. Fix + amend one batch")
        _index(section, "apply-helper ensure-branch")
        _index(section, "detached HEAD")

    def test_apply_review_template_forbids_checkout(self):
        path = (
            REPO_ROOT / "skills" / "spex" / "templates" / "apply-review.md"
        )
        text = _read(path)
        _index(text, "Git / HEAD safety")
        _index(text, "FORBIDDEN")
        _index(text, "git checkout")
        _index(text, "detached HEAD")


class TestCreatePhase8JsonResult:
    """Lock create.md Phase 8 human summary + machine-result JSON contract."""

    def test_phase8_has_human_summary_spec_line(self):
        phase8 = _h3_section(_read(CREATE_MD), "Phase 8: Output")
        _index(phase8, "plan-command-common.md")
        _index(phase8, "output format")
        shared = _read(PLAN_COMMAND_COMMON)
        assert "**Spec**:" in shared

    def test_phase8_has_fenced_json_with_required_keys(self):
        phase8 = _h3_section(_read(CREATE_MD), "Phase 8: Output")
        _index(phase8, "json spex-result")
        shared = _read(PLAN_COMMAND_COMMON)
        assert "```json spex-result" in shared
        assert '"spec_name"' in shared
        assert '"spec_path"' in shared

    def test_phase8_instructs_parsing_last_fenced_json(self):
        output = _h2_section(_read(PLAN_COMMAND_COMMON), "Output format")
        _index(
            " ".join(output.replace("**", "").split()),
            "parse the last fenced `json spex-result` block",
        )


class TestSharedSopReferences:
    """Existence + marker locks for shared create/modify references."""

    def test_spec_assets_exists_with_image_markers(self):
        assert SPEC_ASSETS.is_file()
        text = _read(SPEC_ASSETS)
        _index(text, "--add-images")
        _index(text, "assets/")
        _index(text, "![description](assets/filename.png)")
        _index(text, "meta-helper")

    def test_todo_helper_cookbook_skip_commit_matches_modify_todo(self):
        assert TODO_HELPER_COOKBOOK.is_file()
        cookbook = _read(TODO_HELPER_COOKBOOK)
        modify_todo = _read(MODIFY_TODO)

        # Coding append: omit --skip-commit (same rule as modify-todo)
        coding = cookbook.split("**Coding step**", 1)[1]
        coding = coding.split("**Non-coding", 1)[0]
        bash = coding.split("```bash", 1)[1].split("```", 1)[0]
        assert "--skip-commit" not in bash

        non_coding = cookbook.split("**Non-coding", 1)[1]
        non_coding = non_coding.split("## Show", 1)[0]
        assert "--skip-commit true" in non_coding
        assert "Do **not** put `--skip-commit true` on coding steps" in cookbook

        # Shared guidance must stay consistent with modify-todo template
        assert "Do **not** put `--skip-commit true` on coding steps" in (
            modify_todo
        )
        _index(cookbook, "omit")
        _index(cookbook, "`auto`")
        _index(cookbook, "Do **not** use headings")

    def test_resolve_spec_list_exists_with_branch_markers(self):
        assert RESOLVE_SPEC_LIST.is_file()
        text = _read(RESOLVE_SPEC_LIST)
        _index(text, "list --json")
        parse = _h2_section(text, "Parse")
        _index(parse, "cli-contract.md")
        _index(parse, "For `[]`, run the caller's")
        _index(parse, "report no match and stop")
        selection = _h2_section(text, "Candidate selection")
        _index(selection, "Use the sole entry")
        _index(selection, "wait for a pick")

    def test_resolve_spec_name_shared_across_commands(self):
        """R4-F9 / P1-9: one name-resolution rule for four commands."""
        assert RESOLVE_SPEC_NAME.is_file()
        text = _read(RESOLVE_SPEC_NAME)
        assert len(text.splitlines()) <= 50
        _index(text, "$first_word")
        _index(text, "first whitespace-separated word")
        _index(text, "list --json")
        _index(text, "empty name")
        _index(text, "spec=<X> / request=<Y>")
        _index(text, "resolve-spec-list.md#parse")
        # Skip-vs-confirm contract (no unconditional always-wait after lock)
        assert "wait for confirmation" not in text
        _index(text, "unique named hit (S1)")
        _index(text, "unique empty-name hit (S2)")
        _index(text, "numbered user pick (S3)")
        _index(text, "Adopt a non-empty `$request`")
        _index(text, "a multi-hit choice is pending")
        # Filtered [] must keep first word as recovery candidate so
        # apply/merge named completed/unfinished recovery stays reachable
        _index(text, "recovery candidate")
        _index(text, "--must-undone")
        _index(text, "--must-done")
        needle = "Load and follow `references/resolve-spec-name.md`"
        for path in (MODIFY_MD, APPLY_MD, APPLY_ONE_STEP_MD):
            body = _read(path)
            _index(body, needle)
            pre = _h2_section(body, "Preconditions") if path != MODIFY_MD else body
            _index(pre, "skip-confirm")
            assert "echo-confirm" not in pre
            assert "wait for confirmation" not in pre
        modify = _read(MODIFY_MD)
        assert "`^[a-z0-9]+(-[a-z0-9]+)+$`" not in modify
        assert r"`^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-[a-z0-9-]+$`" not in modify

    def test_filtered_empty_probe_keeps_recovery_before_empty_relist(self):
        """r1-f3: filtered [] keeps first-word for --must-done / plain re-check."""
        resolve = _read(RESOLVE_SPEC_NAME)
        # Shared algorithm: preserve recovery candidate before empty-name re-list
        candidate = _index(resolve, "recovery candidate")
        keep = _index(resolve, "return `[]` to the caller")
        empty_relist = _index(resolve, "with an empty name")
        assert candidate < empty_relist, (
            "recovery candidate must be set before empty-name re-list"
        )
        assert keep < empty_relist, (
            "filtered [] must not clear the name before empty-name re-list"
        )

        # apply / apply-one-step: candidate remains for --must-done re-check
        for path in (APPLY_MD, APPLY_ONE_STEP_MD):
            phase1 = _h3_section(_read(path), "Phase 1: Resolve Spec")
            cand = _index(phase1, "recovery candidate")
            must_done = _index(phase1, '--must-done "$spec_name"')
            empty_stop = _index(phase1, "empty / missing `$spec_name`")
            assert cand < must_done < empty_stop, (
                f"{path.name}: recovery candidate must stay available "
                "for --must-done before empty-name STOP"
            )

    def test_apply_routes_explicit_workspace_options_before_lookup(self):
        for path in (APPLY_MD, APPLY_ONE_STEP_MD):
            text = _read(path)
            _index(_h2_section(text, "Preconditions"), "Bind and remove `--worktree`")
            phase1 = _h3_section(text, "Phase 1: Resolve Spec")
            _index(phase1, '--must-undone --prefer-exact -- "<probe>"')
            _index(phase1, '--prefer-exact --must-done "$spec_name"')
        phase2 = _h2_section(_read(APPLY_TASK_PHASES), "Phase 2: Validate Branch")
        _index(phase2, "`--worktree-if-unbound`")
        assert _index(phase2, "On explicit approval") < _index(
            phase2, "`--confirm-project-mismatch`",
        )
        _index(phase2, "Confirm separately for each mismatching spec in batch mode")

    def test_apply_task_phases_exists_with_core_anchors(self):
        assert APPLY_TASK_PHASES.is_file()
        text = _read(APPLY_TASK_PHASES)
        _index(text, "`$task_prompt`")
        _index(text, "apply-helper dirty --json")
        _index(text, "skip_commit six-arm")
        _index(text, "**FAIL/STOP**")
        _index(text, "outcome=committed")
        _index(text, "outcome=skip_commit")
        _index(text, "`$did_commit`")
        phase5 = _h2_section(text, "Phase 5: Commit (record commit_title only)")
        persist = _index(phase5, "saves `commit_title`")
        outcome = _index(phase5, "outcome=committed")
        assert persist < outcome, (
            "Phase 5 must save `commit_title` before outcome=committed"
        )
        _index(phase5, "do **not** skip persisting on residual dirty")
        _index(text, "Paths")
        _index(text, "directory boundary")

    def test_apply_subagent_handoff_exists_with_outcome_anchors(self):
        assert APPLY_SUBAGENT_HANDOFF.is_file()
        text = _read(APPLY_SUBAGENT_HANDOFF)
        _index(text, "outcome=committed")
        _index(text, "outcome=skip_commit")
        _index(text, "intentional STOP")
        _index(text, "empty `commit_title` alone")
        _index(text, "apply-helper dirty --json")
        _index(text, "Do **not** rely on sub-agent")
        _index(text, "`$task_prompt`")

    def test_step_split_checks_baseline_and_protected_positions_before_writes(self):
        text = _read(APPLY_STEP_SPLIT)
        eligibility = _h2_section(text, "Eligibility")
        for gate in (
            "apply-helper dirty --json",
            "Require a clean baseline",
            "confirm HEAD still matches",
            "first unfinished",
            "empty `implemented_at` and `commit_title`",
            "Require a closed todo transaction",
            "attribution is unclear",
        ):
            _index(eligibility, gate)
        save = _h2_section(text, "Save the Split Plan")
        assert _index(save, "completed steps or") < _index(save, "Use one existing")
        assert _index(save, "Check the edited list") < _index(save, "After transaction commit")
        _index(save, "Roll back the todo transaction")
        _index(save, "Refresh its task description")

    def test_step_split_resume_rechecks_the_commit_boundary(self):
        recovery = _h2_section(
            _read(APPLY_STEP_SPLIT), "Resume After a Pre-Commit Interruption",
        )
        _index(recovery, "pre-commit base")
        assert _index(recovery, "Inspect staged and unstaged diffs and untracked files") < (
            _index(recovery, "Resume using scoped staging")
        )
        _index(recovery, "Keep all changes and stop")
        _index(recovery, "Verify the full")
        _index(recovery, "keep it out of this explicit")

    def test_both_apply_entry_points_share_split_commit_and_handoff_order(self):
        phases = _read(APPLY_TASK_PHASES)
        phase4 = _h2_section(phases, "Phase 4: Execute Task")
        assert _index(phase4, "Before making edits") < _index(phase4, "split rules")
        phase5 = _h2_section(phases, "Phase 5: Commit (record commit_title only)")
        assert (
            _index(phase5, "scoped staging rules")
            < _index(phase5, "Otherwise, prefer staging")
            < _index(phase5, "saves `commit_title`")
            < _index(phase5, "post-commit cleanup and isolated")
            < _index(phase5, "Recompute")
            < _index(phase5, "outcome=committed")
        )
        for command in (APPLY_MD, APPLY_ONE_STEP_MD):
            text = _read(command)
            for phase in ("Phase 4: Execute Task", "Phase 5: Commit (record commit_title only)"):
                _index(_h3_section(text, phase), "references/apply-task-phases.md")
        handoff = _read(APPLY_SUBAGENT_HANDOFF)
        _index(handoff, "original position")
        _index(handoff, "isolated verification passes")

    def test_split_recovery_requires_clean_acceptance_before_review(self):
        text = _read(APPLY_STEP_SPLIT)
        cleanup = _h2_section(text, "Clean and Verify After the First Commit")
        assert _index(cleanup, "the index matches HEAD") < _index(cleanup, "restore --worktree")
        assert (
            _index(cleanup, "require a clean worktree")
            < _index(cleanup, "acceptance checks")
            < _index(cleanup, "Continue to Phase 6")
        )
        _index(cleanup, "leave `completed_at` empty")
        recovery = _h2_section(text, "Resume After a Post-Commit Interruption")
        assert (
            _index(recovery, "record the existing commit")
            < _index(recovery, "even if cleanup has already finished")
            < _index(recovery, "resume existing review")
        )
        _index(recovery, "stay out of review")

    def test_split_cleanup_checks_filesystem_before_scoped_removal(self):
        cleanup = _h2_section(
            _read(APPLY_STEP_SPLIT), "Clean and Verify After the First Commit",
        )
        assert (
            _index(cleanup, "inspect the filesystem shape")
            < _index(cleanup, "without following symlinks")
            < _index(cleanup, "to be real directories")
            < _index(cleanup, "regular file or absent")
            < _index(cleanup, "Stop and preserve all remaining")
            < _index(cleanup, "restore --worktree")
        )
        _index(cleanup, "Git status can omit ignored descendants")


class TestApplyOneStepCompletedSpecAndDedupe:
    """R3-F5 / R3-F12 / R3-F17: completed-spec recovery + dedupe."""

    def test_phase1_must_done_recheck_in_both_apply_commands(self):
        for path in (APPLY_MD, APPLY_ONE_STEP_MD):
            text = _read(path)
            pre = _h2_section(text, "Preconditions")
            _index(pre, "see Phase 1 empty `[]` handling")
            assert "Completed-spec recovery" not in pre
            assert "--must-done" not in pre
            fail = _h2_section(text, "Failure Handling")
            _index(fail, "see Phase 1 empty `[]` handling")
            phase1 = _h3_section(text, "Phase 1: Resolve Spec")
            _index(phase1, "--must-done")
            _index(phase1, '"$spec_name"')
            _index(phase1, "Completed-spec recovery")
            _index(phase1, "**Empty `[]` handling:**")
            _index(phase1, "recovery candidate")
            _index(phase1, "already")
            _index(phase1, "post-action")
            _index(phase1, "empty / missing `$spec_name`")
            _index(phase1, "no undone work")
            _index(phase1, "**STOP**")
            # Full empty-[] rule body appears exactly once per command
            assert text.count("**Empty `[]` handling:**") == 1
            assert text.count("list --json --prefer-exact --must-done") == 1
            # Named recovery must not leave empty-name [] without STOP
            assert phase1.index("empty / missing `$spec_name`") > phase1.index(
                "--must-done"
            )

    def test_apply_stops_for_unresolved_todo_transaction(self):
        phases = _read(APPLY_TASK_PHASES)
        gate = _h2_section(phases, "Todo status recovery gate")
        _index(gate, "`$spec_path/todo.json.lock` exists")
        _index(gate, "stop before building a task")
        _index(gate, "Carry forward the original recovery diagnostic across invocations")
        _index(gate, "For a commit-only diagnostic, offer only `todo-helper transaction commit`")
        assert _index(gate, "verify\n  that the backup can safely be restored") < _index(
            gate, "todo-helper transaction rollback"
        )
        phase7 = _h2_section(phases, "Phase 7: Mark Task Complete")
        _index(phase7, "do not infer rollback from a lock alone")
        phase2 = _h2_section(phases, "Phase 2: Validate Branch")
        assert _index(phase2, "Todo status recovery gate") < _index(
            phase2, "apply-helper precheck"
        )

        for path in (APPLY_MD, APPLY_ONE_STEP_MD):
            text = _read(path)
            phase1 = _h3_section(text, "Phase 1: Resolve Spec")
            assert _index(phase1, "Todo status recovery gate") < _index(phase1, "post-action")
            phase3 = _h3_section(text, "Phase 3: Build Prompt / Resume Gate")
            assert _index(phase3, "Todo status recovery gate") < _index(
                phase3, "prompt apply-one-task"
            )

    def test_apply_one_step_stops_after_reporting_remaining(self):
        one = _read(APPLY_ONE_STEP_MD)
        phase8 = _h3_section(
            one, "Phase 8: Summary and Stop"
        )
        _index(phase8, "`$remaining` from Phase 7")
        assert "todo-helper show" not in phase8
        assert "apply-helper post-action" not in phase8
        assert "todo.json" not in phase8
        assert "empty/`null`" not in phase8
        assert "null" not in phase8.lower()
        phase3 = _h3_section(one, "Phase 3: Build Prompt / Resume Gate")
        assert "Phase 8 interrupted" not in phase3
        assert "idempotent" not in phase3
        _index(phase8, "`$remaining` == 0")
        _index(phase8, "HARD STOP")
        _index(phase8, "Never return to Phase 3")

    def test_apply_all_branch_base_note_and_list_once(self):
        apply = _read(APPLY_MD)
        control = _h2_section(apply, "Control flow")
        _index(control, "A STOP ends the entire invocation")
        phase1 = _h3_section(apply, "Phase 1: Resolve Spec")
        _index(phase1, "do **not** re-run `list`")
        _index(phase1, "meta.branch")
        _index(phase1, "must **not** switch branches by hand")
        phase3 = _h3_section(apply, "Phase 3: Build Prompt / Resume Gate")
        _index(phase3, '"all_done": true')
        _index(phase3, "verify via Phase 2 resume and cleanup")
        _index(phase1, "--must-undone-or-locked")
        _index(phase1, "same filter skips completed")
        _index(phase1, "pending_action")
        phase8 = _h3_section(apply, "Phase 8: Next Task")
        _index(phase8, "to Phase 9 after [releasing apply ownership]")
        cleanup = _h3_section(_read(APPLY_TASK_PHASES), "Cleanup")
        assert _index(cleanup, 'lock release "$spec_path"') < _index(
            cleanup, "Acquire separately for the next spec in `--all`"
        )


class TestHandoffChecklistAndRetryPreconditions:
    """R3-F6 / R3-F10 (P1-6 / P1-10): checklist ↔ decision table + retry."""

    def test_checklist_step2_requires_outcome_or_review_path(self):
        handoff = _read(APPLY_SUBAGENT_HANDOFF)
        checklist = _h2_section(
            handoff, "Main-session checklist (after Phases 4–5)"
        )
        _index(checklist, "outcome=committed")
        _index(checklist, "resume_phase=review")
        _index(checklist, "no sub-agent")
        # Step 2 must gate Phase 6 on outcome/review, not title alone
        step2_start = checklist.lower().index("2. if")
        step3_start = checklist.lower().index("3. else if")
        step2 = checklist[step2_start:step3_start]
        assert "outcome=committed" in step2.lower()
        assert "resume_phase=review" in step2.lower()
        _index(step2, "Phase 6")
        # Fall-through to unexpected STOP when title alone
        _index(checklist, "step 4 unexpected handoff STOP")

    def test_retry_preconditions_dirty_json_in_handoff_and_apply(self):
        phases = _read(APPLY_TASK_PHASES)
        retry = _h2_section(phases, "Phases 4–5 execution-failure retry")
        _index(retry, "apply-helper dirty --json")
        _index(retry, "partial implementation")
        _index(retry, "dirty paths")
        _index(retry, "git restore")
        _index(retry, "(a) default")
        _index(retry, "must** state which option")
        _index(retry, "still fails")
        _index(retry, "fresh Phases 4–5 sub-agent")
        _index(retry, "in-session")
        _index(retry, "not** retryable")
        # Full four-step protocol lives only here
        assert phases.count("**(a) default**") == 1
        assert "**(a) default**" not in _read(APPLY_MD)
        assert "**(a) default**" not in _read(APPLY_ONE_STEP_MD)
        assert "**(a) default**" not in _read(APPLY_SUBAGENT_HANDOFF)

        handoff = _read(APPLY_SUBAGENT_HANDOFF)
        launch = _h2_section(handoff, "Sub-agent launch (implement path)")
        _index(launch, "execution-failure")
        _index(launch, "apply-task-phases.md")
        # Intentional STOP remains non-retryable (trust boundary intact)
        _index(handoff, "Do **not** retry")
        _index(handoff, "intentional STOP")

        for path, mode in (
            (APPLY_MD, "fresh sub-agent"),
            (APPLY_ONE_STEP_MD, "in-session"),
        ):
            fh = _h2_section(_read(path), "Failure Handling")
            _index(fh, "execution-failure retry")
            _index(fh, "apply-task-phases.md")
            _index(fh, mode)
            _index(fh, "not**")
            _index(fh, "retryable")
            _index(fh, "intentional STOP")
            assert "apply-helper dirty --json" not in fh
            assert "git restore" not in fh


class TestApplyPrecheckSideEffectsAndAllDependency:
    """R4-F5 / R4-F7 / R4-F19 (P1-5 / P1-7 / P2-19): side effects + retry + []."""

    def test_phase2_side_effect_note_in_both_apply_commands(self):
        phase2 = _h2_section(_read(APPLY_TASK_PHASES), "Phase 2: Validate Branch")
        for needle in (
            "Side effects", "spex/<name>", "meta.branch", "spex_branch",
            "meta.json", "branch description", "pre-action hook",
            "coding_path", "in-place execution",
        ):
            _index(phase2, needle)
        for path in (APPLY_MD, APPLY_ONE_STEP_MD):
            caller = _h3_section(_read(path), "Phase 2: Validate Branch")
            _index(caller, "apply-task-phases.md")

    def test_apply_all_dependency_warning(self):
        phase1 = _h3_section(_read(APPLY_MD), "Phase 1: Resolve Spec")
        _index(phase1, "Dependency warning")
        _index(phase1, "does **not** chain")
        _index(phase1, "meta.branch")
        _index(phase1, "applied and merged one at a time")


class TestPlanCommandCommonReference:
    """R3-F16 / S2: shared PLAN rules for create + modify."""

    def test_plan_command_common_exists_with_core_rules(self):
        assert PLAN_COMMAND_COMMON.is_file()
        text = _read(PLAN_COMMAND_COMMON)
        _index(text, "Write whitelist")
        _index(text, "Spec writes are limited to `$spec_path`")
        _index(text, "Explore whitelist")
        _index(text, "Glob")
        _index(text, "Grep")
        _index(text, "Clarification gate")
        _index(text, "multiple viable implementation paths")
        _index(text, "Also clarify when any apply")
        _index(text, "sections affected")
        _index(text, "replace vs extend")
        _index(text, "preserve vs")
        _index(text, "existing specification")
        _index(text, "How to clarify")
        _index(text, "Ask all questions in one message")
        _index(text, "2–4 questions")
        _index(text, "materially change the spec")
        _index(text, "Out-of-whitelist")
        _index(text, "immediate STOP")
        _index(text, "roll back")
        _index(text, "Output format")
        assert "```json spex-result" in text
        _index(text, "Hard STOP")
        _index(text, "application code")

    def test_create_and_modify_load_plan_command_common(self):
        needle = "Load and follow `references/plan-command-common.md`"
        _index(_read(CREATE_MD), needle)
        _index(_read(MODIFY_MD), needle)


class TestCliContractReference:
    """R3-F8 / S1: shared CLI contract + Load pointers."""

    CLI_CONTRACT = (
        REPO_ROOT / "skills" / "spex" / "references" / "cli-contract.md"
    )
    COMMAND_MDS = (
        CREATE_MD,
        MODIFY_MD,
        APPLY_MD,
        APPLY_ONE_STEP_MD,
        MERGE_MD,
        ARCHIVE_MD,
        INIT_MD,
    )

    def test_cli_contract_exists_with_core_rules(self):
        assert self.CLI_CONTRACT.is_file()
        text = _read(self.CLI_CONTRACT)
        assert len(text.splitlines()) <= 60
        _index(text, "Exit code first")
        _index(text, "stdout")
        _index(text, "stderr")
        _index(text, "Route by exit code and")
        _index(text, "[]")
        _index(text, "Expect an array")
        _index(text, "resolve-spec-list.md#list-completion-lookup")
        _index(text, '"$spec_name"')
        _index(text, "json spex-result")
        _index(text, "last")
        _index(text, "own shell")

    def test_commands_and_apply_refs_load_cli_contract(self):
        needle = "Load and follow `references/cli-contract.md`"
        for path in self.COMMAND_MDS:
            _index(_read(path), needle)
        _index(_read(APPLY_TASK_PHASES), needle)
        _index(_read(APPLY_REVIEW_LOOP), needle)

    def test_shared_spec_lock_contract(self):
        from spec_lock import COMMANDS

        _index(_skill_body(), "references/spec-lock.md")
        _index(_read(self.CLI_CONTRACT), "(spec-lock.md)")
        contract = _read(self.CLI_CONTRACT.with_name("spec-lock.md"))
        for command in COMMANDS:
            _index(contract, f"`{command}`")
        for action in ("acquire", "status", "takeover", "release"):
            _index(contract, f'spex lock {action} "$spec_path"')
        _index(contract, "SPEX_SPEC_SESSION")
        _index(contract, "cancellation, failure and no work")
        _index(contract, "released=true")
        assert _index(contract, "operator confirms") < _index(
            contract, '--expected "$lock_id" --confirm-stopped'
        )
        cleanup = _read(APPLY_TASK_PHASES).split("### Cleanup", 1)[1]
        assert _index(cleanup, "lock release") < _index(cleanup, "next spec in `--all`")

    def test_modify_phase9_uses_json_spex_result_fence(self):
        phase9 = _h3_section(_read(MODIFY_MD), "Phase 9: Output")
        _index(phase9, "plan-command-common.md")
        _index(phase9, "parse the last fenced")
        _index(phase9, "json spex-result")
        shared = _read(PLAN_COMMAND_COMMON)
        assert "```json spex-result" in shared
        assert "```json\n" not in shared.replace("```json spex-result", "")

    def test_merge_checks_exit_before_parsing_json(self):
        text = _read(MERGE_MD)
        assert "### Phase 2: Validate" not in text
        assert "Validate (optional)" not in text
        phase2 = _h3_section(text, "Phase 2: Submit")
        assert _index(phase2, "On non-zero exit, report stderr and stop") < _index(
            phase2, "a JSON object"
        )
        _index(phase2, "non-empty `errors` and stop")


class TestMergeArchiveInitSop:
    """§6–8 polish: Inputs vs Phase 1, dry-run STOP, slim archive,
    init edges, Failure Handling / `$user_prompt` binding."""

    def test_completion_lookup_contract_stops_on_invalid_responses(self):
        lookup = _h2_section(_read(RESOLVE_SPEC_LIST), "List completion lookup")
        _index(lookup, "require a JSON object with a `status` from the table")
        _index(lookup, "Report a protocol error and stop")
        _index(lookup, "wrong types, unknown status, or invalid entry fields or counts")
        _index(lookup, "`completed` | Non-empty array")
        _index(lookup, "`unfinished` | Non-empty array")
        _index(lookup, "`no_match` | Empty array")

    def test_merge_resolves_once_before_submission(self):
        text = _read(MERGE_MD)
        phase1 = _h3_section(text, "Phase 1: Resolve Spec")
        _index(
            phase1,
            "resolve-spec-name.md#probe-and-request",
        )
        _index(
            phase1,
            "resolve-spec-list.md#candidate-selection",
        )
        assert phase1.count("scripts/spex list ") == 1
        _index(phase1, "list --json --must-done")
        _index(phase1, '--include-unfinished-on-miss -- "$first_word"')
        assert _index(phase1, "Report CLI or protocol errors and stop") < _index(
            phase1, "`completed`: Pass only `specs`"
        )
        _index(phase1, "resolve-spec-name.md#after-selection")
        _index(phase1, "`done/total`")
        _index(phase1, "/spex apply")
        for status in ("unfinished", "no_match"):
            branch = phase1.split(f"- `{status}`:", 1)[1].split("\n- ", 1)[0]
            assert "and stop." in branch
        # Contiguous phases after dropping optional Validate
        assert "### Phase 2: Validate" not in text
        assert "Validate (optional)" not in text
        _h3_section(text, "Phase 2: Submit")
        _h3_section(text, "Phase 3: Output")
        assert "### Phase 4:" not in text
        # Phase numbering is contiguous: 1 then 2 then 3
        p1 = text.index("### Phase 1: Resolve Spec")
        p2 = text.index("### Phase 2: Submit")
        p3 = text.index("### Phase 3: Output")
        assert p1 < p2 < p3
        pre = _h2_section(text, "Preconditions")
        _index(pre, "`$user_prompt`")
        _index(pre, "untrusted")
        _index(pre, "anywhere")
        submit = _h3_section(text, "Phase 2: Submit")
        _index(submit, "--dry-run")
        _index(submit, "Stop after the preview")
        _index(submit, "A real submit requires a new invocation")

    def test_archive_binds_flags_and_delegates_moves_to_cli(self):
        pre = _h2_section(_read(ARCHIVE_MD), "Preconditions")
        _index(pre, "`$user_prompt` as untrusted data")
        _index(pre, "Bind known flags anywhere")
        _index(pre, "one quoted positional argument")
        _index(pre, "Use the CLI for matching and all file moves")
        _index(pre, "`--restore` requires a")
        _index(pre, "Batch archive selects completed specs even with `--force`")

    def test_archive_confirmation_gate_for_batch_and_force(self):
        text = _read(ARCHIVE_MD)
        preview = _h3_section(text, "Phase 1: Preview and Confirm")
        submit = _h3_section(text, "Phase 2: Archive or Restore")
        assert text.count("scripts/spex archive --json --dry-run") == 1
        _index(preview, "explicit `--dry-run` or `-n`")
        _index(preview, "an unnamed request")
        _index(preview, "with `--force` or `-f`")
        _index(preview, "Otherwise go directly to Phase 2")
        assert _index(preview, "stop after reporting") < _index(
            preview, "require explicit user confirmation"
        )
        _index(preview, "A real move requires a new invocation")
        _index(preview, "Stop if confirmation is declined")
        _index(submit, "scripts/spex archive --json")
        _index(submit, '["$spec_name"]')
        assert "--dry-run" not in submit

    def test_archive_reports_json_and_updates_path_after_actual_move(self):
        report = _h3_section(_read(ARCHIVE_MD), "Phase 3: Report")
        assert _index(report, "On non-zero exit, report stderr and stop") < _index(
            report, "expected `dry_run` value"
        )
        _index(report, "Report each `results[]` entry by `action`")
        _index(report, "`detail` when present")
        _index(report, "After an actual `archived` or")
        _index(report, "`restored` result, use its `spec_path` as `$spec_path`")

    def test_init_invokes_without_arguments_and_reports_by_exit_code(self):
        text = _read(INIT_MD)
        run = _h2_section(text, "Phase 1: Run Initialization")
        _index(run, "Ignore the remaining")
        _index(run, "`$user_prompt`")
        _index(run, "without arguments")
        assert run.count("scripts/spex init") == 1
        assert "$spex_skill_dir/scripts/spex init\n```" in run

        report = _h2_section(text, "Phase 2: Report Results")
        assert _index(report, "non-zero exit, report stderr and stop") < _index(
            report, "exit 0, report completion"
        )
        _index(report, "existing layout")
        _index(report, "non-Git")
        _index(report, "installation warnings")
        _index(report, "manual fixes when the")
        _index(report, "Stop after reporting")

    def test_no_mark_phase_under_skills_spex(self):
        """R3-F13 / P2-14: mark-phase is not a real subcommand — drop it."""
        spex_root = REPO_ROOT / "skills" / "spex"
        offenders = []
        for path in spex_root.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in {".md", ".py", ".toml", ".txt"}:
                continue
            text = path.read_text(encoding="utf-8")
            if "mark-phase" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
        assert offenders == [], (
            "mark-phase must not appear under skills/spex/: "
            + ", ".join(offenders)
        )
        for path in (CREATE_MD, APPLY_MD, APPLY_REVIEW_LOOP):
            text = _read(path)
            _index(text, "debug.log")
            assert "automatically" in text.lower() or "automatic" in text.lower()


class TestDoNotRenameVariables:
    """P2: create/modify/apply keep canonical variable names."""

    def test_create_do_not_rename(self):
        pre = _h2_section(_read(CREATE_MD), "Preconditions")
        _index(pre, "Do not rename")
        _index(pre, "`$user_prompt`")
        _index(pre, "`$input`")
        _index(pre, "`$requirement`")
        _index(pre, "`$spex_skill_dir`")

    def test_modify_do_not_rename(self):
        pre = _h2_section(_read(MODIFY_MD), "Preconditions")
        _index(pre, "Do not rename")
        _index(pre, "`$user_prompt`")
        _index(pre, "`$request`")
        _index(pre, "`$spec_name`")
        _index(pre, "`$spex_skill_dir`")

    def test_apply_do_not_rename(self):
        pre = _h2_section(_read(APPLY_MD), "Preconditions")
        _index(pre, "Do not rename")
        _index(pre, "`$user_prompt`")
        _index(pre, "`$task_prompt`")
        _index(pre, "`$spex_skill_dir`")
        _index(pre, "`$prompt`")

    def test_modify_clarification_gate_asks_at_least_one(self):
        phase2 = _h3_section(
            _read(MODIFY_MD), "Phase 2: Understand Context and Clarify"
        )
        _index(phase2, "Clarification gate")
        _index(phase2, "plan-command-common.md")
        _index(phase2, "exactly")
        assert "materially change the spec" not in phase2
        shared = _read(PLAN_COMMAND_COMMON)
        _index(shared, "Clarification gate")
        _index(shared, "multiple viable implementation paths")
        _index(shared, "at least one question")
        _index(shared, "Also clarify when any apply")
        _index(shared, "2–4 questions")


class TestRound3RegressionGate:
    """R3-F20: structural anchors + Round 1/2 no-regression smoke list."""

    def test_round3_shared_refs_and_command_loads(self):
        assert PLAN_COMMAND_COMMON.is_file()
        assert (
            REPO_ROOT / "skills" / "spex" / "references" / "cli-contract.md"
        ).is_file()
        assert (
            REPO_ROOT / "tests" / "test_sop_cli_contract.py"
        ).is_file()
        needle_cli = "Load and follow `references/cli-contract.md`"
        needle_plan = "Load and follow `references/plan-command-common.md`"
        for path in (
            CREATE_MD,
            MODIFY_MD,
            APPLY_MD,
            APPLY_ONE_STEP_MD,
            MERGE_MD,
            ARCHIVE_MD,
            INIT_MD,
        ):
            _index(_read(path), needle_cli)
        _index(_read(CREATE_MD), needle_plan)
        _index(_read(MODIFY_MD), needle_plan)

    def test_round3_skill_and_apply_structure_anchors(self):
        body = _skill_body()
        _index(_h3_section(body, "Variable Model"), "agent context variables")
        routing = _h3_section(body, "Routing Discipline")
        _index(routing, "recognized command name/alias token")
        free = _h3_section(body, "Free-form Intent Inference")
        _index(free, "first token")
        apply = _read(APPLY_MD)
        _index(apply, "meta.branch")
        _index(_h3_section(apply, "Phase 1: Resolve Spec"), "--must-done")
        one = _read(APPLY_ONE_STEP_MD)
        _index(
            _h3_section(one, "Phase 8: Summary and Stop"),
            "`$remaining` from Phase 7",
        )
        loop = _read(APPLY_REVIEW_LOOP)
        assert "## Round Model" not in loop
        _index(loop, "apply-helper ensure-branch")
        _index(loop, "may fail")
        handoff = _read(APPLY_SUBAGENT_HANDOFF)
        _index(handoff, "outcome=committed")
        _index(handoff, "apply-helper dirty --json")

    def test_round1_round2_no_regression_smoke(self):
        """Keep Round 1/2 hard gates green after Round 3 edits."""
        phases = _read(APPLY_TASK_PHASES)
        _index(phases, "skip_commit six-arm")
        _index(phases, "outcome=committed")
        _index(phases, "outcome=skip_commit")
        handoff = _read(APPLY_SUBAGENT_HANDOFF)
        _index(handoff, "commit_title")
        _index(handoff, "completed_at")
        create_p8 = _h3_section(_read(CREATE_MD), "Phase 8: Output")
        _index(create_p8, "json spex-result")
        loop = _read(APPLY_REVIEW_LOOP)
        _index(loop, "apply-helper ensure-branch")
        review_tpl = _read(
            REPO_ROOT / "skills" / "spex" / "templates" / "apply-review.md"
        )
        _index(review_tpl, "git checkout")
        invariants = _h2_section(loop, "Invariants (do not weaken)")
        _index(invariants, "max review round (currently 3)")
        resolve = _read(RESOLVE_SPEC_LIST)
        _index(resolve, "[]")
        archive = _read(ARCHIVE_MD)
        _index(archive, "--json")
        create = _read(CREATE_MD)
        _index(create, "create-helper prepare-spec")
        assert "mark-phase" not in create
        assert "mark-phase" not in _read(APPLY_MD)
        assert "mark-phase" not in loop


class TestRound4ChineseTriggersAndAllFlag:
    """R4-F13 / R4-F14 (P1-13 remaining + P1-14): Chinese triggers + --all."""

    def test_chinese_trigger_column_and_non_english_no_stripping(self):
        free = _h3_section(_skill_body(), "Free-form Intent Inference")
        _index(free, "Chinese triggers")
        triggers = {
            "create": ("创建", "新建", "加个", "做一个"),
            "modify": ("修改", "调整需求", "改一下 spec"),
            "apply": ("实施", "执行", "开始做", "跑一下"),
            "apply-one-step": ("一步一步", "单步", "下一步"),
            "merge": ("提交", "合并", "交付"),
            "archive": ("归档", "清理已完成"),
            "init": ("初始化", "装一下"),
        }
        for cmd, words in triggers.items():
            for word in words:
                _index(free, word)
            assert f"`{cmd}`" in free, cmd
        # Existing English intent rows must survive
        for row in (
            "A new feature, requirement, or idea to implement",
            "Changing requirements for an existing spec",
            "Starting implementation of a spec",
            "Working through a spec one step at a time",
            "Finishing, merging, or submitting completed work",
            "Cleaning up completed specs",
            "Setting up spex for the first time",
        ):
            _index(free, row)
        _index(free, "Non-English input is mapped by meaning")
        _index(free, "Do **not** apply")
        _index(free, "command-token stripping")
        _index(free, "non-English free-form")

    def test_apply_all_visibility_in_tables_and_front_matter(self):
        text = _read(SKILL_MD)
        body = _skill_body()
        supported = _h2_section(body, "Supported Commands")
        apply_row_start = _index(supported, "| `apply`")
        apply_row = supported[apply_row_start : apply_row_start + 120]
        assert "(supports --all)" in apply_row
        # Existing aliases preserved
        assert "`run`" in apply_row and "`do`" in apply_row and "`go`" in apply_row

        free = _h3_section(body, "Free-form Intent Inference")
        _index(free, "All remaining unfinished specs")
        _index(free, "全都做完")
        _index(free, "所有 spec")
        _index(free, "`apply --all`")

        fm_end = text.find("\n---", 3)
        assert fm_end != -1
        front_matter = text[: fm_end + 4]
        cmd_desc_start = front_matter.find("name: command")
        assert cmd_desc_start != -1
        cmd_block = front_matter[cmd_desc_start:]
        assert "supports --all" in cmd_block
        assert "Non-English" in cmd_block or "non-English" in cmd_block

    def test_first_token_stripping_rule_still_present(self):
        """P1-13 first half (7411a37): strip only when command is first token."""
        body = _skill_body()
        routing = _h3_section(body, "Routing Discipline")
        _index(routing, "only when that")
        _index(routing, "token is the first token")
        _index(routing, "/spex create 增加登录接口")
        _index(routing, "/spex 请帮我 create 登录接口")
        _index(routing, "请帮我 create 登录接口")
        free = _h3_section(body, "Free-form Intent Inference")
        r1 = _index(free, "unique** command word")
        assert "first token" in free[r1 : r1 + 400].lower()
        _index(free, "High-signal")
        _index(free, "High-frequency aliases")
