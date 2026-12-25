# Global Baseline Details

Activity-scoped detail moved out of the always-loaded global `assets/AGENTS.md`. Each section binds exactly as if its text were inline there; the template names the trigger that requires reading it.

## Lossless instruction compression gate

Applies only to instruction files an LLM host loads (`AGENTS.md`, `CLAUDE.md`, rule, skill, or agent-definition files). Compression or structural reformatting of one is behavior-sensitive and must pass every gate before handoff:

1. Save a verified byte-exact pre-change backup in a directory outside active instruction-discovery paths; never overwrite an existing backup.
2. Compare the backup and result for complete semantic preservation: scope, actors, obligations, modal strength, exceptions, ordering, approval and stop conditions, thresholds, examples, and cross-file relationships must remain unambiguous.
3. Preserve headings, list hierarchy, fenced and inline code, commands, paths, URLs, identifiers, versions, numbers, environment variables, and other behavior-bearing literals exactly unless the task explicitly changes them.
4. Run the project's affected Markdown, instruction-contract, and calibration gates where it has them. Broad instruction-set changes also require an independent agent followability review against the pre-change backup.
5. Reject the compression and restore the pre-change file when any instruction is lost, weakened, broadened, made ambiguous, harder to navigate, or less reliably followed. An unresolved comparison difference blocks completion.

## Review cycle routing

**Outside Code Remediate only.** A request to repeat review and fix until a reviewer reports no findings or no security findings, or to resolve all findings; a second independent review round about to be dispatched for the same change; or a skill workflow repeating its review then fix cycle counts as an explicitly invoked loop from that moment: before the next reviewer dispatch, start ledger; follow packaged `shared/adversarial-loop.md` (helper output, stop/plateau rules, round budget).

- Code Remediate remains single-pass: collect findings, resolve selected work, obtain the bounded independent implementation challenge, verify, and report without convergence scoring. One plan or implementation challenge does not start a multi-round review → fix loop. When the user explicitly requests such a loop, follow packaged `shared/adversarial-loop.md`; read it before dispatch. Its scope, evidence ledger, weighted nonnegative integer score from baseline `W_0`, independent final snapshot, score weights (`20/10/6/4/2/1`), trend, stop and remediation rules are mandatory. With the review oracle fixed before baseline and a mandatory revert at generation 2, report OLD/INDUCED/MISSED shares every round and stop patching for the user's structural decision if the last fix caused a regression or two consecutive rounds show `whack-a-mole`. A weighted ratio `0 < r_n <= 0.5` is converging, `0.5 < r_n < 1` is `slow` (apply the triggered share's tactic before fixing), and a second consecutive `slow` stops like a plateau. Never fork the implementing conversation for review or treat a loop's local fix as closed before later independent verification.

<!-- policy-sibling: assets/AGENTS.md (loop decisions) -->

## Reasoning-progress escalation

The append operation admits at most three auxiliary cycles since the latest material primary progress; it rejects a fourth auxiliary append while still allowing a primary cycle. Validation of retained ledgers and historical archives does not apply that cap retroactively.

Continues the template's reasoning-progress bullets; the trigger bullet that names `escalation_ledger.py` stays in the template.

- Keep user's primary goal and acceptance fixed. Auxiliary setup, review dispatch, report repair, and validators must serve a named unmet primary acceptance criterion or an explicit user request; omit unrelated work. A requested review/report is itself primary work.
- Known authorized fix → implement fix + regression before another review-preparation cycle. Agent-owned reviewer/receipt failure → diagnose once, attempt one bounded repair; failed repair stops that route, not safe primary work. Never rotate reviewer names, rebuild reports repeatedly, or ask user to debug agent setup. Another supported route needs cause-avoiding evidence and permitted retry. Required coverage still gates clean completion; missing permission, prerequisite, or protected-state decision may require user.
- Schema-3 ledger retains `primary_goal`; cycle declares `work_kind=primary|auxiliary`. Auxiliary cycle names unmet criterion in `required_for` and sets `material_progress=false`. Auxiliary validator success or new metadata never resets primary stall/recurrence counts; closure remains user's acceptance, not artifact readiness.
- Work cycle records objective, operation/hypothesis, observed output, next decision.
- Material progress = new falsifiable evidence, decision-changing scope/root-cause narrowing, acceptance-check status change, or user-directed decision; repeated equivalent actions, rewording, elapsed time, token count, confidence claims don't qualify.
- Closure condition = unchanged result ending workstream: passing acceptance check, resolved decision, or user-approved scope.
- Ledger records objective; closure condition; operations/hypotheses; outputs/evidence; why each attempt lacked progress/closure; current model/effort when observable; state changes; recurrence count.

1. Pause, request exactly one permitted higher-capability advisory pass: first supported reasoning-effort increase, else next valid model tier.
2. Advisor route valid only when observed sandbox `read-only`; diagnoses, proposes one bounded recovery action + stop condition, makes no state changes or acceptance claim.
3. Read-only advisory route unavailable/unverified → ask human for missing advisory-route decision; never claim enforced isolation. Keep that route stopped while continuing unrelated authorized work or already-permitted source-inspection alternative with its limitations disclosed.
4. Parent may run that one action.
5. Action makes no evidence-backed material primary progress and closure condition remains unmet → stop that workstream and ask human with ledger, advisory evidence, current hypotheses, rejected alternatives, one recommended next step with alternatives, and evidence or decision needed to resume. Explain which unaffected work can continue.
6. Evidence-backed material primary progress permits useful unfinished recovery to continue and resets unsuccessful-attempt sequence; auxiliary success never does. Never reset/weaken separate repeated-obstacle policy; any model change requires a separate evidenced escalation.

