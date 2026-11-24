import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_package_verifier_catches_changed_added_and_removed_modules(tmp_path):
    verify = load_script("verify_python_package").verify_package
    source = tmp_path / "source"
    installed = tmp_path / "installed"
    source.mkdir()
    installed.mkdir()
    (source / "__init__.py").write_text("")
    (installed / "__init__.py").write_text("")
    verify(source, installed)
    (source / "new.py").write_text("value = 1")
    with pytest.raises(RuntimeError):
        verify(source, installed)
    (installed / "new.py").write_text("value = 1")
    verify(source, installed)
    (source / "new.py").write_text("value = 2")
    with pytest.raises(RuntimeError):
        verify(source, installed)
    (source / "new.py").unlink()
    with pytest.raises(RuntimeError):
        verify(source, installed)


def test_container_contract_verifier_detects_stale_image(tmp_path):
    check = load_script("check_container_contract").check_contract
    expected = tmp_path / "expected.json"
    actual = tmp_path / "actual.json"
    expected.write_text(json.dumps({"info": {"version": "0.3.0"}}))
    actual.write_text(json.dumps({"info": {"version": "0.2.0"}}))
    with pytest.raises(ValueError):
        check(actual, expected)
    actual.write_text(expected.read_text())
    check(actual, expected)
