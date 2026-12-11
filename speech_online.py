"""微软在线语音朗读引擎（edge-tts）。

用神经音色（晓晓、晓伊、云希等）合成 MP3，再用 Windows MCI 播放：
- 合成经系统代理访问微软在线语音端点，界面线程只提交任务，工作线程负责合成与播放；
- 逐句合成并预取下一句，句间几乎无空白；
- 暂停/继续使用 MCI 的 pause/resume，从原位置接着播；
- 读完一段由 ``poll_finished`` 的增量通知界面翻页，接口与系统语音引擎一致。
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import re
import shutil
import tempfile
import threading
import time
import winreg
from dataclasses import dataclass, field
from pathlib import Path

from speech import SpeechError, split_speech_chunks

try:
    import edge_tts
except ImportError:  # pragma: no cover - 未安装在线语音依赖
    edge_tts = None

DEFAULT_PITCH_HZ = 0
MCI_ALIAS = "onereader_online_tts"
POLL_INTERVAL_S = 0.06
MAX_RATE_PERCENT = 60
MAX_PITCH_HZ = 100
MISSING_DEPENDENCY = "在线语音需要 edge-tts，请先执行：python -m pip install edge-tts"

# 微软在线语音的常用音色：显示名 -> ShortName。
CHINESE_VOICES: dict[str, str] = {
    "晓晓（女 · 温柔自然，推荐）": "zh-CN-XiaoxiaoNeural",
    "晓伊（女 · 明亮活泼）": "zh-CN-XiaoyiNeural",
    "云希（男 · 年轻清朗）": "zh-CN-YunxiNeural",
    "云扬（男 · 新闻播音）": "zh-CN-YunyangNeural",
    "云健（男 · 沉稳厚重）": "zh-CN-YunjianNeural",
    "云夏（男 · 少年）": "zh-CN-YunxiaNeural",
    "辽宁小北（女 · 东北方言）": "zh-CN-liaoning-XiaobeiNeural",
    "陕西小妮（女 · 陕西方言）": "zh-CN-shaanxi-XiaoniNeural",
    "Aria（英文 · 女）": "en-US-AriaNeural",
    "Jenny（英文 · 女）": "en-US-JennyNeural",
    "Guy（英文 · 男）": "en-US-GuyNeural",
}
DEFAULT_VOICE = next(iter(CHINESE_VOICES))
SHORT_NAMES = set(CHINESE_VOICES.values())


def system_proxy() -> str:
    """读取 Windows Internet 设置里的系统代理；取不到或已关闭时返回空串。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            server = str(winreg.QueryValueEx(key, "ProxyServer")[0]).strip()
    except OSError:
        return ""
    if not enabled or not server:
        return ""
    first = re.split(r"[;\s]", server)[0]
    return first if "://" in first else f"http://{first}"


@dataclass
class _Chunk:
    text: str
    path: Path | None = None


@dataclass
class _Utterance:
    token: int
    chunks: list[_Chunk] = field(default_factory=list)
    index: int = 0


