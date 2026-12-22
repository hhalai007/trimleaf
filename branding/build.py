"""Render every logo and icon file from the SVGs. Run from anywhere: python branding/build.py"""
import struct
import sys
from pathlib import Path

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter
from PyQt6.QtSvg import QSvgRenderer

app = QGuiApplication(sys.argv)
here = Path(__file__).resolve().parent
assets, out = here.parent / "trimleaf" / "assets", here / "png"
out.mkdir(exist_ok=True)


def draw(svg: Path, size: int, color: str = "", pad: float = 0) -> QImage:
    data = svg.read_text()
    if color:
        data = data.replace("#000000", color)
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(data.encode())).render(p, QRectF(size * pad, size * pad, size * (1 - 2 * pad), size * (1 - 2 * pad)))
    p.end()
    return image


def png(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def ico(path: Path, images: list[QImage]) -> None:
    blobs, at = [png(i) for i in images], 6 + 16 * len(images)
    head = struct.pack("<HHH", 0, 1, len(images))
    for i, blob in zip(images, blobs):
        side = i.width() % 256  # 0 means 256
        head += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(blob), at)
        at += len(blob)
    path.write_bytes(head + b"".join(blobs))


logo, mono = here / "logo.svg", here / "logo-mono.svg"
for size in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
    draw(logo, size).save(str(out / f"trimleaf-{size}.png"))
draw(mono, 512, "#111111").save(str(out / "trimleaf-mono-dark.png"))
draw(mono, 512, "#ffffff").save(str(out / "trimleaf-mono-light.png"))
ico(assets / "trimleaf.ico", [draw(logo, s) for s in (16, 24, 32, 48, 64, 128, 256)])
draw(logo, 256).save(str(assets / "trimleaf.png"))


def text(p, x, y, words, size, color, weight=QFont.Weight.Normal):
    font = QFont("Segoe UI")
    font.setPixelSize(size)
    font.setWeight(weight)
    p.setFont(font)
    p.setPen(QColor(color))
    p.drawText(x, y, words)


for name, ink, soft in (("light", "#14302a", "#5b6f69"), ("dark", "#f1f7f5", "#a4b8b2")):
    banner = QImage(1100, 260, QImage.Format.Format_ARGB32_Premultiplied)
    banner.fill(Qt.GlobalColor.transparent)
    p = QPainter(banner)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.drawImage(10, 20, draw(logo, 220))
    text(p, 268, 140, "Trimleaf", 112, ink, QFont.Weight.DemiBold)
    text(p, 274, 200, "Tidy up your Android phone from your PC", 36, soft)
    p.end()
    banner.save(str(here / f"banner-{name}.png"))

card = QImage(1280, 640, QImage.Format.Format_RGB32)
p = QPainter(card)
p.setRenderHint(QPainter.RenderHint.Antialiasing)
fade = QLinearGradient(0, 0, 1280, 640)
fade.setColorAt(0, QColor("#0d7f6b"))
fade.setColorAt(1, QColor("#053c38"))
p.fillRect(card.rect(), fade)
p.drawImage(110, 160, draw(logo, 320))
text(p, 490, 330, "Trimleaf", 140, "#ffffff", QFont.Weight.DemiBold)
text(p, 498, 400, "Tidy up your Android phone from your PC", 38, "#cfeae2")
p.end()
card.save(str(here / "social-preview.png"))

names = sorted((assets / "icons").glob("*.svg"))
sheet = QImage(150 * 6, 150 * ((len(names) + 5) // 6), QImage.Format.Format_RGB32)
sheet.fill(QColor("#ffffff"))
p = QPainter(sheet)
for n, f in enumerate(names):
    x, y = n % 6 * 150, n // 6 * 150
    p.drawImage(x + 43, y + 24, draw(f, 64, "#0b6c5f"))
    text(p, x + 43, y + 124, f.stem, 18, "#5b6f69")
p.end()
sheet.save(str(here / "icon-pack.png"))
print("done")