## Runtime effort policy

- Preserve the user's explicit model choice. Role cards and skills do not pin models; select a concrete model only when dispatching a subagent, subject to the user's instructions and available runtime controls.

- A material unresolved plan or implementation decision calls for one bounded higher-capability advisory pass when a permitted route exists. This is distinct from the stalled-workstream escalation procedure: preserve its ledger and observed-sandbox requirements when that trigger applies. Advice is evidence for the parent, never execution or acceptance authority; requested read-only behavior alone does not prove enforced isolation.

- Role-card `model_reasoning_effort` frontmatter is authoritative for registered roles. Starting effort for task work follows this mapping:

  | Starting effort | Work |
  | -- | -- |
  | `medium` | Parent execution, implementation, verification, performance, linting/static analysis, and external evidence including visual/browser inspection |
  | `high` | Data/research method, adversarial challenge, documentation, delegation and coordination, CI/CD, OSS triage, curation, and explicitly selected architecture/security advice |

- Bounded native task work follows `shared/specialist-orchestration.md` §"Delegation Lead And Model Routing". Preserve skill-specific ownership, required specialist evidence, and parent final acceptance.

- Select `security-auditor` and `solution-architect` only after explicit user request or agent selection; both remain read-only advisory passes at the effort mapped above.

## Markdown authoring

Structure Markdown for scanning and correct execution, not from line length alone. When one paragraph combines multiple actions, conditions, actors, statuses, exceptions, or decision branches, use the smallest fitting structure:

- Parallel obligations or independently checkable facts → bullets.
- Ordered actions, recovery paths, or state transitions → numbered lists.
- Ordered sub-steps nested under a numbered item → letters, written as bullets with a letter label (`- a. …`, `- b. …`), so references read `2b`, never `2.2`; CommonMark has no lettered list type.
- Compact closed mappings or comparisons with repeated fields → tables; keep long causal explanations out of table cells.
- Genuine notes, warnings, interpretation limits, or safety boundaries → blockquotes.
- Optional depth that would interrupt the main path → an existing or justified `<details>` block.
- Keep causal reasoning and cohesive rationale as prose.
- Do not convert paragraphs wholesale, add headings for every rule, or duplicate an existing navigation system.
- Keep headings concise and move detailed contracts below them.
- When reformatting behavior-sensitive agent, skill, setup, approval, or recovery instructions, preserve modal language, exact literals, ordering, and stop conditions; run the affected contract and calibration gates because formatting can change instruction salience even when the words remain similar.

## Multi-OS Executables

Applies when the project supports more than one OS — declared by a CI OS matrix, packaging classifiers, or project docs; a single-OS project may skip it. There, scripts, hooks, `bin/` entry points, and CI steps run on every supported OS (typically Linux, macOS, and native Windows), and a POSIX-only assumption is a defect to fix at the source, never a reason to skip a supported platform.

