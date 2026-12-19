"""Comment/@ event collection and persistence."""

import asyncio
import json
import re
import time
from pathlib import Path
from typing import List, Dict, Any

from loguru import logger


class CommentEventCollector:
    # 自己视频评论的增量游标；测试里会替换成临时文件
    CURSOR_FILE = Path('data') / 'comment_cursor.json'
    # 回复上下文里最多带几条楼层消息，避免整串长对话撑爆提示词
    THREAD_CONTEXT_LIMIT = 10

    def __init__(self, bili, db, config, processed_rpids: set):
        self.bili = bili
        self.db = db
        self.config = config
        self.processed_rpids = processed_rpids

        self.uid = 0
        self._rotation = 0
        self._last_scan = 0
        self._unread = {}

    async def sync_notifications(self, uid, own, replied):
        sent = self.db.successful_reply_ids()
        state = self.db.reply_checkpoint(uid)
        since = state.get('since', int(time.time()) - 48 * 3600)
        high = state.get('high', since)
        cursor = state.get('cursor', {})
        for _ in range(4):
            page = await self.bili.reply_notifications(cursor)
            items = page['items']
            following = page['cursor']
            entries = []
            done = not items or following.get('is_end')
            for notice in items:
                timestamp = int(notice['reply_time'])
                if timestamp < since:
                    done = True
                    continue
                high = max(high, timestamp)
                item = notice['item']
                user = notice['user']
                if item.get('business_id') != 1 or item.get('type') not in ('video', 'reply'):
                    continue
                target = int(item.get('target_id') or 0)
                rid = int(item.get('source_id') or 0)
                aid = int(item.get('subject_id') or 0)
                if not rid or not aid or rid in own or str(user.get('mid')) == str(uid):
                    continue
                if item['type'] == 'reply' and target not in own:
                    continue
                match = re.search(r'BV[0-9A-Za-z]{10}', item.get('uri') or '')
                entry = dict(
                    rpid=rid, root_rpid=int(item.get('root_id') or target or rid),
                    aid=aid, bvid=match.group() if match else '',
                    user=user.get('nickname', ''), mid=user.get('mid'),
                    content=item.get('source_content') or '',
                    parent_content=item.get('target_reply_content') or '',
                    root_content=item.get('root_reply_content') or '',
                    video_title=item.get('title') or '', ctime=timestamp,
                    type='reply' if target else 'own_video',
                )
                if rid in replied:
                    entry['status'] = 'sent' if rid in sent else 'failed'
                elif rid in self.processed_rpids:
                    entry['status'] = 'skipped'
                entries.append(entry)
            if done:
                state = {'since': high}
            else:
                next_cursor = {'id': following['id'], 'time': following['time']}
                if next_cursor == cursor:
                    raise ValueError('回复通知游标未前进')
                cursor = next_cursor
                state = {'since': since, 'high': high, 'cursor': cursor}
            self.db.save_inbox(uid, entries, state)
            if done:
                break

    async def check_mentions(self) -> List[Dict[str, Any]]:
        """
        检查是否有人@我或回复我的评论

        Returns:
            未处理的@提醒和回复列表
        """
        self.uid = 0
        if not self.config.get('interaction.comment_monitor', False):
            return []

        try:
            mentions = []
            already_replied = self.db.get_replied_comment_ids()
            self.processed_rpids.update(already_replied)
            self.processed_rpids.update(self._load_skipped())
            # 自己发过的评论/回复不能当作“别人回复我”，否则会自问自答刷屏。
            own_rpids = self.db.get_own_comment_rpids()
            self.processed_rpids.update(own_rpids)
            self_uid = None
            self_name = ''
            try:
                self_info = await self.bili.get_self_info()
                self_uid = self_info.get('uid')
                self_name = self_info.get('name') or ''
            except Exception as exc:
                logger.debug(f"获取当前账号信息失败: {exc}")

            account = self_uid or getattr(getattr(self.bili, 'credential', None), 'dedeuserid', None)
            self.uid = int(account) if str(account).isdigit() else 0
            synced = False
            if self.uid and hasattr(type(self.bili), 'unread_counts'):
                self._unread = await self.bili.unread_counts()
            if self.uid and hasattr(type(self.bili), 'reply_notifications'):
                try:
                    await self.sync_notifications(self.uid, own_rpids, already_replied)
                    synced = True
                except Exception as exc:
                    logger.warning(f'回复通知读取中断，保留进度并继续扫描评论区: {exc}')

            # 通知每轮核对。未读为零时仅降低补充扫描频率。
            if (synced and self._last_scan and self._unread.get('reply') == 0
                    and time.monotonic() - self._last_scan < 1800):
                return []
            self._last_scan = time.monotonic()

            # 1. 检查我发送的评论和回复是否有回复
            # 同一个视频只拉一次评论，把我在这条视频下的多个楼层合并成一次请求；
            # 以前每条自己的评论都请求一次，20 条能打十几次同样的接口。
            # 窗口放宽到 50 条：回复可能落在几条评论之前，只看最近 20 条会漏。
            my_comments = self.db.get_recent_comments(limit=50, include_replies=True)
            found_rpids = set()
            self._round_comments = {}
            threads_by_aid = {}
            for my_comment in my_comments:
                aid = my_comment.get('aid')
                my_rpid = my_comment.get('rpid')
                if not aid or not my_rpid:
                    continue
                threads_by_aid.setdefault(int(aid), []).append(my_comment)

            # 每轮最多检查几个视频，避免窗口放宽后请求暴涨。
            try:
                max_threads = int(
                    self.config.get('interaction.max_threads_per_check', 12)
                )
            except (TypeError, ValueError):
                max_threads = 12
            if max_threads > 0 and len(threads_by_aid) > max_threads:
                # 前半固定查最新发言，其余按发言时间轮换。
                ids = list(threads_by_aid)
                latest = max_threads // 2
                pool = ids[latest:]
                start = self._rotation % len(pool)
                selected = ids[:latest] + (pool[start:] + pool[:start])[:max_threads - latest]
                self._rotation = (start + max_threads - latest) % len(pool)
                threads_by_aid = {aid: threads_by_aid[aid] for aid in selected}

            for aid, mine in threads_by_aid.items():
                roots = {
                    (item.get('thread_root') or item.get('rpid')) for item in mine
                }
                mine_by_rpid = {item.get('rpid'): item for item in mine}
                try:
                    comments = await self.bili.get_comments(
                        aid, count=50, include_replies=True,
                        root_rpids=roots,
                    )
                except Exception as e:  # noqa: BLE001
                    logger.debug(f"检查评论回复失败 aid={aid}: {e}")
                    continue

                self._round_comments[aid] = comments
                content_by_rpid = {
                    item.get('rpid'): item.get('content') or ''
                    for item in comments
                }
                history_by_id = {}
                for item in comments:
                    item_root = item.get('root') or item.get('rpid')
                    if not item_root:
                        continue
                    history_by_id[item.get('rpid')] = {
                        'parent': item.get('parent') or item.get('root'),
                        'root': item_root,
                        'is_me': (
                            (self_uid is not None and item.get('mid') == self_uid)
                            or (bool(self_name) and item.get('user') == self_name)
                            or item.get('rpid') in own_rpids
                        ),
                        'user': item.get('user') or '',
                        'content': (
                            item.get('content') or ''
                        )[:200],
                        'ctime': item.get('ctime') or 0,
                    }

                for comment in comments:
                    root = comment.get('root', 0)
                    parent = comment.get('parent', 0)
                    rpid = comment.get('rpid')

                    # 跳过自己发出的评论（含自动回复产生的楼层），避免自问自答。
                    if rpid in self.processed_rpids or rpid in found_rpids:
                        continue
                    if self_uid is not None and comment.get('mid') == self_uid:
                        logger.debug(f"跳过自己发出的评论: {rpid}")
                        continue
                    if self_name and comment.get('user') == self_name:
                        logger.debug(f"跳过自己账号的评论: {rpid}")
                        continue

                    # 只有直接回复我，或在我的楼里直接回复我，才算对我说；
                    # 别人在我的楼里回复另一个网友时，不要插话。
                    # 用“全部自己的 rpid”判断：对方点“回复”时 B站不一定写 @，
                    # 而我的那条回复可能已经不在最近 50 条里。
                    my_reply_targets = own_rpids | set(mine_by_rpid)
                    direct_to_me = parent in my_reply_targets
                    top_level_to_me = (
                        root in my_reply_targets and parent in (0, None, root)
                    )
                    if not (direct_to_me or top_level_to_me):
                        continue
                    source = mine_by_rpid.get(parent) or mine_by_rpid.get(root) or {}
                    thread_root = root or source.get('rpid') or rpid
                    thread_history = []
                    cursor = rpid
                    visited = set()
                    while cursor and cursor not in visited and len(thread_history) < self.THREAD_CONTEXT_LIMIT:
                        row = history_by_id.get(cursor)
                        if not row or row['root'] != thread_root:
                            break
                        visited.add(cursor)
                        thread_history.append(row)
                        cursor = row['parent']
                    thread_history.reverse()
                    mentions.append({
                        'rpid': rpid,
                        'root_rpid': thread_root,
                        'user': comment.get('user'),
                        'mid': comment.get('mid'),
                        'content': comment.get('content'),
                        'parent_content': content_by_rpid.get(parent, ''),
                        'root_content': content_by_rpid.get(root, ''),
                        'thread_history': thread_history,
                        'images': comment.get('images') or [],
                        'aid': aid,
                        'bvid': source.get('bvid'),
                        'type': 'reply',
                        'video_title': source.get('video_title', '')
                    })
                    found_rpids.add(rpid)
                    logger.info(
                        f"发现回复: {comment.get('user')} -> {comment.get('content')[:30]}"
                    )

                await asyncio.sleep(0.5)  # 避免请求过快

            # 2. 自己投稿视频下的评论（仅在“所有人”范围）
            from utils.reply_scope import REPLY_SCOPE_ALL, resolve_reply_scope
            if resolve_reply_scope(self.config) == REPLY_SCOPE_ALL:
                own_mentions = await self._check_own_video_comments(
                    self_uid, self_name, found_rpids
                )
                mentions = own_mentions + mentions

            logger.info(f"检查完成，发现 {len(mentions)} 条新回复")
            return mentions

        except Exception as e:
            logger.error(f"检查@提醒失败: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return []

    @staticmethod
    def _mentioned_users(content: str) -> list:
        if not content:
            return []
        return re.findall(r'@([^\s@:：,，。！!？?]+)', content)

    @staticmethod
    def _addressed_to_other(content: str, self_name: str) -> bool:
        """评论是否明确 @ 了别人；仅作为上下文，不再直接丢弃。"""
        names = CommentEventCollector._mentioned_users(content)
        if not names:
            return False
        if self_name and any(name == self_name for name in names):
            return False
        return True

    def _cursor_path(self) -> Path:
        return self.CURSOR_FILE

    def _load_cursor(self) -> dict:
        try:
            path = self._cursor_path()
            if path.is_file():
                data = json.loads(path.read_text(encoding='utf-8'))
                return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            pass
        return {}

    def _save_cursor(self, cursor: dict) -> None:
        try:
            path = self._cursor_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(cursor, ensure_ascii=False), encoding='utf-8'
            )
        except OSError as exc:  # noqa: BLE001
            logger.debug(f"保存评论游标失败: {exc}")

    def _new_comments_limit(self) -> int:
        """单轮最多返回多少条新评论（@ + 自己视频下）。"""
        try:
            value = int(
                self.config.get('interaction.max_new_comments_per_check', 30)
            )
        except (TypeError, ValueError):
            value = 30
        return max(5, min(value, 50))

    async def _check_own_video_comments(
        self, self_uid, self_name, found_rpids: set
    ) -> List[dict]:
        """检查自己投稿视频下的新评论；按 rpid 游标只取上次之后的新内容。"""
        try:
            video_limit = int(self.config.get('interaction.own_video_count', 10))
        except (TypeError, ValueError):
            video_limit = 10
        try:
            per_video_limit = int(
                self.config.get('interaction.max_own_video_replies_per_check', 10)
            )
        except (TypeError, ValueError):
            per_video_limit = 10
        max_new = self._new_comments_limit()
        if max_new <= 0:
            return []
        try:
            videos = await self.bili.get_own_videos(limit=video_limit)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"获取自己投稿视频失败: {exc}")
            return []

        cursor = self._load_cursor()
        cursor_dirty = False
        results = []
        for video in videos or []:
            if len(results) >= max_new:
                break
            aid = video.get('aid')
            if not aid:
                continue
            key = str(aid)
            try:
                last_rpid = int(cursor.get(key) or 0)
            except (TypeError, ValueError):
                last_rpid = 0
            newest_rpid = last_rpid
            video_added = 0
            try:
                reused = getattr(self, '_round_comments', {}).get(aid)
                for page in (1, 2):
                    if page == 1 and reused:
                        # 回复检查刚拉过这条视频，别再打一次接口
                        comments = reused
                    else:
                        comments = await self.bili.get_comments(
                            aid, sort=0, count=20, page=page
                        )
                    if not comments:
                        break
                    page_all_new = all(
                        int(item.get('rpid') or 0) > last_rpid
                        for item in comments
                    )
                    for comment in comments:
                        rpid = comment.get('rpid')
                        try:
                            rpid_value = int(rpid or 0)
                        except (TypeError, ValueError):
                            rpid_value = 0
                        newest_rpid = max(newest_rpid, rpid_value)
                        if rpid_value and rpid_value <= last_rpid:
                            # 上次已经看过这一条，增量跳过
                            continue
                        if not rpid or rpid in self.processed_rpids or rpid in found_rpids:
                            continue
                        # 只处理顶层评论，楼中楼由“回复我的评论”路径处理。
                        if comment.get('root') not in (0, None):
                            continue
                        if self_uid is not None and comment.get('mid') == self_uid:
                            continue
                        if self_name and comment.get('user') == self_name:
                            continue
                        content = comment.get('content') or ''
                        mentioned = self._mentioned_users(content)
                        results.append({
                            'rpid': rpid,
                            'root_rpid': rpid,
                            'user': comment.get('user'),
                            'mid': comment.get('mid'),
                            'content': comment.get('content'),
                            'mentioned_users': mentioned,
                            'addressed_to_other': self._addressed_to_other(
                                content, self_name
                            ),
                            'images': comment.get('images') or [],
                            'aid': aid,
                            'bvid': video.get('bvid'),
                            'type': 'own_video',
                            'video_title': video.get('title', ''),
                        })
                        found_rpids.add(rpid)
                        video_added += 1
                        if video_added >= max(0, per_video_limit):
                            break
                        if len(results) >= max_new:
                            break
                    # 第二页只在“冷启动之后整页都是新的”时才看：
                    # 评论按时间倒序，第二页只会更旧，平时没必要翻。
                    need_second_page = (
                        last_rpid > 0
                        and len(comments) >= 20
                        and page_all_new
                    )
                    if (len(results) >= max_new
                            or video_added >= max(0, per_video_limit)
                            or not need_second_page):
                        break
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"获取自己视频评论失败 aid={aid}: {exc}")
                continue
            finally:
                if newest_rpid > last_rpid:
                    cursor[key] = newest_rpid
                    cursor_dirty = True
            await asyncio.sleep(0.3)
        if cursor_dirty:
            self._save_cursor(cursor)
        if results:
            logger.info(f"自己视频下发现 {len(results)} 条待回复评论")
        return results

    def _load_skipped(self) -> set:
        try:
            path = Path('data') / 'skipped_mentions.json'
            if path.is_file():
                return set(int(item) for item in json.loads(path.read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            pass
        return set()

    def _mark_skipped(self, rpid: int) -> None:
        skipped = self._load_skipped()
        skipped.add(int(rpid))
        try:
            path = Path('data') / 'skipped_mentions.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            # 只留最近 1000 条会让旧“已处理”记录被挤掉，等评论重新出现在
            # 最近窗口里时又被当成新回复。已回复记录另有数据库兜底，
            # 这里保留更多，避免重复。
            path.write_text(
                json.dumps(sorted(skipped)[-5000:]), encoding='utf-8'
            )
        except OSError:
            pass

    def _load_at_seen(self) -> set:
        try:
            path = Path('data') / 'at_seen.json'
            if path.is_file():
                return set(int(item) for item in json.loads(path.read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            pass
        return set()

    def _mark_at_seen(self, rpid: int) -> None:
        seen = self._load_at_seen()
        seen.add(int(rpid))
        try:
            path = Path('data') / 'at_seen.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(sorted(seen)[-500:]), encoding='utf-8'
            )
        except OSError:
            pass

    async def _sync_at(self, seen):
        state = self.db.reply_checkpoint(self.uid, cursor_id=-1)
        cursor = state.get('cursor', {})
        since = state.get('since', int(time.time()) - 48 * 3600)
        high = state.get('high', since)
        if (not cursor and self._unread.get('at') == 0
                and time.time() - state.get('checked', 0) < 1800):
            return []
        collected = []
        for _ in range(4):
            items, following = await self.bili.at_page(cursor)
            entries = []
            for item in items:
                timestamp = item['at_time']
                high = max(high, timestamp)
                rid = item['rpid']
                if (timestamp < since or rid in seen or rid in self.processed_rpids
                        or str(item['mid']) == str(self.uid)):
                    continue
                entries.append(dict(item, ctime=timestamp, is_direct_at=True))
            done = following.get('is_end') or int(following.get('time') or 0) < since
            if done:
                state = {'since': high, 'checked': int(time.time())}
            else:
                next_page = {'id': following['id'], 'time': following['time']}
                if next_page == cursor:
                    raise ValueError('@通知游标未前进')
                cursor = next_page
                state = {'since': since, 'high': high, 'cursor': cursor}
            self.db.save_inbox(self.uid, entries, state, cursor_id=-1)
            collected.extend(entries)
            if done:
                break
        return collected

    async def check_at_messages(self) -> List[Dict[str, Any]]:
        """Read direct @ notifications, including comments in new threads."""
        if not self.config.get('interaction.comment_monitor', False):
            return []
        try:
            seen = self._load_at_seen()
            if self.uid and hasattr(type(self.bili), 'at_page'):
                return await self._sync_at(seen)
            items = await self.bili.get_at_messages(since_time=0)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"读取@消息失败: {exc}")
            return []
        results = []
        max_new = self._new_comments_limit()
        for item in items or []:
            rpid = item.get('rpid')
            if not rpid or rpid in seen or rpid in self.processed_rpids:
                continue
            item['is_direct_at'] = True
            results.append(item)
            if len(results) >= max_new:
                break
        return results

    @staticmethod
    def _is_owner_event(event: Dict[str, Any], owner_name: str, owner_uid: str) -> bool:
        mid = str(event.get('mid') or '')
        user = event.get('user') or ''
        return bool(
            (owner_uid and mid == str(owner_uid))
            or (owner_name and user == owner_name)
        )
