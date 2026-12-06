"""Hand-label the golden set from eval/golden/candidates.md, one question at a time, in the terminal.

    uv run python eval/label.py              # next unlabelled candidate
    uv run python eval/label.py --only C05   # one candidate
    uv run python eval/label.py --list       # progress

You make every call. For each candidate you keep, edit or reject the question, then judge a pool of turns
one by one (relevant or not). Your "y" turns become `relevant_turn_ids`; their speakers are offered as
`expected_speakers` for you to confirm. Nothing is written to questions.jsonl until you confirm the line.

How the pool is built (so the labels don't favour any one retriever):
  - the top turns from every retrieval config in eval/configs/ (dense, sparse, hybrid, rerank, translate), plus
  - turns in indexed sittings containing the candidate's keywords, sampled up to a cap,
  merged, de-duplicated and SHUFFLED with a fixed seed. You never see which system found a turn or at what rank.
  This is TREC-style pooling: recall is measured against the relevant turns the pool surfaced, not against
  every relevant turn in Hansard. Say so wherever the numbers are published.

Partial work is saved after every judgement to eval/golden/.labelling/<candidate>.json, so quitting mid-question
loses nothing.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import textwrap
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EVAL = Path(__file__).resolve().parent
GOLDEN_DIR = EVAL / "golden"
CANDIDATES = GOLDEN_DIR / "candidates.md"
QUESTIONS = GOLDEN_DIR / "questions.jsonl"
PARTIAL = GOLDEN_DIR / ".labelling"
CONFIGS = EVAL / "configs"

POOL_RETRIEVER_K = 10  # per config
POOL_KEYWORD_CAP = 25  # keyword hits sampled into the pool
SEED = 20261206
PREVIEW_CHARS = 700


@dataclass(frozen=True)
class Candidate:
    cid: str
    lang: str
    qtype: str
    question: str
    keywords: tuple[str, ...]  # every term must appear (case-insensitive substring)
    speaker_id: str | None
    party: str | None
    note: str


@dataclass
class Partial:
    cid: str
    question: str
    pool: list[str]
    judged: dict[str, bool] = field(default_factory=dict)


# ---------- candidates.md ----------

_PARTIES = {"PH", "PN", "BN", "GPS", "GRS", "WARISAN", "MUDA", "KDM", "PBM", "BEBAS"}


def parse_evidence(cell: str) -> tuple[tuple[str, ...], str | None, str | None]:
    """'banjir + kelantan: 58 turns' -> (('banjir','kelantan'), None, None);
    'ptptn | mustapha: 7 turns' -> (('ptptn',), 'mustapha', None); 'banjir | PN: ...' -> party PN."""
    head = cell.split(":", 1)[0].strip()
    if not head or head.lower() == "n/a":
        return (), None, None
    terms_part, _, who = head.partition("|")
    terms = tuple(t.strip().lower() for t in terms_part.split("+") if t.strip())
    who = who.strip()
    if not who:
        return terms, None, None
    return (terms, None, who) if who.upper() in _PARTIES else (terms, who, None)


def parse_candidates(md: str) -> list[Candidate]:
    out: list[Candidate] = []
    for line in md.splitlines():
        # the table escapes a pipe inside a cell as "\\|" (evidence cells use it for speaker or party)
        row = line.strip().replace("\\|", "\x00")
        cells = (
            [c.strip().replace("\x00", "|") for c in row.strip("|").split("|")]
            if line.startswith("|")
            else []
        )
        if len(cells) < 6 or not re.fullmatch(r"C\d+", cells[0]):
            continue
        cid, lang, qtype, question = cells[0], cells[1], cells[2], cells[3]
        note = cells[-1]
        evidence = " | ".join(cells[4:-1])
        terms, speaker, party = parse_evidence(evidence)
        out.append(Candidate(cid, lang, qtype, question, terms, speaker, party, note))
    return out


# ---------- pooling ----------


def keyword_match(text: str, terms: Iterable[str]) -> bool:
    low = text.lower()
    return all(t in low for t in terms)


def build_pool(
    retriever_ids: Iterable[list[str]],
    keyword_ids: list[str],
    *,
    cap: int = POOL_KEYWORD_CAP,
    seed: int = SEED,
) -> list[str]:
    """Union of every config's ranked turns and a seeded sample of keyword hits, shuffled so rank and source
    are hidden. Deterministic for the same inputs."""
    rng = random.Random(seed)
    pool: list[str] = []
    for ranked in retriever_ids:
        pool.extend(t for t in ranked if t not in pool)
    extra = [t for t in keyword_ids if t not in pool]
    rng.shuffle(extra)
    pool.extend(extra[:cap])
    rng.shuffle(pool)
    return pool


def to_golden_line(
    qid: str,
    c: Candidate,
    question: str,
    relevant: list[str],
    speakers: list[str],
    reference: str,
    answerable: bool,
) -> dict[str, Any]:
    return {
        "id": qid, "candidate": c.cid, "lang": c.lang, "type": c.qtype, "question": question,
        "filters": {"date_from": None, "date_to": None, "speaker_id": c.speaker_id, "party": c.party},
        "relevant_turn_ids": relevant, "expected_speakers": speakers, "reference_answer": reference,
        "answerable": answerable,
    }  # fmt: skip


def next_qid(lines: list[dict[str, Any]]) -> str:
    nums = [int(m.group(1)) for d in lines if (m := re.fullmatch(r"q(\d+)", str(d.get("id", ""))))]
    return f"q{(max(nums) + 1) if nums else 1:03d}"


# ---------- data on disk (your machine) ----------


def load_golden() -> list[dict[str, Any]]:
    if not QUESTIONS.exists():
        return []
    return [json.loads(x) for x in QUESTIONS.read_text(encoding="utf-8").splitlines() if x.strip()]


def indexed_turns() -> dict[str, dict[str, Any]]:
    """Every turn in an indexed sitting, by turn_id. Only indexed sittings can be answered."""
    from tanyadewan.config import load_config

    cfg = load_config()
    indexed = (
        set(json.loads(cfg.index.state.read_text(encoding="utf-8"))) if cfg.index.state.exists() else set()
    )
    turns: dict[str, dict[str, Any]] = {}
    for path in sorted(cfg.parse.turns_dir.glob("*.jsonl")):
        if path.stem not in indexed:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                t = json.loads(line)
                turns[str(t["turn_id"])] = t
    return turns


def retriever_rankings(c: Candidate, question: str) -> list[list[str]]:
    import yaml

    from tanyadewan.retrieve.search import Filters, search
    from tanyadewan.speakers.parties import current_parties

    members = tuple(s for s, p in current_parties().items() if p == c.party) if c.party else ()
    filters = Filters(speaker_id=c.speaker_id, speaker_ids=members)
    out: list[list[str]] = []
    for path in sorted(CONFIGS.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        res = search(question, filters, POOL_RETRIEVER_K, mode=str(raw["mode"]), rerank=bool(raw["rerank"]),
                     translate=bool(raw.get("translate_query", False)))  # fmt: skip
        ranked: list[str] = []
        for h in res.hits:
            tid = str(h.payload.get("turn_id"))
            if tid not in ranked:
                ranked.append(tid)
        out.append(ranked)
    return out


# ---------- terminal ----------


def ask(prompt: str, choices: str = "", default: str = "") -> str:
    while True:
        ans = input(prompt).strip()
        if not ans and default:
            return default
        if not choices or ans.lower() in choices:
            return ans.lower() if choices else ans
        print(f"  type one of: {', '.join(choices)}")


def show_turn(i: int, n: int, t: dict[str, Any], full: bool = False) -> None:
    text = str(t.get("text") or "")
    body = text if full or len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS] + " […]"
    who = t.get("speaker_name") or t.get("speaker_raw") or "?"
    role = f", {t['role']}" if t.get("role") else ""
    print(f"\n── {i}/{n}  {t.get('sitting_date')}  {who}{role}  [{t['turn_id']}]")
    if t.get("section_heading"):
        print(f"   {t['section_heading']}")
    print(textwrap.indent(textwrap.fill(body, 100), "   "))


def save_partial(p: Partial) -> None:
    PARTIAL.mkdir(parents=True, exist_ok=True)
    (PARTIAL / f"{p.cid}.json").write_text(
        json.dumps(p.__dict__, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def load_partial(cid: str) -> Partial | None:
    path = PARTIAL / f"{cid}.json"
    return Partial(**json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None


def label_one(
    c: Candidate, turns: dict[str, dict[str, Any]], rank: Callable[[Candidate, str], list[list[str]]]
) -> bool:
    """Returns False if the user quit."""
    print(f"\n==== {c.cid}  [{c.lang} / {c.qtype}]  {c.question}")
    if c.note:
        print(f"     note: {c.note}")
    if c.speaker_id or c.party:
        print(f"     filter: speaker={c.speaker_id} party={c.party}")
    p = load_partial(c.cid)
    if p is None:
        act = ask("  [k]eep / [e]dit / [r]eject / [q]uit? ", "kerq")
        if act == "q":
            return False
        if act == "r":
            PARTIAL.mkdir(parents=True, exist_ok=True)
            (PARTIAL / f"{c.cid}.rejected").write_text("", encoding="utf-8")
            return True
        question = ask("  question: ") if act == "e" else c.question
        print("  pooling (runs every retrieval config once)…")
        kw = [tid for tid, t in turns.items() if c.keywords and keyword_match(str(t.get("text") or ""), c.keywords)
              and (not c.speaker_id or t.get("speaker_id") == c.speaker_id)]  # fmt: skip
        pool = [t for t in build_pool(rank(c, question), kw) if t in turns]
        p = Partial(c.cid, question, pool)
        save_partial(p)
    todo = [t for t in p.pool if t not in p.judged]
    print(f"  {len(p.pool)} turns in the pool, {len(todo)} left to judge. y = relevant, n = not, m = full text, "
          f"b = undo last, q = save and quit")  # fmt: skip
    i = len(p.judged)
    while todo:
        tid = todo[0]
        show_turn(i + 1, len(p.pool), turns[tid])
        a = ask("   relevant? [y/n/m/b/q] ", "ynmbq")
        if a == "m":
            show_turn(i + 1, len(p.pool), turns[tid], full=True)
            continue
        if a == "q":
            save_partial(p)
            return False
        if a == "b":
            if p.judged:
                last = list(p.judged)[-1]
                del p.judged[last]
                todo.insert(0, last)
                i -= 1
            continue
        p.judged[tid] = a == "y"
        save_partial(p)
        todo.pop(0)
        i += 1
    relevant = [t for t in p.pool if p.judged.get(t)]
    seen: list[str] = []
    for t in relevant:
        sid = str(turns[t].get("speaker_id") or "")
        if sid and sid not in seen:
            seen.append(sid)
    default_answerable = c.qtype != "unanswerable"
    print(f"\n  you marked {len(relevant)} relevant turn(s).")
    if c.qtype == "unanswerable" and relevant:
        print("  heads-up: this was an 'unanswerable' candidate but you found relevant turns.")
    answerable = ask(f"  answerable? [y/n] (default {'y' if default_answerable else 'n'}) ", "yn",
                     "y" if default_answerable else "n") == "y"  # fmt: skip
    if answerable and not relevant:
        print("  answerable with no relevant turns would score nothing. Mark it unanswerable or reject it.")
        answerable = ask("  answerable? [y/n] ", "yn") == "y"
    sp = ask(f"  expected_speakers {seen} (enter to accept, or comma-separated ids): ")
    speakers = [s.strip() for s in sp.split(",") if s.strip()] if sp else seen
    reference = ask("  reference answer in your words (optional, enter to skip): ")
    golden = load_golden()
    line = to_golden_line(next_qid(golden), c, p.question, relevant, speakers, reference, answerable)
    print("\n" + json.dumps(line, ensure_ascii=False, indent=1))
    if ask("  write this line? [y/n] ", "yn") == "y":
        with QUESTIONS.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        (PARTIAL / f"{c.cid}.json").unlink(missing_ok=True)
        print(f"  saved as {line['id']}.")
    return True


def done_ids() -> set[str]:
    done = {str(d.get("candidate")) for d in load_golden() if d.get("candidate")}
    if PARTIAL.exists():
        done |= {p.stem for p in PARTIAL.glob("*.rejected")}
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="label one candidate id, e.g. C05")
    ap.add_argument("--list", action="store_true", help="show progress and exit")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cands = parse_candidates(CANDIDATES.read_text(encoding="utf-8"))
    done = done_ids()
    if args.list:
        golden = load_golden()
        print(f"{len(golden)} in questions.jsonl, {len(done)} of {len(cands)} candidates handled.")
        for lang in ("ms", "en", "mixed"):
            print(f"  {lang}: {sum(1 for d in golden if d.get('lang') == lang)}")
        open_ = [c.cid for c in cands if c.cid not in done]
        print(f"  left: {' '.join(open_) or 'none'}")
        return 0
    todo = [c for c in cands if (c.cid == args.only if args.only else c.cid not in done)]
    if not todo:
        print("Nothing left to label." if not args.only else f"No candidate {args.only}.")
        return 0
    print("Loading turns from indexed sittings…")
    turns = indexed_turns()
    print(f"{len(turns):,} turns.")
    for c in todo:
        if not label_one(c, turns, retriever_rankings):
            print("Saved. Run again to carry on.")
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
