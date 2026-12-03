import unittest

from core.web_search import (
    WebSearch,
    parse_bing,
    parse_bocha,
    parse_brave,
    parse_custom,
    parse_duckduckgo,
    parse_searxng,
    parse_serper,
    parse_tavily,
)


class WebSearchParseTests(unittest.TestCase):
    def test_duckduckgo_results_are_unwrapped_and_cleaned(self):
        html = (
            '<a class="result__a" href="//duckduckgo.com/l/?uddg='
            'https%3A%2F%2Fexample.com%2Fa&amp;rut=1">'
            'Hello <b>World</b></a>'
            '<a class="result__snippet">A short <b>snippet</b>.</a>'
        )
        results = parse_duckduckgo(html)
        self.assertEqual(results[0]['url'], 'https://example.com/a')
        self.assertEqual(results[0]['title'], 'Hello World')
        self.assertEqual(results[0]['snippet'], 'A short snippet.')

    def test_duckduckgo_drops_non_http_and_localhost(self):
        html = (
            '<a class="result__a" href="javascript:alert(1)">bad</a>'
            '<a class="result__snippet">x</a>'
            '<a class="result__a" href="http://127.0.0.1/secret">local</a>'
            '<a class="result__snippet">y</a>'
        )
        self.assertEqual(parse_duckduckgo(html), [])

    def test_searxng_is_limited(self):
        payload = {
            'results': [
                {'title': f't{i}', 'url': f'https://e.com/{i}', 'content': 'c'}
                for i in range(10)
            ]
        }
        self.assertEqual(len(parse_searxng(payload, limit=3)), 3)

    def test_bing_redirect_is_decoded(self):
        target = 'https://example.com/article'
        encoded = (
            __import__('base64').urlsafe_b64encode(target.encode())
            .decode().rstrip('=')
        )
        html = (
            '<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?'
            f'!&amp;&amp;p=abc&amp;u=a1{encoded}&amp;ntb=1">Title</a></h2>'
            '<p>A long enough snippet for the search result body text.</p></li>'
        )
        results = parse_bing(html)
        self.assertEqual(results[0]['url'], target)
        self.assertEqual(results[0]['title'], 'Title')
        self.assertIn('long enough snippet', results[0]['snippet'])

    def test_empty_query_is_rejected(self):
        import asyncio
        result = asyncio.run(WebSearch(None).search('   '))
        self.assertIn('error', result)


class SearchApiParseTests(unittest.TestCase):
    def test_tavily(self):
        payload = {'results': [
            {'title': 'T', 'url': 'https://e.com/a', 'content': 'C'},
        ]}
        self.assertEqual(parse_tavily(payload)[0]['snippet'], 'C')

    def test_serper(self):
        payload = {'organic': [
            {'title': 'T', 'link': 'https://e.com/a', 'snippet': 'S'},
        ]}
        self.assertEqual(parse_serper(payload)[0]['url'], 'https://e.com/a')

    def test_brave(self):
        payload = {'web': {'results': [
            {'title': 'T', 'url': 'https://e.com/a', 'description': 'D'},
        ]}}
        self.assertEqual(parse_brave(payload)[0]['snippet'], 'D')

    def test_bocha(self):
        payload = {'data': {'webPages': {'value': [
            {'name': 'T', 'url': 'https://e.com/a', 'summary': 'SU'},
        ]}}}
        self.assertEqual(parse_bocha(payload)[0]['title'], 'T')

    def test_custom_accepts_common_shapes(self):
        payload = {'results': [
            {'name': 'T', 'href': 'https://e.com/a', 'summary': 'SU'},
        ]}
        result = parse_custom(payload)
        self.assertEqual(result[0]['url'], 'https://e.com/a')
        self.assertEqual(result[0]['snippet'], 'SU')

    def test_api_provider_requires_key(self):
        class Config(dict):
            def get(self, key, default=None):
                return dict.get(self, key, default)

        config = Config({'web_search.provider': 'tavily'})
        client = WebSearch(config)
        self.assertEqual(
            client._api_search('tavily', 'q', 3, {}), []
        )


if __name__ == '__main__':
    unittest.main()
