"""极简、无标题栏的 Windows 单行 TXT 阅读器。"""
from __future__ import annotations

import json
import ctypes
import os
import re
import tkinter as tk
import threading
import time
from datetime import date, datetime, timedelta
from dataclasses import asdict, dataclass
from pathlib import Path
from tkinter import colorchooser, filedialog, font, messagebox, simpledialog, ttk
import webbrowser

import customtkinter as ctk

from online_sources import OnlineDocument, fetch_article, fetch_weather
from document_readers import read_encoded_text, read_local_document
from speech import SpeechEngine, SpeechError, available_voices, prepare_speech_text
from speech_online import CHINESE_VOICES, OnlineSpeechEngine, system_proxy
from speech_local import (
    DEFAULT_VARIANT, MODEL_DIR, MODEL_VARIANTS, VOICES as LOCAL_VOICES,
    LocalSpeechEngine, download_models, installed_variant, models_ready,
)

APP_NAME = ""
SETTINGS_FILE = Path.home() / ".onereader_settings.json"
ONLINE_CACHE_FILE = Path.home() / ".onereader_online_cache.json"
DEFAULT_TEXT = "右键打开 TXT；使用空格、方向键或滚轮继续；右下角可调整大小。"
MIN_FONT_SIZE = 6
MAX_FONT_SIZE = 80
MIN_WINDOW_WIDTH = 180
MIN_WINDOW_HEIGHT = 30
SAVE_DELAY_MS = 800
BACKGROUND_SAMPLE_INTERVAL_MS = 1_000
SPEECH_WATCH_INTERVAL_MS = 100
UI_BG = "#f5f7fa"
UI_CARD = "#ffffff"
UI_CARD_HOVER = "#e5e7eb"
UI_TEXT = "#111827"
UI_MUTED = "#64748b"
UI_ACCENT = "#0369a1"
UI_ACCENT_DARK = "#0369a1"
UI_DANGER = "#dc2626"
UI_BORDER = "#d1d5db"
UI_ON_ACCENT = "#ffffff"
UI_DIALOG_BG = "#edf2f7"
UI_SURFACE = "#ffffff"
UI_SURFACE_MUTED = "#f8fafc"
UI_BUTTON_FONT = ("Microsoft YaHei UI", 12, "bold")
UI_BUTTON_HEIGHT = 40
UI_BUTTON_WIDTH = 136
SPEECH_DEFAULT_VOICE = "跟随系统"
SPEECH_ENGINE_SYSTEM = "系统语音（离线）"
SPEECH_ENGINE_ONLINE = "在线语音（女声晓晓等 · 神经音色）"
SPEECH_ENGINE_LOCAL = "本地神经语音（离线 · 需下载模型）"
SPEECH_ENGINES = (SPEECH_ENGINE_LOCAL, SPEECH_ENGINE_ONLINE, SPEECH_ENGINE_SYSTEM)
READING_THEMES = {
    "自定义": None,
    "云雾浅色": ("#f8fafc", "#1e293b"),
    "墨夜深色": ("#111827", "#e5e7eb"),
    "护眼暖色": ("#f6f1e5", "#3f3a32"),
}

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")


@dataclass
class Settings:
    background: str = "#1f2937"
    foreground: str = "#f9fafb"
    font_size: int = 28
    url: str = "https://github.com/"
    always_on_top: bool = False
    auto_seconds: int = 0
    idle_exit_seconds: int = 0
    geometry: str = "900x92"
    last_file: str = ""
    last_position: int = 0
    weather_city: str = "北京"
    last_online_source: str = ""
    online_progress: dict[str, int] | None = None
    file_progress: dict[str, int] | None = None
    bookmarks: dict[str, list[int]] | None = None
    opacity: float = 1.0
    font_opacity: float = 1.0
    inactive_opacity: float = 1.0
    disguise_text: str = ""
    font_family: str = "Microsoft YaHei UI"
    reading_theme: str = "自定义"
    text_padding: int = 25
    smart_breaks: bool = True
    auto_height: bool = False
    auto_match_background: bool = False
    reading_list: list[dict[str, object]] | None = None
    reading_history: list[dict[str, object]] | None = None
    reading_stats: dict[str, dict[str, float | int]] | None = None
    speech_voice: str = ""
    speech_rate: int = 2
    speech_volume: int = 100
    speech_page_gap_ms: int = 200
    speech_auto_page: bool = True
    speech_engine: str = SPEECH_ENGINE_LOCAL
    speech_pitch: int = 0
    speech_proxy: str = ""
    speech_variant: str = DEFAULT_VARIANT


