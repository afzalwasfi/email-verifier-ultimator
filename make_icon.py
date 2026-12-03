"""Draws the red and white Email Verifier Ultimator icon -> assets/icon.ico (16-256 px) and assets/icon.png."""
import os
from PIL import Image, ImageDraw

RED = (200, 22, 29, 255)        # #C8161D
WHITE = (255, 255, 255, 255)

S = 1024
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "assets")


def draw(size: int = S) -> Image.Image:
    k = size / 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # rounded tile
    d.rounded_rectangle([40 * k, 40 * k, 984 * k, 984 * k], radius=210 * k, fill=RED)
    # envelope
    x0, y0, x1, y1 = 190 * k, 290 * k, 834 * k, 740 * k
    d.rounded_rectangle([x0, y0, x1, y1], radius=56 * k, fill=WHITE)
    # flap (V) in red
    w = max(2, int(58 * k))
    d.line([(x0 + 40 * k, y0 + 40 * k), (512 * k, 540 * k), (x1 - 40 * k, y0 + 40 * k)],
           fill=RED, width=w, joint="curve")
    # check badge
    cx, cy, r = 760 * k, 740 * k, 200 * k
    d.ellipse([cx - r - 34 * k, cy - r - 34 * k, cx + r + 34 * k, cy + r + 34 * k], fill=RED)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=WHITE)
    d.line([(cx - 95 * k, cy + 5 * k), (cx - 25 * k, cy + 75 * k), (cx + 105 * k, cy - 70 * k)],
           fill=RED, width=max(2, int(56 * k)), joint="curve")
    return img


def main():
    os.makedirs(OUT, exist_ok=True)
    big = draw(S)
    big.resize((256, 256), Image.LANCZOS).save(os.path.join(OUT, "icon.png"))
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = [big.resize((n, n), Image.LANCZOS) for n in sizes]
    frames[-1].save(os.path.join(OUT, "icon.ico"), sizes=[(n, n) for n in sizes],
                    append_images=frames[:-1])
    # preview sheet for checking small sizes
    sheet = Image.new("RGBA", (sum(sizes) + 10 * len(sizes) + 10, 276), (240, 240, 240, 255))
    x = 10
    for f in frames:
        sheet.paste(f, (x, 10), f)
        x += f.width + 10
    sheet.save(os.path.join(OUT, "icon_preview.png"))
    print("wrote", OUT)


if __name__ == "__main__":
    main()
