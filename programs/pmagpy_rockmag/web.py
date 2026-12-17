"""PmagPy Rock Magnetism in the browser, on a folder the analyst opens (:mod:`pmagpy_panel.web_app`)."""
from __future__ import annotations

from pmagpy_panel.web_app import WebApp
from .app import LOGO, SIDE_WIDTH, build_body
from .session import APP, Session


def open_study(path: str):
    session = Session()
    return (session, "") if session.load(path) else (None, session.status)


APPLICATION = WebApp(
    info=APP, open_study=open_study, build_body=build_body, logo=LOGO, side_width=SIDE_WIDTH,
    what="A folder with MagIC tables holding rock magnetic experiments (measurements.txt: hysteresis, backfield, "
         "IRM acquisition, thermomagnetic, low-temperature and other experiments). Results are written to the "
         "specimens table in the folder.",
    example_name="ECMB (example)",
    example_note="The example study is the rock magnetic part of the East-Central Minnesota Batholith study "
                 "(Swanson-Hysell et al., 2021, doi:10.1029/2021TC006751; MagIC contribution 20213): hysteresis, "
                 "backfield and low-temperature experiments on five specimens. It is saved in this browser's storage.",
    limits="LOWESS smoothing (statsmodels) and Bayesian coercivity unmixing (dynesty) require a local installation "
           "of PmagPy. The other smoothing and unmixing methods work in the browser.")
PAGE = APPLICATION.page


def create_web_app():
    return APPLICATION.create()


def open_mounted(path: str, name: str, kind: str = "folder", ms: float = 0.0) -> bool:
    return APPLICATION.open_mounted(path, name, kind, ms)
