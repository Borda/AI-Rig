"""The setup walk says which providers are ready and prints the commands for the others, running none of them."""

from __future__ import annotations

from pathlib import Path

import pytest
from _jobs import cli, onboarding
from _jobs.model import JobsError
from _jobs_fakes import FakeClock, FakeDriver


class _Provider(FakeDriver):
    """A fake whose sign-in either works or fails with a text that must never be repeated."""

    signed_in = True

    def resources(self) -> list:
        if not self.signed_in:
            raise JobsError("token sk-do-not-repeat was refused")
        return []


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Give every provider a client and no sign-in; a test signs one in by adding its name."""
    ready: set[str] = set()

    def make(name: str, _run: object) -> _Provider:
        driver = _Provider()
        driver.signed_in = name in ready
        return driver

    monkeypatch.setattr(onboarding, "make", make)
    monkeypatch.setattr(onboarding.install_hint, "find_on_path", lambda _program: "/usr/bin/client")
    return ready


def _walk(answer: str | None = None, **flags: bool) -> tuple[str, list[str]]:
    """Run the walk and return what it printed and the prompts it put."""
    said: list[str] = []
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return answer or ""

    assert onboarding.run(lambda *_args, **_kwargs: None, said.append, None if answer is None else ask, **flags) == 0
    return "\n".join(said), asked


def test_chosen_providers_get_their_steps(providers: set[str]) -> None:
    """The checklist names every provider that is not ready; only the chosen ones are explained."""
    text, asked = _walk("1 3")

    assert len(asked) == 1
    assert "[ ] 2. RunPod" in text
    assert "=== Modal ===" in text
    assert "=== Vast.ai ===" in text
    assert "=== RunPod ===" not in text
    assert "vastai set api-key" in text
    assert "sk-do-not-repeat" not in text


def test_empty_answer_explains_nothing(providers: set[str]) -> None:
    """Pressing Enter changes nothing and prints no steps."""
    text, _ = _walk("")

    assert "Nothing chosen" in text
    assert "===" not in text


def test_ready_provider_left_out_of_checklist(providers: set[str]) -> None:
    """A provider already signed in is reported ready and not offered again."""
    providers.add("modal")

    text, _ = _walk("all")

    assert "PROVIDER=modal STATE=ready" in text
    assert "1. RunPod" in text
    assert "=== Modal ===" not in text


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param({"status_only": True}, id="status"),
        pytest.param({"if_needed": True}, id="if-needed"),
    ],
)
def test_no_question_when_setup_not_wanted(providers: set[str], flags: dict[str, bool]) -> None:
    """Asking for status, or for setup only when nothing works while one provider does, puts no question."""
    providers.add("vast")

    text, asked = _walk("all", **flags)

    assert asked == []
    assert "===" not in text


def test_without_terminal_every_pending_provider_explained(providers: set[str]) -> None:
    """With nobody to ask, the steps of each provider that is not ready are printed."""
    providers.add("modal")

    text, asked = _walk()

    assert asked == []
    assert "=== RunPod ===" in text
    assert "=== Vast.ai ===" in text


def test_missing_node_says_guard_is_off(providers: set[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Without Node.js the hooks cannot run, and setup says so even when every provider is ready."""
    providers.update(onboarding.CHOICES)
    monkeypatch.setattr(
        onboarding.install_hint, "find_on_path", lambda program: None if program == "node" else "/usr/bin/client"
    )
    monkeypatch.setattr(onboarding, "NODE_PLACES", ())

    text, asked = _walk("")

    assert asked == []
    assert "secret guard and the session hooks are off" in text


def test_node_outside_search_path_gives_no_warning(
    providers: set[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks also look in fixed places, so a Node.js found only there leaves them on."""
    providers.update(onboarding.CHOICES)
    monkeypatch.setattr(
        onboarding.install_hint, "find_on_path", lambda program: None if program == "node" else "/usr/bin/client"
    )
    node = tmp_path / "node"
    node.touch()
    monkeypatch.setattr(onboarding, "NODE_PLACES", (str(node),))

    text, _ = _walk("")

    assert "hooks are off" not in text


def test_missing_client_names_install_step(providers: set[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a client the walk says so and leads with the install step."""
    monkeypatch.setattr(onboarding.install_hint, "find_on_path", lambda _program: None)

    text, _ = _walk("2")

    assert "PROVIDER=runpod STATE=client not installed" in text
    assert "First install the client" in text


def test_init_command_asks_nothing_without_terminal(
    providers: set[str], tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent's shell is no terminal: the command prints states and never waits for an answer."""
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)

    context = cli.Context(
        cwd=tmp_path, environ={}, home=tmp_path, run=lambda *_a, **_k: None, clock=FakeClock().clock()
    )

    status = cli.run(["init", "--status"], context)

    assert status == 0
    assert capsys.readouterr().out.count("STATE=") == 3
