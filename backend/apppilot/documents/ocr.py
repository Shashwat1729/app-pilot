"""OCR engines. The default is RapidOCR (ONNX, runs locally, no network, no API key): `uv sync --extra ocr`.

A cloud vision model is deliberately not required: the Moss Inference endpoint was probed live on 2026-11-25 and rejected an image
("At most 0 image(s) may be provided in one prompt"), and receipts are private documents that should not have to leave the machine.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float  # 0..1
    y: float  # vertical centre, pixels (used to rebuild rows)
    x: float  # left edge
    angle: float = 0.0  # text direction in radians (0 = level), from the detected box


class OcrUnavailable(RuntimeError):
    pass


class OcrEngine(Protocol):
    name: str

    def read(self, image: Path) -> list[OcrLine]: ...


class RapidOcrEngine:
    name = "rapidocr-onnxruntime"

    def __init__(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as e:  # pragma: no cover - depends on the optional extra
            raise OcrUnavailable("OCR is not installed. Install the optional extra: `uv sync --extra ocr`.") from e
        self._engine = RapidOCR()

    def read(self, image: Path) -> list[OcrLine]:
        # Decode with Pillow so phone photos are upright (EXIF orientation) and the engine gets a plain RGB array.
        import numpy as np
        from PIL import Image, ImageOps

        result, _ = self._engine(np.array(ImageOps.exif_transpose(Image.open(image)).convert("RGB")))
        lines: list[OcrLine] = []
        for box, text, conf in result or []:
            ys = [p[1] for p in box]
            xs = [p[0] for p in box]
            angle = math.atan2(box[1][1] - box[0][1], box[1][0] - box[0][0])
            lines.append(OcrLine(text=str(text).strip(), confidence=float(conf), y=sum(ys) / len(ys), x=min(xs), angle=angle))
        return lines


def available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True
