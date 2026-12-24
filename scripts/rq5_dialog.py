"""Print one M11 dialog from an RQ5 run (questions, answers, regenerated Cedar).

    uv run python scripts/rq5_dialog.py results/rq5_confirm_smoke/<version>/dialogs.jsonl --template T-F8-03 --p 2
"""
import argparse
import json
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--template", required=True)
    ap.add_argument("--p", type=int, default=2)
    ap.add_argument("--strategy", default="pairwise")
    ap.add_argument("--eta", type=float, default=0.0)
    a = ap.parse_args(argv)
    for line in Path(a.path).read_text(encoding="utf-8").splitlines():
        d = json.loads(line)
        if (d.get("template_id") != a.template or int(d["p"]) != a.p or d["strategy"] != a.strategy
                or float(d["eta"]) != a.eta):
            continue
        print(f"{d['statement_id']} {d['template_id']} {d.get('model')} s{d.get('seed')} -> {d['state']} "
              f"(classes {d['classes_initial']}, regen {d['regenerations']}) {d.get('reason', '')}")
        for q in d["qa_log"]:
            exp = "" if q.get("expected") is None else f"  [class says {'yes' if q['expected'] else 'no'}]"
            print(f"  {q['kind']:<11} {q['answer']:<7} {q['text']}{exp}")
        for c in d.get("regenerated", []):
            print(f"  --- regenerated #{c['index']}\n    " + (c["cedar"] or "").replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
