import json
import unittest

import httpx

from core.provider import CompletionRequest, LocalProvider


class ProviderSeedTests(unittest.IsolatedAsyncioTestCase):
    async def requests(self, seed):
        captured = []

        def respond(request):
            captured.append(json.loads(request.content))
            if request.url.path.endswith("/chat/completions"):
                return httpx.Response(200, text="data: [DONE]\n\n")
            return httpx.Response(200, json={"choices": [{"text": "ok", "finish_reason": "stop"}]})

        provider = LocalProvider("http://127.0.0.1:1/v1", seed=seed)
        await provider._client.aclose()
        provider._client = httpx.AsyncClient(
            base_url=provider._api_base,
            transport=httpx.MockTransport(respond),
        )
        try:
            async for _ in provider.stream(CompletionRequest(model_id="fixture", messages=[])):
                pass
            await provider.complete(model_id="fixture", prompt="fixture")
        finally:
            await provider.close()
        return captured

    async def test_explicit_seed_reaches_streaming_chat_and_completion_requests(self) -> None:
        for seed in (0, 42, 43):
            bodies = await self.requests(seed)
            self.assertEqual([body["seed"] for body in bodies], [seed, seed])

    async def test_unspecified_seed_preserves_server_default_behavior(self) -> None:
        self.assertTrue(all("seed" not in body for body in await self.requests(None)))

    def test_non_integer_seed_is_rejected_before_opening_a_client(self) -> None:
        for seed in (True, "42", 42.0):
            with self.assertRaises(ValueError):
                LocalProvider("http://127.0.0.1:1/v1", seed=seed)
