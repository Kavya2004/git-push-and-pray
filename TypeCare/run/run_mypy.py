"""
Mypy-based static analysis runner for EQ1 (type checker swap experiment).

Runs mypy instead of pyright on a type-annotated file and converts the
JSON output into the same schema that rerank.py expects from pyright:

    {
        "generalDiagnostics": [
            {
                "file":     "<path>",
                "severity": "error" | "warning" | "note",
                "message":  "<pyright-style message>",
                "rule":     "<pyright rule name>",
                "range": {
                    "start": {"line": <int>, "character": <int>},
                    "end":   {"line": <int>, "character": <int>}
                }
            },
            ...
        ]
    }

Mypy error code -> Pyright rule mapping
---------------------------------------
return-value        -> reportReturnType
arg-type            -> reportArgumentType
attr-defined        -> reportAttributeAccessIssue
name-defined        -> reportUndefinedVariable
override            -> reportIncompatibleMethodOverride
call-arg            -> reportCallIssue
misc                -> reportGeneralTypeIssues
operator            -> reportOperatorIssue
(anything else)     -> reportGeneralTypeIssues

Message reformatting
--------------------
rerank.py's extract_err_type() uses regex r'"(.*?)"' on the message
and relies on a specific quote order:

  reportReturnType  -> values[-2] = annotated type, values[-1] = actual type
  reportArgumentType -> values[-1] = annotated type, values[-2] = actual type

Mypy's messages have the same quoted types but in different positions, so
we reformat them into Pyright-compatible wording before saving.
"""

import json
import re
import subprocess
import os
from logger import logger


# ---------------------------------------------------------------------------
# Mypy error code  ->  Pyright rule name
# ---------------------------------------------------------------------------
MYPY_CODE_TO_PYRIGHT_RULE = {
    "return-value":  "reportReturnType",
    "arg-type":      "reportArgumentType",
    "attr-defined":  "reportAttributeAccessIssue",
    "name-defined":  "reportUndefinedVariable",
    "override":      "reportIncompatibleMethodOverride",
    "call-arg":      "reportCallIssue",
    "operator":      "reportOperatorIssue",
    "misc":          "reportGeneralTypeIssues",
    "union-attr":    "reportAttributeAccessIssue",
    "type-arg":      "reportArgumentType",
    "assignment":    "reportAssignmentType",
    "return":        "reportReturnType",
    "no-return":     "reportReturnType",
}

_QUOTED = r'"([^"]+)"'


def _reformat_message(mypy_msg: str, pyright_rule: str) -> str:
    """
    Reformat a Mypy message string into a Pyright-style message so that
    extract_err_type() in rerank.py can parse the quoted type tokens in
    the order it expects.

    Pyright reportReturnType:
        Type "X" is not assignable to return type "Y"
        -> values[-2] = X (actual), values[-1] = Y (annotated)

    Mypy return-value:
        Incompatible return value type (got "X", expected "Y")
        -> we reformat to: Type "X" is not assignable to return type "Y"

    Pyright reportArgumentType:
        Argument of type "X" cannot be assigned to parameter of type "Y"
        -> values[-2] = X (actual), values[-1] = Y (annotated)

    Mypy arg-type:
        Argument N to "func" has incompatible type "X"; expected "Y"
        -> we reformat to: Argument of type "X" cannot be assigned to
           parameter of type "Y"
    """

    if pyright_rule == "reportReturnType":
        # Mypy: Incompatible return value type (got "X", expected "Y")
        m = re.search(r'got\s+' + _QUOTED + r'.*?expected\s+' + _QUOTED, mypy_msg)
        if m:
            actual, expected = m.group(1), m.group(2)
            return f'Type "{actual}" is not assignable to return type "{expected}"'

    if pyright_rule == "reportArgumentType":
        # Mypy: Argument N to "func" has incompatible type "X"; expected "Y"
        # We need to skip the function name and get the type tokens.
        m = re.search(r'incompatible type\s+' + _QUOTED + r'.*?expected\s+' + _QUOTED, mypy_msg)
        if m:
            actual, expected = m.group(1), m.group(2)
            return (
                f'Argument of type "{actual}" cannot be assigned to '
                f'parameter of type "{expected}"'
            )

    if pyright_rule == "reportAttributeAccessIssue":
        # Mypy: "Type" has no attribute "attr"
        # Pyright: Cannot access attribute "attr" for class "Type"
        m = re.search(_QUOTED + r'\s+has no attribute\s+' + _QUOTED, mypy_msg)
        if m:
            typ, attr = m.group(1), m.group(2)
            return f'Cannot access attribute "{attr}" for class "{typ}"'

    # For everything else, return the original message unchanged.
    return mypy_msg


