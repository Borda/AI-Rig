"""The repository-wide guard refuses a shell ``-c`` script that Windows would cut."""

import subprocess

import pytest


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param(["-c"], id="plain"),
        pytest.param(["-eu", "-c"], id="after-flags"),
        pytest.param(["-lc"], id="combined"),
    ],
)
def test_long_shell_script_argument_is_refused_before_launch(flags: list[str]) -> None:
    """A launch that only the Windows legs would break fails on every OS, before any process starts."""
    with pytest.raises(ValueError, match="Windows cuts it"):
        subprocess.run(["bash", *flags, ":" * 9000], check=False, timeout=30)
