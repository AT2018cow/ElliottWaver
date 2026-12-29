"""Continuation of pure path streams scoped to a single alignment call."""

from dataclasses import dataclass, field


@dataclass
class Replay:
    rules: dict = field(default_factory=dict)
    streams: dict = field(default_factory=dict)
    slots: int = 0
    saved: int = 0
    hits: int = 0
    paths: int = 0

    def lookup(self, key):
        rows = self.rules.get(key)
        if rows is not None:
            self.hits += 1
        return rows

    def record(self, key, rows):
        # The wide accepted rows are not the target. Use an admission limit
        # rather than losing the beginning of the prefix to an LRU sweep.
        if len(self.rules) < 16384 and len(rows) <= 4 and all(len(r) <= 4 for _, r in rows):
            self.rules[key] = rows

    def resume(self, key, stream):
        if key not in self.streams:
            if len(self.streams) >= 128 or self.slots + len(key[-1]) > 8192:
                yield from stream
                return
            self.slots += len(key[-1])
            self.streams[key] = ([], iter(stream))
        prefix, cursor = self.streams[key]
        for item in prefix:
            self.paths += 1
            yield item
        # A suspended stream has not yet established exhaustion. Only resume
        # after replaying every previously seen path through the real budget.
        for item in cursor:
            if self.saved >= 32768:
                del self.streams[key]
                yield item
                yield from cursor
                return
            self.saved += 1
            prefix.append(item)
            yield item
