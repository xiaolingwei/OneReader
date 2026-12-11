"""Windows SAPI 语音朗读引擎。

在主线程之外维护一个 STA 工作线程持有 ``SAPI.SpVoice``，所有 COM 调用都在该线程内完成；
界面线程只通过加锁的任务槽提交文本、暂停与停止请求，并按 ``poll_finished`` 的增量判断是否翻页。

系统语音的 ``Pause`` 在部分音色上不保证真正停顿，因此按句子分块朗读：暂停时立即清空当前句，
恢复后从被中断的句子开头继续，既能秒级响应，也不会漏字。
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass

try:  # 仅 Windows 可用
    import pythoncom
    import win32com.client
except ImportError:  # pragma: no cover - 非 Windows 或缺少 pywin32
    pythoncom = None
    win32com = None

SVSF_ASYNC = 1
SVSF_PURGE = 2
POLL_INTERVAL_MS = 25
CHUNK_LIMIT = 120
STARTUP_TIMEOUT = 5.0
MISSING_DEPENDENCY = "语音朗读需要 pywin32，请先执行：python -m pip install pywin32"
SENTENCE_PATTERN = re.compile(r"[^。！？!?；;…\n]+[。！？!?；;…]*")


class SpeechError(RuntimeError):
    """朗读引擎不可用或初始化失败。"""


def prepare_speech_text(text: str) -> str:
    """去掉单行阅读器为排版加入的装饰符号，避免被逐字念出。"""
    cleaned = text.replace("◆", " ").replace("•", " ").replace("　", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def split_speech_chunks(text: str, limit: int = CHUNK_LIMIT) -> list[str]:
    """把文本切成句子级小块，保证暂停响应及时且不出现超长单句。"""
    text = prepare_speech_text(text)
    if not text:
        return []
    chunks: list[str] = []
    current = ""
    for match in SENTENCE_PATTERN.finditer(text):
        sentence = match.group().strip()
        if not sentence:
            continue
        for part in _split_long_sentence(sentence, limit):
            if current and len(current) + len(part) > limit:
                chunks.append(current)
                current = ""
            current += part
    if current:
        chunks.append(current)
    return chunks


def _split_long_sentence(sentence: str, limit: int) -> list[str]:
    if len(sentence) <= limit:
        return [sentence]
    parts: list[str] = []
    buffer = ""
    for piece in re.split(r"(?<=[，,、：:])", sentence):
        if not piece:
            continue
        while len(piece) > limit:
            if buffer:
                parts.append(buffer)
                buffer = ""
            parts.append(piece[:limit])
            piece = piece[limit:]
        if buffer and len(buffer) + len(piece) > limit:
            parts.append(buffer)
            buffer = ""
        buffer += piece
    if buffer:
        parts.append(buffer)
    return parts


def split_speech_sentences(text: str, limit: int = CHUNK_LIMIT) -> list[str]:
    """按句切块（不做合并），供需要句间停顿的引擎使用；超长句再按逗号拆。"""
    text = prepare_speech_text(text)
    if not text:
        return []
    sentences: list[str] = []
    for match in SENTENCE_PATTERN.finditer(text):
        sentence = match.group().strip()
        if sentence:
            sentences.extend(_split_long_sentence(sentence, limit))
    return sentences


@dataclass
class _Utterance:
    """一次朗读任务：按块推进，并记录读到的块位置以支持暂停续读。"""
    token: int
    chunks: list[str]
    index: int = 0


def available_voices() -> list[str]:
    """返回系统已安装的语音描述列表，失败时返回空列表。"""
    if pythoncom is None or win32com is None:
        return []
    names: list[str] = []

    def worker() -> None:
        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            names.extend(token.GetDescription() for token in voice.GetVoices())
        except Exception:  # noqa: BLE001 - 取语音列表失败时降级为系统默认语音
            names.clear()
        finally:
            pythoncom.CoUninitialize()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(3.0)
    return names


class SpeechEngine:
    """线程安全的 SAPI 朗读器：一次只朗读一段文字，支持暂停续读与打断。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._utterance: _Utterance | None = None
        self._token = 0
        self._finished = 0
        self._quit = False
        self._paused = False
        self._pending_config: dict[str, object] | None = None
        self._error: str | None = None

    @property
    def error(self) -> str | None:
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
        """已自然读完的任务计数；界面线程按增量判断是否需要翻页。"""
        with self._lock:
            return self._finished

    def configure(self, voice: str = "", rate: int = 0, volume: int = 100,
                  pitch: int = 0, proxy: str = "") -> None:
        """更新音色、语速与音量；朗读中调用时从下一句开始生效。

        ``pitch`` 与 ``proxy`` 仅为与在线语音引擎保持相同签名，系统语音不支持。
        """
        with self._lock:
            self._pending_config = {"voice": voice, "rate": rate, "volume": volume}
        self._wake.set()

    def preload(self, text: str) -> None:
        """预留接口：系统语音合成几乎瞬时，无需预合成。"""

    def speak(self, text: str) -> None:
        """打断当前朗读并朗读新文字；读完由 ``poll_finished`` 的增量通知界面。"""
        chunks = split_speech_chunks(text)
        if not chunks:
            return
        if pythoncom is None or win32com is None:
            raise SpeechError(MISSING_DEPENDENCY)
        self._start_worker()
        with self._lock:
            self._token += 1
            self._utterance = _Utterance(self._token, chunks)
            self._paused = False
        self._wake.set()

    def stop(self) -> None:
        """立即停止朗读，不再回调完成通知。"""
        with self._lock:
            self._token += 1
            self._utterance = None
            self._paused = False
        self._wake.set()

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
        thread = self._thread
        if thread is not None:
            thread.join(2.0)
        self._thread = None

    # --- 工作线程 ---------------------------------------------------
    def _start_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._quit = False
            self._ready.clear()
            self._error = None
            self._thread = threading.Thread(target=self._run, name="onereader-speech", daemon=True)
            self._thread.start()
        if not self._ready.wait(STARTUP_TIMEOUT):
            raise SpeechError("语音引擎初始化超时，请检查系统语音服务是否可用。")
        if self._error:
            raise SpeechError(self._error)

    def _run(self) -> None:
        pythoncom.CoInitialize()
        try:
            self._loop()
        finally:
            pythoncom.CoUninitialize()

    def _loop(self) -> None:
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
        except Exception as error:  # noqa: BLE001
            self._error = f"{MISSING_DEPENDENCY}（{error}）"
            self._ready.set()
            return
        self._ready.set()
        while True:
            with self._lock:
                config, self._pending_config = self._pending_config, None
                quit_now = self._quit
                utterance = self._utterance
            if quit_now:
                break
            if config is not None:
                self._apply_config(voice, config)
            if utterance is None:
                self._wake.wait(0.2)
                self._wake.clear()
                continue
            completed = self._speak_utterance(voice, utterance)
            with self._lock:
                if self._utterance is utterance and not self._quit:
                    if completed:
                        self._utterance = None
                        self._finished += 1
                    elif self._error:
                        # 出错时释放任务状态，避免界面一直显示"朗读中"。
                        self._utterance = None
        try:
            voice.Speak("", SVSF_ASYNC | SVSF_PURGE)
        except Exception:  # noqa: BLE001 - 退出清理失败无需打扰用户
            pass

    @staticmethod
    def _apply_config(voice: object, config: dict[str, object]) -> None:
        wanted = str(config.get("voice") or "")
        try:
            if wanted:
                for token in voice.GetVoices():  # type: ignore[attr-defined]
                    if token.GetDescription() == wanted:
                        voice.Voice = token  # type: ignore[attr-defined]
                        break
            voice.Rate = max(-10, min(10, int(config.get("rate", 0))))  # type: ignore[attr-defined]
            voice.Volume = max(0, min(100, int(config.get("volume", 100))))  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - 个别音色不支持某些属性时沿用系统默认
            return

    def _speak_utterance(self, voice: object, utterance: _Utterance) -> bool:
        """逐句朗读；返回 True 表示读完，False 表示被打断或被替换。"""
        while utterance.index < len(utterance.chunks):
            if not self._wait_until_resumed(utterance):
                return False
            text = utterance.chunks[utterance.index]
            try:
                voice.Speak(text, SVSF_ASYNC)  # type: ignore[attr-defined]
            except Exception as error:  # noqa: BLE001
                self._error = f"朗读失败：{error}"
                return False
            while True:
                with self._lock:
                    alive = self._utterance is utterance
                    paused = self._paused
                    quit_now = self._quit
                if quit_now or not alive:
                    self._purge(voice)
                    return False
                if paused:
                    # 暂停时清空当前句，恢复后从本句开头重读，避免漏字。
                    self._purge(voice)
                    break
                if voice.WaitUntilDone(POLL_INTERVAL_MS):  # type: ignore[attr-defined]
                    utterance.index += 1
                    break
        return True

    def _wait_until_resumed(self, utterance: _Utterance) -> bool:
        while True:
            with self._lock:
                if self._quit or self._utterance is not utterance:
                    return False
                if not self._paused:
                    return True
            time.sleep(0.03)

    @staticmethod
    def _purge(voice: object) -> None:
        """清空当前语音，避免残留语音与下一次朗读重叠。"""
        try:
            voice.Speak("", SVSF_ASYNC | SVSF_PURGE)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                if voice.WaitUntilDone(20):  # type: ignore[attr-defined]
                    return
            except Exception:  # noqa: BLE001
                return
