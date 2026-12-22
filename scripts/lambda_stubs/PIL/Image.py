"""Pillow stub: only the names fastembed touches while importing."""

BICUBIC = BILINEAR = LANCZOS = NEAREST = 0


class Image:
    """Placeholder for PIL.Image.Image (used in type aliases)."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("Pillow is not installed in this package; image models are unavailable")


def open(*args: object, **kwargs: object) -> Image:
    raise RuntimeError("Pillow is not installed in this package; image models are unavailable")


class Resampling:
    NEAREST = BILINEAR = BICUBIC = LANCZOS = 0
