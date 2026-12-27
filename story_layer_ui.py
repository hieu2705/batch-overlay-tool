"""Layer inspector for a single story project. All edits update the selected layer."""
from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from premiere_motion import load_motions
from story_effects import new_effect
from story_render import IMAGES, LIMITS, MAX_LAYERS, default_project, layer_path, new_layer


_FITS = {'cover': 'Phủ kín khung', 'contain': 'Vừa trong khung', 'width': 'Theo chiều rộng'}
_IMAGES = ' '.join('*' + ext for ext in sorted(IMAGES))
_VIDEOS = '*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.gif *.flv *.wmv'
_DEFAULTS = {item['name']: item for item in default_project()['layers']}


def _merge_motions(current, imported):
    """Do not alter the motion of other layers when a file reuses a preset name."""
    merged = {item['name']: item for item in current}
    names = []
    for motion in imported:
        item = motion.to_dict()
        n = 1
        while item['name'] == 'Không' or (item['name'] in merged and merged[item['name']] != item):
            n += 1
            item['name'] = f'{motion.name[:150]} ({n})'
        names.append(item['name'])
        merged[item['name']] = item
    if len(merged) > 256:
        raise ValueError('Mỗi dự án lưu được tối đa 256 chuyển động.')
    return list(merged.values()), names[0]


