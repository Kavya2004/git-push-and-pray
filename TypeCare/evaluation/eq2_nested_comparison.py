"""
EQ2: Can compositional augmentation recover nested types?

Compares TypeCare (baseline) vs TypeCare + compositional augmentation on
parameterized / nested type predictions.

Usage
-----
Run analysis twice — once without --comp, once with:

    python -m analysis.run --tool=typet5
    cp output/typet5_result.pkl output/typet5_result_baseline.pkl

    python -m analysis.run --tool=typet5 --comp
    cp output/typet5_result.pkl output/typet5_result_comp.pkl

Then:
    python -m evaluation.eq2_nested_comparison \
        --baseline output/typet5_result_baseline.pkl \
        --comp     output/typet5_result_comp.pkl

Prints:
  1. Overall Top-1/3/5 exact & base accuracy, baseline vs +comp
  2. Nested-type-only breakdown (problems where the ground-truth type
     contains at least one type argument, e.g. List[int], Dict[str,Any])
  3. McNemar test on Top-1 exact match for nested problems only
  4. Counts of how many nested problems compositional augmentation
     actually changed (promoted or demoted)
"""

import pickle
import argparse
from pathlib import Path
from collections import defaultdict
from tabulate import tabulate
from scipy.stats import chi2 as _chi2

from typet5.type_check import parse_type_str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_nested(type_str: str) -> bool:
    try:
        pt = parse_type_str(str(type_str))
        return len(pt.args) > 0
    except Exception:
        return False


def _problem_has_nested_expect(problem) -> bool:
    return any(_is_nested(str(e)) for e in problem.expects if e is not None)


def _top1_exact_correct(problem) -> bool:
    if not problem.after_solutions:
        return False
    top1 = problem.after_solutions[0]
    return top1 in problem.correct_num_list


def _topk_exact_correct(problem, k: int) -> bool:
    for idx in problem.after_solutions[:k]:
        if idx in problem.correct_num_list:
            return True
    return False


def _topk_base_correct(problem, k: int, check_base_fn) -> bool:
    after_preds = [problem.preds[i] for i in problem.after_solutions[:k]
                   if i < len(problem.preds)]
    for preds in after_preds:
        if preds is None:
            continue
        if check_base_fn(preds, problem.expects):
            return True
    return False


def _check_base_correct(preds, expects) -> bool:
    for pred, expect in zip(preds, expects):
        try:
            pred_t  = parse_type_str(str(pred)).normalized()
            exp_t   = parse_type_str(str(expect)).normalized()
            if pred_t.head != exp_t.head:
                return False
        except Exception:
            return False
    return True


def mcnemar(a_correct, b_correct):
    b = sum(1 for a, b in zip(a_correct, b_correct) if a and not b)
    c = sum(1 for a, b in zip(a_correct, b_correct) if not a and b)
    if b + c == 0:
        return 0.0, 1.0, b, c
    stat = (abs(b - c) - 1) ** 2 / (b + c)
    p = 1 - _chi2.cdf(stat, df=1)
    return stat, p, b, c


def load(path):
    with open(path, "rb") as f:
        obj = pickle.load(f)
    # Accept either an Analysis wrapper or a ProblemList directly
    if hasattr(obj, "problem_list"):
        return obj.problem_list
    return obj


# ---------------------------------------------------------------------------
# Accuracy tables
# ---------------------------------------------------------------------------

def accuracy_table(problem_list, label: str) -> dict:
    problems = problem_list.get_problem_list()
    n = len(problems)
    if n == 0:
        return {}

    rows = {}
    for k in (1, 3, 5):
        exact = sum(_topk_exact_correct(p, k) for p in problems)
        base  = sum(_topk_base_correct(p, k, _check_base_correct) for p in problems)
        rows[k] = {
            "exact": exact, "exact_pct": exact / n * 100,
            "base":  base,  "base_pct":  base  / n * 100,
            "n": n,
        }
    return rows


