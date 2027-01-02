"""日志初始化与日志路径。"""
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import time

from . import BASE_DIR

LOG_PATH = BASE_DIR / "logs" / "checkin.log"


class _SafeRotatingFileHandler(RotatingFileHandler):
    """Windows 下并发进程持有日志句柄时冷却跳过轮转，防止删光历史备份并避免轮转风暴。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._last_rollover_fail = 0.0

    def shouldRollover(self, record):
        if self._last_rollover_fail and (time.monotonic() - self._last_rollover_fail) < 60.0:
            return False
        return super().shouldRollover(record)

    def doRollover(self):
        if os.name != "nt":
            try:
                super().doRollover()
                self._last_rollover_fail = 0.0
            except (PermissionError, OSError):
                self._last_rollover_fail = time.monotonic()
            return
        if self.stream:
            self.stream.close()
            self.stream = None
        tmp_name = f"{self.baseFilename}.rotating.{os.getpid()}"
        moved_tmp = False
        try:
            if os.path.exists(self.baseFilename):
                os.replace(self.baseFilename, tmp_name)
                moved_tmp = True
            if self.backupCount > 0:
                for i in range(self.backupCount - 1, 0, -1):
                    sfn = self.rotation_filename(f"{self.baseFilename}.{i}")
                    dfn = self.rotation_filename(f"{self.baseFilename}.{i + 1}")
                    if os.path.exists(sfn):
                        if os.path.exists(dfn):
                            os.remove(dfn)
                        os.rename(sfn, dfn)
                dfn = self.rotation_filename(f"{self.baseFilename}.1")
                if os.path.exists(dfn):
                    os.remove(dfn)
                if moved_tmp:
                    self.rotate(tmp_name, dfn)
                    moved_tmp = False
            elif moved_tmp:
                os.remove(tmp_name)
                moved_tmp = False
            self._last_rollover_fail = 0.0
        except (PermissionError, OSError):
            self._last_rollover_fail = time.monotonic()
            if moved_tmp and os.path.exists(tmp_name) and not os.path.exists(self.baseFilename):
                try:
                    os.replace(tmp_name, self.baseFilename)
                except OSError:
                    pass
        finally:
            if not self.delay and self.stream is None:
                self.stream = self._open()


class _ProxyRedactFormatter(logging.Formatter):
    """格式化日志并在异常堆栈输出时同步对代理凭据脱敏。"""

    def formatException(self, ei):
        text = super().formatException(ei)
        if '://' in text and '@' in text:
            try:
                from core.proxy import _sanitize_err_text
                return _sanitize_err_text(text)
            except Exception:
                pass
        return text


class _ProxyRedactFilter(logging.Filter):
    """统一对根日志输出中的代理密码进行脱敏。"""

    def filter(self, record):
        try:
            msg = record.getMessage()
            if '://' in msg and '@' in msg:
                from core.proxy import _sanitize_err_text
                safe_msg = _sanitize_err_text(msg)
                if safe_msg != msg:
                    record.msg = safe_msg
                    record.args = ()
            if isinstance(record.exc_text, str) and '://' in record.exc_text and '@' in record.exc_text:
                from core.proxy import _sanitize_err_text
                record.exc_text = _sanitize_err_text(record.exc_text)
        except Exception:
            pass
        return True


def setup_logging():
    """初始化根日志器（文件 + 控制台，UTF-8）。"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    fmt = _ProxyRedactFormatter("%(asctime)s [%(levelname)s] %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    has_managed_file = any(getattr(h, '_checkin_managed', '') == 'file' for h in root.handlers)
    has_managed_console = any(getattr(h, '_checkin_managed', '') == 'console' for h in root.handlers)
    redact_filter = _ProxyRedactFilter()
    if not has_managed_file and os.environ.get("CHECKIN_NO_FILE_LOG") != "1":
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        file_handler = _SafeRotatingFileHandler(LOG_PATH, maxBytes=5*1024*1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(fmt)
        file_handler.addFilter(redact_filter)
        file_handler._checkin_managed = 'file'
        root.addHandler(file_handler)
    if not has_managed_console:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(fmt)
        console.addFilter(redact_filter)
        console._checkin_managed = 'console'
        root.addHandler(console)
