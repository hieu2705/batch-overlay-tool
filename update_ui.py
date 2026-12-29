"""Non-blocking update dialog. All Tk operations run on the app's UI thread."""
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from ui_fonts import ui_font

import updater
import client_shortcuts


def scan_shortcuts(app):
    """Use the running Windows build, independently of GitHub or network availability."""
    if (sys.platform != 'win32' or not getattr(sys, 'frozen', False)
            or getattr(app, '_scanning_links', False) or app.update_busy or app._closing):
        return
    if not hasattr(app, 'shortcut_status'):
        app.shortcut_status = tk.StringVar(app)
    app.shortcut_status.set('Đang tìm lối tắt cũ trên Desktop và trong Start Menu…')
    app._scanning_links = True
    exe, version = sys.executable, updater.CURRENT_VERSION

    def finish(message, backup=None):
        app._scanning_links = False
        if app._closing:
            return
        app.shortcut_status.set(message)
        app.log(message)
        if backup:
            app.log('Bản sao lối tắt cũ nằm tại ' + backup)

    def scan():
        try:
            result = client_shortcuts.migrate_shortcuts(exe, version)
            count = result['updated']
            text = f"Tìm thấy {result['found']} bản cũ. "
            text += (f'Đã chuyển {count} lối tắt sang v{version}.' if count
                     else 'Không có lối tắt cần chuyển.')
            if result['failed']:
                text = (f"Đã chuyển {count} lối tắt sang v{version}. "
                        f"Chưa chuyển được {result['failed']} lối tắt.")
            app.post(lambda: finish(text, result['backup']))
        except Exception as exc:
            app.post(lambda detail=str(exc): finish(f'Chưa quét được lối tắt. {detail}'))

    try:
        threading.Thread(target=scan, daemon=True).start()
    except RuntimeError as exc:
        finish(f'Chưa quét được lối tắt. {exc}')


def schedule_startup_check(app):
    """Check once after the main window opens. Tk only runs on the main thread."""
    if getattr(app, '_startup_update', None) is not None:
        return
    event = app._startup_update = threading.Event()

    def check():
        try:
            release = updater.check_release(event)
        except updater.UpdateCancelled:
            return
        except Exception as exc:
            if not event.is_set():
                app.log(f'Không kiểm tra được cập nhật khi mở tool. {exc}')
            return
        if release.is_newer and not event.is_set():
            app.post(lambda: None if event.is_set() else _offer_update(app, release))

    def begin():
        app._startup_timer = None
        if not event.is_set():
            try:
                threading.Thread(target=check, daemon=True).start()
            except RuntimeError as exc:
                app.log(f'Không thể bắt đầu kiểm tra cập nhật. {exc}')

    app._startup_timer = app.after(1200, begin)


def _cancel_startup(app):
    timer = getattr(app, '_startup_timer', None)
    if timer is not None:
        app.after_cancel(timer)
        app._startup_timer = None
    event = getattr(app, '_startup_update', None)
    if event is not None:
        event.set()


def _offer_update(app, release):
    if getattr(app, '_update_window', None) is None:
        window = app._update_window = UpdateWindow(app, offer=release)
        window.deiconify()
        window.lift()


def open_updates(app):
    _cancel_startup(app)
    window = getattr(app, '_update_window', None)
    if window is None or not window.winfo_exists():
        window = app._update_window = UpdateWindow(app)
    window.deiconify()
    window.lift()
    return window


def stop_updates(app):
    _cancel_startup(app)
    window = getattr(app, '_update_window', None)
    if window is not None:
        window.after_cancel(window.watch_id)
        if window.job:
            window.cancel_event.set()


