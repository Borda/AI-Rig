# Contributing to AI-Rig

Thank you for looking at AI-Rig. The shortest useful contribution is one small, checkable change: a wrong sentence, a missing link, a broken setup step. This page shows that route first and puts the full maintainer rules after it.

## Change one thing

1. **Pick one symptom.** A good first issue names one symptom, the file that owns it, a way to see it, and a result that proves it fixed. Examples: a gallery page without a link back to its guide, a package missing from an install list, a setup step that describes the wrong default. None of these needs a paid account or an API key.
2. **Set up the Python checks once.** From the repository root of a fresh checkout run `uv sync --only-group test`. Run Python tests with `.venv/bin/python -m pytest -p no:xdist <paths>`, not a bare `pytest`. On native Windows use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.
3. **Run the check that owns your change.**
   - Documentation links: `.venv/bin/python -m pytest -p no:xdist tests/test_docs_links.py`.
   - Package and skill lists in the README, site home and `llms.txt`: `python3 scripts/check_doc_inventory.py`.
   - A plugin: its own tests, for example `.venv/bin/python -m pytest -p no:xdist plugins/<plugin>/tests`.
   - OpenCode Rig is a Node package: `make rig-check`, as described in its [development section](../plugins/opencode-rig/README.md#development).
4. **Check the rendered page for documentation changes.** The link tests use a sample site, so also open your edited link and the way back in the Markdown and in a built site: `uv run --only-group docs --python 3.12 mkdocs build --strict`. The build needs the native Cairo library for social cards; without it the build reports CairoSVG warnings that are not caused by your change, and the CI docs job runs it with Cairo.
5. **Run the formatters on your files.** `pre-commit run --files <the files you changed>`. Hooks that regenerate a file, such as a manifest of shell blocks, rewrite it for you; commit what they produce.
6. **Do not run `make sync-all`, `make sync-claude` or the other `sync` targets.** They install from the pushed GitHub remote, not from your working tree, and they can change your global Claude or Codex settings. They are for the maintainer.

Open a pull request with the symptom, the file you changed and the check you ran.

## What you do and what the maintainer does

| Step                                                | You                                                                                                                                      | Maintainer, when merging                                                                                |
| --------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| Change files under `plugins/<name>/`                | Edit the source and the plugin README for any public skill, agent, rule, hook, flag or limitation you change                             | Reviews the README against the change                                                                   |
| Changelog                                           | For a user-visible change, add a line under `## Unreleased` in that plugin's `CHANGELOG.md` saying what changed and what a user now sees | Consolidates the entries                                                                                |
| Version numbers                                     | Leave every version field as it is                                                                                                       | Sets one bump per plugin from its `## Unreleased` entries, in the same commit that renames that heading |
| Copies that must stay byte-identical across plugins | Edit the canonical file the hook names, then run `python plugins/cc_foundry/bin/propagate_shared.py --apply`                             | Re-checks the copies                                                                                    |
| Generated files and manifests                       | Commit what the pre-commit hooks regenerate                                                                                              | Regenerates and commits anything left stale                                                             |
| Publication                                         | Nothing                                                                                                                                  | Pushing, tagging and publishing stay with the maintainer                                                |

Documentation, tests and internal cleanups need no changelog entry and no version change.

## Platforms

AI-Rig runs on Linux, macOS and native Windows, and CI runs all three. If your change touches subprocess output, file writes, paths, environment variables, config locations or timeouts, think through the Windows case before you open the pull request: a green run on macOS does not cover it. The details are in [plugins/CLAUDE.md](../plugins/CLAUDE.md) under "Windows Failure Shapes".

## More detail

- [DEVELOPMENT.md](../DEVELOPMENT.md): repository layout, local loading and synchronization.
- [plugins/AGENTS.md](../plugins/AGENTS.md): the rules every plugin change follows, including versioning and changelog shape.
- [SECURITY.md](SECURITY.md): how to report a vulnerability.
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md): how we work together.

Questions, bug reports and design proposals are welcome as [GitHub issues](https://github.com/Borda/AI-Rig/issues/new/choose).