- `pathlib`; `Path(p).is_absolute()` not a leading-slash check; `PurePath(p).as_posix()` before hashing, serializing, or comparing a path — native separators change the digest.
- POSIX-absolute literals are not portable fixtures: `/host/x` resolves to `D:\host\x` on Windows.
- Serialized telemetry or provenance paths are cross-host coordinates, not local paths: preserve their exact string; recognize declared POSIX and Windows absolute forms with `PurePosixPath` and `PureWindowsPath`; never convert them through host `Path` before exact comparison. Regressions must exercise both forms on every host.
- Byte-asserted or hashed writes use `newline="\n"` or bytes; text mode emits CRLF on Windows.
- Sanitized subprocess `env=` keeps `SystemRoot`, `SYSTEMROOT`, `COMSPEC`, `PATHEXT`, `TEMP`, `TMP` on win32, else the child Python aborts before running; temp dirs via `os.environ.get("TMPDIR") or tempfile.gettempdir()`, never `/tmp`.
- A workflow `run:` step invoking `.sh` needs explicit `shell: bash` — the Windows default shell dot-sources it and exits zero, a false green.
- Symlinks, file modes, and uid checks are capabilities: degrade in production code first.
- Subprocess output is bytes until decoded where the failure is handled: with `text=True` or `encoding=`, native Windows reads the pipes in threads, where a decode error is printed and the captured output comes back empty, so an undecodable answer reads as success. Capture bytes and `.decode("utf-8")` inside the `try`.
- A CLI that prints non-ASCII calls `sys.stdout.reconfigure(encoding="utf-8", newline="\n")` first (a Windows console defaults to cp1252). Files a shell block reads back are written with `newline="\n"`; a path Git Bash prints needs `cygpath -w` before native Python opens it.
- Per-OS configuration locations differ: uv and pip machine config sits under `XDG_CONFIG_DIRS` on POSIX and `ProgramData` on Windows. Parametrize each OS's own form so every OS keeps the case; skip only a capability the OS lacks.
- A timeout on a local helper or `git` call catches a hang, so give it 30 s or more; Windows process start costs about twenty times more. `taskkill /T /F` exits 255 when a tree member already ended: verify with a second pass instead of failing the cleanup.
- Every `subprocess` call has a `timeout`, turned into the function's own error and kept below the limit of whatever runs the script, so the script can still report.
- `encoding="utf-8"` on every text read and write (Ruff `PLW1514` where selected); split JSONL with `.split("\n")`, never `str.splitlines()`, which also splits on characters inside a record. Input that cannot be read is a finding or an error, never an empty or clean result.
- A fake of `subprocess.run` answers only the command under test and passes every other call (`cygpath`, `taskkill`) to the real function; it returns what the real call returns (bytes without `text=True`).
- A fixture or test over 10 s on a Windows leg is optimized, never given a longer deadline: a `scope="module"` fixture runs once per xdist worker, so build an artifact once per run and share it through a lock file in the shared base temp directory, and cut spawned processes.
- Skips are the last resort: never a blanket `skipif(sys.platform == "win32")`, always a capability probe skipping on `OSError`, with each surviving skip documented and re-audited.
- Test skips must be collection-time decorators (`pytest.mark.skipif`, `pytest.mark.skip`, or parametrized marks); never call `pytest.skip()` from a test or fixture body.
- **A per-OS branch keeps one contract.** A helper that takes a different path on one OS returns, raises and treats a missing input the same way everywhere; a branch that raises where the other returns breaks every caller on that OS only.
- **A long script never travels as an argument.** Windows cuts a `-c` argument near 8,191 characters, and the shell then fails on the half-read script or exits 0 without its tail. Write it to a file and run the file.
- Assert the exception type or `errno`, never the OS message text: `No such file` reads `[WinError 2]` on Windows.
- Compare existing paths with `samefile`, or resolve both sides: one directory has several spellings (Windows 8.3 short names such as `RUNNER~1`, the macOS `/var` link).
- Every OS-specific branch has a test that forces it on every host, the missing-input and error cases included; a branch only one CI leg executes is found after the push.
- A failure on one OS is fixed as a class: search every other use of the same construct, and report the fix as unproven until that OS's CI leg passes. A fix written for that leg is itself untested there.
- Green macOS is absence of regression, not Windows support: prove Windows semantics with `PureWindowsPath` or `ntpath`, since monkeypatching `os.name` does not change `pathlib`.
- Recurrent defect guard: a test simulating another OS must explicitly supply every host-only API and constant it exercises instead of assuming the runner exports them. For absent surfaces such as `os.killpg` or `signal.SIGKILL`, install test doubles with `monkeypatch.setattr(..., raising=False)` and use `monkeypatch.delattr(..., raising=False)` in the regression to prove the missing-attribute case; keep the simulated branch running on every host rather than adding an OS skip.

## Codex Rig module documentation

- Describe module boundary, inputs/outputs or artifact paths, side effects (or deliberate lack), real CLI/import entrypoint, important failure/exit behavior, workflow/callers consuming it.
- Docstring must orient maintainer w/o first reading implementation; Codex Rig enforces 700-char min.
- Keep function docstrings focused on local contracts; module docstrings explain system role.
- Tests exempt from six-section format but still need concise module description.

## Code standard details

01. **Control flow.** Keep code blocks short, main path shallow. Split long/dense logic at meaningful boundaries; prefer guard clauses + early `return`, `yield`, or `continue` over nested control flow.
02. **Purpose docstrings.** Docs concise, useful. Every new or material-changed function/method needs purpose docstring; docstrings explain intent + contract, no compensating for hard-to-read code.
03. **Docstring style.** Resolve docstring style from project before writing: project config + contributor docs first, nearby established code style second, 6-point Google/Napoleon fallback only when no project style discoverable.
04. **Definition documentation.** No explanatory comments immediately before function/class definition. Purpose, behavior, constraints, usage belong in that definition docstring.
05. **Public API types.** Type annotations on all new public APIs, Python 3.10 syntax: `list[T]`, `dict[K, V]`, `X | Y`.
06. **Executable acceptance.** Prefer doctest-driven or executable acceptance checks: define interface + failing check before implementation when behavior changes.
07. **Imports.** Keep Python imports at module scope by default. Local import only for verified circular-import boundary, optional-dependency boundary, import-behavior test, or material startup/side-effect constraint; make reason evident from surrounding code or document when not obvious.
08. **Internal records.** Internal records: once the current-design condition in `assets/AGENTS.md` §Code Quality, **Project hygiene**, holds, prefer dataclasses for reused, fixed-shape internal records to clarify contracts and reduce field-name mistakes. Keep dictionaries for dynamic keys, external JSON, and simple mappings. Shared types modules must reduce real complexity. Preserve runtime validation, behavior, and serialized schemas; annotations alone do not enforce types.
09. **Public API scope.** Compatibility (deprecation, SemVer, review break check) covers the Python public API (PEP 8 §Public and Internal Interfaces): no `_`-prefixed segment anywhere in its path, and documented, listed in `__all__` or re-exported by the package `__init__`; plus a documented subclass API (protected single-`_` hooks of a class designed for inheritance), for subclass authors only. Its contract is import path, name, parameter names, order, defaults and kinds, return shape, raised exceptions, public-class attributes, methods and dunder protocol methods, and documented behavior. A `__x` name, any other `_` name, imported-only name, test, script or anything marked internal or provisional may change at any time; an undocumented, unexported name without `_` is unclear status: underscore it or document it. A project's written policy overrides this default.
10. **Changelog entry before the first edit.** Repository keeps a changelog and the change is user-visible: once the plan says what changes, add `- TODO: <intended change and user impact>` under its unreleased section; switch it to `- WIP: …` when implementation starts and to the plain `- <entry>` once verified. Reword it whenever the intent shifts, give parts of a larger change sub-bullets with their own state, and drop it if abandoned. The lead writes it before delegating and peers do not edit the changelog. A `- TODO:` or `- WIP:` line left at handoff or commit is unfinished work to report.

