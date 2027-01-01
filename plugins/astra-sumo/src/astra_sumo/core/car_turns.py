"""Which turns a passenger car may make on a sumolib network.

A turn can be closed to cars although both of its lanes are open to them: a turn restriction with an exception
(``except=bus``) becomes a connection with its own list of vehicle classes. SUMO and its router read that list. Code
that looks at the lanes alone sends cars over a turn for buses only, so every walk over the network asks here.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

CAR = "passenger"


def car_may_turn(connection: Any) -> bool:
    """Whether a car may use this connection: the lane it leaves, the lane it enters and the turn itself allow it."""
    return connection.getFromLane().allows(CAR) and connection.getToLane().allows(CAR) and connection.allows(CAR)


def car_connections(edge: Any) -> Iterator[Any]:
    """The connections out of an edge that a car may use."""
    return (connection for connections in edge.getOutgoing().values() for connection in connections if car_may_turn(connection))


def car_may_follow(edge: Any, following: Any) -> bool:
    """Whether a car may drive from one edge straight into the other."""
    return any(car_may_turn(connection) for connection in edge.getOutgoing().get(following, ()))
