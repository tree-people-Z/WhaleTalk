import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from core.bili_tool import BiliTool
from core.agent_summary import parse_model_audit, summary_mismatch
from core.free_agent import FreeAgent
from core import free_context
from utils.database import Database


class FakeBili:
    last_comment_rpid = 1

    def __init__(self):
        self.posts = 0
        self.last_comment = ''

    async def get_x(self, value: int = 1):
        return {'value': value}

    async def post_comment(self, aid: int, text: str, root_rpid=None, parent_rpid=None):
        self.posts += 1
        self.last_comment = text
        return True

    def is_posting_blocked(self):
        return False

    def is_blocked(self):
        return False


class FakeAI:
    async def chat(self, messages, **kwargs):
        return '{"action":"finish","reason":"本轮不操作"}'


class SequenceAI:
    def __init__(self):
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return ('{"action":"tool","tool":"bili_api","arguments":'
                    '{"method":"get_x","arguments":{"value":3}}}')
        return '{"action":"finish","reason":"查了一个值"}'


class DsmlAI:
    def __init__(self):
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return (
                '<\uff5cDSML\uff5c calls>\n'
                '<\uff5cDSML\uff5c invoke name="bili_api">\n'
                '<\uff5cDSML\uff5c parameter name="arguments" string="false">'
                '{"value": 9}</\uff5cDSML\uff5c parameter>\n'
                '<\uff5cDSML\uff5c parameter name="method" string="true">'
                'get_x</\uff5cDSML\uff5c parameter>\n'
                '</\uff5cDSML\uff5c invoke>\n'
                '</\uff5cDSML\uff5c calls>'
            )
        return '{"action":"finish","reason":"完成"}'


class FalseSummaryAI:
    def __init__(self):
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return '{"action":"tool","tool":"bili_api","arguments":{"method":"get_x"}}'
        return '{"action":"finish","reason":"给视频点了赞并留言"}'


class InspectBili(FakeBili):
    async def get_video_info(self, bvid: str):
        return {
            'bvid': bvid,
            'aid': 123,
            'title': '测试视频',
            'owner': '测试UP',
            'duration': 60,
            'desc': '简介',
        }

    async def get_subtitle(self, bvid: str, cid: int = None):
        return '这是字幕内容'

    async def get_comments(self, aid: int, **kwargs):
        return [{'user': '网友', 'content': '好看', 'like': 3}]


class EventBili(FakeBili):
    async def get_at_messages(self, since_time: int = 0):
        return [{
            'rpid': 321691098720,
            'user': '网友',
            'content': '同一条@',
            'bvid': 'BV1test',
            'aid': 1,
        }]


class ResolveBili(FakeBili):
    async def get_video_info(self, bvid: str):
        return {'bvid': bvid, 'aid': 123, 'title': 'T'}

    async def like_video(self, aid: int):
        return aid == 123


class BvidBili(FakeBili):
    def __init__(self):
        super().__init__()
        self.seen_bvid = ''

    async def get_video_info(self, bvid: str):
        self.seen_bvid = bvid
        return {'bvid': bvid, 'aid': 123, 'title': 'T'}


class MissingVideoBili(FakeBili):
    async def get_video_info(self, bvid: str):
        return None