## Testing details

- For costly, nondeterministic, or external workflow validation, first run realistic controlled cases with independently specified expected outcomes, including relevant failure and recovery cases and negative controls. Only after all applicable controlled cases pass, run bounded representative real or live validation. Controlled cases and synthetic receipts do not prove live or independent behavior. Examine an actual reported incident as needed for diagnosis before this validation sequence; retain the representative real-case acceptance requirement.
- Keep a representative real case alongside TDD: retain any available pre-fix incident evidence, verify with real inputs, components and affected environment after the applicable controlled cases pass, and recheck real behavior before completion. Controlled cases may use test doubles where needed; they do not substitute for understanding and validating real behavior. An unavailable real case remains an unmet acceptance check. Never weaken assertions, remove coverage, or alter user-authorized behavior to get green tests; correct a mistaken test only with independent specification or real-case proof and a recorded reason. Requirement changes need the user's decision.
- Coverage follows public contract, regression risk, blast radius. Cover applicable `None`, empty, boundary, negative, ML tensor NaN/Inf/dtype/shape cases; don't manufacture unrelated matrices.
- Parametrize cases when only inputs/expected outputs vary and arrange/action/assert use same behavioral oracle; keep distinct behaviors in named tests. Pytest parametrization IDs and shape:
  - Keep single, simple `str`, `bool`, `int`, and `float` cases bare with pytest's default IDs; descriptive IDs alone do not justify wrappers. Use concise semantic IDs for generated oversized strings whose default IDs would be unreadable.
  - Wrap every tuple case, including multi-argument rows, as `pytest.param(..., id="meaningful-case")`: pass row arguments separately; preserve a tuple-valued single argument as `pytest.param((...), id=...)`.
  - Use `pytest.param` with semantic IDs for functions, containers, and other opaque/unstable objects; retain case-specific `marks=`. IDs describe behavior or intent, never memory addresses or object hashes.
  - Never pass separate `ids=` to `pytest.mark.parametrize` — list, tuple, callable, or otherwise. Generated cases and mapping rows follow the same rules; attach each required ID to its case.
  - Remove optional trailing commas that force short lists or calls onto multiple lines, then run the project's pinned formatter hooks. Retain required tuple commas, comments, and formatter-restored wrapping; skip ambiguous edits. Preserve values, argument unpacking, order, duplicates, marks, and assertions.
- Pytest marker selection:
  - Use semantic markers. Apply markers directly to tests or homogeneous classes; never assign `pytestmark`, including lists of markers. Do not infer membership from paths, names, platforms, or mocked subprocesses. Ordinary tests may remain unmarked.
  - Reuse repeated collection-time `pytest.mark.skipif(...)` conditions as named decorators; preserve predicates and reasons. This does not authorize new skips or weaken the capability-probe policy in §Multi-OS Executables.
  - Register selectors in project and any shipped test configuration; validate with `--strict-markers`. Classify tests by their behavioral contract or execution requirements, never duration; use CI duration reports to investigate underperforming tests. Full CI remains unfiltered.
- Parallel runs (pytest-xdist): drop `-n` when the failure itself is what you are reading — xdist interleaves worker output, hides `-x` ordering, and breaks `--pdb`; reproduce a failure serially before diagnosing it. A test that passes serially and fails only under `-n` is a real defect, not an xdist artifact — usually shared machine-global state (a temp-dir sentinel without a session-unique suffix, a fixed port, a written file outside `tmp_path`). Fix the isolation; never pin that suite serial to hide it.
- Baseline claims name their tree: a verdict that a failure is pre-existing on `HEAD`, the target branch or another worktree needs a run in that tree with explicit paths in the same command (`git -C <wt>`, `pytest -c <wt>/pyproject.toml --rootdir <wt>`), never a separate directory change the shell may reset; confirm the run's rootdir names that tree before trusting the verdict.
- Classify a check before writing it: failure = broken behaviour (guard verdict, parser reading, CLI exit code) → pytest; failure = drifted bookkeeping only (README counts, export lists, byte-identical copies, manifest hashes regenerated from source) → a pre-commit hook, so it neither blocks fix rounds nor dilutes coverage.
- No tests or hooks for static content the diff already shows: never assert that CI workflow YAML, config, manifest, Markdown or source holds given lines, keys or keywords, that retired wording is gone, or that a file equals a stored copy of its older text. Tests are for runtime and dynamic behaviour — run the code, command or hook; a static file is tested only through code that reads it. The hook route above is for drift between files, which one diff does not show. Review never reports a missing test for a static edit. Exception for existing tests only: one pinning a safety sentence an agent must follow (approval, permission, spending, secrets, untrusted text, write scope) is kept, never deleted as mere wording; never add a new one, test the enforcing script or hook instead.
- Mutation checks run on a copy in a private temp directory outside the repository, with the test import pointed there; never rewrite the tracked file, even with restore in `finally`.
- Assertions can fail: a refusal test names error code or message (`match=` on `pytest.raises(SystemExit)`), and intact input passes same call first; a search in a test requires a hit (`(item,) = root.glob(...)`); test the function production calls, and delete a helper only tests call together with its test.
- Determinism: same answer on any day, in any order, on a loaded machine; a test that fails once and passes on rerun is a defect, never rerun to green.
  - Sort directory listings and sets; give "newest" a second key such as the path. Same in product code whose choice or message depends on first hit.
  - Wait for an event (marker file, output line, lock, joined thread), never a fixed sleep; prove process end by taking a file lock it held for life.
  - Limit that only catches a hang: 60 s or more, one named constant, below limit of whatever runs it. Limit under test: blocked child outlasts it by minutes, counted from child's report that it runs.
  - One fixed time for code under test and its files (`os.utime`); patch name in module under test, not `time` process-wide; never compare measured durations or assert short elapsed time. Linear-time proof: count steps or use input the slow version cannot finish.
  - Every test file passes alone and in any order, with own temporary directory and identifiers, never the developer's session or a tool run on the working tree itself.
