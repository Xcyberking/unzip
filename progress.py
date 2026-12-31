import time
from pathlib import Path

class ProgressTracker:
    def __init__(self, total: int):
        self.total = total
        self.done = 0
        self.start = time.time()

    def update(self, chunk: int):
        self.done += chunk

    @property
    def percent(self):
        return min(100, (self.done / self.total * 100) if self.total else 0)

    @property
    def speed(self):
        elapsed = time.time() - self.start
        return self.done / elapsed if elapsed > 0 else 0

    @property
    def eta(self):
        if self.speed <= 0:
            return "—"
        remaining = self.total - self.done
        return f"{int(remaining / self.speed)}s"

    def render(self, label="Downloading") -> str:
        from humanize import naturalsize
        return (
            f"**{label}**\n"
            f"Progress: {self.percent:.1f}%\n"
            f"Size: {naturalsize(self.done)} / {naturalsize(self.total)}\n"
            f"Speed: {naturalsize(self.speed)}/s\n"
            f"ETA: {self.eta}"
        )