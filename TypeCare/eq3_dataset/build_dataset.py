"""
EQ3 Step 1: Build the FastAPI dataset.

Scans the FastAPI source repo, extracts functions with type annotations,
samples 60 non-trivial ones, strips the ground-truth annotations, and uses
a local LLM (via Ollama) to generate top-5 type candidates for each.

Output: eq3_dataset/eq3_transformed_result.json
        (same schema as prediction/Example/transformed_result.json)

Usage:
    # Clone FastAPI first if needed:
    #   git clone --depth=1 https://github.com/fastapi/fastapi.git /tmp/fastapi
    python3 eq3_dataset/build_dataset.py --fastapi_path /tmp/fastapi \
            [--model phi3:mini] [--sample 60] [--seed 42]
"""

import ast
import json
import random
import re
import time
import argparse
import urllib.request
from pathlib import Path


# ---------------------------------------------------------------------------
# Trivial / uninteresting type names to skip
# ---------------------------------------------------------------------------
_TRIVIAL = {'str', 'int', 'bool', 'float', 'None', 'Any', 'bytes',
            'Optional', 'dict', 'list', 'set', 'tuple', 'type', 'object'}


# ---------------------------------------------------------------------------
# AST extraction
# ---------------------------------------------------------------------------

def extract_annotated_functions(filepath: Path, repo_name: str,
                                file_rel_path: str) -> list:
    try:
        src = filepath.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src)
    except (SyntaxError, OSError):
        return []

    results = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.class_stack = []

        def visit_ClassDef(self, node):
            self.class_stack.append(node.name)
            self.generic_visit(node)
            self.class_stack.pop()

        def visit_FunctionDef(self, node):
            self._visit_func(node)

        def visit_AsyncFunctionDef(self, node):
            self._visit_func(node)

        def _visit_func(self, node):
            if len(node.body) <= 1:
                return

            annotated_params = []
            for arg in node.args.args:
                if arg.arg in ('self', 'cls'):
                    continue
                if arg.annotation:
                    annotated_params.append(
                        (arg.arg, ast.unparse(arg.annotation))
                    )

            has_return = node.returns is not None
            ret_ann = ast.unparse(node.returns) if node.returns else None

            if not annotated_params and not has_return:
                return

            func_name = ('.'.join(self.class_stack + [node.name])
                         if self.class_stack else node.name)
            # Short source: just the first line + up to 3 body lines
            lines = ast.unparse(node).splitlines()
            source_snippet = '\n'.join(lines[:6])

            if annotated_params:
                param, expect = annotated_params[0]
                results.append({
                    'repo_name':  repo_name,
                    'file_path':  file_rel_path,
                    'target':     func_name,
                    'params':     [param],
                    'expects':    [expect],
                    'source':     source_snippet,
                })
            elif has_return:
                results.append({
                    'repo_name':  repo_name,
                    'file_path':  file_rel_path,
                    'target':     func_name,
                    'params':     ['__RET__'],
                    'expects':    [ret_ann],
                    'source':     source_snippet,
                })

    Visitor().visit(tree)
    return results


def is_interesting(entry: dict) -> bool:
    expect = entry['expects'][0]
    if expect in _TRIVIAL:
        return False
    if len(expect) <= 2:
        return False
    clean = expect.replace('.', '')
    if not clean.replace('_', '').isalpha():
        return False
    return True


# ---------------------------------------------------------------------------
# LLM type prediction via Ollama  (short prompt, capped tokens)
# ---------------------------------------------------------------------------

