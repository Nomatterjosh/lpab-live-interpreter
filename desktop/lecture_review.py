"""Local slide search and timestamped excerpts from finalized lecture captions."""

from dataclasses import dataclass
from pathlib import Path
import re

import numpy as np


SUMMARY_WINDOW_MS = 600_000
MATCH_WINDOW_MS = 45_000
MAX_SLIDES = 400


def clean(text):
    return " ".join(text.split())


@dataclass(frozen=True)
class Caption:
    language: str
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Slide:
    path: Path
    number: int
    title: str
    text: str


def _shape_texts(shapes, excluded=None):
    for shape in shapes:
        if shape.shape_id == excluded:
            continue
        if shape.has_text_frame:
            yield shape.text
        elif shape.has_table:
            for row in shape.table.rows:
                yield " ".join(cell.text for cell in row.cells if not cell.is_spanned)
        elif hasattr(shape, "shapes"):
            yield from _shape_texts(shape.shapes)


def slide_pages(path):
    """Yield the file's actual page numbers, including pages with no extractable text."""
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        with path.open("rb") as file:
            reader = PdfReader(file)
            if reader.is_encrypted and not reader.decrypt(""):
                raise ValueError("PDF 需要密码")
            if len(reader.pages) > MAX_SLIDES:
                raise ValueError(f"单份课件最多支持 {MAX_SLIDES} 页")
            for number, page in enumerate(reader.pages, 1):
                lines = (page.extract_text() or "").splitlines()
                title = next((clean(line) for line in lines if clean(line)), "")
                yield Slide(path, number, title[:110], clean(" ".join(lines))[:3500])
    elif path.suffix.lower() == ".pptx":
        from pptx import Presentation

        presentation = Presentation(str(path))
        if len(presentation.slides) > MAX_SLIDES:
            raise ValueError(f"单份课件最多支持 {MAX_SLIDES} 页")
        for number, slide in enumerate(presentation.slides, 1):
            title_shape = slide.shapes.title
            title = title_shape.text if title_shape is not None else ""
            shapes = _shape_texts(slide.shapes, title_shape.shape_id if title_shape is not None else None)
            yield Slide(path, number, clean(title)[:110], clean(" ".join((title, *shapes)))[:3500])
    else:
        raise ValueError("请选择 PDF 或 .pptx 文件")


def read_slides(paths):
    slides, notices = [], []
    for path in paths:
        try:
            if path.stat().st_size > 100 * 1024**2:
                raise ValueError("文件超过 100 MB")
            pages = list(slide_pages(path))
            entries = [slide for slide in pages if slide.text]
            if len(slides) + len(entries) > MAX_SLIDES:
                raise ValueError(f"一次最多索引 {MAX_SLIDES} 页文字")
            if len(entries) < len(pages) or not entries:
                notices.append(f"{path.name} 可读取 {len(entries)}/{len(pages)} 页文字，图片页需要先做 OCR。")
            slides.extend(entries)
        except (OSError, ValueError) as error:
            notices.append(f"{path.name} 导入失败 · {error}")
        except Exception as error:
            notices.append(f"{path.name} 读取失败（{type(error).__name__}）。")
    return tuple(slides), tuple(notices)


class Embeddings:
    def __init__(self, folder):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        self.tokenizer.enable_truncation(max_length=384)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(folder / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"],
        )
        self.inputs = {entry.name for entry in self.session.get_inputs()}

    def encode(self, texts, prefix):
        vectors = []
        for offset in range(0, len(texts), 8):
            batch = self.tokenizer.encode_batch([prefix + text for text in texts[offset:offset + 8]])
            mask = np.asarray([item.attention_mask for item in batch], dtype=np.int64)
            values = {
                "input_ids": np.asarray([item.ids for item in batch], dtype=np.int64),
                "attention_mask": mask,
                "token_type_ids": np.asarray([item.type_ids for item in batch], dtype=np.int64),
            }
            hidden, = self.session.run(["last_hidden_state"], {name: values[name] for name in self.inputs})
            pooled = (hidden * mask[..., None].astype(np.float32)).sum(axis=1) / mask.sum(axis=1)[:, None]
            vectors.extend(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12))
        return np.asarray(vectors, dtype=np.float32)


def recent_captions(captions, end, window, language):
    start = max(0, end - window)
    by_language = {"en": [], "zh": []}
    for cue in captions:
        if cue.end >= start and cue.start <= end:
            by_language[cue.language].append(cue)
    preferred = "en" if language == "en" else "zh"
    other = "zh" if preferred == "en" else "en"
    chosen = by_language[preferred]
    if not chosen:
        chosen = by_language[other]
    return sorted(chosen, key=lambda cue: (cue.start, cue.end))


