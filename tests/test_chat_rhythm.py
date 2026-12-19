import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

from core import chat_rhythm as rhythm
from core.conversation_agent import ConversationAgent
from core.free_context import build_agent_context
from core.self_evolution import _learning_material, render_growth_context
from core.style_guard import find_style_issues, prepare_outgoing_text
from utils.database import Database


def test_merge_until_self_and_cursor():
    messages = [
        {'sender_uid': 1, 'timestamp': 8, 'content': '旧问题'},
        {'sender_uid': 9, 'timestamp': 9, 'content': '旧回答'},
        {'sender_uid': '1', 'timestamp': 10, 'content': '怎么安装？', 'image_url': 'img'},
        {'sender_uid': 1, 'timestamp': 11, 'content': '怎么安装？'},
        {'sender_uid': 1, 'timestamp': 12, 'content': '[笑哭]'},
    ]
    batch, history = rhythm.dm_batch(messages, 1, 0)
    assert history == messages[:2]
    assert batch['content'] == '怎么安装？\n[笑哭]'
    assert batch['image_url'] == 'img'
    assert batch['timestamp'] == 12
    assert not rhythm.END.fullmatch(batch['content'])
    assert not rhythm.dm_batch(messages, 1, 12)[0]


def test_skip_without_model():
    ai = Mock()
    agent = ConversationAgent(None, None, ai, {}, AsyncMock())
    for line in ['😂', '[笑哭]', '晚安啦', '嗯嗯', '别再回我了']:
        assert not asyncio.run(agent.handle({'scope': 'dm', 'content': line}))
        assert agent.skipped
    ai.chat.assert_not_called()
    for line in ['谢谢，还有一个问题', '[图片]', '嗯？', '晚安是什么意思']:
        assert not rhythm.END.fullmatch(line)


def test_greeting_no_memory_and_no_random_chatter():
    db = Mock()
    result = build_agent_context({}, db=db, event={'content': '回复 @鱼: 你好，Claude'})
    assert '1～8' in result
    db.get_growth_items.assert_not_called()
    assert not find_style_issues('你好呀', ['你好呀'] * 12, [])


def test_repeated_structures_and_technical_detail():
    assert any('句尾追问' in x for x in find_style_issues(
        '要不再说两句？', ['还有吗？'] * 5, []))
    assert any('几乎一样' in x for x in find_style_issues(
        '昨晚看到这段我直接笑醒了', ['无关'] * 40 + ['昨晚看到这段我直接笑傻了'], []))
    assert not find_style_issues('代码' * 90, [], [], detailed=True)


def test_chat_scopes_learning_and_expiry(tmp_path):
    db = Database(str(tmp_path / 'events.db'))
    try:
        db.add_memory_event('reply', user_mid=4, content='公开反馈太正式了', my_content='自己的回复')
        db.add_memory_event('dm', user_mid=4, content='私下内容', my_content='私下回答')
        db.add_memory_event('dm', user_mid=5, content='另一个人')
        db.add_memory_event('reply', user_mid=4, content='失败记录', outcome='failed')
        row = db.add_memory_event('dm', user_mid=4, content='过期资料')
        row.created_at = datetime.now() - timedelta(days=31)
        db.session.commit()
        event = {'mid': 4, 'scope': 'dm', 'content': '还记得我吗'}
        result = rhythm.recall(db, event)
        assert '私下内容' in result
        assert not any(w in result for w in ['公开反馈', '另一个人', '过期资料'])
        assert not rhythm.recall(db, {**event, 'content': '你好'})
        material = str(_learning_material(db, {}))
        assert '公开反馈' in material
        assert not any(w in material for w in ['私下内容', '自己的回复', '失败记录'])
        key = db.upsert_growth_item('interaction', '谈论游戏', '经验', source='public_chat')
        db.disable_growth_items([key])
        assert db.upsert_growth_item('interaction', '谈论游戏', '新版', source='public_chat') is None
    finally:
        db.close()


def test_stale_online_learning():
    db = Mock()
    db.get_growth_items.return_value = [{
        'title': '谈论游戏', 'content': '猜测', 'source': 'public_chat',
        'last_seen_at': datetime.now() - timedelta(days=31), 'example': '',
    }]
    assert not render_growth_context(db, {}, topic='游戏')


def test_dm_guard_does_not_read_public_samples():
    ai, db = Mock(), Mock()
    db.recent_dm_replies.return_value = ['你好']
    db.get_growth_items.return_value = []
    ai.chat = AsyncMock(return_value='你好呀')
    result = asyncio.run(prepare_outgoing_text(
        ai, db, {}, '你好呀，还在写代码吗？', 'reply_dm',
        event={'talker_id': 42, 'content': '你好'},
    ))
    assert result == '你好呀'
    db.recent_dm_replies.assert_called_once_with(42)
    db.get_recent_own_comments.assert_not_called()


