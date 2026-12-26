"""Procedural sky and water, drawn in half-block pixels."""
from functools import lru_cache
from math import cos, sin, tau

PAPER = '#f4f0e9'
THEMES = (
    '1c1c42 3c326b 684886 a3568a dc6582 f98476 ffa46d ffd289 fff0ae 855077 493965 282646 14172f 161d39 2a2a55 473669 734578 ff956e',
    '0b1c39 103456 16516f 147282 269899 55bca6 97dab6 cef1c5 fff9d7 418e91 255374 16345a 101d38 102541 143b5e 22587a 2a7f8e 70e1c0',
    '241345 39206d 5630ab 8554cf a974f8 d299fa ffb1e0 ffd0c0 fff6dc 844fa7 543481 302156 17142d 211943 3d2566 5a398b 9156ac d7a2ff',
)
PALETTES = [tuple('#' + color for color in row.split()) for row in THEMES]


@lru_cache(maxsize=24)
def coast(w, h, theme):
    """Two vertical samples for each terminal cell, including the distant sun."""
    p = PALETTES[theme]
    horizon = int(h * .68)
    center = round(w * (.61, .38, .52)[theme])
    radius = min(round(h * .228), w // 4)
    pixels = []
    for y in range(h):
        line = []
        for x in range(w):
            u, v = x / w, y / h
            noise = ((37 * x + 123 * y + x * y * 11) % 97) / 97
            if y < horizon:
                color = p[min(7, int(y / horizon * 8 + noise * .32))]
                if (x - center) ** 2 + (y - horizon + radius * .9) ** 2 < radius ** 2:
                    color = p[8]
                elif v < .28 and noise < .018:
                    color = PAPER if x % 4 else p[5]
            else:
                color = p[16 - min(3, int((y - horizon) * 4 / (h - horizon)))]
            edge = abs(u - .53) * 2
            for layer in range(4):
                slope = .65 + .106 * layer - (.31 + .05 * layer) * edge**1.6
                ridge = .058 * sin(15*u + 2.5*layer + theme) + .032 * sin(33*u + layer) + .014 * sin(71*u + theme)
                if v > slope + ridge and (layer > 1 or y < horizon):
                    color = p[9 + layer]
            line.append(color)
        pixels.append(tuple(line))
    return pixels, horizon, center


def landscape(w, h, theme, phase):
    p = PALETTES[theme]
    base, horizon, center = coast(w, h, theme)
    pixels = [list(row) for row in base]
    for y in range(horizon, h):
        shift = round(2 * sin(phase * tau + y * 18))
        for x in range(w):
            if pixels[y][x] not in p[13:17]:
                continue
            wave = sin(phase * tau + y * 57 + x * .49) + .65 * cos(phase * tau - x * .94 + y * 56)
            if abs(x - center + shift) < h * (.09 + .08 * wave) and wave > -.6:
                pixels[y][x] = p[8 if wave > .65 else 6 if wave > .15 else 4]
            elif wave > 1.16:
                pixels[y][x] = p[16 if y > horizon + 1 else 4]
    return pixels
