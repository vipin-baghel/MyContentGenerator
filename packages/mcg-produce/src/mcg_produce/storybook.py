"""Original woodland storybook scenery and animated characters."""

from math import cos, pi, sin
from random import Random

from PIL import Image, ImageDraw

SIZE = (1280, 720)
INK = "#40283b"
CREAM = "#fff2d3"


def oval(draw, x, y, rx, ry, fill, outline=None):
    draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill, outline, width=4)


def landscape(place, size=SIZE):
    night = place == "Moonlit hill"
    sky, horizon, hills, grass, front = {
        "Meadow": ("#80d9f5", "#fff3c5", "#91ce9c", "#bade72", "#64ac62"),
        "Forest": ("#74cfc6", "#fff6bd", "#5cb595", "#98ce79", "#388571"),
        "Pond": ("#92d6f4", "#ffe3b9", "#6fb99a", "#9ed07a", "#509569"),
        "Moonlit hill": ("#272656", "#b395c8", "#545284", "#63749e", "#3b426e"),
    }[place]
    extra = size[1] - 720
    image = Image.new("RGB", (1280, size[1]))
    d = ImageDraw.Draw(image)
    for i in range(510 + extra):
        f = i / (510 + extra)
        color = tuple(
            round(a * (1 - f) + b * f)
            for a, b in zip(bytes.fromhex(sky[1:]), bytes.fromhex(horizon[1:]), strict=True)
        )
        d.line((0, i, 1280, i), color)
    rng = Random(17)
    if night:
        for _ in range(70):
            x, y = rng.randrange(1280), rng.randrange(320 + extra)
            d.line((x - 4, y, x + 4, y), CREAM, 2)
            d.line((x, y - 5, x, y + 5), CREAM, 2)
    oval(d, 880, 143, 82, 82, CREAM if night else "#ffda73")
    if night:
        for x, y, r in [(925, 110, 15), (988, 153, 10), (921, 188, 8)]:
            oval(d, x - 66, y, r, r, "#f1dfbc")
    else:
        for x, y in [(300, 133), (620, 205), (1100, 90)]:
            for dx, dy, r in [(-65, 0, 36), (0, -16, 59), (61, 0, 42)]:
                oval(d, x + dx, y + dy, r + 18, r, "#fffaf0")
    # Compose the ground separately so tall frames have more sky without stretching.
    ground = Image.new("RGBA", SIZE)
    d = ImageDraw.Draw(ground)
    for x in range(-100, 1600, 340):
        oval(d, x, 585, 440, rng.randrange(235, 315), hills)
    for x in range(0, 1320, 48):
        h = rng.randrange(42, 130)
        d.polygon([(x - 55, 448), (x, 448 - h), (x + 55, 448)], front)
    oval(d, 640, 780, 1170, 370, grass)
    if place == "Pond":
        oval(d, 660, 486, 602, 66, "#65c7d5")
        for _ in range(48):
            x, y = rng.randrange(180, 1080), rng.randrange(451, 522)
            oval(d, x, y, 18, 2, "#a9e5df")
        for x in [315, 375, 925, 1010]:
            oval(d, x, 490, 40, 9, "#448d75")
            for dx in [-12, 12, 0]:
                oval(d, x + dx, 480, 9, 12, "#ffb5bb")
    else:
        d.polygon(
            [(675, 411), (760, 411), (1120, 720), (135, 720)], "#8581a2" if night else "#f6d996"
        )
    image.paste(ground, (0, extra), ground)
    d = ImageDraw.Draw(image)
    trees = [(65, 539, 1.2), (1218, 506, 1.05)]
    if size[0] == 720:
        trees = [(254, 540, 1.1), (1030, 522, 0.92)]
    if place == "Forest":
        trees.extend([(250, 467, 0.83), (1064, 424, 0.7), (437, 423, 0.52)])
    for x, y, k in trees:
        y += extra
        tree = "#34375e" if night else "#327964"
        leaf = "#494879" if night else "#59a854"
        d.polygon(
            [
                (x - 45 * k, y),
                (x - 20 * k, y - 320 * k),
                (x + 26 * k, y - 320 * k),
                (x + 58 * k, y),
            ],
            "#654458",
        )
        for dx, dy, r in [(0, -360, 148), (-96, -275, 110), (85, -280, 108), (0, -267, 110)]:
            oval(d, x + dx * k, y + dy * k, r * k, r * k, tree)
            oval(d, x + dx * k, y + (dy - 36) * k, r * k * 0.87, r * k * 0.83, leaf)
        if not night:
            for dx, dy in [(42, -355), (-82, -283), (88, -242)]:
                oval(d, x + dx * k, y + dy * k, 13 * k, 16 * k, "#ff9066")
    ground = Image.new("RGBA", SIZE)
    d = ImageDraw.Draw(ground)
    for x in range(-40, 1340, 36):
        y = 730 - 125 * (abs(x - 640) / 640) ** 3
        oval(d, x, y, 64, rng.randrange(40, 82), front)
    for _ in range(47):
        x = rng.randrange(1280)
        y = rng.randrange(554, 700)
        if abs(x - 640) < 365 and y < 674:
            continue
        d.line((x, y, x + 4, y - 22), hills, 4)
        for j in range(5):
            a = j * 2 * pi / 5
            oval(
                d, x + 4 + 8 * sin(a), y - 22 + 8 * cos(a), 6, 6, CREAM if x % 2 else "#ff9b97"
            )
        oval(d, x + 4, y - 22, 5, 5, "#ffc350")
    image.paste(ground, (0, extra), ground)
    left = (1280 - size[0]) // 2
    return image.crop((left, 0, left + size[0], size[1]))


