#!/usr/bin/env python3
import os
import re
import sys
import time
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass, field

VERSION = 12
COLORS = {'system':'777777', 'library':'00758A', 'source':'202020',
          'page':'237A32', 'warning':'A06000', 'error':'C02020', 'info':'606875'}
EXT = r'tex|sty|cls|clo|def|cfg|fd|aux|nav|snm|toc|out|vrb|bbl|bib|ldf|lua|map|enc|tfm|vf|pdf|png|jpe?g|eps|pro|dat|ini|ltx'
PATH = rf'"[^"\n]+"|[^\s()<>\[\]"{{}}]+\.(?:{EXT})'
TOKEN = re.compile(rf'\((?P<file>{PATH})(?=[\s()\[\]<>]|$)|\[\s*(?P<page>\d+)(?=\s|\]|\{{|<)|<(?P<image>[^<>]+\.(?:pdf|png|jpe?g|eps))>|(?P<paren>[()])', re.I)
WARNING = re.compile(r'^(?:(?:LaTeX|Package \S+|Class \S+|pdfTeX|TeX) (?:Font )?Warning\b|(?:Over|Under)full \\[hv]box|Missing character:|pdfTeX warning\b)', re.I)
ERROR = re.compile(r'^(?:!|(?:LaTeX|Package \S+|Class \S+) Error\b|.+?\.[\w]+:\d+:\s)')
SUMMARY = ('Output written on ', 'Transcript written on ', 'No pages of output.')
AUX = {'.aux','.nav','.snm','.toc','.out','.vrb','.map','.enc','.tfm','.vf'}


def logical_lines(stream, width):
    pending = ''
    for raw in stream:
        line = raw.rstrip('\r\n')
        pending += line
        if len(line.encode('utf-8', errors='replace')) < width:
            yield pending
            pending = ''
            continue

        # A long run of structural output need not wait for a short
        # physical line. Emit only a prefix ending at a complete token.
        # Keep diagnostics and unfinished paths intact across wraps.
        head, tail = split_warning_tail(pending)
        if tail:
            yield head
            pending = tail
        if re.match(r'^\s*(?:\(|\)|\[\s*\d+|<)', pending):
            cut = 0
            for m in TOKEN.finditer(pending):
                if m['file'] and m.end() < len(pending):
                    cut = m.end()
                elif m['image'] or m['paren'] == ')':
                    cut = m.end()
                elif m['page'] and m.end() < len(pending):
                    cut = m.end() + 1 if pending[m.end()] == ']' else cut
            if cut:
                yield pending[:cut]
                pending = pending[cut:]
    if pending:
        yield pending


# Box diagnostics have a recognisable end, even when TeX resumes
# printing page and file events on the very same physical line.
BOX_END = re.compile(
    r'^(?:Over|Under)full \\[hv]box\b.*?'
    r'(?:has occurred while \\output is active'
    r'|(?:detected at|in paragraph at|at) lines?\s+\d+(?:--\d+)?)'
    r'(?=\s|[()\[\]<>]|$)', re.I
)
STRUCTURAL_TAIL = re.compile(
    rf'^\s*(?:\[\s*\d+(?=\s|\]|\{{|<)|\((?:{PATH})(?=\s|[()\[\]<>]|$)|\))',
    re.I
)


def split_warning_tail(line):
    match = BOX_END.match(line)
    if match and STRUCTURAL_TAIL.match(line[match.end():]):
        return line[:match.end()], line[match.end():]
    return line, ''


def structural_events(line):
    for m in TOKEN.finditer(line):
        if m['file']:
            yield 'open', m['file'].strip('"')
        elif m['page']:
            yield 'page', int(m['page'])
        elif m['image']:
            yield 'image', m['image']
        else:
            yield m['paren'], None


def lex(lines):
    warning = []
    for line in lines:
        if warning:
            if line.strip() and not WARNING.match(line) and not ERROR.match(line) and (
                re.match(r'^\s*\([\w@.-]+\)\s+', line)
                or (line.startswith((' ', '\t')) and not TOKEN.search(line)
                    and not line.lstrip().startswith(('[]', '...')))
            ):
                warning.append(line.strip())
                continue
            yield 'warning', tuple(warning)
            warning = []
        if WARNING.match(line):
            message, tail = split_warning_tail(line)
            if tail:
                yield 'warning', (message,)
                yield from structural_events(tail)
            else:
                warning = [message]
        elif ERROR.match(line):
            yield 'error', line
            for rest in lines:
                yield 'raw', rest
            return
        elif line.startswith(SUMMARY):
            yield 'summary', line
        elif line.startswith(('This is ', 'Document Class:', 'LaTeX2e ', 'L3 programming layer')):
            yield 'info', line
        elif not re.match(r'^\s*(?:\[\]|\\(?:hbox|vbox|glue)|\.{2,})', line):
            yield from structural_events(line)
    if warning:
        yield 'warning', tuple(warning)


def category(path):
    p = os.path.abspath(path).replace('\\', '/')
    if re.search(r'/(?:texmf(?:-dist|-local)?|texlive)/', p):
        return 'system'
    return 'source' if p.lower().endswith('.tex') else 'library'


