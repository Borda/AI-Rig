"""Credential files in an include and keys in a command: both are refused before anything leaves this machine."""

from __future__ import annotations

import ast
from pathlib import Path

import colab_run
import pytest
from _colab import credentials
from _colab_fakes import DEFAULT_COMMANDS, PROFILE_CMD, Harness, git

#: A value made up for these tests; the outputs and files are searched for it.
_VALUE = "made-up-value-0123456789"
_HEX = "0123456789abcdef" * 2
_HF_TOKEN = "hf_" + "a" * 30
_GITHUB_TOKEN = "ghp_" + "d" * 36
_REQUEST = ("request", "--run", "demo", "--hw", "T4")

#: The plugin the name rules are copied from; it is absent when only this plugin is installed.
_JOBS_RUNNER = Path(__file__).resolve().parents[2] / "jobs-runner" / "bin" / "_jobs"


def _put(harness: Harness, name: str, text: str = f"TOKEN={_VALUE}\n") -> None:
    """Write one file of the checkout that Git does not track."""
    path = harness.repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _refused_include(outcome: colab_run.CliResult, name: str) -> bool:
    """Say whether a call was refused for one include file, naming it and what to do, and never what it holds."""
    return (
        (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "include")
        and f"include {name} is refused" in outcome.text
        and "Leave it out" in outcome.text
        and "once it is committed" in outcome.text
        and _VALUE not in outcome.text
    )


