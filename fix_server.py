#!/usr/bin/env python3
"""
Fix AYON server storage inconsistency.

Run this after the /storage volume is wiped (ECS container restart, EFS unmount, etc.).
Does everything needed in one shot:
  1. Registers the launcher installer manifest (needed by dep tool)
  2. Reinstalls any missing addons from Ynput market
  3. Rebuilds + uploads the dependency package

Usage — full recovery:
    python fix_server.py --server https://ayon-dev.spuree.com --api-key YOUR_KEY --full-recovery

Individual steps:
    python fix_server.py ...                           # detect + reinstall missing addons only
    python fix_server.py ... --rebuild-dep-package     # also rebuild dep package
    python fix_server.py ... --force-reinstall-all     # reinstall all, not just missing
"""

import argparse
import os
import sys
import time

import httpx

# Launcher Python modules to register with the installer.
# Sourced from ayon-launcher/pyproject.toml dependencies.
LAUNCHER_PYTHON_MODULES = {
    "ayon_python_api": "1.2.11",
    "arrow": ">=0.17,<1.0",
    "unidecode": ">=1.3.0,<2.0",
    "aiohttp": ">=3.7,<4.0",
    "platformdirs": "*",
    "coolname": "*",
    "keyring": ">=22.0.1,<23.0",
    "blessed": ">=1.17.7,<2.0",
    "enlighten": ">=1.9.0,<2.0",
    "cryptography": ">=39.0.0,<40.0",
    "dnspython": ">=2.1.0,<3.0",
    "urllib3": ">=1.26.16,<2.0",
    "semver": ">=2.13.0,<3.0",
    "qtpy": ">=2.3.0,<3.0",
    "click": "*",
    "toml": "*",
}


def get_headers(api_key: str) -> dict:
    return {"Authorization": f"ApiKey {api_key}"}


def get_production_bundle(
    server: str, headers: dict
) -> tuple[str, dict[str, str], str | None]:
    r = httpx.get(f"{server}/api/bundles", headers=headers, timeout=30)
    r.raise_for_status()
    data = r.json()

    for bundle in data.get("bundles", []):
        if bundle.get("isProduction"):
            name = bundle["name"]
            addons = {k: v for k, v in bundle.get("addons", {}).items() if v}
            installer_version = bundle.get("installerVersion")
            print(
                f"Production bundle: {name} ({len(addons)} addons, "
                f"installer: {installer_version})"
            )
            return name, addons, installer_version

    print("ERROR: No production bundle found.")
    sys.exit(1)


def get_loaded_addons(server: str, headers: dict) -> dict[str, set[str]]:
    """Returns {addon_name: {loaded versions}} for all addons actually on disk."""
    r = httpx.get(f"{server}/api/addons", headers=headers, timeout=30)
    r.raise_for_status()
    data = r.json()

    loaded: dict[str, set[str]] = {}
    for addon in data.get("addons", []):
        name = addon["name"]
        versions = {
            v
            for v, info in addon.get("versions", {}).items()
            if not info.get("is_broken", False)
        }
        if versions:
            loaded[name] = versions
    return loaded


def get_addon_market_url(
    server: str, headers: dict, name: str, version: str
) -> str | None:
    r = httpx.get(
        f"{server}/api/market/addons/{name}/{version}", headers=headers, timeout=30
    )
    if r.status_code == 404:
        return None
    try:
        r.raise_for_status()
    except Exception:
        return None
    return r.json().get("url")


def install_addon(server: str, headers: dict, url: str) -> str:
    r = httpx.post(
        f"{server}/api/addons/install",
        params={"url": url},
        headers=headers,
        timeout=30,
    )
    r.raise_for_status()
    return r.json().get("event_id", "?")


