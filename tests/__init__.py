"""Test package initialization: isolate unit/browser tests from live log files."""
import os

os.environ.setdefault('CHECKIN_NO_FILE_LOG', '1')