class OnlineSpeechEngine:
    """线程安全的在线语音朗读器，接口与系统语音引擎一致。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._utterance: _Utterance | None = None
        self._token = 0
        self._finished = 0
        self._quit = False
        self._paused = False
        self._prefetch: threading.Thread | None = None
        self._config: dict[str, object] = {
            "voice": CHINESE_VOICES[DEFAULT_VOICE],
            "rate": 0,
            "volume": 100,
            "pitch": DEFAULT_PITCH_HZ,
            "proxy": "",
        }
        self._error: str | None = None
        self._workdir = Path(tempfile.mkdtemp(prefix="onereader-tts-"))
        self._mci = ctypes.windll.winmm

    # --- 对外接口 ---------------------------------------------------
    @property
    def error(self) -> str | None:
        with self._lock:
            return self._error

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._utterance is not None

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def poll_finished(self) -> int:
        with self._lock:
            return self._finished

    def configure(self, voice: str = "", rate: int = 0, volume: int = 100,
                  pitch: int = DEFAULT_PITCH_HZ, proxy: str = "") -> None:
        """voice 可传显示名或微软 ShortName；空值回落到默认音色。"""
        if voice in CHINESE_VOICES:
            resolved = CHINESE_VOICES[voice]
        elif voice in SHORT_NAMES:
            resolved = voice
        else:
            resolved = CHINESE_VOICES[DEFAULT_VOICE]
        with self._lock:
            self._config = {
                "voice": resolved,
                "rate": max(-10, min(10, int(rate))),
                "volume": max(0, min(100, int(volume))),
                "pitch": max(-MAX_PITCH_HZ, min(MAX_PITCH_HZ, int(pitch))),
                "proxy": proxy.strip() or system_proxy() or os.environ.get("HTTPS_PROXY", ""),
            }

    def preload(self, text: str) -> None:
        """预留接口：在线引擎每句都要联网合成，预取由内部逐句完成。"""

    def speak(self, text: str) -> None:
        """打断当前朗读并朗读新文字；读完由 ``poll_finished`` 增量通知界面。"""
        if edge_tts is None:
            raise SpeechError(MISSING_DEPENDENCY)
        chunks = [_Chunk(piece) for piece in split_speech_chunks(text)]
        if not chunks:
            return
        with self._lock:
            self._error = None
        self._start_worker()
        with self._lock:
            self._token += 1
            self._utterance = _Utterance(self._token, chunks)
            self._paused = False
        self._wake.set()

    def stop(self) -> None:
        """立即停止朗读与播放。"""
        with self._lock:
            self._token += 1
            self._utterance = None
            self._paused = False
        self._wake.set()
        self._stop_audio()

    def pause(self) -> None:
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def shutdown(self) -> None:
        with self._lock:
            self._quit = True
            self._utterance = None
            self._token += 1
        self._wake.set()
        self._stop_audio()
        thread = self._thread
        if thread is not None:
            thread.join(3.0)
        self._thread = None
        prefetch = self._prefetch
        if prefetch is not None:
            prefetch.join(1.5)
        shutil.rmtree(self._workdir, ignore_errors=True)

    # --- 工作线程 ---------------------------------------------------
    def _start_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._quit = False
            self._thread = threading.Thread(target=self._run, name="onereader-tts-online", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            with self._lock:
                quit_now = self._quit
                utterance = self._utterance
            if quit_now:
                break
            if utterance is None:
                self._wake.wait(0.2)
                self._wake.clear()
                continue
            completed = self._speak_utterance(utterance)
            with self._lock:
                if self._utterance is utterance and not self._quit:
                    if completed:
                        self._utterance = None
                        self._finished += 1
                    elif self._error:
                        # 合成或播放失败时释放任务状态，避免界面一直显示"朗读中"。
                        self._utterance = None

    def _speak_utterance(self, utterance: _Utterance) -> bool:
        while utterance.index < len(utterance.chunks):
            if not self._wait_until_resumed(utterance):
                return False
            chunk = utterance.chunks[utterance.index]
            try:
                path = self._resolve_chunk(chunk, utterance, utterance.index)
            except SpeechError as error:
                with self._lock:
                    self._error = str(error)
                return False
            if path is None:
                return False
            self._start_prefetch(utterance)
            if not self._play(path, utterance):
                return False
            utterance.index += 1
            self._remove_chunk_file(chunk)
        return True

    def _resolve_chunk(self, chunk: _Chunk, utterance: _Utterance, index: int) -> Path | None:
        """取本句音频：优先用预取结果，未就绪时等一会儿再自行合成。"""
        if chunk.path is None:
            prefetch = self._prefetch
            if prefetch is not None and prefetch.is_alive():
                prefetch.join(5.0)
        if chunk.path is None:
            chunk.path = self._synthesize(chunk.text, utterance, index)
        return chunk.path

    def _play(self, path: Path, utterance: _Utterance) -> bool:
        """经 MCI 播放单个句子；返回 False 表示被打断或被替换。"""
        if self._mci_command(f'open "{path}" type mpegvideo alias {MCI_ALIAS}') != 0:
            with self._lock:
                self._error = "系统无法播放合成的语音文件。"
            return False
        with self._lock:
            config = dict(self._config)
        self._mci_command(f"setaudio {MCI_ALIAS} volume to {max(0, min(1000, int(config['volume']) * 10))}")
        started = False
        applied_pause = False
        while True:
            with self._lock:
                alive = self._utterance is utterance
                paused = self._paused
                quit_now = self._quit
            if quit_now or not alive:
                self._stop_audio()
                return False
            if not started:
                if paused:
                    time.sleep(POLL_INTERVAL_S)
                    continue
                if self._mci_command(f"play {MCI_ALIAS}") != 0:
                    self._stop_audio()
                    with self._lock:
                        self._error = "系统无法播放合成的语音文件。"
                    return False
                started = True
                continue
            if paused != applied_pause:
                self._mci_command(f"pause {MCI_ALIAS}" if paused else f"resume {MCI_ALIAS}")
                applied_pause = paused
            if self._mci_status("mode") == "stopped":
                self._mci_command(f"close {MCI_ALIAS}")
                return True
            time.sleep(POLL_INTERVAL_S)

    def _wait_until_resumed(self, utterance: _Utterance) -> bool:
        while True:
            with self._lock:
                if self._quit or self._utterance is not utterance:
                    return False
                if not self._paused:
                    return True
            time.sleep(0.03)

    def _start_prefetch(self, utterance: _Utterance) -> None:
        """预取下一句，缩短句间空白。"""
        index = utterance.index + 1
        if index >= len(utterance.chunks):
            return
        chunk = utterance.chunks[index]
        if chunk.path is not None:
            return
        prefetch = self._prefetch
        if prefetch is not None and prefetch.is_alive():
            return

        def worker() -> None:
            try:
                chunk.path = self._synthesize(chunk.text, utterance, index)
            except SpeechError:
                chunk.path = None

        self._prefetch = threading.Thread(target=worker, name="onereader-tts-prefetch", daemon=True)
        self._prefetch.start()

    def _synthesize(self, text: str, utterance: _Utterance, index: int) -> Path | None:
        with self._lock:
            config = dict(self._config)
            alive = self._utterance is utterance and not self._quit
        if not alive:
            return None
        rate = int(config["rate"]) * (MAX_RATE_PERCENT // 10)
        pitch = int(config["pitch"])
        communicate = edge_tts.Communicate(
            text, str(config["voice"]), proxy=str(config["proxy"]) or None,
            rate=f"{rate:+d}%", pitch=f"{pitch:+d}Hz", volume="+0%",
        )
        path = self._workdir / f"chunk-{utterance.token}-{index}.mp3"
        try:
            asyncio.run(communicate.save(str(path)))
        except Exception as error:  # noqa: BLE001 - 网络与代理异常统一转为提示
            raise SpeechError(f"在线语音合成失败（{type(error).__name__}）：{error}") from error
        if not path.exists() or path.stat().st_size == 0:
            raise SpeechError("在线语音没有返回音频数据，请检查代理设置。")
        return path

    def _remove_chunk_file(self, chunk: _Chunk) -> None:
        path = chunk.path
        chunk.path = None
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _stop_audio(self) -> None:
        self._mci_command(f"stop {MCI_ALIAS}")
        self._mci_command(f"close {MCI_ALIAS}")

    def _mci_command(self, command: str) -> int:
        try:
            return int(self._mci.mciSendStringW(command, None, 0, None))
        except Exception:  # noqa: BLE001 - MCI 不可用时按失败处理
            return -1

    def _mci_status(self, name: str) -> str:
        buffer = ctypes.create_unicode_buffer(128)
        try:
            self._mci.mciSendStringW(f"status {MCI_ALIAS} {name}", buffer, 128, None)
        except Exception:  # noqa: BLE001
            return ""
        return buffer.value
