<!-- file: modality-dispatch.md — consumers: eda.md, training.md, inference.md, SKILL.md -->

## Modality-specific sample display — dispatch by `input_modality`

Use this dispatch wherever samples need showing (EDA Section 3, training sanity check, inference spot check). Pick matching branch; each is self-contained set of cells.

Load only the branch(es) matching the grounded `input_modality`: run only the mapped block(s) below, never the others (one block for a single modality, one per grounded part for `mixed`, none for `time-series`). Mapping: `image-2d` and `image` → `modality-image.md`; `image-3d` → `modality-image-3d.md`; `tabular` → `modality-tabular.md`; `point-cloud` → `modality-point-cloud.md`. `time-series` has no pre-built branch: build the display cells from the fact table. `mixed`: run the block of each grounded part.

## Contents

- `modality-image.md`: 2D image grids and dimension checks
- `modality-image-3d.md`: volumetric loading, three-plane viewer, and statistics
- `modality-tabular.md`: descriptive statistics, correlation, and target plots
- `modality-point-cloud.md`: bounded 3D point display

`image`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
cat "$PLUGIN_ROOT/skills/kaggle/modes/modality-image.md"  # timeout: 5000
```

`image-3d`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
cat "$PLUGIN_ROOT/skills/kaggle/modes/modality-image-3d.md"  # timeout: 5000
```

`tabular`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
cat "$PLUGIN_ROOT/skills/kaggle/modes/modality-tabular.md"  # timeout: 5000
```

`point-cloud`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
cat "$PLUGIN_ROOT/skills/kaggle/modes/modality-point-cloud.md"  # timeout: 5000
```
