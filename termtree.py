#!/usr/bin/env python3
"""termtree — ASCII disk usage visualizer with truecolor heat gradient.

TreeSize-inspired CLI tool. Shows what takes space: tree with gradient bars,
file-type clustering, and a squarified ASCII treemap. Stdlib only.

Homepage: https://github.com/daniellauding/termtree
License:  MIT
"""
from __future__ import annotations
import os
import sys
import argparse
from collections import defaultdict

__version__ = "0.2.0"

UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
BLOCKS = ' ▏▎▍▌▋▊▉█'

# 24-bit truecolor heat stops: cool blue → cyan → green → yellow → orange → red
HEAT_STOPS = [
    (0.00, (70, 90, 130)),
    (0.05, (80, 180, 220)),
    (0.15, (120, 220, 130)),
    (0.30, (240, 220, 90)),
    (0.55, (245, 160, 60)),
    (1.00, (240, 80, 80)),
]

RESET = '\033[0m'
BOLD = '\033[1m'
DIM = '\033[2m'

USE_COLOR = True
USE_TRUECOLOR = True


def supports_truecolor():
    return os.environ.get('COLORTERM', '').lower() in ('truecolor', '24bit')


def rgb(r, g, b):
    if not USE_COLOR:
        return ''
    if USE_TRUECOLOR:
        return f'\033[38;2;{r};{g};{b}m'
    # 256-color approximation
    idx = 16 + 36 * (r * 5 // 255) + 6 * (g * 5 // 255) + (b * 5 // 255)
    return f'\033[38;5;{idx}m'


def reset():
    return RESET if USE_COLOR else ''


def bold():
    return BOLD if USE_COLOR else ''


def dim():
    return DIM if USE_COLOR else ''


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def heat_rgb(pct):
    """Smooth heat-gradient color for value in [0,1]."""
    pct = max(0.0, min(1.0, pct))
    for i in range(len(HEAT_STOPS) - 1):
        p0, c0 = HEAT_STOPS[i]
        p1, c1 = HEAT_STOPS[i + 1]
        if pct <= p1:
            t = (pct - p0) / (p1 - p0) if p1 > p0 else 0
            return _lerp(c0, c1, t)
    return HEAT_STOPS[-1][1]


def heat(pct):
    r, g, b = heat_rgb(pct)
    return rgb(r, g, b)


def fmt_size(n):
    f, i = float(n), 0
    while f >= 1024 and i < len(UNITS) - 1:
        f /= 1024
        i += 1
    if i == 0:
        return f"{int(f)} {UNITS[i]}"
    return f"{f:.1f} {UNITS[i]}"


def gradient_bar(pct, width=20):
    """Bar with cold→hot gradient across filled cells."""
    pct = max(0.0, min(1.0, pct))
    filled = pct * width
    full = int(filled)
    parts = []
    for i in range(full):
        # Position in 0..1 across the FULL bar (so a 100% bar shows full rainbow)
        cell_pct = (i + 1) / width
        r, g, b = heat_rgb(cell_pct)
        parts.append(f"{rgb(r, g, b)}█")
    rendered = full
    if full < width:
        idx = int((filled - full) * 8)
        if idx > 0:
            cell_pct = (full + 1) / width
            r, g, b = heat_rgb(cell_pct)
            parts.append(f"{rgb(r, g, b)}{BLOCKS[idx]}")
            rendered += 1
    if USE_COLOR:
        parts.append(RESET)
    parts.append(' ' * (width - rendered))
    return ''.join(parts)


def icon(node):
    if not node.is_dir:
        return '  '
    n = node.name
    if n.endswith('.app'):
        return '📱'
    if n.endswith('.framework'):
        return '⚙️ '
    if n.endswith('.bundle'):
        return '📦'
    if n.startswith('.'):
        return '🔒'
    return '📁'


class Node:
    __slots__ = ('name', 'path', 'size', 'is_dir', 'children', 'file_count')

    def __init__(self, name, path, is_dir):
        self.name, self.path, self.is_dir = name, path, is_dir
        self.size = 0
        self.children = []
        self.file_count = 0


def _file_bytes(st, apparent):
    """Bytes the file actually occupies (default: physical via st_blocks).
    For sparse files (Docker.raw, VM images, time machine bundles) physical can
    be vastly smaller than logical. `apparent=True` returns logical size like
    `du --apparent-size` / `ls -l`."""
    if apparent:
        return st.st_size
    blocks = getattr(st, 'st_blocks', None)
    if blocks is None:  # non-POSIX
        return st.st_size
    return blocks * 512


def scan(root_path, follow_symlinks=False, on_progress=None, apparent=False):
    ext_stats = defaultdict(lambda: [0, 0])  # ext -> [size, count]
    counter = [0]

    def _scan(path, name, is_link):
        if is_link and not follow_symlinks:
            try:
                st = os.lstat(path)
            except OSError:
                return None
            n = Node(name, path, False)
            n.size = _file_bytes(st, apparent)
            n.file_count = 1
            return n
        try:
            is_dir = os.path.isdir(path)
        except OSError:
            return None

        if is_dir:
            n = Node(name, path, True)
            try:
                with os.scandir(path) as it:
                    entries = list(it)
            except (PermissionError, OSError):
                return n
            # Opaque bundles: sum content, don't show internals (keeps macOS sane)
            opaque = name.endswith(('.app', '.framework', '.bundle'))
            for entry in entries:
                try:
                    is_l = entry.is_symlink()
                except OSError:
                    is_l = False
                child = _scan(entry.path, entry.name, is_l)
                if child:
                    n.size += child.size
                    n.file_count += child.file_count
                    if not opaque:
                        n.children.append(child)
            return n
        else:
            try:
                st = os.lstat(path) if is_link else os.stat(path)
            except OSError:
                return None
            n = Node(name, path, False)
            n.size = _file_bytes(st, apparent)
            n.file_count = 1
            ext = os.path.splitext(name)[1].lower() or '(no ext)'
            ext_stats[ext][0] += n.size
            ext_stats[ext][1] += 1
            counter[0] += 1
            if on_progress and counter[0] % 5000 == 0:
                on_progress(counter[0])
            return n

    abs_path = os.path.abspath(root_path)
    name = os.path.basename(abs_path) or abs_path
    return _scan(abs_path, name, os.path.islink(abs_path)), ext_stats


def disk_context(path):
    """Return (total, used, free) bytes for the filesystem containing path."""
    try:
        fs = os.statvfs(path)
    except OSError:
        return None
    total = fs.f_blocks * fs.f_frsize
    free = fs.f_bavail * fs.f_frsize
    used = total - free
    return total, used, free


BANNER = [
    "████████╗███████╗██████╗ ███╗   ███╗████████╗██████╗ ███████╗███████╗",
    "╚══██╔══╝██╔════╝██╔══██╗████╗ ████║╚══██╔══╝██╔══██╗██╔════╝██╔════╝",
    "   ██║   █████╗  ██████╔╝██╔████╔██║   ██║   ██████╔╝█████╗  █████╗  ",
    "   ██║   ██╔══╝  ██╔══██╗██║╚██╔╝██║   ██║   ██╔══██╗██╔══╝  ██╔══╝  ",
    "   ██║   ███████╗██║  ██║██║ ╚═╝ ██║   ██║   ██║  ██║███████╗███████╗",
    "   ╚═╝   ╚══════╝╚═╝  ╚═╝╚═╝     ╚═╝   ╚═╝   ╚═╝  ╚═╝╚══════╝╚══════╝",
]


def print_banner(path, size, count, disk_info=None, apparent=False):
    """Rainbow gradient banner + powerline-style breadcrumb."""
    if USE_COLOR:
        width = len(BANNER[0])
        for line in BANNER:
            out = []
            last = ''
            for i, ch in enumerate(line):
                if ch == ' ':
                    out.append(' ')
                    continue
                pos = i / max(1, width - 1)
                r, g, b = heat_rgb(pos)
                color = rgb(r, g, b)
                if color != last:
                    out.append(color)
                    last = color
                out.append(ch)
            out.append(RESET)
            print(''.join(out))
    else:
        for line in BANNER:
            print(line)
    r1, g1, b1 = heat_rgb(0.05)
    r2, g2, b2 = heat_rgb(0.55)
    sep = f"{rgb(180, 180, 200)} ▸ {reset()}"
    mode = 'apparent' if apparent else 'on-disk'
    crumb = (f"{bold()}{rgb(r1, g1, b1)}termtree{reset()}"
             f"{sep}{rgb(r2, g2, b2)}{path}{reset()}"
             f"{sep}{bold()}{fmt_size(size)}{reset()}"
             f"{dim()} · {count:,} files · {mode}{reset()}")
    print(crumb)
    if disk_info:
        total, used, free = disk_info
        pct_of_disk = (size / total) if total else 0
        disk_pct = (used / total) if total else 0
        ph = heat(disk_pct)
        scan_pct_color = heat(min(1.0, pct_of_disk * 2))  # amplify so 50% looks hot
        print(f"{dim()}  Volume: {reset()}"
              f"{ph}{fmt_size(used)} used{reset()}"
              f"{dim()} / {fmt_size(total)} total · {fmt_size(free)} free "
              f"({disk_pct * 100:.0f}% full){reset()}"
              f"  {dim()}·{reset()}  "
              f"{scan_pct_color}this scan = {pct_of_disk * 100:.1f}% of volume{reset()}")
    print()


def print_tree(root, max_depth=2, top_n=10):
    total = root.size or 1
    label = f"  {'BAR':<18}   {'%':>5}    {'SIZE':>9}     NAME"
    print(f"{bold()}{label}{reset()}")
    print(f"{dim()}{'─' * 78}{reset()}")
    _walk(root, total, max_depth, top_n, '', 0)


def _walk(node, total, max_depth, top_n, prefix, depth):
    if not node.is_dir or depth >= max_depth:
        return
    children = sorted(node.children, key=lambda c: c.size, reverse=True)
    rest = []
    if top_n and len(children) > top_n:
        rest = children[top_n:]
        children = children[:top_n]
    n_lines = len(children) + (1 if rest else 0)
    for i, c in enumerate(children):
        is_last = (i == n_lines - 1)
        connector = '└── ' if is_last else '├── '
        pct = c.size / total if total else 0
        h = heat(pct)
        size_s = fmt_size(c.size)
        print(f"{dim()}{prefix}{connector}{reset()}"
              f"{gradient_bar(pct, 18)} "
              f"{h}{pct * 100:5.1f}%{reset()} "
              f"{size_s:>9} {icon(c)} {c.name}")
        if c.is_dir:
            ext = '    ' if is_last else '│   '
            _walk(c, total, max_depth, top_n, prefix + ext, depth + 1)
    if rest:
        rest_size = sum(c.size for c in rest)
        rest_count = sum(c.file_count for c in rest)
        pct = rest_size / total if total else 0
        h = heat(pct)
        print(f"{dim()}{prefix}└── {reset()}"
              f"{gradient_bar(pct, 18)} "
              f"{h}{pct * 100:5.1f}%{reset()} "
              f"{fmt_size(rest_size):>9} {dim()}… {len(rest)} more "
              f"({rest_count:,} files){reset()}")


def print_extensions(ext_stats, total, top_n=15):
    if not ext_stats:
        return
    items = sorted(ext_stats.items(), key=lambda kv: kv[1][0], reverse=True)[:top_n]
    print(f"\n{bold()}File types{reset()}")
    print(f"{dim()}{'─' * 78}{reset()}")
    for ext, (size, count) in items:
        pct = size / total if total else 0
        h = heat(pct)
        print(f"  {gradient_bar(pct, 22)} "
              f"{h}{pct * 100:5.1f}%{reset()} "
              f"{fmt_size(size):>9} {count:>8,}× {ext}")


def squarify(sizes, x, y, w, h):
    """Squarified treemap layout. Returns list of (x,y,w,h) per input index."""
    n = len(sizes)
    boxes = [None] * n
    if not sizes or w <= 0 or h <= 0:
        return boxes
    total = sum(sizes)
    if total <= 0:
        return boxes
    norm = [s * w * h / total for s in sizes]
    indices = sorted(range(n), key=lambda i: -sizes[i])

    def worst(row, side):
        if not row or side <= 0:
            return float('inf')
        s = sum(row)
        if s <= 0:
            return float('inf')
        rmax, rmin = max(row), min(row)
        return max(side * side * rmax / (s * s), s * s / (side * side * rmin))

    def layout(idx_list, x, y, w, h):
        if not idx_list or w <= 0.01 or h <= 0.01:
            return
        if len(idx_list) == 1:
            boxes[idx_list[0]] = (x, y, w, h)
            return
        rest = list(idx_list)
        # Char cells are ~2:1 tall:wide → scale h by 2 for visual squareness
        side = min(w, h * 2.0)
        row = []
        row_idx = []
        while rest:
            new_row = row + [norm[rest[0]]]
            if not row or worst(new_row, side) <= worst(row, side):
                row = new_row
                row_idx.append(rest.pop(0))
            else:
                break
        rs = sum(row)
        if w >= h * 2.0:
            rw = rs / h
            off = 0
            for ri, sv in zip(row_idx, row):
                bh = sv / rw if rw > 0 else 0
                boxes[ri] = (x, y + off, rw, bh)
                off += bh
            layout(rest, x + rw, y, w - rw, h)
        else:
            rh = rs / w
            off = 0
            for ri, sv in zip(row_idx, row):
                bw = sv / rh if rh > 0 else 0
                boxes[ri] = (x + off, y, bw, rh)
                off += bw
            layout(rest, x, y + rh, w, h - rh)

    layout(indices, float(x), float(y), float(w), float(h))
    return boxes


def render_treemap(node, width=78, height=20):
    children = sorted([c for c in node.children if c.size > 0],
                      key=lambda c: c.size, reverse=True)
    if not children:
        return
    raw = squarify([c.size for c in children], 0, 0, width, height)
    grid = [[(' ', '')] * width for _ in range(height)]

    for idx, b in enumerate(raw):
        if b is None:
            continue
        bx, by, bw, bh = b
        x1, y1 = int(round(bx)), int(round(by))
        x2 = min(int(round(bx + bw)), width)
        y2 = min(int(round(by + bh)), height)
        if x2 - x1 < 2 or y2 - y1 < 1:
            continue
        c = children[idx]
        pct = c.size / node.size if node.size else 0
        color = heat(pct)
        for x in range(x1, x2):
            grid[y1][x] = ('─', color)
            grid[y2 - 1][x] = ('─', color)
        for y in range(y1, y2):
            grid[y][x1] = ('│', color)
            grid[y][x2 - 1] = ('│', color)
        grid[y1][x1] = ('┌', color)
        grid[y1][x2 - 1] = ('┐', color)
        grid[y2 - 1][x1] = ('└', color)
        grid[y2 - 1][x2 - 1] = ('┘', color)

        inner_w = x2 - x1 - 2
        if inner_w >= 3 and y2 - y1 >= 3:
            name = c.name
            if len(name) > inner_w:
                name = name[:inner_w - 1] + '…'
            label_color = color + (BOLD if USE_COLOR else '')
            for i, ch in enumerate(name):
                grid[y1 + 1][x1 + 1 + i] = (ch, label_color)
            if y2 - y1 >= 4:
                lab = f"{fmt_size(c.size)} {pct * 100:.0f}%"
                if len(lab) > inner_w:
                    lab = f"{pct * 100:.0f}%"
                for i, ch in enumerate(lab[:inner_w]):
                    grid[y1 + 2][x1 + 1 + i] = (ch, color)

    print(f"\n{bold()}Treemap{reset()} {dim()}(squarified, color = heat by size){reset()}")
    for row in grid:
        out, last = [], ''
        for ch, c in row:
            if c != last:
                if last:
                    out.append(RESET if USE_COLOR else '')
                out.append(c)
                last = c
            out.append(ch)
        if last:
            out.append(RESET if USE_COLOR else '')
        print(''.join(out))


def main():
    global USE_COLOR, USE_TRUECOLOR
    p = argparse.ArgumentParser(
        prog='termtree',
        description="ASCII disk usage visualizer with truecolor heat gradient.",
    )
    p.add_argument('path', nargs='?', default='.', help="directory (default: .)")
    p.add_argument('-d', '--depth', type=int, default=2, help="tree depth (default: 2)")
    p.add_argument('-n', '--top', type=int, default=10, help="top-N per level (default: 10)")
    p.add_argument('-w', '--width', type=int, default=78, help="treemap width")
    p.add_argument('--height', type=int, default=20, help="treemap height")
    p.add_argument('--no-banner', action='store_true', help="hide ASCII banner")
    p.add_argument('--no-tree', action='store_true')
    p.add_argument('--no-treemap', action='store_true')
    p.add_argument('--no-types', action='store_true')
    p.add_argument('--no-color', action='store_true')
    p.add_argument('-L', '--follow-symlinks', action='store_true')
    p.add_argument('--apparent', action='store_true',
                   help="report logical file size (st_size) instead of allocated "
                        "on-disk blocks. Default is `du`-style allocated bytes — "
                        "important for sparse files like Docker.raw which can show "
                        "100s of GB logical but actually use a fraction.")
    p.add_argument('-V', '--version', action='version', version=f'%(prog)s {__version__}')
    args = p.parse_args()

    if args.no_color or not sys.stdout.isatty():
        USE_COLOR = False
    USE_TRUECOLOR = USE_COLOR and supports_truecolor()

    path = os.path.expanduser(args.path)
    if not os.path.exists(path):
        print(f"error: path not found: {path}", file=sys.stderr)
        return 1

    show_progress = sys.stderr.isatty()
    if show_progress:
        print(f"Scanning {path}…", file=sys.stderr, end='', flush=True)

    def progress(c):
        if show_progress:
            print(f"\rScanning {path}… {c:,} files", file=sys.stderr, end='', flush=True)

    root, ext_stats = scan(path, follow_symlinks=args.follow_symlinks,
                           on_progress=progress, apparent=args.apparent)
    if show_progress:
        print(f"\r{' ' * (len(path) + 40)}\r", file=sys.stderr, end='', flush=True)

    if not root:
        print("error: scan failed", file=sys.stderr)
        return 1

    disk_info = disk_context(path)
    if not args.no_banner:
        print_banner(path, root.size, root.file_count, disk_info=disk_info, apparent=args.apparent)
    else:
        mode = 'apparent' if args.apparent else 'on-disk'
        print(f"{bold()}{path}{reset()}  {fmt_size(root.size)} · {root.file_count:,} files · {mode}\n")

    if not args.no_tree:
        print_tree(root, max_depth=args.depth, top_n=args.top)
    if not args.no_types:
        print_extensions(ext_stats, root.size or 1)
    if not args.no_treemap and root.is_dir:
        render_treemap(root, width=args.width, height=args.height)
    return 0


if __name__ == '__main__':
    sys.exit(main())
