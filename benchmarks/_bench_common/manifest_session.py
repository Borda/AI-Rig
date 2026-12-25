"""Build the gitignored generated manifests that a pytest session needs.

Several collected modules read ``benchmarks/manifests/*.json`` at import time, so the build has to happen before
collection rather than in a fixture. ``benchmarks/conftest.py`` owns the hooks; this module owns the work so it stays
importable by its own tests.

The files stay in place afterwards. Sessions may overlap in one checkout, so none of them ever writes back older bytes
or deletes a manifest: another session could be reading it. Each builder replaces a file only with complete, freshly
built bytes, so a failed build, a killed session or two builds at the same moment leave no damaged file.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: Absolute path of the benchmarks directory that holds the manifest builder scripts.
BENCHMARKS_DIR = Path(__file__).resolve().parent.parent
#: Repository root, used as the working directory when the manifest builders run.
REPO_ROOT = BENCHMARKS_DIR.parent
#: Dependency order: codex-agentic hashes codex-integration.json, and both Codex builders
#: read provider-parity-methodology.json. Mirrors run-all.sh refresh_generated_manifests.
_MANIFEST_BUILDERS = (
    BENCHMARKS_DIR / "build-provider-parity-methodology-manifest.py",
    BENCHMARKS_DIR / "build-codex-integration-manifest.py",
    BENCHMARKS_DIR / "build-codex-agentic-manifest.py",
)
#: Generated manifest files that a session makes available.
_GENERATED_MANIFEST_PATHS = (
    BENCHMARKS_DIR / "manifests" / "provider-parity-methodology.json",
    BENCHMARKS_DIR / "manifests" / "codex-integration.json",
    BENCHMARKS_DIR / "manifests" / "codex-integration.md",
    BENCHMARKS_DIR / "manifests" / "codex-agentic.json",
    BENCHMARKS_DIR / "manifests" / "codex-agentic.md",
)
#: Seconds one builder may take. It hashes sources and builds packages; the limit only ends a hang.
_BUILDER_TIMEOUT_S = 600


@dataclass(frozen=True)
class GeneratedManifestArtifacts:
    """Paths made available by the deterministic manifest pre-collection build."""

    paths: tuple[Path, ...]
    generation_count: int
    build_error: str | None = None


def _generate_manifest_artifacts() -> None:
    """Generate the methodology, integration, and agentic manifests in dependency order."""
    for builder in _MANIFEST_BUILDERS:
        subprocess.run(  # noqa: S603 - argv list, no shell
            [sys.executable, str(builder)],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=_BUILDER_TIMEOUT_S,
        )


def start_session(session) -> None:
    """Generate manifests before test-module imports require their JSON payloads.

    A builder failure is recorded rather than raised: aborting the whole session with a
    ``UsageError`` made an unrelated generator defect look like a total collection failure.
    ``test_generated_manifest_session.py`` asserts the successful build explicitly, so the
    failure still surfaces as one attributable test.

    Args:
        session: Active pytest session whose config carries the recorded artifacts.
    """
    workerinput = getattr(session.config, "workerinput", None)
    if workerinput is not None:
        generation_count, build_error = workerinput["generated_manifest_result"]
        session.config._generated_manifest_artifacts = GeneratedManifestArtifacts(
            paths=_GENERATED_MANIFEST_PATHS,
            generation_count=generation_count,
            build_error=build_error,
        )
        return

    build_error: str | None = None
    try:
        _generate_manifest_artifacts()
    except subprocess.CalledProcessError as exc:
        build_error = (exc.stderr or exc.stdout or "").strip() or str(exc)
    except (subprocess.TimeoutExpired, OSError) as exc:
        build_error = str(exc)
    session.config._generated_manifest_artifacts = GeneratedManifestArtifacts(
        paths=_GENERATED_MANIFEST_PATHS,
        generation_count=0 if build_error else 1,
        build_error=build_error,
    )
