# OneReader 项目规则

Windows 单行阅读器（Tkinter + CustomTkinter，Python 3.10+）。单包扁平结构，没有 tests/ 目录；仓库在 GitHub（xiaolingwei/OneReader，默认分支 main），本机装着 gh CLI（`D:\apps\gh\bin\gh.exe`，已登录 xiaolingwei），推送走企业代理。

## 环境

- 本机 Python 3.14.2，依赖齐全（certifi / truststore / EbookLib / customtkinter）：`cd /d d:\my_code\onereader && py -3.14 onereader.py`。
- Hermes 的 bash 里 `python` 指向 3.11 venv（没有 customtkinter），不要用它验证。
- 依赖变更同步 `requirements.txt`（运行）与 `requirements-build.txt`（打包）。
- 企业网络下载走 `truststore`，不要因为 urllib 报证书错误就判定网络不通。

## 改动纪律

- 最小改动，只碰与需求相关的代码；`onereader.py` 用精确替换，不整文件重写。
- 改前 `git status` 确认工作区干净；一次提交只含与当前需求相关的改动，别手工复制 `.bak`（已被 `.gitignore` 忽略）。
- 提交前至少 `py -3.14 -m py_compile onereader.py document_readers.py online_sources.py`。

## 结构

- `onereader.py`：主窗口、设置持久化、像素宽度分屏、二级窗口与统计。
- `document_readers.py`：TXT/Markdown/HTML/EPUB 解析。
- `online_sources.py`：网页正文提取与天气（6 MB 上限，禁止内网地址）。
- 语音朗读（speech.py / speech_online.py / speech_local.py）已下架，不要再引入；朗读相关依赖（edge-tts、onnxruntime、kokoro-onnx、misaki、pywin32）已从 requirements 移除。

## 约定

- 工作线程绝不碰 Tk；后台任务完成后用 `after(0, ...)` 回主线程更新界面。
- 用户数据：`~/.onereader_settings.json`、`~/.onereader_online_cache.json`；测试前备份、测试后还原。旧的 `~/.onereader_models`（语音模型）已不再使用，可删除。
- 新增设置项必须进 `Settings` dataclass 并给出缺字段时的默认值。
- 文档落 `docs/`（需求、设计、测试、变更），README 随用户可见的行为变化同步。
