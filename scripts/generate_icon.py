"""Generate a multi-size Windows .ico file for WorkTrace using Pillow."""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from worktrace.tray import create_tray_icon_image  # noqa: E402


def generate_icon(output_path: Path | None = None) -> Path:
    """Render and save a multi-resolution Windows .ico file."""
    target = output_path or (ROOT_DIR / "assets" / "worktrace.ico")
    target.parent.mkdir(parents=True, exist_ok=True)

    base_img = create_tray_icon_image(paused=False)
    if base_img.size != (256, 256):
        base_img = base_img.resize((256, 256), Image.Resampling.LANCZOS)

    base_img.save(
        target,
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return target


if __name__ == "__main__":
    out = generate_icon()
    print(f"Generated icon: {out}")
