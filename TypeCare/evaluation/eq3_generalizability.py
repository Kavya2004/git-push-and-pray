"""
EQ3: Are TypeCare's results generalizable over other Python datasets?

Compares LLM-only baseline (top-1 of LLM top-5) against TypeCare
(after re-ranking) on the FastAPI extension dataset.

Usage:
    python -m evaluation.eq3_generalizability \
        --fastapi_pkl  output/fastapi_result.pkl \
        --dataset_json eq3_dataset/eq3_transformed_result.json

Prints:
  1. LLM baseline vs TypeCare accuracy (Top-1/3/5 exact & base)
  2. Per-category breakdown (by ground-truth type family)
  3. McNemar test on Top-1 exact match
  4. Summary of which functions TypeCare promoted / demoted
"""

import pickle
import json
import argparse
from collections import defaultdict
from tabulate import tabulate
from scipy.stats import chi2 as _chi2

from typet5.type_check import parse_type_str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_pkl(path):
    with open(path, "rb") as f:
        obj = pickle.load(f)
    return obj.problem_list if hasattr(obj, "problem_list") else obj


def _norm(t):
    try:
        return str(parse_type_str(str(t)).normalized())
    except Exception:
        return str(t)


def top1_exact(problem) -> bool:
    if not problem.after_solutions:
        return False
    return problem.after_solutions[0] in problem.correct_num_list


def topk_exact(problem, k) -> bool:
    for idx in problem.after_solutions[:k]:
        if idx in problem.correct_num_list:
            return True
    return False


def topk_base(problem, k) -> bool:
    after_preds = [problem.preds[i] for i in problem.after_solutions[:k]
                   if i < len(problem.preds)]
    for preds in after_preds:
        if preds is None:
            continue
        try:
            for pred, expect in zip(preds, problem.expects):
                if parse_type_str(str(pred)).normalized().head != \
                   parse_type_str(str(expect)).normalized().head:
                    break
            else:
                return True
        except Exception:
            pass
    return False


def llm_top1_exact(problem) -> bool:
    """Is the LLM's raw top-1 prediction (before_solutions[0]) correct?"""
    if not problem.before_solutions:
        return False
    return problem.before_solutions[0] in problem.correct_num_list


