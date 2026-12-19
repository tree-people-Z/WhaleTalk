import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from core.bilibili_api import BilibiliAPI
from core.chat_rhythm import advance_dm, dm_batch
from core.comment_events import CommentEventCollector
from utils.database import Database


def test_same_second_and_persistent_seqno(tmp_path):
    db = Database(str(tmp_path / 'messages.db'))
    try:
        a = dict(sender_uid=9, timestamp=10, msg_seqno=7, msg_key='a', content='第一句')
        b = dict(a, msg_seqno=8, msg_key='b', content='第二句')
        advance_dm(db, 9, a)
        batch, history = dm_batch([a, b], 9, db.dm_position(9))
        assert batch['content'] == '第二句'
        assert history == [a]
        advance_dm(db, 9, batch)
        advance_dm(db, 9, a)
        assert db.dm_position(9) == (10, 8, 'b')
        assert not dm_batch([a, b], 9, db.dm_position(9))[0]
    finally:
        db.dispose()


def test_at_checkpoint_survives_failed_second_page(tmp_path):
    db = Database(str(tmp_path / 'inbox.db'))
    api = BilibiliAPI.__new__(BilibiliAPI)
    events = CommentEventCollector(api, db, {}, set())
    events.uid = 1
    cursor = dict(id=44, time=100)
    db.save_inbox(1, [], {'since': 99}, cursor_id=-1)
    api.at_page = AsyncMock(side_effect=[
        ([dict(mid=2, rpid=45, at_time=101)], cursor), TimeoutError(),
        ([dict(mid=3, rpid=43, at_time=99)], {'is_end': True}),
    ])
    try:
        with pytest.raises(TimeoutError):
            asyncio.run(events._sync_at(set()))
        assert db.reply_checkpoint(1, -1)['cursor'] == cursor
        asyncio.run(events._sync_at(set()))
        assert {row['rpid'] for row in db.reply_inbox(1)} == {43, 45}
        assert db.reply_checkpoint(1, -1)['since'] == 101
        assert db.reply_checkpoint(1) == {}
    finally:
        db.dispose()


def test_existing_interactions_are_skipped():
    api = BilibiliAPI.__new__(BilibiliAPI)
    api.credential = object()
    api.is_blocked = lambda: False
    viewer = AsyncMock()
    viewer.get_relation.return_value = {'like': True, 'favorite': True}
    with patch('core.bilibili_interact.video.Video', return_value=viewer):
        assert asyncio.run(api.like_video(42))['skipped']
        assert asyncio.run(api.favorite_video(42))['skipped']
    viewer.get_relation.assert_awaited_once()
    viewer.like.assert_not_awaited()
    viewer.set_favorite.assert_not_awaited()
