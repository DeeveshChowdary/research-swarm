"""Bounded interpreter for the trial's Python-shaped algorithm notation.

Model text is parsed as data. It is never compiled to Python bytecode, imported,
or passed to a subprocess. Only the operations interpreted below exist.
"""

import ast
import operator

from ..model import SwarmError, require

BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mod: operator.mod}
CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
       ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Is: operator.is_, ast.IsNot: operator.is_not}
FUNCTIONS = {"abs": abs, "len": len, "max": max, "min": min, "range": range}
NODES = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Assign, ast.AugAssign, ast.For, ast.If,
         ast.Return, ast.Pass, ast.Name, ast.Constant, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare,
         ast.IfExp, ast.Call, ast.Subscript, ast.Slice, ast.Load, ast.Store, ast.And, ast.Or, ast.Not,
         ast.USub, *BIN, *CMP)


def parse(source):
    require(isinstance(source, str) and 0 < len(source) <= 5000, "Limit source to 5,000 characters")
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise SwarmError("Invalid algorithm syntax") from exc
    nodes = list(ast.walk(tree))
    require(len(nodes) <= 400 and all(type(node) in NODES for node in nodes), "Unsupported or oversized algorithm")
    require(len(tree.body) == 1 and type(tree.body[0]) is ast.FunctionDef, "Define exactly one solve(xs) function")
    fn = tree.body[0]
    args = fn.args
    require(fn.name == "solve" and len(args.args) == 1 and args.args[0].arg == "xs"
            and not any((args.posonlyargs, args.defaults, args.kwonlyargs, args.kwarg, args.vararg, fn.decorator_list,
                         args.args[0].annotation, fn.returns, getattr(fn, "type_params", [])))
            and sum(type(node) is ast.FunctionDef for node in nodes) == 1, "Expected def solve(xs):")
    for node in nodes:
        if isinstance(node, ast.Assign):
            require(len(node.targets) == 1 and type(node.targets[0]) is ast.Name, "Assign to one variable")
        elif isinstance(node, (ast.AugAssign, ast.For)):
            require(type(node.target) is ast.Name, "Use a named variable as the target")
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            require(node.id != "xs", "The input list is read-only")
        elif isinstance(node, ast.Constant):
            require(node.value is None or type(node.value) is bool
                    or type(node.value) is int and abs(node.value) <= 10000, "Only small numbers and sentinels are allowed")
        elif isinstance(node, ast.Call):
            require(type(node.func) is ast.Name and node.func.id in FUNCTIONS and not node.keywords
                    and 1 <= len(node.args) <= 4, "Only len, abs, min, max and bounded range calls are allowed")
    return fn.body


def execute(program, xs):
    require(isinstance(xs, list) and len(xs) <= 32
            and all(type(x) is int and -100 <= x <= 100 for x in xs), "Input is outside the declared domain")
    values = {"xs": tuple(xs)}
    fuel = 3000

    def tick():
        nonlocal fuel
        fuel -= 1
        require(fuel >= 0, "Algorithm exceeded its operation budget")

    def number(value):
        require(type(value) is int and abs(value) <= 1000000, "Expected a bounded integer")
        return value

    def evaluate(node):
        tick()
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return values[node.id]
        if isinstance(node, ast.BinOp):
            return number(BIN[type(node.op)](number(evaluate(node.left)), number(evaluate(node.right))))
        if isinstance(node, ast.UnaryOp):
            return not evaluate(node.operand) if isinstance(node.op, ast.Not) else -number(evaluate(node.operand))
        if isinstance(node, ast.BoolOp):
            checks = (bool(evaluate(child)) for child in node.values)
            return all(checks) if isinstance(node.op, ast.And) else any(checks)
        if isinstance(node, ast.Compare):
            left = evaluate(node.left)
            for op, rhs in zip(node.ops, node.comparators):
                right = evaluate(rhs)
                if not CMP[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return evaluate(node.body if evaluate(node.test) else node.orelse)
        if isinstance(node, ast.Slice):
            return slice(*(None if val is None else number(evaluate(val)) for val in (node.lower, node.upper, node.step)))
        if isinstance(node, ast.Subscript):
            data = evaluate(node.value)
            require(type(data) is tuple, "Only input list indexing is allowed")
            return data[evaluate(node.slice)]
        if isinstance(node, ast.Call):
            arguments = [evaluate(child) for child in node.args]
            if node.func.id == "range":
                result = range(*(number(value) for value in arguments))
                require(len(result) <= 32, "The range exceeds the iteration limit")
                return tuple(result)
            return number(FUNCTIONS[node.func.id](*arguments))
        raise SwarmError("Unsupported algorithm expression")

    def block(nodes):
        for node in nodes:
            tick()
            if isinstance(node, ast.Assign):
                values[node.targets[0].id] = evaluate(node.value)
            elif isinstance(node, ast.AugAssign):
                key = node.target.id
                values[key] = number(BIN[type(node.op)](number(values[key]), number(evaluate(node.value))))
            elif isinstance(node, ast.If):
                result = block(node.body if evaluate(node.test) else node.orelse)
                if result is not None:
                    return result
            elif isinstance(node, ast.For):
                data = evaluate(node.iter)
                require(type(data) is tuple and len(data) <= 32, "Only bounded input iteration is allowed")
                for item in data:
                    tick()
                    values[node.target.id] = item
                    result = block(node.body)
                    if result is not None:
                        return result
                result = block(node.orelse)
                if result is not None:
                    return result
            elif isinstance(node, ast.Return):
                return number(evaluate(node.value))
            elif not isinstance(node, ast.Pass):
                raise SwarmError("Unsupported algorithm statement")
        return None

    try:
        result = block(program)
        require(type(result) is int, "The algorithm must return an integer")
        return result
    except (ArithmeticError, IndexError, KeyError, TypeError, ValueError, RecursionError) as exc:
        raise SwarmError(f"Algorithm violated its runtime contract ({type(exc).__name__})") from exc
