# codemap-py gallery: structural questions on Flask 3.1.0

How well does `codemap-py` answer structural questions about Flask 3.1.0 compared with text search? We ran both tools against the same source tree.

Back to the [Codemap quick start](../../plugins/codemap-py/README.md#-quick-start) or the [index settings](../../plugins/codemap-py/docs/architecture.md#index-locations-non-git-roots-and-currency).

## Rerun with codemap-py 0.48.7

<!-- gallery-record: codemap-py 0.48.7 -->

On 2026-12-30 UTC, we rebuilt the index from the same Flask commit with a source checkout of this repository and CPython 3.12.16, then repeated all eight queries and twelve `rg` searches with ripgrep 16.0.0.

- All 83 modules indexed without degradation.
- We ran 0.48.5 and 0.48.7 side by side on that commit. Every answer and completeness flag matched; only the index path differed.
- Release 0.48.7 follows star imports and classes imported only for type checking. Neither changed an answer to these eight queries.
- The searches returned the line and file counts shown below.
- No Flask code ran.

## Earlier reruns

Each rerun below rebuilt the index from the same Flask commit with a source checkout of this repository and CPython 3.12.16, then repeated all eight queries and twelve `rg` searches with ripgrep 16.0.0. Each one indexed all 83 Python files without degradation, returned the line and file counts shown on this page and ran no Flask code.

| codemap-py | Date (UTC) | Answers and completeness flags                                                                                                                         |
| ---------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 0.48.5     | 2026-12-25 | Matched 0.48.4, although parts of the indexer and the query code were simplified in between.                                                           |
| 0.48.4     | 2026-12-24 | Matched 0.48.1, as expected: the releases in between changed permissions, packaging and documentation, not the indexer or the queries.                 |
| 0.48.1     | 2026-12-18 | Matched 0.48.0. Only `test-impact flask.json.tag` reported `query_complete: false`, with 27 test files and `completeness_reason: unresolved_fixtures`. |
| 0.48.0     | 2026-12-16 | Matched 0.47.0.                                                                                                                                        |

The 0.47.0 rerun below is the one that changed an answer.

## Rerun with codemap-py 0.47.0

On 2026-12-11 UTC, we rebuilt the index from the same Flask commit with CPython 3.12.16 and repeated all eight queries and twelve `rg` searches.

- All 83 Python files indexed without degradation.
- Seven query answers matched the fields shown below.
- [Question 4](#a-module-on-the-packages-import-spine) changed.

What changed in `test-impact flask.json.tag`:

- It now lists 27 test files and leaves all 18 support files out of `pytest_cmd`. The selection still spans the whole suite.
- The index reports `query_complete: false` and `completeness_reason: unresolved_fixtures`.

Check autouse fixtures and collection hooks before choosing a smaller set. No Flask code ran.

## Original benchmark with codemap-py 0.46.3

The output excerpts, sizes and timings below come from the original run.

| Field                | Value                                                                                                                                                                                                                           |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Date (UTC)           | 2026-12-10                                                                                                                                                                                                                      |
| Target               | `pallets/flask`, tag `3.1.0`, commit `ab8149664182b662453a563161aa89013c806dc9` ([release page](https://github.com/pallets/flask/releases/tag/3.1.0))                                                                           |
| Target size (files)  | 83 Python files: 24 under `src/`, 41 under `tests/`, 17 under `examples/`, 1 under `docs/`                                                                                                                                      |
| codemap-py           | 0.46.3, run from a source checkout of this repository; the plugin source was identical to commit `eefd26c31f531b3acd0855f13b0e8e44048a7d9d`                                                                                     |
| Interpreter          | CPython 3.12.16                                                                                                                                                                                                                 |
| Text search          | ripgrep (`rg`) 16.0.0                                                                                                                                                                                                           |
| Machine              | Apple M4 Max, macOS 27.2.1                                                                                                                                                                                                      |
| Timing method        | Each command run 7 times in a row in the clone through `/bin/bash -c`, wall time taken around the subprocess; the tables give median (min–max). codemap times include Python interpreter start and loading the index from disk. |
| Target code executed | None. `codemap-py` parses files with `ast` and `rg` reads text; no Flask module was imported, and no Flask test was run.                                                                                                        |

## Reproduce

```bash
git clone --depth 1 --branch 3.1.0 https://github.com/pallets/flask.git
cd flask
# Source-checkout entrypoint; an installed plugin's codemap-py launcher takes the same arguments.
codemap-py() { python3 /path/to/AI-Rig/plugins/codemap-py/scripts/codemap_py_entry.py "$@"; }
codemap-py index
```

`python3` must be CPython 3.11 to 3.14. With default settings the CLI also writes a local telemetry log under `.cache/codemap/logs/` inside the clone; set `CODEMAP_LOGGING=false` to turn it off.

Output conventions on this page:

- Each `codemap-py query` prints one line of JSON. It is shown re-indented with `python -m json.tool --indent 2`.
- `<clone>` replaces the absolute path of the clone in `index_path`.
- After the first full `index` block below, later answers keep only the `index` fields relevant to the point and mark the rest `…`.
- `rg` output is sorted for display; `rg` prints matches in the order its threads finish.
- Output sizes are bytes of standard output, measured on the one-line form.

## Build the index

```text
$ codemap-py index
[codemap] Scanning <clone> ...
[codemap] ✓ <clone>/.cache/codemap/flask.json
[codemap]   83 modules indexed, 0 degraded
```

| Run                     | Wall time (ms)        |
| ----------------------- | --------------------- |
| First build after clone | 460 (`/usr/bin/time`) |
| 7 rebuilds              | 414 (398–441)         |

The index file is 710,381 bytes. A bare `python -I -c pass` measured about 10 ms with `/usr/bin/time -p` on the same machine, so most of the roughly 130 ms each query below takes is the CLI's own import and index load; that split was not profiled.

## The coverage and blind-spot block

Every answer carries an `index` block. This is the one from the first question, in full:

```text
"index": {
  "query_complete": true,
  "stale": false,
  "root_mismatch": false,
  "compact": true,
  "index_path": "<clone>/.cache/codemap/flask.json",
  "dynamic_sites": {
    "count": 2,
    "modules": 2,
    "scope": "index",
    "check": "Call sites in the searched modules pass a non-literal value to import_module, __import__ or getattr on an indexed module, so the module or attribute each one reaches is unknown and missing from this answer; inspect those call sites (search for import_module, __import__ and getattr) before treating the answer as complete."
  },
  "method": "import-graph",
  "not_covered": [
    "importlib.import_module",
    "__import__",
    "lazy-loading"
  ]
}
```

How to read it on this run:

- `stale: false`: the index matched the working tree when the query ran.
- `query_complete: true`: the graph covered the queried direction. It does not mean every caller was found; see the third question.
- `not_covered`: the static-analysis blind spots for this kind of query. Call-graph queries list `dynamic-dispatch`, `hook-callbacks` and `string-dispatch` instead.
- `dynamic_sites`: two call sites pass a computed name to an import function. The block counts them but does not name them. A search finds two non-literal `__import__` calls, which match that count:

```text
$ rg -n --type py '__import__\(|import_module\(' src tests examples docs
src/flask/helpers.py:606:        __import__(import_name)
src/flask/cli.py:245:        __import__(module_name)
```

## Question 1: which modules import `flask.globals`?

```text
$ codemap-py query --compact rdeps flask.globals
```

```text
{
  "module": "flask.globals",
  "imported_by": [
    "flask",
    "flask.app",
    "flask.blueprints",
    "flask.cli",
    "flask.ctx",
    "flask.debughelpers",
    "flask.helpers",
    "flask.json",
    "flask.logging",
    "flask.templating",
    "flask.views",
    "flask.wrappers",
    "tests.conftest",
    "tests.test_appctx",
    "tests.test_reqctx",
    "tests.test_session_interface",
    "tests.test_testing"
  ],
  "importer_count": 17,
  "dynamic_imported_by": [],
  "config_refs": [],
  "index": {
    "…": "the block shown above"
  }
}
```

Text search for the dotted name finds only the 5 test files. All 12 importers inside the package use relative imports (`from .globals import …`, `from ..globals import …`):

```text
$ rg -l --type py 'flask\.globals'
tests/conftest.py
tests/test_appctx.py
tests/test_reqctx.py
tests/test_session_interface.py
tests/test_testing.py
```

With patterns for the relative and `from flask import globals` forms, text search finds the same 17 files. A set comparison of the file list against `imported_by`, after mapping each path to its module name, showed no difference in either direction:

```text
$ rg -l --type py -e 'from \.+globals import' -e 'from flask\.globals import' -e 'import flask\.globals' -e 'from (flask|\.+) import .*\bglobals\b'
src/flask/__init__.py
src/flask/app.py
src/flask/blueprints.py
src/flask/cli.py
src/flask/ctx.py
src/flask/debughelpers.py
src/flask/helpers.py
src/flask/json/__init__.py
src/flask/logging.py
src/flask/templating.py
src/flask/views.py
src/flask/wrappers.py
tests/conftest.py
tests/test_appctx.py
tests/test_reqctx.py
tests/test_session_interface.py
tests/test_testing.py
```

| Command                               | Wall time (ms) | Output (bytes) | Answer                       |
| ------------------------------------- | -------------- | -------------- | ---------------------------- |
| `codemap-py query --compact rdeps …`  | 134 (131–148)  | 1,122          | 17 modules                   |
| `rg -l` for the dotted name only      | 10 (9–10)      | 114            | 5 files, 12 importers missed |
| `rg -l` with the four import patterns | 10 (10–12)     | 371            | 17 files, same set           |

Verdict: a tie on the answer once the search covers relative imports, and `rg` was faster. The naive search, the one usually typed first, missed 12 of 17 importers.

## Question 2: which functions call `flask.helpers.url_for`?

```text
$ codemap-py query --compact fn-rdeps flask.helpers::url_for
```

Trimmed: 4 of the 35 `called_by` rows shown, and the `index` block reduced to the fields relevant here.

```text
{
  "qname": "flask.helpers::url_for",
  "resolved_qname": "flask.helpers::url_for",
  "called_by": [
    {
      "caller": "flaskr.auth::login",
      "module": "flaskr.auth",
      "path": "examples/tutorial/flaskr/auth.py"
    },
    {
      "caller": "flaskr.auth::login_required",
      "module": "flaskr.auth",
      "path": "examples/tutorial/flaskr/auth.py"
    },
    {
      "caller": "flaskr.auth::logout",
      "module": "flaskr.auth",
      "path": "examples/tutorial/flaskr/auth.py"
    },
    "… 31 rows omitted …",
    {
      "caller": "tests.test_testing::test_subdomain",
      "module": "tests.test_testing",
      "path": "tests/test_testing.py"
    }
  ],
  "count": 35,
  "unique_caller_count": 35,
  "index": {
    "…": "…",
    "method": "static-ast",
    "not_covered": [
      "dynamic-dispatch",
      "hook-callbacks",
      "string-dispatch"
    ],
    "hint": "grep -rn \"url_for\" to find hook-registered callers not in static AST"
  }
}
```

The 35 callers sit in 10 files: 2 in the tutorial example and 8 test files. Test calls written `flask.url_for(...)` go through the package's re-export, and the answer resolved them.

Text search for call-shaped matches returns lines, not functions. It found 54 lines in 14 files. Four of those lines are not calls:

```text
$ rg -n --type py -e '(^|[^.\w])url_for\(' -e 'flask\.url_for\('
...
examples/tutorial/flaskr/__init__.py:45:    # make url_for('index') == url_for('blog.index')
src/flask/app.py:1003:    def url_for(
src/flask/helpers.py:188:def url_for(
src/flask/views.py:158:                return redirect(url_for("counter"))
...
```

The first is a comment, the next two are definitions (one of them the `Flask.url_for` method, a different function), and the last is inside a docstring example. The other 50 lines are the real call sites.

To check the 35, a short `ast` script listed the outermost enclosing function of every `url_for(...)` and `flask.url_for(...)` call. It reported `callers=35 call_sites=50`, and its 35 functions were exactly the 35 in `called_by`. The script is a check written for this page, not part of `codemap-py`:

<details markdown="1">
<summary>AST check script (run as <code>python3 -I ast_callers.py &lt;clone&gt; url_for flask</code>)</summary>

```python
"""List the outermost enclosing function of every call to a named function, using ast only (no imports of target code).

Usage: python -I ast_callers.py <repo-root> <bare-name> [<module-alias> ...]

A call counts when its callee is the bare name (``url_for(...)``) or ``<alias>.<name>(...)`` for a listed alias
(``flask.url_for(...)``). Prints ``<rel-path>::<Outer[.method]>`` once per enclosing function, then a summary line.
"""

import ast
import sys
from pathlib import Path

SKIP_DIRS = {".git", ".cache", ".venv", "node_modules"}


def outer_name(stack: list[ast.AST]) -> str:
    """Return ``Class.method`` or ``func`` for the outermost function in the def/class stack."""
    parts: list[str] = []
    for node in stack:
        if isinstance(node, ast.ClassDef):
            parts.append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            parts.append(node.name)
            return ".".join(parts)
    return "<module>"


def visit(node: ast.AST, stack: list[ast.AST], name: str, aliases: set[str], hits: list[tuple[str, int]]) -> None:
    """Walk the tree keeping the def/class stack and record matching call sites."""
    if isinstance(node, ast.Call):
        func = node.func
        if (isinstance(func, ast.Name) and func.id == name) or (
            isinstance(func, ast.Attribute)
            and func.attr == name
            and isinstance(func.value, ast.Name)
            and func.value.id in aliases
        ):
            hits.append((outer_name(stack), node.lineno))
    pushed = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    if pushed:
        stack.append(node)
    for child in ast.iter_child_nodes(node):
        visit(child, stack, name, aliases, hits)
    if pushed:
        stack.pop()


def main() -> int:
    """Scan every .py file under the root and print enclosing callers."""
    root = Path(sys.argv[1]).resolve()
    name = sys.argv[2]
    aliases = set(sys.argv[3:])
    callers: dict[str, list[int]] = {}
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        hits: list[tuple[str, int]] = []
        visit(tree, [], name, aliases, hits)
        for outer, line in hits:
            callers.setdefault(f"{path.relative_to(root).as_posix()}::{outer}", []).append(line)
    for key, lines in callers.items():
        print(key, lines)
    print(f"callers={len(callers)} call_sites={sum(len(v) for v in callers.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

</details>

Text search also sees callers the index cannot. Jinja templates call `url_for` by name, and the answer's own `hint` points there:

```text
$ rg -c url_for -g '*.html'
examples/celery/src/task_app/templates/index.html:3
examples/javascript/js_example/templates/base.html:3
examples/javascript/js_example/templates/fetch.html:1
examples/javascript/js_example/templates/jquery.html:1
examples/javascript/js_example/templates/xhr.html:2
examples/tutorial/flaskr/templates/base.html:5
examples/tutorial/flaskr/templates/blog/index.html:2
examples/tutorial/flaskr/templates/blog/update.html:1
```

| Command                                 | Wall time (ms) | Output (bytes) | Answer                                                 |
| --------------------------------------- | -------------- | -------------- | ------------------------------------------------------ |
| `codemap-py query --compact fn-rdeps …` | 135 (131–153)  | 5,302          | 35 caller functions in 10 files                        |
| `rg -n` for call-shaped Python lines    | 11 (10–12)     | 4,346          | 54 lines in 14 files, 4 of them not calls              |
| `rg -c` in `*.html` templates           | 10 (9–10)      | 420            | 18 lines in 8 templates, which the index does not read |

Verdict: for Python callers, codemap-py gave the function-level answer directly, with no false matches, and an independent check agreed on all 35. Text search gave lines that still had to be filtered and mapped to functions. For template callers, only text search had an answer.

## Question 3: what is the blast radius of `flask.cli.find_best_app`?

```text
$ codemap-py query --compact fn-blast flask.cli::find_best_app
```

```text
{
  "qname": "flask.cli::find_best_app",
  "blast_radius": [
    {
      "caller": "flask.cli::locate_app",
      "depth": 1,
      "module": "flask.cli",
      "path": "src/flask/cli.py"
    },
    {
      "caller": "tests.test_cli::test_find_best_app",
      "depth": 1,
      "module": "tests.test_cli",
      "path": "tests/test_cli.py"
    },
    {
      "caller": "flask.cli::ScriptInfo.load_app",
      "depth": 2,
      "module": "flask.cli",
      "path": "src/flask/cli.py"
    },
    {
      "caller": "tests.test_cli::test_locate_app",
      "depth": 2,
      "module": "tests.test_cli",
      "path": "tests/test_cli.py"
    },
    {
      "caller": "tests.test_cli::test_locate_app_raises",
      "depth": 2,
      "module": "tests.test_cli",
      "path": "tests/test_cli.py"
    },
    {
      "caller": "tests.test_cli::test_locate_app_suppress_raise",
      "depth": 2,
      "module": "tests.test_cli",
      "path": "tests/test_cli.py"
    },
    {
      "caller": "flask.cli::run_command",
      "depth": 3,
      "module": "flask.cli",
      "path": "src/flask/cli.py"
    },
    {
      "caller": "tests.test_cli::test_scriptinfo",
      "depth": 3,
      "module": "tests.test_cli",
      "path": "tests/test_cli.py"
    }
  ],
  "total_callers": 8,
  "index": {
    "…": "…",
    "method": "static-ast",
    "scope": "transitive-call-graph",
    "not_covered": [
      "dynamic-dispatch",
      "hook-callbacks",
      "string-dispatch"
    ]
  }
}
```

The same walk by text search takes one search per level, reading each result to find the next name.

Level 1 finds the definition, the call in `locate_app`, and 8 test lines:

```text
$ rg -n --type py '\bfind_best_app\('
src/flask/cli.py:41:def find_best_app(module: ModuleType) -> Flask:
src/flask/cli.py:262:        return find_best_app(module)
tests/test_cli.py:52:    assert find_best_app(Module) == Module.app
tests/test_cli.py:57:    assert find_best_app(Module) == Module.application
tests/test_cli.py:62:    assert find_best_app(Module) == Module.myapp
tests/test_cli.py:69:    app = find_best_app(Module)
tests/test_cli.py:78:    app = find_best_app(Module)
tests/test_cli.py:87:    app = find_best_app(Module)
tests/test_cli.py:98:    assert find_best_app(Module) == Module.myapp
tests/test_cli.py:107:    assert find_best_app(Module) == Module.myapp
```

Level 2 finds three overload definitions, two calls in `ScriptInfo.load_app`, and 4 test lines:

```text
$ rg -n --type py '\blocate_app\('
src/flask/cli.py:230:def locate_app(
src/flask/cli.py:236:def locate_app(
src/flask/cli.py:241:def locate_app(
src/flask/cli.py:349:                app = locate_app(import_name, name)
src/flask/cli.py:353:                    app = locate_app(import_name, None, raise_if_not_found=False)
tests/test_cli.py:196:    assert locate_app(iname, aname).name == result
tests/test_cli.py:219:        locate_app(iname, aname)
tests/test_cli.py:223:    app = locate_app("notanapp.py", None, raise_if_not_found=False)
tests/test_cli.py:228:        locate_app("cliapp.importerrorapp", None, raise_if_not_found=False)
```

Level 3 is where text search did better:

```text
$ rg -n --type py '\bload_app\('
src/flask/cli.py:333:    def load_app(self) -> Flask:
src/flask/cli.py:397:            app = ctx.ensure_object(ScriptInfo).load_app()
src/flask/cli.py:631:            app = info.load_app()
src/flask/cli.py:653:            rv.update(info.load_app().cli.list_commands(ctx))
src/flask/cli.py:961:        app: WSGIApplication = info.load_app()  # pyright: ignore
tests/test_cli.py:249:    app = obj.load_app()
tests/test_cli.py:251:    assert obj.load_app() is app
tests/test_cli.py:257:    app = obj.load_app()
tests/test_cli.py:259:    assert obj.load_app() is app
tests/test_cli.py:261:    app = obj.load_app()
tests/test_cli.py:263:    assert obj.load_app() is app
tests/test_cli.py:269:    app = obj.load_app()
tests/test_cli.py:271:    assert obj.load_app() is app
tests/test_cli.py:279:    app = obj.load_app()
tests/test_cli.py:285:    app = obj.load_app()
tests/test_cli.py:297:        app = click.get_current_context().obj.load_app()
```

These call lines sit in 6 functions:

- 4 in the package: the inner `decorator` of `with_appcontext` (line 397), `FlaskGroup.get_command` (631), `FlaskGroup.list_commands` (653) and `run_command` (961).
- 2 in the tests: `test_scriptinfo` (lines 249–285) and `test_app_cli_has_app_context` (297).

The blast radius above holds only `run_command` and `test_scriptinfo`. A direct caller query on the method shows why:

```text
$ codemap-py query --compact fn-rdeps flask.cli::ScriptInfo.load_app
```

```text
{
  "qname": "flask.cli::ScriptInfo.load_app",
  "resolved_qname": "flask.cli::ScriptInfo.load_app",
  "called_by": [
    {
      "caller": "flask.cli::run_command",
      "module": "flask.cli",
      "path": "src/flask/cli.py",
      "inferred": true
    },
    {
      "caller": "tests.test_cli::test_scriptinfo",
      "module": "tests.test_cli",
      "path": "tests/test_cli.py",
      "inferred": true
    }
  ],
  "count": 2,
  "unique_caller_count": 2,
  "index": {
    "query_complete": true,
    "…": "…",
    "method": "static-ast",
    "not_covered": [
      "dynamic-dispatch",
      "hook-callbacks",
      "string-dispatch"
    ],
    "hint": "grep -rn \"ScriptInfo.load_app\" to find hook-registered callers not in static AST"
  }
}
```

Both found callers are marked `inferred`. The receiver's class is stated there: `info: ScriptInfo` is an annotated parameter in `run_command`, and the test builds `obj = ScriptInfo(...)`.

The four missed callers get their receiver from a call's return value (`ctx.ensure_object(ScriptInfo)`) or an untyped attribute (`...obj.load_app()`). The README lists that pattern under "Instance-method calls on receivers whose class is not stated".

The answer still reports `query_complete: true`. Its `hint` searches for the text `ScriptInfo.load_app`, which no call site contains. Run in the clone, that search matched only codemap-py's own index and log files under `.cache/`.

| Command                                 | Wall time (ms) | Output (bytes) | Answer                                  |
| --------------------------------------- | -------------- | -------------- | --------------------------------------- |
| `codemap-py query --compact fn-blast …` | 133 (130–148)  | 1,727          | 8 callers, depth 1 to 3, in one command |
| `rg -n` level 1, `find_best_app(`       | 9 (9–11)       | 640            | 10 lines                                |
| `rg -n` level 2, `locate_app(`          | 9 (8–10)       | 603            | 9 lines                                 |
| `rg -n` level 3, `load_app(`            | 10 (9–11)      | 940            | 16 lines, 6 caller functions            |
| `codemap-py query --compact fn-rdeps …` | 141 (132–152)  | 1,174          | 2 callers of `load_app`, 4 missed       |

Verdict: codemap-py gave the whole walk in one command, with depths. But at level 3 it missed 4 of the 6 functions that call `load_app`, 3 of them in the package, and nothing in the answer points to them. Text search needed a read-and-retype step per level and returned raw lines, but at level 3 it found every caller.

## Question 4: which tests are affected?

### A function

```text
$ codemap-py query --compact test-impact flask.cli::find_best_app
```

```text
{
  "qname": "flask.cli::find_best_app",
  "test_files": [
    "tests/test_cli.py"
  ],
  "test_modules": [
    "tests.test_cli"
  ],
  "via_call": 1,
  "via_mock": 0,
  "total": 1,
  "pytest_cmd": "pytest tests/test_cli.py",
  "index": {
    "…": "…",
    "method": "static-ast",
    "scope": "test-impact",
    "hint": "grep -rn \"find_best_app\" tests/ to find hook-based test deps not in static graph"
  }
}
```

```text
$ rg -l --type py find_best_app tests
tests/test_cli.py
```

Same file, so a tie. The four `load_app` callers missed in the third question are on this function's call path too. This run did not check whether any test file outside `tests/test_cli.py` reaches `find_best_app` through them.

### A module on the package's import spine

```text
$ codemap-py query --compact test-impact flask.json.tag
```

In 0.46.3, the command included support files. [The 0.47.0 rerun](#rerun-with-codemap-py-0470) excluded them.

Trimmed: 3 of 45 `test_files` shown, `test_modules` and most of `pytest_cmd` omitted.

```text
{
  "qname": "flask.json.tag",
  "test_files": [
    "examples/javascript/tests/conftest.py",
    "examples/javascript/tests/test_js_example.py",
    "examples/tutorial/tests/conftest.py",
    "… 42 entries omitted …"
  ],
  "test_modules": [
    "… 45 entries omitted …"
  ],
  "via_call": 45,
  "via_mock": 0,
  "total": 45,
  "pytest_cmd": "pytest examples/javascript/tests/conftest.py examples/javascript/tests/test_js_example.py … tests/type_check/typing_route.py",
  "index": {
    "…": "…",
    "method": "import-graph",
    "scope": "test-impact",
    "hint": "grep -rn \"tag\" tests/ to find hook-based test deps not in static graph"
  }
}
```

The 45 entries are all 27 `test_*.py` files in the repository plus 18 other files under test directories. The package root itself reaches the module through the import graph, so any test that imports `flask` is in the closure:

```text
$ codemap-py query --compact path flask flask.json.tag
```

```text
{
  "from": "flask",
  "to": "flask.json.tag",
  "path": [
    "flask",
    "flask.app",
    "flask.sessions",
    "flask.json.tag"
  ],
  "index": {
    "…": "…"
  }
}
```

Text search for direct references finds one file:

```text
$ rg -l --type py -e 'json\.tag' -e 'json import tag' -e 'TaggedJSONSerializer' tests examples
tests/test_json_tag.py
```

Neither answer is a useful selection here. The import closure is sound but selects the whole suite. The direct-reference list is short, but it leaves out tests that use sessions: `flask.sessions` serializes the session cookie with a module-level `TaggedJSONSerializer()` (`sessions.py:287`, used at `:314`).

The emitted `pytest_cmd` names all 45 entries, including the 18 that are not `test_*.py` files:

- 3 `conftest.py` files.
- 12 application fixtures under `tests/test_apps/`.
- 3 type-check samples under `tests/type_check/`.

One fixture, `tests/test_apps/cliapp/importerrorapp.py`, raises `ImportError()` on its third line. The pytest source (9.1.1, `_pytest/python.py`) collects a file named on the command line even when its name does not match `python_files`. On a two-file synthetic tree, a named helper that raises `ImportError` stopped the run with `Interrupted: 1 error during collection`, exit code 2. The Flask command itself was not run, because this page runs no target code.

### A method behind an attribute receiver

```text
$ codemap-py query --compact test-impact flask.sessions::SecureCookieSessionInterface.get_signing_serializer
```

```text
{
  "qname": "flask.sessions::SecureCookieSessionInterface.get_signing_serializer",
  "test_files": [],
  "test_modules": [],
  "via_call": 0,
  "via_mock": 0,
  "total": 0,
  "pytest_cmd": "",
  "index": {
    "query_complete": true,
    "…": "…",
    "method": "static-ast",
    "scope": "test-impact",
    "hint": "grep -rn \"SecureCookieSessionInterface.get_signing_serializer\" tests/ to find hook-based test deps not in static graph"
  }
}
```

```text
$ rg -l --type py get_signing_serializer tests
$ echo $?
1
```

Both report nothing. The call chain is visible in source:

```text
$ rg -n --type py 'get_signing_serializer\(|\.open_session\(|\.save_session\(' src
src/flask/app.py:1322:            self.session_interface.save_session(self, ctx.session, response)
src/flask/ctx.py:386:            self.session = session_interface.open_session(self.app, self.request)
src/flask/sessions.py:317:    def get_signing_serializer(self, app: Flask) -> URLSafeTimedSerializer | None:
src/flask/sessions.py:337:        s = self.get_signing_serializer(app)
src/flask/sessions.py:386:        val = self.get_signing_serializer(app).dumps(dict(session))  # type: ignore[union-attr]
src/flask/testing.py:164:            sess = app.session_interface.open_session(app, ctx.request)
src/flask/testing.py:176:            app.session_interface.save_session(app, sess, resp)
```

The method's callers, `open_session` and `save_session`, are reached through the `session_interface` attribute, a receiver whose class the index does not infer. The `hint` searches the class-qualified name, which `tests/` does not contain.

| Command                                 | Wall time (ms) | Output (bytes) | Answer                                        |
| --------------------------------------- | -------------- | -------------- | --------------------------------------------- |
| `test-impact flask.cli::find_best_app`  | 136 (132–143)  | 1,015          | `tests/test_cli.py`                           |
| `rg -l find_best_app tests`             | 8 (7–9)        | 18             | `tests/test_cli.py`                           |
| `test-impact flask.json.tag`            | 131 (128–148)  | 5,105          | 45 entries: the whole suite plus 18 non-tests |
| `rg -l` direct references to `json.tag` | 10 (9–11)      | 23             | `tests/test_json_tag.py`                      |
| `test-impact …get_signing_serializer`   | 139 (132–147)  | 1,037          | 0 files                                       |
| `rg -l get_signing_serializer tests`    | 9 (9–10)       | 0              | 0 files (exit 1)                              |

Verdict: a tie on the function, and no useful selection from either tool on the spine module or the attribute-reached method.

## Where text search was as good or better

- **Speed:** on 83 files every timed `rg` command finished in 7 to 12 ms. Every timed `codemap-py query` took 128 to 153 ms, and the index build took about 0.4 s.
- **Module importers:** the same 17-module answer, once the search pattern covered relative imports.
- **Non-Python callers:** Jinja templates name `url_for` on 18 lines, and only text search sees them.
- **Method calls on a receiver returned by a call:** text search found 6 caller functions of `ScriptInfo.load_app`. codemap-py found 2 of them and still reported `query_complete: true`.
- **Direct test references:** text search gave the same single file for `find_best_app`.

codemap-py did better on two things in this run:

- It answered the first question correctly even where the naive search missed 12 of 17 importers.
- It returned function-level callers and multi-level walks in one command, with no definitions, comments or docstrings mixed in.

## Issues observed in 0.46.3

- **Fixed in the 0.47.0 rerun.** The original `pytest_cmd` for `flask.json.tag` named 18 entries that are not `test_*.py` files, among them a fixture that raises `ImportError` on import.
    - The skill documentation calls the command ready to run, but the same mechanism stopped a synthetic run at collection.
    - The Flask command was not executed.
- **Search hints use a spelling call sites never contain.**
    - For a method target, the `hint` in the `index` block searches the class-qualified name (`ScriptInfo.load_app`, `SecureCookieSessionInterface.get_signing_serializer`). Run with `grep` in the clone, it matched no source file.
    - For a module target it searches the last name segment (`tag`), which matched 14 lines under `tests/`.
- **A partial caller list carries no usable cue.**
    - Missing callers whose receiver comes from a return value or an attribute is a documented limit.
    - But when some callers are found, the answer still says `query_complete: true` and offers only the hint above.
    - The documented zero-caller hint does not fire, because the count is not zero.