class BiliToolTests(unittest.TestCase):
    def test_lists_and_calls_public_methods(self):
        tool = BiliTool(FakeBili(), Mock(), Mock())
        names = {item['name'] for item in tool.spec()['methods']}
        self.assertIn('get_x', names)
        self.assertIn('post_comment', names)
        result = asyncio.run(tool.call('get_x', {'value': 7}))
        self.assertEqual(result, {'value': 7})
        self.assertIn('error', asyncio.run(tool.call('missing', {})))
        event_bili = EventBili()
        event_tool = BiliTool(event_bili, Mock(), Mock())
        self.assertEqual(
            len(asyncio.run(event_tool.call('get_at_messages', {'arguments': {}}))),
            1,
        )
        resolve_tool = BiliTool(ResolveBili(), Mock(), Mock())
        self.assertTrue(asyncio.run(resolve_tool.call(
            'like_video', {'bvid': 'BV1test', 'tool': 'inspect_video'}
        )))

    def test_bvid_markup_is_cleaned_before_api_call(self):
        bili = BvidBili()
        tool = BiliTool(bili, Mock(), Mock())
        dirty = (
            'BV1iwxD6NECk</\uff5cDSML\uff5c parameter name="comments" string="false">10'
        )
        result = asyncio.run(tool.call('get_video_info', {'bvid': dirty}))
        self.assertEqual(bili.seen_bvid, 'BV1iwxD6NECk')
        self.assertEqual(result['bvid'], 'BV1iwxD6NECk')

    def test_missing_video_info_returns_error_and_is_not_remembered(self):
        tool = BiliTool(MissingVideoBili(), Mock(), Mock())
        result = asyncio.run(tool.call('get_video_info', {'bvid': 'BV1nope'}))
        self.assertIn('error', result)
        self.assertEqual(tool.video_refs, [])

    def test_per_round_write_cap_is_removed(self):
        bili = FakeBili()
        db = Mock()
        db.get_today_comment_count.return_value = 0
        config = Mock()
        config.get.return_value = 60
        tool = BiliTool(bili, db, config)
        results = [asyncio.run(tool.call('post_comment', {'aid': 1, 'text': 'x'})) for _ in range(9)]
        self.assertEqual(results, [True] * 9)

    def test_post_comment_text_is_not_modified(self):
        bili = FakeBili()
        db = Mock()
        db.get_today_comment_count.return_value = 0
        config = Mock()
        config.get.side_effect = lambda key, default=None: {
            'bilibili.owner_name': 'Tree-people',
            'limits.min_score_to_mention_owner': 13,
            'limits.max_comments_per_day': 60,
        }.get(key, default)
        tool = BiliTool(bili, db, config)

        cases = [
            ('@Tree-people 原文A', 14),
            ('普通评论B', 13),
            ('已经写了 @Tree-people 评论C', '14'),
        ]
        for index, (text, score) in enumerate(cases):
            asyncio.run(tool.call('post_comment', {
                'aid': index + 1, 'text': text, 'share_score': score,
            }))
            self.assertEqual(bili.last_comment, text)

    def test_owner_mention_not_added_to_replies(self):
        bili = FakeBili()
        db = Mock()
        db.get_today_comment_count.return_value = 0
        config = Mock()
        config.get.side_effect = lambda key, default=None: {
            'bilibili.owner_name': 'Tree-people',
            'limits.min_score_to_mention_owner': 13,
            'limits.max_comments_per_day': 60,
        }.get(key, default)
        tool = BiliTool(bili, db, config)

        asyncio.run(tool.call('post_comment', {
            'aid': 1, 'text': '回复内容', 'share_score': 20,
            'root_rpid': 123, 'parent_rpid': 123,
        }))
        self.assertEqual(bili.last_comment, '回复内容')

    def test_low_score_keeps_model_written_mention(self):
        bili = FakeBili()
        db = Mock()
        db.get_today_comment_count.return_value = 0
        config = Mock()
        config.get.side_effect = lambda key, default=None: {
            'bilibili.owner_name': 'Tree-people',
            'limits.min_score_to_mention_owner': 13,
            'limits.max_comments_per_day': 60,
        }.get(key, default)
        tool = BiliTool(bili, db, config)

        asyncio.run(tool.call('post_comment', {
            'aid': 1, 'text': '@Tree-people 普通内容', 'share_score': 5,
        }))
        self.assertIn('@Tree-people', bili.last_comment)
        self.assertIn('普通内容', bili.last_comment)

    def test_model_written_mentions_are_kept_in_all_cases(self):
        bili = FakeBili()
        db = Mock()
        db.get_today_comment_count.return_value = 0
        config = Mock()
        config.get.side_effect = lambda key, default=None: {
            'bilibili.owner_name': 'Tree-people',
            'limits.min_score_to_mention_owner': 13,
            'limits.max_comments_per_day': 60,
        }.get(key, default)
        tool = BiliTool(bili, db, config)

        variants = [
            '@tree-people 内容A',
            '＠Tree-people 内容B',
            '@ Tree-people 内容C',
            '@\u200bTree-people 内容D',
        ]
        for index, text in enumerate(variants):
            asyncio.run(tool.call('post_comment', {
                'aid': index + 1, 'text': text, 'share_score': 5,
            }))
            self.assertTrue(
                '@' in bili.last_comment or '＠' in bili.last_comment
            )
            self.assertIn('内容', bili.last_comment)

        # 回复评论里模型自己写的 @ 也不拦
        asyncio.run(tool.call('post_comment', {
            'aid': 9, 'text': '@Tree-people 回复内容', 'share_score': 20,
            'root_rpid': 1, 'parent_rpid': 1,
        }))
        self.assertIn('@Tree-people', bili.last_comment)

        # 已经是主人名的小写 @ 不重复补
        asyncio.run(tool.call('post_comment', {
            'aid': 10, 'text': '@tree-people 高分内容', 'share_score': 14,
        }))
        self.assertEqual(bili.last_comment, '@tree-people 高分内容')

        # 只有 @ 的评论也照常发送
        result = asyncio.run(tool.call('post_comment', {
            'aid': 11, 'text': '@Tree-people', 'share_score': 1,
        }))
        self.assertTrue(result)
        self.assertEqual(bili.last_comment, '@Tree-people')

    def test_threshold_twenty_needs_more_than_twenty(self):
        bili = FakeBili()
        db = Mock()
        db.get_today_comment_count.return_value = 0
        config = Mock()
        config.get.side_effect = lambda key, default=None: {
            'bilibili.owner_name': 'Tree-people',
            'limits.min_score_to_mention_owner': 20,
            'limits.max_comments_per_day': 60,
        }.get(key, default)
        tool = BiliTool(bili, db, config)

        asyncio.run(tool.call('post_comment', {
            'aid': 1, 'text': '满分', 'share_score': 20,
        }))
        self.assertEqual(bili.last_comment, '满分')