def print_comparison_table(baseline_rows, comp_rows, title: str):
    headers = ["k", "Baseline Exact", "+Comp Exact", "Δ Exact",
                    "Baseline Base",  "+Comp Base",  "Δ Base"]
    rows = []
    for k in (1, 3, 5):
        b = baseline_rows.get(k, {})
        c = comp_rows.get(k, {})
        if not b or not c:
            continue
        rows.append([
            f"Top-{k}",
            f"{b['exact']}/{b['n']} ({b['exact_pct']:.1f}%)",
            f"{c['exact']}/{c['n']} ({c['exact_pct']:.1f}%)",
            f"{c['exact_pct'] - b['exact_pct']:+.1f}%",
            f"{b['base']}/{b['n']} ({b['base_pct']:.1f}%)",
            f"{c['base']}/{c['n']} ({c['base_pct']:.1f}%)",
            f"{c['base_pct'] - b['base_pct']:+.1f}%",
        ])
    print(f"\n=== {title} ===")
    print(tabulate(rows, headers=headers, tablefmt="pretty"))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="EQ2: nested type compositional augmentation comparison")
    parser.add_argument("--baseline", required=True, help="Pkl from analysis.run without --comp")
    parser.add_argument("--comp",     required=True, help="Pkl from analysis.run with --comp")
    args = parser.parse_args()

    baseline_pl = load(args.baseline)
    comp_pl     = load(args.comp)

    baseline_problems = baseline_pl.get_problem_list()
    comp_problems     = comp_pl.get_problem_list()

    assert len(baseline_problems) == len(comp_problems), (
        f"Problem list lengths differ: {len(baseline_problems)} vs {len(comp_problems)}"
    )

    # ---- Overall accuracy ----
    b_rows = accuracy_table(baseline_pl, "Baseline")
    c_rows = accuracy_table(comp_pl,     "+Comp")
    print_comparison_table(b_rows, c_rows, "Overall Accuracy")

    # ---- Nested-type-only accuracy ----
    # Build sub-lists of problems where the ground truth contains a nested type
    class _SubPL:
        def __init__(self, problems): self._p = problems
        def get_problem_list(self): return self._p

    nested_baseline = _SubPL([p for p in baseline_problems if _problem_has_nested_expect(p)])
    nested_comp     = _SubPL([p for p in comp_problems     if _problem_has_nested_expect(p)])

    nb_rows = accuracy_table(nested_baseline, "Baseline (nested)")
    nc_rows = accuracy_table(nested_comp,     "+Comp (nested)")
    print_comparison_table(nb_rows, nc_rows, "Nested-Type-Only Accuracy")

    # ---- McNemar on Top-1 for nested problems ----
    b_nested_problems = nested_baseline.get_problem_list()
    c_nested_problems = nested_comp.get_problem_list()

    b_top1 = [_top1_exact_correct(p) for p in b_nested_problems]
    c_top1 = [_top1_exact_correct(p) for p in c_nested_problems]

    stat, p_val, b, c_val = mcnemar(b_top1, c_top1)
    print(f"\nMcNemar's test on Top-1 (nested problems, n={len(b_nested_problems)}):")
    print(f"  b (Baseline✓, +Comp✗) = {b}")
    print(f"  c (Baseline✗, +Comp✓) = {c_val}")
    print(f"  chi² = {stat:.4f},  p = {p_val:.4f}")
    if p_val <= 0.05:
        print("  → Significant improvement (p ≤ 0.05)")
    else:
        print("  → No significant difference (p > 0.05)")

    # ---- Detail: how many nested problems did compositional augmentation change? ----
    promoted   = sum(1 for a, b in zip(b_top1, c_top1) if not a and b)
    demoted    = sum(1 for a, b in zip(b_top1, c_top1) if a and not b)
    unchanged  = sum(1 for a, b in zip(b_top1, c_top1) if a == b)
    print(f"\nNested-problem Top-1 changes:")
    print(tabulate([
        ["Promoted (wrong → right)", promoted],
        ["Demoted  (right → wrong)", demoted],
        ["Unchanged",                unchanged],
    ], headers=["Change", "Count"], tablefmt="pretty"))

    # ---- Container-level breakdown ----
    container_counts = defaultdict(lambda: {"total": 0, "baseline": 0, "comp": 0})
    for bp, cp in zip(b_nested_problems, c_nested_problems):
        for e in bp.expects:
            if e is None:
                continue
            try:
                pt = parse_type_str(str(e))
                if pt.args:
                    cont = pt.head[-1]
                    container_counts[cont]["total"] += 1
                    if _top1_exact_correct(bp):
                        container_counts[cont]["baseline"] += 1
                    if _top1_exact_correct(cp):
                        container_counts[cont]["comp"] += 1
            except Exception:
                pass

    cont_rows = []
    for cont, d in sorted(container_counts.items(), key=lambda x: -x[1]["total"]):
        n = d["total"]
        b_acc = d["baseline"] / n * 100
        c_acc = d["comp"] / n * 100
        cont_rows.append([cont, n,
                          f"{d['baseline']} ({b_acc:.0f}%)",
                          f"{d['comp']} ({c_acc:.0f}%)",
                          f"{c_acc - b_acc:+.1f}%"])

    print("\n=== Container-Level Breakdown (Top-1 Exact) ===")
    print(tabulate(cont_rows,
                   headers=["Container", "N", "Baseline", "+Comp", "Δ"],
                   tablefmt="pretty"))


if __name__ == "__main__":
    main()