def _ollama_generate(prompt: str, model: str, timeout: int = 25,
                     num_predict: int = 80) -> str:
    payload = json.dumps({
        "model":   model,
        "prompt":  prompt,
        "stream":  False,
        "options": {"num_predict": num_predict, "temperature": 0.2},
    }).encode()
    req = urllib.request.Request(
        "http://localhost:11434/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
            return data.get("response", "")
    except Exception as e:
        return f"ERROR: {e}"


def _parse_type_list(raw: str) -> list:
    raw = raw.strip()
    try:
        result = json.loads(raw)
        if isinstance(result, list):
            return [str(x).strip() for x in result[:5]]
    except json.JSONDecodeError:
        pass

    m = re.search(r'\[([^\[\]]+)\]', raw, re.DOTALL)
    if m:
        try:
            result = json.loads('[' + m.group(1) + ']')
            if isinstance(result, list):
                return [str(x).strip() for x in result[:5]]
        except json.JSONDecodeError:
            pass

    tokens = re.findall(r'"([A-Za-z][A-Za-z0-9_\[\], \.]*)"', raw)
    if tokens:
        return tokens[:5]
    return []


def build_prompt(entry: dict) -> str:
    """Short, focused prompt that fits in num_predict=80 tokens."""
    param = entry['params'][0]
    source = entry['source']
    is_ret = (param == '__RET__')
    slot = "return type" if is_ret else f"type of `{param}`"
    # Keep source very short
    short_src = '\n'.join(source.splitlines()[:4])
    return (
        f"Python function (annotation hidden):\n{short_src}\n\n"
        f"Top 5 likely Python types for the {slot}? "
        f'Reply ONLY as JSON array, e.g. ["A","B","C","D","E"]'
    )


def predict_types(entry: dict, model: str, retries: int = 2) -> list:
    for attempt in range(retries):
        raw = _ollama_generate(build_prompt(entry), model)
        if raw.startswith("ERROR"):
            print(f" [err#{attempt+1}: {raw[7:50]}]", end="", flush=True)
            time.sleep(1)
            continue
        types = _parse_type_list(raw)
        if types:
            return types
    return ["str", "int", "bool", "Any", "None"]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Build EQ3 FastAPI dataset")
    parser.add_argument("--fastapi_path", default="/tmp/fastapi")
    parser.add_argument("--model",  default="phi3:mini")
    parser.add_argument("--sample", type=int, default=60)
    parser.add_argument("--seed",   type=int, default=42)
    parser.add_argument("--out",    default="eq3_dataset/eq3_transformed_result.json")
    args = parser.parse_args()

    fastapi_path = Path(args.fastapi_path)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not fastapi_path.exists():
        print(f"FastAPI not found at {fastapi_path}")
        print("Run: git clone --depth=1 https://github.com/fastapi/fastapi.git /tmp/fastapi")
        return

    # Resume from partial save if it exists
    done = {}
    if out_path.exists():
        with open(out_path) as f:
            existing = json.load(f)
        for e in existing:
            done[e['target'] + '|' + e['params'][0]] = e
        print(f"Resuming: {len(done)} entries already done")

    # Extract & sample
    print("Scanning FastAPI source...")
    all_funcs = []
    base = fastapi_path / "fastapi"
    for py_file in sorted(base.rglob("*.py")):
        rel = str(py_file.relative_to(fastapi_path))
        all_funcs.extend(extract_annotated_functions(py_file, "fastapi", rel))

    interesting = [f for f in all_funcs if is_interesting(f)]
    random.seed(args.seed)
    sample = random.sample(interesting, min(args.sample, len(interesting)))
    print(f"Found {len(all_funcs)} total, {len(interesting)} non-trivial, "
          f"sampled {len(sample)}")

    # Generate predictions
    print(f"Generating with {args.model}...")
    output = list(done.values())  # start from already-completed

    for i, entry in enumerate(sample):
        key = entry['target'] + '|' + entry['params'][0]
        if key in done:
            continue  # already done

        print(f"  [{i+1}/{len(sample)}] {entry['target']}({entry['params'][0]}) "
              f"gt={entry['expects'][0]}", end="  ", flush=True)

        preds = predict_types(entry, args.model)
        while len(preds) < 5:
            preds.append("Any")
        preds = preds[:5]
        print(f"→ {preds}")

        output.append({
            "repo_name":         entry["repo_name"],
            "file_path":         entry["file_path"],
            "target":            entry["target"],
            "params":            entry["params"],
            "predictions":       [[p] for p in preds],
            "total_predictions": None,
            "expects":           entry["expects"],
            "cat":               "builtins",
            "generic":           False,
        })

        # Save incrementally every 5 entries
        if len(output) % 5 == 0:
            with open(out_path, "w") as f:
                json.dump(output, f, indent=2)

    # Final save
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2)

    print(f"\nSaved {len(output)} entries to {out_path}")
    in_top5 = sum(
        1 for e in output
        if e["expects"][0] in [p[0] for p in e["predictions"]]
    )
    print(f"Ground truth in LLM top-5: {in_top5}/{len(output)} "
          f"({in_top5/len(output)*100:.1f}%)")


if __name__ == "__main__":
    main()


if __name__ == "__main__":
    main()
