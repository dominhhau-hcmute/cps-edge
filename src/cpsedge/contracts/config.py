"""Loaders for schema/attributes.yaml, schema/sources.yaml, configs/common.yaml (spec 02 §2.1)."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

from cpsedge.contracts._types import Provenance
from cpsedge.timecore import TimecoreError, to_local


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# schema/attributes.yaml
# --------------------------------------------------------------------------
class AttributeSpec(_Cfg):
    scope: Literal["record", "access"]
    type: Literal["enum", "int", "bool"]
    domain: Optional[list[Union[str, int]]] = None
    estimated: bool = False

    @model_validator(mode="after")
    def _domain_fits_type(self) -> "AttributeSpec":
        if self.type == "enum":
            if not self.domain or not all(isinstance(v, str) for v in self.domain):
                raise ValueError("enum attribute needs a non-empty list of string values")
            if len(set(self.domain)) != len(self.domain):
                raise ValueError("enum domain has duplicates")
        elif self.type == "int":
            d = self.domain
            if not d or len(d) != 2 or not all(isinstance(v, int) and not isinstance(v, bool) for v in d) or d[0] > d[1]:
                raise ValueError("int attribute needs domain [lo, hi] with lo <= hi")
        elif self.type == "bool" and self.domain is not None:
            raise ValueError("bool attribute takes no domain")
        return self

    def contains(self, v: Any) -> bool:
        if self.type == "bool":
            return isinstance(v, bool)
        if self.type == "int":
            lo, hi = self.domain  # type: ignore[misc]
            return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi
        return isinstance(v, str) and v in self.domain  # type: ignore[operator]

    def finite_values(self) -> list:
        """All values for bool/enum (the 'full domain' of missing evidence). Not for int."""
        if self.type == "bool":
            return [True, False]
        if self.type == "enum":
            return list(self.domain)  # type: ignore[arg-type]
        raise ValueError("int attributes have no finite listing; use the domain bounds")


class ProtectedValue(_Cfg):
    attr: str
    value: Union[bool, int, str]


class AttributeSchema(_Cfg):
    attributes: dict[str, AttributeSpec]
    protected_values: list[ProtectedValue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _protected_known(self) -> "AttributeSchema":
        for pv in self.protected_values:
            spec = self.attributes.get(pv.attr)
            if spec is None:
                raise ValueError(f"protected attribute {pv.attr!r} is not declared")
            if not spec.contains(pv.value):
                raise ValueError(f"protected value {pv.value!r} is outside the domain of {pv.attr!r}")
            if not spec.estimated:
                raise ValueError(f"protected attribute {pv.attr!r} must be estimated (Theorem 4 setting)")
        return self

    def spec(self, attr: str) -> AttributeSpec:
        try:
            return self.attributes[attr]
        except KeyError:
            raise KeyError(f"unknown attribute {attr!r}") from None

    def check_set(self, attr: str, values: list) -> None:
        """Raise ValueError if any value lies outside the attribute's domain."""
        spec = self.spec(attr)
        bad = [v for v in values if not spec.contains(v)]
        if bad:
            raise ValueError(f"values {bad!r} are outside the domain of {attr!r}")

    def full_domain(self, attr: str) -> list:
        return self.spec(attr).finite_values()

    def estimated_attributes(self) -> list[str]:
        return [a for a, s in self.attributes.items() if s.estimated]


# --------------------------------------------------------------------------
# schema/sources.yaml
# --------------------------------------------------------------------------
class SourceSpec(_Cfg):
    name: str
    kind: Literal["machine", "owner"]
    cost: float = Field(ge=0)
    ttl_s: Optional[int] = Field(default=None, ge=0)
    retries: int = Field(default=0, ge=0)


class AttrSources(_Cfg):
    accept: list[Provenance] = Field(min_length=1)
    sources: list[SourceSpec] = Field(min_length=1)

    def accepts(self, provenance: str) -> bool:
        return provenance in self.accept

    def machine_sources(self) -> list[SourceSpec]:
        return sorted((s for s in self.sources if s.kind == "machine"), key=lambda s: s.cost)


class SourcesConfig(RootModel[dict[str, AttrSources]]):
    def for_attr(self, attr: str) -> AttrSources:
        try:
            return self.root[attr]
        except KeyError:
            raise KeyError(f"no sources declared for {attr!r}") from None

    def check_against(self, schema: AttributeSchema) -> None:
        """Every declared attribute has sources, and vice versa."""
        missing = set(schema.attributes) - set(self.root)
        extra = set(self.root) - set(schema.attributes)
        if missing or extra:
            raise ValueError(f"sources.yaml mismatch: missing={sorted(missing)} unknown={sorted(extra)}")
        for attr in schema.estimated_attributes():
            if "estimated" not in self.root[attr].accept:
                raise ValueError(f"estimated attribute {attr!r} must accept provenance 'estimated'")


# --------------------------------------------------------------------------
# configs/common.yaml
# --------------------------------------------------------------------------
class OwnersCfg(_Cfg):
    datasets: list[str] = Field(min_length=1)
    n_min_protected_calibration: int = Field(ge=1)


class DstOwnersCfg(_Cfg):
    count: int = Field(ge=0)
    time_zone: str


class LabelPolicyCfg(_Cfg):
    """How dataset labels become truth (decided before any M6 result; configs/PREREG.md D1)."""

    strict_location_negative: bool = True


class CommonConfig(_Cfg):
    version: str
    seed: int
    year: int
    owners: OwnersCfg
    time_zone_default: str
    dst_test_owners: DstOwnersCfg
    enterprise: dict[str, Any]
    outages: dict[str, Any]
    conformal: dict[str, Any]
    protected_attribute: str
    llm: dict[str, Any]
    label_policy: LabelPolicyCfg = Field(default_factory=LabelPolicyCfg)

    @model_validator(mode="after")
    def _zones_exist(self) -> "CommonConfig":
        for z in (self.time_zone_default, self.dst_test_owners.time_zone):
            try:
                to_local("2026-01-01T00:00:00Z", z)
            except TimecoreError as e:
                raise ValueError(str(e)) from e
        return self


# --------------------------------------------------------------------------
# Loading and hashing
# --------------------------------------------------------------------------
class _Yaml12Loader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans: only true/false are bools.

    PyYAML follows YAML 1.1, where `off`, `on`, `yes`, `no` become booleans. That
    would silently turn the dayType value `off` into False.
    """


_Yaml12Loader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:bool"]
    for ch, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Yaml12Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def read_yaml(path: Union[str, Path]) -> Any:
    """Load a YAML config with YAML 1.2 booleans (use this everywhere, not yaml.safe_load)."""
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=_Yaml12Loader)  # noqa: S506 - SafeLoader subclass


_read_yaml = read_yaml


def load_attributes(path: Union[str, Path] = "schema/attributes.yaml") -> AttributeSchema:
    return AttributeSchema.model_validate(_read_yaml(path))


def load_sources(path: Union[str, Path] = "schema/sources.yaml") -> SourcesConfig:
    return SourcesConfig.model_validate(_read_yaml(path))


def load_common(path: Union[str, Path] = "configs/common.yaml") -> CommonConfig:
    return CommonConfig.model_validate(_read_yaml(path))


def config_sha256(path: Union[str, Path]) -> str:
    """sha256 of a config file with line endings normalised to LF (same on Windows and Linux)."""
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return "sha256:" + hashlib.sha256(data).hexdigest()
