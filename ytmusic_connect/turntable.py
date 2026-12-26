"""Square pixels, sampled two per terminal cell. Geometry is in deck-height units."""
from functools import lru_cache
from math import acos, atan2, cos, dist, hypot, sin, tau

from .artwork import mix

CENTER = (.465, .5)
PIVOT = (1.035, .145)
ARM_LENGTH = .626
RADIUS = .45
LABEL_RADIUS = .168
WIDTH = 1.14
STEEL = '#d8dfe4'
DARK = '#080a11'


def stylus(progress):
    """Intersect the target groove with the fixed-length arm's circular path."""
    radius = .416 - .201 * min(1., max(0., progress))
    gap = dist(CENTER, PIVOT)
    angle = atan2(CENTER[1]-PIVOT[1], CENTER[0]-PIVOT[0])
    angle -= acos((gap*gap + ARM_LENGTH**2 - radius**2) / (2 * gap * ARM_LENGTH))
    return PIVOT[0] + ARM_LENGTH*cos(angle), PIVOT[1] + ARM_LENGTH*sin(angle)


@lru_cache(maxsize=12)
def tones(accent):
    light = mix('#a1b2ce', accent, .18)
    vinyl = [mix('#070910', light, (i/63)**1.25 * .78) for i in range(64)]
    enamel = [mix('#171a26', accent, .09 + .24 * i/15) for i in range(16)]
    return vinyl, enamel


@lru_cache(maxsize=8)
def geometry(side):
    """Cache the fixed deck and groove coordinates, not complete animation frames."""
    grid = []
    for y in range(side):
        row = []
        for x in range(round(WIDTH * side)):
            u, v = (x + .5) / side, (y + .5) / side
            dx, dy = u-CENTER[0], v-CENTER[1]
            r = hypot(dx, dy)
            angle = atan2(dy, dx)
            # Keep fine grooves sampled above two pixels per period on small decks.
            groove = cos(tau * r * min(28, side/2.5) * (1 - .18*r))
            row.append((u, v, r, angle, groove))
        grid.append(row)
    return grid


def platter(side, cover, phase):
    """The label rotates clockwise. The light source stays above the platter."""
    vinyl, enamel = tones(cover.accent)
    result = []
    rotation = phase * tau
    gleam = .045 * sin(rotation)
    for row in geometry(side):
        line = []
        for u, v, r, angle, groove in row:
            if r > RADIUS:
                color = enamel[round((1 - .52*u/WIDTH - .48*v) * 15)]
                if r < RADIUS + .016:
                    color = vinyl[26 if v < .5 else 0]
                if u > .966 and .835 < v < .938 and u < 1.092:
                    color = DARK if abs(v-.887) > .025 else cover.accent
                if .995 < u < 1.063 and .42 < v < .74:
                    color = STEEL if .603 < v < .63 else enamel[0]
            elif r > .429:
                color = vinyl[2 if r < .443 else 18]
            elif r > .196:
                # Broad grazing light plus a narrow highlight, with contrasting bands.
                shine = abs(cos(angle + 1.03 - gleam))
                light = .12 + .64 * shine**7 + .13 * abs(sin(angle + .92))**15
                glow = .08 * cos(3 * (angle - rotation))
                level = 4 + 25 * light + (2 + 5*light) * groove + 9 * glow
                if abs(r - .328) < .006 or abs(r - .247) < .005:
                    level *= .42
                color = vinyl[max(0, min(63, round(2*level)))]
            elif r > LABEL_RADIUS:
                color = vinyl[22 if r < LABEL_RADIUS + .009 else 2]
            elif r <= max(.021, .78/side):
                color = STEEL
            else:
                scale = .5 * r / LABEL_RADIUS
                color = cover.sample(.5 + scale*cos(angle-rotation), .5 + scale*sin(angle-rotation))
            line.append(color)
        result.append(line)
    return result


def arm(side, progress):
    """Sparse overlay in pixel coordinates. Pausing freezes the stylus in the groove."""
    tx, ty = stylus(progress)
    px, py = PIVOT
    ux, uy = (tx-px)/ARM_LENGTH, (ty-py)/ARM_LENGTH
    width = max(.013, .56/side)
    overlay = {}
    for y in range(int(.82 * side)):
        for x in range(int(.53 * side), round(WIDTH * side)):
            dx, dy = (x+.5)/side-px, (y+.5)/side-py
            along, cross = dx*ux + dy*uy, dy*ux - dx*uy
            pivot = hypot(dx, dy)
            color = None
            if pivot < .084:
                color = DARK if pivot > .063 else '#626879' if pivot > .04 else STEEL
            elif -.13 < along < -.07 and abs(cross) < max(width, .037):
                color = '#838991'
            elif .538 <= along <= ARM_LENGTH + width and abs(cross) < max(.035, width):
                color = 'accent' if along >= .582 else '#666c7b'
            elif 0 <= along < .557:
                if abs(cross) <= width:
                    color = '#a1a5b2' if cross < -width*.4 else '#fffbef'
                elif -width*2.7 < cross < width*1.65:
                    color = DARK
            if color:
                overlay[x, y] = color
    return overlay


def render(side, cover, phase, progress):
    pixels = platter(side, cover, phase)
    for (x, y), color in arm(side, progress).items():
        pixels[y][x] = cover.accent if color == 'accent' else color
    return pixels