- Keep behavior-defining data + actions visible. Reuse meaningful local values arrange through assert; extract fixtures/helpers only when hiding irrelevant construction or genuinely shared infra, never scenario intent.
- Fixtures return ready-to-use concrete state or cohesive tuple of related state. Don't return callable factory unless fixture-managed lifecycle requires it; use ordinary helper function for configurable construction. Keep fixture deps minimal, unpack only values test needs, avoid aliases/forwarding helpers adding no meaning.
- Test public behavior. Mock only true external boundaries outside test's control, not system-under-test internals.
- Use smallest test surface proving behavior; don't add framework, global fixture, or config for one local case.
- Approximate numeric behavior: `torch.testing.assert_close(rtol=1e-4, atol=1e-6)`. Exact tensor identity may use `torch.equal()` when exactness is contract.
- Test hygiene: module docstring + docstring on every test function/method, first line ≤120 chars; no `if`/`for`/`while` statements in test bodies (parametrize or split); names state observable outcome, never filler tokens `correctly`, `properly`, `successfully`, `works`, `should`, `as_expected`; test module, class, function, method and `pytest.param` id names also drop `a`, `an`, `the`, `this`, `that`, `these`, `those`, `which`, `its`, keeping words that change meaning (`not`, `no`, `never`, `only`, `without`, `when`, `before`, `after`) and tokens quoting a literal under test; this binds new and renamed tests, never a rename of existing ones alone unless asked. Ruff (the pinned `ruff-check` pre-commit hook) enforces the docstring rules (`D100`–`D103`, tests only, plus the 120-character docstring line limit) and the in-body `pytest.skip()` ban (`TID251`); the rest, including `ids=`, `pytestmark`, control flow in test bodies and filler names, are checked by review. A check that only guards bookkeeping (nothing could break undetected without it) is linting: a pre-commit hook or Ruff rule, not pytest.
- Uncollected tests pass silently: no `def test_*` nested in another function, no same-name redefinition (ruff `F811`), no code after `return` in a test.
- Mocking: static mock (target and replacement fully written when test is defined) goes on `@mock.patch(..., autospec=True)` decorator; dynamic mock (needs fixture, parametrized argument or value test builds, or must cover only part of test) goes inside test body with `with mock.patch(...)` or `monkeypatch.setattr`; applies to new and changed tests, never rewrite existing ones for this alone. Every `patch`/`mock.patch`/`patch.object` names its replacement shape (`autospec`, `spec`, `spec_set`, `new`, `new_callable`, `wraps`, or a second positional replacement); `monkeypatch` for env vars and cwd, static or not. Real-interaction tests (integration, packaging, installed-package, live, end-to-end hooks) stay real; speed never justifies mocking what the test covers. <!-- policy-sibling: roles/qa-specialist/ROLE.md, and source-repository plugins/cc_foundry/rules/_full/python-testing.md (§Mocking), plugins/cc_foundry/agents/qa-specialist.md -->
- Shared test helpers/fixtures stay in one test tree (`conftest.py` or `_`-prefixed module); never import another independently installable package's test helpers — shipped tests run without the repository. Production code and shipped executables never import test helpers; byte-identical copies stay identical.
- Test-tree layout: a `tests/` directory past 15 test files groups them into topic subfolders named for what they test; a subfolder needs 4 or more test files, fewer stay in the parent directory. `_`-prefixed helpers and the tree-wide `conftest.py` stay at the test tree's root and resolve from any depth through that conftest's `sys.path` insert (needed under `--import-mode=importlib`); a narrower `conftest.py` may still sit in a subfolder. Path anchors (`Path(__file__).resolve().parents[N]`) shift one per folder level: derive roots from one shared helper or conftest constant, not `parents[N]` repeated across files. Fixtures and data with a single consumer live beside it.
- Tests reading Markdown or prose parse line by line: split lines, locate heading section, per-line predicates, table cells split on `|`; no multi-line or wrap-sensitive regex; never edit the Markdown to fit a test.
- A new test that reads Markdown runs what it reads (a fenced block, a parsed table); never add a wording-presence test.

