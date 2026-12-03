"""Read-only B站 / GitHub link reader.

Only a small allow-list of hosts is accepted:
- bilibili.com video pages, b23.tv short links
- github.com repository / blob / issue / pull pages, raw.githubusercontent.com

Nothing here posts, stars, or writes; it only turns a link into readable text.
"""

import asyncio
import re
from typing import Any, Dict
from urllib.parse import urlparse

import requests
from loguru import logger

from core.agent_protocol import normalize_bvid

MAX_BODY_CHARS = 6000
MAX_LIST_ITEMS = 30
TIMEOUT = 12.0

_BILI_HOSTS = {'bilibili.com', 'www.bilibili.com', 'm.bilibili.com', 'b23.tv'}
_GITHUB_HOSTS = {'github.com', 'www.github.com', 'raw.githubusercontent.com'}
_GITHUB_API = 'https://api.github.com'
_BROWSER_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/124.0 Safari/537.36'
    ),
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or '').lower()
    except ValueError:
        return ''


def _allowed_host(host: str, allow_bili: bool, allow_github: bool) -> bool:
    if allow_bili and (host in _BILI_HOSTS or host.endswith('.bilibili.com')):
        return True
    if allow_github and (host in _GITHUB_HOSTS):
        return True
    return False


def _clean_url(url: str) -> str:
    url = str(url or '').strip()
    if not url:
        return ''
    if url.startswith('//'):
        url = 'https:' + url
    if re.match(r'(BV[0-9A-Za-z]{10}|av\d+)', url, re.I) and '://' not in url:
        return f'https://www.bilibili.com/video/{url}'
    if not re.match(r'https?://', url, re.I):
        url = 'https://' + url
    return url


def _fetch(url: str, timeout: float = TIMEOUT) -> requests.Response:
    return requests.get(
        url,
        headers=_BROWSER_HEADERS,
        timeout=timeout,
        allow_redirects=True,
    )


def resolve_b23(url: str, timeout: float = TIMEOUT) -> str:
    """Follow a b23.tv short link to its final URL."""
    try:
        response = _fetch(url, timeout)
        return str(response.url)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f'解析 b23 短链失败 {url}: {exc}')
        return ''


def _bili_bvid_from_url(url: str) -> str:
    bvid = normalize_bvid(url)
    if bvid:
        return bvid
    match = re.search(r'/video/av(\d+)', url, re.I)
    if match:
        return f'av{match.group(1)}'
    return ''


def parse_github_link(url: str) -> Dict[str, str]:
    """Split a GitHub link into kind / owner / repo / ref / path / number."""
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    parts = [part for part in parsed.path.split('/') if part]
    if host == 'raw.githubusercontent.com':
        if len(parts) >= 3:
            return {
                'kind': 'raw',
                'owner': parts[0],
                'repo': parts[1],
                'ref': parts[2],
                'path': '/'.join(parts[3:]),
            }
        return {'kind': 'unknown'}
    if len(parts) < 2:
        return {'kind': 'unknown'}
    owner, repo = parts[0], parts[1]
    if repo.endswith('.git'):
        repo = repo[:-4]
    base = {'owner': owner, 'repo': repo}
    if len(parts) >= 4 and parts[2] == 'blob':
        return {**base, 'kind': 'blob', 'ref': parts[3],
                'path': '/'.join(parts[4:])}
    if len(parts) >= 4 and parts[2] == 'tree':
        return {**base, 'kind': 'tree', 'ref': parts[3],
                'path': '/'.join(parts[4:])}
    if len(parts) >= 4 and parts[2] == 'issues':
        return {**base, 'kind': 'issue', 'number': parts[3]}
    if len(parts) >= 4 and parts[2] == 'pull':
        return {**base, 'kind': 'pull', 'number': parts[3]}
    if len(parts) >= 4 and parts[2] == 'commit':
        return {**base, 'kind': 'commit', 'sha': parts[3]}
    return {**base, 'kind': 'repo'}


def _github_headers() -> Dict[str, str]:
    return {
        'Accept': 'application/vnd.github+json',
        'User-Agent': _BROWSER_HEADERS['User-Agent'],
    }


