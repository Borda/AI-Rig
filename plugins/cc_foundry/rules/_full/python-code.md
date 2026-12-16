# Detailed testing and coding contracts

## Deprecation

Use `pyDeprecate`, never `warnings.warn`. Import from `deprecate` (not `pyDeprecate`). Not installed → add it, don't fall back.

| Target | API |
| -- | -- |
| function / method | `@deprecated(target=new_fn, deprecated_in="X.Y", remove_in="Z.W")` |
| class (incl. Enum, dataclass) | `@deprecated_class(target=NewClass, ...)` — v0.6.0+ |
| instance | `deprecated_instance(new_obj, ...)` — v0.6.0+ |

- **Never `@deprecated` on a class** — it emits `UserWarning` and silently delegates; `deprecated_class` is the correct API (transparent proxy: attribute access, calls, `isinstance()`, instantiation all forward with `FutureWarning`).
- Lifecycle: deprecate in minor → keep ≥1 minor cycle → remove in next major.
- Check the installed version before writing the code (`deprecate.__version__`); the API differs across versions, training memory isn't evidence (§Library API Awareness). Below v0.6.0 with upgrading blocked, `deprecated_class`/`deprecated_instance` don't exist — ask before upgrading, never upgrade silently.

<!-- verified: 2026-04-06 against pyDeprecate 0.6.x; re-verify if upgraded past 0.6.x -->

## Public API — what compatibility covers

Deprecation, SemVer and the review's break check protect only the public API (PEP 8 §Public and Internal Interfaces). Anything else may change in any release without notice.

- **Public**: no `_` segment in its path, and documented, listed in `__all__`, or re-exported by the package `__init__`. Commitment to unrelated clients. An undocumented, unexported name without `_` is unclear status: PEP 8 treats it as internal, so underscore it or document it; review flags it MEDIUM, never blocking.
- **Protected (subclass API)**: a single-`_` member (`_hook`) of a class designed for inheritance and documented as an extension point. Commitment to subclass authors only, so a break is checked like a public one for them. Undocumented, a single-`_` name is private. PEP 8 §Designing for Inheritance.
- **Private**: `__x` (name-mangled, base-class only); any other `_` name (package, module, class, function, method, attribute, constant); anything inside a private namespace (`pkg._impl.fn`, a method of `_Cls`) even when its own name has no `_`; names only imported into a module, unless the package `__init__` re-exports them as documented API (`os.path`); tests, scripts, examples, benchmarks and tooling; anything the docs mark internal, provisional or experimental. May change or vanish in any release; never a break.
- **Contract of a public name**: import path (package and module location), name, parameter names, order, defaults and kinds (positional-only, keyword-only), return type and shape, raised exceptions, attributes and methods of public classes, base classes, dunder protocol methods of public classes (`__init__`, `__call__`, `__eq__`), and documented behavior. A change to any of them is a break; move or rename keeps the old name as a warning alias (`DeprecationWarning` or `FutureWarning` naming a removal version, §Deprecation).
- Declare the surface with `__all__` and underscore every internal name. A project's written policy (CONTRIBUTING, docs, CHANGELOG) overrides this default.

## Structured Data — never a bare dict

A dict with known, fixed keys is the same failure as a bare string with fixed values: `d["retires"]` raises only at runtime, `d.get("retires")` silently returns `None`, no tool flags a renamed key. Pick by what the data must do:

| Need | Use |
| -- | -- |
| Behaviour + validation, mutable, methods | `@dataclass` (`slots=True`, `frozen=True` when immutable) |
| Existing dict-shaped payload (JSON, API, `**kwargs`) — annotate without changing runtime type | `TypedDict` |
| Immutable, tuple-unpacked, hashable | `NamedTuple` |
| Field coercion/validation from untrusted input | `pydantic.BaseModel` — only where the dep already exists |

