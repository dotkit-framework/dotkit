from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Pin:
    source: str
    name: str
    path: str
    current: str
    latest: str
    eligible: str
    reason: str
    url: str
    owner: str = "dotkit"
    data: dict = field(default_factory=dict, repr=False)