class UpdateWindow(tk.Toplevel):
    def __init__(self, app, offer=None):
        super().__init__(app)
        self.withdraw()
        self.app = app
        self.job = self.release = self.archive = None
        self.closing = False
        self.quick_update = False
        self.offering = offer is not None
        heading = f'Đã có Batch Overlay Tool v{offer.version}' if offer else 'Cập nhật Batch Overlay Tool'
        self.title(heading)
        self.transient(app)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.bind('<Escape>', lambda event: self.close())

        body = ttk.Frame(self, padding=18)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=heading, font=ui_font(13, 'bold')).pack(anchor='w')
        self.versions = ttk.Label(body, style='Muted.TLabel')
        self.versions.pack(anchor='w', pady=(4, 14))
        self.status = ttk.Label(body, wraplength=540, justify='left')
        self.status.pack(fill='x')
        self.progress = ttk.Progressbar(body, maximum=100, length=540)
        self.progress.pack(fill='x', pady=(8, 4))
        self.detail = ttk.Label(body, style='Muted.TLabel')
        self.detail.pack(anchor='w')
        box = ttk.LabelFrame(body, text=' Thay đổi trong phiên bản mới nhất ', padding=6)
        box.pack(fill='both', expand=True, pady=(12, 8))
        self.notes = tk.Text(box, width=56, height=7, wrap='word', relief='flat',
                             font=ui_font(10), state='disabled', padx=6, pady=6)
        scroll = ttk.Scrollbar(box, command=self.notes.yview)
        self.notes.config(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.notes.pack(side='left', fill='both', expand=True)
        self.notes.bind('<<ThemeChanged>>', self.style_notes)
        self.style_notes()
        self.hint = ttk.Label(body, style='Muted.TLabel', wraplength=540, justify='left')
        self.hint.pack(fill='x', pady=(0, 8))
        if hasattr(app, 'shortcut_status'):
            local = ttk.LabelFrame(body, text=' Lối tắt trên Desktop và trong Start Menu ', padding=7)
            local.pack(fill='x', pady=(0, 12))
            ttk.Button(local, text='Quét lại lối tắt', command=lambda: scan_shortcuts(app)).pack(side='right')
            ttk.Label(local, textvariable=app.shortcut_status, wraplength=385, justify='left').pack(
                side='left', fill='x', expand=True, padx=(0, 6))

        actions = self.actions = ttk.Frame(body)
        self.check_btn = ttk.Button(actions, text='Kiểm tra lại', command=lambda: self.start('check'))
        self.download_btn = ttk.Button(actions, text='Tải cập nhật', command=lambda: self.start('download'))
        self.cancel_btn = ttk.Button(actions, text='Hủy', command=self.cancel)
        self.install_btn = ttk.Button(actions, text='Cài cập nhật', style='Accent.TButton', command=self.install)
        for button in (self.check_btn, self.download_btn, self.cancel_btn, self.install_btn):
            button.pack(side='left', padx=(0, 6))
        ttk.Button(actions, text='Đóng', command=self.close).pack(side='right')
        if offer:
            self.show_release(offer)
            self.status.config(text='Bấm “Cập nhật ngay” để tải, cài và mở lại tool. '
                               'Thiết lập sẽ được sao chép và lối tắt trên Desktop sẽ mở bản mới.')
            self.offer_actions = ttk.Frame(body)
            self.offer_actions.pack(fill='x')
            self.now_btn = ttk.Button(self.offer_actions, text='Cập nhật ngay', style='Accent.TButton',
                                      command=self.update_now)
            self.now_btn.pack(side='left')
            self.later_btn = ttk.Button(self.offer_actions, text='Để sau', command=self.close)
            self.later_btn.pack(side='right')
            self.sync_buttons()
        else:
            actions.pack(fill='x')
            self.start('check')
        self.update_idletasks()
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        self.minsize(width, height)
        x = app.winfo_rootx() + (app.winfo_width() - width) // 2
        y = app.winfo_rooty() + (app.winfo_height() - height) // 2
        self.geometry(f'+{max(0, x)}+{max(0, y)}')
        self.watch_render()

    def update_now(self):
        if self.app.rendering or self.job or not self.offering:
            return
        self.offering = False
        self.offer_actions.destroy()
        self.actions.pack(fill='x')
        self.quick_update = True
        self.start('download')

    def style_notes(self, event=None):
        style = self.app.style
        self.notes.configure(bg=style.lookup('TEntry', 'fieldbackground') or 'white',
                             fg=style.lookup('TLabel', 'foreground') or 'black')

    def show_release(self, release):
        self.release = release
        version = f'Đang dùng v{updater.CURRENT_VERSION}'
        if release:
            version += f'     •     Trên GitHub v{release.version}     •     {release.size / 1048576:.1f} MiB'
        self.versions.config(text=version)
        self.notes.config(state='normal')
        self.notes.delete('1.0', 'end')
        if release:
            self.notes.insert('1.0', release.notes or 'Chưa có ghi chú cho phiên bản này.')
        self.notes.config(state='disabled')

    def watch_render(self):
        if self.was_rendering != self.app.rendering:
            self.sync_buttons()
        self.watch_id = self.after(300, self.watch_render)

    def sync_buttons(self):
        self.was_rendering = self.app.rendering
        if self.offering:
            self.now_btn.config(state='disabled' if self.was_rendering else 'normal')
            self.hint.config(text='Đang render. Có thể cập nhật sau khi hoàn tất.' if self.was_rendering
                             else 'Bản cũ được giữ lại. Chọn “Để sau” để tiếp tục làm việc.')
            return
        available = self.release and self.release.is_newer and not self.job
        self.check_btn.config(state='disabled' if self.job else 'normal')
        self.download_btn.config(state='normal' if available and not self.archive else 'disabled')
        self.install_btn.config(state='normal' if available and self.archive and not self.was_rendering else 'disabled')
        self.cancel_btn.config(state='normal' if self.job and not self.cancel_event.is_set() else 'disabled')
        if self.was_rendering:
            self.hint.config(text='Có thể tải trong lúc render. Hãy chờ render xong để cài.')
        elif self.quick_update or self.job == 'install':
            self.hint.config(text='Sau khi kiểm tra xong, tool sẽ mở lại bằng phiên bản mới.')
        else:
            self.hint.config(text='Tool sẽ hỏi trước khi cài và giữ lại phiên bản cũ.')

    def install(self):
        if self.job or not self.archive or self.app.rendering:
            return
        prompt = (f'Cài v{self.release.version} vào thư mục riêng và mở bản mới?\n\n'
                  'Tool sẽ sao chép thiết lập, cập nhật lối tắt trên Desktop và đóng cửa sổ hiện tại. '
                  'Bản cũ vẫn được giữ lại.')
        if messagebox.askyesno('Cài cập nhật', prompt, parent=self, default='no'):
            self.start('install')

    def start(self, job):
        if self.job or (job == 'install' and self.app.rendering):
            return
        if job == 'check':
            self.show_release(None)
            self.archive = None
        if job == 'install':
            self.app.update_busy = True
        self.job = job
        self.cancel_event = event = threading.Event()
        self.sync_buttons()
        self.status.config(text={'check': 'Đang kiểm tra phiên bản trên GitHub…',
                                 'download': 'Đang tải bản cập nhật…',
                                 'install': 'Đang chuẩn bị cài đặt…'}[job])
        self.detail.config(text='')
        self.progress.config(value=0, mode='indeterminate')
        self.progress.start(15)
        release, archive = self.release, self.archive
        last = 0

        def progress(done, total):
            nonlocal last
            now = time.monotonic()
            if total and (now - last >= .1 or done == total) and not event.is_set():
                last = now
                self.app.post(lambda: self.show_progress(event, done, total))

        def work():
            result = error = None
            try:
                if job == 'check':
                    result = updater.check_release(event)
                elif job == 'download':
                    result = updater.download_release(release, event, progress)
                else:
                    result = updater.stage_release(release, archive, event, progress)
            except updater.UpdateCancelled:
                event.set()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            self.app.post(lambda: self.finish(result, error))

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError as exc:
            self.finish(None, f'Không thể bắt đầu cập nhật. {exc}')

    def show_progress(self, event, done, total):
        if event is not self.cancel_event or event.is_set() or not self.job:
            return
        percent = min(100, 100 * done / total)
        self.progress.stop()
        self.progress.config(mode='determinate', value=percent)
        self.detail.config(text=f'{percent:.0f}%    •    {done / 1048576:.1f} / {total / 1048576:.1f} MiB')
        if done == total:
            self.status.config(text='Đang kiểm tra gói đã tải…' if self.job == 'download'
                               else 'Đang kiểm tra bản mới trước khi mở…')

    def finish(self, result, error):
        job, self.job = self.job, None
        quick, self.quick_update = self.quick_update, False
        if job == 'install':
            self.app.update_busy = False
        if self.closing:
            self.close()
            return
        self.progress.stop()
        self.progress.config(mode='determinate', value=0)
        self.detail.config(text='')
        if self.cancel_event.is_set():
            self.status.config(text='Đã hủy. Bản đang dùng vẫn giữ nguyên.')
        elif error:
            self.status.config(text=error)
        elif job == 'check':
            self.show_release(result)
            self.status.config(text='Có bản cập nhật mới.' if result.is_newer else 'Bạn đang dùng phiên bản mới nhất.')
        elif job == 'download':
            self.archive = result
            if quick and not self.app.rendering:
                self.start('install')
                return
            self.progress.config(value=100)
            self.status.config(text='Đã tải và kiểm tra gói cập nhật. Sẵn sàng cài đặt.')
        else:
            try:
                self.app.activate_update(result)
                return
            except Exception as exc:
                self.status.config(text=f'Không thể mở bản mới. {exc}')
        self.sync_buttons()

    def cancel(self):
        if self.job:
            self.cancel_event.set()
            self.status.config(text='Đang hủy…')
            self.sync_buttons()

    def close(self):
        if self.job:
            self.closing = True
            self.cancel()
            return
        self.after_cancel(self.watch_id)
        self.app._update_window = None
        self.destroy()