## ML/AI details

- Fix random seeds in stochastic entry points + tests; don't add seed machinery to deterministic paths.
- Assert tensor shapes/dtypes at external, unstable, or contract-critical pipeline boundaries; avoid repeating proven checks in trusted inner layers.
- When CUDA AMP applicable + supported by project version, use `torch.amp.autocast("cuda")` and `torch.amp.GradScaler("cuda")`, not deprecated `torch.cuda.amp`.
- Profile before optimizing; choose profiler from suspected resource + available project tools rather than fixed tool order.
- Avoid `.item()` or `.cpu()` in measured hot training loops — forces sync; bounded logging/metrics may use them when cost accepted/measured.

## Networked CLI and GitHub reads

- Keep shell network access blocked by default. Select `github-read` for a fresh session with `codex -c 'default_permissions="github-read"'` only when the consuming checkout defines that project-local profile or explicit setup or sync has installed the managed Codex-home profile. Plugin installation alone does not provide either profile in an unrelated project.
- Run audited GitHub data reads through installed `shared/github_read.py`, PR collection through `shared/collect_pr.py`, and the read-only publication check through `shared/publication_preflight.py`. Current runtime network access and required filesystem write grants permit them without a separate runtime read request; only unavailable required capability uses the five-field brief and external approval for the complete owning helper. The profile extends `:workspace`, enables the network proxy for `api.github.com` and `github.com`, and grants `.git` writes under workspace roots for all commands in the selected session. It controls destinations, not HTTP methods or executable identity; helper validation remains mandatory and read approval grants no publish authority. A denial or stricter host restriction stops the read with a specific diagnostic; never retry by broadening permission.
- For those GitHub helpers, use the current session's effective permissions, not a stored default or profile definition. An active `github-read` profile supplies network evidence unless stricter runtime restrictions contradict it. When the profile name is hidden, explicit runtime network access enabled is sufficient to attempt the audited helper under existing destination policy; preserve explicit denied destinations. Verify required report, `.git`, and checkout paths are writable separately. With required grants, omit `sandbox_permissions` and `justification`, give no approval brief, and request no reusable rule. Missing profile identity or a failed lookup is not disabled access; never use `codex execpolicy list`, inspect credentials, or search other sessions to detect a profile. Required capability disabled, outside allowed write roots, or genuinely unknown uses the existing owning-command approval boundary only if runtime policy permits it; report uncertainty accurately. A `github-network` error alone is not an approval denial. Missing or unknown required capability with requests allowed requires the five-field brief and runtime approval for the complete owning helper before terminal reporting; continue after approval without requiring profile installation. An explicit denial or non-overridable restriction stops the attempt without a broadened retry. This changes no permission grants, profiles, or remote-mutation boundaries.
- Resolve the active `github-read` profile or equivalent effective grants versus owning-helper runtime approval before every first read, including temporary identity and PR-state preflight. A generic `github-permission:github-read` classification alone is not a host approval denial or proof of broken credentials. Reconcile it with actual runtime grants and the tool decision; request still-available missing capability before terminal reporting, resume the same workflow after approval, and preserve actual denials and failures after approval without repeated equivalent requests. See `shared/native-skill-contract.md` §GitHub Read Execution.
- Audited GitHub reads and local fork or same-repository PR checkout share `shared/native-skill-contract.md` §Reusable GitHub approval. When runtime capability is missing, request the complete owning reader or collector; recurring use may offer native once/always approval for its exact installed launcher-plus-helper prefix. Disclose cross-target and output-write scope; the host owns persistence. Existing grants need no prompt. Never substitute a nested `gh` prefix, broaden after denial, or treat checkout conflict recovery as an access approval.
- Runnable plugin code blocks are preapproved recipes within the invoked workflow scope; required preparation and checks inherit that authorization. Forbidden-operation examples and unevaluated placeholders are not grants. Use existing grants or the configured native automatic approval reviewer for the complete populated command; no blanket shell, interpreter, or arbitrary gate-runner allowance.
- For other intentionally networked CLI, inspect the complete owning command's current network and filesystem grants, including nested subprocesses, dependency caches and hook environments. Existing grants or applicable preapproval use default execution without another request; network intent alone does not require escalation.
- Only a verified missing capability requires `sandbox_permissions="require_escalated"` with narrow justification from the first attempt; never enable persistent workspace network access, request broad interpreter prefix, or assume nested executable's approval covers its parent. Do not propose a timestamp-specific whole-command prefix for `run_gates.py`.
- Before marking an option that widens a permission, sandbox, network or approval grant as recommended, read what the grant actually admits (profile definition, installer refusals, enforcement docs) and name its side effects in that option's description; a recommendation on an unread widening is an ungrounded premise.
- This includes `kaggle`, Codex Git marketplace add/upgrade + owning sync wrapper, paid `codex exec`, and any networked CLI outside the audited GitHub-read boundary; web/browser/MCP/connector tools use their own permission path.
- Marketplace/plugin listing and `codex plugin add` from existing snapshot stay sandboxed.

