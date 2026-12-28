"""Use idle graph rows for possible retakes. Only requested audio enters QA or progress."""

from taleshelf_factory.speedlab.checks import targets


def signature(row):
    return row["seed"], row["spoken"], row["text"]


class Retakes:
    """A single work unit and one voice. Never persist speculative audio or share it between jobs."""

    def __init__(self, rows, batch):
        self.rows = rows
        self.batch = batch
        self.ahead = {}
        self.stats = dict(launches=0, requested=0, future=0, hits=0)

    def fill(self, todo, ids, candidate):
        attempts = {attempt for _, attempt in ids}
        if len(todo) == self.batch or attempts not in ({1}, {2}):
            return
        ordered = sorted({i for i, _ in ids}, key=lambda i: (not targets(self.rows[i]), i))
        if attempts == {1}:
            for i in ordered:
                if len(todo) == self.batch:
                    return
                if (i, 2) not in self.ahead:
                    todo[i, 2] = candidate(i, 2)
        # Factory considers all three final attempts together before ranking.
        for i in ordered:
            extra = [(i, t) for t in (3, 4, 5) if (i, t) not in self.ahead]
            if len(todo) + len(extra) <= self.batch:
                for key in extra:
                    todo[key] = candidate(*key)

    def generate(self, engine, ids, copies, candidate, check):
        todo = {key: row for key, row in zip(ids, copies, strict=True) if key not in self.ahead}
        self.stats["requested"] += len(ids)
        self.stats["hits"] += len(ids) - len(todo)
        if todo:
            needed = len(todo)
            self.fill(todo, ids, candidate)
            codes, launches = engine.generate(list(todo.values()), needed, check)
            self.stats["future"] += len(codes) - needed
            self.stats["launches"] += launches
            items = list(todo.items())
            for index, seq in codes.items():
                key, row = items[index]
                self.ahead[key] = (signature(row), seq)
        requested = []
        for key, row in zip(ids, copies, strict=True):
            expected, seq = self.ahead.pop(key)
            if expected != signature(row):
                raise ValueError("Changed Breeze retake text or seed")
            requested.append(seq)
        return requested
