"""
EQ2: Compositional Augmentation for nested types.

The existing TypeCare augmentation (check_var_change in rerank.py) only
suggests entirely new flat types from the similarity model. It cannot improve
a prediction like List[str] → List[int] because it treats the type as an
atomic token and never touches the inner type argument.

This module adds a compositional step that fires when:
  1. The top-ranked candidate after re-ranking is a parameterized type
     (has at least one type argument, e.g. List[str], Dict[str, int]).
  2. Static analysis still reports errors after re-ranking (i.e. the
     outer container may be right but the inner type(s) are wrong).

Strategy
--------
Given a top-1 candidate like List[str]:
  - Keep the outer container (List).
  - For each inner type slot, collect candidate inner types from three
    sources (in priority order):
      a) Static analysis error messages: if Pyright/Mypy says
         "type str is not assignable to List[int]", extract int as a hint.
      b) The type similarity model's top suggestions for the same parameter
         (the same `find_top_types_by_tree` used by check_var_change).
      c) A small set of common primitives (int, str, float, bool, None, Any).
  - Build the cross-product of inner type candidates (capped at max_new=3
    new candidates to keep runtime bounded).
  - Run static analysis on each composed candidate.
  - Merge these new AnalysisResult objects into the ranked list.

This is entirely additive — it runs after the existing augmentation and
does not change any existing logic.
"""

from __future__ import annotations

import ast
import itertools
import os
from copy import copy
from functools import cmp_to_key
from typing import List, Optional, Tuple

from typet5.type_check import parse_type_str, normalize_type

from .run_static_analysis import run_static_analysis_typet5

import re

# ---------------------------------------------------------------------------
# Common primitive fallback types for inner slots
# ---------------------------------------------------------------------------
_PRIMITIVE_INNER_TYPES = ["int", "str", "float", "bool", "None", "Any", "bytes"]

# Max new composed candidates to try (keeps runtime bounded)
MAX_NEW_CANDIDATES = 3


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_parameterized(type_str: str) -> bool:
    """Return True if the type string contains a type argument, e.g. List[int]."""
    try:
        pt = parse_type_str(type_str)
        return len(pt.args) > 0
    except Exception:
        return False


def _outer_container(type_str: str) -> Optional[str]:
    """Return the outer container name, e.g. 'List' from 'List[int]'."""
    try:
        pt = parse_type_str(type_str)
        if pt.args:
            return str(pt.head[-1])
    except Exception:
        pass
    return None


def _inner_types(type_str: str) -> List[str]:
    """Return the inner type arguments as strings, e.g. ['int'] from 'List[int]'."""
    try:
        pt = parse_type_str(type_str)
        return [str(arg) for arg in pt.args]
    except Exception:
        return []


def _compose(container: str, inner_types: List[str]) -> str:
    """Compose container + inner types into a type string, e.g. List[int, str]."""
    if not inner_types:
        return container
    args_str = ", ".join(inner_types)
    return f"{container}[{args_str}]"


