from __future__ import annotations

from pathlib import Path

from scripts.dev import api_surface


def make(root: Path, repo: str, module: str, files: dict[str, str], tests: str = "") -> None:
    package = root / repo / "src" / module
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    for name, text in files.items():
        (package / name).write_text(text)
    (root / repo / "tests").mkdir()
    (root / repo / "tests" / "test_x.py").write_text(tests)


def workspace(tmp_path: Path) -> Path:
    snapshots = tmp_path / "build/review"
    make(
        snapshots, "flow", "hepflow",
        {"api.py": "def run():\n    pass\n\ndef unused():\n    pass\n\ndef _hidden():\n    pass\n"},
    )
    make(
        snapshots, "carp", "carpenter",
        {"ops.py": "from hepflow.api import run, _hidden\nimport hepflow.api as api\n\nVALUE = api.run\n"},
        tests="from hepflow import api\n\napi.unused\n",
    )
    return tmp_path


def test_unused_public_and_private_imports(tmp_path, capsys):
    root = workspace(tmp_path)
    assert api_surface.main(["--root", str(root), "--repo", "flow"]) == 0
    out = capsys.readouterr().out
    assert "0 of 2 public symbols have no sibling user" in out  # `unused` is used by a sibling test
    assert "carp (src) -> hepflow.api._hidden" in out


def test_unused_symbol_is_listed_and_private_fails(tmp_path, capsys):
    root = workspace(tmp_path)
    (root / "build/review/carp/tests/test_x.py").write_text("")
    assert api_surface.main(["--root", str(root), "--repo", "flow", "--fail-on-private"]) == 1
    assert "  hepflow.api: unused" in capsys.readouterr().out


def test_missing_snapshots(tmp_path, capsys):
    assert api_surface.main(["--root", str(tmp_path)]) == 2
    assert "no snapshots" in capsys.readouterr().err


def test_used_lists_the_names_siblings_import_and_who_uses_them(tmp_path, capsys):
    root = workspace(tmp_path)
    assert api_surface.main(["--root", str(root), "--repo", "flow", "--used"]) == 0
    out = capsys.readouterr().out
    assert "## flow: 3 names used by siblings" in out
    assert "  hepflow.api: _hidden (carp), run (carp), unused (carp tests)" in out
    assert "public symbols have no sibling user" not in out


def test_used_has_a_section_for_a_package_nobody_imports(tmp_path, capsys):
    root = workspace(tmp_path)
    assert api_surface.main(["--root", str(root), "--repo", "carp", "--used"]) == 0
    assert "## carp: 0 names used by siblings" in capsys.readouterr().out


def test_quiet_prints_only_the_private_imports(tmp_path, capsys):
    root = workspace(tmp_path)
    assert api_surface.main(["--root", str(root), "--fail-on-private", "--quiet"]) == 1
    out = capsys.readouterr().out
    assert out.strip() == "## flow: 1 private names imported by siblings\n  carp (src) -> hepflow.api._hidden"


def test_quiet_prints_nothing_when_no_private_name_is_imported(tmp_path, capsys):
    root = workspace(tmp_path)
    (root / "build/review/carp/src/carpenter/ops.py").write_text("from hepflow.api import run\n")
    assert api_surface.main(["--root", str(root), "--fail-on-private", "--quiet"]) == 0
    assert capsys.readouterr().out == ""
