"""
The options that the IODP and JR6 import windows of Pmag GUI pass to the converters.
The windows are not opened: their OK button is called with the values of the fields.
"""
import inspect
import types

import pytest

pytest.importorskip('wx')
from dialogs import pmag_gui_dialogs
from pmagpy import convert_2_magic as convert


def field(value):
    return types.SimpleNamespace(return_value=lambda: value)


def press_ok(monkeypatch, tmp_path, window, converter, fields):
    """the options of the converter called by the OK button of a window with the given fields"""
    called = []
    signature = inspect.signature(getattr(convert, converter))

    def record(*args, **kwargs):
        called.append(signature.bind(*args, **kwargs).arguments)
        return True, 'measurements.txt'

    monkeypatch.setattr(convert, converter, record)
    monkeypatch.setattr(pmag_gui_dialogs.wx, 'BusyInfo', lambda *args: None)
    monkeypatch.setattr(pmag_gui_dialogs.wx, 'SafeYield', lambda *args: None)
    monkeypatch.setattr(pmag_gui_dialogs.pw, 'close_window', lambda *args: None)
    monkeypatch.chdir(tmp_path)
    window.on_okButton(types.SimpleNamespace(WD=str(tmp_path), **{key: field(value) for key, value in fields.items()}),
                       None)
    return called[0]


@pytest.mark.parametrize('file_format, converter, option, default', [
    ('JR6', 'iodp_jr6_lore', 'dc_field', 50e-6),
    ('SRM section', 'iodp_srm_lore', 'comp_depth_key', 'Depth CSF-B (m)')])
def test_defaults_of_empty_fields(monkeypatch, tmp_path, file_format, converter, option, default):
    """the defaults that the labels of the window give are used when the field is left empty"""
    options = press_ok(monkeypatch, tmp_path, pmag_gui_dialogs.convert_IODP_files_to_MagIC, converter, {
        'bSizer0': str(tmp_path / 'data.csv'), 'bSizer0a': file_format, 'bSizer1': '', 'bSizer2': True,
        'bSizer3': '', 'bSizer4': '', 'bSizer5': ''})
    assert options[option] == default


def test_joides_resolution_jr6(monkeypatch, tmp_path):
    """iodp_jr6 takes no specnum, samp_con, user or location"""
    options = press_ok(monkeypatch, tmp_path, pmag_gui_dialogs.convert_JR6_files_to_MagIC, 'iodp_jr6', {
        'bSizer0': str(tmp_path / 'data.jr6'), 'bSizer0a': False, 'bSizer0b': True, 'bSizer1': 'LP-NO', 'bSizer1a': '',
        'bSizer1b': 'me', 'bSizer1c': '318', 'bSizer1d': 'U1359A', 'bSizer2': '0', 'bSizer3': '1', 'bSizer4': 'place',
        'bSizer5': True, 'bSizer6': ''})
    assert (options['expedition'], options['site']) == ('318', 'U1359A')