def _extract_type_hints_from_errors(analysis_result: list) -> List[str]:
    """
    Mine static analysis error messages for type hints.

    For reportReturnType:  'Type "X" is not assignable to return type "Y"'
                            → both X and Y are candidates
    For reportArgumentType: 'Argument of type "X" cannot be assigned to
                             parameter of type "Y"'
                            → both X and Y are candidates

    Returns a deduplicated list of type strings found in the error messages.
    """
    hints = []
    quoted = re.compile(r'"([^"]+)"')
    for err in analysis_result:
        rule = err.get("rule", "")
        msg = err.get("message", "")
        if rule in ("reportReturnType", "reportArgumentType",
                    "reportAssignmentType", "reportOperatorIssue"):
            for token in quoted.findall(msg):
                # Only keep tokens that look like Python type expressions
                try:
                    parse_type_str(token)
                    hints.append(token)
                except Exception:
                    pass
    # Deduplicate while preserving order
    seen = set()
    result = []
    for h in hints:
        if h not in seen:
            seen.add(h)
            result.append(h)
    return result


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def compositional_augment(
    solution_list: list,          # already-sorted AnalysisResult list from rerank()
    param_counter,
    ret_counter,
    funcname: str,
    clf,
    ret_clf,
    find_top_types_by_tree_fn,    # injected to avoid circular import
) -> Tuple[list, list]:
    """
    Compositional augmentation step for EQ2.

    Takes the sorted solution list from rerank() and tries to improve the
    top-1 nested-type prediction by substituting inner type arguments.

    Returns (updated_solution_list, correct_num_list) with the same
    structure as check_var_change.
    """
    from run.rerank import AnalysisResult, get_diff_by_remove
    from utils import remove_prefix_filename, remove_suffix_filename
    import json, shutil
    from multiprocessing import Pool

    if not solution_list:
        return solution_list, []

    top_sol = solution_list[0]

    # Only fire if the top-1 prediction is a parameterized type
    # and there are still errors after re-ranking.
    top_preds = top_sol.pred  # list of type strings, one per param
    top_errors = top_sol.analysis_result

    # Find which parameter positions have parameterized top-1 predictions
    parameterized_positions = []
    for i, (param, pred) in enumerate(zip(top_sol.params, top_preds)):
        if pred is not None and _is_parameterized(str(pred)):
            parameterized_positions.append(i)

    if not parameterized_positions:
        return solution_list, []

    # Only proceed if there are still errors (otherwise top-1 is already good)
    if len(top_errors) == 0:
        return solution_list, []

    correct_num = []
    new_solutions = []
    run_info_list = []
    new_pred_list = []

    candidate_index = 20  # start above the original 10 candidates (10-19 used by check_var_change)

    for pos in parameterized_positions:
        param = str(top_sol.params[pos])
        current_pred = str(top_preds[pos])
        container = _outer_container(current_pred)
        current_inner = _inner_types(current_pred)

        if container is None or not current_inner:
            continue

        # --- Source (a): hints from error messages ---
        error_hints = _extract_type_hints_from_errors(top_errors)

        # --- Source (b): similarity model suggestions (flat types only) ---
        is_ret = (param == "__RET__" and not top_sol.is_property)
        if is_ret:
            model_suggestions = find_top_types_by_tree_fn(
                ret_counter, top_sol.ctx_types, top_sol.target_ctx_types,
                funcname, ret_clf, is_return=True, top_n=5, threshold=0.8
            )
        else:
            model_suggestions = find_top_types_by_tree_fn(
                param_counter, top_sol.ctx_types, top_sol.target_ctx_types,
                param, clf, is_return=False, top_n=5, threshold=0.8
            )
        model_flat_types = [str(t) for t, _ in model_suggestions
                            if not _is_parameterized(str(t))]

        # --- Source (c): primitives ---
        # Combine all candidate inner types, deduplicated, current inner excluded
        all_inner_candidates = []
        seen_inner = set()
        for t in error_hints + model_flat_types + _PRIMITIVE_INNER_TYPES:
            # Only keep types that differ from the current inner type(s)
            if t not in seen_inner and t not in current_inner:
                seen_inner.add(t)
                all_inner_candidates.append(t)

        if not all_inner_candidates:
            continue

        # Build new composed types by substituting each inner slot
        # For simplicity, replace all inner slots with the same candidate
        # (covers the common List[X], Dict[K,V] cases).
        new_composed = []
        for inner_candidate in all_inner_candidates[:MAX_NEW_CANDIDATES]:
            new_inner = [inner_candidate] * len(current_inner)
            composed = _compose(container, new_inner)
            # Validate it parses
            try:
                parse_type_str(composed)
            except Exception:
                continue
            # Skip if already in the existing top-10 predictions
            existing_preds = set(str(s.pred[pos]) for s in solution_list
                                 if s.pred and len(s.pred) > pos and s.pred[pos] is not None)
            if composed not in existing_preds:
                new_composed.append(composed)

        for composed_type in new_composed[:MAX_NEW_CANDIDATES]:
            # Build the full prediction vector for this candidate
            new_preds = list(copy(top_preds))
            new_preds[pos] = composed_type

            pred_params = {}
            pred_return = None
            for k, (p, v) in enumerate(zip(top_sol.params, new_preds)):
                if v is None:
                    continue
                if p == "__RET__":
                    pred_return = str(v)
                else:
                    pred_params[str(p)] = str(v)

            # Check if this composed type is already the correct answer
            str_preds = [str(x) for x in new_preds]
            str_expects = [str(x) for x in top_sol.expects]
            try:
                norm_preds = [str(parse_type_str(x).normalized()) for x in str_preds]
                norm_expects = [str(parse_type_str(x).normalized()) for x in str_expects]
                if norm_preds == norm_expects:
                    correct_num.append(candidate_index)
            except Exception:
                pass

            run_info_list.append((
                candidate_index,
                top_sol.proj_path,
                top_sol.file_path,
                top_sol.result_path,
                top_sol.func_name,
                pred_params,
                pred_return,
                f"comp_{candidate_index}.json",
            ))
            new_pred_list.append((candidate_index, new_preds))
            candidate_index += 1

    if not run_info_list:
        return solution_list, []

    # Skip if the source file doesn't exist (e.g. dataset not downloaded)
    src_file = str(top_sol.proj_path / top_sol.file_path)
    if not os.path.exists(src_file):
        return solution_list, correct_num

    # Run static analysis on all composed candidates
    try:
        src_file = str(top_sol.proj_path / top_sol.file_path)
        bak = src_file + ".bak"
        src_exists = os.path.exists(src_file)
        if src_exists:
            shutil.copy(src_file, bak)
        with Pool() as pool:
            pool.map(run_static_analysis_typet5, run_info_list)
    finally:
        if src_exists and os.path.exists(bak):
            shutil.move(bak, src_file)

    # Load results and build AnalysisResult objects
    for (run_idx, new_preds), (run_info) in zip(new_pred_list, run_info_list):
        cand_idx, proj_path, file_path, result_path, func_name, _, _, output_file = run_info
        cand_json_path = result_path / output_file
        if not cand_json_path.exists():
            continue
        try:
            with open(cand_json_path) as f:
                raw = json.load(f)["generalDiagnostics"]
            for mod in raw:
                mod["file"] = remove_suffix_filename(
                    remove_prefix_filename(mod["file"]), is_removed=False
                )
        except Exception:
            continue

        removed_path = result_path / "removed.json"
        if not removed_path.exists():
            continue
        with open(removed_path) as f:
            removed = json.load(f)["generalDiagnostics"]
        for rem in removed:
            rem["file"] = remove_suffix_filename(
                remove_prefix_filename(rem["file"]), is_removed=True
            )

        diff = get_diff_by_remove(raw, removed)

        sol = AnalysisResult(
            proj_path=top_sol.proj_path,
            file_path=top_sol.file_path,
            result_path=top_sol.result_path,
            func_name=top_sol.func_name,
            expects=top_sol.expects,
            num=cand_idx,
            analysis_result=diff,
            pred=new_preds,
            params=top_sol.params,
            param_counter=param_counter,
            ret_counter=ret_counter,
            is_property=top_sol.is_property,
            ctx_types=top_sol.ctx_types,
            target_ctx_types=top_sol.target_ctx_types,
            total_preds=top_sol.total_preds,
            clf=clf,
            ret_clf=ret_clf,
        )
        new_solutions.append(sol)

    if not new_solutions:
        return solution_list, correct_num

    # Merge and re-sort
    merged = new_solutions + solution_list
    merged.sort(key=cmp_to_key(AnalysisResult.compare))
    return merged, correct_num
