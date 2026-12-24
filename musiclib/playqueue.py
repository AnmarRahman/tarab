"""What plays next: the list you started, a fair shuffle of it, and songs you queued by hand. No Qt in here."""
from __future__ import annotations

import random

from .util import norm_path


class PlayQueue:
    def __init__(self):
        self.items: list[str] = []          # the list being played, in its own order
        self.index = -1                     # where we are in it
        self.context = ""
        self.extra: str | None = None       # a hand-queued song that is playing now
        self.upnext: list[str] = []         # hand-queued songs still to come
        self.shuffle = False
        self.bag: list[int] = []            # shuffle: the songs not played yet, in the order they'll come
        self.past: list[int] = []           # shuffle: what was played, for Previous

    @property
    def current(self) -> str | None:
        if self.extra:
            return self.extra
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def start(self, items: list[str], index: int = 0, context: str = ""):
        self.items, self.context, self.extra = list(items), context, None
        self.index = max(0, min(index, len(self.items) - 1))
        self._deal()

    def _deal(self):
        self.past = []
        self.bag = [i for i in range(len(self.items)) if i != self.index] if self.shuffle else []
        random.shuffle(self.bag)

    def set_shuffle(self, on: bool):
        if on != self.shuffle:
            self.shuffle = on
            self._deal()

    def advance(self, repeat: bool = False) -> bool:
        """Go to the next song. False: that was the last one."""
        if self.upnext:
            self.extra = self.upnext.pop(0)
            return True
        self.extra = None
        if not self.items:
            return False
        if self.shuffle:
            if not self.bag:
                if not repeat:
                    self._deal()            # stop here; pressing Next again starts another round
                    return False
                self.bag = list(range(len(self.items)))
                random.shuffle(self.bag)
                if self.bag[0] == self.index:
                    self.bag.append(self.bag.pop(0))
            self.past.append(self.index)
            self.index = self.bag.pop(0)
            return True
        if self.index + 1 < len(self.items):
            self.index += 1
        elif repeat:
            self.index = 0
        else:
            return False
        return True

    def back(self) -> bool:
        """Go to the song before. False: there is none."""
        if self.extra:
            self.extra = None
            return bool(self.items)
        if self.shuffle:
            if not self.past:
                return False
            self.bag.insert(0, self.index)
            self.index = self.past.pop()
            return True
        if self.index <= 0:
            return False
        self.index -= 1
        return True

    def coming(self) -> list[int]:
        """Positions in items still to come, in order."""
        return list(self.bag) if self.shuffle else list(range(self.index + 1, len(self.items)))

    def jump(self, index: int):
        """Play this song of the list now."""
        self.extra = None
        if self.shuffle:
            self.past.append(self.index)
            if index in self.bag:
                self.bag.remove(index)
        self.index = index

    def jump_upnext(self, i: int):
        self.extra = self.upnext[i]
        del self.upnext[:i + 1]

    def moved(self, moved: dict[str, str]):
        def new(p):
            return moved.get(norm_path(p), p)
        self.items = [new(p) for p in self.items]
        self.upnext = [new(p) for p in self.upnext]
        self.extra = new(self.extra) if self.extra else None

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "PlayQueue":
        q = cls()
        q.items = [str(p) for p in d["items"]]
        q.upnext = [str(p) for p in d["upnext"]]
        q.extra = d["extra"] or None
        q.context, q.shuffle = str(d["context"]), bool(d["shuffle"])
        n = len(q.items)
        q.index = int(d["index"])
        if not -1 <= q.index < n:
            raise ValueError("index")
        q.bag = [int(i) for i in d["bag"] if 0 <= int(i) < n]
        q.past = [int(i) for i in d["past"] if 0 <= int(i) < n]
        return q
