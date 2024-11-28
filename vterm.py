#!/usr/bin/env python

import sys, os, types, collections, signal, termios

cfg = types.SimpleNamespace()
cfg.COLS, cfg.ROWS = 128, 48
cfg.SCROLLBACK = 100
cfg.CWIDTH, cfg.CHEIGHT = 8, 16
cfg.CXSHIFT, cfg.CYSHIFT = 0, 0
cfg.HMARGIN, cfg.VMARGIN = 3, 0
cfg.BIDIR = True

verbose = '-v' in sys.argv
quiet = '-q' in sys.argv
gui_only = '-g' in sys.argv
shell_only = '-s' in sys.argv
if shell_only:
    try:
        pty = sys.argv[sys.argv.index('-s') + 1]
    except IndexError:
        print("Shell-only mode needs an explicit pty device", file=sys.stderr)
        exit(1)
if gui_only and shell_only:
    print("Gui-only and shell-only modes are incompatible", file=sys.stderr)
    exit(1)

if gui_only:
    fd, sh_fd = os.openpty()
    pty = os.ttyname(sh_fd)
    print(pty)
    shell_side = False
elif shell_only:
    pid = os.fork()
    shell_side = (pid == 0)
    if shell_side:
        fd = os.open(pty, os.O_RDWR)
        try:
            os.login_tty(fd)
        except AttributeError:
            os.setsid()
            os.dup2(fd, 0)  # stdin
            os.dup2(fd, 1)  # stdout
            os.dup2(fd, 2)  # stderr
    else:
        os.waitpid(pid, 0)
        exit()
else:
    pid, fd = os.forkpty()
    shell_side = (pid == 0)

try:
    import prctl
    prctl.set_name('vterm')
    prctl.set_proctitle('vterm')    
except ModuleNotFoundError:
    print("Module prctl not found, process name will stay 'python'", file=sys.stderr)

if shell_side:
    os.environ['TERM'] = 'xterm-256color'

    if sys.version_info >= (3, 11):
        termios.tcsetwinsize(0, (cfg.ROWS, cfg.COLS))
    else:
        print('termios.tcsetwinsize not available in Python <3.11', file=sys.stderr)
        os.environ['COLUMNS'] = str(cfg.COLS)
        os.environ['LINES'] = str(cfg.ROWS)

    if sys.version_info >= (3, 13):
        attr = termios.tcgetattr(0)
        attr[0] |= termios.IUTF8
        termios.tcsetattr(0, termios.TCSANOW, attr)
    else:
        print('termios.IUTF8 not available in Python <3.13', file=sys.stderr)

    os.execv('/bin/bash', ['/bin/bash'])
    exit()


os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'
import pygame as pg
import pygame.freetype


def rel_path(path):
    script_dir = os.path.dirname(os.path.realpath(__file__))
    return os.path.join(script_dir, path)

def log_warn(*args):
    if not quiet:
        print('[W] ', *args, flush=True)

def log_info(*args):
    if verbose:
        print('[I] ', *args, flush=True)

def log_debug(*args):
    if verbose:
        print('[D] ', *args, flush=True)

def log_esc(s):
    log_debug('  ' + s)

def log_sub(s):
    log_debug('    ' + s)


os.set_blocking(fd, False)
open('/proc/self/comm', 'w').write('vterm')


pg.display.init()
pg.freetype.init()
pg.display.set_caption('VTerm')
pg.display.set_icon(pg.image.load(rel_path('img/vterm.png')))
dm = pg.display.set_mode((cfg.COLS*cfg.CWIDTH+2*cfg.HMARGIN, cfg.ROWS*cfg.CHEIGHT+2*cfg.VMARGIN), pg.RESIZABLE)
dm.fill((0, 0, 0))
clk = pg.time.Clock()
font = pg.freetype.Font(rel_path("fonts/terminus-u16v.bdf"))

def set_key_repeat(value):
    if value:
        pg.key.set_repeat(600, 40)
    else:
        pg.key.set_repeat(0)


