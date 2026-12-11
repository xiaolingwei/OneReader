# OneReader 项目规则

Windows 单行阅读器（Tkinter + CustomTkinter，Python 3.10+）。单包扁平结构，没有 tests/ 目录，当前没有 git 仓库。

## 环境

- 本机 Python 3.14.2，依赖齐全：`cd /d d:\my_code\onereader && py -3.14 onereader.py`。
- Hermes 的 bash 里 `python` 指向 3.11 venv（没有 customtkinter），不要用它验证。
- 依赖变更同步 `requirements.txt`（运行）与 `requirements-build.txt`（打包）。
- 企业网络下载走 `truststore`，不要因为 urllib 报证书错误就判定网络不通。

## 改动纪律

- 最小改动，只碰与需求相关的代码；`onereader.py` 用精确替换，不整文件重写。
- 没有版本库，改前先备份（`cp onereader.py onereader.py.bak`）或先与用户确认是否 init git。
- 提交前至少 `py -3.14 -m py_compile onereader.py document_readers.py online_sources.py speech.py speech_online.py speech_local.py`。

## 结构

- `onereader.py`：主窗口、设置持久化、像素宽度分屏、二级窗口与统计。
- `document_readers.py`：TXT/Markdown/HTML/EPUB 解析。
- `online_sources.py`：网页正文提取与天气（6 MB 上限，禁止内网地址）。
- `speech.py`（SAPI）、`speech_online.py`（edge-tts + MCI）、`speech_local.py`（Kokoro ONNX）三套引擎同签名：`configure/speak/pause/resume/stop/poll_finished/shutdown`。

## 约定

- 工作线程绝不碰 Tk；完成通知走 `poll_finished()` 计数 + 主线程 100ms 轮询。
- 用户数据：`~/.onereader_settings.json`、`~/.onereader_online_cache.json`、`~/.onereader_models`；测试前备份、测试后还原。
- 新增设置项必须进 `Settings` dataclass 并给出缺字段时的默认值。
- 文档落 `docs/`（需求、设计、测试、变更），README 随用户可见的行为变化同步。
