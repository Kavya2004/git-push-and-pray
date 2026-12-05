"""
EQ1: Does the choice of type checker (Pyright vs Mypy) affect TypeCare's
accuracy and runtime?

Usage
-----
After running pre_analysis with both checkers and then analysis.run for both,
call this script:

    python -m evaluation.eq1_checker_comparison \
        --pyright_output output/typet5_result_pyright.pkl \
        --mypy_output    output/typet5_result_mypy.pkl \
        --pyright_timing data/TypeT5_preanalysis_timing_pyright.json \
        --mypy_timing    data/TypeT5_preanalysis_timing_mypy.json

It prints:
  1. Accuracy table (Top-1 exact match, before/after for each checker)
  2. McNemar's test p-value (paired significance test)
  3. Per-check timing comparison (mean ± std)
  4. End-to-end timing comparison
"""

import pickle
import json
import argparse
import numpy as np
from pathlib import Path
from scipy.stats import chi2
from tabulate import tabulate
from typet5.type_check import parse_type_str


# ---------------------------------------------------------------------------
# McNemar's test
# ---------------------------------------------------------------------------

def mcnemar_test(correct_a, correct_b):
    """
    McNemar's test on paired binary outcomes.

    correct_a, correct_b: lists of bool (True = correct at Top-1)
    Returns: (chi2_stat, p_value, b, c)
      b = A correct, B wrong
      c = A wrong, B correct
    """
    assert len(correct_a) == len(correct_b), "Lists must be the same length"
    b = sum(1 for a, bv in zip(correct_a, correct_b) if a and not bv)
    c = sum(1 for a, bv in zip(correct_a, correct_b) if not a and bv)

    if b + c == 0:
        return 0.0, 1.0, b, c

    # With continuity correction (standard for McNemar)
    stat = (abs(b - c) - 1) ** 2 / (b + c)
    # chi2 with 1 df
    from scipy.stats import chi2 as _chi2
    p = 1 - _chi2.cdf(stat, df=1)
    return stat, p, b, c


# ---------------------------------------------------------------------------
# Load pickle results
# ---------------------------------------------------------------------------

def load_results(pkl_path):
    """Load a ProblemList pickle saved by analysis.run."""
    with open(pkl_path, "rb") as f:
        return pickle.load(f)


def top1_correct(analysis_obj):
    """Return a list of bools: was the Top-1 after-solution correct?"""
    # Accept either a ProblemList or an Analysis object wrapping one
    if hasattr(analysis_obj, 'problem_list'):
        problem_list = analysis_obj.problem_list
    else:
        problem_list = analysis_obj
    results = []
    for problem in problem_list.get_problem_list():
        if not problem.after_solutions:
            results.append(False)
            continue
        top1_idx = problem.after_solutions[0]
        results.append(top1_idx in problem.correct_num_list)
    return results


# ---------------------------------------------------------------------------
# Load per-check timing CSVs from data/ tree
# ---------------------------------------------------------------------------

