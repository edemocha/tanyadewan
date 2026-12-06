"""Turn the latest eval run into the README's results tables.

    uv run python eval/run_eval.py        # writes eval/results/<date>-<config>.jsonl
    uv run python eval/publish.py         # prints markdown to paste under "Evaluation" in README.md

Reads the newest date's per-question JSONL files (one per config) and prints two tables: every config side
by side, then the deployed config split by question language. Nothing is recomputed differently from
run_eval.py: it reuses run_eval.summarise.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

EVAL = Path(__file__).resolve().parent
RESULTS = EVAL / "results"
GOLDEN = EVAL / "golden" / "questions.jsonl"
DEPLOYED = "5_hybrid_rerank_translate"


def latest_runs(results: Path) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    files = sorted(results.glob("*.jsonl"))
    dates = sorted({m.group(1) for f in files if (m := re.match(r"(\d{4}-\d{2}-\d{2})-", f.name))})
    if not dates:
        raise SystemExit("No results yet. Run eval/run_eval.py first.")
    day = dates[-1]
    runs = {}
    for f in files:
        if f.name.startswith(day + "-"):
            rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
            runs[f.stem[len(day) + 1 :]] = rows
    return day, runs


def pct(v: Any) -> str:
    return "–" if v is None else f"{v * 100:.0f}%"


def num(v: Any) -> str:
    return "–" if v is None else f"{v:.2f}"


def render(
    day: str, runs: dict[str, list[dict[str, Any]]], golden: list[dict[str, Any]], deployed: str
) -> str:
    from run_eval import summarise

    n = len(golden)
    langs = {lang: sum(1 for q in golden if q.get("lang") == lang) for lang in ("ms", "en", "mixed")}
    unans = sum(1 for q in golden if not q.get("answerable", True))
    out = [
        f"Golden set: {n} hand-labelled questions ({langs['ms']} BM, {langs['en']} English, {langs['mixed']} mixed; "
        f"{unans} unanswerable). Run {day}, retrieval only, k = 8.",
        "",
        "| config | recall@8 | MRR | nDCG@8 | correct refusal | false refusal | p50 ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for name in sorted(runs):
        s = summarise(runs[name])
        mark = " (deployed)" if name == deployed else ""
        out.append(f"| {name}{mark} | {pct(s['recall'])} | {num(s['mrr'])} | {num(s['ndcg'])} | "
                   f"{pct(s['refusal'])} | {pct(s['false_refusal'])} | {s['p50_ms'] or '–'} |")  # fmt: skip
    if deployed in runs:
        out += ["", f"By question language ({deployed}):", "",
                "| language | n | recall@8 | MRR | false refusal |", "|---|---|---|---|---|"]  # fmt: skip
        for lang, label in (("ms", "BM"), ("en", "English"), ("mixed", "Mixed")):
            part = [r for r in runs[deployed] if r.get("lang") == lang]
            if part:
                s = summarise(part)
                out.append(
                    f"| {label} | {len(part)} | {pct(s['recall'])} | {num(s['mrr'])} | {pct(s['false_refusal'])} |"
                )
    out += ["", "Relevance labels come from a pooled judgement: each question's pool is the union of every config's "
            "top 10 plus a sample of keyword matches, shown shuffled with rank and source hidden. Recall is "
            "measured against the relevant turns that pool surfaced, not every relevant turn in Hansard."]  # fmt: skip
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deployed", default=DEPLOYED, help="config name to split by language")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(EVAL))
    golden = [json.loads(x) for x in GOLDEN.read_text(encoding="utf-8").splitlines() if x.strip()]
    day, runs = latest_runs(RESULTS)
    print(render(day, runs, golden, args.deployed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
