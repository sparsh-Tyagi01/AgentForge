"""Compare the running container's exported API contract to the reviewed artifact."""

import argparse
import json
from pathlib import Path


def check_contract(container_path: Path, expected_path: Path) -> None:
    if json.loads(container_path.read_text()) != json.loads(expected_path.read_text()):
        raise ValueError(
            "Running container API contract differs from the committed OpenAPI artifact"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("container_contract", type=Path)
    args = parser.parse_args()
    check_contract(
        args.container_contract, Path(__file__).resolve().parents[1] / "docs/api/openapi.json"
    )
    print("Running container OpenAPI matches the reviewed contract")


if __name__ == "__main__":
    main()
