

from astra_sumo.core.road.road_hierarchy import _path, _paths


def test_transition_costs_are_explicit_and_do_not_change_old_callers():
    graph = {'a': {'short', 'main'}, 'short': {'end'}, 'main': {'end'}, 'end': set()}
    lengths = {'a': 1, 'short': 5, 'main': 10, 'end': 1}
    _, old = _paths(graph, lengths, 'a', set(graph))
    _, complete = _paths(graph, lengths, 'a', set(graph), transition_costs={('a', 'short'): 20})
    assert _path(old, 'a', 'end') == ['a', 'short', 'end']
    assert _path(complete, 'a', 'end') == ['a', 'main', 'end']
