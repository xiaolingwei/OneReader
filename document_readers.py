"""本地 TXT、Markdown、HTML 和 EPUB 文档解析器。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from online_sources import ArticleParser

try:
    from ebooklib import epub, ITEM_DOCUMENT
except ImportError:
    epub = None
    ITEM_DOCUMENT = None


@dataclass
class LocalDocument:
    title: str
    text: str
    kind: str


def read_encoded_text(path: Path) -> str | None:
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return path.read_text(encoding=encoding)
        except (UnicodeError, OSError):
            continue
    return None


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def markdown_to_text(markdown: str) -> str:
    """清理常用 Markdown 语法，保留标题、列表和正文语义。"""
    text = re.sub(r"```[^\n]*\n(.*?)```", lambda match: " " + match.group(1) + " ", markdown, flags=re.S)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"!\[([^]]*)]\([^)]+\)", lambda match: f" [图片：{match.group(1)}] " if match.group(1) else " [图片] ", text)
    text = re.sub(r"\[([^]]+)]\([^)]+\)", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "◆ ", text, flags=re.M)
    text = re.sub(r"^\s*>\s?", "引用：", text, flags=re.M)
    text = re.sub(r"^\s*[-+*]\s+", "• ", text, flags=re.M)
    text = re.sub(r"^\s*(\d+)[.)]\s+", r"\1. ", text, flags=re.M)
    text = re.sub(r"^\s*([-*_])(?:\s*\1){2,}\s*$", " ", text, flags=re.M)
    text = re.sub(r"(\*\*|__)(.*?)\1", r"\2", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*|(?<!_)_([^_]+)_", lambda match: match.group(1) or match.group(2), text)
    return normalize(text)


def html_to_text(html: str) -> tuple[str, str]:
    parser = ArticleParser()
    parser.feed(html)
    return parser.result()


def read_local_document(path: Path) -> LocalDocument:
    suffix = path.suffix.lower()
    if suffix in {".txt", ".log"}:
        content = read_encoded_text(path)
        if content is None:
            raise ValueError("无法识别文本文件编码。")
        return LocalDocument(path.name, normalize(content), "txt")
    if suffix in {".md", ".markdown"}:
        content = read_encoded_text(path)
        if content is None:
            raise ValueError("无法识别 Markdown 文件编码。")
        return LocalDocument(path.stem, markdown_to_text(content), "markdown")
    if suffix in {".html", ".htm"}:
        content = read_encoded_text(path)
        if content is None:
            raise ValueError("无法识别 HTML 文件编码。")
        title, text = html_to_text(content)
        return LocalDocument(title or path.stem, text, "html")
    if suffix == ".epub":
        if epub is None:
            raise ValueError("缺少 EbookLib，请先安装 requirements.txt 中的依赖。")
        try:
            book = epub.read_epub(str(path), options={"ignore_ncx": True})
        except Exception as error:
            raise ValueError(f"无法解析 EPUB：{error}") from error
        title_metadata = book.get_metadata("DC", "title")
        title = str(title_metadata[0][0]) if title_metadata else path.stem
        chapters: list[str] = []
        for item in book.get_items_of_type(ITEM_DOCUMENT):
            chapter_title, chapter_text = html_to_text(item.get_content().decode("utf-8", errors="replace"))
            if chapter_text:
                chapters.append((f"◆ {chapter_title}　" if chapter_title else "") + chapter_text)
        return LocalDocument(title, normalize("　".join(chapters)), "epub")
    raise ValueError("暂不支持该文件格式。")
