"""Run Home Assistant's hassfest against this integration, locally.

The GitHub action (home-assistant/actions/hassfest) needs Docker. This script does
the same without it: it fetches the parts of Home Assistant Core that hassfest needs
(a sparse clone, a few MB) and installs hassfest's helpers into its own virtual
environment, both under ``.hassfest/`` (ignored by git).

Two checks run:

1. The integration as a custom integration. This is what the CI action checks.
2. The ``quality_scale.yaml`` rules. Hassfest skips those for custom integrations,
   so the integration is copied into the Core checkout with ``quality_scale`` set in
   its manifest and only the QUALITY_SCALE findings are reported. Other findings in
   that run only apply to Core integrations and are left out.

Usage:
    python scripts/run_hassfest.py                    # both checks, the tier of the manifest
    python scripts/run_hassfest.py --tier platinum    # check another tier
    python scripts/run_hassfest.py --skip-quality-scale
    python scripts/run_hassfest.py --ha-version 2026.12.0

The first run downloads Core and installs Home Assistant into ``.hassfest/venv``,
which takes a few minutes. Later runs are fast. Exit code 0 means no errors.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DOMAIN = "tibber_pulse_mqtt"
INTEGRATION = REPO / "custom_components" / DOMAIN
CACHE = REPO / ".hassfest"
CORE = CACHE / "core"
VENV = CACHE / "venv"
CORE_URL = "https://github.com/home-assistant/core.git"
TIERS = ("bronze", "silver", "gold", "platinum")

# What hassfest needs from Core. Leading slash: relative to the repository root.
SPARSE_PATTERNS = [
    "/script/",
    "/packages/hassfest/",
    "/homeassistant/components/*/manifest.json",
    "/homeassistant/generated/",
    "/homeassistant/package_constraints.txt",
    "/pyproject.toml",
    "/requirements_all.txt",
    "/CODEOWNERS",
    "/.strict-typing",
]


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    print("+", " ".join(str(part) for part in cmd), flush=True)
    return subprocess.run(cmd, check=True, **kwargs)


def default_ha_version() -> str:
    """The Home Assistant version the tests run against, so hassfest matches it."""
    try:
        return metadata.version("homeassistant")
    except metadata.PackageNotFoundError:
        sys.exit("Home Assistant is not installed here. Pass --ha-version, for example 2026.12.0.")


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_core(version: str) -> None:
    """Sparse clone of Core at the given release tag (re-cloned when the version changes)."""
    marker = CORE / ".hassfest-version"
    if marker.exists() and marker.read_text().strip() == version:
        return
    if CORE.exists():
        shutil.rmtree(CORE, onerror=_make_writable_and_retry)
    CORE.mkdir(parents=True)
    run(["git", "clone", "--depth", "1", "--branch", version, "--filter=blob:none", "--sparse", CORE_URL, str(CORE)])
    run(["git", "sparse-checkout", "set", "--no-cone", *SPARSE_PATTERNS], cwd=CORE)
    marker.write_text(version)


def _make_writable_and_retry(func, path, _exc_info) -> None:
    """Git marks object files read-only, which makes rmtree fail on Windows."""
    os.chmod(path, 0o700)
    func(path)


def venv_is_usable(version: str) -> bool:
    """Whether the virtual environment is for this version and its Python still runs.

    A restored CI cache can hold an environment whose Python no longer exists on the
    machine, because it links to the interpreter that built it.
    """
    marker = VENV / ".hassfest-version"
    if not (marker.exists() and marker.read_text().strip() == version):
        return False
    try:
        subprocess.run([str(venv_python()), "-c", "import homeassistant"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def ensure_venv(version: str) -> None:
    """Virtual environment with the same Home Assistant version plus hassfest's helpers."""
    marker = VENV / ".hassfest-version"
    if venv_is_usable(version):
        return
    if VENV.exists():
        shutil.rmtree(VENV, onerror=_make_writable_and_retry)
    run([sys.executable, "-m", "venv", str(VENV)])
    run([str(venv_python()), "-m", "pip", "install", "--quiet", f"homeassistant=={version}", "tqdm", "ruff"])
    marker.write_text(version)


def hassfest(integration_path: str) -> tuple[int, str]:
    """Run hassfest from the Core checkout; return its exit code and output."""
    env = {**os.environ, "PYTHONPATH": str(CORE / "packages" / "hassfest")}
    result = subprocess.run(
        [str(venv_python()), "-m", "script.hassfest", "--action", "validate", "--integration-path", integration_path],
        cwd=CORE,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.returncode, result.stdout + result.stderr


def findings(output: str) -> list[str]:
    """The finding blocks of hassfest's report: each starts with ``* [LEVEL]`` and may span lines."""
    report = output.split("Integrations:", 1)[-1]
    blocks: list[list[str]] = []
    for line in report.splitlines():
        if line.startswith("* ["):
            blocks.append([line])
        elif blocks and line.strip():
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


def check_custom() -> bool:
    print("\n== hassfest as a custom integration ==", flush=True)
    code, output = hassfest(str(INTEGRATION))
    if code != 0 and "Integrations:" not in output:
        print(output)  # hassfest itself failed to run
        return False
    found = findings(output)
    for block in found:
        print(block)
    errors = [block for block in found if block.startswith("* [ERROR]")]
    print(f"{len(errors)} error(s), {len(found) - len(errors)} warning(s)")
    return not errors


def declared_tier() -> str:
    """The tier the manifest declares, so the check follows the manifest."""
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    return manifest.get("quality_scale", "bronze")


def check_quality_scale(tier: str) -> bool:
    print(f"\n== quality_scale.yaml rules for tier {tier} ==", flush=True)
    target = CORE / "homeassistant" / "components" / DOMAIN
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(INTEGRATION, target, ignore=shutil.ignore_patterns("__pycache__"))
    try:
        manifest_path = target / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["quality_scale"] = tier
        ordered = {key: manifest[key] for key in ("domain", "name")}
        ordered.update({key: manifest[key] for key in sorted(manifest) if key not in ordered})
        manifest_path.write_text(json.dumps(ordered, indent=2), encoding="utf-8")
        code, output = hassfest(f"homeassistant/components/{DOMAIN}")
    finally:
        shutil.rmtree(target, ignore_errors=True)
    if code != 0 and "Integrations:" not in output:
        print(output)
        return False
    relevant = [block for block in findings(output) if re.match(r"\* \[\w+\] \[QUALITY_SCALE\]", block)]
    for block in relevant:
        print(block)
    print(f"{len(relevant)} quality scale finding(s) for tier {tier}")
    return not relevant


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--tier", choices=TIERS, default=declared_tier(), help="tier to check (default: the tier of the manifest)"
    )
    parser.add_argument("--skip-quality-scale", action="store_true", help="only run the custom integration check")
    parser.add_argument("--ha-version", help="Home Assistant release to take hassfest from (default: installed)")
    args = parser.parse_args()

    version = args.ha_version or default_ha_version()
    CACHE.mkdir(exist_ok=True)
    ensure_core(version)
    ensure_venv(version)

    ok = check_custom()
    if not args.skip_quality_scale:
        ok = check_quality_scale(args.tier) and ok
    print("\nhassfest:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
