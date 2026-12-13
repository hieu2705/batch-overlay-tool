"""Exercise startup checks without a display, a network connection or a real timer."""
import threading
import unittest
from unittest.mock import Mock, patch

import updater

try:
    import update_ui as ui
except ImportError as exc:
    if exc.name not in ('tkinter', '_tkinter'):
        raise
    ui = None


class FakeApp:
    def __init__(self):
        self.timers = {}
        self.pending = []
        self.log = Mock()
        self.rendering = self.update_busy = False

    def after(self, delay, callback):
        self.timers[callback] = delay
        return callback

    def after_cancel(self, key):
        self.timers.pop(key, None)

    def fire_timers(self):
        for callback in list(self.timers):
            del self.timers[callback]
            callback()

    def post(self, callback):
        self.pending.append(callback)

    def drain(self):
        while self.pending:
            self.pending.pop(0)()


@unittest.skipIf(ui is None, 'Tkinter is unavailable')
class StartupUpdateTests(unittest.TestCase):
    def setUp(self):
        self.app = FakeApp()
        self.entered = threading.Event()
        self.resume = threading.Event()
        self.result = updater.Release('2.1', 1024, 'a' * 64, 'New version')
        self.enterContext(patch.object(updater, 'CURRENT_VERSION', '2.0'))
        self.check = self.enterContext(patch.object(updater, 'check_release', side_effect=self._check))
        self.download = self.enterContext(patch.object(updater, 'download_release'))
        self.window = self.enterContext(patch.object(ui, 'UpdateWindow'))
        self.offer = self.enterContext(patch.object(ui, '_offer_update'))
        self.addCleanup(self.resume.set)

    def _check(self, cancel):
        self.worker = threading.current_thread()
        self.cancel = cancel
        self.entered.set()
        self.resume.wait(3)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def start(self):
        ui.schedule_startup_check(self.app)
        self.assertFalse(self.entered.is_set())
        self.assertEqual(list(self.app.timers.values()), [1200])
        self.app.fire_timers()
        self.assertTrue(self.entered.wait(3))
        self.assertIsNot(self.worker, threading.current_thread())

    def finish(self):
        self.resume.set()
        self.worker.join(3)
        self.assertFalse(self.worker.is_alive())
        self.offer.assert_not_called()
        self.app.drain()
        self.download.assert_not_called()

    def test_new_version_offered_once_on_ui_thread(self):
        self.start()
        ui.schedule_startup_check(self.app)
        self.assertFalse(self.app.timers)
        self.finish()
        self.check.assert_called_once_with(self.cancel)
        self.offer.assert_called_once_with(self.app, self.result)
        self.window.assert_not_called()

    def test_no_popup_for_current_or_older_versions_or_errors(self):
        for result in (updater.Release('2.0', 10, 'a' * 64, ''),
                       updater.Release('1.9', 10, 'b' * 64, ''),
                       OSError('offline'), ValueError('invalid signature')):
            with self.subTest(result=result):
                self.app = FakeApp()
                self.result = result
                self.entered.clear()
                self.start()
                self.finish()
                self.offer.assert_not_called()
                self.window.assert_not_called()

    def test_close_before_timer_skips_network(self):
        ui.schedule_startup_check(self.app)
        ui.stop_updates(self.app)
        self.app.fire_timers()
        self.check.assert_not_called()

    def test_manual_open_before_timer_suppresses_scheduled_check(self):
        ui.schedule_startup_check(self.app)
        ui.open_updates(self.app)
        self.app.fire_timers()
        self.check.assert_not_called()
        self.window.assert_called_once()

    def test_close_during_request_ignores_late_result(self):
        self.start()
        ui.stop_updates(self.app)
        self.assertTrue(self.cancel.is_set())
        self.finish()
        self.offer.assert_not_called()

    def test_manual_window_suppresses_late_popup(self):
        self.start()
        ui.open_updates(self.app)
        self.finish()
        self.window.assert_called_once()
        self.offer.assert_not_called()

    def test_close_after_response_before_ui_dispatch(self):
        self.start()
        self.resume.set()
        self.worker.join(3)
        self.assertTrue(self.app.pending)
        ui.stop_updates(self.app)
        self.app.drain()
        self.offer.assert_not_called()
