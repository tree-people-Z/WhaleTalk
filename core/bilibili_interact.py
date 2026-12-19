"""B站视频互动、动态与弹幕。"""

import random
import time

from bilibili_api import dynamic, favorite_list, user, video
from bilibili_api.user import RelationType
from bilibili_api.utils.danmaku import Danmaku
from loguru import logger


class BiliInteractMixin:
    async def _video_relation(self, aid, viewer):
        cache = getattr(self, '_relations', None)
        if cache is None:
            cache = self._relations = {}
        key = (getattr(self.credential, 'dedeuserid', None), aid)
        old = cache.get(key)
        if old and time.monotonic() - old[0] < 30:
            return old[1]
        try:
            state = await viewer.get_relation()
        except Exception as exc:
            logger.debug(f'视频关系查询失败，回退单项查询: {exc}')
            return {}
        if not isinstance(state, dict):
            return {}
        if len(cache) >= 100:
            cache.pop(next(iter(cache)))
        cache[key] = (time.monotonic(), state)
        return state

    async def like_video(self, aid: int) -> bool | dict:
        """给视频点赞；已有点赞单独标为跳过。"""
        if not self.credential:
            logger.error("未登录，无法点赞")
            return False
        if self.is_blocked():
            logger.warning("当前处于风控状态，跳过点赞")
            return False
        try:
            viewer = video.Video(aid=aid, credential=self.credential)
            state = await self._video_relation(aid, viewer)
            liked = state.get('like')
            if liked is None:
                liked = await viewer.has_liked()
            if liked:
                return {'skipped': '已经点过赞'}
            await viewer.like(True)
            state['like'] = True
            logger.info(f"点赞视频成功: aid={aid}")
            return True
        except Exception as e:  # noqa: BLE001
            message = str(e)
            if any(keyword in message for keyword in ('65006', '已经赞', '已点赞')):
                return {'skipped': '已经点过赞'}
            logger.warning(f"点赞视频失败 aid={aid}: {self._short_error(message)}")
            return False

    async def report_watch(self, bvid: str) -> bool:
        """上报一次观看进度，让账号更像真实观众（低频使用）。"""
        if not self.credential or self.is_blocked():
            return False
        try:
            viewer = video.Video(bvid=bvid, credential=self.credential)
            info = await viewer.get_info()
            duration = int(info.get('duration') or 0)
            cid = info.get('cid')
            await viewer.report_start_watching(page_index=0)
            if duration and cid:
                progress = max(1, int(duration * random.uniform(0.2, 0.7)))
                await viewer.report_watch_history(progress=progress, cid=cid)
            logger.info(f"已上报观看进度: {bvid}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"上报观看进度失败 {bvid}: {self._short_error(str(exc))}")
            return False

    async def favorite_video(self, aid: int) -> bool | dict:
        """把视频收藏到默认收藏夹（已收藏则跳过）。"""
        if not self.credential or self.is_blocked():
            return False
        try:
            viewer = video.Video(aid=aid, credential=self.credential)
            state = await self._video_relation(aid, viewer)
            saved = state.get('favorite')
            if saved is None:
                saved = await viewer.has_favoured()
            if saved:
                return {'skipped': '已经收藏'}
            info = await self.get_self_info()
            uid = info.get('uid')
            if not uid:
                return False
            data = await favorite_list.get_video_favorite_list(
                uid, credential=self.credential
            )
            folders = (data or {}).get('list') or []
            if not folders:
                return False
            folder_id = int(folders[0].get('id'))
            await viewer.set_favorite([folder_id])
            state['favorite'] = True
            logger.info(f"收藏视频成功: aid={aid} folder={folder_id}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"收藏视频失败 aid={aid}: {self._short_error(str(exc))}")
            return False

    async def follow_user(self, uid: int) -> bool | dict:
        """关注想继续看的 UP 主，已关注时不重复操作。"""
        if not self.credential or not uid or uid < 1 or self.is_blocked():
            return False
        try:
            info = await self.get_self_info()
            if str(info.get('uid')) == str(uid):
                return False
            target = user.User(uid, credential=self.credential)
            relation = await target.get_relation()
            attr = int((relation.get('relation') or relation).get('attribute', 0))
            if attr in (1, 2, 6):
                return {'skipped': '已关注，未重复操作'}
            if attr != 0:
                return {'skipped': '保留现有关系'}
            await target.modify_relation(RelationType.SUBSCRIBE)
            logger.info(f"关注用户成功: {uid}")
            return True
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if any(keyword in message for keyword in ('已经关注', '已关注')):
                return {'skipped': '已关注，未重复操作'}
            logger.warning(f"关注用户失败 {uid}: {self._short_error(message)}")
            return False

    async def follow_video_author(self, bvid: str) -> bool | dict:
        """关注指定 BV 号的 UP 主，无需先评论。"""
        info = await self.get_video_info(bvid)
        if not info:
            return False
        aid = int(info.get('aid') or 0)
        state = {}
        if aid and self.credential and not self.is_blocked():
            state = await self._video_relation(aid, video.Video(aid=aid, credential=self.credential))
            if state.get('attention'):
                return {'skipped': '已关注，未重复操作'}
        result = await self.follow_user(int(info.get('owner_mid') or 0))
        if aid and result is True:
            state['attention'] = True
        return result

    async def like_latest_user_dynamic(self, uid: int) -> bool:
        """给某个 UP 最近一条动态点赞（低频行为）。"""
        if not self.credential or not uid or self.is_blocked():
            return False
        try:
            data = await user.User(uid, credential=self.credential).get_dynamics_new()
            for item in (data or {}).get('items') or []:
                dynamic_id = item.get('id_str') or item.get('id')
                if not dynamic_id:
                    continue
                await dynamic.Dynamic(
                    int(dynamic_id), credential=self.credential
                ).set_like(True)
                logger.info(f"点赞动态成功: uid={uid} dynamic={dynamic_id}")
                return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"点赞动态失败 uid={uid}: {self._short_error(str(exc))}")
        return False

    async def like_video_author_dynamic(self, bvid: str) -> bool:
        info = await self.get_video_info(bvid)
        if not info:
            return False
        return await self.like_latest_user_dynamic(info.get('owner_mid') or 0)

    async def post_video_dynamic(self, bvid: str, title: str) -> bool:
        """把视频分享成一条纯文本动态（低频、需显式开启）。"""
        if not self.credential or self.is_blocked():
            return False
        try:
            text = (
                f"看到这个视频：{title}\n"
                f"https://www.bilibili.com/video/{bvid}"
            )
            payload = dynamic.BuildDynamic.create_by_args(text=text)
            await dynamic.send_dynamic(payload, self.credential)
            logger.info(f"发布视频动态成功: {bvid}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"发布动态失败 {bvid}: {self._short_error(str(exc))}")
            return False

    async def send_danmaku(self, bvid: str, text: str, dm_time: float = 1.0) -> bool:
        if not self.credential or self.is_blocked():
            return False
        try:
            await video.Video(bvid=bvid, credential=self.credential).send_danmaku(
                danmaku=Danmaku(text=text[:100], dm_time=max(0.0, dm_time))
            )
            logger.info(f"弹幕发送成功: {bvid}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"弹幕发送失败 {bvid}: {self._short_error(str(exc))}")
            return False

    async def like_video_danmaku(self, bvid: str) -> bool:
        if not self.credential or self.is_blocked():
            return False
        try:
            viewer = video.Video(bvid=bvid, credential=self.credential)
            danmakus = await viewer.get_danmakus(page_index=0)
            for danmaku in danmakus or []:
                dmid = getattr(danmaku, 'id_str', None) or getattr(danmaku, 'id', None)
                if dmid:
                    await viewer.like_danmaku(dmid=int(dmid), page_index=0)
                    logger.info(f"弹幕点赞成功: {bvid}")
                    return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"弹幕点赞失败 {bvid}: {self._short_error(str(exc))}")
        return False

    async def coin_video(self, aid: int, num: int = 1) -> bool | dict:
        """num 是该视频累计投币目标（1 或 2），只补差额。"""
        if not self.credential or self.is_blocked() or aid <= 0 or num not in (1, 2):
            return False
        try:
            viewer = video.Video(aid=aid, credential=self.credential)
            info = await viewer.get_info()
            me = await self.get_self_info()
            if str(info.get('owner', {}).get('mid')) == str(me.get('uid')):
                return {'skipped': '自己的视频'}
            limit = 1 if str(info.get('copyright')) == '2' else 2
            state = await self._video_relation(aid, viewer)
            paid = state.get('coin')
            if type(paid) is not int:
                paid = int(await viewer.get_pay_coins())
            if paid < 0:
                return False
            if paid >= limit:
                return {'skipped': '该视频已投满，本次未消耗硬币'}
            amount = min(num, limit) - paid
            if amount <= 0:
                return {'skipped': '此前已投到目标数量，本次未消耗硬币'}
            state.pop('coin', None)
            await viewer.pay_coin(num=amount, like=False)
            state['coin'] = paid + amount
            logger.info(f"投币成功: aid={aid}，本次 {amount} 枚，原有 {paid} 枚，目标 {num} 枚")
            return {'ok': True, 'coins': amount, 'previous': paid, 'target': num}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"投币失败 aid={aid}: {self._short_error(str(exc))}")
            return False

    async def share_video(self, aid: int) -> bool:
        if not self.credential or self.is_blocked():
            return False
        try:
            await video.Video(aid=aid, credential=self.credential).share()
            logger.info(f"分享视频成功: aid={aid}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"分享视频失败 aid={aid}: {self._short_error(str(exc))}")
            return False

    async def add_to_watch_later(self, aid: int) -> bool:
        if not self.credential or self.is_blocked():
            return False
        try:
            await video.Video(aid=aid, credential=self.credential).add_to_toview()
            logger.info(f"稍后再看成功: aid={aid}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"稍后再看失败 aid={aid}: {self._short_error(str(exc))}")
            return False

    async def repost_latest_user_dynamic(self, uid: int, text: str = "转发动态") -> bool:
        if not self.credential or not uid or self.is_blocked():
            return False
        try:
            data = await user.User(uid, credential=self.credential).get_dynamics_new()
            for item in (data or {}).get('items') or []:
                dynamic_id = item.get('id_str') or item.get('id')
                if not dynamic_id:
                    continue
                await dynamic.Dynamic(
                    int(dynamic_id), credential=self.credential
                ).repost(text)
                logger.info(f"转发动态成功: uid={uid} dynamic={dynamic_id}")
                return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"转发动态失败 uid={uid}: {self._short_error(str(exc))}")
        return False

    async def repost_video_author_dynamic(self, bvid: str) -> bool:
        info = await self.get_video_info(bvid)
        if not info:
            return False
        return await self.repost_latest_user_dynamic(info.get('owner_mid') or 0)
