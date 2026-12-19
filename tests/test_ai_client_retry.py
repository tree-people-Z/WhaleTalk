import asyncio
import unittest

from core.ai_client import AIClient, AIProvider


class _FlakyCompletions:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0

    async def create(self, **_kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError('connection reset by peer')
        from types import SimpleNamespace
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='重试成功'))]
        )


class _AuthCompletions:
    def __init__(self):
        self.calls = 0

    async def create(self, **_kwargs):
        self.calls += 1
        raise PermissionError('invalid api key')


def _client(completions, retries=2):
    client = AIClient.__new__(AIClient)
    client.provider = AIProvider.DEEPSEEK
    client.model = 'test-model'
    client.max_retries = retries
    client.retry_backoff = 0.01
    from types import SimpleNamespace
    client.client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions)
    )
    return client


class _ReasoningCompletions:
    def __init__(self):
        self.budgets = []

    async def create(self, **kwargs):
        from types import SimpleNamespace
        self.budgets.append(kwargs['max_tokens'])
        if len(self.budgets) == 1:
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    finish_reason='length',
                    message=SimpleNamespace(content=''),
                )],
                usage=SimpleNamespace(
                    completion_tokens_details=SimpleNamespace(
                        reasoning_tokens=kwargs['max_tokens']
                    )
                ),
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(
                finish_reason='stop',
                message=SimpleNamespace(content='想清楚了'),
            )],
            usage=SimpleNamespace(
                completion_tokens_details=SimpleNamespace(reasoning_tokens=10)
            ),
        )


class AIClientRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_reasoning_proxy_error_raises_budget_within_limit(self):
        from unittest.mock import AsyncMock

        client = _client(None, retries=0)
        client.max_output_tokens = 8000
        client.output_retries = 3
        client._request_once = AsyncMock(side_effect=[
            RuntimeError('502 whole output spent on reasoning'),
            ('完成', 'stop', 0),
        ])
        self.assertEqual(await client.chat([], max_tokens=6000), '完成')
        self.assertEqual([c.args[2] for c in client._request_once.await_args_list], [6000, 8000])

    async def test_transient_error_is_retried(self):
        completions = _FlakyCompletions(failures=2)
        result = await _client(completions).chat([{'role': 'user', 'content': 'hi'}])
        self.assertEqual(result, '重试成功')
        self.assertEqual(completions.calls, 3)

    async def test_retries_are_bounded(self):
        completions = _FlakyCompletions(failures=10)
        result = await _client(completions, retries=2).chat(
            [{'role': 'user', 'content': 'hi'}]
        )
        self.assertIsNone(result)
        self.assertEqual(completions.calls, 3)

    async def test_auth_error_is_not_retried(self):
        completions = _AuthCompletions()
        result = await _client(completions, retries=3).chat(
            [{'role': 'user', 'content': 'hi'}]
        )
        self.assertIsNone(result)
        self.assertEqual(completions.calls, 1)

    async def test_empty_reasoning_output_escalates_budget(self):
        completions = _ReasoningCompletions()
        client = _client(completions)
        client.max_output_tokens = 8000
        client.output_retries = 3
        result = await client.chat([{'role': 'user', 'content': 'hi'}], max_tokens=1000)
        self.assertEqual(result, '想清楚了')
        self.assertEqual(completions.budgets, [1000, 2024])

    async def test_escalated_budget_is_reused_by_next_call(self):
        completions = _ReasoningCompletions()
        client = _client(completions)
        client.max_output_tokens = 8000
        client.output_retries = 3
        await client.chat([{'role': 'user', 'content': 'hi'}], max_tokens=1000)
        await client.chat([{'role': 'user', 'content': 'hi'}], max_tokens=600)
        self.assertEqual(completions.budgets, [1000, 2024, 2024])

    def test_chat_sync_rejects_running_loop(self):
        client = _client(_FlakyCompletions(failures=0))

        async def call_sync_inside_loop():
            return client.chat_sync([{'role': 'user', 'content': 'hi'}])

        import asyncio
        with self.assertRaises(RuntimeError):
            asyncio.run(call_sync_inside_loop())


if __name__ == '__main__':
    unittest.main()


class _LoopClosedThenOk:
    def __init__(self):
        self.calls = 0

    async def create(self, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError('Event loop is closed')
        from types import SimpleNamespace
        return SimpleNamespace(
            choices=[SimpleNamespace(
                finish_reason='stop',
                message=SimpleNamespace(content='换循环后恢复'),
            )]
        )


class AIClientLoopTests(unittest.TestCase):
    def test_loop_closed_error_is_retryable(self):
        self.assertTrue(AIClient._is_retryable(RuntimeError('Event loop is closed')))

    def test_loop_closed_error_is_retried_and_recovers(self):
        completions = _LoopClosedThenOk()
        client = _client(completions)
        result = asyncio.run(client.chat([{'role': 'user', 'content': 'hi'}]))
        self.assertEqual(result, '换循环后恢复')
        self.assertEqual(completions.calls, 2)

    def test_client_is_rebuilt_for_each_new_loop(self):
        from types import SimpleNamespace

        client = AIClient.__new__(AIClient)
        client._client_loop = None
        built = []

        def fake_init():
            stub = SimpleNamespace(name=f'client-{len(built)}')
            built.append(stub)
            client.client = stub

        client._init_client = fake_init

        async def touch():
            client._ensure_client_for_loop()
            current = client.client
            client._ensure_client_for_loop()
            return current

        first = asyncio.run(touch())
        second = asyncio.run(touch())
        self.assertEqual(len(built), 2)
        self.assertIsNot(first, second)

    def test_injected_client_is_not_rebuilt(self):
        from types import SimpleNamespace

        client = AIClient.__new__(AIClient)
        client.client = SimpleNamespace(name='injected')

        async def touch():
            client._ensure_client_for_loop()
            return client.client

        self.assertEqual(asyncio.run(touch()).name, 'injected')


class VisionTimeoutTests(unittest.TestCase):
    def _client(self, **kwargs):
        return AIClient(provider='openai', api_key='k', model='m', **kwargs)

    def test_vision_timeout_defaults_shorter_than_request_timeout(self):
        self.assertEqual(self._client(timeout=60).vision_timeout, 20.0)

    def test_vision_timeout_can_be_overridden(self):
        self.assertEqual(self._client(timeout=60, vision_timeout=8).vision_timeout, 8.0)

    def test_vision_timeout_never_exceeds_short_request_timeout(self):
        self.assertEqual(self._client(timeout=10).vision_timeout, 10.0)
