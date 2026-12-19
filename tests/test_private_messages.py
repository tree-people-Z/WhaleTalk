import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from core.bilibili_api import BilibiliAPI


class PrivateMessageTests(unittest.TestCase):
    def test_failed_dm_does_not_advance_cursor_but_finish_does(self):
        from core.comment_manager import CommentManager
        api = Mock()
        api.is_blocked.return_value = False
        api.get_self_info = AsyncMock(return_value={'uid': 99})
        api.get_private_sessions = AsyncMock(return_value=[{'talker_id': 2}])
        api.get_private_messages = AsyncMock(return_value=[
            {'sender_uid': 2, 'content': '在吗', 'timestamp': 10},
        ])
        api.send_private_message = AsyncMock(return_value=False)
        db = Mock()
        db.get_dm_state.return_value = 0
        ai = Mock()
        ai.chat = AsyncMock(side_effect=['', '{"action":"reply","text":"在呢"}', '{"action":"finish"}'])
        manager = CommentManager(api, ai, db, {})
        with patch('core.conversation_agent.build_agent_context', return_value=''):
            for _ in range(2):
                asyncio.run(manager.check_private_messages())
                db.set_dm_state.assert_not_called()
            asyncio.run(manager.check_private_messages())
        api.send_private_message.assert_awaited_once_with(2, '在呢')
        db.set_dm_state.assert_called_once_with(2, 10)

    def test_skip_unchanged_and_already_answered_sessions(self):
        from core.comment_manager import CommentManager
        api = Mock()
        api.is_blocked.return_value = False
        api.get_self_info = AsyncMock(return_value={'uid': 99})
        api.get_private_sessions = AsyncMock(return_value=[
            {'talker_id': 1, 'last_timestamp': 10},
            {'talker_id': 2, 'last_sender_uid': '99'},
            {'talker_id': 3, 'last_timestamp': 11},
        ])
        api.get_private_messages = AsyncMock(return_value=[
            {'sender_uid': 3, 'content': '在吗', 'timestamp': 11},
            {'sender_uid': 99, 'content': '在', 'timestamp': 12},
        ])
        db = Mock()
        db.get_dm_state.return_value = 10
        manager = CommentManager(api, None, db, {})
        self.assertEqual(asyncio.run(manager.check_private_messages()), 0)
        api.get_private_messages.assert_awaited_once_with(3)
        db.set_dm_state.assert_not_called()

    def test_message_text_parses_json_and_plain_content(self):
        self.assertEqual(
            BilibiliAPI._message_text({'content': '{"content": "你好"}'}), '你好'
        )
        self.assertEqual(
            BilibiliAPI._message_text({'content': {'title': '视频标题'}}), '视频标题'
        )
        self.assertEqual(BilibiliAPI._message_text({'content': '纯文本'}), '纯文本')
        self.assertEqual(BilibiliAPI._message_text({'content': None}), '')

    def test_sessions_are_parsed_and_sorted_by_time(self):
        async def run():
            api = BilibiliAPI.__new__(BilibiliAPI)
            api.credential = object()
            payload = {
                'session_list': [
                    {'talker_id': 2, 'unread_count': 3,
                     'account_info': {'name': '用户B'},
                     'last_msg': {'content': '你好', 'timestamp': 100}},
                    {'talker_id': 1, 'unread_count': 0,
                     'account_info': {'name': '用户A'},
                     'last_msg': {'content': '在吗', 'timestamp': 200}},
                ]
            }
            with patch('core.bilibili_dm.bili_session.get_sessions',
                       new=AsyncMock(return_value=payload)):
                return await api.get_private_sessions()

        sessions = asyncio.run(run())
        self.assertEqual([row['name'] for row in sessions], ['用户A', '用户B'])
        self.assertEqual(sessions[0]['last_message'], '在吗')
        self.assertEqual(sessions[1]['unread'], 3)

    def test_messages_are_sorted_and_withdrawn_messages_are_marked(self):
        async def run():
            api = BilibiliAPI.__new__(BilibiliAPI)
            api.credential = object()
            payload = {
                'messages': [
                    {'sender_uid': 1, 'content': '{"content": "later"}',
                     'timestamp': 200, 'msg_type': 1},
                    {'sender_uid': 1, 'content': 'earlier', 'timestamp': 100,
                     'msg_type': 1},
                    {'sender_uid': 1, 'content': '', 'timestamp': 300,
                     'msg_type': 5},
                ]
            }
            with patch('core.bilibili_dm.bili_session.fetch_session_msgs',
                       new=AsyncMock(return_value=payload)):
                return await api.get_private_messages(9)

        messages = asyncio.run(run())
        self.assertEqual(
            [message['content'] for message in messages],
            ['earlier', 'later', '[消息已撤回]'],
        )


if __name__ == '__main__':
    unittest.main()
