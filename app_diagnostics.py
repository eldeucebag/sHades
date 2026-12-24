"""Persistent application diagnostics and an always-reachable debug console."""

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import threading
import time
import traceback


class _CaptureHandler(logging.Handler):
    def __init__(self, diagnostics):
        super().__init__(logging.INFO)
        self.diagnostics = diagnostics

    def emit(self, record):
        try:
            self.diagnostics._append(
                record.levelno, self.format(record), record)
        except Exception:
            self.handleError(record)


class _StreamCapture:
    def __init__(self, original, diagnostics, name):
        self._original = original
        self._diagnostics = diagnostics
        self._name = name

    @property
    def encoding(self):
        return getattr(self._original, "encoding", "utf-8")

    def write(self, data):
        text = str(data)
        try:
            result = self._original.write(text)
        finally:
            self._diagnostics.capture_output(self._name, text)
        return result

    def flush(self):
        return self._original.flush()

    def isatty(self):
        return self._original.isatty()

    def fileno(self):
        return self._original.fileno()

    def __getattr__(self, name):
        return getattr(self._original, name)


class DiagnosticLog:
    """Capture Python/Kivy logs and unhandled exceptions to disk and memory."""

    def __init__(self, capacity=500):
        self._lock = threading.RLock()
        self._records = deque(maxlen=capacity)
        self._path = ""
        self._file_handler = None
        self._capture_handler = _CaptureHandler(self)
        self._app = None
        self._sys_hook = None
        self._thread_hook = None
        self._installed = False
        self._root_level = None
        self._streams_installed = False
        self._stdout = None
        self._stderr = None
        self._stream_buffers = {"stdout": "", "stderr": ""}

    @property
    def path(self):
        return self._path

    def configure(self, path, app=None):
        with self._lock:
            if app is not None:
                self._app = app
            if path and (path != self._path or self._file_handler is None):
                if self._file_handler is not None:
                    logging.getLogger().removeHandler(self._file_handler)
                    self._file_handler.close()
                self._path = os.path.abspath(path)
                os.makedirs(os.path.dirname(self._path), exist_ok=True)
                self._records.clear()
                try:
                    with open(self._path, encoding="utf-8",
                              errors="replace") as stream:
                        self._records.extend(stream.readlines()[-500:])
                except FileNotFoundError:
                    pass
                self._file_handler = RotatingFileHandler(
                    self._path, maxBytes=2 * 1024 * 1024,
                    backupCount=3, encoding="utf-8")
                self._file_handler.setFormatter(logging.Formatter(
                    "%(asctime)s %(levelname)s [%(name)s] %(message)s"))
                self._file_handler.setLevel(logging.INFO)
            if not self._installed:
                root = logging.getLogger()
                root.addHandler(self._capture_handler)
                if root.level > logging.INFO:
                    self._root_level = root.level
                    root.setLevel(logging.INFO)
                logging.captureWarnings(True)
                self._sys_hook = sys.excepthook
                sys.excepthook = self._handle_sys_exception
                if hasattr(threading, "excepthook"):
                    self._thread_hook = threading.excepthook
                    threading.excepthook = self._handle_thread_exception
                self._installed = True
                self._install_stream_capture()

    def _install_stream_capture(self):
        if self._streams_installed:
            return
        self._stdout, self._stderr = sys.stdout, sys.stderr
        sys.stdout = _StreamCapture(self._stdout, self, "stdout")
        sys.stderr = _StreamCapture(self._stderr, self, "stderr")
        self._streams_installed = True

    def capture_output(self, stream, text):
        with self._lock:
            buffer = self._stream_buffers[stream] + text
            lines = buffer.split("\n")
            self._stream_buffers[stream] = lines.pop()
            if len(self._stream_buffers[stream]) > 16384:
                self._stream_buffers[stream] = \
                    self._stream_buffers[stream][-16384:]
        for line in lines:
            line = line.rstrip("\r")
            if not line:
                continue
            is_error = bool(re.search(
                r"\[ERROR\s*\]|\[CRITICAL\s*\]|"
                r"Traceback \(most recent call last\)|"
                r"Fatal Python error|\b(error|exception|failed|failure|fatal)"
                r"\b", line, re.IGNORECASE))
            level = logging.ERROR if is_error else logging.INFO
            self._append(level, "[%s] %s" % (stream, line))

    def _append(self, level, text, record=None):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        entry = "%s %s %s" % (
            stamp, logging.getLevelName(level), str(text).rstrip())
        with self._lock:
            self._records.append(entry)
            app = self._app
            file_handler = self._file_handler
            if file_handler is not None:
                try:
                    file_handler.acquire()
                    if record is not None:
                        file_handler.emit(record)
                    else:
                        file_handler.stream.write(entry + "\n")
                        file_handler.flush()
                except Exception:
                    pass
                finally:
                    file_handler.release()
        if level >= logging.ERROR and app is not None:
            try:
                app._diagnostics_error(entry)
            except Exception:
                pass

    def snapshot(self):
        with self._lock:
            return list(self._records)

    def close(self):
        with self._lock:
            logging.getLogger().removeHandler(self._capture_handler)
            if self._root_level is not None:
                logging.getLogger().setLevel(self._root_level)
                self._root_level = None
            if self._sys_hook is not None \
                    and sys.excepthook == self._handle_sys_exception:
                sys.excepthook = self._sys_hook
            if (self._thread_hook is not None
                    and threading.excepthook == self._handle_thread_exception):
                threading.excepthook = self._thread_hook
            if self._file_handler is not None:
                self._file_handler.close()
                self._file_handler = None
                self._path = ""
            if self._streams_installed:
                if isinstance(sys.stdout, _StreamCapture) \
                        and sys.stdout._diagnostics is self:
                    sys.stdout = self._stdout
                if isinstance(sys.stderr, _StreamCapture) \
                        and sys.stderr._diagnostics is self:
                    sys.stderr = self._stderr
                self._streams_installed = False
            self._installed = False

    def log_exception(self, source, exc_type, exc, tb):
        if exc is None:
            return
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        message = "%s\n%s" % (source, text)
        record = logging.LogRecord(
            "sHades.diagnostics", logging.ERROR, "", 0,
            message, (), None)
        self._append(logging.ERROR, message, record)

    def _handle_sys_exception(self, exc_type, exc, tb):
        self.log_exception("Uncaught main-thread exception", exc_type, exc, tb)
        if self._sys_hook is not None:
            self._sys_hook(exc_type, exc, tb)

    def _handle_thread_exception(self, args):
        thread_name = getattr(args.thread, "name", "<unknown>")
        self.log_exception(
            "Uncaught exception in thread %s" % thread_name,
            args.exc_type, args.exc_value, args.exc_traceback)
        if self._thread_hook is not None:
            self._thread_hook(args)

    def install_kivy_exception_handler(self):
        """Persist Kivy event-loop exceptions before Kivy re-raises them."""
        try:
            from kivy.base import ExceptionHandler, ExceptionManager
        except Exception:
            return
        with self._lock:
            if getattr(self, "_kivy_handler", None) is not None:
                return
            diagnostics = self

            class _KivyDiagnosticsHandler(ExceptionHandler):
                def handle_exception(self, exception):
                    diagnostics.log_exception(
                        "Uncaught Kivy event-loop exception",
                        type(exception), exception,
                        exception.__traceback__)
                    return ExceptionManager.RAISE

            self._kivy_handler = _KivyDiagnosticsHandler()
            ExceptionManager.add_handler(self._kivy_handler)


