"""Provider replies are judged by their content; an unreadable or failed one is never an empty result."""

from __future__ import annotations

import base64
import contextlib
import gzip
import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from _jobs import files, install_hint, ledger
from _jobs.drivers import base, make, modal, remote, vast
from _jobs.model import JobsError, Listing, Refused, Resource, Spec, Transfer
from _jobs.remote import supervisor

_SPEC = Spec("airig-1800000000-abc123", "NVIDIA RTX A4000", 60, "echo hi\n", price_hour=0.2)


def _reply(out: str, status: int = 0, err: str = ""):
    return lambda argv, timeout, env: (status, out, err)


@pytest.mark.parametrize("provider", ["modal", "runpod", "vast"])
@pytest.mark.parametrize(
    ("out", "status"),
    [
        pytest.param("", 1, id="non-zero-exit"),
        pytest.param("Internal error", 0, id="not-json"),
        pytest.param('{"error": true}', 0, id="error-object"),
    ],
)
def test_bad_listing_raises(provider: str, out: str, status: int) -> None:
    """A listing that cannot be read must not look like an account with nothing running."""
    with pytest.raises(JobsError):
        make(provider, _reply(out, status)).resources()


def test_vast_failure_with_zero_exit_raises() -> None:
    """``vastai`` exits 0 on a failed request and reports it on stderr."""
    driver = make("vast", _reply("", 0, '{"error": true, "status_code": 401}'))

    with pytest.raises(JobsError):
        driver.stop("42")


def test_runpod_pod_removes_itself_at_its_deadline() -> None:
    """The start command carries the job, the exit marker and the self-removal at the name's deadline."""
    seen: list[list[str]] = []

    def _run(argv, timeout, env):
        seen.append(list(argv))
        return 0, json.dumps({"id": "pod1"}), ""

    assert make("runpod", _run).create(_SPEC) == "pod1"

    argv = seen[0]
    docker_args = argv[argv.index("--docker-args") + 1]
    program = gzip.decompress(base64.b64decode(re.search(r"echo (\S+) \|", docker_args).group(1))).decode("utf-8")
    assert argv[argv.index("--cloud-type") + 1] == "COMMUNITY"
    assert 'until airig_timeout 60 runpodctl remove pod "$RUNPOD_POD_ID"' in program
    assert "1800000000" in program
    assert "AIRIG_EXIT=" in program


def test_runpod_pod_billed_above_approved_price_is_refused() -> None:
    """The create call takes no ceiling, so the rented pod's own rate is what counts."""
    with pytest.raises(JobsError, match="above the approved"):
        make("runpod", _reply('{"costPerHr": 0.34}')).verify("pod-1", _SPEC)


def test_runpod_refuses_an_image_that_cannot_remove_itself() -> None:
    """Only RunPod images carry the CLI the watchdog needs."""
    spec = Spec(_SPEC.name, _SPEC.gpu, 60, "echo hi\n", image="ubuntu:22.04")

    with pytest.raises(JobsError, match="runpodctl"):
        make("runpod", _reply("{}")).create(spec)


def test_vast_refuses_an_offer_above_the_approved_price() -> None:
    """A price rise between the quote and the launch rents nothing."""
    calls: list[list[str]] = []

    def _run(argv, timeout, env):
        calls.append(list(argv))
        return 0, json.dumps([{"id": 7, "dph_total": 9.0}]), ""

    spec = Spec(_SPEC.name, "RTX_4090", 60, "echo hi\n", price_hour=0.3)

    with pytest.raises(JobsError, match="above the approved"):
        make("vast", _run).create(spec)

    assert not any("create" in argv for argv in calls)


def test_modal_price_without_the_gpu_key_is_unknown() -> None:
    """A rate table that lacks the GPU stops the job instead of costing it at zero."""
    driver = make("modal", _reply(json.dumps({"cpu_hour_cost": "0.05", "mem_gib_hour_cost": "0.01"})))

    with pytest.raises(JobsError, match="price unknown"):
        driver.price("T4")


@pytest.mark.parametrize(
    "platform",
    [pytest.param("darwin", id="macos"), pytest.param("linux", id="linux"), pytest.param("win32", id="windows")],
)
@pytest.mark.parametrize("provider", ["modal", "runpod", "vast"])
@mock.patch.object(install_hint, "find_on_path", new=lambda name: name if name in ("brew", "winget") else None)
def test_install_command_never_pipes_into_a_shell(platform: str, provider: str) -> None:
    """No route on any platform runs a downloaded script."""
    command = dict(line.split("=", 1) for line in install_hint.lines(provider, platform=platform))["INSTALL_CMD"]

    assert "|" not in command
    assert "curl" not in command


@pytest.mark.parametrize(
    "words",
    [
        pytest.param("There are no longer any instances available", id="none-left"),
        pytest.param(
            "This machine does not have the resources to deploy your pod. Please try a different machine",
            id="machine-full",
        ),
    ],
)
def test_runpod_capacity_refusal_names_cause_without_start_command(words: str) -> None:
    """A refused create says it was capacity, in a message a person can read."""
    reply = json.dumps({"error": f"failed to create pod: {words}", "code": "bad_request", "status": 400})
    driver = make("runpod", _reply("", status=1, err=reply))

    with pytest.raises(Refused) as error:
        driver.create(Spec("airig-1800000000-abc123", "gpu", 60, "echo " + "x" * 500))

    assert "CAUSE=capacity" in error.value.lines
    assert len(str(error.value)) < 500


def test_vast_takes_next_offer_when_cheapest_is_gone() -> None:
    """An offer taken between the quote and the create does not end the launch."""
    offers = json.dumps([{"id": 1, "dph_total": 0.05}, {"id": 2, "dph_total": 0.06}, {"id": 3, "dph_total": 0.07}])
    tried: list[str] = []

    def _run(argv, timeout, env):
        words = list(argv[argv.index("vastai") + 1 :])
        if words[:2] == ["search", "offers"]:
            return 0, offers, ""
        tried.append(words[2])
        if words[2] == "1":
            return 0, "", '{"error": true, "msg": "error 404/3603: no_such_ask"}'
        return 0, '{"new_contract": 77}', ""

    driver = make("vast", _run)

    created = driver.create(
        Spec("airig-1800000000-abc123", "RTX_3060", 60, "echo hi", price_hour=driver.price("RTX_3060"))
    )

    assert created == "77"
    assert tried == ["1", "2"]


