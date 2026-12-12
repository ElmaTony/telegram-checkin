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


def setup_logging():
    """初始化根日志器（文件 + 控制台，UTF-8）。"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:  # 幂等：重复调用（GUI/CLI 混用）不重复挂 handler
        return
    if os.environ.get("CHECKIN_NO_FILE_LOG") != "1":
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        file_handler = _SafeRotatingFileHandler(LOG_PATH, maxBytes=5*1024*1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)
