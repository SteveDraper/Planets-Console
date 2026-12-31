"""Host-aligned nebula density and visibility V(P) at map cells.

Shared by Stellar Cartography ``sample_at`` tooltips and hybrid map-region coverage.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

# Host-aligned tooltip math (Planets.nu client / Meteor's Library).
NEBULA_VISIBILITY_NUMERATOR = 4000
NEBULA_VISIBILITY_MAX_LY = 250


class NebulaCenter(Protocol):
    """Minimal nebula center fields needed for density sampling."""

    id: int
    x: int
    y: int
    radius: int
    intensity: int


def distance_ly(x: float, y: float, fx: float, fy: float) -> float:
    """Euclidean distance in light-years between two map points."""
    return math.hypot(x - fx, y - fy)


def nebula_density_at(
    centers: Sequence[NebulaCenter],
    xs: NDArray[np.float64],
    ys: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Summed host density at each integer map cell ``(xs[i], ys[i])``."""
    total = np.zeros(xs.shape)
    for center in centers:
        if center.radius <= 0 or center.id < 0:
            continue
        distance = np.hypot(xs - center.x, ys - center.y)
        density = np.ceil(center.intensity * (1.0 - distance / center.radius))
        total += np.where(distance <= center.radius, density, 0.0)
    return total


def nebula_visibility_ly(density: NDArray[np.float64]) -> NDArray[np.float64]:
    """Visibility range V(P) in whole ly at each density; infinite outside fog."""
    visibility = np.full(density.shape, np.inf)
    in_fog = density > 0
    # np.rint rounds half to even, as Python's round does.
    visibility[in_fog] = np.minimum(
        NEBULA_VISIBILITY_MAX_LY,
        np.rint(NEBULA_VISIBILITY_NUMERATOR / (density[in_fog] + 1)),
    )
    return visibility
