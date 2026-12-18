"""Generated test images: no real person in any of them.

Photos are phone-sized JPEGs (default 4000x3000, about 2-5 MB) of gradients,
shapes and noise, so uploads, metadata stripping, thumbnails and face
DETECTION cost what a real photo costs. They contain no face, so face
ENCODING and MATCHING only run when you supply consented or synthetic face
photos in loadtest/fixtures/faces/ (git-ignored).
"""

import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "faces"
FIXTURE_EXTENSIONS = {".jpg", ".jpeg", ".png"}


def generated_photo(path: Path, seed: int, size=(4000, 3000), quality=88, noise_sigma=9.0) -> Path:
    rng = np.random.default_rng(seed)
    width, height = size
    # Smooth colour field (cheap to make, compresses like a real photo).
    small = rng.integers(0, 256, size=(height // 100 + 1, width // 100 + 1, 3), dtype=np.uint8)
    image = Image.fromarray(small).resize(size, Image.BICUBIC)
    draw = ImageDraw.Draw(image)
    pyrand = random.Random(seed)
    for _ in range(60):
        x0, y0 = pyrand.randrange(width), pyrand.randrange(height)
        x1, y1 = x0 + pyrand.randrange(50, 900), y0 + pyrand.randrange(50, 900)
        colour = tuple(pyrand.randrange(256) for _ in range(3))
        (draw.ellipse if pyrand.random() < 0.5 else draw.rectangle)((x0, y0, x1, y1), fill=colour)
    image = image.filter(ImageFilter.GaussianBlur(2))
    # Sensor-like noise so the JPEG has realistic size and entropy.
    noise = rng.normal(0, noise_sigma, size=(height, width, 3))
    array = np.clip(np.asarray(image, dtype=np.int16) + noise, 0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(array).save(path, "JPEG", quality=quality)
    return path


def generated_selfie(path: Path, seed: int) -> Path:
    # The frontend re-encodes selfies to JPEG, max 1600 px.
    return generated_photo(path, seed, size=(1200, 1600), quality=85)


CAMERA_SELFIE_LIMIT = 8 * 1024 * 1024  # qr_codes.services.MAX_SELFIE_BYTES


def camera_selfie(path: Path, seed: int, limit: int = CAMERA_SELFIE_LIMIT) -> Path:
    """A camera-sized selfie (4000x3000, 12 MP) as large as the server accepts.

    The worst case for memory in the selfie pool: a phone photo sent without
    the scan page's re-encoding. Noise is raised step by step and the largest
    file under `limit` (minus 64 KiB) is kept.
    """

    best = None
    for sigma in (9.0, 9.5, 10.0, 10.5, 11.0, 11.5, 12.0):
        generated_photo(path, seed, size=(4000, 3000), quality=97, noise_sigma=sigma)
        size = path.stat().st_size
        if size > limit - 64 * 1024:
            break
        best = sigma
    if best is None:
        raise RuntimeError("camera_selfie: even the smallest setting is over the limit")
    generated_photo(path, seed, size=(4000, 3000), quality=97, noise_sigma=best)
    return path


def face_fixtures() -> list[Path]:
    if not FIXTURE_DIR.is_dir():
        return []
    return sorted(p for p in FIXTURE_DIR.iterdir() if p.suffix.lower() in FIXTURE_EXTENSIONS)


def prepared_selfie(source: Path, path: Path) -> Path:
    """A fixture photo re-encoded like the scan page does (JPEG, max 1600 px, no EXIF)."""

    with Image.open(source) as image:
        image = image.convert("RGB")
        image.thumbnail((1600, 1600))
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, "JPEG", quality=85)
    return path
