"""按知识库和搜索宽度分组；仅在连续样本显示频繁回退时增大预算。"""
from collections import OrderedDict
from threading import Lock


class SearchStats:
    def __init__(self):
        self._windows = OrderedDict()
        self._lock = Lock()

    def width(self, key):
        with self._lock:
            return self._windows.get(key, (key[1], 0, 0))[0]

    def record(self, key, width, fallback, maximum):
        with self._lock:
            current, total, misses = self._windows.pop(key, (key[1], 0, 0))
            if current == width:
                total += 1
                misses += int(fallback)
                if total >= 20:
                    if misses >= 4:
                        current = min(current * 2, maximum)
                    total = misses = 0
            self._windows[key] = current, total, misses
            if len(self._windows) > 512:
                self._windows.popitem(last=False)