class FreeContextTests(unittest.TestCase):
    def test_diary_read_write_and_recent_context(self):
        with tempfile.TemporaryDirectory() as directory:
            diary_dir = Path(directory)
            with patch.object(free_context, 'DIARY_DIR', diary_dir):
                free_context.append_diary('今天很开心')
                days = free_context.list_diary_days()
                self.assertTrue(days)
                self.assertIn(days[0], free_context.read_diary())
                self.assertIn('今天很开心', free_context.read_diary(days[0]))
                self.assertIn('今天很开心', free_context.load_recent_diaries())


class FreeAgentTests(unittest.TestCase):
    def test_finish_returns_success(self):
        agent = FreeAgent(FakeBili(), FakeAI(), Mock(), Mock())
        with patch('core.free_agent.build_agent_context', return_value='人设/日记/记忆'):
            result = asyncio.run(agent.run_analysis_cycle())
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['summary'], '本轮不操作')
        self.assertEqual(result['actions'], [])

    def test_action_log_records_tool_call(self):
        agent = FreeAgent(FakeBili(), SequenceAI(), Mock(), Mock())
        with patch('core.free_agent.build_agent_context', return_value='人设/日记/记忆'):
            result = asyncio.run(agent.run_analysis_cycle())
        self.assertEqual(len(result['actions']), 1)
        self.assertIn('get_x', result['actions'][0])
        self.assertIn('成功', result['actions'][0])

    def test_dsml_call_executes_tool(self):
        agent = FreeAgent(FakeBili(), DsmlAI(), Mock(), Mock())
        with patch('core.free_agent.build_agent_context', return_value='人设/日记/记忆'):
            result = asyncio.run(agent.run_analysis_cycle())
        self.assertEqual(len(result['actions']), 1)
        self.assertIn('get_x', result['actions'][0])
        self.assertIn('成功', result['actions'][0])

    def test_inspect_video_returns_title_subtitle_comments(self):
        agent = FreeAgent(InspectBili(), FakeAI(), Mock(), Mock())
        result = asyncio.run(agent.inspect_video('BV1test', frames=0, comments=3))
        self.assertEqual(result['title'], '测试视频')
        self.assertEqual(result['subtitle'], '这是字幕内容')
        self.assertEqual(result['comments'][0]['content'], '好看')

    def test_inspect_video_cleans_bvid_markup(self):
        agent = FreeAgent(InspectBili(), FakeAI(), Mock(), Mock())
        dirty = (
            'BV1iwxD6NECk</\uff5cDSML\uff5c parameter name="comments" string="false">1'
        )
        result = asyncio.run(agent.inspect_video(dirty, frames=0, comments=1))
        self.assertEqual(result['bvid'], 'BV1iwxD6NECk')
        self.assertNotIn('error', result)

    def test_int_arg_tolerates_markup(self):
        from core.free_agent import _int_arg
        self.assertEqual(_int_arg('2</\uff5cDSML\uff5c parameter>', 3), 2)
        self.assertEqual(_int_arg('', 3), 3)
        self.assertEqual(_int_arg(None, 10), 10)

    def test_failed_read_is_not_reported_as_success(self):
        agent = FreeAgent(FakeBili(), FakeAI(), Mock(), Mock())
        action = agent._describe_action(
            'bili_api',
            {'method': 'get_video_info', 'arguments': {'bvid': 'BV1nope'}},
            None,
        )
        self.assertIn('获取视频信息 BV1nope', action)
        self.assertIn('失败', action)
        self.assertFalse(agent._action_ok(None))
        self.assertTrue(agent._action_ok({'bvid': 'BV1ok', 'title': 't'}))

    def test_same_at_event_is_delivered_once(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / 'events.db'))
            try:
                agent = FreeAgent(EventBili(), FakeAI(), db, Mock())
                first = asyncio.run(agent._call_tool(
                    'bili_api', {'method': 'get_at_messages', 'arguments': {}}
                ))
                second = asyncio.run(agent._call_tool(
                    'bili_api', {'method': 'get_at_messages', 'arguments': {}}
                ))
                self.assertEqual(len(first), 1)
                self.assertEqual(second, [])
            finally:
                db.session.close()
                db.engine.dispose()

    def test_private_message_records_the_right_partner(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / 'events.db'))
            try:
                agent = FreeAgent(FakeBili(), FakeAI(), db, Mock())
                agent.bili_tool.call = AsyncMock(side_effect=[
                    [{'sender_uid': '42', 'timestamp': 123, 'content': '还醒着吗'}], True,
                ])
                for method, params in [
                    ('get_private_messages', {'talker_id': 42}),
                    ('send_private_message', {'talker_id': 42, 'text': '还没睡呢'}),
                ]:
                    asyncio.run(agent._call_tool('bili_api', {'method': method, 'arguments': params}))
                event = db.get_recent_memory_events()[0]
                self.assertEqual((event['content'], event['my_content']), ('还醒着吗', '还没睡呢'))
                self.assertEqual(db.get_dm_state(42), 123)
            finally:
                db.close()

    def test_handling_one_comment_preserves_other_events(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / 'events.db'))
            try:
                keys = ['comment:1', 'comment:10', 'at:1', 'at:2']
                db.deliver_agent_events([{'key': key, 'type': key.split(':')[0]} for key in keys])
                db.mark_agent_events_handled(['at', 'comment'], keys=['comment:1', 'at:1'])
                states = db.get_agent_event_states(keys)
                self.assertEqual([states[key]['status'] for key in keys],
                                 ['handled', 'delivered', 'handled', 'delivered'])
            finally:
                db.close()

    def test_false_summary_is_replaced_by_successful_actions(self):
        self.assertIn(
            '点赞',
            summary_mismatch('给视频点赞并留言', ['搜索视频 鲸鱼娘：成功']),
        )
        self.assertEqual(
            summary_mismatch('搜索了鲸鱼娘', ['搜索视频 鲸鱼娘：成功']),
            [],
        )
        self.assertEqual(
            summary_mismatch(
                '检查了@消息（空）、私信会话和评论额度（正常）',
                ['检查@消息（0 条）：成功'],
            ),
            [],
        )
        self.assertEqual(
            summary_mismatch(
                '查了@消息和私信（均为空），确认评论额度正常',
                ['检查@消息（0 条）：成功'],
            ),
            [],
        )

    def test_parse_model_audit(self):
        audit = parse_model_audit(
            '本轮看了几个视频。审计：最高分 17/20；@主人 是'
        )
        self.assertEqual(audit['max_score'], 17)
        self.assertTrue(audit['mentioned_owner'])
        audit = parse_model_audit('审计：最高分 12／20；@主人 否')
        self.assertEqual(audit['max_score'], 12)
        self.assertFalse(audit['mentioned_owner'])
        self.assertEqual(parse_model_audit('本轮没有操作'), {})

    def test_false_summary_is_not_stored(self):
        agent = FreeAgent(FakeBili(), FalseSummaryAI(), Mock(), Mock())
        with patch('core.free_agent.build_agent_context', return_value='ctx'):
            result = asyncio.run(agent.run_analysis_cycle())
        self.assertIn('本轮实际完成', result['summary'])
        self.assertNotIn('点赞', result['summary'])

    def test_keyword_hint_shows_last_used(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / 'keywords.db'))
            try:
                db.record_search_keyword('鲸鱼娘')
                db.record_search_keyword('鲸鱼娘')
                config = Mock()
                config.get.side_effect = lambda key, default=None: (
                    ['鲸鱼娘', 'DeepSeek娘'] if key == 'search.keywords' else default
                )
                agent = FreeAgent(FakeBili(), FakeAI(), db, config)
                hint = agent._keyword_hint()
                self.assertIn('上一次使用：鲸鱼娘', hint)
            finally:
                db.session.close()
                db.engine.dispose()

    def test_normalizes_malformed_bili_calls(self):
        agent = FreeAgent(FakeBili(), FakeAI(), Mock(), Mock())
        self.assertEqual(
            agent._normalize_call('bili_api', {'get_x': {'value': 1}}),
            ('bili_api', {'method': 'get_x', 'arguments': {'value': 1}}),
        )
        self.assertEqual(
            agent._normalize_call(
                'bili_api',
                {'arguments': {'method': 'get_x', 'arguments': {'value': 2}}},
            ),
            ('bili_api', {'method': 'get_x', 'arguments': {'value': 2}}),
        )
        self.assertEqual(
            agent._normalize_call('get_x', '{"value": 3}'),
            ('bili_api', {'method': 'get_x', 'arguments': {'value': 3}}),
        )
        self.assertEqual(
            agent._normalize_call(
                'bili_api',
                {'keyword': '鲸鱼娘', 'order': 'pubdate', 'page': 1},
            ),
            ('bili_api', {
                'method': 'search_videos',
                'arguments': {'keyword': '鲸鱼娘', 'order': 'pubdate', 'page': 1},
            }),
        )
        self.assertEqual(
            agent._normalize_call(
                'bili_api', {'talker_id': 1, 'text': 'hi'}
            )[1]['method'],
            'send_private_message',
        )
        self.assertEqual(
            agent._normalize_call(
                'bili_api',
                {'method': 'is_blocked', 'arguments': {'arguments': {}}},
            ),
            ('bili_api', {'method': 'is_blocked', 'arguments': {}}),
        )

    def test_top_level_method_is_normalized(self):
        ai = Mock()
        ai.chat = AsyncMock(side_effect=[
            '{"action":"tool","tool":"bili_api","method":"get_x","arguments":{"value":4}}',
            '{"action":"finish","reason":"done"}',
        ])
        agent = FreeAgent(FakeBili(), ai, Mock(), Mock())
        with patch('core.free_agent.build_agent_context', return_value='ctx'):
            result = asyncio.run(agent.run_analysis_cycle())
        self.assertIn('get_x', result['actions'][0])
        self.assertIn('成功', result['actions'][0])

    def test_session_history_is_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(str(Path(directory) / 'history.db'))
            try:
                db.add_agent_session('这一轮做了什么', ['get_x 成功'], 1)
                rows = db.get_recent_agent_sessions()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['summary'], '这一轮做了什么')
                self.assertEqual(rows[0]['actions'], ['get_x 成功'])
                self.assertEqual(rows[0]['comments_sent'], 1)
            finally:
                db.session.close()
                db.engine.dispose()


