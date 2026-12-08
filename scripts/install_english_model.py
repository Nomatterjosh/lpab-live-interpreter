"""Provision the pinned offline English recognition model for the Windows worker.

With the same Python used to run the worker, install sherpa-onnx==2.0.3 and
sentencepiece==0.2.3, then run this script. Model storage follows LPAB_MODELS_DIR.
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

ENGINE_HOME = Path(__file__).resolve().parent.parent / "desktop"
sys.path.insert(0, str(ENGINE_HOME))
from english_asr import DECODER, ENCODER, JOINER, MODEL_DIR

BASE_URL = (
    "https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26/"
    "resolve/672fbf1b30579d6585301139bb363f42a0ad4a24/"
)
SHA256 = {
    ENCODER: "563fde436d16cf7607cf408cd6b30909819d03162652ef389c2450ced3f45ac1",
    DECODER: "7bf787f90b194b307e5a4ad6a34fadb4e748304c35f78a8d66358a05b13ee6ef",
    JOINER: "d944208d660d67c8d72cd2acaeac971fa5ceb8c80e76c1968148846fedd6e297",
    "bpe.model": "c53433de083c4a6ad12d034550ef22de68cec62c4f58932a7b6b8b2f1e743fa5",
    "tokens.txt": "49e3c2646595fd907228b3c6787069658f67b17377c60aeb8619c4551b2316fb",  # gitleaks:allow Public model vocabulary checksum.
}


def install_file(path, expected, url):
    if path.is_file():
        with path.open("rb") as existing:
            if hashlib.file_digest(existing, "sha256").hexdigest() == expected:
                return
    digest = hashlib.sha256()
    temporary = None
    try:
        with urlopen(url, timeout=60) as response:
            with NamedTemporaryFile(dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                while chunk := response.read(1 << 20):
                    digest.update(chunk)
                    output.write(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"Model checksum did not match for {path.name}.")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def install_english_model():
    import sentencepiece

    model = MODEL_DIR
    if not str(model).isascii():
        raise SystemExit("Set LPAB_MODELS_DIR to an ASCII-only directory before installing the English model.")
    model.mkdir(parents=True, exist_ok=True)
    for filename, digest in SHA256.items():
        install_file(model / filename, digest, BASE_URL + filename)
    processor = sentencepiece.SentencePieceProcessor(model_proto=(model / "bpe.model").read_bytes())
    with NamedTemporaryFile(dir=model, delete=False, mode="w", encoding="utf-8", newline="\n") as output:
        temporary = Path(output.name)
        for index in range(processor.get_piece_size()):
            output.write(f"{processor.id_to_piece(index)}\t{processor.get_score(index)}\n")
    temporary.replace(model / "bpe.vocab")
    print("Offline English model is ready.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    install_english_model()


if __name__ == "__main__":
    main()