def _github_api(path: str) -> Any:
    response = requests.get(
        _GITHUB_API + path,
        headers=_github_headers(),
        timeout=TIMEOUT,
    )
    if response.status_code == 404:
        return {'error': 'GitHub 页面或接口不存在（404）'}
    if response.status_code == 403:
        return {'error': 'GitHub 接口限流（403），稍后再试'}
    response.raise_for_status()
    return response.json()


def _fetch_raw(owner: str, repo: str, ref: str, path: str) -> str:
    url = f'https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}'
    response = _fetch(url)
    response.raise_for_status()
    return response.text[:MAX_BODY_CHARS]


async def describe_bilibili(
    link: str, bili, frames: int = 0, comments: int = 5
) -> Dict[str, Any]:
    """Read a B站 video link into text via the existing BilibiliAPI."""
    bvid = _bili_bvid_from_url(link)
    if not bvid:
        return {'error': '这个 B 站链接里没有可识别的 BV / av 号'}
    if bvid.startswith('av') and hasattr(bili, 'get_video_info_by_aid'):
        try:
            info = await bili.get_video_info_by_aid(int(bvid[2:]))
            if info and info.get('bvid'):
                bvid = info['bvid']
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'解析 av 号失败 {bvid}: {exc}')
    try:
        info = await bili.get_video_info(bvid)
    except Exception as exc:  # noqa: BLE001
        return {'error': f'读取 B 站视频失败: {exc}'}
    if not info:
        return {'error': f'视频不存在或无法读取: {bvid}'}
    return {
        'platform': 'bilibili',
        'bvid': bvid,
        'aid': info.get('aid'),
        'url': f'https://www.bilibili.com/video/{bvid}',
        'title': info.get('title') or '',
        'owner': info.get('owner') or '',
        'description': str(info.get('desc') or '')[:1200],
        'duration': info.get('duration'),
        'note': '如需字幕、评论和画面，请再调用 inspect_video。',
    }


def describe_github(url: str) -> Dict[str, Any]:
    parsed = parse_github_link(url)
    kind = parsed.get('kind')
    if kind == 'unknown':
        return {'error': '无法识别的 GitHub 链接'}
    if kind == 'raw':
        try:
            text = _fetch_raw(
                parsed['owner'], parsed['repo'], parsed['ref'], parsed['path']
            )
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取 GitHub 文件失败: {exc}'}
        return {
            'platform': 'github',
            'kind': 'file',
            'url': url,
            'path': parsed['path'],
            'content': text,
            'truncated': len(text) >= MAX_BODY_CHARS,
        }
    owner, repo = parsed['owner'], parsed['repo']
    if kind == 'repo':
        try:
            data = _github_api(f'/repos/{owner}/{repo}')
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取 GitHub 仓库失败: {exc}'}
        if isinstance(data, dict) and data.get('error'):
            return data
        return {
            'platform': 'github',
            'kind': 'repo',
            'url': data.get('html_url') or url,
            'full_name': data.get('full_name'),
            'description': data.get('description') or '',
            'stars': data.get('stargazers_count'),
            'forks': data.get('forks_count'),
            'language': data.get('language'),
            'topics': (data.get('topics') or [])[:10],
            'license': (data.get('license') or {}).get('spdx_id'),
            'updated_at': data.get('updated_at'),
            'default_branch': data.get('default_branch'),
        }
    if kind == 'blob':
        try:
            text = _fetch_raw(
                owner, repo, parsed['ref'], parsed['path']
            )
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取 GitHub 文件失败: {exc}'}
        return {
            'platform': 'github',
            'kind': 'file',
            'url': url,
            'path': parsed['path'],
            'ref': parsed['ref'],
            'content': text,
            'truncated': len(text) >= MAX_BODY_CHARS,
        }
    if kind == 'tree':
        try:
            data = _github_api(
                f'/repos/{owner}/{repo}/contents/{parsed.get("path") or ""}'
                f'?ref={parsed["ref"]}'
            )
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取 GitHub 目录失败: {exc}'}
        if isinstance(data, dict) and data.get('error'):
            return data
        entries = [
            {'name': item.get('name'), 'type': item.get('type')}
            for item in (data if isinstance(data, list) else [])[:MAX_LIST_ITEMS]
            if isinstance(item, dict)
        ]
        return {
            'platform': 'github',
            'kind': 'directory',
            'url': url,
            'path': parsed.get('path') or '',
            'entries': entries,
        }
    if kind in ('issue', 'pull'):
        try:
            data = _github_api(
                f'/repos/{owner}/{repo}/issues/{parsed["number"]}'
            )
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取 GitHub 讨论失败: {exc}'}
        if isinstance(data, dict) and data.get('error'):
            return data
        return {
            'platform': 'github',
            'kind': kind,
            'url': data.get('html_url') or url,
            'title': data.get('title') or '',
            'state': data.get('state'),
            'user': (data.get('user') or {}).get('login'),
            'body': str(data.get('body') or '')[:MAX_BODY_CHARS],
            'labels': [
                item.get('name') for item in data.get('labels') or []
                if isinstance(item, dict)
            ][:10],
        }
    if kind == 'commit':
        try:
            data = _github_api(
                f'/repos/{owner}/{repo}/commits/{parsed["sha"]}'
            )
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取 GitHub commit 失败: {exc}'}
        if isinstance(data, dict) and data.get('error'):
            return data
        commit = data.get('commit') or {}
        return {
            'platform': 'github',
            'kind': 'commit',
            'url': data.get('html_url') or url,
            'sha': (data.get('sha') or parsed['sha'])[:12],
            'message': str((commit.get('message') or ''))[:2000],
            'author': (commit.get('author') or {}).get('name'),
            'date': (commit.get('author') or {}).get('date'),
            'files': [
                {
                    'filename': item.get('filename'),
                    'status': item.get('status'),
                    'additions': item.get('additions'),
                    'deletions': item.get('deletions'),
                }
                for item in (data.get('files') or [])[:MAX_LIST_ITEMS]
                if isinstance(item, dict)
            ],
        }
    return {'error': f'暂不支持这种 GitHub 链接: {kind}'}