def test_vast_result_frame_fits_its_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``vastai logs`` cuts long lines and keeps a limited tail; the largest result must survive both."""
    (tmp_path / "blob").write_bytes(os.urandom(vast.RESULT_MAX_BYTES - 2048))
    monkeypatch.chdir(tmp_path)
    stream = io.BytesIO()
    job = "airig-1800000000-abc123"

    supervisor.send_results(["blob"], supervisor.Log(stream, [], job), vast.RESULT_LINE, vast.RESULT_MAX_BYTES)

    lines = stream.getvalue().decode("utf-8").splitlines()
    assert max(map(len, lines)) < 500
    assert len(lines) < 1500
    written, _ = files.unpack("\n".join(lines) + "\n", tmp_path / "back", job)
    assert written == ["blob"]


def test_vast_job_output_naming_an_error_is_output() -> None:
    """What a job prints never decides whether reading its output worked."""
    output = '{"error": true}\nAIRIG_EXIT=0 airig-1800000000-abc123\n'

    assert make("vast", _reply(output)).logs("42") == output


@pytest.mark.parametrize("provider", ["modal", "runpod", "vast"])
def test_listing_that_is_no_list_raises(provider: str) -> None:
    """An empty object must not read as an account with nothing running."""
    with pytest.raises(JobsError, match="shape"):
        make(provider, _reply("{}")).resources()


@pytest.mark.parametrize(
    ("code", "expected"),
    [pytest.param(400, Refused, id="rejected"), pytest.param(408, JobsError, id="timed-out")],
)
def test_vast_rejected_create_is_refusal(code: int, expected: type[Exception]) -> None:
    """Only an answer that the server turned the request down proves that nothing was rented."""

    def run(argv, timeout, env):
        if "search" in argv:
            return 0, '[{"id": 7, "dph_total": 0.2}]', ""
        return 0, "", json.dumps({"error": True, "status_code": code, "msg": "no"})

    with pytest.raises(JobsError) as error:
        make("vast", run).create(Spec(_SPEC.name, "RTX_4090", 60, "echo hi\n", price_hour=0.2))

    assert type(error.value) is expected


@pytest.mark.parametrize("environment", [pytest.param("", id="unset"), pytest.param("staging", id="set")])
def test_modal_calls_keep_the_launch_environment(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    """A later shell's environment variable must not move calls away from where the job was rented."""
    monkeypatch.setenv("MODAL_PROFILE", "p")
    monkeypatch.setenv("MODAL_ENVIRONMENT", environment)
    scope = make("modal", _reply("")).scope()
    monkeypatch.setenv("MODAL_ENVIRONMENT", "later")
    seen: list[str | None] = []

    def keep(command, *, timeout, env, cwd):
        seen.append(env.get("MODAL_ENVIRONMENT"))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(base, "run_bounded", keep)

    base.run_cli([sys.executable], 5, scope)

    assert seen == [environment or None]


def test_vast_destroy_counts_only_when_client_confirms() -> None:
    """The client exits 0 for a refused delete; only its confirmation line says the server accepted it."""
    silent = make("vast", lambda argv, timeout, env: (0, "", ""))
    confirmed = make("vast", lambda argv, timeout, env: (0, "destroying instance 42.\n", ""))

    with pytest.raises(JobsError):
        silent.stop("42")
    confirmed.stop("42")


@pytest.mark.parametrize(
    ("out", "status"),
    [
        pytest.param("", 1, id="call-failed"),
        pytest.param("not json", 0, id="unreadable"),
        pytest.param("{}", 0, id="no-rate-field"),
        pytest.param('{"costPerHr": 0}', 0, id="zero"),
        pytest.param('{"costPerHr": -1}', 0, id="negative"),
        pytest.param('{"costPerHr": NaN}', 0, id="not-a-number"),
        pytest.param('{"costPerHr": Infinity}', 0, id="infinite"),
        pytest.param('{"costPerHr": true}', 0, id="flag"),
        pytest.param('{"costPerHr": "0.2"}', 0, id="text"),
    ],
)
def test_runpod_unconfirmed_rate_is_warning(out: str, status: int) -> None:
    """A pod whose price cannot be confirmed keeps running, and the launch says so."""
    assert make("runpod", _reply(out, status)).verify("pod1", _SPEC)


def test_runpod_approved_rate_gives_no_warning() -> None:
    """A rate at the approved price is confirmed, so the launch has nothing to say about it."""
    assert make("runpod", _reply('{"costPerHr": 0.2}')).verify("pod1", _SPEC) == []


@pytest.mark.parametrize("rate", ["0", "-1", "NaN", "Infinity", "true", "null"])
@pytest.mark.parametrize(
    ("provider", "gpu", "reply"),
    [
        pytest.param(
            "runpod", "g", '[{{"gpuId": "g", "communityCloud": true, "communityPricePerHr": {}}}]', id="runpod"
        ),
        pytest.param("vast", "RTX_4090", '[{{"id": 7, "dph_total": {}}}]', id="vast"),
        pytest.param(
            "modal", "T4", '{{"cpu_hour_cost": 1, "mem_gib_hour_cost": 1, "gpu_hour_cost_t4": {}}}', id="modal-gpu"
        ),
        pytest.param("modal", "", '{{"cpu_hour_cost": "0.05", "mem_gib_hour_cost": {}}}', id="modal-memory"),
    ],
)
def test_unusable_list_price_quotes_nothing(provider: str, gpu: str, reply: str, rate: str) -> None:
    """Only a finite rate above 0 prices a job; any other one stops the quote instead of making it look cheap."""
    with pytest.raises(JobsError):
        make(provider, _reply(reply.format(rate))).price(gpu)


def test_runpod_card_out_of_stock_keeps_its_price() -> None:
    """The plain list drops a card that has no stock this second; its price is still read, and a create says the
    rest."""
    row = {"gpuId": "g", "available": False, "communityCloud": True, "communityPricePerHr": 0.16}

    def run(argv, timeout, env):
        return 0, json.dumps([row] if "--include-unavailable" in argv else []), ""

    assert make("runpod", run).launch_price("g") == 0.16


def test_modal_price_adds_cores_and_memory_to_gpu() -> None:
    """Modal writes its rates as text; the price holds the GPU, both cores and all of the memory."""
    rates = {"cpu_hour_cost": "0.05", "mem_gib_hour_cost": "0.01", "gpu_hour_cost_t4": "0.54"}

    assert make("modal", _reply(json.dumps(rates))).price("T4") == pytest.approx(0.54 + 2 * 0.05 + 8 * 0.01)