class TestInclude:
    """An include carries no credential file, whether it names the file or a folder that holds it."""

    @pytest.mark.parametrize("whole", [pytest.param(False, id="file"), pytest.param(True, id="folder")])
    @pytest.mark.parametrize(
        "name",
        [
            ".env",
            ".Env.Local",
            ".envrc",
            ".env-prod",
            ".env_prod",
            "prod.env",
            "secrets.env",
            "credentials.json",
            "kaggle.json",
            "id_rsa",
            "service.pem",
            ".npmrc",
            ".netrc",
            pytest.param(".env/prod", id="below-env-folder"),
            pytest.param("deep/.ENV/a/b.txt", id="deep-below-env-folder"),
            pytest.param(".aws/config", id="known-store"),
        ],
    )
    def test_refuses_credential_name(self, harness: Harness, name: str, whole: bool) -> None:
        """The file is named, and neither a request nor a question is written."""
        _put(harness, f"x/{name}")

        outcome = harness.call(*_REQUEST, *DEFAULT_COMMANDS, "--include", "x" if whole else f"x/{name}")

        assert _refused_include(outcome, f"x/{name}"), outcome.text
        assert not list((harness.repo / ".temp/colab/demo").glob("question-*.txt"))

    def test_refuses_file_starting_with_private_key(self, harness: Harness) -> None:
        """An ordinary name does not let a private key through."""
        _put(harness, "x/notes.txt", "-----BEGIN OPENSSH " + f"PRIVATE KEY-----\n{_VALUE}\n")

        outcome = harness.call(*_REQUEST, *DEFAULT_COMMANDS, "--include", "x")

        assert _refused_include(outcome, "x/notes.txt"), outcome.text

    @pytest.mark.parametrize("name", [".env.example", ".env.sample", ".env.template", ".env.dist", "tokenizer.json"])
    def test_accepts_template_and_ordinary_name(self, harness: Harness, name: str) -> None:
        """A template names variables without values, and a name that only resembles a credential is no credential."""
        _put(harness, f"x/{name}", "TOKEN=\n")

        assert harness.call(*_REQUEST, *DEFAULT_COMMANDS, "--include", "x").code == 0

    def test_file_put_in_after_approval_is_not_sent(self, harness: Harness) -> None:
        """An approved folder does not carry a credential file that appears in it later."""
        _put(harness, "x/data.txt", "rows\n")
        harness.ready("--include", "x")
        _put(harness, "x/credentials.json")

        outcome = harness.call("sync")

        assert _refused_include(outcome, "x/credentials.json"), outcome.text
        assert not any(_VALUE.encode() in data for data in harness.fake.remote.values())

    def test_git_folder_of_cloned_repository_stays_here(self, harness: Harness) -> None:
        """The settings of a repository cloned with a token in its address hold that token."""
        for settings in (".git/config", ".hg/hgrc"):
            _put(harness, f"x/lib/{settings}", f"url = https://me:{_VALUE}@example.invalid/lib\n")
        for name in ("HEAD", "config", "objects/pack", "refs/heads"):
            _put(harness, f"x/lib.git/{name}")
        _put(harness, "x/lib/code.py", "print()\n")
        harness.ready("--include", "x")

        outcome = harness.call("sync")

        assert outcome.code == 0, outcome.text
        assert not any(_VALUE.encode() in data for data in harness.fake.remote.values())
        assert any(name.endswith("/x/lib/code.py") for name in harness.fake.remote)

    @pytest.mark.parametrize("name", ["x/.git", "x/.git/config", "x/.HG/hgrc"])
    def test_refuses_settings_of_repository_named_themselves(self, harness: Harness, name: str) -> None:
        """Naming them does not send them either."""
        _put(harness, "x/.git/config")
        _put(harness, "x/.HG/hgrc")

        outcome = harness.call(*_REQUEST, *DEFAULT_COMMANDS, "--include", name)

        assert outcome.value("REFUSED") == "include", outcome.text
        assert not list((harness.repo / ".temp/colab/demo").glob("question-*.txt"))

    def test_committed_file_of_included_folder_goes_with_the_checkout(self, harness: Harness) -> None:
        """The way out that a refusal names works together with the folder, up to the run."""
        _put(harness, "x/tokens.json", "vocabulary\n")
        _put(harness, "x/data.txt", "rows\n")
        git(harness.repo, "add", "x/tokens.json")
        git(harness.repo, "commit", "-q", "-m", "vocabulary")
        harness.approve("--include", "x")

        outcome = harness.call("batch", "--command", PROFILE_CMD)

        assert outcome.code == 0, outcome.text
        sent = {name.partition("/repo/")[2]: data for name, data in harness.fake.remote.items()}
        assert (sent["x/tokens.json"], sent["x/data.txt"]) == (b"vocabulary\n", b"rows\n")

    @pytest.mark.parametrize("flags", [pytest.param((), id="commit"), pytest.param(("--worktree",), id="worktree")])
    def test_names_edits_of_included_folder_that_stay_here(self, harness: Harness, flags: tuple[str, ...]) -> None:
        """A tracked file goes as committed, which the include may hide; the working tree sends the edit itself."""
        _put(harness, "x/a.py", "committed\n")
        _put(harness, "x/same.py", "same\n")
        git(harness.repo, "add", "x")
        git(harness.repo, "commit", "-q", "-m", "x")
        _put(harness, "x/a.py", "edited\n")
        _put(harness, "x/data.txt", "rows\n")
        asked = harness.call(*_REQUEST, *DEFAULT_COMMANDS, "--include", "x", *flags)
        harness.answer(Path(asked.value("QUESTION")).read_text(encoding="utf-8"))

        sent = harness.call("batch", "--command", PROFILE_CMD, *flags)

        assert sent.code == 0, sent.text
        files = {name.partition("/repo/")[2]: data for name, data in harness.fake.remote.items()}
        assert files["x/a.py"] == (b"edited\n" if flags else b"committed\n")
        for outcome in (asked, sent):
            warned = [line for line in outcome.values("WARN") if "without the later edits" in line]
            assert [line.split(": ")[1].split(";")[0] for line in warned] == ([] if flags else ["x/a.py"])

    def test_new_batch_refuses_before_it_claims_kept_runtime(self, harness: Harness) -> None:
        """A credential file that appeared in an approved folder does not cost the user the runtime they keep."""
        _put(harness, "x/data.txt", "rows\n")
        harness.ready("--include", "x", "--keep-runtime")
        _put(harness, "x/credentials.json")

        outcome = harness.call("batch", "--command", PROFILE_CMD)

        assert _refused_include(outcome, "x/credentials.json"), outcome.text
        assert outcome.values("RELEASED") == []
        assert "airig-demo-1 is kept and bills" in outcome.value("WARN")
        assert harness.block()["runtime"] is not None

    def test_tracked_file_is_still_uploaded_and_named(self, harness: Harness) -> None:
        """What Git tracks is the user's choice: it goes as before, and the question names it."""
        _put(harness, "credentials.json")
        git(harness.repo, "add", "credentials.json")
        git(harness.repo, "commit", "-q", "-m", "tracked")

        harness.ready()

        assert harness.question_line("look secret") == "Tracked names that look secret: credentials.json."