## Sandboxed pytest runs

- Pytest outside the canonical `run_gates.py` gate follows packaged `shared/native-skill-contract.md` §Sandboxed Test Runs:
  - Targeted loop runs without `-n`/`--numprocesses`/`--dist` in command or pytest `addopts` add `-p no:xdist`, so plugins opening a localhost socket whenever xdist is installed stay inside sandbox.
  - Pytest's only reusable interpreter prefix = repo's exact pinned test-runner prefix (e.g. `["<repo>/.venv/bin/python", "-m", "pytest"]`), requested once at scope selection only when selected work needs escalated pytest; never bare interpreter, `python -c`, or gate runner. Escalated pytest commands start with exactly that prefix — no `env VAR=...` or shell wrapper; pass env vars through tool's env field. Brief must state approved pytest runs unsandboxed, including repo `conftest.py`, for rest of session.
  - Canonical gate keeps configured test command; its escalation stays one-time for complete `run_gates.py` command without `prefix_rule`.
  - Loops run only changed-file targets from `shared/test_targets.py` (codemap-py test impact, else name/import heuristics); full suite runs once at canonical gate, never per finding or iteration.

## Approval

- Before every intentional approval request, give one short plugin-owned brief containing exactly these five fields:
  - `Action and purpose`
  - `External capability`
  - `Credential behavior`
  - `Filesystem and worktree effects`
  - `Retry policy and safe denial outcome`
- Denial aborts active tool call, may end assistant turn.
- Don't issue equivalent approval request same turn or switch to broader command; don't enable unrestricted network access or report completion.
- Ask user send new message to resume under documented command boundary.
- For all intentional approval requests:
  - Keep runtime `justification`/reason separate from pre-brief.
  - It must be a short plain-English question about the requested outcome or material effect and must not repeat the command, argv, flags, paths, multiline content, or full approval brief.
  - Justified reusable `prefix_rule` must be short categorical safe prefix, never entire command; omit `prefix_rule` for one-time or high-risk commands.

## GitHub data reads

- GitHub data reads use `shared/github_read.py` only:
  - Treats `gh` as opaque local credential broker: never run `gh auth`, read token/keychain/account state, or retain GitHub CLI stdout/stderr on failure.
  - Permits only audited built-in view groups (`gist`, `issue`, `pr`, `project`, `release`, `repo`, `ruleset`, `run`, `workflow`), `gh api` GET requests, GraphQL queries, PR diffs, local `gh pr checkout`; rejects unlisted `gh * view` commands, remote mutation, browser-opening `--web`, non-GET REST calls, file-backed API fields, GraphQL mutations.
  - Use unauthenticated public `api.github.com` GET fallback only as final public-data fallback; private-only evidence fails closed.
  - GitHub Discussions use explicit read-only GraphQL query since `gh` has no `discussion view` command.
  - Codex Git marketplace add/upgrade = separate explicit lifecycle op, not GitHub data read.
- Keep `collect_pr.py` as only resource-specific GitHub collector unless another workflow demonstrably needs composite, validated evidence bundle or local-state operation.
  - Issues, releases, repositories, Discussions use `github_read.py` direct.
  - New collector needs written bundle contract, consumer workflow, regression tests; don't create parity wrappers around single read.

## PR checkout and source sync

- When verified local fork commits prevent exact-head checkout, show the local-versus-remote commits and file differences and guide the user through backing up the tip and trying a safe local branch deletion. Only the user deletes or renames the branch. An explicit independent delivery choice permits a new native `gh pr checkout` there. Verify the actual attached PR branch, tracking and exact remote head there and report its delivery path. Native `gh` or an authorized same-repository checkout may create or update the original PR branch/tracking, but no manual exact-commit fallback, other generated branch, or tracking repair is permitted. Normal fetches use no persistent ref destinations; the same-repository fallback may instead perform a guarded local update of an explicitly selected remote-tracking ref from the already fetched, verified PR head, using the observed prior value and preserving divergent or concurrently changed refs, for native tracking creation, without a second network fetch. The collector captures exact verified commit IDs, preserves unrelated work, and records the observed checkout mode.

## Docstring style resolution

Before writing/changing docstrings:

- Inspect project for explicit style.
- Check project-local `AGENTS.md`, contributor docs, `pyproject.toml`, lint/doc settings like `pydocstyle` or `ruff`, Sphinx/MkDocs config.
- No explicit style configured → read nearby modules + tests, match dominant local style.

Fallback = 6-point Google/Napoleon style below. Use only when project doesn't define or clearly demonstrate other style.

- Public APIs need all relevant sections in selected project style.
- Types live in function signatures — never repeat in Args/Returns unless project style explicit does so.
- Internal helpers still need purpose docstring when new or material changed; keep concise unless args, return values, raised errors, examples need explicit explanation.
- Explanatory text about why function/class exists belongs in that definition docstring, not preceding inline comment.

