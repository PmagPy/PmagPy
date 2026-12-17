"""PmagPy Directions in the browser, on a folder the analyst opens (:mod:`pmagpy_panel.web_app`)."""
from __future__ import annotations

from pmagpy_panel.web_app import WebApp
from .app import LOGO, SIDE_WIDTH, build_body
from .session import APP, Session


def open_study(path: str):
    session = Session(path, None, cache=False)
    return (session, "") if session.data is not None else (None, session.status)


APPLICATION = WebApp(
    info=APP, open_study=open_study, build_body=build_body, logo=LOGO, side_width=SIDE_WIDTH,
    what="A folder with MagIC tables (measurements.txt and the specimens, samples and sites tables), as written "
         "by PmagPy Convert or downloaded from the MagIC database. Your fits are saved to the folder as you work, in "
         "the same session file that the desktop application uses, and exported tables are written there too.",
    example_name="McMurdo (example)",
    example_note="The example study is PmagPy's McMurdo data set (volcanic rocks of the McMurdo region, "
                 "Antarctica; Lawrence et al., 2009, doi:10.1029/2008GC002072). It is saved in this browser's storage, "
                 "together with the fits you make.")
PAGE = APPLICATION.page


def create_web_app():
    return APPLICATION.create()


def open_mounted(path: str, name: str, kind: str = "folder", ms: float = 0.0) -> bool:
    return APPLICATION.open_mounted(path, name, kind, ms)
