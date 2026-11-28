import tempfile
import unittest
from pathlib import Path

from core.audio_transcriber import LocalAudioTranscriber


class LocalModelDetectionTests(unittest.TestCase):
    def test_detects_complete_manual_model_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'faster-whisper'
            model = base / 'medium'
            model.mkdir(parents=True)
            for name in LocalAudioTranscriber.MODEL_FILES:
                (model / name).write_bytes(b'data')
            self.assertEqual(LocalAudioTranscriber.local_model_path(base), str(model))

    def test_returns_none_when_a_required_file_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            model = base / 'medium'
            model.mkdir(parents=True)
            (model / 'config.json').write_bytes(b'data')
            self.assertIsNone(LocalAudioTranscriber.local_model_path(base))


if __name__ == '__main__':
    unittest.main()


class ModelReleaseTests(unittest.TestCase):
    def setUp(self):
        import time
        self._saved = (
            LocalAudioTranscriber._model,
            LocalAudioTranscriber._model_name,
            LocalAudioTranscriber._last_used,
        )
        LocalAudioTranscriber._model = object()
        LocalAudioTranscriber._model_name = 'tiny'
        LocalAudioTranscriber._last_used = time.time()

    def tearDown(self):
        (
            LocalAudioTranscriber._model,
            LocalAudioTranscriber._model_name,
            LocalAudioTranscriber._last_used,
        ) = self._saved

    def test_release_now_drops_model_immediately(self):
        self.assertTrue(LocalAudioTranscriber.release_now('测试释放'))
        self.assertIsNone(LocalAudioTranscriber._model)

    def test_release_if_idle_keeps_recently_used_model(self):
        self.assertFalse(LocalAudioTranscriber.release_if_idle(60))
        self.assertIsNotNone(LocalAudioTranscriber._model)

    def test_release_if_idle_drops_model_after_window(self):
        LocalAudioTranscriber._last_used -= 120
        self.assertTrue(LocalAudioTranscriber.release_if_idle(15))
        self.assertIsNone(LocalAudioTranscriber._model)


class SubprocessModeTests(unittest.TestCase):
    def test_use_subprocess_flag_overrides_platform_default(self):
        from core.audio_transcriber import LocalAudioTranscriber as T
        self.assertTrue(T(use_subprocess=True)._subprocess_enabled())
        self.assertFalse(T(use_subprocess=False)._subprocess_enabled())

    def test_subprocess_result_is_parsed_and_file_removed(self):
        import json
        from unittest.mock import patch
        from core.audio_transcriber import LocalAudioTranscriber as T

        transcriber = T(use_subprocess=True)
        written = {}

        def fake_run(command, **kwargs):
            # 找到 --result 参数，写出"子进程"结果
            path = command[command.index('--result') + 1]
            written['path'] = path
            Path(path).write_text(
                json.dumps({'ok': True, 'text': '子进程转写结果'}), encoding='utf-8'
            )
            return type('R', (), {'returncode': 0})()

        with patch('core.audio_transcriber.subprocess.run', side_effect=fake_run), \
                patch('core.audio_transcriber.sys.executable', 'WhaleTalk.exe'):
            text = transcriber._transcribe_via_subprocess(Path('audio.wav'), 60)
        self.assertEqual(text, '子进程转写结果')
        self.assertFalse(Path(written['path']).exists())


    def test_empty_transcript_is_not_treated_as_failure(self):
        import json
        from unittest.mock import patch
        from core.audio_transcriber import LocalAudioTranscriber as T

        transcriber = T(use_subprocess=True)

        def fake_run(command, **kwargs):
            path = command[command.index('--result') + 1]
            Path(path).write_text(json.dumps({'ok': True, 'text': ''}), encoding='utf-8')
            return type('R', (), {'returncode': 0})()

        with patch('core.audio_transcriber.subprocess.run', side_effect=fake_run),                 patch('core.audio_transcriber.sys.executable', 'WhaleTalk.exe'):
            result = transcriber._transcribe_via_subprocess(Path('audio.wav'), 60)
        # 成功但无语音 -> 空字符串（不是 None），调用方不会再退回进程内加载模型
        self.assertEqual(result, '')
