"""Read-only web search exposed to the agents.

Default backend is Bing's HTML endpoint (no API key). Optional backends:
SearXNG, Tavily, Serper, Brave Search, 博查 (Bocha), and a generic JSON API.
"""

import asyncio
import base64
import html
import re
from typing import Any, Dict, List
from urllib.parse import unquote, urlparse

import requests
from loguru import logger

MAX_RESULTS = 8
MAX_SNIPPET = 240
API_PROVIDERS = {'tavily', 'serper', 'brave', 'bocha', 'custom'}
_BLOCKED_HOSTS = {
    'localhost', '127.0.0.1', '0.0.0.0', '::1',
}
_TAG_RE = re.compile(r'<[^>]+>')
_SPACE_RE = re.compile(r'\s+')
_DDG_RESULT_RE = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>'
    r'.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
    re.S,
)
_DDG_SNIPPET_RE = re.compile(
    r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>', re.S
)
_BING_BLOCK_RE = re.compile(
    r'<li class="b_algo".*?</li>', re.S
)
_BING_LINK_RE = re.compile(
    r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S
)
_BING_SNIPPET_RE = re.compile(
    r'<p[^>]*>(.*?)</p>', re.S
)


def _strip(text: str) -> str:
    text = re.sub(r'</?[A-Za-z][^>]*>', '', html.unescape(text or ''))
    return _SPACE_RE.sub(' ', text).strip()


def _resolve_ddg_url(href: str) -> str:
    """DuckDuckGo wraps links as /l/?uddg=<target>; unwrap to the real URL."""
    href = html.unescape(href or '')
    if href.startswith('//'):
        href = 'https:' + href
    # Bing wraps links as /ck/a?...&u=a1<base64url-of-target>
    if 'bing.com/ck/a' in href and 'u=a1' in href:
        try:
            raw = href.split('u=a1', 1)[1].split('&', 1)[0]
            raw += '=' * (-len(raw) % 4)
            target = base64.urlsafe_b64decode(raw).decode('utf-8')
            if target.startswith(('http://', 'https://')):
                return target
        except (ValueError, IndexError, UnicodeDecodeError):
            pass
    if 'uddg=' in href:
        try:
            target = href.split('uddg=', 1)[1].split('&', 1)[0]
            return unquote(target)
        except (IndexError, ValueError):
            return href
    return href


def _safe_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    host = (parsed.hostname or '').lower()
    if not host or host in _BLOCKED_HOSTS:
        return False
    return True


