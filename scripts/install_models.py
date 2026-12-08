"""Download the pinned local English ASR and semantic matching models."""

import argparse

from install_english_model import install_file, install_english_model
from english_asr import MODEL_HOME

E5_URL = (
    "https://huggingface.co/Xenova/multilingual-e5-small/"
    "resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/"
)
E5_FILES = {
    "tokenizer.json": (
        "tokenizer.json",
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
    "model_quantized.onnx": (
        "onnx/model_quantized.onnx",
        "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
    ),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=("english", "slides"))
    args = parser.parse_args()
    if args.only != "slides":
        install_english_model()
    if args.only != "english":
        directory = MODEL_HOME / "lecture-e5"
        directory.mkdir(parents=True, exist_ok=True)
        for filename, (remote, digest) in E5_FILES.items():
            install_file(directory / filename, digest, E5_URL + remote)
        print("Local slide matching model is ready.")


if __name__ == "__main__":
    main()
