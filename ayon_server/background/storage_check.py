"""
Background worker that checks addon storage integrity at startup.

If the /addons volume is wiped while the server is running (or between
restarts), the DB still references addons that are no longer on disk.
This worker detects that mismatch and queues market reinstalls automatically.
"""

import os

from ayon_server.background.background_worker import BackgroundWorker
from ayon_server.config import ayonconfig
from ayon_server.helpers.download_addon import download_addon
from ayon_server.lib.postgres import Postgres
from ayon_server.logging import log_traceback, logger


def addon_exists_on_disk(addon_name: str, addon_version: str) -> bool:
    """Return True if the addon directory exists and looks valid."""
    addon_dir = os.path.join(ayonconfig.addons_dir, addon_name, addon_version)
    return os.path.isdir(addon_dir)


async def get_production_bundle_addons() -> dict[str, str]:
    """Return {addon_name: version} for the production bundle, or {} if none."""
    res = await Postgres.fetch(
        "SELECT data FROM public.bundles WHERE is_production IS TRUE LIMIT 1"
    )
    if not res:
        return {}
    return {k: v for k, v in res[0]["data"].get("addons", {}).items() if v}


async def get_market_addon_url(addon_name: str, addon_version: str) -> str | None:
    """Fetch the download URL for an addon from Ynput market."""
    try:
        import httpx

        from ayon_server.config import ayonconfig
        from ayon_server.helpers.cloud import CloudUtils
        from ayon_server.version import __version__ as ayon_version

        headers = {}
        try:
            headers = await CloudUtils.get_api_headers()
        except Exception:
            pass
        headers["X-Ayon-Version"] = ayon_version

        url = (
            f"{ayonconfig.ynput_cloud_api_url}/api/v2/"
            f"market/addons/{addon_name}/{addon_version}"
        )
        async with httpx.AsyncClient(timeout=ayonconfig.http_timeout) as client:
            res = await client.get(url, headers=headers)

        if res.status_code != 200:
            return None
        return res.json().get("url")
    except Exception:
        return None


class StorageCheckWorker(BackgroundWorker):
    """Runs once at startup to detect and recover missing addon files."""

    async def run(self) -> None:
        import asyncio

        # Small delay so the server is fully initialized before the first check
        await asyncio.sleep(10)
        await self._check_and_recover()
        # Re-check every 10 minutes; the base class will restart run() after return
        await asyncio.sleep(600)

    async def _check_and_recover(self) -> None:
        try:
            bundle_addons = await get_production_bundle_addons()
        except Exception:
            log_traceback("storage_check: failed to query production bundle")
            return

        if not bundle_addons:
            logger.debug("storage_check: no production bundle, skipping check")
            return

        missing = {
            name: version
            for name, version in bundle_addons.items()
            if not addon_exists_on_disk(name, version)
        }

        if not missing:
            logger.debug(
                f"storage_check: all {len(bundle_addons)} production addons "
                "are present on disk"
            )
            return

        logger.warning(
            f"storage_check: {len(missing)} addon(s) missing from disk — "
            "queuing reinstall from market",
            missing=list(missing.keys()),
        )

        for addon_name, addon_version in missing.items():
            await self._reinstall(addon_name, addon_version)

    async def _reinstall(self, addon_name: str, addon_version: str) -> None:
        logger.info(
            f"storage_check: reinstalling {addon_name} {addon_version} from market"
        )
        url = await get_market_addon_url(addon_name, addon_version)
        if not url:
            logger.warning(
                f"storage_check: no market URL for {addon_name} {addon_version} "
                "— skipping (custom or private addon must be reinstalled manually)"
            )
            return

        try:
            await download_addon(url, addon_name, addon_version)
            logger.info(
                f"storage_check: queued reinstall of {addon_name} {addon_version}"
            )
        except Exception:
            log_traceback(
                f"storage_check: failed to queue reinstall of "
                f"{addon_name} {addon_version}"
            )


storage_check = StorageCheckWorker()
