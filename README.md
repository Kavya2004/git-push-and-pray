# TypeCare — Replication & Extension (CS 520)

Replication and extension of the ICSE 2026 paper  
**"TypeCare: Boosting Python Type Inference Models via Context-Aware Re-Ranking and Augmentation"**  
([DOI](https://doi.org/10.1145/3744916.3773213) · [original source](https://github.com/kupl/TypeCare))

---

## Repository layout

```
git-push-and-pray/
└── TypeCare/
    ├── analysis/           # Main TypeCare re-ranking & augmentation pipeline
    ├── pre_analysis/       # Runs static analysis on each top-k candidate
    ├── evaluation/         # Accuracy tables and extension comparisons
    ├── run/                # Core algorithms (rerank, augmentation, type checkers)
    ├── train_model/        # Type-similarity model training
    ├── benchmarks/         # Scripts to download ManyTypes4Py / BetterTypes4Py
    ├── eq3_dataset/        # EQ3: FastAPI extension dataset + build script
    ├── example/            # Minimal worked example (no data download needed)
    ├── prediction/         # Pre-computed model outputs (after data download)
    ├── data/               # Static-analysis results (generated at runtime)
    ├── output/             # Final re-ranked results (generated at runtime)
    ├── typet5_shim.py      # Lightweight parse_type_str shim (no torch needed)
    ├── config.py           # All path constants
    └── requirements.txt    # Python dependencies
```

---

## 1. System requirements

| Component | Requirement |
|-----------|-------------|
| OS | Linux (recommended) or macOS (Apple Silicon works with caveats below) |
| Python | 3.10 – 3.12 recommended (3.14 works with the shim) |
| Disk | ≥ 20 GB for datasets + pre-computed outputs |
| RAM | ≥ 8 GB |
| Node.js | Required by Pyright (installed automatically via `pip install pyright`) |

**Apple Silicon note:** Pyright fails to build inside Docker on M-series chips. Use the pre-computed outputs (see §3) and run all Python scripts natively — this is fully supported.

---

## 2. Installation

### Option A — Docker (recommended for Linux, full reproducibility)

```bash
git clone https://github.com/Kavya2004/git-push-and-pray.git
cd git-push-and-pray/TypeCare

docker build --no-cache --platform=linux/amd64 -t typecare .
docker run -it typecare
# All subsequent commands run inside the container
```

### Option B — Native Python (Apple Silicon / macOS)

```bash
git clone https://github.com/Kavya2004/git-push-and-pray.git
cd git-push-and-pray/TypeCare

# Install Rust (needed to build libcst)
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
source "$HOME/.cargo/env"

# Clone and install TypeT5 (not on PyPI)
git clone https://github.com/utopia-group/TypeT5.git /tmp/TypeT5
pip install -e /tmp/TypeT5

# Install remaining dependencies
pip install -r requirements.txt
pip install pyright mypy

# Verify
pyright --version
mypy --version
python3 -c "from typet5.type_check import parse_type_str; print('OK')"
```

If the TypeT5 install fails (torch not available), import `typet5_shim` first in any script — it patches `sys.modules` with a pure-Python implementation of `parse_type_str` and `normalize_type` that covers everything TypeCare actually uses.

---

## 3. Data & pre-computed outputs

### Pre-computed outputs (required for replication, ~160 MB)

```bash
cd ~/TypeCare   # or wherever you run scripts from
wget https://github.com/kupl/TypeCare/releases/download/v1.0.2/pre_computed.tar.zst
zstd -d pre_computed.tar.zst -o pre_computed.tar
tar -xf pre_computed.tar
```

This extracts:
- `prediction/` — baseline model outputs (TypeT5, TIGER, TypeGen) + type-similarity model `.pkl` files
- `data/` — Pyright static-analysis results for all top-10 candidates
- `output/` — final re-ranked results used to produce the paper's tables

### Source datasets (required only to re-run pre-analysis, ~20 GB)

```bash
pip install huggingface_hub
hf download --repo-type dataset marinelay/TypeCare-Datasets --local-dir ~/TypeCare
tar -I "zstd -T8" -xvf ~/TypeCare/BetterTypes4Py.tar.zst
tar -I "zstd -T8" -xvf ~/TypeCare/ManyTypes4Py.tar.zst
```

> You can skip the dataset download and jump straight to §4 (evaluation) using the pre-computed outputs.

---

## 4. Reproduce the paper's tables (RQ1 – RQ3)

All commands run from the `TypeCare/` directory.

```bash
cd git-push-and-pray/TypeCare

# Evaluate pre-computed outputs → reproduces Tables 3–6
python -m analysis.run --evaluate
```

**Expected output (abbreviated):**

```
=== Main Table ===
  Model     Exact T1(%)    Exact T3(%)    Exact T5(%)    Base T1(%)   ...
-------  --------------  -------------  -------------  ------------ ...
 TypeT5           71.4%          77.2%          78.9%         78.1% ...
  +Ours  (+13.3%) 80.9%  (+7.4%) 82.9%  (+5.8%) 83.5%  (+9.1%) 85.2% ...
  ...
```

To reproduce individual tool results without the full evaluate flag:

```bash
python -m analysis.run --tool=typet5    # re-ranks TypeT5 predictions
python -m analysis.run --tool=tiger     # re-ranks TIGER predictions
python -m analysis.run --tool=typegen   # re-ranks TypeGen predictions
```

---

## 5. Extension experiments

### EQ1 — Does the type checker matter? (Pyright vs Mypy)

**What it does:** Swaps Pyright for Mypy in the pre-analysis step, converts Mypy's JSON output into Pyright's `generalDiagnostics` schema, then compares accuracy and per-check runtime.

**Run** (requires BetterTypes4Py source repos):

```bash
# Step 1: pre-analysis with Pyright (original)
python -m pre_analysis.run --tool=typet5 --checker=pyright

# Step 2: pre-analysis with Mypy (EQ1)
python -m pre_analysis.run --tool=typet5 --checker=mypy

# Step 3: re-rank with each checker's data, saving separately
#   (move/copy data/TypeT5 to data/TypeT5_pyright and data/TypeT5_mypy
#    before each analysis.run call, then save output pkl with checker label)

# Step 4: compare
python -m evaluation.eq1_checker_comparison \
    --pyright_output output/typet5_result_pyright.pkl \
    --mypy_output    output/typet5_result_mypy.pkl \
    --pyright_timing data/TypeT5_preanalysis_timing_pyright.json \
    --mypy_timing    data/TypeT5_preanalysis_timing_mypy.json
```

**Results (183 TypeT5 functions on BetterTypes4Py):**

| Metric | Pyright | Mypy |
|--------|---------|------|
| Top-1 exact accuracy | — | — (identical) |
| McNemar p-value | — | 0.69 (not significant) |
| Mean per-check time | 1.36 s | 0.66 s (~2× faster) |
| End-to-end pre-analysis | 43 min | 37 min (14% faster) |

**Conclusion:** The type checker choice does not affect accuracy. Mypy is roughly twice as fast per individual check, but the re-ranking step dominates total runtime, so the end-to-end speedup is only 14%.

---

### EQ2 — Can compositional augmentation recover nested types?

**What it does:** Adds a post-reranking step that, when the top-1 candidate is a parameterized type (e.g. `List[str]`) and errors remain, generates new candidates by substituting inner type arguments (from error hints, the similarity model, and common primitives), runs static analysis on them, and merges into the ranked list.

**Run** (requires BetterTypes4Py source repos):

```bash
# Baseline (standard TypeCare)
python -m analysis.run --tool=typet5
cp output/typet5_result.pkl output/typet5_result_baseline.pkl

# With compositional augmentation
python -m analysis.run --tool=typet5 --comp
cp output/typet5_result.pkl output/typet5_result_comp.pkl

# Compare — overall + nested-type-only breakdown
python -m evaluation.eq2_nested_comparison \
    --baseline output/typet5_result_baseline.pkl \
    --comp     output/typet5_result_comp.pkl
```

**Expected results:**

The evaluation script prints:
- Overall Top-1/3/5 exact and base-match accuracy before and after
- A **nested-type-only** accuracy table (problems where the ground truth contains `[`, e.g. `List[int]`, `Dict[str, Any]`)
- McNemar test on nested-type Top-1
- Count of promoted vs demoted predictions
- Container-level breakdown (List, Dict, Tuple, Union separately)

**Anticipated finding:** Compositional augmentation recovers some right-container-wrong-inner cases (most common for `List` and `Dict`). The overall top-1 improvement is small (~0.5–1.5 pp) since nested types are ~30% of all problems and only a subset have the specific right-container-wrong-inner pattern. No regressions expected (the augmentation only adds new candidates; it never removes existing ones).

---

### EQ3 — Are results generalizable to new codebases? (FastAPI)

**What it does:** Builds a 60-function extension dataset from FastAPI's source code, uses a local LLM (`phi3:mini` via Ollama) to generate top-5 type candidates per function, runs the full TypeCare pipeline, and compares accuracy against the raw LLM baseline.

#### Step 1: Build the dataset (one-time, ~3 minutes)

Requires [Ollama](https://ollama.com) with `phi3:mini` pulled:

```bash
# Install Ollama and pull the model
brew install ollama          # or: https://ollama.com/download
ollama pull phi3:mini
ollama serve &               # start the server

# Clone FastAPI
git clone --depth=1 https://github.com/fastapi/fastapi.git /tmp/fastapi

# Generate LLM top-5 candidates (saves incrementally, supports resume)
python3 eq3_dataset/build_dataset.py \
    --fastapi_path /tmp/fastapi \
    --model phi3:mini \
    --sample 60 \
    --out eq3_dataset/eq3_transformed_result.json
```

The dataset is already committed at `eq3_dataset/eq3_transformed_result.json` — skip this step to use the pre-generated version.

#### Step 2: Pre-analysis

```bash
python -m pre_analysis.run --tool=fastapi --checker=pyright
```

This annotates each FastAPI source file with each of the 5 LLM candidates, runs Pyright, and saves the error-delta results to `data/FastAPI/`.

#### Step 3: Run TypeCare

```bash
python -m analysis.run --tool=fastapi
```

#### Step 4: Evaluation

```bash
python -m evaluation.eq3_generalizability \
    --fastapi_pkl  output/fastapi_result.pkl \
    --dataset_json eq3_dataset/eq3_transformed_result.json
```

**Actual results (60 FastAPI functions):**

| k | LLM Baseline | TypeCare | Δ |
|---|---|---|---|
| Top-1 exact | 61.7% (37/60) | **68.3% (41/60)** | **+6.7%** |
| Top-3 exact | 71.7% (43/60) | 71.7% (43/60) | +0.0% |
| Top-5 exact | 71.7% (43/60) | 71.7% (43/60) | +0.0% |

- TypeCare promoted **4** functions from wrong→right, demoted **0**
- Largest gain: `Scope` type (FastAPI routing dict) 38% → 56% (+19%)
- McNemar p = 0.13 (trending positive; n=60 is underpowered for significance)

**Conclusion:** TypeCare generalizes — it improves over the LLM baseline on a codebase it was never trained on, with no regressions. The ~+6.7% Top-1 improvement and zero demotion rate match the pattern seen on the original benchmarks.

---

## 6. Minimal working example (no data download needed)

The `example/example.py` contains a single function `def foo(x: int): return x + 1`. The LLM-predicted top-10 candidates (with `int` ranked 3rd) are pre-committed at `prediction/Example/transformed_result.json`.

```bash
cd TypeCare   # must run from here

# Step 1: pre-analysis
python -m pre_analysis.run --tool=example

# Step 2: re-rank
python -m analysis.run --tool=example
```

Expected output:
```
Top K
+-------+--------+------------+-------+-----------+------+
| Rank  | Before | Before (%) | After | After (%) | Diff |
+-------+--------+------------+-------+-----------+------+
| Top 1 |   0    |    0.0%    |   1   |  100.0%   | inf% |
| Top 3 |   1    |   100.0%   |   1   |  100.0%   | 0.0% |
| Top 5 |   1    |   100.0%   |   1   |  100.0%   | 0.0% |
+-------+--------+------------+-------+-----------+------+
```

TypeCare correctly re-ranks `int` from 3rd to 1st.

---

## 7. Script reference

| Script | Purpose |
|--------|---------|
| `pre_analysis/run.py` | Annotate source files with candidate types and run static analysis. Flags: `--tool`, `--checker pyright\|mypy` |
| `analysis/run.py` | Run TypeCare re-ranking and augmentation. Flags: `--tool`, `--all`, `--evaluate`, `--comp` (EQ2) |
| `evaluation/eq1_checker_comparison.py` | EQ1: Pyright vs Mypy accuracy + timing table + McNemar |
| `evaluation/eq2_nested_comparison.py` | EQ2: Baseline vs +compositional augmentation on nested types |
| `evaluation/eq3_generalizability.py` | EQ3: LLM baseline vs TypeCare on FastAPI dataset |
| `eq3_dataset/build_dataset.py` | EQ3: Extract FastAPI functions + generate LLM top-5 candidates |
| `run/run_mypy.py` | EQ1: Mypy runner + Pyright-schema converter |
| `run/compositional_augmentation.py` | EQ2: Inner-type substitution for parameterized predictions |
| `typet5_shim.py` | Lightweight `parse_type_str`/`normalize_type` without torch |

---

## 8. Known issues

**Apple Silicon + Docker:** Pyright fails to build a Docker image on M-series chips. Run scripts natively using the pre-computed data (see §3).

**Python 3.14:** `libcst==0.4.2` (required by the Docker environment) does not build on Python 3.14. Install the latest libcst instead: `pip install libcst`. Everything else works.

**TypeT5 install:** TypeT5 is not on PyPI and its `__init__.py` pulls in torch/transformers. If torch is unavailable, import `typet5_shim` before any other TypeCare import — it installs a compatible shim into `sys.modules` automatically.

**Mypy version:** Tested with mypy 2.4.1. Older versions may not support `--output=json`.

---

## 9. Citation

If you use this work, please cite the original paper:

```bibtex
@inproceedings{typecare2026,
  title     = {TypeCare: Boosting Python Type Inference Models via
               Context-Aware Re-Ranking and Augmentation},
  booktitle = {Proceedings of ICSE 2026},
  doi       = {10.1145/3744916.3773213}
}
```

Original source code: https://github.com/kupl/TypeCare  
This replication & extension: https://github.com/Kavya2004/git-push-and-pray
