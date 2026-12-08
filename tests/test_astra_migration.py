from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest



ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("command", ["astra", "torii", "astra-netedit", "torii-netedit"])
def test_installed_commands_start(command: str) -> None:
    executable = Path(sys.executable).parent / (f"{command}.exe" if sys.platform == "win32" else command)
    result = subprocess.run([str(executable), "--help"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
