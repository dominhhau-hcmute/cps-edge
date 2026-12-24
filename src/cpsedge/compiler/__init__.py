"""M10 compiler — Cedar -> IR -> Kleene / Z3 / BDD (spec 05 §M10).

Z3 and BDD parts are imported from their submodules so that importing
`cpsedge.compiler` stays light:

    from cpsedge.compiler.z3enc import Z3Encoder, exact_outcome
    from cpsedge.compiler.bdd import BddEvaluator          # needs `dd`
"""
from cpsedge.compiler.ir import (
    FALSE,
    TRUE,
    CompileError,
    Node,
    PolicyIR,
    Rule,
    and_,
    atoms,
    attributes,
    const,
    int_comparisons,
    not_,
    or_,
    values_of,
)
from cpsedge.compiler.kleene import F, T, U, classical, kleene, outcome_of
from cpsedge.compiler.parse import compile_cedar, compile_json, expr, minute_comparisons
from cpsedge.compiler.schema_check import KSpec, build_K, int_cells, typecheck

__all__ = [
    "CompileError", "Node", "PolicyIR", "Rule", "TRUE", "FALSE", "const", "and_", "or_", "not_",
    "atoms", "attributes", "int_comparisons", "values_of",
    "kleene", "classical", "outcome_of", "T", "F", "U",
    "compile_cedar", "compile_json", "expr", "minute_comparisons",
    "KSpec", "build_K", "int_cells", "typecheck",
]
