"""Tests for the platform-specific runtime without a Panel installation."""

from pmagpy_panel import runtime


def test_windows_folder_dialog_has_a_topmost_owner(monkeypatch):
    monkeypatch.setattr(runtime.sys, "platform", "win32")
    command = runtime._chooser_command("C:\\Users\\O'Brien\\study", "Choose John's folder")

    assert "-STA" in command
    script = command[-1]
    assert "$owner.TopMost = $true" in script
    assert "$timer.Add_Tick({ $timer.Stop(); $owner.TopMost = $false; $owner.TopMost = $true })" in script
    assert script.index("$timer.Start()") < script.index("$d.ShowDialog($owner)")
    assert "$d.ShowDialog($owner)" in script
    assert "$timer.Dispose()" in script
    assert "$owner.Dispose()" in script
    assert "$d.SelectedPath = 'C:\\Users\\O''Brien\\study'" in script
    assert "$d.Description = 'Choose John''s folder'" in script
