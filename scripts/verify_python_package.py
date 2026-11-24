"""Fail the image build if a cached local wheel differs from its reviewed sources."""

import argparse
from pathlib import Path


def verify_package(source: Path, installed: Path) -> None:
    expected = {path.relative_to(source): path.read_bytes() for path in source.rglob("*.py")}
    actual = {path.relative_to(installed): path.read_bytes() for path in installed.rglob("*.py")}
    if not expected or expected != actual:
        raise RuntimeError("Installed Python package does not match application source")


def main() -> None:
    import app

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("apps/api/app"))
    args = parser.parse_args()
    if app.__file__ is None:
        raise RuntimeError("Application package path is unavailable")
    installed = Path(app.__file__).resolve().parent
    if installed == args.source.resolve():
        raise RuntimeError("Production verification requires a non-editable installed wheel")
    verify_package(args.source, installed)
    print("Installed wheel matches all application Python sources")


if __name__ == "__main__":
    main()
