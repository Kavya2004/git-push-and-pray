"""
Minimal shim that provides parse_type_str and normalize_type from TypeT5
without requiring torch, transformers, or any heavy ML dependencies.

All logic is copied verbatim from TypeT5/src/typet5/type_check.py and the
small pieces of utils.py it depends on (SpecialNames, show_expr).

Used by TypeCare on Apple Silicon / bare Python environments where the full
TypeT5 wheel cannot be built.
"""

import ast
import re
from dataclasses import dataclass
import libcst as cst


# ---------------------------------------------------------------------------
# From typet5/utils.py
# ---------------------------------------------------------------------------

class SpecialNames:
    Return   = "<return>"
    Missing  = "<missing>"
    Lambda   = "<lambda>"
    Empty    = "<empty>"
    TypeMask = "SPOT_TYPE_MASK"


_EmptyModule = cst.parse_module("")


def show_expr(expr: cst.CSTNode, quoted: bool = True) -> str:
    s = _EmptyModule.code_for_node(expr)
    if quoted:
        s = f"cst'{s}'"
    return s


# ---------------------------------------------------------------------------
# From typet5/type_check.py  (PythonType + parse/normalize functions)
# ---------------------------------------------------------------------------

@dataclass(unsafe_hash=True, order=True)
class PythonType:
    head: tuple
    args: tuple = ()

    def __str__(self):
        h = ".".join(self.head)
        if h.startswith("<"):
            if h == "<List>":
                out = f"[{', '.join(map(str, self.args))}]"
            elif h == "<|>":
                out = " | ".join(map(str, self.args))
            elif h == "<FuncCall>":
                out = "_FuncCall_"
            elif h == "<Tuple>":
                if len(self.args) == 1:
                    out = f"({str(self.args[0])},)"
                else:
                    out = f"({', '.join(map(str, self.args))})"
            else:
                raise ValueError(f"Unknown special head: '{h}'")
        elif len(self.args) == 0:
            out = h
        else:
            out = f"{h}[{', '.join(map(str, self.args))}]"
        return out

    def __repr__(self):
        return f"ty'{str(self)}'"

    def all_heads(self):
        yield self.head
        for arg in self.args:
            yield from arg.all_heads()

    def all_names(self):
        yield self.head_name()
        for arg in self.args:
            yield from arg.all_names()

    def head_name(self) -> str:
        if self.head == ():
            return SpecialNames.Empty
        return self.head[-1]

    def is_any(self) -> bool:
        return self.head_name() == "Any"

    def is_none(self) -> bool:
        return self.head_name() == "None"

    def is_union(self) -> bool:
        return self.head_name() in ("Union", "<|>")

    def is_optional(self) -> bool:
        return self.head_name() == "Optional"

    def normalized(self) -> "PythonType":
        return normalize_type(self)

    @staticmethod
    def from_name(name: str) -> "PythonType":
        return PythonType((name,))

    @staticmethod
    def from_str(s: str) -> "PythonType":
        return parse_type_str(s)

    @staticmethod
    def Any() -> "PythonType":
        return PythonType.from_name("Any")


_type_name_map = {
    "list":  "List",
    "tuple": "Tuple",
    "dict":  "Dict",
    "set":   "Set",
}


def normalize_type_name(name: str) -> str:
    return _type_name_map.get(name, name)


def normalize_type_head(head: tuple) -> tuple:
    n = len(head)
    if n == 0:
        return head
    return (*head[: n - 1], normalize_type_name(head[n - 1]))


def normalize_type(typ: PythonType) -> PythonType:
    n_args = tuple(map(normalize_type, typ.args))
    if typ.is_union() or typ.is_optional():
        arg_set: set = set()
        if typ.is_optional():
            arg_set.add(PythonType(("None",)))
            if len(typ.args) == 0:
                arg_set.add(PythonType.Any())
        for arg in n_args:
            if arg.is_union():
                arg_set.update(arg.args)
            else:
                arg_set.add(arg)
        union_args = tuple(sorted(arg_set))
        return PythonType(("Union",), union_args)
    if all(a.is_any() for a in n_args):
        n_args = ()
    return PythonType(normalize_type_head(typ.head), n_args)


def remove_top_optional(t: PythonType) -> PythonType:
    if t.is_optional():
        return t.args[0] if len(t.args) == 1 else PythonType.Any()
    elif t.is_union():
        new_args = tuple(a for a in t.args if not a.is_none())
        return new_args[0] if len(new_args) == 1 else PythonType(("Union",), new_args)
    return t


