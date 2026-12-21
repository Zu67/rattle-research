"""Toy Frontend: restricted Python AST → frozen SpecHash.

Only the subset used by original.scale_then_clamp is accepted:
  wrap_i32 (full function body, not just the name), +, *, <, >, If, Return,
  constants 3.

This is pattern-directed extraction, not a Python compiler. It exists to
show that a Frontend can freeze a spec *from existing source* without
letting later candidates edit that spec. Mutating wrap_i32's body must
fail freeze (AST mismatch) rather than reuse the frozen SpecHash.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import original
import spec as spec_mod
from spec import FrozenSpec, spec_hash


class ExtractionError(ValueError):
    pass


def _const(node: ast.AST) -> int:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    raise ExtractionError(f"expected int constant, got {ast.dump(node)}")


def _is_wrap_call(node: ast.AST) -> ast.AST:
    if not isinstance(node, ast.Call):
        raise ExtractionError("expected wrap_i32(...)")
    if not isinstance(node.func, ast.Name) or node.func.id != "wrap_i32":
        raise ExtractionError("only wrap_i32() calls are in the subset")
    if len(node.args) != 1:
        raise ExtractionError("wrap_i32 takes one argument")
    return node.args[0]


def _assert_scale_then_clamp(tree: ast.AST) -> None:
    fn = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "scale_then_clamp":
            fn = node
            break
    if fn is None:
        raise ExtractionError("scale_then_clamp not found")
    if fn.args.vararg or fn.args.kwarg:
        raise ExtractionError("varargs not in subset")
    names = [a.arg for a in fn.args.args]
    if names != ["a", "b", "lo", "hi"]:
        raise ExtractionError(f"unexpected args {names}")

    body = [s for s in fn.body if not isinstance(s, ast.Expr)]
    # r = wrap_i32(wrap_i32(a) * 3 + wrap_i32(b))
    assign = body[0]
    if not isinstance(assign, ast.Assign) or len(assign.targets) != 1:
        raise ExtractionError("first statement must bind r")
    if not isinstance(assign.targets[0], ast.Name) or assign.targets[0].id != "r":
        raise ExtractionError("first statement must bind r")
    inner = _is_wrap_call(assign.value)
    if not isinstance(inner, ast.BinOp) or not isinstance(inner.op, ast.Add):
        raise ExtractionError("expected wrap( ... + ... )")
    left, right = inner.left, inner.right
    if not isinstance(left, ast.BinOp) or not isinstance(left.op, ast.Mult):
        raise ExtractionError("expected wrap( wrap(a)*3 + wrap(b) )")
    a_node = _is_wrap_call(left.left)
    if not isinstance(a_node, ast.Name) or a_node.id != "a":
        raise ExtractionError("scale operand must be wrap_i32(a)")
    if _const(left.right) != spec_mod.SCALE:
        raise ExtractionError("scale constant drifted from frozen spec")
    b_node = _is_wrap_call(right)
    if not isinstance(b_node, ast.Name) or b_node.id != "b":
        raise ExtractionError("add operand must be wrap_i32(b)")

    # if r < lo: return lo
    # if r > hi: return hi
    # return r
    if len(body) != 4:
        raise ExtractionError("unexpected body length")
    c_lo, c_hi, ret = body[1], body[2], body[3]
    for ifn, cmp_op, bound in ((c_lo, ast.Lt, "lo"), (c_hi, ast.Gt, "hi")):
        if not isinstance(ifn, ast.If) or ifn.orelse:
            raise ExtractionError("expected a simple if")
        test = ifn.test
        if not isinstance(test, ast.Compare) or len(test.ops) != 1:
            raise ExtractionError("expected a single compare")
        if not isinstance(test.ops[0], cmp_op):
            raise ExtractionError("clamp compare drifted")
        if not isinstance(test.left, ast.Name) or test.left.id != "r":
            raise ExtractionError("compare left must be r")
        if not isinstance(test.comparators[0], ast.Name) or test.comparators[0].id != bound:
            raise ExtractionError(f"compare right must be {bound}")
        inner_ret = ifn.body[0]
        if not isinstance(inner_ret, ast.Return) or not isinstance(inner_ret.value, ast.Name):
            raise ExtractionError("if body must return the bound")
        if inner_ret.value.id != bound:
            raise ExtractionError("if body must return the bound")
    if not isinstance(ret, ast.Return) or not isinstance(ret.value, ast.Name) or ret.value.id != "r":
        raise ExtractionError("final return must be r")


def _fn(tree: ast.AST, name: str) -> ast.FunctionDef:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise ExtractionError(f"{name} not found")


def wrap_ast_dump(tree: ast.AST) -> str:
    return ast.dump(_fn(tree, "wrap_i32"), include_attributes=False)


def freeze_from_source(src: str) -> FrozenSpec:
    tree = ast.parse(src)
    _assert_scale_then_clamp(tree)
    got = wrap_ast_dump(tree)
    expected = spec_mod.wrap_ast_dump()
    if got != expected:
        raise ExtractionError(
            "wrap_i32 body drifted from frozen spec "
            "(mutating the helper must change SpecHash / fail freeze)"
        )
    return FrozenSpec(spec_hash=spec_hash())


def freeze_from_original() -> FrozenSpec:
    src_path = Path(inspect.getsourcefile(original)).resolve()
    return freeze_from_source(src_path.read_text(encoding="utf-8"))