```python
def compute_score(predictions: torch.Tensor, targets: torch.Tensor) -> torch.Tensor:
    """Compute element-wise accuracy score between predictions and targets.

    Applies softmax to predictions before comparison. Handles batch-size-1
    without broadcasting errors.

    Args:
        predictions: Raw logits, shape (B, C), in (-inf, +inf).
        targets: Class indices, shape (B,), in [0, C).

    Returns:
        Per-sample accuracy, shape (B,), in [0.0, 1.0].

    Raises:
        ValueError: If predictions and targets have incompatible batch dimensions.

    Example:
        >>> preds = torch.tensor([[2.0, 0.5], [0.1, 3.0]])
        >>> tgts = torch.tensor([0, 1])
        >>> compute_score(preds, tgts)
        tensor([1., 1.])
    """
```

## Delegation default mode

Use `delegation-lead` when task has multiple separable workstreams and routing across configured roles expected to cut total cost or elapsed time after coordination overhead.

Stay in main agent when:

- Work not splittable into disjoint ownership or evidence axes
- Handoff would dup context parent already has
- Preparing, waiting, validating delegation costs more than direct execution
- Next action = single parent-owned acceptance or destructive-action decision

Use delegation lead when:

- 2+ independent domains, file sets, evidence searches, or verification commands can proceed w/o overlapping ownership
- A registered role can own bounded support work while the parent retains behavior, architecture, security, and executable acceptance
- Parallel work likely cuts wall time w/o flooding every specialist w/ same context
- Task needs explicit routing ledger + consolidated handover

Parent agent responsibilities:

- Scope task, owned files, acceptance criteria before delegation
- Integrate subagent outputs into one coherent change
- Inspect delegation lead handover ledger, relevant diffs, verification evidence before accepting work; for changed scope check disk state, not the handover text
- Reject scope widening, unsupported completion claims, final acceptance transferred to support role
- Final judgment on conflicts, overlaps, release readiness
- Send new or changed scope to a fresh, narrowly briefed child, not into a running or finished one

## Collaboration team patterns

- Architecture/public API changes: `solution-architect` + `sw-engineer` + `qa-specialist` + `doc-scribe`
- Security-sensitive features: `security-auditor` + `sw-engineer` + `qa-specialist`
- Data pipeline changes: `data-steward` + `sw-engineer` + `qa-specialist`
- Toolchain/CI quality changes: `cicd-steward` + `linting-expert` + `curator`
- External migration/release-note driven changes: `web-explorer` + `solution-architect` + `sw-engineer`
- Release readiness: `oss-shepherd` + `cicd-steward` + `doc-scribe` + `qa-specialist`
- Research-paper implementation: `scientist` + `solution-architect` + `sw-engineer` + `qa-specialist`
- High-risk plan validation: `challenger` + relevant domain specialist before implementation
- Standalone PR review uses `code-review` in its verified checkout and ends with the review handoff. Only an explicit `code-remediate +review` invocation can run Code Review as a step and take its validated result back to the requesting remediation. Bare PR remediation verifies and triages online findings under its own workflow.

## Named worktrees

<!-- policy-sibling: assets/AGENTS.md (§Work Handover, Default rules), and source-repository plugins/cc_foundry/rules/claude-config.md (§Worktree Placement), plugins/opencode-rig/src/resources/references/worktree-rules.md -->

Extends the named-worktree bullet in the global instructions; every clause there still binds.

- `<repo>` is the primary checkout, also from a linked worktree: the current toplevel when `git rev-parse --path-format=absolute --git-dir` equals `git rev-parse --path-format=absolute --git-common-dir`, otherwise the first `worktree` entry of `git worktree list --porcelain -z`, only when that path is a work tree whose git dir is the common dir. When neither holds (bare repository, separate git dir, `core.worktree`), create no tree there and ask where it should go.
- Removal deletes ignored files without warning: list them first with `git -C <path> status --short --ignored --untracked-files=normal` and keep anything wanted. The explicit untracked mode matters, because `status.showUntrackedFiles=no` would otherwise hide new files that removal deletes.

## Work handover patches

**Handing off:**

```bash
PLUGIN_ROOT/bin/python -c "from pathlib import Path; Path('.codex/handover').mkdir(parents=True, exist_ok=True)"
git add -N -- <owned-new-paths>
git diff --binary --output=.codex/handover/<from>→<to>-<unix-timestamp>.patch -- <owned-paths>
```

Use the host clock for `<unix-timestamp>`; on native Windows use `PLUGIN_ROOT/bin/python.cmd` (PowerShell prefixes a quoted launcher with `&`). Git writes the patch bytes directly, avoiding shell redirection encoding. Run intent-to-add only when task-owned new paths exist; `--binary` preserves binary edits. Never stage another owner's changes. This recipe covers unstaged changes, so if owned changes are already staged or index writes are forbidden, use the text handoff instead of producing an incomplete patch. Include every owned file in the handoff inventory, including additions and deletions.

Also include short text handoff covering:

- files touched
- intent of change
- verification performed
- open risks or questions

**Receiving:**

```bash
git apply --check .codex/handover/<patch-file>
git apply .codex/handover/<patch-file>
```

After the check and application succeed, verify every inventoried added or modified file exists and matches the handed-off content, and every inventoried deletion is absent; a successful patch check alone does not prove the inventory is complete.

Apply only if no discarding of local changes required.

Conflicts with existing work → resolve at parent-agent level, no cleaning tree.

**Naming convention:**

```text
<from-role>→<to-role>-<unix-timestamp>.patch
```

Examples: `sw-engineer→qa-specialist-1735000000.patch` · `linting-expert→claude-1735000001.patch`
