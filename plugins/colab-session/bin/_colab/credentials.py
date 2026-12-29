"""What never leaves this machine: credential files in an include, and keys written into a command.

The Colab CLI alone holds credentials, so both are refused and no option overrides a refusal. The rules look at names
and forms. That is a speed bump against a mistake, not a proof: a key under an ordinary name, or in a form that is not
listed here, passes.

The first group of rules is copied from the ``jobs-runner`` plugin, since each plugin installs alone; a test keeps both
copies equal.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath

from .errors import Refused
from .text import visible_name

#: File names that hold credentials.
_CREDENTIAL = re.compile(
    r"(?i)^(\.env(rc)?([._-](?!(example|sample|template|dist)$).*)?|(?!(example|sample|template|dist)\.env$).+\.env"
    r"|[._]netrc|\.pypirc|\.npmrc|\.?pgpass(\.conf)?|\.my\.cnf|\.mylogin\.cnf"
    r"|\.git-credentials|\.gitcookies|kaggle\.json|client_secret.*\.json|service[-_]?account.*\.json"
    r"|\.?(credentials?|secrets?)(([._-](prod(uction)?|pre-?prod|dev(elopment)?|stag(e|ing)|test(ing)?|uat|sandbox|qa|ci"
    r"|local|live|private))?"
    r"\.(json|ini|toml|ya?ml|env))?|credentials\.tfrc\.json|\.terraformrc|(credentials|rootkey|.+_accesskeys)\.csv"
    r"|(google|gcp|gcloud|aws|azure)[-_]credentials\.json|token\.pickle|\.cdsapirc"
    r"|(auth|tokens?)\.json|token|stored_tokens|access_token|terraform\.tfstate(\..*)?|([^/]*\.auto|terraform)\.tfvars"
    r"|(.+[._-])?kubeconfig([_-][^.]+)?(\.(?!(.*\.)?(py|pyi|ipynb|go|rs|js|jsx|ts|tsx|java|kt|rb|php|c|h|cc|cpp|cs|sh|bash|zsh"
    r"|fish|ps1|bat|tf|lua|md|mdx|rst|txt|adoc|html|css|svg|png|tpl|tmpl|j2|example|sample|template|dist)$).*)?|\.dockercfg|\.dockerconfigjson"
    r"|pip\.(conf|ini)|rclone\.conf|clearml\.conf|\.comet\.config|\.s3cfg|\.boto|\.databrickscfg"
    r"|\.vault-token|\.vault_pass(\.txt)?|wg[0-9]+\.conf|.+\.ovpn"
    r"|id_(rsa|dsa|ecdsa|ed25519)(_sk)?(\.(?!pub$).*)?"
    r"|(?!debug\.keystore$).*\.(pem|key|p12|pfx|jks|keystore|kdbx|ppk)|\.modal\.toml|\.?vast_api_key"
    r"|application_default_credentials\.json)$"
)
#: Folders and files of provider key stores, wherever in a checkout they sit.
_STORE = re.compile(
    r"(?i)(^|/)(\.runpod|\.ssh|\.aws|\.azure|\.kube|\.gnupg|\.kaggle|\.snowflake|\.mc|\.dbt/profiles\.yml|\.envs"
    r"|\.ngc|\.oci|\.bluemix|\.aliyun|\.fly|\.netlify|\.railway|\.supabase|\.lambda_cloud|\.paperspace|sops/age"
    r"|\.beaker/config\.yml|\.docker/config\.json"
    r"|\.config/(vastai|gcloud|colab-cli|gh|glab-cli|hub|scw|doctl|roboflow|ultralytics)|(pypoetry/auth\.toml|helm/registry/config\.json)"
    r"|\.dvc/config\.local)($|/)"
)
#: The opening line of a private key.
_KEY_TEXT = re.compile(
    rb"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY|---- BEGIN SSH2 ENCRYPTED[ ]PRIVATE KEY|PuTTY-User-Key[-]File-"
)
#: Variable names whose values count as credentials, and the password inside a URL.
CREDENTIAL_NAME = re.compile(
    r"(?i)(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL|AUTH(?!OR(?!IZ))|COOKIE|DSN"
    r"|WEBHOOK|(_KEY|_PAT|_PASS|_PWD)$)"
)
URL_PASSWORD = re.compile(r"://[^/:@\s]*:([^/@\s]+)@")
#: Fewest characters of a value that count; a shorter one is in many ordinary texts.
MIN_SECRET = 6

#: A folder named like an env file: everything below it counts as one.
_ENV_FOLDER = re.compile(r"(?i)(^|/)\.env/")
#: How many bytes at the start of a file are searched for a private key.
_HEAD_BYTES = 4096

#: Variables of a shell this plugin runs in that are named like a credential and hold a setting.
_SETTING = re.compile(r"COLAB_AUTH=.*|\w*_TOKENS=\d*", re.DOTALL)

#: Keys that show what they are.
_TOKEN_FORM = re.compile(
    r"\b(?:hf_[A-Za-z0-9]{16,}|sk-(?:\w+-){0,2}\w{20,}|gh[a-z]_[A-Za-z0-9]{16,}|github_pat_\w{16,}|ya29\.[\w.-]+)"
)
#: A name in a command that a key stands behind. It has to end in the credential word: ``max_tokens``, ``--tokenizer``
#: and ``TOKENIZERS_PARALLELISM`` are settings. So is ``sort_key``, and the short endings count in capitals only.
#: Any value counts behind the first group; behind the second also stand markers, columns and names in a program, so
#: only what looks like a key counts (``_KEY_LIKE``).
_ANY_VALUE = r"(?:(?i:SECRETS?(?:[_-]?(?:ACCESS[_-]?)?KEY)?|PASSWORD|PASSWD)|_PASS|_PWD)"
_KEY_VALUE = r"(?:(?i:TOKEN|(?:API|ACCESS|PRIVATE)[_-]?KEY|CREDENTIALS?|COOKIE|DSN|WEBHOOK)|AUTH|_KEY|_PAT)"
#: What joins a name and its value in a shell, a program, a header or JSON. ``NAME= command`` sets an empty value.
_GIVES = r"(?:['\"]?\]?(?:=|\s+=\s+|:\s+)|['\"]:)"
_VALUE = r"(?:\\?['\"])?(?P<value>[^\s'\"&;|,)}]+)"
_ANY_GIVEN, _KEY_GIVEN = (
    re.compile(rf"(?:{name}{_GIVES}|--[\w.-]{{0,60}}{name}\s+(?!-)){_VALUE}") for name in (_ANY_VALUE, _KEY_VALUE)
)
#: A user name with a password. Behind any other name such a pair is a setting, as in ``SORT_KEY=metric:accuracy``.
_PAIR_GIVEN = re.compile(
    rf"(?:AUTH|(?i:CREDENTIALS?))(?:{_GIVES}|\s+)\\?['\"]?(?P<value>[^\s:/'\"]+:[^\s:/'\"]{{6,}})(?![^\s'\"&;|,)}}])"
)
#: Names that only ever have a key behind them, so a short value counts too.
_SIGN_IN = re.compile(
    rf"(?i:(?:access|refresh|(?<![a-z])id)_token{_GIVES}|Authorization['\"]?:\s*\w+\s+|\bBearer\s+(?=\S{{6}})){_VALUE}"
)
#: A key handed to a sign-in or a download link: ``wandb login <key>``, ``login(key='<key>')``, ``{"key":"<key>"}``.
_LOGIN = re.compile(
    r"\blogin(?:\s+(?:-\S+\s+)*|\(\s*)\\?['\"]?(?P<given>[A-Za-z0-9_-]{10,}(?![\w.-]))"
    r"|(?:(?<![\w-])|(?<=\s--))key['\"]?\s*[=:]\s*\\?['\"]?(?P<named>[A-Za-z0-9]{10,}(?![\w.-])|[\w-]{32,})"
)
#: The password inside a URL. One equal to the user name, as in ``postgres:postgres@``, belongs to a test server.
_SIGNED_URL = re.compile(r"://(?P<user>[^/:@\s]*):(?!(?P=user)@)(?P<value>[^/@\s]+)@")
#: What looks like a key: letters and digits mixed, or one long run. A word, a path or a name in a program is a setting.
_KEY_LIKE = re.compile(r"(?=.*[A-Za-z]).*\d|[\w+=-]{32,}\Z")
#: The credential word itself, all that a message repeats: the text around it may belong to the value.
_WORD = re.compile(rf"{_ANY_VALUE}|{_KEY_VALUE}")
#: What is no key although it stands behind such a name: a variable, the output of a command, a placeholder, a place, a
#: lookup in a program, an unset value.
_NO_KEY = re.compile(r"\\?[$`<{\[%=]|~?/|\.{1,2}/|[\w.]+[(\[]|(?i:none|null|true|false)\Z")


def check_include(path: str, data: bytes = b"") -> None:
    """Refuse one file of an include that holds credentials, by its name or by how its bytes start.

    Args:
        path: Path from the repository root, with ``/`` between its parts.
        data: The bytes of the file; without them only the name is judged, so a refused file is never opened.

    Raises:
        Refused: With ``REFUSED=include``.

    Examples:
        >>> check_include("app/.env.example")
        >>> check_include("app/prod.env")
        Traceback (most recent call last):
            ...
        _colab.errors.Refused: include app/prod.env is refused: the plugin sends no env files, keys or other \
