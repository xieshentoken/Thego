"""CPU and memory limits for a single Linux job. Also shipped with the standalone ccx worker."""

import os
from pathlib import Path
import resource
import sys
import time


def _limit(root, name):
    try:
        raw = (root / name).read_text().split()
        if raw[0] == "max":
            return None
        return max(1, int(raw[0]) // int(raw[1])) if name == "cpu.max" else int(raw[0])
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        return None


def capacity(root=Path("/sys/fs/cgroup")):
    cpus = os.cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        cpus = min(cpus, len(os.sched_getaffinity(0)))
    quota = _limit(root, "cpu.max")
    ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    limit = _limit(root, "memory.max")
    free = None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                free = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    if limit is not None:
        ram = min(ram, limit)
        free = min(free or ram, max(0, limit - (_limit(root, "memory.current") or 0)))
    return dict(
        cpus=max(1, min(cpus, quota or cpus)),
        ram_bytes=ram,
        available_bytes=min(ram, free if free is not None else ram),
    )


class JobMeter:
    """Report process high-water marks separately. Child RSS is not a sum over MPI ranks."""

    def __init__(self):
        self.host = capacity()
        self.started = time.monotonic()
        self.cpu = self._usage()[0]

    @staticmethod
    def _usage():
        own, children = [resource.getrusage(who) for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
        unit = 1 if sys.platform == "darwin" else 1024
        return (
            sum(u.ru_utime + u.ru_stime for u in (own, children)),
            own.ru_maxrss * unit,
            children.ru_maxrss * unit,
        )

    def sample(self):
        cpu, rss, child = self._usage()
        elapsed = time.monotonic() - self.started
        return dict(
            host=self.host,
            elapsed_s=round(elapsed, 3),
            cpu_s=round(cpu - self.cpu, 3),
            mean_cores=round((cpu - self.cpu) / max(elapsed, 0.001), 2),
            peak_rss_bytes=rss,
            child_peak_rss_bytes=child,
        )
