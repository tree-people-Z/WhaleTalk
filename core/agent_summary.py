"""Agent 轮次结束后的总结校验与上下文压缩。"""

import re

from loguru import logger

# 较早的工具结果压缩后保留的字符数
COMPACT_RESULT_LIMIT = 600
# 始终完整保留最近 N 条工具结果
KEEP_RECENT_RESULTS = 4
_TOOL_PREFIX = '工具结果：'


def parse_model_audit(summary: str) -> dict:
    """解析模型自己报告的评分/@ 审计，只记录，不干预。"""
    text = str(summary or '')
    audit = {}
    score = re.search(r'最高分\s*[:：]?\s*(\d{1,2})\s*(?:/|／)\s*20', text)
    if score:
        audit['max_score'] = int(score.group(1))
    mention = re.search(r'@\s*主人\s*[:：]?\s*(是|否|已|未)', text)
    if mention:
        audit['mentioned_owner'] = mention.group(1) in {'是', '已'}
    return audit


_COMMENT_CLAIMS = (
    re.compile(r'评论了'),
    re.compile(r'(?:并|又|再|还|顺手|补)(?:评论|留言)'),
    re.compile(r'(?:评论|留言)并'),
    re.compile(r'(?:发|留|写|补|回)了?(?:一)?(?:条|句)?(?:评论|留言|评)'),
    re.compile(r'(?:留|发|写|补)评'),
    re.compile(r'评论.{0,4}(?:留|发|写|接|补|回)'),
    re.compile(r'(?:留|发|写)了?(?:一)?(?:句|条)?言'),
    re.compile(r'评论(?:区|里).{0,8}(?:留|说|写|接|补|发|回)'),
    re.compile(r'(?:留|发)了?(?:一)?(?:句|条)?话'),
    re.compile(r'正文(?:里|中).{0,10}[@＠]'),
    re.compile(r'(?:评论|留言|正文)(?:里|中)?[^。；;\n]{0,16}[@＠]'),
)
_COMMENT_FAILURES = (
    '失败', '没发出去', '没发', '未发', '发不出', '被拦', '上限',
    '不可访问', '没有发', '没留言', '没评论', '未评论', '没回', '未回',
    '没在', '未在', '没有在', '没带', '未带', '没@', '未@', '没＠', '未＠',
)


def _comment_claimed(summary: str) -> bool:
    """总结是否声称发出了评论；失败、拦截和只读通知不算。"""
    body = re.split(r'审计\s*[:：]', summary, maxsplit=1)[0]
    # 逗号也要切开：同一段里可能“前一条失败、后一条成功”，不能整段跳过。
    for clause in re.split(r'[。；;\n，,]', body):
        if any(word in clause for word in _COMMENT_FAILURES):
            continue
        if any(pattern.search(clause) for pattern in _COMMENT_CLAIMS):
            return True
    return False


def summary_mismatch(summary: str, actions: list) -> list:
    """找出模型声称做过、但本轮实际没有成功的动作。"""
    actual = '；'.join(actions)
    claims = [
        ('点赞', ('点赞', '点了赞', '给了.*赞', '赞了'), ('点赞',)),
        ('收藏', ('收藏',), ('收藏',)),
        ('私信', ('发送私信', '发了私信', '回了私信', '回复.{0,6}私信', '私信.{0,6}(回|发)'),
         ('发送私信',)),
        ('弹幕', ('弹幕',), ('发送弹幕',)),
    ]
    missing = []
    for name, pattern, label in (
        ('关注', r'关注了|新关注|成功关注|顺手关注|并关注|已关注', '关注UP主'),
        ('投币', r'投了?币|投了?[一二两12]枚?硬?币', '投币视频'),
    ):
        claimed = any(
            re.search(pattern, part)
            and not re.search(r'没|未|不投|不关注|失败|跳过|已投满|之前|已经关注|原来就|无需', part)
            for part in re.split(r'[，。；,;\n]', summary)
        )
        if claimed and not any(a.startswith(label) and a.endswith('成功') for a in actions):
            missing.append(name)
    for claim, patterns, markers in claims:
        if not any(re.search(pattern, summary) for pattern in patterns):
            continue
        if not any(marker in actual for marker in markers):
            missing.append(claim)
    if _comment_claimed(summary) and '发送评论' not in actual:
        missing.append('评论/留言')
    return missing


def log_actions(actions: list) -> None:
    if actions:
        logger.info('🐋 本轮动作：' + '；'.join(actions))
    else:
        logger.info('🐋 本轮动作：没有调用工具')


def compact_tool_results(
    messages: list,
    keep_recent: int = KEEP_RECENT_RESULTS,
    limit: int = COMPACT_RESULT_LIMIT,
) -> int:
    """压缩较早的工具结果，控制长对话的 token 成本。

    只保留最近 ``keep_recent`` 条完整结果，其余截断为 ``limit`` 个字符。
    返回被压缩的条数。
    """
    indices = [
        index for index, message in enumerate(messages)
        if message.get('role') == 'user'
        and str(message.get('content') or '').startswith(_TOOL_PREFIX)
    ]
    if len(indices) <= keep_recent:
        return 0
    compacted = 0
    for index in indices[:-keep_recent] if keep_recent else indices:
        content = str(messages[index].get('content') or '')
        if len(content) <= limit:
            continue
        messages[index] = {
            **messages[index],
            'content': content[:limit] + '\n…（较早的工具结果已压缩）',
        }
        compacted += 1
    return compacted
