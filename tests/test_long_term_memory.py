import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import long_term_memory as memory


class FakeAI:
    async def chat(self, messages, **kwargs):
        return (
            '# 长期记忆\n\n'
            '## 一、以前发生的事件\n'
            '- 2026-10-26：和 viewer 聊了剪辑。\n\n'
            '## 二、学到的东西\n'
            '### 经验\n'
            '- 晚上回复率更高。\n'
            '### 风格\n'
            '- 少用固定开场白。\n'
        )


class LongTermMemoryTests(unittest.TestCase):
    def test_retry_after_network_fallback_on_same_day(self):
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            day = memory.datetime.date.today().isoformat()
            (root / f'{day}.md').write_text('下午看了一段关于配乐的剪辑，开头有一段长笛。', encoding='utf-8')
            client = AsyncMock()
            client.chat.side_effect = ['', '', memory.DEFAULT_MEMORY.replace('暂无', day + '：聊了配乐。', 1)]
            with patch.object(memory, 'DIARY_DIR', root), \
                    patch.object(memory, 'MEMORY_FILE', root / 'memory.md'), \
                    patch.object(memory, 'STATE_FILE', root / 'state.json'):
                original = asyncio.run(memory.consolidate(client))
                self.assertTrue(memory.has_pending_memory())
                self.assertIn('长笛', original)
                self.assertFalse(asyncio.run(memory.consolidate(client)))
                self.assertEqual(memory.load_memory(), original)
                self.assertTrue(memory.has_pending_memory())
                self.assertIn('聊了配乐', asyncio.run(memory.consolidate(client)))
                self.assertFalse(memory.has_pending_memory())
                self.assertFalse(asyncio.run(memory.consolidate(client)))
                self.assertEqual(client.chat.await_count, 3)

    def test_diary_date_from_filename_is_in_prompt(self):
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '2026-12-14.md').write_text('日记正文', encoding='utf-8')
            client = AsyncMock()
            client.chat.return_value = memory.DEFAULT_MEMORY
            with patch.object(memory, 'DIARY_DIR', root), \
                    patch.object(memory, 'MEMORY_FILE', root / 'memory.md'), \
                    patch.object(memory, 'STATE_FILE', root / 'state.json'):
                asyncio.run(memory.consolidate(client, force=True))
            prompt = client.chat.call_args.args[0][-1]['content']
            self.assertIn('2026-12-14', prompt)
            self.assertNotIn('2026-11-09', prompt)

    def test_style_tic_lines_are_dropped_from_memory(self):
        text = (
            '# 长期记忆\n\n'
            '## 一、以前发生的事件\n'
            '- 2026-10-26：聊了剪辑，她认了。\n\n'
            '## 二、学到的东西\n'
            '### 经验\n'
            '- 晚上回复率更高。\n'
            '### 风格\n'
            '- 她真的会这么说：「我尾巴搭在椅背上没吭声，心里认了。」\n'
            '- 她真的会这么说：「不好受，但认。」\n'
            '- 她真的会这么说：「先说具体的事，再表态。」\n'
        )
        filtered = memory._drop_style_tics(text)
        self.assertIn('聊了剪辑', filtered)
        self.assertIn('晚上回复率更高', filtered)
        self.assertIn('先说具体的事，再表态', filtered)
        self.assertNotIn('心里认了', filtered)
        self.assertNotIn('不好受，但认', filtered)

    def test_consolidation_cannot_write_style_tics_back(self):
        class TicAI:
            async def chat(self, messages, **kwargs):
                return (
                    '# 长期记忆\n\n'
                    '## 一、以前发生的事件\n'
                    '- 2026-10-26：和 viewer 聊了剪辑。\n\n'
                    '## 二、学到的东西\n'
                    '### 经验\n'
                    '- 晚上回复率更高。\n'
                    '### 风格\n'
                    '- 她真的会这么说：「这点我认。」被说中时用。\n'
                    '- 她真的会这么说：「先说事，再表态。」\n'
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            diary_dir = root / 'diaries'
            diary_dir.mkdir()
            (diary_dir / '2026-10-26.md').write_text(
                '今天和 viewer 聊了剪辑。', encoding='utf-8'
            )
            memory_file = root / 'memory.md'
            with patch.object(memory, 'DIARY_DIR', diary_dir), \
                    patch.object(memory, 'MEMORY_FILE', memory_file), \
                    patch.object(memory, 'STATE_FILE', root / 'state.json'):
                asyncio.run(memory.consolidate(TicAI(), force=True))
                saved = memory_file.read_text(encoding='utf-8')
                self.assertNotIn('这点我认', saved)
                self.assertIn('先说事，再表态', saved)
                self.assertTrue(memory._valid_memory(saved))

    def test_consolidates_diary_into_two_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            diary_dir = root / 'diaries'
            diary_dir.mkdir()
            (diary_dir / '2026-10-26_to_owner.md').write_text(
                '# 日记\n今天和 viewer 聊了剪辑。', encoding='utf-8'
            )
            with patch.object(memory, 'DIARY_DIR', diary_dir), \
                    patch.object(memory, 'MEMORY_FILE', root / 'memory.md'), \
                    patch.object(memory, 'STATE_FILE', root / 'state.json'):
                text = asyncio.run(memory.consolidate(FakeAI(), force=True))
                self.assertIn('以前发生的事件', text)
                self.assertIn('学到的东西', text)
                self.assertIn('### 风格', text)
                self.assertTrue((root / 'memory.md').is_file())
                # Same day: no second consolidation.
                self.assertEqual(
                    asyncio.run(memory.consolidate(FakeAI())), ''
                )

    def test_invalid_output_is_not_written(self):
        class BadAI:
            async def chat(self, messages, **kwargs):
                return '随便写一段'

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(memory, 'DIARY_DIR', root / 'diaries'), \
                    patch.object(memory, 'MEMORY_FILE', root / 'memory.md'), \
                    patch.object(memory, 'STATE_FILE', root / 'state.json'):
                result = asyncio.run(memory.consolidate(BadAI(), force=True))
                self.assertEqual(result, '')
                self.assertFalse((root / 'memory.md').exists())

    def test_compact_output_merges_without_losing_old_style(self):
        class CompactAI:
            def __init__(self):
                self.calls = 0

            async def chat(self, messages, **kwargs):
                self.calls += 1
                return (
                    '## 事件\n'
                    '- 2026-10-26：和 viewer 聊了剪辑。\n'
                    '## 经验\n'
                    '- 晚上回复率更高。\n'
                    '## 风格\n'
                    '- 少用固定开场白。\n'
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            diary_dir = root / 'diaries'
            diary_dir.mkdir()
            (diary_dir / '2026-10-26.md').write_text(
                '今天和 viewer 聊了剪辑。', encoding='utf-8'
            )
            memory_file = root / 'memory.md'
            memory_file.write_text(
                '# 长期记忆\n\n'
                '## 一、以前发生的事件\n'
                '- 2026-10-20：旧事件。\n\n'
                '## 二、学到的东西\n'
                '### 经验\n'
                '- 旧经验。\n'
                '### 风格\n'
                '- 她真的会这么说：「旧的」。\n',
                encoding='utf-8',
            )
            with patch.object(memory, 'DIARY_DIR', diary_dir), \
                    patch.object(memory, 'MEMORY_FILE', memory_file), \
                    patch.object(memory, 'STATE_FILE', root / 'state.json'):
                text = asyncio.run(memory.consolidate(CompactAI(), force=True))
                self.assertIn('旧事件', text)
                self.assertIn('旧的', text)
                self.assertIn('和 viewer 聊了剪辑', text)
                self.assertIn('### 风格', text)
                self.assertTrue(memory._valid_memory(text))


if __name__ == '__main__':
    unittest.main()