credentials, and its name is one of them. Leave it out; one that holds no secret is sent once it is committed, \
which the user decides
    """
    if _CREDENTIAL.match(PurePosixPath(path).name) or _STORE.search(path) or _ENV_FOLDER.search(path):
        why = "its name is one of them"
    elif _KEY_TEXT.search(data[:_HEAD_BYTES]):
        why = "it starts with a private key"
    else:
        return
    raise Refused(
        f"include {visible_name(path)} is refused: the plugin sends no env files, keys or other credentials, and {why}. "
        "Leave it out; one that holds no secret is sent once it is committed, which the user decides",
        "REFUSED=include",
    )


def refuse_keys(commands: Mapping[str, Iterable[str]], environ: Mapping[str, str]) -> None:
    """Refuse commands that hold a key, without repeating it: they are stored, shown in the question and sent.

    Args:
        commands: The commands as they would run, by kind.
        environ: Variables of the calling shell, which expands ``"--key $HF_TOKEN"`` before the helper sees it.

    Raises:
        Refused: With ``REFUSED=secret-in-command``.

    Examples:
        >>> refuse_keys({"profile": ["HF_TOKEN=$HF_TOKEN python train.py max_tokens=128"]}, {})
        >>> refuse_keys({"setup": ["python train.py --password made-up-value"]}, {})
        Traceback (most recent call last):
            ...
        _colab.errors.Refused: the setup command holds what looks like a key behind password, and the plugin sends \
