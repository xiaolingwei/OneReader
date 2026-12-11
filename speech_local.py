"""Kokoro 本地神经语音引擎（完全离线）。

模型只需联网下载一次（约 120MB 起，存到 ~/.onereader_models），之后朗读全程离线：
- 中文文本先经 misaki 的 jieba + pypinyin 转成音素，再由 Kokoro ONNX 模型合成 24kHz 语音；
- 逐句合成、预取下一句，实时率约 0.5，语音不会断续；
- 合成结果写成临时 WAV，用 Windows MCI 播放，暂停/继续用 MCI 的原位暂停；
- 读完一段由 ``poll_finished`` 的增量通知界面翻页，接口与另外两个引擎一致。
"""
from __future__ import annotations

import ctypes
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from speech import SpeechError, split_speech_sentences
from speech_online import system_proxy

try:  # 企业网络下需要走系统证书存储，否则 https 校验失败
    import ssl

    import truststore
except ImportError:  # pragma: no cover - truststore 已在依赖里
    truststore = None
    import ssl

MODEL_DIR = Path.home() / ".onereader_models"
VOICES_FILE = "voices-v1.0.bin"
MCI_ALIAS = "onereader_local_tts"
POLL_INTERVAL_S = 0.06
MAX_RATE_STEP = 0.04
FIRST_CHUNK_LIMIT = 24
MAX_CHUNK_CHARS = 60
PRELOAD_CACHE_LIMIT = 4
DOWNLOAD_CHUNK = 512 * 1024
MISSING_MODELS_HINT = (
    "尚未安装离线语音模型。可在“显示设置 → 语音朗读”里点“下载语音模型”，"
    f"模型会保存到 {MODEL_DIR}，之后朗读完全离线。"
)
MISSING_DEPENDENCY = "离线神经语音需要 kokoro-onnx 与 misaki[zh]：python -m pip install kokoro-onnx \"misaki[zh]\""

# 模型精度：显示名 -> (文件名, 期望字节数, 下载地址候选)
MODEL_VARIANTS: dict[str, tuple[str, int, tuple[str, ...]]] = {
    "标准（int8，约 92MB）": (
        "kokoro-v1.0.int8.onnx", 92361271,
        ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx",),
    ),
    "高音质（fp32，约 325MB）": (
        "kokoro-v1.0.onnx", 325532387,
        ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",),
    ),
}
# 只有 GitHub Releases 上的这份导出与 kokoro-onnx 的输入签名一致（HF 上的 .pth 与 transformers 版 ONNX 都不能直接用）。
VOICES_SOURCES = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
)

VOICES_SIZE = 28214398
DEFAULT_VARIANT = "标准（int8，约 92MB）"
DEFAULT_VOICE = "晓晓（女 · 温柔自然，推荐）"

# Kokoro 的词表只认半角标点，misaki 输出的全角标点会被整句丢掉、导致一口气连读，
# 所以送进模型前统一换成等价的半角停顿符号。
PUNCTUATION_MAP = str.maketrans({
    "，": ",", "、": ",", "。": ".", "．": ".", "！": "!", "？": "?", "；": ";", "：": ":",
    "…": "…", "—": "—", "～": "—", "~": "—",
    "（": " ", "）": " ", "《": " ", "》": " ", "「": " ", "」": " ",
    "“": " ", "”": " ", "‘": " ", "’": " ", "『": " ", "』": " ",
    "　": " ", "\n": " ", "\r": " ", "\t": " ",
})
# 句末标点后的停顿：整句之间留白更久，逗号等句内标点由模型自己处理。
PAUSE_AFTER = {char: 0.30 for char in "。．.！!？?…"} | {char: 0.16 for char in "；;：:，,"}
DEFAULT_TAIL_PAUSE = 0.10
TRAILING_QUOTES = "”’」》）"

# Kokoro v1.0 内置音色：显示名 -> 模型内的音色 id（与在线语音同名）。
VOICES: dict[str, str] = {
    "晓晓（女 · 温柔自然，推荐）": "zf_xiaoxiao",
    "晓伊（女 · 明亮活泼）": "zf_xiaoyi",
    "小北（女 · 东北口音）": "zf_xiaobei",
    "小妮（女 · 陕西口音）": "zf_xiaoni",
    "云希（男 · 年轻清朗）": "zm_yunxi",
    "云扬（男 · 新闻播音）": "zm_yunyang",
    "云健（男 · 沉稳厚重）": "zm_yunjian",
    "云夏（男 · 少年）": "zm_yunxia",
}


