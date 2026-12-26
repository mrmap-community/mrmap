#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render the mrmap console banner as a compact block wordmark.

The startup banner used to be a large grayscale ASCII dump of the PNG logo
scaled into the character grid, which looks pixelated in the console. This
tool instead draws a small "MR. MAP" wordmark from box-drawing characters
(the "ANSI Shadow" subset), which keeps crisp edges.

The banner is monochrome by default (terminal default colour, no ANSI escape
codes), so it looks right in an interactive terminal and stays clean in
``docker logs`` / CI. Colours from the brand palette can be enabled on demand.

Pure standard library, no third-party dependencies.

Usage
-----
    python3 mrmap_wordmark.py                     # MR. MAP, monochrome, no rule
    python3 mrmap_wordmark.py --color             # brand colours (TTY only)
    python3 mrmap_wordmark.py --rule              # thick block rule under text
    python3 mrmap_wordmark.py --tagline "is ready."
    python3 mrmap_wordmark.py --out banner.txt    # pre-render for the entrypoint

``entrypoint.sh`` ships a pre-rendered ``mrmap_wordmark.txt`` and simply ``cat``s
it, so nothing here runs at container start; this script only regenerates it.
"""
import sys

# Brand palette extracted from frontend/public/mr_map.png.
PALETTE = [(72, 168, 96), (240, 240, 48), (216, 0, 0), (192, 216, 240)]
GREEN = (72, 168, 96)     # brand green: wordmark base colour for --solid
ACCENT = (216, 0, 0)      # brand red: tagline marker / rule accent
MUTED = (150, 165, 180)   # muted blue-grey: tagline text

# "ANSI Shadow" block subset, 6 rows per glyph. Keys are uppercase characters.
FONT = {
    'M': ["███╗   ███╗", "████╗ ████║", "██╔████╔██║",
          "██║╚██╔╝██║", "██║ ╚═╝ ██║", "╚═╝     ╚═╝"],
    'R': ["██████╗ ", "██╔══██╗", "██████╔╝",
          "██╔══██╗", "██║  ██║", "╚═╝  ╚═╝"],
    'A': [" █████╗ ", "██╔══██╗", "███████║",
          "██╔══██║", "██║  ██║", "╚═╝  ╚═╝"],
    'P': ["██████╗ ", "██╔══██╗", "██████╔╝",
          "██╔═══╝ ", "██║     ", "╚═╝     "],
    # A baseline period sits on the bottom row only (half height, left padded
    # so it breathes away from the preceding word).
    '.': ["    ", "    ", "    ", "    ", "    ", "  ██"],
    ' ': ["    ", "    ", "    ", "    ", "    ", "    "],
}


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def ramp(t):
    """Colour from the palette for t in [0, 1), evenly across all brand colours."""
    n = len(PALETTE)
    x = t * n
    i = int(x) % n
    return lerp(PALETTE[i], PALETTE[(i + 1) % n], x - int(x))


def fg(r, g, b):
    return f'\x1b[38;2;{r};{g};{b}m'


RESET = '\x1b[0m'


def truecolor():
    return __import__('os').environ.get('COLORTERM', '') in ('truecolor', '24bit')


def is_tty():
    return sys.stdout.isatty()


def wordmark(text, colored=True, rule=True, tagline=None, color_style='solid'):
    """Return the banner as a string. ``colored=False`` => pure monochrome."""
    text = ''.join(c for c in text if c.upper() in FONT)
    if not text:
        return ''
    rows = [''.join(FONT[c.upper()][r] for c in text) for r in range(6)]
    width = max(len(row) for row in rows)
    rows = [row.ljust(width) for row in rows]
    out = []
    for row in rows:
        line = []
        for x, ch in enumerate(row):
            if ch == ' ':
                line.append(' ')
            elif colored:
                r, g, b = GREEN if color_style == 'solid' else ramp(x / width)
                line.append(f'{fg(r, g, b)}{ch}')
            else:
                line.append(ch)
        out.append(''.join(line) + (RESET if colored else ''))
    if rule:
        if colored:
            seg = max(1, width // len(PALETTE))
            bar = ''.join(fg(*PALETTE[i]) + '█' * (width if i == len(PALETTE) - 1 else seg)
                          for i in range(len(PALETTE)))
            out.append(bar + RESET)
        else:
            out.append('█' * width)
    if tagline:
        if colored:
            out.append(fg(*ACCENT) + '▸ ' + RESET + fg(*MUTED) + tagline + RESET)
        else:
            out.append('> ' + tagline)
    return '\n'.join(out)


def main(argv):
    try:  # clean exit when piped into head/grep etc.
        import signal
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    except (AttributeError, ValueError):
        pass
    text = 'MR. MAP'
    colored = None
    tagline = 'is ready.'
    rule = False          # thick rule is opt-in
    color_style = 'solid'
    out = None
    args = argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a in ('--text', '-t'):
            text = args[i + 1]
            i += 2
        elif a == '--no-color':
            colored = False
            i += 1
        elif a == '--color':
            colored = True
            i += 1
        elif a == '--gradient':
            color_style = 'gradient'
            i += 1
        elif a == '--solid':
            color_style = 'solid'
            i += 1
        elif a == '--color-style':
            color_style = args[i + 1]
            i += 2
        elif a == '--rule':
            rule = True
            i += 1
        elif a == '--no-rule':
            rule = False
            i += 1
        elif a == '--tagline':
            tagline = args[i + 1]
            i += 2
        elif a == '--out':
            out = args[i + 1]
            i += 2
        else:
            text = a
            i += 1
    if colored is None:
        colored = False   # default monochrome; --color opts into truecolour
    txt = wordmark(text, colored=colored, rule=rule, tagline=tagline,
                   color_style=color_style)
    if out:
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write(txt + '\n')
    else:
        print(txt)


if __name__ == '__main__':
    main(sys.argv)