no secrets: take it out. A setting that is no key can be read from a file of the project instead
    """
    for kind, group in commands.items():
        for command in group:
            name = _variable_in(command, environ)
            place = _key_in(command) if name is None else None
            if name is None and place is None:
                continue
            what, instead = f"what looks like a key{place}", ""
            if name is not None:
                what = f"the value of the credential variable {visible_name(name)}"
                instead = ", or the variable be unset for this call"
            raise Refused(
                f"the {kind} command holds {what}, and the plugin sends no secrets: take it out. A setting that is no key "
                f"can be read from a file of the project instead{instead}",
                "REFUSED=secret-in-command",
            )


def _key_in(command: str) -> str | None:
    """Say where a command shows a key, as the end of a sentence without the key, or None when it shows none.

    Examples:
        >>> [_key_in(text) for text in ("DB_PASS=made-up-value", "DB_PASS=$PW", "--tokenizer bert-base")]
        [' behind _PASS', None, None]
        >>> [_key_in(text) for text in ("X_TOKEN=made-up-1", "--stop-token endoftext", "wandb login made-up-value-1")]
        [' behind TOKEN', None, ' in a sign-in']
    """
    if _TOKEN_FORM.search(command):
        return ""
    given = [*_ANY_GIVEN.finditer(command), *_PAIR_GIVEN.finditer(command)]
    given += [match for match in _KEY_GIVEN.finditer(command) if _KEY_LIKE.match(match["value"])]
    for match in given:
        if len(match["value"]) >= MIN_SECRET and not _NO_KEY.match(match["value"]):
            return f" behind {_WORD.search(match[0])[0]}"
    if any(len(m["value"]) >= MIN_SECRET and not _NO_KEY.match(m["value"]) for m in _SIGNED_URL.finditer(command)):
        return " in a URL"
    if any(not _NO_KEY.match(match["value"]) for match in _SIGN_IN.finditer(command)):
        return " in a sign-in"
    given = [match["given"] or match["named"] for match in _LOGIN.finditer(command)]
    return " in a sign-in" if any(map(_KEY_LIKE.match, given)) else None


def _variable_in(command: str, environ: Mapping[str, str]) -> str | None:
    """Return the name of a credential variable whose value a command holds, or None.

    Of any other variable only the password inside a URL counts.

    Examples:
        >>> _variable_in("psql -W made-up", {"DB_URL": "postgres://app:made-up@db/x"})
        'DB_URL'
        >>> _variable_in("train --max-length 128000", {"MAX_THINKING_TOKENS": "128000"})
    """
    for name, value in environ.items():
        parts = [match[1] for match in URL_PASSWORD.finditer(value)]
        if CREDENTIAL_NAME.search(name) and not _SETTING.fullmatch(f"{name}={value}"):
            parts += [part for part in (value.strip("\r\n"), *value.splitlines()) if not _is_path(part)]
        if any(len(part) >= MIN_SECRET and part in command for part in parts):
            return name
    return None


def _is_path(value: str) -> bool:
    """Say whether a value is a path that exists here: it names a place, never a secret."""
    if not (value.startswith(("/", "~", "./", ".\\")) or Path(value).is_absolute()):
        return False
    try:
        return Path(value).expanduser().exists()
    except (OSError, ValueError, RuntimeError):
        return False