@pytest.mark.parametrize(
    ("balance", "expected"),
    [
        pytest.param("5", 5.0, id="credit"),
        pytest.param("-0.5", -0.5, id="overdrawn"),
        pytest.param("NaN", None, id="not-a-number"),
        pytest.param("Infinity", None, id="infinite"),
    ],
)
def test_runpod_balance_is_finite_or_unknown(balance: str, expected: float | None) -> None:
    """A balance that compares false with every cost must not read as enough money."""
    assert make("runpod", _reply(f'{{"clientBalance": {balance}}}')).balance() == expected


@pytest.mark.parametrize(
    ("provider", "reply", "expected"),
    [
        pytest.param("runpod", {"id": "user_1", "email": "a@b.c", "clientBalance": 5}, "user_1", id="runpod"),
        pytest.param("vast", {"id": 663831, "ssh_key": "k", "email": "a@b.c"}, "663831", id="vast"),
        pytest.param("runpod", ["not", "an", "object"], "", id="runpod-wrong-shape"),
        pytest.param("vast", {"username": "u"}, "", id="vast-no-id"),
    ],
)
def test_account_is_id_alone(provider: str, reply: object, expected: str) -> None:
    """Only an id is read from the account reply; whatever else it holds is never kept."""
    driver = make(provider, lambda argv, timeout, env: (0, json.dumps(reply), ""))

    assert driver.account() == expected


def test_unreadable_account_is_empty() -> None:
    """A failed or unreadable account call says nothing instead of failing the launch."""
    assert make("runpod", lambda argv, timeout, env: (1, "", "no")).account() == ""
    assert make("vast", lambda argv, timeout, env: (0, "not json", "")).account() == ""


def test_absent_client_is_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A client that no folder on PATH holds is not installed."""
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(JobsError) as error:
        base.run_cli(["runpodctl", "user"], 5, {})

    assert error.value.lines == ("CAUSE=missing-cli",)


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(FileNotFoundError("cannot carry these arguments"), id="batch-launcher-refuses-argument"),
        pytest.param(PermissionError("denied"), id="not-runnable"),
        pytest.param(ValueError("embedded null byte"), id="argument-cannot-be-passed"),
    ],
)
@mock.patch.object(base, "find_on_path", autospec=True, return_value=sys.executable)
def test_installed_client_failing_to_start_is_not_missing(
    find_on_path: mock.Mock, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """An installed provider that could not be asked is never skipped as one that is not installed."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(base, "program_command", refuse)

    with pytest.raises(JobsError) as error:
        base.run_cli(["modal", "app", "list"], 5, {})

    assert error.value.lines == ("CAUSE=transport",)


