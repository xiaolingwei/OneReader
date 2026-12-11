# 变更记录

面向用户的行为变化，按时间倒序追加。

## 2026-12-11 下架语音朗读，回到轻量单行阅读器

### 移除

- 删除三套朗读引擎的实现文件：`speech.py`（Windows SAPI）、`speech_online.py`（edge-tts + MCI）、`speech_local.py`（Kokoro ONNX 本地推理与模型下载）。
- 删除主程序里的全部朗读代码：扬声器实例与语音状态字段、朗读轮询与错误处理、连续朗读自动翻页、离线模型下载与进度轮询，以及设置面板中的“语音朗读”与“离线语音模型”两组控件（`onereader.py` 由 1821 行降到 1363 行，减少 458 行）。
- 删除右键菜单的“朗读 / 暂停”“连续朗读（自动翻页）”“停止朗读”三项，以及 `Ctrl + R`、`Ctrl + Shift + R` 两个快捷键绑定。
- 从 `requirements.txt` 与 `requirements-build.txt` 移除 `pywin32`、`edge-tts`、`onnxruntime`、`kokoro-onnx`、`misaki[zh]`；运行依赖只剩 `certifi`、`truststore`、`EbookLib`、`customtkinter`。

### 保留

- 定时自动翻页（显示设置里的“自动翻页（秒，0=关闭）”）与闲置自动退出，两者都不依赖语音。
- 手动翻页的全部方式：方向键、空格、鼠标滚轮、右键菜单。

### 兼容性

- 设置文件里的 `speech_*` 字段会被忽略（`load_settings()` 只接受 `Settings` 里存在的键，见 `onereader.py` 的 `load_settings`），旧 `~/.onereader_settings.json` 不需要手工清理，也不会报错。
- `~/.onereader_models`（Kokoro 模型权重）不再被程序读写，想回收磁盘空间的用户可以直接删除该目录。
- 打包体积相应变小：EXE 不再需要 `--collect-data misaki --collect-data jieba`，模型文件也不再需要另外下载。
- 显示设置面板内容变短，窗口高度改为按屏幕高度取最小值并居中显示，不再出现面板下半截掉到屏幕外的情况。
