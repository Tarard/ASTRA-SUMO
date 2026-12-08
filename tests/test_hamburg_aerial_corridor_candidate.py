from __future__ import annotations

import xml.etree.ElementTree as ET




def test_contour_scope_discovers_unlisted_road_junctions_without_counting_two_way_roads_twice():
    from astra_sumo.core.hamburg.hamburg_junctions.movements import _contour_target_ids

    root = ET.fromstring('<net><junction id="MAP"/><junction id="unlisted" type="priority"/><junction id="through" type="traffic_light"/></net>')
    for center, peers in [('unlisted', ['west', 'east', 'north']), ('through', ['west', 'east'])]:
        for peer in peers:
            for start, end in [(center, peer), (peer, center)]:
                edge = ET.SubElement(root, 'edge', id=start + '-' + end, attrib={'from': start, 'to': end})
                ET.SubElement(edge, 'lane', allow='passenger')
    groups = [{'join_id': 'MAP'}]
    assert _contour_target_ids(root, groups, include_context=False) == ['MAP']
    assert _contour_target_ids(root, groups, include_context=True) == ['MAP', 'unlisted']


def _area(points: list[tuple[float, float]]) -> float:
    return abs(
        sum(
            left[0] * right[1] - right[0] * left[1]
            for left, right in zip(points, [*points[1:], points[0]])
        )
    ) / 2