if __name__ == '__main__':
    unittest.main()


class _FrameBili(InspectBili):
    async def get_media_urls(self, bvid: str):
        return {'video': 'http://example.invalid/v.mp4'}


class _FrameAnalyzerStub:
    def __init__(self):
        self.ffmpeg_available = True

    async def extract_frames(self, url, output_dir, count=3, duration=None):
        return [f'{output_dir}/f{i}.jpg' for i in range(count)]

    async def analyze_frame(self, path, ai_client):
        return await ai_client.describe_image(path)


class _DescribeAIRecorder:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    async def describe_image(self, path):
        self.calls += 1
        return self.results.pop(0) if self.results else None

    async def chat(self, *args, **kwargs):
        return '{"action":"finish","reason":"不操作"}'


class _EmptyThenFinishAI:
    def __init__(self):
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return ''
        return '{"action":"finish","reason":"本轮不操作"}'


class _DictConfig(dict):
    def get(self, key, default=None):
        node = self
        for part in key.split('.'):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


class FrameAnalysisTests(unittest.TestCase):
    def _agent(self, ai, config=None):
        agent = FreeAgent(_FrameBili(), ai, Mock(), config or Mock())
        return agent

    def test_frame_analysis_can_be_disabled_by_config(self):
        config = _DictConfig({'analysis': {'enable_frame_analysis': False}})
        agent = self._agent(_DescribeAIRecorder(['描述']), config)
        self.assertFalse(agent.enable_frame_analysis)
        with patch('core.frame_analyzer.FrameAnalyzer', _FrameAnalyzerStub):
            result = asyncio.run(agent.inspect_video('BV1test', frames=3, comments=0))
        self.assertEqual(result['frames'], [])
        self.assertEqual(result['frame_note'], '画面分析已关闭')

    def test_first_frame_failure_skips_remaining_frames_of_the_round(self):
        ai = _DescribeAIRecorder([None, '不该被调用'])
        agent = self._agent(ai)
        with patch('core.frame_analyzer.FrameAnalyzer', _FrameAnalyzerStub):
            result = asyncio.run(agent.inspect_video('BV1test', frames=3, comments=0))
        self.assertEqual(ai.calls, 1)
        self.assertIn('本轮跳过剩余帧', result['frame_note'])
        self.assertTrue(agent._vision_failed_this_round)

    def test_next_round_tries_vision_again(self):
        ai = _DescribeAIRecorder([None, '描述', '描述', '描述'])
        agent = self._agent(ai)
        with patch('core.frame_analyzer.FrameAnalyzer', _FrameAnalyzerStub):
            asyncio.run(agent.inspect_video('BV1test', frames=1, comments=0))
            agent._vision_failed_this_round = False
            result = asyncio.run(agent.inspect_video('BV1test', frames=1, comments=0))
        self.assertEqual(ai.calls, 2)
        self.assertNotEqual(result['frames'], [])
        self.assertEqual(result['frame_note'], '')

    def test_empty_reply_is_asked_again_in_the_same_round(self):
        ai = _EmptyThenFinishAI()
        agent = FreeAgent(FakeBili(), ai, Mock(), Mock())
        with patch('core.free_agent.build_agent_context', return_value='ctx'):
            result = asyncio.run(agent.run_analysis_cycle())
        self.assertGreaterEqual(ai.calls, 2)
        self.assertEqual(result['summary'], '本轮不操作')


class InspectWithoutFrameStateTests(unittest.TestCase):
    """ConversationAgent 复用 FreeAgent.inspect_video，但没继承它的状态字段。"""

    def test_inspect_video_works_without_frame_state_attributes(self):
        agent = FreeAgent(InspectBili(), FakeAI(), Mock(), Mock())
        del agent.enable_frame_analysis
        del agent._vision_failed_this_round
        result = asyncio.run(agent.inspect_video('BV1test', frames=0, comments=1))
        self.assertEqual(result['title'], '测试视频')
        self.assertEqual(result['comments'][0]['content'], '好看')