def run_mypy(file_path: str, cwd: str = None) -> dict:
    """
    Run mypy --output=json on *file_path* (relative or absolute).
    Return a dict in Pyright's generalDiagnostics envelope format.
    """
    cmd = ["mypy", "--output=json", "--no-error-summary", str(file_path)]
    logger.debug(f"Running mypy: {' '.join(cmd)}")

    p = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
    )
    stdout, stderr = p.communicate()

    diagnostics = []
    for raw_line in stdout.decode("utf-8").strip().splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            mypy_diag = json.loads(raw_line)
        except json.JSONDecodeError:
            continue

        code = mypy_diag.get("code", "misc") or "misc"
        pyright_rule = MYPY_CODE_TO_PYRIGHT_RULE.get(code, "reportGeneralTypeIssues")

        raw_msg = mypy_diag.get("message", "")
        message = _reformat_message(raw_msg, pyright_rule)

        # Mypy lines are 1-based; Pyright ranges are 0-based.
        line = max(0, mypy_diag.get("line", 1) - 1)
        col  = max(0, mypy_diag.get("column", 1) - 1)
        end_line = max(0, mypy_diag.get("end_line", mypy_diag.get("line", 1)) - 1)
        end_col  = max(0, mypy_diag.get("end_column", mypy_diag.get("column", 1)) - 1)

        severity = mypy_diag.get("severity", "error")

        diagnostics.append({
            "file":     mypy_diag.get("file", str(file_path)),
            "severity": severity,
            "message":  message,
            "rule":     pyright_rule,
            "range": {
                "start": {"line": line, "character": col},
                "end":   {"line": end_line, "character": end_col},
            },
        })

    return {"generalDiagnostics": diagnostics}


def run_static_analysis_mypy(args):
    """
    Drop-in replacement for run_static_analysis_typet5 (which uses pyright).

    Annotates the target function in the source file with the candidate type,
    runs mypy on the modified copy, converts output to Pyright schema, and
    writes the result JSON to result_path / output_file.

    Args tuple matches run_static_analysis_typet5:
        (k, proj_path, file_path, result_path, func_name,
         pred_params, pred_return, output_file)
    """
    import libcst as cst
    from run.run_static_analysis import OverrideAnnotationTransformer

    k, proj_path, file_path, result_path, func_name, pred_params, pred_return, output_file = args

    with open(proj_path / file_path, "r") as f:
        code = f.read()

    module = cst.parse_module(code)
    wrapper = cst.metadata.MetadataWrapper(module)

    transformer = OverrideAnnotationTransformer(func_name, pred_params, pred_return)
    cand_module = wrapper.visit(transformer)

    modified_file_path = str(file_path)[:-3] + f"_{k}.py"

    with open(proj_path / modified_file_path, "w") as f:
        f.write(cand_module.code)

    logger.debug(f"Running mypy for {modified_file_path}")

    output = run_mypy(modified_file_path, cwd=str(proj_path))
    output_json = json.dumps(output)

    with open(result_path / output_file, "w") as f:
        f.write(output_json)