def installed_variant(preferred: str | None = None) -> str | None:
    """返回已安装的模型精度名；优先用设置里选的精度，否则高音质优先。"""
    order = ([preferred] if preferred in MODEL_VARIANTS else []) + [
        name for name in ("高音质（fp32，约 325MB）", "标准（int8，约 92MB）") if name != preferred
    ]
    for name in order:
        filename, size, _ = MODEL_VARIANTS[name]
        path = MODEL_DIR / filename
        if path.is_file() and path.stat().st_size >= size * 0.99:
            if (MODEL_DIR / VOICES_FILE).is_file():
                return name
    return None


def models_ready(preferred: str | None = None) -> bool:
    return installed_variant(preferred) is not None


def model_paths(preferred: str | None = None) -> tuple[Path, Path]:
    variant = installed_variant(preferred)
    if variant is None:
        raise SpeechError(MISSING_MODELS_HINT)
    filename, _size, _sources = MODEL_VARIANTS[variant]
    return MODEL_DIR / filename, MODEL_DIR / VOICES_FILE


def _download(url_sources: tuple[str, ...], target: Path, expected: int,
              on_progress: Callable[[str, int, int], None] | None) -> None:
    """支持断点续传下载；任一地址失败则换下一个。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.stat().st_size >= expected * 0.99:
        return
    proxy = system_proxy()
    if truststore is not None:
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    else:
        context = ssl.create_default_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}),
        urllib.request.HTTPSHandler(context=context),
    )
    last_error: Exception | None = None
    for url in url_sources:
        try:
            part = target.with_suffix(target.suffix + ".part")
            done = part.stat().st_size if part.is_file() else 0
            request = urllib.request.Request(url)
            if done:
                request.add_header("Range", f"bytes={done}-")
            with opener.open(request, timeout=60) as response:
                total = int(response.headers.get("Content-Length") or 0) + done
                mode = "ab" if done and response.status == 206 else "wb"
                if mode == "wb":
                    done = 0
                with open(part, mode) as handle:
                    while True:
                        chunk = response.read(DOWNLOAD_CHUNK)
                        if not chunk:
                            break
                        handle.write(chunk)
                        done += len(chunk)
                        if on_progress is not None:
                            on_progress(target.name, done, total or expected)
            if part.stat().st_size >= expected * 0.99:
                part.replace(target)
                return
            last_error = OSError(f"{target.name} 下载不完整（{part.stat().st_size}/{expected} 字节）")
        except (urllib.error.URLError, OSError, ValueError) as error:
            last_error = error
            continue
    raise SpeechError(f"下载 {target.name} 失败：{last_error}")


def download_models(variant: str = DEFAULT_VARIANT,
                    on_progress: Callable[[str, int, int], None] | None = None) -> None:
    """下载所选精度的模型与音色文件；已完整存在的文件会跳过。"""
    filename, size, sources = MODEL_VARIANTS.get(variant, MODEL_VARIANTS[DEFAULT_VARIANT])
    _download(tuple(sources), MODEL_DIR / filename, size, on_progress)
    _download(VOICES_SOURCES, MODEL_DIR / VOICES_FILE, VOICES_SIZE, on_progress)


def split_head(text: str, limit: int) -> tuple[str, str]:
    """把过长的首句切成“短开头 + 余下部分”，让第一声尽快出来。"""
    if len(text) <= limit:
        return text, ""
    window = text[:limit]
    cut = max((match.end() for match in re.finditer(r"[，,、；;：:\s]", window)), default=0)
    if cut < limit // 2:
        cut = limit
    return text[:cut].strip(), text[cut:].strip()


def kokoro_punctuation(phonemes: str) -> str:
    """把 misaki 输出的全角标点换成 Kokoro 词表认得的半角停顿符号。"""
    return phonemes.translate(PUNCTUATION_MAP)


def tail_pause(text: str) -> float:
    """按句子结尾标点决定补多长静音，保证听感上的断句。"""
    for char in reversed(text.rstrip()):
        if char in PAUSE_AFTER:
            return PAUSE_AFTER[char]
        if not char.isspace() and char not in TRAILING_QUOTES:
            return DEFAULT_TAIL_PAUSE
    return DEFAULT_TAIL_PAUSE


def write_wave(path: Path, samples: object, sample_rate: int, pause: float = 0.0) -> None:
    """把 float32 采样写成 16bit 单声道 WAV，可在末尾补静音。"""
    import numpy as np

    data = np.clip(np.asarray(samples, dtype="float32"), -1.0, 1.0)
    if pause > 0:
        silence = np.zeros(int(sample_rate * pause), dtype="float32")
        data = np.concatenate([data, silence])
    pcm = (data * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())


@dataclass
class _Chunk:
    text: str
    path: Path | None = None


@dataclass
class _Utterance:
    token: int
    chunks: list[_Chunk] = field(default_factory=list)
    index: int = 0


class LocalSpeechEngine:
    """基于 Kokoro 的离线神经语音引擎，接口与另外两个引擎一致。"""

    def __init__(self, variant: str | None = None) -> None:
        self._variant = variant
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._utterance: _Utterance | None = None
        self._token = 0
        self._finished = 0
        self._quit = False
        self._paused = False
        self._prefetch: threading.Thread | None = None
        self._infer_lock = threading.Lock()
        self._kokoro = None
        self._g2p = None
        self._load_error: str | None = None
        self._preloaded: dict[tuple[str, float, str], Path] = {}
        self._preloading: tuple[str, float, str] | None = None
        self._pending_preload: tuple[tuple[str, float, str], str, str] | None = None
        self._preload_serial = 0
        self._config: dict[str, object] = {"voice": VOICES[DEFAULT_VOICE], "rate": 0, "volume": 100}
        self._error: str | None = None
        self._workdir = Path(tempfile.mkdtemp(prefix="onereader-local-tts-"))
        self._mci = ctypes.windll.winmm
        # 启动即预热模型，避免第一次朗读时明显等待。
        self._thread = threading.Thread(target=self._run, name="onereader-tts-local", daemon=True)
        self._thread.start()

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
                  pitch: int = 0, proxy: str = "") -> None:
        """音色可传显示名或 Kokoro 音色 id；``pitch`` 与 ``proxy`` 仅用于签名一致。"""
        if voice in VOICES:
            resolved = VOICES[voice]
        elif voice and voice in set(VOICES.values()):
            resolved = voice
        else:
            resolved = VOICES[DEFAULT_VOICE]
        with self._lock:
            self._config = {
                "voice": resolved,
                "rate": max(-10, min(10, int(rate))),
                "volume": max(0, min(100, int(volume))),
            }

    def speak(self, text: str) -> None:
        """打断当前朗读并朗读新文字；读完由 ``poll_finished`` 增量通知界面。"""
        if not models_ready(self._variant):
            raise SpeechError(MISSING_MODELS_HINT)
        with self._lock:
            load_error = self._load_error
        if load_error:
            raise SpeechError(load_error)
        sentences = split_speech_sentences(text, MAX_CHUNK_CHARS)
        if not sentences:
            return
        first = sentences[0]
        if len(first) > FIRST_CHUNK_LIMIT:
            # 首块越长开口越久；切成短开头先出声，预合成也按同一块做，翻页即可命中。
            head, rest = split_head(first, FIRST_CHUNK_LIMIT)
            sentences = [head, *([rest] if rest else []), *sentences[1:]]
        chunks = [_Chunk(piece) for piece in sentences]
        if not chunks:
            return
        with self._lock:
            self._error = None
        with self._lock:
            self._token += 1
            self._utterance = _Utterance(self._token, chunks)
            self._paused = False
        self._wake.set()

    def preload(self, text: str) -> None:
        """预合成 text 的第一块；等本页最后一块开始播放后再合成，翻页时即可立刻出声。"""
        sentences = split_speech_sentences(text, MAX_CHUNK_CHARS)
        if not sentences:
            return
        first = sentences[0]
        if len(first) > FIRST_CHUNK_LIMIT:
            first = split_head(first, FIRST_CHUNK_LIMIT)[0]
        with self._lock:
            if self._kokoro is None or self._quit:
                return  # 模型还没就绪
            key = self._key(first)
            if key in self._preloaded or key == self._preloading:
                return
            if self._pending_preload is not None and self._pending_preload[0] == key:
                return
            self._preload_serial += 1
            self._pending_preload = (key, first, "preload-%d" % self._preload_serial)
            idle = self._utterance is None
        if idle:
            self._launch_preload()

    def _launch_preload(self) -> None:
        """把挂起的预合成交给后台线程：此时没有页内预取要抢推理锁。"""
        with self._lock:
            task = self._pending_preload
            if task is None or self._quit or task[0] == self._preloading:
                return
            self._pending_preload = None
            self._preloading = task[0]
        key, text, name = task
        threading.Thread(target=self._preload_worker, args=(key, text, name),
                         name="onereader-tts-local-preload", daemon=True).start()

    def _key(self, text: str) -> tuple[str, float, str]:
        config = self._config
        return (
            str(config["voice"]),
            round(max(0.5, min(2.0, 1.0 + int(config["rate"]) * MAX_RATE_STEP)), 3),
            text,
        )

    def _preload_worker(self, key: tuple[str, float, str], text: str, name: str) -> None:
        with self._lock:
            config = dict(self._config)
        path: Path | None = None
        try:
            path = self._render(text, config, name)
        except SpeechError:
            path = None
        with self._lock:
            self._preloading = None
            if path is None:
                return
            self._preloaded[key] = path
            while len(self._preloaded) > PRELOAD_CACHE_LIMIT:
                oldest = next(iter(self._preloaded))
                stale = self._preloaded.pop(oldest, None)
                if stale is not None:
                    try:
                        stale.unlink(missing_ok=True)
                    except OSError:
                        pass

    def _take_preloaded(self, text: str) -> Path | None:
        with self._lock:
            path = self._preloaded.pop(self._key(text), None)
        if path is not None and path.is_file():
            return path
        return None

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
            thread.join(4.0)
        self._thread = None
        prefetch = self._prefetch
        if prefetch is not None:
            prefetch.join(2.0)
        shutil.rmtree(self._workdir, ignore_errors=True)

    # --- 工作线程 ---------------------------------------------------
    def _run(self) -> None:
        if not self._load():
            return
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

    def _load(self) -> bool:
        """在工作线程内加载模型与中文 G2P，失败时记录可直接展示的原因。"""
        try:
            from kokoro_onnx import Kokoro
            from misaki import zh
        except ImportError:
            with self._lock:
                self._load_error = MISSING_DEPENDENCY
            return False
        try:
            model, voices = model_paths(self._variant)
            kokoro = Kokoro(str(model), str(voices))
            g2p = zh.ZHG2P()
        except SpeechError as error:
            with self._lock:
                self._load_error = str(error)
            return False
        except Exception as error:  # noqa: BLE001 - 模型损坏或运行库异常
            with self._lock:
                self._load_error = f"离线语音模型加载失败：{error}"
            return False
        with self._lock:
            self._kokoro, self._g2p = kokoro, g2p
            self._load_error = None
        # 首次调用 jieba 需要建词典缓存，提前预热。
        try:
            g2p("预热")
        except Exception:  # noqa: BLE001 - 预热失败不影响后续朗读
            pass
        return True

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
            if utterance.index >= len(utterance.chunks) - 2:
                # 临近本页结尾、推理空出时就预合成下一页首块。
                self._launch_preload()
            if not self._play(path, utterance):
                return False
            utterance.index += 1
            self._remove_chunk_file(chunk)
        return True

    def _resolve_chunk(self, chunk: _Chunk, utterance: _Utterance, index: int) -> Path | None:
        if chunk.path is None:
            prefetch = self._prefetch
            if prefetch is not None and prefetch.is_alive():
                prefetch.join(5.0)
        if chunk.path is None:
            chunk.path = self._take_preloaded(chunk.text)  # 翻页时命中预合成，免等待
        if chunk.path is None:
            chunk.path = self._synthesize(chunk.text, utterance, index)
        return chunk.path

    def _play(self, path: Path, utterance: _Utterance) -> bool:
        """经 MCI 播放单句 WAV；返回 False 表示被打断或被替换。"""
        if self._mci_command(f'open "{path}" type waveaudio alias {MCI_ALIAS}') != 0:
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
        index = utterance.index + 1
        if index >= len(utterance.chunks):
            return
        chunk = utterance.chunks[index]
        if chunk.path is not None:
            return

        previous = self._prefetch

        def worker() -> None:
            if previous is not None and previous.is_alive():
                # 上一块的预取还在跑：等它结束再接力，别直接放弃这块。
                previous.join(10.0)
            try:
                chunk.path = self._synthesize(chunk.text, utterance, index)
            except SpeechError:
                chunk.path = None

        self._prefetch = threading.Thread(target=worker, name="onereader-tts-local-prefetch", daemon=True)
        self._prefetch.start()

    def _render(self, text: str, config: dict[str, object], name: str) -> Path | None:
        """合成一句话并写成临时 WAV；不涉及任务状态，供朗读与预合成共用。"""
        with self._lock:
            kokoro, g2p = self._kokoro, self._g2p
        if kokoro is None or g2p is None:
            raise SpeechError(self._load_error or MISSING_MODELS_HINT)
        try:
            phonemes = kokoro_punctuation(str(g2p(text)))
            if not phonemes.strip():
                return None
            with self._infer_lock:
                samples, sample_rate = kokoro.create(
                    phonemes, voice=str(config["voice"]),
                    speed=max(0.5, min(2.0, 1.0 + int(config["rate"]) * MAX_RATE_STEP)),
                    lang="zh", is_phonemes=True,
                )
        except Exception as error:  # noqa: BLE001 - 合成异常统一转成提示
            raise SpeechError(f"离线语音合成失败（{type(error).__name__}）：{error}") from error
        path = self._workdir / f"{name}.wav"
        write_wave(path, samples, int(sample_rate), tail_pause(text))
        return path

    def _synthesize(self, text: str, utterance: _Utterance, index: int) -> Path | None:
        with self._lock:
            config = dict(self._config)
            alive = self._utterance is utterance and not self._quit
        if not alive:
            return None
        return self._render(text, config, f"chunk-{utterance.token}-{index}")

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
