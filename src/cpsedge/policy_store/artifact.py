"""Building C6 PolicyArtifacts and mandatory rules (spec 05 §M12, configs/mandatory.yaml)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Union

from cpsedge.compiler import PolicyIR, compile_cedar, typecheck
from cpsedge.contracts import PolicyArtifact
from cpsedge.contracts.config import read_yaml
from cpsedge.policy_store.types import PolicyStoreError, StoredVersion
from cpsedge.timecore import format_utc


def version_label(policy_id: str, sha: str) -> str:
    """"an/v1" + "sha256:9c1e..." -> "an/v1#9c1e" (the label used in C5 policy_versions)."""
    return f"{policy_id}#{sha.split(':', 1)[1][:4]}"


def make_artifact(owner: str, n: int, effective_from: datetime, cedar: str, schema=None, *,
                  ir: Optional[PolicyIR] = None, nl: str = "", authoring: Optional[dict] = None) -> PolicyArtifact:
    """C6 from Cedar text. `ir` skips compilation (only when it IS the compilation of `cedar`)."""
    if ir is None:
        ir = compile_cedar(cedar, schema)
    elif schema is not None:
        typecheck(ir, schema)
    return PolicyArtifact.model_validate({
        "policy_id": f"{owner}/v{n}", "owner": owner, "effective_from": format_utc(effective_from),
        "nl": nl, "cedar": cedar, "ir": ir.to_json(), "hash": ir.sha256(),
        "change": {"kind": "initial", "witness": None, "retroactive_from": None},
        "authoring": authoring,
    })


def mandatory_rule(rule_id: str, cedar: str, schema=None, *, ir: Optional[PolicyIR] = None) -> StoredVersion:
    """One enterprise mandatory rule M_j. Must contain forbid rules only."""
    if ir is None:
        ir = compile_cedar(cedar, schema)
    elif schema is not None:
        typecheck(ir, schema)
    if not ir.rules or any(r.effect != "forbid" for r in ir.rules):
        raise PolicyStoreError("NOT_MANDATORY", f"mandatory rule {rule_id!r} must consist of forbid rules only")
    sha = ir.sha256()
    return StoredVersion(owner="*", n=0, label=version_label(f"M/{rule_id}", sha), ir=ir, cedar=cedar, hash=sha)


def load_mandatory(path: Union[str, Path] = "configs/mandatory.yaml", schema=None) -> list[StoredVersion]:
    """configs/mandatory.yaml:

        mandatory:
          - id: hr_never
            cedar: 'forbid (principal in Role::"hr", action == Action::"read", resource);'
    A missing file or an empty list means M = F.
    """
    p = Path(path)
    if not p.exists():
        return []
    d: Any = read_yaml(p) or {}
    out, seen = [], set()
    for item in d.get("mandatory") or []:
        rid = item["id"]
        if rid in seen:
            raise PolicyStoreError("NOT_MANDATORY", f"duplicate mandatory rule id {rid!r}")
        seen.add(rid)
        out.append(mandatory_rule(rid, item["cedar"], schema))
    return out


__all__ = ["version_label", "make_artifact", "mandatory_rule", "load_mandatory"]