class LinkReader:
    """Resolve one link into a compact, model-friendly summary."""

    def __init__(self, config=None, bili=None):
        self.config = config
        self.bili = bili

    def _enabled(self, key: str, default: bool = True) -> bool:
        if self.config is None:
            return default
        return bool(self.config.get(key, default))

    async def open(
        self, link: str, *, frames: int = 0, comments: int = 0
    ) -> Dict[str, Any]:
        if not self._enabled('link_reader.enabled'):
            return {'error': '链接读取已关闭'}
        url = _clean_url(link)
        if not url:
            return {'error': '链接为空'}
        host = _host(url)
        if not _allowed_host(
            host,
            self._enabled('link_reader.allow_bilibili'),
            self._enabled('link_reader.allow_github'),
        ):
            return {
                'error': (
                    f'不支持的链接域名: {host or "未知"}；'
                    '目前只读 B站视频链接和 GitHub 公开链接'
                )
            }
        if host == 'b23.tv':
            resolved = await asyncio.to_thread(resolve_b23, url)
            if not resolved:
                return {'error': 'b23 短链解析失败'}
            url = resolved
            host = _host(url)
            if not _allowed_host(
                host,
                self._enabled('link_reader.allow_bilibili'),
                False,
            ):
                return {'error': f'b23 短链指向了不支持的域名: {host}'}
        if host in _BILI_HOSTS or host.endswith('.bilibili.com'):
            if not self._enabled('link_reader.allow_bilibili'):
                return {'error': 'B站链接读取已关闭'}
            if self.bili is None:
                return {'error': '当前没有 B站接口，无法读取视频'}
            return await describe_bilibili(url, self.bili, frames, comments)
        if not self._enabled('link_reader.allow_github'):
            return {'error': 'GitHub 链接读取已关闭'}
        return await asyncio.to_thread(describe_github, url)


LINK_READER_TOOL = {
    'name': 'open_link',
    'description': (
        '打开一个公开链接并读取内容。支持 B站视频链接（含 b23.tv 短链、'
        'BV/av 号）和 GitHub 仓库/文件/目录/Issue/PR/commit。只读。'
        'B站视频只会返回标题和简介；要看字幕、评论、画面请再调用 inspect_video。'
    ),
    'parameters': {
        'url': 'string',
    },
}