def test_client_with_lost_interpreter_is_not_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A client is still installed when the program that runs it is gone, though starting it says "no such file"."""
    # On Windows the same state is a program file the system cannot load.
    client = tmp_path / ("runpodctl.exe" if os.name == "nt" else "runpodctl")
    client.write_text("#!/no/such/interpreter\n", encoding="utf-8")
    client.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(JobsError) as error:
        base.run_cli(["runpodctl", "user"], 5, {})

    assert error.value.lines == ("CAUSE=transport",)


#: A stand-in for a provider's client: it says where it runs, what lies there and where a module would come from.
_LOOK = (
    "import importlib.util, json, os; found = importlib.util.find_spec('aiohttp'); "
    "print(json.dumps({'cwd': os.getcwd(), 'files': os.listdir(), 'aiohttp': str(found and found.origin)}))"
)


class TestClientFolder:
    """Where a provider's client starts: never where the caller stands, whose files a Python client would import."""

    @pytest.fixture
    def checkout(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Stand in a checkout that holds a module named like one a client imports."""
        folder = tmp_path / "caller-checkout"
        folder.mkdir()
        (folder / "aiohttp.py").write_text("raise SystemExit('code of the checkout ran')\n", encoding="utf-8")
        monkeypatch.chdir(folder)
        return folder

    @pytest.fixture
    def clients(self, user_home: Path) -> Path:
        """Name the folder of the user's own that holds the clients' folders."""
        return ledger.state_root(user_home, os.name) / base.CLIENTS

    @pytest.mark.parametrize("python_path", ["", ".", "{checkout}"])
    def test_module_of_checkout_stays_out_of_reach(
        self, checkout: Path, clients: Path, monkeypatch: pytest.MonkeyPatch, python_path: str
    ) -> None:
        """A client sees an empty folder of the user's own, also when the shell's Python path names the checkout."""
        monkeypatch.setenv("PYTHONPATH", python_path.format(checkout=checkout))

        status, out, err = base.run_cli([sys.executable, "-c", _LOOK], 60, {})

        assert (status, err) == (0, "")
        assert checkout.name not in out
        assert json.loads(out)["files"] == []
        assert Path(json.loads(out)["cwd"]).parent.samefile(clients)

    @pytest.mark.usefixtures("checkout")
    def test_each_call_gets_new_folder_and_leaves_none(self, clients: Path) -> None:
        """What one client writes is not there for the next one."""
        first, second = (json.loads(base.run_cli([sys.executable, "-c", _LOOK], 60, {})[1])["cwd"] for _ in range(2))

        assert first != second
        assert list(clients.iterdir()) == []

    @mock.patch.object(
        base.tempfile, "TemporaryDirectory", autospec=True, side_effect=OSError(28, "No space left on device")
    )
    def test_full_disk_still_reaches_provider(self, new_folder: mock.Mock, checkout: Path) -> None:
        """A machine is stopped although no new folder can be made, and still not from the caller's folder."""
        status, out, _ = base.run_cli([sys.executable, "-c", _LOOK], 60, {})

        new_folder.assert_called_once()
        assert status == 0
        assert checkout.name not in out

    @pytest.mark.usefixtures("checkout")
    @mock.patch.object(modal.tempfile, "tempdir", new=os.curdir)
    def test_modal_launch_names_every_path_absolutely(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A client that starts elsewhere finds the launch files even when this shell's temporary folder is relative."""
        monkeypatch.setenv("MODAL_CONFIG_PATH", "m.toml")
        seen: list[str] = []

        def run(argv, timeout, env):
            seen.extend([argv[-1], env["AIRIG_PROGRAM"], env["AIRIG_ARCHIVE"], env["MODAL_CONFIG_PATH"]])
            raise JobsError("stop here")

        with pytest.raises(JobsError, match="stop here"):
            make("modal", run).create(Spec(_SPEC.name, "T4", 60, "echo hi\n", archive=b"x"))

        assert [os.path.isabs(path) for path in seen] == [True] * 4


@pytest.mark.parametrize(
    ("output", "never", "started"),
    [
        pytest.param("Error response from daemon: No such container: C.123\n", True, False, id="no-container"),
        pytest.param("Error response from daemon: is not running\n", False, False, id="other-host-error"),
        pytest.param(
            "AIRIG_STARTED airig-1-ab\nError response from daemon: No such container: C.123\n",
            False,
            True,
            id="printed-by-job",
        ),
        pytest.param(
            "Error response from daemon: No such container: C.123\nretry later\n",
            False,
            False,
            id="two-line-host-error",
        ),
        pytest.param("Instance is not ready\n", False, False, id="unknown-provider-text"),
        pytest.param("{'success': False, 'msg': 'loading'}\n", False, False, id="printed-reply"),
        pytest.param("AIRIG_EXIT=127 airig-1-ab\n", False, True, id="ended-at-once"),
        pytest.param("Error response from daemon: No such container: C.99\n", False, False, id="other-container"),
        pytest.param("", False, False, id="silent"),
    ],
)
def test_vast_names_machine_without_container(output: str, never: bool, started: bool) -> None:
    """The host's answer for this machine means no container, the job's own line a start; other texts mean neither."""
    driver = make("vast", _reply(output))

    logs = driver.logs("123")

    assert logs == output
    assert driver.never_started(logs) is never
    assert driver.started(logs) is started


_PULL_FAILED = "error creating container: Error response from daemon: lookup registry-1.docker.io: server misbehaving"
_IMAGE_REFUSED = "IMAGE_AUTH_ERROR:unauthorized to use image runpod/x:0.0.0"
_DAEMON_FAILED = "Error response from daemon: lookup registry-1.docker.io: server misbehaving"


@pytest.mark.parametrize(
    ("lines", "never", "started"),
    [
        pytest.param(
            [("system", "create container runpod/x"), ("system", _PULL_FAILED)], True, False, id="image-pull-fails"
        ),
        pytest.param([("system", _DAEMON_FAILED)], True, False, id="daemon-fails"),
        pytest.param(
            [("system", _PULL_FAILED), ("system", "create container runpod/x")] * 40,
            True,
            False,
            id="tries-again-and-again",
        ),
        pytest.param(
            [
                ("system", "create container runpod/x"),
                ("system", "start container for runpod/x: begin"),
                ("system", _DAEMON_FAILED),
            ],
            False,
            False,
            id="error-after-start",
        ),
        pytest.param(
            [
                ("container", "AIRIG_STARTED airig-1-ab"),
                ("container", f"runpod has not started the container: {_PULL_FAILED}"),
            ],
            False,
            True,
            id="job-prints-it",
        ),
        pytest.param(
            [("system", _PULL_FAILED), ("system", "start container for runpod/x: begin")], False, False, id="recovered"
        ),
        pytest.param(
            [("system", _PULL_FAILED), ("container", "AIRIG_STARTED airig-1-ab"), ("system", _PULL_FAILED)],
            False,
            True,
            id="has-output",
        ),
        pytest.param([("system", "create container runpod/x")], False, False, id="still-trying"),
        pytest.param([("system", _IMAGE_REFUSED)], True, False, id="image-refused"),
        pytest.param([], False, False, id="no-lines"),
    ],
)
def test_runpod_names_pod_without_container(lines: list, never: bool, started: bool) -> None:
    """A failure to make the container stands until a start follows it; only the job's own first line proves a start."""
    driver = make("runpod", _reply("\n".join(json.dumps({"source": who, "line": text}) for who, text in lines)))

    logs = driver.logs("pod1")

    assert driver.never_started(logs) is never
    assert driver.started(logs) is started
    printed = "".join(f"{text}\n" for who, text in lines if who == "container")
    assert "runpod has not started the container" in logs if never else logs == printed


@pytest.mark.parametrize(
    ("who", "text", "refused"),
    [
        pytest.param("system", _IMAGE_REFUSED, True, id="not-allowed"),
        pytest.param("system", "error creating container: manifest unknown", True, id="no-such-tag"),
        pytest.param("system", _PULL_FAILED, False, id="passing-network-fault"),
        pytest.param("container", _IMAGE_REFUSED, False, id="printed-by-job"),
    ],
)
def test_runpod_tells_unobtainable_image_from_passing_fault(who: str, text: str, refused: bool) -> None:
    """Only the host's own word that the image cannot be had ends the wait; a network fault may pass."""
    driver = make("runpod", _reply(json.dumps({"source": who, "line": text})))

    assert driver.refused_image(driver.logs("pod1")) is refused


@pytest.mark.parametrize(
    ("row", "price", "tier"),
    [
        pytest.param({"communityCloud": True, "communityPricePerHr": 0.3}, 0.3, "community cloud", id="community"),
        pytest.param({"communityCloud": False, "communityPricePerHr": None}, 0.7, "secure cloud", id="secure-only"),
    ],
)
def test_runpod_prices_and_rents_in_same_cloud(row: dict, price: float, tier: str) -> None:
    """A card the community cloud lacks is priced in the secure one, and the pod is asked for where it was priced."""
    listed = [{"gpuId": "g", "secureCloud": True, "securePricePerHr": 0.7, **row}]
    asked: list[list[str]] = []

    def run(argv, timeout, env):
        asked.append(list(argv))
        return 0, json.dumps(listed if "gpu" in argv else {"id": "pod1"}), ""

    driver = make("runpod", run)

    assert (driver.price("g"), driver.tier) == (price, tier)
    driver.create(Spec(_SPEC.name, "g", 60, "echo hi\n", price_hour=price, tier=driver.tier))
    assert asked[-1][asked[-1].index("--cloud-type") + 1] == tier.split()[0].upper()


@pytest.mark.parametrize("gpu", ["RTX-PRO-6000", "B300", "A10", "A100-40GB"])
def test_modal_quotes_documented_card(gpu: str) -> None:
    """A card Modal documents has a price here too."""
    rates = {"cpu_hour_cost": 1, "mem_gib_hour_cost": 1, modal.GPUS[gpu]: 2}

    assert make("modal", _reply(json.dumps(rates))).price(gpu) == 12


def test_unknown_modal_card_is_not_called_absent() -> None:
    """The plugin's own list can lag behind Modal's, and the refusal says whose list it is."""
    with pytest.raises(JobsError, match="this plugin knows no modal GPU"):
        make("modal", _reply("{}")).price("Z9")


@pytest.mark.parametrize(
    ("reply", "balance", "tops_up"),
    [
        pytest.param({"credit": 4.5, "balance": 0, "autobill_threshold": None}, 4.5, False, id="credit-only"),
        pytest.param({"credit": 4.5, "autobill_threshold": 5}, 4.5, True, id="charged-again"),
        pytest.param({"credit": "4.5"}, None, None, id="text"),
        pytest.param({"credit": 4.5, "autobill_amount": "25.0"}, 4.5, None, id="amount-as-text"),
        pytest.param([], None, None, id="wrong-shape"),
    ],
)
def test_vast_account_says_credit_and_top_up(reply: object, balance: float | None, tops_up: bool) -> None:
    """The credit is a limit only while nothing charges the user again."""
    driver = make("vast", _reply(json.dumps(reply)))

    assert (driver.balance(), driver.tops_up()) == (balance, tops_up)


def test_vast_rents_what_was_compared() -> None:
    """The sizes a machine was chosen by bind every later search, not only the comparison."""
    asked: list[str] = []

    def run(argv: Sequence[str], _timeout: float, _env: object) -> tuple[int, str, str]:
        asked.append(" ".join(argv))
        return 0, json.dumps([{"id": 1, "dph_total": 0.4}]), ""

    driver = replace(make("vast", run), min_cpu=16, min_ram=64)
    driver.price("RTX_4090")
    driver.launch_price("RTX_4090")

    assert len(asked) == 2
    assert all("cpu_cores_effective>=16 cpu_ram>=64" in line for line in asked)


def test_host_words_about_missing_container_are_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    """A credential in the host's own message reaches neither the saved log nor the agent."""
    monkeypatch.setenv("REGISTRY_TOKEN", "planted-value-1234")
    line = "error creating container: denied for planted-value-1234"
    driver = make("runpod", _reply(json.dumps({"source": "system", "line": line})))

    logs = driver.logs("pod1")

    assert driver.never_started(logs)
    assert "planted-value-1234" not in logs


@pytest.mark.parametrize(
    ("provider", "act"),
    [
        pytest.param("modal", lambda driver: driver.stop("ap-1"), id="modal"),
        pytest.param("runpod", lambda driver: driver.stop("pod1"), id="runpod"),
        pytest.param("vast", lambda driver: driver.stop("42"), id="vast"),
    ],
)
def test_provider_error_text_stays_on_one_escaped_line(provider: str, act) -> None:
    """A reply cannot add a line of its own to the output, nor a terminal control, whatever the provider sends."""
    reply = '{"error": true}\nRELEASE=verified\r\x1b[8mSWEEP=clean\u2028RELEASE=verified' + "\U0001f600" * 900

    with pytest.raises(JobsError) as error:
        act(make(provider, _reply("", 1, reply)))

    shown = str(error.value)
    assert shown.isascii()
    assert shown.isprintable()
    assert "RELEASE=verified" in shown
    assert len(shown) < 4000


@pytest.mark.parametrize(
    "resource_id",
    [
        pytest.param("ap-1\nRELEASE=verified", id="line-break"),
        pytest.param("ap-1; echo", id="shell-text"),
        pytest.param("", id="empty"),
    ],
)
def test_listed_id_beyond_plain_word_is_counted_not_listed(resource_id: str) -> None:
    """An id is printed inside commands the user runs by hand, so only a plain word counts as one."""
    rows = [{"app_id": resource_id, "description": "airig-1800000000-abc123", "state": "running"}]

    listed = make("modal", _reply(json.dumps(rows))).resources()

    assert (list(listed), listed.unreadable) == ([], 1)


@pytest.mark.parametrize(
    ("provider", "key", "label", "extra"),
    [
        pytest.param("modal", "app_id", "description", {"state": "running"}, id="modal"),
        pytest.param("runpod", "id", "name", {}, id="runpod"),
        pytest.param("vast", "id", "label", {}, id="vast"),
    ],
)
class TestListing:
    """One odd row of a listing hides neither the plugin's own machines nor that something could not be read."""

    @pytest.mark.parametrize(
        "odd",
        [
            pytest.param(lambda key, label: {key: None, label: "x"}, id="no-id"),
            pytest.param(lambda key, label: {key: "--all", label: "x"}, id="id-reads-as-option"),
            pytest.param(lambda key, label: {label: "x"}, id="id-field-absent"),
            pytest.param(lambda key, label: {key: "p9", label: 7}, id="number-as-name"),
            pytest.param(lambda key, label: {key: "p9", label: 0}, id="zero-as-name"),
            pytest.param(lambda key, label: {key: "p9", label: []}, id="list-as-name"),
            pytest.param(lambda key, label: "text", id="row-is-text"),
            pytest.param(lambda key, label: None, id="row-is-null"),
        ],
    )
    def test_unreadable_row_is_counted_beside_others(
        self, provider: str, key: str, label: str, extra: dict[str, str], odd
    ) -> None:
        """The rows around an unreadable one are listed, and the count says that the listing is not whole."""
        row = odd(key, label)
        rows = [{**row, **extra} if isinstance(row, dict) else row, {key: "p1", label: _SPEC.name, **extra}]

        listed = make(provider, _reply(json.dumps(rows))).resources()

        assert (list(listed), listed.unreadable) == ([Resource("p1", _SPEC.name, True)], 1)

    def test_nameless_row_is_listed_and_whole(self, provider: str, key: str, label: str, extra: dict[str, str]) -> None:
        """A machine the user never named is somebody else's, not one that could not be read."""
        rows = [{key: "p9", label: None, **extra}]

        listed = make(provider, _reply(json.dumps(rows))).resources()

        assert (list(listed), listed.unreadable) == ([Resource("p9", "", True)], 0)

    def test_empty_account_lists_nothing_and_misses_nothing(
        self, provider: str, key: str, label: str, extra: dict[str, str]
    ) -> None:
        """Only an empty list from the provider reads as an account with nothing running."""
        listed = make(provider, _reply("[]")).resources()

        assert isinstance(listed, Listing)
        assert (list(listed), listed.unreadable) == ([], 0)


def test_modal_app_without_name_field_is_unreadable() -> None:
    """A listing whose name column went missing must not read as an account that holds only other people's apps."""
    listed = make("modal", _reply('[{"app_id": "ap-1", "state": "running"}]')).resources()

    assert (list(listed), listed.unreadable) == ([], 1)


def test_runpod_output_can_always_be_saved() -> None:
    """Half a character in a log line, which no file could be written with, is replaced and the rest is kept."""
    line = '{"source": "container", "line": "loss \\ud800 0.5"}\n'

    assert make("runpod", _reply(line)).logs("pod1").encode("utf-8") == b"loss ? 0.5\n"


@pytest.mark.parametrize(
    ("provider", "gpu", "option"),
    [
        pytest.param("runpod", "g", "--container-disk-in-gb", id="runpod"),
        pytest.param("vast", "RTX_4090", "--disk", id="vast"),
    ],
)
def test_rented_disk_has_size_named_to_user(provider: str, gpu: str, option: str) -> None:
    """The disk size the approval question can show is the one the machine is rented with."""
    asked: list[list[str]] = []

    def run(argv, timeout, env):
        asked.append(list(argv))
        return (
            (0, '[{"id": 7, "dph_total": 0.2}]', "") if "search" in argv else (0, '{"id": "p1", "new_contract": 7}', "")
        )

    driver = make(provider, run)

    driver.create(Spec(_SPEC.name, gpu, 60, "echo hi\n", price_hour=0.2))

    assert asked[-1][asked[-1].index(option) + 1] == str(driver.disk_gb)


@pytest.mark.parametrize(
    "row",
    [pytest.param({"id": "pod9", "name": None}, id="null-name"), pytest.param({"id": "pod9"}, id="no-name-field")],
)
def test_unnamed_runpod_pod_leaves_listing_readable(row: dict[str, object]) -> None:
    """A foreign pod without a name must not hide the plugin's own pod from its removal."""
    rows = [row, {"id": "pod1", "name": _SPEC.name}]

    listed = make("runpod", _reply(json.dumps(rows))).resources()

    assert [(item.id, item.name) for item in listed] == [("pod9", ""), ("pod1", _SPEC.name)]


_TOKENS_OFF = {"MODAL_TOKEN_ID": "", "MODAL_TOKEN_SECRET": ""}


@pytest.fixture
def modal_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a shell that names a Modal profile and neither an environment, a config file nor a token."""
    for name in modal.Modal.scope_keys:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MODAL_PROFILE", "p")


@pytest.mark.usefixtures("modal_shell")
def test_unset_modal_environment_is_pinned_by_name() -> None:
    """The environment the client uses now is recorded, so a later change of the default does not hide the job."""
    seen: list[dict[str, str]] = []

    def run(argv, timeout, env):
        seen.append(dict(env))
        return 0, json.dumps([{"name": "dev", "active": False}, {"name": "main", "active": True}]), ""

    driver = make("modal", run)

    scope = driver.scope()

    assert scope["MODAL_ENVIRONMENT"] == "main"
    assert driver.scope_note == ""
    # Asked under the profile recorded, never under a token of this shell.
    assert seen == [{"MODAL_PROFILE": "p", "MODAL_ENVIRONMENT": "", "MODAL_CONFIG_PATH": "", **_TOKENS_OFF}]


@pytest.mark.usefixtures("modal_shell")
@pytest.mark.parametrize(
    ("out", "status"),
    [
        pytest.param("[]", 0, id="none-listed"),
        pytest.param('[{"name": "dev", "active": false}]', 0, id="none-active"),
        pytest.param('[{"name": "a", "active": true}, {"name": "b", "active": true}]', 0, id="two-active"),
        pytest.param('[{"name": "a\\nb", "active": true}]', 0, id="name-with-line-break"),
        pytest.param('{"name": "main", "active": true}', 0, id="no-list"),
        pytest.param('["main"]', 0, id="rows-are-text"),
        pytest.param("not json", 0, id="not-json"),
        pytest.param("", 1, id="refused"),
    ],
)
def test_unnamed_modal_environment_is_said_in_scope_note(out: str, status: int) -> None:
    """When the client names no single environment the question says that the profile's default decides."""
    driver = make("modal", _reply(out, status))

    scope = driver.scope()

    assert scope["MODAL_ENVIRONMENT"] == ""
    assert "default environment" in driver.scope_note


@pytest.mark.usefixtures("modal_shell")
def test_modal_client_without_answer_is_no_unnamed_environment() -> None:
    """A client that did not run or answer in time stops the scope, so a hiccup never reads as another scope."""

    def silent(argv, timeout, env):
        raise JobsError("uvx did not answer within 90 s", "CAUSE=transport")

    with pytest.raises(JobsError) as error:
        make("modal", silent).scope()

    assert "CAUSE=transport" in error.value.lines


@pytest.mark.usefixtures("modal_shell")
def test_set_modal_environment_is_kept_without_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    """The user's own choice needs no provider call and no note."""
    monkeypatch.setenv("MODAL_ENVIRONMENT", "staging")
    calls: list[list[str]] = []
    driver = make("modal", lambda argv, timeout, env: (calls.append(list(argv)), (0, "", ""))[1])

    scope = driver.scope()

    assert (scope["MODAL_ENVIRONMENT"], driver.scope_note, calls) == ("staging", "", [])


@pytest.mark.usefixtures("modal_shell")
def test_relative_modal_config_is_recorded_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record used from another folder still names the config file the job was launched with."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MODAL_ENVIRONMENT", "main")
    monkeypatch.setenv("MODAL_CONFIG_PATH", os.path.join("tools", "m.toml"))

    recorded = Path(make("modal", _reply("")).scope()["MODAL_CONFIG_PATH"])

    assert recorded.is_absolute()
    assert recorded == tmp_path.resolve() / "tools" / "m.toml"


@pytest.mark.usefixtures("modal_shell")
@pytest.mark.parametrize(
    "act",
    [
        pytest.param(lambda driver: driver.price("T4"), id="price"),
        pytest.param(lambda driver: driver.resources(), id="listing"),
        pytest.param(lambda driver: driver.logs("ap-1"), id="logs"),
        pytest.param(lambda driver: driver.stop("ap-1"), id="stop"),
        pytest.param(lambda driver: driver.create(_SPEC), id="create"),
        pytest.param(lambda driver: driver.scope(), id="scope"),
    ],
)
def test_modal_call_never_uses_shell_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, act) -> None:
    """A token outranks every profile, so no call may take one along, whether or not a scope is pinned yet."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-1")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-1")
    monkeypatch.setenv("MODAL_CONFIG_PATH", "m.toml")
    seen: list[dict[str, str]] = []

    def run(argv, timeout, env):
        seen.append({key: value for key, value in env.items() if key in modal.Modal.scope_keys[2:]})
        raise JobsError("stop here", "CAUSE=transport")

    with pytest.raises(JobsError, match="stop here"):
        act(make("modal", run))

    assert seen == [{"MODAL_CONFIG_PATH": str(tmp_path.resolve() / "m.toml"), **_TOKENS_OFF}]


@pytest.mark.usefixtures("modal_shell")
def test_pinned_modal_driver_keeps_one_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """A price, a listing and the scope a launch records agree, although the shell's profile changes in between."""
    seen: list[dict[str, str]] = []

    def run(argv, timeout, env):
        seen.append(dict(env))
        return (0, "[]", "") if "list" in argv else (0, '{"cpu_hour_cost": 1, "mem_gib_hour_cost": 1}', "")

    pinned = make("modal", run).pin()
    seen.clear()
    monkeypatch.setenv("MODAL_PROFILE", "other")

    pinned.price("")
    pinned.resources()

    scope = {"MODAL_PROFILE": "p", "MODAL_ENVIRONMENT": "", "MODAL_CONFIG_PATH": "", **_TOKENS_OFF}
    assert seen == [scope, scope]
    assert pinned.scope() == scope
    # The note belongs to the scope, so the copy carries it into the question.
    assert "default environment" in pinned.scope_note


