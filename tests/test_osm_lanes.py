"""One-way main roads without a lane count take the count of the roads they continue."""
from __future__ import annotations

from astra_sumo.core.osm_lanes import infer_lane_counts

# A straight west-east street of five ways along latitude 53.55, and a side street going north at node c.
POSITIONS = {"a": (9.990, 53.55), "b": (9.991, 53.55), "c": (9.992, 53.55), "d": (9.993, 53.55), "e": (9.994, 53.55),
             "f": (9.995, 53.55), "n": (9.992, 53.551), "s": (9.992, 53.549)}
ONE_WAY = {"highway": "primary", "oneway": "yes"}


def test_an_untagged_way_takes_the_count_of_the_ways_it_continues() -> None:
    ways = {
        "1": ({**ONE_WAY, "lanes": "3"}, ["a", "b"]),
        "2": (ONE_WAY, ["b", "c"]),              # between three and two lanes: two
        "3": ({**ONE_WAY, "lanes": "2"}, ["c", "d"]),
        "4": (ONE_WAY, ["d", "e"]),              # a chain of two untagged ways behind two lanes: two and two
        "5": (ONE_WAY, ["e", "f"]),
        "side": ({**ONE_WAY, "lanes": "4"}, ["s", "c"]),   # arrives at a right angle: not the road way 3 continues
        "north": (ONE_WAY, ["c", "n"]),                    # continues the side street straight on: four
    }
    assert infer_lane_counts(ways, POSITIONS) == {"2": 2, "4": 2, "5": 2, "north": 4}


def test_two_way_roads_minor_roads_and_ways_without_a_tagged_neighbour_are_left_alone() -> None:
    ways = {
        "1": ({**ONE_WAY, "lanes": "2"}, ["a", "b"]),
        "two-way": ({"highway": "primary"}, ["b", "c"]),
        "minor": ({"highway": "residential", "oneway": "yes"}, ["b", "c"]),
        "against": (ONE_WAY, ["c", "b"]),        # ends where way 1 ends: it does not continue it
        "alone": (ONE_WAY, ["d", "e"]),
    }
    assert infer_lane_counts(ways, POSITIONS) == {}
