import pytest

from docs_index import __version__
from docs_index.cli import main


def test_version_is_set() -> None:
    assert __version__


def test_cli_runs() -> None:
    assert main([]) == 0


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out
