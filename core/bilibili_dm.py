"""B站私信与 @ 通知能力。"""

import json
import re
import time
from typing import Any, Dict, List

from bilibili_api import session as bili_session
from bilibili_api.session import EventType
from loguru import logger


class BiliDMMixin:
    @staticmethod
    def _message_text(message: Dict[str, Any]) -> str:
        """Extract readable text from a private-message payload."""
        content = message.get('content')
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except (TypeError, ValueError):
                return content.strip()
        if isinstance(content, dict):
            for key in ('content', 'text', 'title'):
                value = content.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return '[非文本消息]'
        return '' if content is None else str(content)

    async def unread_counts(self):
        if not self.credential:
            return {}
        cached = getattr(self, '_unread_snapshot', None)
        if cached and cached[0] is self.credential and time.monotonic() - cached[1] < 60:
            return cached[2]
        credential = self.credential
        try:
            data = await bili_session.get_unread_messages(credential)
            counts = {key: int(data.get(key) or 0) for key in ('reply', 'at', 'chat', 'like', 'coin', 'favorite')}
            self._unread_snapshot = (credential, time.monotonic(), counts, time.strftime('%H:%M'))
            return counts
        except Exception as exc:
            logger.debug(f'获取未读统计失败: {exc}')
            return {}

    async def at_page(self, cursor):
        data = await bili_session.get_at(
            self.credential, last_id=cursor.get('id'), at_time=cursor.get('time')
        )
        return self._parse_at(data, 0), data.get('cursor') or {}

    async def get_at_messages(self, since_time: int = 0) -> List[Dict[str, Any]]:
        if not self.credential:
            return []
        try:
            data = await bili_session.get_at(self.credential)
            return self._parse_at(data, int(since_time or 0))
        except Exception as exc:
            logger.debug(f"获取@消息失败: {exc}")
            return []

    @staticmethod
    def _parse_at(data, since_time):
        results = []
        for entry in (data or {}).get('items') or []:
            inner = entry.get('item') or {}
            user = entry.get('user') or {}
            at_time = int(entry.get('at_time') or 0)
            if at_time <= since_time:
                continue
            uri = inner.get('uri') or inner.get('native_uri') or ''
            match = re.search(r'(BV[0-9A-Za-z]+)', uri)
            if not match:
                continue
            bvid = match.group(1)
            source_id = inner.get('source_id') or inner.get('target_id')
            if not source_id:
                continue
            root_id = inner.get('root_id') or 0
            content = inner.get('source_content') or inner.get('title') or ''
            results.append({
                'rpid': int(source_id),
                'root_rpid': int(root_id) if root_id else int(source_id),
                'bvid': bvid,
                'aid': int(inner.get('subject_id') or 0),
                'user': user.get('nickname') or '',
                'mid': user.get('mid'),
                'content': content,
                'at_time': at_time,
                'type': 'at',
            })
        return results

    async def _session_pages(self, session_type):
        data = await bili_session.get_sessions(
            credential=self.credential, session_type=session_type
        )
        rows = list(data.get('session_list') or [])
        end = 0
        while data.get('has_more') and rows:
            stamp = int(rows[-1].get('session_ts') or 0)
            if not stamp or (end and stamp >= end):
                break
            end = stamp
            try:
                data = await bili_session.Api(
                    **bili_session.API['session']['get'], credential=self.credential
                ).update_params(
                    session_type=session_type, group_fold=1, unfollow_fold=0,
                    sort_rule=2, build=0, mobi_app='web', end_ts=end,
                ).result
            except Exception as exc:
                logger.warning(f'私信后续分页读取失败，下轮重新核对: {exc}')
                return rows, False
            page = data.get('session_list') or []
            if not page:
                break
            rows.extend(page)
        return rows, not data.get('has_more')

    async def _session_rows(self, session_type, refresh):
        credential = self.credential
        cached = getattr(self, '_dm_snapshot', None)
        now = time.monotonic()
        if (not refresh and session_type == 1 and cached
                and cached[0] is credential and now - cached[1] < 3600):
            if now - getattr(self, '_dm_last_check', 0) < 60:
                unread = await self.unread_counts()
                if unread.get('chat') == 0:
                    return cached[3].values()
            try:
                data = await bili_session.new_sessions(credential, begin_ts=cached[2])
                if not data.get('has_more') and 'session_list' in data:
                    merged = cached[3].copy()
                    for item in data.get('session_list') or []:
                        if item.get('session_type', 1) == 1 and item.get('talker_id'):
                            merged[item['talker_id']] = item
                    stamp = max([cached[2]] + [int(i.get('session_ts') or 0) for i in merged.values()])
                    self._dm_last_check = now
                    self._dm_snapshot = (credential, cached[1], stamp, merged)
                    return merged.values()
            except Exception as exc:
                logger.debug(f'增量会话检查失败，改为分页核对: {exc}')
        rows, complete = await self._session_pages(session_type)
        unique = {}
        for item in rows:
            unique.setdefault(item.get('talker_id'), item)
        stamp = max((int(i.get('session_ts') or 0) for i in rows), default=0)
        if session_type == 1 and complete and stamp:
            self._dm_last_check = now
            self._dm_snapshot = (credential, now, stamp, unique)
        return unique.values()

    async def get_private_sessions(self, session_type: int = 1, *, refresh: bool = False) -> List[Dict[str, Any]]:
        """获取私信会话列表。session_type: 1 私信, 4 全部。"""
        if not self.credential:
            return []
        try:
            rows = await self._session_rows(session_type, refresh)
        except Exception as exc:
            logger.warning(f"获取私信会话失败: {exc}")
            return []

        sessions = []
        for item in rows:
            talker_id = item.get('talker_id')
            if not talker_id:
                continue
            last = item.get('last_msg') or {}
            account = item.get('account_info') or {}
            sessions.append({
                'talker_id': int(talker_id),
                'session_type': item.get('session_type') or session_type,
                'name': account.get('name') or item.get('name') or f'UID {talker_id}',
                'unread': int(item.get('unread_count') or 0),
                'last_message': self._message_text(last),
                'last_sender_uid': last.get('sender_uid'),
                'archived_read': not item.get('unread_count') and bool(item.get('session_ts'))
                and int(item['session_ts']) < (time.time() - 48 * 3600) * 1000000,
                'last_timestamp': int(last.get('timestamp') or int(item.get('session_ts') or 0) // 1000000),
                'msg_seqno': int(last.get('msg_seqno') or item.get('max_seqno') or 0),
                'msg_key': str(last.get('msg_key') or ''),
            })
        sessions.sort(key=lambda row: row.get('last_timestamp') or 0, reverse=True)
        return sessions

    @staticmethod
    def _message_image_url(message: Dict[str, Any]) -> str:
        content = message.get('content')
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except (TypeError, ValueError):
                return ''
        if isinstance(content, dict):
            for key in ('url', 'image_url', 'img_src', 'original'):
                value = content.get(key)
                if isinstance(value, str) and value.startswith('http'):
                    return value
        return ''

    async def get_private_messages(
        self, talker_id: int, session_type: int = 1
    ) -> List[Dict[str, Any]]:
        """获取与某个用户的私信消息（按时间升序）。"""
        if not self.credential:
            return []
        try:
            data = await bili_session.fetch_session_msgs(
                talker_id=int(talker_id),
                credential=self.credential,
                session_type=session_type,
            )
        except Exception as exc:
            logger.warning(f"获取私信消息失败 talker={talker_id}: {exc}")
            return []

        messages = []
        for item in (data.get('messages') or []):
            if item.get('msg_type') == 5:  # 撤回的消息
                content = '[消息已撤回]'
            else:
                content = self._message_text(item)
            messages.append({
                'sender_uid': item.get('sender_uid'),
                'timestamp': int(item.get('timestamp') or 0),
                'content': content,
                'image_url': self._message_image_url(item),
                'msg_type': item.get('msg_type'),
                'msg_seqno': int(item.get('msg_seqno') or 0),
                'msg_key': str(item.get('msg_key') or ''),
            })
        messages.sort(key=lambda row: (row['timestamp'], row['msg_seqno']))
        return messages

    async def send_private_message(self, talker_id: int, text: str) -> bool:
        """给私信会话对象发送纯文本消息。"""
        if not self.credential or not talker_id or not text.strip():
            return False
        if str(talker_id).startswith('844424930'):
            logger.info(f"跳过B站系统私信会话: {talker_id}")
            return False
        try:
            await bili_session.send_msg(
                credential=self.credential,
                receiver_id=int(talker_id),
                msg_type=EventType.TEXT,
                content=text.strip(),
            )
            logger.info(f"私信发送成功: {talker_id}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"私信发送失败 {talker_id}: {self._short_error(str(exc))}")
            return False
