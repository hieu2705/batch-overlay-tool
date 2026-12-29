"""Select several numbered source sets without opening any media."""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from ui_fonts import ui_font

import story_groups
from story_pairs import _CAPTION, _IMAGE, _VIDEO, _files


def pick_groups(parent, initialdir, use_subs=True):
    path = filedialog.askdirectory(parent=parent, initialdir=initialdir or None,
                                   title='Chọn thư mục cha chứa các bộ hoặc một bộ như T18')
    if path:
        try:
            roots = story_groups.discover(Path(path))
            if not roots:
                raise ValueError('Không tìm thấy bộ nào có cả thư mục nguồn và ảnh.')
        except (OSError, ValueError) as exc:
            messagebox.showwarning('Kiểm tra thư mục', str(exc), parent=parent)
        else:
            dialog = _GroupPicker(parent, roots, use_subs)
            return dialog.result
    return [], bool(use_subs)


def _inventory(root):
    """A subtitle-only access problem must not block an export without subs."""
    try:
        videos, images, _ = story_groups.folders_for(root, False)
        n = len(_files(videos, _VIDEO, 'video nguồn'))
        m = len(_files(images, _IMAGE, 'ảnh'))
    except (OSError, ValueError) as exc:
        return None, None, None, str(exc)
    try:
        folder = story_groups.folders_for(root, True)[2]
        return n, m, len(_files(folder, _CAPTION, 'phụ đề')), ''
    except (OSError, ValueError) as exc:
        return n, m, None, str(exc)


class _GroupPicker(tk.Toplevel):
    def __init__(self, parent, roots, use_subs):
        super().__init__(parent)
        self.withdraw()
        self.title('Thêm nhiều bộ vào hàng đợi')
        owner = parent.winfo_toplevel()
        if owner.winfo_viewable():
            self.transient(owner)
        self.result = [], bool(use_subs)
        self.use_subs = tk.BooleanVar(self, use_subs)
        self.roots = roots
        self.inventory = [_inventory(root) for root in roots]
        body = ttk.Frame(self, padding=14)
        body.pack(fill='both', expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        bar = ttk.Frame(body)
        bar.grid(row=0, column=0, columnspan=2, sticky='ew')
        ttk.Label(bar, text='Chọn bộ cần thêm', font=ui_font(11, 'bold')).pack(side='left')
        ttk.Button(bar, text='Chọn tất cả', command=self._all).pack(side='right')
        ttk.Checkbutton(bar, text='Ghép phụ đề', variable=self.use_subs,
                        command=self._refresh).pack(side='right', padx=12)
        ttk.Label(body, text='Giữ Ctrl hoặc Shift để chọn nhiều bộ. Các bộ được thêm từ trên xuống, '
                  'dùng bố cục và hiệu ứng của dòng hiện tại.', style='Muted.TLabel',
                  wraplength=640).grid(row=1, column=0, columnspan=2, sticky='w', pady=(4, 10))
        columns = [('name', 'Bộ', 115), ('videos', 'Video', 62), ('images', 'Ảnh', 55),
                   ('subs', 'Phụ đề', 68), ('output', 'Nơi xuất', 145), ('status', 'Trạng thái', 195)]
        tree = self.tree = ttk.Treeview(body, columns=[c[0] for c in columns], show='headings',
                                       selectmode='extended', height=min(12, max(5, len(roots))))
        for name, title, width in columns:
            numeric = name in ('videos', 'images', 'subs')
            tree.heading(name, text=title)
            tree.column(name, width=width, minwidth=width if numeric else 80,
                        stretch=not numeric, anchor='center' if numeric else 'w')
        scroll = ttk.Scrollbar(body, command=tree.yview)
        tree.config(yscrollcommand=scroll.set)
        tree.grid(row=2, column=0, sticky='nsew')
        scroll.grid(row=2, column=1, sticky='ns')
        self.hint = ttk.Label(body, width=1, style='Muted.TLabel')
        self.hint.grid(row=3, column=0, columnspan=2, sticky='ew', pady=8)
        footer = ttk.Frame(body)
        footer.grid(row=4, column=0, columnspan=2, sticky='ew')
        self.summary = ttk.Label(footer)
        self.summary.pack(side='left')
        self.add = ttk.Button(footer, text='Thêm vào hàng đợi', style='Accent.TButton', command=self._accept)
        self.add.pack(side='right')
        ttk.Button(footer, text='Hủy', command=self.destroy).pack(side='right', padx=6)
        for i in range(len(roots)):
            tree.insert('', 'end', iid=str(i))
        if len(roots) == 1:
            tree.selection_set('0')
        tree.focus('0')
        self._refresh()
        tree.bind('<<TreeviewSelect>>', self._selection)
        tree.bind('<Control-a>', self._all)
        tree.bind('<Return>', self._accept)
        self.bind('<Escape>', lambda _: self.destroy())
        self.update_idletasks()
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight() - 24 * (int(tree['height']) - 4))
        x = owner.winfo_rootx() + (owner.winfo_width() - self.winfo_reqwidth()) // 2
        y = owner.winfo_rooty() + (owner.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f'+{max(0, x)}+{max(0, y)}')
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        tree.focus_set()
        self.wait_window()

    def _refresh(self):
        subs = self.use_subs.get()
        self.blocked = {}
        for i, (root, (n, m, k, error)) in enumerate(zip(self.roots, self.inventory)):
            if n is None or (subs and k is None):
                status = 'Không đọc được thư mục'
                self.blocked[str(i)] = error
            elif not n:
                status = self.blocked[str(i)] = 'Chưa có video'
            elif not m and subs and not k:
                status = 'Thiếu ảnh và phụ đề'
            elif not m:
                status = 'Thiếu ảnh'
            elif subs and not k:
                status = 'Thiếu phụ đề'
            elif n != m or (subs and n != k):
                status = 'Số tệp chưa khớp'
            else:
                status = 'Chờ ghép theo số'
            counts = tuple('—' if value is None else value for value in (n, m, k if subs else None))
            self.tree.item(str(i), values=(root.name, *counts, str(Path(root.name) / 'clip'), status))
        self._selection()

    def _all(self, event=None):
        self.tree.selection_set([i for i in self.tree.get_children() if i not in self.blocked])
        return 'break'

    def _selection(self, event=None):
        rows = self.tree.selection()
        issue = next((self.blocked[i] for i in rows if i in self.blocked), '')
        active = self.tree.focus() if self.tree.focus() in rows else next(iter(rows), None)
        path = self.roots[int(active)] / 'clip' if active else None
        hint = f'Xuất vào {path}' if path else 'Mỗi bộ lưu vào thư mục clip riêng. Tool giữ nguyên các tệp đã có.'
        self.hint.config(text=issue or hint)
        count = sum(self.inventory[int(i)][0] or 0 for i in rows)
        self.summary.config(text=f'Đã chọn {len(rows)}/{len(self.roots)} bộ   •   {count} video')
        self.add.config(state='normal' if rows and not issue else 'disabled')

    def _accept(self, event=None):
        rows = set(self.tree.selection())
        if rows and not rows.intersection(self.blocked):
            self.result = [root for i, root in enumerate(self.roots) if str(i) in rows], self.use_subs.get()
            self.destroy()
