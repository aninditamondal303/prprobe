"""Run the benchmark (resumable).

Examples:
  python benchmark/run_eval.py reports --split all
  python benchmark/run_eval.py review --split heldout --configs diff_only,context,tools,full
  python benchmark/run_eval.py score --split heldout
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from prprobe.config import load_config
from prprobe.eval.dataset import Example, load_dataset
from prprobe.eval.metrics import RunRecord, compute
from prprobe.eval.runner import ABLATIONS, build_reports, run
from prprobe.llm.factory import make_provider

ROOT = Path(__file__).resolve().parent


def _select(examples: list[Example], split: str, limit: int | None, shard: str | None) -> list[Example]:
    chosen = [e for e in examples if split in ("all", e.split)]
    if shard:
        i, n = (int(x) for x in shard.split("/"))
        chosen = [e for k, e in enumerate(chosen) if k % n == i]
    return chosen[:limit] if limit else chosen


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["reports", "review", "score"])
    ap.add_argument("--dataset", default=str(ROOT / "dataset.json"))
    ap.add_argument("--split", default="heldout", choices=["dev", "heldout", "all"])
    ap.add_argument("--configs", default=",".join(ABLATIONS))
    ap.add_argument("--clones", default=str(ROOT / "clones"))
    ap.add_argument("--workdir", default=str(ROOT / "workdir"))
    ap.add_argument("--reports", default=str(ROOT / "sandbox_reports"))
    ap.add_argument("--results", default=str(ROOT / "results" / "runs.jsonl"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--shard", help="i/n")
    ap.add_argument("--pause", type=float, default=0.0)
    ap.add_argument("--include-unscored", action="store_true")
    args = ap.parse_args()

    examples = _select(load_dataset(Path(args.dataset)), args.split, args.limit, args.shard)
    if not args.include_unscored:
        examples = [e for e in examples if e.scored]
    configs = [c for c in args.configs.split(",") if c]

    if args.command == "reports":
        build_reports(examples, Path(args.clones), Path(args.workdir), Path(args.reports))
        print(f"sandbox reports ready for {len(examples)} examples")
    elif args.command == "review":
        out = Path(args.results)
        out.parent.mkdir(parents=True, exist_ok=True)
        cfg = load_config()
        n = run(
            examples,
            configs,
            cfg,
            lambda: make_provider(cfg.provider),
            Path(args.clones),
            Path(args.workdir),
            Path(args.reports),
            out,
            pause_s=args.pause,
        )
        print(f"wrote {n} new records to {out}")
    else:
        records = [
            RunRecord.model_validate_json(line) for line in Path(args.results).read_text().splitlines() if line.strip()
        ]
        truth = {e.id: (e.kind, e.truth) for e in examples}
        table = [compute(c, records, truth).as_dict() for c in configs]
        print(json.dumps(table, indent=2))


if __name__ == "__main__":
    main()
