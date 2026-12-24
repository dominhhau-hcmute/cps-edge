"""Counter-based randomness: every draw is a pure function of its key (spec 03 §M4 step 5).

No generator state: the same (seed, owner, day, ...) gives the same value in any call order,
on any platform, so every arm replays exactly the same context.
"""
from __future__ import annotations

import hashlib
import math


def uniform(*key: object) -> float:
    """U[0, 1) from sha256 of the key parts joined by '|'."""
    h = hashlib.sha256("|".join(str(k) for k in key).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / 2.0 ** 64


def randint(n: int, *key: object) -> int:
    """Uniform integer in [0, n)."""
    return min(int(uniform(*key) * n), n - 1)


def exponential(rate: float, *key: object) -> float:
    """Exponential with the given rate (mean 1 / rate)."""
    return -math.log1p(-uniform(*key)) / rate


__all__ = ["uniform", "randint", "exponential"]