def character(hero, action, t):
    # Transparent sprite, pivot at the feet.
    sprite = Image.new("RGBA", (540, 580))
    d = ImageDraw.Draw(sprite)
    fur, shade = {
        "Fox": ("#ef783b", "#bd4930"),
        "Rabbit": ("#fff2e5", "#d8a99f"),
        "Bear": ("#b87550", "#80443d"),
    }[hero]
    stride = sin(t * 7) if action == "Walk" else 0
    bob = round(5 * sin(t * 3) + 9 * abs(stride))
    if hero == "Fox":
        y = 414 + 18 * sin(4 * t)
        oval(d, 137, y, 105, 59, shade, INK)
        oval(d, 87, y - 4, 50, 43, CREAM)
    for side in [-1, 1]:
        x = 270 + side * (49 + stride * 21)
        y = 532 - max(0, side * stride * 33)
        oval(d, x, y, 39, 25, shade, INK)
    oval(d, 270, 436 - bob, 91, 107, fur, INK)
    oval(d, 270, 460 - bob, 58, 67, CREAM)
    for side in [-1, 1]:
        wave = (action == "Wave" and side == 1) or action == "Dance"
        x = 270 + side * (104 + stride * 14) + (side * (77 + 22 * sin(t * 8)) if wave else 0)
        y = (356 if wave else 475) - bob
        for color, width in [(INK, 49), (fur, 39)]:
            d.line((270 + side * 66, 417 - bob, x, y), color, width)
        oval(d, x, y, 25, 27, fur, INK)
        oval(d, x + 4, y, 12, 12, "#efaaaa")
    y = 270 - bob
    for side in [-1, 1]:
        x = 270 + side * 92
        if hero == "Fox":
            for color, r in [(INK, 64), (fur, 56), ("#fcad8c", 32)]:
                d.polygon(
                    [(x - r, y - 48), (x + side * r * 0.8, y - 60 - 1.82 * r), (x + r, y - 48)],
                    color,
                )
        else:
            h = 106 if hero == "Rabbit" else 75
            x += side * 7 * sin(t * 4)
            oval(d, x, y - h, 47, h, fur, INK)
            oval(d, x, y - h, 28, h * 0.76, "#f7aeaa")
    oval(d, 270, y, 153, 127, fur, INK)
    for side in [-1, 1]:
        oval(d, 270 + side * 55, y + 48, 74, 54, CREAM)
        oval(d, 270 + side * 96, y + 34, 21, 10, "#ffaaaa")
        x = 270 + side * 60
        if action == "Sleep" or t % 3.1 < 0.14:
            d.arc((x - 17, y - 10, x + 17, y + 8), 185, 355, INK, 5)
        else:
            oval(d, x, y, 14, 20, INK)
            oval(d, x + 4, y - 7, 5, 6, "white")
    oval(d, 270, y + 30, 17, 12, INK)
    for x in [254, 286]:
        d.arc((x - 16, y + 30, x + 16, y + 62), 0, 180, INK, 4)
    d.rounded_rectangle((183, y + 111, 357, y + 147), 18, "#138a95", INK, 4)
    d.polygon(
        [(308, y + 132), (369, y + 154), (350, y + 196), (298, y + 140)], "#19a8aa", INK, 4
    )
    return sprite


def frame(background, hero, action, t, progress):
    image = background.copy()
    d = ImageDraw.Draw(image)
    width, height = image.size
    base = round(height * 0.84)
    x = round(300 + (width - 600) * progress) if action == "Walk" else width // 2 - 20
    if action == "Dance":
        x += round(32 * sin(t * 5))
    jump = round(82 * abs(sin(t * pi))) if action == "Hop" else 0
    oval(d, x, base, 147 - jump * 0.3, 20, "#947760")
    sprite = character(hero, action, t + 0.5)
    if action == "Dance":
        sprite = sprite.rotate(8 * sin(t * 5), resample=Image.Resampling.BILINEAR)
    image.paste(sprite, (x - 270, base - 554 - jump), sprite)
    # A glowing firefly follows every scene.
    u, v = x + 227 + 40 * sin(2 * t), base - 356 + 52 * cos(t * 2.3)
    for side in [-1, 1]:
        oval(d, u + side * 17, v - 17, 14, 9 + 7 * abs(sin(17 * t)), CREAM)
    oval(d, u, v, 19, 20, "#ffcf42", INK)
    for side in [-1, 1]:
        oval(d, u + side * 6, v - 2, 2, 4, INK)
    return image
