"""
Tests for ``pmagpy.anisotropy``: PmagPy Anisotropy's inventory of a specimens
table's tensors by frame and of a measurements table's protocols.

The science it names is ``pmag``'s (``aniso_tensor_table``,
``aniso_group_statistics`` ...), tested in ``test_aniso_tables.py``.
"""
import os

import pandas as pd

from pmagpy import anisotropy as aniso
from pmagpy import pmag

HERE = os.path.dirname(os.path.abspath(__file__))
MCMURDO = os.path.join(HERE, "..", "..", "data_files", "3_0", "McMurdo")


def test_the_app_names_are_pmag_s_functions():
    assert aniso.tensor_table is pmag.aniso_tensor_table
    assert aniso.group_statistics is pmag.aniso_group_statistics
    assert aniso.reduce_measurements is pmag.aniso_reduce_measurements


def test_the_index_and_frame_counts():
    specimens = pd.read_csv(os.path.join(MCMURDO, "specimens.txt"), sep="\t", header=1)
    index = aniso.specimen_index(specimens)
    assert len(index) == 19 and set(index["frames"]) == {"s"}
    assert aniso.frames_present(specimens) == {"s": 19, "g": 0, "t": 0}
    both = pd.DataFrame({"specimen": ["a", "a"], "sample": ["sa", "sa"], "aniso_type": ["AMS", "AMS"],
                         "aniso_s": ["0.34:0.33:0.33:0:0:0", "0.35:0.33:0.32:0:0:0"],
                         "aniso_tilt_correction": [-1, 0]})
    assert aniso.frames_present(both) == {"s": 1, "g": 1, "t": 0}
    assert aniso.specimen_index(both).iloc[0]["frames"] == "sg"


def test_protocol_counts():
    measurements = pd.read_csv(os.path.join(MCMURDO, "measurements.txt"), sep="\t", header=1, low_memory=False)
    assert aniso.protocol_counts(measurements) == {"AARM": 18}
    bulk = pd.DataFrame({"specimen": ["a", "a"], "method_codes": ["LP-X:AE-H:LP-AN-MS", "LP-X"],
                         "susc_chi_volume": ["1e-3", "1.1e-3"]})
    assert aniso.protocol_counts(bulk) == {}           # one bulk value is not a Kappabridge experiment
    assert aniso.protocol_counts(pd.DataFrame({"specimen": []})) == {} and aniso.protocol_counts(None) == {}
