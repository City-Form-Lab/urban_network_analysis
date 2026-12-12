"""
Access elasticity for trip generation (flow_decay_method = "gravity_power").

    trips(o) = origin_weight(o) x (G(o) / G_ref) ** elasticity

G(o) is the flow run's own gravity sum for the origin (destination weight x
distance decay within search_radius). Only the origin's total changes: the
Huff split over destinations and the routing do not depend on it. Both flow
engines share this class.

Reference (settings.flow_gravity_reference)
    number   used as given.
    "auto"   mean of G over origins with G > 0, weighted by origin weight
             (equal weights if flow_origin_weights = False).

Flow is linear in the trip volumes, so with "auto" and no ratio limits the
engine runs with G_ref = 1 and multiplies the finished flows by
G_ref ** -elasticity: the reference costs no extra pass. Limits apply to
G / G_ref before the power, so "auto" + limits first collects G (origin
distances only, no routing) and then runs. The collecting pass uses the flow
engine's own distances, not an accessibility engine, so the reference and
the trips are built from exactly the same G.
"""

from __future__ import annotations

import numpy as np


class AccessPower:

    def __init__(self, settings, n_origins: int) -> None:
        self.elasticity = float(settings.flow_access_elasticity)
        lo, hi = settings.flow_access_ratio_min, settings.flow_access_ratio_max
        self.ratio_min = None if lo is None else float(lo)
        self.ratio_max = None if hi is None else float(hi)
        ref = settings.flow_gravity_reference
        self.auto = isinstance(ref, str)
        self.reference = None if self.auto else float(ref)
        self.has_limits = self.ratio_min is not None or self.ratio_max is not None
        # Divisor used while the origin loop runs (see module doc).
        self._divisor = 1.0 if self.auto else self.reference
        self.needs_collect_pass = self.auto and self.has_limits
        self.collect_only = False
        # Gravity per origin, written by index (safe across threads).
        # 0 = no reachable destination, or a zero-weight origin.
        self.gravity = np.zeros(n_origins, dtype=np.float64)

    def factor(self, o_pos: int, gravity: float) -> float:
        """Record the origin's gravity and return its trip multiplier."""
        self.gravity[o_pos] = gravity
        if self.collect_only or gravity <= 0.0:
            return 0.0
        ratio = gravity / self._divisor
        if self.ratio_min is not None and ratio < self.ratio_min:
            ratio = self.ratio_min
        if self.ratio_max is not None and ratio > self.ratio_max:
            ratio = self.ratio_max
        return ratio ** self.elasticity

    def resolve(self, origin_weights, use_o_weights: bool, logger, tag: str) -> None:
        """Set self.reference from the recorded gravity ("auto" only)."""
        if not self.auto or self.reference is not None:
            return
        g = self.gravity
        w = (np.asarray(origin_weights, dtype=np.float64) if use_o_weights
             else np.ones(g.shape[0], dtype=np.float64))
        ok = (g > 0.0) & np.isfinite(g) & np.isfinite(w) & (w > 0.0)
        if not ok.any():
            self.reference = 1.0
            logger.log(
                tag,
                "WARNING: flow_gravity_reference='auto': no origin reaches a "
                "destination within search_radius. This O-D pair generates no "
                "trips; the run continues with reference 1.0 and zero flow.",
                v=1,
            )
            return
        self.reference = float((w[ok] * g[ok]).sum() / w[ok].sum())
        logger.log(
            tag,
            f"flow_gravity_reference='auto' resolved: weighted mean gravity of "
            f"{int(ok.sum()):,} origins with access = {self.reference:.6f}.",
            v=1,
        )

    def use_reference_in_loop(self) -> None:
        """After the collecting pass: divide by the resolved reference."""
        self._divisor = self.reference
        self.collect_only = False

    @property
    def end_scale(self) -> float:
        """Multiplier for finished flows (1.0 unless the loop ran with G_ref = 1)."""
        if self.auto and not self.has_limits and self.reference is not None:
            return self.reference ** (-self.elasticity)
        return 1.0
