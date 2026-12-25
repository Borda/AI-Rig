"""Guard the JSON envelope example that the review skill hands to each reviewer."""

import json
from pathlib import Path

_TEMPLATES = Path(__file__).resolve().parents[2] / "skills/review/templates"


def test_compact_reviewer_envelope_retains_judgment_basis() -> None:
    """The returned envelope carries rationale and readiness reasons alongside its scoped ratings."""
    lines = (_TEMPLATES.parent / "SKILL.md").read_text(encoding="utf-8").splitlines()
    handoff = next(line for line in lines if line.startswith('> "Write your FULL findings'))
    example = handoff.split("compact JSON envelope", 1)[1].split("`", 2)[1]
    envelope = json.loads(example.replace('\\"', '"').replace('"findings":N', '"findings":0'))
    assert {
        "source_outcome",
        "source_rating",
        "rationale",
        "readiness",
        "readiness_reason",
        "coverage",
    } <= envelope.keys()
    assert envelope["rationale"]
    assert envelope["readiness_reason"]
