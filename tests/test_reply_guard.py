from core.reply_guard import claim_reply, release_reply
from utils.database import Database


def test_reply_guard_blocks_pending_and_recorded_targets(tmp_path):
    db = Database(str(tmp_path / 'history.db'))
    root, child = 100, 101
    try:
        assert claim_reply(db, root)
        assert not claim_reply(db, root)
        db.add_comment_record(
            aid=1, bvid='', content='回复', comment_type='reply',
            success=True, thread_root=root,
        )
        release_reply(root)
        assert not claim_reply(db, root)
        assert claim_reply(db, child)
    finally:
        release_reply(root)
        release_reply(child)
        db.close()
