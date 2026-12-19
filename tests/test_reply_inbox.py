import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.comment_manager import CommentManager
from utils.database import Database


def test_notification_resume_and_duplicate_routes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('core.comment_manager.asyncio.sleep', AsyncMock())
    db = Database(str(tmp_path / 'inbox.db'))
    db.add_comment_record(bvid='BV1wang69EWR', aid=42, rpid=10, content='原话',
                          success=True, comment_type='post')
    bili = SimpleNamespace(
        get_self_info=AsyncMock(return_value={'uid': 1, 'name': '鲸'}),
        get_comments=AsyncMock(return_value=[]),
        get_at_messages=AsyncMock(return_value=[]),
        is_posting_blocked=lambda: False,
    )
    manager = CommentManager(bili, None, db, {
        'interaction.comment_monitor': True, 'interaction.auto_reply': True,
    })
    events = manager.events
    cursor = {'id': 88, 'time': 92}
    db.save_inbox(1, [], {'since': 80})

    def page(rid, timestamp, end):
        return {'items': [{
            'reply_time': timestamp, 'user': {'mid': 2, 'nickname': '网友'},
            'item': {'type': 'reply', 'business_id': 1, 'target_id': 10,
                     'source_id': rid, 'subject_id': 42, 'source_content': '新回复'},
        }], 'cursor': dict(cursor, is_end=end)}

    bili.reply_notifications = AsyncMock(side_effect=[page(12, 92, False), TimeoutError()])
    try:
        with pytest.raises(TimeoutError):
            asyncio.run(events.sync_notifications(1, {10}, set()))
        assert db.reply_checkpoint(1)['cursor'] == cursor
        assert db.inbox_status(1, 12) == 'pending'
        assert not db.reply_inbox(2)
        bili.reply_notifications = AsyncMock(return_value=page(11, 91, True))
        asyncio.run(events.sync_notifications(1, {10}, set()))
        bili.reply_notifications.assert_awaited_once_with(cursor)
        assert db.reply_checkpoint(1) == {'since': 92}
        events.uid = 1
        manager.check_mentions = AsyncMock(return_value=[{'rpid': 12}])
        manager.check_at_messages = AsyncMock(return_value=[{'rpid': '12', 'type': 'at'}])
        manager.check_private_messages = AsyncMock(return_value=0)
        manager.reply_to_mention = AsyncMock(return_value=True)
        assert asyncio.run(manager.check_and_reply())['replied'] == 2
        assert asyncio.run(manager.check_and_reply())['replied'] == 0
        assert manager.reply_to_mention.await_count == 2
        assert db.inbox_status(1, 12) == 'sent'
    finally:
        db.close()
