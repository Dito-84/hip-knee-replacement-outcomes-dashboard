"""The CI check that no real data is tracked (scripts/check_no_real_data.py), run in a scratch repo."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_no_real_data.py"
REAL_LOOKING = "Hospital,Patient\nGeneral Memorial,Jane Example\n"   # made up: no marker column


@pytest.fixture
def repo(tmp_path):
    """An empty git repo with the script and the guard it imports."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "outcomes").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts")
    shutil.copy(ROOT / "outcomes" / "synthetic_guard.py", tmp_path / "outcomes")
    (tmp_path / "outcomes" / "__init__.py").write_text("")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def run(repo, *names, content=REAL_LOOKING):
    for name in names:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return subprocess.run([sys.executable, "scripts/check_no_real_data.py"], cwd=repo,
                          capture_output=True, text=True)


@pytest.mark.parametrize("name", ["docs/real export.csv", "docs/export (1).csv", "docs/datos_año.csv",
                                  "docs/plain.csv"])
def test_a_real_looking_csv_fails_whatever_its_name(repo, name):
    # A space used to split the name into pieces that didn't exist, so the CSV was never checked
    result = run(repo, name)
    assert result.returncode == 1
    assert f"{name}: fails the synthetic-only guard" in result.stdout


def test_tab_separated_files_fail_anywhere(repo):
    result = run(repo, "notes/export.tsv", content="Hospital\tPatient\nGeneral Memorial\tJane Example\n")
    assert result.returncode == 1
    assert "notes/export.tsv: tab-separated data files are not allowed" in result.stdout


def test_a_clean_repo_passes(repo):
    result = run(repo, "docs/read me.md", content="Nothing to see.\n")
    assert result.returncode == 0, result.stdout
