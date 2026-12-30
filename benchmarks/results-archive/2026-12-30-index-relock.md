# Benchmark index relock to scanner generation 17 — 2026-12-30

Scanner generation 17 follows names bound by `from module import *` and annotations imported under `if TYPE_CHECKING:`. This record moves the frozen index locks from generation 16 to 17. The source commits are unchanged.

## Comparability: results before this relock were measured against an earlier index

A run after this relock queries a generation 17 graph, whose semantic digest differs from generation 16. A before/after comparison mixes the treatment effect with the index change; a comparison that must isolate the treatment re-measures the baseline arm at generation 17.

## Pins

Module counts are unchanged.

| Lock         | `module_count` | raw digest (generation 17)                                         | semantic digest (generation 17)                                    |
| ------------ | -------------: | ------------------------------------------------------------------ | ------------------------------------------------------------------ |
| `INDEX_LOCK` |            645 | `1b8d19570b4dd3e6a0a395b47c7002782b38fc0288d8eef5f9b22bd1c4aba628` | `59b29ec18062b296d108625917364c375862268bfa2f7ee0b7c700e8de5de7a0` |
| patch PT-01  |            646 | `d3fdf1839792da1ec300b1ddc61a08d482b2b372288ad69ce74c5064b7cf556b` | `807a568b1b2dc531f8192bffd37aca9c273c0e48eebf5dcb5c3da96c2876c398` |
| patch PT-02  |            646 | `1f0e55101fdc978dcdb86e8440d1c7981cd96337614a1b116408d3adc00c3d4c` | `3649141beeeed3e015218f06667c042b50ce8c3fb0e47d5ab564a142804959c3` |
| patch PT-03  |            646 | `ca3fc208c0c6fa632ff08e4d36ce06ae80be3fbfa0fd916606463ae1b0e51c94` | `0769b55f0cae2d7231c250b67f24492752ae6ed340b3fe2dffc57062bb3ab506` |
| patch PT-04  |            644 | `741b25e9ea57a811fac95c898b8ebfc0b9c6c9ee1a6ef86668c1ae0c11d09f25` | `6655a511993a56fcbd362e82b616421535e72ba25965ca1d4585d7aaac134fab` |
| patch PT-05  |            643 | `43478cde4df8d2587cf31e37850d575f5177e8430f2ee69900e86befeac3d7da` | `b4cc52927f96edaa327bb5c63e78ba8529a67b71844499eee883da26c15abec0` |

## How the hashes were captured

The capture script and steps in the [generation 16 record](2026-11-16-index-relock.md) were used unchanged, with `scanned_at` `2026-12-30T00:00:00+00:00`. Two captures were byte-identical. The preparer's contract, install, `--require-hash --verify` and `--prepare-patch-bundle` gates passed, and `benchmarks/tests` passed (3501 passed, 57 skipped).

## Preflight after the relock

All four `run-all.sh` dry runs printed the generation 17 contract and verified the index.

| Command            | Exit | Where it stopped                                               |
| ------------------ | ---: | -------------------------------------------------------------- |
| `claude --struct`  |    0 | completed                                                      |
| `claude --agentic` |    0 | completed                                                      |
| `codex --agentic`  |    2 | staged Codemap runtime did not start, after index verification |
| `codex --struct`   |    1 | same staged runtime error                                      |

The staged runtime copies `bin/codemap-py`, `bin/_exclusions.py`, the entry script and the `codemap_py` package, but not `bin/_path_executable.py`, which `codemap_py/_process.py` imports. Starting that file set without the Codex sandbox fails with `ModuleNotFoundError: No module named '_path_executable'`. This is not an index-pin mismatch and is not fixed here.
