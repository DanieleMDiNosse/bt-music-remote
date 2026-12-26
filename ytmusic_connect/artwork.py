"""Fallback prints and bounded, optional cover decoding for the connected player."""
from collections import Counter
from colorsys import rgb_to_hsv
from dataclasses import dataclass
from functools import cached_property, lru_cache
from math import hypot, sin
import os
from pathlib import Path
import shutil
import subprocess
from time import monotonic
from urllib.parse import urlsplit

import requests

from .config import default_config_path
from .media import is_youtube_video_id
from .ytmusic import MusicItem

SIZE = 64
INK = '#0e101b'


def rgb(code):
    return tuple(bytes.fromhex(code[1:]))


def mix(a, b, weight):
    return '#' + bytes(round(x + weight * (y - x)) for x, y in zip(rgb(a), rgb(b))).hex()


def luminance(code):
    vals = [v / 255 for v in rgb(code)]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in vals]
    return sum(k * v for k, v in zip((.2126, .7152, .0722), linear))


@dataclass(frozen=True)
class Sleeve:
    pixels: tuple[tuple[str, ...], ...]

    @cached_property
    def accent(self):
        # Group near-identical colors from photos. Favor large, vivid regions over
        # neutral borders and tiny highlights, then ensure contrast on dark ink.
        groups = Counter()
        for row in self.pixels:
            for code in row:
                groups[tuple(v // 32 for v in rgb(code))] += 1

        def weight(group):
            _, saturation, value = rgb_to_hsv(*[v / 7 for v in group])
            return groups[group] ** .5 * (.04 + saturation) * (.1 + value)

        best = max(groups, key=weight)
        color = '#' + bytes(32 * k + 16 for k in best).hex()
        for step in range(11):
            tint = mix(color, '#fffaf1', step / 10)
            if (luminance(tint) + .05) / (luminance(INK) + .05) >= 5.5:
                return tint
        return '#fffaf1'

    def sample(self, u, v):
        size = len(self.pixels)
        return self.pixels[min(size - 1, max(0, int(v*size)))][min(size - 1, max(0, int(u*size)))]

    def scaled(self, size):
        return [[self.sample((x+.5)/size, (y+.5)/size) for x in range(size)] for y in range(size)]


# Dark ink, saturated print, highlight paper and secondary ink.
PRINTS = (
    ('#381933', '#ff754c', '#ffe8ac', '#b3384f'),
    ('#0b3553', '#35dbbf', '#dbffee', '#11768e'),
    ('#261645', '#b67bff', '#fff2b0', '#6a3bd1'),
    ('#43254b', '#f694b8', '#fff4da', '#a9467e'),
    ('#222339', '#fadc54', '#fff9da', '#cc583d'),
    ('#123759', '#62b8ff', '#f4fac6', '#1d6492'),
    ('#053f41', '#77dc81', '#f1ef9a', '#179473'),
    ('#55211c', '#ff915e', '#fbead0', '#b74a37'),
    ('#272340', '#9386ff', '#ebe3ff', '#5038ad'),
    ('#173525', '#badc59', '#f7f6d5', '#379569'),
)


@lru_cache(maxsize=10)
def fallback_sleeve(index: int) -> Sleeve:
    """Ten small screen prints; the record and the library use the same pixels."""
    ink, paint, paper, shade = PRINTS[index]

    def pixel(x, y):
        u, v = (x + .5)/SIZE, (y + .5)/SIZE
        if index == 0:  # Setting sun above a cut-paper ridge.
            if v > .62 + .12*sin(u*6) + .04*sin(u*19):
                return ink if v > .76 - .09*sin(u*7) else shade
            return paper if hypot(u-.62, v-.42) < .23 else paint
        if index == 1:
            return (ink, shade, paint, paint, paper)[int((v + .1*sin(u*8 + v*3))*11) % 5]
        if index == 2:
            return paper if hypot(u-.36, v-.39) < .15 else (ink if .7 < (u+v) % .9 else paint)
        if index == 3:
            if hypot(u-.5, v-.49) < .34:
                return paper if hypot(u-.65, v-.42) > .27 else shade
            return paint
        if index == 4:
            return (paint, ink, shade, paint, paper)[(x//10 + (y//27)*2) % 5]
        if index == 5:
            return (paper, shade, paint, paint, ink)[int(hypot(u-.22, v-.62)*21) % 5]
        if index == 6:
            return paint if v < .6+.22*sin(u*7) else (paper if v < .67+.22*sin(u*7) else ink)
        if index == 7:
            return (ink, shade, paint, paper)[int(max(abs(u-.4), abs(v-.6))*12) % 4]
        if index == 8:
            return paint if abs(v - .49 - .2*sin(10*u)) > .13 else (ink if u < .5 else paper)
        return (paint, ink, paper, shade)[(x//16 + y//16) % 4]

    return Sleeve(tuple(tuple(pixel(x, y) for x in range(SIZE)) for y in range(SIZE)))


def load_sleeve(path: Path, *, size: int = SIZE) -> Sleeve:
    """Decode only a local PNG/JPEG, without passing a path to magick."""
    limit = 12 * 1024 * 1024
    try:
        if not path.is_file():
            raise ValueError('Cover must be a local image file.')
        with path.open('rb') as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise ValueError('Cannot read the selected cover.') from None
    if len(data) > limit:
        raise ValueError('Cover exceeds the 12 MiB limit.')
    return decode_sleeve(data, size=size)


def decode_sleeve(data: bytes, *, size: int = SIZE) -> Sleeve:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        fmt = 'png'
    elif data.startswith(b'\xff\xd8\xff'):
        fmt = 'jpeg'
    else:
        raise ValueError('Choose a PNG or JPEG cover.')
    target_size = max(1, min(512, int(size)))
    dims = f'{target_size}x{target_size}'
    try:
        output = subprocess.run(
            ['magick', '-limit', 'memory', '64MiB', '-limit', 'map', '64MiB', '-limit', 'disk', '0',
             '-limit', 'width', '8192', '-limit', 'height', '8192', f'{fmt}:-[0]', '-auto-orient',
             '-resize', dims+'^', '-gravity', 'center', '-extent', dims, '-background', INK,
             '-alpha', 'remove', '-colorspace', 'sRGB', '-depth', '8', 'rgb:-'],
            input=data, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=5, check=True,
        ).stdout
    except FileNotFoundError:
        raise ValueError('Custom covers require ImageMagick 7 (magick).') from None
    except (OSError, subprocess.SubprocessError):
        raise ValueError('Cover could not be decoded within the image limits.') from None
    if len(output) != target_size * target_size * 3:
        raise ValueError('Unexpected cover dimensions.')
    pixels = ['#' + output[i:i+3].hex() for i in range(0, len(output), 3)]
    return Sleeve(tuple(tuple(pixels[j:j+target_size]) for j in range(0, len(pixels), target_size)))


def public_image(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == 'https' and parts.netloc in {
        'i.ytimg.com',
        'lh3.googleusercontent.com',
        'lh3.google.com',
        'yt3.ggpht.com',
        'yt3.googleusercontent.com',
    }


def _download(url: str) -> bytes | None:
    """Use a fresh anonymous session, never the signed-in library client."""
    if not public_image(url):
        return None
    limit = 2 * 1024 * 1024
    deadline = monotonic() + 6
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(url, timeout=(2, 3), stream=True, allow_redirects=False) as response:
                if response.status_code != 200 or int(response.headers.get('Content-Length', 0)) > limit:
                    return None
                data = bytearray()
                for block in response.iter_content(32768):
                    if len(data) + len(block) > limit or monotonic() > deadline:
                        return None
                    data.extend(block)
                return bytes(data)
    except (OSError, ValueError):
        return None


def load_track_cover(item: MusicItem, *, size: int = SIZE) -> Sleeve | None:
    """Called in a worker only after Android has confirmed a catalogue track."""
    key = item.video_id
    if not is_youtube_video_id(key) or not shutil.which('magick'):
        return None
    directory = default_config_path().parent / 'covers'
    for suffix in ('png', 'jpg', 'jpeg'):
        path = directory / f'{key}.{suffix}'
        if path.is_file():
            return load_sleeve(path, size=size)
    if os.environ.get('YTMUSIC_CONNECT_OFFLINE_ART') == '1':
        return None
    fallback_url = f'https://i.ytimg.com/vi/{key}/hqdefault.jpg'
    candidates = [item.thumbnail_url, fallback_url] if item.thumbnail_url and item.thumbnail_url != fallback_url else [fallback_url]
    for url in candidates:
        if not public_image(url):
            continue
        data = _download(url)
        if not data:
            continue
        try:
            return decode_sleeve(data, size=size)
        except ValueError:
            continue
    return None
