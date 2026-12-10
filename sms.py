"""Calculate SMS segmentation for draft messages."""

import math

GSM_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./"
    "0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXTENDED = set("\f^{}\\[~]|€")


def segment_info(text: str) -> dict:
    """Count the exact unmodified message; no hidden smart-encoding changes."""
    if all(c in GSM_BASIC or c in GSM_EXTENDED for c in text):
        encoding = "GSM-7"
        units = sum(2 if c in GSM_EXTENDED else 1 for c in text)
        single, multipart = 160, 153
    else:
        encoding = "Unicode"
        units = len(text.encode("utf-16-be")) // 2
        single, multipart = 70, 67
    segments = 0 if not units else (1 if units <= single else math.ceil(units / multipart))
    return {"encoding": encoding, "characters": len(text), "units": units, "segments": segments}
