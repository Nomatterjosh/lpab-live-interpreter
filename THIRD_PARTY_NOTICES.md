# 第三方说明

- `desktop/vendor/doppelvoice` 包含取自 [Doppelvoice](https://github.com/Tianqi-Bu/Doppelvoice) 的豆包 AST 协议封装和生成的 Protobuf 文件。保留随源码分发的 [MIT 许可证](desktop/vendor/doppelvoice/LICENSE)。
- 手机端基于 [Capacitor](https://github.com/ionic-team/capacitor/blob/main/LICENSE)，通过 npm 和 Swift Package Manager 安装，原生工程含其模板文件，随附 [Capacitor MIT 许可](mobile/LICENSE-CAPACITOR)。Gradle Wrapper 属于 [Gradle](https://github.com/gradle/gradle/blob/v8.14.3/LICENSE)，采用 Apache License 2.0。许可证也随源码保存在 [LICENSE-GRADLE](mobile/android/LICENSE-GRADLE)。
- 英文转写使用 [Sherpa-ONNX streaming Zipformer](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26)，模型卡注明 Apache License 2.0。
- 课件匹配和字幕要点使用 [Multilingual E5 Small](https://huggingface.co/intfloat/multilingual-e5-small)，模型卡注明 MIT。下载的是 [Xenova 的 ONNX 转换](https://huggingface.co/Xenova/multilingual-e5-small)。
- Python 和 npm 依赖分别按照其包内许可证使用。豆包语音服务受服务商条款约束，需自行配置凭据。
