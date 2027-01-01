"""`packages` in the settings: a row per package in status and the report, and check --per-package."""

import json

import pytest
from conftest import CLAUDE_TRAILER

from grokmap.cli import main
from grokmap.config import Config


@pytest.fixture
def monorepo(repo):
    """packages/api is all by Claude, packages/web by a person, packages/web/plugins/x half and half; tools.py is in none."""
    repo.write("packages/web/src/app.py", "A = 1\nB = 2\n")
    repo.write("packages/web/plugins/x/one.py", "A = 1\n")
    repo.write("tools.py", "A = 1\n")
    repo.write(".grokmap.toml", '[grokmap]\npackages = ["packages/*", "packages/*/plugins/*"]\n')
    repo.commit("by a person")
    repo.write("packages/api/small.py", "A = 1\n")
    repo.write("packages/api/src/big.py", "A = 1\nB = 2\nC = 3\n")
    repo.write("packages/web/plugins/x/two.py", "A = 1\n")
    repo.commit("by an agent" + CLAUDE_TRAILER)
    return repo


def _run(repo, capsys, *args):
    code = main(["-C", str(repo.root), *args])
    return code, capsys.readouterr()


@pytest.mark.parametrize(
    ("globs", "path", "package"),
    [
        (["packages/*"], "packages/a/src/x.py", "packages/a"),
        (["./packages/*/"], "packages/a/x.py", "packages/a"),
        (["packages/*"], "packages/x.py", None),  # a file is no package
        (["packages/*", "packages/*/plugins/*"], "packages/a/plugins/b/x.py", "packages/a/plugins/b"),
        (["packages/*/plugins/*", "packages/*"], "packages/a/plugins/x.py", "packages/a"),
        (["backend"], "backend/x.py", "backend"),
        (["backend"], "src/backend/x.py", None),
        ([], "packages/a/x.py", None),
    ],
)
def test_a_file_is_in_the_innermost_package(globs, path, package):
    assert Config(packages=globs).package_of(path) == package


@pytest.mark.parametrize("glob", ["packages/**", "./packages/**/", "packages/**/*", "**"])
def test_a_glob_for_folders_at_any_depth_is_an_error(monorepo, capsys, glob):
    """In pnpm it stops at each package.json. Here every folder below packages/a would be a package."""
    monorepo.write(".grokmap.toml", f'[grokmap]\npackages = ["{glob}"]\n')
    code, out = _run(monorepo, capsys, "status")
    assert code != 0 and glob in out.err


def test_a_folder_below_any_depth_can_be_named(monorepo, capsys):
    monorepo.write(".grokmap.toml", '[grokmap]\npackages = ["**/src"]\n')
    code, out = _run(monorepo, capsys, "status", "--json")
    assert [p["path"] for p in json.loads(out.out)["packages"]] == ["packages/api/src", "packages/web/src", None]


def test_status_has_a_row_for_each_package(monorepo, capsys):
    code, out = _run(monorepo, capsys, "status", "--json")
    data = json.loads(out.out)
    rows = {p["path"]: (p["lines"], p["ai"], p["debt_pct"], p["files"], p["riskiest_file"]) for p in data["packages"]}
    assert code == 0 and rows == {
        "packages/api": (4, 4, 100.0, 2, "packages/api/src/big.py"),
        "packages/web/plugins/x": (2, 1, 50.0, 2, "packages/web/plugins/x/two.py"),
        "packages/web": (2, 0, 0.0, 1, None),
        None: (1, 0, 0.0, 1, None),
    }
    assert list(rows) == ["packages/api", "packages/web/plugins/x", "packages/web", None]  # most debt first
    assert sum(p["lines"] for p in data["packages"]) == data["total"]["lines"]

    text = _run(monorepo, capsys, "status")[1].out
    row = next(line for line in text.splitlines() if line.startswith("packages/api "))
    assert row.split() == ["packages/api", "4", "100%", "100%", "packages/api/src/big.py"]
    markdown = _run(monorepo, capsys, "status", "--markdown")[1].out
    assert "| `packages/web/plugins/x` | 2 | 50% | 50% | `packages/web/plugins/x/two.py` |" in markdown
    assert "| outside every package | 1 | 0% | 0% | - |" in markdown


def test_check_per_package(monorepo, capsys):
    assert _run(monorepo, capsys, "check", "--max-debt", "60")[0] == 0  # the repository as a whole is at 56%
    code, out = _run(monorepo, capsys, "check", "--per-package", "--max-debt", "60")
    assert code == 1 and "1 of 3 packages over the limit of 60%\n  packages/api: 100.0%" in out.out
    assert "packages/api/src/big.py" in out.out and "two.py" not in out.out
    code, out = _run(monorepo, capsys, "check", "--per-package", "--max-debt", "40", "--json")
    data = json.loads(out.out)
    assert code == 1 and not data["ok"] and data["scope"] == "packages" and data["debt_pct"] == 100.0
    assert [p["path"] for p in data["packages_over_limit"]] == ["packages/api", "packages/web/plugins/x"]
    code, out = _run(monorepo, capsys, "check", "--per-package", "--max-debt", "100")
    assert code == 0 and "PASS" in out.out and "packages/api: 100.0%" in out.out


@pytest.mark.parametrize("settings", ["", 'packages = ["pakages/*"]'])
def test_check_per_package_does_not_pass_without_packages(monorepo, capsys, settings):
    monorepo.write(".grokmap.toml", f"[grokmap]\n{settings}\n")
    code, out = _run(monorepo, capsys, "check", "--per-package", "--max-debt", "100")
    assert code == 2 and "package" in out.err


def test_the_report_has_the_packages(monorepo, capsys, tmp_path):
    out = tmp_path / "r.html"
    assert _run(monorepo, capsys, "report", "-o", str(out))[0] == 0
    assert (
        '"packages":[{"p":"packages/api","n":4,"h":0,"u":0,"f":0,"s":0,"x":4,"d":4.0,"r":"packages/api/src/big.py"}'
        in out.read_text()
    )


def test_nothing_changes_without_packages(mixed_repo, capsys):
    data = json.loads(_run(mixed_repo, capsys, "status", "--json")[1].out)
    assert "packages" not in data
    assert "ackage" not in _run(mixed_repo, capsys, "status")[1].out