class TestCommand:
    """A command that holds a key is refused before anything is written, and the key is not repeated."""

    @pytest.mark.parametrize(
        ("command", "value"),
        [
            pytest.param(f"HF_TOKEN={_HF_TOKEN} python t.py", _HF_TOKEN, id="hugging-face-token"),
            pytest.param(f"python t.py --key {_HF_TOKEN}", _HF_TOKEN, id="token-form-alone"),
            pytest.param(f"python t.py --api-key sk-{'b' * 40}", "b" * 40, id="credential-option"),
            pytest.param(f"python t.py --api-key={_VALUE}", _VALUE, id="credential-option-joined"),
            pytest.param(f"python t.py --token --db-password {_VALUE}", _VALUE, id="after-bare-option"),
            pytest.param(f"WANDB_API_KEY={'c' * 40} python t.py", "c" * 40, id="wandb-key"),
            pytest.param(f"ROBOFLOW_API_KEY='{_VALUE}' python t.py", _VALUE, id="quoted-value"),
            pytest.param(f"AWS_SECRET_ACCESS_KEY={'e' * 40} python t.py", "e" * 40, id="aws-key"),
            pytest.param(f"DB_PASS={_VALUE} python t.py", _VALUE, id="short-ending"),
            pytest.param("curl -H 'Authorization: Bearer abcdefghijk' x", "abcdefghijk", id="bearer"),
            pytest.param("curl x?access_token=abc", "=abc", id="access-token"),
            pytest.param(f"pip install git+https://{_GITHUB_TOKEN}@github.com/o/r", _GITHUB_TOKEN, id="github-url"),
            pytest.param(f"git clone https://user:{_VALUE}@example.invalid/r", _VALUE, id="password-in-url"),
            pytest.param(f'python -c \'os.environ["X_TOKEN"] = "{_VALUE}"\'', _VALUE, id="python-assignment"),
            pytest.param(f"wandb login --relogin {_HEX}", _HEX, id="sign-in-argument"),
            pytest.param(f"python -c \"wandb.login(key='{_HEX}')\"", _HEX, id="sign-in-call"),
            pytest.param("curl 'https://example.invalid/ds?key=MadeUpKey1'", "MadeUpKey1", id="download-link"),
            pytest.param(f'echo \'{{"username":"me","key":"{_HEX}"}}\' > k.json', _HEX, id="json-key"),
            pytest.param("DB_PASSWORD=correcthorse python t.py", "correcthorse", id="password-of-letters"),
            pytest.param("MINIO_SECRET_KEY=correcthorse python t.py", "correcthorse", id="secret-key-of-letters"),
            pytest.param("AWS_SECRET_ACCESS_KEY=correcthorse python t.py", "correcthorse", id="access-key-of-letters"),
            pytest.param("HTTP_AUTH=me:correcthorse python t.py", "correcthorse", id="user-and-password"),
            pytest.param("python t.py --credentials me:correcthorse", "correcthorse", id="credentials-flag"),
            pytest.param("sshpass -p 'blue-horse-Secret: abc12345' x", "blue-horse", id="word-inside-password"),
        ],
    )
    def test_refuses_key(self, harness: Harness, command: str, value: str) -> None:
        """The key would be stored, shown in the question and sent to the runtime."""
        outcome = harness.call(*_REQUEST, "--profile-cmd", command)

        assert (outcome.code, outcome.value("REFUSED")) == (colab_run.Exit.REFUSED, "secret-in-command"), outcome.text
        assert value not in outcome.text
        assert not (harness.repo / ".temp").exists()

    @pytest.mark.parametrize("flag", ["--metric-cmd", "--guard-cmd", "--setup-cmd", "--profile-cmd"])
    def test_refuses_key_in_every_kind_of_command(self, harness: Harness, flag: str) -> None:
        """Every approved command is stored and sent, not only the measured one."""
        outcome = harness.call(*_REQUEST, *DEFAULT_COMMANDS, flag, f"MY_SECRET={_VALUE} python t.py")

        assert outcome.value("REFUSED") == "secret-in-command", outcome.text
        kind = flag.removeprefix("--").removesuffix("-cmd")
        assert f"the {kind} command holds what looks like a key behind SECRET" in outcome.text

    @pytest.mark.parametrize(
        ("name", "stored"),
        [
            pytest.param("HF_TOKEN", _VALUE, id="credential-variable"),
            pytest.param("DB_URL", f"postgres://app:{_VALUE}@db/x", id="password-in-url-variable"),
        ],
    )
    def test_refuses_value_of_credential_variable(self, harness: Harness, name: str, stored: str) -> None:
        """The local shell expands ``"--key $HF_TOKEN"`` before the helper sees it; the variable is named instead."""
        harness.environ[name] = stored

        outcome = harness.call(*_REQUEST, "--profile-cmd", f"python t.py --key {_VALUE}")

        assert outcome.value("REFUSED") == "secret-in-command", outcome.text
        assert name in outcome.text
        assert "unset for this call" in outcome.text
        assert _VALUE not in outcome.text

    def test_accepts_setting_held_by_variable_named_like_credential(self, harness: Harness) -> None:
        """A place, this plugin's sign-in mode and a token count are no secrets."""
        harness.environ.update(SECRETS_DIR=str(harness.repo), COLAB_AUTH="oauth2", MAX_THINKING_TOKENS="128000")
        command = f"python {harness.repo}/t.py --auth oauth2 --max-length 128000"

        assert harness.call(*_REQUEST, "--profile-cmd", command).code == 0

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("HF_TOKEN=$HF_TOKEN python t.py", id="variable"),
            pytest.param('python t.py --api-key "$KEY"', id="quoted-variable"),
            pytest.param('bash -c "python t.py --api-key \\"\\$KEY\\""', id="escaped-variable"),
            pytest.param("HF_TOKEN=$(cat key.txt) python t.py", id="command-output"),
            pytest.param("HF_TOKEN= python train_model.py", id="empty"),
            pytest.param('curl -H "Authorization: Bearer $HF_TOKEN" x', id="bearer-variable"),
            pytest.param("git clone https://user:$GH_TOKEN@example.invalid/r", id="variable-in-url"),
            pytest.param("pip install git+ssh://git@github.com/o/r", id="user-in-url"),
            pytest.param("python -c 'login(token=os.environ[\"HF_TOKEN\"])'", id="python-lookup"),
            pytest.param("GOOGLE_APPLICATION_CREDENTIALS=/content/adc.json python t.py", id="path"),
            pytest.param("python t.py --token --verbose", id="option-without-value"),
            pytest.param("python t.py max_tokens=128 max_new_tokens=100000", id="token-count"),
            pytest.param("python t.py --tokenizer bert-base-uncased", id="tokenizer"),
            pytest.param("python t.py --eos_token endoftext pad_token=endoftext", id="text-marker"),
            pytest.param("TOKENIZERS_PARALLELISM=false python t.py", id="tokenizer-setting"),
            pytest.param("python t.py use_auth_token=True access_token=None", id="switch"),
            pytest.param('python t.py --pad-token "<|endoftext|>" --mask-token "[MASK]"', id="special-token"),
            pytest.param("python t.py --initializer_token=painting --stop-token endoftext", id="word"),
            pytest.param("python -c 'login(token=HF_TOKEN); next_token = logits_last'", id="name-in-program"),
            pytest.param("OPENAI_API_KEY=placeholder python t.py", id="local-server"),
            pytest.param("IMAGE_KEY=images python t.py --use_token data/train.csv", id="column-and-switch"),
            pytest.param("DB=postgresql://postgres:postgres@localhost/x python t.py", id="test-database"),
            pytest.param("GOOGLE_APPLICATION_CREDENTIALS=adc.json python t.py", id="file-name"),
            pytest.param("python -c 'sorted(rows, key=metric_at_50)' --sort key=val_map50_95", id="sort-key"),
            pytest.param("docker login registry2024.example.invalid", id="registry-name"),
            pytest.param("S3_KEY=checkpoints/imagenet/resnet/latest python t.py", id="long-path"),
            pytest.param("SORT_KEY=metric:accuracy python t.py --special-token bos:beginning", id="word-pairs"),
            pytest.param("python t.py sort_key=accuracy --cache-key accuracy", id="lookup-key"),
            pytest.param("python -m pytest tests/test_token.py -k 'secret or password'", id="words"),
        ],
    )
    def test_accepts_reference_and_ordinary_setting(self, harness: Harness, command: str) -> None:
        """Nothing here holds a key, and a refusal could not be overridden."""
        outcome = harness.call(*_REQUEST, "--profile-cmd", command)

        assert outcome.code == 0, outcome.text
        assert outcome.values("WARN") == []