def mcnemar(a_correct, b_correct):
    b = sum(1 for a, bv in zip(a_correct, b_correct) if a and not bv)
    c = sum(1 for a, bv in zip(a_correct, b_correct) if not a and bv)
    if b + c == 0:
        return 0.0, 1.0, b, c
    stat = (abs(b - c) - 1) ** 2 / (b + c)
    p = 1 - _chi2.cdf(stat, df=1)
    return stat, p, b, c


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="EQ3: FastAPI generalizability report")
    parser.add_argument("--fastapi_pkl",  default="output/fastapi_result.pkl")
    parser.add_argument("--dataset_json", default="eq3_dataset/eq3_transformed_result.json")
    args = parser.parse_args()

    pl = load_pkl(args.fastapi_pkl)
    problems = pl.get_problem_list()
    n = len(problems)
    print(f"FastAPI problems: {n}")

    # Load original dataset for LLM-baseline info
    with open(args.dataset_json) as f:
        dataset = json.load(f)
    # Map target+param -> dataset entry
    ds_map = {(d['target'], d['params'][0]): d for d in dataset}

    # ---- Build LLM-baseline correct flags ----
    llm_top1 = [llm_top1_exact(p) for p in problems]
    tc_top1  = [top1_exact(p) for p in problems]

    # ---- Accuracy table ----
    rows = []
    for k in (1, 3, 5):
        llm_k = sum(llm_top1[:]) if k == 1 else sum(
            any(problem.before_solutions[j] in problem.correct_num_list
                for j in range(min(k, len(problem.before_solutions))))
            for problem in problems
        )
        tc_k = sum(topk_exact(p, k) for p in problems)
        tc_base_k = sum(topk_base(p, k) for p in problems)
        rows.append([
            f"Top-{k}",
            f"{llm_k}/{n} ({llm_k/n*100:.1f}%)",
            f"{tc_k}/{n} ({tc_k/n*100:.1f}%)",
            f"{tc_k/n*100 - llm_k/n*100:+.1f}%",
            f"{tc_base_k}/{n} ({tc_base_k/n*100:.1f}%)",
        ])

    print("\n=== EQ3: LLM Baseline vs TypeCare (FastAPI) ===")
    print(tabulate(rows,
                   headers=["k", "LLM Baseline Exact", "TypeCare Exact", "Δ Exact",
                             "TypeCare Base"],
                   tablefmt="pretty"))

    # ---- McNemar on Top-1 ----
    stat, p_val, b, c_val = mcnemar(llm_top1, tc_top1)
    print(f"\nMcNemar's test (LLM top-1 vs TypeCare top-1, n={n}):")
    print(f"  b (LLM✓, TypeCare✗) = {b}")
    print(f"  c (LLM✗, TypeCare✓) = {c_val}")
    print(f"  chi² = {stat:.4f},  p = {p_val:.4f}")
    if p_val <= 0.05:
        print("  → Significant improvement (p ≤ 0.05)")
    else:
        print("  → No significant difference (p > 0.05)")

    # ---- Promoted / demoted ----
    promoted = [(problems[i].target, problems[i].expects[0])
                for i in range(n) if not llm_top1[i] and tc_top1[i]]
    demoted  = [(problems[i].target, problems[i].expects[0])
                for i in range(n) if llm_top1[i] and not tc_top1[i]]
    unchanged_correct   = sum(1 for a, b in zip(llm_top1, tc_top1) if a and b)
    unchanged_incorrect = sum(1 for a, b in zip(llm_top1, tc_top1) if not a and not b)

    print(f"\nTop-1 outcome breakdown (n={n}):")
    print(tabulate([
        ["Both correct (LLM+TypeCare)",          unchanged_correct],
        ["Promoted: LLM wrong → TypeCare right", len(promoted)],
        ["Demoted:  LLM right → TypeCare wrong", len(demoted)],
        ["Both wrong",                            unchanged_incorrect],
    ], headers=["Outcome", "Count"], tablefmt="pretty"))

    if promoted:
        print("\nPromoted examples (TypeCare recovered correct type):")
        for target, expect in promoted[:5]:
            print(f"  {target} → {expect}")

    if demoted:
        print("\nDemoted examples (TypeCare displaced correct LLM prediction):")
        for target, expect in demoted[:5]:
            print(f"  {target} → {expect}")

    # ---- Ground-truth type family breakdown ----
    family_counts = defaultdict(lambda: {"n": 0, "llm": 0, "tc": 0})
    for i, p in enumerate(problems):
        expect = p.expects[0] if p.expects else "?"
        try:
            head = parse_type_str(str(expect)).head[-1]
        except Exception:
            head = str(expect)
        family_counts[head]["n"] += 1
        if llm_top1[i]:
            family_counts[head]["llm"] += 1
        if tc_top1[i]:
            family_counts[head]["tc"] += 1

    fam_rows = []
    for head, d in sorted(family_counts.items(), key=lambda x: -x[1]["n"]):
        cnt = d["n"]
        llm_a = d["llm"] / cnt * 100
        tc_a  = d["tc"]  / cnt * 100
        fam_rows.append([head, cnt,
                         f"{d['llm']} ({llm_a:.0f}%)",
                         f"{d['tc']} ({tc_a:.0f}%)",
                         f"{tc_a - llm_a:+.0f}%"])

    print("\n=== Type-Family Breakdown (Top-1 Exact) ===")
    print(tabulate(fam_rows,
                   headers=["GT Type", "N", "LLM", "TypeCare", "Δ"],
                   tablefmt="pretty"))


if __name__ == "__main__":
    main()
