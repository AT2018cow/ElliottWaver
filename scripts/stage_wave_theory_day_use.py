"""Build and install the prospective single-index wheel without changing the checkout."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGE = Path("src/elliottwaver")


def _stage_policy(source: Path) -> bool:
    policy = 'DAILY_INDEX_ENGINE_PROFILE: Literal["classical_v1"] | None = '
    changes = (
        (source / PACKAGE / "cli/daily.py", policy + "None", policy + '"classical_v1"'),
        (source / "pyproject.toml", 'version = "0.8.0"', 'version = "0.9.0"'),
        (source / PACKAGE / "__init__.py", '__version__ = "0.8.0"', '__version__ = "0.9.0"'),
    )
    states = []
    for file, old, new in changes:
        text = file.read_text()
        state = text.count(old), text.count(new)
        if state not in {(1, 0), (0, 1)}:
            raise ValueError(f"could not determine 0.9.0 staging state in {file}")
        states.append(state)
    if len(set(states)) != 1:
        raise ValueError("package version and default policy must be promoted together")
    pending = states[0] == (1, 0)
    if pending:
        for file, old, new in changes:
            file.write_text(file.read_text().replace(old, new, 1))
    return pending


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(output: Path, *, current: bool = False) -> Path:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    source = output / "source"
    source.mkdir()
    shutil.copytree(
        REPO / PACKAGE, source / PACKAGE, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copy2(REPO / name, source / name)
    if current:
        pending = False
        package_version = tomllib.loads((source / "pyproject.toml").read_text())["project"][
            "version"
        ]
        if f'__version__ = "{package_version}"' not in (
            source / PACKAGE / "__init__.py"
        ).read_text() or ' = "classical_v1"' not in next(
            line
            for line in (source / PACKAGE / "cli/daily.py").read_text().splitlines()
            if line.startswith("DAILY_INDEX_ENGINE_PROFILE:")
        ):
            raise ValueError("current version or daily policy does not match its release metadata")
    else:
        pending = _stage_policy(source)
        package_version = "0.9.0"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-index",
            "--no-build-isolation",
            "--no-deps",
            "--wheel-dir",
            str(output / "wheel"),
            str(source),
        ],
        cwd=output,
        check=True,
    )
    (wheel,) = (output / "wheel").glob(f"elliottwaver-{package_version}-*.whl")
    installed = output / "installed"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--target",
            str(installed),
            str(wheel),
        ],
        cwd=output,
        check=True,
    )
    modules = {
        str(file.relative_to(source / "src")): _sha(file)
        for file in (source / PACKAGE).rglob("*.py")
    }
    with zipfile.ZipFile(wheel) as packet:
        packed = {
            name: hashlib.sha256(packet.read(name)).hexdigest()
            for name in packet.namelist()
            if name.startswith("elliottwaver/") and name.endswith(".py")
        }
    installed_modules = {
        str(file.relative_to(installed)): _sha(file)
        for file in (installed / "elliottwaver").rglob("*.py")
    }
    if modules != packed or modules != installed_modules:
        raise ValueError("installed wheel does not match the staged Python modules")
    differences = sorted(name for name, h in modules.items() if _sha(REPO / "src" / name) != h)
    expected = ["elliottwaver/__init__.py", "elliottwaver/cli/daily.py"] if pending else []
    if differences != expected:
        raise ValueError(f"unexpected changes while staging: {differences}")
    (output / "stage.json").write_text(
        json.dumps(
            dict(
                wheel=str(wheel),
                wheel_sha256=_sha(wheel),
                installed=str(installed),
                package_version=package_version,
                daily_index_engine_profile="classical_v1",
                isolated_differences=differences,
                workspace_promotion_pending=pending,
                modules=modules,
                package_metadata_sha256=_sha(source / "pyproject.toml"),
            ),
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    )
    return wheel


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--current", action="store_true", help="package this checkout unchanged")
    args = parser.parse_args()
    print(stage(args.output, current=args.current))
