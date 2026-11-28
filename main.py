#!/usr/bin/env python3
"""
鲸语 - B站智能运营助手
主入口文件
"""

import sys
import os
from pathlib import Path

# The bootstrap uses only the standard library and runs before PyQt/app imports.
PROJECT_ROOT = Path(__file__).parent
if getattr(sys, 'frozen', False):
    # Keep user data beside the downloaded executable, outside PyInstaller's temp extraction.
    os.chdir(Path(sys.executable).resolve().parent)
    if os.name == 'nt':
        # PyQt's DLLs are nested below _internal; retain directory handles for Windows DLL lookup.
        _DLL_DIRECTORY_HANDLES = []
        for dll_dir in (
            Path(getattr(sys, '_MEIPASS', PROJECT_ROOT)) / 'PyQt6' / 'Qt6' / 'bin',
            Path(getattr(sys, '_MEIPASS', PROJECT_ROOT)),
        ):
            if dll_dir.is_dir():
                _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(str(dll_dir)))
sys.path.insert(0, str(PROJECT_ROOT))
from utils.dependency_bootstrap import ensure_required_dependencies

try:
    ensure_required_dependencies()
except Exception as exc:
    # Windowed builds have no stderr; avoid turning a startup error into a crash.
    if sys.stderr is not None:
        print(f"依赖准备失败: {exc}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def _transcription_self_check(argv) -> int:
    """Diagnostic entry point for the portable transcription component."""
    log_dir = Path('data/logs')
    log_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    try:
        from utils.transcription_component import (
            component_info, configure_hf_endpoint, ensure_importable,
        )
        lines.append(f'component_info={component_info()}')
        lines.append(f'importable={ensure_importable()}')
        lines.append(f'hf_endpoint={configure_hf_endpoint()}')
        import av
        import ctranslate2
        import faster_whisper
        import numpy
        lines.append(f'faster_whisper={getattr(faster_whisper, "__version__", "?")}')
        lines.append(f'ctranslate2={getattr(ctranslate2, "__version__", "?")}')
        lines.append(f'av={getattr(av, "__version__", "?")}')
        lines.append(f'numpy={numpy.__version__}')
        model_name = 'tiny'
        if '--model' in argv:
            model_index = argv.index('--model')
            if model_index + 1 < len(argv) and not argv[model_index + 1].startswith('--'):
                model_name = argv[model_index + 1]
        from core.audio_transcriber import LocalAudioTranscriber
        manual_model = LocalAudioTranscriber.local_model_path(
            Path('data/models/faster-whisper'), model_name
        )
        lines.append(f'manual_model_path={manual_model}')
        model_argument = manual_model or model_name
        if '--download-model' in argv:
            from faster_whisper import WhisperModel
            WhisperModel(
                model_argument,
                device='cpu',
                compute_type='int8',
                download_root='data/models/faster-whisper',
            )
            lines.append(f'model_ready={model_name}')
        if '--transcribe-wav' in argv:
            wav_index = argv.index('--transcribe-wav')
            if wav_index + 1 >= len(argv):
                raise RuntimeError('--transcribe-wav 需要一个 WAV 文件路径')
            wav_path = argv[wav_index + 1]
            import wave

            import numpy as np
            from faster_whisper import WhisperModel
            model = WhisperModel(
                model_argument,
                device='cpu',
                compute_type='int8',
                download_root='data/models/faster-whisper',
            )
            with wave.open(wav_path, 'rb') as handle:
                frames = handle.readframes(handle.getnframes())
            audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            segments, info = model.transcribe(
                audio, beam_size=3, vad_filter=True,
                condition_on_previous_text=False,
            )
            text = ' '.join(
                segment.text.strip() for segment in segments if segment.text.strip()
            )
            lines.append(f'transcript_language={getattr(info, "language", "?")}')
            lines.append(f'transcript={text}')
        lines.append('RESULT=OK')
    except Exception as exc:  # noqa: BLE001
        import traceback
        lines.append(f'RESULT=ERROR: {exc}')
        lines.append(traceback.format_exc())
    (log_dir / 'transcription-selfcheck.log').write_text(
        '\n'.join(lines), encoding='utf-8'
    )
    return 0


def _transcribe_wav_cli(argv) -> int:
    """One-shot transcription in a short-lived process.

    本地识别模型加载后会向系统提交数 GB 的（分页）内存，而进程退出时才会真正归还。
    主程序因此不改持模型：需要转写时启动这个模式，转写完就退出。
    窗口化打包没有 stdout，结果写到 --result 指定的文件里。
    """
    import json as _json

    def _arg(name: str, default: str = '') -> str:
        if name in argv:
            index = argv.index(name)
            if index + 1 < len(argv):
                return argv[index + 1]
        return default

    wav_path = _arg('--wav')
    result_path = _arg('--result')
    if not wav_path or not result_path:
        return 2
    payload = {'ok': False, 'error': '未开始'}
    try:
        from core.audio_transcriber import LocalAudioTranscriber
        transcriber = LocalAudioTranscriber(
            model_name=_arg('--model', 'medium') or 'medium',
            device=_arg('--device', 'cpu') or 'cpu',
        )
        payload['text'] = transcriber.transcribe_wav(Path(wav_path)) or ''
        payload['ok'] = True
    except Exception as exc:  # noqa: BLE001
        import traceback
        payload['error'] = str(exc)
        payload['traceback'] = traceback.format_exc()
    try:
        Path(result_path).write_text(
            _json.dumps(payload, ensure_ascii=False), encoding='utf-8'
        )
    except OSError:
        return 3
    return 0


def _quit_running_instance(data_dir: Path = Path('data'), wait_seconds: float = 30.0) -> int:
    """``--quit``：请正在运行的实例正常退出，并等它真的结束。

    托盘程序不响应 WM_CLOSE，强杀会留下残留锁和半截日志；这条通路让
    升级脚本、部署脚本和人都能体面地把它关掉。
    """
    import time

    from utils.app_ipc import is_running, request_quit
    from utils.logger import setup_logger
    from utils.single_instance import is_pid_alive, read_lock_pid

    # 与主程序写同一份日志，退出是否体面一目了然。
    logger = setup_logger()
    lock_path = Path(data_dir) / 'app.lock'
    pid = read_lock_pid(lock_path)
    if not request_quit(Path(data_dir)):
        logger.info('退出请求：当前没有正在运行的鲸语实例')
        logger.complete()
        return 0
    logger.info(f'已发送退出请求（pid={pid or "?"}），等待进程结束')
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if pid is not None and not is_pid_alive(pid):
            logger.info('鲸语已退出')
            logger.complete()
            return 0
        if pid is None and not is_running(Path(data_dir)):
            logger.info('鲸语已退出')
            logger.complete()
            return 0
        time.sleep(0.3)
    logger.warning(f'等待超时（{wait_seconds:.0f} 秒），进程仍未退出')
    logger.complete()
    return 1


if '--transcription-self-test' in sys.argv:
    sys.exit(_transcription_self_check(sys.argv))

if '--transcribe-wav-to' in sys.argv:
    sys.exit(_transcribe_wav_cli(sys.argv))

if '--quit' in sys.argv:
    sys.exit(_quit_running_instance())

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

from gui.main_window import MainWindow
from utils.logger import setup_logger
from utils.config_manager import ConfigManager
from utils.ffmpeg_bootstrap import ensure_ffmpeg
from utils.persona_defaults import ensure_default_persona


def main():
    """程序主入口"""
    # 初始化日志
    logger = setup_logger()
    # 版本号写进启动横幅，出问题时看日志首行即可确认跑的是哪个版本。
    from utils.updater import APP_NAME, APP_VERSION

    logger.info("=" * 60)
    logger.info(f"{APP_NAME} · B站智能运营助手 v{APP_VERSION} 启动")
    logger.info("=" * 60)

    # 单文件版：首次启动解压内置 ffmpeg
    ensure_ffmpeg()

    # 初始化配置
    config_manager = ConfigManager()
    if not config_manager.config_file.exists():
        logger.info("首次运行，创建默认配置文件")
        config_manager.create_default_config()

    # 首次启动释放打包的默认人设；已有 data/persona.md 时不会覆盖。
    ensure_default_persona(config_manager.get('persona.persona_file', 'data/persona.md'))

    # 创建应用
    app = QApplication(sys.argv)
    app.setApplicationName("鲸语")
    icon_path = PROJECT_ROOT / "assets" / "whale-assistant.ico"
    if icon_path.exists():
        from PyQt6.QtGui import QIcon
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyle("Fusion")  # 使用Fusion风格

    # 单实例保护：双开会同时自动运营，容易重复评论/私信并触发风控。
    from PyQt6.QtWidgets import QMessageBox
    from utils.single_instance import acquire_instance_lock

    instance_lock = acquire_instance_lock(Path('data/app.lock'))
    if instance_lock is None:
        logger.warning("已有实例在运行，本次启动已退出")
        QMessageBox.information(
            None, "鲸语已在运行",
            "检测到鲸语已经在后台运行。\n"
            "请从系统托盘打开它，避免两个程序同时操作账号。"
        )
        return 0
    app.aboutToQuit.connect(instance_lock.unlock)

    # 设置高DPI支持
    if hasattr(Qt, 'AA_EnableHighDpiScaling'):
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
    if hasattr(Qt, 'AA_UseHighDpiPixmaps'):
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)

    # 创建主窗口
    main_window = MainWindow()
    main_window.show()

    # 外部退出通道：托盘程序收不到 WM_CLOSE，`--quit` 走本地套接字让它正常退出。
    from utils.app_ipc import QuitServer

    quit_server = QuitServer(Path('data'), parent=main_window)
    quit_server.quit_requested.connect(lambda: main_window.quit_application(force=True))
    app.aboutToQuit.connect(quit_server.close)

    # 配置检查：不阻塞启动，只在界面提示缺失项，避免首次安装无法进入。
    try:
        from utils.config_validator import validate_config
        valid, message = validate_config(config_manager)
        if not valid:
            logger.warning(message)
            main_window.statusBar.showMessage(
                "配置不完整，请到「设置」完成 AI / B站配置", 15000
            )
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"配置检查失败: {exc}")

    logger.info("主窗口已显示")

    # 运行应用
    exit_code = app.exec()

    instance_lock.unlock()
    logger.info(f"程序退出，退出码: {exit_code}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
