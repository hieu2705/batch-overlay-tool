"""Subtitle list and typography controls for the story editor."""
from bisect import bisect_right
import math
import tkinter as tk
from tkinter import colorchooser, filedialog, font, messagebox, simpledialog, ttk
from ui_fonts import ui_font

import story_captions as captions


def _clock(seconds):
    minutes, ms = divmod(round(seconds * 1000), 60000)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02d}:{minutes:02d}:{ms // 1000:02d}.{ms % 1000:03d}'


def _seconds(value):
    parts = value.strip().replace(',', '.').split(':')
    if len(parts) > 3 or not all(p.isdecimal() for p in parts[:-1]):
        raise ValueError
    result = float(parts[-1])
    if not math.isfinite(result) or result < 0 or (len(parts) > 1 and result >= 60):
        raise ValueError
    if len(parts) == 3 and int(parts[1]) >= 60:
        raise ValueError
    return result + sum(int(p) * 60 ** i for i, p in enumerate(reversed(parts[:-1]), 1))


class _CueEditor(simpledialog.Dialog):
    def __init__(self, parent, cue, title):
        self.cue = cue
        super().__init__(parent, title)

    def body(self, master):
        body = ttk.Frame(master, padding=10)
        body.pack(fill='both', expand=True)
        self.times = []
        for col, (label, key) in enumerate((('Bắt đầu', 'start'), ('Kết thúc', 'end'))):
            ttk.Label(body, text=label).grid(row=0, column=col, sticky='w')
            entry = ttk.Entry(body, width=20)
            entry.insert(0, _clock(self.cue[key]))
            entry.grid(row=1, column=col, sticky='ew', padx=(0, 6), pady=4)
            self.times.append(entry)
        ttk.Label(body, text='Nhập số giây hoặc giờ:phút:giây. Ví dụ 12,5 hoặc 00:00:12.500.',
                  style='Muted.TLabel').grid(row=2, column=0, columnspan=2, sticky='w')
        style = ttk.Style(self)
        fg = style.lookup('TLabel', 'foreground') or 'black'
        self.text = tk.Text(body, width=48, height=5, wrap='word', undo=True,
                            font=ui_font(10), padx=6, pady=6, relief='flat',
                            bg=style.lookup('TEntry', 'fieldbackground') or 'white',
                            fg=fg, insertbackground=fg)
        self.text.insert('1.0', self.cue['text'])
        self.text.grid(row=3, column=0, columnspan=2, sticky='ew', pady=(10, 0))
        return self.text

    def buttonbox(self):
        bar = ttk.Frame(self, padding=(12, 5, 12, 12))
        bar.pack(fill='x')
        ttk.Button(bar, text='Lưu  (Ctrl+Enter)', command=self.ok, style='Accent.TButton').pack(side='right')
        ttk.Button(bar, text='Hủy', command=self.cancel).pack(side='right', padx=6)
        self.bind('<Escape>', self.cancel)
        self.text.bind('<Control-Return>', lambda event: (self.ok(), 'break')[1])

    def validate(self):
        try:
            start, end = (_seconds(entry.get()) for entry in self.times)
            text = self.text.get('1.0', 'end-1c').strip()
            if not text or round(end * 1000) <= round(start * 1000):
                raise ValueError
            self.result = captions.validate_cues([dict(start=start, end=end, text=text)])[0]
        except (ValueError, OverflowError):
            messagebox.showwarning('Kiểm tra phụ đề', 'Nhập nội dung và thời gian hợp lệ. '
                                   'Kết thúc phải sau thời điểm bắt đầu.', parent=self)
            return False
        return True


class SubtitlePanel(ttk.Frame):
    def __init__(self, parent, changed, seek, apply_all):
        super().__init__(parent, padding=6)
        self.changed, self.seek = changed, seek
        self.enabled = tk.BooleanVar(self, True)
        self._vars, self._colors = {}, {}
        self._time = 0
        self._loading = True
        top = ttk.Frame(self)
        top.pack(fill='x', pady=(0, 6))
        ttk.Checkbutton(top, text='Hiện phụ đề', variable=self.enabled, command=changed).pack(side='left')
        self.save_btn = ttk.Button(top, text='Xuất SRT…', command=self._save)
        self.save_btn.pack(side='right')
        ttk.Button(top, text='Nhập phụ đề…', command=self.import_file).pack(side='right', padx=5)
        sync = ttk.Frame(self)
        sync.pack(fill='x', pady=(0, 6))
        ttk.Label(sync, text='Dịch thời gian (s)').grid(row=0, column=0, sticky='w')
        self._number(sync, 'delay', 0, 1, -86400, 86400, .1)
        ttk.Label(sync, text='Âm sớm hơn, dương muộn hơn', style='Muted.TLabel').grid(row=0, column=2)
        self._vars['two_lines'] = tk.BooleanVar(self, True)
        self.two_lines_btn = ttk.Checkbutton(top, text='Tối đa 2 dòng', variable=self._vars['two_lines'],
            command=lambda: self._set('two_lines', self._vars['two_lines'].get()))
        self.two_lines_btn.pack(side='left', padx=8)
        share = ttk.Frame(self)
        share.pack(fill='x', pady=(0, 8))
        self.share_btn = ttk.Button(share, text='Áp dụng phụ đề cho tất cả', style='Accent.TButton',
                                    command=apply_all)
        self.share_btn.pack(side='left')
        self.include_queue = tk.BooleanVar(self, False)
        self.queue_btn = ttk.Checkbutton(share, text='Cả các bộ trong hàng đợi', variable=self.include_queue)
        self.queue_btn.pack(side='left', padx=(10, 0))
        tabs = ttk.Notebook(self)
        tabs.pack(fill='both', expand=True)
        content = ttk.Frame(tabs, padding=8)
        typography = ttk.Frame(tabs, padding=8)
        tabs.add(content, text='Nội dung')
        tabs.add(typography, text='Kiểu chữ và vị trí')
        self._build_list(content)
        self._build_style(typography)
        self.load({})

    def _build_list(self, parent):
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(parent, columns=('start', 'end', 'text'), height=5,
                                 show='headings', selectmode='browse')
        for key, title, width in (('start', 'Bắt đầu', 95), ('end', 'Kết thúc', 95), ('text', 'Phụ đề', 165)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor='w' if key == 'text' else 'center', stretch=key == 'text')
        self.tree.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(parent, command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind('<<TreeviewSelect>>', self._selected)
        self.tree.bind('<Double-1>', lambda e: self._edit() if self.tree.identify_row(e.y) else None)
        self.tree.bind('<Return>', lambda e: self._edit())
        self.tree.bind('<Delete>', lambda e: self._delete())
        self.tree.bind('<<ThemeChanged>>', self._theme)
        self._theme()
        row = ttk.Frame(parent)
        row.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(7, 3))
        ttk.Button(row, text='+ Thêm câu', command=lambda: self._edit(new=True)).pack(side='left')
        self.edit_btn = ttk.Button(row, text='Sửa', command=self._edit)
        self.edit_btn.pack(side='left', padx=4)
        self.delete_btn = ttk.Button(row, text='Xóa', command=self._delete)
        self.delete_btn.pack(side='left')
        self.count = ttk.Label(row, style='Muted.TLabel')
        self.count.pack(side='right')
        ttk.Label(parent, style='Muted.TLabel', wraplength=420, justify='left',
                  text='Chọn một câu để xem. Nhấp đúp để sửa chữ và thời gian. '
                       'Bảng và tệp SRT giữ mốc gốc, độ dịch chỉ áp dụng cho video.'
                  ).grid(row=2, column=0, columnspan=2, sticky='w', pady=4)

    def _theme(self, event=None):
        self.tree.tag_configure('active', foreground=ttk.Style(self).lookup('TLabelframe.Label', 'foreground'))

    def _build_style(self, parent):
        title = ttk.Frame(parent)
        title.pack(fill='x')
        self._vars['font'] = tk.StringVar(self)
        self._vars['bold'] = tk.BooleanVar(self)
        families = sorted({n for n in font.families(self) if not n.startswith('@')}, key=str.casefold)
        fonts = ttk.Combobox(title, values=families, textvariable=self._vars['font'],
                             state='readonly', width=18, height=14)
        fonts.pack(side='left', fill='x', expand=True)
        fonts.bind('<<ComboboxSelected>>', lambda e: self._set('font', self._vars['font'].get()))
        ttk.Checkbutton(title, text='Đậm', variable=self._vars['bold'],
                        command=lambda: self._set('bold', self._vars['bold'].get())).pack(side='left', padx=6)
        ttk.Button(title, text='Mặc định', command=self._reset).pack(side='right')
        colors = ttk.Frame(parent)
        colors.pack(fill='x', pady=8)
        for i, (key, name) in enumerate((('color', 'Màu chữ'), ('outline_color', 'Màu viền'), ('box_color', 'Nền chữ'))):
            colors.columnconfigure(i, weight=1, uniform='colors')
            ttk.Label(colors, text=name).grid(row=0, column=i, sticky='w')
            button = tk.Button(colors, text='', relief='flat', borderwidth=0, cursor='hand2',
                               command=lambda k=key: self._pick(k))
            button.grid(row=1, column=i, sticky='ew', padx=(0, 6), pady=3)
            self._colors[key] = button
        fields = ttk.Frame(parent)
        fields.pack(fill='x')
        fields.columnconfigure((0, 2), weight=1)
        controls = [
            ('Cỡ chữ', 'size', 1, 1080), ('Viền', 'outline', 0, 1080),
            ('Đệm nền', 'padding', 0, 1080), ('Độ đậm nền %', 'box_opacity', 0, 100),
            ('Tâm X %', 'x', 0, 100), ('Tâm Y %', 'y', 0, 100),
            ('Rộng tối đa %', 'width', 1, 100),
        ]
        for i, (label, key, lo, hi) in enumerate(controls):
            row, col = divmod(i, 2)
            ttk.Label(fields, text=label).grid(row=row, column=2*col, sticky='w')
            self._number(fields, key, row, 2*col+1, lo, hi)
        ttk.Label(parent, style='Muted.TLabel', wraplength=455,
                  text='Khi giới hạn 2 dòng, tool cân lại câu dài và thu nhỏ chữ nếu cần. '
                       'Cỡ chữ, viền và đệm tính theo pixel ở 1080p.'
                  ).pack(anchor='w', pady=8)

    def _number(self, parent, key, row, col, lo, hi, step=1):
        var = self._vars[key] = tk.StringVar(self)
        spin = ttk.Spinbox(parent, from_=lo, to=hi, increment=step, width=9, textvariable=var)
        spin.grid(row=row, column=col, padx=6, pady=4, sticky='w')

        def update(*args):
            if self._loading:
                return
            try:
                value = float(var.get().replace(',', '.'))
            except ValueError:
                return
            if lo <= value <= hi:
                self._set(key, value)

        def normalize(event):
            var.set(f'{self._style[key]:.4f}'.rstrip('0').rstrip('.'))

        var.trace_add('write', update)
        spin.bind('<FocusOut>', normalize)
        spin.bind('<Return>', normalize)

    def _set(self, key, value):
        if not self._loading and self._style[key] != value:
            self._style[key] = value
            if key == 'delay':
                self.set_time(self._time)
            self.changed()

    def _swatch(self, key):
        color = self._style[key]
        lum = sum(int(color[i:i+2], 16) * factor for i, factor in ((1, .299), (3, .587), (5, .114)))
        fg = 'black' if lum > 140 else 'white'
        self._colors[key].configure(text=color, bg=color, fg=fg, activebackground=color, activeforeground=fg)

    def _pick(self, key):
        color = colorchooser.askcolor(self._style[key], parent=self, title='Chọn màu')[1]
        if color:
            self._set(key, color.upper())
            self._swatch(key)

    def _reset(self):
        style = captions.default_style()
        style['delay'] = self._style['delay']
        self._load_style(style)
        self.changed()

    def _load_style(self, style):
        self._loading = True
        try:
            self._style = style
            for key, var in self._vars.items():
                value = style[key]
                var.set(str(value) if key not in ('font', 'bold', 'two_lines') else value)
            for key in self._colors:
                self._swatch(key)
        finally:
            self._loading = False

    def load(self, state):
        cues = captions.validate_cues(state.get('cues', []))
        style = captions.validate_style(state.get('style', {}))
        self.enabled.set(state.get('enabled', True))
        self._load_style(style)
        self.cues = cues
        self._refresh()

    def get(self):
        return dict(enabled=self.enabled.get(), cues=[dict(cue) for cue in self.cues], style=dict(self._style))

    def set_position(self, x, y):
        self._loading = True
        try:
            for key, value in (('x', x), ('y', y)):
                self._style[key] = round(max(0, min(100, value)), 2)
                self._vars[key].set(self._style[key])
        finally:
            self._loading = False
        self.changed()

    def set_time(self, seconds):
        self._time = seconds
        t = seconds - self._style['delay']
        index = bisect_right(self._starts, t) - 1
        if index < 0 or t >= self.cues[index]['end']:
            index = None
        if index != self._active:
            if self._active is not None:
                self.tree.item(str(self._active), tags=())
            if index is not None:
                self.tree.item(str(index), tags=('active',))
            self._active = index

    def _refresh(self, selection=None):
        self._active = None
        self._starts = [cue['start'] for cue in self.cues]
        self.tree.delete(*self.tree.get_children())
        for i, cue in enumerate(self.cues):
            self.tree.insert('', 'end', iid=str(i), values=(
                _clock(cue['start']), _clock(cue['end']), ' '.join(cue['text'].split())[:250]))
        self.count.config(text=f'{len(self.cues)} câu')
        self.save_btn.config(state='normal' if self.cues else 'disabled')
        self._buttons()
        self.set_time(self._time)
        if selection is not None:
            self.tree.focus(str(selection))
            self.tree.selection_set(str(selection))
            self.tree.see(str(selection))

    def _buttons(self):
        state = 'normal' if self.tree.selection() else 'disabled'
        self.edit_btn.config(state=state)
        self.delete_btn.config(state=state)

    def _selected(self, event):
        self._buttons()
        rows = self.tree.selection()
        if rows:
            cue = self.cues[int(rows[0])]
            at = cue['start'] + min(.1, (cue['end'] - cue['start']) / 2)
            self.seek(max(0, at + self._style['delay']))

    def _edit(self, new=False):
        if new:
            start = max(0, self._time - self._style['delay'])
            pos = bisect_right(self._starts, start)
            end = min(start + 3, self._starts[pos]) if pos < len(self.cues) else start + 3
            cue = dict(start=start, end=end, text='')
        else:
            if not self.tree.selection():
                return
            index = int(self.tree.selection()[0])
            cue = self.cues[index]
        result = _CueEditor(self, cue, 'Thêm câu' if new else 'Sửa phụ đề').result
        if not result:
            return
        if not new:
            del self.cues[index]
        else:
            self.enabled.set(True)
        self.cues.append(result)
        self.cues.sort(key=lambda c: c['start'])
        self._refresh(next(i for i, value in enumerate(self.cues) if value is result))
        self.changed()

    def _delete(self):
        if self.tree.selection() and messagebox.askyesno('Xóa phụ đề', 'Xóa câu đã chọn?', parent=self):
            del self.cues[int(self.tree.selection()[0])]
            self._refresh()
            self.changed()

    def import_file(self, path=None):
        if not path:
            path = filedialog.askopenfilename(parent=self, title='Nhập phụ đề',
                                              filetypes=[('Phụ đề', '*.srt *.vtt *.ass'), ('Tất cả', '*.*')])
        if not path:
            return
        try:
            cues = captions.load_cues(path)
        except (ValueError, OSError) as exc:
            messagebox.showerror('Không đọc được phụ đề', str(exc), parent=self)
            return
        if self.cues and not messagebox.askyesno('Thay phụ đề', 'Thay các câu hiện tại bằng phụ đề mới?',
                                                 parent=self):
            return
        self.cues = cues
        self.enabled.set(True)
        if hasattr(self, 'on_import'):
            self.on_import(str(path))
        self._refresh(0 if cues else None)
        self.changed()

    def _save(self):
        path = filedialog.asksaveasfilename(parent=self, title='Xuất phụ đề SRT', defaultextension='.srt',
                                            filetypes=[('Phụ đề SRT', '*.srt')], confirmoverwrite=True)
        if path:
            try:
                captions.save_srt(path, self.cues)
            except (ValueError, OSError) as exc:
                messagebox.showerror('Không lưu được phụ đề', str(exc), parent=self)
