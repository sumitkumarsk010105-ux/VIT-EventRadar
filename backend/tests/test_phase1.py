import unittest
from unittest.mock import AsyncMock, patch

import httpx
from tinyfish import AsyncTinyFish, AuthenticationError, FetchResponse

from backend.config import ConfigurationError, tinyfish_key
from backend.main import app
from backend.services.tinyfish import DiscoveryError, TinyFishService, open_tinyfish


class PhaseOneTests(unittest.IsolatedAsyncioTestCase):
    @patch("backend.config.dotenv_values", return_value={"TINYFISH_API_KEY": " "})
    def test_blank_key_rejected(self, _):
        with self.assertRaises(ConfigurationError):
            tinyfish_key()

    async def test_health_is_local(self):
        with patch("backend.services.tinyfish.tinyfish_key") as key:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client:
                response = await client.get("/api/health")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok"})
            key.assert_not_called()

    async def test_empty_search_rejected_before_billing(self):
        client = AsyncMock()
        with self.assertRaises(ValueError):
            await TinyFishService(client).search("  ")
        client.search.query.assert_not_called()

    async def test_fetch_limits_and_per_source_errors(self):
        client = AsyncMock()
        service = TinyFishService(client)
        urls = ["https://example.org/"]
        for batch in ([], urls * 11):
            with self.assertRaises(ValueError):
                await service.fetch(batch)
        client.fetch.get_contents.assert_not_called()
        client.fetch.get_contents.return_value = FetchResponse(
            results=[], errors=[{"url": urls[0], "error": "access denied"}],
        )
        result = await service.fetch(urls)
        self.assertEqual(result.errors[0].error, "access denied")

    @patch("backend.services.tinyfish.tinyfish_key", return_value="offline-test")
    async def test_sdk_contract_and_private_errors(self, _):
        async with AsyncTinyFish(api_key="offline-test") as sdk:
            for method in (sdk.search.query, sdk.fetch.get_contents, sdk.agent.run,
                           sdk.agent.queue, sdk.agent.stream):
                self.assertTrue(callable(method))

        with patch("backend.services.tinyfish.AsyncTinyFish") as factory:
            client = factory.return_value.__aenter__.return_value
            client.search.query = AsyncMock(
                side_effect=AuthenticationError("sensitive detail", response=httpx.Response(401))
            )
            with self.assertRaises(DiscoveryError) as caught:
                async with open_tinyfish() as service:
                    await service.search("hackathons", domains=("devfolio.co",))
            self.assertEqual(str(caught.exception), "TinyFish HTTP 401 (authentication failed).")
            factory.assert_called_once_with(api_key="offline-test", timeout=30, max_retries=0)
            client.search.query.assert_awaited_once_with(
                query="hackathons", location="IN", language="en", include_domains="devfolio.co",
            )