def test_stats_do_not_print_messages():
    rows = [rhythm.observation('你太正式了', '要不要看看？', []),
            rhythm.observation('晚安', '', [])]
    result = rhythm.metrics(rows)
    assert result['主动收住%'] == 50
    assert result['问句结尾%'] == 100
    assert result['疑似负反馈'] == 1
    assert '看看' not in str(result)


def test_dm_batch_one_answer_then_cursor():
    from core.comment_manager import CommentManager
    from unittest.mock import patch

    api, ai, db = Mock(), Mock(), Mock()
    api.is_blocked.return_value = False
    api.get_self_info = AsyncMock(return_value={'uid': 99})
    api.get_private_sessions = AsyncMock(return_value=[{'talker_id': 1}])
    api.get_private_messages = AsyncMock(return_value=[
        {'sender_uid': 1, 'timestamp': 1, 'content': '现在方便吗？'},
        {'sender_uid': 1, 'timestamp': 2, 'content': '[笑哭]'},
    ])
    api.send_private_message = AsyncMock(return_value=True)
    ai.chat = AsyncMock(return_value='{"action":"reply","text":"方便呀"}')
    db.get_dm_state.return_value = 0
    db.recent_dm_replies.return_value = []
    db.get_growth_items.return_value = []
    manager = CommentManager(api, ai, db, {})
    with patch('core.comment_manager.asyncio.sleep', new_callable=AsyncMock):
        assert asyncio.run(manager.check_private_messages()) == 1
    db.set_dm_state.assert_called_once_with(1, 2)
    api.send_private_message.assert_awaited_once_with(1, '方便呀')
    assert db.add_memory_event.call_args.kwargs['content'] == '现在方便吗？\n[笑哭]'


def test_free_agent_does_not_reopen_finished_dm(tmp_path):
    from core.free_agent import FreeAgent
    db = Database(str(tmp_path / 'free.db'))
    try:
        agent = FreeAgent(Mock(), Mock(), db, Mock())
        agent.bili_tool.call = AsyncMock(return_value=[
            {'sender_uid': '42', 'timestamp': 123, 'content': '晚安啦'},
        ])
        asyncio.run(agent._call_tool('bili_api', {
            'method': 'get_private_messages', 'arguments': {'talker_id': 42},
        }))
        for _ in range(2):
            result = asyncio.run(agent._call_tool('bili_api', {
                'method': 'send_private_message', 'arguments': {'talker_id': 42, 'text': '聊聊？'},
            }))
            assert 'error' in result
        assert agent.bili_tool.call.await_count == 1
    finally:
        db.close()


def test_inbox_excludes_processed_outgoing_and_duplicate_messages(tmp_path):
    from core.free_agent import FreeAgent
    db = Database(str(tmp_path / 'inbox.db'))
    try:
        db.set_dm_state(1, 1797305379)
        agent = FreeAgent(Mock(), Mock(), db, {})
        fresh = {'talker_id': 2, 'last_sender_uid': '2', 'last_timestamp': 200}
        agent.bili_tool.call = AsyncMock(side_effect=[[
            {'talker_id': 1, 'last_timestamp': 1797305379000000, 'unread': 2},
            {'talker_id': 3, 'last_sender_uid': 99, 'last_timestamp': 500},
            fresh,
        ], [{'sender_uid': 2, 'timestamp': 200, 'content': '你还在吗？'}]])

        def call(method, **args):
            return asyncio.run(agent._call_tool('bili_api', {'method': method, 'arguments': args}))

        assert call('get_private_sessions') == [fresh]
        assert len(call('get_private_messages', talker_id=2)) == 1
        db.set_dm_state(2, 200)  # 监听线程刚刚处理完
        assert 'error' in call('send_private_message', talker_id=2, text='在')
        assert 'error' in call('send_private_message', talker_id=1, text='旧消息')
        assert agent.bili_tool.call.await_count == 2
    finally:
        db.close()


def test_short_comment_keeps_mention_and_numbers():
    db = Mock()
    db.get_recent_own_comments.return_value = []
    db.get_growth_items.return_value = []
    ai = Mock()
    original = '@Tree-people 看到这段的时候我就开始想了，到底是谁给这只猫准备了这么多玩具，它最后居然还是挑了那个3块钱的纸箱子'
    ai.chat = AsyncMock(return_value='@Tree-people 猫还是选了3块钱的纸箱[笑哭]')
    assert asyncio.run(prepare_outgoing_text(ai, db, {}, original, 'post_comment')) == ai.chat.return_value
    ai.chat.return_value = '猫还是选了5块钱的纸箱'
    assert asyncio.run(prepare_outgoing_text(ai, db, {}, original, 'post_comment')) == original
    assert asyncio.run(prepare_outgoing_text(ai, db, {}, original, 'reply_comment')) == original
    assert ai.chat.await_count == 2