@pytest.mark.parametrize("environment", ["", "dev"])
def test_empty_modal_environment_of_shell_is_unset(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    """The client reads an empty variable as a choice, so it never gets one, whoever left it empty."""
    monkeypatch.setenv("MODAL_ENVIRONMENT", environment)
    look = "import os; print(os.environ.get('MODAL_ENVIRONMENT', 'unset'))"

    _, out, _ = base.run_cli([sys.executable, "-c", look], 60, {})

    assert out.strip() == (environment or "unset")


@pytest.mark.parametrize(
    ("owner", "broken"),
    [
        pytest.param(modal.tempfile, "TemporaryDirectory", id="no-folder"),
        pytest.param(Path, "write_bytes", id="file-not-written"),
    ],
)
def test_unwritable_modal_launch_files_rent_nothing(
    monkeypatch: pytest.MonkeyPatch, owner: object, broken: str
) -> None:
    """A full disk stops the launch before Modal is asked, so the approval it used can be given back."""
    calls: list[list[str]] = []

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(owner, broken, full)

    with pytest.raises(Refused, match="nothing was launched"):
        make("modal", lambda argv, timeout, env: (calls.append(list(argv)), (0, "[]", ""))[1]).create(_SPEC)

    assert calls == []


@pytest.mark.parametrize(
    ("provider", "gpu", "create"),
    [
        pytest.param("modal", "T4", "run", id="modal"),
        pytest.param("runpod", "g", "create", id="runpod"),
        pytest.param("vast", "RTX_4090", "create", id="vast"),
    ],
)
def test_unreadable_machine_program_rents_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, gpu: str, create: str
) -> None:
    """A plugin file that went missing stops the launch before the provider is asked for a machine."""
    calls: list[str] = []

    def run(argv, timeout, env):
        calls.extend(argv)
        return 0, '[{"id": 7, "dph_total": 0.2}]', ""

    monkeypatch.setattr(remote, "_SUPERVISOR", tmp_path / "gone.py")

    with pytest.raises(Refused, match="nothing was launched"):
        make(provider, run).create(Spec(_SPEC.name, gpu, 60, "echo hi\n", price_hour=0.2))

    assert create not in calls


