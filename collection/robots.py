"""robots.txt（RFC 9309）の判定。カラーミー・Shopify の店舗の取得で共通に使う。

- `*`（任意の文字列）と `$`（末尾）を解釈する。いちばん長く一致した規則が勝つ（同じ長さなら Allow）
- 標準の urllib.robotparser は前方一致だけで `*`・`$`・Crawl-delay の扱いが足りないため使わない
  （2026-12-19 リファクタ: 以前はカラーミーだけ urllib.robotparser だった）
- 自分の User-Agent に加えて STRICT_AGENTS（ClaudeBot）向けの規則も守る（より厳しい方）
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

STRICT_AGENTS = ("ClaudeBot",)


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)
    delay: float | None = None


def _pattern_re(pattern: str) -> re.Pattern[str]:
    end = pattern.endswith("$")
    body = pattern[:-1] if end else pattern
    rx = ".*".join(re.escape(part) for part in body.split("*"))
    return re.compile(rx + ("$" if end else ""))


class Robots:
    """robots.txt（RFC 9309）。`*` と `$`、いちばん長く一致した規則が勝つ（同じ長さなら Allow）。"""

    def __init__(self, text: str) -> None:
        self.groups: list[_Group] = []
        cur: _Group | None = None
        last_was_agent = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, val = (x.strip() for x in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if cur is None or not last_was_agent:
                    cur = _Group()
                    self.groups.append(cur)
                cur.agents.append(val.lower())
                last_was_agent = True
                continue
            last_was_agent = False
            if cur is None:
                continue
            if key in ("allow", "disallow"):
                if val:  # 空の Disallow は「全部よい」
                    cur.rules.append((key == "allow", val))
            elif key == "crawl-delay":
                with contextlib.suppress(ValueError):
                    cur.delay = float(val)

    def _group(self, agent: str) -> list[_Group]:
        token = agent.split("/")[0].strip().lower()
        named = [g for g in self.groups if any(a != "*" and a in token for a in g.agents)]
        return named or [g for g in self.groups if "*" in g.agents]

    def can_fetch(self, agent: str, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: tuple[int, bool] | None = None
        for g in self._group(agent):
            for allow, pat in g.rules:
                if _pattern_re(pat).match(path):
                    cand = (len(pat), allow)
                    if best is None or cand > best:
                        best = cand
        return True if best is None else best[1]

    def crawl_delay(self, agent: str) -> float | None:
        delays = [g.delay for g in self._group(agent) if g.delay is not None]
        return max(delays) if delays else None

    def allows_all(self, agents: tuple[str, ...], url: str) -> bool:
        """すべての agents に許されているか（自分の UA と STRICT_AGENTS を渡す）。"""
        return all(self.can_fetch(a, url) for a in agents)

    def max_delay(self, agents: tuple[str, ...]) -> float | None:
        """agents の Crawl-delay のいちばん長いもの（なければ None）。"""
        return max((d for a in agents if (d := self.crawl_delay(a))), default=None)