def collect_per_check_times(data_root: Path, tool: str) -> list:
    """
    Walk data/<tool>/**/checker_timing.csv and collect all per-check durations.
    Returns a flat list of float seconds.
    """
    times = []
    for csv_file in data_root.glob(f"{tool}/**/checker_timing.csv"):
        with open(csv_file) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                parts = line.split(",")
                if len(parts) == 2:
                    try:
                        times.append(float(parts[1]))
                    except ValueError:
                        pass
    return times


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="EQ1: Pyright vs Mypy comparison")
    parser.add_argument("--pyright_output", type=str, default=None,
                        help="Path to pyright ProblemList pickle (output/typet5_result_pyright.pkl)")
    parser.add_argument("--mypy_output", type=str, default=None,
                        help="Path to mypy ProblemList pickle (output/typet5_result_mypy.pkl)")
    parser.add_argument("--pyright_timing", type=str, default=None,
                        help="Path to pyright end-to-end timing JSON")
    parser.add_argument("--mypy_timing", type=str, default=None,
                        help="Path to mypy end-to-end timing JSON")
    parser.add_argument("--data_dir", type=str, default="data",
                        help="Root data directory for per-check timing CSVs (default: data)")
    parser.add_argument("--tool", type=str, default="TypeT5",
                        help="Tool name subfolder inside data_dir (default: TypeT5)")
    args = parser.parse_args()

    data_root = Path(args.data_dir)

    # ------------------------------------------------------------------
    # 1. Accuracy comparison (requires both pkl files)
    # ------------------------------------------------------------------
    if args.pyright_output and args.mypy_output:
        pr_problems = load_results(args.pyright_output)
        my_problems = load_results(args.mypy_output)

        pr_correct = top1_correct(pr_problems)
        my_correct = top1_correct(my_problems)

        pr_acc = sum(pr_correct) / len(pr_correct) * 100
        my_acc = sum(my_correct) / len(my_correct) * 100

        stat, p_val, b, c = mcnemar_test(pr_correct, my_correct)

        print("\n=== EQ1: Accuracy Comparison (Top-1 Exact Match after TypeCare) ===")
        print(tabulate([
            ["Pyright", f"{sum(pr_correct)}/{len(pr_correct)}", f"{pr_acc:.1f}%"],
            ["Mypy",    f"{sum(my_correct)}/{len(my_correct)}", f"{my_acc:.1f}%"],
        ], headers=["Checker", "Correct/Total", "Accuracy"], tablefmt="pretty"))

        print(f"\nMcNemar's test (continuity-corrected):")
        print(f"  b (Pyright✓, Mypy✗) = {b}")
        print(f"  c (Pyright✗, Mypy✓) = {c}")
        print(f"  chi² = {stat:.4f},  p = {p_val:.4f}")
        if p_val > 0.05:
            print("  → No significant difference (p > 0.05)")
        else:
            print("  → Significant difference (p ≤ 0.05)")
    else:
        print("[Accuracy] Skipping — provide --pyright_output and --mypy_output")

    # ------------------------------------------------------------------
    # 2. Per-check timing
    # ------------------------------------------------------------------
    pyright_times_dir = data_root / f"{args.tool}_pyright"
    mypy_times_dir    = data_root / f"{args.tool}_mypy"

    # Try tool-specific subdirs first, fall back to shared tool dir
    pr_times = collect_per_check_times(data_root, f"{args.tool}_pyright")
    my_times = collect_per_check_times(data_root, f"{args.tool}_mypy")

    if not pr_times:
        pr_times = collect_per_check_times(data_root, args.tool)
        my_times = []  # only have pyright if not separated

    if pr_times or my_times:
        print("\n=== EQ1: Per-Check Timing ===")
        rows = []
        if pr_times:
            rows.append(["Pyright", len(pr_times),
                         f"{np.mean(pr_times):.3f}s",
                         f"{np.std(pr_times):.3f}s",
                         f"{np.median(pr_times):.3f}s"])
        if my_times:
            rows.append(["Mypy", len(my_times),
                         f"{np.mean(my_times):.3f}s",
                         f"{np.std(my_times):.3f}s",
                         f"{np.median(my_times):.3f}s"])
        if pr_times and my_times:
            speedup = np.mean(pr_times) / np.mean(my_times)
            rows.append(["Speedup (Pyright/Mypy)", "", f"{speedup:.2f}×", "", ""])

        print(tabulate(rows,
                       headers=["Checker", "N checks", "Mean", "Std", "Median"],
                       tablefmt="pretty"))
    else:
        print("[Timing] No per-check timing CSVs found — run pre_analysis first")

    # ------------------------------------------------------------------
    # 3. End-to-end timing
    # ------------------------------------------------------------------
    e2e_rows = []
    for label, path_arg in [("Pyright", args.pyright_timing), ("Mypy", args.mypy_timing)]:
        if path_arg and Path(path_arg).exists():
            with open(path_arg) as f:
                info = json.load(f)
            e2e_rows.append([label,
                              f"{info.get('total_seconds', '?'):.1f}s",
                              f"{info.get('total_minutes', '?'):.1f} min"])

    # Also check default paths
    for label, default_name in [
        ("Pyright", f"data/{args.tool}_preanalysis_timing_pyright.json"),
        ("Mypy",    f"data/{args.tool}_preanalysis_timing_mypy.json"),
    ]:
        if not any(r[0] == label for r in e2e_rows):
            p = Path(default_name)
            if p.exists():
                with open(p) as f:
                    info = json.load(f)
                e2e_rows.append([label,
                                 f"{info.get('total_seconds', '?'):.1f}s",
                                 f"{info.get('total_minutes', '?'):.1f} min"])

    if e2e_rows:
        print("\n=== EQ1: End-to-End Pre-Analysis Timing ===")
        print(tabulate(e2e_rows,
                       headers=["Checker", "Total (s)", "Total (min)"],
                       tablefmt="pretty"))
    else:
        print("[E2E Timing] No timing JSON found — run pre_analysis first")


if __name__ == "__main__":
    main()
