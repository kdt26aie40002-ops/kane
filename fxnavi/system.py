"""このコンピュータの情報（メモリ容量・チップ名）。モデル選びの目安に使います。"""

from __future__ import annotations

import functools
import os
import platform
import subprocess
from typing import Dict, Optional


def _sysctl(name: str) -> Optional[str]:
    try:
        out = subprocess.run(
            ["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, timeout=3
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return value or None


@functools.lru_cache(maxsize=1)
def memory_gb() -> Optional[int]:
    """搭載メモリ（GB、整数）。分からなければ None。"""
    raw = _sysctl("hw.memsize") if platform.system() == "Darwin" else None
    total = None
    if raw and raw.isdigit():
        total = int(raw)
    else:
        try:
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (ValueError, OSError, AttributeError):
            total = None
    if not total:
        return None
    return max(1, round(total / (1024 ** 3)))


@functools.lru_cache(maxsize=1)
def chip_name() -> Optional[str]:
    if platform.system() == "Darwin":
        name = _sysctl("machdep.cpu.brand_string")
        if name:
            return name
    return platform.processor() or None


def info() -> Dict[str, object]:
    return {"memory_gb": memory_gb(), "chip": chip_name(), "os": platform.system()}