def remove_top_final(t: PythonType) -> PythonType:
    if t.head_name() == "Final":
        return t.args[0] if len(t.args) == 1 else PythonType.Any()
    return t


def remove_type_namespace(typ: PythonType) -> PythonType:
    new_args = tuple(map(remove_type_namespace, typ.args))
    new_head = (typ.head[-1],) if typ.head else ()
    return PythonType(new_head, new_args)


def limit_type_depth(typ: PythonType, max_depth: int) -> PythonType:
    if max_depth <= 0:
        return PythonType.Any()
    new_args = tuple(limit_type_depth(t, max_depth - 1) for t in typ.args)
    return PythonType(typ.head, new_args)


def parse_type_str(typ_str: str) -> PythonType:
    tree = ast.parse(typ_str, mode="eval").body
    return parse_type_from_ast(tree)


def parse_type_expr(annot: cst.BaseExpression, silent: bool = True):
    code = show_expr(annot, quoted=False)
    code = re.sub(r"#.*\n", "", code).replace("\n", "")
    try:
        return parse_type_str(code)
    except Exception as e:
        if silent:
            return None
        raise e


def parse_type_from_ast(tree: ast.expr) -> PythonType:
    assert isinstance(tree, ast.expr)
    if isinstance(tree, (ast.Name, ast.Attribute)):
        return PythonType(parse_qualified_name(tree))
    elif isinstance(tree, ast.Constant):
        v = tree.value
        if isinstance(v, str):
            return parse_type_from_ast(ast.parse(v, mode="eval").body)
        elif v is None:
            return PythonType(("None",))
        elif v is ...:
            return PythonType(("...",))
        else:
            return PythonType((str(v),))
    elif isinstance(tree, ast.List):
        args = tuple(parse_type_from_ast(e) for e in tree.elts)
        return PythonType(("<List>",), args)
    elif isinstance(tree, ast.Subscript):
        v = tree.value
        if not isinstance(v, (ast.Attribute, ast.Name)):
            raise SyntaxError(f"Unsupported subscript base: {ast.dump(tree)}")
        head = parse_qualified_name(v)
        if head[-1] == "Literal":
            return PythonType(head)
        sl = tree.slice
        if isinstance(sl, ast.Tuple):
            args = tuple(parse_type_from_ast(e) for e in sl.elts)
        else:
            args = (parse_type_from_ast(sl),)
        return PythonType(head, args)
    elif isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.BitOr):
        return PythonType(
            ("<|>",),
            (parse_type_from_ast(tree.left), parse_type_from_ast(tree.right)),
        )
    elif isinstance(tree, ast.Call):
        return PythonType(("<FuncCall>",))
    elif isinstance(tree, ast.Tuple):
        return PythonType(("<Tuple>",), tuple(parse_type_from_ast(e) for e in tree.elts))
    else:
        raise SyntaxError(
            f"Unsupported ast type: {ast.dump(tree, include_attributes=True)}"
        )


def parse_qualified_name(tree):
    segs = []
    while isinstance(tree, ast.Attribute):
        segs.append(tree.attr)
        tree = tree.value
    assert isinstance(tree, ast.Name)
    segs.append(tree.id)
    return tuple(reversed(segs))


# ---------------------------------------------------------------------------
# Patch sys.modules so "from typet5.type_check import ..." works throughout
# the TypeCare codebase without needing the full TypeT5 install.
# ---------------------------------------------------------------------------

import sys
import types

def _install():
    # Build a fake typet5.type_check module pointing at this file's symbols
    mod = types.ModuleType("typet5.type_check")
    mod.PythonType       = PythonType
    mod.parse_type_str   = parse_type_str
    mod.parse_type_expr  = parse_type_expr
    mod.normalize_type   = normalize_type
    mod.normalize_type_name  = normalize_type_name
    mod.normalize_type_head  = normalize_type_head
    mod.remove_top_optional  = remove_top_optional
    mod.remove_top_final     = remove_top_final
    mod.remove_type_namespace = remove_type_namespace
    mod.limit_type_depth     = limit_type_depth
    mod.parse_type_from_ast  = parse_type_from_ast
    mod.parse_qualified_name = parse_qualified_name

    # Also stub typet5 and typet5.utils so other imports don't explode
    if "typet5" not in sys.modules:
        pkg = types.ModuleType("typet5")
        sys.modules["typet5"] = pkg

    if "typet5.utils" not in sys.modules:
        utils_stub = types.ModuleType("typet5.utils")
        utils_stub.SpecialNames = SpecialNames
        utils_stub.show_expr    = show_expr
        sys.modules["typet5.utils"] = utils_stub

    sys.modules["typet5.type_check"] = mod

_install()
