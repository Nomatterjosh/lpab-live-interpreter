# 手机接收端

电脑上的本地网页版负责获取课程音频和生成字幕。手机可用浏览器接收，也可从本目录构建 Android 或 iOS App。电脑和手机需连接到允许设备互访的同一 Wi-Fi。手机配对连接使用 TCP 8777，电脑控制界面使用本机端口 8776。

在电脑网页端启用 **连接手机**，在手机扫码，或在原生 App 中输入电脑地址和配对码。电脑开始同传后，手机可独立选择字幕语言和中文译音音量。关闭连接会结束本次配对。

## 构建手机网页

从本目录运行以下命令，再在 Windows 上开启网页版的手机连接。需要 Node.js 22+。

```sh
npm ci
npm run build
```

## Android

使用 Android Studio、JDK 21 和 Android SDK 36。从本目录运行。

```powershell
npm ci
npm run build
npx cap sync android
cd android
.\gradlew.bat assembleDebug
```

调试 APK 位于 `android/app/build/outputs/apk/debug/app-debug.apk`，可安装到测试手机。应用商店分发需要自己的发布签名。

## iOS

在 macOS 上使用 Xcode 26+，从本目录运行。

```sh
npm ci
npm run build
npx cap sync ios
open ios/App/App.xcodeproj
```

Xcode 通过 Swift Package Manager 解析 Capacitor。连接 iPhone，在 **Signing & Capabilities** 中选择自己的 Team，然后构建运行。若默认 Bundle Identifier 无法注册，请改用自己控制的标识。