class Terminal:

    def __init__(self):
        self.utf8_rem = 0
        self.utf8_buf = b''
        self.escape = False
        self.esc_buf = ''
        self.last_char = ''
        self.palette = [0, 32, 8, 40, 2, 34, 10, 42, 21, 53, 29, 61, 23, 55, 31, 63]
        self.reset()

    def reset(self):
        set_key_repeat(True)
        self.framebuffer = [[(42, 0) for i in range(cfg.COLS)] for j in range(cfg.ROWS)]
        self.scrollback = []
        self.x, self.y = 0, 0
        self.deferred_wrap = False
        self.line_drawing = False
        self.top, self.bottom = 0, cfg.ROWS-1
        self.scrollback_pos = 0
        self.saved_x, self.saved_y = 0, 0
        self.saved_deferred_wrap = False
        self.saved_line_drawing = False
        self.alt_screen = False
        self.alt_x, self.alt_y = 0, 0
        self.alt_deferred_wrap = False
        self.alt_line_drawing = False
        self.alt_framebuffer = None
        self.alt_sgr = None
        self.color = 42
        self.bold = False
        self.faint = False
        self.underline = False
        self.blink = False
        self.inverse = False
        self.hidden = False
        self.attr = 42
        self.saved_attr = 42
        self.cursor = True
        self.wrap = True
        self.reverse_video = False
        self.app_cursor_keys = False
        self.origin_mode = False
        self.saved_origin_mode = False
        self.reset_tabs()
        self.dirty = True
        self.snapshot = 0

    def reset_tabs(self):
        self.tabs = [i % 8 == 0 for i in range(cfg.COLS)]

    def scroll_up(self, origin, lines):
        log_info("scroll_up: ", origin, lines)
        lines = min(lines, self.bottom-origin+1)
        if origin == 0 and not self.alt_screen:
            self.scrollback = (self.scrollback + self.framebuffer[:lines])[-cfg.SCROLLBACK:]
        self.framebuffer = (self.framebuffer[:origin] + self.framebuffer[origin+lines:self.bottom+1] +
            [[(self.attr, 0) for i in range(cfg.COLS)] for j in range(lines)] + self.framebuffer[self.bottom+1:])

    def scroll_down(self, origin, lines):
        log_info("scroll_down: ", origin, lines)
        lines = min(lines, self.bottom-origin+1)
        self.framebuffer = (self.framebuffer[:origin] + [[(self.attr, 0) for i in range(cfg.COLS)] for j in range(lines)] +
            self.framebuffer[origin:self.bottom-lines+1] + self.framebuffer[self.bottom+1:])

    def scrollback_page(self, lines):
        if not self.alt_screen:
            new_scrollback_pos = max(min(self.scrollback_pos + lines, len(self.scrollback)), 0)
            if new_scrollback_pos != self.scrollback_pos:
                self.scrollback_pos = new_scrollback_pos
                self.dirty = True

    def line_feed(self):
        self.cancel_deferred_wrap()
        if self.y == self.bottom:
            self.scroll_up(self.top, 1)
        else:
            self.y += 1

    def reverse_line_feed(self):
        log_debug('reverse line feed:', self.top, self.bottom, self.y)
        self.cancel_deferred_wrap()
        if self.y == self.top:
            self.scroll_down(self.top, 1)
        else:
            self.y -= 1

    def use_alt_screen(self, value):
        if value != self.alt_screen:
            if value:
                self.alt_screen = True
                self.alt_x, self.alt_y = self.x, self.y
                self.alt_deferred_wrap = self.deferred_wrap
                self.alt_line_drawing = self.line_drawing
                self.alt_framebuffer = self.framebuffer
                self.alt_sgr = (self.color, self.bold, self.faint, self.underline,
                                self.blink, self.inverse, self.hidden)
                self.framebuffer = [[(42, 0) for i in range(cfg.COLS)] for j in range(cfg.ROWS)]
                self.x, self.y = 0, 0
                self.deferred_wrap = False
                self.line_drawing = False
                self.color = 42
                self.bold, self.faint, self.underline, self.blink, self.inverse, self.hidden = [False] * 6
                self.scrollback_pos = 0
            else:
                self.alt_screen = False
                self.x, self.y = self.alt_x, self.alt_y
                self.deferred_wrap = self.alt_deferred_wrap
                self.line_drawing = self.alt_line_drawing
                self.framebuffer = self.alt_framebuffer
                self.color, self.bold, self.faint, self.underline, self.blink, self.inverse, self.hidden = self.alt_sgr
                self.alt_framebuffer = None
                self.alt_sgr = None
            self.update_attr()

    def forward_tab(self, count):
        self.cancel_deferred_wrap()
        while count > 0 and self.x < cfg.COLS-1:
            self.x += 1
            if self.tabs[self.x]:
                count -= 1

    def backward_tab(self, count):
        self.cancel_deferred_wrap()
        while count > 0 and self.x > 0:
            self.x -= 1
            if self.tabs[self.x]:
                count -= 1

    def proc_esc(self, cmd):
        log_debug('escape: ', cmd)
        if cmd.startswith('('):
            log_esc('[ESC (] designate G0 character set')
            if cmd[1:] == '0':
                self.line_drawing = True
            else:
                self.line_drawing = False
        elif cmd.startswith(')'):
            log_esc('[ESC )] designate G1 character set - unimplemented')
        elif cmd == '7':
            log_esc('[ESC 7 = DECSC] save cursor position')
            self.saved_x, self.saved_y = self.x, self.y
            self.saved_deferred_wrap = self.deferred_wrap
            self.saved_line_drawing = self.line_drawing
            self.saved_origin_mode = self.origin_mode
            self.saved_attr = self.attr
        elif cmd == '8':
            log_esc('[ESC 8 = DECRC] restore cursor position')
            self.x, self.y = self.saved_x, self.saved_y
            self.deferred_wrap = self.saved_deferred_wrap
            self.line_drawing = self.saved_line_drawing
            self.origin_mode = self.saved_origin_mode
            self.attr = self.saved_attr
        elif cmd == 'D':
            log_esc('[ESC D = IND] index')
            self.line_feed()
        elif cmd == 'E':
            log_esc('[ESC E = NEL] next line')
            self.line_feed()
            self.x = 0
        elif cmd == 'H':
            log_esc('[ESC H = HTS] tab set')
            self.tabs[self.x] = True
        elif cmd == 'M':
            log_esc('[ESC M = RI] reverse index')
            self.reverse_line_feed()
        elif cmd == 'c':
            log_esc('[ESC c = RIS] full reset')
            self.reset()
        elif cmd == '#8':
            log_esc('[ESC # 8 = DECALN] screen alignment test')
            self.framebuffer = [[(42, ord('E'))] * cfg.COLS for _ in range(cfg.ROWS)]
            self.x, self.y = 0, 0
        elif cmd.startswith('P'):
            log_esc('[ESC P = DCS] device control string - unimplemented')
        elif cmd == '=':
            log_esc('[ESC = = DECKPAM] application keypad mode - unimplemented')
        elif cmd == '>':
            log_esc('[ESC > = DECKPNM] normal keypad mode - unimplemented')
        else:
            log_warn(f'unknown escape: {cmd}')

    def clear_screen(self, mode):
        for j in range(cfg.ROWS):
            for i in range(cfg.COLS):
                if (mode == 0 and (j, i) >= (self.y, self.x) or
                    mode == 1 and (j, i) <= (self.y, self.x) or
                    mode == 2):
                        self.framebuffer[j][i] = (self.attr, 0)

    def clear_line(self, mode):
        for i in range(cfg.COLS):
            if (mode == 0 and i >= self.x or
                mode == 1 and i <= self.x or 
                mode == 2):
                    self.framebuffer[self.y][i] = (self.attr, 0)

    def set_cursor_pos(self, *args):
        newy, newx, *_ = list(args) + [0, 0]
        self.x = min(max(newx-1, 0), cfg.COLS-1)
        if self.origin_mode:
            self.y = min(max(newy-1, 0) + self.top, self.bottom)
        else:
            self.y = min(max(newy-1, 0), cfg.ROWS-1)

    def cancel_deferred_wrap(self):
        if self.deferred_wrap:
            log_debug('deferred wrap cancelled')
            self.deferred_wrap = False

    def send_msg(self, msg):
        if cfg.BIDIR:
            log_info(f'sending: {repr(msg)}')
            os.write(fd, msg.encode())
        else:
            log_info(f'suppressed message in unidirectional mode: {repr(msg)}')

    def proc_csi(self, cmd, args):
        log_debug(f'csi: {cmd} {args}')
        if cmd in '@ABCDGHJKLMPSTXbdf':
            self.cancel_deferred_wrap()
        if cmd == '@':
            log_esc('[CSI @ = ICH] insert blank characters')
            nchars = min(max(args[0], 1), cfg.COLS-self.x)
            line = self.framebuffer[self.y]
            line = line[:self.x] + [(self.attr, 0) for i in range(nchars)] + line[self.x:cfg.COLS-nchars]
            self.framebuffer[self.y] = line
        elif cmd == 'A':
            log_esc('[CSI A = CUU] move cursor up')
            self.y = max(self.y - max(args[0], 1), self.top if self.origin_mode else 0)
        elif cmd == 'B':
            log_esc('[CSI B = CUD] move cursor down')
            self.y = min(self.y + max(args[0], 1), self.bottom if self.origin_mode else cfg.ROWS-1)
        elif cmd == 'C':
            log_esc('[CSI C = CUF] move cursor forward')
            self.x = min(self.x + max(args[0], 1), cfg.COLS-1)
        elif cmd == 'D':
            log_esc('[CSI D = CUB] move cursor backward')
            self.x = max(self.x - max(args[0], 1), 0)
        elif cmd == 'G':
            log_esc('[CSI G = CHA] set column number')
            self.x = min(max(args[0]-1, 0), cfg.COLS-1)
        elif cmd == 'H':
            log_esc('[CSI H = CUP] set cursor position')
            self.set_cursor_pos(*args)
        elif cmd == 'I':
            log_esc('[CSI I = CHT] cursor forward tabulation')
            self.forward_tab(max(args[0], 1))
        elif cmd == 'J':
            log_esc('[CSI J = ED] clear screen')
            self.clear_screen(args[0])
        elif cmd == 'K':
            log_esc('[CSI K = EL] clear line')
            self.clear_line(args[0])
        elif cmd == 'L':
            log_esc('[CSI L = IL] insert lines')
            if self.top <= self.y <= self.bottom:
                self.scroll_down(self.y, max(args[0], 1))
        elif cmd == 'M':
            log_esc('[CSI M = DL] delete lines')
            if self.top <= self.y <= self.bottom:
                self.scroll_up(self.y, max(args[0], 1))
        elif cmd == 'P':
            log_esc('[CSI P = DCH] delete characters')
            nchars = min(max(args[0], 1), cfg.COLS-self.x)
            line = self.framebuffer[self.y]
            line = line[:self.x] + line[self.x+nchars:cfg.COLS] + [(self.attr, 0) for i in range(nchars)]
            self.framebuffer[self.y] = line
        elif cmd == 'S':
            log_esc('[CSI S = SU] scroll up')
            self.scroll_up(self.top, max(args[0], 1))
        elif cmd == 'T':
            log_esc('[CSI T = SD] scroll down')
            self.scroll_down(self.top, max(args[0], 1))
        elif cmd == 'X':
            log_esc('[CSI X = ECH] erase characters')
            nchars = min(max(args[0], 1), cfg.COLS-self.x)
            line = self.framebuffer[self.y]
            line = line[:self.x] + [(self.attr, 0) for i in range(nchars)] + line[self.x+nchars:cfg.COLS]
            self.framebuffer[self.y] = line
        elif cmd == '?W' and args[0] == 5:
            log_esc('[CSI ? W = DECST8C] reset tab stops')
            self.reset_tabs()
        elif cmd == 'Z':
            log_esc('[CSI Z = CBT] cursor backward tabulation')
            self.backward_tab(max(args[0], 1))
        elif cmd == 'b':
            log_esc('[CSI b = REP] repeat last character')
            if self.last_char:
                for i in range(max(args[0], 1)):
                    self.put_raw_char(self.last_char)
        elif cmd == 'c':
            log_esc('[CSI c = DA1] primary device attributes')
            self.send_msg('\x1b[?6c')
        elif cmd == '>c':
            log_esc('[CSI > c = DA2] secondary device attributes')
            self.send_msg('\x1b[>6;0;0c')
        elif cmd == 'd':
            log_esc('[CSI d = VPA] set row number')
            self.y = min(max(args[0]-1, 0), cfg.ROWS-1)
        elif cmd == 'f':
            log_esc('[CSI f = HVP] horizontal vertical position')
            self.set_cursor_pos(*args)
        elif cmd == 'g':
            log_esc('[CSI g = TBC] tab clear')
            if args[0] == 0:
                self.tabs[self.x] = False
            elif args[0] == 3:
                self.tabs = [False] * cfg.COLS
        elif cmd == 'm':
            log_esc('[CSI m = SGR] select graphic rendition')
            self.proc_sgr(args)
        elif cmd == '>m':
            log_esc('[CSI > m = XTMODKEYS] key modifier options - unimplemented')
        elif cmd == 'n':
            log_esc('[CSI n = DSR] device status report')
            msg = None
            if args[0] == 5:
                msg = '\x1b[0n'
            elif args[0] == 6:
                xpos, ypos = self.x, self.y
                if self.origin_mode:
                    ypos -= self.top
                msg = f'\x1b[{ypos+1};{xpos+1}R'
            else:
                log_warn('unknown DSR type')
            if msg is not None:
                self.send_msg(msg)
        elif cmd == 'q':
            log_esc('[CSI q = DECLL] set num/caps/scroll leds - unimplemented')
        elif cmd == '>q':
            log_esc('[CSI > q = XTVERSION] report xterm version - unimplemented')
        elif cmd == 'r':
            log_esc('[CSI r = DECSTBM] set scrollable region')
            top, bottom, *_ = args + [cfg.ROWS]
            self.top = min(max(top-1, 0), cfg.ROWS-1)
            self.bottom = min(max(bottom-1, self.top), cfg.ROWS-1)
            if self.origin_mode:
                self.x, self.y = 0, top
            else:
                self.x, self.y = 0, 0
        elif cmd == 't':
            log_esc('[CSI t = XTWINOPS] window manipulation - unimplemented')
        elif cmd == 'h':
            log_esc('[CSI h = SM] set mode')
            self.proc_sm(args[0], True)
        elif cmd == 'l':
            log_esc('[CSI l = RM] reset mode')
            self.proc_sm(args[0], False)
        elif cmd == '?h':
            log_esc('[CSI ? h = DECSET] set private mode')
            self.proc_decset(args[0], True)
        elif cmd == '?l':
            log_esc('[CSI ? l = DECRST] reset private mode')
            self.proc_decset(args[0], False)
        elif cmd == '?s':
            log_esc('[CSI ? s = XTSAVE] save private mode - unimplemented')
        elif cmd == '?r':
            log_esc('[CSI ? r = XTRESTORE] restore private mode - unimplemented')
        elif cmd == '?m':
            log_esc('[CSI ? m = XTQMODKEYS] query key modifier options - unimplemented')
        elif cmd == '!p':
            log_esc('[CSI ! p = DECSTR] soft reset')
            self.reset()
        elif cmd == '%m':
            log_esc('[CSI % m] vim test sequence - ignored')
        else:
            log_warn(f'unknown csi: {cmd} {args}')

    def proc_sm(self, mode, value):
        log_esc('sm: {mode} {value}')
        if mode == 4:
            log_sub('[SM 4 = IRM] insert mode - unimplemented')
        elif mode == 20:
            log_sub('[SM 20 = LNM] automatic newline - unimplemented')
        else:
            log_warn(f'unknown sm: {mode} {value}')

    def proc_decset(self, mode, value):
        log_esc(f'decset: {mode} {value}')
        impl = ' - unimplemented' if value else ''
        if mode == 1:
            log_sub('[DECSET 1 = DECCKM] application cursor keys')
            self.app_cursor_keys = value
        elif mode == 3:
            log_sub('[DECSET 3 = DECCOLM] 132 column mode' + impl)
            self.clear_screen(2)
            self.set_cursor_pos()
        elif mode == 4:
            log_sub('[DECSET 4 = DECSCLM] smooth scroll' + impl)
        elif mode == 5:
            log_sub('[DECSET 5 = DECSCNM] reverse video')
            self.reverse_video = value
        elif mode == 6:
            log_sub('[DECSET 6 = DECOM] origin mode')
            self.origin_mode = value
            self.set_cursor_pos()
        elif mode == 7:
            log_sub('[DECSET 7 = DECAWM] auto-wrap mode')
            self.wrap = value
            if not value:
                self.deferred_wrap = False
        elif mode == 8:
            log_sub('[DECSET 8 = DECARM] auto-repeat keys')
            set_key_repeat(value)
        elif mode == 12:
            log_sub('[DECSET 12] set cursor blinking' + impl)
        elif mode == 25:
            log_sub('[DECSET 25 = DECTCEM] show/hide cursor')
            self.cursor = value
        elif mode == 40:
            log_sub('[DECSET 40] allow 80 => 132 mode' + impl)
        elif mode == 45:
            log_sub('[XTREVWRAP 45] reverse-wraparound mode' + impl)
        elif mode == 69:
            log_sub('[DECSET 69 = DECLRMM] left and right margin mode' + impl)
        elif mode == 1000:
            log_sub('[DECSET 1000] xterm mouse protocol' + impl)
        elif mode == 1002:
            log_sub('[DECSET 1002] mouse motion tracking' + impl)
        elif mode == 1003:
            log_sub('[DECSET 1003] all motion mouse tracking' + impl)
        elif mode == 1004:
            log_sub('[DECSET 1004] focus reporting' + impl)
        elif mode == 1005:
            log_sub('[DECSET 1005] utf-8 mouse mode' + impl)
        elif mode == 1006:
            log_sub('[DECSET 1006] sgr mouse mode' + impl)
        elif mode == 1015:
            log_sub('[DECSET 1015] urxvt mouse mode' + impl)
        elif mode == 1049:
            log_sub('[DECSET 1049] alternative screen buffer')
            self.use_alt_screen(value)
        elif mode == 2004:
            log_sub('[DECSET 2004] bracketed paste mode' + impl)
        elif mode == 7727:
            log_sub('[DECSET 7727] application escape key mode' + impl)
        else:
            log_warn(f'unknown decset: {mode} {value}')

    @staticmethod
    def parse_color(args_iter, default):
        ai = args_iter
        try:
            mode = next(ai)
            if mode == 5:    # 8-bit color
                color = next(ai)
                if color < 16:
                    return color
                elif color < 232:
                    color -= 16
                    r, g, b = color//36, (color%36)//6, color%6
                    cmap = [0, 1, 2, 2, 3, 3]
                    return 16*cmap[r] + 4*cmap[g] + cmap[b]
                elif color < 236:
                    return 0
                elif color < 244:
                    return 21
                elif color < 253:
                    return 42
                else:
                    return 63
            elif mode == 2:  # 24-bit color
                r, g, b = next(ai), next(ai), next(ai)
                return 16*(r//64) + 4*(g//64) + (b//64)
            else:
                return default
        except StopIteration:
            return default

    def update_attr(self):
        self.attr = self.color
        if self.underline:
            intense = (self.attr & 3 == 3) or ((self.attr >> 2) & 3 == 3) or ((self.attr >> 4) & 3 == 3)
            self.attr = (self.attr & 0xfc0) | (self.palette[14] if intense else self.palette[6])
        if self.inverse:
            self.attr = (self.attr & 0x03f) << 6 | (self.attr & 0xfc0) >> 6
        if self.bold:
            intense = (self.attr & 3 == 3) or ((self.attr >> 2) & 3 == 3) or ((self.attr >> 4) & 3 == 3)
            if not intense:
                self.attr += 21
        if self.faint and not self.underline:
            self.attr = (self.attr & 0xfc0) | self.palette[8]
        if self.blink:
            intense = ((self.attr >> 6) & 3 == 3) or ((self.attr >> 8) & 3 == 3) or ((self.attr >> 10) & 3 == 3)
            if not intense:
                self.attr += 21 << 6
        if self.hidden:
            self.attr = (self.attr & 0xfc0) | (self.attr & 0xfc0) >> 6

    def proc_sgr(self, args):
        iter_args = iter(args)
        for sv in iter_args:
            if sv == 0:
                log_sub('[SGR 0] regular')
                self.color = 42
                self.bold = False
                self.faint = False
                self.underline = False
                self.blink = False
                self.inverse = False
                self.hidden = False
            elif sv == 1:
                log_sub('[SGR 1] bold')
                self.bold = True
                self.faint = False
            elif sv == 2:
                log_sub('[SGR 2] faint')
                self.bold = False
                self.faint = True
            elif sv == 3:
                log_sub('[SGR 3] italic - unimplemented')
            elif sv == 4:
                log_sub('[SGR 4] underline')
                self.underline = True
            elif sv == 5:
                log_sub('[SGR 5] blinking')
                self.blink = True
            elif sv == 7:
                log_sub('[SGR 7] inverted')
                self.inverse = True
            elif sv == 8:
                log_sub('[SGR 8] hidden')
                self.hidden = True
            elif sv == 9:
                log_sub('[SGR 9] crossed out - unimplemented')
            elif sv == 22:
                log_sub('[SGR 22] not bold, not faint')
                self.bold = False
                self.faint = False
            elif sv == 23:
                log_sub('[SGR 23] not italic')
            elif sv == 24:
                log_sub('[SGR 24] no underline')
                self.underline = False
            elif sv == 25:
                log_sub('[SGR 25] not blinking')
                self.blink = False
            elif sv == 27:
                log_sub('[SGR 27] not inverted')
                self.inverse = False
            elif sv == 28:
                log_sub('[SGR 28] visible')
                self.hidden = False
            elif sv == 29:
                log_sub('[SGR 29] not crossed out')
            elif 30 <= sv <= 37:
                log_sub(f'[SGR {sv}] foreground color')
                self.color &= 0xfc0
                self.color |= self.palette[sv-30]
            elif sv == 38:
                log_sub('[SGR 38] custom foreground color')
                self.color = (self.color & 0xfc0) | Terminal.parse_color(iter_args, self.color & 0x03f)
            elif sv == 39:
                log_sub('[SGR 39] default foreground color')
                self.color &= 0xfc0
                self.color |= 42
            elif 40 <= sv <= 47:
                log_sub(f'[SGR {sv}] background color')
                self.color &= 0x03f
                self.color |= self.palette[sv-40] << 6
            elif sv == 48:
                log_sub('[SGR 48] custom background color')
                self.color = (self.color & 0x03f) | Terminal.parse_color(iter_args, (self.color & 0xfc0) >> 6) << 6
            elif sv == 49:
                log_sub('[SGR 49] default background color')
                self.color &= 0x03f
            elif 90 <= sv <= 97:
                log_sub(f'[SGR {sv}] foreground color, bright')
                self.color &= 0xfc0
                self.color |= self.palette[(sv-90)+8]
            elif 100 <= sv <= 107:
                log_sub(f'[SGR {sv}] background color, bright')
                self.color &= 0x03f
                self.color |= self.palette[(sv-100)+8] << 6
            else:
                log_warn(f'unknown sgr: {sv}')
            self.update_attr()

    def proc_dcs(self, dcs):
        log_info(f'unknown dcs: {dcs}')

    def proc_osc(self, osc):
        if osc == '10;?':
            self.dump_color(osc, self.color & 0x03f)
        elif osc == '11;?':
            self.dump_color(osc, (self.color & 0xfc0) >> 6)
        else:
            log_info(f'unknown osc: {osc}')

    def dump_color(self, osc, color):
        r, g, b = ('05af'[i] for i in ((color >> 4) & 3, (color >> 2) & 3, color & 3))
        self.send_msg(f'\x1b]{osc};rgb:{r}{r}{r}{r}/{g}{g}{g}{g}/{b}{b}{b}{b}\x1b\\')

    def proc_apc(self, apc):
        log_info(f'unknown apc: {apc}')

    def put_byte(self, byte):
        if self.utf8_rem > 0:
            if byte & 0xc0 == 0x80:
                self.utf8_buf += bytes((byte,))
                self.utf8_rem -= 1
                if self.utf8_rem == 0:
                    self.put_char(ord(self.utf8_buf.decode()))
            else:
                log_warn(f'invalid utf8 input: rem {self.utf8_rem} buf {self.utf8_buf} byte {byte}')
                self.utf8_rem = 0
        else:
            if byte & 0x80 == 0:
                self.put_char(byte)
            elif byte & 0xc0 == 0xc0:
                self.utf8_buf = bytes((byte,))
                self.utf8_rem = len(bin(byte)[3:].split('0')[0])
            else:
                log_warn(f'invalid utf8 input: byte {byte}')

    def put_char(self, char):
        if not self.escape and char != 0x1b:
            self.last_char = ''
        if self.escape and (char >= 0x20 or char == 0x1b or char == 0x07):
            if char in (0x1b, 0x9c, 0x5c, 0x07):
                self.escape = char == 0x1b
                if self.esc_buf:
                    fc = ord(self.esc_buf[0])
                    if fc == 0x50:
                        self.proc_dcs(self.esc_buf[1:])
                    elif fc == 0x5d:
                        self.proc_osc(self.esc_buf[1:])
                    elif fc in (0x58, 0x5e, 0x5f):
                        self.proc_apc(self.esc_buf)
                self.esc_buf = ''
            elif self.esc_buf:
                self.esc_buf += chr(char)
                fc = ord(self.esc_buf[0])
                if fc == 0x5b:
                    if 0x40 <= char <= 0x7e:
                        seq = self.esc_buf.removeprefix(chr(0x5b))
                        cmd, seq = seq[-1], seq[:-1]
                        if seq and 0x20 <= ord(seq[-1]) <= 0x2f:
                            cmd = seq[-1] + cmd
                            seq = seq[:-1]
                        if seq and seq[0] in '<=>?':
                            cmd = seq[0] + cmd
                            seq = seq[1:]
                        args = seq.split(';')
                        args = [sa if sa else '0' for sa in args]
                        args = [int(sa) for sa in args if sa.isnumeric()]
                        if not args:
                            args = [0]
                        self.proc_csi(cmd, args)
                        self.escape = False
                elif 0x20 <= fc <= 0x5b:
                    self.proc_esc(self.esc_buf)
                    self.escape = False
            elif 0x20 <= char <= 0x2f or char in (0x50, 0x58, 0x5b, 0x5d, 0x5e, 0x5f):
                self.esc_buf = chr(char)
            else:
                self.proc_esc(chr(char))
                self.escape = False
        elif char == 0x07:  # bell
            pass
        elif char == 0x08:  # backspace
            self.cancel_deferred_wrap()
            if self.x > 0:
                self.x -= 1
        elif char == 0x09:  # tab
            self.forward_tab(1)
        elif char == 0x0a:  # line feed
            self.line_feed()
        elif char == 0x0b:  # vertical tab
            self.line_feed()
        elif char == 0x0c:  # form feed
            self.cancel_deferred_wrap()
            self.y = 0
        elif char == 0x0d:  # carriage return
            self.cancel_deferred_wrap()
            self.x = 0
        elif char == 0x0e:  # shift in
            log_info('SI unimplemented')
        elif char == 0x0f:  # shift out
            log_info('SO unimplemented')
        elif char == 0x1b:  # escape
            self.escape = True
            self.esc_buf = ''
        elif char < 0x20:
            log_warn('unknown nonprinting char {char}')
        else:
            self.last_char = char
            self.put_raw_char(char)

    def line_drawing_map(self, char):
        ld_map = ' ◆▒␉␌␍␊°±␤␋┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·'
        if 0x5f <= char <= 0x7e:
            return ord(ld_map[char-0x5f])
        else:
            return char

    def put_raw_char(self, char):
        log_debug(f'char: {char}, {chr(char)}')
        if self.line_drawing:
            char = self.line_drawing_map(char)
        if 0 <= self.x < cfg.COLS and 0 <= self.y < cfg.ROWS:
            if self.deferred_wrap:
                log_debug('deferred wrap triggered')
                self.deferred_wrap = False
                self.line_feed()
                self.x = 0
            self.framebuffer[self.y][self.x] = (self.attr, char)
            self.x += 1
            if self.x >= cfg.COLS and self.wrap:
                log_debug('deferred wrap activated')
                self.deferred_wrap = True
                self.x -= 1
            self.scrollback_pos = 0

    def show(self):
        if term.dirty:
            dm.fill((0, 0, 0))
            for j in range(cfg.ROWS):
                jr = j - self.scrollback_pos
                line = self.framebuffer[jr] if jr >= 0 else self.scrollback[jr]
                for i in range(cfg.COLS):
                    attr, cval = line[i]
                    bg = (attr & 0xfc0) >> 6
                    fg = attr & 0x03f
                    if self.reverse_video:
                        bg, fg = bg & 0x15 | fg & 0x2a, fg & 0x15 | bg & 0x2a
                    if self.cursor and i == self.x and jr == self.y:
                        bg, fg = fg, bg
                    bg_rgb = (((bg >> 4) & 3) * 85, ((bg >> 2) & 3) * 85, (bg & 3) * 85)
                    fg_rgb = (((fg >> 4) & 3) * 85, ((fg >> 2) & 3) * 85, (fg & 3) * 85)
                    pg.draw.rect(dm, bg_rgb, pg.Rect(i * cfg.CWIDTH + cfg.HMARGIN,
                        j * cfg.CHEIGHT + cfg.VMARGIN, cfg.CWIDTH, cfg.CHEIGHT))
                    if cval not in (0x00, 0xad):
                        surf = font.render(chr(cval), fg_rgb)[0]
                        dm.blit(surf, (i * cfg.CWIDTH + cfg.CXSHIFT + cfg.HMARGIN,
                            j * cfg.CHEIGHT + cfg.CYSHIFT + cfg.VMARGIN))
            pg.display.flip()
            term.dirty = False

    def update_snapshot(self):
        fb_tuple = tuple(tuple(line) for line in self.framebuffer)
        sb_tuple = tuple(tuple(line) for line in self.scrollback)
        snapshot = hash((fb_tuple, sb_tuple, self.x, self.y, self.reverse_video, self.cursor, self.scrollback_pos))
        if snapshot != self.snapshot:
            self.dirty = True
            self.snapshot = snapshot


term = Terminal()
key_map = {
    pg.K_UP: '[A',
    pg.K_DOWN: '[B',
    pg.K_RIGHT: '[C',
    pg.K_LEFT: '[D',
    pg.K_END: '[F',
    pg.K_HOME: '[H',
    pg.K_PAGEUP: '[5~',
    pg.K_PAGEDOWN: '[6~',
    pg.K_INSERT: '[2~',
    pg.K_DELETE: '[3~',
    pg.K_F1: 'OP',
    pg.K_F2: 'OQ',
    pg.K_F3: 'OR',
    pg.K_F4: 'OS',
    pg.K_F5: '[15~',
    pg.K_F6: '[17~',
    pg.K_F7: '[18~',
    pg.K_F8: '[19~',
    pg.K_F9: '[20~',
    pg.K_F10: '[21~',
    pg.K_F11: '[23~',
    pg.K_F12: '[24~',
}
raw_key_map = {
    pg.K_BACKSPACE: '\x7f',
}
key_ignore = {pg.K_LSHIFT, pg.K_RSHIFT, pg.K_LCTRL, pg.K_RCTRL, pg.K_LALT, pg.K_RALT, pg.K_LMETA, pg.K_RMETA, pg.K_CAPSLOCK}

event_ignore = {pg.KEYDOWN, pg.KEYUP, pg.MOUSEMOTION, pg.MOUSEBUTTONDOWN, pg.MOUSEBUTTONUP, pg.WINDOWSHOWN, pg.WINDOWCLOSE,
                pg.WINDOWHIDDEN, pg.WINDOWFOCUSGAINED, pg.WINDOWFOCUSLOST, pg.WINDOWTAKEFOCUS, pg.WINDOWEXPOSED,
                pg.WINDOWMOVED, pg.WINDOWENTER, pg.WINDOWLEAVE, pg.WINDOWSIZECHANGED, pg.WINDOWRESIZED, pg.WINDOWMINIMIZED,
                pg.WINDOWMAXIMIZED, pg.WINDOWRESTORED, pg.ACTIVEEVENT, pg.AUDIODEVICEADDED}

def sig_handler(_sig, _frame):
    exit()

for sig in signal.SIGINT, signal.SIGTERM, signal.SIGQUIT, signal.SIGHUP:
    signal.signal(sig, sig_handler)

event_queue = collections.deque()

while True:
    for e in pg.event.get():
        if e.type == pg.QUIT:
            pg.quit()
            if not gui_only:
                os.kill(pid, signal.SIGTERM)
            exit()
        else:
            event_queue.append(e)

    event_timer = pg.time.get_ticks() + 10
    while event_queue and pg.time.get_ticks() < event_timer:
        e = event_queue.popleft()
        if e.type == pg.KEYDOWN:
            mod = ((1 if e.mod & pg.KMOD_SHIFT else 0) +
                   (2 if e.mod & pg.KMOD_LALT else 0) +
                   (4 if e.mod & pg.KMOD_CTRL else 0))
            if e.key == pg.K_PAGEUP and mod == 1:
                term.scrollback_page(max(cfg.ROWS//2, 1))
            elif e.key == pg.K_PAGEDOWN and mod == 1:
                term.scrollback_page(-max(cfg.ROWS//2, 1))
            elif e.key in key_ignore:
                pass
            elif e.key in key_map:
                msg = key_map[e.key]
                if mod > 0:
                    if msg[0] == '[':
                        param = msg[1:-1]
                        if not param:
                            param = '1'
                        msg = '[' + param + ';' + str(mod+1) + msg[-1]
                    else:
                        msg = msg[:-1] + str(mod+1) + msg[-1]
                elif term.app_cursor_keys:
                    if msg[0] == '[' and msg[1].isalpha():
                        msg = 'O' + msg[1:]
                msg = '\x1b' + msg
                log_info(f'sending: {msg}')
                os.write(fd, msg.encode())
            elif e.key in raw_key_map or e.unicode:
                if e.key in raw_key_map and not (mod & 4):
                    msg = raw_key_map[e.key]
                else:
                    msg = e.unicode
                if mod & 2:
                    msg = '\x1b' + msg
                log_info(f'sending: {msg}')
                os.write(fd, msg.encode())
            else:
                log_warn('key: ', e.key, e)
        elif e.type == pg.VIDEOEXPOSE:
            term.dirty = True
        elif e.type == pg.VIDEORESIZE:
            w, h = e.size
            cfg.COLS, cfg.ROWS = (w-6)//cfg.CWIDTH, h//cfg.CHEIGHT
            cfg.HMARGIN, cfg.VMARGIN = (w-cfg.COLS*cfg.CWIDTH)//2, 0
            if sys.version_info >= (3, 11):
                termios.tcsetwinsize(fd, (cfg.ROWS, cfg.COLS))
            term.reset()
        elif e.type in event_ignore:
            pass
        else:
            en = pg.event.event_name(e.type)
            log_info('event: ', en, e.dict)

    try:
        rd = os.read(fd, 1048576)
        log_info('incoming: ', rd)
        for c in rd:
            term.put_byte(c)
        if rd:
            term.update_snapshot()
    except BlockingIOError:
        pass
    except OSError:
        res = os.waitpid(-1, os.WNOHANG)
        if res != (0, 0):
            exit()

    term.show()

    clk.tick(60)

