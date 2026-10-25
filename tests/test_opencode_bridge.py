"""Live integration test for `OpenCodeClient`, `ProviderCatalog`, and real tool execution."""

from __future__ import annotations

import os
import unittest

from phanos.core.opencode_client import OpenCodeClient
from phanos.core.providers import ProviderCatalog


class TestOpenCodeBridge(unittest.IsolatedAsyncioTestCase):
    async def test_live_catalog_and_promo_models(self) -> None:
        client = OpenCodeClient(project_dir=os.getcwd())
        catalog = ProviderCatalog()
        try:
            health = await client.ensure_server()
            self.assertTrue(health.get("healthy"))

            await catalog.refresh(client)
            promo_models = catalog.list_models(promo_only=True)
            promo_ids = [m.full_id for m in promo_models]

            self.assertIn("phanos/big-pickle", promo_ids)
            self.assertIn("phanos/deepseek-v4.1-flash-free", promo_ids)
            self.assertIn("phanos/glm-5.3-flash-free", promo_ids)
            # Ensure no model ID exposes 'opencode/' on the UI
            for mid in promo_ids:
                self.assertFalse(mid.startswith("opencode/"))
            self.assertGreaterEqual(len(promo_models), 8)
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main()