def display_path(path):
    if category(path) == 'system':
        return os.path.basename(path)
    return os.path.relpath(os.path.abspath(path))


def ranges(pages):
    groups = []
    for p in pages:
        if groups and p == groups[-1][-1] + 1:
            groups[-1].append(p)
        else:
            groups.append([p])
    return ', '.join(str(g[0]) if len(g)==1 else f'{g[0]}–{g[-1]}' for g in groups)


# Extract only recognised trailing source locations, never arbitrary numbers.
LOCATION = re.compile(
    r'\s+(?:(?:detected\s+at|in\s+paragraph\s+at|on\s+input|at|on)\s+)'
    r'lines?\s+(\d+)(?:\s*--\s*(\d+))?\.?\s*$', re.I
)


def warning_location(msg):
    lines = list(msg)
    for i in range(len(lines) - 1, -1, -1):
        match = LOCATION.search(lines[i])
        if match:
            first, last = match.groups()
            location = 'L' + first
            if last and last != first:
                location += '–' + last
            lines[i] = lines[i][:match.start()].rstrip()
            if not lines[i]:
                del lines[i]
            return location, lines or ['']
    return '', lines


@dataclass
class File:
    path: str
    depth: int
    visible: bool = True
    image: bool = False
    pages: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    children: list = field(default_factory=list)
    closed: bool = False
    warned: bool = False
    streaming: bool = False
    seen_child: bool = False


