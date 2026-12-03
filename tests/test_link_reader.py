import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from core.link_reader import (
    LinkReader,
    describe_github,
    parse_github_link,
)


class LinkParseTests(unittest.TestCase):
    def test_bv_and_short_link_are_normalized(self):
        reader = LinkReader(None, object())
        with patch('core.link_reader.describe_bilibili', AsyncMock(
            return_value={'platform': 'bilibili'}
        )) as describe:
            result = asyncio.run(reader.open('BV1iwxD6NECk'))
        self.assertEqual(result['platform'], 'bilibili')
        self.assertTrue(describe.await_count == 1)

    def test_github_link_kinds(self):
        repo = parse_github_link('https://github.com/o/r')
        self.assertEqual(repo['kind'], 'repo')
        blob = parse_github_link('https://github.com/o/r/blob/main/a.py')
        self.assertEqual((blob['kind'], blob['ref'], blob['path']),
                         ('blob', 'main', 'a.py'))
        issue = parse_github_link('https://github.com/o/r/issues/7')
        self.assertEqual((issue['kind'], issue['number']), ('issue', '7'))
        pull = parse_github_link('https://github.com/o/r/pull/8')
        self.assertEqual((pull['kind'], pull['number']), ('pull', '8'))
        raw = parse_github_link(
            'https://raw.githubusercontent.com/o/r/main/a.py'
        )
        self.assertEqual((raw['kind'], raw['path']), ('raw', 'a.py'))

    def test_unknown_domain_is_rejected(self):
        result = asyncio.run(LinkReader(None, None).open('https://example.com/x'))
        self.assertIn('error', result)
        self.assertIn('不支持', result['error'])

    def test_disabled_link_reader_rejects(self):
        class Config(dict):
            def get(self, key, default=None):
                return dict.get(self, key, default)

        config = Config({'link_reader.enabled': False})
        result = asyncio.run(
            LinkReader(config, None).open('https://github.com/o/r')
        )
        self.assertIn('关闭', result['error'])

    def test_github_repo_uses_api(self):
        payload = {
            'html_url': 'https://github.com/o/r',
            'full_name': 'o/r',
            'description': 'demo',
            'stargazers_count': 5,
            'forks_count': 1,
            'language': 'Python',
            'topics': ['ai'],
            'license': {'spdx_id': 'MIT'},
            'updated_at': '2026-01-01',
            'default_branch': 'main',
        }
        with patch('core.link_reader._github_api', return_value=payload):
            result = describe_github('https://github.com/o/r')
        self.assertEqual(result['kind'], 'repo')
        self.assertEqual(result['stars'], 5)
        self.assertEqual(result['license'], 'MIT')

    def test_bilibili_link_reads_video_info(self):
        class Bili:
            async def get_video_info(self, bvid):
                return {
                    'aid': 1,
                    'bvid': bvid,
                    'title': '标题',
                    'owner': 'UP',
                    'desc': '简介',
                    'duration': 60,
                }

        result = asyncio.run(
            LinkReader(None, Bili()).open(
                'https://www.bilibili.com/video/BV1iwxD6NECk'
            )
        )
        self.assertEqual(result['platform'], 'bilibili')
        self.assertEqual(result['title'], '标题')
        self.assertEqual(result['url'],
                         'https://www.bilibili.com/video/BV1iwxD6NECk')


if __name__ == '__main__':
    unittest.main()
