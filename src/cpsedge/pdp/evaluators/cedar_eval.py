"""Cedar baseline evaluators (spec 07 §7.1 "Chi tiết các bộ đánh giá baseline").

Behaviour pinned by the B0 spike (notes/cedarpy-spike.json, cedarpy 4.12.2):
- `cedar_default`: a non-singleton (or `none`) attribute is DROPPED from the
  context; Cedar skips the rule that errors and uses the decision. Called WITHOUT
  a schema: with one, cedarpy answers NoDecision instead of skipping the rule.
  Allow -> release; Deny or anything else -> redact. Never withhold.
- `cedar_strict`: as default, but any diagnostics error -> redact.
- `cedar_partial`: non-singleton attributes become `unknown("<attr>")` and
  `is_authorized_partial` runs; NoDecision (a residual) -> withhold.

Policy text: the access-version policy plus every mandatory policy. A Cedar
policy set is a union of rules, so it cannot express (phi_v(ta) AND phi_vd(r));
the Cedar arms therefore use the version in force at access time, like a plain
Cedar integration would. Grants are ignored by these arms.
"""
from __future__ import annotations

import json
from typing import Any, Literal, Mapping

from cpsedge.compiler.ir import Node
from cpsedge.pdp.evaluators.base import KeyDecision

Mode = Literal["default", "strict", "partial"]


def _decision_name(res: Any) -> str:
    d = getattr(res, "decision", None)
    return str(getattr(d, "value", d))


class CedarEvaluator:
    def __init__(self, schema, mode: Mode):
        self.schema = schema
        self.mode = mode
        self.name = f"cedar_{mode}"
        self._cache: dict[str, KeyDecision] = {}

    def _policy_text(self, pctx) -> str:
        parts = [pctx.access.cedar, *(m.cedar for m in pctx.mandatory)]
        if any(p is None for p in parts):
            raise ValueError("Cedar arms need the Cedar text of every policy version")
        return "\n".join(parts)

    def _context(self, sigma: Mapping[str, list]) -> dict:
        ctx: dict[str, Any] = {}
        for attr, spec in self.schema.attributes.items():
            if attr == "role" or attr not in sigma:
                continue
            vals = sigma[attr]
            if len(vals) == 1:
                ctx[attr] = vals[0]
            elif self.mode == "partial":
                ctx[attr] = {"__extn": {"fn": "unknown", "arg": attr}}
            # default / strict: drop the attribute (provenance none, or a non-singleton set)
        return ctx

    def decide(self, node: Node, sigma: Mapping[str, list], *, pctx, req, grant=None, **_: Any) -> KeyDecision:
        import cedarpy

        text = self._policy_text(pctx)
        if grant:
            # A deployment on Cedar writes an owner's grant as a permit for that consumer and records:
            # it replaces the owner's own policy (as g does in phi_eff) but mandatory forbids still apply.
            text = "\n".join(["permit (principal, action, resource);", *(m.cedar for m in pctx.mandatory)])
        roles = list(req.consumer.roles)
        context = self._context(sigma)
        ck = json.dumps([text, roles, context, req.owner, req.stream], sort_keys=True, default=str)
        if ck in self._cache:
            return self._cache[ck]

        role_domain = self.schema.attributes["role"].domain if "role" in self.schema.attributes else roles
        entities = [{"uid": {"__entity": {"type": "Role", "id": r}}, "attrs": {}, "parents": []}
                    for r in sorted(set(role_domain) | set(roles))]
        entities.append({"uid": {"__entity": {"type": "User", "id": req.consumer.id}}, "attrs": {},
                         "parents": [{"__entity": {"type": "Role", "id": r}} for r in roles]})
        resource_id = f"{req.owner}/{req.stream}"
        entities.append({"uid": {"__entity": {"type": "Stream", "id": resource_id}}, "attrs": {}, "parents": []})
        request = {"principal": f'User::"{req.consumer.id}"', "action": f'Action::"{req.action}"',
                   "resource": f'Stream::"{resource_id}"', "context": context}

        if self.mode == "partial":
            res = cedarpy.is_authorized_partial(request, text, entities)
            name = _decision_name(res)
            out = {"Allow": "release", "Deny": "redact"}.get(name, "withhold")
            if out == "withhold":
                from cpsedge.pdp.evaluators.exact import unknown_attrs

                kd = KeyDecision(out, "cedar", unknown=unknown_attrs(node, sigma))
            else:
                kd = KeyDecision(out, "cedar", reason=None if out != "redact" else "cedar_deny")
        else:
            res = cedarpy.is_authorized(request, text, entities)
            errors = list(getattr(getattr(res, "diagnostics", None), "errors", []) or [])
            allowed = _decision_name(res) == "Allow"
            if self.mode == "strict" and errors:
                kd = KeyDecision("redact", "cedar", reason="cedar_error")
            else:
                kd = KeyDecision("release" if allowed else "redact", "cedar",
                                 reason=None if allowed else "cedar_deny")
        self._cache[ck] = kd
        return kd
