#!/usr/bin/env python3
"""Write the pictures and clips of Theodore's card beside its page (client/theodore_client/card_files/).

  still, atwork            Theodore standing and at his computer (WebP): the first paint, and all of him with less motion
  idle, work               loops at 30 a second (AVIF with transparency)
  start, done              played once: from standing to his computer, and back with a wave
  <question>-<answer>      the style questions' pictures (client/theodore_client/style/), at the card's size

The clips are cut from the hero clip's rendered frames (the theodore repository, brand/3d/README.md: 1386 frames at 60 a
second, 760 x 562, transparent), so nothing is rendered here. Needs Pillow, numpy and libavif's avifenc.

Usage: python3 tools/card_media.py <folder of m_0001.png ... m_1386.png> <avifenc>
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "client" / "theodore_client" / "card_files"
# The card's files this writes, each under 256 KiB, and what each holds (the last: the slides' pictures).
PARTS = {"stands.html": ("still", "atwork", "idle", "work"), "turns.html": ("start", "done"), "slides.html": ()}
STYLE = ROOT / "client" / "theodore_client" / "style"
FRAMES = 1386
SIZE = (378, 280)               # Theodore 240 px tall: twice the card's 120
BLINK = (1343, 1355)            # the blink of the resting part, left out of the idle loop's way back
COLOUR, ALPHA = "38", "36"      # avifenc's qualities


class Frames:
    def __init__(self, folder: Path):
        self.folder = folder

    def one(self, number: int) -> np.ndarray:
        """Frame `number` at the card's size, its colour multiplied by its transparency (resized and blended so)."""
        number = (number - 1) % FRAMES + 1
        full = np.array(Image.open(self.folder / f"m_{number:04d}.png").convert("RGBA"), dtype=np.float32) / 255
        full[..., :3] *= full[..., 3:]
        planes = [np.asarray(Image.fromarray(full[..., k]).resize(SIZE, Image.LANCZOS)) for k in range(4)]
        return np.clip(np.stack(planes, -1), 0, 1)

    def every(self, first: int, end: int) -> list[np.ndarray]:
        return [self.one(n) for n in range(first, end, 2)]

    def idle(self) -> list[np.ndarray]:
        """He rests and looks at us, forwards with a blink and then backwards without it: a breath in and out."""
        numbers = list(range(1300, FRAMES + 14, 2))
        there = [self.one(n) for n in numbers]
        back = list(there)
        a = max(k for k, n in enumerate(numbers) if n <= BLINK[0])
        b = min(k for k, n in enumerate(numbers) if n >= BLINK[1])
        for k in range(a + 1, b):
            t = (k - a) / (b - a)
            back[k] = there[a] * (1 - t) + there[b] * t
        return there + back[-2:0:-1]

    def loop(self, first: int, end: int, blend: int = 5) -> list[np.ndarray]:
        """[first, end), its last frames led into the ones before `first`, so that it closes."""
        frames, before = self.every(first, end), self.every(first - 2 * blend, first)
        for k in range(blend):
            t = (k + 1) / (blend + 1)
            frames[k - blend] = frames[k - blend] * (1 - t) + before[k] * t
        return frames


def image(frame: np.ndarray) -> Image.Image:
    alpha = frame[..., 3:]
    colour = np.where(alpha > 1 / 512, frame[..., :3] / np.maximum(alpha, 1 / 512), 0)
    return Image.fromarray((np.clip(np.concatenate([colour, alpha], -1), 0, 1) * 255 + .5).astype("uint8"), "RGBA")


def still(frame: np.ndarray) -> bytes:
    out = io.BytesIO()
    image(frame).save(out, "WEBP", quality=80, method=6)
    return out.getvalue()


def clip(frames: list[np.ndarray], avifenc: str, again: str) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        names = []
        for k, frame in enumerate(frames):
            names.append(f"{folder}/{k:04d}.png")
            image(frame).save(names[-1])
        out = Path(folder) / "clip.avif"
        subprocess.run([avifenc, "-q", COLOUR, "--qalpha", ALPHA, "-s", "2", "-j", "4", "-y", "420", "-a", "tune=ssim", "--timescale", "30",
                        "--repetition-count", again, *names, str(out)], check=True, stdout=subprocess.DEVNULL)
        return out.read_bytes()


def slide(path: Path) -> bytes:
    out = io.BytesIO()
    source = Image.open(io.BytesIO(base64.b64decode(path.read_text(encoding="ascii")))).convert("RGB")
    source.resize((704, 396), Image.LANCZOS).save(out, "AVIF", quality=43, speed=2)
    return out.getvalue()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    frames, avifenc = Frames(Path(argv[0])), argv[1]
    media = {"still": ("webp", still(frames.one(1300))), "atwork": ("webp", still(frames.one(380))),
             "idle": ("avif", clip(frames.idle(), avifenc, "infinite")),
             "start": ("avif", clip(frames.every(289, 347), avifenc, "0")),
             "work": ("avif", clip(frames.loop(347, 527), avifenc, "infinite")),
             "done": ("avif", clip(frames.every(1114, 1300), avifenc, "0"))}
    media.update({p.name.removesuffix(".jpg.b64"): ("avif", slide(p)) for p in sorted(STYLE.glob("*.jpg.b64"))})
    for name, keys in PARTS.items():
        part = {key: f"data:image/{media[key][0]};base64,{base64.b64encode(media[key][1]).decode('ascii')}" for key in keys or sorted(
            key for key in media if "-" in key)}
        (CARD / name).write_text(f'<script type="application/json" class="media">{json.dumps(part)}</script>\n', encoding="utf-8")
        print(name, {key: len(media[key][1]) for key in part}, (CARD / name).stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
