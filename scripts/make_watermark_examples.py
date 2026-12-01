"""Write three transparent demo overlays with a small cyan marker."""
from argparse import ArgumentParser
from pathlib import Path

from PIL import Image, ImageDraw

SIZES = {"方图": (2000, 2000), "三比四": (1800, 2400), "长图": (2000, 3000)}


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    for label, size in SIZES.items():
        overlay = Image.new("RGBA", size)
        draw = ImageDraw.Draw(overlay)
        draw.rounded_rectangle((40, size[1] // 2 - 36, 180, size[1] // 2 + 36), 12, fill=(9, 100, 136, 225))
        draw.text((73, size[1] // 2 - 5), "DEMO", fill="white")
        with (args.folder / f"{label}_demo.png").open("xb") as file:
            overlay.save(file, "PNG")


if __name__ == "__main__":
    main()
