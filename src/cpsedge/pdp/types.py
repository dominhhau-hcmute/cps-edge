"""Inputs and outputs of the PDP (spec 06 §M13)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Literal, Mapping, Optional

from cpsedge.compiler import PolicyIR
from cpsedge.compiler.schema_check import KSpec
from cpsedge.contracts import ReleaseResult


@dataclass
class RecordEvidence:
    """One stored record and its evidence, as M7 + M8 hand it to the PDP.

    sigma:   record-scope attribute -> possible values (effective sets after refinement).
             `minute` may be omitted: the PDP computes it from t_utc (M1).
    p_hat:   stored class scores of estimated attributes, e.g. {"atHome": {"true": .4, "false": .6}}.
             Used only by arg-max arms and by the veto; never the true label.
    """

    record_id: str
    t_utc: datetime
    sigma: dict[str, list]
    p_hat: dict[str, dict[str, float]] = field(default_factory=dict)
    conflicted: bool = False
    policy_version: Optional[str] = None   # v_d(r); None means the version in force at t_access
    grant_id: Optional[str] = None
    provenance: dict[str, str] = field(default_factory=dict)   # attr -> provenance of the effective set (M7/M8)


@dataclass(frozen=True)
class PolicyVersion:
    version: str            # e.g. "an/v1#9c1e"
    ir: PolicyIR
    cedar: Optional[str] = None   # source text, needed by the Cedar arms


@dataclass
class PolicyContext:
    """What M12 `effective()` returns for one request (B0: filled by hand)."""

    access: PolicyVersion
    record_versions: dict[str, PolicyVersion] = field(default_factory=dict)
    mandatory: list[PolicyVersion] = field(default_factory=list)   # forbid-only policies M_j

    def record(self, version: Optional[str]) -> PolicyVersion:
        if version is None or version == self.access.version:
            return self.access
        try:
            return self.record_versions[version]
        except KeyError:
            raise KeyError(f"no policy version {version!r} in the context") from None


@dataclass(frozen=True)
class ArmConfig:
    """Spec 07 §7.1. Arms differ only in evidence source, evaluator and mode."""

    name: str
    evidence: Literal["frozen", "argmax", "refresh"] = "frozen"   # refresh: sets from RefreshEvidence (M8)
    evaluator: Literal["exact", "kleene", "bdd", "cedar_default", "cedar_strict", "cedar_partial", "llm"] = "exact"
    mode: Literal["record_time", "request_time"] = "record_time"
    veto: bool = False
    llm_model: Optional[str] = None         # arm LLM: Ollama model id
    llm_seed: int = 0
    # E03 (exploratory): record-scope attributes read AT t_access in record_time mode; () for every original arm.
    bind_access: tuple[str, ...] = ()


ARMS: dict[str, ArmConfig] = {
    a.name: a for a in [
        ArmConfig("FROZEN"),
        ArmConfig("KLEENE", evaluator="kleene"),
        ArmConfig("BDD", evaluator="bdd"),
        ArmConfig("PARTIAL", evaluator="cedar_partial"),
        ArmConfig("ARGMAX", evidence="argmax", evaluator="cedar_default"),
        ArmConfig("STRICT", evidence="argmax", evaluator="cedar_strict"),
        ArmConfig("ARGMAX-X", evidence="argmax", evaluator="exact"),
        ArmConfig("REQ", evidence="argmax", evaluator="kleene", mode="request_time"),
        ArmConfig("REQ-X", evidence="argmax", evaluator="exact", mode="request_time"),
        ArmConfig("FRESH-VETO", veto=True),
        ArmConfig("THR-TUNED"),          # frozen sets from a tuned threshold on π̂ (no conformal guarantee)
        ArmConfig("GEOFENCE"),           # frozen sets from the geofence (M6.9), exact evaluator
        ArmConfig("GEOFENCE-CP"),        # frozen Mondrian sets on the distance score (M6.9)
        ArmConfig("REFRESH-ROLL", evidence="refresh"),
        ArmConfig("REFRESH-RAND", evidence="refresh"),
        ArmConfig("REFRESH-PIN", evidence="refresh"),           # E05 (exploratory)
    ]
}

# E03 (exploratory): 2 x 2 x 2 binding factorial, exact evaluator, record_time mode.
# BIND-<ARG|FRZ>-<atHome><others>: R = read at record time, A = read at access time.
_E03_OTHERS = ("dayType", "onCall", "minute")
for _ev, _evname in (("argmax", "ARG"), ("frozen", "FRZ")):
    for _h in "RA":
        for _o in "RA":
            _acc = (("atHome",) if _h == "A" else ()) + (_E03_OTHERS if _o == "A" else ())
            _a = ArmConfig(f"BIND-{_evname}-{_h}{_o}", evidence=_ev, evaluator="exact", bind_access=_acc)
            ARMS[_a.name] = _a
del _ev, _evname, _h, _o, _acc, _a


def arm_config(name: str) -> ArmConfig:
    """ARMS[name], plus the LLM family: "LLM|<model>|<seed>" (e.g. "LLM|qwen2.5:32b|0"); plain "LLM" uses
    $CPSEDGE_LLM_MODEL (default qwen2.5:32b) and seed 0."""
    if name in ARMS:
        return ARMS[name]
    if name == "LLM" or name.startswith("LLM|"):
        import os

        parts = name.split("|")
        model = parts[1] if len(parts) > 1 and parts[1] else os.environ.get("CPSEDGE_LLM_MODEL", "qwen2.5:32b")
        seed = int(parts[2]) if len(parts) > 2 and parts[2] else 0
        return ArmConfig(name, evaluator="llm", llm_model=model, llm_seed=seed)
    raise KeyError(f"unknown arm {name!r}")


@dataclass
class DecideContext:
    """Everything else `decide` needs. B0 fills it by hand; later M8/M12 do."""

    schema: object                          # contracts.AttributeSchema
    zone: str                               # owner's IANA zone
    k: KSpec = field(default_factory=KSpec)
    timeout_ms: int = 2000
    period_s: int = 60
    evidence_snapshot: str = "snap-local"
    valid_for_s: int = 300                  # until M15 snapshots give the real valid_until
    access_sigma: Optional[dict[str, list]] = None   # default: {"role": [the consumer's role]}
    at_access: Optional[dict[str, list]] = None      # record-scope evidence at t_access (REQ arms)
    at_access_p_hat: Optional[dict[str, dict[str, float]]] = None
    veto_sets: Optional[Callable[[RecordEvidence], Optional[Mapping[str, list]]]] = None
    measure_latency: bool = False


@dataclass(frozen=True)
class RecordOutcome:
    record_id: str
    t_utc: datetime
    outcome: str        # release | redact | withhold
    via: str
    key: int            # index of the distinct key


@dataclass
class PdpOutput:
    result: ReleaseResult
    records: list[RecordOutcome]

    def ids(self, outcome: str) -> list[str]:
        return [r.record_id for r in self.records if r.outcome == outcome]