class LayerPanel(ttk.Frame):
    def __init__(self, parent, changed):
        super().__init__(parent, padding=6)
        self.changed = changed
        self._updating = True
        self.values, self.sliders, self.fields = {}, {}, {}
        self.enabled, self.mirror = tk.BooleanVar(self), tk.BooleanVar(self)
        head = ttk.Frame(self)
        head.pack(fill='x')
        self.picker = ttk.Combobox(head, state='readonly', width=16, height=12)
        self.picker.pack(side='left', fill='x', expand=True)
        self.picker.bind('<<ComboboxSelected>>', self._choose)
        ttk.Checkbutton(head, text='Hiện lớp', variable=self.enabled,
                        command=lambda: self._set('enabled', self.enabled.get())).pack(side='left', padx=6)
        self.add_btn = ttk.Button(head, text='+ Hiệu ứng', command=self._add)
        self.add_btn.pack(side='right')

        files = ttk.Frame(self)
        files.pack(fill='x', pady=4)
        self.file_btn = ttk.Button(files, command=self.pick_path)
        self.file_btn.pack(side='right')
        self.clear_btn = ttk.Button(files, text='Gỡ tệp', width=7, command=lambda: self._apply(path=''))
        self.clear_btn.pack(side='right', padx=5)
        self.filename = ttk.Label(files, style='Muted.TLabel', width=14)
        self.filename.pack(side='left', fill='x', expand=True)
        actions = ttk.Frame(self)
        actions.pack(fill='x', pady=(0, 5))
        self.front_btn = ttk.Button(actions, text='Lên trước', command=lambda: self._move(1))
        self.back_btn = ttk.Button(actions, text='Ra sau', command=lambda: self._move(-1))
        self.delete_btn = ttk.Button(actions, text='Xóa lớp', command=self._delete)
        for btn in (self.front_btn, self.back_btn, self.delete_btn):
            btn.pack(side='left', padx=(0, 4))
        ttk.Button(actions, text='Đặt lại lớp', command=self._reset).pack(side='right')
        self.notice = ttk.Label(self, style='Muted.TLabel', width=24)
        self.notice.pack(side='bottom', fill='x', pady=(3, 0))
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill='both', expand=True)
        self.layout_tab = self._tab('Bố cục')
        self.motion_tab = self._tab('Chuyển động')
        self.color_tab = self._tab('Màu và phông')
        self._build_layout()
        self._build_motion()
        self._build_color()
        self.load(default_project())

    def _tab(self, title):
        frame = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(frame, text=title)
        frame.columnconfigure((0, 2), weight=1)
        return frame

    def _number(self, parent, row, col, label, key, step=1, slider=False):
        low, high = LIMITS[key]
        var = self.values[key] = tk.StringVar(self)
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky='w')
        if slider:
            self.sliders[key] = tk.DoubleVar(self)
            bar = ttk.Scale(parent, from_=low, to=high, variable=self.sliders[key],
                            command=lambda value: var.set(str(round(float(value)))))
            bar.grid(row=row, column=1, columnspan=2, sticky='ew', padx=6)
            col = 2
        spin = self.fields[key] = ttk.Spinbox(parent, from_=low, to=high, increment=step, width=8,
                                             textvariable=var)
        spin.grid(row=row, column=col + 1, padx=(4, 8), pady=4, sticky='w')
        var.trace_add('write', lambda *_: self._number_changed(key))
        spin.bind('<FocusOut>', lambda _: self._normalize(key))
        spin.bind('<Return>', lambda _: self._normalize(key))

    def _build_layout(self):
        tab = self.layout_tab
        self.fit = ttk.Combobox(tab, values=list(_FITS.values()), state='readonly', width=16)
        self.fit.grid(row=0, column=0, columnspan=2, sticky='ew', padx=(0, 8), pady=3)
        self.fit.bind('<<ComboboxSelected>>', lambda _: self._set('fit', list(_FITS)[self.fit.current()]))
        ttk.Checkbutton(tab, text='Lật ngang', variable=self.mirror,
                        command=lambda: self._set('mirror', self.mirror.get())).grid(row=0, column=2, columnspan=2)
        self._number(tab, 1, 0, 'Tâm X %', 'x', .5)
        self._number(tab, 1, 2, 'Tâm Y %', 'y', .5)
        self._number(tab, 2, 0, 'Tỷ lệ %', 'scale')
        self._number(tab, 2, 2, 'Góc xoay °', 'angle', .5)
        self._number(tab, 3, 0, 'Độ hiển thị %', 'opacity', slider=True)
        ttk.Separator(tab).grid(row=4, column=0, columnspan=4, sticky='ew', pady=6)
        self._number(tab, 5, 0, 'Cắt trái %', 'left')
        self._number(tab, 5, 2, 'Cắt phải %', 'right')
        self._number(tab, 6, 0, 'Cắt trên %', 'top')
        self._number(tab, 6, 2, 'Cắt dưới %', 'bottom')
        ttk.Button(tab, text='Đặt vào giữa', command=lambda: self._apply(x=50, y=50)
                   ).grid(row=7, column=0, columnspan=2, pady=5)
        ttk.Button(tab, text='Bỏ cắt', command=lambda: self._apply(left=0, right=0, top=0, bottom=0)
                   ).grid(row=7, column=2, columnspan=2, pady=5)

    def _build_motion(self):
        tab = self.motion_tab
        self.motion = ttk.Combobox(tab, state='readonly', width=16, height=12)
        self.motion.grid(row=0, column=0, columnspan=2, sticky='ew', padx=(0, 6), pady=(0, 7))
        self.motion.bind('<<ComboboxSelected>>', lambda _: self._set(
            'motion', self.motion.get() if self.motion.current() > 0 else ''))
        ttk.Button(tab, text='Nhập .prfpset…', command=self.import_motion
                   ).grid(row=0, column=2, columnspan=2, sticky='ew', pady=(0, 7))
        self._number(tab, 1, 0, 'Tốc độ ×', 'speed', .05)
        self._number(tab, 1, 2, 'Độ lắc %', 'shake')
        self._number(tab, 2, 0, 'Mức zoom %', 'zoom', slider=True)
        ttk.Separator(tab).grid(row=3, column=0, columnspan=4, sticky='ew', pady=6)
        self._number(tab, 4, 0, 'Bắt đầu (s)', 'start', .1)
        self._number(tab, 4, 2, 'Kết thúc (s)', 'end', .1)
        self._number(tab, 5, 0, 'Bỏ đầu FX (s)', 'offset', .1)
        ttk.Label(tab, text='Kết thúc bằng 0 để hiện đến hết video. Tốc độ, độ lắc và zoom '
                  'chỉ áp dụng cho chuyển động đã chọn. Bỏ đầu FX giúp chọn mốc phát video hiệu ứng.',
                  style='Muted.TLabel', wraplength=410, justify='left'
                  ).grid(row=6, column=0, columnspan=4, sticky='w', pady=5)

    def _build_color(self):
        tab = self.color_tab
        row = ttk.Frame(tab)
        row.grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 5))
        self.swatch = tk.Button(row, relief='flat', cursor='hand2', width=11, command=self._pick_key)
        self.swatch.pack(side='left', padx=(0, 5))
        for label, color in (('Đen', '#000000'), ('Xanh lá', '#00FF00'), ('Tắt xóa phông', '')):
            ttk.Button(row, text=label, width=max(6, len(label)+1), command=lambda c=color: self._apply(key=c)
                       ).pack(side='left', padx=2)
        self._number(tab, 1, 0, 'Ngưỡng %', 'tolerance')
        self._number(tab, 1, 2, 'Mềm viền %', 'softness')
        ttk.Label(tab, text='Bấm ô màu để chọn màu cần xóa. Tệp có sẵn vùng trong suốt '
                            'không cần xóa phông.', wraplength=410, style='Muted.TLabel'
                  ).grid(row=2, column=0, columnspan=4, sticky='w', pady=3)
        ttk.Separator(tab).grid(row=3, column=0, columnspan=4, sticky='ew', pady=6)
        self._number(tab, 4, 0, 'Độ sáng', 'brightness', slider=True)
        self._number(tab, 5, 0, 'Tương phản %', 'contrast', slider=True)
        self._number(tab, 6, 0, 'Bão hòa %', 'saturation', slider=True)

    @property
    def layer(self):
        return self.project['layers'][self.index]

    def load(self, project, index=0):
        self.project = project
        self.select(index)

    def select(self, index):
        self.index = max(0, min(index, len(self.project['layers']) - 1))
        self.rebind()

    def rebind(self):
        """Refresh after the timeline, selection or preview changed the project."""
        self._updating = True
        try:
            layers = self.project['layers']
            layer = self.layer
            self.picker.configure(values=[f'{i+1}. {item["name"]}' for i, item in enumerate(layers)])
            self.picker.current(self.index)
            self.enabled.set(layer['enabled'])
            self.mirror.set(layer['mirror'])
            self.fit.set(_FITS[layer['fit']])
            self.motion.configure(values=['Không'] + [m['name'] for m in self.project['motions']])
            self.motion.set(layer['motion'] or 'Không')
            is_source = layer['kind'] == 'source'
            path = layer_path(self.project, layer)
            self.filename.configure(text=Path(path).name if path else 'Chưa chọn tệp')
            label = {'photo': 'Chọn ảnh…', 'source': 'Đổi ở mục nguồn', 'effect': 'Chọn hiệu ứng…'}
            self.file_btn.configure(text=label[layer['kind']], state='disabled' if is_source else 'normal')
            self.clear_btn.configure(state='normal' if path and not is_source else 'disabled')
            effect = layer['kind'] == 'effect' and self.index >= 2
            for btn, ok in ((self.front_btn, effect and self.index < len(layers)-1),
                            (self.back_btn, effect and self.index > 2),
                            (self.delete_btn, effect and layer['name'] not in _DEFAULTS and len(layers) > 4),
                            (self.add_btn, len(layers) < MAX_LAYERS)):
                btn.configure(state='normal' if ok else 'disabled')
            for key in self.values:
                self._normalize(key)
            video_fx = effect and path and Path(path).suffix.lower() not in IMAGES
            self.fields['offset'].configure(state='normal' if video_fx else 'disabled')
            color = layer['key'] or '#404040'
            light = sum(int(color[i:i+2], 16)*weight for i, weight in ((1, .299), (3, .587), (5, .114)))
            fg = 'black' if light > 140 else 'white'
            self.swatch.configure(text=layer['key'] or 'Chọn màu…', fg=fg, bg=color,
                                  activebackground=color, activeforeground=fg)
            for key in ('tolerance', 'softness'):
                self.fields[key].configure(state='normal' if layer['key'] else 'disabled')
            self.notice.configure(text='Chỉ ẩn hình, vẫn giữ âm thanh video nguồn.' if is_source
                                  else 'Kéo lớp trên khung xem trước để chỉnh vị trí.')
        finally:
            self._updating = False

    def _normalize(self, key):
        old = self._updating
        self._updating = True
        try:
            value = self.layer[key]
            self.values[key].set(f'{value:.4f}'.rstrip('0').rstrip('.'))
            if key in self.sliders:
                self.sliders[key].set(value)
        finally:
            self._updating = old

    def _number_changed(self, key):
        if self._updating:
            return
        low, high = LIMITS[key]
        try:
            value = float(self.values[key].get().replace(',', '.'))
        except ValueError:
            return
        if not low <= value <= high:
            self.notice.configure(text=f'Nhập giá trị từ {low} đến {high}.')
            return
        candidate = dict(self.layer, **{key: value})
        if candidate['left'] + candidate['right'] >= 99 or candidate['top'] + candidate['bottom'] >= 99:
            self.notice.configure(text='Tổng mức cắt của hai cạnh đối diện phải dưới 99%.')
            return
        if candidate['end'] and candidate['end'] <= candidate['start']:
            self.notice.configure(text='Kết thúc cần lớn hơn bắt đầu hoặc bằng 0.')
            return
        if key in self.sliders:
            self.sliders[key].set(value)
        self.notice.configure(text='')
        self._set(key, value)

    def _set(self, key, value):
        if not self._updating and value != self.layer[key]:
            self.layer[key] = value
            self.changed()

    def _apply(self, **changes):
        self.layer.update(changes)
        self.rebind()
        self.changed()

    def _choose(self, event):
        self.select(self.picker.current())
        self.changed()

    def _pick_key(self):
        color = colorchooser.askcolor(self.layer['key'] or '#00FF00', parent=self, title='Màu cần xóa')[1]
        if color:
            self._apply(key=color.upper())

    def pick_path(self, index=None, path=None):
        if index is None:
            index = self.index
        kind = self.project['layers'][index]['kind']
        if kind == 'source':
            return False
        if not path:
            filters = [('Ảnh', _IMAGES)]
            if kind == 'effect':
                filters.insert(0, ('Video và ảnh', _VIDEOS + ' ' + _IMAGES))
            path = filedialog.askopenfilename(parent=self, title='Chọn ảnh' if kind == 'photo'
                                              else 'Chọn hiệu ứng', filetypes=filters)
        if not path:
            return False
        if not Path(path).is_file() or (kind == 'photo' and Path(path).suffix.lower() not in IMAGES):
            messagebox.showerror('Không mở được tệp', 'Kiểm tra đường dẫn và định dạng tệp.', parent=self)
            return False
        self.index = index
        self._apply(path=str(path), enabled=True)
        return True

    def import_motion(self, path=None):
        path = path or filedialog.askopenfilename(parent=self, title='Nhập chuyển động từ Premiere',
                                                  filetypes=[('Premiere Motion', '*.prfpset')])
        if not path:
            return False
        try:
            imported = load_motions(path)
            motions, selected = _merge_motions(self.project['motions'], imported)
        except (ValueError, OSError) as exc:
            messagebox.showerror('Không nhập được chuyển động', str(exc), parent=self)
            return False
        self.project['motions'] = motions
        self.tabs.select(self.motion_tab)
        self._apply(motion=selected)
        self.notice.configure(text=f'Đã nhập {len(imported)} chuyển động. Chọn tên để đổi.')
        return True

    def _add(self):
        layers = self.project['layers']
        if len(layers) >= MAX_LAYERS:
            return
        names = {ly['name'] for ly in layers}
        n = len(layers) - 1
        while f'Hiệu ứng {n}' in names:
            n += 1
        layers.append(new_layer('effect', f'Hiệu ứng {n}', scale=35))
        self.select(len(layers) - 1)
        self.changed()

    def _move(self, step):
        layers = self.project['layers']
        target = self.index + step
        if self.index >= 2 and 2 <= target < len(layers) and layers[target]['kind'] == self.layer['kind'] == 'effect':
            layers[self.index], layers[target] = layers[target], self.layer
            self.select(target)
            self.changed()

    def _delete(self):
        layers = self.project['layers']
        if self.index < 2 or self.layer['kind'] != 'effect' or self.layer['name'] in _DEFAULTS or len(layers) <= 4:
            return
        if messagebox.askyesno('Xóa lớp', 'Bỏ lớp “' + self.layer['name'] + '” khỏi dự án?', parent=self):
            del layers[self.index]
            self.select(self.index)
            self.changed()

    def _reset(self):
        item = self.layer
        if not messagebox.askyesno('Đặt lại lớp', 'Giữ tệp đã chọn và đặt lại các thông số của lớp này?', parent=self):
            return
        defaults = _DEFAULTS.get(item['name'])
        if item.get('quick_fx'):
            defaults = new_effect()
        elif not defaults or defaults['kind'] != item['kind']:
            defaults = new_layer(item['kind'], item['name'], scale=35)
        restored = dict(defaults, path=item['path'], enabled=item['enabled'])
        if restored['motion'] not in {m['name'] for m in self.project['motions']}:
            restored['motion'] = ''
        self._apply(**restored)
