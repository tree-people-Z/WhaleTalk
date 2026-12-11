import unittest

from core.agent_summary import (
    compact_tool_results,
    parse_model_audit,
    summary_mismatch,
)


class AgentSummaryTests(unittest.TestCase):
    def test_audit_parses_score_and_owner_mention(self):
        audit = parse_model_audit('审计：最高分 17/20；@主人 是')
        self.assertEqual(audit['max_score'], 17)
        self.assertTrue(audit['mentioned_owner'])
        self.assertEqual(parse_model_audit('本轮没有操作'), {})

    def test_mismatch_detects_claims_without_actions(self):
        self.assertIn(
            '点赞', summary_mismatch('给视频点赞并留言', ['搜索视频 鲸鱼娘：成功'])
        )
        self.assertEqual(summary_mismatch('搜索了鲸鱼娘', ['搜索视频：成功']), [])
        self.assertIn(
            '评论/留言',
            summary_mismatch(
                '看了两支视频，点赞并评论，正文里@了主人。审计：最高分 17/20',
                ['搜索视频 鲸鱼娘：成功', '点赞视频 123：成功'],
            ),
        )
        self.assertIn(
            '评论/留言',
            summary_mismatch('在评论区接了“越勤奋越成燃料”那句', ['点赞视频 123：成功']),
        )
        self.assertIn(
            '评论/留言',
            summary_mismatch('评论并留在评论区，还留了言', ['点赞视频 123：成功']),
        )
        self.assertIn(
            '评论/留言',
            summary_mismatch(
                '第一条评论失败，第二条点赞并评论了',
                ['点赞视频 123：成功'],
            ),
        )
        self.assertNotIn(
            '评论/留言',
            summary_mismatch(
                '检查了@消息（空）、私信会话和评论额度（正常）',
                ['检查@消息（0 条）：成功'],
            ),
        )
        self.assertNotIn(
            '评论/留言',
            summary_mismatch(
                '想评论，但接口返回视频不可访问，没发出去',
                ['获取视频信息 123：失败'],
            ),
        )
        self.assertNotIn(
            '评论/留言',
            summary_mismatch('只看了视频，评论里没@主人', ['读取视频素材：成功']),
        )

    def test_compaction_keeps_recent_tool_results_intact(self):
        messages = [
            {'role': 'user', 'content': '工具结果：' + ('x' * 2000)}
            for _ in range(6)
        ]
        compacted = compact_tool_results(messages, keep_recent=2, limit=100)
        self.assertEqual(compacted, 4)
        self.assertTrue(all(len(msg['content']) < 200 for msg in messages[:4]))
        self.assertIn('已压缩', messages[0]['content'])
        self.assertEqual(len(messages[-1]['content']), len('工具结果：' + 'x' * 2000))

    def test_compaction_ignores_short_and_non_tool_messages(self):
        messages = [
            {'role': 'user', 'content': '工具结果：short'},
            {'role': 'assistant', 'content': 'ok'},
        ]
        self.assertEqual(compact_tool_results(messages, keep_recent=0, limit=10), 0)


if __name__ == '__main__':
    unittest.main()
