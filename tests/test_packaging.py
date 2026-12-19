"""What the release workflows (SES-38, Sayit's AET-57 adapted) rely on in pyproject.toml and in each other, and the
version the package says it is."""
import re
import tomllib
from pathlib import Path

import sayit_session

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]


def test_one_version_line_for_the_stamping_sed():
    """tag-development-rc.yml and release.yml rewrite `^version = ".*"$` with sed: it must match exactly one line."""
    lines = (ROOT / "pyproject.toml").read_text().splitlines()
    assert len([line for line in lines if re.fullmatch(r'version = ".*"', line)]) == 1


def test_the_built_files_are_named_as_release_yml_expects():
    assert PROJECT["name"] == "sayit-session"
    release = (WORKFLOWS / "release.yml").read_text()
    assert 'whl="dist/sayit_session-${NEXT_NO_V}-py3-none-any.whl"' in release
    assert 'sdist="dist/sayit_session-${NEXT_NO_V}.tar.gz"' in release
    assert "https://pypi.org/project/sayit-session/" in release


def test_the_python_floor_and_the_test_matrix_move_together():
    """requires-python's floor is the lowest Python tests.yml runs (a preview above the matrix is advisory)."""
    floor = PROJECT["requires-python"]
    assert floor.startswith(">=")
    matrix = re.search(r'python-version: \[([^\]]*)\]', (WORKFLOWS / "tests.yml").read_text()).group(1)
    versions = [v.strip().strip('"') for v in matrix.split(",")]
    assert min(versions, key=lambda v: tuple(map(int, v.split(".")))) == floor[2:]


def test_dev_builds_and_releases_use_the_same_tag_shapes():
    dev = (WORKFLOWS / "tag-development-rc.yml").read_text()
    cut = (WORKFLOWS / "cut-release.yml").read_text()
    assert 'DEV_VERSION="${BASE}-dev.${N}"' in dev
    assert 'branch="release/sprint-${NEXT}"' in cut
    assert r"^release/sprint-([0-9]+\.[0-9]+\.[0-9]+)$" in (WORKFLOWS / "release.yml").read_text()


def test_the_release_job_runs_in_the_environment_pypi_expects():
    """PyPI's trusted publisher for sayit-session names the environment pypi: the publishing job must run in it."""
    release = (WORKFLOWS / "release.yml").read_text()
    job = release[release.index("  release:"):]
    assert "\n    environment: pypi\n" in job[:job.index("    steps:")]
    assert "pypa/gh-action-pypi-publish@release/v1" in release and "id-token: write" in release


def test_the_wheel_carries_the_files_the_package_reads():
    """The models' instructions and the engines' services are package data: an installed copy has them."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["sayit_session"]
    for folder in ("prompts", "kokoro", "qwen"):
        assert any(pattern.startswith(folder + "/") for pattern in data), folder
    tests = (WORKFLOWS / "tests.yml").read_text()
    assert "qwen/qwen_service.py" in tests and "kokoro/kokoro_service.py" in tests


def test_the_version_is_the_checkouts():
    assert sayit_session.__version__ == PROJECT["version"]
