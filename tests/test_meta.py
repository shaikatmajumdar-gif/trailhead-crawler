import tomllib
from pathlib import Path

from trailhead_docs import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == __version__
    assert project["requires-python"] == ">=3.15"
    assert project["scripts"] == {"trailhead-docs": "trailhead_docs.cli:main"}
