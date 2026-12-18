"""
PmagPy Intensity — a Panel application for Thellier-type paleointensity
analysis of MagIC 3 data.

What is specific to paleointensity lives here; what any of these applications
would need — the theme, the drag handles, the equal-area net, choosing a MagIC
directory, the launcher — comes from ``pmagpy_panel``, which PmagPy Directions
shares, and the science comes from ``pmagpy.paleointensity``,
``pmagpy.pint_stats``.

Modules
-------
scripts      the scripts Show code shows, of PmagPy's core alone
publication  matplotlib figures over a session (the figures, and the Bokeh
             ones, are pmagpy.pmagplotlib_interactive's)
session      the analysis state shared by all views (wraps pmagpy.paleointensity)
views        the panes: Specimen, Interpretations, Criteria,
             Corrections, Groups, Export
app          assembles the template; ``create_app()`` is the entry point
launch       thin wrapper over ``pmagpy_panel.launch``
"""

APP_NAME = "PmagPy Intensity"

#: The application's colour -- its header, and its door on the hub -- comes from
#: ``pmagpy_panel.APP_COLORS`` by ``app_id``, and ``AppInfo.color`` reads it, so
#: nothing here names a hex value. Nothing is imported here either: pytest loads
#: this file before conftest puts ``programs/`` on the path.
