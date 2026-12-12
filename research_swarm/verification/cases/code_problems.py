"""Small algorithmic problems, each with correct implementations and subtly wrong ones.

Every buggy implementation passes the published examples; the failures need inputs the examples do not
contain. `split` records when the problem was written: `dev` problems were used while building the
generators, `heldout` problems were written afterwards and are only run for the final measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import product

from ..code_check import CodeSpec, Implementation, Property
from ..generators import Args, Custom, Ints, ListOf, Sorted, Text


@dataclass
class Bug:
    name: str
    source: str
    description: str


@dataclass
class Problem:
    id: str
    split: str
    statement: str
    function: str
    spec: CodeSpec
    correct: dict[str, str]
    buggy: list[Bug] = field(default_factory=list)


def _impl(name: str, source: str, function: str) -> Implementation:
    return Implementation(name, {"solution.py": source}, function=function)


def _spec(id_: str, function: str, inputs: Args, oracle_source: str, examples, **kwargs) -> CodeSpec:
    return CodeSpec(id=id_, function=function, inputs=inputs, examples=examples, oracle=_impl("oracle", oracle_source, function),
                    random_cases=120, adversarial_cases=200, min_cases=80, **kwargs)


# ---- dev problems ------------------------------------------------------------------------------------

def lis() -> Problem:
    oracle = '''
def lis(a):
    best = [1] * len(a)
    for i in range(len(a)):
        for j in range(i):
            if a[j] < a[i] and best[j] + 1 > best[i]:
                best[i] = best[j] + 1
    return max(best) if a else 0
'''
    patience = '''
from bisect import bisect_left, bisect_right
def lis(a):
    tails = []
    for x in a:
        i = bisect_{side}(tails, x)
        if i == len(tails):
            tails.append(x)
        else:
            tails[i] = x
    return len(tails)
'''
    def scope():
        for length in range(0, 7):
            for values in product(range(3), repeat=length):
                yield [list(values)]
    spec = _spec("lis", "lis", Args(ListOf(Ints(-1000, 1000), 0, 18)), oracle,
                 [([[10, 9, 2, 5, 3, 7, 101, 18]], 4), ([[]], 0), ([[1, 2, 3]], 3)], max_size=18,
                 exhaustive=("lists of length <= 6 over {0,1,2}", scope))
    return Problem("lis", "dev", "Length of the longest strictly increasing subsequence.", "lis", spec,
                   {"dp": oracle, "patience-left": patience.replace("{side}", "left")},
                   [Bug("patience-right", patience.replace("{side}", "right"), "bisect_right admits equal elements (non-strict)")])


def first_index() -> Problem:
    oracle = '''
def first_index(a, x):
    for i, v in enumerate(a):
        if v == x:
            return i
    return -1
'''
    good = '''
from bisect import bisect_left
def first_index(a, x):
    i = bisect_left(a, x)
    return i if i < len(a) and a[i] == x else -1
'''
    bad = '''
def first_index(a, x):
    lo, hi = 0, len(a) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if a[mid] == x:
            return mid
        if a[mid] < x:
            lo = mid + 1
        else:
            hi = mid - 1
    return -1
'''
    spec = _spec("first_index", "first_index", Args(Sorted(Ints(0, 6), 0, 14), Ints(0, 6)), oracle,
                 [([[1, 3, 5, 7], 5], 2), ([[1, 3, 5, 7], 4], -1), ([[], 1], -1), ([[2, 4, 6], 2], 0)], max_size=14)
    return Problem("first_index", "dev", "Index of the first occurrence of x in a sorted list, or -1.", "first_index", spec,
                   {"scan": oracle, "bisect": good},
                   [Bug("any-occurrence", bad, "Returns whichever matching index the search hits first, not the first occurrence")])


def max_subarray() -> Problem:
    oracle = '''
def max_subarray(a):
    best = a[0]
    for i in range(len(a)):
        total = 0
        for j in range(i, len(a)):
            total += a[j]
            best = max(best, total)
    return best
'''
    good = '''
def max_subarray(a):
    best = cur = a[0]
    for x in a[1:]:
        cur = max(x, cur + x)
        best = max(best, cur)
    return best
'''
    bad = '''
def max_subarray(a):
    best = cur = 0
    for x in a:
        cur = max(0, cur + x)
        best = max(best, cur)
    return best
'''
    spec = _spec("max_subarray", "max_subarray", Args(ListOf(Ints(-9, 9), 1, 14)), oracle,
                 [([[1, -2, 3, 4, -1, 2]], 8), ([[5]], 5), ([[-2, 1, -3, 4, -1, 2, 1, -5, 4]], 6)], max_size=14)
    return Problem("max_subarray", "dev", "Largest sum of a non-empty contiguous subarray.", "max_subarray", spec,
                   {"quadratic": oracle, "kadane": good},
                   [Bug("empty-allowed", bad, "Starts the running best at 0, so an all-negative list returns 0 instead of its largest element")])


def merge_intervals() -> Problem:
    oracle = '''
def merge(intervals):
    items = [list(i) for i in intervals]
    changed = True
    while changed:
        changed = False
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                if items[a][0] <= items[b][1] and items[b][0] <= items[a][1]:
                    items[a] = [min(items[a][0], items[b][0]), max(items[a][1], items[b][1])]
                    del items[b]
                    changed = True
                    break
            if changed:
                break
    return sorted(items)
'''
    good = '''
def merge(intervals):
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out
'''
    bad = good.replace("s <= out[-1][1]", "s < out[-1][1]")

    def draw(rng):
        a, b = rng.randint(0, 12), rng.randint(0, 12)
        return [min(a, b), max(a, b)]

    def shrink_interval(v):
        for candidate in ([v[0], v[0]], [v[1], v[1]], [v[0], v[1] - 1], [v[0] + 1, v[1]]):
            if candidate != v and candidate[0] <= candidate[1]:
                yield candidate
    interval = Custom("Interval(0, 12)", lambda rng, size: draw(rng), draw, shrink_interval)
    spec = _spec("merge", "merge", Args(ListOf(interval, 0, 8)), oracle,
                 [([[[1, 3], [2, 6], [8, 10], [15, 18]]], [[1, 6], [8, 10], [15, 18]]), ([[]], []), ([[[1, 2]]], [[1, 2]])], max_size=8)
    return Problem("merge", "dev", "Merge overlapping or touching closed intervals; return them sorted.", "merge", spec,
                   {"fixpoint": oracle, "sort-sweep": good},
                   [Bug("touching-not-merged", bad, "Uses < so intervals that share an endpoint stay separate")])


def isqrt() -> Problem:
    oracle = '''
def isqrt(n):
    lo, hi = 0, n + 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if mid * mid <= n:
            lo = mid
        else:
            hi = mid
    return lo
'''
    good = "import math\ndef isqrt(n):\n    return math.isqrt(n)\n"
    bad = "import math\ndef isqrt(n):\n    return int(math.sqrt(n))\n"

    def near_square(rng, size):
        k = rng.randint(1, 3 * 10 ** 9)
        return k * k + rng.choice([-1, 0, 1])

    def shrink(n):
        k = math.isqrt(max(n, 0))
        for candidate in (0, 1, k // 2 * (k // 2), k * k, n - 1):
            if 0 <= candidate < n:
                yield candidate
    gen = Custom("NearSquares(1, 3e9)", near_square, lambda rng: near_square(rng, 8), shrink)
    prop = Property("floor_sqrt", lambda args, out: isinstance(out, int) and out * out <= args[0] < (out + 1) ** 2)
    spec = _spec("isqrt", "isqrt", Args(gen), oracle,
                 [([0], 0), ([16], 4), ([17], 4), ([99], 9), ([10 ** 6], 1000)], properties=[prop], max_size=8)
    return Problem("isqrt", "dev", "Integer square root: the largest r with r*r <= n.", "isqrt", spec,
                   {"binary-search": oracle, "math.isqrt": good},
                   [Bug("float-sqrt", bad, "int(sqrt(n)) loses precision once n exceeds 2**53")])


def count_pairs() -> Problem:
    oracle = '''
def count_pairs(a, t):
    total = 0
    for i in range(len(a)):
        for j in range(i + 1, len(a)):
            if a[i] + a[j] == t:
                total += 1
    return total
'''
    good = '''
from collections import Counter
def count_pairs(a, t):
    seen = Counter()
    total = 0
    for x in a:
        total += seen[t - x]
        seen[x] += 1
    return total
'''
    bad = '''
def count_pairs(a, t):
    seen = set()
    total = 0
    for x in a:
        if t - x in seen:
            total += 1
        seen.add(x)
    return total
'''
    spec = _spec("count_pairs", "count_pairs", Args(ListOf(Ints(0, 6), 0, 12), Ints(0, 12)), oracle,
                 [([[1, 2, 3, 4], 5], 2), ([[], 3], 0), ([[1, 5, 7], 6], 1)], max_size=12)
    return Problem("count_pairs", "dev", "Number of index pairs i < j with a[i] + a[j] == t.", "count_pairs", spec,
                   {"quadratic": oracle, "counter": good},
                   [Bug("set-dedupes", bad, "A set forgets repeated values, so duplicate partners are counted once")])


# ---- held-out problems (written after the generators were frozen) -------------------------------------

def gcd() -> Problem:
    oracle = '''
def gcd(a, b):
    a, b = abs(a), abs(b)
    best = 0
    for d in range(1, max(a, b) + 1):
        if a % d == 0 and b % d == 0:
            best = d
    return best
'''
    good = "import math\ndef gcd(a, b):\n    return math.gcd(a, b)\n"
    bad = "def gcd(a, b):\n    while b:\n        a, b = b, a % b\n    return a\n"
    spec = _spec("gcd", "gcd", Args(Ints(-30, 30), Ints(-30, 30)), oracle,
                 [([12, 18], 6), ([7, 13], 1), ([0, 5], 5), ([100, 75], 25)], max_size=8)
    return Problem("gcd", "heldout", "Non-negative greatest common divisor; gcd(0, 0) = 0.", "gcd", spec,
                   {"scan": oracle, "math.gcd": good},
                   [Bug("sign-leaks", bad, "Euclid without abs() returns a negative result when the last remainder is negative")])


def median() -> Problem:
    oracle = '''
def median(a):
    s = sorted(a)
    n = len(s)
    return float(s[n // 2]) if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
'''
    good = "import statistics\ndef median(a):\n    return float(statistics.median(a))\n"
    bad = "def median(a):\n    s = sorted(a)\n    return float(s[len(s) // 2])\n"
    spec = _spec("median", "median", Args(ListOf(Ints(-20, 20), 1, 11)), oracle,
                 [([[3, 1, 2]], 2.0), ([[5]], 5.0), ([[9, 1, 5, 7, 3]], 5.0)], max_size=11)
    return Problem("median", "heldout", "Median of a non-empty list; the mean of the two middle values when the length is even.",
                   "median", spec, {"sorted": oracle, "statistics": good},
                   [Bug("upper-middle", bad, "Takes the upper middle element when the length is even")])


def dedupe() -> Problem:
    oracle = '''
def dedupe(a):
    out = []
    for x in a:
        if x not in out:
            out.append(x)
    return out
'''
    good = "def dedupe(a):\n    return list(dict.fromkeys(a))\n"
    bad = "def dedupe(a):\n    return list(set(a))\n"
    spec = _spec("dedupe", "dedupe", Args(ListOf(Ints(0, 30), 0, 12)), oracle,
                 [([[1, 2, 2, 3]], [1, 2, 3]), ([[]], []), ([[4, 4, 4]], [4])], max_size=12)
    return Problem("dedupe", "heldout", "Remove duplicates, keeping the first occurrence of each value in its original order.", "dedupe",
                   spec, {"membership": oracle, "dict.fromkeys": good},
                   [Bug("set-order", bad, "Round-trips through a set, so order is lost")])


def coin_change() -> Problem:
    oracle = '''
def coin_change(coins, amount):
    inf = float("inf")
    best = [0] + [inf] * amount
    for total in range(1, amount + 1):
        for c in coins:
            if c <= total and best[total - c] + 1 < best[total]:
                best[total] = best[total - c] + 1
    return -1 if best[amount] == inf else best[amount]
'''
    good = '''
def coin_change(coins, amount):
    from collections import deque
    seen = {0}
    queue = deque([(0, 0)])
    while queue:
        total, steps = queue.popleft()
        if total == amount:
            return steps
        for c in coins:
            nxt = total + c
            if nxt <= amount and nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, steps + 1))
    return -1
'''
    bad = '''
def coin_change(coins, amount):
    count = 0
    for c in sorted(coins, reverse=True):
        count += amount // c
        amount %= c
    return count if amount == 0 else -1
'''
    spec = _spec("coin_change", "coin_change", Args(ListOf(Ints(1, 9), 1, 4), Ints(0, 30)), oracle,
                 [([[1, 5, 10, 25], 30], 2), ([[2], 3], -1), ([[1, 2, 5], 11], 3), ([[1], 0], 0)], max_size=6)
    return Problem("coin_change", "heldout", "Fewest coins summing to amount; -1 if impossible.", "coin_change", spec,
                   {"dp": oracle, "bfs": good},
                   [Bug("greedy", bad, "Greedy largest-first is only optimal for canonical coin systems")])


def rotate() -> Problem:
    oracle = '''
def rotate(a, k):
    if not a:
        return []
    k %= len(a)
    return [a[(i + k) % len(a)] for i in range(len(a))]
'''
    good = "def rotate(a, k):\n    if not a:\n        return []\n    k %= len(a)\n    return a[k:] + a[:k]\n"
    bad = "def rotate(a, k):\n    return a[k:] + a[:k]\n"
    spec = _spec("rotate", "rotate", Args(ListOf(Ints(0, 9), 0, 8), Ints(-12, 12)), oracle,
                 [([[1, 2, 3, 4, 5], 2], [3, 4, 5, 1, 2]), ([[1, 2, 3], 0], [1, 2, 3]), ([[], 3], [])], max_size=8)
    return Problem("rotate", "heldout", "Rotate a list left by k positions; k may be negative or exceed the length.", "rotate", spec,
                   {"index": oracle, "slice": good},
                   [Bug("no-modulo", bad, "Slices with the raw k, which misbehaves for negative k and k >= len")])


def balanced() -> Problem:
    oracle = '''
def balanced(s):
    depth = 0
    for ch in s:
        depth += 1 if ch == "(" else -1
        if depth < 0:
            return False
    return depth == 0
'''
    good = '''
def balanced(s):
    stack = []
    for ch in s:
        if ch == "(":
            stack.append(ch)
        elif not stack:
            return False
        else:
            stack.pop()
    return not stack
'''
    bad = "def balanced(s):\n    return s.count('(') == s.count(')')\n"
    spec = _spec("balanced", "balanced", Args(Text("()", 10)), oracle,
                 [(["(())"], True), (["(()"], False), ([""], True), (["()()"], True)], max_size=10)
    return Problem("balanced", "heldout", "True iff the string of parentheses is balanced.", "balanced", spec,
                   {"counter": oracle, "stack": good},
                   [Bug("counts-only", bad, "Compares totals and ignores order, so ')(' is accepted")])


DEV = (lis, first_index, max_subarray, merge_intervals, isqrt, count_pairs)
HELDOUT = (gcd, median, dedupe, coin_change, rotate, balanced)


def problems(split: str | None = None) -> list[Problem]:
    factories = (DEV if split == "dev" else HELDOUT if split == "heldout" else DEV + HELDOUT)
    return [factory() for factory in factories]
