#!/usr/bin/env python3

import os

os.setpgrp()
pid, fd = os.forkpty()
if pid == 0:
    os.environ['LC_ALL'] = 'C'
    os.execv('/bin/bash', ['/bin/bash'])
    exit()
os.set_blocking(fd, False)

os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'
import sys
import signal
import pygame as pg

COLS, ROWS = 80, 24
CWIDTH, CHEIGHT = 8, 20
CXSHIFT, CYSHIFT = -1, 2

verbose = '-v' in sys.argv
quiet = '-q' in sys.argv

def log_warn(*args):
    if not quiet:
        print('[W] ', *args, flush=True)

def log_info(*args):
    if verbose:
        print('[I] ', *args, flush=True)

pg.init()
pg.display.set_caption('Terminal demo')
dm = pg.display.set_mode((640, 480))
dm.fill((0, 0, 0))
clk = pg.time.Clock()
font = pg.font.SysFont("Hack", 14)
pg.key.set_repeat(600, 40)

class Terminal:

    def __init__(self):
        self.framebuffer = [[(7, 0) for i in range(COLS)] for j in range(ROWS)]
        self.x, self.y = 0, 0
        self.escape = False
        self.escbuf = ''
        self.savedx, self.savedy = 0, 0
        self.eat_newline = False
        self.color = 0x07
        self.bold = False
        self.invert = False
        self.attr = 0x07
        self.cursor = True
        self.palette = [(0, 0, 0), (170, 0, 0), (0, 170, 0), (170, 85, 0), (0, 0, 170), (170, 0, 170), (0, 170, 170), (170, 170, 170),
                        (85, 85, 85), (255, 85, 85), (85, 255, 85), (255, 255, 85), (85, 85, 255), (255, 85, 255), (85, 255, 255), (255, 255, 255)]

    def linefeed(self, wrap):
        if not self.eat_newline:
            if self.y >= ROWS-1:
                self.framebuffer = self.framebuffer[1:] + [[(self.attr, 0) for i in range(COLS)]]
            else:
                self.y += 1
        self.eat_newline = wrap

    def proc_esc(self, cmd):
        log_info('escape: ', cmd)
        if cmd.startswith('('): # set character set
            pass
        elif cmd == '7':   # save cursor position
            self.savedx, self.savedy = self.x, self.y
        elif cmd == '8':   # restore cursor position
            self.x, self.y = self.savedx, self.savedy
        elif cmd == 'M':   # reverse line feed
            if self.y > 0:
                self.y -= 1
            else:
                self.framebuffer = [[(self.attr, 0) for i in range(COLS)]] + self.framebuffer[:-1]
        elif cmd in '=>':  # enter/exit alt keypad mode
            pass
        else:
            log_warn('escape: ', cmd)

    def proc_csi(self, cmd, args):
        log_info('csi: ', cmd, args)
        if cmd == 'm':
            self.proc_sgr(args)
        elif cmd == 'H':    # set cursor position
            newy, newx, *_ = args + [0]
            self.x = min(max(newx-1, 0), COLS-1)
            self.y = min(max(newy-1, 0), ROWS-1)
        elif cmd == 'J':    # clear screen
            mode = args[0]
            for j in range(ROWS):
                for i in range(COLS):
                    fwd = (j, i) >= (self.x, self.y)
                    if (fwd and mode != 1) or (not fwd and mode != 0):
                        self.framebuffer[j][i] = (self.attr, 0)
        elif cmd == 'K':    # clear line
            mode = args[0]
            for i in range(COLS):
                fwd = i >= self.x
                if (fwd and mode != 1) or (not fwd and mode != 0):
                    self.framebuffer[self.y][i] = (self.attr, 0)
        elif cmd == 't':    # mouse tracking
            pass
        elif cmd in ('?h', '?l'):
            cmd_set = cmd == '?h'
            mode = args[0]
            if mode == 1:     # cursor key mode
                pass
            elif mode == 12:  # set cursor blinking
                pass
            elif mode == 25:  # show/hide cursor
                self.cursor = cmd_set
            elif mode == 1049:  # alternative screen buffer
                pass
            else:
                log_warn('csi: ', cmd, args)
        else:
            log_warn('csi: ', cmd, args)

    def proc_sgr(self, args):
        for sv in args:
            if sv == 0:             # regular
                self.color = 0x07
                self.bold = False
                self.invert = False
            elif sv == 1:           # bold
                self.bold = True
            elif sv in (2, 22):      # faint, not bold
                self.bold = False
            elif sv in (4, 24):     # underline, no underline
                pass
            elif sv == 7:           # invert
                self.invert = True
            elif sv == 27:          # not inverted
                self.invert = False
            elif 30 <= sv <= 37:    # foreground color
                self.color &= 0xf0
                self.color |= (sv-30)
            elif sv == 39:          # default foreground color
                self.color &= 0xf0
                self.color |= 0x07
            elif 40 <= sv <= 47:    # background color
                self.color &= 0x0f
                self.color |= (sv-40) << 4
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

    def putchar(self, char):
        if self.escape:
            if char in (0x9c, 0x07):
                self.escape = False
            elif self.escbuf:
                self.escbuf += chr(char)
                fc = ord(self.escbuf[0])
                if fc == 0x5b:
                    if 0x40 <= char <= 0x7e:
                        seq = self.escbuf.removeprefix(chr(0x5b))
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
                    self.proc_esc(self.escbuf)
                    self.escape = False
            elif 0x20 <= char <= 0x2f or char in (0x50, 0x58, 0x5b, 0x5d, 0x5e, 0x5f):
                self.escbuf = chr(char)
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
            self.linefeed(False)
            self.x = 0
        elif char == 0x0c:  # form feed
            self.y = 0
        elif char == 0x0d:  # carriage return
            self.x = 0
        elif char == 0x1b:  # escape
            self.escape = True
            self.escbuf = ''
        else:
            self.framebuffer[self.y][self.x] = (self.attr, char)
            self.x += 1
            if self.x >= COLS:
                self.linefeed(True)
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
key_ignore = {pg.K_LSHIFT, pg.K_RSHIFT, pg.K_LCTRL, pg.K_RCTRL, pg.K_LALT, pg.K_RALT, pg.K_LMETA, pg.K_RMETA, pg.K_CAPSLOCK}

while True:
    for e in pg.event.get():
        if e.type == pg.QUIT:
            pg.quit()
            os.kill(pid, signal.SIGTERM)
            exit()
        elif e.type == pg.KEYDOWN:
            if e.unicode:
                os.write(fd, e.unicode.encode())
            elif e.key in key_map:
                os.write(fd, ('\x1b['+key_map[e.key]).encode())
            elif e.key in key_ignore:
                pass
            else:
                log_warn('key: ', e.key, e)
        else:
            log_info('event: ', e)
        
    try:
        while True:
            rd = os.read(fd, 1024)
            log_info('incoming: ', rd)
            for c in rd:
                term.putchar(c)
    except BlockingIOError:
        pass
    except OSError:
        res = os.waitpid(-1, os.WNOHANG)
        if res != (0, 0):
            exit()

    term.show()

    clk.tick(60)