def _pattern(path: Path, name: str) -> object:
    """Read what one module constant is built from, without importing the other plugin."""
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == name:
            return ast.literal_eval(node.value.args[0] if isinstance(node.value, ast.Call) else node.value)
    raise AssertionError(f"{path.name} has no constant {name}")


@pytest.mark.skipif(not _JOBS_RUNNER.is_dir(), reason="jobs-runner is not installed beside this plugin")
@pytest.mark.parametrize(
    ("module", "name"),
    [
        pytest.param("files.py", "_CREDENTIAL", id="file-names"),
        pytest.param("files.py", "_STORE", id="stores"),
        pytest.param("files.py", "_KEY_TEXT", id="private-key"),
        pytest.param("remote/supervisor.py", "CREDENTIAL_NAME", id="variable-names"),
        pytest.param("remote/supervisor.py", "URL_PASSWORD", id="password-in-url"),
        pytest.param("remote/supervisor.py", "MIN_SECRET", id="shortest-value"),
    ],
)
def test_rules_equal_jobs_runner_rules(module: str, name: str) -> None:
    """Each plugin installs alone, so the rules are copied; a file one of them holds back must not leave by the
    other."""
    assert _pattern(Path(credentials.__file__), name) == _pattern(_JOBS_RUNNER / module, name)