- **`dataclass` is the default** — reach for `TypedDict` only when the value must stay a real `dict` at runtime (already-parsed JSON, kwargs blob you don't own).
- `frozen=True` for anything used as a key, shared across threads, or passed to code you don't control.
- `slots=True` on dataclasses instantiated in loops or held in large collections.
- **Boundary mirrors §Closed Option Sets** — parse into the type once at the edge (`Config(**raw)`), pass the typed object inward; serialize back to plain dict only on the way out (`dataclasses.asdict`).
- 3+ positional args of the same type ⇒ the call site is unreadable and mis-orderable: make it a dataclass or force keyword-only (`*`).
- **Plain `dict` stays right for dynamic keys, external JSON, and simple mappings** — the typed record is for reused, fixed-shape internal records, where it clarifies the contract and cuts field-name mistakes.
- A shared types module must reduce real complexity, not just relocate definitions.
- **Preserve runtime validation, behaviour, and serialized schemas** when introducing a record type — annotations alone do not enforce types.

## Closed Option Sets — never bare strings

Fixed, mutually exclusive options (severity, mode, status, kind, action, direction) = named type, declared once. Bare `str` re-states the set at every comparison: typo `"WANR"` evaluates false instead of raising; renamed member leaves stale literals unflagged.

**Signals** (any one ⇒ closed set): docstring says `One of "a", "b"` · `argparse choices=(...)` whose value is branched on internally · same literals compared in 2+ places · dataclass field `str` with enumerable legal values.

| Case | Use |
| -- | -- |
| Branched on, carries behaviour, crosses module boundary | `class X(str, Enum)` — `X("bad")` raises |
| Local single-use annotation only | `X = Literal["a", "b"]` — type-check only |

```python
class Severity(str, Enum):
    FAIL = "FAIL"
    WARN = "WARN"
```

- `(str, Enum)` not `StrEnum` while `requires-python < 3.11` — mixin keeps `Severity.FAIL == "FAIL"` true, so serialization and migration-era string comparisons still work. Check `pyproject.toml` (§Python Version Policy) before assuming.
- **Enum inside, string at boundary** — CLI/JSON/file formats stay plain; convert once at edge (`Severity(raw)`), pass enum inward.
- **`==` never `is`** — `is` fails silently when value arrived as plain string from a boundary.
- **`.value` in f-strings** — bare `f"{Severity.WARN}"` renders `Severity.WARN` on non-mixin Enum.
- **Derive `argparse choices=`** from the enum (`[s.value for s in Severity]`) — hand-repeated literals drift.

## Docstring Style

- **Google style (Napoleon)** — no exceptions unless user explicitly requests otherwise

- Never switch NumPy style based on project type, existing code, or own judgement

- Every public function/class/module needs docstring; at least one `Examples` section per public function

  - Omit only when user **explicitly says skip examples** (e.g., "no examples needed", "skip the Examples section")
  - Brevity request or "minimal" docstring does NOT qualify

- **Docstrings only where Python binds them**: module (first statement), function, class, method. A triple-quoted string trailing a module- or class-level variable is not a docstring — Python attaches it to nothing, `__doc__` stays unset. Use a `#:` comment directly above the assignment instead (Sphinx `autodoc` reads it as the attribute doc):

  ```python
  #: Per-directory memo of the (width, extension) pair that last matched.
  _FRAME_LAYOUT_HINTS: dict[Path, tuple[int, str]] = {}
  ```

- **Opening line states purpose in plain English** — move formulas, assignments, config literals, call notation, and other code-shaped detail into the description or a section below. First line says what the object is for, not how it is computed.

## Library API Awareness

Applies to **every code-touching agent**, not `foundry:sw-engineer` alone. Training data has fixed cutoff — training memory of what a package exposes is never evidence, regardless of version. Silent-drift APIs (renamed params, moved symbols, changed defaults) look plausible and pass a glance.

**Before using any third-party library feature — always, not only when version looks new**:

1. Check installed version: `python -c "import <pkg>; print(<pkg>.__version__)"` or `pip show <pkg>`
2. **Fetch the actual top-level public API** — `python -c "import <pkg>; print([n for n in dir(<pkg>) if not n.startswith('_')])"`, then `help(<pkg>.<thing>)` / read source / read versioned docs for the specific symbols used. Do this even when confident from memory — confirm the symbol, its signature, and its defaults against the installed package before writing the call
3. Use API matching the **installed** version — don't assume training knowledge current
4. Never fabricate a symbol/kwarg from memory; unverified against installed pkg = don't write it

**Never suggest upgrading library** solely because Claude doesn't recognise newer API. Project has version pinned for a reason — learn that version's API from docs, don't force updates on stable/stale projects.

## Multi-OS Executables — a POSIX Assumption is a Defect

Applies when the project supports more than one OS — declared by a CI OS matrix, packaging classifiers, or project docs; a single-OS project may skip it. There, scripts, hooks, `bin/` entry points, and CI steps run on every supported OS (typically Linux, macOS, and native Windows). Fix a portability break at its source; never skip a supported platform. (Test-side rules in `python-testing.md` §Cross-OS Tests.)

- `pathlib` throughout: `Path(p).is_absolute()`, never `startswith("/")`; `PurePath(p).as_posix()` before hashing, serializing, or comparing — native separators change the digest. POSIX-absolute literals are unportable fixtures: `/host/x` resolves to `D:\host\x` on Windows.
- **Serialized telemetry or provenance paths are cross-host coordinates, not local paths.** Preserve the exact string; recognize declared POSIX and Windows absolute forms with `PurePosixPath` and `PureWindowsPath`; never convert through host `Path` before an exact comparison. Regressions exercise both forms on every host.
- Byte-asserted or hashed writes use `newline="\n"` or bytes — text mode emits CRLF on Windows.
- Sanitized subprocess `env=` keeps `SystemRoot`, `SYSTEMROOT`, `COMSPEC`, `PATHEXT`, `TEMP`, and `TMP` on win32, or the child Python aborts before running with `_Py_HashRandomization_Init: failed to get random numbers`. Temp dirs via `os.environ.get("TMPDIR") or tempfile.gettempdir()`, never a hardcoded `/tmp`; a path shared with shell `${TMPDIR:-/tmp}` falls back to `/tmp` on POSIX.
- A CI `run:` step invoking a `.sh` file needs an explicit `shell: bash` — the Windows default shell dot-sources it and exits zero, running nothing (false green).
- Symlinks, file modes, and uid checks are capabilities: degrade in production code first.
- **Subprocess output is bytes until decoded where the failure is handled.** With `text=True` or `encoding=`, native Windows reads the pipes in threads, where a decode error is printed and the captured output comes back empty, so a handler never sees it and an undecodable answer reads as success. Capture bytes and `.decode("utf-8")` inside the `try`.
- A CLI that prints non-ASCII (arrows, bullets, quotes) calls `sys.stdout.reconfigure(encoding="utf-8", newline="\n")` first: a Windows console defaults to cp1252 and raises `UnicodeEncodeError`.
- Files a shell block reads back (sentinels, state, watch rows) are written with `newline="\n"`: CRLF leaves a trailing `\r` in the shell variable. A path Git Bash prints is `/c/Users/...` syntax and needs `cygpath -w` before native Python opens it.
- Per-OS configuration locations differ, not just separators: uv and pip machine config sits under `XDG_CONFIG_DIRS` on POSIX and `ProgramData` on Windows. Resolve each OS's own location; never assume the POSIX one.
- A timeout on a local helper or `git` call catches a hang, so give it 30 s or more: process start costs about twenty times more on Windows, and a 3 s bound failed mid-plan there. A process-tree kill can race its own target: `taskkill /T /F` exits 255 when a member already ended, so verify with a second pass instead of failing the cleanup.
- **A per-OS branch keeps one contract.** A helper that takes a different path on one OS returns, raises and treats a missing input the same way everywhere; a branch that raises where the other returns breaks every caller on that OS only.
- **A long script never travels as an argument.** Windows cuts a `-c` argument near 8,191 characters, and the shell then fails on the half-read script or exits 0 without its tail. Write it to a file and run the file.
- Green macOS is absence of regression, not Windows support. Prove Windows semantics with `PureWindowsPath` or `ntpath`; monkeypatching `os.name` does not change `pathlib`.

## Complexity Thresholds

Applies to every Python function or class written or reviewed by any agent — check before delivering. Enforce via ruff `C901` + `PLR` rules (see `foundry:linting-expert` for config). Hard limits per function:

| Metric | Limit | ruff rule | Refactor signal |
| -- | -- | -- | -- |
| Cyclomatic complexity (McCabe) | ≤12 | `C901` | extract sub-functions, guard clauses |
| Required arguments (no default) | ≤7 | style rule | primary rule — enforced in review; more than 7 required = introduce config dataclass |
| All arguments (incl. kwargs w/ defaults) | ≤12 | `PLR0913` | blunt ruff gate — kwargs with defaults may exceed 7 freely; ≤12 catches extreme cases |
| Branches (`if`/`elif`/`match`) | ≤12 | `PLR0912` | dispatch table, strategy pattern |
| Statements | ≤50 | `PLR0915` | split responsibility |
| Return points | ≤6 | `PLR0911` | consolidate early-return paths |

When a function exceeds any limit: **refactor first**. Adding `# noqa: PLR...` / `# noqa: C901` allowed only when refactoring genuinely impossible (generated code, parser output, protocol-mandated signature) — always add inline comment explaining why. Verify: `ruff check --select C901,PLR` (through the pinned hook where the project pins ruff — §Lint/Format). Per-limit rationale: `_full/quality-gates.md` §Python Code Complexity.
