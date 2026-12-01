"""Writes the frames from capture.cjs as one looping animation in full colour:
python3 docs/img/src/anim.py <dir> docs/img/ship.avif [quality]. Needs Pillow 11.3 or newer
(AVIF built in). AVIF, because AV1 stores what moved between frames: a WebP of the same loop is
three times the size. A pixel keeps its last value until it changes by more than a little, so the
JPEG noise in the frames does not count as movement."""
import sys, glob
import numpy as np
from PIL import Image

src, out = sys.argv[1], sys.argv[2]
quality = int(sys.argv[3]) if len(sys.argv) > 3 else 60
files = sorted(glob.glob(src + "/*.jpg"))
SIZE = (1760, 1240)   # shown at 880 wide in the README, so sharp on a high-density screen
TOL = 40              # summed over R, G and B


def load(f):
    return np.asarray(Image.open(f).convert("RGB").resize(SIZE, Image.LANCZOS)).astype(np.int16)


shown = load(files[0])


def frames():
    for f in files[1:]:
        cur = load(f)
        changed = np.abs(cur - shown).sum(2) > TOL
        shown[changed] = cur[changed]
        yield Image.fromarray(shown.astype(np.uint8), "RGB")


Image.fromarray(shown.astype(np.uint8), "RGB").save(
    out, save_all=True, append_images=frames(), duration=round(1000 / 15), loop=0,
    quality=quality, speed=6)