def parse_duckduckgo(html_text: str, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    results = []
    snippets = _DDG_SNIPPET_RE.findall(html_text or '')
    for index, match in enumerate(_DDG_RESULT_RE.finditer(html_text or '')):
        href, title = match.group(1), match.group(2)
        snippet = snippets[index] if index < len(snippets) else ''
        url = _resolve_ddg_url(href)
        if not _safe_url(url):
            continue
        results.append({
            'title': _strip(title)[:120],
            'url': url,
            'snippet': _strip(snippet)[:MAX_SNIPPET],
        })
        if len(results) >= limit:
            break
    return results


def parse_searxng(payload: Any, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    items = payload.get('results') if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get('url') or '')
        if not _safe_url(url):
            continue
        results.append({
            'title': str(item.get('title') or '')[:120],
            'url': url,
            'snippet': str(item.get('content') or '')[:MAX_SNIPPET],
        })
        if len(results) >= limit:
            break
    return results


def parse_bing(html_text: str, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    results = []
    for block in _BING_BLOCK_RE.findall(html_text or ''):
        link = _BING_LINK_RE.search(block)
        if not link:
            continue
        url = _resolve_ddg_url(html.unescape(link.group(1)))
        if not _safe_url(url):
            continue
        snippet = ''
        for candidate in _BING_SNIPPET_RE.findall(block):
            cleaned = _strip(candidate)
            if len(cleaned) >= 30:
                snippet = cleaned
                break
        results.append({
            'title': _strip(link.group(2))[:120],
            'url': url,
            'snippet': snippet[:MAX_SNIPPET],
        })
        if len(results) >= limit:
            break
    return results


def _result(title: Any, url: Any, snippet: Any) -> Dict[str, str]:
    return {
        'title': str(title or '')[:120],
        'url': str(url or ''),
        'snippet': str(snippet or '')[:MAX_SNIPPET],
    }


def _collect(items: Any, *, title_key: str, url_key: str,
             snippet_keys: tuple, limit: int) -> List[Dict[str, str]]:
    if not isinstance(items, list):
        return []
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get(url_key) or '')
        if not _safe_url(url):
            continue
        snippet = ''
        for key in snippet_keys:
            if item.get(key):
                snippet = item.get(key)
                break
        results.append(_result(item.get(title_key), url, snippet))
        if len(results) >= limit:
            break
    return results


def parse_tavily(payload: Any, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    items = payload.get('results') if isinstance(payload, dict) else payload
    return _collect(
        items, title_key='title', url_key='url',
        snippet_keys=('content', 'snippet'), limit=limit,
    )


def parse_serper(payload: Any, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    items = payload.get('organic') if isinstance(payload, dict) else payload
    return _collect(
        items, title_key='title', url_key='link',
        snippet_keys=('snippet', 'description'), limit=limit,
    )


def parse_brave(payload: Any, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    items = None
    if isinstance(payload, dict):
        web = payload.get('web')
        if isinstance(web, dict):
            items = web.get('results')
    return _collect(
        items, title_key='title', url_key='url',
        snippet_keys=('description', 'snippet'), limit=limit,
    )


def parse_bocha(payload: Any, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    items = None
    if isinstance(payload, dict):
        data = payload.get('data')
        if isinstance(data, dict):
            pages = data.get('webPages')
            if isinstance(pages, dict):
                items = pages.get('value')
    return _collect(
        items, title_key='name', url_key='url',
        snippet_keys=('summary', 'snippet', 'description'), limit=limit,
    )


def parse_custom(payload: Any, limit: int = MAX_RESULTS) -> List[Dict[str, str]]:
    items = payload
    if isinstance(payload, dict):
        for key in ('results', 'data', 'items', 'organic'):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
    if not isinstance(items, list):
        return []
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(
            item.get('url') or item.get('link') or item.get('href') or ''
        )
        if not _safe_url(url):
            continue
        snippet = (
            item.get('snippet') or item.get('content') or
            item.get('description') or item.get('summary') or ''
        )
        results.append(_result(
            item.get('title') or item.get('name'), url, snippet
        ))
        if len(results) >= limit:
            break
    return results


class WebSearch:
    """Small, read-only search client with a hard timeout and result cap."""

    def __init__(self, config=None, timeout: float = 10.0):
        self.config = config
        if config is not None and timeout == 10.0:
            try:
                timeout = float(config.get('web_search.timeout_seconds', 10))
            except (TypeError, ValueError):
                timeout = 10.0
        self.timeout = max(3.0, float(timeout or 10.0))
        self.user_agent = (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
            'AppleWebKit/537.36 (KHTML, like Gecko) '
            'Chrome/124.0 Safari/537.36'
        )

    @property
    def enabled(self) -> bool:
        if self.config is None:
            return True
        return bool(self.config.get('web_search.enabled', True))

    def _endpoint(self) -> str:
        if self.config is None:
            return ''
        return str(self.config.get('web_search.searxng_url') or '').strip()

    def _provider(self) -> str:
        if self.config is None:
            return 'bing'
        return str(self.config.get('web_search.provider') or 'bing').strip().lower()

    def _cfg(self, key: str, default: str = '') -> str:
        if self.config is None:
            return default
        return str(self.config.get(f'web_search.{key}') or default).strip()

    def _api_search(
        self, provider: str, query: str, limit: int, headers: dict
    ) -> List[Dict[str, str]]:
        """Call one provider's JSON API; returns [] when no key is configured."""
        key = self._cfg('api_key')
        if not key:
            return []
        if provider == 'tavily':
            response = requests.post(
                'https://api.tavily.com/search',
                json={
                    'api_key': key,
                    'query': query,
                    'max_results': limit,
                    'search_depth': 'basic',
                },
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return parse_tavily(response.json(), limit)
        if provider == 'serper':
            response = requests.post(
                'https://google.serper.dev/search',
                json={'q': query, 'num': limit},
                headers={**headers, 'X-API-KEY': key},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return parse_serper(response.json(), limit)
        if provider == 'brave':
            response = requests.get(
                'https://api.search.brave.com/res/v1/web/search',
                params={'q': query, 'count': limit},
                headers={
                    **headers,
                    'X-Subscription-Token': key,
                    'Accept': 'application/json',
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            return parse_brave(response.json(), limit)
        if provider == 'bocha':
            response = requests.post(
                'https://api.bochaai.com/v1/web-search',
                json={
                    'query': query,
                    'summary': True,
                    'count': limit,
                },
                headers={**headers, 'Authorization': f'Bearer {key}'},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return parse_bocha(response.json(), limit)
        if provider == 'custom':
            endpoint = self._cfg('api_url')
            if not endpoint:
                return []
            response = requests.get(
                endpoint,
                params={'q': query, 'query': query, 'limit': limit},
                headers={**headers, 'Authorization': f'Bearer {key}'},
                timeout=self.timeout,
            )
            response.raise_for_status()
            return parse_custom(response.json(), limit)
        return []

    def _search_sync(self, query: str, limit: int) -> List[Dict[str, str]]:
        endpoint = self._endpoint()
        headers = {
            'User-Agent': self.user_agent,
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        }
        provider = self._provider()
        if provider in API_PROVIDERS:
            try:
                results = self._api_search(provider, query, limit, headers)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f'搜索 API {provider} 调用失败: {exc}')
                results = []
            if results:
                return results
            # 没有配置 Key 或 API 失败时，继续走网页搜索兜底
        if endpoint:
            response = requests.get(
                endpoint,
                params={'q': query, 'format': 'json'},
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            results = parse_searxng(response.json(), limit)
            if results:
                return results
        if provider == 'duckduckgo':
            response = requests.post(
                'https://html.duckduckgo.com/html/',
                data={'q': query, 'kl': 'cn-zh'},
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
            results = parse_duckduckgo(response.text, limit)
            if results or self._endpoint():
                return results
        # Bing 的 HTML 端点无需密钥，比 DuckDuckGo 的 202 反爬页稳定。
        response = requests.get(
            'https://www.bing.com/search',
            params={'q': query, 'setlang': 'zh-Hans'},
            headers=headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return parse_bing(response.text, limit)

    async def search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        query = str(query or '').strip()
        if not query:
            return {'error': '搜索关键词为空'}
        if not self.enabled:
            return {'error': '网络搜索已关闭'}
        try:
            limit = max(1, min(int(limit or 5), MAX_RESULTS))
        except (TypeError, ValueError):
            limit = 5
        try:
            results = await asyncio.to_thread(self._search_sync, query, limit)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f'网络搜索失败: {exc}')
            return {'error': f'网络搜索失败: {exc}'}
        if not results:
            return {'query': query, 'results': [], 'note': '没有找到结果'}
        return {'query': query, 'results': results}


WEB_SEARCH_TOOL = {
    'name': 'web_search',
    'description': (
        '用搜索引擎查公开网页。适合核实事实、查资料、查最新消息。'
        '只读，不会发帖或改任何东西。返回标题、链接和摘要。'
    ),
    'parameters': {
        'query': 'string',
        'limit': 'int(可选，1-8，默认5)',
    },
}