def _summary_excerpts(captions):
    grouped = []
    for cue in captions:
        if not cue.text:
            continue
        if grouped and grouped[-1].text.casefold() == cue.text.casefold():
            continue
        if grouped:
            previous = grouped[-1]
            if (len(previous.text) < 125 and cue.start - previous.end <= 2400
                    and len(previous.text) + len(cue.text) <= 280):
                grouped[-1] = Caption(cue.language, previous.start, max(cue.end, previous.end),
                                      previous.text + " " + cue.text)
                continue
        grouped.append(cue)
    meaningful = [cue for cue in grouped if len(cue.text) >= (12 if cue.language == "zh" else 28)]
    return meaningful or grouped


def summarize(captions, model, limit=5):
    excerpts = _summary_excerpts(captions)
    if len(excerpts) <= limit:
        return tuple(excerpts)
    # Score candidates within evenly spaced parts of the available timeline.
    # Keep the source wording and exclude near-duplicates as the window rolls forward.
    bins = {}
    width = (excerpts[-1].start - excerpts[0].start + 1) / limit
    for cue in excerpts:
        bucket = min(limit - 1, int((cue.start - excerpts[0].start) / width))
        bins.setdefault(bucket, []).append(cue)
    samples = []
    for candidates in bins.values():
        if len(candidates) > 12:
            indices = np.linspace(0, len(candidates) - 1, num=12, dtype=int)
            candidates = [candidates[index] for index in indices]
        samples.append(candidates)
    if model is None:
        return tuple(max(group, key=lambda cue: min(len(cue.text), 180)) for group in samples)

    vectors = model.encode([cue.text for group in samples for cue in group], "query: ")
    selected, chosen_vectors = [], []
    offset = 0
    for group in samples:
        group_vectors = vectors[offset:offset + len(group)]
        relevance = group_vectors @ group_vectors.mean(axis=0)
        relevance += np.array([min(len(cue.text), 160) / 160 for cue in group]) * 0.04
        order = np.argsort(-relevance)
        for index in order:
            vector = group_vectors[index]
            if not chosen_vectors or max(vector @ previous for previous in chosen_vectors) < 0.95:
                selected.append(group[index])
                chosen_vectors.append(vector)
                break
        offset += len(group)
    return tuple(selected)


def _words(text):
    stop = {"this", "that", "with", "have", "which", "what", "they", "there", "their", "then",
            "about", "would", "from", "because", "these", "when", "will", "slide", "page"}
    return set(re.findall(r"[a-zA-Z]{4,}", text.lower())) - stop


class SlideIndex:
    def __init__(self, slides, model):
        self.slides = slides
        self.model = model
        self.vectors = model.encode([slide.title + "\n" + slide.text for slide in slides], "passage: ")
        self.terms = [_words(slide.text) for slide in slides]
        # Discount each page's similarity to generic course material in the
        # query language, so a same-language page has less of a head start.
        anchors = model.encode([
            "This is a law lecture for students about legal principles, cases and concepts.",
            "课程讲解法律原则、案例、概念及其法律适用。",
        ], "query: ")
        self.background = dict(zip(("en", "zh"), anchors @ self.vectors.T))

    def match(self, captions):
        if not captions:
            return None
        language = captions[-1].language
        minimum = 12 if language == "zh" else 28
        text = " ".join(cue.text for cue in captions[-10:])[-1600:]
        if len(text) < minimum:
            return None
        latest = captions[-1].text[-900:]
        queries = [text, latest] if text != latest and len(latest) >= minimum else [text]
        vectors = self.model.encode(queries, "query: ")
        query = 0.35 * vectors[0] + 0.65 * vectors[1] if len(vectors) == 2 else vectors[0]
        similarity = self.vectors @ query
        terms = _words(latest if len(queries) == 2 else text)
        overlap = np.array([len(terms & words) / max(min(len(terms), len(words)), 4)
                            for words in self.terms])
        ranked = similarity - self.background[language] + 0.06 * overlap
        best = int(np.argmax(ranked))
        runner_up = np.max(np.delete(ranked, best)) if len(ranked) > 1 else -1.0
        if similarity[best] < 0.76 or ranked[best] < 0.031 or ranked[best] - runner_up < 0.005:
            return None
        return self.slides[best]
