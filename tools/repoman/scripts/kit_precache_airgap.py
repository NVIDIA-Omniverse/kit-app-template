import asyncio
import logging
import sys
from pathlib import Path

import omni.ext
import omni.kit.app

sys.path.insert(0, str(Path(sys.argv[0]).resolve().parent))
from extension_metadata import fetch_metadata

logger = logging.getLogger(__name__)


async def precache_extensions():
    manager = omni.kit.app.get_app().get_extension_manager()

    success = True

    pulled_extensions = set()
    for summary in manager.fetch_extension_summaries():
        ext_id = summary["latest_version"]["id"]
        ext_local = manager.get_extension_dict(ext_id)

        # If we already have it included into kit-sdk-public, skip:
        if ext_local:
            continue

        ext_remote = manager.get_registry_extension_dict(ext_id)
        if not ext_remote:
            # there is no compatible package for this extension on this platform
            print(f"Skipping {ext_id} as it is not compatible with this platform")
            continue

        # skip non-kit-sdk extensions
        if ext_remote["registryProviderName"] != "kit/sdk":
            continue

        # We need metadata (from a separate json file ) to read "support_level" field
        metadata = await fetch_metadata(ext_remote)
        if not metadata:
            success = False
            logger.error(f"Failed to fetch metadata for {ext_id}")
            continue

        # Skip internal extensions
        support_level = metadata.get("package", {}).get("support_level", "").lower()
        if support_level == "internal":
            continue

        # Start async installation and add to the set of extensions to wait for
        print(f"Installing {ext_id} with support level: {support_level}")
        manager.pull_extension_async(ext_id)
        pulled_extensions.add(ext_id)

    # Wait for all extensions to be installed by checking if they are locally available
    while len(pulled_extensions) > 0:
        await asyncio.sleep(1)

        for ext_id in set(pulled_extensions):
            ext_local = manager.get_extension_dict(ext_id)
            if ext_local:
                pulled_extensions.remove(ext_id)

    omni.kit.app.get_app().post_quit(0 if success else 1)


asyncio.ensure_future(precache_extensions())
