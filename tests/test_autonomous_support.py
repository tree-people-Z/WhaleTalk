import json
import unittest
from unittest.mock import AsyncMock, patch

from core.agent_summary import summary_mismatch
from core.bili_tool import BiliTool
from core.bilibili_interact import BiliInteractMixin
from core.free_agent import FreeAgent

BV = 'BV1ab6oBqE9f'


class Api(BiliInteractMixin):
    credential = object()
    _short_error = staticmethod(str)

    def is_blocked(self):
        return False

    async def get_self_info(self):
        return {'uid': 1}

    async def get_video_info(self, bvid):
        return {'aid': 42, 'bvid': bvid, 'owner_mid': 2}


class SupportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {'interaction.autonomous_coin': True, 'interaction.autonomous_follow': True}
        self.tool = BiliTool(Api(), None, self.config)
        self.viewer = AsyncMock()
        self.viewer.get_info.return_value = {'owner': {'mid': 2}, 'copyright': 1}
        self.viewer.get_pay_coins.return_value = 0
        self.author = AsyncMock()
        self.author.get_relation.return_value = {'relation': {'attribute': 0}}
        for target, obj in [('video.Video', self.viewer), ('user.User', self.author)]:
            mock = patch('core.bilibili_interact.' + target, return_value=obj)
            mock.start()
            self.addCleanup(mock.stop)

    async def test_live_switches_hide_and_block(self):
        self.config.clear()
        self.assertFalse(self.tool.support_prompt())
        for method in ['coin_video', 'follow_video_author', 'follow_user']:
            self.assertNotIn(method, self.tool.method_names)
            self.assertIn('error', await self.tool.call(method, {'uid': 2, 'bvid': BV}))
        self.viewer.pay_coin.assert_not_awaited()
        self.author.modify_relation.assert_not_awaited()

    async def test_coin_remaining_and_misplaced_bv(self):
        self.viewer.get_pay_coins.return_value = 1
        result = await self.tool.call('coin_video', {'aid': BV, 'num': 2})
        self.assertEqual(result['coins'], 1)
        self.viewer.pay_coin.assert_awaited_once_with(num=1, like=False)
        self.tool.reset_writes()
        self.viewer.get_info.return_value['copyright'] = 2
        self.assertIn('skipped', await self.tool.call('coin_video', {'bvid': BV}))
        self.assertEqual(self.tool.writes, 0)

    async def test_same_target_once_then_only_pay_difference(self):
        result = await self.tool.call('coin_video', {'aid': 42})
        self.assertEqual(result['coins'], 1)
        # B站的已投数量可能还没同步，换用 BV 号也不能在同一轮再扣。
        result = await self.tool.call('coin_video', {'bvid': BV, 'num': 2})
        self.assertIn('本轮', result['skipped'])
        self.viewer.get_pay_coins.return_value = 1
        self.tool.reset_writes()
        result = await self.tool.call('coin_video', {'aid': 42, 'num': 1})
        self.assertIn('此前', result['skipped'])
        self.viewer.pay_coin.assert_awaited_once()
        self.tool.reset_writes()
        result = await self.tool.call('coin_video', {'bvid': BV, 'num': 2})
        self.assertEqual((result['coins'], result['previous'], result['target']), (1, 1, 2))
        self.assertEqual(self.viewer.pay_coin.await_count, 2)

    async def test_timeout_does_not_resubmit(self):
        self.viewer.pay_coin.side_effect = TimeoutError()
        self.assertFalse(await self.tool.call('coin_video', {'aid': 42}))
        self.assertIn('skipped', await self.tool.call('coin_video', {'aid': 42}))
        self.viewer.pay_coin.assert_awaited_once()

    async def test_already_done_and_self(self):
        self.author.get_relation.return_value = {'relation': {'attribute': 6}}
        self.viewer.get_pay_coins.return_value = 2
        for method in ('coin_video', 'follow_video_author'):
            result = await self.tool.call(method, {'bvid': BV})
            self.assertFalse(FreeAgent._action_ok(result))
        self.assertEqual(self.tool.writes, 0)
        self.assertFalse(await self.tool.call('follow_user', {'uid': 1}))
        self.author.modify_relation.assert_not_awaited()
        self.viewer.pay_coin.assert_not_awaited()
        self.assertEqual(summary_mismatch('投了两枚硬币并关注了作者', []), ['关注', '投币'])
        self.assertFalse(summary_mismatch('没有投币，之前已经关注了', []))

    async def test_cycle_without_comment(self):
        ai = AsyncMock()
        ai.chat.side_effect = [
            json.dumps({'action': 'tool', 'tool': name, 'arguments': args})
            for name, args in [('inspect_video', {'bvid': BV}),
                               ('coin_video', {'aid': 42, 'num': 2}),
                               ('follow_video_author', {'bvid': BV})]
        ] + [json.dumps({'action': 'finish', 'reason': '投了两枚硬币，关注了作者'})]
        agent = FreeAgent(Api(), ai, None, self.config)
        agent.inspect_video = AsyncMock(return_value={'aid': 42, 'bvid': BV})
        result = await agent.run_analysis_cycle()
        self.viewer.pay_coin.assert_awaited_once_with(num=2, like=False)
        self.author.modify_relation.assert_awaited_once()
        self.assertEqual(result['comments_sent'], 0)
        self.assertEqual(agent.bili_tool.writes, 2)
        self.assertEqual(ai.chat.await_count, 4)
