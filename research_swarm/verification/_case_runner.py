"""Executes a batch of inputs against one candidate function. Runs inside the sandbox.

Reads one JSON request from stdin and writes a single `SWARM_RESULT <json>` line to stdout. The host
never trusts a pass/fail flag from this process. It only receives raw observed values, which it
compares against expectations that the candidate cannot see.
"""

import copy
import importlib.util
import json
import math
import os
import signal
import sys
from fractions import Fraction


sys.set_int_max_str_digits(0)
exit_runner = os._exit


class CaseTimeout(BaseException):
    pass


def encode(value, depth=0):
    if depth > 40:
        return {"__repr__": "too deeply nested"}
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value if type(value) is int or isinstance(value, bool) else int(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return {"__float__": repr(value)}
        return value
    if isinstance(value, Fraction):
        return {"__fraction__": [value.numerator, value.denominator]}
    if isinstance(value, (list, tuple)):
        return [encode(item, depth + 1) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [encode(item, depth + 1) for item in value]
        return {"__set__": sorted(items, key=lambda item: json.dumps(item, sort_keys=True))}
    if isinstance(value, dict):
        items = [[encode(k, depth + 1), encode(v, depth + 1)] for k, v in value.items()]
        return {"__dict__": sorted(items, key=lambda pair: json.dumps(pair[0], sort_keys=True))}
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    return {"__repr__": type(value).__name__ + ": " + repr(value)[:200]}


def decode(value):
    if isinstance(value, list):
        return [decode(item) for item in value]
    if isinstance(value, dict):
        if "__tuple__" in value:
            return tuple(decode(item) for item in value["__tuple__"])
        if "__fraction__" in value:
            return Fraction(*value["__fraction__"])
        return {key: decode(item) for key, item in value.items()}
    return value


def alarm(_signal, _frame):
    raise CaseTimeout()


def deny_exit(_status):
    raise PermissionError("sandbox: exiting before the case runner finishes")


def main():
    request = json.loads(sys.stdin.read())
    sys.stdin.close()
    module_name, function_name = request["module"], request["function"]
    limit = float(request["case_timeout"])
    out = {"loaded": False, "error": None, "results": []}
    os._exit = deny_exit
    try:
        spec = importlib.util.spec_from_file_location(module_name, os.path.join(os.getcwd(), module_name + ".py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        function = getattr(module, function_name)
        if not callable(function):
            raise TypeError(function_name + " is not callable")
        out["loaded"] = True
    except BaseException as exc:
        out["error"] = type(exc).__name__ + ": " + str(exc)[:300]
        finish(out)
    signal.signal(signal.SIGALRM, alarm)
    for raw in request["cases"]:
        args = decode(raw)
        before = encode(args)
        record = {}
        signal.setitimer(signal.ITIMER_REAL, limit)
        try:
            probe = copy.deepcopy(args)
            value = function(*probe)
            signal.setitimer(signal.ITIMER_REAL, 0)
            record = {"ok": True, "value": encode(value), "mutated": encode(probe) != before}
        except CaseTimeout:
            record = {"ok": False, "kind": "timeout", "error": "exceeded %.1fs" % limit}
        except RecursionError:
            record = {"ok": False, "kind": "exception", "error": "RecursionError"}
        except BaseException as exc:
            record = {"ok": False, "kind": "exception", "error": type(exc).__name__ + ": " + str(exc)[:200]}
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
        out["results"].append(record)
    finish(out)


def finish(out):
    data = ("SWARM_RESULT " + json.dumps(out, sort_keys=True, allow_nan=False) + "\n").encode()
    sys.stdout.flush()
    os.write(1, data)
    exit_runner(0)


main()
