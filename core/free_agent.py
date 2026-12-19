"""Free-form agent: all B站 interfaces, persona/diary/memory, no fixed workflow."""

import asyncio
import json
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from loguru import logger

from core.chat_rhythm import advance_dm, dm_position, dm_seen
from core.agent_events import filter_agent_events
from core.agent_protocol import (
    normalize_bvid,
    parse_json_decision,
    safe_int,
    sanitize_arguments,
    strip_tool_markup,
)
from core.agent_summary import (
    compact_tool_results,
    log_actions,
    parse_model_audit,
    summary_mismatch,
)
from core.self_evolution import record_growth_usage
from core.style_guard import prepare_outgoing_text
from core.bili_tool import BiliTool
from core.free_context import (
    DIARY_TOOLS,
    append_diary,
    build_agent_context,
    read_diary,
)
from core.system_prompts import load_prompt
from core.link_reader import LINK_READER_TOOL, LinkReader
from core.web_search import WEB_SEARCH_TOOL, WebSearch

MAX_STEPS = 12


def _int_arg(value: Any, default: int) -> int:
    """Read an int argument even when the model appends markup or chatter."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        match = re.search(r'-?\d+', str(value if value is not None else ''))
        return int(match.group(0)) if match else default

INSPECT_VIDEO_TOOL = {
    'name': 'inspect_video',
    'description': (
        '读取一个视频的标题、简介、字幕、热门评论，并可抽取关键帧做画面描述。'
        '只读，不点赞、不评论。'
    ),
    'parameters': {
        'bvid': 'string',
        'frames': 'int(可选，0-5，默认3)',
        'comments': 'int(可选，0-20，默认10)',
    },
}


class FreeAgent:
    """One autonomous session. The model chooses every action."""

    def __init__(self, bili_api, ai_client, db, config):
        self.bili = bili_api
        self.ai = ai_client
        self.db = db
        self.config = config
        self.bili_tool = BiliTool(bili_api, db, config)
        self._stop = None
        self._seen_io = set()
        self._dm_incoming = {}
        self.self_uid = None
        self.self_name = ''
        self.enable_frame_analysis = bool(
            config.get('analysis.enable_frame_analysis', True)
            if config else True
        )
        # 单轮内视觉接口失败后不再等剩余帧；下一轮照常尝试，不做冷却。
        self._vision_failed_this_round = False
        self.local_transcriber = None
        from core.comment_manager import CommentManager
        self.comment_manager = CommentManager(bili_api, ai_client, db, config)

    def request_stop(self):
        if self._stop is not None:
            self._stop.set()

    def _keyword_hint(self) -> str:
        if self.db is None or not hasattr(self.db, 'get_recent_search_keywords'):
            return ''
        try:
            recent = self.db.get_recent_search_keywords(8)
        except (AttributeError, TypeError, RuntimeError):
            return ''
        if not isinstance(recent, (list, tuple)):
            return ''
        recent = [str(item).strip() for item in recent if str(item).strip()]
        if not recent:
            return ''
        keywords = self.config.get('search.keywords', []) if self.config else []
        if isinstance(keywords, str):
            keywords = [line.strip() for line in keywords.splitlines() if line.strip()]
        if not isinstance(keywords, (list, tuple)):
            keywords = []
        keywords = [str(item).strip() for item in keywords if str(item).strip()]
        recent_short = str(recent[0])
        return f'# 关键词轮换\n上一次使用：{recent_short}。'

    def _system_prompt(self, self_info: dict | None = None) -> str:
        tools = [
            self.bili_tool.spec(), INSPECT_VIDEO_TOOL, WEB_SEARCH_TOOL,
            LINK_READER_TOOL,
            *DIARY_TOOLS,
        ]
        owner = self.config.get('bilibili.owner_name', '') or '未配置'
        self_info = self_info or {}
        self_uid = self_info.get('uid') or self.self_uid or '未获取'
        self_name = self_info.get('name') or self.self_name or '未获取'
        keyword_hint = self._keyword_hint()
        hint_block = f'{keyword_hint}\n\n' if keyword_hint else ''
        return (
            f'{build_agent_context(self.config, db=self.db)}\n\n'
            f'{hint_block}'
            f'{self.bili_tool.support_prompt()}\n'
            f'# 你的B站账号\n'
            f'账号名：{self_name}，UID：{self_uid}。\n'
            '视频信息里 owner_mid 等于这个 UID，或者评论里 mid 等于这个 UID，'
            '就是你自己的视频/评论。在自己的视频下面互动时，不要把它说成别人的视频。\n\n'
            f'# 账号\n主人昵称：{owner}\n\n'
            f'# 可用工具\n{json.dumps(tools, ensure_ascii=False)}\n\n'
            f'# 输出\n{load_prompt("free_agent_output")}'
        )

    @staticmethod
    def _unwrap_arguments(params: Any) -> dict:
        """Strip accidental extra arguments/params wrappers from model output."""
        for _ in range(3):
            if not isinstance(params, dict):
                return {}
            nested = params.get('arguments')
            if not isinstance(nested, dict):
                nested = params.get('params')
            if not isinstance(nested, dict):
                break
            params = nested
        return params if isinstance(params, dict) else {}

    def _pending_sessions(self, sessions):
        """只让自主浏览看到尚未处理的入站会话，不依赖平台未读数。"""
        if not self.config.get('interaction.reply_private_messages', True):
            return []
        pending = []
        for session in sessions:
            if not isinstance(session, dict) or session.get("archived_read"):
                continue
            uid = safe_int(session.get('talker_id'))
            sender = safe_int(session.get('last_sender_uid'))
            if not uid or str(uid).startswith('844424930') or (sender and sender != uid):
                continue
            ts = safe_int(session.get('last_timestamp'))
            # 部分会话仅有微秒级 top_ts，消息进度以秒计。
            while ts >= 10**11:
                ts //= 1000
            cursor = dm_position(self.db, uid)
            if ts and dm_seen(dict(session, timestamp=ts), cursor):
                continue
            if not ts and not safe_int(session.get('unread')):
                continue
            pending.append(session)
        return pending

    async def _call_tool(self, name: str, args: dict) -> Any:
        if not isinstance(args, dict):
            return {'error': 'arguments 必须是对象'}
        original_args = args
        args = sanitize_arguments(args)
        if name == 'bili_api':
            method = str(args.get('method') or '')
            params = self._unwrap_arguments(
                args.get('arguments') or args.get('params') or {}
            )
            talker = safe_int(params.get('talker_id'), 0)
            dm_event = None
            if method == 'send_private_message':
                from core.chat_rhythm import END, record
                from core.conversation_agent import _SKIP_REQUEST
                if not self.config.get('interaction.reply_private_messages', True):
                    return {'error': '已关闭私信回复'}
                incoming = self._dm_incoming.get(talker)
                if not incoming:
                    return {'error': '没有新的待回复私信'}
                dm_event = dict(self._dm_incoming.get(talker, {}), scope='dm', talker_id=talker)
                topic = str(dm_event.get('content') or '').strip()
                if _SKIP_REQUEST.search(topic) or (not dm_event.get('image_url') and END.fullmatch(topic)):
                    record(dm_event)
                    if self.db is not None:
                        advance_dm(self.db, talker, incoming)
                    self._dm_incoming[talker] = {}
                    return {'error': '本轮对话已经结束，不再发送私信'}
            if method in {'post_comment', 'send_private_message', 'send_danmaku'}:
                original = str(params.get('text') or '')
                if original:
                    rewritten = await prepare_outgoing_text(
                        self.ai, self.db, self.config, original,
                        purpose=('reply_comment' if method == 'post_comment' and
                                 (params.get('parent_rpid') or params.get('root_rpid')) else method),
                        event=dm_event,
                    )
                    if rewritten != original:
                        params = dict(params)
                        params['text'] = rewritten
                        original_args['arguments'] = params
            if dm_event and self.db is not None:
                if dm_seen(dm_event, dm_position(self.db, talker)):
                    self._dm_incoming.pop(talker, None)
                    return {'error': '私信已处理，不再回复'}
            result = await self.bili_tool.call(method, params)
            if method == 'get_private_sessions' and isinstance(result, list):
                return self._pending_sessions(result)
            if talker and method == 'get_private_messages' and isinstance(result, list):
                from core.chat_rhythm import END, dm_batch, record
                from core.conversation_agent import _SKIP_REQUEST
                cursor = dm_position(self.db, talker)
                batch, history = dm_batch(result, talker, cursor)
                self._dm_incoming.pop(talker, None)
                if not batch:
                    return []
                topic = batch['content']
                if _SKIP_REQUEST.search(topic) or (not batch['image_url'] and END.fullmatch(topic)):
                    if self.db is not None:
                        advance_dm(self.db, talker, batch)
                    record({'scope': 'dm', 'content': topic})
                    return []
                fresh = filter_agent_events(self.db, method, params, result[len(history):])
                if not fresh:
                    return []
                self._dm_incoming[talker] = batch
                return fresh
            if talker and method == 'send_private_message' and result is True and self.db is not None:
                incoming = self._dm_incoming.get(talker, {})
                self._dm_incoming[talker] = {}
                if incoming:
                    record(dm_event, str(params.get('text') or ''))
                try:
                    self.db.add_memory_event(
                        'dm', user_mid=talker, user_name=f'UID {talker}',
                        content=incoming.get('content') or '', my_content=params.get('text') or '',
                    )
                    if incoming:
                        advance_dm(self.db, talker, incoming)
                except Exception as exc:
                    logger.warning(f'私信已发送，保存互动记录失败: {exc}')
            if result is True and params.get('text'):
                record_growth_usage(str(params['text']), self.db)
            return filter_agent_events(self.db, method, params, result)
        if name == 'inspect_video':
            return await self.inspect_video(
                str(args.get('bvid') or ''),
                frames=_int_arg(args.get('frames'), 3),
                comments=_int_arg(args.get('comments'), 10),
            )
        if name == 'web_search':
            return await WebSearch(self.config).search(
                str(args.get('query') or ''),
                _int_arg(args.get('limit'), 5),
            )
        if name == 'open_link':
            return await LinkReader(self.config, self.bili).open(
                str(args.get('url') or args.get('link') or '')
            )
        if name == 'read_diary':
            return read_diary(str(args.get('day') or ''))
        if name == 'write_diary':
            try:
                path = append_diary(str(args.get('content') or ''))
            except ValueError as exc:
                # 一天写够了就别再堆，让模型自己看到原因
                return {'error': str(exc)}
            return {'ok': True, 'path': str(path)}
        return {'error': f'未知工具: {name}'}

    async def _transcribe_audio(
        self, bvid: str, media_urls: dict
    ) -> tuple[str, str]:
        """Transcribe the audio stream when B站 has no subtitle."""
        mode = str(self.config.get('analysis.transcription_mode', 'off')) if self.config else 'off'
        if mode not in ('local', 'cloud'):
            return '', ''
        if mode == 'local':
            try:
                from core.audio_transcriber import LocalAudioTranscriber
                minutes = float(self.config.get(
                    'analysis.local_model_idle_unload_minutes', 2
                ))
                LocalAudioTranscriber.release_if_idle(max(15, minutes * 60))
            except (ImportError, TypeError, ValueError):
                pass
        audio_url = (media_urls or {}).get('audio')
        if not audio_url and hasattr(self.bili, 'get_media_urls'):
            try:
                media_urls = await self.bili.get_media_urls(bvid) or {}
                audio_url = media_urls.get('audio')
            except Exception as exc:  # noqa: BLE001
                logger.debug(f'获取音频流失败 {bvid}: {exc}')
        if not audio_url:
            return '', ''
        try:
            from core.frame_analyzer import FrameAnalyzer
            analyzer = FrameAnalyzer()
            if not analyzer.ffmpeg_available:
                return '', ''
            with tempfile.TemporaryDirectory(prefix='bili-audio-') as audio_dir:
                if mode == 'cloud':
                    from core.cloud_transcriber import CloudAudioTranscriber
                    transcriber = CloudAudioTranscriber(
                        base_url=self.config.get(
                            'analysis.cloud_transcription.base_url',
                            'https://api.openai.com/v1',
                        ),
                        api_key=self.config.get('analysis.cloud_transcription.api_key', ''),
                        model=self.config.get(
                            'analysis.cloud_transcription.model', 'whisper-1'
                        ),
                    )
                    text = await transcriber.transcribe_url(
                        audio_url,
                        str(Path(audio_dir) / 'audio.mp3'),
                        ffmpeg_path=analyzer.ffmpeg_path,
                    )
                    source = '云端语音转写'
                else:
                    from core.audio_transcriber import LocalAudioTranscriber
                    transcriber = LocalAudioTranscriber(
                        model_name=self.config.get(
                            'analysis.local_transcription_model', 'medium'
                        ),
                        device=self.config.get(
                            'analysis.local_transcription_device', 'cpu'
                        ),
                        use_subprocess=self.config.get(
                            'analysis.local_transcription_subprocess', True
                        ),
                    )
                    text = await transcriber.transcribe_url(
                        audio_url,
                        str(Path(audio_dir) / 'audio.wav'),
                        ffmpeg_path=analyzer.ffmpeg_path,
                    )
                    source = '本地语音转写'
                if text:
                    logger.info(f'{source}成功 {bvid}, 长度: {len(text)}')
                    return str(text), source
        except Exception as exc:  # noqa: BLE001
            logger.warning(f'音频转写失败 {bvid}: {exc}')
        return '', ''

    async def inspect_video(self, bvid: str, frames: int = 3, comments: int = 10) -> dict:
        """Read title/subtitle/comments and optionally describe sampled frames."""
        raw_bvid = str(bvid or '').strip()
        bvid = normalize_bvid(raw_bvid) or raw_bvid
        if not bvid:
            return {'error': 'bvid 不能为空'}
        if not hasattr(self.bili, 'get_video_info'):
            return {'error': '当前没有视频读取接口'}
        try:
            info = await self.bili.get_video_info(bvid)
        except Exception as exc:  # noqa: BLE001
            return {'error': f'读取视频失败: {exc}'}
        if not info:
            return {'error': f'视频不存在或无法读取: {bvid}'}

        try:
            self.bili_tool._remember_video(
                bvid, int(info.get('aid') or 0), str(info.get('title') or '')
            )
        except Exception:  # noqa: BLE001
            pass

        aid = int(info.get('aid') or 0)
        subtitle = ''
        subtitle_source = ''
        if hasattr(self.bili, 'get_subtitle'):
            try:
                subtitle = str(await self.bili.get_subtitle(bvid) or '')
                if subtitle:
                    subtitle_source = 'B站字幕'
            except Exception as exc:  # noqa: BLE001
                logger.debug(f'读取字幕失败 {bvid}: {exc}')
        if not subtitle:
            subtitle, subtitle_source = await self._transcribe_audio(bvid, {})

        comment_items = []
        count = max(0, min(int(comments or 0), 20))
        if count and aid and hasattr(self.bili, 'get_comments'):
            try:
                raw = await self.bili.get_comments(aid, count=count)
                for item in (raw or [])[:count]:
                    comment_items.append({
                        'user': str(item.get('user') or item.get('nickname') or ''),
                        'content': str(item.get('content') or '')[:200],
                        'like': item.get('like') or 0,
                    })
                if self.db is not None:
                    try:
                        self.db.record_observed_texts(
                            [item['content'] for item in comment_items],
                            source='inspect_video',
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(f'记录观察文本失败: {exc}')
            except Exception as exc:  # noqa: BLE001
                logger.debug(f'读取评论失败 {bvid}: {exc}')

        frame_items = []
        frame_note = ''
        frame_count = max(0, min(int(frames or 0), 5))
        # ConversationAgent 会复用本方法（未继承 FreeAgent），这两个状态用
        # getattr 兜底，避免 AttributeError 掀掉整次回复。
        frame_analysis_enabled = bool(
            getattr(self, 'enable_frame_analysis', True)
        )
        if frame_count and not frame_analysis_enabled:
            frame_count = 0
            frame_note = '画面分析已关闭'
        elif frame_count and getattr(self, '_vision_failed_this_round', False):
            frame_count = 0
            frame_note = '本轮画面分析已失败，跳过剩余帧'
        if frame_count:
            try:
                from core.frame_analyzer import FrameAnalyzer
                analyzer = FrameAnalyzer()
                if not analyzer.ffmpeg_available:
                    frame_note = 'ffmpeg 不可用，未抽帧'
                elif hasattr(self.bili, 'get_media_urls'):
                    urls = await self.bili.get_media_urls(bvid) or {}
                    video_url = urls.get('video')
                    if not video_url:
                        frame_note = '没有可用的视频流地址，未抽帧'
                    else:
                        output_dir = Path('data') / 'frames' / bvid
                        paths = await analyzer.extract_frames(
                            video_url, str(output_dir), count=frame_count,
                            duration=info.get('duration'),
                        )
                        can_describe = hasattr(self.ai, 'describe_image')
                        for path in paths:
                            description = ''
                            try:
                                if can_describe:
                                    description = str(
                                        await analyzer.analyze_frame(path, self.ai) or ''
                                    )
                            except Exception as exc:  # noqa: BLE001
                                logger.debug(f'画面描述失败 {path}: {exc}')
                            frame_items.append({
                                'path': path,
                                'description': description[:500],
                            })
                            if can_describe and not description:
                                # 视觉接口失败时每帧都要等一个超时，本轮不再硬撑。
                                self._vision_failed_this_round = True
                                frame_note = '画面分析失败，本轮跳过剩余帧'
                                break
                        if not paths:
                            frame_note = '抽帧没有成功'
            except Exception as exc:  # noqa: BLE001
                frame_note = f'抽帧失败: {exc}'
                logger.warning(f'inspect_video 抽帧失败 {bvid}: {exc}')

        return {
            'bvid': bvid,
            'aid': aid,
            'title': str(info.get('title') or ''),
            'owner': str(info.get('owner') or ''),
            'owner_mid': info.get('owner_mid'),
            'is_own': bool(
                getattr(self, 'self_uid', None)
                and str(info.get('owner_mid') or '') == str(self.self_uid)
            ),
            'duration': info.get('duration'),
            'description': str(info.get('desc') or '')[:1000],
            'subtitle': subtitle[:4000],
            'subtitle_source': subtitle_source,
            'comments': comment_items,
            'frames': frame_items,
            'frame_note': frame_note,
        }

    @staticmethod
    def _infer_method(args: dict) -> str:
        """Infer a method when the model sends only its arguments."""
        keys = set(args)
        if 'keyword' in keys or 'search_type' in keys:
            return 'search_videos'
        if 'talker_id' in keys:
            return 'send_private_message' if 'text' in keys else 'get_private_messages'
        if 'bvid' in keys and 'text' not in keys:
            return 'get_video_info'
        if 'aid' in keys:
            if 'text' in keys:
                return 'post_comment'
            if 'root_rpid' in keys or 'parent_rpid' in keys:
                return 'get_comment_thread' if 'text' not in keys else 'post_comment'
            return 'get_comments'
        if 'uid' in keys:
            return 'get_user_info'
        return ''

    def _normalize_call(self, tool: str, args: Any) -> tuple[str, dict]:
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        names = self.bili_tool.method_names
        if tool != 'bili_api' and tool in names:
            return 'bili_api', {'method': tool, 'arguments': args}
        if tool != 'bili_api':
            return tool, args

        method = str(
            args.get('method') or args.get('name') or args.get('api')
            or args.get('method_name') or args.get('tool') or ''
        )
        params = (
            args.get('arguments') or args.get('params')
            or args.get('parameters') or args.get('args')
        )
        if params is None:
            params = {
                key: value for key, value in args.items()
                if key not in {'method', 'method_name', 'name', 'api', 'tool'}
            }
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except ValueError:
                params = {}
        if not isinstance(params, dict):
            params = {}
        params = self._unwrap_arguments(params)

        # Handle malformed shapes such as {"search_videos": {...}} or
        # {"arguments": {"method": "search_videos", ...}}.
        if method not in names:
            for key in ('arguments', 'params', 'parameters', 'payload', 'data'):
                nested = args.get(key)
                if isinstance(nested, str):
                    try:
                        nested = json.loads(nested)
                    except ValueError:
                        nested = None
                if isinstance(nested, dict):
                    nested_method = str(nested.get('method') or nested.get('name') or '')
                    if nested_method in names:
                        method = nested_method
                        nested_params = (
                            nested.get('arguments') or nested.get('params') or {}
                        )
                        if isinstance(nested_params, dict):
                            params = nested_params
                        break
            else:
                method_keys = [key for key in args if key in names]
                if len(method_keys) == 1:
                    method = method_keys[0]
                    value = args.get(method)
                    params = value if isinstance(value, dict) else {}
                if not method:
                    method = self._infer_method(args or params)
        return 'bili_api', {'method': method, 'arguments': params}

    def _log_io(self, tool: str, args: dict, result: Any) -> None:
        if tool != 'bili_api':
            return
        method = str(args.get('method') or '')
        params = args.get('arguments') or {}
        if method == 'get_private_messages' and isinstance(result, list) and result:
            for item in result[-3:]:
                key = (
                    'dm', params.get('talker_id'), item.get('timestamp'),
                    item.get('content'),
                )
                if key in self._seen_io:
                    continue
                self._seen_io.add(key)
                content = str(item.get('content') or '')[:80]
                logger.info(f'收到私信 {params.get("talker_id")}: {content}')
        elif method == 'get_at_messages' and isinstance(result, list) and result:
            for item in result[-3:]:
                key = ('at', item.get('rpid'))
                if key in self._seen_io:
                    continue
                self._seen_io.add(key)
                user = item.get('user') or item.get('nickname') or '网友'
                content = str(item.get('content') or '')[:80]
                logger.info(f'收到@{user}: {content}')
        elif method in {'get_comments', 'get_comment_thread'} and isinstance(result, list) and result:
            own = set()
            if self.db is not None and hasattr(self.db, 'get_own_comment_rpids'):
                try:
                    own_ids = self.db.get_own_comment_rpids()
                    if isinstance(own_ids, (set, list, tuple)):
                        own = set(own_ids)
                except Exception:  # noqa: BLE001
                    own = set()
            for item in result[-3:]:
                rpid = item.get('rpid')
                if rpid in own:
                    continue
                key = ('comment', rpid)
                if key in self._seen_io:
                    continue
                self._seen_io.add(key)
                user = item.get('user') or item.get('nickname') or '网友'
                content = str(item.get('content') or '')[:80]
                logger.info(f'收到评论 [{user}]: {content}')
        elif method == 'post_comment' and result is True:
            kind = '回复' if params.get('root_rpid') or params.get('parent_rpid') else '评论'
            title = self._video_title(
                str(params.get('bvid') or ''), safe_int(params.get('aid'), 0)
            )
            target = (
                f'《{self._clip(title, 32)}》' if title
                else f' aid={params.get("aid")}'
            )
            logger.info(
                f'发送{kind}{target}：{self._clip(params.get("text"), 120)}'
            )
        elif method == 'send_private_message' and result is True:
            logger.info(
                f'发送私信 -> {params.get("talker_id")}: '
                f'{str(params.get("text") or "")[:120]}'
            )

    @staticmethod
    def _action_ok(result: Any) -> bool:
        # 读接口没读到东西时会返回 None（例如 get_video_info 查不到视频）。
        # 以前这种结果会被算成“成功”，写进日志、界面和数据库的总结里。
        if result is None or result is False:
            return False
        if isinstance(result, dict) and (result.get('error') or result.get('skipped')):
            return False
        return True

    def _video_title(self, bvid: str = '', aid: int = 0) -> str:
        try:
            for item in getattr(self.bili_tool, 'video_refs', []) or []:
                if bvid and item.get('bvid') == bvid:
                    return str(item.get('title') or '')
                if aid and safe_int(item.get('aid'), 0) == safe_int(aid, 0):
                    return str(item.get('title') or '')
        except Exception:  # noqa: BLE001
            pass
        return ''

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        text = str(text or '')
        return text if len(text) <= limit else text[:limit - 1] + '…'

    def _describe_action(self, tool: str, args: dict, result: Any) -> str:
        ok = self._action_ok(result)
        if tool == 'inspect_video':
            bvid = str(args.get('bvid') or '')
            if not isinstance(result, dict) or result.get('error'):
                return f'读取视频素材 {bvid}：失败'
            title = self._clip(str(result.get('title') or self._video_title(bvid)), 32)
            subtitle_len = len(str(result.get('subtitle') or ''))
            comments = len(result.get('comments') or [])
            frames = len(result.get('frames') or [])
            return (
                f'读取视频素材 {bvid}《{title or "未知标题"}》：'
                f'字幕 {subtitle_len} 字，评论 {comments} 条，抽帧 {frames} 张'
            )
        if tool == 'write_diary':
            content = str(args.get('content') or '')
            return f'写日记（{len(content)} 字）：{"成功" if ok else "失败"}'
        if tool == 'read_diary':
            day = str(args.get('day') or '')
            return f'读日记（{day or "列出日期"}）'
        if tool != 'bili_api':
            return f'{tool}：{"成功" if ok else "失败"}'

        method = str(args.get('method') or '')
        params = args.get('arguments') or args.get('params') or {}
        if not isinstance(params, dict):
            params = {}
        if method == 'is_blocked':
            if isinstance(result, dict) and result.get('error'):
                return '检查风控状态：调用失败'
            return f'检查风控状态：{"风控中" if result is True else "正常"}'
        if method == 'is_posting_blocked':
            if isinstance(result, dict) and result.get('error'):
                return '检查评论冷却：调用失败'
            return f'检查评论冷却：{"冷却中" if result is True else "正常"}'

        labels = {
            'search_videos': '搜索视频',
            'get_video_info': '获取视频信息',
            'get_video_info_by_aid': '获取视频信息',
            'get_subtitle': '读取字幕',
            'get_media_urls': '获取视频流',
            'get_at_messages': '检查@消息',
            'get_private_sessions': '读取私信会话',
            'get_private_messages': '读取私信',
            'get_comments': '读取评论',
            'get_comment_thread': '读取评论楼',
            'get_own_videos': '读取自己的投稿',
            'get_user_videos': '读取UP主投稿',
            'get_self_info': '读取账号信息',
            'get_user_info': '读取用户信息',
            'post_comment': '发送评论',
            'like_comment': '点赞评论',
            'like_video': '点赞视频',
            'favorite_video': '收藏视频',
            'coin_video': '投币视频',
            'share_video': '分享视频',
            'follow_video_author': '关注UP主',
            'follow_user': '关注UP主',
            'add_to_watch_later': '稍后再看',
            'send_private_message': '发送私信',
            'send_danmaku': '发送弹幕',
            'like_danmaku': '点赞弹幕',
        }
        label = labels.get(method, f'调用 {method}' if method else '缺少方法名')
        target = ''
        for key in ('keyword', 'bvid', 'aid', 'talker_id', 'uid', 'rpid'):
            value = params.get(key)
            if value not in (None, ''):
                target = f' {value}'
                break
        if method in {'get_video_info', 'get_video_info_by_aid'} and isinstance(result, dict):
            title = str(result.get('title') or '')
            bvid = str(result.get('bvid') or params.get('bvid') or '')
            if bvid:
                target = f' {bvid}'
            if title:
                target += f'《{self._clip(title, 32)}》'
        elif method in {'post_comment', 'get_comments', 'get_comment_thread'}:
            aid = params.get('aid') or (result.get('aid') if isinstance(result, dict) else 0)
            title = self._video_title(
                str(params.get('bvid') or ''), safe_int(aid, 0)
            )
            if title:
                target += f'《{self._clip(title, 32)}》'
        detail = f'{label}{target}'
        if isinstance(result, dict):
            if result.get('skipped'):
                return f'{detail}：跳过（{result["skipped"]}）'
            if result.get('coins'):
                detail += f'（{result["coins"]} 枚）'
                if result.get('previous'):
                    detail += f'（此前 {result["previous"]} 枚，追加到 {result["target"]} 枚）'
        if method in {'post_comment', 'send_private_message', 'send_danmaku'}:
            text = self._clip(str(params.get('text') or ''), 40)
            if text:
                detail += f'：{text}'
        if isinstance(result, list):
            detail += f'（{len(result)} 条）'
        if isinstance(result, dict) and result.get('error'):
            return f'{detail}：失败（{str(result.get("error"))[:100]}）'
        if result is None:
            return f'{detail}：失败（没有返回数据）'
        return f'{detail}：{"成功" if ok else "失败"}'

    async def run_analysis_cycle(self) -> Dict[str, Any]:
        self._stop = asyncio.Event()
        # 写操作上限是“单轮”限制，不能跨轮累计。
        self.bili_tool.reset_writes()
        self._dm_incoming.clear()
        self._vision_failed_this_round = False
        self_info = {}
        try:
            if hasattr(self.bili, 'get_self_info'):
                self_info = await self.bili.get_self_info() or {}
                self.self_uid = self_info.get('uid') or self.self_uid
                self.self_name = self_info.get('name') or self.self_name
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'读取当前B站账号失败: {exc}')
        messages = [
            {'role': 'system', 'content': self._system_prompt(self_info)},
            {
                'role': 'user',
                'content': (
                    f'现在：{datetime.now().strftime("%Y-%m-%d %H:%M")}。'
                    '自己决定这一轮做什么；可以什么都不做。'
                ),
            },
        ]
        comments = 0
        summary = ''
        actions: list[str] = []
        successful_actions: list[str] = []
        retried_empty_finish = False
        retried_false_summary = False
        retried_empty_response = False
        try:
            for _ in range(MAX_STEPS):
                if self._stop.is_set():
                    raise asyncio.CancelledError()
                compact_tool_results(messages)
                response = await self.ai.chat(messages, temperature=0.7, max_tokens=2000)
                if not response:
                    if not retried_empty_response:
                        # 上游偶发空回包：同一轮内重问一次，不要整轮作废。
                        retried_empty_response = True
                        messages.append({
                            'role': 'user',
                            'content': '上一条回复是空的。请只输出一个动作 JSON；不操作就输出 {"action":"finish","reason":"本轮没有操作"}。',
                        })
                        continue
                    break
                decision = parse_json_decision(response)
                if decision is None:
                    messages.append({'role': 'assistant', 'content': response})
                    messages.append({'role': 'user', 'content': '只输出一个 JSON。'})
                    continue
                action = str(decision.get('action') or '').lower()
                if action == 'finish':
                    if not actions and not retried_empty_finish:
                        retried_empty_finish = True
                        messages.append({'role': 'assistant', 'content': response})
                        messages.append({
                            'role': 'user',
                            'content': (
                                '你还没有调用任何工具，不能用 finish 描述已经做过的事。'
                                '如果这轮要操作，先调用工具；如果确实不操作，'
                                '输出 {"action":"finish","reason":"本轮没有操作"}。'
                            ),
                        })
                        continue
                    summary = str(decision.get('reason') or '')
                    missing = summary_mismatch(summary, successful_actions)
                    if missing and not retried_false_summary:
                        retried_false_summary = True
                        messages.append({'role': 'assistant', 'content': response})
                        messages.append({
                            'role': 'user',
                            'content': (
                                '你的总结提到 '
                                + '、'.join(missing)
                                + '，但本轮没有成功的对应动作。不要编造已经做过的事。'
                                '如果这些事情还没做，现在调用工具完成；'
                                '如果不想做，重新输出 finish，只写实际完成的事。'
                            ),
                        })
                        continue
                    break
                tool = str(decision.get('tool') or decision.get('name') or 'bili_api')
                args = (
                    decision.get('arguments')
                    or decision.get('params')
                    or decision.get('args')
                    or decision.get('input')
                    or {}
                )
                if isinstance(args, list):
                    args = next(
                        (item for item in args if isinstance(item, dict)), {}
                    )
                if not isinstance(args, dict):
                    args = {}
                else:
                    args = dict(args)
                # Some models put method at the decision level instead of
                # inside arguments.
                for key in ('method', 'method_name', 'api'):
                    if decision.get(key) and not args.get('method'):
                        args['method'] = decision[key]
                tool, args = self._normalize_call(tool, args)
                if tool == 'bili_api' and not args.get('method'):
                    # Raw model markup must not be dumped into the log: it is
                    # multi-line, hundreds of characters long, and burying the
                    # real startup/error lines made the log unreadable.
                    logger.warning(
                        '🐋 未识别的工具调用: '
                        f'{strip_tool_markup(response)[:200] or "（空响应）"}'
                    )
                try:
                    result = await self._call_tool(tool, args)
                except Exception as exc:  # noqa: BLE001
                    result = {'error': str(exc)}
                action_text = self._describe_action(tool, args, result)
                actions.append(action_text)
                if self._action_ok(result):
                    successful_actions.append(action_text)
                if (tool == 'bili_api' and self.db is not None
                        and str(args.get('method') or '') == 'search_videos'
                        and isinstance(result, list)):
                    keyword = str((args.get('arguments') or {}).get('keyword') or '')
                    if keyword:
                        try:
                            self.db.record_search_keyword(keyword)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(f'记录搜索关键词失败: {exc}')
                self._log_io(tool, args, result)
                if tool == 'bili_api' and self.db is not None:
                    method = str(args.get('method') or '')
                    params = args.get('arguments') or {}
                    if method == 'post_comment' and result is True and (
                        params.get('root_rpid') or params.get('parent_rpid')
                    ):
                        try:
                            target = safe_int(params.get('parent_rpid') or params.get('root_rpid'), 0)
                            if target:
                                self.db.mark_agent_events_handled(
                                    ['at', 'comment'], keys=[f'at:{target}', f'comment:{target}']
                                )
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(f'标记评论事件已处理失败: {exc}')
                    elif method == 'send_private_message' and result is True:
                        try:
                            talker = safe_int(params.get('talker_id'), 0)
                            if talker:
                                self.db.mark_agent_events_handled(['dm'], key_prefix=f'dm:{talker}:')
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(f'标记私信事件已处理失败: {exc}')
                if (tool == 'bili_api'
                        and str(args.get('method')) == 'post_comment'
                        and result is True):
                    comments += 1
                messages.append({'role': 'assistant', 'content': response})
                support = ''
                if (tool == 'inspect_video' and isinstance(result, dict)
                        and result.get('aid') and not result.get('is_own')):
                    support = self.bili_tool.support_prompt()
                messages.append({
                    'role': 'user',
                    'content': '工具结果：' + BiliTool.dump(result, 3500)
                    + ('\n' + support if support else '')
                    + '\n继续，或 finish。',
                })
        finally:
            self._stop = None
            log_actions(actions)
        audit = {}
        if summary:
            audit = parse_model_audit(summary)
            if audit:
                score_text = (
                    f"{audit['max_score']}/20"
                    if 'max_score' in audit else '未报告'
                )
                mention_text = (
                    ('是' if audit['mentioned_owner'] else '否')
                    if 'mentioned_owner' in audit else '未报告'
                )
                logger.info(
                    f'🧾 模型自述审计：最高分 {score_text}，'
                    f'@主人 {mention_text}'
                )
            else:
                logger.info('🧾 模型自述审计：本轮未报告评分/@')
            missing = summary_mismatch(summary, successful_actions)
            if missing:
                logger.warning(
                    '🐋 模型总结包含未执行的动作，已按实际动作改写'
                )
                logger.debug(f'🐋 模型原话（未采信）：{summary}')
                summary = (
                    '本轮实际完成：' + '；'.join(successful_actions)
                    if successful_actions else '本轮没有成功动作'
                )
                logger.info(f'🐋 实际总结：{summary}')
            else:
                logger.info(f'🐋 模型总结：{summary}')
        if not actions:
            logger.warning('🐋 本轮没有实际调用工具，模型总结不代表已执行操作')
        if not summary:
            summary = (
                '本轮实际完成：' + '；'.join(successful_actions)
                if successful_actions else '本轮没有成功动作'
            )
            logger.info(f'🐋 实际总结：{summary}（模型未给出总结）')
        if self.db is not None:
            try:
                self.db.add_agent_session(
                    summary, actions, comments, self.bili_tool.video_refs
                )
            except (AttributeError, TypeError, ValueError) as exc:
                logger.warning(f'记录 Agent 运行历史失败: {exc}')
        return {
            'status': 'success',
            'videos_found': 0,
            'videos_analyzed': 0,
            'worthy_count': 0,
            'comments_sent': comments,
            'summary': summary,
            'actions': actions,
            'audit': audit,
        }

    async def check_replies(self) -> Dict[str, Any]:
        if not self.config.get('interaction.comment_monitor', False):
            return {'status': 'replies_checked', 'replied': 0, 'mentions': []}
        if self.bili.is_blocked():
            logger.warning('B站风控冷却中，跳过回复检查')
            return {'status': 'replies_checked', 'replied': 0, 'mentions': []}
        if getattr(self.bili, 'is_posting_blocked', lambda: False)() is True:
            logger.warning('B站评论发送限额冷却中，跳过回复检查')
            return {'status': 'replies_checked', 'replied': 0, 'mentions': []}
        result = await self.comment_manager.check_and_reply()
        return {
            'status': 'replies_checked',
            'replied': result.get('replied', 0),
            'mentions': result.get('mentions', []),
        }
