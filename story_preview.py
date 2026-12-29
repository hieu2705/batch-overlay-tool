"""Preview frames, scrubbing and direct manipulation for the story editor."""
from copy import deepcopy
import threading
import tkinter as tk
from tkinter import ttk, simpledialog
from ui_fonts import ui_font
from PIL import ImageTk
import story_render as engine
from story_subtitle_ui import _clock, _seconds


def stamp(t):
    m, ds = divmod(round(10 * max(t, 0)), 600)
    return f'{m//60:02}:{m%60:02}:{ds/10:04.1f}'


class Preview(ttk.Frame):
    def __init__(self, parent, editor):
        super().__init__(parent)
        self.editor = editor
        self.clock = 0
        self.length = 30
        self.timer = self.token = self.drag = self.bitmap = None
        self.playing = False
        self.setting = False
        self.bounds = None
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg='#101217', highlightthickness=0, width=400, height=260,
                                cursor='fleur')
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.canvas.bind('<Configure>', lambda e: self.refresh(220))
        self.canvas.bind('<ButtonPress-1>', self._press)
        self.canvas.bind('<B1-Motion>', self._drag)
        self.canvas.bind('<ButtonRelease-1>', self._release)
        self.canvas.bind('<MouseWheel>', self._wheel)
        controls = ttk.Frame(self)
        controls.grid(row=1, column=0, sticky='ew', pady=(6, 4))
        controls.columnconfigure(1, weight=1)
        self.play = ttk.Button(controls, text='▶ Xem', width=9, command=self.toggle)
        self.play.grid(row=0, column=0)
        self.scale = ttk.Scale(controls, from_=0, to=30, command=self._scrub)
        self.scale.grid(row=0, column=1, sticky='ew', padx=8)
        self.time = ttk.Label(controls, text='', width=27, anchor='e', font=('Consolas', 10))
        self.time.grid(row=0, column=2)
        self.jump_button = ttk.Button(controls, text='Tới mốc…', width=10, command=self.jump)
        self.jump_button.grid(row=0, column=3, padx=(7, 0))
        self.tip = ttk.Label(self, style='Muted.TLabel', anchor='w', width=42)
        self.tip.grid(row=2, column=0, sticky='ew')
        self.timeline = tk.Canvas(self, bg='#171b24', width=370, height=145,
                                  highlightthickness=0, cursor='hand2')
        self.timeline.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        self.timeline.bind('<Button-1>', self._on_track)
        self.timeline.bind('<Configure>', lambda e: self.tracks())
        self.timeline.bind('<MouseWheel>', self.scroll_tracks)
        self.scroll = 0
        self.rows = []

    def cancel(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        if self.token:
            self.token.set()
            self.token = None
        self.playing = False
        self.play.config(text='▶ Xem')

    def refresh(self, delay=160):
        self.cancel()
        if self.editor.live and not self.editor.running:
            self.timer = self.after(delay, self.render)

    def _scrub(self, value):
        if not self.setting:
            self.seek(float(value))

    def seek(self, seconds):
        self._set_time(min(max(0, seconds), max(0, self.length - 1/self.editor.p['fps'])))
        self.refresh(95)

    def jump(self):
        self.cancel()
        value = simpledialog.askstring('Tới mốc thời gian',
                    'Nhập số giây hoặc giờ:phút:giây, ví dụ 12,5 hoặc 00:32:10.250.',
                    initialvalue=_clock(self.clock), parent=self)
        if value is not None:
            try:
                seconds = _seconds(value)
                if seconds > self.length:
                    raise ValueError
                self.seek(seconds)
                return
            except (ValueError, OverflowError):
                self.editor.status('Nhập mốc từ 0 đến ' + _clock(self.length))
        self.refresh()

    def _set_time(self, seconds):
        self.clock = seconds
        self.setting = True
        self.scale.configure(to=self.length)
        self.scale.set(seconds)
        self.setting = False
        self.time.config(text=f'{_clock(seconds)} / {stamp(self.length)}')
        self.editor.subs.set_time(seconds)
        self.timeline.delete('head')
        x = 129 + (self.timeline.winfo_width()-139)*seconds/max(self.length, .01)
        self.timeline.create_line(x, 0, x, 145, fill='#ffffff', width=2, tags='head')

    def toggle(self):
        if self.playing:
            self.cancel()
            return
        if self.clock >= self.length - .12:
            self._set_time(0)
        self.cancel()
        self.render(True)

    def _size(self):
        w, h = map(int, self.editor.p['size'].split('x'))
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        s = min(width/w, height/h, 1)
        return max(2, int(w*s/2)*2), max(2, int(h*s/2)*2)

    def render(self, play=False):
        self.timer = None
        ed = self.editor
        if not ed.live or ed.running or self.canvas.winfo_width() < 40:
            return
        p = deepcopy(ed.p)
        if not p['source'] and not any(l['path'] for l in p['layers']) and not p['subtitles']['cues']:
            self.empty('Chọn đủ 3 thư mục trong tab Nguồn\nđể tự ghép và xem trước video đầu tiên.')
            return
        if not self.bitmap:
            self.empty('Đang dựng khung hình…')
        token = self.token = threading.Event()
        self.playing = play
        self.play.config(text='Ⅱ Dừng' if play else '▶ Xem')
        size = self._size()
        start = self.clock

        def post(fn):
            ed.app.post(lambda: fn() if self.token is token and not token.is_set() else None)

        # Allow at most one pending bitmap while Tk is busy (e.g. a file dialog).
        available = threading.Event()
        available.set()

        def display(t, image):
            if not available.is_set():
                return
            available.clear()
            def show():
                try:
                    self._show(t, image)
                finally:
                    available.set()
            post(show)

        def work():
            try:
                source = engine.probe(ed.ffprobe, p['source']) if p['source'] else {}
                length = engine.duration(p, source.get('dur', 0))
                if length <= 0:
                    raise ValueError('Tổng số giây cắt lớn hơn hoặc bằng thời lượng nguồn.')
                post(lambda: self._details(length, source))
                engine.run(p, ed.ffmpeg, ed.ffprobe, token, at=start, frame=display, size=size,
                           seconds=length if play else None)
                if play:
                    post(self.cancel)
            except engine.Cancelled:
                pass
            except Exception as exc:
                post(lambda msg=str(exc): self.empty(msg))

        threading.Thread(target=work, daemon=True).start()

    def _details(self, duration, info):
        self.length = duration
        self.editor.source_info(info)
        self.tracks()
        self._set_time(min(self.clock, duration))

    def empty(self, text):
        self.cancel()
        self.bitmap = None
        self.bounds = None
        self.canvas.delete('all')
        self.canvas.create_text(self.canvas.winfo_width()/2, self.canvas.winfo_height()/2,
                                text=text[:360], fill='#b9c9df',
                                font=ui_font(11), justify='center',
                                width=max(160, self.canvas.winfo_width() - 46))
        self.tracks()

    def _show(self, seconds, image):
        self.bitmap = ImageTk.PhotoImage(image)
        self.canvas.delete('all')
        x, y = (self.canvas.winfo_width()-image.width)/2, (self.canvas.winfo_height()-image.height)/2
        self.bounds = x, y, image.width, image.height
        self.canvas.create_image(x, y, anchor='nw', image=self.bitmap, tags='frame')
        self._set_time(seconds)

    def _target(self):
        ed = self.editor
        if ed.tabs.select() == str(ed.subs):
            return ed.p['subtitles']['style'], True
        return ed.p['layers'][ed.layer.index], False

    def _press(self, event):
        if not self.bounds or self.editor.running:
            return
        self.cancel()
        obj, sub = self._target()
        self.drag = event.x, event.y, obj['x'], obj['y'], sub

    def _drag(self, event):
        if self.drag is None or not self.bounds:
            return
        x0, y0, a, b, sub = self.drag
        _, _, w, h = self.bounds
        dx, dy = event.x - x0, event.y - y0
        lo, hi = (0, 100) if sub else (-100, 200)
        x, y = (round(min(hi, max(lo, value)), 2) for value in (a+100*dx/w, b+100*dy/h))
        if sub:
            self.editor.subs.set_position(x, y)
        else:
            self._target()[0].update(x=x, y=y)
            self.editor.layer.rebind()
            self.editor.changed()
        self.canvas.delete('cursor')
        self.canvas.create_line(event.x-14, event.y, event.x+14, event.y, fill='#66e0ff', width=2, tags='cursor')
        self.canvas.create_line(event.x, event.y-14, event.x, event.y+14, fill='#66e0ff', width=2, tags='cursor')
        self.canvas.create_text(event.x, max(14, event.y-25), text=f'{x:g}%   {y:g}%',
                                font=('Consolas', 11, 'bold'), fill='white', tags='cursor')

    def _release(self, event):
        if self.drag is not None:
            self.drag = None
            self.refresh(1)

    def _wheel(self, event):
        if self.editor.running or not self.bounds:
            return
        obj, sub = self._target()
        step = 2 if event.delta > 0 else -2
        if sub:
            self.editor.subs._vars['size'].set(max(1, min(1080, obj['size']+step)))
            return
        else:
            obj['scale'] = max(1, min(500, obj['scale']+step))
            self.editor.layer.rebind()
        self.editor.changed()

    def scroll_tracks(self, event):
        self.scroll = max(0, min(len(self.editor.p['layers'])-4, self.scroll + (-1 if event.delta>0 else 1)))
        self.tracks()

    def tracks(self):
        ed = self.editor
        if not hasattr(ed, 'layer') or not ed.live:
            return
        p = ed.p
        tl = self.timeline
        tl.delete('all')
        length = max(.01, self.length)
        width = max(100, tl.winfo_width()-139)
        layers = p['layers']
        self.scroll = min(max(0, len(layers)-4), self.scroll)
        selected = None if ed.tabs.select() == str(ed.subs) else ed.layer.index
        label = 'Phụ đề' if selected is None else layers[selected]['name']
        self.tip.config(text=f'Kéo để di chuyển · Lăn chuột để đổi cỡ   |   {label}   ·   Xem nhanh không tiếng')
        self.rows = list(range(self.scroll, min(len(layers), self.scroll+4))) + [None, 'audio']
        for i, item in enumerate(self.rows):
            y = 12 + 24*i
            if item == 'audio':
                name, color = 'Tiếng nguồn', '#16856d'
                ranges = [(0, length)] if p['source'] and p['volume'] else []
            elif item is None:
                name, color = 'Phụ đề', '#ac8330'
                sub = p['subtitles']
                delay = sub['style']['delay']
                ranges = [(c['start']+delay, c['end']+delay) for c in sub['cues']] if sub['enabled'] else []
            else:
                obj = layers[item]
                name = obj['name'][:16]
                color = ('#355bac', '#6e58bc', '#217a91')[min(2, item)]
                ranges = [(obj['start'], obj['end'] or length)] if obj['enabled'] and engine.layer_path(p, obj) else []
            if selected == item:
                tl.create_rectangle(1, y-11, width+138, y+11, fill='#32415b', outline='')
            tl.create_text(9, y, anchor='w', text=name, font=ui_font(10), fill='#eef3fa')
            tl.create_rectangle(129, y-7, width+129, y+7, fill='#292f3b', outline='')
            last = -1
            for start, end in ranges:
                x0 = int(max(0, start)/length*width)
                x1 = int(min(end, length)/length*width)
                if x1 < 0 or x0 >= width or x1 == last:
                    continue
                tl.create_rectangle(129+x0, y-7, 129+max(x0+1, x1), y+7, fill=color, outline='')
                last = x1
        self._set_time(min(length, self.clock))

    def _on_track(self, event):
        row = event.y//24
        if row >= len(self.rows):
            return
        target = self.rows[row]
        if target == 'audio':
            self.editor.tabs.select(self.editor.output)
        elif target is None:
            self.editor.tabs.select(self.editor.subs)
        else:
            self.editor.layer.select(target)
            self.editor.tabs.select(self.editor.layer)
        self.tracks()
        if event.x >= 129:
            self.seek((event.x - 129)*self.length/max(1, self.timeline.winfo_width()-139))
