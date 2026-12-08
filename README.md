# 法律课同传 · LPAB Live Interpreter

面向英语授课的实时字幕、中文语音同传和课堂复习工具。在 Windows 上运行桌面版或本地网页版，也可以用手机在同一局域网接收字幕和译音。

| 入口 | 功能 |
| --- | --- |
| [Windows 桌面版](desktop/) | Zoom 英文转写、中文语音同传、英文／中文／双语字幕、底部字幕条。线下课堂可录音、保存带时间戳的笔记，以及回顾最近约 10 分钟并匹配 PDF 或 PowerPoint 课件。 |
| [本地网页版](webapp/) | 从 Zoom 或浏览器标签页获取音频，显示字幕、播放中文译音、下载字幕记录，并开启手机接收。 |
| [手机接收端](mobile/) | Android／iOS 工程和手机浏览器页面。显示字幕并播放来自电脑的译音。 |

## Windows 安装

需要 Windows 10 或 11（x64）、Python 3.11（含 Tk）和 Git。以下命令在 PowerShell 中运行。

```powershell
git clone https://github.com/Nomatterjosh/lpab-live-interpreter.git
cd lpab-live-interpreter
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\scripts\install_models.py
```

模型安装器校验文件摘要。首次下载约 210 MB，默认存放于 `%LOCALAPPDATA%\LPABLiveInterpreter\models`。如果 Windows 用户文件夹包含非 ASCII 字符，请在安装模型和启动项目之前设置 `LPAB_MODELS_DIR`，指向纯 ASCII 路径。可用 `--only english` 或 `--only slides` 只下载其中一组。下载后，英文转写、滚动要点和课件匹配均可在本机离线运行。

### 桌面版

```powershell
.\.venv\Scripts\python.exe .\desktop\课堂同传.pyw
```

- **线上课**选择 **桌面 Zoom**，按需切换 **语音同传** 或 **仅字幕**。语音同传中，字幕语言也可以随时切换。
- **线下课**选择 **线下课堂 · 麦克风** 并开始录音。课堂录音、字幕及笔记可从 **本课文件** 查看。
- **课件与总结**支持导入含可选中文字的 PDF 或 `.pptx`。总结保留字幕时间戳，匹配结果显示文件名和页码。纯图片课件需先做 OCR。

### 网页版

```powershell
.\.venv\Scripts\python.exe .\webapp\server.py --open
```

控制页默认位于 `http://127.0.0.1:8776`，仅在本机监听。浏览器分享标签页音频时，请勾选共享音频。

### 英文示例和 API 配置

用系统英语语音生成一段示例。生成后可在桌面端或网页端选择示例。在 **仅字幕 → 仅英文** 下试听可使用离线模型。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\New-DemoAudio.ps1
```

中文译音和中文字幕需要自行开通 [火山引擎豆包同声传译](https://console.volcengine.com/speech/app)，在桌面版点击 **API Key** 输入自己的密钥。桌面和网页共用当前 Windows 用户的 DPAPI 加密配置，也支持运行环境中的 `DOUBAO_SPEECH_API_KEY`。启用豆包时，所选音源会发送给服务商。字幕和线下课堂记录保存在 Windows 用户文档目录的 `法律课同传` 下。

## 手机连接与构建

电脑和手机接入同一 Wi-Fi。网页端开启 **连接手机** 后，手机扫描二维码，或在原生 App 中填入电脑地址及配对码。手机独立选择字幕语言。手机接收依赖电脑端会话。

预先构建手机页面，网页端即可提供扫码连接。

```powershell
cd mobile
npm ci
npm run build
```

需要 Node.js 22+。原生工程的同步、Android 调试构建和 iPhone 签名见 [手机端构建说明](mobile/README.md)。

## 开源许可证

原创项目代码采用 [MIT](LICENSE)。第三方协议代码、原生构建工具和模型按各自许可使用，见 [第三方说明](THIRD_PARTY_NOTICES.md)。
