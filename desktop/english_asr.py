"""Pure English streaming recognition. Audio remains in the local worker."""

from importlib.util import find_spec
import os
from pathlib import Path
import re
import time

MODEL_HOME = Path(os.getenv("LPAB_MODELS_DIR") or (
    Path(os.environ["LOCALAPPDATA"]) / "LPABLiveInterpreter" / "models"
)).resolve()
MODEL_DIR = MODEL_HOME / "english-zipformer-2023-06-26"
MODEL_SUFFIX = "epoch-99-avg-1-chunk-16-left-128"
ENCODER = f"encoder-{MODEL_SUFFIX}.int8.onnx"
DECODER = f"decoder-{MODEL_SUFFIX}.onnx"
JOINER = f"joiner-{MODEL_SUFFIX}.int8.onnx"
REQUIRED = (ENCODER, DECODER, JOINER, "tokens.txt", "bpe.vocab")
PROPER_NAMES = {
    "lpab": "LPAB", "nsw": "NSW", "new south wales": "New South Wales",
    "crimes act": "Crimes Act", "evidence act": "Evidence Act",
}
NAME_PATTERN = re.compile(r"\b(?:" + "|".join(PROPER_NAMES) + r")\b", re.IGNORECASE)


def available():
    return find_spec("sherpa_onnx") is not None and all(
        (MODEL_DIR / name).is_file() for name in REQUIRED
    )


def format_caption(text):
    text = text.strip()
    if not text:
        return ""
    if text.isupper():
        text = text.lower()
    text = NAME_PATTERN.sub(lambda match: PROPER_NAMES[match.group().lower()], text)
    return text[0].upper() + text[1:]


def create_recognizer(model, terms):
    if not str(model).isascii():
        raise ValueError("英文转写需要英文模型路径，请设置 LPAB_MODELS_DIR 后重新安装模型。")

    from sherpa_onnx import OnlineRecognizer
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix="lpab-english-") as temporary:
        hotwords = Path(temporary) / "hotwords.txt"
        phrases = (" ".join(re.findall(r"[A-Z]+", term.upper())) for term in terms)
        hotwords.write_text("\n".join(dict.fromkeys(filter(None, phrases))) + "\n", encoding="utf-8")
        return OnlineRecognizer.from_transducer(
            tokens=str(model / "tokens.txt"), encoder=str(model / ENCODER),
            decoder=str(model / DECODER), joiner=str(model / JOINER), num_threads=2,
            enable_endpoint_detection=True, rule2_min_trailing_silence=0.48,
            rule3_min_utterance_length=8.0, decoding_method="modified_beam_search",
            modeling_unit="bpe", bpe_vocab=str(model / "bpe.vocab"),
            hotwords_file=str(hotwords), hotwords_score=1.4,
        )


def stream_captions(recognizer, audio, history, stop, notify, rate, packet_seconds):
    import numpy as np

    stream = recognizer.create_stream()
    partial = ""
    captured_frames = 0
    timestamp_offset = getattr(audio, 'timestamp_offset_ms', 0)

    def decode(final=False):
        nonlocal partial
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        result = recognizer.get_result_all(stream)
        text = format_caption(result.text)
        endpoint = recognizer.is_endpoint(stream)
        latest = "" if endpoint or final else text
        if latest != partial:
            notify("partial", ("en", latest))
            partial = latest
        if text and (endpoint or final):
            limit = round(captured_frames * 1000 / rate)
            stamps = result.timestamps
            offset = result.start_time
            start = max(0, min(limit, round((offset + (stamps[0] if stamps else 0)) * 1000)))
            end = min(limit, round((offset + stamps[-1]) * 1000) + 80) if stamps else limit
            end = max(start, end) + timestamp_offset
            start += timestamp_offset
            if history is not None:
                history.add("en", start, end, text)
            notify("segment", {"language": "en", "text": text, "start": start, "end": end})
        if endpoint and not final:
            recognizer.reset(stream)

    deadline = time.monotonic()
    packets = 0
    peak = 0
    while not stop.is_set():
        pcm = audio.read()
        if not pcm:
            break
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
        captured_frames += samples.size
        stream.accept_waveform(rate, samples / 32768)
        decode()
        packets += 1
        peak = max(peak, int(np.max(np.abs(samples))))
        if packets % 5 == 0:
            notify("peak", peak)
            peak = 0
        # Match the capture clock and let stop interrupt the next wait.
        deadline = max(deadline + packet_seconds, time.monotonic())
        stop.wait(max(0, deadline - time.monotonic()))
    if captured_frames:
        stream.accept_waveform(rate, np.zeros(rate // 2, dtype=np.float32))
        stream.input_finished()
        decode(final=True)


def transcribe(source_factory, records, sample, stop, notify):
    from interpreter import GLOSSARY, HOT_WORDS, PACKET_SECONDS, RATE, InterpreterError, SubtitleHistory

    history = SubtitleHistory(records)
    try:
        if not available():
            raise InterpreterError("本地英文转写模型未安装。请安装英文模型，或选择双语字幕。")
        notify("status", "正在加载本地英文转写模型…")
        recognizer = create_recognizer(MODEL_DIR, (*HOT_WORDS, *GLOSSARY))
        if not stop.is_set():
            with history, source_factory() as audio:
                notify("status", "本地英文转写进行中")
                notify("ready", True)
                stream_captions(recognizer, audio, None if sample else history,
                                stop, notify, RATE, PACKET_SECONDS)
        notify("status", "试听结束" if sample else "字幕已停止")
    except InterpreterError as error:
        notify("error", str(error))
    except (OSError, ImportError, RuntimeError, ValueError) as error:
        notify("error", f"本地英文转写失败（{type(error).__name__}）。请检查音源和本地模型。")
    finally:
        notify("finished", history.path)
