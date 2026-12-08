"""Check the frozen local repair without starting the full demand experiment."""
import gzip
from pathlib import Path
import sys

import pytest



CASE = Path(__file__).parents[1] / 'benchmarks/hamburg_ring1_primary_branch_repair_20261023_v1'
LOCAL = {'266197525', '6390683113', '1562406613'}
ADDED = {'1108564798#0', '1108564798#1'}


def raw(name):
    return gzip.decompress((CASE / (name + '.gz')).read_bytes())


@pytest.mark.skipif(sys.platform != 'win32', reason='the frozen reproduce.py compares raw hashes of CRLF files')
def test_local_reproduction_rebuilds_identical_inputs_and_passes_five_vehicle_probe(tmp_path):
    import importlib.util
    import sumolib

    if not Path(sumolib.checkBinary('netconvert')).is_file():
        pytest.skip('The native SUMO runtime is unavailable.')
    spec = importlib.util.spec_from_file_location('primary_branch_frozen_replay', CASE/'reproduce.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.reproduce(tmp_path/'replay')
    assert result['candidate_hashes_identical'] and result['sparse_vehicles_arrived'] == 5
    assert not result['full_demand_run']
