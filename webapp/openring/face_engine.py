"""Local YuNet detection and SFace feature extraction, loaded only on first use."""

import io
import threading
from functools import cache

import cv2
import numpy as np
from fastapi import HTTPException
from PIL import Image, ImageOps

from openring import face_models

# The nets reuse their output buffers and the detector changes size between frames.
_lock = threading.Lock()
_MAX_PIXELS = 16_000_000
_MAX_SIDE = 1280
_DETECT_SIDE = 640


@cache
def _models() -> tuple[cv2.FaceDetectorYN, cv2.FaceRecognizerSF]:
    cv2.setNumThreads(1)
    try:
        detector = cv2.FaceDetectorYN.create(
            str(face_models.DIRECTORY / face_models.DETECTOR), "", (320, 320), 0.85, 0.3
        )
        recognizer = cv2.FaceRecognizerSF.create(
            str(face_models.DIRECTORY / face_models.RECOGNIZER), ""
        )
    except cv2.error:
        raise HTTPException(
            503, "Face models unavailable. Run python -m openring.face_models."
        ) from None
    return detector, recognizer


def _decode(data: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
        if source.width * source.height > _MAX_PIXELS:
            raise HTTPException(400, "Choose a photo under 16 megapixels.")
        source.draft("RGB", (_MAX_SIDE, _MAX_SIDE))
        source.thumbnail((_MAX_SIDE, _MAX_SIDE))
        rgb = ImageOps.exif_transpose(source).convert("RGB")
        return cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)


def embeddings(data: bytes) -> list[list[float]]:
    """Return unit vectors. Neither the original photo nor face crops are saved."""
    with _lock:
        try:
            image = _decode(data)
        except OSError, ValueError, Image.DecompressionBombError, cv2.error:
            raise HTTPException(400, "Choose a readable JPEG, PNG or WebP photo.") from None
        detector, recognizer = _models()
        height, width = image.shape[:2]
        scale = min(1.0, _DETECT_SIDE / max(width, height))
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        if min(size) < 48:
            return []
        detector.setInputSize(size)
        _, boxes = detector.detect(cv2.resize(image, size, interpolation=cv2.INTER_AREA))
        if boxes is None:
            return []
        vectors = []
        for box in boxes[:8]:
            # Find landmarks on the smaller frame, align on the original for detail.
            box[:14] /= scale
            if min(box[2:4]) < 40:
                continue
            aligned = recognizer.alignCrop(image, box)
            vector = recognizer.feature(aligned).flatten()
            norm = np.linalg.norm(vector)
            if norm > 0:
                vectors.append((vector / norm).tolist())
        return vectors
