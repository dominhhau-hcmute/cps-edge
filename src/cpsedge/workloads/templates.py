"""Gold policy templates and their assignment to owners (spec 03 §M5 "Gán chính sách").

Each owner gets one gold policy, drawn in rotation (seeded) from the TEST templates whose
attributes the dataset supports. Written to data/workloads/assignment.csv
(owner, template_id, gold_policy_id).
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional, Sequence

from cpsedge.compiler import PolicyIR, compile_cedar
from cpsedge.contracts.config import read_yaml
from cpsedge.enterprise_sim.rng import uniform

# Attributes each dataset can feed (attested from M4 + the device clock, estimated from labels).
SUPPORTED = {
    "extrasensory": {"role", "dayType", "minute", "onCall", "accessMinute", "atHome", "inCar", "inMeeting"},
    "studentlife": {"role", "dayType", "minute", "onCall", "accessMinute", "in_class", "on_campus"},
}


@dataclass(frozen=True)
class Template:
    id: str
    family: str
    split: str
    cedar: str
    attributes_needed: tuple[str, ...]
    card: str = ""
    provisional: bool = False
    path: Optional[Path] = None

    def compile(self, schema) -> PolicyIR:
        return compile_cedar(self.cedar, schema)


def load_templates(root: str | Path) -> list[Template]:
    """Every *.yaml under `root` (recursively), sorted by id."""
    out = []
    for p in sorted(Path(root).rglob("*.yaml")):
        d = read_yaml(p) or {}
        if "id" not in d:
            continue
        cedar = d.get("cedar")
        if cedar is None:
            cedar = (Path(root) / d["gold"]).read_text(encoding="utf-8")
        out.append(Template(d["id"], d.get("family", ""), d.get("split", "test"), cedar,
                            tuple(d.get("attributes_needed", ())), d.get("card", ""), bool(d.get("provisional")), p))
    ids = [t.id for t in out]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate template ids under {root}")
    return sorted(out, key=lambda t: t.id)


def eligible(templates: Iterable[Template], dataset: str, protected: str, split: str = "test") -> list[Template]:
    sup = SUPPORTED[dataset]
    return [t for t in templates if t.split == split and set(t.attributes_needed) <= sup
            and protected in t.attributes_needed]


def permitted_roles(ir: PolicyIR, domain: Sequence[str]) -> list[str]:
    """Roles that some permit rule can admit (a rule without a role test admits every role)."""
    out: set[str] = set()
    for r in ir.rules:
        if r.effect != "permit":
            continue
        roles = _roles(r.target)
        out |= set(domain) if roles is None else roles
    return [x for x in domain if x in out]


def _roles(node) -> Optional[set[str]]:
    op = node.get("op")
    if op == "in_role":
        return {node["role"]}
    if op == "const":
        return None if node.get("val") else set()
    if op == "or":
        parts = [_roles(a) for a in node["args"]]
        return None if any(p is None for p in parts) else set().union(*parts)
    if op == "and":
        parts = [p for p in (_roles(a) for a in node["args"]) if p is not None]
        return set.intersection(*parts) if parts else None
    return None


@dataclass(frozen=True)
class Assignment:
    owner: str
    template_id: str
    gold_policy_id: str


def assign(owners: Sequence[str], templates: Sequence[Template], seed: int) -> list[Assignment]:
    """Rotation over the templates in an order shuffled by the seed; owners in sorted order."""
    if not templates:
        raise ValueError("no eligible gold template")
    order = sorted(templates, key=lambda t: uniform(seed, "template_order", t.id))
    start = int(uniform(seed, "template_start") * len(order))
    return [Assignment(o, order[(start + i) % len(order)].id, f"{o}/v1")
            for i, o in enumerate(sorted(owners))]


def write_assignment(rows: Sequence[Assignment], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["owner", "template_id", "gold_policy_id"])
        for r in rows:
            w.writerow([r.owner, r.template_id, r.gold_policy_id])
    return p


def read_assignment(path: str | Path) -> list[Assignment]:
    with Path(path).open(encoding="utf-8") as f:
        return [Assignment(r["owner"], r["template_id"], r["gold_policy_id"]) for r in csv.DictReader(f)]


def publish_gold(policies, rows: Sequence[Assignment], templates: Sequence[Template], schema,
                 effective_from: datetime) -> dict[str, str]:
    """Write each owner's gold policy as version 1 in the PolicyStore. Owners that already have
    a version are left alone. Returns {owner: version label}."""
    from cpsedge.policy_store import make_artifact

    by_id = {t.id: t for t in templates}
    out = {}
    for r in rows:
        last = policies.latest(r.owner)
        if last is not None:
            out[r.owner] = last.label
            continue
        t = by_id[r.template_id]
        a = make_artifact(r.owner, 1, effective_from, t.cedar, schema, nl=t.card)   # gold: authoring None
        out[r.owner] = policies.add_version(r.owner, a).version
    return out


__all__ = ["SUPPORTED", "Template", "load_templates", "eligible", "permitted_roles", "Assignment", "assign",
           "write_assignment", "read_assignment", "publish_gold"]