DIAGNOSTICS = DiagnosticLog()


class DiagnosticsMixin:
    """Window-pinned error indicator and a readable, copyable log viewer."""

    def _init_diagnostics(self):
        try:
            from main import _log_path
            directory = os.path.dirname(_log_path())
        except Exception:
            from client_widgets import _app_data_dir
            directory = _app_data_dir()
        path = os.path.join(directory, "sHades_debug.log")
        try:
            DIAGNOSTICS.configure(path, app=self)
        except OSError as exc:
            print("debug log path unavailable (%s): %r"
                  % (path, exc), file=sys.stderr, flush=True)
            try:
                from client_widgets import _app_data_dir
                fallback = os.path.join(
                    _app_data_dir(), "sHades_debug.log")
                DIAGNOSTICS.configure(fallback, app=self)
            except OSError as fallback_exc:
                print("debug log fallback unavailable: %r"
                      % fallback_exc, file=sys.stderr, flush=True)
                DIAGNOSTICS.configure(None, app=self)
        DIAGNOSTICS.install_kivy_exception_handler()
        self._diagnostic_error_count = 0
        self._diagnostic_badge = None
        previous_errors = [
            row for row in DIAGNOSTICS.snapshot()
            if " ERROR " in row]
        if previous_errors:
            self._diagnostic_error_count = len(previous_errors) - 1
            from kivy.clock import Clock
            Clock.schedule_once(
                lambda dt: self._show_diagnostic_error(previous_errors[-1]), 0)

    def _diagnostics_error(self, entry):
        try:
            from kivy.clock import Clock
            Clock.schedule_once(
                lambda dt, line=entry: self._show_diagnostic_error(line), 0)
        except Exception:
            pass

    def _show_diagnostic_error(self, entry):
        self._diagnostic_error_count += 1
        try:
            from kivy.core.window import Window
            from kivy.metrics import dp
            from kivy.uix.button import Button
        except Exception:
            return
        if self._diagnostic_badge is None:
            self._diagnostic_badge = Button(
                text="", size_hint=(None, None),
                size=(dp(56), dp(32)), background_normal="",
                background_color=(0.72, 0.12, 0.12, 1),
                color=(1, 1, 1, 1), font_size="12sp")
            self._diagnostic_badge.bind(
                on_release=lambda *_: self._open_debug_console())

            def place(*_):
                self._diagnostic_badge.pos = (
                    max(0, Window.width - self._diagnostic_badge.width
                        - dp(8)),
                    max(0, Window.height - self._diagnostic_badge.height
                        - dp(8)))

            Window.bind(size=place)
            self._diagnostic_badge._place = place
            Window.add_widget(self._diagnostic_badge)
            place()
        self._diagnostic_badge.text = "ERR %d" % self._diagnostic_error_count
        self._diagnostic_badge.opacity = 1
        self._diagnostic_badge.disabled = False

    def _open_debug_console(self):
        from kivy.clock import Clock
        from kivy.metrics import dp, sp
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.button import Button
        from kivy.uix.label import Label
        from kivy.uix.popup import Popup
        from kivy.uix.scrollview import ScrollView

        self._diagnostic_error_count = 0
        if self._diagnostic_badge is not None:
            self._diagnostic_badge.opacity = 0
            self._diagnostic_badge.disabled = True

        body = BoxLayout(orientation="vertical", spacing=dp(6),
                         padding=dp(8))
        path = Label(
            text=DIAGNOSTICS.path or "debug log unavailable",
            size_hint_y=None, height=dp(28),
            color=self.theme_colors["text_dim"], font_size=sp(10),
            halign="left", valign="middle")
        body.add_widget(path)
        scroll = ScrollView(do_scroll_x=False)
        output = Label(
            text="", size_hint_y=None, color=self.theme_colors["text"],
            font_size=sp(10), halign="left", valign="top",
            markup=False)
        output.bind(
            width=lambda _w, width: setattr(
                output, "text_size", (max(width, dp(20)), None)),
            texture_size=lambda _w, size: setattr(
                output, "height", max(size[1], dp(24))))
        scroll.add_widget(output)
        body.add_widget(scroll)
        actions = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(6))
        copy = Button(text="copy recent log")
        close = Button(text="close")
        actions.add_widget(copy)
        actions.add_widget(close)
        body.add_widget(actions)
        popup = Popup(title="debug console", content=body,
                      size_hint=(0.96, 0.9), auto_dismiss=False)

        def refresh(*_):
            output.text = "\n\n".join(DIAGNOSTICS.snapshot())[-50000:]
            Clock.schedule_once(
                lambda dt: setattr(scroll, "scroll_y", 0), 0)

        def copy_log(*_):
            text = "\n\n".join(DIAGNOSTICS.snapshot())[-50000:]
            try:
                self._copy_text(text)
                self._set_status("debug log copied")
            except Exception as exc:
                logging.getLogger(__name__).exception(
                    "Unable to copy debug log: %s", exc)

        event = Clock.schedule_interval(refresh, 1)
        popup.bind(on_dismiss=lambda *_: event.cancel())
        copy.bind(on_release=copy_log)
        close.bind(on_release=popup.dismiss)
        refresh()
        popup.open()
