"""Serial folder sets for the story editor, with a separate snapshot per set."""
from copy import deepcopy
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from ui_fonts import ui_font

import story_batch as batch
import story_effects as effects
import story_groups as sets
from story_group_picker import pick_groups
from story_preview import stamp


def completed(group, item):
    # Only skip a video that this queue actually finished in this destination.
    name = item.get('queue_file')
    return bool(name and item['status'].startswith('Xong') and (Path(group['output']) / name).is_file())


def plan_queue(groups, indices, skip_done):
    """Freeze queue order. Never mix job indices or destinations across sets."""
    sets.validate_queue(groups)
    plan, rejected = [], []
    for index in sorted(set(indices)):
        group = groups[index]
        dest = Path(group['output'])
        jobs = []
        for i, item in enumerate(group['data']['jobs']):
            if skip_done and completed(group, item):
                continue
            error = 'Nơi lưu là một tệp' if dest.is_file() else batch.problem(item)
            if error:
                rejected.append(f"{group['name']} • dòng {i+1} • {error}")
            else:
                jobs.append((i, deepcopy(item)))
        if jobs:
            plan.append((index, dest, jobs))
    return plan, rejected


def _table(parent, columns, mode='extended'):
    box = ttk.Frame(parent)
    box.pack(fill='both', expand=True, pady=6)
    tree = ttk.Treeview(box, show='headings', height=5, selectmode=mode,
                        columns=[col[0] for col in columns])
    for field, label, width, fixed in columns:
        tree.heading(field, text=label)
        tree.column(field, width=width, minwidth=width if fixed else 45, stretch=not fixed,
                    anchor='center' if fixed else 'w')
    scroll = ttk.Scrollbar(box, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right', fill='y')
    tree.pack(fill='both', expand=True)
    return tree


class GroupQueue(ttk.Frame):
    """The left pane lists sets, the right tab shows the files in the focused set."""
    def __init__(self, editor, directory, parallel_options, encoders):
        super().__init__(editor.tabs, padding=10)
        self.editor = editor
        self.options, self.encoders = parallel_options, encoders
        self.path = Path(directory) / 'batch_overlay_story_queue.json'
        self.message = 'Thêm các bộ thư mục rồi bấm Render hàng đợi.'
        self.active = None
        self.displayed = None
        self.summary_text = ''
        self.pending = set()
        self.save_error = ''
        self.skip_done = tk.BooleanVar(self, True)
        self.buttons = []
        try:
            self.groups = sets.read_queue(self.path)
        except (ValueError, OSError) as exc:
            self.groups = []
            self.message = f'Không đọc được hàng đợi. {exc}'
            self.path = self.path.with_name('batch_overlay_story_queue_recovered.json')
            try:
                self.groups = sets.read_queue(self.path)
            except (ValueError, OSError):
                self.path = self.path.with_name(f'batch_overlay_story_queue_{time.time_ns()}.json')
        for group in self.groups:
            for item in group['data']['jobs']:
                if item['status'].startswith('Đang') or item['status'] == 'Chờ':
                    item['status'] = ''
        self._left()
        self._details()
        self._bottom()
        self.refresh()

    def _button(self, parent, text, action, *, accent=False):
        button = ttk.Button(parent, text=text, command=action,
                            style='Accent.TButton' if accent else 'TButton')
        button.pack(side='left', padx=(0, 5))
        self.buttons.append(button)
        return button

    def _left(self):
        f = self.pane = ttk.Frame(self.editor, padding=(3, 8, 6, 4))
        ttk.Label(f, text='Render lần lượt từng bộ', font=ui_font(14, 'bold')).pack(anchor='w')
        ttk.Label(f, text='Chạy từ trên xuống. Xuất xong toàn bộ video của một bộ mới chuyển sang bộ kế tiếp.',
                  wraplength=560, style='Muted.TLabel').pack(anchor='w', pady=(3, 12))
        bar = ttk.Frame(f)
        bar.pack(fill='x')
        self.add_many = self._button(bar, '+ Thêm nhiều bộ…', self.browse, accent=True)
        self.add_one = self._button(bar, '+ Thêm bộ hiện tại', self.add_current)
        self.summary = ttk.Label(bar, anchor='e', width=14)
        self.summary.pack(side='right', expand=True, fill='x')
        self.tree = _table(f, [('order', 'STT', 43, True), ('name', 'Bộ thư mục', 94, False),
                               ('count', 'Đã xuất', 73, True), ('state', 'Trạng thái', 124, False),
                               ('fx', 'Hiệu ứng', 137, False), ('dest', 'Nơi lưu', 104, False)])
        self.tree.bind('<<TreeviewSelect>>', self._select)
        self.tree.bind('<Double-1>', self._double)
        actions = ttk.Frame(f)
        actions.pack(fill='x', pady=(2, 8))
        self.up = self._button(actions, '↑ Lên', lambda: self.move(-1))
        self.down = self._button(actions, '↓ Xuống', lambda: self.move(1))
        self.edit = self._button(actions, 'Mở để sửa', self.open_group)
        self.repair = self._button(actions, 'Ghép lại tệp thiếu', self.repair_missing)
        self.remove = self._button(actions, 'Bỏ khỏi hàng', self.remove_groups)
        self.hint = ttk.Label(f, width=1, wraplength=570, style='Muted.TLabel', justify='left')
        self.hint.pack(fill='x')

    def _details(self):
        self.heading = ttk.Label(self, width=36, font=ui_font(11, 'bold'))
        self.heading.pack(fill='x', pady=(1, 8))
        paths = ttk.Frame(self)
        paths.pack(fill='x')
        paths.columnconfigure(1, weight=1)
        self.paths = []
        for i, title in enumerate(('Nguồn', 'Ảnh', 'Phụ đề', 'Nơi lưu', 'Hiệu ứng')):
            ttk.Label(paths, text=title).grid(row=i, column=0, sticky='w', padx=(0, 8), pady=3)
            var = tk.StringVar(self)
            self.paths.append(var)
            ttk.Entry(paths, state='readonly', textvariable=var, width=18).grid(
                row=i, column=1, columnspan=1 if i >= 3 else 2, sticky='ew', pady=2)
        self.change = ttk.Button(paths, text='Đổi…', command=self.change_output, width=7)
        self.change.grid(row=3, column=2, padx=(6, 0))
        self.buttons.append(self.change)
        self.fx_button = ttk.Button(paths, text='Chọn file…', command=self.choose_effect)
        self.fx_button.grid(row=4, column=2, padx=(6, 0))
        self.buttons.append(self.fx_button)
        self.detail_tree = _table(self, [('number', 'Số', 42, True), ('video', 'Video', 205, False),
                                         ('state', 'Trạng thái', 215, False)], 'browse')
        self.detail_tree.bind('<<TreeviewSelect>>', self._detail)
        self.detail = ttk.Label(self, width=1, wraplength=495, style='Muted.TLabel', justify='left')
        self.detail.pack(fill='x', pady=(0, 6))
        options = ttk.Frame(self)
        options.pack(fill='x', pady=(4, 0))
        ttk.Label(options, text='Trong mỗi bộ').pack(side='left')
        self.parallel = ttk.Combobox(options, state='readonly', width=24, values=list(self.options),
                                     textvariable=self.editor.parallel_choice)
        self.parallel.pack(side='left', padx=8)
        self.skip = ttk.Checkbutton(self, text='Bỏ qua video đã xuất xong trong hàng đợi này',
                                    variable=self.skip_done)
        self.skip.pack(anchor='w', pady=(6, 0))

    def _bottom(self):
        self.bar = ttk.Frame(self.editor)
        self.now = ttk.Label(self.bar, width=1, anchor='w', font=ui_font(10, 'bold'))
        self.now.pack(side='left', fill='x', expand=True)
        self.selected = self._button(self.bar, 'Render đã chọn', lambda: self.start(True))
        self.run = self._button(self.bar, '▶  RENDER HÀNG ĐỢI', self.start, accent=True)
        self.stop = ttk.Button(self.bar, text='■  Dừng', command=self.editor.stop_render, state='disabled')
        self.stop.pack(side='left')

    def set_colors(self, colors):
        for tree in self.tree, self.detail_tree:
            for tag, color in (('bad', 'err'), ('good', 'ok'), ('run', 'accent')):
                tree.tag_configure(tag, foreground=colors[color])

    def rows(self):
        return sorted(map(int, self.tree.selection()))

    def index(self):
        rows = self.rows()
        focus = self.tree.focus()
        return int(focus) if focus in self.tree.selection() else rows[0] if rows else None

    def current_output(self):
        i = self.index()
        return self.groups[i]['output'] if i is not None else ''

    def _notify(self, text):
        self.message = text
        self.editor.status(text)

    def _row(self, i):
        group = self.groups[i]
        items = group['data']['jobs']
        count = len(items)
        remaining = [item for item in items if not completed(group, item)]
        done = count - len(remaining)
        problems = sum(bool(batch.problem(item) or item['status'].startswith('Lỗi')) for item in remaining)
        if i == self.active:
            text, tag = 'Đang xuất…', 'run'
        elif i in self.pending:
            text, tag = 'Chờ', ''
        elif done == count:
            text, tag = 'Hoàn tất', 'good'
        elif problems:
            text, tag = f'{problems} cần kiểm tra', 'bad'
        elif any(item['status'] == 'Đã dừng' for item in items):
            text, tag = 'Đã dừng', ''
        else:
            text, tag = 'Sẵn sàng', ''
        output = Path(group['output'])
        fx_name = Path(self._effect_path([i])).name or '—'
        values = (i + 1, group['name'], f'{done}/{count}', text, fx_name, str(Path(output.parent.name) / output.name))
        self.tree.item(str(i), values=values, tags=(tag,))

    def refresh(self, select=None):
        if select is None:
            select = self.rows()
        self.tree.delete(*self.tree.get_children())
        total = 0
        for i, group in enumerate(self.groups):
            self.tree.insert('', 'end', iid=str(i))
            self._row(i)
            total += len(group['data']['jobs'])
        if self.groups:
            ids = [str(i) for i in select if 0 <= i < len(self.groups)] or ['0']
            self.tree.selection_set(ids)
            self.tree.focus(ids[0])
            self.tree.see(ids[0])
        self.summary.config(text=f'{len(self.groups)} bộ  •  {total} video')
        self.hint.config(text='Nhấp đúp ô Hiệu ứng để chọn file riêng cho một bộ. '
                              'Giữ Ctrl hoặc Shift rồi bấm “Chọn file…” để đổi cho nhiều bộ.' if self.groups else
                              'Chọn thư mục cha có các bộ như T18, T19. Mỗi bộ cần thư mục nguon và anh. '
                              'Nếu dùng tên khác, chọn đường dẫn trong Nguồn rồi bấm “+ Xếp hàng bộ này”.')
        self._select()

    def _select(self, event=None):
        rows, i = self.rows(), self.index()
        single = len(rows) == 1
        self.selected.config(text=f'Render đã chọn ({len(rows)})')
        for button, enabled in ((self.up, single and i > 0), (self.down, single and i+1 < len(self.groups)),
                                (self.edit, single), (self.change, single), (self.remove, rows), (self.repair, rows),
                                (self.fx_button, rows), (self.run, self.groups), (self.selected, rows)):
            button.config(state='normal' if enabled and not self.editor.running else 'disabled')
        self.detail_tree.delete(*self.detail_tree.get_children())
        self.displayed = i
        group = self.groups[i] if i is not None else None
        if group:
            data = group['data']
            title = f"{group['name']}   •   {len(data['jobs'])} video"
            self.heading.config(text=title if single else f"Đã chọn {len(rows)} bộ   •   Đang xem {group['name']}")
            paths = [*data['folders'], group['output'], self._effect_path(rows)]
            for n, item in enumerate(data['jobs']):
                self.detail_tree.insert('', 'end', iid=str(n))
                self._file_row(group, n, item)
        else:
            self.heading.config(text='Chọn một bộ để xem từng video')
            paths = [''] * 5
        for var, path in zip(self.paths, paths):
            var.set(path or '—')
        self._detail()
        if not self.editor.running:
            self.now.config(text=self.summary_text or (
                'Sẵn sàng xuất theo thứ tự trong bảng' if self.groups else 'Hàng đợi đang trống'))

    def _effect_path(self, rows):
        files = set()
        for i in rows:
            for item in self.groups[i]['data']['jobs']:
                p = item['project']
                index = effects.find_effect(p)
                files.add(p['layers'][index]['path'] if index is not None else '')
                if len(files) > 1:
                    return 'Nhiều hiệu ứng khác nhau'
        return next(iter(files), '')

    def choose_effect(self):
        rows = self.rows()
        if self.editor.running or not rows:
            return
        previous = Path(self._effect_path(rows))
        path = self.editor.choose_effect_file(previous.parent if previous.is_absolute() else None)
        if not path:
            return
        count = sum(len(self.groups[i]['data']['jobs']) for i in rows)
        target = ', '.join(self.groups[i]['name'] for i in rows[:5])
        if len(rows) > 5:
            target += f' và {len(rows)-5} bộ khác'
        if not messagebox.askyesno('Chọn hiệu ứng cho bộ đã chọn',
                f'Dùng “{Path(path).name}” cho {count} video thuộc {target}?\n\n'
                'Giữ thiết lập lớp phủ của từng video. Những dòng đổi hiệu ứng sẽ được xuất lại '
                'trong lần chạy tiếp theo. Tệp đã xuất vẫn được giữ.', parent=self):
            return
        groups = self.groups.copy()
        try:
            for i in rows:
                data = effects.with_effect_file(groups[i]['data'], path, green=self.editor.fx_green.get())
                groups[i] = dict(groups[i], data=data)
        except (OSError, ValueError) as exc:
            messagebox.showwarning('Kiểm tra hiệu ứng', str(exc), parent=self)
            return
        if self._commit(groups, rows):
            self._notify(f'Đã chọn {Path(path).name} cho {len(rows)} bộ.')

    def _file_row(self, group, n, item):
        status = item['status']
        if not status.startswith(('Đang', 'Lỗi', 'Đã dừng', 'Chờ')):
            status = (status or 'Xong') if completed(group, item) else (batch.problem(item) or 'Sẵn sàng')
        tag = ('good' if status.startswith('Xong') else 'run' if status.startswith('Đang')
               else '' if status in ('Sẵn sàng', 'Chờ', 'Đã dừng') else 'bad')
        self.detail_tree.item(str(n), tags=(tag,), values=(
            item['number'] if item['number'] is not None else n+1,
            Path(item['project']['source']).name, status.replace('\n', ' ')))

    def _detail(self, event=None):
        i, rows = self.displayed, self.detail_tree.selection()
        if i is None or not rows:
            self.detail.config(text='Chọn video để xem ảnh, phụ đề, hiệu ứng và kết quả.')
            return
        item = self.groups[i]['data']['jobs'][int(rows[0])]
        p = item['project']
        files = [Path(p['layers'][0]['path']).name or 'Không có ảnh',
                 Path(item['subtitle']).name or ('Sub đã nhập' if p['subtitles']['cues'] else 'Không có sub')]
        files.extend(Path(layer['path']).name for layer in p['layers'][2:] if layer['enabled'] and layer['path'])
        state = self.detail_tree.set(rows[0], 'state')
        self.detail.config(text='  •  '.join(files)[:110] + '\n' + state[:125])

    def _commit(self, groups, selection):
        try:
            sets.save_queue(groups, self.path)
        except (OSError, ValueError) as exc:
            messagebox.showerror('Không lưu được hàng đợi', str(exc), parent=self.editor)
            return False
        self.groups = groups
        self.editor._sync_subtitle_scope()
        self.summary_text = ''
        self.message = 'Hàng đợi đã lưu.' if groups else 'Thêm bộ thư mục để bắt đầu.'
        self.editor.progress['value'] = 0
        self.editor.lbl.config(text=self.message)
        self.refresh(selection)
        return True

    def add_groups(self, incoming):
        if not incoming or self.editor.running:
            return False
        groups = self.groups.copy()
        positions = {sets.key(group): i for i, group in enumerate(groups)}
        duplicates = [g['name'] for g in incoming if sets.key(g) in positions]
        replace = False
        if duplicates:
            replace = messagebox.askyesnocancel('Bộ đã có trong hàng đợi',
                'Đã có ' + ', '.join(duplicates) + '. Thay bằng thiết lập mới và đặt lại tiến độ những bộ này?'
                '\nChọn Không để giữ bộ cũ và chỉ thêm bộ mới. Video đã xuất vẫn được giữ.', parent=self.editor)
            if replace is None:
                return False
        selected = []
        for group in incoming:
            key = sets.key(group)
            if key in positions:
                if not replace:
                    continue
                groups[positions[key]] = group
            else:
                positions[key] = len(groups)
                groups.append(group)
            selected.append(positions[key])
        if selected and self._commit(groups, selected):
            self.editor.tabs.select(self)
            self._notify(f'Đã xếp {len(selected)} bộ. Kiểm tra nơi lưu trước khi render.')
            return True
        return False

    def add_current(self):
        ed = self.editor
        if ed.running:
            return
        if ed._blank() or ed._folders_changed() or ed.scan_timer is not None or ed.queue_scan_paused:
            messagebox.showwarning('Kiểm tra nguồn', 'Ghép video trong tab Nguồn trước khi thêm bộ này.',
                                   parent=ed)
            return
        output = ed.out.get().strip()
        if not output and ed.data['folders'][0]:
            folder = Path(ed.data['folders'][0])
            if folder.name.casefold() in ('nguon', 'nguồn'):
                output = str(sets.output_for(folder.parent))
        if not output:
            ed.choose_folder(3)
            output = ed.out.get().strip()
        if not output:
            return
        try:
            self.add_groups([sets.capture(ed.data, output)])
        except (ValueError, OSError) as exc:
            messagebox.showwarning('Kiểm tra bộ thư mục', str(exc), parent=ed)

    def browse(self):
        ed = self.editor
        if ed.running:
            return
        source = self.groups[-1]['data']['folders'][0] if self.groups else ed.data['folders'][0]
        initial = str(Path(source).parent.parent) if source else ''
        template = batch.template(ed.p)
        roots, subs = pick_groups(self, initial, template['subtitles']['enabled'])
        groups, errors = [], []
        for root in roots:
            try:
                groups.append(sets.build_group(root, template, subs))
            except (ValueError, OSError) as exc:
                errors.append(f'{root.name} • {exc}')
        if errors:
            messagebox.showwarning('Không thêm được một số bộ', '\n'.join(errors[:8]), parent=self)
        self.add_groups(groups)

    def _double(self, event):
        row = self.tree.identify_row(event.y)
        if not row or self.editor.running:
            return
        if self.tree.identify_column(event.x) == '#5':
            self.tree.focus(row)
            self.tree.selection_set(row)
            self.choose_effect()
            return 'break'
        self.open_group()

    def open_group(self):
        if self.editor.running or len(self.rows()) != 1:
            return
        data = deepcopy(self.groups[self.index()]['data'])
        for item in data['jobs']:
            item.pop('queue_file', None)
            item['status'] = ''
        if self.editor._replace(data):
            self.editor.tabs.select(self.editor.source)
            self.editor.after_idle(lambda: self.editor.status('Sau khi sửa, bấm + Xếp hàng bộ này để cập nhật.'))

    def change_output(self):
        if self.editor.running or len(self.rows()) != 1:
            return
        i = self.index()
        groups = self.groups.copy()
        path = filedialog.askdirectory(parent=self, title='Chọn nơi lưu cho ' + groups[i]['name'],
                                       initialdir=self.current_output())
        if not path or Path(path).resolve() == Path(groups[i]['output']):
            return
        try:
            groups[i] = sets.capture(groups[i]['data'], path)
            self._commit(groups, [i])
        except (ValueError, OSError) as exc:
            messagebox.showwarning('Kiểm tra nơi lưu', str(exc), parent=self)

    def move(self, direction):
        if self.editor.running or len(self.rows()) != 1:
            return
        i = self.index()
        j = i + direction
        groups = self.groups.copy()
        if 0 <= j < len(groups):
            groups[i], groups[j] = groups[j], groups[i]
            self._commit(groups, [j])

    def remove_groups(self):
        rows = self.rows()
        if self.editor.running or not rows:
            return
        if messagebox.askyesno('Bỏ khỏi hàng đợi', f'Bỏ {len(rows)} bộ khỏi hàng đợi? '
                               'Tệp nguồn và video đã xuất vẫn được giữ.', parent=self, default='no'):
            groups = [group for i, group in enumerate(self.groups) if i not in rows]
            self._commit(groups, [min(rows[0], len(groups)-1)])

    def repair_missing(self):
        rows = self.rows()
        if self.editor.running or not rows:
            return
        groups = self.groups.copy()
        count, errors = 0, []
        for i in rows:
            try:
                groups[i] = deepcopy(self.groups[i])
                count += sets.repair_missing(groups[i])
            except (OSError, ValueError) as exc:
                groups[i] = self.groups[i]
                errors.append(f"{groups[i]['name']} • {exc}")
        if count:
            if self._commit(groups, rows):
                self._notify(f'Đã ghép lại {count} video. Các dòng đã xuất vẫn được giữ.')
        else:
            self.refresh(rows)
            self._notify('Chưa tìm thấy tệp mới để ghép vào các dòng bị thiếu.')
        if errors:
            messagebox.showwarning('Kiểm tra thư mục', '\n'.join(errors[:4]), parent=self)

    def busy(self, value):
        for button in self.buttons + [self.skip]:
            button.config(state='disabled' if value else 'normal')
        self.parallel.config(state='disabled' if value else 'readonly')
        self.stop.config(state='normal' if value and self.pending else 'disabled')
        tabs = self.editor.tabs
        for tab in tabs.tabs():
            if tab != tabs.select() and (tab == str(self) or tabs.select() == str(self)):
                tabs.tab(tab, state='disabled' if value else 'normal')
        if not value:
            self._select()

    def start(self, selected_only=False):
        ed = self.editor
        if ed.running or ed.app.rendering or ed.app.update_busy:
            return
        if ed.scan_timer is not None:
            ed._cancel_scan()
            ed._auto_scan()
            return
        indices = self.rows() if selected_only else range(len(self.groups))
        if not indices:
            return
        try:
            plan, rejected = plan_queue(self.groups, indices, self.skip_done.get())
        except (OSError, ValueError) as exc:
            messagebox.showerror('Kiểm tra hàng đợi', str(exc), parent=self)
            return
        total = sum(len(jobs) for _, _, jobs in plan)
        if rejected:
            sample = '\n'.join(rejected[:4])
            msg = f'{len(rejected)} video chưa đủ dữ liệu.\n\n{sample}'
            if not total:
                messagebox.showwarning('Kiểm tra hàng đợi', msg, parent=self)
                self.refresh()
                return
            if not messagebox.askyesno('Kiểm tra hàng đợi', msg +
                    f'\n\nBỏ qua các dòng lỗi và xuất {total} video hợp lệ trong {len(plan)} bộ?',
                    parent=self, default='no'):
                return
        if not total:
            self.refresh()
            self._notify('Đã xuất hết. Bỏ chọn “Bỏ qua video đã xuất xong” nếu muốn xuất lại.')
            return

        self.total, self.rejected = total, len(rejected)
        self.original_selection = self.rows()
        self.plan = iter(plan)
        self.pending = {i for i, _, _ in plan}
        self.group_count = len(plan)
        self.finished_count = self.successes = 0
        self.errors = []
        self.save_error = ''
        self.started = time.monotonic()
        ed.preview.cancel()
        ed.stop.clear()
        ed.parallel_limit = self.options.get(ed.parallel_choice.get(), 1)
        ed.progress['value'] = 0
        ed._busy(True)
        for i in self.pending:
            self._row(i)
        self._advance()

    def _advance(self):
        """Called only on Tk, after the previous set's workers and FX cache have closed."""
        ed = self.editor
        entry = None if ed.stop.is_set() else next(self.plan, None)
        if entry is None:
            self._finish()
            return
        i, destination, jobs = entry
        self.active = i
        self.pending.remove(i)
        group = self.groups[i]
        self.prefix = f"Bộ {self.group_count-len(self.pending)}/{self.group_count}  •  {group['name']}"
        self.now.config(text=f'{self.prefix}   •   {len(jobs)} video')
        ed.status(f'{self.prefix} • Đang chuẩn bị…')
        for n, _ in jobs:
            row = group['data']['jobs'][n]
            row['status'] = 'Chờ'
        self._row(i)
        self.tree.see(str(i))
        self.tree.focus(str(i))
        self.tree.selection_set(str(i))
        self._select()
        codes = {job['project']['encoder'] for _, job in jobs}
        plans = {name: ed.app.resolve_encoder(self.encoders[name]) for name in codes}

        def progress(percent, text):
            if not ed.stop.is_set():
                ed.progress['value'] = (100 * self.finished_count + len(jobs)*percent) / self.total
                ed.lbl.config(text=text)

        def preparing(percent):
            if not ed.stop.is_set():
                ed.lbl.config(text=f'Đang chuẩn bị hiệu ứng dùng chung • {percent}%')

        def work():
            try:
                result = ed._run_batch(jobs, destination, plans, False, 0,
                                       self._status, progress, preparing, self._success)
                errors = result[2]
            except Exception as exc:
                errors = [str(exc)]
            ed.app.post(lambda: self._ended(jobs, errors))

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError as exc:
            ed.stop.set()
            self._ended(jobs, [str(exc)])

    def _status(self, row, text):
        group = self.groups[self.active]
        item = group['data']['jobs'][row]
        item['status'] = text
        if text.startswith(('Đang', 'Đã dừng', 'Lỗi')):
            item.pop('queue_file', None)
        if self.displayed == self.active and self.detail_tree.exists(str(row)):
            self._file_row(group, row, item)
            if text.startswith('Đang'):
                self.detail_tree.see(str(row))
            if self.detail_tree.selection() == (str(row),):
                self._detail()

    def _success(self, row, text, filename):
        self.groups[self.active]['data']['jobs'][row]['queue_file'] = filename
        self.successes += 1
        self._status(row, text)
        self._row(self.active)
        self._checkpoint()

    def _checkpoint(self):
        try:
            sets.save_queue(self.groups, self.path)
            self.save_error = ''
        except (ValueError, OSError) as exc:
            self.save_error = f'Không lưu được tiến độ. {exc}'
            self.editor.app.log(self.save_error)

    def _ended(self, jobs, errors):
        group = self.groups[self.active]
        self.errors.extend(f"{group['name']} • {msg}" for msg in errors)
        for n, _ in jobs:
            item = group['data']['jobs'][n]
            if item['status'] == 'Chờ' or item['status'].startswith('Đang'):
                if errors and not self.editor.stop.is_set():
                    self._status(n, 'Lỗi • ' + errors[0])
                else:
                    self._status(n, 'Xong' if item.get('queue_file') else '')
        i, self.active = self.active, None
        self._row(i)
        if not self.editor.stop.is_set():
            self.finished_count += len(jobs)
            self.editor.progress['value'] = 100 * self.finished_count / self.total
        self._checkpoint()
        self._advance()

    def _finish(self):
        ed = self.editor
        self.pending.clear()
        self.plan = None
        stopped = ed.stop.is_set()
        self.summary_text = f'{self.group_count} bộ trong lượt render  •  {stamp(time.monotonic()-self.started)}'
        ed._busy(False)
        self.refresh(self.original_selection)
        verb = 'Đã dừng' if stopped else 'Đã xuất'
        result = f'{verb} • {self.successes}/{self.total} video • {len(self.errors)} lỗi'
        if self.rejected:
            result += f' • Bỏ qua {self.rejected}'
        self._notify(result)
        if self.errors or self.save_error:
            messages = [self.save_error] if self.save_error else []
            messagebox.showerror('Kiểm tra hàng đợi', '\n\n'.join(messages + self.errors[:4])[:1400], parent=self)
