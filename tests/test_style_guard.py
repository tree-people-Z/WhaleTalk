import unittest

from core.style_guard import (
    clean_rewrite,
    find_style_issues,
    prepare_outgoing_text,
)


class _FakeAI:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    async def chat(self, *_args, **_kwargs):
        self.calls += 1
        return self.reply


class _FakeDB:
    def __init__(self, recent, titles=None):
        self.recent = recent
        self.titles = titles or []

    def get_recent_own_comments(self, limit=20):
        return self.recent[:limit]

    def get_growth_items(self, kinds=None, limit=40):
        return [
            {'id': index, 'title': title, 'content': ''}
            for index, title in enumerate(self.titles)
        ]


class _FakeConfig:
    def get(self, key, default=None):
        return True if key == 'evolution.anti_repetition' else default


class StyleGuardTests(unittest.IsolatedAsyncioTestCase):
    def test_ai_summary_tone_is_flagged(self):
        issues = find_style_issues(
            '这不是速度问题，而是态度问题。说到底，这才是值得我们在意的。',
            [], [],
        )
        self.assertTrue(any(
            '对仗' in item or '总结' in item or '拔高' in item
            for item in issues
        ))

    def test_acknowledgement_is_flagged(self):
        self.assertEqual(
            find_style_issues('这句我认，下次我先把锅里的火关了。', [], []),
            ['“我认”这种收尾表态已经用滥了，直接说事'],
        )

    def test_reused_acknowledgement_closers_are_flagged(self):
        for text in (
            '这句我认，下次先关火。',
            '行，这次认了。',
            '这条我记下了。',
            '这个我服了。',
        ):
            issues = find_style_issues(text, [], [])
            self.assertTrue(any('收尾表态' in item for item in issues), text)
        self.assertEqual(
            find_style_issues('我承认这次是我急了。', [], []),
            [],
        )
        self.assertEqual(
            find_style_issues('我认真看完了，也认同这个说法。', [], []),
            [],
        )

    def test_multiple_dashes_are_flagged_as_copywriting(self):
        issues = find_style_issues(
            '镜头很稳——手也没抖——就是太短了', [], []
        )
        self.assertTrue(any('破折号' in item for item in issues))

    def test_frequent_recent_dashes_are_flagged(self):
        recent = ['这个不错——真的', '有点意思——下次再看', '别急——我先吃口饭']
        issues = find_style_issues('我也觉得——这段挺稳', recent, [])
        self.assertTrue(any('破折号' in item for item in issues))

    def test_detects_repeated_opener_and_catchphrase(self):
        recent = ['哼，这个不错', '哼，才不是呢', '哼，好吧']
        issues = find_style_issues('哼，这个视频真棒', recent, [])
        self.assertTrue(any('开头' in issue for issue in issues))
        self.assertTrue(any('口头禅' in issue for issue in issues))

    def test_detects_duplicate_and_term_reuse(self):
        recent = ['完全一样的内容', '我绷不住了', '我绷不住了', '我绷不住了']
        issues = find_style_issues(
            '完全一样的内容', recent, ['绷不住了']
        )
        self.assertTrue(any('几乎一样' in issue for issue in issues))
        issues = find_style_issues('绷不住了哈哈', recent, ['绷不住了'])
        self.assertTrue(any('刚学到' in issue for issue in issues))

    def test_clean_rewrite_rejects_short_or_lost_mention(self):
        original = '@主人 这个视频讲得真好'
        self.assertEqual(clean_rewrite('太短', original), original)
        self.assertEqual(clean_rewrite('这个视频讲得真好', original), original)
        self.assertEqual(
            clean_rewrite('@主人 这个镜头切得真稳', original),
            '@主人 这个镜头切得真稳',
        )

    async def test_no_issue_does_not_call_model(self):
        ai = _FakeAI('不会用到')
        result = await prepare_outgoing_text(
            ai, _FakeDB(['完全不同的内容']), _FakeConfig(), '一个全新的评论'
        )
        self.assertEqual(result, '一个全新的评论')
        self.assertEqual(ai.calls, 0)

    async def test_rewrite_cannot_swap_closers(self):
        result = await prepare_outgoing_text(
            _FakeAI('齿轮转对了，这点我认。'), _FakeDB([]), _FakeConfig(),
            '齿轮转对了，我记下了。',
        )
        self.assertEqual(result, '齿轮转对了。')
        self.assertEqual(clean_rewrite('好呀', '好呀，我认。'), '好呀')
        self.assertEqual(find_style_issues('我确认了时间。', [], []), [])

    async def test_issue_triggers_one_rewrite(self):
        ai = _FakeAI('这镜头切得真稳，我盯着看了两遍。')
        result = await prepare_outgoing_text(
            ai,
            _FakeDB(['哼，这个不错', '哼，才不是呢', '哼，好吧']),
            _FakeConfig(),
            '哼，这个视频真棒',
        )
        self.assertEqual(result, '这镜头切得真稳，我盯着看了两遍。')
        self.assertEqual(ai.calls, 1)


    def test_body_word_used_too_often_is_flagged(self):
        recent = ['尾巴都翘起来了呢', '尾巴贴着椅背', '尾巴快拖地了']
        issues = find_style_issues('这句我尾巴都直了', recent, [])
        self.assertTrue(any('尾巴' in issue for issue in issues))

    def test_same_ending_as_recent_comments_is_flagged(self):
        recent = ['先不说了，白饭留一碗在锅里', '别熬了，白饭留一碗在锅里']
        issues = find_style_issues('我也饿了，白饭留一碗在锅里', recent, [])
        self.assertTrue(any('结尾' in issue for issue in issues))


if __name__ == '__main__':
    unittest.main()