class OneReader(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.settings = self.load_settings()
        self.content = DEFAULT_TEXT
        self.position = 0
        self.history: list[int] = []
        self.source_path: Path | None = None
        self.online_source = ""
        self.online_title = ""
        self.pointer_leave_job: str | None = None
        self.showing_url = False
        self.auto_job: str | None = None
        self.idle_exit_job: str | None = None
        self.save_job: str | None = None
        self.pointer_check_job: str | None = None
        self.pointer_watch_job: str | None = None
        self.pointer_was_inside: bool | None = None
        self.quick_hidden = False
        self.stats_job: str | None = None
        self.background_sample_job: str | None = None
        self.stats_last_tick = time.monotonic()
        self.stats_screen_key: tuple[str, int] | None = None
        self.stats_screen_counted = False
        self.current_screen_end = 0
        self.window_width = 900
        self.speaker: SpeechEngine | None = None
        self.speech_active = False
        self.speech_paused = False
        self.speech_continuous = self.settings.speech_auto_page
        self.speech_gap_job: str | None = None
        self.speech_watch_job: str | None = None
        self.speech_seen = 0
        self.speech_error_reported: str | None = None
        self.model_download: dict[str, object] | None = None
        self.settings.file_progress = self.settings.file_progress or {}
        self.settings.bookmarks = self.settings.bookmarks or {}
        self.settings.online_progress = self.settings.online_progress or {}
        self.settings.reading_list = self.settings.reading_list or []
        self.settings.reading_history = self.settings.reading_history or []
        self.settings.reading_stats = self.settings.reading_stats or {}

        self.title("")
        self.overrideredirect(True)
        self.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.restore_window_geometry()
        self.configure(bg=self.settings.background)
        self.attributes("-topmost", self.settings.always_on_top)
        self.attributes("-alpha", self.settings.opacity)
        self.protocol("WM_DELETE_WINDOW", self.close)

        self.reader_font = font.Font(family=self.settings.font_family, size=self.settings.font_size)
        self.build_ui()
        self.bind_events()
        self.apply_style()
        self.restore_last_reading()
        self.show_item()
        self.schedule_auto()
        self.schedule_idle_exit()
        self.schedule_stats_tick()
        self.schedule_background_sampling()
        self.schedule_pointer_watch()
        self.schedule_speech_watch()

    def build_ui(self) -> None:
        self.container = tk.Frame(self, bd=0, highlightthickness=0)
        self.container.pack(fill="both", expand=True)

        self.text = tk.Label(
            # 左上角 24px 拖动区覆盖在内容之上，为其预留额外空间。
            self.container, anchor="w", justify="left", padx=self.settings.text_padding, pady=0,
            font=self.reader_font, cursor="hand2"
        )
        self.text.pack(fill="both", expand=True)

        self.resize_grip = tk.Label(
            self.container, text="", anchor="se", cursor="size_nw_se",
            font=("Segoe UI Symbol", 10)
        )
        self.resize_grip.place(relx=1, rely=1, anchor="se", width=18, height=18)
        self.resize_grip.bind("<ButtonPress-1>", self.start_resize)
        self.resize_grip.bind("<B1-Motion>", self.resize_window)

        self.drag_handle = tk.Label(
            self.container, text="", anchor="center", cursor="fleur",
            font=("Segoe UI Symbol", 12)
        )
        self.drag_handle.place(relx=0, rely=0, anchor="nw", width=24, height=24)
        self.drag_handle.bind("<ButtonPress-1>", self.start_move)
        self.drag_handle.bind("<B1-Motion>", self.move_window)

        menu = tk.Menu(self, tearoff=False, font=("Microsoft YaHei UI", 9),
                   activebackground=UI_ACCENT, activeforeground=UI_ON_ACCENT)
        menu.add_command(label="下一屏", command=self.next_item, accelerator="→ / 空格")
        menu.add_command(label="上一屏", command=self.previous_item, accelerator="←")
        menu.add_separator()
        menu.add_command(label="朗读 / 暂停", command=self.toggle_speech, accelerator="Ctrl+R")
        self.speech_menu_index = menu.index("end")
        menu.add_command(label="连续朗读（自动翻页）", command=self.toggle_continuous_speech)
        self.speech_continuous_menu_index = menu.index("end")
        menu.add_command(label="停止朗读", command=self.stop_speech, accelerator="Ctrl+Shift+R")
        menu.add_separator()
        menu.add_command(label="打开文档…", command=self.open_txt, accelerator="Ctrl+O")
        menu.add_command(label="打开网页正文…", command=self.open_web_article, accelerator="Ctrl+U")
        menu.add_command(label="查看天气…", command=self.open_weather, accelerator="Ctrl+W")
        menu.add_separator()
        menu.add_command(label="阅读列表…", command=self.show_reading_list, accelerator="Ctrl+L")
        menu.add_command(label="历史记录…", command=self.show_reading_history, accelerator="Ctrl+H")
        menu.add_command(label="阅读统计…", command=self.show_reading_stats, accelerator="Ctrl+T")
        menu.add_command(label="搜索…", command=self.search_text, accelerator="Ctrl+F")
        menu.add_command(label="添加书签", command=self.add_bookmark, accelerator="Ctrl+B")
        menu.add_command(label="书签列表…", command=self.show_bookmarks)
        menu.add_separator()
        menu.add_command(label="显示设置…", command=self.show_settings, accelerator="Ctrl+,")
        menu.add_command(label="窗口置顶", command=self.toggle_topmost)
        self.topmost_menu_index = menu.index("end")
        menu.add_separator()
        menu.add_command(label="退出", command=self.close)
        menu.configure(postcommand=self.refresh_menu)
        self.menu = menu

    def bind_events(self) -> None:
        self.bind("<Control-o>", lambda _event: self.open_txt())
        self.bind("<Control-u>", lambda _event: self.open_web_article())
        self.bind("<Control-w>", lambda _event: self.open_weather())
        self.bind("<Control-l>", lambda _event: self.show_reading_list())
        self.bind("<Control-h>", lambda _event: self.show_reading_history())
        self.bind("<Control-t>", lambda _event: self.show_reading_stats())
        self.bind("<Control-comma>", lambda _event: self.show_settings())
        self.bind("<Control-f>", lambda _event: self.search_text())
        self.bind("<Control-b>", lambda _event: self.add_bookmark())
        self.bind("<Control-r>", lambda _event: self.toggle_speech())
        self.bind("<Control-R>", lambda _event: self.stop_speech())
        self.bind("<Control-Shift-R>", lambda _event: self.stop_speech())
        self.bind("<Control-Alt-h>", lambda _event: self.toggle_hidden())
        self.bind("<Left>", lambda _event: self.previous_item())
        self.bind("<Right>", lambda _event: self.next_item())
        self.bind("<space>", lambda _event: self.next_item())
        self.bind("<MouseWheel>", self.on_mouse_wheel)
        self.bind("<Escape>", lambda _event: self.close())
        self.bind("<Button-3>", self.show_menu)
        self.bind("<Configure>", self.on_resize)
        self.bind("<Control-ButtonPress-1>", self.start_move)
        self.bind("<Control-B1-Motion>", self.move_window)

    def load_settings(self) -> Settings:
        try:
            stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            allowed = {key: value for key, value in stored.items() if key in Settings.__annotations__}
            return Settings(**allowed)
        except (OSError, ValueError, TypeError):
            return Settings()

    def restore_window_geometry(self) -> None:
        """恢复上次窗口大小与位置，并避免窗口完全落在屏幕之外。"""
        geometry = self.settings.geometry
        match = re.fullmatch(r"(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?", geometry)
        if not match:
            self.window_width = 900
            self.geometry("900x92")
            return
        width = max(MIN_WINDOW_WIDTH, int(match.group(1)))
        height = max(MIN_WINDOW_HEIGHT, int(match.group(2)))
        self.window_width = width
        if match.group(3) is None:
            self.geometry(f"{width}x{height}")
            return
        x, y = int(match.group(3)), int(match.group(4))
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        x = min(max(-width + 40, x), screen_width - 40)
        y = min(max(0, y), screen_height - 40)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def save_settings(self) -> None:
        self.settings.geometry = self.geometry()
        self.settings.last_file = str(self.source_path) if self.source_path else ""
        self.settings.last_position = self.position if self.source_path else 0
        if self.source_path:
            self.settings.file_progress[str(self.source_path)] = self.position
        if self.online_source:
            self.settings.last_online_source = self.online_source
            self.settings.online_progress[self.online_source] = self.position
        try:
            temporary = SETTINGS_FILE.with_suffix(".tmp")
            temporary.write_text(json.dumps(asdict(self.settings), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, SETTINGS_FILE)
        except OSError:
            pass

    def queue_save(self) -> None:
        if self.save_job:
            self.after_cancel(self.save_job)
        self.save_job = self.after(SAVE_DELAY_MS, self.flush_save)

    def flush_save(self) -> None:
        self.save_job = None
        self.save_settings()

    def restore_last_reading(self) -> None:
        """启动时恢复上次成功打开的 TXT 文件及其字符位置。"""
        if not self.settings.last_file:
            self.restore_online_cache()
            return
        path = Path(self.settings.last_file)
        if not path.is_file():
            self.restore_online_cache()
            return
        try:
            document = read_local_document(path)
        except ValueError:
            self.restore_online_cache()
            return
        content = document.text
        if content:
            self.content = content
            saved = self.settings.file_progress.get(str(path), self.settings.last_position)
            self.position = min(max(0, saved), len(content) - 1)
            self.source_path = path
            self.online_source = ""
            self.online_title = ""

    def restore_online_cache(self) -> None:
        source = self.settings.last_online_source
        if not source:
            return
        try:
            cache = json.loads(ONLINE_CACHE_FILE.read_text(encoding="utf-8"))
            item = cache[source]
            self.content = item["text"]
            self.online_title = item["title"]
            self.online_source = source
            self.position = min(self.settings.online_progress.get(source, 0), len(self.content) - 1)
        except (OSError, ValueError, KeyError, TypeError):
            return

    def apply_style(self) -> None:
        self.reader_font.configure(family=self.settings.font_family, size=self.settings.font_size)
        self.text.configure(padx=self.settings.text_padding)
        if self.quick_hidden:
            self.attributes("-alpha", 0.02)
        elif self.showing_url:
            self.attributes("-alpha", self.settings.inactive_opacity)
        else:
            self.attributes("-alpha", self.settings.opacity)
        for widget in (self, self.container, self.text, self.resize_grip, self.drag_handle):
            widget.configure(bg=self.settings.background)
        self.text.configure(
            fg=self.blend_colors(
                self.settings.background, self.settings.foreground, self.settings.font_opacity
            )
        )
        self.resize_grip.configure(fg=self.mix_color(self.settings.foreground, 0.38))
        self.drag_handle.configure(fg=self.settings.background)
        # 背景自动变化时保留当前鼠标状态；否则会在鼠标仍位于框外时
        # 强制恢复阅读文字，而轮询器因 inside 状态未变化不会再次触发隐藏。
        self.after_idle(self.show_url if self.showing_url else self.show_item)

    @staticmethod
    def mix_color(value: str, ratio: float) -> str:
        """将颜色向背景深色偏移，用于次级提示文字。"""
        try:
            rgb = tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))
            return "#" + "".join(f"{int(component * ratio):02x}" for component in rgb)
        except ValueError:
            return "#d1d5db"

    @staticmethod
    def blend_colors(background: str, foreground: str, opacity: float) -> str:
        """将文字颜色按其独立透明度混合到填充色中。"""
        try:
            opacity = max(0.1, min(1.0, opacity))
            bg = tuple(int(background[index:index + 2], 16) for index in (1, 3, 5))
            fg = tuple(int(foreground[index:index + 2], 16) for index in (1, 3, 5))
            return "#" + "".join(
                f"{round(base + (text - base) * opacity):02x}"
                for base, text in zip(bg, fg)
            )
        except ValueError:
            return foreground

    def modern_dialog(self, title: str, subtitle: str, geometry: str,
                      modal: bool = False) -> tuple[ctk.CTkToplevel, ctk.CTkFrame]:
        """创建现代化二级窗口；主阅读框仍保持原生 Tkinter 的隐蔽式外观。"""
        dialog = ctk.CTkToplevel(self, fg_color=UI_DIALOG_BG)
        dialog.title(title)
        dialog.geometry(geometry)
        dialog.minsize(440, 280)
        dialog.transient(self)
        if modal:
            dialog.grab_set()
        header = ctk.CTkFrame(dialog, fg_color="transparent")
        header.pack(fill="x", padx=28, pady=(24, 14))
        ctk.CTkLabel(header, text=title, text_color=UI_TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 20, "bold")).pack(fill="x")
        ctk.CTkLabel(header, text=subtitle, text_color=UI_MUTED, anchor="w",
                     font=("Microsoft YaHei UI", 12)).pack(fill="x", pady=(5, 0))
        body = ctk.CTkFrame(dialog, fg_color=UI_SURFACE, corner_radius=16)
        body.pack(fill="both", expand=True, padx=28, pady=(0, 26))
        return dialog, body

    @staticmethod
    def modern_button(parent: tk.Misc, text: str, command: object, primary: bool = False,
                      danger: bool = False) -> ctk.CTkButton:
        background = UI_DANGER if danger else (UI_ACCENT_DARK if primary else UI_CARD)
        foreground = UI_ON_ACCENT if primary or danger else UI_TEXT
        hover = "#b91c1c" if danger else ("#075985" if primary else UI_CARD_HOVER)
        return ctk.CTkButton(parent, text=text, command=command, fg_color=background,
                             hover_color=hover, text_color=foreground, corner_radius=9,
                             border_width=0 if primary or danger else 1,
                             border_color=UI_BORDER, width=UI_BUTTON_WIDTH,
                             height=UI_BUTTON_HEIGHT, cursor="hand2",
                             font=UI_BUTTON_FONT)

    def modern_listbox(self, parent: tk.Misc) -> tk.Listbox:
        return tk.Listbox(parent, bg=UI_SURFACE_MUTED, fg=UI_TEXT, selectbackground=UI_ACCENT_DARK,
                          selectforeground=UI_ON_ACCENT, relief="flat", bd=0, highlightthickness=0,
                          activestyle="none", font=(self.settings.font_family, 12),
                          selectborderwidth=0)

    @staticmethod
    def screen_pixel(x: int, y: int) -> str:
        """使用 Windows GDI 读取指定屏幕坐标的真实像素颜色。"""
        desktop = ctypes.windll.user32.GetDC(0)
        try:
            color = ctypes.windll.gdi32.GetPixel(desktop, x, y)
            red, green, blue = color & 0xff, (color >> 8) & 0xff, (color >> 16) & 0xff
            return f"#{red:02x}{green:02x}{blue:02x}"
        finally:
            ctypes.windll.user32.ReleaseDC(0, desktop)

    @staticmethod
    def contrasting_text(background: str) -> str:
        red, green, blue = (int(background[index:index + 2], 16) for index in (1, 3, 5))
        return "#111111" if (red * 299 + green * 587 + blue * 114) / 1000 > 145 else "#f5f5f5"

    def sample_under_window(self, callback: object) -> None:
        """读取窗口中心位置正下方的像素颜色。"""
        x = self.winfo_rootx() + self.winfo_width() // 2
        y = min(self.winfo_screenheight() - 1, self.winfo_rooty() + self.winfo_height() + 1)
        callback(self.screen_pixel(x, y))  # type: ignore[operator]

    def sample_adjacent_background(self) -> str:
        """读取窗口中心位置正下方的颜色，不隐藏窗口以避免闪烁。"""
        left, top = self.winfo_rootx(), self.winfo_rooty()
        width, height = self.winfo_width(), self.winfo_height()
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        y = min(screen_height - 1, top + height + 1)
        if y <= top + height - 1:
            # 窗口贴住屏幕底部时，无法取得正下方像素，才回退到正上方。
            y = max(0, top - 2)
        x = min(screen_width - 1, max(0, left + width // 2))
        return self.screen_pixel(x, y)

    def schedule_background_sampling(self) -> None:
        """低频匹配窗口下层颜色，避免持续取样带来闪烁或无谓唤醒。"""
        if self.background_sample_job:
            self.after_cancel(self.background_sample_job)
            self.background_sample_job = None
        if self.settings.auto_match_background:
            self.background_sample_job = self.after(
                BACKGROUND_SAMPLE_INTERVAL_MS, self.update_background_from_underlying
            )

    def update_background_from_underlying(self) -> None:
        self.background_sample_job = None
        # 自动模式读取窗口中心正下方像素，避免为取样而隐藏窗口造成闪烁。
        if self.grab_current() is None and self.winfo_viewable():
            color = self.sample_adjacent_background()
            if color != self.settings.background:
                self.settings.background = color
                self.settings.foreground = self.contrasting_text(color)
                self.apply_style()
                self.queue_save()
        self.schedule_background_sampling()

    def pick_screen_color(self, dialog: tk.Toplevel, callback: object) -> None:
        """隐藏应用并显示透明取色层，用户点击任意位置完成取色。"""
        dialog.withdraw()
        self.withdraw()
        overlay = tk.Toplevel()
        overlay.overrideredirect(True)
        overlay.attributes("-topmost", True)
        overlay.attributes("-alpha", 0.01)
        overlay.geometry(f"{overlay.winfo_screenwidth()}x{overlay.winfo_screenheight()}+0+0")
        overlay.configure(cursor="crosshair", bg="black")

        def select(event: tk.Event) -> None:
            x, y = event.x_root, event.y_root
            overlay.destroy()
            color = self.screen_pixel(x, y)
            self.deiconify()
            dialog.deiconify()
            dialog.lift()
            callback(color)  # type: ignore[operator]

        def cancel(_event: tk.Event) -> None:
            overlay.destroy()
            self.deiconify()
            dialog.deiconify()

        overlay.bind("<Button-1>", select)
        overlay.bind("<Escape>", cancel)
        overlay.focus_force()

    def open_txt(self) -> None:
        filename = filedialog.askopenfilename(
            title="选择阅读文档",
            filetypes=[
                ("支持的文档", "*.txt *.log *.md *.markdown *.html *.htm *.epub"),
                ("文本文件", "*.txt *.log"), ("Markdown", "*.md *.markdown"),
                ("HTML", "*.html *.htm"), ("EPUB 电子书", "*.epub"), ("所有文件", "*.*"),
            ]
        )
        if not filename:
            return
        path = Path(filename)
        try:
            document = read_local_document(path)
        except ValueError as error:
            messagebox.showerror(APP_NAME, str(error))
            return
        content = document.text
        if not content:
            messagebox.showinfo(APP_NAME, "该文件中没有可显示的文字。")
            return
        self.stop_speech()
        self.content, self.source_path = content, path
        self.online_source = ""
        self.online_title = ""
        self.position = min(self.settings.file_progress.get(str(path), 0), len(content) - 1)
        self.history.clear()
        self.show_item()
        self.record_document(document.kind, str(path), document.title)
        self.queue_save()
        self.schedule_idle_exit()

    def open_web_article(self) -> None:
        url = simpledialog.askstring("打开网页正文", "网页地址：", parent=self)
        if url:
            self.load_online(lambda: fetch_article(url), "正在提取网页正文…")

    def open_weather(self) -> None:
        city = simpledialog.askstring("查看天气", "城市名称：", initialvalue=self.settings.weather_city, parent=self)
        if city:
            self.settings.weather_city = city.strip()
            self.queue_save()
            self.load_online(lambda: fetch_weather(city), "正在查询天气…")

    def load_online(self, loader: object, loading_text: str) -> None:
        """在后台加载网络内容，并仅通过 Tk 主线程更新界面。"""
        self.text.configure(text=loading_text, fg=self.settings.foreground)

        def worker() -> None:
            try:
                document = loader()  # type: ignore[operator]
            except Exception as error:
                self.after(0, lambda: self.online_error(str(error)))
            else:
                self.after(0, lambda: self.show_online_document(document))

        threading.Thread(target=worker, daemon=True).start()

    def online_error(self, detail: str) -> None:
        self.show_item()
        messagebox.showerror("在线内容", f"载入失败：{detail}", parent=self)

    def show_online_document(self, document: OnlineDocument) -> None:
        self.stop_speech()
        self.content = re.sub(r"\s+", " ", document.text).strip()
        self.online_source = document.source
        self.online_title = document.title
        self.position = min(self.settings.online_progress.get(document.source, 0), len(self.content) - 1)
        self.history.clear()
        self.source_path = None
        self.cache_online_document(document)
        kind = "weather" if "api.open-meteo.com" in document.source else "web"
        self.record_document(kind, document.source, document.title)
        self.queue_save()
        self.show_item()

    def record_document(self, kind: str, source: str, title: str) -> None:
        """更新阅读列表，并将本次打开操作追加到历史记录。"""
        now = datetime.now().isoformat(timespec="seconds")
        existing = next((item for item in self.settings.reading_list if item.get("source") == source), None)
        if existing:
            existing.update({"kind": kind, "title": title, "last_opened": now})
        else:
            self.settings.reading_list.insert(0, {
                "kind": kind, "source": source, "title": title, "last_opened": now,
            })
        self.settings.reading_history.insert(0, {
            "kind": kind, "source": source, "title": title, "opened_at": now,
        })
        del self.settings.reading_history[200:]

    def document_progress(self, item: dict[str, object]) -> int:
        source = str(item.get("source", ""))
        local_kinds = {"txt", "markdown", "html", "epub"}
        position = (self.settings.file_progress.get(source, 0) if item.get("kind") in local_kinds
                    else self.settings.online_progress.get(source, 0))
        length = 0
        if item.get("kind") in local_kinds:
            path = Path(source)
            try:
                length = len(read_local_document(path).text) if path.is_file() else 0
            except ValueError:
                length = 0
        else:
            try:
                cache = json.loads(ONLINE_CACHE_FILE.read_text(encoding="utf-8"))
                length = len(cache[source]["text"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return min(100, round(position * 100 / length)) if length else 0

    @staticmethod
    def cache_online_document(document: OnlineDocument) -> None:
        try:
            cache = json.loads(ONLINE_CACHE_FILE.read_text(encoding="utf-8")) if ONLINE_CACHE_FILE.exists() else {}
            cache[document.source] = {"title": document.title, "text": document.text}
            temporary = ONLINE_CACHE_FILE.with_suffix(".tmp")
            temporary.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, ONLINE_CACHE_FILE)
        except (OSError, ValueError, TypeError):
            pass

    @staticmethod
    def read_text(path: Path) -> str | None:
        return read_encoded_text(path)

    def show_item(self) -> None:
        """按当前显示框的像素宽度，截取恰好能容纳的一行文字。"""
        if not self.content:
            return
        self.update_idletasks()
        available = max(60, self.text.winfo_width() - self.settings.text_padding * 2 + 8)
        end = self.fit_end(self.position, available)
        if end == self.position:
            end += 1
        self.current_screen_end = min(end, len(self.content))
        screen_key = (self.current_source_id(), self.position)
        if screen_key != self.stats_screen_key:
            self.stats_screen_key = screen_key
            self.stats_screen_counted = False
        self.text.unbind("<Button-1>")
        self.text.configure(
            text=self.content[self.position:end],
            fg=self.blend_colors(
                self.settings.background, self.settings.foreground, self.settings.font_opacity
            ),
            cursor="arrow",
        )
        if self.settings.auto_height:
            height = max(MIN_WINDOW_HEIGHT, self.reader_font.metrics("linespace"))
            if self.winfo_height() != height:
                self.geometry(f"{self.window_width}x{height}")

    def next_item(self) -> None:
        if self.advance(manual=True):
            self.refresh_speech()

    def advance(self, manual: bool) -> bool:
        old_position = self.position
        next_position = self.current_end()
        if next_position >= len(self.content):
            if manual:
                self.schedule_idle_exit()
            return False
        self.position = next_position
        self.history.append(old_position)
        self.show_item()
        self.queue_save()
        if manual:
            self.schedule_idle_exit()
        return True

    def previous_item(self) -> None:
        if self.history:
            self.position = self.history.pop()
            self.show_item()
            self.queue_save()
            self.schedule_idle_exit()
            self.refresh_speech()
            return
        if self.position == 0:
            self.schedule_idle_exit()
            return
        available = max(60, self.text.winfo_width() - self.settings.text_padding * 2 + 8)
        start = self.position - 1
        while start > 0 and self.reader_font.measure(self.content[start:self.position]) <= available:
            start -= 1
        self.position = start + 1
        self.show_item()
        self.queue_save()
        self.schedule_idle_exit()
        self.refresh_speech()

    def current_end(self) -> int:
        available = max(60, self.text.winfo_width() - self.settings.text_padding * 2 + 8)
        return self.fit_end(self.position, available)

    def fit_end(self, start: int, available: int) -> int:
        end = start
        while end < len(self.content) and self.reader_font.measure(self.content[start:end + 1]) <= available:
            end += 1
        end = max(start + 1, end)
        if self.settings.smart_breaks and end < len(self.content):
            segment = self.content[start:end]
            candidates = [match.end() for match in re.finditer(r"[。！？；，、.!?;,]\s*|\s+", segment)]
            if candidates and candidates[-1] >= max(1, int(len(segment) * 0.65)):
                end = start + candidates[-1]
        return end

    # ---------- 语音朗读 ----------
    def speech_engine(self) -> SpeechEngine | OnlineSpeechEngine:
        if self.speaker is None:
            self.speaker = self.create_speech_engine()
        return self.speaker

    def create_speech_engine(self) -> SpeechEngine | OnlineSpeechEngine | LocalSpeechEngine:
        if self.settings.speech_engine == SPEECH_ENGINE_LOCAL:
            return LocalSpeechEngine(self.settings.speech_variant)
        if self.settings.speech_engine == SPEECH_ENGINE_ONLINE:
            return OnlineSpeechEngine()
        return SpeechEngine()

    def set_speech_engine(self, name: str) -> None:
        """切换朗读引擎，并释放旧引擎的线程与临时文件。"""
        if name == self.settings.speech_engine:
            return
        self.reset_speech_engine()
        self.settings.speech_engine = name

    def reset_speech_engine(self) -> None:
        """丢弃当前引擎实例，下次朗读时按设置重建（例如模型刚下载完成）。"""
        self.stop_speech()
        if self.speaker is not None:
            self.speaker.shutdown()
            self.speaker = None

    def apply_speech_settings(self) -> None:
        """把设置中的引擎参数同步到朗读引擎。"""
        self.speech_engine().configure(
            self.settings.speech_voice, self.settings.speech_rate, self.settings.speech_volume,
            self.settings.speech_pitch, self.settings.speech_proxy,
        )

    def screen_speech_text(self) -> str:
        end = self.current_screen_end if self.current_screen_end > self.position else self.current_end()
        return prepare_speech_text(self.content[self.position:end])

    def next_screen_text(self) -> str:
        """按当前排版算出下一屏可见文字，供朗读预合成用。"""
        if not self.content or self.current_screen_end <= self.position:
            return ""
        start = self.current_screen_end
        if start >= len(self.content):
            return ""
        available = max(60, self.text.winfo_width() - self.settings.text_padding * 2 + 8)
        return self.content[start:self.fit_end(start, available)]

    def speak_screen(self) -> None:
        """朗读当前屏幕文字，读完由 watch_speech 决定是否自动翻页。"""
        if not self.speech_active:
            return
        text = self.screen_speech_text()
        if not text:
            # 当前屏只有符号等不可读内容时，连续模式下直接跳屏。
            if self.speech_continuous and self.advance(manual=False):
                self.cancel_speech_gap()
                self.speech_gap_job = self.after(SPEECH_WATCH_INTERVAL_MS, self.speak_screen)
            else:
                self.stop_speech()
            return
        try:
            self.speech_engine().speak(text)
        except SpeechError as error:
            self.handle_speech_error(str(error))
            return
        if self.speech_continuous:
            # 朗读本屏期间预合成下一屏首块，翻页后即可直接出声。
            upcoming = self.next_screen_text()
            if upcoming:
                preload = getattr(self.speaker, "preload", None)
                if callable(preload):
                    preload(upcoming)

    def schedule_speech_watch(self) -> None:
        """轮询朗读完成计数：工作线程不直接触碰 Tk，避免跨线程调用失败。"""
        if self.speech_watch_job:
            self.after_cancel(self.speech_watch_job)
        self.speech_watch_job = self.after(SPEECH_WATCH_INTERVAL_MS, self.watch_speech)

    def watch_speech(self) -> None:
        self.speech_watch_job = None
        speaker = self.speaker
        if speaker is not None and self.speech_active:
            error = speaker.error
            if error and error != self.speech_error_reported:
                self.speech_error_reported = error
                self.handle_speech_error(error)
            else:
                finished = speaker.poll_finished()
                if finished != self.speech_seen:
                    self.speech_seen = finished
                    self.after_speech_page()
        self.schedule_speech_watch()

    def handle_speech_error(self, message: str) -> None:
        """朗读引擎不可用时提示一次，并尽量给出可直接执行的下一步。"""
        engine_name = self.settings.speech_engine
        self.stop_speech()
        if engine_name == SPEECH_ENGINE_LOCAL and not models_ready():
            # 缺模型时直接把设置面板打开，让用户点“下载语音模型”。
            messagebox.showwarning("语音朗读", message, parent=self)
            self.show_settings()
            return
        if engine_name != SPEECH_ENGINE_ONLINE or not self.content:
            messagebox.showerror("语音朗读", message, parent=self)
            return
        self.set_speech_engine(SPEECH_ENGINE_SYSTEM)
        self.settings.speech_voice = ""
        self.queue_save()
        messagebox.showwarning(
            "语音朗读",
            f"{message}\n\n已切回系统语音（{SPEECH_ENGINE_SYSTEM}），可在显示设置里改回在线语音。",
            parent=self,
        )
        self.start_speech()

    def after_speech_page(self) -> None:
        if not self.speech_active or self.speech_paused:
            return
        self.schedule_idle_exit()
        if not self.speech_continuous or not self.advance(manual=False):
            self.stop_speech()
            return
        gap = max(0, self.settings.speech_page_gap_ms)
        if gap:
            self.cancel_speech_gap()
            self.speech_gap_job = self.after(gap, self.speak_screen)
        else:
            self.speak_screen()

    def start_speech(self, continuous: bool | None = None) -> None:
        if not self.content:
            return
        if continuous is None:
            continuous = self.settings.speech_auto_page
        try:
            self.apply_speech_settings()
        except SpeechError as error:
            messagebox.showerror("语音朗读", str(error), parent=self)
            return
        self.cancel_speech_gap()
        self.speech_seen = self.speech_engine().poll_finished()
        self.speech_error_reported = None
        self.speech_active = True
        self.speech_paused = False
        self.speech_continuous = continuous
        self.speak_screen()

    def toggle_speech(self) -> None:
        """Ctrl+R：未朗读时开始，朗读中暂停，暂停中继续。"""
        if not self.speech_active:
            self.start_speech()
            return
        if self.speech_paused:
            self.speech_paused = False
            self.speech_engine().resume()
            if not self.speech_engine().busy:
                self.speak_screen()
            return
        self.speech_paused = True
        self.cancel_speech_gap()
        self.speech_engine().pause()

    def stop_speech(self) -> None:
        self.cancel_speech_gap()
        self.speech_active = False
        self.speech_paused = False
        self.speech_continuous = self.settings.speech_auto_page
        if self.speaker is not None:
            self.speaker.stop()

    def cancel_speech_gap(self) -> None:
        if self.speech_gap_job:
            self.after_cancel(self.speech_gap_job)
            self.speech_gap_job = None

    def refresh_speech(self) -> None:
        """手动翻屏或跳转后，让朗读跟随当前屏幕内容。"""
        if not self.speech_active:
            return
        self.cancel_speech_gap()
        self.speech_paused = False
        self.speak_screen()

    def toggle_continuous_speech(self) -> None:
        self.speech_continuous = not self.speech_continuous
        self.settings.speech_auto_page = self.speech_continuous
        self.queue_save()
        if self.speech_continuous and not self.speech_active:
            self.start_speech(continuous=True)
        elif self.speech_active:
            self.refresh_speech()

    def preview_speech(self, dialog: tk.Misc | None = None) -> None:
        """试听当前音色与语速，不进入连续朗读状态。"""
        if self.speech_active:
            self.stop_speech()
        try:
            self.apply_speech_settings()
            engine = self.speech_engine()
            engine.stop()
            engine.speak("这是一段试听文字，用来确认音色、语速与音调是否合适。")
        except SpeechError as error:
            messagebox.showerror("语音朗读", str(error), parent=dialog or self)

    # ---------- 离线语音模型 ----------
    def speech_models_state(self) -> str:
        if self.model_download:
            state = self.model_download
            if not state["finished"]:
                total = state["total"] or 0
                percent = round(state["done"] * 100 / total) if total else 0
                return f"正在下载 {state['file']}：{percent}%"
            if state["error"]:
                return f"下载失败：{state['error']}"
        variant = installed_variant(self.settings.speech_variant)
        if variant is None:
            return f"尚未下载离线模型（将保存到 {MODEL_DIR}）"
        return f"已安装离线模型：{variant}"

    def start_model_download(self, variant: str) -> None:
        """后台下载离线语音模型，进度写入 self.model_download 供界面轮询。"""
        if self.model_download and not self.model_download["finished"]:
            return
        state: dict[str, object] = {"file": "", "done": 0, "total": 0, "error": "", "finished": False}
        self.model_download = state

        def progress(name: str, done: int, total: int) -> None:
            state["file"], state["done"], state["total"] = name, done, total

        def worker() -> None:
            try:
                download_models(variant, progress)
            except SpeechError as error:
                state["error"] = str(error)
            finally:
                state["finished"] = True

        threading.Thread(target=worker, daemon=True, name="onereader-model-download").start()

    def queue_url_display(self, _event: tk.Event | None = None) -> None:
        if self.pointer_check_job:
            self.after_cancel(self.pointer_check_job)
        self.pointer_check_job = self.after(100, self.check_pointer_outside)

    def check_pointer_outside(self) -> None:
        self.pointer_check_job = None
        x, y = self.winfo_pointerxy()
        outside = not (self.winfo_rootx() <= x < self.winfo_rootx() + self.winfo_width()
                       and self.winfo_rooty() <= y < self.winfo_rooty() + self.winfo_height())
        if outside:
            self.show_url()

    def schedule_pointer_watch(self) -> None:
        """轮询鼠标是否位于显示框内，避免子控件吞掉 Enter/Leave 事件。"""
        if self.pointer_watch_job:
            self.after_cancel(self.pointer_watch_job)
        self.pointer_watch_job = self.after(100, self.watch_pointer_location)

    def watch_pointer_location(self) -> None:
        self.pointer_watch_job = None
        if self.quick_hidden or self.state() != "normal":
            self.pointer_was_inside = False
        else:
            x, y = self.winfo_pointerxy()
            inside = (self.winfo_rootx() <= x < self.winfo_rootx() + self.winfo_width()
                      and self.winfo_rooty() <= y < self.winfo_rooty() + self.winfo_height())
            if inside and self.pointer_was_inside is not True:
                self.restore_reader()
            elif not inside and self.pointer_was_inside is not False:
                self.show_url()
            self.pointer_was_inside = inside
        self.schedule_pointer_watch()

    def current_source_id(self) -> str:
        if self.source_path:
            return str(self.source_path)
        return self.online_source or "default"

    def pointer_is_reading(self) -> bool:
        if self.showing_url or self.quick_hidden or self.state() != "normal":
            return False
        x, y = self.winfo_pointerxy()
        return (self.winfo_rootx() <= x < self.winfo_rootx() + self.winfo_width()
                and self.winfo_rooty() <= y < self.winfo_rooty() + self.winfo_height())

    def schedule_stats_tick(self) -> None:
        self.stats_last_tick = time.monotonic()
        self.stats_job = self.after(1000, self.stats_tick)

    def stats_tick(self) -> None:
        now = time.monotonic()
        elapsed = min(2.0, max(0.0, now - self.stats_last_tick))
        self.stats_last_tick = now
        if self.pointer_is_reading():
            today = date.today().isoformat()
            stats = self.settings.reading_stats.setdefault(today, {"seconds": 0.0, "characters": 0})
            stats["seconds"] = float(stats.get("seconds", 0.0)) + elapsed
            if not self.stats_screen_counted and self.current_screen_end > self.position:
                visible = self.content[self.position:self.current_screen_end]
                stats["characters"] = int(stats.get("characters", 0)) + len(re.sub(r"\s+", "", visible))
                self.stats_screen_counted = True
            self.queue_save()
        self.stats_job = self.after(1000, self.stats_tick)

    def restore_reader(self, _event: tk.Event | None = None) -> None:
        if self.pointer_leave_job:
            self.after_cancel(self.pointer_leave_job)
            self.pointer_leave_job = None
        if self.showing_url:
            self.showing_url = False
            self.attributes("-alpha", self.settings.opacity)
            self.text.unbind("<Button-1>")
            self.show_item()

    def show_url(self) -> None:
        self.pointer_leave_job = None
        disguise = self.settings.disguise_text.strip() or self.settings.url.strip()
        self.showing_url = True
        self.attributes("-alpha", self.settings.inactive_opacity)
        if not disguise:
            self.text.unbind("<Button-1>")
            self.text.configure(text="", cursor="arrow")
            return
        self.text.configure(
            text=disguise,
            fg=self.blend_colors(self.settings.background, "#60a5fa", self.settings.font_opacity),
            cursor="hand2" if not self.settings.disguise_text.strip() else "arrow",
        )
        if not self.settings.disguise_text.strip():
            self.text.bind("<Button-1>", self.open_url)
        else:
            self.text.unbind("<Button-1>")

    def open_url(self, _event: tk.Event | None = None) -> None:
        url = self.settings.url.strip()
        if not url:
            return
        webbrowser.open(url if "://" in url else f"https://{url}")

    def search_text(self) -> None:
        keyword = simpledialog.askstring("搜索", "查找文字：", parent=self)
        if not keyword:
            return
        found = self.content.find(keyword, self.position + 1)
        if found < 0:
            found = self.content.find(keyword)
        if found < 0:
            messagebox.showinfo("搜索", "未找到匹配文字。", parent=self)
            return
        self.history.append(self.position)
        self.position = found
        self.show_item()
        self.queue_save()
        self.schedule_idle_exit()
        self.refresh_speech()

    def add_bookmark(self) -> None:
        if not self.source_path:
            return
        key = str(self.source_path)
        positions = self.settings.bookmarks.setdefault(key, [])
        if self.position not in positions:
            positions.append(self.position)
            positions.sort()
            self.queue_save()

    def show_bookmarks(self) -> None:
        if not self.source_path:
            return
        positions = self.settings.bookmarks.get(str(self.source_path), [])
        if not positions:
            messagebox.showinfo("书签", "当前文件没有书签。", parent=self)
            return
        dialog, body = self.modern_dialog("书签", "双击书签可快速回到保存的位置", "560x440")
        listbox = self.modern_listbox(body)
        listbox.pack(fill="both", expand=True, padx=16, pady=(16, 0))
        for position in positions:
            excerpt = self.content[position:position + 35]
            listbox.insert("end", f"{position}: {excerpt}")

        def jump(_event: tk.Event | None = None) -> None:
            selection = listbox.curselection()
            if selection:
                self.history.append(self.position)
                self.position = positions[selection[0]]
                self.show_item()
                self.queue_save()
                dialog.destroy()

        listbox.bind("<Double-Button-1>", jump)
        actions = ctk.CTkFrame(body, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=16)
        self.modern_button(actions, "跳转到书签", jump, primary=True).pack(side="right")

    def show_reading_list(self) -> None:
        dialog, body = self.modern_dialog("阅读列表", "继续阅读收藏的本地文档、网页和天气内容", "720x460")
        listbox = self.modern_listbox(body)
        listbox.pack(fill="both", expand=True, padx=16, pady=(16, 0))

        def refresh() -> None:
            listbox.delete(0, "end")
            for item in self.settings.reading_list:
                progress = self.document_progress(item)
                kind = {
                    "txt": "TXT", "markdown": "MD", "html": "HTML", "epub": "EPUB",
                    "web": "网页", "weather": "天气",
                }.get(str(item.get("kind")), "内容")
                listbox.insert("end", f"[{kind}] {item.get('title', '')}  ·  {progress}%")

        def open_selected(_event: tk.Event | None = None) -> None:
            selection = listbox.curselection()
            if not selection:
                return
            item = self.settings.reading_list[selection[0]]
            dialog.destroy()
            self.open_library_item(item)

        def remove_selected() -> None:
            selection = listbox.curselection()
            if selection:
                self.settings.reading_list.pop(selection[0])
                self.queue_save()
                refresh()

        controls = ctk.CTkFrame(body, fg_color="transparent")
        controls.pack(fill="x", padx=16, pady=16)
        self.modern_button(controls, "继续阅读", open_selected, primary=True).pack(side="right")
        self.modern_button(controls, "从列表移除", remove_selected, danger=True).pack(side="right", padx=8)
        listbox.bind("<Double-Button-1>", open_selected)
        refresh()

    def show_reading_history(self) -> None:
        dialog, body = self.modern_dialog("阅读历史", "最近 200 次打开记录与实时阅读进度", "760x480")
        listbox = self.modern_listbox(body)
        listbox.pack(fill="both", expand=True, padx=16, pady=(16, 0))

        def refresh() -> None:
            listbox.delete(0, "end")
            for item in self.settings.reading_history:
                progress = self.document_progress(item)
                listbox.insert("end", f"{item.get('opened_at', '')}  ·  {item.get('title', '')}  ·  {progress}%")

        def open_selected(_event: tk.Event | None = None) -> None:
            selection = listbox.curselection()
            if selection:
                item = self.settings.reading_history[selection[0]].copy()
                dialog.destroy()
                self.open_library_item(item)

        def clear_history() -> None:
            self.settings.reading_history.clear()
            self.queue_save()
            refresh()

        controls = ctk.CTkFrame(body, fg_color="transparent")
        controls.pack(fill="x", padx=16, pady=16)
        self.modern_button(controls, "重新打开", open_selected, primary=True).pack(side="right")
        self.modern_button(controls, "清空历史", clear_history, danger=True).pack(side="right", padx=8)
        listbox.bind("<Double-Button-1>", open_selected)
        refresh()

    @staticmethod
    def format_duration(seconds: float) -> str:
        total = max(0, round(seconds))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours}小时 {minutes}分 {secs}秒" if hours else f"{minutes}分 {secs}秒"

    def aggregate_stats(self, start: date | None = None, end: date | None = None) -> tuple[float, int]:
        seconds, characters = 0.0, 0
        for day_text, values in self.settings.reading_stats.items():
            try:
                day = date.fromisoformat(day_text)
            except ValueError:
                continue
            if (start is None or day >= start) and (end is None or day <= end):
                seconds += float(values.get("seconds", 0.0))
                characters += int(values.get("characters", 0))
        return seconds, characters

    def period_stats(self, mode: str) -> list[tuple[str, float, int]]:
        grouped: dict[str, list[float | int]] = {}
        for day_text, values in self.settings.reading_stats.items():
            try:
                day = date.fromisoformat(day_text)
            except ValueError:
                continue
            if mode == "day":
                key = day.isoformat()
            elif mode == "week":
                week_start = day - timedelta(days=day.weekday())
                key = f"{week_start.isoformat()} 起"
            else:
                key = day.strftime("%Y-%m")
            bucket = grouped.setdefault(key, [0.0, 0])
            bucket[0] = float(bucket[0]) + float(values.get("seconds", 0.0))
            bucket[1] = int(bucket[1]) + int(values.get("characters", 0))
        return [(key, float(values[0]), int(values[1])) for key, values in sorted(grouped.items(), reverse=True)]

    def build_stats_chart(self, parent: tk.Misc, mode: str) -> None:
        data = self.period_stats(mode)
        shell = tk.Frame(parent, bg=UI_CARD)
        shell.pack(fill="both", expand=True, padx=12, pady=12)
        canvas = tk.Canvas(shell, bg=UI_CARD, highlightthickness=0)
        scrollbar = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
        content = tk.Frame(canvas, bg=UI_CARD)
        content.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=content, anchor="nw")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window_id, width=event.width))
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        if not data:
            tk.Label(content, text="还没有阅读统计数据", bg=UI_CARD, fg=UI_MUTED,
                     font=("Microsoft YaHei UI", 11)).pack(pady=60)
            return
        max_seconds = max(seconds for _, seconds, _ in data) or 1
        for label, seconds, characters in data:
            row = tk.Frame(content, bg=UI_CARD, pady=9)
            row.pack(fill="x", padx=10)
            top = tk.Frame(row, bg=UI_CARD)
            top.pack(fill="x")
            tk.Label(top, text=label, bg=UI_CARD, fg=UI_TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
            tk.Label(top, text=f"{self.format_duration(seconds)}  ·  {characters:,} 字",
                     bg=UI_CARD, fg=UI_MUTED, anchor="e", font=("Microsoft YaHei UI", 9)).pack(side="right")
            bar = tk.Canvas(row, height=14, bg="#e5e7eb", highlightthickness=0)
            bar.pack(fill="x", pady=(6, 0))
            ratio = seconds / max_seconds
            bar.bind("<Configure>", lambda event, widget=bar, value=ratio: (
                widget.delete("bar"),
                widget.create_rectangle(0, 0, max(3, event.width * value), 14,
                                        fill=UI_ACCENT, outline="", tags="bar")
            ))

    def show_reading_stats(self) -> None:
        today = date.today()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        summaries = [
            ("今天", self.aggregate_stats(today, today)),
            ("本周", self.aggregate_stats(week_start, today)),
            ("本月", self.aggregate_stats(month_start, today)),
            ("历史总计", self.aggregate_stats()),
        ]
        total_seconds, total_characters = self.aggregate_stats()
        dialog, body = self.modern_dialog(
            "阅读统计", f"累计 {self.format_duration(total_seconds)}  ·  已阅读 {total_characters:,} 字",
            "880x640"
        )
        style = ttk.Style(dialog)
        style.configure("Stats.TNotebook", background=UI_BG, borderwidth=0)
        style.configure("Stats.TNotebook.Tab", padding=(22, 10), font=("Microsoft YaHei UI", 10))
        notebook = ttk.Notebook(body, style="Stats.TNotebook")
        notebook.pack(fill="both", expand=True, padx=16, pady=(16, 0))

        overview = tk.Frame(notebook, bg=UI_CARD, padx=16, pady=16)
        notebook.add(overview, text="统计概览")
        overview.grid_columnconfigure(0, weight=1)
        overview.grid_columnconfigure(1, weight=1)
        overview.grid_rowconfigure(0, weight=1)
        overview.grid_rowconfigure(1, weight=1)
        for index, (label, (seconds, characters)) in enumerate(summaries):
            card = tk.Frame(overview, bg="#f8fafc", padx=22, pady=20,
                            highlightthickness=1, highlightbackground=UI_BORDER)
            card.grid(row=index // 2, column=index % 2, sticky="nsew",
                      padx=(0, 8) if index % 2 == 0 else (8, 0),
                      pady=(0, 8) if index < 2 else (8, 0))
            tk.Label(card, text=label, bg="#f8fafc", fg=UI_ACCENT, anchor="w",
                     font=("Microsoft YaHei UI", 11, "bold")).pack(fill="x")
            tk.Label(card, text=self.format_duration(seconds), bg="#f8fafc", fg=UI_TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 18, "bold")).pack(fill="x", pady=(14, 4))
            tk.Label(card, text=f"阅读字数  {characters:,}", bg="#f8fafc", fg=UI_MUTED, anchor="w",
                     font=("Microsoft YaHei UI", 10)).pack(fill="x")

        chart_page = tk.Frame(notebook, bg=UI_CARD)
        notebook.add(chart_page, text="趋势图表")
        toolbar = tk.Frame(chart_page, bg=UI_CARD, padx=14, pady=12)
        toolbar.pack(fill="x")
        tk.Label(toolbar, text="统计周期", bg=UI_CARD, fg=UI_TEXT,
                 font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        mode_var = tk.StringVar(value="每日")
        mode_select = ttk.Combobox(toolbar, textvariable=mode_var, values=("每日", "每周", "每月"),
                                   state="readonly", width=12, font=("Microsoft YaHei UI", 9))
        mode_select.pack(side="left", padx=(12, 0))
        chart_host = tk.Frame(chart_page, bg=UI_CARD)
        chart_host.pack(fill="both", expand=True)

        def refresh_chart(_event: tk.Event | None = None) -> None:
            for child in chart_host.winfo_children():
                child.destroy()
            mode = {"每日": "day", "每周": "week", "每月": "month"}[mode_var.get()]
            self.build_stats_chart(chart_host, mode)

        mode_select.bind("<<ComboboxSelected>>", refresh_chart)
        refresh_chart()
        tk.Label(body, text="概览显示当前周期与历史总计；趋势图可切换每日、每周或每月统计。",
                 fg=UI_MUTED, bg=UI_SURFACE, anchor="w", font=("Microsoft YaHei UI", 9)).pack(
                     fill="x", padx=16, pady=(10, 16))

    def open_library_item(self, item: dict[str, object]) -> None:
        source, kind = str(item.get("source", "")), str(item.get("kind", ""))
        self.stop_speech()
        if kind in {"txt", "markdown", "html", "epub"}:
            path = Path(source)
            try:
                document = read_local_document(path) if path.is_file() else None
            except ValueError:
                document = None
            if not document or not document.text:
                messagebox.showerror("阅读列表", "文件已不存在或无法读取。", parent=self)
                return
            self.content = document.text
            self.source_path, self.online_source, self.online_title = path, "", ""
            self.position = min(self.settings.file_progress.get(source, 0), len(self.content) - 1)
            self.history.clear()
            self.record_document(document.kind, source, document.title)
            self.show_item()
            self.queue_save()
            return
        try:
            cache = json.loads(ONLINE_CACHE_FILE.read_text(encoding="utf-8"))[source]
            document = OnlineDocument(str(cache["title"]), source, str(cache["text"]))
            self.show_online_document(document)
        except (OSError, ValueError, KeyError, TypeError):
            if kind == "web":
                self.load_online(lambda: fetch_article(source), "正在重新提取网页正文…")
            else:
                messagebox.showerror("阅读列表", "该在线内容没有可用缓存。", parent=self)

    def show_menu(self, event: tk.Event) -> None:
        self.menu.tk_popup(event.x_root, event.y_root)

    def on_resize(self, event: tk.Event) -> None:
        if event.widget is self:
            if event.width >= MIN_WINDOW_WIDTH:
                self.window_width = event.width
            self.queue_save()
            if not self.showing_url:
                self.after_idle(self.show_item)

    def start_resize(self, event: tk.Event) -> None:
        self.resize_origin = (event.x_root, event.y_root, self.winfo_width(), self.winfo_height())

    def resize_window(self, event: tk.Event) -> None:
        x, y, width, height = self.resize_origin
        new_width = max(MIN_WINDOW_WIDTH, width + event.x_root - x)
        self.window_width = new_width
        self.geometry(
            f"{new_width}x"
            f"{max(MIN_WINDOW_HEIGHT, height + event.y_root - y)}"
        )
        self.queue_save()

    def on_mouse_wheel(self, event: tk.Event) -> None:
        self.previous_item() if event.delta > 0 else self.next_item()

    def toggle_hidden(self) -> None:
        self.quick_hidden = not self.quick_hidden
        self.attributes("-alpha", 0.02 if self.quick_hidden else self.settings.opacity)

    def start_move(self, event: tk.Event) -> None:
        self.move_origin = (event.x_root, event.y_root, self.winfo_x(), self.winfo_y())

    def move_window(self, event: tk.Event) -> None:
        x, y, window_x, window_y = self.move_origin
        new_x, new_y = window_x + event.x_root - x, window_y + event.y_root - y
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        if abs(new_x) < 15:
            new_x = 0
        if abs(new_y) < 15:
            new_y = 0
        if abs(screen_w - (new_x + self.winfo_width())) < 15:
            new_x = screen_w - self.winfo_width()
        if abs(screen_h - (new_y + self.winfo_height())) < 15:
            new_y = screen_h - self.winfo_height()
        self.geometry(f"+{new_x}+{new_y}")
        self.queue_save()

    def toggle_topmost(self) -> None:
        self.settings.always_on_top = not self.settings.always_on_top
        self.attributes("-topmost", self.settings.always_on_top)
        self.queue_save()

    def refresh_menu(self) -> None:
        """在右键菜单展开前同步当前窗口状态。"""
        self.menu.entryconfigure(
            self.topmost_menu_index,
            label="✓ 窗口置顶" if self.settings.always_on_top else "窗口置顶",
        )
        if not self.speech_active:
            speech_label = "朗读当前屏"
        elif self.speech_paused:
            speech_label = "继续朗读"
        else:
            speech_label = "暂停朗读"
        self.menu.entryconfigure(self.speech_menu_index, label=speech_label)
        self.menu.entryconfigure(
            self.speech_menu_index + 1,
            label="✓ 连续朗读（自动翻页）" if self.speech_continuous else "连续朗读（自动翻页）",
        )
        self.menu.entryconfigure(
            self.speech_menu_index + 2,
            state="normal" if self.speech_active else "disabled",
        )

    def schedule_auto(self) -> None:
        if self.auto_job:
            self.after_cancel(self.auto_job)
            self.auto_job = None
        if self.settings.auto_seconds > 0:
            self.auto_job = self.after(self.settings.auto_seconds * 1000, self.auto_advance)

    def schedule_idle_exit(self) -> None:
        """在没有上下翻页时按设定秒数自动关闭；0 表示禁用。"""
        if self.idle_exit_job:
            self.after_cancel(self.idle_exit_job)
            self.idle_exit_job = None
        if self.settings.idle_exit_seconds > 0:
            self.idle_exit_job = self.after(self.settings.idle_exit_seconds * 1000, self.close)

    def auto_advance(self) -> None:
        self.auto_job = None
        if self.speech_active:
            # 朗读中由语音节奏驱动翻页，避免定时器与朗读互相抢屏。
            self.schedule_auto()
            return
        if self.advance(manual=False):
            self.schedule_auto()

    def show_settings(self) -> None:
        dialog_height = min(1000, max(820, self.winfo_screenheight() - 80))
        dialog, body = self.modern_dialog(
            "显示设置", "调整阅读外观、自动行为、语音朗读与隐蔽模式",
            f"980x{dialog_height}", modal=True
        )
        dialog.minsize(900, 780)
        dialog.resizable(True, True)
        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(fill="x", side="bottom", padx=18, pady=18)
        # 语音朗读等分组较长，表单放进可滚动区域，避免小屏或窄窗被裁掉。
        shell = tk.Frame(body, bg=UI_DIALOG_BG, highlightthickness=0)
        shell.pack(fill="both", expand=True, side="top", padx=18, pady=(18, 0))
        canvas = tk.Canvas(shell, bg=UI_DIALOG_BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
        form = ctk.CTkFrame(canvas, fg_color=UI_SURFACE_MUTED, corner_radius=12)
        form_window = canvas.create_window((10, 10), window=form, anchor="nw")
        form.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",
                    lambda event: canvas.itemconfigure(form_window, width=max(200, event.width - 20)))
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def scroll_form(event: tk.Event) -> None:
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        shell.bind("<Enter>", lambda _event: canvas.bind_all("<MouseWheel>", scroll_form))
        shell.bind("<Leave>", lambda _event: canvas.unbind_all("<MouseWheel>"))

        def release_wheel(event: tk.Event) -> None:
            # 对话框关闭后必须撤销全局滚轮绑定，否则主阅读框的翻页滚轮会被吞掉。
            if event.widget is dialog:
                canvas.unbind_all("<MouseWheel>")

        dialog.bind("<Destroy>", release_wheel)
        form.configure(border_width=1, border_color=UI_BORDER)
        form.grid_columnconfigure(1, weight=1)

        bg_var = tk.StringVar(value=self.settings.background)
        fg_var = tk.StringVar(value=self.settings.foreground)
        theme_var = tk.StringVar(value=self.settings.reading_theme)
        size_var = tk.IntVar(value=self.settings.font_size)
        padding_var = tk.IntVar(value=self.settings.text_padding)
        url_var = tk.StringVar(value=self.settings.url)
        seconds_var = tk.IntVar(value=self.settings.auto_seconds)
        idle_exit_var = tk.IntVar(value=self.settings.idle_exit_seconds)
        font_var = tk.StringVar(value=self.settings.font_family)
        opacity_var = tk.DoubleVar(value=self.settings.opacity)
        font_opacity_var = tk.DoubleVar(value=self.settings.font_opacity)
        inactive_opacity_var = tk.DoubleVar(value=self.settings.inactive_opacity)
        disguise_var = tk.StringVar(value=self.settings.disguise_text)
        smart_var = tk.BooleanVar(value=self.settings.smart_breaks)
        auto_height_var = tk.BooleanVar(value=self.settings.auto_height)
        auto_match_background_var = tk.BooleanVar(value=self.settings.auto_match_background)
        speech_auto_page_var = tk.BooleanVar(value=self.settings.speech_auto_page)
        engine_var = tk.StringVar(value=self.settings.speech_engine)
        system_voices = available_voices()
        speech_rate_var = tk.IntVar(value=self.settings.speech_rate)
        speech_volume_var = tk.IntVar(value=self.settings.speech_volume)
        speech_pitch_var = tk.IntVar(value=self.settings.speech_pitch)
        speech_gap_var = tk.IntVar(value=self.settings.speech_page_gap_ms)
        proxy_var = tk.StringVar(value=self.settings.speech_proxy)
        voice_var = tk.StringVar()

        def voice_options(engine: str) -> list[str]:
            if engine == SPEECH_ENGINE_LOCAL:
                return list(LOCAL_VOICES)
            if engine == SPEECH_ENGINE_ONLINE:
                return list(CHINESE_VOICES)
            return [SPEECH_DEFAULT_VOICE, *system_voices]

        def current_voice() -> str:
            """取面板上要保存的音色，跟随系统默认时存为空串。"""
            return "" if voice_var.get() == SPEECH_DEFAULT_VOICE else voice_var.get()

        saved_options = voice_options(self.settings.speech_engine)
        voice_var.set(self.settings.speech_voice if self.settings.speech_voice in saved_options
                      else saved_options[0])

        def apply_engine() -> None:
            """切换引擎后音色列表随之更换，并回到该引擎的默认音色。"""
            options = voice_options(engine_var.get())
            voice_input.configure(values=options)
            voice_var.set(options[0])

        def preview() -> None:
            """按面板当前设置试听，无需先点保存。"""
            try:
                rate = max(-10, min(10, int(speech_rate_var.get())))
                volume = max(0, min(100, int(speech_volume_var.get())))
                pitch = max(-50, min(50, int(speech_pitch_var.get())))
                gap = max(0, min(5000, int(speech_gap_var.get())))
            except tk.TclError:
                messagebox.showwarning(APP_NAME, "语速、音量、音调与停顿必须是数字。", parent=dialog)
                return
            self.set_speech_engine(engine_var.get())
            self.settings.speech_voice = current_voice()
            self.settings.speech_rate = rate
            self.settings.speech_volume = volume
            self.settings.speech_pitch = pitch
            self.settings.speech_page_gap_ms = gap
            self.settings.speech_proxy = proxy_var.get().strip()
            self.preview_speech(dialog)

        def field_label(row: int, text: str) -> None:
            tk.Label(form, text=text, bg=UI_SURFACE_MUTED, fg=UI_TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 11)).grid(row=row, column=0, sticky="w", pady=7, padx=(0, 14))

        def style_input(widget: tk.Widget) -> None:
            widget.configure(bg=UI_BG, fg=UI_TEXT, insertbackground=UI_TEXT, relief="flat",
                             bd=0, highlightthickness=1, highlightbackground=UI_BORDER,
                             highlightcolor=UI_ACCENT, font=("Microsoft YaHei UI", 11))

        def section(row: int, title: str) -> None:
            tk.Label(form, text=title, bg=UI_SURFACE_MUTED, fg=UI_ACCENT, anchor="w",
                     font=("Microsoft YaHei UI", 12, "bold")).grid(
                         row=row, column=0, columnspan=4, sticky="ew", pady=(12 if row else 0, 5))

        def color_row(row: int, title: str, variable: tk.StringVar) -> None:
            field_label(row, title)
            preview = tk.Label(form, width=18, height=1, relief="flat", bd=0, bg=variable.get(),
                               highlightthickness=1, highlightbackground=UI_BORDER)
            preview.grid(row=row, column=1, sticky="ew", pady=7)
            def choose() -> None:
                selected = colorchooser.askcolor(variable.get(), parent=dialog, title=f"选择{title}")[1]
                if selected:
                    variable.set(selected)
                    preview.configure(bg=selected)
                    theme_var.set("自定义")
            self.modern_button(form, "选择", choose).grid(row=row, column=2, padx=(8, 0), pady=4)
            if variable is bg_var:
                def apply_sample(color: str) -> None:
                    variable.set(color)
                    preview.configure(bg=color)
                    fg_var.set(self.contrasting_text(color))
                    theme_var.set("自定义")

                actions = ctk.CTkFrame(form, fg_color="transparent")
                actions.grid(row=row, column=3, sticky="w", padx=(14, 0))
                self.modern_button(actions, "屏幕取色", lambda: self.pick_screen_color(dialog, apply_sample)).pack(side="left")
                self.modern_button(actions, "匹配下层", lambda: self.sample_under_window(apply_sample)).pack(side="left", padx=4)

        def apply_theme(_value: str | None = None) -> None:
            colors = READING_THEMES.get(theme_var.get())
            if colors:
                bg_var.set(colors[0])
                fg_var.set(colors[1])
                for child in form.grid_slaves(row=2, column=1):
                    child.configure(bg=colors[0])
                for child in form.grid_slaves(row=3, column=1):
                    child.configure(bg=colors[1])

        section(0, "外观")
        field_label(1, "阅读主题")
        theme_input = ctk.CTkOptionMenu(form, variable=theme_var, values=list(READING_THEMES),
                                         command=apply_theme, fg_color=UI_ACCENT,
                                         button_color=UI_ACCENT_DARK, button_hover_color="#075985",
                                         text_color=UI_ON_ACCENT, height=38,
                                         font=("Microsoft YaHei UI", 12))
        theme_input.grid(row=1, column=1, columnspan=3, sticky="ew", pady=7)
        color_row(2, "显示框颜色", bg_var)
        color_row(3, "文字颜色", fg_var)
        field_label(4, "文字大小")
        size_input = tk.Spinbox(form, from_=MIN_FONT_SIZE, to=MAX_FONT_SIZE, textvariable=size_var, width=12)
        style_input(size_input); size_input.grid(row=4, column=1, sticky="ew", pady=7)
        field_label(5, "字体")
        available_fonts = sorted(set(font.families(self)), key=str.casefold)
        font_input = ttk.Combobox(form, textvariable=font_var, values=available_fonts, state="readonly",
                      font=("Microsoft YaHei UI", 11))
        font_input.grid(row=5, column=1, columnspan=3, sticky="ew", pady=7)
        field_label(6, "内容左右留白")
        padding_input = ctk.CTkSlider(form, from_=16, to=56, number_of_steps=10,
                                      variable=padding_var, button_color=UI_ACCENT,
                                      button_hover_color=UI_ACCENT_DARK, progress_color=UI_ACCENT)
        padding_input.grid(row=6, column=1, columnspan=2, sticky="ew", pady=7)
        padding_value = ctk.CTkLabel(form, textvariable=padding_var, text_color=UI_MUTED,
                                     width=42, font=("Microsoft YaHei UI", 11))
        padding_value.grid(row=6, column=3, sticky="w")

        section(7, "阅读行为")
        input_specs = [
            (8, "自动翻页（秒，0=关闭）", seconds_var, 0, 3600, 1),
            (9, "闲置退出（秒，0=关闭）", idle_exit_var, 0, 86400, 1),
            (10, "填充透明度（0.1-1）", opacity_var, 0.1, 1.0, 0.05),
            (11, "字体透明度（0.1-1）", font_opacity_var, 0.1, 1.0, 0.05),
            (12, "离开透明度（0.1-1）", inactive_opacity_var, 0.1, 1.0, 0.05),
        ]
        for row, label, variable, start, end, increment in input_specs:
            field_label(row, label)
            control = tk.Spinbox(form, from_=start, to=end, increment=increment, textvariable=variable)
            style_input(control); control.grid(row=row, column=1, sticky="ew", pady=7)

        section(13, "隐蔽模式")
        field_label(14, "离开时显示的网址")
        url_input = tk.Entry(form, textvariable=url_var)
        style_input(url_input); url_input.grid(row=14, column=1, columnspan=3, sticky="ew", pady=7)
        field_label(15, "伪装文本（优先于网址）")
        disguise_input = tk.Entry(form, textvariable=disguise_var)
        style_input(disguise_input); disguise_input.grid(row=15, column=1, columnspan=3, sticky="ew", pady=7)
        options = ctk.CTkFrame(form, fg_color="transparent")
        options.grid(row=16, column=0, columnspan=4, sticky="w", pady=(8, 0))
        for text, variable in (
            ("智能断句", smart_var),
            ("字号自动匹配窗口高度", auto_height_var),
            ("自动匹配下层颜色（每 1 秒）", auto_match_background_var),
        ):
            ctk.CTkCheckBox(options, text=text, variable=variable, fg_color=UI_ACCENT,
                             hover_color=UI_ACCENT_DARK, border_color=UI_BORDER,
                             text_color=UI_TEXT, font=("Microsoft YaHei UI", 11)).pack(
                                 side="left", padx=(0, 20))

        section(17, "语音朗读")
        field_label(18, "朗读引擎")
        engine_input = ctk.CTkOptionMenu(
            form, variable=engine_var, values=list(SPEECH_ENGINES),
            command=lambda _value: apply_engine(),
            fg_color=UI_ACCENT, button_color=UI_ACCENT_DARK, button_hover_color="#075985",
            text_color=UI_ON_ACCENT, height=38, font=("Microsoft YaHei UI", 12),
        )
        engine_input.grid(row=18, column=1, columnspan=3, sticky="ew", pady=7)
        field_label(19, "朗读音色")
        voice_input = ctk.CTkOptionMenu(
            form, variable=voice_var, values=voice_options(engine_var.get()),
            fg_color=UI_ACCENT, button_color=UI_ACCENT_DARK, button_hover_color="#075985",
            text_color=UI_ON_ACCENT, height=38, font=("Microsoft YaHei UI", 12),
        )
        voice_input.grid(row=19, column=1, columnspan=2, sticky="ew", pady=7)
        self.modern_button(form, "试听", lambda: preview()).grid(row=19, column=3, padx=(10, 0), pady=7)

        def numeric_row(row: int, column: int, title: str, variable: tk.IntVar,
                        start: int, end: int, increment: int) -> None:
            """同一行并排放两组参数，避免设置窗口过高。"""
            tk.Label(form, text=title, bg=UI_SURFACE_MUTED, fg=UI_TEXT, anchor="w",
                     font=("Microsoft YaHei UI", 11)).grid(row=row, column=column, sticky="w",
                                                          pady=7, padx=(0 if column == 0 else 14, 10))
            control = tk.Spinbox(form, from_=start, to=end, increment=increment, textvariable=variable, width=8)
            style_input(control); control.grid(row=row, column=column + 1, sticky="w", pady=7)

        numeric_row(20, 0, "语速（-10 至 10）", speech_rate_var, -10, 10, 1)
        numeric_row(20, 2, "音量（0 至 100）", speech_volume_var, 0, 100, 5)
        numeric_row(21, 0, "音调（-50 至 50）", speech_pitch_var, -50, 50, 5)
        numeric_row(21, 2, "翻页前停顿（毫秒）", speech_gap_var, 0, 5000, 100)
        field_label(22, "在线语音代理")
        proxy_input = tk.Entry(form, textvariable=proxy_var)
        style_input(proxy_input); proxy_input.grid(row=22, column=1, columnspan=3, sticky="ew", pady=7)
        tk.Label(form, text=f"音调与代理仅在线语音使用；代理留空则自动使用系统代理（当前识别为 {system_proxy() or '未设置'}）",
                 bg=UI_SURFACE_MUTED, fg=UI_MUTED, anchor="w",
                 font=("Microsoft YaHei UI", 9)).grid(row=23, column=1, columnspan=3, sticky="w")
        speech_options = ctk.CTkFrame(form, fg_color="transparent")
        speech_options.grid(row=24, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ctk.CTkCheckBox(speech_options, text="连续朗读（读完自动翻页）", variable=speech_auto_page_var,
                        fg_color=UI_ACCENT, hover_color=UI_ACCENT_DARK, border_color=UI_BORDER,
                        text_color=UI_TEXT, font=("Microsoft YaHei UI", 11)).pack(side="left")

        section(25, "离线语音模型")
        field_label(26, "模型精度")
        variant_var = tk.StringVar(value=self.settings.speech_variant
                                   if self.settings.speech_variant in MODEL_VARIANTS else DEFAULT_VARIANT)
        variant_input = ctk.CTkOptionMenu(
            form, variable=variant_var, values=list(MODEL_VARIANTS),
            fg_color=UI_ACCENT, button_color=UI_ACCENT_DARK, button_hover_color="#075985",
            text_color=UI_ON_ACCENT, height=38, font=("Microsoft YaHei UI", 12),
        )
        variant_input.grid(row=26, column=1, columnspan=3, sticky="ew", pady=7)
        model_status_var = tk.StringVar(value=self.speech_models_state())
        tk.Label(form, textvariable=model_status_var, bg=UI_SURFACE_MUTED, fg=UI_MUTED, anchor="w",
                 wraplength=520, justify="left",
                 font=("Microsoft YaHei UI", 9)).grid(row=27, column=0, columnspan=3, sticky="w")
        download_button = self.modern_button(form, "下载语音模型", lambda: start_download())
        download_button.grid(row=27, column=3, padx=(10, 0), pady=6)

        def poll_download() -> None:
            model_status_var.set(self.speech_models_state())
            state = self.model_download
            if state is not None and state["finished"]:
                self.model_download = None
                download_button.configure(state="normal")
                if not state["error"]:
                    # 新模型立即生效：丢弃旧引擎实例，下次朗读重建。
                    self.reset_speech_engine()
                    model_status_var.set(self.speech_models_state())
                return
            if dialog.winfo_exists():
                dialog.after(500, poll_download)

        def start_download() -> None:
            self.settings.speech_variant = variant_var.get()
            self.start_model_download(variant_var.get())
            download_button.configure(state="disabled")
            model_status_var.set(self.speech_models_state())
            dialog.after(200, poll_download)

        def save() -> None:
            try:
                self.settings.font_size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(size_var.get())))
                self.settings.auto_seconds = max(0, int(seconds_var.get()))
                self.settings.idle_exit_seconds = max(0, int(idle_exit_var.get()))
                self.settings.opacity = max(0.1, min(1.0, float(opacity_var.get())))
                self.settings.font_opacity = max(0.1, min(1.0, float(font_opacity_var.get())))
                self.settings.inactive_opacity = max(0.1, min(1.0, float(inactive_opacity_var.get())))
                self.settings.speech_rate = max(-10, min(10, int(speech_rate_var.get())))
                self.settings.speech_volume = max(0, min(100, int(speech_volume_var.get())))
                self.settings.speech_pitch = max(-50, min(50, int(speech_pitch_var.get())))
                self.settings.speech_page_gap_ms = max(0, min(5000, int(speech_gap_var.get())))
            except tk.TclError:
                messagebox.showwarning(APP_NAME, "文字大小、自动翻页时间与语音参数必须是数字。", parent=dialog)
                return
            self.settings.background = bg_var.get()
            self.settings.foreground = fg_var.get()
            self.settings.reading_theme = theme_var.get()
            self.settings.text_padding = max(16, min(56, int(padding_var.get())))
            self.settings.url = url_var.get().strip()
            self.settings.disguise_text = disguise_var.get().strip()
            self.settings.font_family = font_var.get().strip() or "Microsoft YaHei UI"
            self.settings.smart_breaks = smart_var.get()
            self.settings.auto_height = auto_height_var.get()
            self.settings.auto_match_background = auto_match_background_var.get()
            self.settings.speech_voice = current_voice()
            self.settings.speech_proxy = proxy_var.get().strip()
            self.settings.speech_auto_page = speech_auto_page_var.get()
            if variant_var.get() != self.settings.speech_variant:
                # 换了模型精度要丢掉已加载的旧模型。
                self.settings.speech_variant = variant_var.get()
                self.reset_speech_engine()
            self.set_speech_engine(engine_var.get())
            if self.speaker is not None:
                self.speaker.configure(
                    self.settings.speech_voice, self.settings.speech_rate, self.settings.speech_volume,
                    self.settings.speech_pitch, self.settings.speech_proxy,
                )
            self.apply_style()
            self.schedule_auto()
            self.schedule_idle_exit()
            self.schedule_background_sampling()
            if self.speech_active:
                self.speech_continuous = self.settings.speech_auto_page
                self.refresh_speech()
            self.save_settings()
            dialog.destroy()

        self.modern_button(buttons, "保存设置", save, primary=True).pack(side="right")
        self.modern_button(buttons, "取消", dialog.destroy).pack(side="right", padx=8)

    def close(self) -> None:
        if self.save_job:
            self.after_cancel(self.save_job)
        if self.stats_job:
            self.after_cancel(self.stats_job)
        if self.background_sample_job:
            self.after_cancel(self.background_sample_job)
        if self.pointer_watch_job:
            self.after_cancel(self.pointer_watch_job)
        if self.speech_watch_job:
            self.after_cancel(self.speech_watch_job)
        self.cancel_speech_gap()
        if self.speaker is not None:
            self.speaker.shutdown()
            self.speaker = None
        self.save_settings()
        self.destroy()


if __name__ == "__main__":
    OneReader().mainloop()
