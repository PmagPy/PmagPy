"""PmagPy Anisotropy in the browser, on a folder the analyst opens (:mod:`pmagpy_panel.web_app`)."""
from __future__ import annotations

from pmagpy_panel.web_app import WebApp
from .app import LOGO, SIDE_WIDTH, build_body
from .session import APP, Session


def open_study(path: str):
    session = Session()
    return (session, "") if session.load(path) else (None, session.status)


APPLICATION = WebApp(
    info=APP, open_study=open_study, build_body=build_body, logo=LOGO, side_width=SIDE_WIDTH,
    what="A folder with MagIC tables holding anisotropy data: tensors in the specimens table, or anisotropy "
         "measurements (AMS, AARM, ATRM) in measurements.txt. Results are written to the specimens table in the "
         "folder.",
    example_name="McMurdo (example)",
    example_note="The example study is PmagPy's McMurdo data set (volcanic rocks of the McMurdo region, "
                 "Antarctica; Lawrence et al., 2009, doi:10.1029/2008GC002072). It is saved in this browser's storage.")
PAGE = APPLICATION.page


def create_web_app():
    return APPLICATION.create()


def open_mounted(path: str, name: str, kind: str = "folder", ms: float = 0.0) -> bool:
    return APPLICATION.open_mounted(path, name, kind, ms)