class Formatter:
    def __init__(self):
        self.stack = []
        self.root = None
        self.verbose = os.environ.get("PRETTYTEX_VERBOSE", os.environ.get("TEXLOG_VERBOSE", "")).lower() in ("1", "true", "yes", "on")
        self.files = self.warnings = 0
        self.pdf_path = None
        self.pdf_size = None
        self.log_path = None
        self.pages = 0
        self.color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ
        self.width = min(110, shutil.get_terminal_size((110, 24)).columns)

    def paint(self, text, kind):
        r, g, b = bytes.fromhex(COLORS[kind])
        return f'\033[38;2;{r};{g};{b}m{text}\033[0m' if self.color else text

    def emit(self, text, kind='info'):
        print(self.paint(text, kind), flush=True)

    def active(self, visible=False):
        return next((f for f in reversed(self.stack)
                     if f is not None and (f.visible or not visible)), None)

    def heading(self, f, hidden=0):
        kind = 'info' if f.image else category(f.path)
        marker, marker_kind = '▸', kind
        if f.closed and not f.image and kind == 'source':
            marker, marker_kind = ('⚠', 'warning') if f.warned else ('✓', 'page')
        elif f.warned:
            marker, marker_kind = '⚠', 'warning'
        indent = '  ' * f.depth
        name = display_path(f.path)
        suffix = f' (+{hidden} hidden import{"s" if hidden != 1 else ""})' if hidden else ''
        label = indent + marker + ' ' + name + suffix
        rendered = indent + self.paint(marker, marker_kind) + ' ' + self.paint(name, kind) + self.paint(suffix, 'system')
        if f.pages:
            pages = '[' + ranges(f.pages) + ']'
            rendered += ' ' * max(2, self.width - len(label) - len(pages))
            rendered += self.paint(pages, 'page')
        print(rendered, flush=True)

    def flush_warnings(self, f):
        counts = Counter(f.warnings)
        width = max(4, max((len(f'×{n}') for n in counts.values()), default=0))
        indent = '  ' * (f.depth + 1)
        entries = [(origin, *warning_location(msg), count)
                   for (origin, msg), count in counts.items()]
        line_width = max(9, max((len(loc) for _, loc, _, _ in entries), default=0))
        for origin, loc, msg, count in entries:
            number = f'×{count}' if count > 1 else ''
            prefix = indent + '⚠ ' + number.rjust(width) + '  ' + loc.rjust(line_width) + '  '
            colored = (self.paint(indent + '⚠ ' + number.rjust(width), 'warning')
                       + '  ' + self.paint(loc.rjust(line_width), 'library') + '  ')
            message = ('[' + display_path(origin) + '] ' if origin else '') + msg[0]
            print(colored + self.paint(message, 'warning'), flush=True)
            for line in msg[1:]:
                self.emit(' ' * len(prefix) + line, 'warning')
        f.warnings.clear()

    def subtree_size(self, f):
        return 1 + sum(self.subtree_size(c) for c in f.children)

    def important(self, f):
        return (category(f.path) != 'system' or f.warned
                or bool(f.warnings or f.pages) or not f.closed
                or any(self.important(c) for c in f.children))

    def render(self, f):
        kept = []
        hidden = 0
        for child in f.children:
            if (not self.verbose and category(f.path) == 'system'
                    and not self.important(child)):
                hidden += self.subtree_size(child)
            else:
                kept.append(child)

        self.heading(f, hidden)
        self.flush_warnings(f)
        for child in kept:
            self.render(child)
        f.children.clear()

    def attach(self, f, parent):
        if parent is None or parent.streaming:
            if parent:
                self.flush_warnings(parent)
            self.render(f)
        else:
            parent.children.append(f)

    def close(self, complete=True):
        if not self.stack:
            return
        f = self.stack.pop()
        if f is None or not f.visible:
            return
        f.closed = complete
        if f.streaming:
            self.flush_warnings(f)
            self.heading(f)
            if f is self.root:
                self.root = None
        else:
            self.attach(f, self.active(visible=True))

    def finish(self, complete=False):
        while self.stack:
            self.close(complete)

    def event(self, kind, value):
        f = self.active()
        parent = self.active(visible=True)
        depth = parent.depth + 1 if parent else 0

        if kind == 'open':
            visible = os.path.splitext(value)[1].lower() not in AUX
            node = File(value, depth, visible)
            self.stack.append(node)
            self.files += int(visible)
            if visible and parent is None:
                self.root = node
                node.streaming = True
                self.heading(node)
            elif visible:
                # A driver that begins by including another local source
                # may be a generated wrapper. Stream that source too.
                if (parent.streaming and not parent.seen_child
                        and not parent.pages and not parent.warned
                        and category(parent.path) == 'source'
                        and category(node.path) == 'source'
                        and os.path.basename(parent.path) == os.path.basename(node.path)):
                    node.streaming = True
                    self.heading(node)
                parent.seen_child = True
                if parent.streaming:
                    self.flush_warnings(parent)

        elif kind == '(':
            self.stack.append(None)

        elif kind == ')':
            self.close()

        elif kind == 'page':
            source = next((x for x in reversed(self.stack)
                           if x and x.visible and category(x.path) == 'source'), None)
            if source:
                source.pages.append(value)

        elif kind == 'warning':
            self.warnings += 1
            if parent:
                origin = f.path if f is not parent else None
                parent.warned = True
                parent.warnings.append((origin, value))
            else:
                self.emit('\n'.join(value), 'warning')

        elif kind == 'image':
            self.attach(File(value, depth, image=True, closed=True), parent)

        elif kind == 'error':
            self.finish()
            if f:
                self.emit('Error in ' + f.path, 'error')
            self.emit(value, 'error')

        elif kind == 'raw':
            if value.startswith(SUMMARY):
                self.summary(value)
            else:
                self.emit(value, 'error')

        elif kind == 'summary':
            self.finish(complete=True)
            self.summary(value)

        elif kind == 'info':
            self.emit(value)


    def summary(self, line):
        match = re.fullmatch(
            r'Output written on (.+) \((\d+) pages?, (\d+) bytes\)\.',
            line
        )
        if match:
            self.pdf_path = match[1]
            self.pages = int(match[2])
            self.pdf_size = int(match[3])
        elif line.startswith('Transcript written on '):
            self.log_path = line[len('Transcript written on '):].removesuffix('.')
        elif line == 'No pages of output.':
            self.pages = 0
        else:
            self.emit(line)

    def report(self, status, elapsed):
        separator = '─' * self.width
        self.emit(separator, 'system')
        self.emit('✗ Compilation failed' if status else '✓ Compilation successful',
                  'error' if status else 'page')
        minutes, seconds = divmod(round(elapsed * 100), 6000)
        duration = f'{minutes} min {seconds / 100:.2f} s' if minutes else f'{seconds / 100:.2f} s'
        items = [
            self.paint(f'{self.pages} pages', 'page'),
            self.paint(f'{self.files} imports', 'source'),
            self.paint(f'{self.warnings} warnings', 'warning' if self.warnings else 'page'),
            self.paint(duration, 'source'),
        ]
        print(self.paint(' · ', 'system').join(items), flush=True)
        if self.pdf_path:
            size = self.pdf_size
            if size >= 1024**2:
                size = f'{size / 1024**2:.2f} MiB'
            elif size >= 1024:
                size = f'{size / 1024:.2f} KiB'
            else:
                size = f'{size} bytes'
            self.emit(f'PDF : {self.pdf_path} ({size})', 'source')
        if self.log_path:
            self.emit(f'Log : {self.log_path}', 'info')
        self.emit(separator, 'system')


def main(argv):
    if argv == ['--version']:
        print(f'prettytex {VERSION}')
        return 0
    if not argv:
        print('Usage: prettytex.py ENGINE [arguments ...]', file=sys.stderr)
        return 2
    if any(a in ('--version', '-version', '--help', '-help') for a in argv[1:]):
        return subprocess.call(argv)
    env = os.environ.copy()
    env.setdefault('max_print_line', '1000')
    fmt = Formatter()
    start = time.monotonic()
    fmt.emit(f'>>> prettytex {VERSION}')
    try:
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, errors='replace', env=env) as proc:
            for kind, value in lex(iter(logical_lines(proc.stdout, int(env['max_print_line'])))):
                fmt.event(kind, value)
            fmt.finish()
            status = proc.wait()
    except (OSError, ValueError) as exc:
        print(f'prettytex: {exc}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    fmt.report(status, time.monotonic() - start)
    return status if status >= 0 else 128-status


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
