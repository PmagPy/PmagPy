"""PmagPy Intensity in the browser, on a folder the analyst opens (:mod:`pmagpy_panel.web_app`)."""
from __future__ import annotations

from pmagpy_panel.web_app import WebApp
from .app import LOGO, SIDE_WIDTH, build_body
from .session import APP, Session


def open_study(path: str):
    session = Session(path, None, cache=False)
    return (session, "") if session.data is not None else (None, session.status)


APPLICATION = WebApp(
    info=APP, open_study=open_study, build_body=build_body, logo=LOGO, side_width=SIDE_WIDTH,
    what="A folder with MagIC tables holding paleointensity experiments (measurements.txt and the specimens, "
         "samples and sites tables). The interpretations are saved in the folder as you work, in the same session "
         "file the desktop application uses, and exported tables are written there.",
    example_name="Megiddo (example)",
    example_note="The example study is PmagPy's Megiddo data set: paleointensity experiments on samples from Tel "
                 "Megiddo and Tel Hazor, Israel, kept in this browser with the interpretations made in it.",
    limits="BiCEP runs with its built-in sampler here, which gives the same posterior as Stan more slowly; Stan "
           "runs in a local installation of PmagPy. Long runs (BiCEP, interpreting every specimen at once) hold "
           "the page until they finish.")
PAGE = APPLICATION.page


def create_web_app():
    return APPLICATION.create()


def open_mounted(path: str, name: str, kind: str = "folder", ms: float = 0.0) -> bool:
    return APPLICATION.open_mounted(path, name, kind, ms)
