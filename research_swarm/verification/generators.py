"""Seeded input generators with shrinking and adversarial profiles.

Every value is JSON-compatible (tuples are tagged as `{"__tuple__": [...]}`). Generators are used only on
the trusted side. The sandbox receives finished inputs, so candidate code never sees the generator,
the seed or the expected outputs.

Two sampling modes exist on purpose:

* `generate` draws from the declared domain the way a naive fuzzer would.
* `adversarial` concentrates probability mass on structure that tends to expose off-by-one,
  duplicate-handling and boundary errors (tiny alphabets, constants, runs, extremes).

The difference between the two is measured in `suite.py` (experiment E2).
"""

from __future__ import annotations

import random
from typing import Any, Iterator


class Gen:
    def generate(self, rng: random.Random, size: int) -> Any:
        raise NotImplementedError

    def adversarial(self, rng: random.Random) -> Any:
        return self.generate(rng, 8)

    def shrink(self, value: Any) -> Iterator[Any]:
        return iter(())

    def describe(self) -> str:
        return type(self).__name__


class Ints(Gen):
    def __init__(self, lo: int, hi: int):
        assert lo <= hi
        self.lo, self.hi = lo, hi

    def generate(self, rng, size):
        return rng.randint(self.lo, self.hi)

    def adversarial(self, rng):
        edges = sorted({self.lo, self.hi, min(max(0, self.lo), self.hi), min(max(1, self.lo), self.hi),
                        max(min(-1, self.hi), self.lo), min(self.lo + 1, self.hi), max(self.hi - 1, self.lo)})
        if rng.random() < 0.5:
            return rng.choice(edges)
        low = min(self.hi, max(self.lo, -2))
        return rng.randint(low, min(self.hi, low + 4))

    def shrink(self, value):
        target = min(max(0, self.lo), self.hi)
        seen = set()
        for candidate in (target, value // 2 if value > target else -((-value) // 2), value - 1 if value > target else value + 1):
            if candidate != value and self.lo <= candidate <= self.hi and candidate not in seen:
                seen.add(candidate)
                yield candidate

    def describe(self):
        return f"Ints({self.lo}, {self.hi})"


class Text(Gen):
    def __init__(self, alphabet: str = "abc", max_len: int = 12):
        self.alphabet, self.max_len = alphabet, max_len

    def generate(self, rng, size):
        return "".join(rng.choice(self.alphabet) for _ in range(rng.randint(0, min(self.max_len, max(1, size)))))

    def adversarial(self, rng):
        letter = rng.choice(self.alphabet)
        mode = rng.randrange(6)
        n = rng.randint(0, self.max_len)
        if mode == 0:
            return ""
        if mode == 1:
            return letter * max(1, n)
        if mode == 2:
            pair = "".join(rng.choice(self.alphabet) for _ in range(2))
            return (pair * self.max_len)[:max(1, n)]
        if mode == 3:
            half = "".join(rng.choice(self.alphabet[:2]) for _ in range(n // 2))
            return half + half[::-1]
        small = self.alphabet[:2]
        return "".join(rng.choice(small) for _ in range(n))

    def shrink(self, value):
        if value:
            yield ""
            yield value[: len(value) // 2]
            for index in range(len(value)):
                yield value[:index] + value[index + 1:]
            for index, char in enumerate(value):
                if char != self.alphabet[0]:
                    yield value[:index] + self.alphabet[0] + value[index + 1:]

    def describe(self):
        return f"Text({self.alphabet!r}, {self.max_len})"


class ListOf(Gen):
    def __init__(self, element: Gen, min_len: int = 0, max_len: int = 12):
        self.element, self.min_len, self.max_len = element, min_len, max_len

    def generate(self, rng, size):
        length = rng.randint(self.min_len, max(self.min_len, min(self.max_len, size)))
        return [self.element.generate(rng, size) for _ in range(length)]

    def adversarial(self, rng):
        mode = rng.randrange(8)
        length = rng.choice([self.min_len, self.min_len + 1, min(self.max_len, self.min_len + 2),
                             rng.randint(self.min_len, self.max_len), self.max_len])
        length = max(self.min_len, min(self.max_len, length))
        if mode == 0:  # constant run
            value = self.element.adversarial(rng)
            return [value] * length
        if mode == 1:  # few distinct values, heavy duplication
            pool = [self.element.adversarial(rng) for _ in range(rng.randint(1, 3))]
            return [rng.choice(pool) for _ in range(length)]
        if mode in (2, 3):  # sorted ascending or descending, possibly with repeats
            values = sorted(self.element.adversarial(rng) for _ in range(length))
            return values if mode == 2 else values[::-1]
        if mode == 4:  # alternating
            a, b = self.element.adversarial(rng), self.element.adversarial(rng)
            return [a if index % 2 == 0 else b for index in range(length)]
        if mode == 5:  # sorted, then one perturbation
            values = sorted(self.element.adversarial(rng) for _ in range(max(length, 1)))
            values[rng.randrange(len(values))] = self.element.adversarial(rng)
            return values[:length] if length else []
        return [self.element.adversarial(rng) for _ in range(length)]

    def shrink(self, value):
        if len(value) > self.min_len:
            yield value[: self.min_len]
            half = len(value) // 2
            if half >= self.min_len:
                yield value[:half]
                yield value[half:]
            for index in range(len(value)):
                if len(value) - 1 >= self.min_len:
                    yield value[:index] + value[index + 1:]
        for index, item in enumerate(value):
            for smaller in self.element.shrink(item):
                yield value[:index] + [smaller] + value[index + 1:]

    def describe(self):
        return f"ListOf({self.element.describe()}, {self.min_len}, {self.max_len})"


class Pair(Gen):
    """A fixed-length list whose positions use different generators, for example (graph size, edges)."""

    def __init__(self, *parts: Gen):
        self.parts = parts

    def generate(self, rng, size):
        return [part.generate(rng, size) for part in self.parts]

    def adversarial(self, rng):
        return [part.adversarial(rng) for part in self.parts]

    def shrink(self, value):
        for index, part in enumerate(self.parts):
            for smaller in part.shrink(value[index]):
                yield value[:index] + [smaller] + value[index + 1:]


class Custom(Gen):
    """Domain-specific generator built from callables. `shrink(value)` must only yield valid values."""

    def __init__(self, name: str, generate, adversarial=None, shrink=None):
        self.name, self._generate, self._adversarial, self._shrink = name, generate, adversarial, shrink

    def generate(self, rng, size):
        return self._generate(rng, size)

    def adversarial(self, rng):
        return self._adversarial(rng) if self._adversarial else self._generate(rng, 8)

    def shrink(self, value):
        return iter(self._shrink(value)) if self._shrink else iter(())

    def describe(self):
        return self.name


def Sorted(element: Gen, min_len: int = 0, max_len: int = 12) -> Gen:
    """Sorted lists: draws from `ListOf` and sorts, so shrinks stay sorted."""
    inner = ListOf(element, min_len, max_len)
    return Custom(f"Sorted({inner.describe()})", lambda rng, size: sorted(inner.generate(rng, size)),
                  lambda rng: sorted(inner.adversarial(rng)),
                  lambda value: (sorted(candidate) for candidate in inner.shrink(value)))


class Args:
    """Argument tuple generator. A case is the list of positional arguments."""

    def __init__(self, *gens: Gen):
        self.gens = gens

    def generate(self, rng: random.Random, size: int) -> list:
        return [gen.generate(rng, size) for gen in self.gens]

    def adversarial(self, rng: random.Random) -> list:
        return [gen.adversarial(rng) for gen in self.gens]

    def shrink(self, args: list) -> Iterator[list]:
        for index, gen in enumerate(self.gens):
            for smaller in gen.shrink(args[index]):
                yield args[:index] + [smaller] + args[index + 1:]

    def describe(self) -> str:
        return "Args(" + ", ".join(gen.describe() for gen in self.gens) + ")"


def case_key(args: Any) -> str:
    import json

    return json.dumps(args, sort_keys=True, separators=(",", ":"), default=repr)