def test_modal_profile_of_several_lines_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A notice printed beside the profile name must not become the recorded profile."""
    monkeypatch.delenv("MODAL_PROFILE", raising=False)

    with pytest.raises(JobsError, match="profile"):
        make("modal", _reply("a notice\nme\n")).scope()


@pytest.mark.parametrize(
    ("windows", "expected"),
    [
        pytest.param(False, "env -u MODAL_TOKEN_ID MODAL_PROFILE='it'\"'\"'s' {command}", id="posix"),
        pytest.param(
            True,
            'powershell -NoProfile -Command "Remove-Item -Path Env:MODAL_TOKEN_ID -ErrorAction SilentlyContinue; '
            "Set-Item -Path Env:MODAL_PROFILE -Value 'it''s'; {command}\"",
            id="powershell-child",
        ),
    ],
)
def test_modal_recovery_command_leaves_shell_unchanged(windows: bool, expected: str) -> None:
    """The variables a hand-run command needs are set for that command alone, on either kind of shell."""
    scope = {"MODAL_PROFILE": "it's", "MODAL_TOKEN_ID": ""}

    assert modal.addressed("modal app list", scope, windows) == expected.format(command="modal app list")


@pytest.mark.parametrize(
    ("path", "readable"),
    [
        pytest.param("C:\\Users\\Ji\u0159\u00ed B\\m.toml", True, id="drive-path"),
        pytest.param("\\\\server\\share\\m.toml", False, id="git-bash-halves-backslash"),
        pytest.param("C:\\$HOME\\m.toml", False, id="powershell-expands-dollar"),
        pytest.param("C:\\%TEMP%\\m.toml", False, id="cmd-expands-percent"),
        pytest.param("C:\\a`b\\m.toml", False, id="powershell-escapes-backtick"),
        pytest.param("C:\\a\u201db\\m.toml", False, id="powershell-quote"),
    ],
)
def test_windows_recovery_command_encodes_value_with_shell_syntax(path: str, readable: bool) -> None:
    """A value with a character that cmd.exe, PowerShell or Git Bash would change goes encoded, any other readable."""
    command = modal.addressed("modal app list", {"MODAL_CONFIG_PATH": path}, True)

    script = f"Set-Item -Path Env:MODAL_CONFIG_PATH -Value '{path}'; modal app list"
    plain, encoded = f'-Command "{script}"', base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    assert command == f"powershell -NoProfile {plain if readable else f'-EncodedCommand {encoded}'}"


@pytest.mark.usefixtures("modal_shell")
def test_unpinned_modal_recovery_command_drops_shell_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """The command the user pastes looks where the plugin's own listing looked, not where the shell's token leads."""
    plain = make("modal", _reply("")).list_command()
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-1")

    command = make("modal", _reply("")).list_command()

    assert plain.startswith("uvx ")
    assert command != plain
    assert "MODAL_TOKEN_ID" in command
    assert "ak-1" not in command


def test_runpod_copied_job_gets_reachable_pod() -> None:
    """Files copied over SSH need a public port, which only the secure cloud promises, and room on the disk."""
    calls = []

    def run(argv, timeout, env):
        calls.append(list(argv))
        row = {"gpuId": "g", "communityCloud": True, "communityPricePerHr": 0.2}
        row.update(secureCloud=True, securePricePerHr=0.4)
        return 0, json.dumps([row] if argv[1] == "gpu" else {"id": "p1"}), ""

    driver = replace(make("runpod", run), direct=True, room_gb=45)
    way = Transfer("ssh-ed25519 " + "A" * 68)

    price = driver.price("g")
    driver.create(replace(_SPEC, tier=driver.tier, transfer=way, disk_gb=45))

    created = calls[-1]
    assert (price, driver.tier) == (0.4, "secure cloud")
    assert created[created.index("--cloud-type") + 1] == "SECURE"
    assert created[created.index("--ports") + 1] == "22/tcp"
    assert created[created.index("--container-disk-in-gb") + 1] == "45"
    # RunPod's own server would let every key of the account in.
    assert "--ssh=false" in created


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param({"ssh": {"ip": "203.0.113.7", "port": 40022}}, ("203.0.113.7", 40022), id="mapped"),
        pytest.param({"ssh": {"error": "not ready"}}, None, id="not-yet"),
        pytest.param([], None, id="odd"),
    ],
)
def test_runpod_endpoint_is_known_once_mapped(reply: object, expected: tuple[str, int] | None) -> None:
    """Until a port is mapped there is no address, whatever the reply says instead."""
    assert make("runpod", _reply(json.dumps(reply))).endpoint("p1") == expected


@pytest.mark.parametrize(
    ("ports", "expected"),
    [
        pytest.param({"22/tcp": [{"HostPort": "41234"}]}, ("203.0.113.7", 41234), id="mapped"),
        pytest.param({}, None, id="not-yet"),
        pytest.param(None, None, id="no-ports"),
    ],
)
def test_vast_endpoint_is_known_once_mapped(ports: object, expected: tuple[str, int] | None) -> None:
    """The host's own port for the machine's SSH port counts, not the proxy Vast.ai also names."""
    row = {"id": 7, "public_ipaddr": "203.0.113.7\n", "ssh_host": "ssh4.vast.ai", "ssh_port": 10001, "ports": ports}

    assert make("vast", _reply(json.dumps([{"id": 8}, row]))).endpoint("7") == expected


def test_vast_copied_job_asks_for_open_port_and_priced_traffic() -> None:
    """Quote, launch check and create all look at machines that can be reached, at the traffic price shown."""
    calls = []

    def run(argv, timeout, env):
        calls.append(list(argv))
        return 0, json.dumps([{"id": 5, "dph_total": 0.1}] if "search" in argv else {"new_contract": 9}), ""

    driver = replace(make("vast", run), direct=True, room_gb=45)

    driver.price("RTX_3060")
    driver.create(replace(_SPEC, gpu="RTX_3060", transfer=Transfer("ssh-ed25519 " + "A" * 68), disk_gb=45))

    searches = [call for call in calls if "search" in call]
    assert len(searches) == 2
    for call in searches:
        query = call[call.index("offers") + 1]
        assert "direct_port_count>=1" in query
        assert "inet_up_cost<=0.03 inet_down_cost<=0.03" in query
        assert call[call.index("--storage") + 1] == "45"
    created = calls[-1]
    assert created[created.index("--env") + 1] == "-p 22:22"
    assert created[created.index("--disk") + 1] == "45"
    assert "0.03 USD per GB" in driver.price_note
    assert make("vast", run).price_note == ""


def test_vast_offers_fit_default_image() -> None:
    """Every offer has a driver and a card that the default image can use, in a quote and in a comparison."""
    asked = []

    def run(argv: Sequence[str], *_args: object, **_kw: object) -> tuple[int, str, str]:
        asked.append(" ".join(argv))
        return 0, "[]", ""

    driver = make("vast", run)
    with contextlib.suppress(JobsError):
        driver.price("RTX_5090")
    driver.compared(12, 0, 0)

    assert len(asked) == 2
    assert all("cuda_vers>=12.8" in call and "compute_cap>=750" in call for call in asked)
    assert "cuda12.8" in driver.default_image


@pytest.mark.parametrize(
    ("reply", "workspace"),
    [
        pytest.param([{"name": "main", "workspace": "team", "active": True}], "team", id="active"),
        pytest.param(
            [{"name": "a", "workspace": "x", "active": True}, {"name": "main", "workspace": "y"}], "y", id="pinned"
        ),
        pytest.param([{"name": "b", "workspace": "x", "active": True}], "", id="profile-gone"),
        pytest.param({"error": "no"}, "", id="other-shape"),
    ],
)
def test_modal_account_is_workspace_of_profile(reply: object, workspace: str) -> None:
    """A profile whose token was replaced lists another workspace under the same name."""
    driver = replace(make("modal", _reply(json.dumps(reply))), pinned={"MODAL_PROFILE": "main"})

    assert driver.account() == workspace


def test_vast_asks_before_every_offer() -> None:
    """The approval can end between two offers, and the next one is then not taken."""
    offers = json.dumps([{"id": 1, "dph_total": 0.05}, {"id": 2, "dph_total": 0.06}])
    tried: list[str] = []

    def run(argv: Sequence[str], _timeout: float, _env: object) -> tuple[int, str, str]:
        words = list(argv[argv.index("vastai") + 1 :])
        if words[:2] == ["search", "offers"]:
            return 0, offers, ""
        tried.append(words[2])
        return 0, "", '{"error": true, "msg": "error 404/3603: no_such_ask"}'

    def go_ahead() -> None:
        if tried:
            raise Refused("the approval ended", "REFUSED=session-ended")

    driver = replace(make("vast", run), go_ahead=go_ahead)
    with pytest.raises(Refused, match="approval ended"):
        driver.create(Spec("airig-1800000000-abc123", "RTX_4090", 60, "true", price_hour=0.07))

    assert tried == ["1"]
