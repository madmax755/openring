"""Fetch the exact OpenCV Zoo weights and their licenses at image build time."""

import hashlib
import os
from pathlib import Path

import httpx

DIRECTORY = Path(os.getenv("FACE_MODEL_DIR", Path(__file__).resolve().parents[1] / "models"))
DETECTOR = "face_detection_yunet_2023mar.onnx"
RECOGNIZER = "face_recognition_sface_2021dec.onnx"
_REVISION = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
_FILES = {
    DETECTOR: "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    RECOGNIZER: "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    "face_detection_yunet.LICENSE": (
        "c83b8120c50ccbd4c4f96edf53141bdd566ebb8f8e9227e415326aa1b1aba958"
    ),
    "face_recognition_sface.LICENSE": (
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
    ),
}


def install() -> None:
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    for filename, checksum in _FILES.items():
        path = DIRECTORY / filename
        if path.is_file():
            with path.open("rb") as weight:
                if hashlib.file_digest(weight, "sha256").hexdigest() == checksum:
                    continue
        prefix = "https://media.githubusercontent.com/media"
        folder, source = filename.rsplit("_", 1)[0], filename
        if filename.endswith(".LICENSE"):
            prefix = "https://raw.githubusercontent.com"
            folder, source = path.stem, "LICENSE"
        url = f"{prefix}/opencv/opencv_zoo/{_REVISION}/models/{folder}/{source}"
        with httpx.stream("GET", url, timeout=90, follow_redirects=True) as response:
            response.raise_for_status()
            temp = path.with_suffix(".part")
            digest = hashlib.sha256()
            with temp.open("wb") as out:
                for chunk in response.iter_bytes():
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != checksum:
                temp.unlink()
                raise ValueError(f"Incorrect checksum for {filename}")
            temp.replace(path)


if __name__ == "__main__":
    install()
