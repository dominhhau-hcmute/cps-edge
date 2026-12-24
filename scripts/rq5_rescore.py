"""Re-score M9 candidates already on disk (no model calls): agreement with the draft gold and, for F8, with
every reading. Prints the Cedar of any candidate whose best agreement is below --show.

    uv run python scripts/rq5_rescore.py results/rq5/runs/OURS/qwen2.5_32b/0/candidates.jsonl --show 0.95
"""
import argparse
import json
import sys
from pathlib import Path

from cpsedge.authoring.m9 import agree_with_draft, agree_with_readings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--show", type=float, default=0.95)
    ap.add_argument("--template", default="")
    a = ap.parse_args(argv)
    from cpsedge.contracts import load_attributes  # same schema as the m9 CLI
    schema = load_attributes("schema/attributes.yaml")
    seen = set()
    for line in Path(a.path).read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if not r.get("valid") or (a.template and r["template_id"] != a.template):
            continue
        key = (r["template_id"], r["cedar"])
        if key in seen:
            continue
        seen.add(key)
        d = agree_with_draft(r["cedar"], r["template_id"], schema)
        rd = agree_with_readings(r["cedar"], r["template_id"], schema)
        best = max(rd.values()) if rd else d
        tag = "  ".join(f"{k.rsplit('-', 1)[-1]}={v:.2f}" for k, v in rd.items()) if rd else f"draft={d:.2f}"
        print(f"{r['template_id']}  {tag}")
        if best is not None and best < a.show:
            print("    " + r["cedar"].replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
