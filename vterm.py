#!/usr/bin/env python3

import sys
import os
from ctypes import *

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
    os.setpgrp()
    pid, fd = os.forkpty()
    shell_side = (pid == 0)

if shell_side:
    os.environ['LC_ALL'] = 'C'
    os.execv('/bin/bash', ['/bin/bash'])
    exit()

os.set_blocking(fd, False)
open('/proc/self/comm', 'w').write('vterm')

os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'
import sys
import signal
import pygame as pg

COLS, ROWS = 80, 24
CWIDTH, CHEIGHT = 8, 20
CXSHIFT, CYSHIFT = -1, 2

def rel_path(path):
    script_dir = os.path.dirname(os.path.realpath(__file__))
    return os.path.join(script_dir, path)

def log_warn(*args):
    if not quiet:
        print('[W] ', *args, flush=True)

def log_info(*args):
    if verbose:
        print('[I] ', *args, flush=True)

pg.init()
pg.display.set_caption('VTerm')
pg.display.set_icon(pg.image.load(rel_path('vterm.png')))
dm = pg.display.set_mode((640, 480))
dm.fill((0, 0, 0))
clk = pg.time.Clock()
font = pg.font.SysFont("Hack", 14)
pg.key.set_repeat(600, 40)

class Terminal:

    def __init__(self):
        self.escape = False
        self.esc_buf = ''
        self.last_char = ''
        self.reset()
        self.palette = [(0, 0, 0), (170, 0, 0), (0, 170, 0), (170, 170, 0), (0, 0, 170), (170, 0, 170), (0, 170, 170), (170, 170, 170),
                        (85, 85, 85), (255, 85, 85), (85, 255, 85), (255, 255, 85), (85, 85, 255), (255, 85, 255), (85, 255, 255), (255, 255, 255)]

    def reset(self):
        self.framebuffer = [[(7, 0) for i in range(COLS)] for j in range(ROWS)]
        self.x, self.y = 0, 0
        self.top, self.bottom = 0, ROWS-1
        self.saved_x, self.saved_y = 0, 0
        self.eat_newline = False
        self.color = 0x07
        self.bold = False
        self.invert = False
        self.attr = 0x07
        self.cursor = True

    def scroll_up(self, origin, lines):
        log_info("scroll_up: ", origin, lines)
        lines = min(lines, self.bottom-origin+1)
        self.framebuffer = self.framebuffer[:origin] + self.framebuffer[origin+lines:self.bottom+1] + [[(self.attr, 0) for i in range(COLS)] for j in range(lines)] + self.framebuffer[self.bottom+1:]
        
    def scroll_down(self, origin, lines):
        log_info("scroll_down: ", origin, lines)
        lines = min(lines, self.bottom-origin+1)
        self.framebuffer = self.framebuffer[:origin] + [[(self.attr, 0) for i in range(COLS)] for j in range(lines)] + self.framebuffer[origin:self.bottom-lines+1] + self.framebuffer[self.bottom+1:]

    def line_feed(self, wrap):
        if not self.eat_newline:
            if self.y == self.bottom:
                self.scroll_up(self.top, 1)
            else:
                self.y += 1
        self.eat_newline = wrap

    def proc_esc(self, cmd):
        log_info('escape: ', cmd)
        if cmd.startswith('('): # set character set
            pass
        elif cmd == '7':   # save cursor position
            self.saved_x, self.saved_y = self.x, self.y
        elif cmd == '8':   # restore cursor position
            self.x, self.y = self.saved_x, self.saved_y
        elif cmd == 'M':   # reverse line feed
            if self.y > 0:
                self.y -= 1
            else:
                self.scroll_down(self.top, 1)
        elif cmd == 'c':
            self.reset()
        elif cmd.startswith('P'):   # device control string
            pass
        elif cmd in '=>':  # enter/exit alt keypad mode
            pass
        else:
            log_warn('escape: ', cmd)

    def clear_screen(self, mode):
        for j in range(ROWS):
            for i in range(COLS):
                fwd = (j, i) >= (self.x, self.y)
                if (fwd and mode != 1) or (not fwd and mode != 0):
                    self.framebuffer[j][i] = (self.attr, 0)

    def clear_line(self, mode):
        for i in range(COLS):
            fwd = i >= self.x
            if (fwd and mode != 1) or (not fwd and mode != 0):
                self.framebuffer[self.y][i] = (self.attr, 0)

    def proc_csi(self, cmd, args):
        log_info('csi: ', cmd, args)
        if cmd and cmd[0] in '<=>%':
            cmd = cmd[1:]
        if cmd == '@':      # ICH insert blank characters
            nchars = min(max(args[0], 1), COLS-self.x)
            line = self.framebuffer[self.y]
            line = line[:self.x] + [(self.attr, 0) for i in range(nchars)] + line[self.x:COLS-nchars]
            self.framebuffer[self.y] = line
        elif cmd == 'A':      # CUU move cursor up
            self.y = max(self.y - max(args[0], 1), 0)
        elif cmd == 'B':    # CUD move cursor down
            self.y = min(self.y + max(args[0], 1), ROWS-1)
        elif cmd == 'C':    # CUF move cursor forward
            self.x = min(self.x + max(args[0], 1), COLS-1)
        elif cmd == 'D':    # CUB move cursor backward
            self.x = max(self.x - max(args[0], 1), 0)
        elif cmd == 'G':    # CHA set column number
            self.x = min(max(args[0]-1, 0), COLS-1)
        elif cmd == 'H':    # CUP set cursor position
            newy, newx, *_ = args + [0]
            self.x = min(max(newx-1, 0), COLS-1)
            self.y = min(max(newy-1, 0), ROWS-1)
        elif cmd == 'J':    # ED clear screen
            self.clear_screen(args[0])
        elif cmd == 'K':    # EL clear line
            self.clear_line(args[0])
        elif cmd == 'L':    # IL insert lines
            if self.top <= self.y <= self.bottom:
                self.scroll_down(self.y, max(args[0], 1))
        elif cmd == 'M':    # DL delete lines
            if self.top <= self.y <= self.bottom:
                self.scroll_up(self.y, max(args[0], 1))
        elif cmd == 'P':    # DCH delete characters
            nchars = min(max(args[0], 1), COLS-self.x)
            line = self.framebuffer[self.y]
            line = line[:self.x] + line[self.x+nchars:COLS] + [(self.attr, 0) for i in range(nchars)]
            self.framebuffer[self.y] = line
        elif cmd == 'S':    # SU scroll up
            self.scroll_up(self.top, max(args[0], 1))
        elif cmd == 'T':    # SD scroll down
            self.scroll_down(self.top, max(args[0], 1))
        elif cmd == 'X':    # ECH erase characters
            nchars = min(max(args[0], 1), COLS-self.x)
            line = self.framebuffer[self.y]
            line = line[:self.x] + [(self.attr, 0) for i in range(nchars)] + line[self.x+nchars:COLS]
            self.framebuffer[self.y] = line
        elif cmd == 'b':    # REP repeat last character
            if self.last_char:
                for i in range(max(args[0], 1)):
                    self.put_raw_char(self.last_char)
        elif cmd == 'c':    # DA device attributes
            pass
        elif cmd == 'd':    # VPA set row number
            self.y = min(max(args[0]-1, 0), ROWS-1) 
        elif cmd == 'm':    # SGR select graphic rendition
            self.proc_sgr(args)
        elif cmd == 'n':    # DSR device status report
            pass
        elif cmd == 'q':    # DECLL set num/caps/scroll leds
            pass
        elif cmd == 'r':    # DECSTBM set scrollable region
            log_info("DECSTBM: ", args)
            top, bottom, *_ = args + [ROWS]
            self.top = min(max(top-1, 0), ROWS-1)
            self.bottom = min(max(bottom-1, self.top), ROWS-1)
            self.x, self.y = 0, 0
        elif cmd == 't':    # XTWINOPS window manipulation
            pass
        elif cmd in ('h', 'l'):  # SM/RM set/reset mode
            self.proc_set(args[0], cmd == 'h')
        elif cmd in ('?h', '?l'): # DECSET/DECRST set/reset private mode
            self.proc_decset(args[0], cmd == '?h')
        elif cmd in ('?s', '?r'): # XTSAVE/XTRESTORE save/restore private mode
            pass
        elif cmd == '?m':   # XTQMODKEYS
            pass
        elif cmd == '!p':   # DECSTR
            self.reset()
        else:
            log_warn('csi: ', cmd, args)

    def proc_set(self, mode, value):
        if mode == 4:       # insert mode
            pass
        else:
            log_warn('set: ', mode, value)

    def proc_decset(self, mode, value):
        if mode == 1:       # cursor key mode
            pass
        elif mode == 3:     # 132 column mode
            pass
        elif mode == 4:     # smooth scroll
            pass
        elif mode == 7:     # auto-wrap mode
            pass
        elif mode == 12:    # set cursor blinking
            pass
        elif mode == 25:    # show/hide cursor
            self.cursor = value
        elif mode == 69:    # left and right margin mode
            pass
        elif mode == 1000:  # xterm mouse protocol
            pass
        elif mode == 1002:  # mouse motion tracking
            pass
        elif mode == 1003:  # all motion mouse tracking
            pass
        elif mode == 1004:  # focus reporting
            pass
        elif mode == 1005:  # utf-8 mouse mode
            pass
        elif mode == 1006:  # sgr mouse mode
            pass
        elif mode == 1049:  # alternative screen buffer
            self.reset()
        elif mode == 2004:  # bracketed paste mode
            pass
        elif mode == 7727:  # application escape key mode
            pass
        else:
            log_warn('decset: ', mode, value)

    @staticmethod
    def proj_color(r, g, b):
        lstep, hstep, full = 11, 21, 31
        lr, lg, lb = r >= lstep, g >= lstep, b >= lstep
        hr, hg, hb = r > hstep, g > hstep, b > hstep
        lrs = full-r if hr else (r-lstep if lr else lstep-r)
        lgs = full-g if hg else (g-lstep if lg else lstep-g)
        lbs = full-b if hb else (b-lstep if lb else lstep-b)
        hrs = r-hstep if hr else (hstep-r if lr else r)
        hgs = g-hstep if hg else (hstep-g if lg else g)
        hbs = b-hstep if hb else (hstep-b if lb else b)
        pint = hrs+hgs+hbs < lrs+lgs+lbs
        pr, pg, pb = (hr, hg, hb) if pint else (lr, lg, lb)
        return 8*pint+4*pb+2*pg+pr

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
                    cmap = [0, 11, 16, 21, 26, 31]
                    return Terminal.proj_color(cmap[r], cmap[g], cmap[b])
                elif color < 236:
                    return 0
                elif color < 244:
                    return 8
                elif color < 253:
                    return 7
                else:
                    return 15
            elif mode == 2:  # 24-bit color
                r, g, b = next(ai), next(ai), next(ai)
                return Terminal.proj_color(r//8, g//8, b//8)
            else:
                return default
        except StopIteration:
            return default

    def proc_sgr(self, args):
        ai = iter(args)
        for sv in ai:
            if sv == 0:             # regular
                self.color = 0x07
                self.bold = False
                self.invert = False
            elif sv == 1:           # bold
                self.bold = True
            elif sv in (2, 22, 23): # faint; not bold; not bold, not italic
                self.bold = False
            elif sv in (4, 9, 24, 29): # underline; crossed out; no underline; not crossed out
                pass
            elif sv == 7:           # invert
                self.invert = True
            elif sv == 27:          # not inverted
                self.invert = False
            elif 30 <= sv <= 37:    # foreground color
                self.color &= 0xf0
                self.color |= (sv-30)
            elif sv == 38:          # custom foreground color
                self.color = (self.color & 0xf0) | Terminal.parse_color(ai, self.color & 0x0f)
            elif sv == 39:          # default foreground color
                self.color &= 0xf0
                self.color |= 0x07
            elif 40 <= sv <= 47:    # background color
                self.color &= 0x0f
                self.color |= (sv-40) << 4
            elif sv == 48:          # custom background color
                self.color = (self.color & 0x0f) | Terminal.parse_color(ai, (self.color & 0xf0) >> 4) << 4
            elif sv == 49:          # default background color
                self.color &= 0x0f
            elif 90 <= sv <= 97:    # foreground color, bright
                self.color &= 0xf0
                self.color |= (sv-90) | 0x08
            elif 100 <= sv <= 107:  # background color, bright
                self.color &= 0x0f
                self.color |= (sv-100) << 4 | 0x80
            else:
                log_warn('sgr: ', args)
            self.attr = self.color
            if self.bold:
                self.attr |= 0x08
            if self.invert:
                self.attr = (self.attr & 0x0f) << 4 | (self.attr & 0xf0) >> 4

    def put_char(self, char):
        if not self.escape and char != 0x1b:
            self.last_char = ''
        if self.escape:
            if char in (0x9c, 0x5c, 0x07):
                self.escape = False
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
            if self.x > 0:
                self.x -= 1
        elif char == 0x09:  # tab
            pass
        elif char == 0x0a:  # line feed
            self.line_feed(False)
            self.x = 0
        elif char == 0x0c:  # form feed
            self.y = 0
        elif char == 0x0d:  # carriage return
            self.x = 0
        elif char == 0x1b:  # escape
            self.escape = True
            self.esc_buf = ''
        else:
            self.last_char = char
            self.put_raw_char(char)

    def put_raw_char(self, char):
        self.framebuffer[self.y][self.x] = (self.attr, char)
        self.x += 1
        if self.x >= COLS:
            self.line_feed(True)
            self.x = 0

    def show(self):
        dm.fill((0, 0, 0))
        for j in range(ROWS):
            for i in range(COLS):
                attr, cval = self.framebuffer[j][i]
                bg = (attr & 0xf0) >> 4
                fg = attr & 0x0f
                if self.cursor and i == self.x and j == self.y:
                    bg, fg = fg, bg
                #if fg == bg:
                #    fg = bg ^ 0x08
                pg.draw.rect(dm, self.palette[bg], pg.Rect(i * CWIDTH, j * CHEIGHT, CWIDTH, CHEIGHT))
                if cval not in (0x00, 0xad):
                    surf = font.render(chr(cval), True, self.palette[fg])
                    dm.blit(surf, (i * CWIDTH + CXSHIFT, j * CHEIGHT + CYSHIFT))
        pg.display.flip()


term = Terminal()
key_map = {
    pg.K_UP: 'A',
    pg.K_DOWN: 'B',
    pg.K_RIGHT: 'C',
    pg.K_LEFT: 'D',
    pg.K_END: 'F',
    pg.K_HOME: 'H',
    pg.K_PAGEUP: '5~',
    pg.K_PAGEDOWN: '6~',
}
raw_key_map = {
    pg.K_BACKSPACE: '\x7f',
}
key_ignore = {pg.K_LSHIFT, pg.K_RSHIFT, pg.K_LCTRL, pg.K_RCTRL, pg.K_LALT, pg.K_RALT, pg.K_LMETA, pg.K_RMETA, pg.K_CAPSLOCK}

while True:
    for e in pg.event.get():
        if e.type == pg.QUIT:
            pg.quit()
            if not gui_only:
                os.kill(pid, signal.SIGTERM)
            exit()
        elif e.type == pg.KEYDOWN:
            if e.key in key_map:
                os.write(fd, ('\x1b['+key_map[e.key]).encode())
            elif e.key in raw_key_map:
                os.write(fd, raw_key_map[e.key].encode())
            elif e.key in key_ignore:
                pass
            elif e.unicode:
                os.write(fd, e.unicode.encode())
            else:
                log_warn('key: ', e.key, e)
        else:
            log_info('event: ', e)
        
    try:
        while True:
            rd = os.read(fd, 1024)
            log_info('incoming: ', rd)
            for c in rd:
                term.put_char(c)
    except BlockingIOError:
        pass
    except OSError:
        res = os.waitpid(-1, os.WNOHANG)
        if res != (0, 0):
            exit()

    term.show()

    clk.tick(60)

