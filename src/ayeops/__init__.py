import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def running_version() -> str:
    try:
        return version("ayeops")
    except PackageNotFoundError:
        project = Path(__file__).parents[2] / "pyproject.toml"
        found: str = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]
        return found


__version__ = running_version()
