# Changelog

## 0.1.0

- Run GPU and TPU jobs on Google Colab in Claude Code or Codex without a browser session.
- Approve uploads and spend before a runtime is used. The run skills and agent handoff renew a failed approval at most once per step and use `--auto` for automatically chosen runs.
- After approval, run the job, downloads and release in one resumable batch. Invalid output paths or missing approved setup are refused before allocation, and every failure prints a next action, on interrupts too.
- One gated call works on a run at a time. A competing call returns `LOCKED=1`, `HOLDER=` and `CHECK_CMD=` at once. After three held-back replies in a row from other holders, the skills run no `down`, report release as unverified and show the check command.
- A run belongs to the first state file that uses it. A second file gets `REFUSED=state-file`, a state file cannot be switched to another run (`REFUSED=state-run`), and `registry` is not accepted as a run name.
- Runtime release is verified. `RELEASE=` covers the whole run, and any `.json` entry in the active registry keeps it unverified whatever the entry holds. After checking assignments, you can remove an unreadable entry named for your run or matching no allocation name.
- A stop the helper owes (a runtime or unit limit, a changed environment, a hung job, the end of a batch) is sent even when saving a result fails or a local file cannot be read. The output then shows `WARN=`, and `UNSAVED=job:<id>` for a result or logs that could not be saved.
- Runtime minutes and units are capped per approval. Allocation time that cannot be read counts as the minutes cap reached, and nothing is allocated until the named path is fixed or removed.
- Each allocation gets its own name, so stopping a runtime by name cannot reach another checkout's runtime or an earlier attempt's.
- Uploads refuse a hard link to the run's local key, and an upload or job whose end was not seen keeps the runtime locked until it settles.
- Get setup and sign-in guidance from `/colab-session:setup`. With `COLAB_AUTH=adc`, every printed stop and check command carries `--auth adc`.
- A hook warns about each unresolved allocation: at session end in Claude Code, and at the end of a turn in Codex once you trust the hook (it needs Node.js).
- In Claude Code, each spawned agent gets a note on handing GPU work back to the lead.
