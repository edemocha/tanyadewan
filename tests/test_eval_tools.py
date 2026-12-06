"""The golden-set labeller and the results publisher: pure logic only (no Qdrant, no data/)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

EVAL = Path(__file__).resolve().parent.parent / "eval"


def _stub_backend() -> None:
    """run_eval imports the retriever at module level; these tests never search, so stand in for it."""
    for name, attrs in {
        "tanyadewan": {}, "tanyadewan.retrieve": {}, "tanyadewan.speakers": {},
        "tanyadewan.retrieve.search": {"Filters": object, "search": None},
        "tanyadewan.speakers.parties": {"current_parties": dict},
    }.items():  # fmt: skip
        if name not in sys.modules:
            mod = ModuleType(name)
            mod.__dict__.update(attrs)
            sys.modules[name] = mod


def _load(name: str) -> ModuleType:
    try:
        import tanyadewan.retrieve.search  # noqa: F401
    except Exception:
        _stub_backend()
    sys.path.insert(0, str(EVAL))
    spec = importlib.util.spec_from_file_location(name, EVAL / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


label = _load("label")


def test_parse_evidence_shapes() -> None:
    assert label.parse_evidence("banjir + kelantan: 58 turns / 32 sittings") == (
        ("banjir", "kelantan"),
        None,
        None,
    )
    assert label.parse_evidence("ptptn | mustapha: 7 turns / 3 sittings") == (("ptptn",), "mustapha", None)
    assert label.parse_evidence("banjir | PN: 144 turns / 46 sittings") == (("banjir",), None, "PN")
    assert label.parse_evidence("n/a") == ((), None, None)


def test_parse_candidates_reads_the_real_file() -> None:
    cands = label.parse_candidates((EVAL / "golden" / "candidates.md").read_text(encoding="utf-8"))
    assert len(cands) == 60
    by_id = {c.cid: c for c in cands}
    assert by_id["C31"].speaker_id == "mustapha" and by_id["C31"].keywords == ("ptptn",)
    assert by_id["C39"].party == "PN"
    assert by_id["C50"].qtype == "unanswerable"
    assert by_id["C57"].keywords == ()


def test_pool_is_union_deduped_capped_and_deterministic() -> None:
    ranked = [["a", "b", "c"], ["b", "d"]]
    kw = ["c", "e", "f", "g", "h"]
    p1 = label.build_pool(ranked, kw, cap=2, seed=1)
    p2 = label.build_pool(ranked, kw, cap=2, seed=1)
    assert p1 == p2
    assert len(p1) == len(set(p1)) == 6  # a b c d + 2 sampled keyword hits
    assert {"a", "b", "c", "d"} <= set(p1)


def test_keyword_match_needs_every_term() -> None:
    assert label.keyword_match("Isu BANJIR di Kelantan", ["banjir", "kelantan"])
    assert not label.keyword_match("Isu banjir di Johor", ["banjir", "kelantan"])


def test_golden_line_matches_the_harness_format() -> None:
    c = label.Candidate(
        "C31", "ms", "speaker", "Apa kata Mustapha tentang PTPTN?", ("ptptn",), "mustapha", None, ""
    )
    line = label.to_golden_line("q007", c, c.question, ["DR-1:0001"], ["mustapha"], "", True)
    assert line["filters"] == {"date_from": None, "date_to": None, "speaker_id": "mustapha", "party": None}
    assert line["relevant_turn_ids"] == ["DR-1:0001"] and line["answerable"] is True
    assert label.next_qid([]) == "q001"
    assert label.next_qid([{"id": "q009"}, {"id": "q002"}]) == "q010"


def test_publish_renders_tables(tmp_path: Path) -> None:
    publish = _load("publish")
    rows = [
        {
            "id": "q001",
            "lang": "ms",
            "answerable": True,
            "not_found": False,
            "recall": 1.0,
            "mrr": 1.0,
            "ndcg": 1.0,
            "ms": 900,
        },
        {
            "id": "q002",
            "lang": "en",
            "answerable": True,
            "not_found": False,
            "recall": 0.5,
            "mrr": 0.5,
            "ndcg": 0.6,
            "ms": 1100,
        },
        {
            "id": "q003",
            "lang": "mixed",
            "answerable": False,
            "not_found": True,
            "recall": None,
            "mrr": 0.0,
            "ndcg": None,
            "ms": 700,
        },
    ]
    for name in ("1_dense", "5_hybrid_rerank_translate"):
        (tmp_path / f"2026-12-07-{name}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )
    day, runs = publish.latest_runs(tmp_path)
    golden = [{"lang": r["lang"], "answerable": r["answerable"]} for r in rows]
    md = publish.render(day, runs, golden, "5_hybrid_rerank_translate")
    assert day == "2026-12-07"
    assert "| 5_hybrid_rerank_translate (deployed) | 75% | 0.75 |" in md
    assert "| English | 1 | 50% |" in md
    assert "1 unanswerable" in md