def wait_for_event(server: str, headers: dict, event_id: str, timeout: int = 120) -> bool:
    """Poll event status until finished/failed or timeout. Returns True on success."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = httpx.get(f"{server}/api/events/{event_id}", headers=headers, timeout=10)
        if r.status_code == 200:
            status = r.json().get("status")
            if status == "finished":
                return True
            if status == "failed":
                return False
        time.sleep(2)
    return False


def rebuild_dependency_package(
    server: str, api_key: str, bundle_name: str
) -> None:
    """Runs ayon-dependencies-tool to rebuild the dep package for the bundle."""
    import os
    import subprocess

    dep_tool_dir = os.path.join(
        os.path.dirname(__file__), "..", "ayon-dependencies-tool"
    )
    dep_tool_dir = os.path.abspath(dep_tool_dir)

    if not os.path.isdir(dep_tool_dir):
        print(
            f"  SKIP: ayon-dependencies-tool not found at {dep_tool_dir}\n"
            f"  Run manually:\n"
            f"    cd /path/to/ayon-dependencies-tool\n"
            f"    AYON_SERVER_URL={server} AYON_API_KEY={api_key} "
            f"    ./start.sh create -b {bundle_name}"
        )
        return

    poetry_bin = os.path.join(dep_tool_dir, ".poetry", "bin", "poetry")
    if not os.path.isfile(poetry_bin):
        print(
            f"  SKIP: Poetry not installed in ayon-dependencies-tool.\n"
            f"  Run once to set it up:\n"
            f"    cd {dep_tool_dir}\n"
            f"    ./start.sh install\n"
            f"  Then re-run this script, or build the package manually:\n"
            f"    AYON_SERVER_URL={server} AYON_API_KEY={api_key} "
            f"    ./start.sh create -b {bundle_name}"
        )
        return

    env = os.environ.copy()
    env["AYON_SERVER_URL"] = server
    env["AYON_API_KEY"] = api_key

    # Call poetry directly (bypasses start.sh PATH manipulation that breaks venv resolution)
    cmd = [poetry_bin, "run", "python", "-m", "dependencies", "create", "-b", bundle_name]
    print(f"  Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=dep_tool_dir, env=env)
    if result.returncode != 0:
        print("  ERROR: dependency package rebuild failed")
    else:
        print("  Dependency package rebuilt and uploaded.")


def ensure_installer(
    server: str, headers: dict, installer_version: str, python_version: str = "3.9.13"
) -> None:
    """Register the launcher installer manifest if not already present."""
    r = httpx.get(
        f"{server}/api/desktop/installers",
        headers=headers,
        params={"version": installer_version, "platform": "darwin"},
        timeout=30,
    )
    r.raise_for_status()
    existing = r.json().get("installers", [])
    if existing:
        print(f"  Installer {installer_version} already registered.")
        return

    print(f"  Registering installer {installer_version} ...", end=" ", flush=True)
    payload = {
        "filename": f"ayon-{installer_version}-darwin",
        "platform": "darwin",
        "version": installer_version,
        "python_version": python_version,
        "python_modules": LAUNCHER_PYTHON_MODULES,
        "runtime_python_modules": {},
    }
    r = httpx.post(
        f"{server}/api/desktop/installers",
        headers=headers,
        json=payload,
        timeout=30,
    )
    r.raise_for_status()
    print("done")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--server", required=True, help="AYON server URL (no trailing slash)"
    )
    parser.add_argument("--api-key", required=True, help="Admin API key")
    parser.add_argument(
        "--full-recovery",
        action="store_true",
        help="Full recovery: register installer + reinstall missing addons + rebuild dep package",
    )
    parser.add_argument(
        "--rebuild-dep-package",
        action="store_true",
        help="Also rebuild and re-upload the dependency package",
    )
    parser.add_argument(
        "--force-reinstall-all",
        action="store_true",
        help="Reinstall all bundle addons, not just missing ones",
    )
    parser.add_argument(
        "--wait",
        action="store_true",
        help="Wait for each install event to complete before moving on",
    )
    args = parser.parse_args()

    if args.full_recovery:
        args.rebuild_dep_package = True

    server = args.server.rstrip("/")
    headers = get_headers(args.api_key)

    bundle_name, bundle_addons, installer_version = get_production_bundle(server, headers)

    # Step 1: ensure installer is registered (required for dep package rebuild)
    if args.rebuild_dep_package and installer_version:
        print("\nStep 1: Checking installer registration...")
        ensure_installer(server, headers, installer_version)

    # Step 2: detect and reinstall missing addons
    if args.force_reinstall_all:
        missing = bundle_addons
        print(f"\nStep 2: Force-reinstalling all {len(missing)} addons.")
    else:
        loaded = get_loaded_addons(server, headers)
        missing = {
            name: version
            for name, version in bundle_addons.items()
            if name not in loaded or version not in loaded[name]
        }
        if not missing:
            print("\nStep 2: All bundle addons present on disk. Nothing to reinstall.")
        else:
            print(f"\nStep 2: {len(missing)} addon(s) missing from disk:")
            for name, version in missing.items():
                print(f"  - {name} {version}")

    if missing:
        print("\nReinstalling missing addons:")
        for name, version in missing.items():
            print(f"  {name} {version}", end=" ... ", flush=True)
            url = get_addon_market_url(server, headers, name, version)
            if not url:
                print("SKIP (not in market — reinstall manually)")
                continue
            event_id = install_addon(server, headers, url)
            if args.wait:
                ok = wait_for_event(server, headers, event_id)
                print("done" if ok else "FAILED")
            else:
                print(f"queued (event: {event_id})")

        if not args.wait:
            print(
                "\n  Installs queued. Check /api/addons/install for progress.\n"
                "  Server restart required after all installs finish."
            )

    # Step 3: rebuild dependency package
    if args.rebuild_dep_package:
        print(f"\nStep 3: Rebuilding dependency package for '{bundle_name}'...")
        rebuild_dependency_package(server, args.api_key, bundle_name)


if __name__ == "__main__":
    main()
