"""Second workspace: narrated images, configurable overlays and editable captions."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import ttk, colorchooser, filedialog, messagebox
from ui_fonts import ui_font

import psutil

import story_batch as batch
import story_effects as effects
from story_fx_cache import shared_effect
from story_queue import GroupQueue
from story_pairs import scan_pairs
import story_render as engine
from story_layer_ui import LayerPanel
from story_subtitle_ui import SubtitlePanel
from story_preview import Preview, stamp


ENCODERS = {'auto': 'Tự động (ưu tiên GPU)', 'cpu': 'CPU (x264)', 'nvenc': 'NVIDIA NVENC',
            'qsv': 'Intel QuickSync', 'amf': 'AMD AMF'}
PROJECT_TYPES = [('Dự án Làm ảnh', '*.story.json'), ('JSON', '*.json')]
PARALLEL_OPTIONS = {'Tự động (tối đa 3 video)': 3, 'Tối đa 2 video': 2, 'Từng video': 1}
BUILTIN_NAMES = frozenset(m['name'] for m in engine.default_project()['motions'])


class StoryEditor(ttk.Frame):
    def __init__(self, app, directory, ffmpeg, ffprobe, encoder_args):
        super().__init__(app)
        self.app, self.ffmpeg, self.ffprobe = app, ffmpeg, ffprobe
        self.encoder_args = encoder_args
        self.autosave = Path(directory) / 'batch_overlay_story.json'
        self.live = self.running = False
        self.stop = threading.Event()
        self.loading = True
        self.save_timer = None
        self.scan_timer = None
        self.resume_scan = False
        self.queue_scan_paused = False
        self.motion_dir = None
        self.fx_dir = None
        self.fx_folder = tk.StringVar(self)
        self.fx_files = []
        self.folder_controls = []
        self.data = batch.session()
        warning = ''
        if self.autosave.exists():
            try:
                self.data = batch.read_session(self.autosave)
            except (ValueError, OSError) as exc:
                warning = f'Không đọc được bản tự lưu. {exc}'
                self.autosave = self.autosave.with_name('batch_overlay_story_recovered.json')
        self.folder_vars = [tk.StringVar(self) for _ in range(3)]
        self.out = tk.StringVar(self)
        self.values = {}
        self.columnconfigure(0, weight=1, minsize=490)
        self.columnconfigure(1, weight=0, minsize=550)
        self.rowconfigure(1, weight=1)
        self._toolbar()
        self.preview = Preview(self, self)
        self.preview.grid(row=1, column=0, sticky='nsew', padx=(0, 10), pady=(4, 6))
        self.tabs = ttk.Notebook(self)
        self.tabs.grid(row=1, column=1, sticky='nsew', pady=(4, 6))
        self.source = ttk.Frame(self.tabs, padding=9)
        self.layer = LayerPanel(self.tabs, self.changed)
        self.subs = SubtitlePanel(self.tabs, self._captions_changed, self.preview.seek, self._share_subtitles)
        self.subs.on_import = self._import_sub
        self.output = ttk.Frame(self.tabs, padding=10)
        for tab, title in ((self.source, 'Nguồn'), (self.layer, 'Lớp & hiệu ứng'),
                           (self.subs, 'Phụ đề'), (self.output, 'Âm thanh & xuất')):
            self.tabs.add(tab, text=title)
        self._sources()
        self._output()
        self._bottom()
        self.group_queue = GroupQueue(self, directory, PARALLEL_OPTIONS, ENCODERS)
        self.tabs.add(self.group_queue, text='Hàng đợi')
        self.tabs.bind('<<NotebookTabChanged>>', self._tab_changed)
        self._bind_data()
        for var in self.folder_vars:
            var.trace_add('write', self._queue_scan)
        if warning:
            self.status(warning)

    @property
    def item(self):
        return self.data['jobs'][self.data['index']]

    @property
    def p(self):
        return self.item['project']

    def _toolbar(self):
        bar = self.toolbar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(2, 4))
        self.new_button = ttk.Button(bar, text='Dự án mới', command=self.new)
        self.new_button.pack(side='left')
        self.open_button = ttk.Button(bar, text='Mở dự án…', command=self.open)
        self.open_button.pack(side='left', padx=5)
        ttk.Button(bar, text='Lưu dự án…', command=self.save_as).pack(side='left')
        self.active_name = ttk.Label(bar, width=25, font=ui_font(10, 'bold'), anchor='center')
        self.active_name.pack(side='left', fill='x', expand=True, padx=8)
        self.motion_button = ttk.Button(bar, text='Nhập Effects (.prfpset)…', command=self.motion)
        self.motion_button.pack(side='left', padx=6)
        self.share_button = ttk.Button(bar, text='Áp dụng bố cục cho tất cả', command=self.share)
        self.share_button.pack(side='right')

    def _tab_changed(self, event=None):
        queue = self.group_queue
        if self.tabs.select() == str(queue):
            if self.scan_timer is not None:
                self._cancel_scan()
                self.queue_scan_paused = True
            self.preview.cancel()
            self.preview.grid_remove()
            self.toolbar.grid_remove()
            self.single_bar.grid_remove()
            queue.pane.grid(row=1, column=0, sticky='nsew', padx=(0, 10), pady=(4, 6))
            queue.bar.grid(row=2, column=0, columnspan=2, sticky='ew')
            if not self.running:
                queue.refresh()
                self.progress['value'] = 0
                self.lbl.config(text=queue.message)
        else:
            if not self.preview.grid_info():
                queue.bar.grid_remove()
                queue.pane.grid_remove()
                self.toolbar.grid()
                self.single_bar.grid()
                self.preview.grid()
                self.progress['value'] = 0
                self.lbl.config(text='')
                self.preview.refresh()
                if self.queue_scan_paused:
                    self.queue_scan_paused = False
                    self._queue_scan()
            self.preview.tracks()

    def _sources(self):
        f = self.source
        f.columnconfigure(1, weight=1)
        f.rowconfigure(6, weight=1)
        ttk.Label(f, text='Tự ghép theo số khi đủ 3 thư mục', font=ui_font(10, 'bold')).grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 3))
        self.scan_button = ttk.Button(f, text='Quét lại', command=self.scan)
        self.scan_button.grid(row=0, column=2, sticky='ew', padx=(6, 0), pady=(0, 3))
        for i, label in enumerate(('Video nguồn', 'Ảnh nền', 'Phụ đề')):
            ttk.Label(f, text=label).grid(row=i+1, column=0, sticky='w', padx=(0, 9))
            entry = ttk.Entry(f, textvariable=self.folder_vars[i], width=28)
            entry.grid(row=i+1, column=1, sticky='ew')
            button = ttk.Button(f, text='Chọn thư mục…', command=lambda idx=i: self.choose_folder(idx))
            button.grid(row=i+1, column=2, padx=(6, 0), pady=2, sticky='ew')
            self.folder_controls.extend((entry, button))
        pair = ttk.Frame(f)
        pair.grid(row=4, column=0, columnspan=3, sticky='ew', pady=(6, 7))
        line = ttk.Frame(pair)
        line.pack(fill='x', pady=(0, 7))
        ttk.Label(line, text='Effects', font=ui_font(10, 'bold')).pack(side='left', padx=(0, 5))
        self.photo_browse = ttk.Button(line, text='Chọn .prfpset…', command=lambda: self.motion(inline=True))
        self.photo_browse.pack(side='left', padx=(0, 5))
        self.photo_motion = ttk.Combobox(line, state='readonly', width=11, height=12)
        self.photo_motion.pack(side='left', fill='x', expand=True)
        self.photo_motion.bind('<<ComboboxSelected>>', self._choose_photo_motion)
        ttk.Button(line, text='Chỉnh…', width=7, command=self._photo_controls).pack(side='left', padx=5)
        self.photo_share = ttk.Button(line, text='Áp dụng cho mọi ảnh', command=self._share_photo)
        self.photo_share.pack(side='right')
        folder = ttk.Frame(pair)
        folder.pack(fill='x', pady=(0, 4))
        ttk.Label(folder, text='Thư mục FX').pack(side='left', padx=(0, 8))
        self.fx_entry = ttk.Entry(folder, textvariable=self.fx_folder, width=25)
        self.fx_entry.pack(side='left', fill='x', expand=True)
        self.fx_entry.bind('<Return>', self._enter_fx_folder)
        self.fx_entry.bind('<FocusOut>', self._enter_fx_folder)
        self.fx_browse = ttk.Button(folder, text='Chọn thư mục…', command=self._browse_fx_folder)
        self.fx_browse.pack(side='left', padx=(6, 0))
        fx = ttk.Frame(pair)
        fx.pack(fill='x')
        ttk.Label(fx, text='MP4 / PNG', font=ui_font(10, 'bold')).pack(side='left', padx=(0, 5))
        self.fx_button = ttk.Button(fx, text='Chọn file…', command=self._pick_effect, style='Accent.TButton')
        self.fx_button.pack(side='left')
        self.fx_combo = ttk.Combobox(fx, state='readonly', width=12, height=10, postcommand=self._list_effects)
        self.fx_combo.pack(side='left', fill='x', expand=True, padx=5)
        self.fx_combo.bind('<<ComboboxSelected>>', self._pick_listed_effect)
        self.fx_edit = ttk.Button(fx, text='Chỉnh…', width=7, command=self._edit_effect)
        self.fx_edit.pack(side='left')
        self.fx_clear = ttk.Button(fx, text='Bỏ', width=5, command=self._clear_effect)
        self.fx_clear.pack(side='left', padx=(5, 0))
        opts = ttk.Frame(pair)
        opts.pack(fill='x', pady=(4, 0))
        self.fx_green = tk.BooleanVar(self, True)
        self.fx_key = ttk.Checkbutton(opts, text='Xóa phông xanh', variable=self.fx_green,
                                      command=self._set_green)
        self.fx_key.pack(side='left')
        ttk.Label(opts, text='Tự lặp • Tắt tiếng FX', style='Muted.TLabel').pack(side='left', padx=6)
        self.fx_share = ttk.Button(opts, text='Áp dụng lớp phủ cho tất cả', command=self._share_effect)
        self.fx_share.pack(side='right')
        self.count = ttk.Label(f, text='', width=32)
        self.count.grid(row=5, column=0, columnspan=2, sticky='ew', pady=(2, 4))
        self.enqueue = ttk.Button(f, text='+ Xếp hàng bộ này', command=lambda: self.group_queue.add_current())
        self.enqueue.grid(row=5, column=2, sticky='e', padx=(5, 0), pady=(0, 4))
        box = ttk.Frame(f)
        box.grid(row=6, column=0, columnspan=3, sticky='nsew')
        fields = ('number', 'video', 'image', 'sub', 'status')
        self.tree = ttk.Treeview(box, columns=fields, show='headings', selectmode='extended', height=5)
        for field, label, width in zip(fields, ('Số', 'Video', 'Ảnh', 'Phụ đề', 'Trạng thái'),
                                       (35, 110, 90, 102, 137)):
            self.tree.heading(field, text=label)
            self.tree.column(field, width=width, minwidth=30, stretch=field!='number')
        scroll = ttk.Scrollbar(box, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self._select)
        self.tree.bind('<Double-1>', self._double)
        self.row_hint = ttk.Label(f, text='', width=40, anchor='w', style='Muted.TLabel')
        self.row_hint.grid(row=7, column=0, columnspan=3, sticky='ew', pady=5)
        actions = ttk.Frame(f)
        actions.grid(row=8, column=0, columnspan=3, sticky='ew')
        for text, fn in [('Chọn video', self.choose_source), ('Chọn ảnh', lambda: self.layer.pick_path(0)),
                         ('Chọn sub', self.subs.import_file), ('Bỏ dòng', self.remove)]:
            ttk.Button(actions, text=text, command=fn).pack(side='left', padx=(0, 5))
        ttk.Label(f, text='Ctrl / Shift để chọn nhiều dòng. Nhấp đúp ô để thay tệp.\n'
                  'Chỉ lấy tiếng và thời lượng video. Để hiện hình, bật lớp Hình video nguồn.',
                  style='Muted.TLabel', wraplength=495, justify='left').grid(
                      row=9, column=0, columnspan=3, sticky='w', pady=(8, 0))

    def _output(self):
        f = self.output
        f.columnconfigure(1, weight=1)
        ttk.Label(f, text='Video và tiếng nguồn', font=ui_font(11, 'bold')).grid(
            row=0, column=0, columnspan=2, sticky='w')
        self.media_info = ttk.Label(f, text='', style='Muted.TLabel', width=40)
        self.media_info.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(3, 9))
        for i, (k, label, top, step) in enumerate((('trim_start', 'Cắt đầu (s)', 86400, .1),
                    ('trim_end', 'Cắt cuối (s)', 86400, .1), ('volume', 'Âm lượng (%)', 400, 5)), 2):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky='w')
            var = self.values[k] = tk.StringVar(self)
            box = ttk.Spinbox(f, from_=0, to=top, increment=step, textvariable=var, width=12)
            box.grid(row=i, column=1, padx=12, pady=5, sticky='w')
            var.trace_add('write', lambda *_, key=k, high=top: self._number(key, high))
            box.bind('<FocusOut>', lambda e, key=k: self.values[key].set(f'{self.p[key]:g}'))
        ttk.Separator(f).grid(row=5, column=0, columnspan=2, sticky='ew', pady=10)
        for i, (k, label, options) in enumerate((('size', 'Độ phân giải', engine.SIZES),
                ('fps', 'Khung hình / giây', engine.FPS), ('encoder', 'Mã hóa', list(ENCODERS.values()))), 6):
            ttk.Label(f, text=label).grid(row=i, column=0, sticky='w')
            var = self.values[k] = tk.StringVar(self)
            box = ttk.Combobox(f, state='readonly', values=options, textvariable=var, width=25)
            box.grid(row=i, column=1, sticky='w', padx=12, pady=5)
            box.bind('<<ComboboxSelected>>', lambda e, key=k: self._setting(key))
        ttk.Label(f, text='Nền trống').grid(row=9, column=0, sticky='w')
        self.bg_button = ttk.Button(f, command=self.choose_color)
        self.bg_button.grid(row=9,column=1,sticky='w',padx=12,pady=6)
        ttk.Label(f, text='Xuất đồng thời').grid(row=10, column=0, sticky='w')
        self.parallel_choice = tk.StringVar(self, value=next(iter(PARALLEL_OPTIONS)))
        ttk.Combobox(f, state='readonly', values=list(PARALLEL_OPTIONS), width=25,
                     textvariable=self.parallel_choice).grid(row=10, column=1, sticky='w', padx=12, pady=5)
        ttk.Label(f, text='Cắt đầu và cuối rút ngắn cả hình và tiếng. Mốc phụ đề tính từ đầu '
                  'video đã cắt. Nếu sub bám theo nguồn gốc, dịch thời gian âm bằng số giây cắt đầu.\n\n'
                  'Xuất đồng thời áp dụng cho hàng đợi dùng NVIDIA NVENC khi máy đủ bộ nhớ. '
                  'Các thiết lập khác áp dụng cho dòng đang xem. Dùng “Áp dụng bố cục cho tất cả” để sao chép.',
                  justify='left', wraplength=475, style='Muted.TLabel').grid(
                      row=11, column=0, columnspan=2, sticky='w', pady=8)

    def _bottom(self):
        bar = self.single_bar = ttk.Frame(self)
        bar.grid(row=2, column=0, columnspan=2, sticky='ew')
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text='Thư mục xuất').grid(row=0, column=0, sticky='w', padx=(0, 7))
        ttk.Entry(bar, textvariable=self.out, width=20).grid(row=0, column=1, sticky='ew')
        ttk.Button(bar, text='Chọn…', command=lambda:self.choose_folder(3)).grid(row=0,column=2,padx=5)
        self.trial_button = ttk.Button(bar, text='Thử 10s có tiếng', command=lambda:self.export('trial'))
        self.trial_button.grid(row=0,column=3,padx=4)
        self.selected_button = ttk.Button(bar, text='Xuất đã chọn', command=lambda:self.export('selected'))
        self.selected_button.grid(row=0,column=4,padx=4)
        self.render_button = ttk.Button(bar, text='▶  XUẤT TẤT CẢ', style='Accent.TButton',
                                        command=lambda:self.export('all'))
        self.render_button.grid(row=0,column=5,padx=4)
        self.stop_button = ttk.Button(bar, text='■  Dừng', command=self.stop_render, state='disabled')
        self.stop_button.grid(row=0,column=6,padx=(4,0))
        bar = ttk.Frame(self)
        bar.grid(row=3, column=0, columnspan=2, sticky='ew', pady=(4, 0))
        bar.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(bar, maximum=100)
        self.progress.grid(row=0, column=0, sticky='ew')
        self.lbl = ttk.Label(bar, width=74, anchor='w')
        self.lbl.grid(row=0, column=1, sticky='ew', padx=8)
        ttk.Button(bar, text='Mở nơi lưu', command=self.open_output).grid(row=0, column=2)

    def status(self, msg):
        self.lbl.config(text=msg.replace('\n', ' ')[:88])
        self.app.log('[Làm ảnh] ' + msg)

    def _number(self, key, high):
        if self.loading:
            return
        try:
            v = float(self.values[key].get().strip().replace(',', '.'))
            if 0 <= v <= high and self.p[key] != v:
                self.p[key] = v
                self.changed()
        except ValueError:
            pass

    def _setting(self, key):
        value = self.values[key].get()
        if key == 'encoder':
            value = next(k for k, text in ENCODERS.items() if text == value)
        self.p[key] = int(value) if key == 'fps' else value
        self.changed()

    def choose_color(self):
        _, color = colorchooser.askcolor(parent=self, color=self.p['background'])
        if color:
            self.p['background'] = color
            self.bg_button.config(text=color)
            self.changed()

    def source_info(self, info):
        if info:
            sound = 'Có tiếng' if info['audio'] else 'Nguồn không có tiếng'
            self.media_info.config(text=f"{info['w']} × {info['h']}   •   {stamp(info['dur'])}   •   {sound}")
            if not info['audio'] and not self.running:
                self.status('Video nguồn không có tiếng.')
        else:
            self.media_info.config(text='Chưa chọn video nguồn')

    def choose_folder(self, index):
        if index != 3:
            self._cancel_scan()
        folder = filedialog.askdirectory(parent=self, title='Chọn thư mục')
        if folder:
            if index == 3:
                self.out.set(folder)
            else:
                self.folder_vars[index].set(folder)
            self.defer_save()
        elif index != 3:
            self._queue_scan()

    def _cancel_scan(self):
        if self.scan_timer is not None:
            self.after_cancel(self.scan_timer)
            self.scan_timer = None

    def _folder_paths(self):
        return [v.get().strip().strip('"') for v in self.folder_vars]

    def _folders_changed(self):
        return any(bool(a) != bool(b) or Path(a) != Path(b)
                   for a, b in zip(self._folder_paths(), self.data['folders']))

    def _queue_scan(self, *_):
        if self.loading or self.running or not self.live:
            return
        self._cancel_scan()
        if all(self._folder_paths()) and (self._blank() or self._folders_changed()):
            # Coalesce typing, pasted paths and successive folder picker changes.
            self.scan_timer = self.after(450, self._auto_scan)

    def _auto_scan(self):
        self.scan_timer = None
        if not self.live or self.running or self.loading:
            return
        paths = self._folder_paths()
        if not all(paths):
            return
        for label, path in zip(('video', 'ảnh', 'phụ đề'), paths):
            if not Path(path).is_dir():
                self.status(f'Kiểm tra thư mục {label}.')
                return
        self.scan(automatic=True)

    def open_output(self):
        path = (self.group_queue.current_output() if self.tabs.select() == str(self.group_queue)
                else self.out.get().strip())
        if path and Path(path).is_dir():
            os.startfile(str(Path(path).resolve()))
        else:
            self.status('Chưa có thư mục xuất.')

    def choose_source(self):
        path = filedialog.askopenfilename(parent=self, title='Chọn video hoặc tệp tiếng nguồn',
               filetypes=[('Video hoặc âm thanh','*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mp3 *.wav *.m4a *.flac'),
                          ('Tất cả', '*.*')])
        if path:
            self.p['source'] = path
            self.layer.rebind()
            self.preview.clock = 0
            self.changed()

    def _import_sub(self, path):
        self.item.update(subtitle=path, pending=False)

    def _captions_changed(self):
        if not self.loading:
            self.p['subtitles'] = self.subs.get()
            self.changed()

    def _sync_subtitle_scope(self):
        queued = bool(self.group_queue.groups)
        if not queued:
            self.subs.include_queue.set(False)
        self.subs.queue_btn.config(state='normal' if queued and not self.running else 'disabled')
        available = len(self.data['jobs']) > 1 or queued
        self.subs.share_btn.config(state='normal' if available and not self.running else 'disabled')

    def _share_subtitles(self):
        if self.running or self.loading:
            return
        if self.scan_timer is not None or (not self._blank() and self._folders_changed()):
            self.status('Đường dẫn đã đổi. Kiểm tra danh sách trong Nguồn trước khi áp dụng phụ đề.')
            return
        queue = self.group_queue
        include = self.subs.include_queue.get() and bool(queue.groups)
        count = len(self.data['jobs'])
        if count < 2 and not include:
            self.status('Chọn “Cả các bộ trong hàng đợi” để dùng kiểu phụ đề này cho các bộ đã xếp.')
            return
        scope = f'{count} video trong bộ hiện tại' if not self._blank() else 'dòng mẫu'
        if include:
            scope += f' và {len(queue.groups)} bộ trong hàng đợi'
        msg = (f'Áp dụng thiết lập phụ đề cho {scope}?\n\n'
               'Sao chép chế độ hiện chữ, giới hạn dòng, kiểu chữ, vị trí và độ dịch thời gian. '
               'Mỗi video giữ nguyên lời thoại, mốc gốc, ảnh và hiệu ứng.')
        if include:
            msg += '\n\nCác video có thiết lập thay đổi sẽ được xuất lại khi chạy hàng đợi. Tệp cũ vẫn được giữ.'
        if not messagebox.askyesno('Áp dụng phụ đề cho tất cả', msg, parent=self):
            return
        if include:
            groups = deepcopy(queue.groups)
            for group in groups:
                batch.share_subtitles(group['data'], self.p['subtitles'])
            if not queue._commit(groups, queue.rows()):
                return
            self.subs.include_queue.set(False)
        batch.share_subtitles(self.data)
        for i in range(count):
            self._row(i)
        self._count()
        if self.persist():
            self.status(f'Đã áp dụng phụ đề cho {scope}.')
        self.preview.refresh()

    def _sync_photo_motion(self):
        names = [m['name'] for m in self.p['motions']]
        names.sort(key=lambda name: name in BUILTIN_NAMES)
        self.photo_motion.config(values=['Không'] + names)
        self.photo_motion.set(self.p['layers'][0]['motion'] or 'Không')
        self.photo_share.config(state='normal' if len(self.data['jobs']) > 1 and not self.running else 'disabled')

    def _effect_folder(self):
        index = effects.find_effect(self.p)
        current = self.p['layers'][index]['path'] if index is not None else ''
        folder = getattr(self.app, 'vars', {}).get('fx_dir')
        for value in (self.data.get('fx_folder'), Path(current).parent if current else None, self.fx_dir,
                      folder.get() if folder is not None else ''):
            if value and Path(value).is_dir():
                return Path(value)
        return None

    def _browse_fx_folder(self):
        if self.running:
            return
        pending = self.scan_timer is not None
        if pending:
            self._cancel_scan()
        try:
            folder = filedialog.askdirectory(parent=self, title='Chọn thư mục chứa hiệu ứng MP4 hoặc ảnh',
                                              initialdir=str(self._effect_folder() or ''), mustexist=True)
            if folder:
                self.fx_folder.set(folder)
                self._enter_fx_folder()
        finally:
            if pending:
                self._queue_scan()

    def _enter_fx_folder(self, event=None):
        if self.loading or self.running:
            return
        value = self.fx_folder.get().strip().strip('"')
        folder = Path(value)
        try:
            if value and folder.is_file():
                self._apply_effect(folder)
                self._list_effects()
                return
            if not value or not folder.is_dir():
                raise ValueError('Kiểm tra thư mục hiệu ứng hoặc chọn file MP4/PNG.')
            folder = folder.resolve()
            if str(folder) == self.data.get('fx_folder') and event and event.type == tk.EventType.FocusOut:
                return
            self.fx_dir = folder
            self.data['fx_folder'] = str(folder)
            self.fx_folder.set(str(folder))
            self._list_effects()
            self._sync_effect()
            self.defer_save()
            self.status(f'{len(self.fx_files)} tệp hiệu ứng. Chọn trong danh sách MP4 / PNG.'
                        if self.fx_files else 'Thư mục chưa có video hoặc ảnh hiệu ứng.')
        except (ValueError, OSError) as exc:
            self.fx_folder.set(str(self._effect_folder() or ''))
            self.status(str(exc))

    def _list_effects(self):
        folder = self._effect_folder()
        self.fx_files = []
        if folder:
            try:
                self.fx_files = sorted((f for f in folder.iterdir()
                    if f.suffix.lower() in effects.VIDEOS | engine.IMAGES and f.is_file()),
                    key=lambda f: f.name.casefold())
            except OSError:
                self.status('Không đọc được thư mục hiệu ứng. Bấm Thêm hiệu ứng để chọn lại.')
        self.fx_combo.configure(values=[f.name for f in self.fx_files])

    def _sync_effect(self):
        i = effects.find_effect(self.p)
        layer = self.p['layers'][i] if i is not None else None
        path = layer['path'] if layer else ''
        label = Path(path).name if path else 'Chọn nhanh…'
        if path and self.fx_folder.get() and Path(path).parent != Path(self.fx_folder.get()):
            label = 'Đang dùng • ' + str(path)
        self.fx_combo.set(label)
        self.fx_combo.config(state='disabled' if self.running else 'readonly')
        self.fx_button.config(state='disabled' if self.running else 'normal')
        self.fx_key.config(state='disabled' if self.running else 'normal')
        if layer:
            self.fx_green.set(layer['key'].upper() == effects.GREEN)
        for button, available in ((self.fx_edit, i is not None), (self.fx_clear, i is not None),
                                  (self.fx_share, path and len(self.data['jobs']) > 1)):
            button.config(state='normal' if available and not self.running else 'disabled')

    def _pick_listed_effect(self, event=None):
        i = self.fx_combo.current()
        if i >= 0 and i < len(self.fx_files):
            self._apply_effect(self.fx_files[i])

    def _ask_effect_file(self, title, folder, filetypes):
        if self.running:
            return
        # A native picker runs its own event loop. Keep the active job stable while it is open.
        pending = self.scan_timer is not None
        if pending:
            self._cancel_scan()
        try:
            return filedialog.askopenfilename(parent=self, title=title,
                    initialdir=str(folder) if folder and folder.is_dir() else '', filetypes=filetypes)
        finally:
            if pending:
                self._queue_scan()

    def choose_effect_file(self, folder=None):
        videos = ' '.join('*' + ext for ext in sorted(effects.VIDEOS))
        images = ' '.join('*' + ext for ext in sorted(engine.IMAGES))
        return self._ask_effect_file('Chọn video hoặc ảnh làm lớp phủ', folder or self._effect_folder(),
                    [('Video và ảnh', f'{videos} {images}'), ('Video', videos), ('Ảnh', images)])

    def _pick_effect(self):
        path = self.choose_effect_file()
        if path:
            self._apply_effect(Path(path))
            self._list_effects()

    def _apply_effect(self, path):
        if self.running:
            return
        try:
            i = effects.set_effect(self.p, path, green=self.fx_green.get())
        except (OSError, ValueError) as exc:
            self.fx_folder.set(str(self._effect_folder() or ''))
            self._sync_effect()
            messagebox.showerror('Hiệu ứng phủ', str(exc), parent=self)
            return
        self.fx_dir = path.absolute().parent
        self.data['fx_folder'] = str(self.fx_dir)
        self.fx_folder.set(str(self.fx_dir))
        self.layer.select(i)
        self.preview.scroll = max(0, i-3)
        self.changed()
        self.status(f'Đã thêm {path.name} • Chỉnh lớp phủ trong Lớp & hiệu ứng.')

    def _set_green(self):
        i = effects.find_effect(self.p)
        if i is not None and not self.running:
            self.p['layers'][i]['key'] = effects.GREEN if self.fx_green.get() else ''
            self.layer.rebind()
            self.changed()

    def _edit_effect(self):
        i = effects.find_effect(self.p)
        if i is not None:
            self.layer.select(i)
            self.preview.scroll = max(0, i-3)
            self.tabs.select(self.layer)
            self.layer.tabs.select(self.layer.color_tab)
            self.preview.tracks()

    def _clear_effect(self):
        if self.running:
            return
        effects.remove_effect(self.p)
        self.layer.select(0)
        self.preview.scroll = 0
        self.changed()
        self.status('Đã bỏ lớp phủ của dòng đang chọn.')

    def _share_effect(self):
        if self.running or len(self.data['jobs']) < 2:
            return
        count = len(self.data['jobs'])
        if not messagebox.askyesno('Áp dụng lớp phủ',
                f'Dùng “{self.fx_combo.get()}” và thiết lập lớp phủ cho cả {count} video?\n'
                'Giữ nguyên ảnh, chuyển động ảnh, phụ đề, âm thanh và các lớp khác.', parent=self):
            return
        try:
            effects.share_effect(self.data)
        except ValueError as exc:
            messagebox.showerror('Hiệu ứng phủ', str(exc), parent=self)
            return
        for i in range(count):
            self._row(i)
        self._count()
        self.persist()
        self.status(f'Đã áp dụng lớp phủ cho {count} video.')

    def _photo_controls(self):
        self.layer.select(0)
        self.tabs.select(self.layer)
        self.layer.tabs.select(self.layer.motion_tab)
        self.preview.tracks()

    def _preview_photo(self):
        image = self.p['layers'][0]
        name = image['motion'] or 'Không'
        if not image['enabled']:
            self.status('Đã gán hiệu ứng. Bật Hiện lớp ở Ảnh nền để xem.')
        elif not image['path']:
            self.status(f'Effects • {name} • Chọn ảnh hoặc ghép theo số để xem.')
        else:
            self.status(f'Ảnh nền • {name} • {Path(image["path"]).name}')
            if self.live and not self.running and image['motion']:
                self.preview.cancel()
                self.preview.toggle()

    def _choose_photo_motion(self, event=None):
        name = self.photo_motion.get() if self.photo_motion.current() > 0 else ''
        self.p['layers'][0]['motion'] = name
        self.layer.select(0)
        self.changed()
        self._preview_photo()

    def motion(self, *, inline=False):
        path = self._ask_effect_file('Chọn Effects cho ảnh', self.motion_dir,
                                     [('Premiere Motion', '*.prfpset')])
        if not path:
            return
        # Always apply to the photo, even if the last edited layer was an overlay.
        previous = self.layer.index
        self.layer.select(0)
        if not self.layer.import_motion(path):
            self.layer.select(previous)
            return
        self.motion_dir = Path(path).parent
        if not inline:
            # The importer selected Motion already. Re-selecting the layer erases its import notice.
            self.tabs.select(self.layer)
        self._preview_photo()

    def _share_photo(self):
        if self.running or len(self.data['jobs']) < 2:
            return
        name = self.p['layers'][0]['motion'] or 'Không'
        if not messagebox.askyesno('Áp dụng cho mọi ảnh',
                f'Áp dụng “{name}” cùng tốc độ, mức zoom và độ lắc cho {len(self.data["jobs"])} ảnh?\n'
                'Giữ nguyên bố cục, các lớp khác, âm thanh và phụ đề từng dòng.', parent=self):
            return
        try:
            batch.share_photo_motion(self.data)
        except ValueError as exc:
            messagebox.showerror('Effects', str(exc), parent=self)
            return
        for i in range(len(self.data['jobs'])):
            self._row(i)
        self._count()
        self.persist()
        self.status(f'Đã áp dụng “{name}” cho {len(self.data["jobs"])} ảnh.')

    def _double(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid or int(iid) != self.data['index']:
            return
        action = {'#2':self.choose_source, '#3':lambda:self.layer.pick_path(0),
                  '#4':self.subs.import_file}.get(self.tree.identify_column(event.x))
        if action:
            action()

    def _row(self, i):
        item = self.data['jobs'][i]
        p = item['project']
        issue = batch.problem(item)
        status = issue or item['status'] or 'Sẵn sàng'
        tag = 'bad' if issue or status.startswith('Lỗi') else 'good' if status.startswith('Xong') else ''
        blank = self._blank()
        if blank:
            status, tag = 'Chưa chọn video', ''
        name = Path(p['source']).name or '—'
        sub = Path(item['subtitle']).name or ('Đã nhập' if p['subtitles']['cues'] else '—')
        values = (item['number'] if item['number'] is not None else '·', name,
                  Path(p['layers'][0]['path']).name or '—', sub, status)
        if self.tree.exists(str(i)):
            self.tree.item(str(i), values=values, tags=(tag,))
        else:
            self.tree.insert('', 'end', iid=str(i), values=values, tags=(tag,))
        if self.data['index'] == i:
            self.active_name.config(text='Dự án mới' if blank else f'{i+1}/{len(self.data["jobs"])}   •   {name}')
            self.row_hint.config(text=status if issue or item['status'] else '   ·   '.join(values[1:4]))
        return bool(issue)

    def _table(self):
        self.tree.delete(*self.tree.get_children())
        jobs = self.data['jobs']
        for i in range(len(jobs)):
            self._row(i)
        self._count()
        current = str(self.data['index'])
        self.tree.focus(current)
        self.tree.selection_set(current)
        self.tree.see(current)

    def _blank(self):
        return len(self.data['jobs']) == 1 and not self.p['source']

    def _count(self):
        if self._blank():
            self.count.config(text='Không dùng phụ đề? Chọn video và ảnh rồi bấm “Quét lại”.')
            return
        total = len(self.data['jobs'])
        issues = len(self.tree.tag_has('bad'))
        self.count.config(text=f'{total} video   •   {total-issues} sẵn sàng   •   {issues} cần kiểm tra')

    def _bind_data(self):
        self._cancel_scan()
        self.resume_scan = False
        self.queue_scan_paused = False
        self.loading = True
        for var, path in zip(self.folder_vars, self.data['folders']):
            var.set(path)
        self.out.set(self.p['output_dir'])
        self._table()
        self._load_active()
        self.selected_button.config(text='Xuất đã chọn (1)')

    def _load_active(self):
        self.loading = True
        self.preview.cancel()
        self.preview.clock = 0
        self.preview.length = 30
        self.preview.scroll = 0
        self.preview.bitmap = self.preview.bounds = None
        self.preview.canvas.delete('all')
        try:
            batch.resolve_subtitles(self.item)
            if self.item['error'].startswith('Lỗi phụ đề • '):
                self.item['error'] = ''
        except (ValueError, OSError) as exc:
            self.item['error'] = 'Lỗi phụ đề • ' + str(exc)
        self.layer.load(self.p)
        self._sync_photo_motion()
        self.fx_folder.set(str(self._effect_folder() or ''))
        self._list_effects()
        self._sync_effect()
        self.subs.load(self.p['subtitles'])
        self._sync_subtitle_scope()
        for k, v in self.values.items():
            value = self.p[k]
            v.set(ENCODERS[value] if k == 'encoder' else value)
        self.bg_button.config(text=self.p['background'])
        self.source_info({})
        self._row(self.data['index'])
        self._count()
        self.loading = False
        self.preview.tracks()
        self.preview.refresh(50)

    def _select(self, event=None):
        if self.loading:
            return
        rows = self.tree.selection()
        self.selected_button.config(text=f'Xuất đã chọn ({len(rows)})',
                                    state='normal' if rows and not self.running else 'disabled')
        if not rows or str(self.data['index']) in rows and len(rows) > 1:
            return
        idx = int(self.tree.focus() if self.tree.focus() in rows else rows[0])
        if idx != self.data['index']:
            self.data['index'] = idx
            self._load_active()
            self.defer_save()

    def changed(self):
        if self.loading:
            return
        item = self.item
        if not self.running:
            item['status'] = ''
        if item['error'] and self.p['layers'][0]['path'] and (
                not self.data['folders'][2] or self.p['subtitles']['cues']) and not item['pending']:
            item['error'] = ''
        i = self.data['index']
        self._row(i)
        if self.preview.drag is None:
            self._sync_photo_motion()
            self._sync_effect()
        self._count()
        if self.preview.drag is None:
            self.preview.tracks()
        self.preview.refresh()
        self.defer_save()

    def _paths(self):
        # Existing rows must retain their original folders if replacement is canceled.
        if self._blank():
            self.data['folders'] = self._folder_paths()
        for item in self.data['jobs']:
            item['project']['output_dir'] = self.out.get().strip()

    def defer_save(self):
        if self.save_timer:
            self.after_cancel(self.save_timer)
        self.save_timer = self.after(850, self.persist)

    def persist(self):
        if self.save_timer:
            self.after_cancel(self.save_timer)
            self.save_timer = None
        try:
            self._paths()
            batch.save_session(self.data, self.autosave)
            return True
        except (OSError, ValueError) as exc:
            self.status(f'Không tự lưu được. {exc}')
            return False

    def _replace(self, data, *, pairing=False):
        self._cancel_scan()
        if (len(self.data['jobs']) > 1 or self.p['source'] or self.p['subtitles']['cues']
                or self.p['layers'][0]['path'] or (not pairing and any(layer['path'] for layer in self.p['layers']))):
            ok = messagebox.askyesnocancel('Đổi danh sách', 'Lưu dự án hiện tại trước khi thay danh sách?\n'
                      'Chọn Không để bỏ các thay đổi chưa lưu.', parent=self)
            if ok is None or (ok and not self.save_as()):
                return False
        self.data = data
        self._bind_data()
        self.defer_save()
        return True

    def new(self):
        if not self.running:
            self._replace(batch.session(self.p['motions']))

    def open(self):
        self._cancel_scan()
        path = filedialog.askopenfilename(parent=self, title='Mở dự án', filetypes=PROJECT_TYPES)
        if path:
            try:
                self._replace(batch.read_session(path))
            except (OSError, ValueError) as exc:
                messagebox.showerror('Không mở được dự án', str(exc), parent=self)

    def save_as(self):
        path = filedialog.asksaveasfilename(parent=self, title='Lưu dự án gồm đường dẫn và phụ đề',
                                           defaultextension='.story.json', filetypes=PROJECT_TYPES)
        if not path:
            return False
        try:
            self._paths()
            for item in self.data['jobs']:
                if item['pending'] and not item['error']:
                    batch.resolve_subtitles(item)
            batch.save_session(self.data, path)
            self.status('Đã lưu ' + Path(path).name)
            return True
        except (OSError, ValueError) as exc:
            messagebox.showerror('Không lưu được dự án', str(exc), parent=self)
            return False

    def scan(self, *, automatic=False):
        self._cancel_scan()
        if self.running:
            return
        folders = self._folder_paths()
        try:
            pairs = scan_pairs(*folders)
            if not pairs:
                raise ValueError('Thư mục đã chọn chưa có video nguồn.')
            data = batch.session()
            data.update(folders=folders, jobs=batch.from_pairs(pairs, self.p))
            if self.data.get('fx_folder'):
                data['fx_folder'] = self.data['fx_folder']
            for job in data['jobs']:
                job['project']['output_dir'] = self.out.get().strip()
            data['index'] = next((i for i, item in enumerate(data['jobs']) if not item['error']), 0)
            if self._replace(data, pairing=True):
                self.status('Đã tự ghép theo số. ' + self.count['text'] if automatic else self.count['text'])
            else:
                self.loading = True
                try:
                    for var, path in zip(self.folder_vars, self.data['folders']):
                        var.set(path)
                finally:
                    self.loading = False
                self.status('Đã giữ danh sách hiện tại.')
        except (OSError, ValueError) as exc:
            if automatic:
                self.status(str(exc))
            else:
                messagebox.showwarning('Kiểm tra thư mục', str(exc), parent=self)

    def remove(self):
        rows = [int(r) for r in self.tree.selection()]
        if self.running or not rows:
            return
        if messagebox.askyesno('Bỏ dòng', f'Bỏ {len(rows)} dòng khỏi dự án? Tệp gốc vẫn được giữ.',
                               parent=self, default='no'):
            for i in sorted(rows, reverse=True):
                del self.data['jobs'][i]
            if not self.data['jobs']:
                self.data['jobs'].append(batch.job())
            self.data['index'] = min(min(rows), len(self.data['jobs'])-1)
            self._table()
            self._load_active()
            self.defer_save()

    def share(self):
        if self.running:
            return
        if len(self.data['jobs']) < 2:
            self.status('Ghép các video trước khi dùng chung bố cục.')
            return
        msg = (f"Áp dụng bố cục của {Path(self.p['source']).name} cho {len(self.data['jobs'])} dòng?\n\n"
               'Sao chép hiệu ứng, chuyển động, kiểu và độ trễ phụ đề, cắt đầu/cuối, âm lượng và '
               'cài đặt xuất. Giữ nguyên video, ảnh nền và các câu phụ đề riêng của từng dòng.')
        if messagebox.askyesno('Áp dụng bố cục', msg, parent=self):
            batch.share_layout(self.data)
            self._table()
            self.persist()
            self.status('Đã áp dụng bố cục. Từng video vẫn giữ ảnh và phụ đề riêng.')

    def show(self, colors):
        self.live = True
        self.tree.tag_configure('bad', foreground=colors['err'])
        self.tree.tag_configure('good', foreground=colors['ok'])
        self.group_queue.set_colors(colors)
        if self.tabs.select() != str(self.group_queue):
            self.preview.tracks()
            self.preview.refresh()

        if self.resume_scan:
            self.resume_scan = False
            self._queue_scan()

    def hide(self):
        self.resume_scan = self.scan_timer is not None
        self._cancel_scan()
        self.live = False
        self.preview.cancel()
        self.persist()

    def _busy(self, value):
        self._cancel_scan()
        self.running = value
        self.app.set_rendering(value)
        for w in (self.scan_button, self.new_button, self.open_button, self.share_button,
                  self.motion_button, self.photo_browse, self.enqueue, self.fx_entry, self.fx_browse,
                  self.render_button, self.trial_button, self.selected_button, self.preview.play,
                  self.preview.jump_button, *self.folder_controls):
            w.config(state='disabled' if value else 'normal')
        self.stop_button.config(state='normal' if value else 'disabled')
        self.group_queue.busy(value)
        self._sync_subtitle_scope()
        self._sync_photo_motion()
        self._sync_effect()
        self._select()

    def stop_render(self):
        self.stop.set()
        self.status('Đang dừng xuất…')

    def export(self, mode):
        if self.running or self.app.rendering or self.app.update_busy:
            return
        # Never dispatch old row IDs while the user is entering new folders.
        if self.scan_timer is not None:
            self._cancel_scan()
            self._auto_scan()
            return
        if not self._blank() and self._folders_changed():
            self.status('Thư mục đã đổi. Bấm Quét lại hoặc chọn lại các thư mục cũ trước khi xuất.')
            return
        if mode == 'trial':
            rows = [self.data['index']]
        elif mode == 'selected':
            rows = sorted(int(r) for r in self.tree.selection())
        else:
            rows = list(range(len(self.data['jobs'])))
        if not rows:
            return
        self._paths()
        valid = [i for i in rows if not batch.problem(self.data['jobs'][i])]
        if not valid:
            messagebox.showwarning('Thiếu dữ liệu', batch.problem(self.data['jobs'][rows[0]]), parent=self)
            return
        if len(valid) != len(rows) and not messagebox.askyesno(
                'Chưa ghép đủ', f'Bỏ qua {len(rows)-len(valid)} dòng có lỗi và chỉ xuất {len(valid)} dòng hợp lệ?',
                parent=self):
            return
        if not self.out.get().strip():
            self.choose_folder(3)
        if not self.out.get().strip():
            return
        destination = Path(self.out.get().strip()).absolute()
        if destination.is_file() or any(destination.resolve() == Path(self.data['jobs'][i]['project']['source']).resolve().parent
                                        for i in valid):
            messagebox.showwarning('Nơi lưu', 'Chọn thư mục xuất riêng, khác thư mục video nguồn.', parent=self)
            return
        self.preview.cancel()
        self.persist()
        jobs = [(i, deepcopy(self.data['jobs'][i])) for i in valid]
        codecs = {item['project']['encoder'] for _, item in jobs}
        plans = {name: self.app.resolve_encoder(ENCODERS[name]) for name in codecs}
        self._busy(True)
        self.stop.clear()
        self.progress['value'] = 0
        self.status('Đang chuẩn bị xuất…')
        for i in valid:
            self._status(i, 'Chờ')
        self.parallel_limit = PARALLEL_OPTIONS.get(self.parallel_choice.get(), 1)
        threading.Thread(target=self._worker,
                         args=(jobs, destination, plans, mode == 'trial', self.preview.clock),
                         daemon=True).start()

    def _status(self, i, text):
        self.data['jobs'][i]['status'] = text
        self._row(i)
        self._count()

    def _worker(self, jobs, destination, plans, trial, start):
        def progress(percent, text):
            self.progress['value'] = percent
            self.lbl.config(text=text)

        def preparing(percent):
            self.lbl.config(text=f'Đang chuẩn bị hiệu ứng dùng chung • {percent}%')

        result = self._run_batch(jobs, destination, plans, trial, start,
                                 self._status, progress, preparing)
        self.app.post(lambda: self._finished(*result))

    def _run_batch(self, jobs, destination, plans, trial, start, on_status, on_progress,
                   on_preparing, on_success=None):
        """Run exactly one folder. Queue all display callbacks on the Tk thread."""
        post = self.app.post
        t0 = time.monotonic()
        total = len(jobs)
        limit = self._export_workers(jobs, plans, trial)
        if not trial and total > 1:
            self.app.log(f'[Làm ảnh] Xuất tối đa {limit} video cùng lúc.')
        folder = destination / 'Xem thu' if trial else destination
        reserved = set()
        pending = iter(enumerate(jobs))
        schedule = threading.Lock()
        results = [None] * total
        errors = [None] * total

        # Only the Tk queue updates these counters. Retrying a filter or codec
        # may restart at zero, so count each job's progress at most once.
        fractions = [0.] * total
        processed = seconds = frames = 0.
        done = 0

        def report(n, fraction, duration, fps, name):
            nonlocal processed, seconds, frames, done
            delta = fraction - fractions[n]
            if delta < 0 or (delta == 0 and fraction):
                return
            fractions[n] = fraction
            processed += delta
            seconds += duration * delta
            frames += duration * fps * delta
            if fraction == 1:
                done += 1
                if done == total:
                    processed = total
            elapsed = max(.001, time.monotonic() - t0)
            metrics = f'{seconds/elapsed:.2f}×  •  {frames/elapsed:.1f} fps' if processed else 'Đang chuẩn bị'
            queue = f'{done}/{total} xong' if limit > 1 else f'{n+1}/{total}'
            on_progress(100 * processed / total,
                        f'{queue}  •  {processed/total:.0%}  •  {metrics}  •  {stamp(elapsed)}  •  {name}')

        def render(n, i, item, out):
            if self.stop.is_set():
                raise engine.Cancelled()
            p = item['project']
            started = time.monotonic()
            post(lambda: on_status(i, 'Đang xuất…'))
            if p['subtitles']['enabled']:
                batch.resolve_subtitles(item)
            name = Path(p['source']).name
            enc = plans[p['encoder']]
            duration = engine.duration(p, engine.probe(self.ffprobe, p['source'])['dur'])
            if trial:
                duration = min(10, duration - min(max(0, start), max(0, duration-1/p['fps'])))

            def progress(fraction):
                post(lambda: report(n, fraction, duration, p['fps'], name))

            progress(0)
            for codec in ([enc, 'cpu'] if enc != 'cpu' else ['cpu']):
                if self.stop.is_set():
                    raise engine.Cancelled()
                try:
                    result = engine.run(p, self.ffmpeg, self.ffprobe, self.stop, output=out,
                                        at=start if trial else 0, seconds=10 if trial else None,
                                        codec=self.encoder_args(codec, 'balanced'), progress=progress,
                                        report=self.app.log, prepared_fx=prepared.get(i))
                    break
                except RuntimeError as exc:
                    if self.stop.is_set():
                        raise engine.Cancelled() from exc
                    if codec == 'cpu':
                        raise
                    self.app.log(f'Lỗi {codec}, thử lại bằng CPU. {exc}')
            progress(1.)
            elapsed = max(.001, time.monotonic() - started)
            summary = (f'{"Bản thử" if trial else "Xong"} • {duration/elapsed:.2f}× • {elapsed:.1f}s'
                       f' • {codec.upper()} • {out.name}')
            if on_success:
                post(lambda: on_success(i, summary, out.name))
            else:
                post(lambda: on_status(i, summary))
            self.app.log(f'[Làm ảnh] {summary}')
            return duration, result

        def consume():
            while True:
                try:
                    # Only claim a row when a worker is free. Allocate names in
                    # queue order, before a concurrent render can publish a file.
                    with schedule:
                        if self.stop.is_set():
                            return
                        job = next(pending, None)
                        if job is None:
                            return
                        n, (i, item) = job
                        out = batch.next_output(folder, item['project'], reserved)
                    results[n] = render(n, i, item, out)
                except engine.Cancelled:
                    self.stop.set()
                    post(lambda idx=i: on_status(idx, 'Đã dừng'))
                    return
                except Exception as exc:
                    errors[n] = f"{Path(item['project']['source']).name} • {exc}"
                    post(lambda idx=i, msg=str(exc): on_status(idx, 'Lỗi • ' + msg))

        def preparing(percent):
            post(lambda: on_preparing(percent))

        with shared_effect([] if trial else jobs, plans, self.ffmpeg, self.ffprobe, folder,
                           self.stop, self.app.log, preparing) as prepared:
            if limit == 1:
                consume()
            else:
                try:
                    with ThreadPoolExecutor(max_workers=limit) as pool:
                        workers = [pool.submit(consume) for _ in range(limit)]
                        for worker in workers:
                            worker.result()
                except RuntimeError as exc:
                    self.app.log(f'Không khởi động được xuất song song, tiếp tục xuất lần lượt. {exc}')
                    consume()
        elapsed = max(.001, time.monotonic() - t0)
        successes = [result for result in results if result is not None]
        exported_seconds = sum(duration for duration, _ in successes)
        trial_path = successes[0][1] if trial and successes else None
        errors = [message for message in errors if message]
        return len(successes), total, errors, trial_path, elapsed, exported_seconds

    def _export_workers(self, jobs, plans, trial):
        requested = min(3, len(jobs), getattr(self, 'parallel_limit', 1))
        if requested <= 1 or trial or set(plans.values()) != {'nvenc'}:
            return 1
        # Allow four logical CPUs per filter graph and budget for the largest frame.
        gib = 5 if all(item['project']['size'] in ('1280x720', '720x1280') for _, item in jobs) else 7
        try:
            available = psutil.virtual_memory().available
            cpus = os.cpu_count() or 1
        except (psutil.Error, OSError, RuntimeError):
            return 1
        return max(1, min(requested, cpus // 4, available // (gib * 1024**3)))

    def _finished(self, completed, total, errors, trial_path, elapsed, exported_seconds):
        self._busy(False)
        stopped = self.stop.is_set()
        for i, item in enumerate(self.data['jobs']):
            if item['status'] == 'Chờ':
                self._status(i, '')
        action = 'Đã dừng' if stopped else 'Đã xuất'
        metrics = f' • {stamp(elapsed)}'
        if completed and not stopped and not errors:
            metrics += f' • {exported_seconds/elapsed:.2f}×'
        self.status(f'{action} • {completed}/{total} video • {len(errors)} lỗi' + metrics)
        self.persist()
        self.preview.refresh()
        if errors:
            messagebox.showerror('Kiểm tra video xuất', '\n\n'.join(errors[:3])[:1400], parent=self)
        if trial_path and not stopped:
            try:
                os.startfile(str(trial_path))
            except OSError:
                messagebox.showinfo('Đã lưu bản thử', str(trial_path), parent=self)
