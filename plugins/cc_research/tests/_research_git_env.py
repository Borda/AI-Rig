"""Keep fixture git repositories apart from the repository a surrounding hook or git call is running in.

The module name is plugin-specific because ``--import-mode=importlib`` tests share one ``sys.modules``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

#: Variables git exports to a hook (and honours in every child process); inherited by a fixture's ``git`` call, they
#: redirect it from the temp repository onto the caller's repository, where it can rewrite the index or refs.
GIT_REPO_ENV_KEYS = (
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)


def without_git_repo_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of ``env`` (default: the process environment) with the repository-selecting variables removed.

    Examples:
        >>> without_git_repo_env({"GIT_DIR": "/elsewhere/.git", "PATH": "/bin"})
        {'PATH': '/bin'}
    """
    source = os.environ if env is None else env
    return {key: value for key, value in source.items() if key not in GIT_REPO_ENV_KEYS}
