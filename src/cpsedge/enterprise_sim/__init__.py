"""M4 enterprise_sim — HR calendar, roster, outages, consumers (spec 03 §M4)."""
from cpsedge.enterprise_sim.outages import DEFAULT_PROVIDERS, OutageInterval, OutageModel
from cpsedge.enterprise_sim.schedule import RosterCfg, country_of, day_type, roster_intervals
from cpsedge.enterprise_sim.sim import (
    CONSUMER_ROLES,
    EnterpriseSim,
    consumers_of,
    load_owners,
    outage_model,
    simulate,
)

__all__ = [
    "EnterpriseSim", "OutageModel", "OutageInterval", "RosterCfg", "DEFAULT_PROVIDERS", "CONSUMER_ROLES",
    "consumers_of", "outage_model", "load_owners", "simulate", "country_of", "day_type", "roster_intervals",
]
