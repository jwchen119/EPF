#!/usr/bin/env python3
"""Show what the frame will display, without the frame.

Runs a picture through the server's own steps (epf.imaging, epf.dither) and
saves the original beside a simulation of the panel.

    python tools/preview.py photo.jpg                     # writes photo_preview.png
    python tools/preview.py poster.png --method poster --rotation 270

Needs the server's image libraries on this machine:
    pip install numba numpy pillow pillow-heif rawpy
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageEnhance, ImageOps

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from epf import dither, imaging  # noqa: E402


def add_picture_options(p):
    p.add_argument("--method", choices=["classic", "classic_cc", "linear", "poster"], default="linear",
                   help="the 'dither_mode' setting")
    p.add_argument("--rotation", type=int, default=0, choices=[0, 90, 180, 270])
    p.add_argument("--mode", choices=["fit", "fill"], default="fill")
    p.add_argument("--saturation", type=float, default=1.0, help="the 'enhanced' setting")
    p.add_argument("--contrast", type=float, default=1.0)
    p.add_argument("--brightness", type=float, default=1.2, help="mid-tone lift (linear)")
    p.add_argument("--strength", type=float, default=1.0, help="dither strength")
    p.add_argument("--calibration", help="a calibration.json from the server's /config; "
                                         "default: the colours built into epf/imaging.py")


def panel_palette(a):
    """The panel's colours to render for, as 0..255 RGB in the usual order."""
    if a.calibration:
        with open(a.calibration, encoding="utf-8") as handle:
            return json.load(handle)["palette"]
    return imaging.CALIBRATED_PALETTE


def to_indices(pure):
    """An image in the six pure colours to palette indices 0..5."""
    diff = pure[:, :, None].astype(int) - dither.PURE8[None, None].astype(int)
    return np.argmin((diff ** 2).sum(-1), -1).astype(np.uint8)


def render(path, a):
    """Return (scaled source image, palette indices) for one picture, as the server would."""
    img = ImageOps.exif_transpose(Image.open(path))
    img = imaging.load_scaled(img, a.rotation, a.mode)
    img = ImageEnhance.Color(img).enhance(a.saturation)
    img = ImageEnhance.Contrast(img).enhance(a.contrast)
    pure = dither.dither(img, a.method, a.strength, panel_palette(a), brightness=a.brightness)
    return img, to_indices(pure)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("image")
    p.add_argument("-o", "--output")
    add_picture_options(p)
    p.add_argument("--panel-only", action="store_true", help="save only the simulated panel, 800x480")
    a = p.parse_args()

    img, indices = render(a.image, a)
    panel = Image.fromarray(np.array(panel_palette(a), dtype=np.uint8)[indices], "RGB")

    if a.panel_only:
        out = panel
    else:
        out = Image.new("RGB", (img.width * 2, img.height))
        out.paste(img, (0, 0))
        out.paste(panel, (img.width, 0))
    path = a.output or os.path.splitext(a.image)[0] + "_preview.png"
    out.save(path)
    print(path)


if __name__ == "__main__":
    main()
