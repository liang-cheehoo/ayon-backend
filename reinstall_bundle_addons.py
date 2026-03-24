#!/usr/bin/env python3
"""
Reinstall all addons from the production bundle.
Requires the server to be connected to Ynput Cloud (for market download URLs).

Usage:
    python reinstall_bundle_addons.py --server https://your-server --api-key YOUR_KEY
"""

import argparse
import sys

import httpx

def get_headers(api_key: str) -> dict:
    return {"Authorization": f"ApiKey {api_key}"}


def get_production_addons(server: str, headers: dict) -> dict[str, str]:
    r = httpx.get(f"{server}/api/bundles", headers=headers)
    r.raise_for_status()
    data = r.json()

    prod_name = data.get("production_bundle")
    if not prod_name:
        print("ERROR: No production bundle found.")
        sys.exit(1)

    for bundle in data.get("bundles", []):
        if bundle["name"] == prod_name:
            addons = {k: v for k, v in bundle.get("addons", {}).items() if v}
            print(f"Production bundle: {prod_name} ({len(addons)} addons)")
            return addons

    print(f"ERROR: Bundle '{prod_name}' not found in list.")
    sys.exit(1)


def get_addon_url(server: str, headers: dict, name: str, version: str) -> str | None:
    r = httpx.get(f"{server}/api/market/addons/{name}/{version}", headers=headers)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json().get("url")


def install_addon(server: str, headers: dict, url: str) -> str:
    r = httpx.post(
        f"{server}/api/addons/install",
        params={"url": url},
        headers=headers,
    )
    r.raise_for_status()
    return r.json().get("event_id", "?")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True, help="AYON server URL (no trailing slash)")
    parser.add_argument("--api-key", required=True, help="Admin API key")
    args = parser.parse_args()

    server = args.server.rstrip("/")
    headers = get_headers(args.api_key)

    addons = get_production_addons(server, headers)

    for name, version in addons.items():
        print(f"\n  {name} {version}", end=" ... ")
        url = get_addon_url(server, headers, name, version)
        if not url:
            print("SKIP (not found in market — may be a custom or private addon)")
            continue
        event_id = install_addon(server, headers, url)
        print(f"queued (event: {event_id})")

    print("\nDone. Check /api/addons/install for progress. Server restart may be required after all installs finish.")


if __name__ == "__main__":
    main()
