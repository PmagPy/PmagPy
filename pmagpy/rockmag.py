import pandas as pd
import numpy as np
import copy
import json
import ast
import warnings

from scipy.optimize import minimize, brent, least_squares, minimize_scalar, brentq, lsq_linear
from scipy.signal import savgol_filter, savgol_coeffs, find_peaks
from scipy.special import erf, gammaln, owens_t
from scipy.interpolate import UnivariateSpline
from scipy.stats import f as f_distribution
from scipy.integrate import trapezoid

import matplotlib.pyplot as plt
import matplotlib.colors as colors
import matplotlib.patches as patches

from pmagpy.pmag import _resolve_rng
from pmagpy.version import version as pmagpy_version

try:
    import ipywidgets as widgets
    from ipywidgets import HBox, VBox, Output, Dropdown, RadioButtons, Checkbox,  IntSlider, FloatSlider, IntRangeSlider
    from IPython.display import HTML, display

except ImportError:
    widgets = None
    display = None

try:
    from bokeh.plotting import figure, show
    from bokeh.layouts import gridplot
    from bokeh.models import HoverTool, ColumnDataSource, PointDrawTool, CustomJS, Div
    from bokeh.embed import components
    from bokeh.palettes import Category10
    from bokeh.models.widgets import DataTable, TableColumn
    from bokeh.layouts import column
    _HAS_BOKEH = True
except ImportError:
    _HAS_BOKEH = False
try:
    import statsmodels.api as sm
    lowess = sm.nonparametric.lowess
except ImportError:
    sm = None
    lowess = None


def _check_ipywidgets():
    if widgets is None:
        raise ImportError(
            "ipywidgets is required for interactive functions. "
            "Install it with: pip install ipywidgets"
        )


def _check_bokeh():
    if not _HAS_BOKEH:
        raise ImportError(
            "bokeh is required for interactive plotting. "
            "Install it with: pip install bokeh"
        )


def _check_statsmodels():
    if lowess is None:
        raise ImportError(
            "statsmodels is required for LOWESS smoothing. "
            "Install it with: pip install statsmodels"
        )
    
mpl_to_bokeh_markers = {
    ".": "dot",
    ",": "dot",
    "o": "circle",
    "v": "inverted_triangle",
    "^": "triangle",
    "<": "triangle",
    ">": "triangle",
    "1": "triangle",
    "2": "inverted_triangle",
    "3": "triangle",
    "4": "inverted_triangle",
    "s": "square",
    "p": "square",
    "*": "asterisk",
    "h": "hex",
    "H": "hex",
    "+": "plus",
    "x": "x",
    "X": "x",
    "D": "diamond",
    "d": "diamond",
    "|": "dash",
    "_": "dash",
}

# general I/O functions
# ------------------------------------------------------------------------------------------------------------------

def _to_native_python(d):
    """Convert NumPy scalar values in a dict to native Python scalars.

    Parameters
    ----------
    d : dict
        Dictionary whose values may include NumPy scalar types
        (e.g. np.float64, np.int64, np.bool_).

    Returns
    -------
    dict
        A new dictionary with the same keys as `d` but with any
        NumPy scalar values replaced by their native Python
        equivalents (float, int, bool). Non‐NumPy values are
        left unchanged.
    """
    return {k: v.item() if isinstance(v, np.generic) else v for k, v in d.items()}


def _map_legend_location(matplotlib_loc):
    """
    Maps a Matplotlib legend location to a Bokeh legend location.
    Falls back to 'top_left' if no direct mapping exists.

    Parameters
    ----------
    matplotlib_loc : str
        Matplotlib legend location (e.g., 'upper right', 'lower left').

    Returns
    -------
    str
        Corresponding Bokeh legend location.
    """
    mapping = {
        'best': 'top_left',
        'upper right': 'top_right',
        'upper left': 'top_left',
        'lower left': 'bottom_left',
        'lower right': 'bottom_right',
        'right': 'right',
        'center left': 'left',
        'center right': 'right',
        'lower center': 'bottom_center',
        'upper center': 'top_center',
        'center': 'center',
    }
    return mapping.get(matplotlib_loc, 'top_left')


def _widget_value(widget_or_value):
    """
    Return ``widget.value`` for an ipywidgets widget, or the input unchanged.

    Lets interactive analysis functions accept either a selection widget
    (e.g. from ``specimen_selection_interactive``) or a plain string, so the
    same function can be driven by dropdowns or scripted reproducibly.
    """
    return getattr(widget_or_value, "value", widget_or_value)


def specimen_selection_interactive(measurements):
    """
    Creates and displays a dropdown widget for selecting a specimen from a given
    DataFrame of measurements.

    Parameters
    ----------
    measurements : pd.DataFrame
        The DataFrame containing measurement data with a column 'specimen'. It is
        expected to have at least this column where 'specimen' identifies the
        specimen name.

    Returns
    -------
    ipywidgets.Dropdown
        A dropdown widget allowing for the selection of a specimen. The initial
        selection in the dropdown is set to the first specimen option.
    """
    _check_ipywidgets()
    # Extract unique specimen names from the measurements DataFrame
    specimen_options = measurements['specimen'].unique().tolist()

    # Set the initial selection to the first specimen option, if available
    selected_specimen_name = specimen_options[0] if specimen_options else None

    # Create a dropdown for specimen selection
    specimen_dropdown = widgets.Dropdown(
        options=specimen_options,
        description='Specimen:',
        value=selected_specimen_name
    )

    # Display the dropdown widget
    display(specimen_dropdown)

    return specimen_dropdown


def specimen_experiment_selection_interactive(measurements):
    """
    Creates interactive dropdown widgets for selecting a specimen and its associated
    experiment from a measurements DataFrame.

    Parameters
    ----------
    measurements : pd.DataFrame
        DataFrame containing measurement data with at least two columns: 'specimen' and
        'experiment'. The 'specimen' column holds the specimen names while the 'experiment'
        column holds the experiment identifiers associated with each specimen.

    Returns
    -------
    tuple of ipywidgets.Dropdown
        A tuple containing two dropdown widgets. The first widget allows for selecting a
        specimen, and the second widget allows for selecting an experiment associated with
        the chosen specimen. The experiment dropdown is dynamically updated based on the
        specimen selection.
    """
    _check_ipywidgets()
    specimen_dropdown = widgets.Dropdown(
        options = measurements['specimen'].unique(),
        description = 'specimen:',
        disabled = False,
    )

    experiment_dropdown = widgets.Dropdown(
        options = measurements['experiment'].unique(),
        description = 'Experiment:',
        disabled = False,
    )
    # make sure to set the default value of the experiment dropdown to the first experiment in the specimen dropdown
    experiment_dropdown.options = measurements[measurements['specimen']==specimen_dropdown.value]['experiment'].unique()

    # make sure to update the experiment dropdown based on the specimen selected
    def update_experiment(*args):
        experiment_dropdown.options = measurements[measurements['specimen']==specimen_dropdown.value]['experiment'].unique()

    specimen_dropdown.observe(update_experiment, 'value')

    # display the dropdowns
    display(specimen_dropdown, experiment_dropdown)
    
    return specimen_dropdown, experiment_dropdown


def make_experiment_df(measurements, exclude_method_codes=None):
    """
    Creates a DataFrame of unique experiments from the measurements DataFrame.

    Parameters
    ----------
    measurements : pd.DataFrame
        The DataFrame containing measurement data with columns 'specimen', 
        'method_codes', and 'experiment'.
    exclude_method_codes : list of str, optional
        List of method codes to exclude from the output DataFrame. Rows with 
        'method_codes' containing any of these substrings will be removed.

    Returns
    -------
    pd.DataFrame
        A DataFrame containing unique combinations of 'specimen', 'method_codes', 
        and 'experiment'.
    """
    if exclude_method_codes is not None:
        mask = ~measurements["method_codes"].apply(
            lambda x: any(code in x for code in exclude_method_codes)
        )
        measurements = measurements.loc[mask]

    experiments = (
        measurements.groupby(["specimen", "method_codes", "experiment"])
        .size()
        .reset_index()
        .iloc[:, :3]
    )
    return experiments


def experiment_selection(measurements, experiment_name):
    """
    This function filters a measurements DataFrame to return only the rows 
    that correspond to the specified experiment name. 
    
    Parameters
    ----------
    measurements : pd.DataFrame
        The DataFrame containing measurement data with an 'experiment' column.
    experiment_name : str
        The name of the experiment to select from the DataFrame.
    Returns
    -------
    pd.DataFrame
        A DataFrame containing only the rows corresponding to the specified experiment.
    """
    if 'experiment' not in measurements.columns:
        raise ValueError("The measurements DataFrame must contain an 'experiment' column.")
    if not isinstance(experiment_name, str):
        raise TypeError("The experiment_name must be a string.")
    if experiment_name not in measurements['experiment'].unique():
        raise ValueError(f"Experiment '{experiment_name}' not found in the measurements DataFrame.")
    # Filter the DataFrame for the specified experiment
    selected_experiment = measurements[measurements['experiment'] == experiment_name].reset_index(drop=True)
    selected_experiment = clean_out_na(selected_experiment)
    return selected_experiment


def clean_out_na(dataframe):
    """
    Cleans a DataFrame by removing columns and rows that contain only NaN values.
    
    Args:
        dataframe (pd.DataFrame): The DataFrame to be cleaned.
    Returns:
        pd.DataFrame: A cleaned DataFrame with all-NaN columns and rows removed.   
    """
    cleaned_df = dataframe.dropna(axis=1, how='all')
    return cleaned_df


def convert_temperature(temp_array, input_unit, output_unit):
    """
    Convert temperatures between Kelvin and Celsius.

    Parameters
    ----------
    temp_array : array-like
        Temperatures in `input_unit`.
    input_unit : {'K', 'C'}
        Unit of the input temperatures.
    output_unit : {'K', 'C'}
        Desired unit for output temperatures.

    Returns
    -------
    numpy.ndarray
        Temperatures converted to `output_unit`.

    Raises
    ------
    ValueError
        If `input_unit` or `output_unit` is not 'K' or 'C'.
    """
    temps = np.asarray(temp_array, dtype=float)
    if input_unit == output_unit:
        return temps
    if input_unit == "K" and output_unit == "C":
        return temps - 273.15
    if input_unit == "C" and output_unit == "K":
        return temps + 273.15
    raise ValueError(f"Unsupported unit conversion: {input_unit} -> {output_unit}")


def plot_M_T(
    data,
    temperature_column="meas_temp",
    magnetization_column="magn_mass",
    input_unit="K",
    plot_unit="K",
    interactive=False,
    return_figure=False,
    show_plot=True,
    size=(6, 3),
    legend_location="upper left",
):
    """
    Plot magnetization versus temperature in static or interactive mode.

    Parameters
    ----------
    data : pandas.DataFrame or array-like
        Table or array containing temperature and magnetization data.
    temperature_column : str, default 'meas_temp'
        Name of the temperature column in `data`.
    magnetization_column : str, default 'magn_mass'
        Name of the magnetization column in `data`.
    input_unit : {'K', 'C'}, default 'K'
        Unit of the input temperature data.
    plot_unit : {'K', 'C'}, default 'K'
        Unit for the x-axis display.
    interactive : bool, default False
        If True, use Bokeh for an interactive plot.
    return_figure : bool, default False
        If True, return the figure object(s). Assign to capture, e.g.:
            fig, ax = plot_M_T(..., return_figure=True)
    show_plot : bool, default True
        If True, display the plot immediately.
    size : tuple(float, float), default (6, 3)
        Figure size in inches (Matplotlib) or height for Bokeh.
    legend_location : str, default 'upper left'
        Legend location in Matplotlib terms.

    Returns
    -------
    tuple or layout or None
        - If `return_figure=True` and `interactive=False`, returns (fig, ax).
        - If `return_figure=True` and `interactive=True`, returns the Bokeh
          layout object.
        - Otherwise, returns None.
    """
    # raw data arrays
    T_raw = np.asarray(data[temperature_column], dtype=float)
    M = np.asarray(data[magnetization_column], dtype=float)

    # convert to desired plotting unit
    T = convert_temperature(T_raw, input_unit, plot_unit)
    x_label = "Temperature (°C)" if plot_unit == "C" else "Temperature (K)"

    # plotting
    if interactive:
        _check_bokeh()
        bokeh_loc = _map_legend_location(legend_location)
        tools = [
            HoverTool(tooltips=[("T", "@x"), ("M", "@y")]),
            "pan,box_zoom,wheel_zoom,reset,save",
        ]
        height = int(size[1] * 96)
        p = figure(
            title="M vs T",
            x_axis_label=x_label,
            y_axis_label="Magnetization",
            tools=tools,
            sizing_mode="stretch_width",
            height=height,
        )
        p.line(T, M, legend_label="M(T)", line_width=2)
        p.scatter(T, M, size=6, alpha=0.6, legend_label="M(T)")
        p.legend.location = bokeh_loc
        p.legend.click_policy = "hide"
        layout = gridplot([[p]], sizing_mode="stretch_width")
        if show_plot:
            show(layout)
        if return_figure:
            return layout
        return None

    fig, ax = plt.subplots(figsize=size)
    ax.plot(T, M, "o-", label="M(T)")
    ax.set_xlabel(x_label)
    ax.set_ylabel("Magnetization")
    ax.set_title("M vs T")
    ax.legend(loc=legend_location)
    ax.grid(True)
    if show_plot:
        plt.show()
    if return_figure:
        return fig, ax
    return None


# MPMS functions
# ------------------------------------------------------------------------------------------------------------------

def extract_mpms_data_dc(measurements, specimen_name):
    """
    Extracts and separates MPMS data for a specified specimen from a DataFrame.

    This function filters data for the given specimen and separates it based on
    MagIC measurement method codes. It specifically extracts data corresponding to
    'LP-FC' (Field Cooled), 'LP-ZFC' (Zero Field Cooled), 'LP-CW-SIRM:LP-MC' (Room
    Temperature SIRM measured upon cooling), and 'LP-CW-SIRM:LP-MW' (Room Temperature
    SIRM measured upon Warming). A row belongs to a curve when its method codes
    include the curve's codes, in any order. For each method code, if the data is
    not available, an empty DataFrame with the same columns as the specimen data is
    returned. Several experiments of one kind (two FC curves) are returned
    together; their 'experiment' column tells them apart.

    Parameters:
        measurements (pd.DataFrame): DataFrame containing MPMS measurement data.
        specimen_name (str): Name of the specimen to filter data for.

    Returns:
        tuple: A tuple containing four DataFrames:
            - fc_data: Data filtered for 'LP-FC' method if available, otherwise an empty
              DataFrame.
            - zfc_data: Data filtered for 'LP-ZFC' method if available, otherwise an empty
              DataFrame.
            - rtsirm_cool_data: Data filtered for 'LP-CW-SIRM:LP-MC' method if available,
              otherwise an empty DataFrame.
            - rtsirm_warm_data: Data filtered for 'LP-CW-SIRM:LP-MW' method if available,
              otherwise an empty DataFrame.
    """
    specimen_df = measurements[measurements["specimen"] == specimen_name]
    empty_df = pd.DataFrame(columns=specimen_df.columns)

    # If the 'method_codes' column is missing, return empty DataFrames.
    if "method_codes" not in specimen_df.columns:
        return empty_df, empty_df, empty_df, empty_df

    # a row belongs to a curve when its method codes include all of the
    # curve's codes, in any order ('LP-MW:LP-CW-SIRM' is an RTSIRM warming)
    code_sets = specimen_df["method_codes"].map(
        lambda codes: {c.strip() for c in str(codes).split(":")} if pd.notna(codes) else set())

    def rows_with(*codes):
        mask = code_sets.map(lambda present: set(codes) <= present).astype(bool)
        return specimen_df[mask] if mask.any() else empty_df

    fc_data = rows_with("LP-FC")
    zfc_data = rows_with("LP-ZFC")
    rtsirm_cool_data = rows_with("LP-CW-SIRM", "LP-MC")
    rtsirm_warm_data = rows_with("LP-CW-SIRM", "LP-MW")

    return fc_data, zfc_data, rtsirm_cool_data, rtsirm_warm_data


#: the MagIC measurement columns of a magnetization, in the order they are
#: looked for, with their units
MPMS_MAGNETIZATION_UNITS = {"magn_mass": "Am²/kg", "magn_moment": "Am²", "magn_volume": "A/m"}
#: the MagIC in-phase susceptibility columns, in the order they are looked
#: for, with their quadrature columns and units
MPMS_SUSCEPTIBILITY_COLUMNS = {"susc_chi_mass": ("susc_chi_qdr_mass", "m³/kg"),
                               "susc_chi_volume": ("susc_chi_qdr_volume", "SI")}


def _column_with_numbers(column, tables):
    """Whether any of the tables has a number in the column."""
    return any(df is not None and column in df.columns
               and pd.to_numeric(df[column], errors="coerce").notna().any()
               for df in tables)


def mpms_magnetization_column(*tables):
    """
    The magnetization column of MPMS DC data: the first of magn_mass,
    magn_moment and magn_volume (MPMS_MAGNETIZATION_UNITS) that holds a
    number in any of the tables.

    Parameters
    ----------
    *tables : pandas.DataFrame or None
        Measurement tables (e.g. the FC, ZFC and RTSIRM tables of
        extract_mpms_data_dc); None and empty tables are skipped.

    Returns
    -------
    str
        The column name; its unit is MPMS_MAGNETIZATION_UNITS[column].

    Raises
    ------
    ValueError
        When no table has a magnetization.
    """
    for column in MPMS_MAGNETIZATION_UNITS:
        if _column_with_numbers(column, tables):
            return column
    raise ValueError("the data have no magnetization (magn_mass, magn_moment or magn_volume)")


def mpms_susceptibility_column(*tables):
    """
    The in-phase susceptibility column of AC susceptibility data: the first
    of susc_chi_mass and susc_chi_volume that holds a number in any of the
    tables.

    Returns
    -------
    tuple of str
        (in-phase column, quadrature column, unit)

    Raises
    ------
    ValueError
        When no table has a susceptibility.
    """
    for column, (quadrature, unit) in MPMS_SUSCEPTIBILITY_COLUMNS.items():
        if _column_with_numbers(column, tables):
            return column, quadrature, unit
    raise ValueError("the data have no susceptibility (susc_chi_mass or susc_chi_volume)")


def plot_mpms_dc(
    fc_data=None,
    zfc_data=None,
    rtsirm_cool_data=None,
    rtsirm_warm_data=None,
    fc_color="#1f77b4",
    zfc_color="#ff7f0e",
    rtsirm_cool_color="#17becf",
    rtsirm_warm_color="#d62728",
    fc_marker="d",
    zfc_marker="p",
    rtsirm_cool_marker="s",
    rtsirm_warm_marker="o",
    symbol_size=4,
    interactive=False,
    plot_derivative=False,
    return_figure=False,
    show_plot=True,
    drop_first=False,
    drop_last=False,
    magnetization_column=None,
):
    """
    Plots MPMS DC data and optional derivatives, omitting empty panels.

    Parameters:
        fc_data (DataFrame or None): Field-cooled data.
        zfc_data (DataFrame or None): Zero-field-cooled data.
        rtsirm_cool_data (DataFrame or None): RTSIRM cooling data.
        rtsirm_warm_data (DataFrame or None): RTSIRM warming data.
        fc_color, zfc_color, rtsirm_cool_color, rtsirm_warm_color (str):
            HEX color codes.
        fc_marker, zfc_marker, rtsirm_cool_marker, rtsirm_warm_marker (str):
            Matplotlib-style markers.
        symbol_size (int): Marker size.
        interactive (bool): If True, use Bokeh.
        plot_derivative (bool): If True, plot dM/dT curves.
        return_figure (bool): If True, return the figure/grid.
        show_plot (bool): If True, display the plot.
        drop_first (bool): If True, drop first row of each series.
        drop_last (bool): If True, drop last row of each series.
        magnetization_column (str or None): The magnetization column; None
            (default) takes the first of magn_mass, magn_moment and
            magn_volume the data give (mpms_magnetization_column).

    Returns:
        Bokeh grid or Matplotlib fig/axes tuple, or None.
    """
    def trim(df):
        if df is None or df.empty:
            return None
        df = df.reset_index(drop=True)
        if drop_first:
            df = df.iloc[1:].reset_index(drop=True)
        if drop_last:
            df = df.iloc[:-1].reset_index(drop=True)
        return df

    fc = trim(fc_data)
    zfc = trim(zfc_data)
    rc = trim(rtsirm_cool_data)
    rw = trim(rtsirm_warm_data)
    col = magnetization_column or mpms_magnetization_column(fc, zfc, rc, rw)
    unit = MPMS_MAGNETIZATION_UNITS.get(col, "")
    m_label = f"Magnetization ({unit})" if unit else "Magnetization"
    dm_label = f"dM/dT ({unit}/K)" if unit else "dM/dT"

    if plot_derivative:
        def deriv(df):
            return None if df is None else thermomag_derivative(
                df["meas_temp"], df[col]
            )
        fcd = deriv(fc)
        zfcd = deriv(zfc)
        rcd = deriv(rc)
        rwd = deriv(rw)

    fc_zfc_present = (fc is not None) or (zfc is not None)  
    rtsirm_present = (rc is not None) or (rw is not None)  

    if interactive:
        _check_bokeh()
        tools = [HoverTool(tooltips=[("T","@x"),("M","@y")]), "pan,box_zoom,wheel_zoom,reset,save"]
        figs = []  

        if fc_zfc_present:  
            p0 = figure(title="LTSIRM Data", x_axis_label="Temperature (K)", 
                        y_axis_label=m_label, tools=tools, 
                        sizing_mode="stretch_width",height=400)  
            if fc is not None:  
                p0.line(fc["meas_temp"], fc[col], color=fc_color, legend_label="FC")  
                p0.scatter(fc["meas_temp"], fc[col], marker=mpl_to_bokeh_markers.get(fc_marker), 
                           size=symbol_size, color=fc_color, legend_label="FC")  
            if zfc is not None:  
                p0.line(zfc["meas_temp"], zfc[col], color=zfc_color, legend_label="ZFC")  
                p0.scatter(zfc["meas_temp"], zfc[col], marker=mpl_to_bokeh_markers.get(zfc_marker), 
                           size=symbol_size, color=zfc_color, legend_label="ZFC")  
            p0.legend.click_policy="hide"  
            p0.xaxis.axis_label_text_font_style = "normal"
            p0.yaxis.axis_label_text_font_style = "normal"
            figs.append(p0)  

        if rtsirm_present:  
            p1 = figure(title="RTSIRM Data", x_axis_label="Temperature (K)", 
                        y_axis_label=m_label, tools=tools, 
                        sizing_mode="stretch_width",height=400)  
            if rc is not None:  
                p1.line(rc["meas_temp"], rc[col], color=rtsirm_cool_color, legend_label="cool")  
                p1.scatter(rc["meas_temp"], rc[col], marker=mpl_to_bokeh_markers.get(rtsirm_cool_marker), 
                           size=symbol_size, color=rtsirm_cool_color, legend_label="cool")  
            if rw is not None:  
                p1.line(rw["meas_temp"], rw[col], color=rtsirm_warm_color, legend_label="warm")  
                p1.scatter(rw["meas_temp"], rw[col], marker=mpl_to_bokeh_markers.get(rtsirm_warm_marker), 
                           size=symbol_size, color=rtsirm_warm_color, legend_label="warm")  
            p1.legend.click_policy="hide"  
            p1.xaxis.axis_label_text_font_style = "normal"
            p1.yaxis.axis_label_text_font_style = "normal"
            figs.append(p1)  

        # separate derivative panels  
        if plot_derivative and fc_zfc_present:  
            p2 = figure(title="LTSIRM Derivative", x_axis_label="Temperature (K)", 
                        y_axis_label=dm_label, tools=tools, 
                        sizing_mode="stretch_width",height=400)  
            if fcd is not None: 
                p2.line(fcd["T"], fcd["dM_dT"], color=fc_color, legend_label="FC dM/dT")
                p2.scatter(fcd["T"], fcd["dM_dT"], marker=mpl_to_bokeh_markers.get(fc_marker), 
                           size=symbol_size, color=fc_color, legend_label="FC dM/dT")  
            if zfcd is not None: 
                p2.line(zfcd["T"], zfcd["dM_dT"], color=zfc_color, legend_label="ZFC dM/dT")  
                p2.scatter(zfcd["T"], zfcd["dM_dT"], marker=mpl_to_bokeh_markers.get(zfc_marker), 
                           size=symbol_size, color=zfc_color, legend_label="ZFC dM/dT")
            p2.legend.click_policy="hide" 
            p2.legend.location = "bottom_right"        # dM/dT of a warming curve sits near zero at the top
            p2.xaxis.axis_label_text_font_style = "normal"
            p2.yaxis.axis_label_text_font_style = "normal"        
            figs.append(p2)  

        if plot_derivative and rtsirm_present:  
            p3 = figure(title="RTSIRM Derivative", x_axis_label="Temperature (K)", 
                        y_axis_label=dm_label, tools=tools, 
                        sizing_mode="stretch_width",height=400)  
            if rcd is not None: 
                p3.line(rcd["T"], rcd["dM_dT"], color=rtsirm_cool_color, legend_label="cool dM/dT")  
                p3.scatter(rcd["T"], rcd["dM_dT"], marker=mpl_to_bokeh_markers.get(rtsirm_cool_marker), 
                           size=symbol_size, color=rtsirm_cool_color, legend_label="cool dM/dT")
            if rwd is not None: 
                p3.line(rwd["T"], rwd["dM_dT"], color=rtsirm_warm_color, legend_label="warm dM/dT")  
                p3.scatter(rwd["T"], rwd["dM_dT"], marker=mpl_to_bokeh_markers.get(rtsirm_warm_marker), 
                           size=symbol_size, color=rtsirm_warm_color, legend_label="warm dM/dT")
            p3.legend.click_policy="hide"  
            p3.legend.location = "bottom_left"
            p3.xaxis.axis_label_text_font_style = "normal"
            p3.yaxis.axis_label_text_font_style = "normal"
            figs.append(p3)  

        # data panels on the first row, their derivatives beneath them; with one
        # data panel the derivative goes under it rather than beside it
        n_data = int(fc_zfc_present) + int(rtsirm_present)
        rows = [figs[:n_data]] + ([figs[n_data:]] if len(figs) > n_data else [])
        layout = gridplot(rows, sizing_mode="stretch_width")
        if show_plot:
            show(layout)
        return layout if return_figure else None  

    # Matplotlib branch  
    rows = 1 + (1 if plot_derivative else 0)  
    cols = 2  
    fig, axes = plt.subplots(rows, cols, figsize=(5*cols, 4*rows))  
    axes = axes.reshape(rows, cols)  

    if not fc_zfc_present:  
        axes[0,0].set_visible(False)  
        if plot_derivative:
            axes[1,0].set_visible(False)
    if not rtsirm_present:  
        axes[0,1].set_visible(False)  
        if plot_derivative:
            axes[1,1].set_visible(False)

    if fc_zfc_present:  
        ax = axes[0,0]  
        if fc is not None: 
            ax.plot(fc["meas_temp"], fc[col], color=fc_color, marker=fc_marker, label="FC")  
        if zfc is not None:
            ax.plot(zfc["meas_temp"], zfc[col], color=zfc_color, marker=zfc_marker, label="ZFC")  
        ax.set_title("LTSIRM Data")
        ax.set_xlabel("Temperature (K)")
        ax.set_ylabel(m_label)
        ax.legend()
        ax.grid(True)

    if rtsirm_present:  
        ax = axes[0,1]  
        if rc is not None: 
            ax.plot(rc["meas_temp"], rc[col], color=rtsirm_cool_color, marker=rtsirm_cool_marker, label="cool")
        if rw is not None: 
            ax.plot(rw["meas_temp"], rw[col], color=rtsirm_warm_color, marker=rtsirm_warm_marker, label="warm")
        ax.set_title("RTSIRM Data")
        ax.set_xlabel("Temperature (K)")
        ax.set_ylabel(m_label)
        ax.legend()
        ax.grid(True)  

    if plot_derivative and fc_zfc_present:
        ax = axes[1,0]
        if fcd is not None:
            ax.plot(fcd["T"], fcd["dM_dT"], color=fc_color, marker=fc_marker, label="FC dM/dT")
        if zfcd is not None:
            ax.plot(zfcd["T"], zfcd["dM_dT"], color=zfc_color, marker=zfc_marker, label="ZFC dM/dT")
        ax.set_title("LTSIRM Derivative")
        ax.set_xlabel("Temperature (K)")
        ax.set_ylabel(dm_label)
        ax.legend()
        ax.grid(True)  

    if plot_derivative and rtsirm_present:  
        ax = axes[1,1]  
        if rcd is not None:
            ax.plot(rcd["T"], rcd["dM_dT"], color=rtsirm_cool_color, marker=rtsirm_cool_marker, label="cool dM/dT")
        if rwd is not None:
            ax.plot(rwd["T"], rwd["dM_dT"], color=rtsirm_warm_color, marker=rtsirm_warm_marker, label="warm dM/dT")
        ax.set_title("RTSIRM Derivative")
        ax.set_xlabel("Temperature (K)")
        ax.set_ylabel(dm_label)
        ax.legend()
        ax.grid(True)

    fig.tight_layout()  
    if show_plot:
        plt.show()
    return fig if return_figure else None  


def plot_mpms_dc_interactive(measurements):
    """Create a UI to select specimen and plot MPMS data in Matplotlib or Bokeh.

    Parameters:
        measurements (pandas.DataFrame): DataFrame with 'specimen' and
            'method_codes'.
    """
    _check_ipywidgets()
    experiments = make_experiment_df(measurements)
    filtered = experiments[
        experiments["method_codes"].isin(
            ["LP-FC", "LP-ZFC", "LP-CW-SIRM:LP-MC", "LP-CW-SIRM:LP-MW"]
        )
    ]
    specimen_options = filtered["specimen"].unique().tolist()

    specimen_dd = widgets.Dropdown(
        options=specimen_options, description="Specimen:"
    )
    library_rb = widgets.RadioButtons(
        options=["Bokeh", "Matplotlib"], description="Plot with:"
    )
    out = widgets.Output()

    def _update(change=None):
        spec = specimen_dd.value
        fc_data, zfc_data, rts_c, rts_w = extract_mpms_data_dc(
            measurements, spec
        )

        with out:
            out.clear_output(wait=True)
            if library_rb.value == "Matplotlib":
                plot_mpms_dc(
                    fc_data,
                    zfc_data,
                    rts_c,
                    rts_w,
                    interactive=False,
                    plot_derivative=True,
                    show_plot=True,
                )
            else:
                grid = plot_mpms_dc(
                    fc_data,
                    zfc_data,
                    rts_c,
                    rts_w,
                    interactive=True,
                    plot_derivative=True,
                    return_figure=True,
                    show_plot=False,
                )
                script, div = components(grid)
                display(HTML(div + script))

    specimen_dd.observe(_update, names="value")
    library_rb.observe(_update, names="value")

    ui = widgets.VBox([widgets.HBox([specimen_dd, library_rb]), out])
    display(ui)
    _update()
    
    
def mpms_measurement_order(data):
    """
    The order in which the rows of an MPMS curve were measured.

    The measurement timestamps are used when every row has one that can be
    read (MagIC's 'YYYY:MM:DD:hh:mm:ss.ss' or ISO 8601), else the
    'sequence' column when every row has a number in it; otherwise None,
    and the rows are taken to be in measurement order.

    Parameters
    ----------
    data : pandas.DataFrame
        The rows of one curve (e.g. from extract_mpms_data_dc).

    Returns
    -------
    numpy.ndarray or None
        A number per row that increases in the order of measurement
        (seconds, or the sequence number), or None.
    """
    if data is None or not len(data):
        return None
    if "timestamp" in data.columns:
        text = data["timestamp"].astype(str).str.strip()
        times = pd.to_datetime(text, format="%Y:%m:%d:%H:%M:%S.%f", errors="coerce")
        if times.isna().any():
            times = pd.to_datetime(text, format="ISO8601", errors="coerce", utc=True)
        if times.notna().all():
            if getattr(times.dt, "tz", None) is not None:
                times = times.dt.tz_convert(None)
            return (times - times.min()).dt.total_seconds().to_numpy(dtype=float)
    if "sequence" in data.columns:
        sequence = pd.to_numeric(data["sequence"], errors="coerce")
        if sequence.notna().all():
            return sequence.to_numpy(dtype=float)
    return None


def measured_on_warming(temps, order=None, jitter=0.01):
    """
    Whether a temperature curve was measured on warming.

    The temperatures are put in measurement order (``order``, e.g. from
    mpms_measurement_order; None: the order given). A warming curve ends
    warmer than it began and never falls back below the warmest temperature
    reached so far by more than ``jitter`` times the temperature span. The
    direction is never judged from temperatures sorted by value.

    Parameters
    ----------
    temps : array-like
        Temperatures of the curve.
    order : array-like, optional
        A number per temperature that increases in the order of measurement.
    jitter : float, optional
        Reversals smaller than this fraction of the temperature span are
        ignored (default 0.01; the settling of the instrument's temperature).

    Returns
    -------
    (bool, str)
        True and '' for a warming curve; False and the reason otherwise
        (measured on cooling, warming and cooling mixed, or no direction
        that can be established).
    """
    temps = np.asarray(temps, dtype=float)
    keep = np.isfinite(temps)
    if order is not None:
        order = np.asarray(order, dtype=float)
        keep &= np.isfinite(order)
        if len(np.unique(order[keep])) != keep.sum():
            return False, "the measurement order cannot be established: rows share a place in the sequence"
        temps = temps[keep][np.argsort(order[keep], kind="stable")]
    else:
        temps = temps[keep]
    if temps.size < 3:
        return False, "too few temperatures to tell the direction of measurement"
    tolerance = jitter * (temps.max() - temps.min())
    if abs(temps[-1] - temps[0]) <= tolerance:
        return False, "the direction of measurement cannot be established: the curve ends where it began"
    # a warming curve never falls back more than the tolerance below the warmest temperature reached so far
    fell_back = np.max(np.maximum.accumulate(temps) - temps)
    if temps[-1] > temps[0] and fell_back <= tolerance:
        return True, ""
    if temps[-1] < temps[0] and np.max(temps - np.minimum.accumulate(temps)) <= tolerance:
        return False, "the curve was measured on cooling"
    return False, "the curve was measured partly on warming and partly on cooling"


def calc_verwey_estimate(temps, mags, 
                    t_range_background_min=50,
                    t_range_background_max=250,
                    excluded_t_min=75,
                    excluded_t_max=150,
                    poly_deg=3,
                    order=None):
    """
    Estimate the Verwey transition temperature and remanence loss of magnetite from MPMS data.
    Plots the magnetization data, background fit, and resulting magnetite curve, and 
    optionally the zero-crossing.

    Parameters
    ----------
    temps : pd.Series
        Series representing the temperatures at which magnetization measurements were taken.
    mags : pd.Series
        Series representing the magnetization measurements.
    t_range_background_min : int or float, optional
        Minimum temperature for the background fitting range. Default is 50.
    t_range_background_max : int or float, optional
        Maximum temperature for the background fitting range. Default is 250.
    excluded_t_min : int or float, optional
        Minimum temperature to exclude from the background fitting range. Default is 75.
    excluded_t_max : int or float, optional
        Maximum temperature to exclude from the background fitting range. Default is 150.
    poly_deg : int, optional
        Degree of the polynomial for background fitting. Default is 3.
    order : array-like, optional
        A number per point that increases in the order of measurement
        (mpms_measurement_order of the curve's rows). Default None: the
        points are in measurement order.

    The Verwey transition is estimated on FC and ZFC remanence curves
    (LP-FC, LP-ZFC) measured on warming, never on room-temperature SIRM
    cycling curves (LP-CW-SIRM), on either branch. This function takes the
    curve as arrays and cannot tell the protocol, so choosing an FC or ZFC
    curve is the caller's part; the entry points that take a curve by its
    method code (verwey_estimate_interactive,
    verwey_estimate_multiple_specimens) refuse any other. A curve measured on
    cooling also passes the isotropic point near 130 K, whose remanence loss
    can obscure the transition (Jackson and Moskowitz, 2020, doi:10.1093/gji/ggaa516). The direction is read from
    the order of measurement (``order``, else the order given), never from
    the temperatures sorted by value, and a curve measured on cooling, or
    whose direction cannot be established, raises a ValueError. The warming
    curve is then put in order of increasing temperature, non-finite points
    are dropped and magnetizations logged at the same temperature are
    averaged before dM/dT is formed (a repeated temperature would otherwise
    divide by zero). The returned series are on that ordered, deduplicated
    curve; the inputs are not modified.

    Raises
    ------
    ValueError
        If the curve was not measured on warming, or its direction cannot
        be established.
    """
    warming, reason = measured_on_warming(temps, order)
    if not warming:
        raise ValueError(f"no Verwey estimate: {reason}; Verwey fits use curves measured on warming")
    temps = np.asarray(temps, dtype=float)
    mags = np.asarray(mags, dtype=float)
    finite = np.isfinite(temps) & np.isfinite(mags)
    unique_temps, mean_mags = _dedupe_temperatures(temps[finite], mags[finite])
    temps = pd.Series(unique_temps)
    mags = pd.Series(mean_mags)

    dM_dT_df = thermomag_derivative(temps, mags)
    temps_dM_dT = dM_dT_df['T']

    temps_dM_dT_filtered_indices = [i for i in np.arange(len(temps_dM_dT)) if ((float(temps_dM_dT[i]) > float(t_range_background_min)) and (float(temps_dM_dT[i])  < float(excluded_t_min)) ) or ((float(temps_dM_dT[i]) > float(excluded_t_max)) and (float(temps_dM_dT[i])  < float(t_range_background_max)))]
    temps_dM_dT_filtered = dM_dT_df['T'][temps_dM_dT_filtered_indices]
    dM_dT_filtered = dM_dT_df['dM_dT'][temps_dM_dT_filtered_indices]

    poly_background_fit = np.polyfit(temps_dM_dT_filtered, dM_dT_filtered, poly_deg)
    dM_dT_filtered_polyfit = np.poly1d(poly_background_fit)(temps_dM_dT_filtered)

    residuals = dM_dT_filtered - dM_dT_filtered_polyfit
    ss_tot = np.sum((dM_dT_filtered - np.mean(dM_dT_filtered)) ** 2)
    ss_res = np.sum(residuals ** 2)
    r_squared = 1 - (ss_res / ss_tot)

    temps_dM_dT_background_indices = [i for i in np.arange(len(temps_dM_dT)) if ((float(temps_dM_dT[i]) > float(t_range_background_min)) and (float(temps_dM_dT[i])  < float(t_range_background_max)))]
    temps_dM_dT_background = dM_dT_df['T'][temps_dM_dT_background_indices]
    temps_dM_dT_background.reset_index(drop=True, inplace=True)
    dM_dT_background = dM_dT_df['dM_dT'][temps_dM_dT_background_indices]
    dM_dT_polyfit = np.poly1d(poly_background_fit)(temps_dM_dT_background)

    mgt_dM_dT = dM_dT_polyfit - dM_dT_background 
    mgt_dM_dT.reset_index(drop = True, inplace=True)

    temps_background_indices = [i for i in np.arange(len(temps)) if ((float(temps[i]) > float(t_range_background_min)) and (float(temps[i])  < float(t_range_background_max)))]
    temps_background = temps[temps_background_indices]

    poly_func = np.poly1d(poly_background_fit)
    background_curve = np.cumsum(poly_func(temps_background) * np.gradient(temps_background))

    last_background_temp = temps_background.iloc[-1]    
    last_background_mag = background_curve[-1]
    target_temp_index = np.argmin(np.abs(temps - last_background_temp))
    mags_value = mags[target_temp_index]
    background_curve_adjusted = background_curve + (mags_value - last_background_mag)

    mags_background = mags[temps_background_indices]
    mgt_curve = mags_background - background_curve_adjusted
    
    verwey_estimate = calc_zero_crossing(temps_dM_dT_background, mgt_dM_dT)[-1]
    
    remanence_loss = trapezoid(mgt_dM_dT, temps_dM_dT_background)

    return dM_dT_df, verwey_estimate, remanence_loss, r_squared, temps_background, temps_dM_dT_background, mgt_dM_dT, dM_dT_polyfit, background_curve_adjusted, mgt_curve


def _verwey_peak_indices(dM_dT_temps, mgt_dM_dT, excluded_t_min, excluded_t_max,
                         min_prominence, noise_prominence=4):
    """Positions of the magnetite dM/dT peaks kept as Verwey transitions."""
    temps = np.asarray(dM_dT_temps, dtype=float)
    dM_dT = np.asarray(mgt_dM_dT, dtype=float)
    in_window_mask = (temps > excluded_t_min) & (temps < excluded_t_max)
    in_window = np.flatnonzero(in_window_mask)
    window_dM_dT = dM_dT[in_window]
    residual_steps = np.concatenate([np.diff(dM_dT[temps <= excluded_t_min]),
                                     np.diff(dM_dT[temps >= excluded_t_max])])
    if len(residual_steps) > 0:
        noise = (1.4826 * np.median(np.abs(residual_steps - np.median(residual_steps)))
                 / np.sqrt(2))
    else:
        noise = 0.0
    peaks, _ = find_peaks(window_dM_dT)
    if len(peaks) == 0:
        return []
    tallest = peaks[np.argmax(window_dM_dT[peaks])]
    kept = {tallest}
    if window_dM_dT[tallest] > 0:
        prominence = max(min_prominence * window_dM_dT[tallest],
                         noise_prominence * noise)
        prominent, _ = find_peaks(window_dM_dT, prominence=prominence)
        kept.update(prominent)
    return sorted(int(in_window[p]) for p in kept)


def calc_verwey_transitions(dM_dT_temps, mgt_dM_dT,
                            excluded_t_min=75,
                            excluded_t_max=150,
                            min_prominence=0.08,
                            noise_prominence=4):
    """
    Estimate the temperatures of one or more Verwey transitions from the
    background-subtracted (magnetite) dM/dT curve.

    Peaks of the magnetite dM/dT are sought between excluded_t_min and
    excluded_t_max, the interval excluded from the background fit. The
    tallest peak in that interval is always kept, and any other peak whose
    prominence is at least min_prominence times the height of the tallest
    peak and at least noise_prominence times the noise of the curve. The noise
    is estimated from the magnetite dM/dT outside the interval (the residuals
    of the background fit) as the robust standard deviation (1.4826 times the
    median absolute deviation) of the differences between successive
    residuals, divided by sqrt(2). Using differences keeps a smooth misfit of
    the background from raising the noise estimate. Each peak is refined to the zero crossing of the second derivative,
    as calc_zero_crossing does for the single maximum.

    More than one transition can arise from magnetite populations that differ
    in stoichiometry or cation substitution. A poorly fit background can also
    produce peaks, especially near the ends of the interval, so check each
    transition against the plotted curves.

    Parameters
    ----------
    dM_dT_temps : pd.Series
        Temperatures of the magnetite dM/dT curve (temps_dM_dT_background
        returned by calc_verwey_estimate).
    mgt_dM_dT : pd.Series
        Background-subtracted dM/dT (mgt_dM_dT returned by
        calc_verwey_estimate).
    excluded_t_min : int or float, optional
        Lower bound of the interval searched for transitions. Default is 75.
    excluded_t_max : int or float, optional
        Upper bound of the interval searched for transitions. Default is 150.
    min_prominence : float, optional
        Smallest prominence of an additional peak, as a fraction of the
        height of the tallest peak in the interval. Default is 0.08.
    noise_prominence : float, optional
        Smallest prominence of an additional peak, as a multiple of the
        noise of the magnetite dM/dT outside the interval. Default is 4.

    Returns
    -------
    list of float
        Transition temperatures (K), lowest first. Empty if the magnetite
        dM/dT has no peak inside the interval.
    """
    dM_dT_temps = pd.Series(dM_dT_temps).reset_index(drop=True)
    mgt_dM_dT = pd.Series(mgt_dM_dT).reset_index(drop=True)
    peak_indices = _verwey_peak_indices(dM_dT_temps, mgt_dM_dT, excluded_t_min,
                                        excluded_t_max, min_prominence,
                                        noise_prominence)
    return sorted(float(calc_zero_crossing(dM_dT_temps, mgt_dM_dT, peak_index=i)[-1])
                  for i in peak_indices)


def _plot_verwey_fit(ax0, ax1, temps, mags, fit, transitions,
                     excluded_t_min, excluded_t_max, plot_title=None,
                     measurement_marker='o', measurement_color='FireBrick',
                     background_fit_marker='s', background_fit_color='Teal',
                     magnetite_marker='d', magnetite_color='RoyalBlue',
                     verwey_marker='*', verwey_color='Pink',
                     verwey_size=10,
                     markersize=3.5):
    """
    Plot magnetization and dM/dT with the background fit, the magnetite curve
    and the Verwey transition estimates.

    Parameters
    ----------
    ax0, ax1 : matplotlib.axes.Axes
        Axes for the magnetization and dM/dT plots.
    temps, mags : pd.Series
        Measured temperatures and magnetizations.
    fit : tuple
        The values returned by calc_verwey_estimate.
    transitions : list of float
        Transition temperatures (K) to mark.
    excluded_t_min, excluded_t_max : float
        Interval excluded from the background fit, shaded on the dM/dT plot.
    plot_title : str, optional
        Title for both plots.
    Remaining parameters are as in verwey_estimate.
    """
    (dM_dT_df, _, _, r_squared, temps_background, temps_dM_dT_background,
     mgt_dM_dT, dM_dT_polyfit, background_curve_adjusted, mgt_curve) = fit
    transitions = np.atleast_1d(np.asarray(transitions, dtype=float))
    if len(transitions) == 1:
        verwey_label = f'Verwey estimate ({transitions[0]:.1f} K)'
    else:
        verwey_label = ('Verwey estimates ('
                        + ', '.join(f'{t:.1f}' for t in transitions) + ' K)')

    ax0.plot(temps, mags, marker=measurement_marker, markersize=markersize, color=measurement_color,
             label='measurement')
    ax0.plot(temps_background, background_curve_adjusted, marker=background_fit_marker, markersize=markersize, color=background_fit_color,
             label='background fit')
    ax0.plot(temps_background, mgt_curve, marker=magnetite_marker, markersize=markersize, color=magnetite_color,
             label='magnetite (meas. minus background)')
    if len(transitions):
        ax0.plot(transitions, np.interp(transitions, temps_background, mgt_curve),
                 verwey_marker, color=verwey_color, markersize=verwey_size,
                 markeredgecolor='black', markeredgewidth=1, label=verwey_label)
    ax0.set_ylabel('M (Am$^2$/kg)')
    ax0.set_xlabel('T (K)')
    ax0.legend(loc='upper right')
    ax0.grid(True)
    ax0.ticklabel_format(axis='y', style='scientific', scilimits=(0,0))
    if plot_title is not None:
        ax0.set_title(plot_title)

    ax1.plot(dM_dT_df['T'], dM_dT_df['dM_dT'], marker=measurement_marker, markersize=markersize, color=measurement_color,
             label='measurement')
    ax1.plot(temps_dM_dT_background, dM_dT_polyfit, marker=background_fit_marker, markersize=markersize, color=background_fit_color,
             label='background fit'+ ' (r$^2$ = ' + str(round(r_squared,3)) + ')' )
    ax1.plot(temps_dM_dT_background, mgt_dM_dT, marker=magnetite_marker, markersize=markersize, color=magnetite_color,
             label='magnetite (background fit minus measurement)')
    if len(transitions):
        ax1.plot(transitions, np.interp(transitions, temps_dM_dT_background, mgt_dM_dT),
                 verwey_marker, color=verwey_color, markersize=verwey_size,
                 markeredgecolor='black', markeredgewidth=1, label=verwey_label)
    rectangle = patches.Rectangle((excluded_t_min, ax1.get_ylim()[0]), excluded_t_max - excluded_t_min,
                                  ax1.get_ylim()[1] - ax1.get_ylim()[0],
                                  linewidth=0, edgecolor=None, facecolor='gray',
                                  alpha=0.3)
    ax1.add_patch(rectangle)
    rect_legend_patch = patches.Patch(color='gray', alpha=0.3, label='excluded from background fit')
    handles, labels = ax1.get_legend_handles_labels()
    handles.append(rect_legend_patch)  # Add the rectangle legend patch
    ax1.legend(handles=handles, loc='lower right')
    ax1.set_ylabel('dM/dT (Am$^2$/kg/K)')
    ax1.set_xlabel('T (K)')
    ax1.grid(True)
    ax1.ticklabel_format(axis='y', style='scientific', scilimits=(0,0))
    if plot_title is not None:
        ax1.set_title(plot_title)


def verwey_estimate(temps, mags,
                    t_range_background_min=50,
                    t_range_background_max=250,
                    excluded_t_min=75,
                    excluded_t_max=150,
                    poly_deg=3,
                    plot_zero_crossing=False,
                    plot_title=None,
                    measurement_marker='o', measurement_color='FireBrick',
                    background_fit_marker='s', background_fit_color='Teal',
                    magnetite_marker='d', magnetite_color='RoyalBlue',
                    verwey_marker='*', verwey_color='Pink',
                    verwey_size=10,
                    markersize=3.5,
                    multiple_transitions=False,
                    min_prominence=0.08,
                    noise_prominence=4,
                    return_figure=False,
                    order=None):
    """
    Estimate the Verwey transition temperature and remanence loss of magnetite from MPMS data.
    Plots the magnetization data, background fit, and resulting magnetite curve, and
    optionally the zero-crossing.

    By default the estimate is the zero crossing of the second derivative at the maximum
    of the background-subtracted dM/dT. With multiple_transitions=True, every peak of the
    background-subtracted dM/dT between excluded_t_min and excluded_t_max that meets
    min_prominence and noise_prominence is returned (see calc_verwey_transitions), so that a sample with more
    than one Verwey transition (e.g. a double Verwey) is not reduced to its largest peak.

    Parameters
    ----------
    temps : pd.Series
        Series representing the temperatures at which magnetization measurements were taken.
    mags : pd.Series
        Series representing the magnetization measurements.
    t_range_background_min : int or float, optional
        Minimum temperature for the background fitting range. Default is 50.
    t_range_background_max : int or float, optional
        Maximum temperature for the background fitting range. Default is 250.
    excluded_t_min : int or float, optional
        Minimum temperature to exclude from the background fitting range. Default is 75.
    excluded_t_max : int or float, optional
        Maximum temperature to exclude from the background fitting range. Default is 150.
    poly_deg : int, optional
        Degree of the polynomial for background fitting. Default is 3.
    plot_zero_crossing : bool, optional
        If True, plots the zero-crossing of the second derivative. Default is False.
    plot_title : str, optional
        Title for the plot. Default is None.
    measurement_marker : str, optional
        Marker symbol for measurement data. Default is 'o'.
    measurement_color : str, optional
        Color for measurement data. Default is 'black'.
    background_fit_marker : str, optional
        Marker symbol for background fit data. Default is 's'.
    background_fit_color : str, optional
        Color for background fit data. Default is 'C1'.
    magnetite_marker : str, optional
        Marker symbol for magnetite data. Default is 'd'.
    magnetite_color : str, optional
        Color for magnetite data. Default is 'C0'.
    verwey_marker : str, optional
        Marker symbol used to denote the Verwey transition estimate on the plot. Default is '*'.
    verwey_color : str, optional
        Color of the marker representing the Verwey transition estimate. Default is 'Pink'.
    verwey_size : int, optional
        Size of the marker used for the Verwey transition estimate. Default is 10.
    markersize : float, optional
        Size of the markers. Default is 3.5.
    multiple_transitions : bool, optional
        If True, look for more than one transition within the interval excluded from
        the background fit and return a list of estimates. Default is False.
    min_prominence : float, optional
        With multiple_transitions=True, the smallest prominence of an additional peak,
        as a fraction of the height of the tallest peak in the excluded interval.
        Default is 0.08.
    noise_prominence : float, optional
        With multiple_transitions=True, the smallest prominence of an additional peak,
        as a multiple of the noise of the background-subtracted dM/dT outside the
        excluded interval. Default is 4.
    return_figure : bool, optional
        If True, also return the figure and its two axes, so that the plot can be
        customized. The figure of plot_zero_crossing is separate and is not returned.
        Default is False.

    Returns
    -------
    verwey_estimate : float or list of float
        Estimated Verwey transition temperature. With multiple_transitions=True, a
        list of transition temperatures (K), lowest first.
    remanence_loss : float
        Estimated remanence loss, integrated over the whole magnetite dM/dT curve
        (all transitions together).
    fig, (ax0, ax1) : matplotlib.figure.Figure and its Axes
        Only with return_figure=True: the figure, with the magnetization in ax0 and
        dM/dT in ax1.

    Examples
    --------
    >>> temps = pd.Series([10, 20, 30, 40, 50, 60, 70, 80, 90, 100])
    >>> mags = pd.Series([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
    >>> verwey_estimate(temps, mags)
    (75.0, 0.5)

    The curve must have been measured on warming (``order``: as in
    calc_verwey_estimate, which raises a ValueError otherwise).
    """
    fit = calc_verwey_estimate(temps, mags,
                    t_range_background_min=t_range_background_min,
                    t_range_background_max=t_range_background_max,
                    excluded_t_min=excluded_t_min,
                    excluded_t_max=excluded_t_max,
                    poly_deg=poly_deg,
                    order=order)
    verwey_estimate, remanence_loss = fit[1], fit[2]
    temps_dM_dT_background, mgt_dM_dT = fit[5], fit[6]

    if multiple_transitions:
        peak_indices = _verwey_peak_indices(temps_dM_dT_background, mgt_dM_dT,
                                            excluded_t_min, excluded_t_max,
                                            min_prominence, noise_prominence)
        crossings = [calc_zero_crossing(temps_dM_dT_background, mgt_dM_dT, peak_index=i)
                     for i in peak_indices]
        crossings.sort(key=lambda crossing: crossing[-1])
        transitions = [float(crossing[-1]) for crossing in crossings]
    else:
        transitions = [verwey_estimate]

    fig = plt.figure(figsize=(12,5))
    fig.canvas.header_visible = False
    ax0 = fig.add_subplot(1,2,1)
    ax1 = fig.add_subplot(1,2,2)
    _plot_verwey_fit(ax0, ax1, temps, mags, fit, transitions,
                     excluded_t_min, excluded_t_max, plot_title=plot_title,
                     measurement_marker=measurement_marker, measurement_color=measurement_color,
                     background_fit_marker=background_fit_marker, background_fit_color=background_fit_color,
                     magnetite_marker=magnetite_marker, magnetite_color=magnetite_color,
                     verwey_marker=verwey_marker, verwey_color=verwey_color,
                     verwey_size=verwey_size, markersize=markersize)

    if plot_zero_crossing:
        if multiple_transitions:
            d2M_dT2 = thermomag_derivative(temps_dM_dT_background, mgt_dM_dT)
            _plot_zero_crossings(d2M_dT2, [crossing[1:] for crossing in crossings],
                                 verwey_marker=verwey_marker, verwey_color=verwey_color,
                                 verwey_size=verwey_size)
        else:
            zero_crossing(temps_dM_dT_background, mgt_dM_dT, make_plot=True,
                          verwey_marker=verwey_marker, verwey_color=verwey_color,
                          verwey_size=verwey_size)

    estimate = transitions if multiple_transitions else verwey_estimate
    if return_figure:
        return estimate, remanence_loss, fig, (ax0, ax1)
    return estimate, remanence_loss


def verwey_estimate_interactive(measurements, specimen, method, figsize=(11, 5)):
    """
    Create an interactive widget for estimating the Verwey transition temperature from low temperature remanence measurements.

    This function displays interactive sliders and controls for adjusting background fitting parameters
    and temperature ranges, allowing the user to visually estimate the Verwey transition temperature (T_v)
    for a selected specimen and measurement method. The function updates plots in real-time according to user input,
    enabling exploration of parameter effects on the calculated transition.

    Parameters
    ----------
    measurements : pandas.DataFrame
        low temperature remanence measurement data containing temperature and magnetization columns for multiple specimens.
    specimen : str or ipywidgets.Dropdown
        Specimen to analyze, given either as a plain specimen name or as a
        selection widget (e.g. from
        ``verwey_specimen_method_selection_interactive``); for a widget the
        current ``.value`` is read when this function runs, so rerun the cell
        after changing the dropdown.
    method : str or ipywidgets.Dropdown
        Measurement method ('LP-FC' or 'LP-ZFC'), as a plain string or a
        selection widget.
    figsize : tuple of (float, float), optional
        Size of the matplotlib figure, by default (11, 5).

    Notes
    -----
    - The function uses `ipywidgets` for interactive controls and `matplotlib` for visualization.
    - The background fit and excluded temperature ranges can be adjusted using sliders.
    - The polynomial degree of the background fit is also adjustable.
    - A checkbox looks for more than one transition within the excluded range, keeping
      peaks whose prominence meets the minimum relative prominence slider and
      the noise floor (see `calc_verwey_transitions`).
    - A reset button restores the default slider values.
    - The function relies on supporting functions such as `extract_mpms_data_dc`, `thermomag_derivative`, and `calc_verwey_estimate`.

    Returns
    -------
    None
        This function is intended for use in Jupyter notebooks or environments that support interactive widgets and inline plotting.
        It displays interactive sliders and plots but does not return a value.

    Examples
    --------
    >>> verwey_estimate_interactive(measurements_df, specimen_dropdown, method_dropdown)
    >>> verwey_estimate_interactive(measurements_df, 'NED2-8c', 'LP-FC')
    Displays an interactive interface for estimating the Verwey transition temperature.
    """
    _check_ipywidgets()
    selected_specimen_name = _widget_value(specimen)
    selected_method = _widget_value(method)

    if selected_method not in ('LP-FC', 'LP-ZFC'):
        raise ValueError(f"method must be 'LP-FC' or 'LP-ZFC', not {selected_method!r}: Verwey estimates use FC "
                         "and ZFC remanence curves measured on warming, not RTSIRM cycling curves")
    fc_data, zfc_data, rtsirm_cool_data, rtsirm_warm_data = extract_mpms_data_dc(measurements, selected_specimen_name)
    if selected_method == 'LP-FC':
        temps = fc_data['meas_temp']
        mags = fc_data[mpms_magnetization_column(fc_data)]
        order = mpms_measurement_order(fc_data)
    elif selected_method == 'LP-ZFC':
        temps = zfc_data['meas_temp']
        mags = zfc_data[mpms_magnetization_column(zfc_data)]
        order = mpms_measurement_order(zfc_data)
    temps.reset_index(drop=True, inplace=True)
    mags.reset_index(drop=True, inplace=True)
    dM_dT_df = thermomag_derivative(temps, mags)
    temps_dM_dT = dM_dT_df['T']

    # Determine a fixed width for the descriptions to align the sliders
    description_width = '250px'  # Adjust this based on the longest description
    slider_total_width = '600px'  # Total width of the slider widget including the description

    description_style = {'description_width': description_width}
    slider_layout = widgets.Layout(width=slider_total_width)  # Set the total width of the slider widget

    # Update sliders to use IntRangeSlider
    background_temp_range_slider = IntRangeSlider(
        value=[60, 250], min=0, max=300, step=1,
        description='Background Temperature Range (K):',
        layout=slider_layout, style=description_style
    )

    excluded_temp_range_slider = IntRangeSlider(
        value=[75, 150], min=0, max=300, step=1,
        description='Excluded Temperature Range (K):',
        layout=slider_layout, style=description_style
    )

    poly_deg_slider = IntSlider(
        value=3, min=1, max=5, step=1,
        description='Background Fit Polynomial Degree:',
        layout=slider_layout, style=description_style
    )

    multiple_transitions_checkbox = Checkbox(
        value=False, description='Find multiple transitions',
        indent=False
    )

    min_prominence_slider = FloatSlider(
        value=0.08, min=0.01, max=1.0, step=0.01,
        description='Minimum Relative Prominence:',
        disabled=True,
        layout=slider_layout, style=description_style
    )

    # Function to reset sliders to initial values
    def reset_sliders(b):
        background_temp_range_slider.value = (60, 250)
        excluded_temp_range_slider.value = (75, 150)
        poly_deg_slider.value = 3
        multiple_transitions_checkbox.value = False
        min_prominence_slider.value = 0.08

    # Create reset button
    reset_button = widgets.Button(description="Reset to Default Values", layout=widgets.Layout(width='200px'))
    reset_button.on_click(reset_sliders)
    
    # title_label = widgets.Label(value='Adjust Parameters for ' + selected_specimen_name + ' ' + selected_method + ' fit')

    # Add the reset button to the UI
    ui = widgets.VBox([ 
        # title_label,
        background_temp_range_slider, 
        excluded_temp_range_slider, 
        poly_deg_slider,
        multiple_transitions_checkbox,
        min_prominence_slider,
        reset_button
    ])

    display(ui)

    fig, ax = plt.subplots(ncols=2, nrows=1, figsize=figsize)
    fig.canvas.header_visible = False

    def update_plot(*args):
        ax0, ax1 = ax
        ax0.clear()
        ax1.clear()
        # get values from sliders
        t_range_background_min = background_temp_range_slider.value[0]
        t_range_background_max = background_temp_range_slider.value[1]
        excluded_t_min = excluded_temp_range_slider.value[0]
        excluded_t_max = excluded_temp_range_slider.value[1]
        poly_deg = poly_deg_slider.value
        multiple_transitions = multiple_transitions_checkbox.value
        min_prominence_slider.disabled = not multiple_transitions

        # recalculate verwey estimate
        fit = calc_verwey_estimate(temps, mags,
                    t_range_background_min=t_range_background_min,
                    t_range_background_max=t_range_background_max,
                    excluded_t_min=excluded_t_min,
                    excluded_t_max=excluded_t_max,
                    poly_deg=poly_deg,
                    order=order)
        if multiple_transitions:
            transitions = calc_verwey_transitions(fit[5], fit[6],
                                                  excluded_t_min=excluded_t_min,
                                                  excluded_t_max=excluded_t_max,
                                                  min_prominence=min_prominence_slider.value)
        else:
            transitions = [fit[1]]
        _plot_verwey_fit(ax0, ax1, temps, mags, fit, transitions,
                         excluded_t_min, excluded_t_max)


    # Attach observers
    background_temp_range_slider.observe(update_plot, names='value')
    excluded_temp_range_slider.observe(update_plot, names='value')
    poly_deg_slider.observe(update_plot, names='value')
    multiple_transitions_checkbox.observe(update_plot, names='value')
    min_prominence_slider.observe(update_plot, names='value')
    reset_button.on_click(update_plot)

    update_plot()


def verwey_specimen_method_selection_interactive(measurements):
    """
    Creates and displays dropdown widgets for selecting a specimen and the corresponding
    available method codes (specifically 'LP-FC' and 'LP-ZFC') from a given DataFrame of measurements.
    This function filters the measurements to include only those with desired method codes,
    dynamically updates the method dropdown based on the selected specimen, and organizes
    the dropdowns vertically in the UI.

    Parameters:
        measurements (pd.DataFrame): The DataFrame containing measurement data with columns
                                     'specimen' and 'method_codes'. It is expected to have
                                     at least these two columns where 'specimen' identifies
                                     the specimen name and 'method_codes' contains the method
                                     codes associated with each measurement.

    Returns:
        tuple: A tuple containing the specimen dropdown widget (`ipywidgets.Dropdown`)
               and the method dropdown widget (`ipywidgets.Dropdown`). The specimen dropdown
               allows for the selection of a specimen, and the method dropdown updates to
               display only the methods available for the selected specimen. The initial
               selection in the specimen dropdown is set to the first specimen option.

    Note:
        The method dropdown is initially populated based on the methods available for the
        first selected specimen. The available methods are specifically filtered for 'LP-FC'
        and 'LP-ZFC' codes.
    """
    _check_ipywidgets()
    # Filter to get specimens with desired method codes
    experiments = make_experiment_df(measurements)
    filtered_experiments = experiments[experiments['method_codes'].isin(['LP-FC', 'LP-ZFC'])]
    specimen_options = filtered_experiments['specimen'].unique().tolist()

    selected_specimen_name = specimen_options[0]  # Example initial selection

    # Dropdown for specimen selection
    specimen_dropdown = widgets.Dropdown(
        options=specimen_options,
        description='Specimen:',
        value=selected_specimen_name
    )

    # Method dropdown initialized with placeholder options
    method_dropdown = widgets.Dropdown(
        description='Method:',
    )

    # Function to update method options based on selected specimen
    def update_method_options(change):
        selected_specimen = change['new']
        # Filter experiments to get methods available for the selected specimen
        available_methods = filtered_experiments[filtered_experiments['specimen'] == selected_specimen]['method_codes'].unique().tolist()
        # Update method dropdown options and reset its value
        method_dropdown.options = available_methods
        if available_methods:
            method_dropdown.value = available_methods[0]
        else:
            method_dropdown.value = None

    # Register the update function with specimen dropdown
    specimen_dropdown.observe(update_method_options, names='value')

    # Initially populate method dropdown based on the first selected specimen
    update_method_options({'new': selected_specimen_name})

    # Creating a UI layout using VBox to organize the dropdowns vertically
    ui_layout = widgets.VBox([specimen_dropdown, method_dropdown])

    # Display the UI layout
    display(ui_layout)
    
    return specimen_dropdown, method_dropdown


def verwey_estimate_multiple_specimens(specimens_with_params, measurements):
    """
    Analyze Verwey transitions for a list of specimens with unique parameters.
    
    This function uses either field-cooled (FC) or zero-field cooled (ZFC) data depending on the 
    method_codes provided in each specimen's parameters. If "LP-FC" is found in the colon-delimited 
    method_codes, FC data is used; if "LP-ZFC" is found, ZFC data is used.
    
    Parameters
    ----------
    specimens_with_params : list of dict
        List of specimen dictionaries. Each dictionary should contain:
            - 'specimen_name' : str
              The name of the specimen.
            - 'params' : dict
              Dictionary containing:
                - 't_range_background_min' : int or float
                - 't_range_background_max' : int or float
                - 'excluded_t_min' : int or float
                - 'excluded_t_max' : int or float
                - 'poly_deg' : int
                - 'method_codes' : str
                  Colon-delimited string that must include either "LP-FC" or "LP-ZFC".
    
    measurements : object
        Measurements dataframe in MagIC format.
    
    Returns
    -------
    pd.DataFrame
        DataFrame containing the Verwey transition estimates and the input parameters for each specimen.
        Columns include:
            - 'specimen'
            - 'critical_temp'
            - 'critical_temp_type'
            - 'remanence_loss'
        plus the additional parameters from the input.
    
    Raises
    ------
    ValueError
        If neither "LP-FC" nor "LP-ZFC" is found in the method_codes for a specimen.
    Exception
        Propagates exceptions raised during data extraction or analysis.
    """
    verwey_estimates_and_params = []

    # Process each specimen with its unique parameters
    for specimen in specimens_with_params:
        specimen_name = specimen['specimen_name']
        params = specimen['params']
        
        # Extract method codes and determine whether to use FC or ZFC data
        method_codes = params.get('method_codes', '')
        codes = method_codes.split(':')
        
        # Extract the measurement data for the specimen
        fc_data, zfc_data, rtsirm_cool_data, rtsirm_warm_data = extract_mpms_data_dc(measurements, specimen_name)
        
        if "LP-CW-SIRM" in codes:
            raise ValueError(f"Specimen {specimen_name}: Verwey estimates use FC and ZFC remanence curves "
                             f"measured on warming, not RTSIRM cycling curves ({method_codes}).")
        if "LP-FC" in codes:
            data = fc_data
        elif "LP-ZFC" in codes:
            data = zfc_data
        else:
            raise ValueError(f"Specimen {specimen_name} does not have a valid method code ('LP-FC' or 'LP-ZFC').")
        
        temps = data['meas_temp']
        mags = data[mpms_magnetization_column(data)]
        
        # Estimate Verwey transition using selected data
        vt_estimate, rem_loss = verwey_estimate(
            temps,
            mags,
            order=mpms_measurement_order(data),
            t_range_background_min=params['t_range_background_min'],
            t_range_background_max=params['t_range_background_max'],
            excluded_t_min=params['excluded_t_min'],
            excluded_t_max=params['excluded_t_max'],
            poly_deg=params['poly_deg'],
            plot_title=specimen_name
        )
        
        record = {
            'specimen': specimen_name,
            'critical_temp': vt_estimate,
            'critical_temp_type': 'Verwey',
            'remanence_loss': rem_loss
        }
        record.update(params)
        verwey_estimates_and_params.append(record)
    
    return pd.DataFrame(verwey_estimates_and_params)


def thermomag_derivative(temps, mags, drop_first=False, drop_last=False):
    """
    Calculates the derivative of magnetization with respect to temperature and optionally
    drops the data corresponding to the highest and/or lowest temperature.

    Parameters:
        temps (pd.Series): A pandas Series representing the temperatures at which
                           magnetization measurements were taken.
        mags (pd.Series): A pandas Series representing the magnetization measurements.
        drop_last (bool): Optional; whether to drop the last row from the resulting
                          DataFrame. Defaults to False. Useful when there is an
                          artifact associated with the end of the experiment.
        drop_first (bool): Optional; whether to drop the first row from the resulting
                           DataFrame. Defaults to False. Useful when there is an
                          artifact associated with the start of the experiment.

    Returns:
        pd.DataFrame: A pandas DataFrame with two columns:
                      'T' - Midpoint temperatures for each temperature interval.
                      'dM_dT' - The derivative of magnetization with respect to temperature.
                      If drop_last is True, the last temperature point is excluded.
                      If drop_first is True, the first temperature point is excluded.
    """
    temps = temps.reset_index(drop=True)
    mags = mags.reset_index(drop=True)
    
    dT = temps.diff()
    dM = mags.diff()
    dM_dT = dM / dT
    dM_dT_real = dM_dT[1:]
    dM_dT_real.reset_index(drop=True, inplace=True)

    temps_dM_dT = [temps[n] + dT[n + 1] / 2 for n in range(len(temps) - 1)]
    temps_dM_dT = pd.Series(temps_dM_dT)

    dM_dT_df = pd.DataFrame({'T': temps_dM_dT, 'dM_dT': dM_dT_real})

    # Drop the last row if specified
    if drop_last:
        dM_dT_df = dM_dT_df[:-1].reset_index(drop=True)
    
    # Drop the first row if specified
    if drop_first:
        dM_dT_df = dM_dT_df[1:].reset_index(drop=True)
    
    return dM_dT_df


def calc_zero_crossing(dM_dT_temps, dM_dT, peak_index=None):
    """
    Calculate the temperature at which the second derivative of magnetization with respect to
    temperature crosses zero. This value provides an estimate of the peak of the derivative
    curve that is more precise than the maximum value.

    The function computes the second derivative of magnetization (dM/dT) with respect to
    temperature, identifies the nearest points around the maximum value of the derivative,
    and then calculates the temperature at which this second derivative crosses zero using
    linear interpolation.

    Parameters:
        dM_dT_temps (pd.Series): A pandas Series representing temperatures corresponding to
                                 the first derivation of magnetization with respect to temperature.
        dM_dT (pd.Series): A pandas Series representing the first derivative of
                           magnetization with respect to temperature.
        peak_index (int, optional): Position of the dM/dT peak to refine. Defaults to None,
                                    which refines the maximum of dM/dT.
    Returns:
        tuple: The second derivative (pd.DataFrame with columns 'T' and 'dM_dT'), the
               temperatures and values of the second derivative on either side of the
               peak, and the estimated temperature at which the second derivative
               crosses zero (last element).

    Note:
        The function assumes that the input series `dM_dT_temps` and `dM_dT` are related to
        each other and are of equal length.
    """
    if peak_index is None:
        max_dM_dT_temp = dM_dT_temps[dM_dT.idxmax()]
    else:
        max_dM_dT_temp = dM_dT_temps.iloc[peak_index]
    
    d2M_dT2 = thermomag_derivative(dM_dT_temps, dM_dT)
    d2M_dT2_T_array = d2M_dT2['T'].to_numpy()
    max_index = np.searchsorted(d2M_dT2_T_array, max_dM_dT_temp)
    # a maximum at either end of the range (no interior peak, i.e. no transition)
    # is bracketed by the end pair rather than wrapping around to index -1
    max_index = int(np.clip(max_index, 1, len(d2M_dT2_T_array) - 1))

    d2M_dT2_T_before = d2M_dT2['T'][max_index-1]
    d2M_dT2_before = d2M_dT2['dM_dT'][max_index-1]
    d2M_dT2_T_after = d2M_dT2['T'][max_index]
    d2M_dT2_after = d2M_dT2['dM_dT'][max_index]

    zero_cross_temp = d2M_dT2_T_before + ((d2M_dT2_T_after - d2M_dT2_T_before) / (d2M_dT2_after - d2M_dT2_before)) * (0 - d2M_dT2_before)

    return d2M_dT2, d2M_dT2_T_before, d2M_dT2_before, d2M_dT2_T_after, d2M_dT2_after, zero_cross_temp

def zero_crossing(dM_dT_temps, dM_dT, make_plot=False, xlim=None,
                  verwey_marker='*', verwey_color='Pink',
                  verwey_size=10,):
    """
    Calculate the temperature at which the second derivative of magnetization with respect to 
    temperature crosses zero. This value provides an estimate of the peak of the derivative 
    curve that is more precise than the maximum value.

    The function computes the second derivative of magnetization (dM/dT) with respect to 
    temperature, identifies the nearest points around the maximum value of the derivative, 
    and then calculates the temperature at which this second derivative crosses zero using 
    linear interpolation.

    Parameters:
        dM_dT_temps (pd.Series): A pandas Series representing temperatures corresponding to
                                 the first derivation of magnetization with respect to temperature.
        dM_dT (pd.Series): A pandas Series representing the first derivative of 
                           magnetization with respect to temperature.
        make_plot (bool, optional): If True, a plot will be generated. Defaults to False.
        xlim (tuple, optional): A tuple specifying the x-axis limits for the plot. Defaults to None.
        verwey_marker : str, optional
            Marker symbol used to denote the Verwey transition estimate on the plot. Default is '*'.
        verwey_color : str, optional
            Color of the marker representing the Verwey transition estimate. Default is 'Pink'.
        verwey_size : int, optional
            Size of the marker used for the Verwey transition estimate. Default is 10.

    Returns:
        float: The estimated temperature at which the second derivative of magnetization 
               with respect to temperature crosses zero.

    Note:
        The function assumes that the input series `dM_dT_temps` and `dM_dT` are related to 
        each other and are of equal length.
    """    
    
    crossing = calc_zero_crossing(dM_dT_temps, dM_dT)

    if make_plot:
        _plot_zero_crossings(crossing[0], [crossing[1:]], xlim=xlim,
                             verwey_marker=verwey_marker, verwey_color=verwey_color,
                             verwey_size=verwey_size)

    return crossing[-1]


def _plot_zero_crossings(d2M_dT2, crossings, xlim=None,
                         verwey_marker='*', verwey_color='Pink', verwey_size=10):
    """
    Plot the second derivative of magnetization with one or more zero crossings.

    Parameters:
        d2M_dT2 (pd.DataFrame): Second derivative, with columns 'T' and 'dM_dT', as
                                returned first by calc_zero_crossing.
        crossings (list of tuple): For each crossing, the remaining elements returned by
                                   calc_zero_crossing: (T_before, d2M_dT2_before, T_after,
                                   d2M_dT2_after, zero_cross_temp).
        xlim (tuple, optional): x-axis limits.
        verwey_marker, verwey_color, verwey_size: Style of the zero-crossing markers.
    """
    fig = plt.figure(figsize=(12,4))
    ax0 = fig.add_subplot(1,1,1)
    ax0.plot(d2M_dT2['T'], d2M_dT2['dM_dT'], '.-', color='purple', label='magnetite (background fit minus measurement)')
    for T_before, d2_before, T_after, d2_after, zero_cross_temp in crossings:
        ax0.plot(T_before, d2_before, marker='o', markerfacecolor='none', markeredgecolor='red')
        ax0.plot(T_after, d2_after, marker='o', markerfacecolor='none', markeredgecolor='red')
        ax0.plot(zero_cross_temp, 0, verwey_marker, color=verwey_color, markersize=verwey_size, markeredgecolor='black')
        label = f'{zero_cross_temp:.1f} K'
        ax0.text(zero_cross_temp+2, 0, label, color='black',
                verticalalignment='center', horizontalalignment='left',
                bbox=dict(facecolor='white', alpha=0.7, edgecolor='none'))
    ax0.set_ylabel('d$^2$M/dT$^2$')
    ax0.set_xlabel('T (K)')
    ax0.grid(True)
    ax0.ticklabel_format(axis='y', style='scientific', scilimits=(0,0))
    if xlim is not None:
        ax0.set_xlim(xlim)
    plt.show()


def calc_goethite_removal(rtsirm_warm_data, rtsirm_cool_data, t_min=150, t_max=290, poly_deg=2,
                          magnetization_column=None):
    """
    Model the goethite contribution to RTSIRM warming and cooling curves and remove it.

    A polynomial is fitted to the RTSIRM warming curve between ``t_min`` and ``t_max``,
    where the remanence change is taken to be goethite's alone, and the fit is
    subtracted from both the warming and the cooling curve. Derivatives of the
    original and corrected curves are returned for judging the removal.

    The fit holds the remanence of every phase in the fit range (a constant) as
    well as the reversible change, so the corrected curves are relative to that
    level: they isolate the shape of the transitions (e.g. Verwey, Morin), not
    the remanence left without goethite. The goethite quantity the fit gives is
    the reversible remanence gained on cooling from the warmest to the coldest
    point of the warming curve, fit(T_cold) - fit(T_warm) ('reversible_change'),
    which the fraction 'reversible_fraction' compares with the remanence measured
    at T_cold. The remanence goethite (or another phase without a low-temperature
    transition) carries at room temperature is part of the constant and is not
    separable this way.

    Parameters:
        rtsirm_warm_data (pd.DataFrame): 'meas_temp' and a magnetization of the RTSIRM warming curve.
        rtsirm_cool_data (pd.DataFrame): 'meas_temp' and a magnetization of the RTSIRM cooling curve.
        t_min (float, optional): Lower bound of the goethite fit range (K). Default is 150.
        t_max (float, optional): Upper bound of the goethite fit range (K). Default is 290.
        poly_deg (int, optional): Degree of the polynomial fitted to the warming curve. Default is 2.
        magnetization_column (str, optional): The magnetization column; None (default) takes the
            first of magn_mass, magn_moment and magn_volume the data give (mpms_magnetization_column).

    Returns:
        dict: with the keys
            'warm_temps', 'warm_mags', 'cool_temps', 'cool_mags' (pd.Series): the input curves, reindexed;
            'fit' (np.poly1d): the goethite polynomial;
            'warm_fit', 'cool_fit' (np.ndarray): the polynomial evaluated at each curve's temperatures;
            'warm_corrected', 'cool_corrected' (pd.Series): the curves with the fit subtracted;
            'warm_derivative', 'cool_derivative', 'warm_corrected_derivative', 'cool_corrected_derivative'
                (pd.DataFrame): dM/dT of each (``thermomag_derivative``, dropping the end point of each
                sequence that the temperature step does not define);
            'magnetization_column' (str): the column read;
            'T_cold', 'T_warm' (float): the coldest and warmest temperatures of the warming curve;
            'reversible_change' (float): fit(T_cold) - fit(T_warm), the reversible remanence the fit
                attributes to goethite between them;
            'reversible_fraction' (float): reversible_change over the remanence measured at T_cold.

    Raises:
        ValueError: when fewer than ``poly_deg + 1`` warming points fall inside the fit range.
    """
    col = magnetization_column or mpms_magnetization_column(rtsirm_warm_data, rtsirm_cool_data)
    warm_temps = rtsirm_warm_data['meas_temp'].reset_index(drop=True).astype(float)
    warm_mags = rtsirm_warm_data[col].reset_index(drop=True).astype(float)
    cool_temps = rtsirm_cool_data['meas_temp'].reset_index(drop=True).astype(float)
    cool_mags = rtsirm_cool_data[col].reset_index(drop=True).astype(float)

    in_range = (warm_temps > float(t_min)) & (warm_temps < float(t_max))
    if in_range.sum() < poly_deg + 1:
        raise ValueError(f"{int(in_range.sum())} warming points between {t_min} and {t_max} K cannot fit a "
                         f"degree-{poly_deg} polynomial")
    fit = np.poly1d(np.polyfit(warm_temps[in_range], warm_mags[in_range], poly_deg))
    warm_fit = fit(warm_temps)
    cool_fit = fit(cool_temps)
    warm_corrected = warm_mags - warm_fit
    cool_corrected = cool_mags - cool_fit
    cold, warm = int(warm_temps.idxmin()), int(warm_temps.idxmax())
    reversible_change = float(warm_fit[cold] - warm_fit[warm])
    measured_cold = float(warm_mags[cold])

    return {
        'magnetization_column': col,
        'T_cold': float(warm_temps[cold]), 'T_warm': float(warm_temps[warm]),
        'reversible_change': reversible_change,
        'reversible_fraction': reversible_change / measured_cold if measured_cold else np.nan,
        'warm_temps': warm_temps, 'warm_mags': warm_mags, 'cool_temps': cool_temps, 'cool_mags': cool_mags,
        'fit': fit, 'warm_fit': warm_fit, 'cool_fit': cool_fit,
        'warm_corrected': warm_corrected, 'cool_corrected': cool_corrected,
        'cool_derivative': thermomag_derivative(cool_temps, cool_mags, drop_first=True),
        'warm_derivative': thermomag_derivative(warm_temps, warm_mags, drop_last=True),
        'cool_corrected_derivative': thermomag_derivative(cool_temps, cool_corrected, drop_first=True),
        'warm_corrected_derivative': thermomag_derivative(warm_temps, warm_corrected, drop_last=True),
    }


def goethite_removal(rtsirm_warm_data, 
                     rtsirm_cool_data,
                     t_min=150, t_max=290, poly_deg=2,
                     rtsirm_cool_color='#17becf', rtsirm_warm_color='#d62728',
                     symbol_size=4, return_data=False, show_plot=True, return_figure=False,
                     magnetization_column=None):
    """
    Analyzes and visualizes the removal of goethite signal from Room Temperature Saturation
    Isothermal Remanent Magnetization (RTSIRM) warming and cooling data. The function fits
    a polynomial to the RTSRIM warming curve between specified temperature bounds to model
    the goethite contribution, then subtracts this fit from the original data. The corrected
    and uncorrected magnetizations are plotted, along with their derivatives, to assess the
    effect of goethite removal. The numbers come from ``calc_goethite_removal``.

    Parameters:
        rtsirm_warm_data (pd.DataFrame): DataFrame containing 'meas_temp' and a magnetization column
                                         for RTSIRM warming data.
        rtsirm_cool_data (pd.DataFrame): DataFrame containing 'meas_temp' and a magnetization column
                                         for RTSIRM cooling data.
        t_min (int, optional): Minimum temperature for polynomial fitting. Default is 150.
        t_max (int, optional): Maximum temperature for polynomial fitting. Default is 290.
        poly_deg (int, optional): Degree of the polynomial to fit. Default is 2.
        rtsirm_cool_color (str, optional): Color code for plotting cooling data. Default is '#17becf'.
        rtsirm_warm_color (str, optional): Color code for plotting warming data. Default is '#d62728'.
        symbol_size (int, optional): Size of the markers in the plots. Default is 4.
        return_data (bool, optional): If True, returns the corrected magnetization data for both
                                      warming and cooling. Default is False.
        show_plot (bool, optional): If True, calls ``plt.show()``. Default is True.
        return_figure (bool, optional): If True, the matplotlib figure is returned (first, when
                                        ``return_data`` is also set). Default is False.
        magnetization_column (str, optional): The magnetization column; None (default) takes the
                                        first of magn_mass, magn_moment and magn_volume the data give.

    Returns:
        Tuple[pd.DataFrame, pd.DataFrame]: Only if return_data is True. Two DataFrames with
                                           'meas_temp' and 'corrected_' + col for the warming
                                           and cooling sequences, respectively.
    """
    r = calc_goethite_removal(rtsirm_warm_data, rtsirm_cool_data, t_min=t_min, t_max=t_max, poly_deg=poly_deg,
                              magnetization_column=magnetization_column)
    col, unit = r['magnetization_column'], MPMS_MAGNETIZATION_UNITS.get(r['magnetization_column'], '')
    rtsirm_warm_temps, rtsirm_warm_mags = r['warm_temps'], r['warm_mags']
    rtsirm_cool_temps, rtsirm_cool_mags = r['cool_temps'], r['cool_mags']
    rtsirm_warm_mags_corrected, rtsirm_cool_mags_corrected = r['warm_corrected'], r['cool_corrected']

    fig, axs = plt.subplots(nrows=2, ncols=2, figsize=(12, 8))
    
    axs[0, 0].plot(rtsirm_warm_temps, rtsirm_warm_mags, color=rtsirm_warm_color, 
                   marker='o', linestyle='-', markersize=symbol_size, label='RTSIRM Warming')
    axs[0, 0].plot(rtsirm_cool_temps, rtsirm_cool_mags, color=rtsirm_cool_color, 
                   marker='o', linestyle='-', markersize=symbol_size, label='RTSIRM Cooling')
    axs[0, 0].plot(rtsirm_warm_temps, r['warm_fit'], color=rtsirm_warm_color, 
                   linestyle='--', label='goethite fit')
    axs[0, 1].plot(rtsirm_warm_temps, rtsirm_warm_mags_corrected, color=rtsirm_warm_color, 
                   marker='s', linestyle='-', markersize=symbol_size, label='RTSIRM Warming (goethite removed)')
    axs[0, 1].plot(rtsirm_cool_temps, rtsirm_cool_mags_corrected, color=rtsirm_cool_color, 
                   marker='s', linestyle='-', markersize=symbol_size, label='RTSIRM Cooling (goethite removed)')
    
    ax0 = axs[0, 0] 
    rectangle = patches.Rectangle((t_min, ax0.get_ylim()[0]), t_max - t_min, 
                            ax0.get_ylim()[1] - ax0.get_ylim()[0], 
                            linewidth=0, edgecolor=None, facecolor='gray', 
                            alpha=0.3, label='goethite fit range')
    ax0.add_patch(rectangle)
    
    for ax in axs[0, :]:
        ax.set_xlabel("Temperature (K)")
        ax.set_ylabel(f"Magnetization ({unit})" if unit else "Magnetization")
        ax.legend()
        ax.grid(True)
        ax.set_xlim(0, 300)

    axs[1, 0].plot(r['cool_derivative']['T'], r['cool_derivative']['dM_dT'], 
                   marker='o', linestyle='-', color=rtsirm_cool_color, markersize=symbol_size, label='RTSIRM Cooling Derivative')
    axs[1, 0].plot(r['warm_derivative']['T'], r['warm_derivative']['dM_dT'], 
                   marker='o', linestyle='-', color=rtsirm_warm_color, markersize=symbol_size, label='RTSIRM Warming Derivative')        
    axs[1, 1].plot(r['cool_corrected_derivative']['T'], r['cool_corrected_derivative']['dM_dT'], 
                   marker='s', linestyle='-', color=rtsirm_cool_color, markersize=symbol_size, label='RTSIRM Cooling Derivative\n(goethite removed)')
    axs[1, 1].plot(r['warm_corrected_derivative']['T'], r['warm_corrected_derivative']['dM_dT'], 
                   marker='s', linestyle='-', color=rtsirm_warm_color, markersize=symbol_size, label='RTSIRM Warming Derivative\n(goethite removed)')  
    for ax in axs[1, :]:
        ax.set_xlabel("Temperature (K)")
        ax.set_ylabel(f"dM/dT ({unit}/K)" if unit else "dM/dT")
        ax.legend()
        ax.grid(True)
        ax.set_xlim(0, 300)

    fig.tight_layout()
    if show_plot:
        plt.show()

    out = []
    if return_figure:
        out.append(fig)
    if return_data:
        out.append(pd.DataFrame({'meas_temp': rtsirm_warm_temps, 'corrected_' + col: rtsirm_warm_mags_corrected}))
        out.append(pd.DataFrame({'meas_temp': rtsirm_cool_temps, 'corrected_' + col: rtsirm_cool_mags_corrected}))
    if out:
        return out[0] if len(out) == 1 else tuple(out)
    
    
def goethite_removal_interactive(measurements, specimen):
    """
    Display an interactive widget for fitting and visualizing goethite removal from low temperature remanence data.

    This function creates an interactive interface that allows the user to select a specimen and adjust parameters
    (temperature range and polynomial degree) for fitting the goethite component in RTSIRM (Room Temperature Saturation Isothermal Remanent Magnetization) warming and cooling curves.
    The user can visually explore the effect of these parameters on the fit and resulting goethite removal, with real-time updated plots.

    Parameters
    ----------
    measurements : pandas.DataFrame
        Low temperature remanence measurement data containing temperature and magnetization information for multiple specimens.
    specimen : str or ipywidgets.Dropdown
        Specimen to analyze, given either as a plain specimen name or as a
        selection widget (e.g. from ``specimen_selection_interactive``); for
        a widget the current ``.value`` is read when this function runs, so
        rerun the cell after changing the dropdown.

    Notes
    -----
    - Uses `ipywidgets` for interactive controls and `matplotlib` for plotting.
    - The temperature range for the goethite fit and the polynomial degree of the fit can be adjusted via sliders.
    - A reset button allows restoration of default parameter values.
    - Supporting functions such as `extract_mpms_data_dc` and `goethite_removal` are required for this function to operate.
    - This function is intended to be used in a Jupyter notebook or similar interactive environment.

    Returns
    -------
    None
        The function displays interactive widgets and plots for goethite removal but does not return a value.

    Examples
    --------
    >>> goethite_removal_interactive(measurements_df, specimen_dropdown)
    >>> goethite_removal_interactive(measurements_df, 'A73-7-1350-4B-01a')
    Displays interactive sliders and plots for fitting goethite removal to the selected specimen's data.
    """
    _check_ipywidgets()
    selected_specimen_name = _widget_value(specimen)

    fc_data, zfc_data, rtsirm_cool_data, rtsirm_warm_data = extract_mpms_data_dc(measurements, selected_specimen_name)

    # Determine a fixed width for the descriptions to align the sliders
    description_width = '250px'  # Adjust this based on the longest description
    slider_total_width = '600px'  # Total width of the slider widget including the description

    description_style = {'description_width': description_width}
    slider_layout = widgets.Layout(width=slider_total_width)  # Set the total width of the slider widget

    # Update sliders to use IntRangeSlider
    temp_range_slider = widgets.IntRangeSlider(
        value=[150, 290], min=0, max=300, step=1,
        description='Geothite Fit Temperature Range (K):',
        layout=slider_layout, style=description_style
    )

    poly_deg_slider = widgets.IntSlider(
        value=2, min=1, max=3, step=1,
        description='Goethite Fit Polynomial Degree:',
        layout=slider_layout, style=description_style
    )

    # Function to reset sliders to initial values
    def reset_sliders(b):
        temp_range_slider.value = (150, 290)
        poly_deg_slider.value = 2

    # Create reset button
    reset_button = widgets.Button(description="Reset to Default Values", layout=widgets.Layout(width='200px'))
    reset_button.on_click(reset_sliders)
    
    title_label = widgets.Label(value='Adjust Parameters for ' + selected_specimen_name + ' ' + 'goethite' + ' fit')

    # Add the reset button to the UI
    ui = widgets.VBox([ 
        title_label,
        temp_range_slider, 
        poly_deg_slider,
        reset_button
    ])

    out = widgets.interactive_output(
        lambda temp_range, poly_deg: goethite_removal(
            rtsirm_warm_data, rtsirm_cool_data, 
            temp_range[0], temp_range[1],
            poly_deg
        ), {
            'temp_range': temp_range_slider,
            'poly_deg': poly_deg_slider,
        }
    )

    out.layout.height = '500px'

    display(ui, out)


def plot_mpms_ac(
        experiment,
        frequency=None,
        phase='in',
        figsize=(6, 6),
        interactive=False,
        return_figure=False,
        show_plot=True,
        legend_location='upper left'):
    """
    Plot AC susceptibility data from MPMS-X, optionally as interactive Bokeh.

    Parameters
    ----------
    experiment : pandas.DataFrame
        The experiment table from the MagIC contribution.
    frequency : float or None
        Frequency of AC measurement in Hz; None plots all frequencies.
    phase : {'in','out','both'}
        Which phase to plot.
    figsize : tuple of float
        Figure size for Matplotlib (width, height).
    interactive : bool
        If True, render with Bokeh for interactive exploration.
    return_figure : bool
        If True, return the figure object(s).
    show_plot : bool
        If True, display the plot.
    legend_location : str, default 'upper left'
        Location of the legend in Matplotlib terms.

    The susceptibility is the first of susc_chi_mass and susc_chi_volume the
    experiment gives (mpms_susceptibility_column), with its quadrature
    column (susc_chi_qdr_mass or susc_chi_qdr_volume) for the out-of-phase
    part. These columns, meas_temp and meas_freq are read as numbers (a
    table read as text works too).

    Returns
    -------
    fig, ax or (fig, axes) or Bokeh layout or None
    """
    bokeh_legend_location = _map_legend_location(legend_location)
    chi_column, chi_qdr_column, chi_unit = mpms_susceptibility_column(experiment)
    chi_label = f'χ ({chi_unit})'
    experiment = experiment.copy()
    for column in ('meas_temp', 'meas_freq', chi_column, chi_qdr_column):
        if column in experiment.columns:
            experiment[column] = pd.to_numeric(experiment[column], errors='coerce')

    if phase not in ['in', 'out', 'both']:
        raise ValueError('phase must be "in", "out", or "both"')
    freqs = ([frequency] if frequency is not None
             else experiment['meas_freq'].unique().tolist())
    if frequency is not None and frequency not in freqs:
        raise ValueError(f'frequency must be one of {freqs}')

    if interactive:
        _check_bokeh()
        tools = [
            HoverTool(tooltips=[('T', '@x'), ('χ', '@y')]),
            'pan,box_zoom,wheel_zoom,reset,save']
        n = len(freqs)
        # Category10 is only keyed for 3-10 entries; clamp and cycle so any
        # number of frequencies (including a single one) gets a color
        palette = Category10[min(max(n, 3), 10)]
        figs = []

        bokeh_height = int(figsize[1] * 96)

        if phase in ['in', 'out']:
            p = figure(
                title=f'AC χ ({phase} phase)',
                x_axis_label='Temperature (K)',
                y_axis_label=chi_label,
                tools=tools,
                sizing_mode='stretch_width',
                height=bokeh_height
            )
            p.xaxis.axis_label_text_font_style = "normal"
            p.yaxis.axis_label_text_font_style = "normal"
            for i, f in enumerate(freqs):
                d = experiment[experiment['meas_freq'] == f]
                col = chi_column if phase == 'in' else chi_qdr_column
                color = palette[i % len(palette)]
                p.line(
                    d['meas_temp'], d[col],
                    legend_label=f'{f} Hz',
                    line_width=2,
                    color=color)
                p.scatter(
                    d['meas_temp'], d[col],
                    size=6,
                    alpha=0.6,
                    fill_color=color,
                    line_color=color,
                    legend_label=f'{f} Hz')
            p.legend.location = bokeh_legend_location
            p.legend.click_policy = "hide"
            figs = [p]
        else:
            p1 = figure(
                title='AC χ in phase',
                x_axis_label='Temperature (K)',
                y_axis_label=chi_label,
                tools=tools,
                sizing_mode='stretch_width',
                height=bokeh_height
            )
            p2 = figure(
                title='AC χ out phase',
                x_axis_label='Temperature (K)',
                y_axis_label=chi_label,
                tools=tools,
                sizing_mode='stretch_width',
                height=bokeh_height
            )
            for p in (p1, p2):
                p.xaxis.axis_label_text_font_style = "normal"
                p.yaxis.axis_label_text_font_style = "normal"
            for i, f in enumerate(freqs):
                d = experiment[experiment['meas_freq'] == f]
                color = palette[i % len(palette)]
                p1.line(
                    d['meas_temp'], d[chi_column],
                    legend_label=f'{f} Hz',
                    line_width=2,
                    color=color)
                p1.scatter(
                    d['meas_temp'], d[chi_column],
                    size=6,
                    alpha=0.6,
                    fill_color=color,
                    line_color=color,
                    legend_label=f'{f} Hz')
                p2.line(
                    d['meas_temp'], d[chi_qdr_column],
                    legend_label=f'{f} Hz',
                    line_width=2,
                    color=color)
                p2.scatter(
                    d['meas_temp'], d[chi_qdr_column],
                    size=6,
                    alpha=0.6,
                    fill_color=color,
                    line_color=color,
                    legend_label=f'{f} Hz')
            p1.legend.location = bokeh_legend_location
            p2.legend.location = bokeh_legend_location
            p1.legend.click_policy = p2.legend.click_policy = "hide"
            figs = [p1, p2]

        layout = gridplot([figs], sizing_mode='stretch_width')
        if show_plot:
            show(layout)
        if return_figure:
            return layout
        return None

    # static Matplotlib
    if phase in ['in', 'out']:
        fig, ax = plt.subplots(figsize=figsize)
        col = chi_column if phase == 'in' else chi_qdr_column
        for f in freqs:
            d = experiment[experiment['meas_freq'] == f]
            ax.plot(d['meas_temp'], d[col], 'o-', label=f'{f} Hz')
        ax.set_xlabel('Temperature (K)')
        ax.set_ylabel(chi_label)
        ax.set_title(f'AC χ ({phase} phase)')
        ax.legend(loc=legend_location)
        if show_plot:
            plt.show()
        if return_figure:
            return fig, ax
        return None

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=figsize)
    for f in freqs:
        d = experiment[experiment['meas_freq'] == f]
        ax1.plot(d['meas_temp'], d[chi_column], 'o-', label=f'{f} Hz')
        ax2.plot(d['meas_temp'], d[chi_qdr_column], 'o-', label=f'{f} Hz')
    ax1.set_xlabel('Temperature (K)')
    ax1.set_ylabel(chi_label)
    ax1.set_title('AC χ in phase')
    ax1.legend(loc=legend_location)
    ax2.set_xlabel('Temperature (K)')
    ax2.set_ylabel(chi_label)
    ax2.set_title('AC χ out phase')
    ax2.legend(loc=legend_location)
    if show_plot:
        plt.show()
    if return_figure:
        return fig, (ax1, ax2)


def frequency_dependence(chi_lf, chi_hf, f_lf, f_hf):
    """Frequency dependence of susceptibility from the susceptibility at a low and a high frequency.

    The frequency-dependent susceptibility is the fractional loss of
    susceptibility between the low and the high frequency,
    chi_fd = (chi_lf - chi_hf) / chi_lf (Dearing et al., 1996; quoted there as
    a percentage). Because the loss grows with the logarithm of the frequency
    ratio, results from instruments with different frequency pairs (Bartington
    MS2B: 465 and 4650 Hz, a decade; Kappabridge MFK1: 976, 3904 and 15616 Hz;
    an MPMS sweep) are compared per decade of frequency:
    chi_fd / log10(f_hf / f_lf).

    Reference:
        Dearing, J. A., Dann, R. J. L., Hay, K., Lees, J. A., Loveland, P. J.,
        Maher, B. A., and O'Grady, K. (1996). Frequency-dependent susceptibility
        measurements of environmental materials. Geophysical Journal
        International, 124, 228-240. https://doi.org/10.1111/j.1365-246X.1996.tb06366.x

    Args:
        chi_lf: Susceptibility at the low frequency (any normalization, the same as chi_hf).
        chi_hf: Susceptibility at the high frequency.
        f_lf: The low frequency (Hz).
        f_hf: The high frequency (Hz), above f_lf.

    Returns:
        dict: ``chi_fd`` (a fraction, not a percentage) and ``chi_fd_per_decade``
        (chi_fd divided by the number of decades between the frequencies); NaN
        where chi_lf is zero or not finite.

    Raises:
        ValueError: If the frequencies are not positive with f_hf above f_lf.
    """
    chi_lf, chi_hf, f_lf, f_hf = (float(v) for v in (chi_lf, chi_hf, f_lf, f_hf))
    if not (f_lf > 0 and f_hf > f_lf):
        raise ValueError(f"need 0 < f_lf < f_hf, got f_lf={f_lf} Hz and f_hf={f_hf} Hz")
    if not np.isfinite(chi_lf) or chi_lf == 0 or not np.isfinite(chi_hf):
        return {"chi_fd": np.nan, "chi_fd_per_decade": np.nan}
    chi_fd = (chi_lf - chi_hf) / chi_lf
    return {"chi_fd": chi_fd, "chi_fd_per_decade": chi_fd / np.log10(f_hf / f_lf)}


def susceptibility_frequency_dependence(experiment, temperature=None, f_lf=None, f_hf=None):
    """Frequency dependence of the in-phase susceptibility of one AC susceptibility experiment.

    Works for a dual-frequency bridge measured at one temperature (MS2B, MFK1)
    and for an MPMS sweep over temperature and frequency: the susceptibility at
    each frequency is the mean of the measurements at that frequency and at the
    temperature used (repeated readings are averaged), and the
    frequency dependence follows from :func:`frequency_dependence`.

    Args:
        experiment: MagIC measurements of one experiment with ``meas_freq``,
            ``meas_temp`` and ``susc_chi_mass`` or ``susc_chi_volume`` (the
            first holding numbers is used, as :func:`mpms_susceptibility_column`).
        temperature: Temperature (K) to evaluate at; the measured temperature
            nearest to it is used. Default: the one nearest 300 K. A bridge
            measurement without meas_temp is taken to be at one temperature
            (returned as NaN).
        f_lf, f_hf: Low and high frequencies (Hz); the measured frequencies
            nearest to them are used. Default: the lowest and the highest.

    Returns:
        dict: ``column``, ``unit``, ``temperature`` (K), ``f_lf``, ``f_hf`` (Hz),
        ``chi_lf``, ``chi_hf``, ``n_lf``, ``n_hf`` (the readings averaged),
        ``chi_fd`` (a fraction) and ``chi_fd_per_decade``.

    Raises:
        ValueError: If the experiment has no susceptibility, or fewer than two
            frequencies at the temperature used.
    """
    column, _, unit = mpms_susceptibility_column(experiment)
    meas_temp = (experiment["meas_temp"] if "meas_temp" in experiment.columns
                 else pd.Series(np.nan, index=experiment.index))
    data = pd.DataFrame({"T": pd.to_numeric(meas_temp, errors="coerce"),
                         "f": pd.to_numeric(experiment["meas_freq"], errors="coerce"),
                         "chi": pd.to_numeric(experiment[column], errors="coerce")}).dropna(subset=["f", "chi"])
    if data.empty:
        raise ValueError("the experiment has no measurements with frequency and susceptibility")
    if data["T"].notna().any():
        data = data.dropna(subset=["T"])
        temps = np.unique(data["T"].round(1))
        target = 300.0 if temperature is None else float(temperature)
        used_T = float(temps[np.argmin(np.abs(temps - target))])
        at_T = data[(data["T"] - used_T).abs() <= 0.5]
    else:
        used_T, at_T = np.nan, data
    freqs = np.unique(at_T["f"])
    if len(freqs) < 2:
        raise ValueError(f"fewer than two frequencies measured at {used_T:g} K")
    pick = lambda wanted, default: float(freqs[np.argmin(np.abs(freqs - wanted))]) if wanted is not None else default
    low, high = pick(f_lf, float(freqs.min())), pick(f_hf, float(freqs.max()))
    if not low < high:
        raise ValueError(f"the low frequency ({low:g} Hz) is not below the high one ({high:g} Hz)")
    lf, hf = at_T.loc[at_T["f"] == low, "chi"], at_T.loc[at_T["f"] == high, "chi"]
    result = {"column": column, "unit": unit, "temperature": used_T, "f_lf": low, "f_hf": high,
              "chi_lf": float(lf.mean()), "chi_hf": float(hf.mean()), "n_lf": len(lf), "n_hf": len(hf)}
    result.update(frequency_dependence(result["chi_lf"], result["chi_hf"], low, high))
    return result


# how the MagIC specimens column susc_f ("Frequency dependence, Xfd calculation", dimensionless) holds chi_fd: as a
# fraction (0.083) or as a percentage (8.3)
SUSC_F_AS = "fraction"
_SUSC_F_SCALE = {"fraction": 1.0, "percent": 100.0}


def add_frequency_dependence_to_specimens_table(specimens_df, experiment_name, result, specimen_name=None,
                                                protocol_code="LP-X-F"):
    """Return a copy of the specimens table with a frequency dependence of susceptibility recorded.

    ``susc_f`` gets chi_fd (as :data:`SUSC_F_AS` says: a fraction), and
    ``susc_f_low`` / ``susc_f_high`` the two frequencies (Hz), on the rows
    whose 'experiments' cell names the AC susceptibility experiment and that
    hold no direction, intensity or anisotropy tensor; those rows get the
    experiment's protocol code. When there is no such row, a row is added for
    the experiment carrying its specimen's identity columns, as
    :func:`add_Bcr_to_specimens_table` does. The input DataFrame is not modified.

    Args:
        specimens_df: The MagIC specimens table.
        experiment_name: The AC susceptibility experiment the result is of.
        result: What :func:`susceptibility_frequency_dependence` returned
            (``chi_fd``, ``f_lf``, ``f_hf``).
        specimen_name: The specimen of the experiment, needed only when no row
            names the experiment yet.
        protocol_code: Laboratory-protocol method code of the rows (LP-X-F).

    Returns:
        pandas.DataFrame: A new specimens table with the result recorded.

    Raises:
        ValueError: If chi_fd is not finite, or no row names the experiment and
            no specimen_name is given.
    """
    chi_fd = float(result["chi_fd"])
    if not np.isfinite(chi_fd):
        raise ValueError(f"chi_fd must be a finite number, not {result['chi_fd']}")
    specimens_df = specimens_df.copy()
    mask = _rock_magnetic_rows(specimens_df, experiment_name)
    if not mask.any():
        specimen_name = specimen_name or _specimen_of_experiment(specimens_df, experiment_name)
        if specimen_name is None:
            raise ValueError(
                f"no specimens row matches experiment '{experiment_name}'; the frequency dependence was not "
                "recorded. Pass specimen_name to add a row for the experiment.")
        specimens_df = _append_specimen_row(
            specimens_df, _specimen_identity_row(specimens_df, specimen_name, experiment_name, protocol_code))
        mask = _rock_magnetic_rows(specimens_df, experiment_name)
    values = {"susc_f": chi_fd * _SUSC_F_SCALE[SUSC_F_AS], "susc_f_low": float(result["f_lf"]),
              "susc_f_high": float(result["f_hf"])}
    for column, value in values.items():
        specimens_df[column] = (pd.to_numeric(specimens_df[column], errors="coerce")
                                if column in specimens_df.columns else np.nan)
        specimens_df.loc[mask.to_numpy(), column] = value
    for position in np.flatnonzero(mask.to_numpy()):
        _set_row_method_codes(specimens_df, position, protocol_code)
    return specimens_df


def mpms_signal_blender(measurement_1, measurement_2, 
                        spec_1, spec_2,
                        experiments=['LP-ZFC', 'LP-FC', 'LP-CW-SIRM:LP-MC', 'LP-CW-SIRM:LP-MW'],
                        temp_col='meas_temp', moment_col='magn_mass',
                        fraction=0.5):
    '''
    function for simulating simple mixtures of MPMS dc remanence measurements using the Insitute for Rock Magnetism's
     rock magnetism bestiary data

    Parameters
    ----------
    measurement_1 : pandas.DataFrame
        MagIC formatted dataframe containing the first set of measurements.
    measurement_2 : pandas.DataFrame
        MagIC formatted dataframe containing the second set of measurements.
    spec_1 : str
        Specimen name for the first set of measurements.
    spec_2 : str
        Specimen name for the second set of measurements.
    experiments : list of str, optional
        List of experiment method codes to consider for blending. Default is
        ['LP-ZFC', 'LP-FC', 'LP-CW-SIRM:LP-MC', 'LP-CW-SIRM:LP-MW'].
    temp_col : str, optional
        Column name for temperature in the measurement dataframes. Default is 'meas_temp'.
    moment_col : str, optional
        Column name for magnetization in the measurement dataframes. Default is 'magn_mass'.
    fraction : float, optional
        Fraction of the first specimen's magnetization to blend with the second specimen's magnetization. Default is 0.5.

    Returns
    -------
    dict
        A dictionary where keys are experiment method codes and values are dictionaries containing:
    '''
    spec_1_meas = measurement_1[measurement_1['specimen']==spec_1]
    spec_2_meas = measurement_2[measurement_2['specimen']==spec_2]

    output_dict = {}

    for experiment in experiments:
        exp_1 = spec_1_meas[spec_1_meas['method_codes']==experiment]
        exp_2 = spec_2_meas[spec_2_meas['method_codes']==experiment]
        if exp_1.empty or exp_2.empty:
            continue

        T1 = exp_1[temp_col].values
        T2 = exp_2[temp_col].values
        T_min = max(T1.min(), T2.min())
        T_max = min(T1.max(), T2.max())
        n = max(len(T1), len(T2))
        T_common = np.linspace(T_min, T_max, n)

        M1 = exp_1[moment_col].values
        M2 = exp_2[moment_col].values
        # sort M1 and M2 based on sorted T1 and T2
        M1_sorted = M1[np.argsort(T1)]
        M2_sorted = M2[np.argsort(T2)]
        T1_sorted = np.sort(T1)
        T2_sorted = np.sort(T2)
        M1_interp = np.interp(T_common, T1_sorted, M1_sorted)
        M2_interp = np.interp(T_common, T2_sorted, M2_sorted)

        M_blend = fraction * M1_interp + (1 - fraction) * M2_interp
        output_dict[experiment] = {
            'T': T_common,
            'M_blend': M_blend,
        }
    return output_dict


def mpms_signal_blender_interactive(measurement_1, measurement_2, 
                                    experiments=['LP-ZFC', 'LP-FC', 'LP-CW-SIRM:LP-MC', 'LP-CW-SIRM:LP-MW'],
                                    temp_col='meas_temp', moment_col='magn_mass', 
                                    figsize=(12, 6)):
    '''
    function for making interactive blender of MPMS dc remanence measurements using the Institute for Rock Magnetism's
     rock magnetism bestiary data

    Parameters
    ----------
    measurement_1 : pandas.DataFrame
        MagIC formatted dataframe containing the first set of measurements.
    measurement_2 : pandas.DataFrame
        MagIC formatted dataframe containing the second set of measurements.    
    experiments : list of str, optional
        List of experiment method codes to consider for blending. Default is
        ['LP-ZFC', 'LP-FC', 'LP-CW-SIRM:LP-MC', 'LP-CW-SIRM:LP-MW'].
    temp_col : str, optional
        Column name for temperature in the measurement dataframes. Default is 'meas_temp'.
    moment_col : str, optional
        Column name for magnetization in the measurement dataframes. Default is 'magn_mass'.
    figsize : tuple of float, optional
        Size of the figure for plotting. Default is (12, 6).

    '''
    _check_ipywidgets()
    slider = FloatSlider(
        value=0.5, min=0, max=1, step=0.01,
        description='fraction', continuous_update=False
    )
    display(HBox([slider]))

    spec_1_dropdown = widgets.Dropdown(
        options=measurement_1['specimen'].unique(),
        description='Specimen 1:',
        disabled=False,
    )

    spec_2_dropdown = widgets.Dropdown(
        options=measurement_2['specimen'].unique(),
        description='Specimen 2:',
        disabled=False,
    )

    display(spec_1_dropdown, spec_2_dropdown)

    fig, ax = plt.subplots(ncols=2, nrows=1, figsize=figsize)
    fig.canvas.header_visible = False
    def update(*args):
        ax[0].clear()
        ax[1].clear()
        blender_result = mpms_signal_blender(
            measurement_1, measurement_2,
            spec_1_dropdown.value, spec_2_dropdown.value,
            experiments=experiments,
            temp_col=temp_col, moment_col=moment_col,
            fraction=slider.value
        )

        for experiment, data in blender_result.items():

            if 'LP-FC' in experiment:
                ax[0].plot(data['T'], data['M_blend'], marker='o', markersize=5, color='blue', alpha=0.6, label=experiment)
            elif 'LP-ZFC' in experiment:
                ax[0].plot(data['T'], data['M_blend'], marker='o', markersize=5, color='red', alpha=0.6, label=experiment)
            elif 'LP-CW-SIRM:LP-MC' in experiment:
                ax[1].plot(data['T'], data['M_blend'], marker='o', markersize=5, color='green', alpha=0.6, label=experiment)
            elif 'LP-CW-SIRM:LP-MW' in experiment:
                ax[1].plot(data['T'], data['M_blend'], marker='o', markersize=5, color='black', alpha=0.6, label=experiment)

        ax[0].set_xlabel('Temperature (K)', fontsize=12)
        ax[0].set_ylabel('Magnetization (Am$^2$/kg)', fontsize=12)
        ax[0].set_title('FC and ZFC')
        ax[0].legend()
        ax[0].grid()
        ax[1].set_xlabel('Temperature (K)', fontsize=12)
        ax[1].set_ylabel('Magnetization (Am$^2$/kg)', fontsize=12)
        ax[1].set_title('RTSIRM cycling')
        ax[1].legend()
        ax[1].grid()
        # fig.canvas.draw()
        fig.canvas.flush_events()
        plt.tight_layout()
    slider.observe(update, names='value')
    spec_1_dropdown.observe(update, names='value')
    spec_2_dropdown.observe(update, names='value')
    update()


# hysteresis functions
# ------------------------------------------------------------------------------------------------------------------

# Default unit of the magnetization passed to the hysteresis functions:
# mass-normalized Am²/kg, which is the MagIC magn_mass convention.
_DEFAULT_MAGN_UNIT = 'Am²/kg'

# Units of the parameters reported in the hysteresis summary table. The
# moment parameters carry the unit of the input magnetization and the
# characteristic fields are in tesla (fields are required to be in tesla by
# the chi_HF conversion). The signal and harmonic ratios of the closure test
# are logarithmic (dB). Parameters that are ratios, logarithms of ratios, or
# F statistics (Q, Qf, sigma, the FNL family) are dimensionless and are
# reported without a unit.
_HYST_MAGN_PARAMS = ('Mr', 'Ms', 'Ms_se', 'Mrh', 'Mih', 'Me', 'Ms_linear', 'Ms_linear_se', 'Ms_nonlinear',
                     'Ms_nonlinear_se')

#: the lower edge of the linear high-field fit that process_hyst_loop keeps
#: beside the approach-to-saturation fit when the latter gives Ms (the
#: middle window of the saturation test)
HYST_LINEAR_MS_CUTOFF = 0.7

#: how the reported Ms was found, by process_hyst_loop's 'hf_fit'
HYST_MS_FITS = {
    'linear': 'linear high-field fit',
    'inverse_field': ('approach-to-saturation fit M = Ms + chi_HF B + a1/B + a2/B^2 from 60% of the '
                      'peak field (Jackson and Solheid, 2010)'),
}

# upper edge of every high-field fit and test window, as a fraction of the
# peak field: the IRM convention that keeps the loop tips, where the field
# sweep reverses, out of the fits (the closure test uses its own 0.99)
HYST_TIP_CUTOFF = 0.97

# the fewest points a high-field window may hold for a fit or a test: three
# per segment (four segments), the minimum HystLab accepts; the saturation
# test applies the same number to the measured points of a window
_MIN_HF_FIT_POINTS = 12
_HYST_FIELD_PARAMS = ('Bc', 'Brh')
_HYST_DB_PARAMS = ('SNR', 'HAR')

# Unit of the high-field susceptibility implied by the (normalized)
# magnetization unit. chi_HF is returned as mu_0 * dM/dB, so its unit is the
# magnetization unit times m/A: mass-normalized Am²/kg gives m³/kg,
# volume-normalized A/m gives the dimensionless SI susceptibility, and a raw
# moment in Am² gives m³.
_HYST_CHI_UNITS = {'Am²/kg': 'm³/kg', 'A/m': 'SI', 'Am²': 'm³'}

# Magnetization unit of each MagIC measurements column, used to label batch
# processing output when the caller does not state the unit explicitly.
# magn_uncal holds uncalibrated (dimensionless) intensities: its moment
# parameters are labeled as such, chi_HF has no derivable unit, and
# add_hyst_stats_to_specimens_table refuses it since MagIC has no hyst_ms_*
# column for uncalibrated data.
_MAGN_COL_UNITS = {
    'magn_mass': 'Am²/kg',
    'magn_volume': 'A/m',
    'magn_moment': 'Am²',
    'magn_uncal': 'uncalibrated',
}

# Suffix of the MagIC specimens columns (hyst_ms_*, hyst_mr_*) that hold a
# moment parameter in each magnetization unit.
_MAGN_UNIT_MAGIC_SUFFIX = {'Am²/kg': 'mass', 'A/m': 'volume', 'Am²': 'moment'}


def _normalize_magn_unit(magn_unit):
    """Return a magnetization unit string in canonical spelling.

    None or an empty string means the default (mass-normalized Am²/kg).
    Spaces are dropped and ASCII exponents ('^2', 'm2') become superscripts,
    so 'Am^2/kg', 'A m2 / kg' and 'Am²/kg' all normalize to 'Am²/kg' and
    look up the same susceptibility unit and MagIC column. Unrecognized
    units are returned (normalized) as given rather than rejected, since
    process_hyst_loop accepts any consistent magnetization unit.
    """
    if magn_unit is None or str(magn_unit).strip() == '':
        return _DEFAULT_MAGN_UNIT
    unit = str(magn_unit).replace(' ', '')
    unit = unit.replace('^2', '²').replace('^3', '³')
    unit = unit.replace('m2', 'm²').replace('m3', 'm³')
    return unit


def _hyst_param_unit(param, magn_unit=_DEFAULT_MAGN_UNIT):
    """Return the unit string for a hysteresis parameter.

    Parameters
    ----------
    param : str
        Name of the hysteresis parameter (e.g. 'Ms', 'Bc', 'chi_HF').
    magn_unit : str, optional
        Unit of the magnetization that was processed, in any spelling
        accepted by `_normalize_magn_unit`. Defaults to mass-normalized
        Am²/kg (the MagIC magn_mass convention).

    Returns
    -------
    unit : str
        The unit of the parameter, or an empty string for dimensionless
        parameters and for a susceptibility whose unit cannot be derived
        from an unrecognized `magn_unit`.
    """
    magn_unit = _normalize_magn_unit(magn_unit)
    if param in _HYST_MAGN_PARAMS:
        return magn_unit
    if param in _HYST_FIELD_PARAMS:
        return 'T'
    if param in _HYST_DB_PARAMS:
        return 'dB'
    if param == 'chi_HF':
        return _HYST_CHI_UNITS.get(magn_unit, '')
    return ''


def _hyst_param_label(param, magn_unit=_DEFAULT_MAGN_UNIT):
    """Return a parameter name with its unit in parentheses, e.g. 'Bc (T)'.

    Dimensionless parameters are returned unchanged.
    """
    unit = _hyst_param_unit(param, magn_unit)
    return f'{param} ({unit})' if unit else param


def extract_hyst_data(df, specimen_name):
    """
    Extracts hysteresis loop data for a specific specimen from a dataframe.

    This function filters measurements for a given specimen and returns rows
    whose MagIC method codes contain 'LP-HYS' (hysteresis loop experiments).

    Parameters:
        df (pandas.DataFrame): The dataframe containing MagIC measurement data.
        specimen_name (str): The name of the specimen to filter data for.

    Returns:
        pandas.DataFrame: Measurements for the specimen with 'LP-HYS' in
            their method codes (empty if none are present).

    Example:
        >>> hyst_data = extract_hyst_data(measurements_df, 'Specimen_1')
    """

    specimen_df = df[df['specimen'] == specimen_name]

    hyst_data = specimen_df[specimen_df['method_codes'].str.contains('LP-HYS', na=False)]

    return hyst_data

def plot_hyst_loop(field, magnetization, specimen_name, p=None, interactive=True, show_plot=True, return_figure=False, line_color='grey', line_width=1, label='', legend_location='bottom_right',
                   magn_unit=_DEFAULT_MAGN_UNIT):
    '''
    function to plot a hysteresis loop

    Parameters
    ----------
    field : numpy array or list
        hysteresis loop field values (tesla)
    magnetization : numpy array or list
        hysteresis loop magnetization values
    magn_unit : str, optional
        Unit of the magnetization values, used to label the y axis.
        Defaults to mass-normalized Am²/kg (the MagIC magn_mass
        convention).

    Returns
    -------
    p : bokeh.plotting.figure or None
        When interactive is True and return_figure is True.
    (fig, ax) : tuple of matplotlib Figure and Axes or None
        When interactive is False and return_figure is True. Bokeh is not
        required on this path.
    
    '''
    assert len(field) == len(magnetization), 'Field and magnetization arrays must be the same length'
    magn_unit = _normalize_magn_unit(magn_unit)
    if interactive:
        _check_bokeh()
        if p is None:
            p = figure(title=f'{specimen_name} hysteresis loop',
                    x_axis_label='Field (T)',
                    y_axis_label=f'Magnetization ({magn_unit})',
                    width=600,
                    height=600, aspect_ratio=1)
            p.axis.axis_label_text_font_size = '12pt'
            p.axis.axis_label_text_font_style = 'normal'
            p.title.text_font_size = '14pt'
            p.title.text_font_style = 'bold'
            p.title.align = 'center'
            p.line(field, magnetization, line_width=line_width, color=line_color, legend_label=label)
            p.legend.click_policy="hide"
            p.legend.location = legend_location
        else:
            p.line(field, magnetization, line_width=line_width, color=line_color, legend_label=label)
            p.legend.location = legend_location
        
        if show_plot:
            show(p)
        if return_figure:
            return p
        return None
    
    # static Matplotlib
    fig, ax = plt.subplots(figsize=(6, 6))
    ax.plot(field, magnetization, color=line_color, linewidth=line_width, label=label)
    ax.set_title(f'{specimen_name} hysteresis loop')
    ax.set_xlabel('Field (T)')
    ax.set_ylabel(f'Magnetization ({magn_unit})')
    # legend_location uses Bokeh's naming ('bottom_right'); translate to the
    # matplotlib equivalent ('lower right') so both backends accept it
    ax.legend(loc=legend_location.replace('bottom', 'lower')
              .replace('top', 'upper').replace('_', ' '))
    ax.grid(True)
    if show_plot:
        plt.show()
    if return_figure:
        return fig, ax
    return None

def collapse_hyst_field_plateaus(field, magnetization):
    """Average consecutive repeated field steps into a single point."""
    field = np.asarray(field, dtype=float)
    magnetization = np.asarray(magnetization, dtype=float)

    if field.size == 0:
        return field, magnetization

    # each run of consecutive equal field values becomes one point at that
    # field carrying the mean magnetization of the run (vectorized: a
    # Python loop here dominated the cost of gridding long loops)
    starts = np.concatenate([[0], np.flatnonzero(np.diff(field) != 0) + 1])
    run_lengths = np.diff(np.append(starts, field.size))
    collapsed_field = field[starts]
    # magnetization may hold several loops measured at these fields, one
    # per column
    run_lengths = run_lengths.reshape((-1,) + (1,) * (magnetization.ndim - 1))
    collapsed_magnetization = np.add.reduceat(magnetization, starts) / run_lengths

    return collapsed_field, collapsed_magnetization

def find_hyst_turning_point(field):
    """Find the single loop reversal, tolerating repeated plateaus and minor field glitches.

    Returns the index of the last point of the first field sweep, such that
    field[:index+1] is the first branch and field[index+1:] is the second
    branch. Zero field steps (plateaus from repeated field values) are ignored
    when detecting the reversal, and if field glitches produce multiple sign
    changes, the reversal closest to the global field extremum opposite the
    initial sweep direction is chosen.
    """
    field = np.asarray(field, dtype=float)
    if field.size < 3:
        raise ValueError('At least three field steps are required to split a hysteresis loop')

    field_diff = np.diff(field)
    nonzero_indices = np.where(field_diff != 0)[0]
    if nonzero_indices.size == 0:
        raise ValueError('Applied field does not vary and cannot be split into loop branches')

    diff_sign = np.sign(field_diff[nonzero_indices])
    # sign changes between consecutive non-zero field steps mark reversals;
    # the turning point is the last index of the sweep ending at the reversal
    sign_changes = np.where(diff_sign[:-1] * diff_sign[1:] < 0)[0]
    if sign_changes.size == 0:
        raise ValueError('No turning point found in the applied field. The data may not be a hysteresis loop.')
    candidates = nonzero_indices[sign_changes] + 1
    if candidates.size == 1:
        return int(candidates[0])

    initial_direction = np.sign(np.median(diff_sign[:min(10, len(diff_sign))]))
    if initial_direction == 0:
        initial_direction = diff_sign[0]

    extremum_index = int(np.argmin(field) if initial_direction < 0 else np.argmax(field))
    return int(candidates[np.argmin(np.abs(candidates - extremum_index))])

def build_symmetric_hyst_grid(upper_branch, lower_branch):
    """Build a symmetric field grid over the overlap shared by the two loop branches.

    The grid is symmetric about zero field, its outermost nodes are the
    field extremes of the overlap, and its step is the median measured
    field step, reduced so that the nodes fit that range exactly. Its
    nodes are either whole multiples of the step, so that zero field is a
    node, or odd multiples of half the step, whichever lies closer to the
    measured fields: a loop measured through zero field keeps a node
    there, and a loop measured at evenly spaced fields that straddle zero
    is gridded at its measured fields, without interpolation. Mr, Bc and
    Brh are read from the measured branches
    (`hyst_measured_branch_parameters`), not from this grid.

    Parameters
    ----------
    upper_branch, lower_branch : sequence
        [field, magnetization] of each branch (`split_hyst_loop`).

    Returns
    -------
    upper_grid, lower_grid : numpy.ndarray
        The grid in the order of the descending upper branch (peak field to
        minus the peak field) and of the ascending lower branch.
    """
    upper_field = np.asarray(upper_branch[0], dtype=float)
    lower_field = np.asarray(lower_branch[0], dtype=float)

    branch_steps = np.concatenate([
        np.abs(np.diff(upper_field)),
        np.abs(np.diff(lower_field)),
    ])
    branch_steps = branch_steps[branch_steps > 0]
    if branch_steps.size == 0:
        raise ValueError('Cannot determine a non-zero field step for hysteresis gridding')

    field_step = np.median(branch_steps)
    max_field = min(
        np.max(upper_field),
        np.max(lower_field),
        np.abs(np.min(upper_field)),
        np.abs(np.min(lower_field)),
    )
    if max_field <= 0:
        raise ValueError('Hysteresis branches do not overlap symmetrically about zero field')
    peak_field = max(np.max(np.abs(upper_field)), np.max(np.abs(lower_field)))
    if max_field < 0.5 * peak_field:
        raise ValueError(
            f'the loop reaches {peak_field:g} in one field polarity but only '
            f'{max_field:g} in the other, so the branches cannot be gridded onto '
            'a symmetric field axis; this looks like a first-quadrant curve or '
            'a partial loop rather than a full hysteresis loop')

    measured = np.abs(np.concatenate([upper_field, lower_field]))
    measured = measured[measured <= max_field]
    best = None
    for phase in (0.0, 0.5):
        n_steps = int(np.ceil(max_field / field_step - phase - 1e-9))
        grid_step = max_field / (n_steps + phase)
        fraction = np.mod(measured / grid_step - phase, 1.0)
        misfit = np.median(np.minimum(fraction, 1.0 - fraction))
        if best is None or misfit < best[0] - 1e-6:
            best = (misfit, phase, n_steps, grid_step)
    _, phase, n_steps, grid_step = best

    if phase == 0.0:
        positive_field = grid_step * np.arange(n_steps, 0, -1, dtype=float)
        center = [0.0]
    else:
        positive_field = grid_step * (np.arange(n_steps, -1, -1, dtype=float) + 0.5)
        center = []
    if positive_field.size < 5:
        raise ValueError(
            f'only {positive_field.size} grid points per branch at the median '
            f'field step of {field_step:g}; at least 5 are needed to process a loop')

    upper_grid = np.concatenate([positive_field, center, -positive_field[::-1]])
    lower_grid = upper_grid[::-1].copy()
    return upper_grid, lower_grid

def sanitize_hyst_inputs(field, magnetization, drop_nonfinite=True):
    """Coerce hysteresis loop inputs into clean float arrays for processing.

    This helper makes the processing functions usable with data from any
    source: MagIC measurement table columns (including ones read as text),
    plain Python lists, or arrays exported from instrument software.

    Parameters
    ----------
    field : array_like
        Applied field values. Expected in tesla: the chi_HF unit conversions
        in `hyst_linear_hf_fit`, `hyst_slope_correction`, and the nonlinear fits
        assume tesla, so a warning is printed if the values appear to be in
        mT or Oe (max |field| > 20).
    magnetization : array_like
        Magnetization or moment values, in any unit that is consistent
        across the loop (mass-normalized Am²/kg matches MagIC conventions).
    drop_nonfinite : bool, optional
        If True (default), measurement pairs where either value is NaN or
        infinite are dropped with a printed report. If False, a ValueError
        is raised when non-finite values are present.

    Returns
    -------
    field, magnetization : numpy.ndarray
        Equal-length float arrays with only finite values.
    """
    try:
        field = np.asarray(field, dtype=float)
        magnetization = np.asarray(magnetization, dtype=float)
    except (TypeError, ValueError) as error:
        raise ValueError('Field and magnetization values must be numeric '
                         f'(or numeric strings): {error}')
    if field.ndim != 1 or magnetization.ndim != 1:
        raise ValueError('Field and magnetization must be one-dimensional sequences')
    if field.shape != magnetization.shape:
        raise ValueError('Field and magnetization arrays must be the same length')

    finite = np.isfinite(field) & np.isfinite(magnetization)
    if not finite.all():
        n_dropped = int(np.sum(~finite))
        if not drop_nonfinite:
            raise ValueError(f'{n_dropped} measurement(s) have non-finite field '
                             'or magnetization values')
        print(f'-W- dropping {n_dropped} measurement(s) with non-finite field '
              'or magnetization values')
        field = field[finite]
        magnetization = magnetization[finite]

    if field.size < 10:
        raise ValueError('At least 10 finite measurements are required to '
                         'process a hysteresis loop')

    max_field = np.max(np.abs(field))
    if max_field > 20:
        print(f'-W- maximum |field| is {max_field:g}, which suggests the field '
              'values are not in tesla (e.g. mT or Oe); the high-field '
              'susceptibility unit conversions assume tesla')

    return field, magnetization

def drop_hyst_initial_curve(field, magnetization):
    """Leave out an initial magnetization curve measured before the loop.

    Some instruments (e.g. a variable field translation balance) record the
    initial curve, from near zero field up to the peak field, before the two
    branches of the loop. The first sweep is taken to be an initial curve
    when it starts within 10 percent of the peak field from zero, ends at a
    field extreme, and is followed by two more sweeps; it is then left out,
    and the loop starts at the field extreme.

    Parameters
    ----------
    field, magnetization : array_like
        The measurements in measurement order.

    Returns
    -------
    field, magnetization : numpy.ndarray
        The loop without the initial curve, or the input unchanged.
    dropped : int
        The number of measurements left out.
    """
    field = np.asarray(field, dtype=float)
    magnetization = np.asarray(magnetization, dtype=float)
    steps = np.diff(field)
    moving = np.flatnonzero(steps != 0)
    if moving.size < 3:
        return field, magnetization, 0
    signs = np.sign(steps[moving])
    reversals = moving[np.flatnonzero(signs[:-1] * signs[1:] < 0)] + 1
    peak = np.max(np.abs(field))
    if reversals.size < 2 or abs(field[0]) > 0.1 * peak:
        return field, magnetization, 0
    first = int(reversals[0])
    if abs(field[first]) < 0.9 * peak:
        return field, magnetization, 0
    return field[first:], magnetization[first:], first


# below this number of grid points between zero and the peak field, a loop is
# too coarsely sampled for the gridding and the corrections of process_hyst_loop
SPARSE_HYST_GRID_POINTS = 25


def warn_sparse_hyst_grid(grid_field, specimen_name=''):
    """Warn when a gridded loop has few points between zero and the peak field.

    `process_hyst_loop` resamples a loop on an even grid whose step is the
    median field step of the measurements (`build_symmetric_hyst_grid`). A
    loop measured at few, widely or unevenly spaced fields, such as one from
    a variable field translation balance (about 20 points a branch), gives
    too few grid points for the drift correction and the high-field tests,
    and Mr and Bc, which are interpolated between the measured fields
    nearest zero field and nearest the zero crossings, can be far off.
    Dense loops have 70 or more grid points from zero to the peak field.

    Parameters
    ----------
    grid_field : array_like
        The gridded field values (`grid_hyst_loop`).
    specimen_name : str, optional
        Named in the warning.

    Returns
    -------
    int
        The number of grid points between zero and the peak field.
    """
    grid_field = np.asarray(grid_field, dtype=float)
    peak = np.max(np.abs(grid_field))
    n_points = int(np.sum((grid_field[:len(grid_field) // 2] > 0)))
    if n_points < SPARSE_HYST_GRID_POINTS:
        step = np.median(np.abs(np.diff(grid_field[:len(grid_field) // 2])))
        warnings.warn(
            f'{specimen_name + ": " if specimen_name else ""}the loop is gridded at a field step of '
            f'{step:.3g} T, {n_points} points between zero and the peak field of {peak:.3g} T (fewer than '
            f'{SPARSE_HYST_GRID_POINTS}); for a loop measured at so few fields (e.g. on a variable field '
            'translation balance) the drift and high-field corrections are unreliable, and Mr and Bc '
            'are interpolated across wide field steps', stacklevel=3)
    return n_points


def split_hyst_loop(field, magnetization):
    '''
    function to split a hysteresis loop into upper and lower branches
        at the reversal of the applied field sweep

    The loop reversal is located with `find_hyst_turning_point`, which
    tolerates repeated field plateaus and minor field glitches. Loops measured
    in either sweep order are supported: the branch measured from the positive
    field extreme downward is returned as the upper branch regardless of
    whether it was measured first or second.

    Parameters
    ----------
    field : numpy array or list
        hysteresis loop field values
    magnetization : numpy array or list
        hysteresis loop magnetization values

    Returns
    -------
    upper_branch : list
        [field, magnetization] for the upper branch, in ascending field order
    lower_branch : list
        [field, magnetization] for the lower branch, in ascending field order
    '''
    assert len(field) == len(magnetization), 'Field and magnetization arrays must be the same length'
    field = np.asarray(field, dtype=float)
    magnetization = np.asarray(magnetization, dtype=float)

    turning_point = find_hyst_turning_point(field)
    first_branch = [field[:turning_point+1], magnetization[:turning_point+1]]
    second_branch = [field[turning_point+1:], magnetization[turning_point+1:]]

    if field[0] > field[turning_point]:
        # sweep starts at the positive extreme: the first segment is the
        # descending upper branch; reverse it into ascending field order
        upper_branch = [first_branch[0][::-1], first_branch[1][::-1]]
        lower_branch = second_branch
    else:
        # sweep starts at the negative extreme: the first segment is the
        # ascending lower branch and the second is the descending upper branch
        lower_branch = first_branch
        upper_branch = [second_branch[0][::-1], second_branch[1][::-1]]

    return upper_branch, lower_branch

def measured_descending_first(field):
    """Whether the first-measured branch sweeps downward from positive field.

    Gridding canonicalizes a loop to descending-upper-branch-first array
    order regardless of how it was measured, so the original sweep order must
    be detected from the raw field values before gridding and passed to the
    time-order-sensitive drift corrections.

    Parameters
    ----------
    field : array_like
        Raw (ungridded) applied field values in measurement order.

    Returns
    -------
    bool
        True if the sweep starts at the positive field extreme (descending
        branch measured first), False if it starts at the negative extreme.
    """
    field = np.asarray(field, dtype=float)
    turning_point = find_hyst_turning_point(field)
    return bool(field[0] > field[turning_point])

def _correct_in_measurement_order(H, M, correction):
    """Apply a time-order-sensitive drift correction to a canonically ordered
    loop that was measured ascending-first.

    The corrections assume array order equals measurement-time order with the
    descending upper branch first. For a loop measured ascending-first the
    canonical (gridded) arrays violate that, so the loop is mapped onto its
    equivalent descending-first loop in true time order -- a hysteresis loop
    is odd under (H, M) -> (-H, -M), and the corrections estimate the drift
    from the branch mismatch without assuming its sign -- corrected there,
    and mapped back to canonical order.
    """
    H = np.asarray(H, dtype=float)
    M = np.asarray(M, dtype=float)
    boundary = find_hyst_turning_point(H) + 1
    H_equivalent = np.concatenate([-H[boundary:], -H[:boundary]])
    M_equivalent = np.concatenate([-M[boundary:], -M[:boundary]])
    M_cor_equivalent = np.asarray(correction(H_equivalent, M_equivalent))
    n_second = len(H) - boundary
    return np.concatenate([-M_cor_equivalent[n_second:],
                           -M_cor_equivalent[:n_second]])

def grid_hyst_loop(field, magnetization):
    '''
    function to grid a hysteresis loop into a regular grid
        with grid intervals equal to the average field step size calculated from the data

    Parameters
    ----------
    field : numpy array or list
        hysteresis loop field values
    magnetization : numpy array or list
        hysteresis loop magnetization values; a 2-D array (one column per
        loop) grids several loops measured at the same fields at once, as
        the noise propagation of `hyst_saturation_null` and
        `hyst_closure_se` does

    Returns
    -------
    grid_field : numpy array
        gridded field values
    grid_magnetization : numpy array
        gridded magnetization values (one column per loop for a 2-D input)
    '''
    assert len(field) == len(magnetization), 'Field and magnetization arrays must be the same length'
    field = np.asarray(field, dtype=float)
    magnetization = np.asarray(magnetization, dtype=float)
    if not (np.isfinite(field).all() and np.isfinite(magnetization).all()):
        raise ValueError('Non-finite field or magnetization values present; '
                         'clean the inputs first (see sanitize_hyst_inputs)')

    upper_branch, lower_branch = split_hyst_loop(field, magnetization)

    # average any exactly repeated field steps within each branch (e.g.
    # instrument plateaus at the loop tips) so duplicate fields do not enter
    # the interpolation; small non-monotonic field glitches are not repaired
    # here and np.interp will locally smooth over them
    upper_branch = collapse_hyst_field_plateaus(upper_branch[0], upper_branch[1])
    lower_branch = collapse_hyst_field_plateaus(lower_branch[0], lower_branch[1])

    upper_field, lower_field = build_symmetric_hyst_grid(upper_branch, lower_branch)
    grid_field = np.concatenate([upper_field, lower_field])
    
    if magnetization.ndim == 1:
        upper_branch_itp = np.interp(upper_field, upper_branch[0], upper_branch[1])
        lower_branch_itp = np.interp(lower_field, lower_branch[0], lower_branch[1])
    else:
        upper_branch_itp = np.column_stack([np.interp(upper_field, upper_branch[0], m)
                                            for m in upper_branch[1].T])
        lower_branch_itp = np.column_stack([np.interp(lower_field, lower_branch[0], m)
                                            for m in lower_branch[1].T])
    grid_magnetization = np.concatenate([upper_branch_itp, lower_branch_itp])

    return grid_field, grid_magnetization

def hyst_linear_fit_anova(xs, ys):
    '''
    ANOVA statistics for linear regression
    
    Parameters
    ----------
    xs : numpy array
        x values
    ys : numpy array
        y values

    Returns
    -------
    results : dict
        dictionary of the results of the ANOVA calculation
        and intermediate statistics for the ANOVA calculation

    '''

    xs = np.array(xs)
    ys = np.array(ys)

    ys_mean = np.mean(ys)

    # fit the gridded data by a straight line
    slope, intercept = np.polyfit(xs, ys, 1)

    # AVOVA calculation
    # total sum of squares for the dependent variable (magnetization)
    SST = np.sum((ys - ys_mean)**2)

    # sum of squares due to regression
    SSR = np.sum((slope * xs + intercept - ys_mean)**2)
    
    # the remaining unexplained variation (noise and lack of fit)
    SSD = np.sum((ys - (slope * xs + intercept)) ** 2)
    R_squared = SSR/SST

    results = {'slope':slope,
                'intercept':intercept,
                'SST':SST,
                'SSR':SSR,
                'SSD':SSD,
                'R_squared': R_squared}
    
    return results

def hyst_linearity_test(grid_field, grid_magnetization, alpha=0.05):
    '''
    Test the linearity of a whole hysteresis loop (Jackson and Solheid,
    2010, section 7).

    A straight line is fit to the gridded loop by least squares and the
    misfit is partitioned by analysis of variance into pure error -- the
    mismatch between the upper branch and the inverted lower branch, which
    are replicate measurements for an inversion-symmetric loop -- and lack
    of fit. The lack-of-fit F ratio FNL (MSLF/MSPE) is compared with the
    critical value of the F distribution with (N/2 - 2, N/2) degrees of
    freedom, N being the number of gridded points. Jackson and Solheid
    quote ~1.25 as the 95% critical value for typical loops; the value
    here is computed for the loop's own N. An uncorrected offset enters
    the pure-error term, but the pipeline runs this test before centering
    because a linear loop has no separable offsets to correct (Jackson
    and Solheid, paragraph 12) and a loop with ferromagnetic signal
    rejects linearity by a wide margin either way.

    Parameters
    ----------
    grid_field : numpy array
        gridded field values
    grid_magnetization : numpy array
        gridded magnetization values
    alpha : float, optional
        significance level of the test (default 0.05)

    Returns
    -------
    results : dict
        the sums of squares and mean squares of the ANOVA, 'FNL' (the
        lack-of-fit F ratio), 'F_critical' (its critical value at
        `alpha`), 'p_value', 'alpha', 'slope' and 'intercept' of the
        line, and 'loop_is_linear' (True when FNL is below the critical
        value, i.e. the loop is statistically a straight line)
    '''
    grid_field = np.array(grid_field)
    grid_magnetization = np.array(grid_magnetization)

    upper_branch, lower_branch = split_hyst_loop(grid_field, grid_magnetization)

    anova_results = hyst_linear_fit_anova(grid_field, grid_magnetization)

    # fit the gridded data by a straight line
    slope, intercept = anova_results['slope'], anova_results['intercept']

    # AVOVA calculation
    # total sum of squares for the dependent variable (magnetization)
    SST = anova_results['SST']

    # sum of squares due to regression
    SSR = anova_results['SSR']
    
    # the remaining unexplained variation (noise and lack of fit)
    SSD = anova_results['SSD']

    R_squared = anova_results['R_squared']

    # invert the lower branch to match the upper branch
    # and calculate the differences between the upper and the inverted lower branch
    # for any loop shifts and drift that are due to noise alone
    SSPE = np.sum((upper_branch[1] - (-lower_branch[1][::-1])) ** 2)  / 2

    # calculate the lack of fit statistic
    SSLF = SSD - SSPE

    # mean square pure error
    MSPE = SSPE / (len(grid_field)  / 2)

    # mean square error due to lack of fit
    MSLF = SSLF / (len(grid_field)/2 - 2)

    # mean squares due to regression
    MSR = SSR 

    # mean squares due to noise
    MSD = SSD / (len(grid_field) - 2)

    # F-ratio for the linear component
    FL = MSR / MSD

    # F-ratio for the non-linear component (lack of fit), against the F
    # distribution with (N/2 - 2, N/2) degrees of freedom
    FNL = MSLF / MSPE
    df_lack_of_fit = len(grid_field)/2 - 2
    df_pure_error = len(grid_field)/2
    if df_lack_of_fit < 1:
        raise ValueError('too few gridded points for the whole-loop linearity '
                         f'test ({len(grid_field)}; at least 6 are needed)')
    F_critical = float(f_distribution.ppf(1 - alpha, df_lack_of_fit, df_pure_error))
    p_value = float(f_distribution.sf(FNL, df_lack_of_fit, df_pure_error))

    results = {
        'SST': float(SST),
        'SSR': float(SSR),
        'SSD': float(SSD),
        'R_squared': float(R_squared),
        'SSPE': float(SSPE),
        'SSLF': float(SSLF),
        'MSPE': float(MSPE),
        'MSLF': float(MSLF),
        'MSR': float(MSR),
        'MSD': float(MSD),
        'FL': float(FL),
        'FNL': float(FNL),
        'slope': float(slope),
        'intercept': float(intercept),
        'F_critical': F_critical,
        'p_value': p_value,
        'alpha': float(alpha),
        'loop_is_linear': bool(FNL < F_critical),
    }

    return results

def _linefit(xarr, yarr):
    """
    Perform a simple linear regression (least squares fit) on two arrays.

    Parameters
    ----------
    xarr : array_like
        Array of x-values (independent variable).
    yarr : array_like
        Array of y-values (dependent variable), must be the same shape as `xarr`.

    Returns
    -------
    intercept : float
        The intercept of the best-fit line.
    slope : float
        The slope of the best-fit line.
    r2 : float
        The coefficient of determination (R²), a measure of how well the regression line fits the data.
        R² = 1 indicates a perfect fit, lower values indicate a poorer fit.

    Examples
    --------
    >>> x = [0, 1, 2, 3, 4]
    >>> y = [1, 3, 5, 7, 9]
    >>> intercept, slope, r2 = _linefit(x, y)
    >>> print(f"Intercept: {intercept:.2f}, Slope: {slope:.2f}, R^2: {r2:.2f}")
    Intercept: 1.00, Slope: 2.00, R^2: 1.00
    """
    xarr = np.asarray(xarr)
    yarr = np.asarray(yarr)
    
    # Fit a line y = slope * x + intercept
    slope, intercept = np.polyfit(xarr, yarr, 1)

    # Predict y using the fitted line
    y_pred = intercept + slope * xarr

    # Total sum of squares
    ss_tot = np.sum((yarr - np.mean(yarr))**2)

    # Residual sum of squares
    ss_res = np.sum((yarr - y_pred)**2)

    # R^2 score
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 1

    return intercept, slope, r2

def _branch_symmetry_mismatch(loop_fields, loop_moments, H_shift=0.0, M_shift=None,
                              low_field_fraction=0.35, weight_power=4):
    """Measure branch inversion symmetry with optional low-field weighting."""
    corrected_fields = np.asarray(loop_fields, dtype=float) - H_shift
    corrected_moments = np.asarray(loop_moments, dtype=float)

    upper_branch, lower_branch = split_hyst_loop(corrected_fields, corrected_moments)
    upper_field = np.asarray(upper_branch[0], dtype=float)
    upper_moment = np.asarray(upper_branch[1], dtype=float)
    lower_field = np.asarray(lower_branch[0], dtype=float)
    lower_moment = np.asarray(lower_branch[1], dtype=float)

    mirror_field = -upper_field
    valid = (mirror_field >= np.min(lower_field)) & (mirror_field <= np.max(lower_field))
    if not np.any(valid):
        raise ValueError('Loop branches do not overlap after applying the proposed field shift')

    overlap_field = upper_field[valid]
    overlap_upper_moment = upper_moment[valid]
    overlap_lower_moment = np.interp(-overlap_field, lower_field, lower_moment)

    max_field = np.max(np.abs(overlap_field))
    field_scale = max(low_field_fraction * max_field, np.finfo(float).eps)
    weights = 1.0 / (1.0 + (np.abs(overlap_field) / field_scale) ** weight_power)

    offset_samples = (overlap_upper_moment + overlap_lower_moment) / 2.0
    if M_shift is None:
        M_shift = np.average(offset_samples, weights=weights)

    mismatch = overlap_upper_moment + overlap_lower_moment - 2.0 * M_shift
    weighted_rms = np.sqrt(np.average(mismatch ** 2, weights=weights))

    return {
        'field': overlap_field,
        'mismatch': mismatch,
        'weights': weights,
        'weighted_rms': float(weighted_rms),
        'M_shift': float(M_shift),
    }

def _loop_H_off(loop_fields, loop_moments, H_shift):
    """
    Estimate the vertical shift (M_shift) and symmetry (R²) of a magnetic hysteresis loop after applying a horizontal field shift.

    This function shifts the field data by a specified amount, finds symmetrically equivalent points in the second half of the loop,
    and performs a linear regression between the original and reflected/negated data. It then estimates the vertical offset (M_shift)
    based on the intercept of the regression and returns additional regression results.

    Parameters
    ----------
    loop_fields : array_like
        Array of magnetic field values for the hysteresis loop.
    loop_moments : array_like
        Array of corresponding magnetic moment values.
    H_shift : float
        Horizontal (field) shift to apply to the loop_fields before symmetry calculation.

    Returns
    -------
    result : dict
        Dictionary containing:
            - 'slope': float, slope of the linear regression between the original and reflected moments.
            - 'M_shift': float, estimated vertical shift (half the regression intercept).
            - 'r2': float, coefficient of determination (R²) for the regression, indicating symmetry.

    Notes
    -----
    - The function is typically used to estimate vertical offsets and assess symmetry in magnetic hysteresis loops.
    - Returns zeros if not enough symmetrical points are found for regression.

    Examples
    --------
    >>> res = _loop_H_off(fields, moments, H_shift=10)
    >>> print(res['M_shift'], res['r2'])
    """
    n = len(loop_fields)

    # Apply horizontal shift
    loop_fields = loop_fields - H_shift

    # Define bounds for symmetrical comparison
    min2 = np.min(loop_fields)
    max2 = np.max(loop_fields)
    min1 = -max2
    max1 = -min2

    n1 = n // 2
    i2 = 0  # Python uses 0-based indexing
    x1 = []
    y1 = []

    for i in range(n1, n):
        x = loop_fields[i]
        if min1 < x < max1:
            while -loop_fields[i2] < x and i2 < n - 1:
                i2 += 1
            if i2 > 0:
                dx = (-loop_fields[i2] - x) / (-loop_fields[i2] + loop_fields[i2 - 1])
                dy = dx * (-loop_moments[i2] + loop_moments[i2 - 1])
                y = -loop_moments[i2] - dy
                x1.append(loop_moments[i])
                y1.append(-y)

    if len(x1) < 2:
        return {'slope': 0.0, 'M_shift': 0.0, 'r2': 0.0}

    intercept, slope, r2 = _linefit(x1, y1)
    M_shift = intercept / 2

    result = {'slope': slope, 'M_shift': M_shift, 'r2': r2}
    return result

def _loop_Hshift_brent(loop_fields, loop_moments, shift_bound_fraction=0.1):
    """
    Optimize the horizontal (field) shift of a magnetic hysteresis loop using Brent's method to maximize symmetry.

    This function determines the optimal horizontal field shift (H_shift) to apply to a hysteresis loop,
    such that the R² value (symmetry) of the loop, as calculated by `_loop_H_off`, is maximized.
    It uses the Brent optimization algorithm to efficiently search for the H_shift that gives the highest R².
    The function returns the optimal R², the corresponding field shift, and the vertical offset (M_shift) at this position.

    Parameters
    ----------
    loop_fields : array_like
        Array of magnetic field values for the hysteresis loop.
    loop_moments : array_like
        Array of corresponding magnetic moment values.

    Returns
    -------
    opt_r2 : float
        The maximum R² value achieved by shifting the loop.
    opt_H_off : float
        The optimal horizontal (field) shift applied to maximize symmetry.
    opt_M_off : float
        The estimated vertical shift (M_shift) at the optimal field shift.

    Notes
    -----
    - Uses Brent's method for optimization via `scipy.optimize.minimize_scalar` with a bracket based on the loop field range.
    - Calls `_loop_H_off` to compute symmetry and vertical shift for each candidate field shift.
    - Useful for correcting field and moment offsets in hysteresis loop analysis.

    Examples
    --------
    >>> r2, H_off, M_off = _loop_Hshift_brent(fields, moments)
    >>> print(f"Optimal field shift: {H_off:.2f}, R²: {r2:.3f}, M_shift: {M_off:.3e}")
    """

    def objective(H_shift):
        return -_loop_H_off(loop_fields, loop_moments, H_shift)['r2']

    shift_bound = shift_bound_fraction * np.max(np.abs(loop_fields))
    if shift_bound == 0:
        return 0.0, 0.0, 0.0

    coarse_grid = np.linspace(-shift_bound, shift_bound, 41)
    coarse_scores = np.asarray([_loop_H_off(loop_fields, loop_moments, shift)['r2'] for shift in coarse_grid])
    best_index = int(np.argmax(coarse_scores))
    left_index = max(best_index - 1, 0)
    right_index = min(best_index + 1, len(coarse_grid) - 1)

    if left_index == right_index:
        opt_H_off = float(coarse_grid[best_index])
    else:
        result = minimize_scalar(
            objective,
            bounds=(float(coarse_grid[left_index]), float(coarse_grid[right_index])),
            method='bounded',
            options={'xatol': 1e-6},
        )
        opt_H_off = float(result.x)

    opt_shift = _loop_H_off(loop_fields, loop_moments, opt_H_off)
    opt_r2 = opt_shift['r2']
    opt_M_off = opt_shift['M_shift']

    return opt_r2, opt_H_off, opt_M_off

def _loop_Hshift_weighted(loop_fields, loop_moments, low_field_fraction=0.35,
                         shift_bound_fraction=0.1, weight_power=4):
    """Optimize loop centering using a low-field-weighted inversion-symmetry mismatch."""
    loop_fields = np.asarray(loop_fields, dtype=float)
    loop_moments = np.asarray(loop_moments, dtype=float)

    shift_bound = shift_bound_fraction * np.max(np.abs(loop_fields))
    if shift_bound == 0:
        mismatch = _branch_symmetry_mismatch(
            loop_fields,
            loop_moments,
            low_field_fraction=low_field_fraction,
            weight_power=weight_power,
        )
        return mismatch['weighted_rms'], 0.0, mismatch['M_shift'], mismatch

    def objective(H_shift):
        return _branch_symmetry_mismatch(
            loop_fields,
            loop_moments,
            H_shift=H_shift,
            low_field_fraction=low_field_fraction,
            weight_power=weight_power,
        )['weighted_rms']

    result = minimize_scalar(
        objective,
        bounds=(-shift_bound, shift_bound),
        method='bounded',
        options={'xatol': 1e-6},
    )
    opt_H_off = float(result.x)
    mismatch = _branch_symmetry_mismatch(
        loop_fields,
        loop_moments,
        H_shift=opt_H_off,
        low_field_fraction=low_field_fraction,
        weight_power=weight_power,
    )
    return mismatch['weighted_rms'], opt_H_off, mismatch['M_shift'], mismatch

def hyst_quality_factor(H, M, kind='Q'):
    """
    Calculate the quality factor (Q) for a magnetic hysteresis loop.

    The Q factor is a logarithmic measure (base 10) of the signal-to-noise ratio for a
    hysteresis loop, following Jackson and Solheid (2010): the upper and inverted lower
    branches are treated as replicate measurements, so their mean squared moment relative
    to the mean squared mismatch between them (the err(H) curve) quantifies signal/noise.
    Q = log10(s/n); loops with Q >= 2 have small deviations from inversion symmetry while
    loops with Q below ~0.3 (s/n ~ 2) are too noisy for meaningful parameter estimation.
    The quality factor of the ferromagnetic component (Q_f of Jackson and Solheid, 2010)
    is obtained by calling this function on the slope-corrected loop.

    The calculation can be performed in two modes:
        - 'Q': Uses the mean squared magnetization of both the upper and lower branches.
        - 'Qf': Uses only the upper branch.

    Parameters
    ----------
    H : array_like
        Array of applied magnetic field values.
    M : array_like
        Array of measured magnetization (moment) values, corresponding to `H`.
    kind : {'Q', 'Qf'}, optional
        Which quality factor to compute:
            - 'Q' (default): Uses both upper and lower branches of the loop.
            - 'Qf': Uses only the upper branch.

    Returns
    -------
    M_sn : float
        The calculated signal-to-noise ratio (before applying the logarithm).
    Q : float
        The quality factor, defined as log10(M_sn).

    Notes
    -----
    - The function splits the hysteresis loop into upper and lower branches using `split_hyst_loop`.
    - For kind 'Q', the numerator is the average of the sum of squares of the upper and lower branches; for 'Qf', only the upper branch is used.
    - The denominator is the sum of squares of err(H), the mismatch between the upper branch
      and the inverted lower branch, so M_sn is equivalent to the 1/(1 - R^2) signal/noise
      measure of Jackson and Solheid (2010, equation 3).
    - Higher Q values indicate a higher signal-to-noise ratio in the hysteresis loop data.

    Examples
    --------
    >>> H = np.linspace(-1, 1, 200)
    >>> M = np.tanh(3 * H) + 0.05 * np.random.randn(200)
    >>> M_sn, Q = hyst_quality_factor(H, M, kind='Q')
    >>> print(f"Signal-to-noise ratio: {M_sn:.3f}, Q: {Q:.2f}")
    """
    assert kind in ['Q', 'Qf'], "kind must be 'Q' or 'Qf'"
    H = np.array(H)
    M = np.array(M)
    upper_branch, lower_branch = split_hyst_loop(H, M)
    Me = upper_branch[1] + lower_branch[1][::-1]
    # the square root follows the convention of the IRM software and HystLab
    # (Paterson et al., 2018, equation 4): Q = log10(1/sqrt(1 - R^2)); the
    # equation as printed in Jackson and Solheid (2010) omits the square root
    # but their reported values include it (see Paterson et al., 2018)
    if kind == 'Q':
        M_sn = np.sqrt((np.sum(upper_branch[1]**2) + np.sum(lower_branch[1][::-1]**2))/2/np.sum(Me**2))
    elif kind == 'Qf':
        M_sn = np.sqrt(np.sum(upper_branch[1]**2)/np.sum(Me**2))

    Q = np.log10(M_sn)
    return M_sn, Q

_ITERATIVE_CENTERING_DEFAULTS = {'hf_cutoff': 0.8, 'low_field_fraction': 0.35,
                                 'shift_bound_fraction': 0.1, 'weight_power': 4,
                                 'max_iterations': 5, 'field_tolerance': 1e-5,
                                 'moment_tolerance': 1e-8}


def hyst_loop_centering(grid_field, grid_magnetization, protocol='legacy', hf_cutoff=0.8,
                        low_field_fraction=0.35, shift_bound_fraction=0.1,
                        weight_power=4, max_iterations=5,
                        field_tolerance=1e-5, moment_tolerance=1e-8):
    """
    Center a hysteresis loop: remove its horizontal (field) and vertical
    (magnetization) offsets so that the upper branch and the inverted
    lower branch coincide (Jackson and Solheid, 2010, section 3).

    Two protocols are available.

    'legacy' (default; the IRM software): the field shift that maximizes
    the R^2 of a linear fit between the upper branch and the inverted,
    shifted lower branch is found by Brent search, and the vertical offset
    is half the intercept of that fit. A loop whose branches are inversion
    symmetric gives an error curve err(H) that is pure noise, so the best
    centering is the one that leaves the least structure in err(H).

    'iterative': for a weak ferromagnetic loop superimposed on a strong
    linear background, the routine alternates between removing a
    provisional high-field slope and fitting the offsets on the residual
    loop with a low-field-weighted inversion-symmetry mismatch, until the
    offsets stop changing or `max_iterations` is reached.

    The quality factor Q (`hyst_quality_factor`) is computed on the
    centered loop under both protocols: Jackson and Solheid (section 3)
    define it after the offsets are removed, as does HystLab; computed on
    the uncentered loop, an offset would depress Q below the gate that
    decides whether the field offset is applied at all. The pipeline
    (`process_hyst_loop`) discards the field offset when Q < 2, where it is
    not separable from the vertical offset (Jackson and Solheid, paragraph
    12), and re-estimates the vertical offset at zero shift.

    Parameters
    ----------
    grid_field, grid_magnetization : array_like
        gridded loop (`grid_hyst_loop`)
    protocol : {'legacy', 'iterative'}, optional
        centering protocol (default 'legacy')
    hf_cutoff : float, optional
        iterative protocol: lower edge of the window of the provisional
        slope fit, as a fraction of the peak field (default 0.8)
    low_field_fraction : float, optional
        iterative protocol: field scale, as a fraction of the peak field,
        below which the symmetry mismatch is weighted (default 0.35)
    shift_bound_fraction : float, optional
        iterative protocol: bound on the field shift searched, as a
        fraction of the peak field (default 0.1)
    weight_power : int, optional
        iterative protocol: steepness of the low-field weighting (default 4)
    max_iterations : int, optional
        iterative protocol: iterations at most (default 5)
    field_tolerance, moment_tolerance : float, optional
        iterative protocol: offsets below which the iteration stops
        (defaults 1e-5 and 1e-8, in the units of the inputs)

    Returns
    -------
    dict
        under both protocols:
        - 'centered_H', 'centered_M': the centered loop, re-gridded so
          that it is symmetric about zero field
        - 'opt_H_offset', 'opt_M_offset': the offsets removed, in the
          units of the inputs
        - 'M_sn', 'Q': signal-to-noise ratio and quality factor of the
          centered loop
        - 'protocol': the protocol used
        and in addition:
        - 'R_squared' ('legacy'): R^2 of the branch fit at the optimum shift
        - 'provisional_slope', 'symmetry_score', 'iterations'
          ('iterative'): the last provisional slope (SI susceptibility),
          the final weighted rms mismatch, and one dict per iteration with
          its slope, offsets, score and number of matched points
    """
    if protocol not in ('legacy', 'iterative'):
        raise ValueError("protocol must be 'legacy' or 'iterative'")
    if protocol == 'legacy':
        given = {name: value for name, value in
                 (('hf_cutoff', hf_cutoff), ('low_field_fraction', low_field_fraction),
                  ('shift_bound_fraction', shift_bound_fraction), ('weight_power', weight_power),
                  ('max_iterations', max_iterations), ('field_tolerance', field_tolerance),
                  ('moment_tolerance', moment_tolerance))
                 if value != _ITERATIVE_CENTERING_DEFAULTS[name]}
        if given:
            raise ValueError(f"{sorted(given)} apply to protocol='iterative' only")
    grid_field = np.asarray(grid_field, dtype=float)
    grid_magnetization = np.asarray(grid_magnetization, dtype=float)

    if protocol == 'legacy':
        R_squared, H_offset, M_offset = _loop_Hshift_brent(grid_field, grid_magnetization)
        # re-gridding after offset correction to ensure symmetry
        centered_H, centered_M = grid_hyst_loop(grid_field-H_offset, grid_magnetization-M_offset)
        M_sn, Q = hyst_quality_factor(centered_H, centered_M)
        return {'centered_H': centered_H,
                'centered_M': centered_M,
                'opt_H_offset': float(H_offset),
                'opt_M_offset': float(M_offset),
                'M_sn': float(M_sn),
                'Q': float(Q),
                'protocol': 'legacy',
                'R_squared': float(R_squared)}

    centered_H, centered_M = grid_hyst_loop(grid_field, grid_magnetization)
    total_H_offset = 0.0
    total_M_offset = 0.0
    iteration_history = []
    provisional_slope = 0.0
    symmetry_score = np.nan

    for iteration in range(max_iterations):
        try:
            provisional_slope = hyst_linear_hf_fit(centered_H, centered_M, HF_cutoff=hf_cutoff)['chi_HF']
        except ValueError as error:
            # the window holds too few points, or points at a single field
            # value: continue with no slope removed rather than stop, and
            # say so (earlier versions silently used a rank-deficient slope)
            print(f'-W- iterative centering, iteration {iteration + 1}: the '
                  f'provisional high-field slope could not be fit ({error}); '
                  'proceeding with zero slope')
            provisional_slope = 0.0

        ferro_like_M = hyst_slope_correction(centered_H, centered_M, provisional_slope)
        symmetry_score, delta_H, delta_M, mismatch = _loop_Hshift_weighted(
            centered_H,
            ferro_like_M,
            low_field_fraction=low_field_fraction,
            shift_bound_fraction=shift_bound_fraction,
            weight_power=weight_power,
        )

        centered_H, centered_M = grid_hyst_loop(centered_H - delta_H, centered_M - delta_M)
        total_H_offset += delta_H
        total_M_offset += delta_M
        iteration_history.append({
            'iteration': iteration + 1,
            'provisional_slope': float(provisional_slope),
            'delta_H_offset': float(delta_H),
            'delta_M_offset': float(delta_M),
            'symmetry_score': float(symmetry_score),
            'low_field_fraction': float(low_field_fraction),
            'matched_points': int(len(mismatch['field'])),
        })

        if abs(delta_H) <= field_tolerance and abs(delta_M) <= moment_tolerance:
            break

    M_sn, Q = hyst_quality_factor(centered_H, centered_M)
    return {'centered_H': centered_H,
            'centered_M': centered_M,
            'opt_H_offset': float(total_H_offset),
            'opt_M_offset': float(total_M_offset),
            'M_sn': float(M_sn),
            'Q': float(Q),
            'protocol': 'iterative',
            'provisional_slope': float(provisional_slope),
            'symmetry_score': float(symmetry_score),
            'iterations': iteration_history}

def hyst_slope_correction(grid_field, grid_magnetization, chi_HF):
    '''
    function for subtracting the paramagnetic/diamagnetic slope from a hysteresis loop
         the input should be gridded field and magnetization values

    Parameters
    ----------
    grid_field : numpy array
        gridded field values
    grid_magnetization : numpy array
        gridded magnetization values
    chi_HF : float
        X_HF 

    Returns
    -------
    grid_magnetization_ferro: numpy array
        corrected ferromagnetic component of the magnetization
    '''
    slope = chi_HF / (4*np.pi/1e7)
    assert len(grid_field) == len(grid_magnetization), 'Field and magnetization arrays must be the same length'
    
    grid_field = np.array(grid_field)
    grid_magnetization = np.array(grid_magnetization)

    grid_magnetization_ferro = grid_magnetization - slope*grid_field

    return grid_magnetization_ferro

def _find_y_crossing(x, y, y_target=0.0):
    """
    Finds the x-value where y crosses a given y_target, taking the first
    crossing encountered in array order. Uses linear interpolation between
    adjacent points that bracket y_target.

    Parameters:
        x (array-like): x-values
        y (array-like): y-values
        y_target (float): y-value at which to find crossing (default: 0)

    Returns:
        x_cross (float or None): interpolated x at y = y_target for the first
            crossing in array order, or None if not found
    """
    x = np.asarray(x)
    y = np.asarray(y)

    for i in range(len(x) - 1):
        y0, y1 = y[i], y[i + 1]
        if (y0 - y_target) * (y1 - y_target) < 0:  # sign change => crossing
            x0, x1 = x[i], x[i + 1]
            # Linear interpolation to find x at y = y_target
            x_cross = x0 + (y_target - y0) * (x1 - x0) / (y1 - y0)
            return x_cross

    return None 

def hyst_loop_components(grid_field, grid_magnetization):
    '''
    function to calculate the Mrh and Mih values from a hysteresis loop

    Parameters
    ----------
    grid_field : numpy array
        gridded field values
    grid_magnetization : numpy array
        gridded magnetization values

    Returns
    -------
    H : numpy array
        field values of the upper branch (the two branches should have the same field values)
    Mr : float
        remanent magnetization (Mrh interpolated at zero field)
    Mrh : numpy array
        remanent hysteretic magnetization, (upper - lower)/2
    Mih : numpy array
        induced hysteretic magnetization, (upper + lower)/2
    Me : numpy array
        error curve err(H), the mismatch between the upper branch and the inverted lower branch
    Brh : float
        median field of Mrh (field at which Mrh falls to half of Mr)

    '''
    # calculate Mrh by subtracting the upper and lower branches of a hysteresis loop
    grid_field = np.array(grid_field)
    grid_magnetization = np.array(grid_magnetization)

    upper_branch, lower_branch = split_hyst_loop(grid_field, grid_magnetization)

    Mrh = (upper_branch[1] - lower_branch[1])/2
    Mih = (upper_branch[1] + lower_branch[1])/2
    Me = upper_branch[1] + lower_branch[1][::-1]

    H = upper_branch[0]
    Mr = np.interp(0, H, Mrh)
    Brh = _median_remanent_field(H, Mrh, Mr)

    return H, Mr, Mrh, Mih, Me, Brh


def _median_remanent_field(H, Mrh, Mr):
    """Brh: the field at which Mrh falls to Mr/2, averaged over the two field
    polarities. NaN, with a warning, when Mrh never falls to Mr/2 within the
    measured field range (e.g. a loop dominated by an unsaturated
    high-coercivity phase), so such loops still process and the closure test
    can flag them."""
    pos = H > 0
    neg = H < 0
    Brh_pos = _find_y_crossing(H[pos], Mrh[pos], Mr/2)
    Brh_neg = _find_y_crossing(H[neg], Mrh[neg], Mr/2)
    if Brh_pos is None and Brh_neg is None:
        warnings.warn(
            'Mrh does not fall to Mr/2 within the measured field range, so '
            'the median remanent field Brh cannot be determined (NaN); the '
            'loop likely contains an unsaturated high-coercivity component',
            RuntimeWarning, stacklevel=3)
        return np.nan
    if Brh_pos is None or Brh_neg is None:
        found = Brh_pos if Brh_pos is not None else Brh_neg
        warnings.warn(
            'the Mr/2 crossing of Mrh was found for only one field polarity; '
            'Brh is taken from that crossing alone',
            RuntimeWarning, stacklevel=3)
        return float(np.abs(found))
    return float(np.abs((Brh_pos - Brh_neg)/2))

def hyst_coercivity(H, M):
    '''
    function for calculating the coercivity of the ferromagnetic component of a hysteresis loop
        the final Bc value is calculated as the average of the positive and negative Bc values

    Parameters
    ----------
    H : numpy array
        field values
    M : numpy array
        magnetization values

    Returns
    -------
    Bc : float
        coercivity of the ferromagnetic component of the hysteresis loop
    '''
    upper_branch, lower_branch = split_hyst_loop(H, M)
    return _coercivity_from_branches(upper_branch, lower_branch)


def _coercivity_from_branches(upper_branch, lower_branch):
    """Bc from the zero crossings of the two branches, each given as
    [field, magnetization] in ascending field order."""
    upper_Bc = _find_y_crossing(upper_branch[0], upper_branch[1])
    lower_Bc = _find_y_crossing(lower_branch[0], lower_branch[1])
    # a branch that never crosses zero within the measured field range (a
    # loop measured far below the coercivity of a hard component) has no
    # defined Bc; report NaN rather than failing
    if upper_Bc is None and lower_Bc is None:
        warnings.warn(
            'neither loop branch crosses zero magnetization within the '
            'measured field range, so Bc cannot be determined (NaN)',
            RuntimeWarning, stacklevel=3)
        return np.nan
    if upper_Bc is None or lower_Bc is None:
        found = upper_Bc if upper_Bc is not None else lower_Bc
        warnings.warn(
            'only one loop branch crosses zero magnetization; Bc is taken '
            'from that crossing alone',
            RuntimeWarning, stacklevel=3)
        return float(np.abs(found))
    return float(np.abs((upper_Bc - lower_Bc) / 2))


def _ascending_branch(field, magnetization):
    """A branch sorted into ascending field order with repeated fields
    averaged, so that it can be interpolated."""
    order = np.argsort(field, kind='stable')
    return collapse_hyst_field_plateaus(np.asarray(field, dtype=float)[order],
                                        np.asarray(magnetization, dtype=float)[order])


def hyst_measured_branch_parameters(field, magnetization, H_offset=0.0, M_offset=0.0,
                                    grid_field=None, drift_correction=None, chi_HF=0.0):
    """Mr, Bc, Brh and the hysteretic energy from the measured branches.

    The gridded loop of `process_hyst_loop` serves the centering, drift
    and high-field steps, but Mrh has a cusp at zero field and the branches
    cross zero within a few field steps of it, so reading Mr, Bc and Brh off
    a grid whose step is the median measured step biases them on soft or
    coarsely stepped loops. Here the offsets and the drift correction found
    on the grid are applied to the measurements themselves, and each branch
    is interpolated linearly between its own measured fields.

    Parameters
    ----------
    field, magnetization : array_like
        The measured loop, in measurement order, in tesla and any
        consistent magnetization unit.
    H_offset, M_offset : float, optional
        Field and magnetization offsets removed by the centering (default 0).
    grid_field : array_like, optional
        The centered grid on which the drift correction was found, in
        canonical order (descending upper branch first).
    drift_correction : array_like, optional
        The drift correction on that grid: the centered magnetization minus
        the drift-corrected magnetization. It is interpolated, branch by
        branch, to the measured fields and subtracted (default None, no
        drift correction).
    chi_HF : float, optional
        High-field susceptibility (SI, as `hyst_linear_hf_fit` returns it)
        removed before the zero crossings for Bc are found (default 0).

    Returns
    -------
    dict
        - 'Mr': half the difference of the two branches at zero field
        - 'Bc': mean of the zero crossings of the slope-corrected branches
          (NaN, with a warning, when neither branch crosses zero)
        - 'Brh': field at which Mrh falls to Mr/2 (NaN, with a warning,
          when it does not within the measured range)
        - 'E_hyst': integral of Mrh over the field range shared by the
          two branches
        - 'H', 'Mrh': the fields (the measured fields of both branches
          within that range) and Mrh at them
    """
    field = np.asarray(field, dtype=float) - H_offset
    magnetization = np.asarray(magnetization, dtype=float) - M_offset
    upper, lower = split_hyst_loop(field, magnetization)
    upper = list(_ascending_branch(*upper))
    lower = list(_ascending_branch(*lower))

    if drift_correction is not None:
        if grid_field is None:
            raise ValueError('grid_field is needed to apply drift_correction')
        grid_upper, grid_lower = split_hyst_loop(grid_field, drift_correction)
        grid_upper = _ascending_branch(*grid_upper)
        grid_lower = _ascending_branch(*grid_lower)
        upper[1] = upper[1] - np.interp(upper[0], grid_upper[0], grid_upper[1])
        lower[1] = lower[1] - np.interp(lower[0], grid_lower[0], grid_lower[1])

    Mr = float((np.interp(0.0, upper[0], upper[1])
                - np.interp(0.0, lower[0], lower[1])) / 2)

    low = max(upper[0][0], lower[0][0])
    high = min(upper[0][-1], lower[0][-1])
    H = np.unique(np.concatenate([upper[0], lower[0]]))
    H = H[(H >= low) & (H <= high)]
    Mrh = (np.interp(H, upper[0], upper[1]) - np.interp(H, lower[0], lower[1])) / 2
    Brh = _median_remanent_field(H, Mrh, Mr)
    E_hyst = float(trapezoid(Mrh, H))

    slope = chi_HF / (4 * np.pi / 1e7)
    Bc = _coercivity_from_branches([upper[0], upper[1] - slope * upper[0]],
                                   [lower[0], lower[1] - slope * lower[0]])
    return {'Mr': Mr, 'Bc': Bc, 'Brh': Brh, 'E_hyst': E_hyst, 'H': H, 'Mrh': Mrh}

def hyst_hf_linearity_stats(field, magnetization, HF_cutoff=0.8, max_field_cutoff=HYST_TIP_CUTOFF,
                          alpha=0.05, pure_error_df_fraction=1.0, null_calibration=None):
    '''
    ANOVA statistics for the linearity of a high-field window of a
    hysteresis loop (Jackson and Solheid, 2010, section 7).

    The four high-field segments (both branches, both polarities, folded
    into the first quadrant) between HF_cutoff and max_field_cutoff of the
    peak field are fit by a straight line; the lack-of-fit F ratio FNL is
    the mean square lack of fit over the mean square pure error, the latter
    from the mismatch between the upper branch and the inverted lower
    branch over the same window. FNL is compared with the F distribution
    with (n - 2, n) degrees of freedom, n being the number of gridded field
    pairs in the window.

    Parameters
    ----------
    field : numpy array
        gridded field values (the loop should be centered and drift
        corrected: the pure-error term is the residual branch mismatch,
        which Jackson and Solheid take after those corrections)
    magnetization : numpy array
        gridded magnetization values
    HF_cutoff : float, optional
        lower edge of the window as a fraction of the peak field (default 0.8)
    max_field_cutoff : float, optional
        upper edge of the window as a fraction of the peak field (default
        `HYST_TIP_CUTOFF`, 0.97: the IRM convention that keeps the loop
        tips out of the fits)
    alpha : float, optional
        significance level (default 0.05)
    pure_error_df_fraction : float, optional
        fraction of the pure-error degrees of freedom retained after the
        drift correction smoothed part of the noise out of the branch
        mismatch (see `hyst_drift_correction`; default 1.0, i.e. no
        correction was applied). Not used with `null_calibration`.
    null_calibration : dict, optional
        the expected sums of squares of white noise of unit variance
        carried through the processing the loop received, and their
        effective degrees of freedom, for this window: 'E_SSPE', 'E_SSLF',
        'df_pure_error' and 'df_lack_of_fit' (`hyst_saturation_null`).
        With it, the mean squares are the sums of squares divided by their
        null expectations, both estimates of the noise variance, and FNL is
        compared with the F distribution at the effective degrees of
        freedom. Default None: white noise on the grid, with the pure-error
        degrees of freedom reduced by `pure_error_df_fraction`.

    Returns
    -------
    results : dict
        the sums of squares and mean squares, 'FNL', 'F_critical',
        'p_value', 'n_pairs' (gridded field pairs in the window),
        'df_pure_error', 'df_lack_of_fit', 'calibrated' (whether
        `null_calibration` was used) and 'alpha'
    '''
    field = np.array(field)
    magnetization = np.array(magnetization)
    upper_branch, lower_branch = split_hyst_loop(field, magnetization)
    # filter for the high field portion of each branch
    pos_high_field_index = np.where((field >= HF_cutoff*np.max(np.abs(field))) & (field <= max_field_cutoff*np.max(np.abs(field))))[0]
    neg_high_field_index = np.where((field <= -HF_cutoff*np.max(np.abs(field))) & (field >= -max_field_cutoff*np.max(np.abs(field))))[0]
    
    # invert points in the third quadrant to the first
    pos_high_field = field[pos_high_field_index]
    pos_high_field_magnetization = magnetization[pos_high_field_index]

    neg_high_field = field[neg_high_field_index]
    neg_high_field_magnetization = magnetization[neg_high_field_index]
    neg_high_field = -np.array(neg_high_field)
    neg_high_field_magnetization = -np.array(neg_high_field_magnetization)
    
    high_field = np.concatenate([pos_high_field, neg_high_field])
    high_field_magnetization = np.concatenate([pos_high_field_magnetization, neg_high_field_magnetization])

    anova_results = hyst_linear_fit_anova(high_field, high_field_magnetization)
    SST = anova_results['SST']
    SSR = anova_results['SSR']
    SSD = anova_results['SSD']
    R_squared = anova_results['R_squared']

    # pure error from the mismatch between symmetrically equivalent points,
    # restricted to the same high-field window used for the lack-of-fit SSD
    # (err(H) indexed by the upper branch field covers each pair once)
    err_field = np.asarray(upper_branch[0], dtype=float)
    err = np.asarray(upper_branch[1], dtype=float) + np.asarray(lower_branch[1], dtype=float)[::-1]
    max_abs_field = np.max(np.abs(field))
    hf_pairs = (np.abs(err_field) >= HF_cutoff * max_abs_field) & \
               (np.abs(err_field) <= max_field_cutoff * max_abs_field)
    SSPE = np.sum(err[hf_pairs] ** 2) / 2
    SSLF = SSD - SSPE
    n_pairs = int(np.sum(hf_pairs))
    if n_pairs <= 2:
        raise ValueError('Too few high-field points for the lack-of-fit test; '
                         'lower HF_cutoff or measure with finer field steps')
    MSR = SSR
    MSD = SSD / (len(high_field) - 2)
    if null_calibration is None:
        df_pure_error = n_pairs * pure_error_df_fraction
        df_lack_of_fit = n_pairs - 2
        MSPE = SSPE / df_pure_error
        MSLF = SSLF / df_lack_of_fit
    else:
        df_pure_error = float(null_calibration['df_pure_error'])
        df_lack_of_fit = float(null_calibration['df_lack_of_fit'])
        MSPE = SSPE / float(null_calibration['E_SSPE'])
        MSLF = SSLF / float(null_calibration['E_SSLF'])

    FL = MSR / MSD
    FNL = MSLF / MSPE
    F_critical = float(f_distribution.ppf(1 - alpha, df_lack_of_fit, df_pure_error))
    p_value = float(f_distribution.sf(FNL, df_lack_of_fit, df_pure_error))

    results = {'SST':SST,
                'SSR':SSR,
                'SSD':SSD,
                'R_squared': R_squared,
                'SSPE':SSPE,
                'SSLF':SSLF,
                'MSPE':MSPE,
                'MSR':MSR,
                'MSD':MSD,
                'FL':FL,
                'FNL':FNL,
                'F_critical': F_critical,
                'p_value': p_value,
                'n_pairs': n_pairs,
                'df_pure_error': float(df_pure_error),
                'df_lack_of_fit': float(df_lack_of_fit),
                'calibrated': null_calibration is not None,
                'alpha': float(alpha)}
    return results
    

def hyst_saturation_test(grid_field, grid_magnetization, max_field_cutoff=HYST_TIP_CUTOFF,
                              alpha=0.05, measured_field=None, min_measured_points=12,
                              pure_error_df_fraction=1.0, null_calibration=None):
    """
    Test whether the ferromagnetic moment has saturated in the high-field
    part of a hysteresis loop (Jackson and Solheid, 2010, section 7).

    The lack-of-fit F ratio FNL of a straight line is computed over windows
    starting at 60%, 70% and 80% of the peak field (`hyst_hf_linearity_stats`)
    and each is compared with the critical value of the F distribution at
    the window's degrees of freedom. Following Jackson and Solheid, a
    nonlinear approach-to-saturation fit is called for only when all three
    windows reject linearity; otherwise the linear high-field fit is taken
    over the widest window that is statistically linear (the same rule as
    the automatic mode of HystLab, Paterson et al., 2018). The test is meant
    for the centered, drift-corrected loop: its pure-error term is the
    residual branch mismatch, and Jackson and Solheid treat offset and drift
    correction as prerequisites of the test.

    The processing that precedes the test changes the noise it sees. The
    drift correction subtracts a smoothed version of the branch mismatch,
    which removes part of the noise the test estimates its pure error from
    (Jackson and Solheid note the underestimate of the noise variance in
    their paragraph 18) and adds low-frequency structure to the corrected
    branches, which the lack-of-fit term sees. Gridding a loop whose fields
    do not fall on the grid, and re-gridding it after a field offset is
    removed, interpolates between neighboring measurements, which lowers
    the noise and correlates neighboring grid points; the drift correction
    then removes a larger share of it. With white noise on the grid as the
    null, a centered, drift-corrected loop that is exactly linear at high
    field was called unsaturated in 8-10% of loops without a field offset
    and 65% with a 1 mT offset. `null_calibration`
    (`hyst_saturation_null`, which `process_hyst_loop` passes) carries
    white noise at the measured fields through the same gridding, centering
    and drift correction and gives each window the null expectations of its
    two sums of squares and their effective degrees of freedom, which
    restores the nominal rate. Without it, `pure_error_df_fraction`
    (returned by `hyst_drift_correction`) only reduces the pure-error
    degrees of freedom for the smoothing.

    A window can only be tested where the loop was actually measured. When
    the field steps are coarse at high field (e.g. 0.5 T steps on an MPMS
    loop), gridding at the median measurement step interpolates many points
    between few measurements, the pure-error term collapses and FNL is
    meaningless. If `measured_field` is given, a window with fewer than
    `min_measured_points` measured points (both branches and polarities;
    the default 12 is three per segment, as HystLab requires) is reported
    as untestable (FNL NaN) with a warning.

    Parameters
    ----------
    grid_field : array_like
        gridded field values of the centered, drift-corrected loop
    grid_magnetization : array_like
        gridded magnetization values
    max_field_cutoff : float, optional
        upper edge of the windows as a fraction of the peak field (default
        `HYST_TIP_CUTOFF`, 0.97: the IRM convention that keeps the loop
        tips out of the fits)
    alpha : float, optional
        significance level of the F tests (default 0.05)
    measured_field : array_like, optional
        the raw (ungridded) field values of the loop, used to count the
        measurements in each window; without it the windows are assumed
        to be adequately sampled
    min_measured_points : int, optional
        measured points a window needs to be testable (default 12)
    pure_error_df_fraction : float, optional
        fraction of the pure-error degrees of freedom left by the drift
        correction's smoothing (from `hyst_drift_correction(...,
        return_details=True)`); default 1.0. Not used for a window that
        `null_calibration` covers.
    null_calibration : dict, optional
        `hyst_saturation_null`'s result: for each window (keyed 0.6, 0.7,
        0.8) the null expectations and effective degrees of freedom of its
        sums of squares (default None)

    Returns
    -------
    results_dict : dict
        - 'FNL60', 'FNL70', 'FNL80': the lack-of-fit F ratio of each window
          (NaN where the window could not be tested)
        - 'p60', 'p70', 'p80': the corresponding p-values
        - 'F_critical60', 'F_critical70', 'F_critical80': the critical values
        - 'n_pairs60', 'n_pairs70', 'n_pairs80': gridded field pairs per window
        - 'n_measured60', 'n_measured70', 'n_measured80': measured points per
          window (None when `measured_field` was not given)
        - 'alpha': the significance level used
        - 'saturation_cutoff': the lower edge (0.6, 0.7 or 0.8) of the widest
          window that is statistically linear, i.e. the window for the linear
          high-field fit; None when no tested window is linear
        - 'loop_is_saturated': True when at least one window is linear, False
          when every tested window rejects linearity (an approach-to-
          saturation fit is then required), None when no window could be
          tested
        - 'testable': whether at least one window could be tested
    """
    grid_field = np.asarray(grid_field, dtype=float)
    max_H = np.max(np.abs(grid_field))
    if measured_field is not None:
        measured_abs = np.abs(np.asarray(measured_field, dtype=float))
        measured_max = np.max(measured_abs)
    results = {'alpha': float(alpha),
               'pure_error_df_fraction': float(pure_error_df_fraction)}
    windows = (0.6, 0.7, 0.8)
    for HF_cutoff in windows:
        tag = f'{int(round(100*HF_cutoff))}'
        n_measured = None
        if measured_field is not None:
            n_measured = int(np.sum((measured_abs >= HF_cutoff*measured_max)
                                    & (measured_abs <= max_field_cutoff*measured_max)))
        results[f'n_measured{tag}'] = n_measured
        if n_measured is not None and n_measured < min_measured_points:
            warnings.warn(
                f'the high-field window from {HF_cutoff:.0%} of the peak field '
                f'holds only {n_measured} measured points (fewer than '
                f'{min_measured_points}), so its linearity cannot be tested; '
                'its FNL is NaN', RuntimeWarning, stacklevel=2)
            stats = None
        else:
            try:
                stats = hyst_hf_linearity_stats(grid_field, grid_magnetization,
                                              HF_cutoff=HF_cutoff,
                                              max_field_cutoff=max_field_cutoff,
                                              alpha=alpha,
                                              pure_error_df_fraction=pure_error_df_fraction,
                                              null_calibration=(null_calibration or {}).get(HF_cutoff))
            except ValueError as error:
                warnings.warn(
                    f'saturation test window starting at {HF_cutoff:.0%} of the '
                    f'maximum field skipped ({error}); its FNL is NaN',
                    RuntimeWarning, stacklevel=2)
                stats = None
        if stats is None:
            results[f'FNL{tag}'] = np.nan
            results[f'p{tag}'] = np.nan
            results[f'F_critical{tag}'] = np.nan
            results[f'n_pairs{tag}'] = 0
        else:
            results[f'FNL{tag}'] = stats['FNL']
            results[f'p{tag}'] = stats['p_value']
            results[f'F_critical{tag}'] = stats['F_critical']
            results[f'n_pairs{tag}'] = stats['n_pairs']

    # the widest window that is statistically linear sets the linear-fit
    # window; the nonlinear fit is required only when every tested window
    # rejects linearity (Jackson and Solheid, 2010, paragraph 40)
    results['calibrated'] = bool(null_calibration) and all(c in null_calibration for c in windows)
    tested = [c for c in windows if np.isfinite(results[f'FNL{int(round(100*c))}'])]
    linear = [c for c in tested
              if results[f'FNL{int(round(100*c))}'] < results[f'F_critical{int(round(100*c))}']]
    results['testable'] = bool(tested)
    results['saturation_cutoff'] = min(linear) if linear else None
    results['loop_is_saturated'] = (bool(linear) if tested else None)
    return _to_native_python(results)


def _hyst_hf_window_sums(grid_field, grid_magnetizations, HF_cutoff, max_field_cutoff):
    """For loops gridded at the same fields (one per column), the sums of
    squares of `hyst_hf_linearity_stats` ('SSPE', 'SSLF') and the linear
    fit of `hyst_linear_hf_fit` ('Ms', 'Ms_se', 'chi_HF', 'chi_HF_se') over
    one high-field window, as arrays with one value per loop."""
    grid_field = np.asarray(grid_field, dtype=float)
    max_H = np.max(np.abs(grid_field))
    # the four high-field segments folded into the first quadrant
    in_window = ((np.abs(grid_field) >= HF_cutoff*max_H)
                 & (np.abs(grid_field) <= max_field_cutoff*max_H))
    HF_field = np.abs(grid_field[in_window])
    sign = np.where(grid_field[in_window] >= 0, 1.0, -1.0)[:, None]
    HF_magnetizations = grid_magnetizations[in_window] * sign
    design = np.column_stack([HF_field, np.ones_like(HF_field)])
    coefficients = np.linalg.lstsq(design, HF_magnetizations, rcond=None)[0]
    SSD = np.sum((HF_magnetizations - design @ coefficients) ** 2, axis=0)
    # pure error: the mismatch of the upper branch and the inverted lower
    # branch at each field pair of the window
    upper_branch, lower_branch = split_hyst_loop(grid_field, grid_magnetizations)
    err = upper_branch[1] + lower_branch[1][::-1]
    pairs = ((np.abs(upper_branch[0]) >= HF_cutoff*max_H)
             & (np.abs(upper_branch[0]) <= max_field_cutoff*max_H))
    SSPE = np.sum(err[pairs] ** 2, axis=0) / 2
    unscaled_cov = np.linalg.inv(design.T @ design)
    residual_var = SSD / (len(HF_field) - 2)
    mu_0 = 4*np.pi/1e7
    slope_se = np.sqrt(unscaled_cov[0, 0] * residual_var)
    intercept_se = np.sqrt(unscaled_cov[1, 1] * residual_var)
    return (SSPE, SSD - SSPE, coefficients[1], intercept_se,
            coefficients[0] * mu_0, slope_se * mu_0)


def hyst_saturation_null(field, field_shifts=(), descending_first=True, correction=None,
                         max_field_cutoff=HYST_TIP_CUTOFF, n_draws=200, rng=0):
    """
    Null calibration of the high-field linearity tests of
    `hyst_saturation_test`: white noise of unit variance at the measured
    fields, carried through the processing a loop received, for the
    expected sums of squares of each window and their degrees of freedom.

    The lack-of-fit F test of Jackson and Solheid (2010) takes the noise on
    the gridded, centered, drift-corrected loop to be white. It is not:
    gridding and re-gridding after the field offset is removed interpolate
    between neighboring measurements, and the drift correction subtracts a
    smoothed version of the branch mismatch. Each of these steps is linear
    in the magnetization, so white noise generated at the measured fields
    and passed through them (`grid_hyst_loop`, one re-gridding per field
    shift, `hyst_drift_correction` with the correction the loop received)
    has the noise structure of the processed loop. For each window the mean
    of the pure-error and lack-of-fit sums of squares over the draws is
    their expectation per unit noise variance, and 2 mean^2 / variance
    their effective degrees of freedom (Satterthwaite, 1946). A linear loop
    the test then calls unsaturated in a fraction alpha of cases whatever
    its field offset. The same draws give the factors by which the
    ordinary least-squares standard errors of the linear high-field fit
    (`hyst_linear_hf_fit`) understate the scatter of its Ms and chi_HF:
    the standard deviation of each over the draws divided by the root mean
    square of its least-squares standard error.

    Parameters
    ----------
    field : array_like
        the measured field values of the loop, as passed to
        `grid_hyst_loop`
    field_shifts : sequence of float, optional
        the field offsets removed by re-gridding after the first gridding,
        in order (one for the 'legacy' centering, one per iteration for
        'iterative'; empty when no field offset was applied)
    descending_first : bool, optional
        sweep order of the measurement (as for `hyst_drift_correction`)
    correction : {'positive_field', 'upper_branch'}, optional
        the drift correction the loop received; None for a loop that was
        not drift corrected
    max_field_cutoff : float, optional
        upper edge of the windows as a fraction of the peak field (default
        `HYST_TIP_CUTOFF`)
    n_draws : int, optional
        noise realizations (default 200: the expectations to about 1% and
        the degrees of freedom to about 10%)
    rng : numpy.random.Generator or int, optional
        generator or seed (default 0, reproducible)

    Returns
    -------
    dict
        keyed by window (0.6, 0.7, 0.8): dicts with 'E_SSPE' and 'E_SSLF'
        (expected sums of squares per unit noise variance),
        'df_pure_error' and 'df_lack_of_fit', and 'Ms_se_factor' and
        'chi_HF_se_factor' for the linear fit over the window; a window
        that cannot be tested on this grid is left out
    """
    field = np.asarray(field, dtype=float)
    generator = rng if isinstance(rng, np.random.Generator) else np.random.default_rng(rng)
    windows = (0.6, 0.7, 0.8)
    n_draws = int(n_draws)
    calibration = {}
    # the processing is linear in the magnetization and the fields are the
    # same in every draw, so all draws (one per column, in the order they
    # are drawn) go through it at once
    noise = generator.standard_normal((n_draws, field.size)).T
    if n_draws < 2:
        return calibration
    grid_H, grid_noise = grid_hyst_loop(field, noise)
    for shift in field_shifts:
        grid_H, grid_noise = grid_hyst_loop(grid_H - shift, grid_noise)
    if correction is not None:
        grid_noise = hyst_drift_correction(grid_H, grid_noise, descending_first=descending_first,
                                           correction=correction)
    for c in windows:
        try:
            # whether the window can be tested on this grid (the same for
            # every draw)
            hyst_hf_linearity_stats(grid_H, grid_noise[:, 0], HF_cutoff=c,
                                    max_field_cutoff=max_field_cutoff)
            hyst_linear_hf_fit(grid_H, grid_noise[:, 0], HF_cutoff=c,
                               max_field_cutoff=max_field_cutoff)
        except ValueError:
            continue
        pe, lf, Ms, Ms_se, chi, chi_se = _hyst_hf_window_sums(grid_H, grid_noise, c, max_field_cutoff)
        if np.var(pe) <= 0 or np.var(lf) <= 0 or np.mean(lf) <= 0:
            continue
        calibration[c] = {'E_SSPE': float(np.mean(pe)), 'E_SSLF': float(np.mean(lf)),
                          'df_pure_error': float(2 * np.mean(pe) ** 2 / np.var(pe, ddof=1)),
                          'df_lack_of_fit': float(2 * np.mean(lf) ** 2 / np.var(lf, ddof=1)),
                          'Ms_se_factor': float(np.std(Ms, ddof=1) / np.sqrt(np.mean(Ms_se ** 2))),
                          'chi_HF_se_factor': float(np.std(chi, ddof=1) / np.sqrt(np.mean(chi_se ** 2)))}
    return calibration


def _noise_sd_from_pseudo_residuals(field, magnetization, HF_cutoff=0.5,
                                    min_residuals=8):
    """Standard deviation of the measurement noise of a loop, from the
    pseudo-residuals of Gasser, Sroka and Jennen-Steinmetz (1986, Biometrika
    73, 625-633): on each monotonic run of a branch, each point is compared
    with the straight line through its two neighbors, which cancels a
    locally linear signal at any field spacing and leaves a residual of
    variance sigma^2 (a^2 + b^2 + 1), a and b being the interpolation
    weights. Only the high-field part of each branch (|H| >= HF_cutoff of
    the peak field, where the loop is nearly straight) is used unless it
    yields fewer than `min_residuals` residuals, in which case the whole
    branches are."""
    field = np.asarray(field, dtype=float)
    magnetization = np.asarray(magnetization, dtype=float)
    max_H = np.max(np.abs(field))

    def _collect(cutoff):
        num, count = 0.0, 0
        for h, m in split_hyst_loop(field, magnetization):
            h = np.asarray(h, dtype=float)
            m = np.asarray(m, dtype=float)
            for sign in (1.0, -1.0):
                keep = (np.abs(h) >= cutoff * max_H) & (np.sign(h) == sign)
                hh, mm = h[keep], m[keep]
                if hh.size < 3:
                    continue
                span = hh[2:] - hh[:-2]
                ok = span != 0
                a = np.where(ok, (hh[2:] - hh[1:-1]) / np.where(ok, span, 1.0), 0.5)
                b = np.where(ok, (hh[1:-1] - hh[:-2]) / np.where(ok, span, 1.0), 0.5)
                pseudo = a * mm[:-2] + b * mm[2:] - mm[1:-1]
                num += float(np.sum(pseudo ** 2 / (a ** 2 + b ** 2 + 1.0)))
                count += pseudo.size
        return num, count

    num, count = _collect(HF_cutoff)
    if count < min_residuals:
        num, count = _collect(0.0)
    if count == 0:
        return np.nan
    return float(np.sqrt(num / count))


def hyst_closure_se(field, magnetization, descending_first=True,
                                         correction=None, HF_cutoff=0.8,
                                         max_field_cutoff=0.99, n_draws=200, rng=0):
    """
    Standard error of the closure statistic's window mean, by propagating
    the loop's measurement noise through the gridding and drift correction
    the loop received.

    `hyst_closure_test` estimates the noise of the even high-field Mrh from
    its odd part, which is exact for the centered loop but not for the
    drift-corrected loop the pipeline tests: the correction subtracts a
    smoothed version of the branch mismatch, and that smoothed noise adds
    a slowly varying component to the even part of Mrh that the odd part
    does not see. On weak loops the window mean then scatters more between
    noise realizations than the odd-part estimate says, and pure-noise
    loops are declared open at several times the nominal rate. This
    function measures the true scatter: the per-point noise is estimated
    on the measured branches (`_noise_sd_from_pseudo_residuals`, which is
    insensitive to drift and to the field spacing), white noise of that
    size is generated at the measured fields, gridded with
    `grid_hyst_loop` exactly as the loop was and passed through the same
    drift correction (same branch, same windows) `n_draws` times, and the
    standard deviation of the resulting window means of the even Mrh is
    returned. Gridding is a linear interpolation and the drift correction
    is linear in M, so the propagation is exact for those steps; simulating
    at the measured fields rather than on the grid matters because
    interpolation onto the grid both reduces the noise and correlates
    neighboring points, more so when the measurements fall between grid
    points or are sparser than the grid (coarsely stepped loops).

    Parameters
    ----------
    field, magnetization : array_like
        the measured loop, as passed to `process_hyst_loop` (raw fields,
        any sweep order; the offsets applied in centering do not affect
        the noise and are not needed)
    descending_first : bool, optional
        sweep order of the measurement (as for `hyst_drift_correction`)
    correction : {'positive_field', 'upper_branch'}, optional
        the correction the loop received (from `hyst_drift_correction(...,
        return_details=True)`); None lets each draw choose its own, which
        is not what happened to the loop
    HF_cutoff, max_field_cutoff : float, optional
        the closure window (defaults 0.8 and 0.99)
    n_draws : int, optional
        noise realizations (default 200, which gives the standard error a
        Monte Carlo error of about 5%)
    rng : numpy.random.Generator or int, optional
        generator or seed (default 0: reproducible, and loops of the same
        length then share the same draws, so their standard errors carry
        the same Monte Carlo error rather than independent ones)

    Returns
    -------
    dict
        'HF_Mrh_mean_se' (the standard error, in the units of M),
        'sigma_M' (the per-point noise estimate) and 'n_draws'
    """
    field = np.asarray(field, dtype=float)
    magnetization = np.asarray(magnetization, dtype=float)
    sigma_M = _noise_sd_from_pseudo_residuals(field, magnetization)
    if not np.isfinite(sigma_M) or sigma_M == 0:
        return {'HF_Mrh_mean_se': np.nan, 'sigma_M': sigma_M, 'n_draws': int(n_draws)}
    generator = rng if isinstance(rng, np.random.Generator) else np.random.default_rng(rng)
    if correction is not None:
        # the gridding and the correction are linear in the magnetization
        # and the fields are the same in every draw: all draws (one per
        # column, in the order they are drawn) go through them at once
        noise = sigma_M * generator.standard_normal((n_draws, field.size)).T
        grid_H, grid_noise = grid_hyst_loop(field, noise)
        corrected = hyst_drift_correction(grid_H, grid_noise, descending_first=descending_first,
                                          correction=correction)
        upper_branch, lower_branch = split_hyst_loop(grid_H, corrected)
        H_u, Mrh = upper_branch[0], (upper_branch[1] - lower_branch[1]) / 2
        max_H = np.max(np.abs(grid_H))
        pos = (H_u >= HF_cutoff*max_H) & (H_u <= max_field_cutoff*max_H)
        neg = (H_u <= -HF_cutoff*max_H) & (H_u >= -max_field_cutoff*max_H)
        means = np.mean((Mrh[pos] + Mrh[neg][::-1]) / 2, axis=0)
        return {'HF_Mrh_mean_se': float(np.std(means, ddof=1)), 'sigma_M': sigma_M,
                'n_draws': int(n_draws)}
    means = np.empty(n_draws)
    with warnings.catch_warnings():
        # a pure-noise loop has no Bc or Brh; those warnings are not about
        # the measured loop
        warnings.simplefilter('ignore', RuntimeWarning)
        for i in range(n_draws):
            noise = sigma_M * generator.standard_normal(field.size)
            grid_H, grid_noise = grid_hyst_loop(field, noise)
            corrected = hyst_drift_correction(grid_H, grid_noise,
                                            descending_first=descending_first,
                                            correction=correction)
            H_u, _, Mrh, _, _, _ = hyst_loop_components(grid_H, corrected)
            if i == 0:
                max_H = np.max(np.abs(grid_H))
                pos = (H_u >= HF_cutoff*max_H) & (H_u <= max_field_cutoff*max_H)
                neg = (H_u <= -HF_cutoff*max_H) & (H_u >= -max_field_cutoff*max_H)
            even = (Mrh[pos] + Mrh[neg][::-1]) / 2
            means[i] = np.mean(even)
    return {'HF_Mrh_mean_se': float(np.std(means, ddof=1)), 'sigma_M': sigma_M,
            'n_draws': int(n_draws)}


def hyst_closure_test(H, Mrh, HF_cutoff=0.8, *, Me=None, max_field_cutoff=0.99,
                      Ms=None, Mr=None, Brh=None, M_max=None, criterion='magnitude',
                      openness_tolerance=0.02, n_sigma=2.0, HF_Mrh_mean_se=None,
                      Ms_se=None):
    '''
    Test whether a hysteresis loop is closed at high field.

    For a symmetric loop Mrh is an even function of field, so its
    field-reflection average (Mrh(+H) + Mrh(-H))/2 over a high-field window
    is zero once the branches have merged and positive while they are still
    separated. The openness statistic f_open (``HF_Mrh_fraction``) is the
    mean of this average over the window, divided by the saturation
    magnetization Ms from the high-field fit: the unswitched irreversible
    moment at those fields as a fraction of the ferromagnetic moment, which
    is also the approximate relative error that the opening induces in the
    fitted Ms. It is negative when the branches cross, which usually
    indicates residual drift. The same quantity divided by Mr
    (``HF_Mrh_fraction_Mr``, the fraction of the saturation remanence still
    unswitched) is returned as well; it does not depend on the fit but
    overstates the opening for material with a small Mr/Ms. The window is
    HF_cutoff to max_field_cutoff of the peak field (80-99% by default);
    f_open depends on the window, which is returned with it. The standard
    error is estimated from the noise in the odd part of Mrh,
    Mrh(+H) - Mrh(-H), which is zero for a symmetric loop; it does not
    include the uncertainty of the fitted Ms, which is second order once
    Ms stands well above the noise.

    With criterion='magnitude' (default), the loop is 'open' when
    f_open - n_sigma*SE reaches openness_tolerance, 'closed' when
    f_open + n_sigma*SE is below it and the interval half-width is smaller
    than the tolerance, and 'indeterminate' otherwise. The two verdicts
    use different standard errors, because they are different claims.
    'open' says the unswitched moment exceeds the tolerance times the
    fitted Ms, and uses the standard error of the window mean alone
    (``HF_Mrh_fraction_se``): the opening is measured directly, whereas
    Ms from an unsaturated loop is ill conditioned *because* of the
    opening, and letting that uncertainty veto the verdict would make a
    loop harder to call open the more open it is. 'closed' says the
    opening is below the tolerance as a fraction of Ms, a claim that an
    overestimated Ms would falsify, so when `Ms_se` is given it is decided
    with the opening taken n_sigma standard errors high over Ms taken
    n_sigma standard errors low, (mean + n_sigma*SE)/(Ms - n_sigma*Ms_se)
    (``HF_Mrh_fraction_upper``): the loop is closed when that bound is
    below the tolerance, and cannot be closed when Ms - n_sigma*Ms_se is
    not positive. Taking both ends at once makes this a conservative
    bound, wider than the exact n_sigma interval for a ratio of
    independent normal quantities (Fieller's), which becomes unbounded
    under the same condition; the box bound is used because it can be
    stated in one sentence. The first-order standard error of the ratio
    (``HF_Mrh_fraction_se_total``) is reported beside it but understates
    at large Ms_se/Ms, which is why the verdict uses the bound. This
    criterion requires Ms. With criterion='SNR_HAR', the HystLab rule
    (Paterson et al., 2018) is used: 'open' when the signal-to-noise
    ratio of the high-field Mrh is at least 8 dB and the ratio of
    high-field to total Mrh area is at least -48 dB. SNR and HAR are
    returned under both criteria; the SNR rule depends on the measurement
    noise rather than on the size of the opening, which is why 'magnitude'
    is the default (PmagPy issue #902).

    Parameters
    ----------
    H : array-like
        field values on the gridded field axis
    Mrh : array-like
        remanent hysteretic magnetization Mrh(H) (from hyst_loop_components)
    HF_cutoff : float
        lower edge of the high-field window as a fraction of the peak
        field (default 0.8); must be a scalar in (0, 1)
    Me : array-like, optional, keyword-only
        error curve err(H) on the same field axis; the noise estimate for
        SNR when provided (otherwise the odd part of Mrh is used)
    max_field_cutoff : float, keyword-only
        upper edge of the window as a fraction of the peak field (default
        0.99, excluding the loop tips)
    Ms : float, keyword-only
        saturation magnetization from the high-field fit, the normalization
        of f_open; required for criterion='magnitude'
    Mr : float, optional, keyword-only
        saturation remanence, the normalization of HF_Mrh_fraction_Mr; by
        default interpolated from Mrh at zero field
    M_max : float, optional, keyword-only
        the largest |M| the loop reaches (at the peak field when chi_HF >=
        0). When Ms cannot be used -- the approach-to-saturation fit
        collapsed onto its bound because the loop is far from saturation,
        or Ms is at the noise level -- the opening is expressed relative
        to M_max instead (``HF_Mrh_fraction_Mmax``). For a paramagnetic or
        saturated matrix (chi_HF >= 0, the usual case) M_max includes the
        matrix moment and this fraction can only understate the opening,
        so it is used to confirm that a loop is open, never to declare it
        closed on the strength of a small value (the verdict is otherwise
        'indeterminate'; with a diamagnetic matrix M_max can fall below
        the ferromagnetic moment and the understatement is not
        guaranteed). Whether any high-field Mrh is detectable at all is
        decided first, as when no normalization is available. M_max is
        only the fallback: Ms is the normalization whenever it is usable.
    Brh : float, optional, keyword-only
        median remanent coercivity in the units of H; by default the field
        at which Mrh falls to Mr/2
    criterion : {'magnitude', 'SNR_HAR'}, keyword-only
        decision rule (default 'magnitude')
    openness_tolerance : float, keyword-only
        f_open at and above which the loop is classified as open (default
        0.02, i.e. 2% of Ms)
    HF_Mrh_mean_se : float, optional, keyword-only
        standard error of the window mean of the even Mrh, in the units of
        Mrh, replacing the estimate from the odd part (use
        `hyst_closure_se` for a drift-corrected loop)
    Ms_se : float, optional, keyword-only
        standard error of Ms (the regression or bootstrap error of the
        high-field fit), which enters the 'closed' verdict through
        ``HF_Mrh_fraction_upper`` and the reported
        ``HF_Mrh_fraction_se_total``; None or NaN treats Ms as exact
    n_sigma : float, keyword-only
        number of standard errors used throughout the test (default 2):
        the half-width of the confidence interval on f_open, the margin by
        which Ms (and Mr) must exceed the noise amplitude for the
        normalized openness to be defined, and, when Ms does not, the
        significance level at which a nonzero high-field Mrh makes the
        verdict 'indeterminate' rather than 'closed'

    Returns
    -------
    results : dict
        - 'closure_state': 'closed', 'open' or 'indeterminate'
        - 'loop_is_closed': bool, False only when closure_state is 'open'
        - 'HF_Mrh_fraction': f_open, the mean even high-field Mrh over Ms
          (signed; NaN when Ms was not supplied or does not stand above
          the noise)
        - 'HF_Mrh_fraction_se': its standard error conditional on Ms (the
          noise of the window mean divided by Ms), the one the 'open'
          verdict and the -W- line use
        - 'HF_Mrh_fraction_se_total': the standard error of the ratio
          including the uncertainty of Ms, sqrt(se^2 + (f_open*Ms_se/Ms)^2)
          for a positive f_open (a negative opening cannot be pushed over
          the tolerance by an error in Ms, so it carries no Ms term);
          equal to the conditional value when Ms_se is not given. This is
          the first-order (delta-method) error of the ratio under
          independent errors of the window mean and of Ms (which holds
          for independent branch noise: Mrh is a branch difference, the
          fit uses both branches); it understates the error when Ms_se/Ms
          is large, so the verdict uses the bound below instead
        - 'HF_Mrh_fraction_upper': the conservative bound the 'closed'
          verdict uses, (mean + n_sigma*SE)/(Ms - n_sigma*Ms_se) when the
          opening taken n_sigma high is positive (over Ms itself when it
          is not, or without Ms_se); inf when Ms - n_sigma*Ms_se is not
          positive
        - 'HF_Mrh_fraction_Mr', 'HF_Mrh_fraction_Mr_se': the same over Mr
          (NaN when Mr does not stand above the noise)
        - 'HF_Mrh_fraction_Mmax', 'HF_Mrh_fraction_Mmax_se': the same over
          M_max (NaN when M_max was not given)
        - 'normalization': 'Ms', 'Mmax' or None, the quantity the verdict
          was taken against
        - 'HF_cutoff', 'max_field_cutoff': the window used
        - 'tolerance': the openness tolerance applied (None under the
          SNR_HAR criterion, or when neither Ms nor M_max is usable, in
          which case the loop is 'closed' if no high-field Mrh is
          detectable and 'indeterminate' otherwise; with the M_max
          fallback the tolerance applies to HF_Mrh_fraction_Mmax)
        - 'Brh_fraction': Brh divided by the peak field
        - 'SNR', 'HAR': the HystLab statistics in dB
        - 'HF_Mrh_fraction_rms': the clipped RMS of the even high-field Mrh
          over Mr (the signal entering SNR)
        - 'loop_is_closed_SNR_HAR': the SNR_HAR verdict
        - 'criterion': the criterion used
    '''
    assert len(H) == len(Mrh), 'H, Mrh must have the same length'
    if criterion not in ('magnitude', 'SNR_HAR'):
        raise ValueError("criterion must be 'magnitude' or 'SNR_HAR'")
    # an array here means Me was passed positionally, which would silently
    # bind it to HF_cutoff
    if np.ndim(HF_cutoff) != 0 or not (0 < float(HF_cutoff) < 1):
        raise ValueError('HF_cutoff must be a scalar fraction of the maximum '
                         'field in (0, 1); pass the err(H) curve as Me=Me')
    if criterion == 'magnitude' and Ms is None:
        raise ValueError("criterion='magnitude' normalizes the opening by the "
                         'fitted saturation magnetization; pass Ms=..., or '
                         "use criterion='SNR_HAR'")
    H = np.asarray(H, dtype=float)
    Mrh = np.asarray(Mrh, dtype=float)
    max_H = np.max(np.abs(H))
    if Mr is None:
        Mr = float(np.interp(0, H, Mrh))
    if Brh is None:
        Brh = _median_remanent_field(H, Mrh, Mr)

    pos_H_index = np.where(H > 0)
    neg_H_index = np.where(H < 0)
    pos_H = H[pos_H_index]
    pos_Mrh = Mrh[pos_H_index]
    neg_Mrh = Mrh[neg_H_index]

    pos_HF_index = np.where((H > HF_cutoff*max_H) & (H <= max_field_cutoff*max_H))
    neg_HF_index = np.where((H < -HF_cutoff*max_H) & (H >= -max_field_cutoff*max_H))
    pos_HF = H[pos_HF_index]
    pos_HF_Mrh = Mrh[pos_HF_index]
    neg_HF_Mrh = Mrh[neg_HF_index]

    # even part of Mrh (field-reflection average) and odd part (residual
    # between the field polarities, zero for a symmetric loop)
    even_Mrh = (pos_Mrh + neg_Mrh[::-1])/2
    even_HF_Mrh = (pos_HF_Mrh + neg_HF_Mrh[::-1])/2
    odd_HF_Mrh = pos_HF_Mrh - neg_HF_Mrh[::-1]

    # the SNR/HAR signal: the even part with negative values (noise
    # excursions) set to 0 so that only positive signal is counted
    average_Mrh = np.clip(even_Mrh, 0, None)
    average_HF_Mrh = np.clip(even_HF_Mrh, 0, None)

    if Me is not None:
        # noise from the high-field portion of the err(H) curve, over both
        # field polarities (the HystLab convention)
        Me = np.asarray(Me, dtype=float)
        assert len(Me) == len(H), 'H, Me must have the same length'
        hf_noise = Me[(np.abs(H) > HF_cutoff*max_H) & (np.abs(H) <= max_field_cutoff*max_H)]
    else:
        # fall back to the odd part of Mrh; for white noise this runs ~3 dB
        # below the err(H)-based estimate, biasing slightly toward
        # classifying loops as open
        hf_noise = odd_HF_Mrh

    HF_Mrh_signal_RMS = np.sqrt(np.mean(average_HF_Mrh**2))
    HF_Mrh_noise_RMS = np.sqrt(np.mean(hf_noise**2))
    SNR = 20*np.log10(HF_Mrh_signal_RMS/HF_Mrh_noise_RMS)

    total_Mrh_area = trapezoid(average_Mrh, pos_H)
    HF_Mrh_area = trapezoid(average_HF_Mrh, pos_HF)

    HAR = 20*np.log10(HF_Mrh_area/total_Mrh_area)
    loop_is_closed_SNR_HAR = bool((SNR < 8) or (HAR < -48))

    # openness: the signed mean of the even high-field Mrh over Mr
    n_HF = len(even_HF_Mrh)
    HF_Mrh_mean = float(np.mean(even_HF_Mrh))
    # standard error of the window mean: noise amplitude from the odd part
    # (var(even) = var(odd)/4), and an effective sample size from the lag-1
    # autocorrelation of the detrended even part, since gridding correlates
    # neighboring values
    sigma_even = float(np.sqrt(np.mean(odd_HF_Mrh**2)))/2
    if n_HF > 3 and sigma_even > 0:
        x = np.arange(n_HF)
        resid = even_HF_Mrh - np.polyval(np.polyfit(x, even_HF_Mrh, 1), x)
        rho = float(np.corrcoef(resid[:-1], resid[1:])[0, 1]) if np.std(resid) > 0 else 0.0
        rho = 0.0 if not np.isfinite(rho) else min(max(rho, 0.0), 0.95)
        n_eff = n_HF*(1 - rho)/(1 + rho)
    else:
        n_eff = n_HF
    HF_Mrh_mean_se_odd = float(sigma_even/np.sqrt(n_eff)) if n_HF > 0 else np.nan
    HF_Mrh_mean_se = (float(HF_Mrh_mean_se) if HF_Mrh_mean_se is not None
                      else HF_Mrh_mean_se_odd)
    # the normalization must stand clear of the noise for a fraction of it
    # to mean anything (a paramagnetic loop has an Mr, and a fitted Ms, of
    # noise-level size and random sign)
    def _usable(value):
        return bool(value is not None and np.isfinite(value)
                    and value > n_sigma*sigma_even)
    Mr_usable = _usable(Mr)
    Ms_usable = _usable(Ms)
    HF_Mrh_fraction = HF_Mrh_mean/Ms if Ms_usable else np.nan
    HF_Mrh_fraction_se = HF_Mrh_mean_se/Ms if Ms_usable else np.nan
    # the standard error of the ratio, including that of Ms when known
    # (None or NaN: unknown, the conditional value stands; an infinite Ms_se
    # makes the total infinite, as it should). Only a positive opening can
    # be pushed over the tolerance by an overestimated Ms, so the Ms term
    # applies to max(f_open, 0)
    if Ms_se is not None and not np.isnan(Ms_se) and Ms_se < 0:
        raise ValueError('Ms_se must be non-negative')
    if Ms_usable and Ms_se is not None and not np.isnan(Ms_se):
        HF_Mrh_fraction_se_total = float(np.sqrt(HF_Mrh_fraction_se**2
                                                 + (max(HF_Mrh_fraction, 0.0)*Ms_se/Ms)**2))
        # the bound behind the 'closed' verdict: the opening taken n_sigma
        # high over Ms taken n_sigma low -- conservative (both ends at
        # once; Fieller's interval is the exact one) but, unlike the
        # first-order total above, never too small when Ms_se/Ms is large.
        # An overestimated Ms can only matter when the opening taken high
        # is positive, so the sign of that upper end, not of the point
        # estimate, decides whether Ms enters (continuous at f_open = 0)
        Ms_low = Ms - n_sigma*Ms_se
        numerator_upper = HF_Mrh_mean + n_sigma*HF_Mrh_mean_se
        if numerator_upper > 0:
            HF_Mrh_fraction_upper = numerator_upper/Ms_low if Ms_low > 0 else np.inf
        else:
            HF_Mrh_fraction_upper = numerator_upper/Ms
    else:
        HF_Mrh_fraction_se_total = HF_Mrh_fraction_se
        HF_Mrh_fraction_upper = (HF_Mrh_fraction + n_sigma*HF_Mrh_fraction_se
                                 if Ms_usable else np.nan)
    HF_Mrh_fraction_Mr = HF_Mrh_mean/Mr if Mr_usable else np.nan
    HF_Mrh_fraction_Mr_se = HF_Mrh_mean_se/Mr if Mr_usable else np.nan
    Mmax_usable = _usable(M_max)
    HF_Mrh_fraction_Mmax = HF_Mrh_mean/M_max if Mmax_usable else np.nan
    HF_Mrh_fraction_Mmax_se = HF_Mrh_mean_se/M_max if Mmax_usable else np.nan
    HF_Mrh_fraction_rms = float(HF_Mrh_signal_RMS/Mr) if Mr_usable else np.nan
    Brh_over_max_H = float(Brh/max_H)

    def _state(value, se, tol, upper=None):
        # 'open' is decided with the standard error of the window mean;
        # 'closed' needs the upper bound of the opening (by default the
        # same interval; with Ms known it includes Ms taken low) below the
        # tolerance and the interval itself narrower than the tolerance
        upper = value + n_sigma*se if upper is None else upper
        if value - n_sigma*se >= tol:
            return 'open'
        if upper < tol and n_sigma*se < tol:
            return 'closed'
        return 'indeterminate'

    normalization = None
    if criterion == 'SNR_HAR':
        tolerance = None
        closure_state = 'closed' if loop_is_closed_SNR_HAR else 'open'
    elif Ms_usable:
        tolerance = openness_tolerance
        normalization = 'Ms'
        closure_state = _state(HF_Mrh_fraction, HF_Mrh_fraction_se, tolerance,
                               HF_Mrh_fraction_upper)
    elif Mmax_usable:
        # the fit gave no usable Ms (it collapsed onto its bound for a loop
        # far from saturation, or Ms is at the noise level). Detecting a
        # high-field Mrh needs no normalization: if none stands above the
        # noise the loop is closed, as in the branch below. Otherwise the
        # opening is sized against the largest moment the loop reaches.
        # M_max includes the matrix moment, so this fraction can only
        # understate the opening: it may confirm that the loop is open, but
        # a small value does not show it is closed
        tolerance = openness_tolerance
        normalization = 'Mmax'
        if abs(HF_Mrh_mean) <= n_sigma*HF_Mrh_mean_se:
            closure_state = 'closed'
        else:
            closure_state = ('open' if _state(HF_Mrh_fraction_Mmax, HF_Mrh_fraction_Mmax_se,
                                              tolerance) == 'open' else 'indeterminate')
    else:
        # no moment to normalize by (e.g. a paramagnetic loop): the loop is
        # closed if no high-field Mrh is detectable, and otherwise the
        # openness cannot be sized
        tolerance = None
        closure_state = ('closed' if abs(HF_Mrh_mean) <= n_sigma*HF_Mrh_mean_se
                         else 'indeterminate')

    results = {'SNR': float(SNR),
               'HAR': float(HAR),
               'HF_Mrh_fraction': HF_Mrh_fraction,
               'HF_Mrh_fraction_se': HF_Mrh_fraction_se,
               'HF_Mrh_fraction_se_total': HF_Mrh_fraction_se_total,
               'HF_Mrh_fraction_upper': float(HF_Mrh_fraction_upper),
               'HF_Mrh_fraction_Mr': HF_Mrh_fraction_Mr,
               'HF_Mrh_fraction_Mr_se': HF_Mrh_fraction_Mr_se,
               'HF_Mrh_fraction_Mmax': HF_Mrh_fraction_Mmax,
               'HF_Mrh_fraction_Mmax_se': HF_Mrh_fraction_Mmax_se,
               'HF_Mrh_mean_se': HF_Mrh_mean_se,
               'HF_Mrh_mean_se_odd_part': HF_Mrh_mean_se_odd,
               'normalization': normalization,
               'HF_Mrh_fraction_rms': HF_Mrh_fraction_rms,
               'Brh_fraction': Brh_over_max_H,
               'HF_cutoff': float(HF_cutoff),
               'max_field_cutoff': float(max_field_cutoff),
               'tolerance': tolerance,
               'closure_state': closure_state,
               'loop_is_closed': closure_state != 'open',
               'loop_is_closed_SNR_HAR': loop_is_closed_SNR_HAR,
               'criterion': criterion,
               }
    return results


def hyst_drift_correction(H, M, descending_first=True, return_details=False,
                        correction=None):
    """
    Drift correction based on the error curve err(H) (Jackson and Solheid,
    2010, section 4), as implemented in the hysteresis processing software
    of the Institute for Rock Magnetism.

    The error curve Me = err(H), the sum of the upper branch and the
    inverted lower branch, is smoothed and the field at which it is largest
    is found. If that lies above 75% of the peak field the drift is
    attributed to the high-field part of the sweep and the smoothed error
    curve is subtracted from the positive-field halves of both branches
    (Jackson and Solheid's positive-field correction); otherwise the
    smoothed error curve is subtracted from the upper branch (the
    upper-branch correction of HystLab, Paterson et al., 2018). The error
    curve is smoothed with an 11-point Savitzky-Golay filter to locate the
    drift and a 7-point running mean for the upper-branch correction; both
    windows are shortened for loops with fewer points per branch than that
    (a loop needs at least 5).

    Either correction replaces err(H) by err(H) minus its smoothed version,
    which removes part of the random noise along with the drift: for a
    local least-squares smoother with centre weight c0 the residual keeps a
    fraction 1 - c0 of the noise variance (0.79 for the 11-point quadratic
    filter, 0.86 for the 7-point mean). The high-field linearity tests
    estimate their pure-error term from that residual, so their degrees of
    freedom are reduced by the same fraction; `return_details=True` returns
    it as 'pure_error_df_fraction' for `hyst_saturation_test`.

    The drift estimate depends on measurement-time order, and the arrays are
    expected in canonical order (descending upper branch first, as produced
    by `grid_hyst_loop`). For a loop originally measured from negative
    saturation, pass descending_first=False (detected from the raw field
    values with `measured_descending_first`) so the correction is applied in
    true time order rather than with the opposite time sense.

    Parameters
    ----------
    H : numpy.ndarray
        Array of magnetic field values, in canonical (descending-upper-
        branch-first) order.
    M : numpy.ndarray
        Array of measured magnetization values corresponding to `H`. With
        `correction` given, a 2-D array (one column per loop, all measured
        at `H`) corrects several loops at once.
    descending_first : bool, optional
        Whether the loop was originally measured with the descending branch
        first (default True). Use `measured_descending_first` on the raw
        field values to determine this for a gridded loop.
    return_details : bool, optional
        If True, also return a dict with 'correction' ('positive_field' or
        'upper_branch'), 'smoothing_window' (points) and
        'pure_error_df_fraction' (default False).
    correction : {'positive_field', 'upper_branch'}, optional
        Apply this correction instead of choosing from the error curve
        (used to propagate noise through the same correction a loop
        received; default None, automatic choice).

    Returns
    -------
    M_cor : numpy.ndarray
        Corrected magnetization values after drift correction.
    details : dict
        Only when return_details=True (see above).

    Examples
    --------
    >>> H = np.linspace(-1, 1, 200)
    >>> M = measure_hysteresis(H)
    >>> M_cor = hyst_drift_correction(H, M)
    >>> plot(H, M, label='Original')
    >>> plot(H, M_cor, label='Drift Corrected')
    """
    details = {}
    if correction is None and np.ndim(M) > 1:
        raise ValueError('several loops are corrected at once only with the '
                         'correction given: each loop would choose its own')

    def _canonical(H, M):
        M_cor, info = _Me_drift_correction_canonical(H, M, correction)
        details.update(info)
        return M_cor

    if not descending_first:
        M_cor = _correct_in_measurement_order(H, M, _canonical)
    else:
        M_cor = _canonical(H, M)
    return (M_cor, details) if return_details else M_cor


def _Me_drift_correction_canonical(H, M, correction=None):
    """hyst_drift_correction for a loop in canonical (descending-first) order;
    returns the corrected magnetization and the details dict."""
    # split loop branches
    upper_branch, lower_branch = split_hyst_loop(H, M)
    # calculate Me
    Me = upper_branch[1][::-1] + lower_branch[1]

    loop_size = len(H) -1 
    half_loop_size = loop_size // 2
    quarter_loop_size = loop_size // 4
    # smoothing windows (odd numbers of grid points), shortened for loops
    # with fewer points per branch than the default windows
    def _odd_window(default):
        window = min(default, len(Me))
        return window if window % 2 else window - 1
    savgol_window = _odd_window(11)
    running_mean_window = _odd_window(7)
    if savgol_window < 5:
        raise ValueError('the loop has too few points per branch for the '
                         f'drift correction ({len(Me)}; at least 5 are needed)')
    # calculate the smoothed Me using Savitzky-Golay filter
    # which allows inplementation of a polynomial fit to the data within each window
    smoothed_Me = savgol_filter(Me, window_length=savgol_window, polyorder=2, mode='interp', axis=0)

    M_cor = copy.deepcopy(M)
    if correction is None:
        # determine whether the main drift field region
        main_drift_region = H[np.argmax(np.abs(smoothed_Me[:half_loop_size]))]
        positive_field_cor = abs(main_drift_region) > np.max(H) * 0.75
    elif correction in ('positive_field', 'upper_branch'):
        positive_field_cor = correction == 'positive_field'
    else:
        raise ValueError("correction must be 'positive_field', 'upper_branch' or None")

    if positive_field_cor:
        # if the ratio of drift in the high-field range (≥75% of the peak field) to the low-field range.
        # is high, then the positive field correction is applied
        for i in range(0, quarter_loop_size):
            M_cor[i] -= smoothed_Me[i]
            M_cor[loop_size - i] -= smoothed_Me[half_loop_size - i]

        centre_weight = float(savgol_coeffs(savgol_window, 2)[savgol_window // 2])
        return M_cor, {'correction': 'positive_field',
                       'smoothing_window': savgol_window,
                       'pure_error_df_fraction': 1.0 - centre_weight}
    else: 
        # if positive field correctionis not preferred, we do upper branch drift correction
        # calculate running mean of the error curve
        kernel = np.ones(running_mean_window) / running_mean_window
        if Me.ndim == 1:
            Me_running_mean = np.convolve(Me, kernel, mode='same')
        else:
            Me_running_mean = np.column_stack([np.convolve(m, kernel, mode='same') for m in Me.T])
        
        for i in range(len(Me_running_mean)):
            
            M_cor[i] = M[i] - Me_running_mean[i]
        return M_cor, {'correction': 'upper_branch',
                       'smoothing_window': running_mean_window,
                       'pure_error_df_fraction': 1.0 - 1.0 / running_mean_window}
    
def prorated_drift_correction(field, magnetization, descending_first=True):
    '''
    function to correct for the linear drift of a hysteresis loop
        take the difference between the magnetization measured at the maximum field on the upper and lower branches
        apply linearly prorated correction of M(H)
        this should be applied to the gridded data

    The prorated ramp runs in measurement-time order, and the arrays are
    expected in canonical order (descending upper branch first, as produced
    by `grid_hyst_loop`). For a loop originally measured from negative
    saturation, pass descending_first=False (detected from the raw field
    values with `measured_descending_first`) so the ramp is applied in true
    time order rather than with the opposite time sense.

    Parameters
    ----------
    field : numpy array
        field values, in canonical (descending-upper-branch-first) order
    magnetization : numpy array
        magnetization values
    descending_first : bool, optional
        Whether the loop was originally measured with the descending branch
        first (default True). Use `measured_descending_first` on the raw
        field values to determine this for a gridded loop.

    Returns
    -------
    corrected_magnetization : numpy array
        corrected magnetization values
    '''
    if not descending_first:
        return _correct_in_measurement_order(field, magnetization,
                                             prorated_drift_correction)

    field = np.array(field)
    magnetization = np.array(magnetization)
    upper_branch, lower_branch = split_hyst_loop(field, magnetization)

    # find the maximum field values for the upper and lower branches
    upper_branch_max_idx = np.argmax(upper_branch[0])
    lower_branch_max_idx = np.argmax(lower_branch[0])

    # find the difference between the magnetization values at the maximum field values
    M_ce = upper_branch[1][upper_branch_max_idx] - lower_branch[1][lower_branch_max_idx]

    # apply linearly prorated correction of M(H)
    # delta_M_i = M_ce * (i/(N-1) - 1/2) with 0-based i, which averages to zero
    # over the loop and removes the closure error M_ce between first and last points
    corrected_magnetization = [M_ce * (i/(len(field)-1) - 1/2) + magnetization[i] for i in range(len(field))]

    return np.array(corrected_magnetization)

def symmetric_averaging_drift_correction(field, magnetization):
    """
    Apply symmetric averaging drift correction to a hysteresis loop.

    This function corrects drift in magnetic hysteresis loop data by averaging the upper branch and
    the inverted lower branch of the magnetization curve, then adjusting for tip-to-tip separation.
    The corrected magnetization is constructed by concatenating the reversed, drift-corrected upper branch
    and its inverted counterpart, restoring symmetry to the loop.

    Parameters
    ----------
    field : array_like
        Array of applied magnetic field values for the hysteresis loop.
    magnetization : array_like
        Array of measured magnetization values corresponding to `field`.

    Returns
    -------
    corrected_magnetization : numpy.ndarray
        Array of drift-corrected magnetization values, symmetrically constructed for the full loop.

    Examples
    --------
    >>> field = np.linspace(-1, 1, 200)
    >>> magnetization = some_hysteresis_measurement(field)
    >>> corrected = symmetric_averaging_drift_correction(field, magnetization)
    """
    field = np.array(field)
    magnetization = np.array(magnetization)

    upper_branch, lower_branch = split_hyst_loop(field, magnetization)

    # average the upper and inverted lower branches
    averaged_upper_branch = (upper_branch[1] - lower_branch[1][::-1]) / 2

    # calculate tip-to-tip separation from both the upper and lower branches
    tip_to_tip_separation = (upper_branch[1][0] - lower_branch[1][0] + upper_branch[1][-1] - lower_branch[1][-1]) / 4
    # apply the tip-to-tip separation to the upper branch
    corrected_magnetization = averaged_upper_branch - tip_to_tip_separation

    # append back in the lower branch which should just be the inverted corrected upper branch
    corrected_magnetization = np.concatenate([corrected_magnetization[::-1], -corrected_magnetization[::-1]])

    return corrected_magnetization

def _inverse_field_model(H, chi_HF, Ms, a_1, a_2):
    """
    Evaluate the inverse-field approach-to-saturation model of the Institute
    for Rock Magnetism's processing software as a function of applied field.

    This function models the IRM signal as a sum of high-field linear susceptibility, 
    saturation magnetization, and non-linear correction terms with inverse field dependence.
    The model is commonly used for fitting high-field IRM data, especially for extracting 
    parameters such as high-field susceptibility (chi_HF) and saturation magnetization (Ms).

    Parameters
    ----------
    H : numpy.ndarray
        Array of applied magnetic field values (in Tesla).
    chi_HF : float
        High-field magnetic susceptibility. Converted to Tesla to match the unit of the field.
    Ms : float
        Saturation magnetization (in the same units as IRM).
    a_1 : float
        Coefficient for the H^(-1) non-linear correction term. Should be negative.
    a_2 : float
        Coefficient for the H^(-2) non-linear correction term. Should be negative.

    Returns
    -------
    IRM_fit : numpy.ndarray
        Array of fitted IRM values corresponding to each field value in `H`.

    Examples
    --------
    >>> H = np.linspace(0.1, 3, 100)  # field in Tesla, avoid zero for stability
    >>> fit = _inverse_field_model(H, chi_HF=0.02, Ms=1.2, a_1=-0.03, a_2=-0.01)
    >>> import matplotlib.pyplot as plt
    >>> plt.plot(H, fit)
    >>> plt.xlabel('Field (T)')
    >>> plt.ylabel('IRM fit')
    >>> plt.show()
    """
    
    chi_HF = chi_HF/(4*np.pi/1e7)
    return chi_HF * H + Ms + a_1 * H**(-1) + a_2 * H**(-2)

def _fabian_model(H, chi_HF, Ms, alpha, beta):
    '''
    function for calculating the Fabian non-linear fit

    Parameters
    ----------
    H : numpy array
        field values
    chi_HF : float
        high field susceptibility
    Ms : float
        saturation magnetization
    alpha : float
        coefficient of the H^(beta) term, needs to be negative
    beta : float
        exponent of the H^(beta) term, needs to be negative

    Returns
    -------
    numpy array
        fitted magnetization values for each field value in `H`
        (same shape as `H`)
    '''
    chi_HF = chi_HF/(4*np.pi/1e7) # convert to Tesla
    return chi_HF * H + Ms + alpha * H**beta



def hyst_approach_to_saturation_model(H, params, model=None):
    """
    Evaluate an approach-to-saturation model (Jackson and Solheid, 2010,
    section 7; Fabian, 2006) at the fields H.

    Parameters
    ----------
    H : array_like
        field values (tesla)
    params : dict
        the model parameters, as returned by `hyst_approach_to_saturation_fit`:
        'chi_HF' (SI) and 'Ms', with 'a_1' and 'a_2' for the inverse-field
        model M = chi_HF*H + Ms + a_1/H + a_2/H^2 or 'alpha' and 'beta' for
        the Fabian model M = chi_HF*H + Ms + alpha*H^beta
    model : {'inverse_field', 'Fabian', 'Fabian_fixed_beta'}, optional
        which model `params` describes; by default taken from
        params['model'] or inferred from the keys present

    Returns
    -------
    numpy.ndarray
        the model magnetization at each H, in the units of Ms
    """
    if model is None:
        model = params.get('model')
    if model is None:
        if 'a_1' in params and 'a_2' in params:
            model = 'inverse_field'
        elif 'alpha' in params:
            model = 'Fabian'
        else:
            raise ValueError('params holds no approach-to-saturation model: neither a_1/a_2 '
                             'nor alpha are present (a loop fitted linearly has no such '
                             'model to evaluate)')
    if model == 'IRM':
        model = 'inverse_field'
    if model == 'inverse_field':
        return _inverse_field_model(H, params['chi_HF'], params['Ms'], params['a_1'], params['a_2'])
    if model in ('Fabian', 'Fabian_fixed_beta'):
        beta = -2.0 if model == 'Fabian_fixed_beta' else params['beta']
        return _fabian_model(H, params['chi_HF'], params['Ms'], params['alpha'], beta)
    raise ValueError("model must be 'inverse_field', 'Fabian' or 'Fabian_fixed_beta'")


def _high_field_window(H, M, HF_cutoff, max_field_cutoff):
    """The four high-field segments of a loop folded into the first quadrant:
    |H| and sign-corrected M for HF_cutoff <= |H|/max|H| <= max_field_cutoff."""
    H = np.asarray(H, dtype=float)
    M = np.asarray(M, dtype=float)
    max_H = np.max(np.abs(H))
    index = (np.abs(H) >= HF_cutoff*max_H) & (np.abs(H) <= max_field_cutoff*max_H)
    return np.abs(H[index]), np.where(H[index] >= 0, M[index], -M[index]), max_H


def hyst_linear_hf_fit(field, magnetization, HF_cutoff=0.8, max_field_cutoff=HYST_TIP_CUTOFF):
    """
    Linear fit to the high-field part of a hysteresis loop.

    A straight line is fit through the four high-field segments (both
    branches, both polarities) folded into the first quadrant, between
    HF_cutoff and max_field_cutoff of the peak field. Its slope is the
    high-field susceptibility chi_HF of the paramagnetic or diamagnetic
    matrix and its intercept the saturation magnetization Ms of the
    ferromagnetic component, for a loop that is statistically linear over
    the window (see `hyst_saturation_test`). The ordinary least-squares
    standard errors of both are returned. Jackson and Solheid (2010,
    paragraph 59) note that the Ms and chi_HF standard errors "may be
    quantified through standard linear regression techniques, but in many
    cases the uncertainty due to incomplete saturation is much larger";
    these are the regression standard errors, appropriate only when the
    window is statistically linear. They treat the points as independent,
    which the gridded, drift-corrected loop the pipeline fits is not
    (gridding interpolates between measurements and the drift correction
    subtracts smoothed noise), so they understate the scatter of Ms
    between repeat measurements: by about 1.5x on a loop measured on its
    own grid, more when the measured fields fall between grid points.
    `process_hyst_loop` scales them by the factors of
    `hyst_saturation_null`, which measures this.

    Parameters
    ----------
    field, magnetization : array_like
        gridded loop (centered and drift corrected in the pipeline)
    HF_cutoff : float, optional
        lower edge of the window as a fraction of the peak field (default 0.8)
    max_field_cutoff : float, optional
        upper edge (default `HYST_TIP_CUTOFF`, 0.97)

    Returns
    -------
    dict
        'chi_HF' (SI: the raw slope in field units of tesla times
        mu_0 = 4*pi*1e-7, the inverse of the conversion in
        `hyst_slope_correction`), 'Ms' (the intercept, in the units of the
        magnetization), 'chi_HF_se', 'Ms_se', 'n_points' (points in the
        window) and 'residual_std'
    """
    assert len(field) == len(magnetization), 'Field and magnetization arrays must be the same length'
    assert 0 < HF_cutoff < 1, 'HF_cutoff must be between 0 and 1'
    HF_field, HF_magnetization, _ = _high_field_window(field, magnetization,
                                                       HF_cutoff, max_field_cutoff)
    n = len(HF_field)
    if n < 3:
        raise ValueError('at least 3 high-field points are needed for the linear fit')
    if np.unique(HF_field).size < 2:
        # every point at one field (a coarse loop whose window catches a
        # single grid step): no slope is defined, and the rank-deficient
        # polyfit of earlier versions returned an artifact
        raise ValueError('the high-field window holds points at a single field value, '
                         'so no slope can be fit; widen HF_cutoff or measure more finely')
    (slope, intercept), cov = np.polyfit(HF_field, HF_magnetization, 1, cov='unscaled')
    residuals = HF_magnetization - (slope*HF_field + intercept)
    residual_var = float(np.sum(residuals**2) / (n - 2))
    slope_se, intercept_se = np.sqrt(np.diag(cov) * residual_var)
    mu_0 = 4*np.pi/1e7
    return {'chi_HF': float(slope*mu_0), 'Ms': float(intercept),
            'chi_HF_se': float(slope_se*mu_0), 'Ms_se': float(intercept_se),
            'n_points': int(n), 'residual_std': float(np.sqrt(residual_var))}


def _approach_to_saturation_design(H, model, beta=None):
    """Design matrix of the approach-to-saturation model, linear in its
    parameters (Jackson and Solheid, 2010, equation 19): columns H, 1 and
    the nonlinear basis functions (H^-1 and H^-2 for the inverse-field
    model, H^beta for the Fabian model), so that M = design @ [slope, Ms, ...]."""
    H = np.asarray(H, dtype=float)
    if model == 'inverse_field':
        return np.column_stack([H, np.ones_like(H), H**-1, H**-2])
    return np.column_stack([H, np.ones_like(H), H**beta])


def _bounded_lstsq(A, y, lower, upper):
    """Least squares subject to box bounds: the unconstrained solution when
    it satisfies the bounds, otherwise the bounded-variable least-squares
    solution (both exact; no starting point or tolerance is involved)."""
    x = np.linalg.lstsq(A, y, rcond=None)[0]
    if np.all(x >= lower) and np.all(x <= upper):
        return x
    return lsq_linear(A, y, bounds=(lower, upper), method='bvls').x


def hyst_approach_to_saturation_fit(H, M, HF_cutoff=0.6, model='inverse_field', initial_guess=None,
                                   bounds=None, max_field_cutoff=HYST_TIP_CUTOFF, beta_grid=None,
                                   n_bootstrap=0, rng=None):
    '''
    Fit an approach-to-saturation model to the high-field part of a loop
    (Jackson and Solheid, 2010, section 7, doi:10.1029/2009GC002932; Fabian,
    2006, Physics of the Earth and Planetary Interiors 154, 299-307,
    doi:10.1016/j.pepi.2005.06.016).

    The models are linear in their parameters apart from the Fabian
    exponent beta, so they are solved by least squares (Jackson and
    Solheid, paragraphs 41-42) rather than by an iterative optimizer: the
    inverse-field model M = chi_HF*H + Ms + a_1/H + a_2/H^2 and the fixed-beta Fabian
    model M = chi_HF*H + Ms + alpha*H^-2 in one bounded least-squares
    solve each, and the free-beta Fabian model M = chi_HF*H + Ms +
    alpha*H^beta by solving for the other three parameters at each beta
    of a grid on [-2, -1] and keeping the beta of least misfit, as Jackson
    and Solheid (paragraph 43) and HystLab (Paterson et al., 2018) do.
    Beta is confined to that interval because the H^beta and constant
    basis functions become indistinguishable as beta approaches zero and
    the problem is singular there. The sign constraints a_1, a_2, alpha
    <= 0 that describe an approach to saturation are imposed as bounds.

    The uncertainty of Ms and chi_HF is estimated, when `n_bootstrap` > 0,
    by the bootstrap of Jackson and Solheid (paragraph 44): the high-field
    points are resampled with replacement and refit `n_bootstrap` times
    (including the beta search for the free-beta model) and the standard
    deviation and 2.5-97.5 percentile range of the refits are returned.
    They recommend this because the fitting problem is ill conditioned --
    the basis functions are strongly correlated over a typical window --
    so the parameters are far more uncertain than their least-squares
    standard errors suggest. As in Jackson and Solheid and HystLab, the
    resampling treats the high-field points as independent; on a gridded,
    drift-corrected loop neighboring residuals are correlated (gridding
    interpolates, the drift correction subtracts smoothed noise), so the
    measurement-noise part of the bootstrap uncertainty is somewhat
    understated. The ill-conditioning part, which dominates on
    unsaturated loops, is not affected.

    Parameters
    ----------
    H : numpy.ndarray
        Array of field values (tesla).
    M : numpy.ndarray
        Array of magnetization values.
    HF_cutoff : float, optional
        Fraction of max(|H|) defining the lower bound of the high-field
        region (default 0.6, the window the pipeline fits).
    model : {'inverse_field', 'Fabian', 'Fabian_fixed_beta'}, optional
        Model to fit (default 'inverse_field'): the inverse-field model of
        the Institute for Rock Magnetism processing software (Jackson and
        Solheid, equation 17), the Fabian (2006) power-law model (their
        equation 18), or the latter with beta fixed at -2. 'IRM' is
        accepted as the former name of 'inverse_field'.
    initial_guess : list of float, optional
        Ignored: the least-squares solution needs no starting point. Kept
        so that earlier calls still run; a warning is issued if it is given.
    bounds : tuple of array-like, optional
        (lower, upper) bounds per parameter in the order [chi_HF, Ms, a_1,
        a_2] (IRM), [chi_HF, Ms, alpha, beta] (Fabian) or [chi_HF, Ms,
        alpha] (fixed beta), in the units of the inputs (chi_HF in SI).
        Default: chi_HF unbounded (a diamagnetic matrix has negative
        chi_HF), Ms >= 0, a_1, a_2, alpha <= 0. Bounds on beta select the
        part of `beta_grid` that is used.
    max_field_cutoff : float, optional
        Upper edge of the fit window as a fraction of max(|H|) (default
        `HYST_TIP_CUTOFF`, 0.97: the IRM convention that keeps the loop
        tips out of the fit).
    beta_grid : array_like, optional
        Trial values of beta for the free-beta Fabian model (default 101
        values from -2 to -1; Jackson and Solheid step by 0.1, HystLab
        uses 100 values on the same interval).
    n_bootstrap : int, optional
        Number of bootstrap refits for the uncertainty of Ms and chi_HF
        (default 0: none; Jackson and Solheid use 1000). Each refit is one
        linear solve for the IRM and fixed-beta models (about 0.1 s per
        1000 refits) but a full beta search for the free-beta Fabian
        model (about 3 s per 1000 refits with the default 101-value grid).
    rng : numpy.random.Generator or int, optional
        Random generator or seed for the bootstrap.

    Returns
    -------
    dict
        Fit results with keys:
        - 'chi_HF', 'Ms', 'a_1', 'a_2' (inverse-field model) or
          'chi_HF', 'Ms', 'alpha', 'beta' (for Fabian variants); chi_HF is
          in SI units (the fitted slope in field units of tesla multiplied
          by mu_0), as returned by `hyst_linear_hf_fit`
        - 'Fnl_lin': float, F statistic for the improvement of the nonlinear fit
          over a linear fit (Jackson and Solheid, 2010, equation 21); values above
          ~3-3.5 indicate a statistically significant improvement for the
          4-parameter models (for 'Fabian_fixed_beta' the degrees of freedom are
          (1, N-3) and the 5% critical value is ~3.9-4.0)
        - 'Fnl_lin_p': its p-value from the F distribution with
          (p_nl - p_lin, N - p_nl) degrees of freedom. Because the nonlinear
          coefficients are constrained non-positive, the statistic is conservative
          under the null (saturated loops give values well below the critical
          value, occasionally marginally negative when the bounded fit is a hair
          worse than unconstrained least squares).
        - 'Ms_se', 'chi_HF_se': bootstrap standard deviations of Ms and
          chi_HF (NaN when n_bootstrap is 0)
        - 'Ms_ci95', 'chi_HF_ci95': (2.5th, 97.5th) percentiles of the
          bootstrap refits (NaN when n_bootstrap is 0)
        - 'beta_ci95': the same for beta of the free-beta model (None for
          the other models)
        - 'bootstrap': dict of the bootstrap samples ('Ms', 'chi_HF', and
          'beta' for the free-beta model) as arrays, or None
        - 'n_bootstrap', 'n_points': the numbers of refits and of points
          in the fit window
        - 'fit_success': True (kept for compatibility; the solution is exact)
        - 'fit_message': str
        - 'model': the model fitted, so that the result can be evaluated
          with `hyst_approach_to_saturation_model(H, result)`
    '''
    if model == 'IRM':
        model = 'inverse_field'    # the name used before PmagPy 5
    if model not in ('inverse_field', 'Fabian', 'Fabian_fixed_beta'):
        raise ValueError("model must be 'inverse_field', 'Fabian' or 'Fabian_fixed_beta'")
    if initial_guess is not None:
        warnings.warn('initial_guess is ignored: the approach-to-saturation '
                      'models are solved by least squares and need no starting '
                      'point', FutureWarning, stacklevel=2)
    HF_field, HF_magnetization, max_H = _high_field_window(H, M, HF_cutoff, max_field_cutoff)
    n_params = 3 if model == 'Fabian_fixed_beta' else 4
    n_points = len(HF_magnetization)
    if n_points < _MIN_HF_FIT_POINTS:
        raise ValueError(f'the high-field window holds {n_points} points; at '
                         f'least {_MIN_HF_FIT_POINTS} (three per segment, the '
                         f'minimum HystLab accepts and the same as the '
                         f'saturation test) are needed for the {model} fit')

    # normalize field and magnetization so the design matrix is well scaled
    # whatever the units; the solution is exact either way, this only
    # helps its conditioning
    m0 = float(np.max(np.abs(HF_magnetization))) or 1.0
    h0 = max_H
    field_n = HF_field / h0
    magnetization_n = HF_magnetization / m0
    mu_0 = 4*np.pi/1e7

    if bounds is None:
        bounds = ([-np.inf, 0, -np.inf, -np.inf], [np.inf, np.inf, 0, 0])
    lower_phys = np.asarray(list(bounds[0])[:n_params], dtype=float)
    upper_phys = np.asarray(list(bounds[1])[:n_params], dtype=float)

    def scale_factors(beta):
        # physical parameter = normalized parameter * factor; the model's
        # chi_HF is the raw slope times mu_0, so its factor carries m0/h0
        if model == 'inverse_field':
            return np.array([mu_0*m0/h0, m0, m0*h0, m0*h0**2])
        if model == 'Fabian_fixed_beta':
            return np.array([mu_0*m0/h0, m0, m0*h0**2])
        return np.array([mu_0*m0/h0, m0, m0/h0**beta])

    def solve(field_n, magnetization_n, beta=None):
        """Bounded least squares in normalized units; returns the physical
        parameters [chi_HF, Ms, ...] and the residual sum of squares."""
        if model == 'Fabian_fixed_beta':
            beta = -2.0
        factors = scale_factors(beta)
        k = 3 if model != 'inverse_field' else 4
        lower = lower_phys[:k] / factors
        upper = upper_phys[:k] / factors
        A = _approach_to_saturation_design(field_n, model, beta)
        x = _bounded_lstsq(A, magnetization_n, lower, upper)
        residual = magnetization_n - A @ x
        return x * factors, float(np.sum(residual**2)) * m0**2

    def fit(field_n, magnetization_n):
        if model != 'Fabian':
            params, ssd = solve(field_n, magnetization_n)
            beta = -2.0 if model == 'Fabian_fixed_beta' else None
            return params, beta, ssd
        best = None
        for beta in grid:
            params, ssd = solve(field_n, magnetization_n, beta)
            if best is None or ssd < best[2]:
                best = (params, float(beta), ssd)
        return best

    if model == 'Fabian':
        grid = np.linspace(-2, -1, 101) if beta_grid is None else np.asarray(beta_grid, dtype=float)
        if np.any(grid >= 0):
            raise ValueError('beta must be negative for an approach to saturation')
        if len(lower_phys) > 3:
            grid = grid[(grid >= lower_phys[3]) & (grid <= upper_phys[3])]
        if grid.size == 0:
            raise ValueError('no beta in beta_grid lies within the bounds on beta')

    params, beta, SSD_nl = fit(field_n, magnetization_n)
    chi_HF, Ms = float(params[0]), float(params[1])
    if model == 'inverse_field':
        a_1, a_2 = float(params[2]), float(params[3])
        final_result = {'chi_HF': chi_HF, 'Ms': Ms, 'a_1': a_1, 'a_2': a_2}
        nonlinear_fit = _inverse_field_model(HF_field, chi_HF, Ms, a_1, a_2)
    else:
        alpha = float(params[2])
        final_result = {'chi_HF': chi_HF, 'Ms': Ms, 'alpha': alpha, 'beta': beta}
        nonlinear_fit = _fabian_model(HF_field, chi_HF, Ms, alpha, beta)

    if Ms <= max(lower_phys[1], 0.0):
        warnings.warn(
            f'the {model} approach-to-saturation fit put Ms on its lower '
            'bound; the high-field curve has no resolvable ferromagnetic '
            'intercept and Ms from it is unreliable', RuntimeWarning, stacklevel=2)

    # Fnl_lin (Jackson and Solheid, 2010, equation 21) tests whether the nonlinear fit
    # significantly improves on a linear fit:
    # Fnl_lin = [(SSD_lin - SSD_nl)/(p_nl - p_lin)] / [SSD_nl/(N - p_nl)]
    # where p are the number of model parameters. Values above ~3-3.5 indicate a
    # statistically significant improvement from the nonlinear term(s).
    linear_fit_ANOVA = hyst_linear_fit_anova(HF_field, HF_magnetization)
    SSD_lin = linear_fit_ANOVA['SSD']
    SSD_nl = float(np.sum((HF_magnetization - nonlinear_fit) ** 2))
    p_lin = 2
    p_nl = n_params
    Fnl_lin = ((SSD_lin - SSD_nl) / (p_nl - p_lin)) / (SSD_nl / (n_points - p_nl))
    # its p-value from the F distribution with (p_nl - p_lin, N - p_nl)
    # degrees of freedom (Jackson and Solheid quote ~3-3.5 as the 95%
    # critical value for typical N; HystLab tests p against 0.05)
    Fnl_lin_p = float(f_distribution.sf(Fnl_lin, p_nl - p_lin, n_points - p_nl))
    final_result['Fnl_lin'] = float(Fnl_lin)
    final_result['Fnl_lin_p'] = Fnl_lin_p

    # bootstrap (Jackson and Solheid, 2010, paragraph 44): resample the
    # high-field points with replacement and refit
    nan_pair = (np.nan, np.nan)
    final_result.update({'Ms_se': np.nan, 'chi_HF_se': np.nan, 'Ms_ci95': nan_pair,
                         'chi_HF_ci95': nan_pair, 'beta_ci95': None, 'bootstrap': None})
    if n_bootstrap:
        generator = rng if isinstance(rng, np.random.Generator) else np.random.default_rng(rng)
        Ms_samples = np.empty(n_bootstrap)
        chi_samples = np.empty(n_bootstrap)
        beta_samples = np.empty(n_bootstrap) if model == 'Fabian' else None
        for i in range(n_bootstrap):
            draw = generator.integers(0, n_points, n_points)
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                params_i, beta_i, _ = fit(field_n[draw], magnetization_n[draw])
            chi_samples[i], Ms_samples[i] = params_i[0], params_i[1]
            if beta_samples is not None:
                beta_samples[i] = beta_i
        final_result.update({
            'Ms_se': float(np.std(Ms_samples, ddof=1)),
            'chi_HF_se': float(np.std(chi_samples, ddof=1)),
            'Ms_ci95': tuple(float(v) for v in np.percentile(Ms_samples, [2.5, 97.5])),
            'chi_HF_ci95': tuple(float(v) for v in np.percentile(chi_samples, [2.5, 97.5])),
            'beta_ci95': (tuple(float(v) for v in np.percentile(beta_samples, [2.5, 97.5]))
                          if beta_samples is not None else None),
            'bootstrap': {'Ms': Ms_samples, 'chi_HF': chi_samples,
                          **({'beta': beta_samples} if beta_samples is not None else {})}})
    final_result['n_bootstrap'] = int(n_bootstrap)
    final_result['model'] = model
    final_result['n_points'] = int(n_points)
    final_result['fit_success'] = True
    final_result['fit_message'] = ('bounded linear least squares'
                                   + (f' at each of {len(grid)} beta values' if model == 'Fabian' else ''))
    return _to_native_python(final_result)


# significant figures shown for each value in the hysteresis summary table
_HYST_TABLE_SIG_FIGS = 4


def _format_hyst_value(value, sig_figs=_HYST_TABLE_SIG_FIGS):
    """Format a summary-table value to a fixed number of significant figures.

    General format is used so that quantities spanning many decades (Ms of
    order 1 Am²/kg next to chi_HF of order 1e-8 m³/kg) each keep the same
    number of significant figures, switching to scientific notation only
    where fixed notation would lose them. None becomes an empty cell and
    non-numeric values (booleans, strings) are shown as-is.
    """
    if value is None:
        return ''
    if isinstance(value, (bool, np.bool_, str)):
        return str(value)
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    if np.isnan(value):
        return 'NaN'
    return f'{value:.{sig_figs}g}'


def _hyst_summary_table(summary, width, magn_unit=_DEFAULT_MAGN_UNIT):
    """Build a one-row Bokeh table of hysteresis summary parameters.

    Column headers spell out the unit of each parameter (see
    `_hyst_param_unit`); dimensionless parameters are headed by their name
    alone. Values are shown to `_HYST_TABLE_SIG_FIGS` significant figures;
    the full-precision values remain in the returned results dictionary.
    Columns are sized to their content (`width` is a minimum), so neither
    headers nor values are clipped.

    Shared by the full processing path and the decision-tree exits of
    process_hyst_loop, each of which passes only the parameters defined for
    its outcome. Returns the DataTable, so that a caller can place it in its
    own layout (`_show_hyst_summary_table` also displays it); None without
    Bokeh.
    """
    if not _HAS_BOKEH:
        return None
    cells = {name: _format_hyst_value(value) for name, value in summary.items()}
    source = ColumnDataSource({name: [text] for name, text in cells.items()})
    # give each column room for the longer of its header and its value
    # (about 7 px per character in Bokeh's default 12 px table font, plus
    # cell padding) and let the table be wider than the plot if the ~13
    # columns need it; otherwise Bokeh squeezes them into the plot width
    # and clips headers and values such as '2.059e-07'
    columns, total_width = [], 0
    for name in summary:
        title = _hyst_param_label(name, magn_unit)
        col_width = 7 * max(len(title), len(cells[name])) + 14
        columns.append(TableColumn(field=name, title=title, width=col_width))
        total_width += col_width
    data_table = DataTable(source=source, columns=columns,
                           width=max(width, total_width), height=100)
    data_table.index_position = None
    return data_table


def _show_hyst_summary_table(summary, width, magn_unit=_DEFAULT_MAGN_UNIT):
    """Display the one-row table of `_hyst_summary_table`, and return it."""
    data_table = _hyst_summary_table(summary, width, magn_unit)
    if data_table is not None:
        show(column(data_table))
    return data_table


# Values reported by process_hyst_loop for quantities that are undefined at
# the decision-tree exit for a statistically linear loop. The full key set is
# always present in the result so batch tables (process_hyst_loops) and the
# specimens-table writer keep a stable schema whether or not the exit was
# taken.
_HYST_UNDEFINED_RESULTS = {
    'loop_centering_results': None, 'centered_H': None, 'centered_M': None,
    'drift_corrected_M': None, 'drift_correction': None, 'slope_corrected_M': None,
    'loop_closure_test_results': None, 'loop_is_closed': None,
    'closure_state': None, 'HF_Mrh_fraction': np.nan,
    'HF_Mrh_fraction_se': np.nan, 'HF_Mrh_fraction_se_total': np.nan,
    'HF_Mrh_fraction_upper': np.nan,
    'HF_Mrh_fraction_Mr': np.nan,
    'HF_Mrh_fraction_Mmax': np.nan, 'closure_normalization': None,
    'low_quality': None,
    'loop_saturation_stats': None, 'loop_is_saturated': None,
    'M_sn': np.nan, 'Q': np.nan,
    'H': None, 'Mr': np.nan, 'Mrh': None, 'Mih': None, 'Me': None,
    'Brh': np.nan, 'sigma': np.nan, 'chi_HF': np.nan,
    'FNL60': np.nan, 'FNL70': np.nan, 'FNL80': np.nan,
    'Ms': np.nan, 'Bc': np.nan, 'M_sn_f': np.nan, 'Qf': np.nan,
    'Fnl_lin': None, 'plot': None,
    'Ms_se': np.nan, 'Ms_ci95': (np.nan, np.nan), 'chi_HF_se': np.nan,
    'chi_HF_ci95': (np.nan, np.nan), 'hf_fit': None, 'hf_fit_results': None,
    'summary': {}, 'summary_table': None,
    'Ms_linear': np.nan, 'Ms_linear_se': np.nan, 'chi_HF_linear': np.nan, 'linear_HF_cutoff': np.nan,
    'Ms_nonlinear': np.nan, 'Ms_nonlinear_se': np.nan, 'Ms_nonlinear_ci95': (np.nan, np.nan),
}


def _reject_removed_hyst_kwargs(function_name, kwargs):
    """Warn for `fit_open_loop`, accepted and ignored since open loops began
    to be processed in full and removed from the signatures in PmagPy 5, and
    raise for any other unknown keyword."""
    if not kwargs:
        return
    unknown = set(kwargs) - {'fit_open_loop'}
    if unknown:
        raise TypeError(f'{function_name}() got unexpected keyword arguments {sorted(unknown)}')
    warnings.warn('fit_open_loop is deprecated and ignored (open loops are processed in '
                  'full and flagged); it will be removed in PmagPy 6',
                  DeprecationWarning, stacklevel=3)


def _print_closure_flag(specimen_name, closure):
    """Print the -W- line for a loop that is open, or of unresolved closure,
    at high field."""
    label = f'{specimen_name}: ' if specimen_name else ''
    f = closure['HF_Mrh_fraction']
    se = closure['HF_Mrh_fraction_se']
    lo, hi = 100*closure['HF_cutoff'], 100*closure['max_field_cutoff']
    if np.isfinite(f):
        stat = (f'f_open = {100*f:.1f} +/- {100*se:.2g}% of Ms '
                f'(HF_Mrh_fraction: mean of the field-reflection-averaged Mrh '
                f'over {lo:.0f}-{hi:.0f}% of the peak field, divided by the '
                'fitted Ms')
        f_Mr = closure['HF_Mrh_fraction_Mr']
        if np.isfinite(f_Mr):
            stat += f'; {100*f_Mr:.1f}% of Mr)'
        else:
            stat += ')'
        se_total = closure.get('HF_Mrh_fraction_se_total', se)
        upper = closure.get('HF_Mrh_fraction_upper', np.nan)
        # the Ms term is worth stating when it is large, or when it is what
        # keeps an otherwise-closed loop indeterminate
        if se_total > se and (se_total > 1.5*se or closure['closure_state'] == 'indeterminate'):
            stat += (f'; +/- {100*se_total:.2g}% including the uncertainty of Ms, '
                     + (f'up to {100*upper:.1f}%' if np.isfinite(upper) else 'unbounded')
                     + ' with Ms taken two standard errors low, which the closed '
                     'verdict requires below the tolerance')
    elif closure.get('normalization') == 'Mmax':
        f_max, se_max = closure['HF_Mrh_fraction_Mmax'], closure['HF_Mrh_fraction_Mmax_se']
        stat = (f'the approach-to-saturation fit gave no usable Ms, so the '
                f'opening is sized against the largest moment the loop '
                f'reaches: {100*f_max:.1f} +/- {100*se_max:.2g}% of M_max '
                f'(mean of the field-reflection-averaged Mrh over '
                f'{lo:.0f}-{hi:.0f}% of the peak field')
        f_Mr = closure['HF_Mrh_fraction_Mr']
        stat += f'; {100*f_Mr:.1f}% of Mr)' if np.isfinite(f_Mr) else ')'
    else:
        stat = ('neither the fitted Ms nor the peak moment stands above the '
                'noise, so the high-field Mrh cannot be expressed as a '
                'fraction of either')
    if closure['criterion'] == 'SNR_HAR':
        stat = (f"SNR = {closure['SNR']:.1f} dB, HAR = {closure['HAR']:.1f} dB; "
                + stat)
    if closure['closure_state'] == 'open':
        print(f'-W- {label}loop is open at high field: {stat}; the high-field '
              'fit, and so Ms and chi_HF, are biased by the unsaturated fraction')
    else:
        print(f'-W- {label}loop closure at high field cannot be resolved: {stat}')


def _print_quality_flag(specimen_name, Q, Qf, threshold):
    """Print the -W- line for a loop whose quality factor is below the
    threshold at which the summary parameters become suspect."""
    label = f'{specimen_name}: ' if specimen_name else ''
    Qf_text = f', Qf = {Qf:.2f}' if np.isfinite(Qf) else ''
    print(f'-W- {label}low loop quality: Q = {Q:.2f}{Qf_text} (threshold '
          f'{threshold:g}; Q is the log10 signal-to-noise ratio of the loop, '
          'Qf that of its ferromagnetic part); the summary parameters '
          'should be treated with caution')


def process_hyst_loop(field, magnetization, specimen_name='', show_results_table=True, show_plot=True,
                      NL_fit=False, centering_protocol='legacy', *,
                      fit_linear_loop=False,
                      magn_unit=_DEFAULT_MAGN_UNIT, openness_tolerance=0.02,
                      closure_criterion='magnitude', quality_threshold=2.0,
                      n_bootstrap=1000, rng=0, make_plots=True, **deprecated_kwargs):
    """
    Process a magnetic hysteresis loop using the IRM decision tree workflow.

    This function performs a complete analysis of a hysteresis loop, including gridding, centering, drift correction,
    high-field correction, and extraction of key magnetic parameters. The workflow follows best practices in rock magnetism
    and outputs both a summary of results and a Bokeh plot visualizing the various processing steps.

    The inputs need not come from a MagIC measurements table: any pair of
    field and magnetization sequences (lists, arrays, or dataframe columns)
    can be processed. Inputs are passed through `sanitize_hyst_inputs`,
    so non-finite measurement pairs are dropped with a report, numeric
    strings are converted, and either field sweep order (starting from
    positive or negative saturation) is accepted.

    The steps follow the protocol of Jackson and Solheid (2010): gridding,
    the whole-loop linearity test (taken before centering, since a loop
    without ferromagnetic signal has no separable offsets), symmetry-based
    centering, drift correction from the error curve, then the high-field
    linearity tests on the centered and drift-corrected loop -- offset and
    drift correction are prerequisites of those tests, whose pure-error
    term is the residual branch mismatch (their sections 6-8). The tests
    use critical values of the F distribution at each window's degrees of
    freedom (alpha = 0.05, as in HystLab), and the nonlinear approach-to-
    saturation fit is applied only when every tested window rejects
    linearity; otherwise chi_HF and Ms come from the linear fit over the
    widest window that is statistically linear (Jackson and Solheid,
    paragraph 40). Windows that hold too few measured points are reported
    as untestable, and a loop with no testable window takes the linear fit
    from 60% of the peak field with a warning.

    One decision-tree exit terminates processing early: a loop that is
    statistically linear (whole-loop lack-of-fit test) is dominated by
    paramagnetic or diamagnetic material, so the ferromagnetic parameters
    are undefined and only the high-field susceptibility (from the
    whole-loop regression) is reported, with the full result key set and
    the undefined quantities as NaN/None so batch tables keep a stable
    schema. Passing fit_linear_loop=True overrides this exit.

    Loop closure at high field is tested (`hyst_closure_test`, after the
    high-field fit so that the opening can be expressed as a fraction of
    the fitted Ms) and reported, but does not stop processing: every
    parameter is computed for every loop. A loop that is still open at the
    highest fields contains an unsaturated high-coercivity fraction that
    biases the high-field fit and hence Ms and chi_HF, so open loops (and
    loops whose closure the data cannot resolve) are flagged with a printed
    '-W-' line quoting the openness statistic f_open, and 'closure_state',
    'HF_Mrh_fraction' and 'HF_Mrh_fraction_se' are returned for every loop
    so a batch can be filtered on them. `add_hyst_stats_to_specimens_table`
    can withhold the slope-dependent parameters of open loops from the
    MagIC columns.

    Loops whose quality factor Q, or that of the isolated ferromagnetic
    loop Qf, falls below `quality_threshold` are likewise flagged with a
    '-W-' line and 'low_quality' is set in the results, since their
    summary parameters are suspect. The default threshold of 2 coincides
    with the fixed level below which the centering step declines to apply
    the horizontal offset correction; changing `quality_threshold` moves
    the flag, not that correction.

    Parameters
    ----------
    field : array_like
        Array of applied magnetic field values in tesla (the chi_HF unit
        conversions assume tesla; a warning is printed if the values appear
        to be in mT or Oe).
    magnetization : array_like
        Array of magnetization values (same length as `field`), in any
        consistent unit; mass-normalized Am²/kg matches MagIC conventions.
        Report the unit of these values with `magn_unit` so that the plot
        and summary table are labeled correctly.
    specimen_name : str, optional
        Identifier for the specimen, used for labeling plots.
    show_results_table : bool, optional
        If True (default), display a summary table of key parameters using
        Bokeh. The table is built either way and returned as
        ``'summary_table'`` (its values as the ``'summary'`` dict).
    show_plot : bool, optional
        If True (default), display the Bokeh plot of the hysteresis loop and processing steps.
    NL_fit : bool, optional
        If True, force non-linear high-field fitting regardless of the
        saturation test result (default is False).
    centering_protocol : {'legacy', 'iterative'}, optional
        Centering workflow to apply before drift and high-field corrections.
        Defaults to 'legacy' for backward compatibility.
    fit_linear_loop : bool, optional
        If True, process a statistically linear loop in full rather than
        terminating with chi_HF only (default False). Useful when a weak
        ferromagnetic signal near the noise level is of interest despite
        the loop passing the whole-loop linearity test; the ferromagnetic
        parameters from such a loop should be interpreted alongside the
        quality statistics.
    magn_unit : str, optional
        Unit of the `magnetization` values, used to label the plot axis and
        the summary table headers (the moment parameters are reported in
        this unit and chi_HF in the susceptibility unit it implies, e.g.
        m³/kg for Am²/kg) and recorded in the results so that
        add_hyst_stats_to_specimens_table writes to the matching MagIC
        columns. None or the default is mass-normalized Am²/kg, the MagIC
        magn_mass convention; 'A/m' (volume-normalized) and 'Am²' (moment)
        are the other MagIC conventions. Spelling variants such as 'Am^2/kg'
        are accepted. The values themselves are not converted.
    openness_tolerance : float, optional
        f_open (high-field Mrh as a fraction of the fitted Ms) at and above
        which the loop is classified as open and flagged (default 0.02; see
        `hyst_closure_test`).
    closure_criterion : {'magnitude', 'SNR_HAR'}, optional
        Decision rule for the closure test (default 'magnitude'; 'SNR_HAR'
        is the HystLab rule, see `hyst_closure_test`).
    quality_threshold : float, optional
        Quality factor (Q or Qf) below which the loop is flagged as low
        quality (default 2.0, which coincides with the fixed level below
        which the horizontal offset correction is skipped; this parameter
        does not change that).
    n_bootstrap : int, optional
        Bootstrap refits used for the uncertainty of Ms and chi_HF when the
        approach-to-saturation fit is applied (default 1000, as in Jackson
        and Solheid, 2010; 0 to skip). The linear fit's uncertainties are
        its ordinary least-squares standard errors.
    rng : numpy.random.Generator or int, optional
        Random generator or seed for the bootstrap and for the noise
        propagation behind the closure statistic's standard error (default
        0, so that the reported Ms_se, chi_HF_se and HF_Mrh_fraction_se --
        which are written to the MagIC specimens table -- are reproducible
        from run to run; pass a Generator to draw differently).
    make_plots : bool, optional
        If True (default), build the Bokeh figure and the summary table
        (returned as 'plot' and 'summary_table'). False skips them, for a
        caller that wants only the numbers (a batch of loops): both are
        then None, nothing is shown whatever `show_plot` and
        `show_results_table` say, and every other result is the same.

    Notes
    -----
    Every parameter after `centering_protocol` is keyword-only, so that the
    signature can change without silently re-assigning positional
    arguments. `fit_open_loop`, accepted and ignored since open loops began
    to be processed in full, is no longer a parameter; passing it issues a
    DeprecationWarning and it will be an error in PmagPy 6.

    Returns
    -------
    results : dict
        Dictionary containing the following keys:
            - 'magn_unit': normalized unit of the magnetization (and so of
              the moment parameters below)
            - 'gridded_H': gridded field values
            - 'gridded_M': gridded magnetization values
            - 'linearity_test_results': results of the initial linearity test
            - 'loop_is_linear': whether the loop passes the linearity test
            - 'FNL': F statistic for whole-loop nonlinearity (lack-of-fit F ratio)
            - 'loop_centering_results': results of centering optimization
            - 'centered_H': centered field values
            - 'centered_M': centered magnetization values
            - 'drift_corrected_M': drift-corrected magnetization
            - 'slope_corrected_M': slope-corrected magnetization
            - 'loop_closure_test_results': results of closure test
            - 'loop_is_closed': whether the loop is closed
            - 'closure_state': 'closed', 'open' or 'indeterminate'
            - 'HF_Mrh_fraction', 'HF_Mrh_fraction_se': the openness
              statistic f_open (high-field Mrh as a fraction of the fitted
              Ms) and its standard error conditional on Ms
            - 'HF_Mrh_fraction_se_total': the same including the
              uncertainty of Ms (Ms_se), first order
            - 'HF_Mrh_fraction_upper': the bound the 'closed' verdict
              uses, the opening taken two standard errors high over Ms
              taken two standard errors low (see hyst_closure_test)
            - 'HF_Mrh_fraction_Mr': the same opening as a fraction of Mr
            - 'low_quality': whether Q or Qf is below `quality_threshold`
            - 'loop_saturation_stats': saturation test results
            - 'loop_is_saturated': whether some high-field window is
              statistically linear (None when no window could be tested)
            - 'M_sn', 'Q': quality metrics from centering
            - 'H', 'Mrh', 'Mih', 'Me': the gridded field (tesla) and the
              remanent and induced hysteretic magnetizations and the error
              curve on it (in `magn_unit`)
            - 'Mr': remanent magnetization, in `magn_unit`, read from the
              measured branches after the offset and drift corrections
              (`hyst_measured_branch_parameters`)
            - 'Brh': median field of Mrh (where Mrh falls to Mr/2), in
              tesla, from the measured branches
            - 'sigma': shape parameter (Fabian, 2003), dimensionless
            - 'chi_HF': high-field susceptibility, in the unit implied by
              `magn_unit` (m³/kg for mass-normalized Am²/kg)
            - 'FNL60', 'FNL70', 'FNL80': high-field nonlinearity F statistics for windows
              starting at 60%, 70%, and 80% of the maximum field
            - 'Ms': saturation magnetization, in `magn_unit`
            - 'Ms_se', 'chi_HF_se': standard errors of Ms and chi_HF (the
              bootstrap standard deviation for the approach-to-saturation
              fit, the least-squares standard error for the linear fit,
              scaled for the noise the gridding and drift correction left
              by `hyst_saturation_null`'s factors)
            - 'Ms_ci95', 'chi_HF_ci95': (2.5th, 97.5th) bootstrap
              percentiles (NaN for the linear fit or n_bootstrap=0)
            - 'hf_fit': the fit that gave Ms and chi_HF: 'linear' or the
              approach-to-saturation model used (HYST_MS_FITS describes them)
            - 'Ms_linear', 'Ms_linear_se', 'chi_HF_linear': the linear
              high-field fit from 'linear_HF_cutoff' of the peak field: the
              reported one's when hf_fit is 'linear', else the fit from
              HYST_LINEAR_MS_CUTOFF (70%), the Ms that instrument software
              reports
            - 'Ms_nonlinear', 'Ms_nonlinear_se', 'Ms_nonlinear_ci95': the
              approach-to-saturation fit from 60% of the peak field, with
              its bootstrap standard error and interval: the reported one's
              when hf_fit is 'inverse_field', else fitted beside the linear
              fit (NaN when the window holds too few points)
            - 'hf_fit_results': the result of that fit, without the
              bootstrap samples (call hyst_approach_to_saturation_fit
              directly for those)
            - 'Bc': coercive field, in tesla, from the zero crossings of
              the measured branches after the offset, drift and high-field
              corrections
            - 'M_sn_f', 'Qf': quality metrics for ferromagnetic component
            - 'Fnl_lin': F statistic for improvement of the nonlinear over the linear
              high-field fit (None if the loop is saturated and no nonlinear fit is made)
            - 'plot': Bokeh figure with overlaid processing steps
            - 'summary': dict of the parameters defined for this loop's
              outcome (what the results table shows)
            - 'summary_table': the one-row Bokeh DataTable of 'summary'
              (None without Bokeh)
    """
    _reject_removed_hyst_kwargs('process_hyst_loop', deprecated_kwargs)
    # clean the inputs (accepts lists/Series/text columns, drops non-finite
    # pairs, warns on apparent non-tesla field units)
    field, magnetization = sanitize_hyst_inputs(field, magnetization)
    # an initial magnetization curve measured before the loop is not part of it
    field, magnetization, n_initial = drop_hyst_initial_curve(field, magnetization)
    if n_initial:
        print(f'-I- {specimen_name}: the first {n_initial} measurements, an initial magnetization curve '
              'up to the peak field, are left out')
    magn_unit = _normalize_magn_unit(magn_unit)
    # record the original sweep order before gridding canonicalizes it: the
    # drift correction is time-order sensitive and needs to know whether the
    # loop was measured from positive or negative saturation
    descending_first = measured_descending_first(field)

    # first grid the data into symmetric field values
    grid_fields, grid_magnetizations = grid_hyst_loop(field, magnetization)
    warn_sparse_hyst_grid(grid_fields, specimen_name)

    # test linearity of the gridded loop before centering: for a loop with
    # no ferromagnetic signal the horizontal and vertical offsets cannot be
    # separated (Jackson and Solheid, 2010, paragraph 12) and the symmetry
    # search can return a spurious field offset, so the exit decision is
    # taken on the uncentered loop; a loop that carries ferromagnetic
    # signal fails this test by a wide margin whether or not it is offset
    loop_linearity_test_results = hyst_linearity_test(grid_fields, grid_magnetizations)

    if loop_linearity_test_results['loop_is_linear'] and not fit_linear_loop:
        # decision-tree exit (Jackson & Solheid, 2010): a statistically
        # linear loop is dominated by paramagnetic or diamagnetic material,
        # so the ferromagnetic parameters are undefined; processing
        # terminates with the high-field susceptibility from the whole-loop
        # regression (the same mu_0 conversion as hyst_linear_hf_fit) as the
        # reported result
        chi_HF = loop_linearity_test_results['slope'] * (4 * np.pi / 1e7)
        print(f'-I- loop is statistically linear (FNL = '
              f'{loop_linearity_test_results["FNL"]:.2f}): the loop is '
              'dominated by paramagnetic or diamagnetic material and only '
              'the high-field susceptibility is reported')
        p = None
        if _HAS_BOKEH and make_plots:
            p = plot_hyst_loop(grid_fields, grid_magnetizations,
                                     specimen_name, line_color='orange',
                                     label='raw loop (statistically linear)',
                                     return_figure=True, show_plot=show_plot,
                                     magn_unit=magn_unit)
        summary = {'chi_HF': chi_HF,
                   'FNL': loop_linearity_test_results['FNL']}
        summary_table = None
        if p is not None:
            table = _show_hyst_summary_table if show_results_table else _hyst_summary_table
            summary_table = table(summary, p.width, magn_unit=magn_unit)
        return {**_HYST_UNDEFINED_RESULTS,
                'magn_unit': magn_unit,
                'gridded_H': grid_fields,
                'gridded_M': grid_magnetizations,
                'measured_descending_first': descending_first,
                'linearity_test_results': loop_linearity_test_results,
                'loop_is_linear': True,
                'FNL': loop_linearity_test_results['FNL'],
                'centering_protocol': centering_protocol,
                'chi_HF': chi_HF,
                'plot': p,
                'summary': summary, 'summary_table': summary_table}

    # loop centering
    if centering_protocol not in ('legacy', 'iterative'):
        raise ValueError("centering_protocol must be either 'legacy' or 'iterative'")
    loop_centering_results = hyst_loop_centering(grid_fields, grid_magnetizations,
                                                 protocol=centering_protocol)

    # check if the quality factor Q is < 2
    if loop_centering_results['Q'] < 2:
        # in case the loop quality is bad, no field correction is applied:
        # the horizontal offset of a noisy, nearly linear loop is not
        # separable from its vertical offset (Jackson and Solheid, 2010,
        # paragraph 12) and the symmetry search returns a spurious field
        # shift. The vertical offset must then be re-estimated at zero
        # field shift, since the one found jointly with the discarded
        # shift carries an error of about slope * shift (ten times the
        # noise level on weak loops), which the drift correction would
        # pass straight into Mrh and the closure statistic
        loop_centering_results['opt_H_offset'] = 0
        if centering_protocol == 'iterative':
            # the same estimator the iterative protocol uses, at zero shift
            loop_centering_results['opt_M_offset'] = _branch_symmetry_mismatch(
                grid_fields, grid_magnetizations, H_shift=0.0)['M_shift']
        else:
            loop_centering_results['opt_M_offset'] = float(
                _loop_H_off(grid_fields, grid_magnetizations, 0.0)['M_shift'])
        loop_centering_results['centered_H'] = grid_fields
        loop_centering_results['centered_M'] = grid_magnetizations - loop_centering_results['opt_M_offset']

    centered_H, centered_M = loop_centering_results['centered_H'], loop_centering_results['centered_M']

    # drift correction, applied in the loop's true measurement-time order;
    # its smoothing removes part of the noise from the branch mismatch, and
    # the saturation tests below account for that in their degrees of freedom
    drift_corr_M, drift_correction_details = hyst_drift_correction(
        centered_H, centered_M, descending_first=descending_first,
        return_details=True)

    # Mrh, Mih and Me on the grid (Mr, Bc and Brh are read from the
    # measured branches below)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        H, _, Mrh, Mih, Me, _ = hyst_loop_components(centered_H, drift_corr_M)

    # check if the loop is saturated (high-field linearity tests on the
    # centered, drift-corrected loop; the raw field values let the test
    # know how many measurements each window actually holds)
    if loop_centering_results['opt_H_offset'] == 0:
        field_shifts = []
    elif centering_protocol == 'iterative':
        field_shifts = [step['delta_H_offset'] for step in loop_centering_results['iterations']]
    else:
        field_shifts = [loop_centering_results['opt_H_offset']]
    saturation_null = hyst_saturation_null(
        field, field_shifts, descending_first=descending_first,
        correction=drift_correction_details['correction'])
    loop_saturation_stats = hyst_saturation_test(
        centered_H, drift_corr_M, measured_field=field,
        pure_error_df_fraction=drift_correction_details['pure_error_df_fraction'],
        null_calibration=saturation_null)
    if NL_fit:
        loop_saturation_stats['loop_is_saturated'] = False  # force non-linear high-field fitting
    elif loop_saturation_stats['loop_is_saturated'] is None:
        # no window holds enough measurements to test: the two-parameter
        # linear fit over the widest window is the only defensible choice
        print('-W- no high-field window holds enough measured points for the '
              'saturation test; taking the linear high-field fit from 60% of '
              'the peak field without testing it')

    # high-field fit for chi_HF and Ms (before the closure test, which
    # expresses the opening as a fraction of the fitted Ms)
    take_linear_fit = (loop_saturation_stats['loop_is_saturated']
                       or loop_saturation_stats['loop_is_saturated'] is None)
    n_fit_window = len(_high_field_window(centered_H, drift_corr_M, 0.6, HYST_TIP_CUTOFF)[0])
    if not take_linear_fit and n_fit_window < _MIN_HF_FIT_POINTS:
        # the saturation test counts measured points and the fit uses grid
        # points, which can fall short of its minimum on a coarsely stepped
        # loop (or NL_fit was forced on one): the four-parameter fit is not
        # defensible, so take the linear fit and say so (the saturation
        # verdict itself stands)
        print(f'-W- the high-field window from 60% of the peak field holds '
              f'only {n_fit_window} grid points (fewer than '
              f'{_MIN_HF_FIT_POINTS}), too few for the approach-to-saturation '
              'fit; taking the linear high-field fit from 60% instead')
        take_linear_fit = True
    if take_linear_fit:
        # linear high field correction over the widest linear window, with
        # the least-squares standard errors of its parameters scaled for the
        # noise the gridding and drift correction left (hyst_saturation_null)
        linear_window = loop_saturation_stats['saturation_cutoff'] or 0.6
        hf_fit_results = hyst_linear_hf_fit(centered_H, drift_corr_M, linear_window)
        chi_HF, Ms = hf_fit_results['chi_HF'], hf_fit_results['Ms']
        se_factors = saturation_null.get(linear_window, {})
        Ms_se = hf_fit_results['Ms_se'] * se_factors.get('Ms_se_factor', 1.0)
        chi_HF_se = hf_fit_results['chi_HF_se'] * se_factors.get('chi_HF_se_factor', 1.0)
        Ms_ci95 = chi_HF_ci95 = (np.nan, np.nan)
        Fnl_lin = None
        hf_fit = 'linear'
        linear_HF_cutoff = linear_window
        Ms_linear, Ms_linear_se, chi_HF_linear = Ms, Ms_se, chi_HF
    else:
        # approach-to-saturation fit, with the bootstrap of Jackson and
        # Solheid (2010) for the uncertainty of Ms and chi_HF
        hf_fit_results = hyst_approach_to_saturation_fit(centered_H, drift_corr_M, 0.6, 'inverse_field',
                                                         n_bootstrap=n_bootstrap, rng=rng)
        chi_HF, Ms, Fnl_lin = hf_fit_results['chi_HF'], hf_fit_results['Ms'], hf_fit_results['Fnl_lin']
        Ms_se, chi_HF_se = hf_fit_results['Ms_se'], hf_fit_results['chi_HF_se']
        Ms_ci95, chi_HF_ci95 = hf_fit_results['Ms_ci95'], hf_fit_results['chi_HF_ci95']
        # the bootstrap samples (2 x n_bootstrap floats) are not carried
        # into every pipeline result; the summary statistics are
        hf_fit_results = {**hf_fit_results, 'bootstrap': None}
        hf_fit = 'inverse_field'
        # the linear high-field fit from 70% of the peak field, the Ms that
        # instrument software and IRM's processing report, is kept beside it
        linear_HF_cutoff = HYST_LINEAR_MS_CUTOFF
        linear = hyst_linear_hf_fit(centered_H, drift_corr_M, linear_HF_cutoff)
        se_factors = saturation_null.get(linear_HF_cutoff, {})
        Ms_linear = linear['Ms']
        Ms_linear_se = linear['Ms_se'] * se_factors.get('Ms_se_factor', 1.0)
        chi_HF_linear = linear['chi_HF']

    # Mr, Bc and Brh from the measurements, with the offsets and the drift
    # correction found on the grid applied to them
    branch_parameters = hyst_measured_branch_parameters(
        field, magnetization,
        H_offset=loop_centering_results['opt_H_offset'],
        M_offset=loop_centering_results['opt_M_offset'],
        grid_field=centered_H, drift_correction=centered_M - drift_corr_M,
        chi_HF=chi_HF)
    Mr, Brh = branch_parameters['Mr'], branch_parameters['Brh']

    # test loop closure at high field and flag the result; processing
    # continues regardless
    # the standard error of the closure statistic comes from propagating
    # the loop's measurement noise, generated at the measured fields, through
    # the gridding and the drift correction the loop received (the odd-part
    # estimate inside hyst_closure_test misses the smoothed noise the
    # correction adds to the even part of Mrh, and gridding correlates the
    # points); it shares the pipeline's seed with the bootstrap. The peak
    # moment is the fallback normalization when the fit gives no usable Ms
    closure_se = hyst_closure_se(
        field, magnetization, descending_first=descending_first,
        correction=drift_correction_details['correction'], rng=rng)
    loop_closure_test_results = hyst_closure_test(
        H, Mrh, Me=Me, Mr=Mr, Brh=Brh, Ms=Ms,
        M_max=float(np.max(np.abs(drift_corr_M))), criterion=closure_criterion,
        openness_tolerance=openness_tolerance,
        HF_Mrh_mean_se=closure_se['HF_Mrh_mean_se'], Ms_se=Ms_se)
    HF_Mrh_fraction = loop_closure_test_results['HF_Mrh_fraction']
    HF_Mrh_fraction_se = loop_closure_test_results['HF_Mrh_fraction_se']
    HF_Mrh_fraction_se_total = loop_closure_test_results['HF_Mrh_fraction_se_total']
    HF_Mrh_fraction_upper = loop_closure_test_results['HF_Mrh_fraction_upper']
    HF_Mrh_fraction_Mr = loop_closure_test_results['HF_Mrh_fraction_Mr']
    HF_Mrh_fraction_Mmax = loop_closure_test_results['HF_Mrh_fraction_Mmax']
    closure_normalization = loop_closure_test_results['normalization']
    closure_state = loop_closure_test_results['closure_state']
    if closure_state != 'closed':
        _print_closure_flag(specimen_name, loop_closure_test_results)

    # the approach-to-saturation Ms, with its bootstrap interval, is kept
    # when the linear fit gives Ms too (after the closure statistics, so
    # that a shared random generator gives those the same draws as before)
    if hf_fit == 'inverse_field':
        Ms_nonlinear, Ms_nonlinear_se, Ms_nonlinear_ci95 = Ms, Ms_se, Ms_ci95
    elif n_fit_window >= _MIN_HF_FIT_POINTS:
        nonlinear = hyst_approach_to_saturation_fit(centered_H, drift_corr_M, 0.6, 'inverse_field',
                                                    n_bootstrap=n_bootstrap, rng=rng)
        Ms_nonlinear, Ms_nonlinear_se = nonlinear['Ms'], nonlinear['Ms_se']
        Ms_nonlinear_ci95 = nonlinear['Ms_ci95']
    else:
        Ms_nonlinear, Ms_nonlinear_se, Ms_nonlinear_ci95 = np.nan, np.nan, (np.nan, np.nan)

     # apply high field correction
    slope_corr_M = hyst_slope_correction(centered_H, drift_corr_M, chi_HF)

    # calculate the Msn and Q factor for the ferromagentic component
    M_sn_f, Qf = hyst_quality_factor(centered_H, slope_corr_M)

    # flag a loop whose signal-to-noise ratio is too low for its summary
    # parameters to be trusted
    Q = loop_centering_results['Q']
    low_quality = bool((np.isfinite(Q) and Q < quality_threshold)
                       or (np.isfinite(Qf) and Qf < quality_threshold))
    if low_quality:
        _print_quality_flag(specimen_name, Q, Qf, quality_threshold)

    Bc = branch_parameters['Bc']

    # calculate the shape parameter of Fabian 2003 (undefined when Ms or Bc
    # could not be determined, e.g. Ms on its bound for a loop far from
    # saturation)
    E_hyst = branch_parameters['E_hyst']
    sigma = (float(np.log(E_hyst / 2 / Bc / Ms))
             if np.isfinite(Bc) and Bc > 0 and Ms > 0 and E_hyst > 0 else np.nan)

    p = None
    p_slope_corr = None
    if _HAS_BOKEH and make_plots:
        # plot original loop
        p = plot_hyst_loop(grid_fields, grid_magnetizations, specimen_name, line_color='orange', label='raw loop', 
                                 return_figure=True, show_plot=False,
                                 magn_unit=magn_unit)
        # plot centered loop
        p_centered = plot_hyst_loop(centered_H, centered_M, specimen_name, p=p, line_color='red', label=specimen_name+' offset corrected', 
                                          return_figure=True, show_plot=False)
        # plot drift corrected loop
        p_drift_corr = plot_hyst_loop(centered_H, drift_corr_M, specimen_name, p=p_centered, line_color='pink', label=specimen_name+' drift corrected', 
                                            return_figure=True, show_plot=False)
        # plot slope corrected loop
        p_slope_corr = plot_hyst_loop(centered_H, slope_corr_M, specimen_name, p=p_drift_corr, line_color='blue', label=specimen_name+' slope corrected', 
                                            return_figure=True, show_plot=False)
        # plot Mrh
        p_slope_corr.line(H, Mrh, line_color='green', legend_label='Mrh', line_width=1)
        p_slope_corr.line(H, Mih, line_color='purple', legend_label='Mih', line_width=1)
        p_slope_corr.line(H, Me, line_color='brown', legend_label='Me', line_width=1)
        if show_plot:
            show(p_slope_corr)
    results = {'magn_unit': magn_unit,
               'gridded_H': grid_fields,
               'gridded_M': grid_magnetizations,
               'measured_descending_first': descending_first,
               'linearity_test_results': loop_linearity_test_results,
               'loop_is_linear': loop_linearity_test_results['loop_is_linear'],
               'FNL': loop_linearity_test_results['FNL'],
               'loop_centering_results': loop_centering_results,
               'centering_protocol': centering_protocol,
               'centered_H': centered_H, 
               'centered_M': centered_M, 
               'drift_corrected_M': drift_corr_M,
               'drift_correction': drift_correction_details,
               'slope_corrected_M': slope_corr_M,
               'loop_closure_test_results': loop_closure_test_results,
                'loop_is_closed': loop_closure_test_results['loop_is_closed'],
                'closure_state': closure_state,
                'HF_Mrh_fraction': HF_Mrh_fraction,
                'HF_Mrh_fraction_se': HF_Mrh_fraction_se,
                'HF_Mrh_fraction_se_total': HF_Mrh_fraction_se_total,
                'HF_Mrh_fraction_upper': HF_Mrh_fraction_upper,
                'HF_Mrh_fraction_Mr': HF_Mrh_fraction_Mr,
                'HF_Mrh_fraction_Mmax': HF_Mrh_fraction_Mmax,
                'closure_normalization': closure_normalization,
                'low_quality': low_quality,
               'loop_saturation_stats': loop_saturation_stats,
                'loop_is_saturated': loop_saturation_stats['loop_is_saturated'],
               'M_sn':loop_centering_results['M_sn'],
               'Q': loop_centering_results['Q'],
               'H': H, 'Mr': Mr, 'Mrh': Mrh, 
               'Mih': Mih, 'Me': Me, 'Brh': Brh, 'sigma': sigma,
               'chi_HF': chi_HF, 
               'FNL60': loop_saturation_stats['FNL60'],
               'FNL70': loop_saturation_stats['FNL70'],
               'FNL80': loop_saturation_stats['FNL80'],
               'Ms': Ms, 'Ms_se': Ms_se, 'Ms_ci95': Ms_ci95,
               'chi_HF_se': chi_HF_se, 'chi_HF_ci95': chi_HF_ci95,
               'hf_fit': hf_fit, 'hf_fit_results': hf_fit_results,
               'Ms_linear': Ms_linear, 'Ms_linear_se': Ms_linear_se, 'chi_HF_linear': chi_HF_linear,
               'linear_HF_cutoff': linear_HF_cutoff,
               'Ms_nonlinear': Ms_nonlinear, 'Ms_nonlinear_se': Ms_nonlinear_se,
               'Ms_nonlinear_ci95': Ms_nonlinear_ci95,
               'Bc': Bc, 'M_sn_f': M_sn_f,
               'Qf': Qf, 'Fnl_lin': Fnl_lin,
               'plot': p}
    results['summary'] = {
        'Mr': Mr, 'Ms': Ms, 'Ms_se': Ms_se, 'Ms_linear': Ms_linear, 'Ms_nonlinear': Ms_nonlinear,
        'Bc': Bc, 'Brh': Brh, 'sigma': sigma,
        'Q': loop_centering_results['Q'], 'Qf': Qf, 'chi_HF': chi_HF,
        'FNL60': loop_saturation_stats['FNL60'],
        'FNL70': loop_saturation_stats['FNL70'],
        'FNL80': loop_saturation_stats['FNL80'],
        'HF_Mrh_fraction': HF_Mrh_fraction,
    }
    results['summary_table'] = None
    if _HAS_BOKEH and p_slope_corr is not None:
        table = _show_hyst_summary_table if show_results_table else _hyst_summary_table
        results['summary_table'] = table(results['summary'], p_slope_corr.width, magn_unit=magn_unit)
    return results

def process_hyst_loops(
    hyst_experiments,
    measurements,
    field_col="meas_field_dc",
    magn_col="magn_mass",
    show_results_table=True,
    show_plots=True,
    centering_protocol='legacy',
    *,
    NL_fit=False,
    fit_linear_loop=False,
    magn_unit=None,
    openness_tolerance=0.02,
    closure_criterion='magnitude',
    quality_threshold=2.0,
    n_bootstrap=1000,
    rng=0,
    make_plots=True,
    **deprecated_kwargs,
):
    """
    Process multiple hysteresis loops in batch.

    Parameters
    ----------
    hyst_experiments : DataFrame
        Must contain columns "experiment" and "specimen".
    measurements : DataFrame
        Must contain an "experiment" column and the data columns.
    field_col : str, optional
        Name of the column in `measurements` holding field values.
        Defaults to "meas_field_dc".
    magn_col : str, optional
        Name of the column in `measurements` holding magnetization values.
        Defaults to "magn_mass".
    show_results_table : bool, optional
        If True, display the summary table below each plot.
    show_plots : bool, optional
        If True, display the hysteresis plots for each specimen.
    centering_protocol : {'legacy', 'iterative'}, optional
        Centering workflow to pass through to process_hyst_loop.
        Defaults to 'legacy' for backward compatibility.
    NL_fit : bool, optional
        Passed through to process_hyst_loop: force the approach-to-saturation
        fit whatever the saturation test says (default False). This and
        every later parameter are keyword-only; `fit_open_loop` is accepted
        with a DeprecationWarning and ignored (see process_hyst_loop).
    fit_linear_loop : bool, optional
        Passed through to process_hyst_loop: if True, statistically linear
        loops are processed in full rather than terminating with chi_HF
        only (default False).
    openness_tolerance : float, optional
        Passed through to process_hyst_loop: f_open at and above which a
        loop is classified as open (default 0.02).
    closure_criterion : {'magnitude', 'SNR_HAR'}, optional
        Passed through to process_hyst_loop (default 'magnitude').
    quality_threshold : float, optional
        Passed through to process_hyst_loop: Q or Qf below which a loop is
        flagged as low quality (default 2.0).
    n_bootstrap : int, optional
        Passed through to process_hyst_loop: bootstrap refits for the
        uncertainty of Ms and chi_HF from the approach-to-saturation fit
        (default 1000; 0 to skip, which is faster for large batches but
        also leaves Ms_se undefined on that path, so that the closure
        test's 'closed' verdict no longer includes the uncertainty of Ms
        and loops close more readily -- see hyst_closure_test).
    rng : numpy.random.Generator or int, optional
        Passed through to process_hyst_loop: generator or seed for the
        bootstrap (default 0, reproducible; a Generator passed here is
        shared by all loops of the batch).
    make_plots : bool, optional
        Passed through to process_hyst_loop: False skips building each
        loop's figure and summary table, for the numbers alone (default
        True).
    magn_unit : str, optional
        Unit of the values in `magn_col`, used to label the plots and the
        summary table headers and recorded in the results so that
        add_hyst_stats_to_specimens_table writes to the matching MagIC
        columns. By default the unit is taken from the MagIC column name
        (magn_mass -> Am²/kg, magn_volume -> A/m, magn_moment -> Am²,
        magn_uncal -> uncalibrated). For a column name outside these
        conventions a warning is issued and Am²/kg is assumed; pass
        `magn_unit` explicitly in that case.

    Returns
    -------
    results_df : pandas.DataFrame
        DataFrame with hysteresis results for each experiment.
        Has a numeric index with 'specimen' and 'experiment' as columns.
        Column names carry no units: the moment parameters (Ms, Mr) are in
        the unit recorded in the 'magn_unit' column, the characteristic
        fields (Bc, Brh) are in tesla, and chi_HF is in the susceptibility
        unit implied by 'magn_unit' (m³/kg for mass-normalized Am²/kg).
    """
    _reject_removed_hyst_kwargs('process_hyst_loops', deprecated_kwargs)
    if magn_unit is None:
        if magn_col not in _MAGN_COL_UNITS:
            warnings.warn(
                f"magnetization column '{magn_col}' is not a MagIC "
                "convention (magn_mass, magn_volume, magn_moment, "
                "magn_uncal), so its "
                f"unit cannot be inferred; assuming {_DEFAULT_MAGN_UNIT}. "
                "Pass magn_unit to label the output correctly.",
                stacklevel=2)
        magn_unit = _MAGN_COL_UNITS.get(magn_col, _DEFAULT_MAGN_UNIT)
    results = []
    for _, row in hyst_experiments.iterrows():
        exp = row["experiment"]
        spec = row["specimen"]
        df = (
            measurements[measurements["experiment"] == exp]
            .reset_index(drop=True)
        )
        res = process_hyst_loop(
            df[field_col].values,
            df[magn_col].values,
            spec,
            show_results_table=show_results_table,
            show_plot=show_plots,
            centering_protocol=centering_protocol,
            NL_fit=NL_fit,
            fit_linear_loop=fit_linear_loop,
            magn_unit=magn_unit,
            openness_tolerance=openness_tolerance,
            closure_criterion=closure_criterion,
            quality_threshold=quality_threshold,
            n_bootstrap=n_bootstrap,
            rng=rng,
            make_plots=make_plots,
        )
        res['specimen'] = spec
        res['experiment'] = exp
        res['processed_by'] = pmagpy_version
        results.append(res)
    results_df = pd.DataFrame(results)
    n = len(results_df)
    if n:
        states = results_df['closure_state']
        n_open = int((states == 'open').sum())
        n_ind = int((states == 'indeterminate').sum())
        n_lin = int(results_df['loop_is_linear'].fillna(False).astype(bool).sum())
        n_lowq = int(results_df['low_quality'].fillna(False).astype(bool).sum())
        print(f'-I- {n_open} of {n} loops open at high field, {n_ind} of '
              f'unresolved closure, {n_lin} statistically linear, {n_lowq} of '
              f"low quality; see the 'closure_state', 'HF_Mrh_fraction', "
              "'loop_is_linear' and 'low_quality' columns")
    return results_df


# method code of the specimens rows that carry hysteresis parameters
HYST_METHOD_CODES = 'LP-HYS'


#: the hysteresis-loop columns of a specimens row: what a loop's result replaces
_HYST_LOOP_COLUMNS = ('hyst_ms_mass', 'hyst_ms_volume', 'hyst_ms_moment', 'hyst_mr_mass',
                      'hyst_mr_volume', 'hyst_mr_moment', 'hyst_xhf', 'hyst_xhf_mass',
                      'hyst_xhf_volume', 'hyst_bc', 'hyst_bc_offset', 'hyst_mr_ms',
                      'hyst_bcr_bc', 'hyst_sq', 'hyst_ss', 'hyst_th')


def hyst_ms_method(hf_fit, linear_HF_cutoff=np.nan):
    """
    How a hysteresis result's Ms was found, in words, from process_hyst_loop's
    'hf_fit' and 'linear_HF_cutoff' (HYST_MS_FITS); '' when hf_fit is not
    given (a statistically linear loop has no Ms).

    MagIC's method codes have none for an approach-to-saturation fit, so
    add_hyst_stats_to_specimens_table writes this to the description
    ('Ms_method'), with both Ms values.
    """
    if not isinstance(hf_fit, str) or hf_fit not in HYST_MS_FITS:
        return ''
    text = HYST_MS_FITS[hf_fit]
    if hf_fit == 'linear':
        try:
            cutoff = float(linear_HF_cutoff)
        except (TypeError, ValueError):
            cutoff = np.nan
        if np.isfinite(cutoff):
            text += f' from {100 * cutoff:.0f}% of the peak field'
    return text


def _clear_hyst_loop_result(specimens_df, position):
    """Blank the hysteresis-loop columns (_HYST_LOOP_COLUMNS) of the row at
    `position` and drop its SM-* method codes, which describe how an earlier
    processing reached its values (in place)."""
    for col in _HYST_LOOP_COLUMNS:
        if col in specimens_df.columns:
            specimens_df.iloc[position, specimens_df.columns.get_loc(col)] = np.nan
    if 'method_codes' in specimens_df.columns:
        specimens_df['method_codes'] = specimens_df['method_codes'].astype(object)
        col = specimens_df.columns.get_loc('method_codes')
        codes = specimens_df.iloc[position, col]
        if isinstance(codes, str):
            kept = [c.strip() for c in codes.split(':') if c.strip() and not c.strip().startswith('SM-')]
            specimens_df.iloc[position, col] = ':'.join(kept) if kept else np.nan


def add_hyst_stats_to_specimens_table(specimens_df, hyst_results, overwrite=True,
                                      exclude_open=False):
    '''
    Return a copy of the specimens table with hysteresis results added.

    The input DataFrame is not modified. Assign the return value to
    update your table, e.g.:
        specimens = add_hyst_stats_to_specimens_table(specimens, hyst_results)

    A loop's result goes to the first row that names its experiment and
    holds no direction, intensity or anisotropy tensor, else to a new row
    for the experiment carrying the specimen's identity columns.

    Parameters
    ----------
    specimens_df : pandas.DataFrame
        dataframe with the specimens data
    hyst_results : pandas.DataFrame or dict
        DataFrame with hysteresis results including 'specimen' and
        'experiment' columns, as output from rmag.process_hyst_loops.
        Has a numeric index (one row per experiment). The 'magn_unit'
        column selects the MagIC columns that receive Ms, Mr and chi_HF:
        Am²/kg -> hyst_ms_mass/hyst_mr_mass/hyst_xhf_mass (m³/kg),
        A/m -> hyst_ms_volume/hyst_mr_volume/hyst_xhf_volume (SI),
        Am² -> hyst_ms_moment/hyst_mr_moment/hyst_xhf (m³). Results
        without this column (written by earlier versions) are taken to be
        mass-normalized.
        A single loop's results dict from rmag.process_hyst_loop is accepted
        too, once its 'specimen' and 'experiment' entries have been set.
    overwrite : bool, optional
        If True (default), existing MagIC column values and description stats
        are replaced with new values from hyst_results. If False, existing
        rows are preserved as-is and new rows are appended with the
        hyst results.
    exclude_open : bool, optional
        If True, Ms, Bc and chi_HF of loops whose 'closure_state' is 'open'
        are written as NaN in the MagIC columns (their high-field fit is
        biased by the unsaturated fraction), and Ms_se, chi_HF_se and the
        Ms-dependent HF_Mrh_fraction_se_total and HF_Mrh_fraction_upper as
        NaN in the description JSON; Mr is kept. The closure statistics go to
        the description JSON either way. Default False: every value is
        written.

    The row a loop's result is written to is that loop's: its hysteresis
    columns that an earlier processing wrote (Ms, Mr, Bc, the high-field
    susceptibility in any normalization, hyst_bc_offset, hyst_mr_ms,
    hyst_bcr_bc, hyst_sq, hyst_ss, hyst_th) are cleared, and so are its SM-*
    method codes (e.g. SM-REG-LIN:SM-SLOPE of IRM's processing), before the
    result is written. hyst_bc_offset is the field offset the loop centering
    removed (tesla) and hyst_mr_ms is Mr/Ms; hyst_bcr_bc is recomputed when
    the row has hyst_bcr. hyst_bcr itself (from a backfield curve) is kept.

    Ms is the reported fit's ('hf_fit': the approach-to-saturation fit when
    the high field is not linear, as Jackson and Solheid (2010) prescribe).
    MagIC has no method code for that fit, so the description records it
    in words ('Ms_method', hyst_ms_method), beside 'hf_fit', and holds both
    estimates: 'Ms_linear' (with 'Ms_linear_se' and 'linear_HF_cutoff') and
    'Ms_nonlinear' (with 'Ms_nonlinear_se' and 'Ms_nonlinear_ci95').

    Returns
    -------
    specimens_df : pandas.DataFrame
        A new DataFrame with hysteresis results added. The results go to
        the row whose 'experiments' cell names the loop's experiment, which
        gets the method code LP-HYS. When there is no such row (or
        overwrite is False) a row is added for the experiment, carrying the
        specimen's identity columns (specimen, sample, citations, ...) but
        none of the method codes, description or results of its other
        rows.

    Raises
    ------
    ValueError
        If a row's 'magn_unit' is not one of the MagIC conventions, since
        there is then no specimens column that can hold Ms and Mr without
        misstating their unit.
    '''

    specimens_df = specimens_df.copy()
    if isinstance(hyst_results, dict):
        if 'specimen' not in hyst_results or 'experiment' not in hyst_results:
            raise ValueError("a results dict needs 'specimen' and 'experiment' "
                             "entries to find its specimens row")
        one = {key: value for key, value in hyst_results.items()
               if np.ndim(value) == 0 and key != 'plot'}
        one.setdefault('processed_by', pmagpy_version)
        hyst_results = pd.DataFrame([one])

    # the MagIC columns for Ms, Mr and chi_HF depend on the magnetization
    # unit of each result row (see _MAGN_UNIT_MAGIC_SUFFIX); Bc is always in
    # tesla. The data model holds the high-field susceptibility in
    # hyst_xhf_mass (m³/kg), hyst_xhf_volume (SI) and hyst_xhf (m³,
    # moment-based), matching the units of _HYST_CHI_UNITS.
    hyst_results = hyst_results.copy()
    if 'magn_unit' not in hyst_results.columns:
        hyst_results['magn_unit'] = _DEFAULT_MAGN_UNIT
    hyst_results['magn_unit'] = hyst_results['magn_unit'].map(
        _normalize_magn_unit)
    unrecognized = set(hyst_results['magn_unit']) - set(_MAGN_UNIT_MAGIC_SUFFIX)
    if unrecognized:
        raise ValueError(
            f'magn_unit {sorted(unrecognized)} has no MagIC specimens '
            'column for Ms and Mr; the MagIC conventions are '
            f'{list(_MAGN_UNIT_MAGIC_SUFFIX)}')

    def magic_columns(magn_unit):
        suffix = _MAGN_UNIT_MAGIC_SUFFIX[magn_unit]
        # the moment-based susceptibility column carries no suffix
        xhf_col = 'hyst_xhf' if suffix == 'moment' else f'hyst_xhf_{suffix}'
        return [f'hyst_ms_{suffix}', f'hyst_mr_{suffix}', 'hyst_bc', xhf_col]

    result_keys_MagIC = ['Ms', 'Mr', 'Bc', 'chi_HF']
    MagIC_columns = sorted({col for unit in set(hyst_results['magn_unit'])
                            for col in magic_columns(unit)} | {'hyst_bc_offset', 'hyst_mr_ms'})

    additional_keys = ['Q', 'Qf', 'sigma',
                'Brh', 'FNL', 'FNL60', 'FNL70', 'FNL80',
                'Fnl_lin', 'loop_is_linear', 'loop_is_closed', 'closure_state',
                'HF_Mrh_fraction', 'HF_Mrh_fraction_se', 'HF_Mrh_fraction_se_total',
                'HF_Mrh_fraction_upper',
                'HF_Mrh_fraction_Mr',
                'HF_Mrh_fraction_Mmax', 'closure_normalization',
                'low_quality', 'loop_is_saturated',
                'Ms_se', 'chi_HF_se', 'hf_fit',
                'Ms_linear', 'Ms_linear_se', 'chi_HF_linear', 'linear_HF_cutoff',
                'Ms_nonlinear', 'Ms_nonlinear_se', 'Ms_nonlinear_ci95',
                'magn_unit', 'processed_by']

    # ensure MagIC columns exist in specimens_df
    for col in MagIC_columns:
        if col not in specimens_df.columns:
            specimens_df[col] = np.nan
    if 'description' not in specimens_df.columns:
        specimens_df['description'] = np.nan

    # Coerce target columns so scalar writes succeed across pandas versions.
    # MagIC tables are read as text, so these arrive as string dtype under
    # pandas >= 3.0 (future.infer_string), which rejects assigning a float
    # (numeric stats) or a description string into a string-dtype column.
    for col in sorted(set(MagIC_columns) | (set(_HYST_LOOP_COLUMNS) & set(specimens_df.columns))):
        specimens_df[col] = pd.to_numeric(specimens_df[col], errors='coerce')
    specimens_df['description'] = specimens_df['description'].astype(object)

    for _, row in hyst_results.iterrows():
        specimen_name = row['specimen']
        experiment_name = row['experiment']
        # colon-delimited 'experiments' cells (several experiments per row)
        # must match the single experiment name, so use the shared token
        # matching rather than exact equality; a row that holds a direction,
        # intensity or anisotropy tensor is not the loop's
        mask = _rock_magnetic_rows(specimens_df, experiment_name)

        if overwrite and mask.any():
            ipos = mask.values.nonzero()[0][0]
        else:
            # no row for this experiment (or overwrite=False): add one that
            # carries the specimen's identity columns only, so the
            # hysteresis results are not mixed with another row's results,
            # method codes or description
            specimens_df = _append_specimen_row(
                specimens_df, _specimen_identity_row(specimens_df, specimen_name,
                                                     experiment_name, HYST_METHOD_CODES,
                                                     require_specimen=False))
            ipos = len(specimens_df) - 1
        _set_row_method_codes(specimens_df, ipos, HYST_METHOD_CODES)

        _clear_hyst_loop_result(specimens_df, ipos)

        # write MagIC columns (Ms and Mr go to the columns for this row's
        # magnetization unit); optionally withhold the slope-dependent
        # parameters of open loops, and their standard errors below
        withhold = (exclude_open and row.get('closure_state') == 'open')
        written = {}
        for result_key, col in zip(result_keys_MagIC,
                                   magic_columns(row['magn_unit'])):
            value = row[result_key]
            if withhold and result_key in ('Ms', 'Bc', 'chi_HF'):
                value = np.nan
            specimens_df.iloc[ipos, specimens_df.columns.get_loc(col)] = value
            written[result_key] = value
        centering = row.get('loop_centering_results')
        H_offset = centering.get('opt_H_offset', np.nan) if isinstance(centering, dict) else np.nan
        Ms, Mr, Bc = (pd.to_numeric(written[key], errors='coerce') for key in ('Ms', 'Mr', 'Bc'))
        specimens_df.iloc[ipos, specimens_df.columns.get_loc('hyst_bc_offset')] = H_offset
        specimens_df.iloc[ipos, specimens_df.columns.get_loc('hyst_mr_ms')] = (
            Mr / Ms if np.isfinite(Ms) and Ms > 0 and np.isfinite(Mr) else np.nan)
        if 'hyst_bcr' in specimens_df.columns:
            Bcr = pd.to_numeric(specimens_df.iloc[ipos, specimens_df.columns.get_loc('hyst_bcr')],
                                errors='coerce')
            if np.isfinite(Bcr) and np.isfinite(Bc) and Bc > 0:
                if 'hyst_bcr_bc' not in specimens_df.columns:
                    specimens_df['hyst_bcr_bc'] = np.nan
                specimens_df.iloc[ipos, specimens_df.columns.get_loc('hyst_bcr_bc')] = Bcr / Bc

        # merge the additional stats into the description cell using the
        # shared 'free text | JSON' convention, so hysteresis and unmixing
        # writers can round-trip each other's cells. parse_specimen_description
        # also reads legacy Python-dict cells written by older versions.
        additional_stats_dict = {key: row[key] for key in additional_keys
                                 if key in row.index}
        method = hyst_ms_method(row.get('hf_fit'), row.get('linear_HF_cutoff'))
        if method:
            additional_stats_dict['Ms_method'] = method
        if withhold:
            for key in ('Ms_se', 'chi_HF_se', 'HF_Mrh_fraction_se_total', 'HF_Mrh_fraction_upper',
                        'Ms_linear', 'Ms_linear_se', 'chi_HF_linear', 'Ms_nonlinear', 'Ms_nonlinear_se'):
                if key in additional_stats_dict:
                    additional_stats_dict[key] = np.nan
            if 'Ms_nonlinear_ci95' in additional_stats_dict:
                additional_stats_dict['Ms_nonlinear_ci95'] = (np.nan, np.nan)
        desc_col = specimens_df.columns.get_loc('description')
        text, description_dict = parse_specimen_description(
            specimens_df.iloc[ipos, desc_col])
        description_dict = {key: value for key, value in description_dict.items()
                            if key not in additional_keys and key != 'Ms_method'}
        description_dict.update(_to_native_python(additional_stats_dict))
        payload = json.dumps(description_dict)
        specimens_df.iloc[ipos, desc_col] = (f'{text} | {payload}' if text
                                             else payload)

    return specimens_df

# ---------------------------------------------------------------------------
# names used before PmagPy 5, kept through 5.x as deprecated aliases
# ---------------------------------------------------------------------------

def _deprecated_hyst_alias(old_name, new_name, func=None):
    """Make a wrapper that warns and calls the renamed function. With `func`
    given, that callable is used instead of looking the new name up."""
    def alias(*args, **kwargs):
        warnings.warn(f'{old_name} was renamed {new_name} in PmagPy 5 and will be '
                      f'removed in PmagPy 6', DeprecationWarning, stacklevel=2)
        target = func if func is not None else globals()[new_name]
        return target(*args, **kwargs)
    alias.__name__ = old_name
    alias.__doc__ = f'Deprecated alias of `{new_name}` (renamed in PmagPy 5).'
    return alias


ANOVA = _deprecated_hyst_alias('ANOVA', 'hyst_linear_fit_anova')
calc_Bc = _deprecated_hyst_alias('calc_Bc', 'hyst_coercivity')
calc_Mr_Mrh_Mih_Brh = _deprecated_hyst_alias('calc_Mr_Mrh_Mih_Brh', 'hyst_loop_components')
Me_drift_correction = _deprecated_hyst_alias('Me_drift_correction', 'hyst_drift_correction')
loop_saturation_stats = _deprecated_hyst_alias('loop_saturation_stats', 'hyst_hf_linearity_stats')
hyst_loop_saturation_test = _deprecated_hyst_alias('hyst_loop_saturation_test', 'hyst_saturation_test')
loop_closure_test = _deprecated_hyst_alias('loop_closure_test', 'hyst_closure_test')
closure_mean_se_by_noise_propagation = _deprecated_hyst_alias(
    'closure_mean_se_by_noise_propagation', 'hyst_closure_se')
IRM_nonlinear_fit = _deprecated_hyst_alias(
    'IRM_nonlinear_fit', "hyst_approach_to_saturation_model(H, {'chi_HF': ..., 'Ms': ..., "
    "'a_1': ..., 'a_2': ...})", func=_inverse_field_model)
Fabian_nonlinear_fit = _deprecated_hyst_alias(
    'Fabian_nonlinear_fit', "hyst_approach_to_saturation_model(H, {'chi_HF': ..., 'Ms': ..., "
    "'alpha': ..., 'beta': ...})", func=_fabian_model)
linear_HF_fit_stats = _deprecated_hyst_alias('linear_HF_fit_stats', 'hyst_linear_hf_fit')


def calc_Q(H, M, type='Q'):
    """Deprecated alias of `hyst_quality_factor` (renamed in PmagPy 5; the
    `type` argument is now `kind`)."""
    warnings.warn('calc_Q was renamed hyst_quality_factor in PmagPy 5 (its type= argument '
                  'is now kind=) and will be removed in PmagPy 6', DeprecationWarning,
                  stacklevel=2)
    return hyst_quality_factor(H, M, kind=type)


def linear_HF_fit(field, magnetization, HF_cutoff=0.8):
    """Deprecated alias of `hyst_linear_hf_fit` (renamed in PmagPy 5), returning
    the (chi_HF, Ms) tuple of the old function rather than the stats dict."""
    warnings.warn('linear_HF_fit was renamed hyst_linear_hf_fit in PmagPy 5, which returns '
                  'a dict with the standard errors; the alias will be removed in PmagPy 6',
                  DeprecationWarning, stacklevel=2)
    fit = hyst_linear_hf_fit(field, magnetization, HF_cutoff)
    return fit['chi_HF'], fit['Ms']


def hyst_loop_centering_iterative(grid_field, grid_magnetization, hf_cutoff=0.8,
                                  low_field_fraction=0.35, shift_bound_fraction=0.1,
                                  weight_power=4, max_iterations=5,
                                  field_tolerance=1e-5, moment_tolerance=1e-8):
    """Deprecated alias of `hyst_loop_centering(..., protocol='iterative')`
    (merged in PmagPy 5), with the old positional signature; its result
    carries the old 'method' key beside the new 'protocol'."""
    warnings.warn("hyst_loop_centering_iterative was merged into hyst_loop_centering(protocol="
                  "'iterative') in PmagPy 5 (the result's 'method' key is now 'protocol') and "
                  "will be removed in PmagPy 6", DeprecationWarning, stacklevel=2)
    results = hyst_loop_centering(grid_field, grid_magnetization, protocol='iterative',
                                  hf_cutoff=hf_cutoff, low_field_fraction=low_field_fraction,
                                  shift_bound_fraction=shift_bound_fraction,
                                  weight_power=weight_power, max_iterations=max_iterations,
                                  field_tolerance=field_tolerance,
                                  moment_tolerance=moment_tolerance)
    results['method'] = 'iterative_low_field_weighted'
    return results


def hyst_HF_nonlinear_optimization(H, M, HF_cutoff, fit_type, initial_guess=None,
                                   bounds=None, max_field_cutoff=HYST_TIP_CUTOFF, beta_grid=None,
                                   n_bootstrap=0, rng=None):
    """Deprecated alias of `hyst_approach_to_saturation_fit` (renamed in
    PmagPy 5; `fit_type` is now `model`, and 'IRM' is 'inverse_field'), with
    the old positional signature."""
    warnings.warn('hyst_HF_nonlinear_optimization was renamed hyst_approach_to_saturation_fit '
                  "in PmagPy 5 (fit_type= is now model=, 'IRM' is 'inverse_field') and will "
                  'be removed in PmagPy 6', DeprecationWarning, stacklevel=2)
    if initial_guess is not None:
        # the target's own warning would point at this line; issue it here
        # so that it points at the caller
        warnings.warn('initial_guess is ignored: the approach-to-saturation models are solved '
                      'by least squares and need no starting point', FutureWarning, stacklevel=2)
    return hyst_approach_to_saturation_fit(H, M, HF_cutoff, fit_type, bounds=bounds,
                                           max_field_cutoff=max_field_cutoff, beta_grid=beta_grid,
                                           n_bootstrap=n_bootstrap, rng=rng)


# X-T functions
# ------------------------------------------------------------------------------------------------------------------

def split_heating_cooling(experiment, temperature_column='meas_temp',
                    magnetic_column='susc_chi_mass'):
    """
    Split a thermomagnetic curve into heating and cooling portions.

    The sequence is split at the temperature turning point (the global
    maximum): measurements up to and including the peak form the heating
    branch and the descending remainder forms the cooling branch. A run whose
    temperature never descends after its peak returns an empty cooling branch,
    and a run that descends from its first measurement returns an empty heating
    branch. Rows with non-finite temperature or magnetic values are dropped.

    Splitting at the turning point rather than on the sign of each local step
    keeps repeated furnace-stabilization temperatures (where the step is zero)
    and noisy readings on the heating ramp within the heating branch. A
    point-by-point classification instead misroutes those points into a
    spurious cooling branch, so a heating-only run with duplicated or noisy
    temperatures would otherwise produce a phantom cooling curve. This assumes
    a single heat-then-cool trajectory, the standard thermomagnetic protocol.

    Parameters
    ----------
    experiment : pandas.DataFrame
        the experiment data (rows in measurement order)
    temperature_column : str, optional
        name of the temperature column (default 'meas_temp')
    magnetic_column : str, optional
        name of the magnetization/susceptibility column
        (default 'susc_chi_mass')

    Returns
    -------
    warm_T : numpy.ndarray
        temperatures for the heating cycle (measurement order)
    warm_X : numpy.ndarray
        magnetization/susceptibility for the heating cycle
    cool_T : numpy.ndarray
        temperatures for the cooling cycle (measurement order)
    cool_X : numpy.ndarray
        magnetization/susceptibility for the cooling cycle
    """
    T = np.asarray(experiment[temperature_column], dtype=float)
    X = np.asarray(experiment[magnetic_column], dtype=float)

    finite = np.isfinite(T) & np.isfinite(X)
    T = T[finite]
    X = X[finite]

    if T.size == 0:
        empty = np.array([], dtype=float)
        return empty, empty.copy(), empty.copy(), empty.copy()

    peak_index = int(np.argmax(T))
    descends_after_peak = bool(np.any(T[peak_index + 1:] < T[peak_index]))
    if not descends_after_peak:
        is_heating = np.ones(T.size, dtype=bool)
    elif peak_index == 0:
        is_heating = np.zeros(T.size, dtype=bool)
    else:
        is_heating = np.arange(T.size) <= peak_index

    warm_T = T[is_heating]
    warm_X = X[is_heating]
    cool_T = T[~is_heating]
    cool_X = X[~is_heating]

    return warm_T, warm_X, cool_T, cool_X


def prepare_thermomag_branches(
    experiment,
    temperature_column="meas_temp",
    magnetic_column="susc_chi_mass",
    temp_unit="C",
    input_unit="K",
    smooth_window=0,
    remove_holder=True,
    window_type="hanning",
):
    """
    Preprocess a thermomagnetic experiment into clean heating/cooling branches.

    This is the shared preprocessing step for the Curie temperature estimators
    and thermomagnetic plots. It splits the measurement sequence into heating
    and cooling branches (``split_heating_cooling``), converts temperatures to the
    requested unit, optionally subtracts the per-branch minimum as an estimate
    of the sample-holder background, sorts each branch by ascending
    temperature, and optionally smooths each branch with an x-space moving
    window (``smooth_moving_average``).

    Subtracting the per-branch minimum assumes that the magnetic signal decays
    to the holder background at the highest temperatures (i.e., the experiment
    passes above the Curie temperature of all ferromagnetic phases). When that
    assumption does not hold (e.g., a run that ends below the Curie
    temperature), set ``remove_holder=False``. The value subtracted is
    returned with each branch (``'holder'``), so that fits of the signal
    itself (Curie-Weiss, Ms^2, Landau) can add it back: the minimum of a
    branch is not a holder measurement, and for those fits it is part of the
    signal being modelled.

    Parameters
    ----------
    experiment : pandas.DataFrame
        MagIC-formatted experiment DataFrame (rows in measurement order).
    temperature_column : str, optional
        Name of the temperature column (default 'meas_temp').
    magnetic_column : str, optional
        Name of the magnetization/susceptibility column
        (default 'susc_chi_mass').
    temp_unit : {'C', 'K'}, optional
        Unit for the returned temperatures (default 'C').
    input_unit : {'K', 'C'}, optional
        Unit of the temperatures in ``experiment`` (default 'K', the MagIC
        convention for ``meas_temp``).
    smooth_window : float, optional
        Width of the smoothing window in units of ``temp_unit``. If 0
        (default), no smoothing is applied and the smoothed arrays equal the
        raw arrays.
    remove_holder : bool, optional
        Subtract the per-branch minimum value from each branch (default True).
    window_type : {'flat', 'hanning', 'hamming', 'bartlett', 'blackman'}, optional
        Weighting function applied within each smoothing window by
        ``smooth_moving_average`` (default 'hanning'). Only used when
        ``smooth_window > 0``. The options are:

        - 'flat': uniform weights, i.e. a simple unweighted running mean.
        - 'hanning': raised-cosine (Hann) taper; weights fall smoothly to
          zero at the window edges. A good general-purpose default that
          suppresses edge/ringing artifacts.
        - 'hamming': raised-cosine taper similar to 'hanning' but with
          nonzero end weights, giving slightly less edge attenuation.
        - 'bartlett': triangular taper; weights decrease linearly from the
          window center to zero at the edges.
        - 'blackman': three-term cosine taper that is more strongly peaked
          than 'hanning'/'hamming', giving the heaviest smoothing (widest
          effective averaging) of the tapered options.

        All options other than 'flat' are the correspondingly named
        ``numpy`` window functions.

    Returns
    -------
    dict
        ``{'heating': branch or None, 'cooling': branch or None}`` where each
        branch is a dict with keys ``'T'`` and ``'y'`` (smoothed arrays,
        ascending temperature), ``'raw_T'`` and ``'raw_y'`` (unsmoothed
        arrays, ascending temperature) and ``'holder'`` (the value subtracted
        from ``'y'`` and ``'raw_y'``; 0 with ``remove_holder=False``). A
        branch with no measurements is ``None``.
    """
    warm_T, warm_X, cool_T, cool_X = split_heating_cooling(
        experiment,
        temperature_column=temperature_column,
        magnetic_column=magnetic_column,
    )

    branches = {}
    for name, T, y in (("heating", warm_T, warm_X), ("cooling", cool_T, cool_X)):
        if T.size == 0:
            branches[name] = None
            continue
        T = convert_temperature(T, input_unit, temp_unit)
        holder = float(np.min(y)) if remove_holder else 0.0
        y = y - holder
        order = np.argsort(T, kind="stable")
        T = T[order]
        y = y[order]
        # average duplicate temperatures once here so that every estimator
        # receives strictly increasing temperatures and repeated logged
        # points (furnace stabilization) do not over-weight the fits
        analysis_T, analysis_y = _dedupe_temperatures(T, y)
        sm_T, sm_y = smooth_moving_average(analysis_T, analysis_y, smooth_window,
                                       window_type=window_type)
        branches[name] = {
            "T": np.asarray(sm_T, dtype=float),
            "y": np.asarray(sm_y, dtype=float),
            "raw_T": T,
            "raw_y": y,
            "holder": holder,
        }

    return branches


def plot_chi_T(
    experiment,
    temperature_column="meas_temp",
    magnetic_column="susc_chi_mass",
    temp_unit="C",
    smooth_window=0,
    remove_holder=True,
    plot_derivative=True,
    plot_inverse=False,
    interactive=True,
    return_figure=False,
    figsize=(6, 6),
    window_type="hanning",
    show_plot=True,
):
    """
    Plot the high-temperature susceptibility curve, and optionally its derivative
    and reciprocal using Bokeh or Matplotlib. Works for an in-field M(T) curve too
    when ``magnetic_column`` names a magnetization column (e.g. 'magn_mass'); the
    y axis is labelled accordingly.

    Parameters:
        experiment (pandas.DataFrame): MagIC-formatted experiment DataFrame.
        temperature_column (str): Name of temperature column.
        magnetic_column (str): Name of susceptibility column. The y-axis
            unit follows its MagIC normalization: m³ kg⁻¹ for
            'susc_chi_mass', SI for 'susc_chi_volume'.
        temp_unit (str): "C" or "K" for the plotted temperatures (input
            temperatures are assumed to be in Kelvin, the MagIC convention).
        smooth_window (int): Window for smoothing, if 0, no smoothing is applied.
        remove_holder (bool): Subtract holder signal.
        plot_derivative (bool): Plot derivative.
        plot_inverse (bool): Plot inverse.
        interactive (bool): True for Bokeh, False for Matplotlib.
        return_figure (bool): Return figure objects if True.
        figsize (tuple): (width, height) in inches.
        window_type (str): Weighting function applied within each smoothing
            window, one of 'flat', 'hanning', 'hamming', 'bartlett', or
            'blackman' (default 'hanning'). Only used when smooth_window > 0.
            See prepare_thermomag_branches for a description of each option.
        show_plot (bool): Display the figures (default True). Set False to only
            build them, e.g. for an application that lays them out itself.

    Returns:
        tuple or None: If return_figure is True, a tuple of the figure
        objects created (Matplotlib Figures when interactive is False, Bokeh
        figures when interactive is True). Otherwise the figures are displayed
        and None is returned.
    """
    branches = prepare_thermomag_branches(
        experiment,
        temperature_column=temperature_column,
        magnetic_column=magnetic_column,
        temp_unit=temp_unit,
        smooth_window=smooth_window,
        remove_holder=remove_holder,
        window_type=window_type,
    )
    empty = np.array([], dtype=float)
    heating = branches["heating"]
    cooling = branches["cooling"]
    warm_T = heating["raw_T"] if heating else empty
    warm_X = heating["raw_y"] if heating else empty
    cool_T = cooling["raw_T"] if cooling else empty
    cool_X = cooling["raw_y"] if cooling else empty
    swT = heating["T"] if heating else empty
    swX = heating["y"] if heating else empty
    scT = cooling["T"] if cooling else empty
    scX = cooling["y"] if cooling else empty
    title = experiment["specimen"].unique()[0]
    is_susceptibility = _resolve_thermomag_data_type(None, magnetic_column) == "susceptibility"
    y_label = _thermomag_y_label(magnetic_column, is_susceptibility)
    y_symbol = "χ" if is_susceptibility else "M"
    figs = []

    if interactive:
        _check_bokeh()
        bokeh_height = int(figsize[1] * 96)
        # Main plot
        p = figure(
            title=title,
            sizing_mode="stretch_width",
            height=bokeh_height,
            x_axis_label=f"Temperature ({_temp_unit_label(temp_unit)})",
            y_axis_label=y_label,
            tools="pan,wheel_zoom,box_zoom,reset,save",
        )
        p.xaxis.axis_label_text_font_style = "normal"
        p.yaxis.axis_label_text_font_style = "normal"
        r_warm_c = p.scatter(
            warm_T, warm_X, legend_label="Heating",
            color="red", alpha=0.5, size=6,
        )
        r_warm_l = p.line(
            swT, swX, legend_label="Heating",
            line_width=2, color="red",
        )
        r_cool_c = p.scatter(
            cool_T, cool_X, legend_label="Cooling",
            color="blue", alpha=0.5, size=6,
        )
        r_cool_l = p.line(
            scT, scX, legend_label="Cooling",
            line_width=2, color="blue",
        )
        p.add_tools(
            HoverTool(renderers=[r_warm_c, r_warm_l],
                      tooltips=[("T", "@x"), (f"Heating {y_symbol}", "@y")])
        )
        p.add_tools(
            HoverTool(renderers=[r_cool_c, r_cool_l],
                      tooltips=[("T", "@x"), (f"Cooling {y_symbol}", "@y")])
        )
        p.grid.grid_line_color = "lightgray"
        p.outline_line_color = "black"
        p.background_fill_color = "white"
        p.legend.location = "top_left"
        p.legend.click_policy = "hide"
        figs.append(p)

        # Derivative
        if plot_derivative:
            p_dx = figure(
                title=f"{title} – d{y_symbol}/dT",
                sizing_mode="stretch_width",
                height=bokeh_height,
                x_axis_label=f"Temperature ({_temp_unit_label(temp_unit)})",
                y_axis_label=f"d{y_symbol}/dT",
                tools="pan,wheel_zoom,box_zoom,reset,save",
            )
            p_dx.xaxis.axis_label_text_font_style = "normal"
            p_dx.yaxis.axis_label_text_font_style = "normal"
            # average duplicate temperatures before differencing so that
            # repeated logged temperatures do not produce zero spacing
            swT_d, swX_d = _dedupe_temperatures(swT, swX)
            scT_d, scX_d = _dedupe_temperatures(scT, scX)
            dx_w = np.gradient(swX_d, swT_d) if swT_d.size > 1 else empty
            dx_c = np.gradient(scX_d, scT_d) if scT_d.size > 1 else empty
            swT_d = swT_d if swT_d.size > 1 else empty
            scT_d = scT_d if scT_d.size > 1 else empty
            r_dx_w = p_dx.line(
                swT_d, dx_w, legend_label=f"Heating – d{y_symbol}/dT",
                line_width=2, color="red"
            )
            r_dx_w_c = p_dx.scatter(
                swT_d, dx_w, legend_label=f"Heating – d{y_symbol}/dT",
                color="red", alpha=0.5, size=6
            )
            r_dx_c = p_dx.line(
                scT_d, dx_c, legend_label=f"Cooling – d{y_symbol}/dT",
                line_width=2, color="blue"
            )
            r_dx_c_c = p_dx.scatter(
                scT_d, dx_c, legend_label=f"Cooling – d{y_symbol}/dT",
                color="blue", alpha=0.5, size=6
            )
            p_dx.add_tools(
                HoverTool(renderers=[r_dx_w, r_dx_w_c],
                          tooltips=[("T", "@x"), (f"d{y_symbol}/dT (heat)", "@y")])
            )
            p_dx.add_tools(
                HoverTool(renderers=[r_dx_c, r_dx_c_c],
                          tooltips=[("T", "@x"), (f"d{y_symbol}/dT (cool)", "@y")])
            )
            p_dx.grid.grid_line_color = "lightgray"
            p_dx.outline_line_color = "black"
            p_dx.background_fill_color = "white"
            p_dx.legend.location = "top_left"
            p_dx.legend.click_policy = "hide"
            figs.append(p_dx)

        # Inverse
        if plot_inverse:
            p_inv = figure(
                title=f"{title} – 1/{y_symbol}",
                sizing_mode="stretch_width",
                height=bokeh_height,
                x_axis_label=f"Temperature ({_temp_unit_label(temp_unit)})",
                y_axis_label=f"1/{y_symbol}",
                tools="pan,wheel_zoom,box_zoom,reset,save",
            )
            p_inv.xaxis.axis_label_text_font_style = "normal"
            p_inv.yaxis.axis_label_text_font_style = "normal"
            inv_w = _inverse_susceptibility(swX)
            inv_c = _inverse_susceptibility(scX)
            mask_w = np.isfinite(inv_w)
            mask_c = np.isfinite(inv_c)
            r_inv_w = p_inv.line(
                np.array(swT)[mask_w], inv_w[mask_w],
                legend_label="Heating – 1/χ",
                line_width=2, color="red",
            )
            r_inv_w_c = p_inv.scatter(
                np.array(swT)[mask_w], inv_w[mask_w],
                color="red", alpha=0.5, size=6
            )
            r_inv_c = p_inv.line(
                np.array(scT)[mask_c], inv_c[mask_c],
                legend_label="Cooling – 1/χ",
                line_width=2, color="blue",
            )
            r_inv_c_c = p_inv.scatter(
                np.array(scT)[mask_c], inv_c[mask_c],
                color="blue", alpha=0.5, size=6
            )
            p_inv.add_tools(
                HoverTool(renderers=[r_inv_w, r_inv_w_c],
                          tooltips=[("T", "@x"), ("1/χ (heat)", "@y")])
            )
            p_inv.add_tools(
                HoverTool(renderers=[r_inv_c, r_inv_c_c],
                          tooltips=[("T", "@x"), ("1/χ (cool)", "@y")])
            )
            p_inv.grid.grid_line_color = "lightgray"
            p_inv.outline_line_color = "black"
            p_inv.background_fill_color = "white"
            p_inv.legend.location = "top_left"
            p_inv.legend.click_policy = "hide"
            figs.append(p_inv)

        if show_plot:
            for fig in figs:
                show(fig)

    else:
        fig_kwargs = {"figsize": figsize}
        fig1, ax1 = plt.subplots(**fig_kwargs)
        ax1.scatter(warm_T, warm_X, label="Heating", alpha=0.5)
        ax1.plot(swT, swX, label="Heating – smoothed", linewidth=2)
        ax1.scatter(cool_T, cool_X, label="Cooling", alpha=0.5)
        ax1.plot(scT, scX, label="Cooling – smoothed", linewidth=2)
        ax1.set_title(title)
        ax1.set_xlabel(f"Temperature ({_temp_unit_label(temp_unit)})")
        ax1.set_ylabel(y_label)
        ax1.grid(True)
        ax1.legend(loc="upper left")
        figs.append(fig1)

        if plot_derivative:
            # average duplicate temperatures before differencing so that
            # repeated logged temperatures do not produce zero spacing
            swT_d, swX_d = _dedupe_temperatures(swT, swX)
            scT_d, scX_d = _dedupe_temperatures(scT, scX)
            dx_w = np.gradient(swX_d, swT_d) if swT_d.size > 1 else empty
            dx_c = np.gradient(scX_d, scT_d) if scT_d.size > 1 else empty
            swT_d = swT_d if swT_d.size > 1 else empty
            scT_d = scT_d if scT_d.size > 1 else empty
            fig2, ax2 = plt.subplots(**fig_kwargs)
            ax2.plot(swT_d, dx_w, label="Heating – dχ/dT", linewidth=2, marker="o")
            ax2.plot(scT_d, dx_c, label="Cooling – dχ/dT", linewidth=2, marker="o")
            ax2.set_title(f"{title} – d{y_symbol}/dT")
            ax2.set_xlabel(f"Temperature ({_temp_unit_label(temp_unit)})")
            ax2.set_ylabel(f"d{y_symbol}/dT")
            ax2.grid(True)
            ax2.legend(loc="upper left")
            figs.append(fig2)

        if plot_inverse:
            inv_w = _inverse_susceptibility(swX)
            inv_c = _inverse_susceptibility(scX)
            mask_w = np.isfinite(inv_w)
            mask_c = np.isfinite(inv_c)
            fig3, ax3 = plt.subplots(**fig_kwargs)
            ax3.plot(np.array(swT)[mask_w], inv_w[mask_w], label="Heating – 1/χ", linewidth=2, marker="o")
            ax3.plot(np.array(scT)[mask_c], inv_c[mask_c], label="Cooling – 1/χ", linewidth=2, marker="o")
            ax3.set_title(f"{title} – 1/{y_symbol}")
            ax3.set_xlabel(f"Temperature ({_temp_unit_label(temp_unit)})")
            ax3.set_ylabel(f"1/{y_symbol}")
            ax3.grid(True)
            ax3.legend(loc="upper left")
            figs.append(fig3)

        if show_plot:
            plt.show()

    if return_figure:
        return tuple(figs)
    return None

# Curie temperature estimation
# ------------------------------------------------------------------------------------------------------------------
# The estimators below implement the methods reviewed by Fabian et al. (2013,
# doi:10.1029/2012GC004440). Method applicability depends on the type of
# thermomagnetic data:
#
# * in-field magnetization M(T): the Curie temperature corresponds to the
#   inflection point of M(T) (minimum of dM/dT); the classical
#   maximum-curvature (second-derivative maximum) and two-tangent estimates
#   coincide with each other and lie systematically above the inflection-point
#   Tc (typically by 10-15 degrees C, increasing with applied field).
# * low-field susceptibility X(T): several mechanisms (para-effect, rotation
#   against anisotropy, domain-wall motion, superparamagnetism) contribute
#   near the ordering temperature, and in fine particles the Hopkinson peak
#   tracks blocking rather than Tc (Fabian et al., 2013). The two-tangent
#   construction lacks a physical basis on X(T) and lies above the
#   inflection point (Petrovsky & Kapicka, 2006, doi:10.1029/2006JB004507);
#   the maximum-curvature estimate coincides with it (Fabian et al., 2013).
#   Both remain robust, transition-based estimators. A linear interval in
#   1/chi (Curie-Weiss law) shows that the signal is dominated by a phase
#   that has passed through its transition, and Petrovsky & Kapicka (2006)
#   take the onset of that interval as the best approximation of Tc. The
#   extrapolated intercept theta is model dependent: for ferrimagnets 1/chi
#   is hyperbolic just above Tc (Neel theory), so a linear fit can
#   extrapolate below Tc.
#
# Systematic inter-method offsets of several to tens of degrees are expected
# and documented on synthetic titanomagnetites by Lattard et al. (2006,
# doi:10.1029/2006JB004591); comparing estimates from multiple methods is
# therefore diagnostic rather than redundant.


def _inverse_susceptibility(chi):
    """
    Compute 1/chi with non-positive values masked to NaN.

    Non-positive susceptibilities (possible after holder over-correction)
    have no meaningful inverse for Curie-Weiss purposes; masking them here
    keeps the displayed and fitted inverse-susceptibility curves consistent.
    """
    chi = np.asarray(chi, dtype=float)
    return np.divide(1.0, chi, out=np.full_like(chi, np.nan), where=chi > 0)


def _repeated_value_fraction(values):
    """
    Fraction of points that repeat an identical neighbor.

    Runs of identical values within a fitting window are the signature of a
    resolution-limited (quantized) susceptibility tail or a flattened/altered
    magnetization tail; either flattens a fitted slope and biases the
    extrapolated Curie temperature. Returns a value in [0, 1].
    """
    values = np.asarray(values, dtype=float)
    if values.size < 2:
        return 0.0
    repeated = np.concatenate([[False], values[1:] == values[:-1]])
    repeated[:-1] |= repeated[1:]
    return float(repeated.mean())


def _dedupe_temperatures(T, y):
    """
    Average y-values measured at duplicate temperatures.

    Finite-difference derivatives require strictly increasing abscissae;
    thermomagnetic instruments commonly log repeated temperatures while the
    furnace stabilizes. Returns (unique ascending T, mean y per T).
    """
    T = np.asarray(T, dtype=float)
    y = np.asarray(y, dtype=float)
    unique_T, inverse = np.unique(T, return_inverse=True)
    if unique_T.size == T.size:
        order = np.argsort(T, kind="stable")
        return T[order], y[order]
    sums = np.bincount(inverse, weights=y)
    counts = np.bincount(inverse)
    return unique_T, sums / counts


def _interpolated_zero_crossings(x, y):
    """
    Find zero crossings of y(x) by linear interpolation.

    Parameters
    ----------
    x : numpy.ndarray
        Monotonically ordered abscissa values.
    y : numpy.ndarray
        Ordinate values.

    Returns
    -------
    numpy.ndarray
        Interpolated x-positions where y changes sign (empty if none).
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    crossings = []
    for i in range(y.size - 1):
        y0, y1 = y[i], y[i + 1]
        if not (np.isfinite(y0) and np.isfinite(y1)):
            continue
        if y0 == 0.0:
            crossings.append(x[i])
        elif y0 * y1 < 0.0:
            crossings.append(x[i] - y0 * (x[i + 1] - x[i]) / (y1 - y0))
    return np.array(crossings, dtype=float)


def curie_derivative_estimates(T, y, t_range=None, smooth_window=0):
    """
    Derivative-based Curie temperature estimates from one thermomagnetic branch.

    Two estimates are returned:

    * ``inflection_temp`` — the inflection point of the curve, located as the
      zero crossing of the second derivative between its extrema (refined by
      linear interpolation), with the minimum of the first derivative as
      fallback. For in-field magnetization curves M(T), Landau theory places
      the Curie temperature at this inflection point, independent of the
      applied field (Fabian et al., 2013, doi:10.1029/2012GC004440).
    * ``max_curvature_temp`` — the maximum of the second derivative
      ("maximum curvature" of the concave part of the heating curve). This is
      the classical practical definition of Ade-Hall et al. (1965) that is
      implemented in many software packages (including the legacy
      ``ipmag.curie``). On M(T) curves it lies systematically above the
      inflection-point Tc (typically 10-15 degrees C) and shifts with the
      strength of the applied field (Fabian et al., 2013). It is searched on
      the concave shoulder above the steepest descent, consistent with this
      definition.

    Non-finite temperature or magnetization values are dropped before
    differentiation, and the steepest descent is located over the interior of
    the branch (the one-sided derivatives at the first and last points are the
    most noise-prone). Both estimates are anchored to that steepest-descent
    point, so isolated noise or structure in the flat tails does not capture
    them.

    Differentiation amplifies noise, so even a smoothed signal can yield a
    ragged first derivative whose global minimum is a noise spike within a
    broad, flat-bottomed transition rather than the true steepest descent.
    Smooth the signal (``smooth_moving_average``, or the ``smooth_window``
    of ``curie_temperature_estimates``, which does not smooth the
    derivatives again), or, for an unsmoothed signal, set ``smooth_window``
    here to smooth the first and second derivatives. For multi-phase curves,
    additionally use ``t_range`` to isolate the transition of interest, and
    check the estimate against ``first_derivative_min_temp`` and the
    ``diagnostics`` arrays.

    Parameters
    ----------
    T : array-like
        Temperatures, ascending (Celsius or Kelvin; the returned temperatures
        are in the same unit as the input).
    y : array-like
        Magnetization or susceptibility values.
    t_range : tuple of (float, float), optional
        Restrict the analysis to temperatures within ``(t_min, t_max)``.
        Useful for isolating one Curie transition in a multi-phase curve or
        excluding low-temperature structure (e.g., a Hopkinson peak).
    smooth_window : float, optional
        Width, in the temperature units of ``T``, of a moving-average window
        applied to the first and second derivatives before their extrema are
        located (default 0, no derivative smoothing). Recommended for noisy
        data; a good choice is the window used to smooth the signal. The
        ``diagnostics`` arrays reflect the smoothed derivatives actually used.

    Returns
    -------
    dict
        ``inflection_temp``, ``max_curvature_temp``,
        ``first_derivative_min_temp`` (the discrete minimum of dy/dT),
        ``zero_crossing_temps`` (all interpolated zero crossings of the second
        derivative between its extrema), and ``diagnostics`` with the arrays
        ``T``, ``dy_dT``, and ``d2y_dT2``.
    """
    T = np.asarray(T, dtype=float)
    y = np.asarray(y, dtype=float)
    if t_range is not None:
        mask = (T >= t_range[0]) & (T <= t_range[1])
        T = T[mask]
        y = y[mask]
    finite = np.isfinite(T) & np.isfinite(y)
    T = T[finite]
    y = y[finite]
    T, y = _dedupe_temperatures(T, y)
    if T.size < 4:
        nan = np.nan
        return {
            "inflection_temp": nan,
            "max_curvature_temp": nan,
            "first_derivative_min_temp": nan,
            "zero_crossing_temps": np.array([]),
            "diagnostics": {"T": T, "dy_dT": np.array([]), "d2y_dT2": np.array([])},
        }

    dy = np.gradient(y, T)
    if smooth_window and smooth_window > 0:
        # np.gradient's one-sided boundary values are unreliable; replace them
        # before smoothing so edge padding cannot propagate an outlier into a
        # spurious plateau that captures the steepest-descent search
        dy[0], dy[-1] = dy[1], dy[-2]
        _, dy = smooth_moving_average(T, dy, smooth_window)
    d2y = np.gradient(dy, T)
    if smooth_window and smooth_window > 0:
        d2y[0], d2y[-1] = d2y[1], d2y[-2]
        _, d2y = smooth_moving_average(T, d2y, smooth_window)

    # locate the steepest descent over the interior only; np.gradient forms
    # one-sided differences at the array boundaries, which are the most
    # noise-prone points and can otherwise anchor the estimate to an edge
    interior = np.arange(1, T.size - 1)
    i_steep = int(interior[np.argmin(dy[interior])])
    first_derivative_min_temp = T[i_steep]

    # restrict the curvature analysis to the transition zone around the
    # steepest descent: from where the descent last began (slope within 5
    # percent of zero relative to the steepest slope) to where the curve first
    # returns to baseline above it; outside this zone, noise in the flat
    # segments dominates the second derivative of real data
    slope_floor = 0.05 * np.abs(dy[i_steep])
    near_zero = np.abs(dy) <= slope_floor
    before = np.nonzero(near_zero[:i_steep])[0]
    j_start = int(before[-1]) if before.size else 0
    after = np.nonzero(near_zero[i_steep:])[0]
    j_end = int(after[0]) + i_steep if after.size else T.size - 1

    # the maximum-curvature estimate lies on the concave shoulder above the
    # inflection (Ade-Hall et al., 1965; Fabian et al., 2013), so search the
    # second derivative from the steepest descent upward; a noise feature on
    # the low-temperature side of the transition cannot then capture it
    upper_zone = slice(i_steep, j_end + 1)
    max_curvature_temp = T[upper_zone][np.argmax(d2y[upper_zone])]

    # the inflection is the zero of the second derivative at the steepest
    # descent; take the zone crossing nearest that point so the estimate stays
    # anchored to the transition rather than to tail structure
    zero_crossing_temps = _interpolated_zero_crossings(
        T[j_start:j_end + 1], d2y[j_start:j_end + 1]
    )
    if zero_crossing_temps.size:
        inflection_temp = zero_crossing_temps[
            np.argmin(np.abs(zero_crossing_temps - first_derivative_min_temp))
        ]
    else:
        inflection_temp = first_derivative_min_temp

    return {
        "inflection_temp": float(inflection_temp),
        "max_curvature_temp": float(max_curvature_temp),
        "first_derivative_min_temp": float(first_derivative_min_temp),
        "zero_crossing_temps": zero_crossing_temps,
        "diagnostics": {"T": T, "dy_dT": dy, "d2y_dT2": d2y},
    }


def curie_two_tangent(T, y, lower_range=None, upper_range=None, min_points=3):
    """
    Two-tangent (intersecting tangents) Curie temperature estimate.

    Straight lines are fit to a segment of the steeply descending limb below
    the Curie temperature and to the near-flat baseline above it; the
    temperature of their intersection is returned. The construction follows
    Gromme et al. (1969, doi:10.1029/JB074i022p05277), who applied it to
    strong-field J-T curves.

    Applicability and bias: the method is intended for magnetization curves
    M(T). Even there it coincides with the maximum-curvature estimate and
    therefore lies systematically above the inflection-point Curie temperature
    (Fabian et al., 2013, doi:10.1029/2012GC004440). Applied to low-field
    susceptibility X(T) it lacks a rigorous physical basis and can overestimate
    Tc (Petrovsky & Kapicka, 2006, doi:10.1029/2006JB004507); it remains a
    robust, transition-based estimator useful for mineral identification and
    for comparison with legacy results.

    Parameters
    ----------
    T : array-like
        Temperatures, ascending (Celsius or Kelvin; the returned intersection
        temperature is in the same unit as the input).
    y : array-like
        Magnetization (preferred) or susceptibility values.
    lower_range : tuple of (float, float), optional
        Temperature interval for the descending-limb tangent. If None, the
        contiguous region around the steepest descent where the slope is at
        least half the steepest slope is used.
    upper_range : tuple of (float, float), optional
        Temperature interval for the baseline tangent. If None, points above
        the steepest descent where the slope has decayed to within 5 percent
        of the steepest slope are used (falling back to the uppermost decile
        of points).
    min_points : int, optional
        Minimum number of points required in each tangent segment (default 3).

    Returns
    -------
    dict
        ``curie_temp`` (intersection temperature, NaN if the tangents are
        parallel, a segment has too few points, or the estimate is
        unreliable), ``params`` with the two (slope, intercept) pairs, the
        temperature ranges actually used, point counts, and ``reliable``
        (False when no near-flat baseline was found above the transition
        and the upper tangent fell back to the uppermost points, i.e. the
        curve may end below Tc; the intersection is then in
        ``intersection_temp``), and ``diagnostics`` with the segment masks
        for plotting.
    """
    T = np.asarray(T, dtype=float)
    y = np.asarray(y, dtype=float)
    finite = np.isfinite(T) & np.isfinite(y)
    T, y = _dedupe_temperatures(T[finite], y[finite])
    result = {
        "curie_temp": np.nan,
        "params": {"reliable": False},
        "diagnostics": {},
    }
    if T.size < 2 * min_points:
        result["params"]["note"] = "insufficient points for two-tangent fit"
        return result

    dy = np.gradient(y, T)
    i_steep = int(np.argmin(dy))
    steepest = dy[i_steep]

    if lower_range is None:
        # contiguous run around the steepest descent where the slope is at
        # least half the steepest slope
        steep_enough = dy <= 0.5 * steepest
        i0 = i_steep
        while i0 > 0 and steep_enough[i0 - 1]:
            i0 -= 1
        i1 = i_steep
        while i1 < T.size - 1 and steep_enough[i1 + 1]:
            i1 += 1
        lower_mask = np.zeros(T.size, dtype=bool)
        lower_mask[i0:i1 + 1] = True
        lower_range = (float(T[i0]), float(T[i1]))
    else:
        lower_mask = (T >= lower_range[0]) & (T <= lower_range[1])

    baseline_fallback = False
    if upper_range is None:
        baseline = (np.arange(T.size) > i_steep) & (np.abs(dy) <= 0.05 * np.abs(steepest))
        if baseline.sum() < min_points:
            # no near-flat baseline exists above the steepest descent: the
            # curve may not reach above the Curie temperature, so the
            # uppermost points used here can still be on the descending limb
            baseline_fallback = True
            n_tail = max(min_points, T.size // 10)
            baseline = np.zeros(T.size, dtype=bool)
            baseline[-n_tail:] = True
        upper_mask = baseline
        upper_range = (float(T[upper_mask].min()), float(T[upper_mask].max()))
    else:
        upper_mask = (T >= upper_range[0]) & (T <= upper_range[1])

    if lower_mask.sum() < min_points or upper_mask.sum() < min_points:
        result["params"]["note"] = "insufficient points in a tangent segment"
        return result

    lower_slope, lower_intercept = np.polyfit(T[lower_mask], y[lower_mask], 1)
    upper_slope, upper_intercept = np.polyfit(T[upper_mask], y[upper_mask], 1)

    if np.isclose(lower_slope, upper_slope):
        result["params"]["note"] = "tangents are parallel"
        return result

    curie_temp = (upper_intercept - lower_intercept) / (lower_slope - upper_slope)

    result["curie_temp"] = float(curie_temp)
    result["params"] = {
        "lower_slope": float(lower_slope),
        "lower_intercept": float(lower_intercept),
        "upper_slope": float(upper_slope),
        "upper_intercept": float(upper_intercept),
        "lower_range": lower_range,
        "upper_range": upper_range,
        "n_lower": int(lower_mask.sum()),
        "n_upper": int(upper_mask.sum()),
    }
    if baseline_fallback:
        result["params"]["note"] = (
            "no near-flat baseline found above the steepest descent; the "
            "upper tangent was fit to the uppermost points, which may still "
            "be on the descending limb if the curve ends below the Curie "
            "temperature — verify or set upper_range explicitly"
        )
    result["params"]["reliable"] = not baseline_fallback
    if baseline_fallback:
        result["params"]["intersection_temp"] = float(curie_temp)
        result["curie_temp"] = np.nan
    result["diagnostics"] = {
        "T": T,
        "y": y,
        "lower_mask": lower_mask,
        "upper_mask": upper_mask,
    }
    return result


def curie_inverse_susceptibility(T, chi, fit_range=None, min_points=5,
                                 min_chi=None):
    """
    Curie-Weiss (inverse susceptibility) estimate of the ordering temperature.

    Above the Curie temperature the susceptibility of the paramagnetic phase
    follows the Curie-Weiss law chi = C / (T - theta), so 1/chi is linear in T
    and extrapolates to zero at the paramagnetic Curie temperature theta. A
    straight line is fit to 1/chi within ``fit_range`` and
    ``curie_temp = -intercept/slope`` is returned.

    For low-field susceptibility X(T) curves, Petrovsky & Kapicka (2006,
    doi:10.1029/2006JB004507) recommend testing for a linear Curie-Weiss
    interval in 1/chi, which shows that the susceptibility is dominated by a
    phase that has passed through its ordering transition, and take the onset
    of that interval as the best approximation of Tc. Two caveats apply to
    theta: (1) it is a model-dependent Weiss temperature and should not
    generally be equated with Tc. For ferrimagnets, Neel theory gives a
    hyperbolic 1/chi just above Tc, so a linear fit to the paramagnetic
    interval can extrapolate below Tc (Petrovsky & Kapicka report 567 C from
    the linear fit for a synthetic magnetite whose 1/chi data reach zero at
    570-575 C, and 581 C for a Cr-substituted hematite whose linear interval
    begins at 590 C); (2) the estimate is sensitive to
    the choice of fitting window — the fit must be restricted to temperatures
    where the signal is fully paramagnetic, above the steep decrease, and
    where the (holder-corrected) susceptibility is still resolved above the
    instrument's measurement resolution. Well above the transition the
    paramagnetic signal commonly becomes so weak that successive readings
    repeat identical values and 1/chi shows flat plateaus; including
    such quantized points flattens the fitted slope and biases theta low —
    a theta that falls well below independent estimates (e.g., the
    inflection point), by more than the few degrees expected from
    hyperbolic curvature, is a red flag for this. The function detects repeated quantized values in
    the fitting window and attaches a warning; use ``min_chi`` or tighten
    ``fit_range`` to exclude resolution-limited points. Report the fitting
    window with the estimate.

    Parameters
    ----------
    T : array-like
        Temperatures, ascending (Celsius or Kelvin; theta is returned in the
        same unit as the input).
    chi : array-like
        Susceptibility values (holder-corrected).
    fit_range : tuple of (float, float), optional
        Temperature interval for the linear fit of 1/chi. If None, the upper
        20 percent of the temperature span is used — a starting guess only;
        inspect the fit and set the window explicitly for reported values.
    min_points : int, optional
        Minimum number of usable points in the window (default 5).
    min_chi : float, optional
        Exclude points with susceptibility below this value from the fit
        (same units as ``chi``). Useful for screening out
        resolution-limited values in the high-temperature tail.

    Returns
    -------
    dict
        ``curie_temp`` (theta), ``curie_temp_stderr`` (1-sigma from the fit
        covariance), ``params`` with slope, intercept, ``r_squared``,
        ``curie_constant`` (1/slope), ``n_points``, ``fit_range``, and a
        ``warning`` when the fitted points are dominated by repeated
        (quantized) susceptibility values, and ``diagnostics`` with the
        1/chi arrays and fitted line.
    """
    T = np.asarray(T, dtype=float)
    chi = np.asarray(chi, dtype=float)
    # a straight-line covariance fit needs more than two points; below three
    # np.polyfit(..., cov=True) raises instead of returning gracefully
    min_points = max(int(min_points), 3)

    if fit_range is None:
        t_span = T.max() - T.min()
        fit_range = (T.min() + 0.8 * t_span, T.max())

    mask = (
        (T >= fit_range[0])
        & (T <= fit_range[1])
        & np.isfinite(chi)
        & (chi > 0)
    )
    if min_chi is not None:
        mask &= chi >= min_chi
    result = {
        "curie_temp": np.nan,
        "curie_temp_stderr": np.nan,
        "params": {"fit_range": (float(fit_range[0]), float(fit_range[1])),
                   "n_points": int(mask.sum())},
        "diagnostics": {},
    }
    if mask.sum() < min_points:
        result["params"]["note"] = (
            f"only {int(mask.sum())} usable points in fit_range; "
            f"at least {min_points} required"
        )
        return result

    T_fit = T[mask]
    inv_chi = 1.0 / chi[mask]

    (slope, intercept), cov = np.polyfit(T_fit, inv_chi, 1, cov=True)
    if slope <= 0:
        # 1/chi must increase with T above the transition; a non-positive
        # slope means the window is not sampling a paramagnetic Curie-Weiss
        # tail (wrong window, over-subtracted holder, or altered signal)
        result["params"]["note"] = (
            "non-positive slope in the 1/chi fit; the fitting window does "
            "not sample a paramagnetic Curie-Weiss tail — adjust fit_range"
        )
        return result
    theta = -intercept / slope

    # 1-sigma uncertainty on theta from the fit covariance
    d_theta_d_slope = intercept / slope**2
    d_theta_d_intercept = -1.0 / slope
    var_theta = (
        d_theta_d_slope**2 * cov[0, 0]
        + d_theta_d_intercept**2 * cov[1, 1]
        + 2.0 * d_theta_d_slope * d_theta_d_intercept * cov[0, 1]
    )
    theta_stderr = float(np.sqrt(var_theta)) if var_theta >= 0 else np.nan

    predicted = slope * T_fit + intercept
    ss_res = float(np.sum((inv_chi - predicted) ** 2))
    ss_tot = float(np.sum((inv_chi - inv_chi.mean()) ** 2))
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else np.nan

    result["curie_temp"] = float(theta)
    result["curie_temp_stderr"] = theta_stderr
    result["params"].update({
        "slope": float(slope),
        "intercept": float(intercept),
        "r_squared": float(r_squared),
        "curie_constant": float(1.0 / slope),
    })

    # repeated identical susceptibility values in the window are the
    # signature of a resolution-limited (quantized) tail, which flattens the
    # fitted slope and biases theta low
    quantized_fraction = _repeated_value_fraction(chi[mask])
    if quantized_fraction > 1.0 / 3.0:
        result["params"]["warning"] = (
            f"{quantized_fraction:.0%} of the fitted points repeat identical "
            "susceptibility values (weak, resolution-limited signal); theta "
            "is likely biased low — tighten fit_range or set min_chi"
        )

    result["diagnostics"] = {
        "T": T,
        "inv_chi": _inverse_susceptibility(chi),
        "T_fit": T_fit,
        "inv_chi_fit": inv_chi,
        "line_T": np.array([theta, T_fit.max()]),
        "line_inv_chi": np.array([0.0, slope * T_fit.max() + intercept]),
    }
    return result


def curie_Ms_squared_extrapolation(T, M, fit_range=None, exponent=2.0,
                                   min_points=5, min_m=None):
    """
    Mean-field (Moskowitz, 1981) extrapolation of Ms**exponent to zero.

    Fits ``M**exponent`` linearly in temperature over ``fit_range`` and returns
    the x-intercept (where ``M**exponent = 0``) as the Curie temperature. This
    is the extrapolation method of Moskowitz (1981,
    doi:10.1016/0012-821X(81)90028-5) for saturation-magnetization (Ms-T)
    thermomagnetic curves whose signal terminates below Tc — e.g.
    titanomaghemites that chemically invert on heating before Ms reaches zero,
    so a direct Ms = 0 crossing is unavailable.

    Near Tc a second-order (mean-field / Landau-Belov) treatment gives
    Js proportional to (Tc - T)**(1/2), so Js**2 is linear in T and
    extrapolates to zero at Tc (Moskowitz, 1981, eqs. 4-5). This is the
    magnetization-space analog of the Curie-Weiss inverse-susceptibility
    method: there 1/chi rises linearly to a zero at theta; here Ms**2 falls
    linearly to a zero at Tc, so ``curie_temp = -intercept/slope`` with the
    slope required to be negative. (Moskowitz normalizes by Js0 = Js(T0); the
    normalization does not change the x-intercept and is omitted here.)

    The mean-field form is valid for T/Tc > 0.8 (roughly the uppermost ~100 C
    below Tc), so restrict ``fit_range`` to the steep descent below where the
    curve flattens out or the sample alters; report the window. Following
    Moskowitz, ``exponent=2`` (critical exponent beta = 1/2) is the
    theoretically justified, best-conditioned choice and minimized his fit
    error (+/-5 C) on standards (Fe3O4 572 C, Ni 360 C, CrO2 133 C). For a
    mean-field curve exponent=2 is exact; any other exponent introduces
    curvature into the fitted data and moves the extrapolated Tc off the true
    value. Moskowitz reported that a smaller exponent shifted Tc lower for his
    irreversible titanomaghemite samples; on ideal and mean-field curves a
    smaller exponent instead biases Tc high, so the direction of the bias
    depends on the true curve shape. For a multiphase sample only the Curie
    temperature of the highest-Tc phase is recovered.

    Parameters
    ----------
    T : array-like
        Temperatures, ascending (Celsius or Kelvin; Tc is returned in the same
        unit as the input, since the x-intercept is unit-invariant).
    M : array-like
        Saturation-magnetization (Ms) values.
    fit_range : tuple of (float, float), optional
        Temperature interval for the linear fit of ``M**exponent``. If None,
        the upper 40 percent of the temperature span is used — a starting
        guess only; inspect the fit and set the window explicitly (below the
        flattening/alteration temperature) for reported values.
    exponent : float, optional
        Power to which ``M`` is raised before the linear fit (default 2.0,
        i.e. beta = 1/2). Any other exponent introduces curvature into the
        fit and moves Tc off the mean-field value (Moskowitz, 1981).
    min_points : int, optional
        Minimum number of usable points in the window (default 5; floored at
        3, since the covariance fit needs more than two points).
    min_m : float, optional
        Exclude points with magnetization below this value from the fit (same
        units as ``M``). Useful for screening out a flattened, weak, or
        altered tail.

    Returns
    -------
    dict
        ``curie_temp`` (Tc = -intercept/slope, in the input temperature unit),
        ``curie_temp_stderr`` (1-sigma from the fit covariance), ``params``
        with ``slope``, ``intercept``, ``r_squared``, ``n_points``,
        ``fit_range``, ``exponent``, a ``note`` when the fit is not usable
        (too few points or a non-negative slope), and a ``warning`` when the
        fitted points are dominated by repeated (flattened/altered) values,
        and ``diagnostics`` with ``T``, ``m_pow`` (= ``M**exponent``), the
        fitted points, and the extrapolated line.
    """
    T = np.asarray(T, dtype=float)
    M = np.asarray(M, dtype=float)
    # a straight-line covariance fit needs more than two points; below three
    # np.polyfit(..., cov=True) raises instead of returning gracefully
    min_points = max(int(min_points), 3)

    if fit_range is None:
        t_span = T.max() - T.min()
        fit_range = (T.min() + 0.6 * t_span, T.max())

    mask = (
        (T >= fit_range[0])
        & (T <= fit_range[1])
        & np.isfinite(M)
        & (M > 0)
    )
    if min_m is not None:
        mask &= M >= min_m
    result = {
        "curie_temp": np.nan,
        "curie_temp_stderr": np.nan,
        "params": {"fit_range": (float(fit_range[0]), float(fit_range[1])),
                   "n_points": int(mask.sum()),
                   "exponent": float(exponent)},
        "diagnostics": {},
    }
    if mask.sum() < min_points:
        result["params"]["note"] = (
            f"only {int(mask.sum())} usable points in fit_range; "
            f"at least {min_points} required"
        )
        return result

    T_fit = T[mask]
    m_pow_fit = M[mask] ** exponent

    (slope, intercept), cov = np.polyfit(T_fit, m_pow_fit, 1, cov=True)
    if slope >= 0:
        # Ms**exponent must decrease with T toward the transition; a
        # non-negative slope means the window is not on the descending limb
        # below Tc (wrong window, or a flattened/altered tail)
        result["params"]["note"] = (
            "non-negative slope in the Ms**exponent fit; the fitting window "
            "does not sample the descending magnetization below Tc — adjust "
            "fit_range"
        )
        return result
    tc = -intercept / slope

    # 1-sigma uncertainty on Tc from the fit covariance
    d_tc_d_slope = intercept / slope**2
    d_tc_d_intercept = -1.0 / slope
    var_tc = (
        d_tc_d_slope**2 * cov[0, 0]
        + d_tc_d_intercept**2 * cov[1, 1]
        + 2.0 * d_tc_d_slope * d_tc_d_intercept * cov[0, 1]
    )
    tc_stderr = float(np.sqrt(var_tc)) if var_tc >= 0 else np.nan

    predicted = slope * T_fit + intercept
    ss_res = float(np.sum((m_pow_fit - predicted) ** 2))
    ss_tot = float(np.sum((m_pow_fit - m_pow_fit.mean()) ** 2))
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else np.nan

    result["curie_temp"] = float(tc)
    result["curie_temp_stderr"] = tc_stderr
    result["params"].update({
        "slope": float(slope),
        "intercept": float(intercept),
        "r_squared": float(r_squared),
    })

    # repeated identical magnetization values in the window signal a flattened
    # or altered tail, which flattens the fitted slope and biases Tc
    fraction_repeated = _repeated_value_fraction(M[mask])
    if fraction_repeated > 1.0 / 3.0:
        result["params"]["warning"] = (
            f"{fraction_repeated:.0%} of the fitted points repeat identical "
            "magnetization values (flattened or altered tail); Tc is likely "
            "biased — tighten fit_range or set min_m"
        )

    m_pow_all = np.full_like(M, np.nan)
    positive = np.isfinite(M) & (M > 0)
    m_pow_all[positive] = M[positive] ** exponent
    result["diagnostics"] = {
        "T": T,
        "m_pow": m_pow_all,
        "T_fit": T_fit,
        "m_pow_fit": m_pow_fit,
        "line_T": np.array([tc, T_fit.max()]),
        "line_m_pow": np.array([0.0, slope * T_fit.max() + intercept]),
    }
    return result


def landau_magnetization(tau, h):
    """
    Reduced magnetization from the Landau equation of state with field term.

    Solves ``m**3 + tau*m = h`` for the physical (largest real) root, where
    ``tau = (T - Tc)/Tc`` is the reduced temperature and ``h`` is the reduced
    field (Fabian et al., 2013, doi:10.1029/2012GC004440, eqs. 3-5). For
    ``h = 0`` this reduces to ``m = sqrt(-tau)`` below the Curie temperature
    and ``m = 0`` above it; for ``h > 0`` the transition is rounded and a
    field-induced tail persists above Tc.

    Parameters
    ----------
    tau : array-like
        Reduced temperatures (T - Tc)/Tc; requires absolute temperatures
        (Kelvin) in the ratio.
    h : float
        Reduced field, >= 0.

    Returns
    -------
    numpy.ndarray
        Reduced magnetization m at each tau.
    """
    tau = np.atleast_1d(np.asarray(tau, dtype=float))
    p = tau
    q = -float(h)

    m = np.empty_like(p)
    disc = q**2 / 4.0 + p**3 / 27.0

    # one real root (Cardano); q <= 0 so -q/2 >= 0 and this root is >= 0
    single = disc >= 0
    if np.any(single):
        sq = np.sqrt(disc[single])
        m[single] = np.cbrt(-q / 2.0 + sq) + np.cbrt(-q / 2.0 - sq)

    # three real roots (trigonometric form); the k=0 root is the largest
    triple = ~single
    if np.any(triple):
        pt = p[triple]
        arg = (3.0 * q) / (2.0 * pt) * np.sqrt(-3.0 / pt)
        arg = np.clip(arg, -1.0, 1.0)
        m[triple] = 2.0 * np.sqrt(-pt / 3.0) * np.cos(np.arccos(arg) / 3.0)

    return m


def curie_landau_fit(T, M, fit_range=None, temp_unit="C", tc_bounds=None,
                     n_grid=40, window_fraction=0.8, background="auto"):
    """
    Fit the in-field Landau equation of state to a magnetization curve M(T).

    The model is ``M(T) = M0 * m(tau; h)`` where m is the physical root of the
    Landau equation of state ``m**3 + tau*m = h`` with ``tau = (T - Tc)/Tc``
    in absolute temperature (Fabian et al., 2013, doi:10.1029/2012GC004440,
    eqs. 3-5). The reduced field h rounds the transition and produces the
    field-induced tail above Tc. In the ``h = 0`` limit the model is
    ``M = M0*sqrt(1 - T/Tc)`` below Tc — the mean-field form underlying the
    extrapolation method of Moskowitz (1981,
    doi:10.1016/0012-821X(81)90028-5).

    The equation of state comes from "the approximate fourth-order expansion
    of the zero-field free energy near TC" (Fabian et al., 2013, p. 949,
    para. 12), so it describes M(T) only near the transition. Fabian et al.
    (2013) do not fit it to data and give no fitting interval; they use it to
    show that in a field Tc is at the inflection point of M(T). Moskowitz
    (1981, p. 87) gives the interval for the same mean-field law: it "is an
    adequate description of the temperature variation of Js near Tc for
    T/Tc > 0.8". By default the fit is therefore restricted to
    ``T >= window_fraction * Tc`` (in kelvin), with Tc the fit's own
    estimate: a fit to the whole curve gives the first Tc, and the window is
    recomputed from each new Tc until it no longer changes. Real Ms(T) does
    not follow the mean-field shape far below Tc (critical exponents of
    0.3-0.6 rather than 1/2; Moskowitz, 1981), and a fit from room
    temperature biases Tc high by more than its formal uncertainty. The
    whole-curve estimate is returned in ``params['tc_whole_curve']``; its
    difference from ``curie_temp`` is a measure of the model dependence that
    the formal uncertainty does not include.

    When the data end below Tc the fit operates in Moskowitz-style
    extrapolation mode: this is the only option for runs that end below Tc,
    but the reliability of the extrapolated Tc decays rapidly with the
    distance between the highest measured temperature and Tc, and the formal
    uncertainty then underestimates the true (model-dependence dominated)
    uncertainty.

    A measured curve that levels off above Tc at a value other than zero
    (the holder, paramagnetic minerals) is fitted with a constant added to
    the model, ``M(T) = M0 * m(tau; h) + c``: without it the fit has to bend
    the ferromagnetic curve down to that level, and an offset twice the
    ferromagnetic signal gave Tc = 1343 °C for a synthetic curve with
    Tc = 580 °C (579.9 °C with the constant). By default
    (``background='auto'``) the constant is fitted when the curve passes its
    steepest descent below the top tenth of its temperature span and lies
    there more than a tenth of its range away from zero; the
    constant is then kept from rising above the lowest fitted points (the
    model adds the field-induced tail on top of it) and Tc within the fitted
    interval, which keeps a constant far below the data from trading off
    against an extrapolated Tc. A curve that falls to about zero, or a run that
    ends below Tc (where the level is not constrained), is fitted without it.

    Caveats: the model describes a single ferromagnetic phase near its
    transition; admixed paramagnetic signal, multiple phases, or alteration
    during heating violate it — restrict ``fit_range`` to isolate one
    transition. Applied to low-field susceptibility the model does not
    describe the dominant susceptibility mechanisms (see Fabian et al., 2013)
    and results should be treated as qualitative.

    Parameters
    ----------
    T : array-like
        Temperatures, ascending, in ``temp_unit``.
    M : array-like
        Magnetization values.
    fit_range : tuple of (float, float), optional
        Temperature interval (in ``temp_unit``) used in the fit. Default
        None: the points at ``T >= window_fraction * Tc`` (kelvin), as
        described above. Pass the span of the data to fit the whole curve.
    temp_unit : {'C', 'K'}, optional
        Unit of the input temperatures (default 'C'). The reduced temperature
        is always formed in Kelvin internally; results are returned in
        ``temp_unit``.
    tc_bounds : tuple of (float, float), optional
        Bounds for Tc in Kelvin (default: (min(T)+1 K, 2000 K) of the fitted
        points). Tighten for extrapolation fits when independent constraints
        exist.
    n_grid : int, optional
        Number of Tc values in the coarse initialization grid (default 40).
    window_fraction : float, optional
        Lower end of the default window as a fraction of Tc in kelvin
        (default 0.8, Moskowitz, 1981). Not used with ``fit_range``.
    background : {'auto', True, False}, optional
        Fit a constant background ``c`` with the model (see above). Default
        'auto': when the curve levels off above its transition away from
        zero.

    Returns
    -------
    dict
        ``curie_temp`` and ``curie_temp_stderr`` in ``temp_unit``, ``params``
        with ``M0``, ``h``, ``background`` (c, 0 when not fitted), ``rss``,
        ``n_points``, ``fit_range`` (the
        interval fitted), ``tc_bounds``, ``extrapolation`` (True when the
        highest fitted temperature is below the fitted Tc) and, for the
        default window, ``window`` (its definition) and ``tc_whole_curve``,
        a ``warning`` when the window holds fewer than five points and the
        whole curve was fitted instead, and ``diagnostics`` with the fitted data
        and a dense model curve for plotting.
    """
    T = np.asarray(T, dtype=float)
    M = np.asarray(M, dtype=float)

    finite = np.isfinite(T) & np.isfinite(M)
    T = T[finite]
    M = M[finite]

    T_K = convert_temperature(T, temp_unit, "K")
    if background == "auto":
        background = _levels_off_above_transition(T, M)
    background = bool(background)
    if fit_range is not None:
        result = _landau_fit_points(T, T_K, M, (T >= fit_range[0]) & (T <= fit_range[1]),
                                    temp_unit, tc_bounds, n_grid, background)
        result["params"]["fit_range"] = (float(fit_range[0]), float(fit_range[1]))
        return result

    whole = _landau_fit_points(T, T_K, M, np.ones(T.size, dtype=bool), temp_unit, tc_bounds, n_grid, background)
    if not np.isfinite(whole["curie_temp"]):
        return whole
    tc_whole = whole["curie_temp"]
    window = f"T >= {window_fraction:g} Tc (K)"
    result, mask = whole, np.ones(T.size, dtype=bool)
    for _ in range(20):
        tc_K = convert_temperature(np.array([result["curie_temp"]]), temp_unit, "K")[0]
        new_mask = T_K >= window_fraction * tc_K
        if new_mask.sum() < 5:
            result = whole
            result["params"]["warning"] = (f"fewer than five points at {window}: "
                                           "the whole curve was fitted")
            break
        if np.array_equal(new_mask, mask):
            break
        mask = new_mask
        trial = _landau_fit_points(T, T_K, M, mask, temp_unit, tc_bounds, n_grid, background)
        if not np.isfinite(trial["curie_temp"]):
            result = whole
            result["params"]["warning"] = f"no fit at {window}: the whole curve was fitted"
            break
        result = trial
    result["params"]["window"] = window
    result["params"]["tc_whole_curve"] = float(tc_whole)
    return result


def _levels_off_above_transition(T, M):
    """Whether a curve levels off above its transition at a level away from zero.

    The curve's steepest descent (the steepest slope fitted by least squares
    over any twentieth of its temperature span, so that a noisy point does
    not decide) must lie below the top tenth of the span, and the curve must
    lie there more than a tenth of its range from zero. A run that ends
    below Tc descends most steeply at its end.
    """
    T, M = _dedupe_temperatures(T, M)
    if T.size < 10:
        return False
    span = T.max() - T.min()
    starts = np.linspace(T.min(), T.max() - 0.05 * span, 40)
    slopes = []
    for t in starts:
        window = (T >= t) & (T <= t + 0.05 * span)
        slopes.append(np.polyfit(T[window], M[window], 1)[0] if window.sum() >= 3 else np.nan)
    slopes = np.asarray(slopes)
    if not np.isfinite(slopes).any() or np.nanmin(slopes) >= 0:
        return False
    steepest_end = starts[int(np.nanargmin(slopes))] + 0.05 * span
    top = T >= T.max() - 0.1 * span
    level = float(np.median(M[top]))
    return bool(steepest_end < T.max() - 0.1 * span and abs(level) > 0.1 * (M.max() - M.min()))


def _landau_fit_points(T, T_K, M, fit_mask, temp_unit, tc_bounds, n_grid, background=False):
    """curie_landau_fit of the points in ``fit_mask``; ``fit_range`` is their span. With ``background`` a
    constant is fitted with the model."""
    T_fit = T_K[fit_mask]
    M_fit = M[fit_mask]
    span = convert_temperature(T_fit, "K", temp_unit) if T_fit.size else T_fit
    fit_range = (float(span.min()), float(span.max())) if T_fit.size else (np.nan, np.nan)

    result = {
        "curie_temp": np.nan,
        "curie_temp_stderr": np.nan,
        "params": {"fit_range": fit_range,
                   "n_points": int(T_fit.size)},
        "diagnostics": {},
    }
    if T_fit.size < 5:
        result["params"]["note"] = "insufficient points for Landau fit"
        return result

    if tc_bounds is None:
        tc_bounds = (float(T_fit.min()) + 1.0, 2000.0)

    m_scale = float(np.max(np.abs(M_fit)))
    if m_scale == 0:
        result["params"]["note"] = "magnetization is identically zero"
        return result
    M_norm = M_fit / m_scale

    h_init = 1e-3

    def coarse_rss(tc):
        """Best M0 (and constant) for Tc = tc at h_init, by linear least squares, and the misfit."""
        m = landau_magnetization((T_fit - tc) / tc, h_init)
        design = np.column_stack([m, np.ones_like(m)]) if background else m[:, None]
        if not np.any(m):
            return np.inf, 0.0, 0.0
        coefficients = np.linalg.lstsq(design, M_norm, rcond=None)[0]
        misfit = float(np.sum((M_norm - design @ coefficients) ** 2))
        return misfit, float(coefficients[0]), float(coefficients[1]) if background else 0.0

    tc_high = min(tc_bounds[1], float(T_fit.max())) if background else tc_bounds[1]
    tc_grid = np.linspace(tc_bounds[0], max(tc_high, tc_bounds[0] + 1.0), n_grid)
    grid_results = [coarse_rss(tc) for tc in tc_grid]
    best_i = int(np.argmin([r[0] for r in grid_results]))
    tc0 = float(tc_grid[best_i])
    m00 = max(grid_results[best_i][1], 1e-6)
    c0 = grid_results[best_i][2]

    def residuals(params):
        m0, tc, h = params[:3]
        c = params[3] if background else 0.0
        m = landau_magnetization((T_fit - tc) / tc, h)
        return m0 * m + c - M_norm

    lower, upper, x0 = [0.0, tc_bounds[0], 0.0], [np.inf, tc_bounds[1], 10.0], [m00, tc0, h_init]
    if background:
        # the constant is the level the curve reaches above Tc, which the fitted points then include: it lies
        # below their lowest value (the model adds the field-induced tail on top of it), and Tc lies within
        # them; left free, a constant far below the data trades off against an extrapolated Tc
        lowest, spread = float(M_norm.min()), float(M_norm.max() - M_norm.min())
        c_bounds = (lowest - 1.0 * spread, lowest + 0.02 * spread)
        upper[1] = min(upper[1], max(float(T_fit.max()), lower[1] + 1.0))
        x0 = [m00, min(max(tc0, lower[1]), upper[1]), h_init, min(max(c0, c_bounds[0]), c_bounds[1])]
        lower, upper = lower + [c_bounds[0]], upper + [c_bounds[1]]
    fit = least_squares(residuals, x0=x0, bounds=(lower, upper))

    m0, tc_K, h = fit.x[:3]
    c = float(fit.x[3]) if background else 0.0
    n, n_params = T_fit.size, len(fit.x)
    rss = 2.0 * fit.cost  # least_squares cost is 0.5 * sum(residuals**2)

    tc_stderr_K = np.nan
    if n > n_params:
        try:
            cov = np.linalg.pinv(fit.jac.T @ fit.jac) * rss / (n - n_params)
            tc_stderr_K = float(np.sqrt(cov[1, 1]))
        except np.linalg.LinAlgError:
            pass

    curie_temp = float(convert_temperature(np.array([tc_K]), "K", temp_unit)[0])

    # dense model curve across the data range, extended past Tc for
    # extrapolation fits
    T_dense_K = np.linspace(T_K.min(), max(T_K.max(), tc_K * 1.05), 500)
    M_dense = m_scale * (m0 * landau_magnetization((T_dense_K - tc_K) / tc_K, h) + c)

    result["curie_temp"] = curie_temp
    result["curie_temp_stderr"] = tc_stderr_K  # kelvin- and celsius-degree intervals are equal
    result["params"].update({
        "M0": float(m0 * m_scale),
        "h": float(h),
        "background": float(c * m_scale),
        "rss": float(rss * m_scale**2),
        "tc_bounds": (float(tc_bounds[0]), float(tc_bounds[1])),
        "extrapolation": bool(T_fit.max() < tc_K),
    })
    result["diagnostics"] = {
        "T": T,
        "M": M,
        "T_fit": convert_temperature(T_fit, "K", temp_unit),
        "M_fit": M_fit,
        "model_T": convert_temperature(T_dense_K, "K", temp_unit),
        "model_M": M_dense,
    }
    return result


_CURIE_CHI_METHOD_CAVEATS = {
    "max_curvature": (
        "maximum-curvature estimate on susceptibility lacks a rigorous "
        "physical basis and lies above the inflection-point Tc; it "
        "coincides with the two-tangent estimate and can overestimate Tc "
        "(Fabian et al., 2013; Petrovsky & Kapicka, 2006)"
    ),
    "two_tangent": (
        "two-tangent intersection on susceptibility lacks a rigorous "
        "physical basis and lies above the inflection-point Tc; it "
        "coincides with the maximum-curvature estimate and can overestimate "
        "Tc (Fabian et al., 2013; Petrovsky & Kapicka, 2006)"
    ),
    "landau": (
        "the Landau M(T) model does not describe the mechanisms that "
        "dominate low-field susceptibility near Tc (Fabian et al., 2013); "
        "treat as qualitative"
    ),
}

_CURIE_METHOD_NOTES = {
    "inflection": (
        "inflection point (minimum of dM/dT or dχ/dT); for in-field M(T) "
        "this is the Curie temperature (Fabian et al., 2013)"
    ),
    "max_curvature": (
        "maximum of d2y/dT2 (Ade-Hall et al., 1965; legacy ipmag.curie); "
        "lies systematically above the inflection-point Tc on M(T) curves "
        "(Fabian et al., 2013)"
    ),
    "two_tangent": (
        "intersecting tangents (Gromme et al., 1969); coincides with the "
        "max-curvature estimate and overestimates Tc on M(T) (Fabian et "
        "al., 2013)"
    ),
    "inverse_susceptibility": (
        "Curie-Weiss extrapolation of 1/chi; theta is model dependent and "
        "can fall below Tc for ferrimagnets, whose 1/chi is hyperbolic just "
        "above Tc; the onset of the linear interval approximates Tc "
        "(Petrovsky & Kapicka, 2006)"
    ),
    "landau": (
        "fit of the in-field Landau equation of state (Fabian et al., 2013); "
        "Tc at the inflection point, with formal uncertainty"
    ),
    "ms_squared_extrapolation": (
        "Ms^2 extrapolation (Moskowitz, 1981); mean-field extrapolation of "
        "Ms^2 to zero for M(T) curves that end below Tc, e.g. titanomaghemites "
        "that invert on heating; recovers only the highest-Tc phase"
    ),
}


def _temp_unit_label(temp_unit):
    """
    Axis/report label for a temperature unit: '°C' for Celsius, 'K' for
    kelvin (which takes no degree sign).
    """
    return "K" if temp_unit == "K" else f"°{temp_unit}"


# Units of thermomagnetic data keyed by the normalization suffix of the MagIC
# measurements column: mass-normalized susceptibility (susc_chi_mass) is in
# m³/kg while volume susceptibility (susc_chi_volume, the usual Kappabridge
# K-T output) is the dimensionless SI value.
_THERMOMAG_CHI_UNITS = {"_mass": "m³ kg⁻¹", "_volume": "SI"}
_THERMOMAG_MAGN_UNITS = {"_mass": "Am² kg⁻¹", "_volume": "A m⁻¹",
                         "_moment": "Am²"}


def _thermomag_y_label(magnetic_column, is_susceptibility):
    """
    Axis label for thermomagnetic data, with the unit implied by the MagIC
    normalization suffix of ``magnetic_column`` (e.g. 'χ (m³ kg⁻¹)' for
    susc_chi_mass, 'χ (SI)' for susc_chi_volume, 'M (A m⁻¹)' for
    magn_volume). A column without a recognized suffix gets the bare symbol
    rather than a unit that may be wrong.
    """
    symbol = "χ" if is_susceptibility else "M"
    units = _THERMOMAG_CHI_UNITS if is_susceptibility else _THERMOMAG_MAGN_UNITS
    column = magnetic_column.lower()
    for suffix, unit in units.items():
        if column.endswith(suffix):
            return f"{symbol} ({unit})"
    return symbol


def _branch_shade(color, branch):
    """
    Branch-dependent shade of a method color: the heating branch keeps the
    base color and the cooling branch is lightened (blended halfway toward
    white), so heating/cooling artists drawn in the same method color remain
    distinguishable even where solid and dashed lines nearly coincide.
    """
    if branch != "cooling":
        return color
    r, g, b = colors.to_rgb(color)
    return (r + (1.0 - r) * 0.5, g + (1.0 - g) * 0.5, b + (1.0 - b) * 0.5)


def _resolve_thermomag_data_type(data_type, magnetic_column):
    """
    Resolve whether a magnetic column holds susceptibility or magnetization.

    Parameters
    ----------
    data_type : {'susceptibility', 'magnetization', None}
        Explicit data type; when None it is inferred from whether
        ``magnetic_column`` contains 'susc' or 'chi'.
    magnetic_column : str
        Name of the magnetic data column.

    Returns
    -------
    str
        'susceptibility' or 'magnetization'.
    """
    if data_type is None:
        column = magnetic_column.lower()
        return ("susceptibility" if ("susc" in column or "chi" in column)
                else "magnetization")
    if data_type not in ("susceptibility", "magnetization"):
        raise ValueError(
            f"data_type must be 'susceptibility', 'magnetization', or None "
            f"(got '{data_type}')"
        )
    return data_type


# estimators whose Curie temperature lies within the measured curve; the
# extrapolating ones (Curie-Weiss, Ms^2, Landau) may legitimately fall outside
_CURIE_INTERPOLATING_METHODS = ("inflection", "max_curvature", "two_tangent")


def _assess_curie_estimate(method, curie_temp, params, T, temp_unit, smooth_window=0):
    """Whether a Curie-temperature estimate can be reported, and why not.

    An estimate is rejected (NaN) when the estimator flags it unreliable,
    when it is below 0 K, and, for the estimators that read the temperature
    off the measured curve, when it lies outside the measured temperatures
    or within three (median) sample spacings or half a smoothing window (the
    reach of the window) of either end of them, where the derivatives and tangents are
    formed from one-sided or reflected data. A warning the estimator attached (e.g. repeated, resolution-limited
    values in a fit window) is passed on without rejecting the estimate.

    Returns
    -------
    curie_temp : float
        The estimate, or NaN when rejected.
    reliable : bool
    warning : str
        Why the estimate was rejected, or the estimator's warning ('' if none).
    """
    params = params if isinstance(params, dict) else {}
    warning = params.get("warning") or ""
    if not np.isfinite(curie_temp):
        return np.nan, False, params.get("note") or "no estimate"
    if params.get("reliable") is False:
        return np.nan, False, params.get("note") or "flagged unreliable by the estimator"
    if convert_temperature(np.array([curie_temp]), temp_unit, "K")[0] <= 0:
        return np.nan, False, (f"the estimate ({curie_temp:.0f} {_temp_unit_label(temp_unit)}) "
                               "is below 0 K")
    T = np.asarray(T, dtype=float)
    T = T[np.isfinite(T)]
    if method in _CURIE_INTERPOLATING_METHODS and T.size >= 4:
        T = np.sort(T)
        if curie_temp < T[0] or curie_temp > T[-1]:
            return np.nan, False, (f"the estimate ({curie_temp:.0f}) lies outside the measured "
                                   f"temperatures ({T[0]:.0f}-{T[-1]:.0f})")
        margin = max(3 * np.median(np.diff(T)), (smooth_window or 0) / 2)
        if curie_temp <= T[0] + margin or curie_temp >= T[-1] - margin:
            return np.nan, False, (f"the estimate ({curie_temp:.0f}) lies at the end of the branch "
                                   f"({T[0]:.0f}-{T[-1]:.0f}), within three sample spacings or half "
                                   "a smoothing window of it")
    return float(curie_temp), True, warning


def curie_temperature_estimates(
    experiment,
    methods=None,
    temperature_column="meas_temp",
    magnetic_column="susc_chi_mass",
    temp_unit="C",
    input_unit="K",
    smooth_window=0,
    remove_holder=True,
    branches=("heating", "cooling"),
    method_kwargs=None,
    print_estimates=False,
    data_type=None,
    branch_data=None,
    return_method_results=False,
):
    """
    Estimate the Curie temperature of a thermomagnetic experiment with
    multiple methods and return a tidy comparison table.

    The experiment is preprocessed with ``prepare_thermomag_branches`` and
    each requested method is applied to each requested branch. Systematic
    differences between the estimates are expected and diagnostic: see the
    module notes above and Lattard et al. (2006, doi:10.1029/2006JB004591)
    for the magnitude of inter-method offsets on synthetic titanomagnetites.

    The available methods are:

    * ``'inflection'`` — inflection point (``curie_derivative_estimates``);
      the recommended estimator for in-field M(T).
    * ``'max_curvature'`` — second-derivative maximum
      (``curie_derivative_estimates``); classical, biased high on M(T).
    * ``'two_tangent'`` — intersecting tangents (``curie_two_tangent``);
      for M(T), discouraged on susceptibility.
    * ``'inverse_susceptibility'`` — Curie-Weiss extrapolation
      (``curie_inverse_susceptibility``); for susceptibility, heating branch.
    * ``'landau'`` — in-field Landau equation-of-state fit
      (``curie_landau_fit``); for M(T), supports extrapolation from runs
      that end below Tc.
    * ``'ms_squared_extrapolation'`` — mean-field extrapolation of Ms^2 to
      zero (``curie_Ms_squared_extrapolation``; Moskowitz, 1981); for M(T)
      curves that end below Tc. Not selectable for susceptibility data.

    Parameters
    ----------
    experiment : pandas.DataFrame
        MagIC-formatted experiment DataFrame.
    methods : sequence of str, optional
        Methods to apply. Default depends on the data type (see
        ``data_type``): susceptibility data use
        ``('inflection', 'max_curvature', 'inverse_susceptibility')``;
        magnetization data use
        ``('inflection', 'max_curvature', 'two_tangent', 'landau')``.
    temperature_column : str, optional
        Name of the temperature column (default 'meas_temp').
    magnetic_column : str, optional
        Name of the magnetization/susceptibility column
        (default 'susc_chi_mass').
    temp_unit : {'C', 'K'}, optional
        Unit for reported temperatures (default 'C').
    input_unit : {'K', 'C'}, optional
        Unit of the temperatures in ``experiment`` (default 'K', the MagIC
        convention).
    smooth_window : float, optional
        Smoothing window width in ``temp_unit`` (default 0, no smoothing),
        applied to the signal by ``prepare_thermomag_branches``; the
        derivatives of the smoothed signal are not smoothed again, and the
        Curie-Weiss and Ms^2 fits use the unsmoothed (de-duplicated)
        branch.
        Derivative-based methods generally require smoothing of noisy data;
        see ``optimize_moving_average_window``.
    remove_holder : bool, optional
        Subtract the per-branch minimum from the curves the derivative and
        two-tangent estimates are read from (default True); a constant does
        not move those estimates. The Curie-Weiss, Ms^2 and Landau fits
        always see the signal as measured (the minimum added back): the
        minimum of a branch is not a holder measurement, and subtracting it
        moved, e.g., an Ms^2 extrapolation of a mean-field curve with
        Tc = 580 C to 527 C and a Landau extrapolation to 468 C.
    branches : sequence of str, optional
        Branches to analyze, from ('heating', 'cooling').
    method_kwargs : dict, optional
        Per-method keyword arguments, e.g.
        ``{'inverse_susceptibility': {'fit_range': (620, 700)},
        'landau': {'fit_range': (300, 650)}}``. The keys ``'inflection'``
        and ``'max_curvature'`` (or the shared key ``'derivative'``) forward
        options such as ``t_range`` to ``curie_derivative_estimates``.
        Unknown keys raise a ValueError rather than being silently ignored.
    print_estimates : bool, optional
        Print a one-line summary per estimate (default False).
    data_type : {'susceptibility', 'magnetization', None}, optional
        Explicit data type, controlling the default method set and the
        caveat notes. When None (default), inferred from whether
        ``magnetic_column`` contains 'susc' or 'chi'.
    branch_data : dict, optional
        Precomputed output of ``prepare_thermomag_branches`` (with matching
        preprocessing arguments). When provided, preprocessing is skipped —
        used by ``plot_curie_estimates`` to avoid recomputation.
    return_method_results : bool, optional
        If True, also return a dict keyed by ``(branch, method)`` holding
        each estimator's full result (including ``diagnostics``), for
        plotting or further analysis (default False).

    Returns
    -------
    pandas.DataFrame or (pandas.DataFrame, dict)
        One row per (branch, method) with columns ``specimen``,
        ``experiment``, ``branch``, ``method``, ``curie_temp``,
        ``curie_temp_stderr``, ``temp_unit``, ``params`` (dict of
        method-specific parameters, with ``smooth_window`` where the estimate
        was read from the smoothed curve), ``notes``, ``data_type``
        ('susceptibility' or 'magnetization'), ``reliable`` and
        ``warning``. An estimate the estimator flags unreliable, one below
        0 K, and (for the inflection, maximum-curvature and two-tangent
        estimates) one outside the measured temperatures or within three
        sample spacings or half a smoothing window of the end of the
        branch is
        reported as NaN with ``reliable`` False, the reason in ``warning``
        and ``notes``, and the rejected value in
        ``params['rejected_curie_temp']``; a warning from the estimator that
        does not reject the estimate (e.g. repeated values in a fit window)
        is in ``warning`` and ``notes`` too. With
        ``return_method_results=True``, additionally the per-(branch,
        method) result dicts.
    """
    if method_kwargs is None:
        method_kwargs = {}

    data_type = _resolve_thermomag_data_type(data_type, magnetic_column)
    is_susceptibility = data_type == "susceptibility"
    if methods is None:
        if is_susceptibility:
            methods = ("inflection", "max_curvature", "inverse_susceptibility")
        else:
            methods = ("inflection", "max_curvature", "two_tangent", "landau")

    known = {"inflection", "max_curvature", "two_tangent",
             "inverse_susceptibility", "landau", "ms_squared_extrapolation"}
    unknown = set(methods) - known
    if unknown:
        raise ValueError(f"unknown method(s): {sorted(unknown)}; "
                         f"choose from {sorted(known)}")
    if is_susceptibility and "ms_squared_extrapolation" in methods:
        raise ValueError(
            "ms_squared_extrapolation is a magnetization (Ms-T) method and "
            "does not apply to susceptibility data; use data_type="
            "'magnetization' for Ms(T) experiments"
        )
    unknown_kwargs = set(method_kwargs) - known - {"derivative"}
    if unknown_kwargs:
        raise ValueError(
            f"unknown method_kwargs key(s): {sorted(unknown_kwargs)}; "
            f"choose from {sorted(known | {'derivative'})}"
        )
    if isinstance(branches, str):
        branches = (branches,)
    unknown_branches = set(branches) - {"heating", "cooling"}
    if unknown_branches:
        raise ValueError(
            f"unknown branch(es): {sorted(unknown_branches)}; "
            f"choose from ['cooling', 'heating']"
        )

    derivative_kwargs = {
        **method_kwargs.get("derivative", {}),
        **method_kwargs.get("inflection", {}),
        **method_kwargs.get("max_curvature", {}),
    }

    if branch_data is None:
        branch_data = prepare_thermomag_branches(
            experiment,
            temperature_column=temperature_column,
            magnetic_column=magnetic_column,
            temp_unit=temp_unit,
            input_unit=input_unit,
            smooth_window=smooth_window,
            remove_holder=remove_holder,
        )

    specimen = (experiment["specimen"].unique()[0]
                if "specimen" in experiment else "")
    experiment_name = (experiment["experiment"].unique()[0]
                       if "experiment" in experiment else "")

    rows = []
    method_results = {}
    for branch in branches:
        data = branch_data.get(branch)
        if data is None:
            continue
        T, y = data["T"], data["y"]
        # the least-squares fits (Curie-Weiss, Ms^2) take the unsmoothed,
        # de-duplicated branch: smoothing correlates the residuals and hides
        # the repeated, resolution-limited values their warnings look for
        holder = data.get("holder", 0.0)
        raw_T, raw_y = _dedupe_temperatures(data["raw_T"], data["raw_y"] + holder)

        derivative_result = None
        if "inflection" in methods or "max_curvature" in methods:
            derivative_result = curie_derivative_estimates(
                T, y, **derivative_kwargs
            )

        for method in methods:
            curie_temp = np.nan
            stderr = np.nan
            params = {}
            if method == "inflection":
                curie_temp = derivative_result["inflection_temp"]
                params = {"first_derivative_min_temp":
                          derivative_result["first_derivative_min_temp"]}
                if derivative_kwargs.get("t_range") is not None:
                    params["t_range"] = tuple(derivative_kwargs["t_range"])
                method_results[(branch, method)] = derivative_result
            elif method == "max_curvature":
                curie_temp = derivative_result["max_curvature_temp"]
                if derivative_kwargs.get("t_range") is not None:
                    params["t_range"] = tuple(derivative_kwargs["t_range"])
                method_results[(branch, method)] = derivative_result
            elif method == "two_tangent":
                r = curie_two_tangent(T, y, **method_kwargs.get("two_tangent", {}))
                curie_temp, params = r["curie_temp"], r["params"]
                method_results[(branch, method)] = r
            elif method == "inverse_susceptibility":
                r = curie_inverse_susceptibility(
                    raw_T, raw_y, **method_kwargs.get("inverse_susceptibility", {})
                )
                curie_temp, stderr, params = (r["curie_temp"],
                                              r["curie_temp_stderr"],
                                              r["params"])
                method_results[(branch, method)] = r
            elif method == "landau":
                landau_kwargs = dict(method_kwargs.get("landau", {}))
                landau_kwargs.setdefault("temp_unit", temp_unit)
                r = curie_landau_fit(T, y + holder, **landau_kwargs)
                curie_temp, stderr, params = (r["curie_temp"],
                                              r["curie_temp_stderr"],
                                              r["params"])
                method_results[(branch, method)] = r
            elif method == "ms_squared_extrapolation":
                r = curie_Ms_squared_extrapolation(
                    raw_T, raw_y, **method_kwargs.get("ms_squared_extrapolation", {})
                )
                curie_temp, stderr, params = (r["curie_temp"],
                                              r["curie_temp_stderr"],
                                              r["params"])
                method_results[(branch, method)] = r

            if smooth_window and method in ("inflection", "max_curvature", "two_tangent", "landau"):
                params = {**params, "smooth_window": float(smooth_window)}
            # the branch's temperature span: the window of an estimate given no window of its own
            params = {**params, "branch_range": (float(np.min(T)), float(np.max(T)))}

            notes = _CURIE_METHOD_NOTES[method]
            if is_susceptibility and method in _CURIE_CHI_METHOD_CAVEATS:
                notes = _CURIE_CHI_METHOD_CAVEATS[method]

            if method in ("inflection", "max_curvature"):
                T_used = derivative_result["diagnostics"]["T"]
            elif method in ("inverse_susceptibility", "ms_squared_extrapolation"):
                T_used = raw_T
            else:
                T_used = T
            raw_temp = curie_temp
            curie_temp, reliable, warning = _assess_curie_estimate(
                method, curie_temp, params, T_used, temp_unit, smooth_window)
            if not reliable:
                stderr = np.nan
                params = dict(params)
                if np.isfinite(raw_temp):
                    params["rejected_curie_temp"] = float(raw_temp)
            if warning:
                notes = f"{warning.rstrip('.')}. {notes}"

            rows.append({
                "specimen": specimen,
                "experiment": experiment_name,
                "branch": branch,
                "method": method,
                "curie_temp": curie_temp,
                "curie_temp_stderr": stderr,
                "temp_unit": temp_unit,
                "params": params,
                "notes": notes,
                "data_type": data_type,
                "reliable": reliable,
                "warning": warning,
            })
            if print_estimates and np.isfinite(curie_temp):
                stderr_text = (f" ± {stderr:.1f}" if np.isfinite(stderr) else "")
                print(f"{branch:<8} {method:<24} "
                      f"Tc = {curie_temp:.1f}{stderr_text} "
                      f"{_temp_unit_label(temp_unit)}")

    estimates = pd.DataFrame(rows, columns=[
        "specimen", "experiment", "branch", "method", "curie_temp",
        "curie_temp_stderr", "temp_unit", "params", "notes", "data_type",
        "reliable", "warning",
    ])
    if return_method_results:
        return estimates, method_results
    return estimates


# Okabe & Ito (2008) colorblind-safe colors used to distinguish Curie
# temperature estimation methods in plots
_CURIE_METHOD_COLORS = {
    "inflection": "#0072B2",             # blue
    "max_curvature": "#E69F00",          # orange
    "two_tangent": "#009E73",            # green
    "inverse_susceptibility": "#D55E00", # vermillion
    "landau": "#CC79A7",                 # purple
    "ms_squared_extrapolation": "#56B4E9",  # sky blue
}


def _autoscale_y_to_xlim(ax, xlim, margin=0.05):
    """
    Rescale the y axis of ``ax`` to the plotted data falling within ``xlim``.

    Vertical guide lines drawn with ``axvline`` live in blended (data x,
    axes y) coordinates and are excluded, so only curves and scatter points
    contribute to the limits.

    Parameters
    ----------
    ax : matplotlib.axes.Axes
        Axis to rescale.
    xlim : tuple of float
        (xmin, xmax) window over which to gather y values.
    margin : float, optional
        Fractional padding added above and below the data (default 0.05).
    """
    lo, hi = sorted(xlim)
    bounds = []
    for line in ax.get_lines():
        if line.get_transform() is not ax.transData:
            continue
        x = np.asarray(line.get_xdata(), dtype=float)
        y = np.asarray(line.get_ydata(), dtype=float)
        in_window = (x >= lo) & (x <= hi) & np.isfinite(y)
        if in_window.any():
            bounds.append((y[in_window].min(), y[in_window].max()))
    for collection in ax.collections:
        offsets = np.asarray(collection.get_offsets(), dtype=float)
        if offsets.ndim == 2 and offsets.shape[0]:
            x, y = offsets[:, 0], offsets[:, 1]
            in_window = (x >= lo) & (x <= hi) & np.isfinite(y)
            if in_window.any():
                bounds.append((y[in_window].min(), y[in_window].max()))
    if not bounds:
        return
    ymin = min(b[0] for b in bounds)
    ymax = max(b[1] for b in bounds)
    pad = margin * (ymax - ymin)
    if pad == 0:
        pad = margin * abs(ymax) if ymax != 0 else margin
    ax.set_ylim(ymin - pad, ymax + pad)


def plot_curie_estimates(
    experiment,
    methods=None,
    temperature_column="meas_temp",
    magnetic_column="susc_chi_mass",
    temp_unit="C",
    input_unit="K",
    smooth_window=0,
    remove_holder=True,
    branches=("heating", "cooling"),
    method_kwargs=None,
    figsize=(10, 10),
    legend_loc=None,
    xlim=None,
    ylim=None,
    return_figure=False,
    save_path=None,
    data_type=None,
):
    """
    Plot a thermomagnetic curve with Curie temperature estimates from
    multiple methods overlain.

    Produces a static matplotlib figure with up to three stacked panels:
    (a) the (holder-corrected) curve per branch with a vertical line at each
    method's estimate, the two-tangent construction, and the Landau model
    curve where those methods are requested; (b) the first and second
    derivatives with the inflection point and curvature maximum marked; and
    (c) 1/chi with the Curie-Weiss fit when ``'inverse_susceptibility'`` is
    requested. Method colors follow the colorblind-safe palette of Okabe &
    Ito (2008); heating estimates are drawn with solid lines and cooling
    estimates with dashed lines.

    Parameters mirror ``curie_temperature_estimates``; see that function for
    the estimation details and method caveats.

    Parameters
    ----------
    experiment : pandas.DataFrame
        MagIC-formatted experiment DataFrame.
    methods : sequence of str, optional
        Methods to display (default as in ``curie_temperature_estimates``).
    temperature_column, magnetic_column, temp_unit, input_unit,
    smooth_window, remove_holder, branches, method_kwargs, data_type :
        As in ``curie_temperature_estimates``.
    figsize : tuple, optional
        Figure size in inches (default (10, 10)).
    legend_loc : str, optional
        Legend location for the main panel, passed to
        ``matplotlib.axes.Axes.legend``. Default None: every panel's legend
        beside the panel, right of the axes, where it covers no data.
    xlim : tuple of float, optional
        Temperature-axis limits ``(tmin, tmax)`` in ``temp_unit``, applied
        to all panels (they share the x axis). Each panel's y axis is then
        autoscaled to the data within the window. Useful for zooming in on
        a transition temperature.
    ylim : tuple of float, optional
        y-axis limits for the main panel only; overrides the ``xlim``
        autoscaling there.
    return_figure : bool, optional
        If True, return ``(fig, axes)`` (default False).
    save_path : str, optional
        If given, save the figure to this path.

    Returns
    -------
    (matplotlib.figure.Figure, numpy.ndarray of Axes) or None
    """
    if method_kwargs is None:
        method_kwargs = {}

    data_type = _resolve_thermomag_data_type(data_type, magnetic_column)
    is_susceptibility = data_type == "susceptibility"
    derivative_label = "dχ/dT" if is_susceptibility else "dM/dT"
    if methods is None:
        if is_susceptibility:
            methods = ("inflection", "max_curvature", "inverse_susceptibility")
        else:
            methods = ("inflection", "max_curvature", "two_tangent", "landau")

    branch_data = prepare_thermomag_branches(
        experiment,
        temperature_column=temperature_column,
        magnetic_column=magnetic_column,
        temp_unit=temp_unit,
        input_unit=input_unit,
        smooth_window=smooth_window,
        remove_holder=remove_holder,
    )
    # single computation: the estimators run once here and both the tidy
    # table and the plotted constructions come from the same results
    estimates, method_results = curie_temperature_estimates(
        experiment,
        methods=methods,
        temperature_column=temperature_column,
        magnetic_column=magnetic_column,
        temp_unit=temp_unit,
        input_unit=input_unit,
        smooth_window=smooth_window,
        remove_holder=remove_holder,
        branches=branches,
        method_kwargs=method_kwargs,
        data_type=data_type,
        branch_data=branch_data,
        return_method_results=True,
    )

    want_derivative_panel = ("inflection" in methods
                             or "max_curvature" in methods)
    want_inverse_panel = "inverse_susceptibility" in methods
    n_panels = 1 + int(want_derivative_panel) + int(want_inverse_panel)

    fig, axes = plt.subplots(n_panels, 1, figsize=figsize, sharex=True)
    axes = np.atleast_1d(axes)
    ax_main = axes[0]
    ax_deriv = axes[1] if want_derivative_panel else None
    ax_inv = axes[-1] if want_inverse_panel else None

    branch_styles = {
        "heating": {"data_color": "#bbbbbb", "line_color": "#333333",
                    "linestyle": "-", "label": "heating"},
        "cooling": {"data_color": "#dddddd", "line_color": "#888888",
                    "linestyle": "--", "label": "cooling"},
    }
    y_label = _thermomag_y_label(magnetic_column, is_susceptibility)
    unit_label = _temp_unit_label(temp_unit)

    for branch in branches:
        data = branch_data.get(branch)
        if data is None:
            continue
        style = branch_styles[branch]
        T, y = data["T"], data["y"]

        ax_main.scatter(data["raw_T"], data["raw_y"], s=8,
                        color=style["data_color"], zorder=1)
        ax_main.plot(T, y, color=style["line_color"],
                     linestyle=style["linestyle"], linewidth=1.5,
                     label=style["label"], zorder=2)

        # per-method annotations
        branch_estimates = estimates[estimates["branch"] == branch]
        for _, row in branch_estimates.iterrows():
            if not np.isfinite(row["curie_temp"]):
                continue
            ax_main.axvline(
                row["curie_temp"],
                color=_CURIE_METHOD_COLORS[row["method"]],
                linestyle=style["linestyle"], linewidth=1.2, alpha=0.9,
                label=f"{CURIE_METHOD_LABELS.get(row['method'], row['method'])} ({branch}): "
                      f"{row['curie_temp']:.0f} {unit_label}",
                zorder=3,
            )

        accepted = set(branch_estimates.loc[np.isfinite(branch_estimates["curie_temp"]), "method"])
        two_tangent_result = method_results.get((branch, "two_tangent"))
        if two_tangent_result is not None and "two_tangent" in accepted:
            p = two_tangent_result["params"]
            curie_temp = two_tangent_result["curie_temp"]
            T_lower = np.array([p["lower_range"][0], curie_temp])
            T_upper = np.array([curie_temp, T.max()])
            ax_main.plot(
                T_lower, p["lower_slope"] * T_lower + p["lower_intercept"],
                color=_CURIE_METHOD_COLORS["two_tangent"],
                linestyle=":", linewidth=1.2, zorder=3,
            )
            ax_main.plot(
                T_upper, p["upper_slope"] * T_upper + p["upper_intercept"],
                color=_CURIE_METHOD_COLORS["two_tangent"],
                linestyle=":", linewidth=1.2, zorder=3,
            )

        landau_result = method_results.get((branch, "landau"))
        if landau_result is not None and "landau" in accepted:
            d = landau_result["diagnostics"]
            # the model over the interval it was fitted to (and on past Tc): the mean-field form does not
            # describe M(T) far below Tc, where the default fit leaves it out
            fitted = d["model_T"] >= np.min(d["T_fit"])
            ax_main.plot(
                d["model_T"][fitted], d["model_M"][fitted] - data.get("holder", 0.0),
                color=_CURIE_METHOD_COLORS["landau"],
                linestyle="-", linewidth=1.2, alpha=0.9, zorder=3,
            )

        derivative_result = (method_results.get((branch, "inflection"))
                             or method_results.get((branch, "max_curvature")))
        if ax_deriv is not None and derivative_result is not None:
            r = derivative_result
            d = r["diagnostics"]
            if d["dy_dT"].size:
                ax_deriv.plot(d["T"], d["dy_dT"],
                              color=style["line_color"],
                              linestyle=style["linestyle"], linewidth=1.2,
                              label=f"{derivative_label} ({branch})")
                if "inflection" in accepted:
                    ax_deriv.axvline(r["inflection_temp"],
                                     color=_CURIE_METHOD_COLORS["inflection"],
                                     linestyle=style["linestyle"],
                                     linewidth=1.0, alpha=0.9)
                if "max_curvature" in accepted:
                    ax_deriv.axvline(r["max_curvature_temp"],
                                     color=_CURIE_METHOD_COLORS["max_curvature"],
                                     linestyle=style["linestyle"],
                                     linewidth=1.0, alpha=0.9)

        inverse_result = method_results.get((branch, "inverse_susceptibility"))
        if ax_inv is not None and inverse_result is not None:
            r = inverse_result
            d = r["diagnostics"]
            if d:
                ax_inv.plot(d["T"], d["inv_chi"], color=style["line_color"],
                            linestyle="none", marker="o", markersize=3,
                            label=f"1/χ ({branch})")
                if "inverse_susceptibility" in accepted:
                    fit_color = _branch_shade(
                        _CURIE_METHOD_COLORS["inverse_susceptibility"], branch)
                    ax_inv.plot(
                        d["line_T"], d["line_inv_chi"],
                        color=fit_color,
                        linestyle=style["linestyle"], linewidth=1.2,
                        label=f"Curie-Weiss fit ({branch}): θ = "
                              f"{r['curie_temp']:.0f} {unit_label}",
                    )
                    ax_inv.axvline(
                        r["curie_temp"], color=fit_color,
                        linestyle=style["linestyle"], linewidth=1.0, alpha=0.9,
                    )

    title = (experiment["specimen"].unique()[0]
             if "specimen" in experiment else "")
    ax_main.set_title(title)
    ax_main.set_ylabel(y_label)
    ax_main.legend(fontsize=8, loc=legend_loc or "best")
    if ax_deriv is not None:
        ax_deriv.set_ylabel(derivative_label)
        ax_deriv.legend(fontsize=8, loc="lower left")
    if ax_inv is not None and ax_inv.has_data():
        ax_inv.set_ylabel("1/χ")
        ax_inv.legend(fontsize=8, loc="upper left")
    axes[-1].set_xlabel(f"Temperature ({unit_label})")
    if xlim is not None:
        ax_main.set_xlim(xlim)
        # rescale each panel's y axis to the data inside the zoom window;
        # an explicit ylim takes precedence on the main panel
        for ax in axes:
            if ax is ax_main and ylim is not None:
                continue
            _autoscale_y_to_xlim(ax, xlim)
    if ylim is not None:
        ax_main.set_ylim(ylim)
    for ax in axes:
        ax.grid(True, alpha=0.4)
        # beside the panel rather than over the curves (an explicit legend_loc keeps the main one inside)
        if ax.get_legend() is not None and not (ax is ax_main and legend_loc is not None):
            ax.legend(fontsize=8, loc="upper left", bbox_to_anchor=(1.01, 1.0), borderaxespad=0.0)

    fig.tight_layout()
    if save_path is not None:
        fig.savefig(save_path, dpi=300, bbox_inches="tight")
    if return_figure:
        return fig, axes
    plt.show()
    return None


def curie_inverse_susceptibility_interactive(
    experiment,
    temperature_column="meas_temp",
    magnetic_column="susc_chi_mass",
    temp_unit="C",
    input_unit="K",
    smooth_window=0,
    remove_holder=True,
    branch="heating",
    initial_fit_range=None,
    figsize=(6, 6),
    show_plot=True,
    return_figure=False,
):
    """
    Interactive (Bokeh) Curie-Weiss fit to inverse susceptibility.

    Displays 1/chi versus temperature with a two-point fit line whose
    endpoints can be dragged (Bokeh ``PointDrawTool``); the extrapolated
    temperature where 1/chi reaches zero — the paramagnetic Curie temperature
    theta (Petrovsky & Kapicka, 2006, doi:10.1029/2006JB004507) — updates
    live below the plot.

    This tool is for exploration: it helps identify the temperature interval
    over which 1/chi is linear (fully paramagnetic). For reported values, use
    ``curie_inverse_susceptibility`` with the ``fit_range`` identified here,
    so that the fit is reproducible.

    Parameters
    ----------
    experiment : pandas.DataFrame
        MagIC-formatted experiment DataFrame.
    temperature_column, magnetic_column, temp_unit, input_unit,
    smooth_window, remove_holder :
        As in ``curie_temperature_estimates``.
    branch : {'heating', 'cooling'}, optional
        Branch to display (default 'heating').
    initial_fit_range : tuple of (float, float), optional
        Initial temperatures (in ``temp_unit``) for the two fit-line
        endpoints. Defaults to 70 percent and 100 percent of the branch's
        temperature range — a starting position only, meant to be dragged.
    figsize : tuple, optional
        (width, height) in inches; height sets the Bokeh plot height.
    show_plot : bool, optional
        If True (default), display the layout with ``bokeh.io.show``.
    return_figure : bool, optional
        If True, return the Bokeh layout (the figure above the live
        estimate) so it can be embedded elsewhere; the drag-to-fit callback
        runs in the browser, so it works there too. Default False.

    Returns
    -------
    bokeh.models.Column or None
        The layout when ``return_figure`` is True, else None. For a
        reproducible, reportable estimate use
        ``curie_inverse_susceptibility`` with the ``fit_range`` identified
        here.

    Raises
    ------
    ValueError
        If the requested ``branch`` is not present in the experiment, or if it
        has fewer than two usable (finite, positive-susceptibility) points.
    """
    _check_bokeh()

    branch_data = prepare_thermomag_branches(
        experiment,
        temperature_column=temperature_column,
        magnetic_column=magnetic_column,
        temp_unit=temp_unit,
        input_unit=input_unit,
        smooth_window=smooth_window,
        remove_holder=remove_holder,
    )
    data = branch_data.get(branch)
    if data is None:
        raise ValueError(f"no {branch} data in this experiment")

    T_all, chi = data["T"], data["y"] + data.get("holder", 0.0)
    inv_chi = _inverse_susceptibility(chi)
    mask = np.isfinite(inv_chi)
    T = T_all[mask]
    inv_chi = inv_chi[mask]
    if T.size < 2:
        raise ValueError("not enough usable points for the 1/chi plot")

    if initial_fit_range is None:
        i0 = int(T.size * 0.7)
        i1 = T.size - 1
    else:
        i0 = int(np.argmin(np.abs(T - initial_fit_range[0])))
        i1 = int(np.argmin(np.abs(T - initial_fit_range[1])))
    if i0 == i1:
        i0 = max(i1 - 1, 0)

    fit_source = ColumnDataSource(
        data=dict(x=[T[i0], T[i1]], y=[inv_chi[i0], inv_chi[i1]])
    )
    data_source = ColumnDataSource(data=dict(x=T, y=inv_chi))

    title = (experiment["specimen"].unique()[0]
             if "specimen" in experiment else "")
    bokeh_height = int(figsize[1] * 96)
    p_inv = figure(
        title=f"{title} – 1/χ ({branch})",
        height=bokeh_height,
        x_axis_label=f"Temperature ({_temp_unit_label(temp_unit)})",
        y_axis_label="1/χ",
        tools="pan,wheel_zoom,box_zoom,reset,save",
    )
    p_inv.scatter("x", "y", source=data_source, size=8, color="red",
                  legend_label=f"{branch} – 1/χ")
    renderer = p_inv.scatter("x", "y", source=fit_source, size=12,
                             color="blue", legend_label="Fit endpoints")
    p_inv.line("x", "y", source=fit_source, line_width=2, color="blue",
               legend_label="Fit line")
    draw_tool = PointDrawTool(renderers=[renderer], add=False)
    p_inv.add_tools(draw_tool)
    p_inv.toolbar.active_tap = draw_tool
    p_inv.legend.location = "top_left"

    curie_estimate = Div(
        text="Curie temperature: --",
        styles={"font-size": "16px", "color": "darkred"},
    )
    callback = CustomJS(args=dict(source=fit_source, div=curie_estimate,
                                  unit=_temp_unit_label(temp_unit)), code="""
        var x = source.data.x;
        var y = source.data.y;
        if (x.length == 2) {
            var slope = (y[1] - y[0]) / (x[1] - x[0]);
            var intercept = y[0] - slope * x[0];
            var Tc = -intercept / slope;
            div.text = "Curie temperature estimate: " + Tc.toFixed(2) +
                       " " + unit;
        }
    """)
    fit_source.js_on_change("data", callback)
    layout = column(p_inv, curie_estimate)
    if show_plot:
        show(layout)
    if return_figure:
        return layout
    return None


# MagIC statistical-method codes of the Curie-temperature estimators; the
# Landau fit has one only when it extrapolates from below Tc
#: how figures and tables name the Curie temperature methods
CURIE_METHOD_LABELS = {
    "inflection": "inflection",
    "max_curvature": "maximum curvature",
    "two_tangent": "two-tangent",
    "landau": "Landau fit",
    "inverse_susceptibility": "Curie-Weiss θ",
    "ms_squared_extrapolation": "Ms² extrapolation",
}
_CURIE_SM_CODES = {
    "inflection": "SM-1DMAX",
    "max_curvature": "SM-2DMAX",
    "two_tangent": "SM-2TAN",
    "inverse_susceptibility": "SM-EXT-LIN",
    "ms_squared_extrapolation": "SM-EXT-NL2",
    "landau": None,
}
# MagIC laboratory-protocol codes by thermomagnetic data type
_THERMOMAG_LP_CODES = {"susceptibility": "LP-X-T", "magnetization": "LP-MST"}
# MagIC codes of the branch an estimate was made on
_THERMOMAG_BRANCH_CODES = {"heating": "LP-MW", "cooling": "LP-MC"}


def _curie_method_codes(row, protocol_code=None):
    """Colon-delimited method codes for one row of curie_temperature_estimates."""
    if protocol_code is None:
        data_type = row.get("data_type") if hasattr(row, "get") else None
        if data_type not in _THERMOMAG_LP_CODES:
            # estimates tables from before the data_type column: only the
            # methods that apply to one data type tell it
            data_type = {"inverse_susceptibility": "susceptibility",
                         "ms_squared_extrapolation": "magnetization"}.get(row["method"])
        protocol_code = _THERMOMAG_LP_CODES.get(data_type)
    sm_code = _CURIE_SM_CODES.get(row["method"])
    params = row["params"] if isinstance(row["params"], dict) else {}
    if row["method"] == "landau" and params.get("extrapolation"):
        sm_code = "SM-EXT-NL2"
    branch_code = _THERMOMAG_BRANCH_CODES.get(row.get("branch") if hasattr(row, "get") else None)
    return ":".join(code for code in (protocol_code, branch_code, sm_code) if code)


def _curie_estimate_window(row):
    """The temperature interval (in the estimate's unit) an estimate of curie_temperature_estimates was made in:
    its derivative range or fit range, the span of its two tangents, else its branch's span."""
    params = row["params"] if isinstance(row["params"], dict) else {}
    method = row["method"]
    if method in ("inflection", "max_curvature") and params.get("t_range") is not None:
        return tuple(params["t_range"])
    if method == "two_tangent" and params.get("lower_range") is not None and params.get("upper_range") is not None:
        return (min(params["lower_range"][0], params["upper_range"][0]),
                max(params["lower_range"][1], params["upper_range"][1]))
    if params.get("fit_range") is not None and method in ("inverse_susceptibility", "landau",
                                                          "ms_squared_extrapolation"):
        return tuple(params["fit_range"])
    if params.get("branch_range") is not None:
        return tuple(params["branch_range"])
    return (-np.inf, np.inf)


#: the multiple of an estimate's standard error that gives the bounds of its 95% interval (normal approximation)
CRITICAL_TEMP_Z95 = 1.96


def add_curie_estimates_to_specimens_table(
    specimens_df,
    experiment_name,
    estimates,
    method="inflection",
    branch="heating",
    critical_temp_type=None,
    protocol_code=None,
):
    """
    Return a copy of the specimens table with a Curie temperature estimate added.

    The estimate is written to a row keyed to the experiment: the row of
    the experiment that holds an earlier save of the same transition (same
    method and branch, and each estimate inside the other's temperature
    window), which is replaced, type included; else a row of the experiment that holds no
    critical temperature or estimation method yet, else a new row carrying
    the specimen's identity columns (specimen, sample, citations, ...) but
    none of the method codes, description or results of its other rows.
    Estimates by different methods or of different branches therefore go to
    separate rows and never replace one another, and so do two transitions
    of one run (magnetite and hematite, say) whose windows (the derivative
    range or fit range set around each drop) do not hold each other's
    estimate. The window is recorded in the description
    (``curie_window_K``): the derivative range or fit range, the span of the
    two tangents, or the branch's span.

    The row gets ``critical_temp`` (in Kelvin, per the MagIC data model),
    ``critical_temp_type`` and the method codes of the protocol (LP-X-T for
    susceptibility, LP-MST for magnetization, or ``protocol_code``), of the
    branch (LP-MW for heating, LP-MC for cooling) and of the estimator:
    SM-1DMAX (inflection, the maximum of the first
    derivative), SM-2DMAX (maximum curvature), SM-2TAN (two tangents),
    SM-EXT-NL2 (Ms^2 extrapolation, and the Landau fit when it extrapolates
    from below Tc) and SM-EXT-LIN (Curie-Weiss). The method, branch,
    uncertainty and the temperature interval(s) the estimate was computed
    over go to the JSON part of ``description`` ('text | JSON'), in Kelvin
    like ``critical_temp``: ``curie_fit_range_K`` for the fitted methods,
    ``curie_lower_tangent_range_K`` and ``curie_upper_tangent_range_K`` for
    the two-tangent method, and ``curie_t_range_K`` for the derivative
    methods when a ``t_range`` was given.

    Where the method gives a standard error sigma of a critical_temp (the
    Landau fit and the Ms^2 extrapolation, from their fit covariance; not
    the inflection, maximum-curvature or two-tangent estimates, and not the
    Curie-Weiss theta, which is not written to critical_temp), the row's
    ``critical_temp_low`` and ``critical_temp_high`` are critical_temp -/+
    1.96 sigma (K), a 95% interval of the estimate that leaves out the
    choice of window and model; the description says so
    (``curie_temp_interval``). Without a standard error they are left empty;
    no bounds are made from the window. They do not identify the transition,
    which the window does.

    The Curie-Weiss intercept is the paramagnetic Curie temperature theta,
    not a transition temperature, so it is written to the description
    (``curie_weiss_theta_K``) with SM-EXT-LIN and ``critical_temp`` is left
    empty, unless ``critical_temp_type`` is given.

    Estimates the estimator itself flags as unreliable (the
    ``reliable`` column of ``curie_temperature_estimates``) are refused.

    Parameters
    ----------
    specimens_df : pandas.DataFrame
        MagIC specimens table.
    experiment_name : str
        Experiment the estimate belongs to.
    estimates : pandas.DataFrame
        Tidy table from ``curie_temperature_estimates``.
    method : str, optional
        Which method's estimate to write (default 'inflection').
    branch : str, optional
        Which branch's estimate to write (default 'heating').
    critical_temp_type : str, optional
        MagIC controlled-vocabulary temperature type. Default None: 'Curie',
        or no critical temperature for the Curie-Weiss theta.
    protocol_code : str, optional
        Laboratory-protocol method code of the experiment (e.g. 'LP-IMT'
        for an induced-magnetization run). Default None: LP-X-T for
        susceptibility and LP-MST for magnetization data.

    Returns
    -------
    pandas.DataFrame
        A new specimens table with the estimate recorded; the input is not
        modified.

    Raises
    ------
    ValueError
        If the estimates table has no such estimate, the estimate is NaN or
        flagged unreliable, or the row holding an earlier save of it has a
        different critical_temp_type.
    """
    selection = estimates[(estimates["method"] == method)
                          & (estimates["branch"] == branch)]
    if selection.empty:
        raise ValueError(
            f"no estimate with method='{method}' and branch='{branch}' "
            f"in the estimates table"
        )
    row = selection.iloc[0]
    if not np.isfinite(row["curie_temp"]):
        reason = row.get("warning") if "warning" in row.index else None
        raise ValueError(
            f"the {method}/{branch} estimate is NaN; nothing to write"
            + (f" ({reason})" if isinstance(reason, str) and reason else "")
        )
    if "reliable" in row.index and not bool(row["reliable"]):
        raise ValueError(
            f"the {method}/{branch} estimate is flagged unreliable "
            f"({row.get('warning', '')}); it was not written"
        )

    curie_temp_K = float(
        convert_temperature(np.array([row["curie_temp"]]),
                            row["temp_unit"], "K")[0]
    )
    if critical_temp_type is None and method != "inverse_susceptibility":
        critical_temp_type = "Curie"
    method_codes = _curie_method_codes(row, protocol_code)

    window_K = [float(v) for v in convert_temperature(
        np.asarray(_curie_estimate_window(row), dtype=float), row["temp_unit"], "K")]

    def same_estimate(data):
        return (data.get("curie_method") == method and data.get("curie_branch") == branch
                and _same_transition(data.get("curie_temp_K", data.get("curie_weiss_theta_K")),
                                     data.get("curie_window_K"), curie_temp_K, window_K))

    specimens_df = specimens_df.copy()
    specimens_df, position = _critical_temp_row(
        specimens_df, experiment_name, row.get("specimen"), method_codes,
        critical_temp_type, same_estimate)

    if "critical_temp" in specimens_df.columns:
        specimens_df["critical_temp"] = pd.to_numeric(specimens_df["critical_temp"], errors="coerce")
    else:
        specimens_df["critical_temp"] = np.nan
    if "critical_temp_type" not in specimens_df.columns:
        specimens_df["critical_temp_type"] = pd.Series([None] * len(specimens_df), dtype=object)
    specimens_df["critical_temp_type"] = specimens_df["critical_temp_type"].astype(object)
    if critical_temp_type is not None:
        specimens_df.iloc[position, specimens_df.columns.get_loc("critical_temp")] = curie_temp_K
        specimens_df.iloc[position, specimens_df.columns.get_loc("critical_temp_type")] = critical_temp_type
    _set_row_method_codes(specimens_df, position, method_codes)
    # the 95% interval of the estimate from its standard error, where the method gives one; otherwise none
    stderr = float(row["curie_temp_stderr"])
    bounds = ((curie_temp_K - CRITICAL_TEMP_Z95 * stderr, curie_temp_K + CRITICAL_TEMP_Z95 * stderr)
              if critical_temp_type is not None and np.isfinite(stderr) else (np.nan, np.nan))
    for column, bound in zip(("critical_temp_low", "critical_temp_high"), bounds):
        if column not in specimens_df.columns:
            specimens_df[column] = np.nan
        specimens_df[column] = pd.to_numeric(specimens_df[column], errors="coerce")
        specimens_df.iloc[position, specimens_df.columns.get_loc(column)] = bound

    curie_description = {
        "curie_method": method,
        "curie_branch": branch,
    }
    if np.all(np.isfinite(window_K)):
        curie_description["curie_window_K"] = [round(value, 2) for value in window_K]
    if critical_temp_type is None:
        curie_description["curie_weiss_theta_K"] = round(curie_temp_K, 2)
    else:
        curie_description["curie_temp_K"] = round(curie_temp_K, 2)
    if np.isfinite(row["curie_temp_stderr"]):
        curie_description["curie_temp_stderr"] = round(
            float(row["curie_temp_stderr"]), 2
        )
    if np.isfinite(bounds[0]):
        curie_description["curie_temp_interval"] = (
            f"critical_temp_low/high: 95% interval, critical_temp -/+ {CRITICAL_TEMP_Z95} x the standard error of "
            f"the {method} estimate")

    # archive the temperature interval(s) the estimate was computed over,
    # converted to Kelvin to match critical_temp, since the choice of window
    # can shift an estimate by far more than its formal uncertainty
    params = row["params"] if isinstance(row["params"], dict) else {}
    interval_keys = {
        "fit_range": "curie_fit_range_K",
        "lower_range": "curie_lower_tangent_range_K",
        "upper_range": "curie_upper_tangent_range_K",
        "t_range": "curie_t_range_K",
    }
    for param_key, description_key in interval_keys.items():
        interval = params.get(param_key)
        if interval is None:
            continue
        interval_K = convert_temperature(
            np.asarray(interval, dtype=float), row["temp_unit"], "K"
        )
        curie_description[description_key] = [
            round(float(value), 2) for value in interval_K
        ]
    if params.get("smooth_window"):
        curie_description["curie_smooth_window_K"] = round(float(params["smooth_window"]), 2)
    _write_description_record(specimens_df, position, curie_description, replaces=('curie_',))
    return specimens_df


def add_verwey_to_specimens_table(specimens_df, experiment_name, specimen_name,
                                  verwey_temp, remanence_loss=None, curve="LP-FC",
                                  r_squared=None, parameters=None):
    """
    Return a copy of the specimens table with a Verwey transition temperature added.

    The estimate (e.g. from ``verwey_estimate`` or ``calc_verwey_estimate``)
    is written to a row keyed to the experiment, chosen as for
    ``add_curie_estimates_to_specimens_table``: the row holding an earlier
    save of a Verwey estimate of the same transition (the same curve, and
    each temperature inside the other's window, the excluded range of the
    fit's ``parameters``, recorded as ``verwey_window_K``; a curve with two
    transitions gives two rows), replaced, else a row of
    the experiment with no critical temperature or estimation method yet,
    else a new row carrying the specimen's identity columns. The row gets
    ``critical_temp`` (K), ``critical_temp_type`` 'Verwey' and the method
    codes of the curve (LP-FC or LP-ZFC) and SM-1DMAX: the transition
    temperature is the extremum of the background-subtracted first
    derivative dM/dT. The remanence loss, the fit r^2 and the fit
    parameters go to the JSON part of ``description``, since the MagIC
    specimens table has no column for them. ``critical_temp_low`` and
    ``critical_temp_high`` are left empty: the estimate has no standard error.

    A list of temperatures, as ``verwey_estimate`` returns with
    ``multiple_transitions=True``, gives one row per transition. The search
    interval is divided halfway between neighboring transitions, and each row
    records its part as ``verwey_window_K`` and all of the temperatures as
    ``verwey_transitions_K``; the remanence loss on each row is that of all
    the transitions together. A list saved again for the same curve replaces
    the rows of the earlier list: they are rewritten in order, and those left
    over are removed. A single temperature replaces the rows of a list that
    lie inside its excluded range.

    Parameters
    ----------
    specimens_df : pandas.DataFrame
        MagIC specimens table.
    experiment_name : str
        Experiment (the FC or ZFC warming curve) the estimate belongs to.
    specimen_name : str
        Specimen of the experiment.
    verwey_temp : float or list of float
        Verwey transition temperature, or temperatures, in kelvin.
    remanence_loss : float, optional
        Remanence lost across the transition (all of them together, for a
        list), in the unit of the curve.
    curve : {'LP-FC', 'LP-ZFC'}, optional
        Method code of the curve (default 'LP-FC').
    r_squared : float, optional
        r^2 of the background fit.
    parameters : dict, optional
        The fit's parameters (background and excluded temperature ranges,
        polynomial degree), recorded as given.

    Returns
    -------
    pandas.DataFrame
        A new specimens table with the estimate recorded; the input is not
        modified.

    Raises
    ------
    ValueError
        If verwey_temp is not a positive finite temperature (or is an empty
        list), or curve is not LP-FC or LP-ZFC.
    """
    if curve not in ("LP-FC", "LP-ZFC"):
        raise ValueError("curve must be 'LP-FC' or 'LP-ZFC'")
    several = np.ndim(verwey_temp) > 0
    temps = sorted(float(temp) for temp in np.atleast_1d(verwey_temp))
    if not temps:
        raise ValueError("no Verwey temperature to save")
    if not (np.all(np.isfinite(temps)) and temps[0] > 0):
        raise ValueError(f"the Verwey temperature must be a positive finite value in K, not {verwey_temp}")
    method_codes = f"{curve}:SM-1DMAX"
    parameters = dict(parameters or {})
    window = ([float(parameters["excluded_t_min"]), float(parameters["excluded_t_max"])]
              if "excluded_t_min" in parameters and "excluded_t_max" in parameters else None)
    if several:
        low, high = window or (0.0, max(300.0, temps[-1]))
        edges = [low, *(float(np.mean(pair)) for pair in zip(temps, temps[1:])), high]
        windows = [list(pair) for pair in zip(edges, edges[1:])]
    else:
        windows = [window]

    shared = {}
    if several:
        shared["verwey_transitions_K"] = [round(temp, 2) for temp in temps]
    if remanence_loss is not None and np.isfinite(remanence_loss):
        shared["verwey_remanence_loss"] = float(remanence_loss)
    if r_squared is not None and np.isfinite(r_squared):
        shared["verwey_background_r_squared"] = round(float(r_squared), 4)
    if parameters:
        shared["verwey_parameters"] = parameters

    specimens_df = specimens_df.copy()
    earlier = _verwey_list_rows(specimens_df, experiment_name, curve, None if several else window or (temps[0], temps[0]))
    for n, (temp, temp_window) in enumerate(zip(temps, windows)):
        if n < len(earlier):
            position = earlier[n]
        else:
            def same_estimate(data):
                return (data.get("verwey_curve") == curve
                        and _same_transition(data.get("verwey_temp_K"), data.get("verwey_window_K"), temp,
                                             temp_window if temp_window is not None else (-np.inf, np.inf)))
            specimens_df, position = _critical_temp_row(
                specimens_df, experiment_name, specimen_name, method_codes, "Verwey", same_estimate)
        if "critical_temp" in specimens_df.columns:
            specimens_df["critical_temp"] = pd.to_numeric(specimens_df["critical_temp"], errors="coerce")
        else:
            specimens_df["critical_temp"] = np.nan
        if "critical_temp_type" not in specimens_df.columns:
            specimens_df["critical_temp_type"] = pd.Series([None] * len(specimens_df), dtype=object)
        specimens_df["critical_temp_type"] = specimens_df["critical_temp_type"].astype(object)
        specimens_df.iloc[position, specimens_df.columns.get_loc("critical_temp")] = temp
        specimens_df.iloc[position, specimens_df.columns.get_loc("critical_temp_type")] = "Verwey"
        _set_row_method_codes(specimens_df, position, method_codes)
        record = {"verwey_curve": curve, "verwey_temp_K": round(temp, 2)}
        if temp_window is not None:
            record["verwey_window_K"] = temp_window
        _write_description_record(specimens_df, position, {**record, **shared}, replaces=('verwey_',))
    left_over = earlier[len(temps):]
    if left_over:
        specimens_df = specimens_df.drop(index=specimens_df.index[left_over]).reset_index(drop=True)
    return specimens_df


def _verwey_list_rows(specimens_df, experiment_name, curve, window=None):
    """Positions of the rows an earlier list of Verwey transitions of this experiment's curve was saved to
    (those with a temperature inside ``window``, when one is given)."""
    if not {"experiments", "description"} <= set(specimens_df.columns):
        return []
    rows = []
    for position, (experiments, description) in enumerate(
            zip(specimens_df["experiments"], specimens_df["description"])):
        if pd.isna(experiments) or str(experiment_name) not in str(experiments).split(":"):
            continue
        _, data = parse_specimen_description(description)
        if (data.get("verwey_curve") == curve and "verwey_transitions_K" in data
                and (window is None or window[0] <= data["verwey_temp_K"] <= window[1])):
            rows.append(position)
    return rows


#: where add_delta_fc_zfc_to_specimens_table writes each quantity: a MagIC specimens column, or None for the
#: description only. MagIC's rem_dfc_* / rem_dzfc_* columns carry magnetization units although they are described
#: as fractions; earthref/MagIC#652 proposes dimensionless rem_dfc and rem_dzfc, and once they exist the two
#: entries below name them.
DELTA_FC_ZFC_COLUMNS = {
    "delta_fc": None,
    "delta_zfc": None,
    "ratio": "rem_delta_ratio",
    "t_low": "rem_delta_temp_low",
    "t_high": "rem_delta_temp_high",
}


def moskowitz_delta(temps, mags, t_low=80.0, t_high=150.0, order=None):
    """
    The fraction of remanence lost on warming through the Verwey transition,
    the delta parameter of Moskowitz et al. (1993, eq. 1).

    delta = [J(T_low) - J(T_high)] / J(T_low), with J the remanence of a
    field-cooled (FC) or zero-field-cooled (ZFC) low-temperature SIRM measured
    on warming (Moskowitz, Frankel and Bazylinski, 1993, Earth and Planetary
    Science Letters 120, 283-300, doi:10.1016/0012-821X(93)90245-5). J is
    interpolated linearly between the measured temperatures on either side of
    T_low and T_high, not taken from the nearest point.

    The rules of the Verwey estimate apply: an FC or ZFC remanence curve (not
    a room-temperature SIRM cycling curve, which this function cannot tell
    from the arrays; choosing the curve is the caller's part) measured on
    warming, judged from the order of measurement (see measured_on_warming).
    Magnetizations logged at one temperature are averaged.

    Parameters
    ----------
    temps : array-like
        Temperatures of the curve, in kelvin.
    mags : array-like
        Remanence, in any unit (delta is a ratio).
    t_low, t_high : float, optional
        Temperatures (K) below and above the Verwey transition (default 80
        and 150 K, as Moskowitz et al., 1993).
    order : array-like, optional
        A number per point that increases in the order of measurement
        (mpms_measurement_order); default None: the points are in that order.

    Returns
    -------
    dict
        ``delta``, ``J_low``, ``J_high``, ``t_low``, ``t_high``.

    Raises
    ------
    ValueError
        If the curve was not measured on warming, t_low is not below
        t_high, or the curve does not span both temperatures.
    """
    t_low, t_high = float(t_low), float(t_high)
    if not t_low < t_high:
        raise ValueError(f"T_low ({t_low} K) must be below T_high ({t_high} K)")
    warming, reason = measured_on_warming(temps, order)
    if not warming:
        raise ValueError(f"no delta: {reason}; delta uses FC and ZFC curves measured on warming")
    temps = np.asarray(temps, dtype=float)
    mags = np.asarray(mags, dtype=float)
    finite = np.isfinite(temps) & np.isfinite(mags)
    T, J = _dedupe_temperatures(temps[finite], mags[finite])
    if T.size < 2 or T.min() > t_low or T.max() < t_high:
        raise ValueError(f"the curve ({T.min() if T.size else np.nan:.1f}-{T.max() if T.size else np.nan:.1f} K) "
                         f"does not span {t_low:g} and {t_high:g} K")
    J_low, J_high = (float(v) for v in np.interp([t_low, t_high], T, J))
    if J_low == 0:
        raise ValueError(f"the remanence at {t_low:g} K is zero; delta is not defined")
    return {"delta": (J_low - J_high) / J_low, "J_low": J_low, "J_high": J_high, "t_low": t_low, "t_high": t_high}


def delta_fc_zfc(measurements, specimen_name, t_low=80.0, t_high=150.0, fc_experiment=None, zfc_experiment=None):
    """
    delta_FC, delta_ZFC and their ratio for a specimen with field-cooled and
    zero-field-cooled remanence curves (Moskowitz et al., 1993).

    Moskowitz et al. (1993, doi:10.1016/0012-821X(93)90245-5) found
    delta_FC/delta_ZFC greater than 2 for intact chains of magnetosomes and
    values near 1 for the inorganic magnetites, maghemite and greigite they
    measured; mixtures and partial oxidation lower the ratio.

    Parameters
    ----------
    measurements : pandas.DataFrame
        MagIC measurements.
    specimen_name : str
        The specimen.
    t_low, t_high : float, optional
        Temperatures (K) of moskowitz_delta (default 80 and 150 K).
    fc_experiment, zfc_experiment : str, optional
        The FC (LP-FC) and ZFC (LP-ZFC) experiments, needed when the specimen
        has more than one of either. RTSIRM cycling curves are never used.

    Returns
    -------
    dict
        ``delta_fc``, ``delta_zfc``, ``ratio``, ``t_low``, ``t_high``,
        ``fc_experiment``, ``zfc_experiment``.

    Raises
    ------
    ValueError
        If a curve is missing, ambiguous, not measured on warming, or does
        not span the two temperatures.
    """
    fc, zfc, _, _ = extract_mpms_data_dc(measurements, specimen_name)
    result = {}
    for key, curve, chosen in (("fc", fc, fc_experiment), ("zfc", zfc, zfc_experiment)):
        if curve is None or curve.empty:
            raise ValueError(f"specimen {specimen_name} has no {key.upper()} remanence curve")
        if "experiment" in curve.columns:
            names = list(dict.fromkeys(curve["experiment"].dropna()))
            if chosen is None:
                if len(names) != 1:
                    raise ValueError(f"specimen {specimen_name} has {len(names)} {key.upper()} experiments; "
                                     f"name the one to use ({key}_experiment)")
                chosen = names[0]
            curve = curve[curve["experiment"] == chosen]
        column = mpms_magnetization_column(curve)
        delta = moskowitz_delta(pd.to_numeric(curve["meas_temp"], errors="coerce"),
                                pd.to_numeric(curve[column], errors="coerce"), t_low, t_high,
                                order=mpms_measurement_order(curve))
        result[f"delta_{key}"] = delta["delta"]
        result[f"{key}_experiment"] = chosen
    result["ratio"] = result["delta_fc"] / result["delta_zfc"] if result["delta_zfc"] != 0 else np.nan
    result.update(t_low=float(t_low), t_high=float(t_high))
    return result


def add_delta_fc_zfc_to_specimens_table(specimens_df, specimen_name, result):
    """
    Return a copy of the specimens table with delta_FC/delta_ZFC (Moskowitz
    et al., 1993) recorded.

    The result of delta_fc_zfc goes to a row keyed to its two experiments
    ('experiments' = 'FC:ZFC'): the row holding an earlier save for the same
    pair (replaced), else a new row with the specimen's identity columns and
    the method codes LP-FC:LP-ZFC (MagIC has no code for the delta
    calculation). The columns are those of DELTA_FC_ZFC_COLUMNS:
    rem_delta_ratio and rem_delta_temp_low/high (K) now; delta_FC and
    delta_ZFC, as fractions, go to the description ('moskowitz_delta').

    Parameters
    ----------
    specimens_df : pandas.DataFrame
        MagIC specimens table.
    specimen_name : str
        The specimen.
    result : dict
        Output of delta_fc_zfc.

    Returns
    -------
    pandas.DataFrame
        A new specimens table; the input is not modified.
    """
    experiments = f"{result['fc_experiment']}:{result['zfc_experiment']}"
    specimens_df = specimens_df.copy()
    position = None
    if "experiments" in specimens_df.columns:
        for i, cell in enumerate(specimens_df["experiments"]):
            if pd.notna(cell) and set(str(cell).split(":")) == set(experiments.split(":")):
                _, data = parse_specimen_description(specimens_df["description"].iloc[i]
                                                     if "description" in specimens_df.columns else None)
                if "moskowitz_delta" in data:
                    position = i
                    break
    if position is None:
        specimens_df = _append_specimen_row(
            specimens_df, _specimen_identity_row(specimens_df, specimen_name, experiments, "LP-FC:LP-ZFC"))
        position = len(specimens_df) - 1
    else:
        _set_row_method_codes(specimens_df, position, "LP-FC:LP-ZFC")
    for key, column in DELTA_FC_ZFC_COLUMNS.items():
        if column is None:
            continue
        if column not in specimens_df.columns:
            specimens_df[column] = np.nan
        specimens_df[column] = pd.to_numeric(specimens_df[column], errors="coerce")
        specimens_df.iloc[position, specimens_df.columns.get_loc(column)] = float(result[key])
    record = {"moskowitz_delta": {"delta_fc": round(float(result["delta_fc"]), 5),
                                  "delta_zfc": round(float(result["delta_zfc"]), 5),
                                  "t_low_K": float(result["t_low"]), "t_high_K": float(result["t_high"])}}
    _write_description_record(specimens_df, position, record, replaces=("moskowitz_delta",))
    return specimens_df


# window functions of smooth_moving_average as functions of u = distance /
# half-width, for |u| <= 1 (the continuous forms of numpy's window functions)
_SMOOTHING_WINDOWS = {
    "flat": lambda u: np.ones_like(u),
    "hanning": lambda u: 0.5 * (1.0 + np.cos(np.pi * u)),
    "hamming": lambda u: 0.54 + 0.46 * np.cos(np.pi * u),
    "bartlett": lambda u: 1.0 - np.abs(u),
    "blackman": lambda u: 0.42 + 0.5 * np.cos(np.pi * u) + 0.08 * np.cos(2.0 * np.pi * u),
}


def smooth_moving_average(
    x,
    y,
    x_window,
    window_type="hanning",
    pad_mode=None,
    return_variance=False,
):
    """
    Smooth y vs x with a moving window defined in x.

    Each point is replaced by a weighted mean of the points within half the
    window width of it, the weights being the window function evaluated at
    each point's distance in x from the centre (not at its rank in the
    window), so the smoothing scale is set by `x_window` whatever the
    spacing of the samples. With a tapered window (Hann, Hamming, Bartlett,
    Blackman) the weights fall to zero (or near zero) at the edges, so the
    effective width is about half of `x_window`; a window not much wider
    than twice the sample spacing then barely smooths, and 'flat' gives a
    plain running mean over the full width.

    Beyond either end the data are extended by odd reflection about the
    end point (the point at x_end + d takes the value 2 y_end - y(x_end - d)),
    so the window keeps its width up to the ends, a linear trend passes them
    without bias, and the end points keep their measured values (edge
    padding, which repeats the end value, flattens the curve there and
    piles the smoothed points up at the ends). The original x values are
    returned.

    Parameters:
        x (array-like):
            1-D sequence of independent variable values (in any order).
        y (array-like):
            1-D sequence of dependent variable values.
        x_window (float):
            Full width of the x-window centered on each point; must be >= 0.
            If zero, no smoothing is applied.
        window_type (str, optional):
            One of ['flat', 'hanning', 'hamming', 'bartlett', 'blackman'].
            'flat' is a simple running mean. Defaults to 'hanning'.
        pad_mode (None, optional):
            No longer used (the data are extended by odd reflection at the
            ends); passing a value issues a DeprecationWarning.
        return_variance (bool, optional):
            If True, return weighted variances of x and y as well.
            Otherwise, only return x and the smoothed y. Defaults to False.

    Returns:
        tuple: ``(x, smoothed_y)`` by default, or
        ``(x, smoothed_y, x_var, y_var)`` when return_variance is True.
        ``x`` is the input x; ``smoothed_y`` has the same length;
        ``x_var`` and ``y_var`` are the per-point weighted variances within
        each window (in the squared units of x and y), a measure of local
        spread. When x_window is 0 the inputs are returned unchanged and the
        variances are zero.
    """
    if pad_mode is not None:
        warnings.warn("smooth_moving_average extends the data by odd reflection at the ends; "
                      "pad_mode is ignored and will be removed",
                      DeprecationWarning, stacklevel=2)
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)

    if x.ndim != 1 or y.ndim != 1 or x.size != y.size:
        raise ValueError("`x` and `y` must be 1-D arrays of equal length.")
    if x_window < 0:
        raise ValueError("`x_window` must be non-negative.")
    if window_type not in _SMOOTHING_WINDOWS:
        raise ValueError(f"window_type must be one of {sorted(_SMOOTHING_WINDOWS)}")
    if x_window == 0 or x.size < 3:
        if return_variance:
            return x, y, np.zeros_like(x), np.zeros_like(y)
        return x, y
    if np.any(np.diff(x) < 0):
        order = np.argsort(x, kind="stable")
        results = smooth_moving_average(x[order], y[order], x_window, window_type=window_type,
                                        return_variance=return_variance)
        unsorted = [np.empty_like(values) for values in results]
        for out, values in zip(unsorted, results):
            out[order] = values
        return tuple(unsorted)

    window = _SMOOTHING_WINDOWS[window_type]
    half = x_window / 2.0
    left = x[0] - (x[1:] - x[0])
    keep_left = left >= x[0] - half
    right = x[-1] + (x[-1] - x[:-1])
    keep_right = right <= x[-1] + half
    x_ext = np.concatenate([left[keep_left][::-1], x, right[keep_right][::-1]])
    y_ext = np.concatenate([(2 * y[0] - y[1:])[keep_left][::-1], y,
                            (2 * y[-1] - y[:-1])[keep_right][::-1]])
    n = x.size
    sm_y = np.empty(n)
    x_var = np.zeros(n)
    y_var = np.zeros(n)
    for i, center in enumerate(x):
        lo = np.searchsorted(x_ext, center - half, side="left")
        hi = np.searchsorted(x_ext, center + half, side="right")
        xx, yy = x_ext[lo:hi], y_ext[lo:hi]
        w = window((xx - center) / half)
        wsum = w.sum()
        if wsum <= 0:
            sm_y[i] = y[i]
            continue
        sm_y[i] = (w * yy).sum() / wsum
        if return_variance:
            x_var[i] = (w * (xx - (w * xx).sum() / wsum) ** 2).sum() / wsum
            y_var[i] = (w * (yy - sm_y[i]) ** 2).sum() / wsum

    if return_variance:
        return x, sm_y, x_var, y_var
    return x, sm_y


def optimize_moving_average_window(experiment, min_temp_window=0, max_temp_window=50, steps=50, colormapwarm='tab20b', colormapcool='tab20c'):
    """
    Visualize and optimize the moving average window size for smoothing experimental temperature-dependent data.

    This function evaluates the effect of different moving average window sizes on the smoothing of both the warm and cool cycles
    of an experiment (such as low temperature remanence or thermal demagnetization data). It iterates over a range of window sizes,
    applies smoothing, and computes the average variance and root mean square (RMS) for each window. These metrics are plotted
    to help the user visually identify the optimal window size for minimizing variance and RMS, balancing noise reduction and signal fidelity.

    Parameters
    ----------
    experiment : object or structured array
        Experimental data containing temperature and measurement values. It must be compatible with the `split_heating_cooling` function.
    min_temp_window : float, optional
        Minimum window size (in degrees Celsius) for the moving average. Default is 0.
    max_temp_window : float, optional
        Maximum window size (in degrees Celsius) for the moving average. Default is 50.
    steps : int, optional
        Number of window size steps to evaluate between the minimum and maximum. Default is 50.
    colormapwarm : str, optional
        Matplotlib colormap name for the warm cycle plot. Default is 'tab20b'.
    colormapcool : str, optional
        Matplotlib colormap name for the cool cycle plot. Default is 'tab20c'.

    Returns
    -------
    fig : matplotlib.figure.Figure
        The matplotlib Figure object containing the optimization plots.
    axs : numpy.ndarray of matplotlib.axes.Axes
        Array of Axes objects (one for the warm cycle, one for the cool cycle).

    Examples
    --------
    >>> fig, axs = optimize_moving_average_window(my_experiment, min_temp_window=5, max_temp_window=30, steps=20)
    >>> fig.show()
    """
    warm_T, warm_X, cool_T, cool_X = split_heating_cooling(experiment)
    windows = np.linspace(min_temp_window, max_temp_window, steps)
    fig, axs = plt.subplots(ncols=2, nrows=1, figsize=(12, 6))

    # Normalize the colormap
    norm = colors.Normalize(vmin=min_temp_window, vmax=max_temp_window)

    for window in windows:
        _, warm_avg_chis, _, warm_chi_vars = smooth_moving_average(warm_T, warm_X, window, return_variance=True)
        warm_avg_rms, warm_avg_variance = _calc_avg_variance_and_rms(warm_X, warm_avg_chis, warm_chi_vars)
        _, cool_avg_chis, _, cool_chi_vars = smooth_moving_average(cool_T, cool_X, window, return_variance=True)  
        cool_avg_rms, cool_avg_variance = _calc_avg_variance_and_rms(cool_X, cool_avg_chis, cool_chi_vars)

        axs[0].scatter(warm_avg_variance, warm_avg_rms, c=window, cmap=colormapwarm, norm=norm)
        axs[1].scatter(cool_avg_variance, cool_avg_rms, c=window, cmap=colormapcool, norm=norm)
        # ax.text(warm_avg_variance, warm_avg_rms, f'{window:.2f}°C', fontsize=12, ha='right')
        # ax.text(cool_avg_variance, cool_avg_rms, f'{window:.2f}°C', fontsize=12, ha='right')
    for ax in axs:
        ax.set_xlabel('Average Variance', fontsize=14)
        ax.set_ylabel('Average RMS', fontsize=14)
        
        ax.invert_yaxis()
    # show the colormaps and make sure the range is correct
    warm_cbar = plt.colorbar(plt.cm.ScalarMappable(cmap=colormapwarm, norm=norm), orientation='horizontal', ax=axs[0])
    warm_cbar.set_label('Warm cycle window size (°C)')
    cool_cbar = plt.colorbar(plt.cm.ScalarMappable(cmap=colormapcool, norm=norm), orientation='horizontal', ax=axs[1])
    cool_cbar.set_label('Cool cycle window size (°C)')
    plt.suptitle('Optimization of running average window size', fontsize=16)
    return fig, axs


def _calc_avg_variance_and_rms(chi_list, avg_chis, chi_vars):
    """
    Calculate the average root mean square (RMS) deviation and average variance for a set of measurements.

    This function computes two statistical metrics for a given list of measurement values and their corresponding
    moving averages and variances:
      1. The average RMS deviation, which quantifies the typical deviation between each measurement and its local average.
      2. The average variance, representing the mean of the provided variances for the measurements.

    Parameters
    ----------
    chi_list : array-like
        List or array of measurement values (e.g., susceptibility, magnetization).
    avg_chis : array-like
        List or array of moving average values corresponding to `chi_list`.
    chi_vars : array-like
        List or array of variance values for each measurement.

    Returns
    -------
    avg_rms : float
        The average root mean square deviation between each value in `chi_list` and its corresponding `avg_chis`.
    avg_variance : float
        The average of all values in `chi_vars`.

    Examples
    --------
    >>> chi = [1.0, 2.0, 3.0]
    >>> avg_chi = [0.9, 2.1, 2.9]
    >>> vars = [0.01, 0.02, 0.03]
    >>> avg_rms, avg_var = _calc_avg_variance_and_rms(chi, avg_chi, vars)
    >>> print(f"Average RMS: {avg_rms:.3f}, Average Variance: {avg_var:.3f}")
    """
    rms_list = np.sqrt([(chi - avg_chi)**2 for chi, avg_chi in zip(chi_list, avg_chis)])
    total_rms = np.sum(rms_list)
    avg_rms = total_rms / len(rms_list)
    
    total_variance = np.sum(chi_vars)
    avg_variance = total_variance / len(chi_vars)
    
    return avg_rms, avg_variance


# backfield data processing functions
# ------------------------------------------------------------------------------------------------------------------
def process_backfield_data(experiment, field='treat_dc_field', magnetization='magn_mass', smooth_mode='lowess', smooth_frac=0.0, drop_first=False):
    '''
    Function to process the backfield data including shifting the magnetic 
    moment to be positive values taking the log base 10 of the magnetic 
    field values and writing these new fields into the experiment attribute 
    table

    Parameters
    ----------
    experiment : DataFrame
        DataFrame containing the backfield data
    field : str
        The name of the treatment field column in the DataFrame
    magnetization : str
        The name of the magnetization column in the DataFrame
    smooth_mode : str
        The smoothing mode to be used, either 'lowess' or 'spline'
    smooth_frac : float
        Strength of the smoothing, between 0 (none) and 1. For 'lowess' it
        is the fraction of the data in each local fit. For 'spline' it is the
        rms departure of the smoothed curve from the data, as a fraction of
        the standard deviation of the curve, whatever the unit of the
        magnetization: 0.005 is a departure of 0.5%. A spline value near the
        noise level of the data is a good start; above about 0.05 the
        smoothed curve loses the shape of the coercivity spectrum. The
        departure stops growing once the spline is reduced to a single cubic,
        and larger values then change nothing. LOWESS needs statsmodels
        except at 0, where the curve is returned unsmoothed
    drop_first : bool
        Whether to drop the first data point or not
        in some cases you may want to drop the first data point to avoid negative log values.
        The first point is always dropped when its field is zero or positive.
    
    Returns
    -------
    DataFrame
        The processed experiment DataFrame with new attributes.
    '''
    assert smooth_mode in ['lowess', 'spline'], 'smooth_mode must be either lowess or spline'
    assert smooth_frac >= 0 and smooth_frac <= 1, 'smooth_frac must be between 0 and 1'
    assert isinstance(drop_first, bool), 'drop_first must be a boolean'
    
    experiment = experiment.reset_index(drop=True)
    # drop the first row if its field is in the wrong direction, or zero: a curve that starts with
    # the saturation remanence at zero field (as from a VFTB) has no logarithm of the field there
    if experiment[field].iloc[0] >= 0:
        drop_first = True
    if drop_first:
        experiment = experiment.iloc[1:].reset_index(drop=1)
    
    if _find_y_crossing(experiment[field], experiment[magnetization]) is not None:
        Bcr = np.abs(_find_y_crossing(experiment[field], experiment[magnetization]))
    else:
        Bcr = np.nan
    # to plot the backfield data in the conventional way, we need to shift the magnetization to be positive
    experiment['magn_mass_shift'] = [i - experiment[magnetization].min() for i in experiment[magnetization]]
    # we then calculate the log10 of the treatment fields
    experiment['log_dc_field'] = np.log10(-experiment[field]*1e3)
    if smooth_mode == 'spline':
        # spline smoothing
        x = experiment['log_dc_field']
        y = experiment['magn_mass_shift']
        y_mean = np.mean(y)
        y_std = np.std(y)
        y_scaled = (y - y_mean) / y_std

        # UnivariateSpline's s bounds the sum of the squared residuals of the
        # standardized data, so it must not carry the unit of the magnetization
        s = smooth_frac**2 * len(x)

        spl = UnivariateSpline(x, y_scaled, s=s)
        experiment['smoothed_magn_mass_shift'] = spl(x) * y_std + y_mean
        experiment['smoothed_log_dc_field'] = x
    elif smooth_frac == 0:
        # no smoothing: what LOWESS returns at frac=0, the curve sorted by
        # field, without needing statsmodels
        order = np.argsort(experiment['log_dc_field'].to_numpy())
        experiment['smoothed_magn_mass_shift'] = experiment['magn_mass_shift'].to_numpy()[order]
        experiment['smoothed_log_dc_field'] = experiment['log_dc_field'].to_numpy()[order]
    else:
        _check_statsmodels()
        spl = lowess(experiment['magn_mass_shift'], experiment['log_dc_field'], frac=smooth_frac)
        experiment['smoothed_magn_mass_shift'] = spl[:, 1]
        experiment['smoothed_log_dc_field'] = spl[:, 0]
    return experiment, Bcr
    
    
def plot_backfield_data(
    experiment,
    field="treat_dc_field",
    magnetization="magn_mass",
    Bcr=None,
    figsize=(5, 10),
    plot_raw=True,
    plot_processed=True,
    plot_spectrum=True,
    interactive=False,
    return_figure=False,
    show_plot=True,
    y_axis_units="Am²/kg",
    legend_location="upper left"
):
    """
    Plot backfield data: raw, processed, and coercivity spectrum.

    The processed panel shows the remanence remagnetized by each backfield
    step, max(M) - M of the shifted curve ('magn_mass_shift'), on a log field
    axis, so that it rises with field as an IRM acquisition curve does. The
    'magn_mass_shift' column itself (a decaying curve, which the unmixing
    functions use with curve_type='backfield') is not changed.

    Parameters
    ----------
    experiment : DataFrame
        Must contain raw and, if requested, processed columns.
    field : str
        Name of the magnetic field column.
    magnetization : str
        Name of the magnetization column.
    Bcr : float, optional
        Calculated Bcr (T). If provided, will be plotted as a pink star and
        labelled in mT, the unit of every panel's field axis.
    figsize : tuple(float, float)
        Figure size (in inches).
    plot_raw : bool
    plot_processed : bool
    plot_spectrum : bool
    interactive : bool
    return_figure : bool
    show_plot : bool
    y_axis_units : str, optional
        Units to display on the y-axis labels of raw and processed panels.
    legend_location : str, optional
        Location of the legend in Matplotlib terms.

    Returns
    -------
    Matplotlib (fig, axes) or Bokeh grid or None
    """
    # Check columns
    req = []
    if plot_raw:
        req += [field, magnetization]
    if plot_processed or plot_spectrum:
        req += [
            "log_dc_field",
            "magn_mass_shift",
            "smoothed_log_dc_field",
            "smoothed_magn_mass_shift",
        ]
    missing = [c for c in req if c not in experiment.columns]
    if missing:
        raise KeyError(f"Missing columns: {missing}")

    # the raw panel in mT, as the processed and spectrum panels and Bcr are given in rock magnetism
    field_mT = 1e3 * pd.to_numeric(experiment[field], errors="coerce")

    # The processed panel: the remanence remagnetized by each step, rising with field like an
    # IRM acquisition curve. Raw and smoothed are flipped about the same value so they stay together
    if plot_processed:
        top = experiment["magn_mass_shift"].max()
        acquired = top - experiment["magn_mass_shift"]
        acquired_smooth = top - experiment["smoothed_magn_mass_shift"]

    # Prepare spectrum
    if plot_spectrum:
        log_b = experiment["log_dc_field"]
        shift_m = experiment["magn_mass_shift"]
        raw_dy = -np.diff(shift_m) / np.diff(log_b)
        raw_dx_log = log_b.rolling(2).mean().dropna()
        smooth_dy = -np.diff(experiment["smoothed_magn_mass_shift"]) / np.diff(
            experiment["smoothed_log_dc_field"]
        )
        smooth_dx_log = experiment["smoothed_log_dc_field"].rolling(2).mean().dropna()
        raw_dx = 10 ** raw_dx_log
        smooth_dx = 10 ** smooth_dx_log

    # Interactive: Bokeh
    if interactive:
        _check_bokeh()
        tools = [
            HoverTool(tooltips=[("Field (T)", "@x"), ("Mag", "@y")]),
            "pan,box_zoom,wheel_zoom,reset,save"
        ]
        figs = []
        palette = Category10[4]
        bokeh_height = int(figsize[1] / 3 * 96)

        if plot_raw:
            p0 = figure(
                title="Raw backfield",
                x_axis_label="Field (mT)",
                y_axis_label=f"Magnetization ({y_axis_units})",
                tools=tools,
                sizing_mode="stretch_width",
                height=bokeh_height,
            )
            p0.scatter(
                field_mT,
                experiment[magnetization],
                legend_label="raw",
                color=palette[0],
                size=6,
            )
            p0.line(field_mT, experiment[magnetization], color=palette[0])
            if Bcr is not None and not np.isnan(Bcr):
                p0.scatter(
                    [-1e3 * Bcr],
                    0,
                    size=15,
                    color="pink",
                    marker="star",
                    line_color="black",
                    legend_label=f"Bcr = {1e3 * Bcr:.1f} mT",
                )
            p0.xaxis.axis_label_text_font_style = "normal"
            p0.yaxis.axis_label_text_font_style = "normal"
            p0.legend.location = _map_legend_location(legend_location)
            p0.legend.click_policy = "hide"
            figs.append(p0)

        if plot_processed:
            x_shifted = 10 ** experiment["log_dc_field"]
            x_smooth = 10 ** experiment["smoothed_log_dc_field"]
            p1 = figure(
                title="Processed backfield",
                x_axis_label="Field (mT)",
                y_axis_label=f"Magnetization ({y_axis_units})",
                x_axis_type="log",
                tools=tools,
                sizing_mode="stretch_width",
                height=bokeh_height,
            )
            p1.scatter(
                x_shifted,
                acquired,
                legend_label="shifted",
                color=palette[1],
                size=6,
            )
            p1.line(
                x_smooth,
                acquired_smooth,
                color=palette[1],
                legend_label="smoothed",
            )
            p1.xaxis.axis_label_text_font_style = "normal"
            p1.yaxis.axis_label_text_font_style = "normal"
            p1.legend.location = _map_legend_location(legend_location)
            p1.legend.click_policy = "hide"
            figs.append(p1)

        if plot_spectrum:
            p2 = figure(
                title="Coercivity spectrum",
                x_axis_label="Field (mT)",
                y_axis_label="dM/dlog(B)",
                x_axis_type="log",
                tools=tools,
                sizing_mode="stretch_width",
                height=bokeh_height,
            )
            p2.scatter(raw_dx, raw_dy, legend_label="raw spectrum",
                       color=palette[2], size=6)
            p2.line(smooth_dx, smooth_dy, color=palette[2],
                    legend_label="smoothed spectrum")
            p2.xaxis.axis_label_text_font_style = "normal"
            p2.yaxis.axis_label_text_font_style = "normal"
            p2.legend.location = _map_legend_location(legend_location)
            p2.legend.click_policy = "hide"
            figs.append(p2)

        grid = gridplot(figs, ncols=1, sizing_mode="stretch_width")
        if show_plot:
            show(grid)
        if return_figure:
            return grid
        return None

    # Static: Matplotlib
    panels = []
    if plot_raw:
        panels.append("raw")
    if plot_processed:
        panels.append("processed")
    if plot_spectrum:
        panels.append("spectrum")

    n = len(panels)
    fig, axes = plt.subplots(nrows=n, ncols=1, figsize=figsize)
    if n == 1:
        axes = [axes]

    for ax, panel in zip(axes, panels):
        if panel == "raw":
            ax.scatter(field_mT, experiment[magnetization], c="k", s=10, label="raw")
            ax.plot(field_mT, experiment[magnetization], c="k")
            if Bcr is not None and not np.isnan(Bcr):
                y_min = experiment[magnetization].min()
                y_max = experiment[magnetization].max()
                y_mid = y_min + 0.5 * (y_max - y_min)
                ax.scatter(
                    -1e3 * Bcr,
                    y_mid,
                    marker="*",
                    s=150,
                    c="pink",
                    edgecolors="black",
                    label=f"Bcr = {1e3 * Bcr:.1f} mT",
                    zorder=10,
                )
            ax.set(
                title="raw backfield",
                xlabel="field (mT)",
                ylabel=f"magnetization ({y_axis_units})",
            )
            ax.legend(loc=legend_location)
        elif panel == "processed":
            ax.scatter(
                experiment["log_dc_field"],
                acquired,
                c="gray",
                s=10,
                label="shifted",
            )
            ax.plot(
                experiment["smoothed_log_dc_field"],
                acquired_smooth,
                c="k",
                label="smoothed",
            )
            ticks = ax.get_xticks()
            ax.set_xticklabels([f"{round(10**t, 1)}" for t in ticks])
            ax.set(
                title="processed",
                xlabel="field (mT)",
                ylabel=f"magnetization ({y_axis_units})",
            )
            ax.legend(loc=legend_location)
        else:  # spectrum
            ax.scatter(raw_dx_log, raw_dy, c="gray", s=10, label="raw spectrum")
            ax.plot(smooth_dx_log, smooth_dy, c="k", label="smoothed spectrum")
            ticks = ax.get_xticks()
            ax.set_xticklabels([f"{round(10**t, 1)}" for t in ticks])
            ax.set(title="spectrum", xlabel="field (mT)", ylabel="dM/dlog(B)")
            ax.legend(loc=legend_location)

    fig.tight_layout()
    if show_plot:
        plt.show()
    if return_figure:
        return fig, axes
    return None


def add_Bcr_to_specimens_table(specimens_df, experiment_name, Bcr, specimen_name=None,
                               protocol_code=None):
    """
    Return a copy of the specimens table with a backfield Bcr added.

    The value goes to ``rem_bcr`` (tesla) of the rows whose 'experiments'
    cell names the backfield experiment, which get the method code of the
    experiment's protocol (LP-BCR-BF, or ``protocol_code``). A row that holds
    a direction, an intensity or an anisotropy tensor is never written into.
    When no other row names the experiment, a row is added for the
    experiment carrying the identity columns of its specimen
    (``specimen_name``, else the specimen of a row that names the
    experiment): specimen, sample, citations, ..., but none of the
    method codes, description or results of its other rows. A table with
    one row per specimen, as the PmagPy apps' Metadata page writes, then
    gains a row for the experiment. The input DataFrame is not modified;
    assign the return value, e.g.
    ``specimens = add_Bcr_to_specimens_table(specimens, experiment, Bcr, specimen)``.

    Parameters
    ----------
    specimens_df : pandas.DataFrame
        The specimens table from the MagIC database
    experiment_name : str
        The name of the experiment to which the Bcr value belongs
    Bcr : float
        The Bcr value, in tesla
    specimen_name : str, optional
        The specimen of the experiment, needed only when the table has no
        row for the experiment yet
    protocol_code : str, optional
        Laboratory-protocol method code of the experiment, e.g. 'LP-IRM-DCD'
        for a DC demagnetization curve of an IRM. Default None: LP-BCR-BF.

    Returns
    -------
    pandas.DataFrame
        A new specimens table with the Bcr value recorded.

    Raises
    ------
    ValueError
        If Bcr is not a positive finite number, or if no row names the
        experiment and no specimen_name is given to add one.
    """
    if not (np.isfinite(Bcr) and Bcr > 0):
        raise ValueError(f'Bcr must be a positive finite value in tesla, not {Bcr}')
    protocol_code = protocol_code or BCR_METHOD_CODES
    specimens_df = specimens_df.copy()
    mask = _rock_magnetic_rows(specimens_df, experiment_name)
    if not mask.any():
        specimen_name = specimen_name or _specimen_of_experiment(specimens_df, experiment_name)
        if specimen_name is None:
            raise ValueError(
                f"no specimens row matches experiment '{experiment_name}'; the "
                "Bcr value was not recorded. Check the name against the "
                "specimens table's 'experiments' column, or pass specimen_name "
                "to add a row for the experiment.")
        specimens_df = _append_specimen_row(
            specimens_df, _specimen_identity_row(specimens_df, specimen_name,
                                                 experiment_name, protocol_code))
        mask = _rock_magnetic_rows(specimens_df, experiment_name)
    if 'rem_bcr' in specimens_df.columns:
        specimens_df['rem_bcr'] = pd.to_numeric(specimens_df['rem_bcr'], errors='coerce')
    else:
        specimens_df['rem_bcr'] = np.nan
    specimens_df.loc[mask.to_numpy(), 'rem_bcr'] = float(Bcr)
    for position in np.flatnonzero(mask.to_numpy()):
        _set_row_method_codes(specimens_df, position, protocol_code)
    return specimens_df


# method code of the specimens rows that carry a backfield Bcr
BCR_METHOD_CODES = 'LP-BCR-BF'


# coercivity spectrum unmixing functions
# ------------------------------------------------------------------------------------------------------------------
# Toolkit for decomposing remanence curves (backfield demagnetization or IRM
# acquisition) into coercivity components. Every component is a skew-normal
# distribution in x = log10(B/mT) parameterized by the remanence it carries
# ('contribution', in the units of the magnetization data), location, scale
# ('dp'), and shape ('skew'). A component adds its contribution to an IRM
# acquisition curve, but reversing its remanence from +m to -m changes a
# backfield curve by 2m, so backfield components are modeled with twice their
# contribution (see _remanence_curve_factor). With skew = 0 the component
# reduces exactly to the log-Gaussian of Robertson & France (1994). Because
# the skew-normal has an analytic CDF (via Owen's T function), the same
# component model can be fit in two data spaces:
#
#   1. spectrum space -- fitting the coercivity spectrum |dM/dlog10(B)|,
#      following Kruiver et al. (2001), Egli (2003), and the MAX UnMix
#      program of Maxbauer et al. (2016).
#   2. measurement space -- fitting the measured remanence curve M(B)
#      directly with cumulative (CDF) components, which avoids numerical
#      differentiation and smoothing of the data altogether.
#
# Model selection is supported through AIC/BIC and F-tests, and parameter
# uncertainties through both linearized (covariance) standard errors and
# bootstrap resampling.

_SQRT2 = np.sqrt(2.0)
_SQRT2PI = np.sqrt(2.0 * np.pi)
UNMIX_PARAM_COLUMNS = ['contribution', 'location', 'dp', 'skew']

# Shared defaults for the unmixing entry points, so the sibling functions
# (fitting, model selection, multistart, batch processing) agree on the model
# class by default and a select_n_components -> unmix_coercivity workflow
# fits the same model throughout. A direct call to unmix_coercivity_bayes
# defaults to vary_skew=False (free skew greatly increases the nested-
# sampling cost), but unmix_coercivity(method='bayes') passes this module
# default, so the Bayesian method samples skew unless vary_skew=False is
# given.
DEFAULT_UNMIX_METHOD = 'spectrum'
DEFAULT_UNMIX_VARY_SKEW = True


def skewnormal_pdf(x, location, dp, skew=0.0):
    """
    Skew-normal probability density function (unit area).

    With skew = 0 this is a Gaussian with mean = location and standard
    deviation = dp; in log10(B) coordinates that Gaussian is the log-Gaussian
    coercivity distribution of Robertson & France (1994). Nonzero skew
    follows the Azzalini (1985) formulation: negative values skew the
    distribution toward low values (tail to the left).

    Parameters
    ----------
    x : array-like
        Points at which to evaluate the density (log10 of field in mT).
    location : float
        Location parameter (log10 mT). Equal to the mean only when skew = 0.
    dp : float
        Scale parameter (log10 units); must be positive. Equal to the
        standard deviation only when skew = 0.
    skew : float
        Shape parameter alpha of the Azzalini skew-normal (default 0).

    Returns
    -------
    numpy.ndarray
        Density values with unit integrated area.
    """
    x = np.asarray(x, dtype=float)
    z = (x - location) / dp
    return np.exp(-0.5 * z * z) / (_SQRT2PI * dp) * (1.0 + erf(skew * z / _SQRT2))


def skewnormal_cdf(x, location, dp, skew=0.0):
    """
    Skew-normal cumulative distribution function.

    Evaluated analytically as Phi(z) - 2*T(z, skew) where T is Owen's T
    function (scipy.special.owens_t).

    Parameters
    ----------
    x : array-like
        Points at which to evaluate the CDF (log10 of field in mT).
    location : float
        Location parameter (log10 mT).
    dp : float
        Scale parameter (log10 units); must be positive.
    skew : float
        Shape parameter alpha (default 0).

    Returns
    -------
    numpy.ndarray
        CDF values between 0 and 1.
    """
    x = np.asarray(x, dtype=float)
    z = (x - location) / dp
    Phi = 0.5 * (1.0 + erf(z / _SQRT2))
    if skew == 0:
        return Phi
    return Phi - 2.0 * owens_t(z, skew)


def skewnormal_stats(location, dp, skew=0.0):
    """
    Moments and characteristic points of a skew-normal distribution.

    Parameters
    ----------
    location : float
        Location parameter (log10 mT).
    dp : float
        Scale parameter (log10 units).
    skew : float
        Shape parameter alpha.

    Returns
    -------
    dict
        With keys 'mean', 'std', 'median', and 'mode', all in the same
        (log10) units as location and dp. For skew = 0 all of mean, median,
        and mode equal location and std equals dp.
    """
    delta = skew / np.sqrt(1.0 + skew ** 2)
    mean = location + dp * delta * np.sqrt(2.0 / np.pi)
    std = dp * np.sqrt(1.0 - 2.0 * delta ** 2 / np.pi)
    if skew == 0:
        return {'mean': mean, 'std': std, 'median': location, 'mode': location}
    median = brentq(lambda t: skewnormal_cdf(t, location, dp, skew) - 0.5,
                    location - 12 * dp, location + 12 * dp)
    mode_res = minimize_scalar(lambda t: -skewnormal_pdf(t, location, dp, skew),
                               bounds=(location - 5 * dp, location + 5 * dp),
                               method='bounded')
    return {'mean': mean, 'std': std, 'median': median, 'mode': float(mode_res.x)}


def _skewnormal_median_z(skew, n_iter=60):
    """Standardized median z of the skew-normal, vectorized over skew.

    Solves Phi(z) - 2*T(z, skew) = 1/2 by bisection so per-draw medians can
    be computed for whole posterior/bootstrap sample arrays at once; the
    median in data units is location + dp * z.
    """
    skew = np.asarray(skew, dtype=float)
    if np.all(skew == 0):
        return np.zeros_like(skew)
    lo = np.full_like(skew, -12.0)
    hi = np.full_like(skew, 12.0)
    for _ in range(n_iter):
        mid = 0.5 * (lo + hi)
        cdf = 0.5 * (1.0 + erf(mid / _SQRT2)) - 2.0 * owens_t(mid, skew)
        below = cdf < 0.5
        lo = np.where(below, mid, lo)
        hi = np.where(below, hi, mid)
    return 0.5 * (lo + hi)


def _skewnormal_mode_z(skew, n_iter=100):
    """Standardized mode z of the skew-normal, vectorized over skew.

    Ternary search on the (unimodal) standardized density
    phi(z) * (1 + erf(skew*z/sqrt(2))); the mode in data units is
    location + dp * z.
    """
    skew = np.asarray(skew, dtype=float)
    if np.all(skew == 0):
        return np.zeros_like(skew)

    def density(z):
        return np.exp(-0.5 * z * z) * (1.0 + erf(skew * z / _SQRT2))

    lo = np.full_like(skew, -5.0)
    hi = np.full_like(skew, 5.0)
    for _ in range(n_iter):
        m1 = lo + (hi - lo) / 3.0
        m2 = hi - (hi - lo) / 3.0
        right = density(m1) < density(m2)
        lo = np.where(right, m1, lo)
        hi = np.where(right, hi, m2)
    return 0.5 * (lo + hi)


def _summarize_component_samples(samples, n_components,
                                 percentiles=(2.5, 50, 97.5)):
    """Per-component summary table of replicate/posterior samples.

    Shared by the MAX UnMix resampling, unmixing_bootstrap, and the Bayesian
    sampler so the three uncertainty flavors report identical column sets.

    Parameters
    ----------
    samples : dict
        Maps quantity name -> array-like of shape (n_draws, n_components).
    n_components : int
        Number of components (columns of each sample array).
    percentiles : sequence of float
        Percentiles to tabulate alongside mean and std.

    Returns
    -------
    pandas.DataFrame
        One row per component with '<name>_mean', '<name>_std', and
        '<name>_p<percentile>' columns for every quantity.
    """
    summary_rows = []
    for comp in range(n_components):
        row = {'component': comp + 1}
        for name, values in samples.items():
            column = np.asarray(values)[:, comp]
            row[f'{name}_mean'] = column.mean()
            row[f'{name}_std'] = column.std()
            for pct in percentiles:
                row[f'{name}_p{str(pct).replace(".", "_")}'] = \
                    np.percentile(column, pct)
        summary_rows.append(row)
    return pd.DataFrame(summary_rows).set_index('component')


def _percentile_curve_bands(x_grid, total_curves, component_curves,
                            percentiles=(2.5, 50, 97.5)):
    """Percentile bands of replicate/posterior model curves on x_grid.

    Shared by the same three uncertainty paths as
    _summarize_component_samples; plot_coercivity_unmixing consumes the
    returned keys ('total_p2_5', 'components_p50', ...).
    """
    total_curves = np.asarray(total_curves)
    component_curves = np.asarray(component_curves)
    bands = {'x_grid': x_grid}
    for pct in percentiles:
        key = f'p{str(pct).replace(".", "_")}'
        bands[f'total_{key}'] = np.percentile(total_curves, pct, axis=0)
        bands[f'components_{key}'] = np.percentile(component_curves, pct,
                                                   axis=0)
    return bands


def _unmix_parameters_to_array(parameters):
    """Coerce a parameters DataFrame/array to an (n_components, 4) float array."""
    if isinstance(parameters, pd.DataFrame):
        missing = [c for c in UNMIX_PARAM_COLUMNS if c not in parameters.columns]
        if missing:
            raise KeyError(f"parameters table is missing columns: {missing}")
        return parameters[UNMIX_PARAM_COLUMNS].to_numpy(dtype=float)
    arr = np.atleast_2d(np.asarray(parameters, dtype=float))
    if arr.shape[1] != 4:
        raise ValueError("parameters must have four columns: "
                         f"{UNMIX_PARAM_COLUMNS}")
    return arr


def _remanence_curve_factor(curve_type):
    """
    Change of a remanence curve per unit of component remanence.

    Acquiring a component's remanence m raises an IRM acquisition curve by
    m, while reversing it from +m to -m lowers a backfield curve by 2m. The
    forward models multiply each 'contribution' by this factor, so fitted
    contributions are component remanences for both curve types.
    """
    assert curve_type in ('backfield', 'acquisition'), \
        "curve_type must be 'backfield' or 'acquisition'"
    return 2.0 if curve_type == 'backfield' else 1.0


def coercivity_spectrum_components(x, parameters, curve_type='backfield'):
    """
    Evaluate each unmixing component in spectrum space (dM/dlog10 B).

    Each component is factor * contribution * pdf, with factor 2 for
    'backfield' and 1 for 'acquisition' spectra (see
    coercivity_curve_components), so its area is the curve change the
    component causes. Earlier PmagPy versions had no curve_type argument
    and no factor: pass curve_type='acquisition' for parameters fitted to
    an IRM acquisition spectrum, and halve backfield contributions saved by
    those versions, which were twice the component remanence.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    parameters : pandas.DataFrame or array-like
        One row per component with columns 'contribution' (remanence carried
        by the component, in magnetization units), 'location', 'dp', 'skew'.
    curve_type : str
        'backfield' or 'acquisition': the curve the spectrum was derived
        from.

    Returns
    -------
    numpy.ndarray
        Array of shape (n_components, len(x)).
    """
    factor = _remanence_curve_factor(curve_type)
    arr = _unmix_parameters_to_array(parameters)
    x = np.asarray(x, dtype=float)
    return np.array([factor * c * skewnormal_pdf(x, loc, dp, skew)
                     for c, loc, dp, skew in arr])


def coercivity_spectrum_model(x, parameters, curve_type='backfield'):
    """
    Evaluate the summed unmixing model in spectrum space.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    parameters : pandas.DataFrame or array-like
        Component parameters (see coercivity_spectrum_components).
    curve_type : str
        'backfield' or 'acquisition'.

    Returns
    -------
    numpy.ndarray
        Total model spectrum at x.
    """
    return coercivity_spectrum_components(x, parameters,
                                          curve_type).sum(axis=0)


def coercivity_curve_components(x, parameters, curve_type='backfield'):
    """
    Evaluate each component in measurement space (cumulative curves).

    For 'backfield' curves (processed so that magnetization decays from a
    maximum toward zero with increasing field magnitude) each component is
    2 * contribution * (1 - CDF), because reversing the component's
    remanence from +contribution to -contribution changes the curve by
    twice that remanence; for 'acquisition' curves each component is
    contribution * CDF.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    parameters : pandas.DataFrame or array-like
        Component parameters (see coercivity_spectrum_components).
    curve_type : str
        'backfield' or 'acquisition'.

    Returns
    -------
    numpy.ndarray
        Array of shape (n_components, len(x)).
    """
    factor = _remanence_curve_factor(curve_type)
    arr = _unmix_parameters_to_array(parameters)
    x = np.asarray(x, dtype=float)
    comps = []
    for c, loc, dp, skew in arr:
        cdf = skewnormal_cdf(x, loc, dp, skew)
        shape = 1.0 - cdf if curve_type == 'backfield' else cdf
        comps.append(factor * c * shape)
    return np.array(comps)


def coercivity_curve_model(x, parameters, offset=0.0, curve_type='backfield'):
    """
    Evaluate the summed unmixing model in measurement space.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    parameters : pandas.DataFrame or array-like
        Component parameters (see coercivity_spectrum_components).
    offset : float
        Constant baseline added to the model (accounts for a small
        unsaturated or instrumental offset; default 0).
    curve_type : str
        'backfield' or 'acquisition'.

    Returns
    -------
    numpy.ndarray
        Total model curve at x.
    """
    return coercivity_curve_components(x, parameters, curve_type).sum(axis=0) + offset


def coercivity_spectrum_from_curve(x, magnetization, curve_type='backfield'):
    """
    Compute a finite-difference coercivity spectrum from a remanence curve.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT), monotonically increasing.
    magnetization : array-like
        Magnetization values at x (shifted to positive for backfield data,
        e.g. the 'magn_mass_shift' column from process_backfield_data).
    curve_type : str
        'backfield' (decaying curve, spectrum = -dM/dx) or 'acquisition'
        (growing curve, spectrum = dM/dx).

    Returns
    -------
    tuple
        (x_mid, spectrum) where x_mid are midpoints between successive x
        values and spectrum is the centered finite-difference derivative.
    """
    assert curve_type in ('backfield', 'acquisition'), \
        "curve_type must be 'backfield' or 'acquisition'"
    x = np.asarray(x, dtype=float)
    M = np.asarray(magnetization, dtype=float)
    dM = np.diff(M) / np.diff(x)
    x_mid = 0.5 * (x[1:] + x[:-1])
    return x_mid, (-dM if curve_type == 'backfield' else dM)


def estimate_coercivity_components(x, spectrum, n_components, smooth_window=None,
                                   curve_type='backfield'):
    """
    Automatic initial-guess estimation for unmixing components.

    The spectrum is interpolated onto a uniform grid, lightly smoothed
    (Savitzky-Golay), and searched for peaks. The n_components most
    prominent peaks seed the component locations; widths at half maximum
    seed dp; peak heights seed the contributions (peak areas, halved for a
    backfield spectrum so that they are component remanences). If fewer
    peaks than components are found, the remaining components are placed at
    evenly spaced quantiles of the cumulative spectrum.

    Initial choices matter for nonlinear fitting: these automatic estimates
    are a starting point that can (and often should) be refined by the user,
    e.g. with coercivity_unmixing_interactive.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    spectrum : array-like
        Coercivity spectrum values at x.
    n_components : int
        Number of components to estimate.
    smooth_window : int, optional
        Savitzky-Golay window length (grid points). Defaults to ~1/10 of
        the grid (minimum 5).
    curve_type : str
        'backfield' or 'acquisition': the curve the spectrum was derived
        from. Pass 'acquisition' for an IRM acquisition spectrum, or the
        estimated contributions are halved.

    Returns
    -------
    pandas.DataFrame
        Initial parameters with columns 'contribution', 'location', 'dp',
        'skew' (skew = 0), sorted by location.
    """
    assert isinstance(n_components, (int, np.integer)) and n_components > 0, \
        'n_components must be a positive integer'
    factor = _remanence_curve_factor(curve_type)
    x = np.asarray(x, dtype=float)
    y = np.asarray(spectrum, dtype=float)
    order = np.argsort(x)
    x, y = x[order], y[order]

    n_grid = max(200, len(x))
    xg = np.linspace(x.min(), x.max(), n_grid)
    yg = np.interp(xg, x, y)
    if smooth_window is None:
        smooth_window = max(5, (n_grid // 10) | 1)  # odd
    else:
        smooth_window = max(5, int(smooth_window) | 1)
    yg_smooth = savgol_filter(yg, smooth_window, polyorder=3)
    yg_smooth = np.clip(yg_smooth, 0, None)
    dx = xg[1] - xg[0]

    peak_idx, props = find_peaks(yg_smooth, prominence=0.02 * yg_smooth.max(),
                                 width=1)
    if len(peak_idx) > 0:
        # keep the n most prominent peaks
        keep = np.argsort(props['prominences'])[::-1][:n_components]
        peak_idx = peak_idx[keep]
        widths = props['widths'][keep] * dx
    else:
        peak_idx = np.array([], dtype=int)
        widths = np.array([])

    locations = list(xg[peak_idx])
    dps = [max(w / 2.355, 0.05) for w in widths]  # FWHM -> sigma
    heights = list(yg_smooth[peak_idx])

    # fill any missing components at quantiles of the cumulative spectrum
    if len(locations) < n_components:
        cumulative = np.cumsum(yg_smooth)
        cumulative = cumulative / cumulative[-1]
        n_missing = n_components - len(locations)
        quantiles = np.linspace(0.15, 0.85, n_components)
        candidates = [xg[np.searchsorted(cumulative, q)] for q in quantiles]
        # prefer candidate positions away from already-found peaks
        for cand in sorted(candidates,
                           key=lambda c: -min([abs(c - loc) for loc in locations],
                                              default=np.inf)):
            if n_missing == 0:
                break
            locations.append(cand)
            dps.append(0.25)
            heights.append(np.interp(cand, xg, yg_smooth))
            n_missing -= 1

    initial = pd.DataFrame({
        'contribution': [h * dp * _SQRT2PI / factor
                         for h, dp in zip(heights, dps)],
        'location': locations,
        'dp': dps,
        'skew': 0.0,
    })
    return initial.sort_values('location').reset_index(drop=True)


def _monotone_remanence_curve(x, magnetization, curve_type='backfield', n_grid=100):
    """The remanence curve made monotone and resampled on a uniform log-field grid.

    An isotonic (pool-adjacent-violators) fit makes a backfield curve
    non-increasing and an acquisition curve non-decreasing in log10 field;
    it removes the measurement noise that differentiation would amplify
    where a linearly stepped curve is densely sampled in log field. The fit
    is then interpolated onto `n_grid` evenly spaced values of log10 field.

    Returns
    -------
    x_grid, curve_grid : numpy.ndarray
    """
    from scipy.optimize import isotonic_regression
    x = np.asarray(x, dtype=float)
    M = np.asarray(magnetization, dtype=float)
    finite = np.isfinite(x) & np.isfinite(M)
    x, M = x[finite], M[finite]
    order = np.argsort(x, kind='stable')
    x, M = x[order], M[order]
    increasing = curve_type == 'acquisition'
    M_monotone = isotonic_regression(M, increasing=increasing).x
    x_unique, inverse = np.unique(x, return_inverse=True)
    M_unique = np.bincount(inverse, weights=M_monotone) / np.bincount(inverse)
    x_grid = np.linspace(x_unique[0], x_unique[-1], n_grid)
    return x_grid, np.interp(x_grid, x_unique, M_unique)


def _initial_parameter_candidates(x, magnetization, n_components, curve_type='backfield'):
    """Starting points for an automatically seeded unmixing fit.

    Three seeds, in this order: `estimate_coercivity_components` on the
    spectrum of the monotone, uniformly resampled curve
    (`_monotone_remanence_curve`); the same on the finite-difference
    spectrum of the measurements themselves; and components of equal
    contribution and dp 0.25 at evenly spaced quantiles of the monotone
    curve. Duplicates are dropped.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    magnetization : array-like
        The remanence curve at x (shifted positive for backfield data).
    n_components : int
    curve_type : str
        'backfield' or 'acquisition'.

    Returns
    -------
    list of pandas.DataFrame
    """
    factor = _remanence_curve_factor(curve_type)
    x_grid, curve = _monotone_remanence_curve(x, magnetization, curve_type)
    x_mid, smooth_spectrum = coercivity_spectrum_from_curve(x_grid, curve, curve_type)
    candidates = [estimate_coercivity_components(x_mid, smooth_spectrum, n_components,
                                                 curve_type=curve_type)]
    x_raw_mid, raw_spectrum = coercivity_spectrum_from_curve(
        np.sort(np.asarray(x, dtype=float)),
        np.asarray(magnetization, dtype=float)[np.argsort(np.asarray(x, dtype=float), kind='stable')],
        curve_type)
    finite = np.isfinite(x_raw_mid) & np.isfinite(raw_spectrum)
    if finite.sum() > 5:
        candidates.append(estimate_coercivity_components(
            x_raw_mid[finite], raw_spectrum[finite], n_components, curve_type=curve_type))
    span = abs(curve[-1] - curve[0])
    if span > 0:
        cumulative = np.abs(curve - curve[0]) / span
        quantiles = (np.arange(n_components) + 0.5) / n_components
        locations = np.interp(quantiles, cumulative, x_grid)
        candidates.append(pd.DataFrame({
            'contribution': np.full(n_components, span / factor / n_components),
            'location': locations, 'dp': 0.25, 'skew': 0.0}))
    unique = []
    for candidate in candidates:
        if not any(len(candidate) == len(seen) and np.allclose(
                candidate[UNMIX_PARAM_COLUMNS].to_numpy(), seen[UNMIX_PARAM_COLUMNS].to_numpy())
                for seen in unique):
            unique.append(candidate)
    return unique


def _fit_from_candidates(fit, candidates):
    """Run `fit(initial_parameters)` from each candidate and keep the fit
    with the lowest residual sum of squares among those that succeeded (or
    among all, when none did). The result's stats record 'n_starts' and the
    seed used ('start')."""
    results = []
    for i, candidate in enumerate(candidates):
        try:
            results.append((i, fit(candidate)))
        except (ValueError, np.linalg.LinAlgError) as error:
            last_error = error
    if not results:
        raise last_error
    succeeded = [item for item in results if item[1].get('success', True)]
    i, best = min(succeeded or results, key=lambda item: item[1]['stats']['rss'])
    best['stats']['n_starts'] = len(candidates)
    best['stats']['start'] = i
    return best


def _unmix_fit_engine(x, y, initial, method, curve_type='backfield',
                      vary_skew=True, fit_offset=True, weights=None,
                      dp_bounds=(0.01, 2.0), skew_bounds=(-10.0, 10.0),
                      max_nfev=20000):
    """
    Shared bounded least-squares engine for both unmixing data spaces.

    Returns the scipy result plus unpacked, physically scaled parameter
    arrays, standard errors, and offset. Used by unmix_coercivity_spectrum
    and unmix_backfield_curve; not intended to be called directly.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    assert len(x) == len(y), 'x and y must have the same length'
    finite = np.isfinite(x) & np.isfinite(y)
    x, y = x[finite], y[finite]
    if weights is not None:
        weights = np.asarray(weights, dtype=float)[finite]

    init_arr = _unmix_parameters_to_array(initial)
    K = init_arr.shape[0]
    if len(x) <= 3 * K + 1:
        raise ValueError(f'too few data points ({len(x)}) to fit '
                         f'{K} components')

    y_scale = np.max(np.abs(y))
    if y_scale == 0:
        raise ValueError('y data are all zero')
    ys = y / y_scale

    # the contribution bound keeps the modeled curve change within 20 times
    # the data scale for both curve types
    c_max = 20.0 / _remanence_curve_factor(curve_type)
    c0 = np.clip(init_arr[:, 0] / y_scale, 1e-6, c_max)
    loc0 = np.clip(init_arr[:, 1], x.min() - 0.5, x.max() + 0.5)
    dp0 = np.clip(init_arr[:, 2], dp_bounds[0], dp_bounds[1])
    skew0 = np.clip(init_arr[:, 3], skew_bounds[0], skew_bounds[1])

    fit_offset = fit_offset and method == 'curve'
    p0 = np.concatenate([c0, loc0, dp0])
    lb = np.concatenate([np.zeros(K), np.full(K, x.min() - 0.5),
                         np.full(K, dp_bounds[0])])
    ub = np.concatenate([np.full(K, c_max), np.full(K, x.max() + 0.5),
                         np.full(K, dp_bounds[1])])
    if vary_skew:
        p0 = np.concatenate([p0, skew0])
        lb = np.concatenate([lb, np.full(K, skew_bounds[0])])
        ub = np.concatenate([ub, np.full(K, skew_bounds[1])])
    if fit_offset:
        p0 = np.concatenate([p0, [0.0]])
        lb = np.concatenate([lb, [-0.5]])
        ub = np.concatenate([ub, [0.5]])

    def unpack(p):
        c = p[:K]
        loc = p[K:2 * K]
        dp = p[2 * K:3 * K]
        skew = p[3 * K:4 * K] if vary_skew else skew0
        offset = p[-1] if fit_offset else 0.0
        return c, loc, dp, skew, offset

    def model_scaled(p):
        c, loc, dp, skew, offset = unpack(p)
        params = np.column_stack([c, loc, dp, skew])
        if method == 'spectrum':
            return coercivity_spectrum_model(x, params, curve_type)
        return coercivity_curve_model(x, params, offset=offset,
                                      curve_type=curve_type)

    def residuals(p):
        r = model_scaled(p) - ys
        return r * weights if weights is not None else r

    res = least_squares(residuals, p0, bounds=(lb, ub), method='trf',
                        x_scale='jac', max_nfev=max_nfev)

    # covariance-based standard errors (linearized approximation)
    n_pts, n_par = len(x), len(res.x)
    dof = n_pts - n_par
    se = np.full(n_par, np.nan)
    covariance_ok = True
    if dof > 0:
        try:
            JtJ = res.jac.T @ res.jac
            cov = 2.0 * res.cost / dof * np.linalg.pinv(JtJ)
            se = np.sqrt(np.clip(np.diag(cov), 0, None))
        except np.linalg.LinAlgError:
            # covariance failed on an otherwise-converged fit: warn and flag it
            # so the resulting NaN standard errors are not mistaken for those of
            # a degenerate (dof <= 0) fit
            covariance_ok = False
            warnings.warn(
                'covariance matrix could not be computed (singular Jacobian); '
                'the linearized standard errors are NaN. The parameter '
                'estimates are still valid -- use bootstrap or Bayesian '
                'uncertainty for this fit instead.',
                RuntimeWarning, stacklevel=2)

    c, loc, dp, skew, offset = unpack(res.x)
    se_c = se[:K] * y_scale
    se_loc = se[K:2 * K]
    se_dp = se[2 * K:3 * K]
    se_skew = se[3 * K:4 * K] if vary_skew else np.zeros(K)
    se_offset = se[-1] * y_scale if fit_offset else 0.0

    # order components by mean coercivity
    delta = skew / np.sqrt(1.0 + skew ** 2)
    means = loc + dp * delta * np.sqrt(2.0 / np.pi)
    order = np.argsort(means)

    return {
        'scipy_result': res,
        'contribution': c[order] * y_scale, 'se_contribution': se_c[order],
        'location': loc[order], 'se_location': se_loc[order],
        'dp': dp[order], 'se_dp': se_dp[order],
        'skew': np.asarray(skew)[order], 'se_skew': np.asarray(se_skew)[order],
        'offset': offset * y_scale, 'se_offset': se_offset,
        'x': x, 'y': y, 'weights': weights, 'y_scale': y_scale,
        'covariance_ok': covariance_ok,
    }


def _measured_remanence(x, y, space, curve_type):
    """
    Remanence change spanned by the data: half the drop of a backfield curve
    (about Mrs when the curve saturates) or the rise of an acquisition curve.
    For a spectrum (space='spectrum') it is the spectrum area divided by the
    same factor; the trapezoid over the finite-difference midpoints leaves
    out half of the first and last field steps, so the fits that start from
    a measured curve report the value from the curve instead.
    """
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    order = np.argsort(x[finite])
    x, y = x[finite][order], y[finite][order]
    if space == 'curve':
        change = y[0] - y[-1] if curve_type == 'backfield' else y[-1] - y[0]
    else:
        change = trapezoid(y, x)
    return float(change / _remanence_curve_factor(curve_type))


def _remanence_diagnostics(contributions, x, y, method, curve_type):
    """
    Compare the summed component remanence with the measured remanence.

    'total_contribution' should be close to 'measured_remanence' (see
    _measured_remanence) when the components are fully captured within the
    measured field range.
    """
    return {
        'total_contribution': float(np.sum(contributions)),
        'measured_remanence': _measured_remanence(x, y, method, curve_type),
    }


def _build_unmix_result(engine, method, curve_type, vary_skew, fit_offset,
                        initial):
    """Assemble the standardized result dictionary from the fit engine output."""
    K = len(engine['contribution'])
    rows = []
    for i in range(K):
        stats_i = skewnormal_stats(engine['location'][i], engine['dp'][i],
                                   engine['skew'][i])
        rows.append({
            'contribution': engine['contribution'][i],
            'se_contribution': engine['se_contribution'][i],
            'location': engine['location'][i],
            'se_location': engine['se_location'][i],
            'dp': engine['dp'][i],
            'se_dp': engine['se_dp'][i],
            'skew': engine['skew'][i],
            'se_skew': engine['se_skew'][i],
            'sd_log': stats_i['std'],
            'log10_B_mean': stats_i['mean'],
            'B_mean_mT': 10 ** stats_i['mean'],
            'B_median_mT': 10 ** stats_i['median'],
            'B_peak_mT': 10 ** stats_i['mode'],
        })
    params = pd.DataFrame(rows, index=pd.RangeIndex(1, K + 1,
                                                    name='component'))
    total = params['contribution'].sum()
    params.insert(1, 'proportion',
                  params['contribution'] / total if total > 0 else np.nan)

    x, y = engine['x'], engine['y']
    param_arr = params[UNMIX_PARAM_COLUMNS].to_numpy()
    if method == 'spectrum':
        y_fit = coercivity_spectrum_model(x, param_arr, curve_type)
    else:
        y_fit = coercivity_curve_model(x, param_arr, offset=engine['offset'],
                                       curve_type=curve_type)
    residuals = y - y_fit
    n = len(x)
    n_params = (3 + int(vary_skew)) * K + int(fit_offset and method == 'curve')
    rss = float(np.sum(residuals ** 2))
    tss = float(np.sum((y - y.mean()) ** 2))
    dof = n - n_params
    # Gaussian-likelihood information criteria (constant terms omitted);
    # comparable only between fits to the same data
    with np.errstate(divide='ignore'):
        log_term = np.log(rss / n) if rss > 0 else -np.inf
    stats = {
        'n': n,
        'n_params': n_params,
        'dof': dof,
        'rss': rss,
        'r_squared': 1.0 - rss / tss if tss > 0 else np.nan,
        'reduced_chi_square': rss / dof if dof > 0 else np.nan,
        'aic': n * log_term + 2 * n_params,
        'bic': n * log_term + n_params * np.log(n),
        # True when the covariance/standard-error computation failed (singular
        # Jacobian): the se_* fields are NaN for that reason rather than
        # because the fit was degenerate. Normally False.
        'covariance_singular': not engine.get('covariance_ok', True),
        **_remanence_diagnostics(params['contribution'], x, y, method,
                                 curve_type),
    }

    scipy_result = engine['scipy_result']
    initial_df = (initial.copy() if isinstance(initial, pd.DataFrame)
                  else pd.DataFrame(_unmix_parameters_to_array(initial),
                                    columns=UNMIX_PARAM_COLUMNS))
    return {
        'method': method,
        'curve_type': curve_type,
        'n_components': K,
        'success': bool(scipy_result.success),
        'message': scipy_result.message,
        'params': params,
        'offset': engine['offset'],
        'se_offset': engine['se_offset'],
        'x': x,
        'y': y,
        'y_fit': y_fit,
        'residuals': residuals,
        'weights': engine['weights'],
        'stats': stats,
        'initial_parameters': initial_df,
        'vary_skew': vary_skew,
    }


def unmix_coercivity_spectrum(x, spectrum, n_components=None,
                              initial_parameters=None,
                              vary_skew=DEFAULT_UNMIX_VARY_SKEW,
                              weights=None, dp_bounds=(0.01, 2.0),
                              skew_bounds=(-10.0, 10.0),
                              curve_type='backfield', curve=None):
    """
    Unmix a coercivity spectrum into skew-normal (log-Gaussian) components.

    Fits the derivative spectrum dM/dlog10(B) with a sum of skew-normal
    densities, following the approach popularized by Kruiver et al. (2001)
    and the MAX UnMix program (Maxbauer et al., 2016). Compared to fitting
    the measured curve directly (unmix_backfield_curve) this operates on a
    numerically differentiated (and possibly smoothed) version of the data,
    so the choice of smoothing can influence the result; the advantage is
    that components are fit in the space where they are most readily
    interpreted visually.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT), e.g. midpoints from
        coercivity_spectrum_from_curve.
    spectrum : array-like
        Coercivity spectrum values at x (magnetization per decade).
    n_components : int, optional
        Number of components. Required if initial_parameters is None.
    initial_parameters : pandas.DataFrame, optional
        Initial guesses with columns 'contribution', 'location', 'dp',
        'skew' (one row per component). If None, the fit is started from
        several automatic estimates (`estimate_coercivity_components` on the
        spectrum of the monotone, uniformly resampled curve, on the raw
        finite-difference spectrum, and at quantiles of the curve) and the
        lowest-misfit fit is returned; stats['n_starts'] and
        stats['start'] record the starts and the one kept.
    vary_skew : bool
        If False, skew values are fixed at their initial values (default 0,
        i.e. symmetric log-Gaussian components).
    weights : array-like, optional
        Multiplicative weights applied to the residuals.
    dp_bounds : tuple
        (min, max) bounds on the dp scale parameter in log10 units.
    skew_bounds : tuple
        (min, max) bounds on the skew shape parameter.
    curve_type : str
        'backfield' (default) or 'acquisition': the curve the spectrum was
        derived from. Each fitted 'contribution' is the remanence carried by
        a component, so a backfield spectrum, whose area is twice the
        remanence, is modeled with twice each contribution. Earlier
        versions had no curve_type and fitted every spectrum without the
        factor; an IRM acquisition spectrum must now be passed with
        curve_type='acquisition', or its contributions come out halved.
        Initial contributions saved from earlier backfield fits are twice
        the remanence and should be halved.
    curve : tuple of array-like, optional
        (x, magnetization) of the remanence curve the spectrum was derived
        from, used for the automatic starting points (when None the curve
        is rebuilt by integrating the spectrum, for the starting points
        only) and kept in the result as 'curve', so that unmixing_bootstrap
        can resample the measurements before differencing. A rebuilt curve
        is not kept: it is smoothed by the integration, and resampling it
        would understate the uncertainty.

    Returns
    -------
    dict
        Standardized result dictionary with keys including 'params' (a
        DataFrame of fitted parameters, linearized standard errors, and
        derived quantities such as B_mean_mT and proportion), 'y_fit',
        'residuals', 'stats' (rss, r_squared, aic, bic, total_contribution,
        measured_remanence, ...), 'success', and 'initial_parameters'.
    """
    def fit(initial):
        engine = _unmix_fit_engine(x, spectrum, initial,
                                   method='spectrum', curve_type=curve_type,
                                   vary_skew=vary_skew, weights=weights,
                                   dp_bounds=dp_bounds, skew_bounds=skew_bounds)
        return _build_unmix_result(engine, 'spectrum', curve_type, vary_skew,
                                   False, initial)

    if initial_parameters is None:
        if n_components is None:
            raise ValueError('specify n_components or initial_parameters')
        seed_curve = curve
        if seed_curve is None:
            # the curve the spectrum came from, up to a constant
            x_values = np.asarray(x, dtype=float)
            values = np.asarray(spectrum, dtype=float)
            finite = np.isfinite(x_values) & np.isfinite(values)
            order = np.argsort(x_values[finite], kind='stable')
            x_values, values = x_values[finite][order], values[finite][order]
            steps = np.concatenate([[0.0], np.diff(x_values) * 0.5 * (values[1:] + values[:-1])])
            sign = -1.0 if curve_type == 'backfield' else 1.0
            seed_curve = (x_values, sign * np.cumsum(steps))
        candidates = _initial_parameter_candidates(seed_curve[0], seed_curve[1], n_components,
                                                   curve_type=curve_type)
        candidates.append(estimate_coercivity_components(
            x, spectrum, n_components, curve_type=curve_type))
        result = _fit_from_candidates(fit, candidates)
    else:
        if n_components is not None and len(initial_parameters) != n_components:
            raise ValueError('n_components does not match the number of rows in '
                             'initial_parameters')
        result = fit(initial_parameters)
    if curve is not None:
        result['curve'] = {'x': np.asarray(curve[0], dtype=float),
                           'y': np.asarray(curve[1], dtype=float)}
    return result


def unmix_backfield_curve(x, magnetization, n_components=None,
                          initial_parameters=None, curve_type='backfield',
                          vary_skew=DEFAULT_UNMIX_VARY_SKEW, fit_offset=True,
                          weights=None, dp_bounds=(0.01, 2.0),
                          skew_bounds=(-10.0, 10.0)):
    """
    Unmix a remanence curve by fitting cumulative components directly.

    Fits the measured curve M(log10 B) with a sum of skew-normal CDF
    components (plus an optional constant offset), avoiding numerical
    differentiation and smoothing entirely. The component parameterization
    is identical to unmix_coercivity_spectrum, so results from the two
    data spaces are directly comparable. Fitting in measurement space uses
    the raw measurements with their original noise structure; fitting in
    spectrum space can be more visually intuitive. Agreement between the
    two approaches is a good indication of a robust unmixing model.

    For backfield data processed with process_backfield_data, pass
    x = 'log_dc_field' and magnetization = 'magn_mass_shift'. The shifted
    backfield curve spans twice the saturation remanence, because each
    component's remanence is reversed from +m to -m, so the backfield model
    uses twice each contribution. Each fitted 'contribution' is therefore
    the remanence carried by that component for both backfield and
    acquisition curves, and stats['total_contribution'] can be compared
    with stats['measured_remanence'] (about Mrs for a saturated backfield
    curve). Earlier versions reported backfield contributions of twice the
    component remanence; 'proportion' values are unaffected.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    magnetization : array-like
        Remanence curve values at x (shifted positive for backfield data).
    n_components : int, optional
        Number of components. Required if initial_parameters is None.
    initial_parameters : pandas.DataFrame, optional
        Initial guesses (see unmix_coercivity_spectrum). If None, the fit is
        started from several automatic estimates (see
        unmix_coercivity_spectrum) and the lowest-misfit fit is returned.
    curve_type : str
        'backfield' (decaying curve) or 'acquisition' (growing curve).
    vary_skew : bool
        If False, skew values are fixed at their initial values.
    fit_offset : bool
        Whether to fit a constant baseline offset (default True).
    weights : array-like, optional
        Multiplicative weights applied to the residuals.
    dp_bounds, skew_bounds : tuple
        Bounds as in unmix_coercivity_spectrum.

    Returns
    -------
    dict
        Standardized result dictionary (see unmix_coercivity_spectrum),
        additionally including the fitted 'offset' and 'se_offset'.
    """
    def fit(initial):
        engine = _unmix_fit_engine(x, magnetization, initial,
                                   method='curve', curve_type=curve_type,
                                   vary_skew=vary_skew, fit_offset=fit_offset,
                                   weights=weights, dp_bounds=dp_bounds,
                                   skew_bounds=skew_bounds)
        return _build_unmix_result(engine, 'curve', curve_type, vary_skew,
                                   fit_offset, initial)

    if initial_parameters is None:
        if n_components is None:
            raise ValueError('specify n_components or initial_parameters')
        return _fit_from_candidates(fit, _initial_parameter_candidates(
            x, magnetization, n_components, curve_type=curve_type))
    if n_components is not None and len(initial_parameters) != n_components:
        raise ValueError('n_components does not match the number of rows in '
                         'initial_parameters')
    return fit(initial_parameters)


def _unmix_method_spectrum(x, magnetization, n_components=None,
                           initial_parameters=None, curve_type='backfield',
                           vary_skew=DEFAULT_UNMIX_VARY_SKEW, **kwargs):
    """Registered 'spectrum' method: finite-difference spectrum fit."""
    x_mid, spectrum = coercivity_spectrum_from_curve(x, magnetization,
                                                     curve_type)
    result = unmix_coercivity_spectrum(x_mid, spectrum,
                                       n_components=n_components,
                                       initial_parameters=initial_parameters,
                                       vary_skew=vary_skew,
                                       curve_type=curve_type,
                                       curve=(x, magnetization), **kwargs)
    result['stats']['measured_remanence'] = _measured_remanence(
        x, magnetization, 'curve', curve_type)
    return result


def _unmix_method_curve(x, magnetization, n_components=None,
                        initial_parameters=None, curve_type='backfield',
                        vary_skew=DEFAULT_UNMIX_VARY_SKEW, **kwargs):
    """Registered 'curve' method: direct measurement-space fit."""
    return unmix_backfield_curve(x, magnetization, n_components=n_components,
                                 initial_parameters=initial_parameters,
                                 curve_type=curve_type, vary_skew=vary_skew,
                                 **kwargs)


def _unmix_method_maxunmix(x, magnetization, n_components=None,
                           initial_parameters=None, curve_type='backfield',
                           vary_skew=DEFAULT_UNMIX_VARY_SKEW,
                           n_boot=100, proportion=0.95,
                           param_noise=0.02, random_seed=None, n_grid=200,
                           **kwargs):
    """
    Registered 'maxunmix' method: a faithful reproduction of the MAX UnMix
    resampling workflow (Maxbauer et al., 2016), for direct comparison with
    that program.

    The coercivity spectrum dM/dlog10(B) is fit with skew-normal components,
    and uncertainties are estimated with the MAX UnMix resampling scheme as
    described by Maxbauer et al. (2016) (see the perturbation-step comment
    in the code for one deliberate divergence from the R source): each of `n_boot`
    replicates (1) recomputes the spectrum from a random `proportion`
    (default 0.95) subset of the magnetization points drawn WITHOUT
    replacement, (2) restarts the fit from the best-fit parameters perturbed
    by `param_noise` (default 0.02, i.e. 2%) Gaussian noise, and (3)
    re-optimizes; percentile intervals over the converged replicates are
    reported (attached as the 'bootstrap' entry of the result).

    Two representational differences from MAX UnMix remain because they are
    intrinsic to the rockmagpy component model rather than to the resampling:
    skewness follows the Azzalini rather than the Fernandez-Steel (fGarch)
    parameterization, so skew values are not numerically comparable, and
    components are parameterized by the remanence they carry (the spectrum
    area, halved for a backfield curve) rather than by peak height.
    Recovered coercivities, dispersions, and relative contributions are
    directly comparable to the MAX UnMix web application.

    For the more flexible rockmagpy resampling -- case or residual resampling
    of the fitted data, optionally with added measurement noise, and usable
    with the measurement-space and Bayesian fits as well -- fit with
    method='spectrum' or 'curve' and call unmixing_bootstrap directly.

    n_boot=0 skips the resampling entirely and returns the point fit with no
    'bootstrap' entry; unmixing_multistart and select_n_components use this
    for their trial fits, whose uncertainty output would be discarded.
    """
    rng = _resolve_rng(random_seed)
    x = np.asarray(x, dtype=float)
    M = np.asarray(magnetization, dtype=float)
    finite = np.isfinite(x) & np.isfinite(M)
    x, M = x[finite], M[finite]

    x_mid, spectrum = coercivity_spectrum_from_curve(x, M, curve_type)
    result = unmix_coercivity_spectrum(x_mid, spectrum,
                                       n_components=n_components,
                                       initial_parameters=initial_parameters,
                                       vary_skew=vary_skew,
                                       curve_type=curve_type, **kwargs)
    result['stats']['measured_remanence'] = _measured_remanence(
        x, M, 'curve', curve_type)
    if n_boot == 0:
        return result
    best = result['params'][UNMIX_PARAM_COLUMNS].to_numpy()
    K = result['n_components']
    n = len(x)
    n_keep = max(int(round(n * proportion)), 3 * K + 3)

    # forward the same fit settings (e.g. dp_bounds, skew_bounds) to every
    # replicate so it runs under the identical constraints as the main fit.
    # 'weights' is excluded: each replicate recomputes the spectrum from a
    # random subset of the curve, so per-point weights of the full spectrum
    # cannot align with the shorter resampled spectrum.
    replicate_kwargs = {k: v for k, v in kwargs.items() if k != 'weights'}

    tracked = ['contribution', 'proportion', 'location', 'dp', 'skew',
               'sd_log', 'B_mean_mT', 'B_median_mT', 'B_peak_mT']
    samples = {name: [] for name in tracked}
    x_grid = np.linspace(x_mid.min(), x_mid.max(), n_grid)
    total_curves, comp_curves = [], []
    n_success = 0
    for _ in range(n_boot):
        # (1) recompute the spectrum from a 95% subset of the curve, w/o replacement
        idx = np.sort(rng.choice(n, size=n_keep, replace=False))
        x_mid_b, spectrum_b = coercivity_spectrum_from_curve(x[idx], M[idx],
                                                             curve_type)
        # (2) restart from the best fit perturbed by ~2% Gaussian noise.
        # Note: the MAX UnMix R source intends this per parameter but passes
        # the whole parameter vector as the sd argument of rnorm(1, ...),
        # which silently uses only its first element, so there every
        # parameter is actually perturbed by 2% of component 1's location.
        # Here the algorithm is implemented as described in Maxbauer et al.
        # (2016) -- each parameter perturbed relative to its own magnitude --
        # rather than as that quirk executes.
        init = best.copy()
        init[:, 0] *= 1.0 + rng.normal(0.0, param_noise, K)   # contribution
        init[:, 1] *= 1.0 + rng.normal(0.0, param_noise, K)   # location
        init[:, 2] *= 1.0 + rng.normal(0.0, param_noise, K)   # dispersion
        if vary_skew:
            init[:, 3] += rng.normal(0.0, 5.0 * param_noise, K)  # skew jitter
        init[:, 0] = np.abs(init[:, 0])
        try:
            fit = unmix_coercivity_spectrum(
                x_mid_b, spectrum_b, vary_skew=vary_skew,
                initial_parameters=pd.DataFrame(init,
                                                columns=UNMIX_PARAM_COLUMNS),
                curve_type=curve_type, **replicate_kwargs)
        except (ValueError, RuntimeError):
            continue
        if not fit['success']:
            continue
        p = fit['params']
        for name in tracked:
            samples[name].append(p[name].to_numpy())
        arr = p[UNMIX_PARAM_COLUMNS].to_numpy()
        total_curves.append(coercivity_spectrum_model(x_grid, arr, curve_type))
        comp_curves.append(coercivity_spectrum_components(x_grid, arr,
                                                          curve_type))
        n_success += 1

    if n_success < max(10, n_boot // 10):
        raise RuntimeError(f'only {n_success} of {n_boot} MAX UnMix '
                           'replicates converged; check the fit or initial '
                           'parameters')

    param_summary = _summarize_component_samples(
        {name: np.array(vals) for name, vals in samples.items()}, K)
    curves = _percentile_curve_bands(x_grid, total_curves, comp_curves)
    result['bootstrap'] = {
        'method': 'maxunmix',
        'n_boot': n_boot,
        'n_success': n_success,
        'resample': 'maxunmix: 95% subsample without replacement '
                    '+ 2% restart-parameter perturbation',
        'proportion': proportion,
        'param_noise': param_noise,
        'param_summary': param_summary,
        'param_samples': {name: np.array(vals)
                          for name, vals in samples.items()},
        'curves': curves,
    }
    return result


UNMIXING_METHODS = {
    'spectrum': _unmix_method_spectrum,
    'curve': _unmix_method_curve,
    'maxunmix': _unmix_method_maxunmix,
}


def register_unmixing_method(name, function):
    """
    Register a custom coercivity unmixing method.

    Registered methods become available through unmix_coercivity and
    unmix_backfield_experiments alongside the built-in 'spectrum', 'curve',
    and 'maxunmix' methods. The function must accept
    (x, magnetization, n_components=None, initial_parameters=None,
    curve_type='backfield', vary_skew=True, **kwargs) and return the
    standardized result dictionary (see unmix_coercivity_spectrum); the
    component model helpers (skewnormal_pdf, coercivity_spectrum_model,
    coercivity_curve_model, ...) can be reused when implementing new
    methods.

    Parameters
    ----------
    name : str
        Name under which the method is registered.
    function : callable
        The method implementation.

    Returns
    -------
    None
    """
    if not callable(function):
        raise TypeError('function must be callable')
    UNMIXING_METHODS[name] = function


def unmix_coercivity(x, magnetization, method=DEFAULT_UNMIX_METHOD,
                     n_components=None, initial_parameters=None,
                     curve_type='backfield',
                     vary_skew=DEFAULT_UNMIX_VARY_SKEW, **kwargs):
    """
    Unmix a remanence curve into coercivity components with a named method.

    This is the common entry point to the unmixing approaches implemented
    in rockmagpy (and to any user-registered methods; see
    register_unmixing_method). All methods take the measured remanence
    curve -- not a precomputed derivative -- and share the same skew-normal
    component parameterization, so their results are directly comparable.

    Built-in methods:

    - 'spectrum': fits the finite-difference coercivity spectrum
      dM/dlog10(B) with skew-normal components (Kruiver et al., 2001;
      Egli, 2003 lineage). Point estimates only; combine with
      unmixing_bootstrap for uncertainties.
    - 'curve': fits the measured curve directly with cumulative
      (CDF) components, avoiding numerical differentiation entirely.
    - 'maxunmix': the 'spectrum' fit plus the MAX UnMix resampling
      uncertainty scheme (Maxbauer et al., 2016): 95% case resampling with
      2% noise, 100 replicates by default.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT), e.g. 'log_dc_field' from
        process_backfield_data.
    magnetization : array-like
        Remanence curve values at x (e.g. 'magn_mass_shift').
    method : str
        Name of a registered unmixing method (default 'spectrum').
    n_components : int, optional
        Number of components (required if initial_parameters is None).
    initial_parameters : pandas.DataFrame, optional
        Initial guesses with columns 'contribution', 'location', 'dp',
        'skew'; automatic estimates are used when omitted.
    curve_type : str
        'backfield' or 'acquisition'.
    vary_skew : bool
        Whether skew parameters vary during fitting.
    **kwargs
        Passed through to the method implementation (e.g. n_boot,
        proportion, param_noise for 'maxunmix'; fit_offset for 'curve';
        dp_bounds, skew_bounds for the spectrum-based methods; space,
        priors, likelihood, ar1, nlive, random_seed and the other
        arguments of unmix_coercivity_bayes for 'bayes').

    Returns
    -------
    dict
        Standardized result dictionary (see unmix_coercivity_spectrum).
    """
    if method not in UNMIXING_METHODS:
        raise ValueError(f"unknown unmixing method '{method}'; available: "
                         f'{sorted(UNMIXING_METHODS)}')
    return UNMIXING_METHODS[method](x, magnetization,
                                    n_components=n_components,
                                    initial_parameters=initial_parameters,
                                    curve_type=curve_type,
                                    vary_skew=vary_skew, **kwargs)


def compare_unmixing_models(results):
    """
    Compare unmixing fits with different numbers of components.

    Builds a comparison table with information criteria and sequential
    F-tests. All results must be fits of the same data with the same
    method ('spectrum' or 'curve'); AIC/BIC values are only meaningful
    relative to one another under that condition. The F-test compares each
    model to the previous (simpler) one; a small p-value indicates the
    additional component produces a statistically significant improvement.
    As emphasized by Maxbauer et al. (2016) and Egli (2003), statistical
    significance alone should not decide the number of components --
    independent knowledge of the likely magnetic mineralogy should inform
    the choice.

    Parameters
    ----------
    results : list of dict
        Result dictionaries from unmix_coercivity_spectrum or
        unmix_backfield_curve, typically with increasing n_components.

    Returns
    -------
    pandas.DataFrame
        One row per model with n_components, n_params, rss, r_squared,
        aic, bic, delta_aic, delta_bic, F, and p_value columns.
    """
    from scipy.stats import f as f_distribution
    if len(results) == 0:
        raise ValueError('results list is empty')
    methods = {r['method'] for r in results}
    lengths = {len(r['x']) for r in results}
    if len(methods) > 1 or len(lengths) > 1:
        raise ValueError('all results must fit the same data with the same '
                         'method for a meaningful comparison')
    ordered = sorted(results, key=lambda r: r['stats']['n_params'])
    rows = []
    for i, r in enumerate(ordered):
        s = r['stats']
        row = {
            'n_components': r['n_components'],
            'n_params': s['n_params'],
            'rss': s['rss'],
            'r_squared': s['r_squared'],
            'aic': s['aic'],
            'bic': s['bic'],
            'F': np.nan,
            'p_value': np.nan,
        }
        if i > 0:
            s0 = ordered[i - 1]['stats']
            dp_extra = s['n_params'] - s0['n_params']
            if dp_extra > 0 and s['dof'] > 0 and s['rss'] > 0:
                F = ((s0['rss'] - s['rss']) / dp_extra) / (s['rss'] / s['dof'])
                row['F'] = F
                row['p_value'] = float(f_distribution.sf(F, dp_extra,
                                                         s['dof']))
        rows.append(row)
    table = pd.DataFrame(rows)
    table['delta_aic'] = table['aic'] - table['aic'].min()
    table['delta_bic'] = table['bic'] - table['bic'].min()
    return table


def estimate_measurement_noise(x, magnetization, curve_type='backfield'):
    """
    Robustly estimate the measurement noise of a remanence curve.

    Suppresses the smooth signal and returns a robust standard deviation of
    the residual scatter, without any smoothing or model fitting. This
    provides the noise scale needed to judge when an unmixing model fits "to
    within the measurement noise" (see select_n_components).

    For each interior point the smooth signal is removed by comparing the
    point to the value predicted for it by cubic interpolation through its
    four nearest neighbours (two on each side) at their actual field
    positions; the residual is scaled by the standard deviation that
    combination would have under white noise, and a robust (median-absolute)
    scale is taken. Because the interpolation is exact for any polynomial of
    degree <= 3, this removes not just the local slope but the curvature of
    the sigmoidal curve, so the estimator is little biased even on the coarse
    and non-uniform (typically log-spaced) field grids of backfield/IRM
    measurements -- unlike a plain second difference, which cancels only a
    linear trend and inflates the noise where the curve bends.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT); the data are sorted by x internally.
    magnetization : array-like
        Remanence curve values at x.
    curve_type : str
        Unused; accepted for signature consistency with the unmixing
        functions.

    Returns
    -------
    float
        Estimated measurement noise standard deviation in magnetization
        units.
    """
    x = np.asarray(x, dtype=float)
    M = np.asarray(magnetization, dtype=float)
    order = np.argsort(x)
    x, M = x[order], M[order]
    if len(M) < 5:
        return float(np.std(M))
    # predict each interior point by cubic interpolation through its four
    # neighbours (i-2, i-1, i+1, i+2) at their true positions; the residual
    # cancels any signal up to a local cubic, so both slope and curvature of
    # the smooth curve are removed for arbitrary spacing
    c = np.arange(2, len(x) - 2)
    x0 = x[c]
    xa, xb, xc, xd = x[c - 2], x[c - 1], x[c + 1], x[c + 2]
    Ma, Mb, Mc, Md = M[c - 2], M[c - 1], M[c + 1], M[c + 2]

    def lagrange(xi, xj, xk, xl):
        # weight of the point at xi in the cubic interpolant evaluated at x0
        return ((x0 - xj) * (x0 - xk) * (x0 - xl)
                / ((xi - xj) * (xi - xk) * (xi - xl)))

    with np.errstate(divide='ignore', invalid='ignore'):
        La = lagrange(xa, xb, xc, xd)
        Lb = lagrange(xb, xa, xc, xd)
        Lc = lagrange(xc, xa, xb, xd)
        Ld = lagrange(xd, xa, xb, xc)
        residual = M[c] - (La * Ma + Lb * Mb + Lc * Mc + Ld * Md)
        # under white noise var(residual) = sigma^2 (1 + La^2 + Lb^2 + ...)
        scale = np.sqrt(1.0 + La ** 2 + Lb ** 2 + Lc ** 2 + Ld ** 2)
        normalized = np.abs(residual / scale)
    normalized = normalized[np.isfinite(normalized)]
    if normalized.size == 0:
        return float(np.std(M))
    return float(1.482602 * np.median(normalized))


def select_n_components(x, magnetization, method=DEFAULT_UNMIX_METHOD,
                        min_components=1,
                        max_components=4, criterion='parsimony',
                        min_improvement=0.02, noise_level=None,
                        reduced_chi2_target=None, curve_type='backfield',
                        vary_skew=DEFAULT_UNMIX_VARY_SKEW, verbose=False,
                        alpha=0.05, chi2_quantile=0.95,
                        **kwargs):
    """
    Choose the number of coercivity components by a parsimony rule.

    Fits models with a range of component counts and selects the simplest
    one that adequately describes the data. This is deliberately different
    from minimizing an information criterion or maximizing the Bayesian
    evidence: with high-resolution, low-noise curves those measures tend to
    keep favoring more components indefinitely, because a real coercivity
    distribution is never exactly log-Gaussian and each added component
    removes a little more systematic misfit. Following the parsimony
    principle emphasized by Egli (2003) and Heslop (2015), an extra
    component is accepted only when it produces a large enough improvement,
    so a simpler adequate model is preferred.

    Two selection criteria are provided:

    - 'parsimony' (default): an added component is retained only if it
      both reduces the residual sum of squares by at least
      `min_improvement` times the baseline (single-component) residual and
      reduces it by more than fitting noise would: the extra-sum-of-squares
      F-test of the added parameters against the larger model's residual
      variance must reject at level `alpha`. The first condition stops the
      count where further components remove only a small part of a
      systematic misfit (high-resolution, low-noise curves); the second
      stops it where the improvement is what any added component gains on
      noise alone (on a curve of n points, the three parameters of a
      symmetric component remove about 3/(n - 3) of the residual on pure
      noise, which exceeds a 2 % threshold below about 150 points). On
      spectrum-space fits the finite-difference residuals are correlated,
      so the F-test is approximate there.
    - 'chi2': the simplest model whose residual is consistent with the
      measurement noise: its chi-square (rss / `noise_level`**2, the noise
      estimated with estimate_measurement_noise if not given) is at or
      below the `chi2_quantile` quantile of the chi-square distribution
      with the model's degrees of freedom (or, when `reduced_chi2_target`
      is given, its reduced chi-square is at or below that value). When no
      model reaches it, the misfit is systematic rather than noise, no
      count is supported by this criterion, and the smallest count is
      returned with a warning. The noise estimator
      is spacing-aware and unbiased on the coarse, log-spaced field grids of
      backfield/IRM data, but 'chi2' remains the less robust criterion: like
      the information criteria and the Bayesian evidence it tends to
      over-select on high-resolution, low-noise curves (once the noise is
      not over-estimated, any small departure of the data from a log-Gaussian
      pushes the reduced chi-square of a real-count model just above one), and
      it is sensitive to the residual scatter of the noise estimate. Prefer
      'parsimony', or supply a trusted `noise_level` and a `reduced_chi2_target`
      slightly above 1, when using it. For spectrum-space methods ('spectrum',
      'maxunmix', or a Bayesian fit with space='spectrum') the residuals and
      hence the noise are in dM/dlog10(B) units, so the noise is estimated on
      the finite-difference spectrum rather than the measured curve; that
      spectrum noise is mildly correlated, which the estimator does not model,
      making the spectrum-space chi2 more approximate still.

    In all cases the returned table reports the fit statistics, the
    fractional RSS improvement per added component, and (when a noise level
    is available) the reduced chi-square, so the selection can be inspected
    and overridden.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    magnetization : array-like
        Remanence curve values at x.
    method : str
        Registered unmixing method used for each fit (default
        DEFAULT_UNMIX_METHOD, i.e. 'spectrum').
    min_components, max_components : int
        Range of component counts to consider.
    criterion : str
        'parsimony' or 'chi2'.
    min_improvement : float
        For 'parsimony': minimum fraction of the baseline residual an added
        component must explain to be retained (default 0.02).
    noise_level : float, optional
        Measurement noise standard deviation for 'chi2'; estimated from the
        data if not given.
    reduced_chi2_target : float, optional
        For 'chi2': a fixed reduced chi-square at or below which a model is
        considered adequate. Default None: the `chi2_quantile` quantile of
        the chi-square distribution of each model's degrees of freedom.
    curve_type : str
        'backfield' or 'acquisition'.
    vary_skew : bool
        Whether skew varies during fitting.
    verbose : bool
        Print the selection outcome.
    alpha : float
        For 'parsimony': significance level of the F-test an added
        component must pass (default 0.05).
    chi2_quantile : float
        For 'chi2': quantile of the chi-square distribution that a model's
        chi-square must not exceed (default 0.95).
    **kwargs
        Passed to the unmixing method.

    Returns
    -------
    tuple
        (selected_n, table, results) where selected_n is the chosen number
        of components, table is a DataFrame of per-model statistics
        (including the fractional improvement, the F statistic and p-value
        of each added component, the reduced chi-square and the limit it is
        compared with, and a boolean 'selected' column), and results maps
        component count -> result dictionary.
    """
    from scipy.stats import chi2 as chi2_distribution
    assert criterion in ('parsimony', 'chi2'), \
        "criterion must be 'parsimony' or 'chi2'"
    if method not in UNMIXING_METHODS:
        raise ValueError(f"unknown unmixing method '{method}'; available: "
                         f'{sorted(UNMIXING_METHODS)}')
    counts = list(range(min_components, max_components + 1))
    if len(counts) == 0:
        raise ValueError('max_components must be >= min_components')

    # The chi2 adequacy test compares the fit residual sum of squares to the
    # noise level, so the noise must be estimated in the SAME data space the
    # residuals live in. Spectrum-space methods ('spectrum', 'maxunmix', and
    # Bayesian fits with space='spectrum') fit dM/dlog10(B), not the measured
    # curve, so their rss is in spectrum units; estimating the noise on the
    # measured curve instead would mix units and inflate reduced_chi2 by the
    # (large) finite-difference amplification factor, defeating the criterion.
    # The spacing-aware estimator applied to the finite-difference spectrum
    # returns the spectrum-space noise scale directly, accounting for the
    # non-uniform log-grid spacing. (The finite-difference spectrum noise is
    # mildly correlated, which this white-noise estimator does not model, so
    # the spectrum-space chi2 is approximate -- consistent with chi2 being the
    # less robust criterion; see the note below.)
    fits_spectrum = (method in ('spectrum', 'maxunmix')
                     or (method == 'bayes' and kwargs.get('space') == 'spectrum'))
    if noise_level is None:
        if fits_spectrum:
            noise_x, noise_y = coercivity_spectrum_from_curve(
                x, magnetization, curve_type)
        else:
            noise_x, noise_y = x, magnetization
        noise_level = estimate_measurement_noise(noise_x, noise_y, curve_type)

    # trial fits only need the point fit: for method='maxunmix' suppress the
    # per-count resampling (n_boot=0), whose uncertainty output plays no role
    # in the selection; the selected count is re-fit with the requested
    # resampling after the selection below
    trial_kwargs = dict(kwargs)
    if method == 'maxunmix':
        trial_kwargs['n_boot'] = 0

    results = {}
    rows = []
    for K in counts:
        result = unmix_coercivity(x, magnetization, method=method,
                                  n_components=K, curve_type=curve_type,
                                  vary_skew=vary_skew, **trial_kwargs)
        results[K] = result
        stats = result['stats']
        rows.append({
            'n_components': K,
            'n_params': stats['n_params'],
            'rss': stats['rss'],
            'r_squared': stats['r_squared'],
            'aic': stats['aic'],
            'bic': stats['bic'],
            'dof': stats['dof'],
            'reduced_chi2': (stats['rss'] / (noise_level ** 2 * stats['dof'])
                             if stats['dof'] > 0 else np.nan),
            'reduced_chi2_limit': (
                reduced_chi2_target if reduced_chi2_target is not None
                else (chi2_distribution.ppf(chi2_quantile, stats['dof']) / stats['dof']
                      if stats['dof'] > 0 else np.nan)),
        })
    table = pd.DataFrame(rows)

    baseline_rss = table['rss'].iloc[0]
    improvement = [np.nan]
    F_values = [np.nan]
    p_values = [np.nan]
    for i in range(1, len(table)):
        previous, current = table.iloc[i - 1], table.iloc[i]
        improvement.append((previous['rss'] - current['rss'])
                           / baseline_rss if baseline_rss > 0 else np.nan)
        added = current['n_params'] - previous['n_params']
        if added > 0 and current['dof'] > 0 and current['rss'] > 0:
            F = ((previous['rss'] - current['rss']) / added) / (current['rss'] / current['dof'])
            F_values.append(float(F))
            p_values.append(float(f_distribution.sf(F, added, current['dof'])))
        else:
            F_values.append(np.nan)
            p_values.append(np.nan)
    table['rss_improvement_fraction'] = improvement
    table['F'] = F_values
    table['p_value'] = p_values

    if criterion == 'parsimony':
        selected = counts[0]
        for i in range(1, len(table)):
            if (table['rss_improvement_fraction'].iloc[i] >= min_improvement
                    and table['p_value'].iloc[i] < alpha):
                selected = counts[i]
            else:
                break
    else:  # chi2 adequacy
        adequate = table[table['reduced_chi2'] <= table['reduced_chi2_limit']]
        if len(adequate):
            selected = int(adequate['n_components'].iloc[0])
        else:
            selected = counts[0]
            warnings.warn(
                f'no model with {counts[0]} to {counts[-1]} components fits to within the '
                f'noise level ({noise_level:.3g}): the misfit is systematic, so the chi2 '
                f'criterion supports no count and the smallest, {selected}, is returned; '
                "use criterion='parsimony'", RuntimeWarning, stacklevel=2)

    table['selected'] = table['n_components'] == selected
    if method == 'maxunmix' and kwargs.get('n_boot', 100) != 0:
        # restore the full MAX UnMix resampling uncertainty for the selected
        # count only
        results[selected] = unmix_coercivity(
            x, magnetization, method=method,
            initial_parameters=results[selected]['params'][
                UNMIX_PARAM_COLUMNS],
            curve_type=curve_type, vary_skew=vary_skew, **kwargs)
    if verbose:
        print(f"selected {selected} component(s) by '{criterion}' criterion "
              f'(noise ~ {noise_level:.3g})')
    return selected, table, results


def unmixing_bootstrap(result, n_boot=500, resample='cases', proportion=1.0,
                       noise_level=None, random_seed=None, n_grid=200,
                       verbose=False):
    """
    Bootstrap uncertainty estimation for an unmixing result.

    Repeatedly refits the model to resampled data, starting each fit from
    the best-fit parameters, and summarizes the distributions of parameters
    and model curves. Two resampling schemes are available:

    - 'cases': data points are drawn with replacement ('proportion'
      controls the resample size relative to the data). With
      proportion=0.95 and noise_level=0.02 this emulates the resampling
      scheme of the MAX UnMix program (Maxbauer et al., 2016).
    - 'residuals': the best-fit curve is perturbed with resampled fit
      residuals, preserving the field spacing of the original data.

    Bootstrap distributions capture the full nonlinearity of the model and
    are generally more trustworthy than the linearized standard errors in
    the 'params' table, especially for strongly overlapping components.

    Resampling applies to the measurements. For a fit in spectrum space
    the finite-difference spectrum is not the measurement: differencing
    makes the errors of neighbouring spectrum values anti-correlated, and
    resampling spectrum values (or spectrum residuals) as if independent
    gives intervals that are several times too wide (coverage of a nominal
    95 % interval near 100 %, widths 1-15 times the true spread). When the
    result carries the curve it was derived from ('curve', which
    unmix_coercivity(method='spectrum') stores), the curve is resampled
    instead -- its points ('cases', with repeated fields averaged) or its
    residuals about the integrated model ('residuals') -- and each replicate
    is differenced into a spectrum before it is refit. 'residuals' then
    reproduces the sampling spread of the spectrum fit; 'cases' remains
    too wide in spectrum space (about four times the sampling spread in a
    synthetic test), because resampling with replacement thins the curve
    that is differenced. A spectrum result without its curve is resampled
    in spectrum space with a warning. Curve-space fits (method='curve')
    resample the measurements directly and are the better-founded choice
    for uncertainties.

    Parameters
    ----------
    result : dict
        Result from unmix_coercivity_spectrum or unmix_backfield_curve.
    n_boot : int
        Number of bootstrap replicates (default 500).
    resample : str
        'cases' or 'residuals'.
    proportion : float
        Fraction of the data resampled per replicate for 'cases' (default 1).
    noise_level : float, optional
        If given, multiplicative Gaussian noise with this relative standard
        deviation is added to each resampled dataset (MAX UnMix uses 0.02).
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducibility.
    n_grid : int
        Number of grid points for the model-curve confidence bands.
    verbose : bool
        Print a progress summary.

    Returns
    -------
    dict
        A copy of the input result with an added 'bootstrap' entry
        containing 'param_summary' (per-component mean/std/percentiles for
        each parameter and derived quantity), 'curves' (percentile bands of
        the total and per-component model on 'x_grid'), 'n_success', and
        'param_samples' (the raw bootstrap parameter arrays).
    """
    assert resample in ('cases', 'residuals'), \
        "resample must be 'cases' or 'residuals'"
    assert 0 < proportion <= 1, 'proportion must be in (0, 1]'
    rng = _resolve_rng(random_seed)

    method = result['method']
    if method == 'bayes':
        raise ValueError(
            "unmixing_bootstrap does not apply to Bayesian results, which "
            "already carry full posterior uncertainty in "
            "result['bayes']['param_summary'] (credible intervals). To "
            "bootstrap a least-squares fit, pass a 'curve', 'spectrum', or "
            "'maxunmix' result instead.")
    # dispatch the refit on the stored fitting space, not the method name:
    # 'spectrum' and 'maxunmix' both fit the derivative spectrum, so both
    # must be refit with the spectrum model (keying on method == 'spectrum'
    # alone sent maxunmix results through the cumulative-curve branch)
    fits_spectrum = _result_is_spectrum(result)
    x, y = result['x'], result['y']
    curve_type = result['curve_type']
    vary_skew = result['vary_skew']
    K = result['n_components']
    best = result['params'][UNMIX_PARAM_COLUMNS].copy().reset_index(drop=True)
    n = len(x)
    n_sample = max(int(n * proportion), 3 * K + 2)
    curve = result.get('curve') if fits_spectrum else None
    if fits_spectrum and curve is None:
        warnings.warn(
            'this spectrum-space result does not carry the curve it was derived from, so the '
            'finite-difference spectrum is resampled as if its values were independent, which '
            'overstates the uncertainty; refit with unmix_coercivity(method=\'spectrum\') or '
            'bootstrap a curve-space fit', RuntimeWarning, stacklevel=2)
    if curve is not None:
        order = np.argsort(curve['x'], kind='stable')
        x_curve = np.asarray(curve['x'], dtype=float)[order]
        y_curve = np.asarray(curve['y'], dtype=float)[order]
        model_curve = coercivity_curve_model(
            x_curve, best[UNMIX_PARAM_COLUMNS].to_numpy(), curve_type=curve_type)
        curve_offset = float(np.mean(y_curve - model_curve))
        curve_residuals = y_curve - model_curve - curve_offset
        n_curve = len(x_curve)
        n_curve_sample = max(int(n_curve * proportion), 3 * K + 3)

    x_grid = np.linspace(x.min(), x.max(), n_grid)
    tracked = ['contribution', 'proportion', 'location', 'dp', 'skew',
               'sd_log', 'B_mean_mT', 'B_median_mT', 'B_peak_mT']
    samples = {name: [] for name in tracked}
    total_curves = []
    comp_curves = []
    n_success = 0

    for _ in range(n_boot):
        if curve is not None:
            if resample == 'cases':
                idx = rng.choice(n_curve, size=n_curve_sample, replace=True)
                xc, yc = _dedupe_temperatures(x_curve[idx], y_curve[idx])
            else:
                xc = x_curve
                yc = model_curve + curve_offset + rng.choice(curve_residuals, size=n_curve,
                                                             replace=True)
            if noise_level is not None:
                yc = yc * (1.0 + rng.normal(0.0, noise_level, size=len(yc)))
            xb, yb = coercivity_spectrum_from_curve(xc, yc, curve_type)
        elif resample == 'cases':
            idx = rng.choice(n, size=n_sample, replace=True)
            xb, yb = x[idx], y[idx]
        else:
            perturbation = rng.choice(result['residuals'], size=n,
                                      replace=True)
            xb, yb = x, result['y_fit'] + perturbation
        if noise_level is not None and curve is None:
            yb = yb * (1.0 + rng.normal(0.0, noise_level, size=len(yb)))
        try:
            if fits_spectrum:
                fit = unmix_coercivity_spectrum(xb, yb,
                                                initial_parameters=best,
                                                vary_skew=vary_skew,
                                                curve_type=curve_type)
            else:
                fit = unmix_backfield_curve(xb, yb, initial_parameters=best,
                                            curve_type=curve_type,
                                            vary_skew=vary_skew)
        except (ValueError, RuntimeError):
            continue
        if not fit['success']:
            continue
        # components are sorted by mean coercivity within each fit, which
        # aligns replicate components with the reference ordering
        p = fit['params']
        for name in tracked:
            samples[name].append(p[name].to_numpy())
        arr = p[UNMIX_PARAM_COLUMNS].to_numpy()
        if fits_spectrum:
            total_curves.append(coercivity_spectrum_model(x_grid, arr,
                                                          curve_type))
            comp_curves.append(coercivity_spectrum_components(x_grid, arr,
                                                              curve_type))
        else:
            total_curves.append(coercivity_curve_model(
                x_grid, arr, offset=fit['offset'], curve_type=curve_type))
            comp_curves.append(coercivity_curve_components(
                x_grid, arr, curve_type=curve_type))
        n_success += 1

    if n_success < max(10, n_boot // 10):
        raise RuntimeError(f'only {n_success} of {n_boot} bootstrap '
                           'replicates converged; check the fit or initial '
                           'parameters')
    if verbose:
        print(f'{n_success}/{n_boot} bootstrap replicates converged')

    param_summary = _summarize_component_samples(
        {name: np.array(vals) for name, vals in samples.items()}, K)
    curves = _percentile_curve_bands(x_grid, total_curves, comp_curves)

    result_out = copy.deepcopy(result)
    result_out['bootstrap'] = {
        'n_boot': n_boot,
        'n_success': n_success,
        'resample': resample,
        'resampled_space': 'curve' if (curve is not None or not fits_spectrum) else 'spectrum',
        'proportion': proportion,
        'noise_level': noise_level,
        'param_summary': param_summary,
        'param_samples': {name: np.array(vals)
                          for name, vals in samples.items()},
        'curves': curves,
    }
    return result_out


def unmixing_multistart(x, magnetization, method=DEFAULT_UNMIX_METHOD,
                        n_components=2, n_starts=100,
                        vary_skew=DEFAULT_UNMIX_VARY_SKEW,
                        curve_type='backfield',
                        random_seed=None, location_tolerance=0.1,
                        proportion_tolerance=0.05, verbose=False,
                        min_proportion=0.01, noise_level=None, **kwargs):
    """
    Map the distinct unmixing solutions reachable from many initializations.

    Coercivity unmixing is a non-convex problem: fits started from
    different initial parameters can converge to different local minima
    that describe the data almost equally well. A single fit (and a
    bootstrap of it, which restarts every replicate from the best-fit
    values) is conditioned on one solution basin and therefore hides this
    non-uniqueness. This function launches the fit from n_starts dispersed
    random initializations (plus the automatic estimate), clusters the
    converged solutions, and reports each distinct solution with its fit
    statistics, making the degeneracy of the decomposition explicit.

    Fits that are not K-component solutions -- with a component whose mean
    coercivity lies outside the measured field range or whose proportion is
    below `min_proportion` -- are dropped before clustering and counted in
    'n_dropped'. Each solution is reported with its share of the retained
    fits ('hit_share') and with its excess residual over the best solution
    in units of the measurement noise variance ('delta_chi2', the residual
    sum of squares difference divided by the squared noise estimated with
    estimate_measurement_noise in the fitting space). A delta_chi2 of a few
    marks solutions the data cannot tell apart. Akaike weights are also
    reported, but they measure each misfit against the best fit's own
    residual, so when that residual is systematic -- the best fit's rms
    residual well above the noise, 'best_rms_to_noise' >> 1, as on
    real high-resolution curves -- they collapse to 1 for the best solution
    and are not a share of support.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    magnetization : array-like
        Remanence curve values at x (e.g. 'magn_mass_shift').
    method : str
        Registered unmixing method used for each fit (default
        DEFAULT_UNMIX_METHOD, i.e. 'spectrum').
    n_components : int
        Number of components (default 2).
    n_starts : int
        Number of random initializations (default 100).
    vary_skew : bool
        Whether skew varies during fitting; random starts draw skew from
        [-5, 5] when True.
    curve_type : str
        'backfield' or 'acquisition'.
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible starting points.
    location_tolerance : float
        Two solutions are considered the same when all component
        locations agree within this tolerance (log10 units, default 0.1)
        and all proportions agree within proportion_tolerance.
    proportion_tolerance : float
        Proportion agreement tolerance (default 0.05).
    verbose : bool
        Print a summary of the distinct solutions.
    min_proportion : float
        Fits with a component below this proportion are dropped (default
        0.01).
    noise_level : float, optional
        Measurement noise in the fitting space for 'delta_chi2'; estimated
        from the data if not given.
    **kwargs
        Passed through to the unmixing method.

    Returns
    -------
    dict
        The best (lowest RSS) result dictionary, augmented with a
        'multistart' entry containing 'solutions' (a DataFrame with one
        row per distinct solution: n_hits, hit_share, rss, delta_chi2,
        r_squared, aic, delta_aic, akaike_weight, and per-component
        B_mean_mT / sd_log / proportion columns), 'results' (the
        representative result dictionary for each solution, in the same
        order), 'n_starts', 'n_converged', 'n_dropped', 'noise_level' and
        'best_rms_to_noise'.
    """
    if method not in UNMIXING_METHODS:
        raise ValueError(f"unknown unmixing method '{method}'; available: "
                         f'{sorted(UNMIXING_METHODS)}')
    rng = _resolve_rng(random_seed)
    x = np.asarray(x, dtype=float)
    M = np.asarray(magnetization, dtype=float)
    x_mid, spectrum = coercivity_spectrum_from_curve(x, M, curve_type)
    # random starts share out the measured remanence (the spectrum area,
    # halved for a backfield curve) between the components
    total_remanence = (np.abs(trapezoid(spectrum, x_mid))
                       / _remanence_curve_factor(curve_type))
    K = n_components

    starting_tables = [None]  # None -> automatic estimation inside the method
    lo, hi = x.min() + 0.05, x.max() - 0.05
    for _ in range(n_starts):
        locations = np.sort(rng.uniform(lo, hi, size=K))
        dps = np.exp(rng.uniform(np.log(0.03), np.log(0.8), size=K))
        proportions = rng.dirichlet(np.ones(K))
        skews = rng.uniform(-5, 5, size=K) if vary_skew else np.zeros(K)
        starting_tables.append(pd.DataFrame({
            'contribution': proportions * total_remanence,
            'location': locations,
            'dp': dps,
            'skew': skews,
        }))

    # trial fits only need the point fit: for method='maxunmix' suppress the
    # per-trial resampling (n_boot=0) -- otherwise every trial runs the full
    # MAX UnMix bootstrap whose uncertainty output is discarded (only rss and
    # params feed the clustering) -- and re-run the winning solution once
    # with the requested resampling below
    trial_kwargs = dict(kwargs)
    if method == 'maxunmix':
        trial_kwargs['n_boot'] = 0

    fits = []
    for table in starting_tables:
        try:
            fit = unmix_coercivity(x, M, method=method,
                                   n_components=K if table is None else None,
                                   initial_parameters=table,
                                   curve_type=curve_type,
                                   vary_skew=vary_skew, **trial_kwargs)
        except (ValueError, RuntimeError):
            continue
        if fit['success'] and np.isfinite(fit['stats']['rss']):
            fits.append(fit)
    if not fits:
        raise RuntimeError('no multistart fits converged')
    n_converged = len(fits)

    # a fit with a component outside the measured field range or with a
    # negligible proportion is not a K-component solution
    def is_solution(fit):
        log_means = np.log10(fit['params']['B_mean_mT'].to_numpy())
        return (np.all((log_means >= x.min()) & (log_means <= x.max()))
                and np.all(fit['params']['proportion'].to_numpy() >= min_proportion))
    solutions_only = [fit for fit in fits if is_solution(fit)]
    if not solutions_only:
        raise RuntimeError(f'none of the {n_converged} converged fits has {K} components '
                           'within the measured field range')
    n_dropped = n_converged - len(solutions_only)
    fits = solutions_only

    fits_spectrum = _result_is_spectrum(fits[0])
    if noise_level is None:
        noise_x, noise_y = (coercivity_spectrum_from_curve(x, M, curve_type)
                            if fits_spectrum else (x, M))
        noise_level = estimate_measurement_noise(noise_x, noise_y, curve_type)

    # cluster converged fits into distinct solutions (best fit first)
    fits.sort(key=lambda f: f['stats']['rss'])
    clusters = []  # list of dicts: {'representative': fit, 'n_hits': int}
    for fit in fits:
        locations = fit['params']['location'].to_numpy()
        proportions = fit['params']['proportion'].to_numpy()
        for cluster in clusters:
            ref = cluster['representative']['params']
            same_location = np.all(np.abs(
                locations - ref['location'].to_numpy()) <= location_tolerance)
            same_proportion = np.all(np.abs(
                proportions - ref['proportion'].to_numpy())
                <= proportion_tolerance)
            if same_location and same_proportion:
                cluster['n_hits'] += 1
                break
        else:
            clusters.append({'representative': fit, 'n_hits': 1})

    aics = np.array([c['representative']['stats']['aic'] for c in clusters])
    delta_aic = aics - aics.min()
    with np.errstate(over='ignore'):
        weights = np.exp(-0.5 * delta_aic)
    weights = weights / weights.sum()

    rows = []
    for i, cluster in enumerate(clusters):
        fit = cluster['representative']
        row = {
            'solution': i + 1,
            'n_hits': cluster['n_hits'],
            'hit_share': cluster['n_hits'] / len(fits),
            'rss': fit['stats']['rss'],
            'delta_chi2': ((fit['stats']['rss'] - clusters[0]['representative']['stats']['rss'])
                           / noise_level ** 2 if noise_level > 0 else np.nan),
            'r_squared': fit['stats']['r_squared'],
            'aic': fit['stats']['aic'],
            'delta_aic': delta_aic[i],
            'akaike_weight': weights[i],
        }
        for comp_index, prow in fit['params'].iterrows():
            row[f'B_mean_mT_c{comp_index}'] = prow['B_mean_mT']
            row[f'sd_log_c{comp_index}'] = prow['sd_log']
            row[f'proportion_c{comp_index}'] = prow['proportion']
        rows.append(row)
    solutions = pd.DataFrame(rows).set_index('solution')

    best_rms = float(np.sqrt(np.mean(np.asarray(clusters[0]['representative']['residuals']) ** 2)))
    best_rms_to_noise = best_rms / noise_level if noise_level > 0 else np.nan
    if verbose:
        print(f'{n_converged}/{len(starting_tables)} fits converged; {n_dropped} '
              f'dropped (component outside the field range or below '
              f'{min_proportion:g}); {len(clusters)} distinct solution(s); best rms '
              f'residual {best_rms_to_noise:.2g} times the noise')

    best = copy.deepcopy(clusters[0]['representative'])
    if method == 'maxunmix' and kwargs.get('n_boot', 100) != 0:
        # restore the full MAX UnMix resampling uncertainty for the winning
        # solution only
        best = unmix_coercivity(
            x, M, method=method,
            initial_parameters=best['params'][UNMIX_PARAM_COLUMNS],
            curve_type=curve_type, vary_skew=vary_skew, **kwargs)
    best['multistart'] = {
        'solutions': solutions,
        'results': [c['representative'] for c in clusters],
        'n_starts': len(starting_tables),
        'n_converged': n_converged,
        'n_dropped': n_dropped,
        'noise_level': noise_level,
        'best_rms_to_noise': best_rms_to_noise,
        'method': method,
    }
    return best


# Bayesian unmixing via nested sampling
# ------------------------------------------------------------------------------------------------------------------

def _check_dynesty():
    try:
        import dynesty  # noqa: F401
    except ImportError:
        raise ImportError(
            'dynesty is required for Bayesian unmixing. '
            'Install it with: pip install dynesty')


def _ordered_uniform_transform(u, low, high):
    """
    Map unit-cube draws to ordered uniform order statistics on [low, high].

    Uses the standard recursive inverse-CDF construction so that the
    returned values are jointly distributed as the order statistics of K
    independent uniforms, which enforces component ordering (and thereby
    removes label switching) without distorting the prior.
    """
    K = len(u)
    ordered = np.empty(K)
    upper = 1.0
    for k in range(K - 1, -1, -1):
        upper = upper * u[k] ** (1.0 / (k + 1))
        ordered[k] = upper
    return low + (high - low) * ordered


def _ordered_mean_locations(u, dp, skew, low, high):
    """
    Default Bayesian-unmixing location prior: components ordered by mean.

    Maps unit-cube draws to component MEAN coercivities (log10 mT) that are
    ordered uniform order statistics on [low, high], and returns the
    skew-normal location parameters that give those means for the sampled
    dispersions and skews (location = mean - dp * delta * sqrt(2/pi), with
    delta = skew / sqrt(1 + skew**2)). Ordering the means rather than the
    locations keeps component 1 the lower-coercivity component whatever the
    skews: a strongly skewed component's mean can lie far from its location,
    so ordered locations do not guarantee ordered means. For symmetric
    components (skew = 0) mean and location coincide and this is the
    ordered-location prior.

    Parameters
    ----------
    u : array-like
        Unit-cube draws, one per component.
    dp, skew : array-like
        Sampled dispersions and skews, one per component.
    low, high : float
        Range of the mean coercivity (log10 mT).

    Returns
    -------
    numpy.ndarray
        Location parameters, one per component.
    """
    skew = np.asarray(skew, dtype=float)
    delta = skew / np.sqrt(1.0 + skew ** 2)
    shift = np.asarray(dp, dtype=float) * delta * np.sqrt(2.0 / np.pi)
    return _ordered_uniform_transform(u, low, high) - shift


def _prior_binding_table(entries, edge=0.02, threshold=0.1):
    """
    Fraction of posterior draws lying against the bounds of their priors.

    A posterior piled against a prior bound means the data favor values
    beyond the window, so the result there reflects the window as much as
    the data. Each draw is located in the coordinate in which its prior is
    uniform (log10 for log-uniform priors), and the fractions of draws
    within `edge` (a fraction of the window width) of the lower and upper
    bounds are tabulated. Under a posterior that is flat across the window
    each fraction would be about `edge`.

    Parameters
    ----------
    entries : list of tuple
        (parameter, component, draws, low, high, log_uniform) for each
        bounded parameter; component is an int or None.
    edge : float
        Width of the edge zone as a fraction of the window width.
    threshold : float
        Fraction of draws in an edge zone above which the bound is flagged
        as binding.

    Returns
    -------
    pandas.DataFrame
        One row per parameter and component with the window, the
        fractions of draws at each edge, and a 'binding' flag.
    """
    rows = []
    for parameter, component, draws, low, high, log_uniform in entries:
        draws = np.asarray(draws, dtype=float)
        if log_uniform:
            draws, lo_t, hi_t = np.log10(draws), np.log10(low), np.log10(high)
        else:
            lo_t, hi_t = low, high
        width = hi_t - lo_t
        frac_low = float(np.mean(draws < lo_t + edge * width))
        frac_high = float(np.mean(draws > hi_t - edge * width))
        rows.append({'parameter': parameter, 'component': component,
                     'low': low, 'high': high, 'frac_at_low': frac_low,
                     'frac_at_high': frac_high,
                     'binding': max(frac_low, frac_high) > threshold})
    return pd.DataFrame(rows)


def _residual_loglike(residual, scale, rho=0.0, nu=None, gap_ratio=None):
    """
    Log-likelihood of model residuals under the Bayesian unmixing noise models.

    The residuals, ordered by field, are modeled as a stationary first-order
    autoregressive sequence. For evenly spaced points this is the AR(1)
    process r_i = rho * r_(i-1) + e_i; for uneven spacing, the correlation
    between neighbors decays with their separation, rho_i = rho**g_i, where
    g_i (`gap_ratio`) is the field gap between points i-1 and i relative to
    a reference gap (an Ornstein-Uhlenbeck process sampled at the measured
    fields). The standardized innovations are independent Gaussian
    (nu=None) or Student-t (nu degrees of freedom). rho = 0 gives
    independent residuals, and rho = 0 with nu = None is the i.i.d.
    Gaussian likelihood. The first residual is drawn from the stationary
    distribution, so the Gaussian likelihood is exact; with Student-t
    innovations it is the standard autoregressive approximation.

    Parameters
    ----------
    residual : numpy.ndarray
        Model minus data, ordered by field.
    scale : float
        Innovation scale at the reference spacing (the innovation standard
        deviation in the Gaussian case). The marginal standard deviation of
        Gaussian residuals is scale / sqrt(1 - rho**2).
    rho : float
        Lag-1 autoregressive coefficient at the reference spacing,
        |rho| < 1. For negative rho the neighbor correlation is
        -|rho|**g_i.
    nu : float or None
        Student-t degrees of freedom; None for Gaussian innovations.
    gap_ratio : numpy.ndarray, optional
        Length n - 1: the gap between consecutive points divided by the
        reference gap. None means even spacing (all ones).

    Returns
    -------
    float
        Log-likelihood.
    """
    n = len(residual)
    root = np.sqrt(1.0 - rho * rho)
    if gap_ratio is None or rho == 0.0:
        rho_i = np.full(n - 1, rho)
    else:
        rho_i = np.sign(rho) * np.abs(rho) ** gap_ratio
    root_i = np.sqrt(np.maximum(1.0 - rho_i * rho_i, 1e-300))
    # standardized innovations: the conditional residual given its
    # predecessor, divided by its conditional scale, scale * root_i / root
    z = np.empty(n)
    z[0] = root * residual[0] / scale
    z[1:] = (residual[1:] - rho_i * residual[:-1]) * root / (scale * root_i)
    if nu is None:
        log_density = -0.5 * float(z @ z) - 0.5 * n * np.log(2.0 * np.pi)
    else:
        log_density = (n * (gammaln(0.5 * (nu + 1.0)) - gammaln(0.5 * nu)
                            - 0.5 * np.log(nu * np.pi))
                       - 0.5 * (nu + 1.0) * float(np.sum(np.log1p(z * z / nu))))
    # Jacobian of the residual -> standardized-innovation transform
    return (log_density - n * np.log(scale) + n * np.log(root)
            - float(np.sum(np.log(root_i))))


def unmix_coercivity_bayes(x, magnetization, n_components=2,
                           curve_type='backfield', space='curve',
                           vary_skew=False,
                           fit_offset=True, priors=None,
                           likelihood='gaussian', ar1=None, nlive=250,
                           dlogz=0.1, sample='rslice', random_seed=None,
                           n_grid=200, n_posterior_curves=300,
                           verbose=False):
    """
    Bayesian coercivity unmixing by nested sampling (requires dynesty).

    The remanence data are modeled as a sum of skew-normal components plus
    noise, and the posterior distribution of the component parameters is
    sampled with static nested sampling (Skilling, 2006) as implemented in
    dynesty (Speagle, 2020). Nested sampling also returns the Bayesian
    evidence (logz), which can be compared between runs on the same data
    that differ in the number of components or the noise model. The fit
    can be performed in either of two data spaces (see `space`):

    - space='curve' (default): the measured curve M(B) is fit directly with
      cumulative skew-normal components plus a constant offset, with no
      numerical differentiation.
    - space='spectrum': the finite-difference coercivity spectrum
      dM/dlog10(B) is fit with skew-normal densities (no offset), as in the
      least-squares spectrum and MAX UnMix fits. Fitting the derivative
      weights each field step by the local slope of the curve, so the fit
      responds to the shape of the coercivity peaks. Differencing also turns
      a single anomalous measurement into a pair of large spectrum
      residuals.

    The component parameterization (contribution=component remanence,
    location, dp, skew) is identical in both spaces, so their results are
    directly comparable. When the two spaces give different components, the
    component shapes are likely not describing the data well, and the
    component parameters then depend on the fitting choices.

    Choosing a noise model. The noise is described by `likelihood` and
    `ar1`, and its scale (and rho and nu, when used) are sampled along with
    the components.

    - ar1 models the residuals, ordered by field, as a first-order
      autoregressive (AR(1)) sequence: each residual is rho times its
      predecessor plus an independent innovation, with rho sampled. On
      high-resolution curves the measurement-space residuals are commonly
      smooth and strongly correlated between adjacent fields (rho of about
      0.9 to 0.99), whether from slow instrumental drift, systematic errors
      in the applied field, or misfit of the component shapes. An
      independent-noise likelihood counts such residuals as independent
      information, so its posterior concentrates on a single decomposition
      with credible intervals that are too narrow. AR(1) prevents that; it
      does not correct for component shapes that do not describe the data.
      The correlation between neighbors decays with their separation in
      log10(B) (rho applies at the median spacing), so unevenly spaced
      field steps are handled. ar1=None (default) uses AR(1) in measurement
      space and independent residuals in spectrum space, where
      differencing already removes most of the correlation: with rho near
      1, an AR(1) fit to the curve is close to an independent-noise fit to
      the spectrum.
    - likelihood='student_t' uses heavy-tailed (Student-t) residuals with
      sampled degrees of freedom nu (small nu: heavy tails; large nu:
      approaching Gaussian), so that a few anomalous measurements widen the
      tails of the noise distribution rather than inflating the noise
      scale for every point. It is useful when a few points are far from
      the rest, as differencing produces in spectrum space.
    - The two combine (Student-t innovations of an AR(1) sequence).
      Comparing logz between runs that differ only in the noise model
      indicates which the data support.

    Interpreting the posterior. The posterior describes the component
    decompositions consistent with the data under the chosen number of
    components, noise model, and priors, and credible intervals are
    conditional on all three. Where overlapping components trade off, the
    posterior is wide, correlated, or multimodal. However, with an
    independent-noise likelihood on low-noise data, alternative
    decompositions that differ only by small systematic misfit are
    strongly distinguished by the likelihood, and the posterior can be as
    narrow as a bootstrap about a single solution; compare
    unmixing_multistart. The evidence likewise keeps rewarding additional
    components when the residuals are dominated by systematic misfit, and
    it depends on the widths of the prior windows, so a parsimony
    criterion (select_n_components) and the expected mineralogy remain
    important when choosing the number of components. Informative priors
    (e.g. from mineral_priors) select among alternative decompositions;
    check bayes['prior_binding'] (and the warning issued when a window is
    binding) to see whether the posterior is piled against a window edge,
    in which case the result reflects the window as much as the data.

    Under the default priors, component mean coercivities are sampled as
    ordered order statistics, which fixes the component labels (component 1
    is the lower-coercivity component in every draw) without distorting the
    prior; each location parameter is derived from its sampled mean, dp,
    and skew. Default priors are weakly informative (mean coercivities
    uniform across the measured field range, equal to the locations for
    symmetric components; dispersions log-uniform on [0.02, 1.0] decades;
    contributions uniform up to ~3x the data range for an acquisition curve
    and ~1.5x for a backfield curve, which is the same bound on the modeled
    curve change); mineralogical knowledge can be injected through the
    priors argument.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT).
    magnetization : array-like
        Remanence curve values at x (e.g. 'magn_mass_shift').
    n_components : int
        Number of components (default 2).
    curve_type : str
        'backfield' or 'acquisition'.
    space : str
        'curve' (fit the measured curve, default) or 'spectrum' (fit the
        finite-difference dM/dlog10(B) spectrum). See the summary above for
        the trade-offs; with space='spectrum' the offset is not used.
    vary_skew : bool
        Sample component skew (uniform prior on [-10, 10]); default False
        (symmetric log-Gaussian components), since free skew multiplies the
        nested-sampling cost. Note that unmix_coercivity(method='bayes')
        passes its own default, DEFAULT_UNMIX_VARY_SKEW (True), so skew is
        sampled on that path unless vary_skew=False is given.
    fit_offset : bool
        Include a constant baseline offset (default True; ignored when
        space='spectrum').
    priors : dict, optional
        Overrides for the default prior bounds. Recognized keys:
        'mean', 'location', 'dp', 'contribution', 'skew' map to a list
        of (low, high) tuples, one per component (in log10 units for
        'mean'/'location'/'dp', component remanence in magnetization units
        for 'contribution', so backfield contribution bounds written for
        earlier versions, which were twice the remanence, should be halved);
        'offset' and 'noise' map to a single (low, high) tuple in
        magnetization units ('noise' bounds the innovation scale, sampled
        log-uniformly); 'rho' (default (-0.99, 0.999), uniform) bounds the
        AR(1) coefficient when AR(1) is used, and 'nu' (default (2, 100),
        log-uniform; nu < 2 would allow noise of infinite variance) the
        Student-t degrees of freedom when likelihood='student_t'. A 'mean' window constrains each component's
        MEAN coercivity (log10 mT): the mean is sampled uniformly in the
        window and the skew-normal location is derived from the sampled dp
        and skew, so the window means what it says even for skewed
        components (this is what mineral_priors produces). A 'location'
        window instead constrains the raw location parameter directly.
        Either replaces the weakly-informative ordered-uniform default, so
        the windows should be non-overlapping or ordered to keep component
        labels meaningful. 'mean' takes precedence over 'location' if both
        are given.
    likelihood : str
        Distribution of the residuals (of the innovations when AR(1) is
        used): 'gaussian' (default) or 'student_t' (heavy tails, with the
        degrees of freedom nu sampled; less sensitive to a few anomalous
        points). See "Choosing a noise model" above.
    ar1 : bool or None
        Model the residuals, ordered by field, as a first-order
        autoregressive sequence with a sampled lag-1 coefficient rho (the
        correlation between neighboring residuals at the median field
        spacing). None (default) uses AR(1) for space='curve' and
        independent residuals for space='spectrum'; True or False sets it
        explicitly. With AR(1), measurements repeated at the same field
        are averaged before fitting. See "Choosing a noise model" above.
    nlive : int
        Number of live points (default 250).
    dlogz : float
        Evidence convergence tolerance (default 0.1).
    sample : str
        dynesty sampling method (default 'rslice'). Slice sampling is
        robust to the thin, curved likelihood ridges that overlapping
        components produce; the dynesty default uniform-ellipsoid
        sampler can stall on such geometries.
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducibility.
    n_grid : int
        Grid size for posterior model bands.
    n_posterior_curves : int
        Number of posterior draws used for the model bands (default 300).
    verbose : bool
        Show dynesty progress.

    Returns
    -------
    dict
        Standardized result dictionary (parameters set to posterior
        medians) with an added 'bayes' entry containing 'param_summary'
        (per-component posterior mean/std/percentiles, same format as the
        bootstrap summary), 'samples' (equally weighted posterior draws
        for every parameter and derived quantity), 'logz', 'logzerr',
        'noise' (posterior median noise scale: the standard deviation of
        the Gaussian innovations, or the Student-t scale), 'rho' and 'nu'
        (posterior medians, None when not sampled), 'likelihood', 'ar1'
        (the noise model used), 'prior_binding' (for each component's
        coercivity, dp, and skew prior, the fraction of posterior draws
        within 2% of the window width of each bound; see
        _prior_binding_table), and 'curves' (posterior percentile bands of
        the model). A warning is issued when more than 10% of the draws
        of a component parameter lie against a bound.
    """
    _check_dynesty()
    import dynesty
    assert curve_type in ('backfield', 'acquisition'), \
        "curve_type must be 'backfield' or 'acquisition'"
    assert space in ('curve', 'spectrum'), \
        "space must be 'curve' or 'spectrum'"
    assert likelihood in ('gaussian', 'student_t'), \
        "likelihood must be 'gaussian' or 'student_t'"
    if ar1 is None:
        # measurement-space residuals are typically strongly correlated;
        # differencing removes most of that correlation in spectrum space
        ar1 = space == 'curve'
    rng = _resolve_rng(random_seed)
    priors = dict(priors or {})

    x = np.asarray(x, dtype=float)
    y = np.asarray(magnetization, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    x, y = x[finite], y[finite]
    if ar1:
        # the AR(1) residual model needs the data in field order
        order = np.argsort(x, kind='stable')
        x, y = collapse_hyst_field_plateaus(x[order], y[order])
    measured_remanence = _measured_remanence(x, y, 'curve', curve_type)
    if space == 'spectrum':
        # fit the finite-difference spectrum dM/dlog10(B); there is no
        # baseline offset in derivative space
        x, y = coercivity_spectrum_from_curve(x, y, curve_type)
        fit_offset = False
    y_scale = np.max(np.abs(y))
    if y_scale == 0:
        raise ValueError('magnetization data are all zero')
    ys = y / y_scale
    K = n_components
    n_data = len(x)
    # separation of consecutive points relative to the median separation,
    # for the AR(1) residual model on unevenly spaced fields
    gaps = np.diff(x)
    gap_ratio = gaps / np.median(gaps) if ar1 else None
    factor = _remanence_curve_factor(curve_type)

    def _forward(params, offset):
        if space == 'spectrum':
            return coercivity_spectrum_model(x, params, curve_type)
        return coercivity_curve_model(x, params, offset=offset,
                                      curve_type=curve_type)

    def _forward_components(grid, params):
        if space == 'spectrum':
            return coercivity_spectrum_components(grid, params, curve_type)
        return coercivity_curve_components(grid, params, curve_type=curve_type)

    # prior bounds (normalized units for contribution/offset/noise)
    # A component's coercivity window can be given either directly on the
    # skew-normal 'location' parameter, or -- preferably, and as produced by
    # mineral_priors -- on the component's MEAN coercivity via 'mean'. For a
    # skewed component the location is not itself a physical coercivity, so a
    # 'mean' window keeps the constraint on the reported mean coercivity
    # (10**mean_log): the mean is sampled uniformly in the window and the
    # location is derived from the sampled dp and skew.
    mean_bounds = priors.get('mean')
    if mean_bounds is not None:
        mean_bounds = [tuple(b) for b in mean_bounds]
        assert len(mean_bounds) == K
    location_bounds = priors.get('location')
    if location_bounds is not None:
        location_bounds = [tuple(b) for b in location_bounds]
        assert len(location_bounds) == K
    location_range = (x.min() - 0.2, x.max() + 0.2)
    dp_bounds = priors.get('dp', [(0.02, 1.0)] * K)
    contribution_bounds = [(low / y_scale, high / y_scale) for low, high in
                           priors.get('contribution',
                                      [(0.0, 3.0 * y_scale / factor)] * K)]
    skew_bounds = priors.get('skew', [(-10.0, 10.0)] * K)
    offset_low, offset_high = np.array(
        priors.get('offset', (-0.2 * y_scale, 0.2 * y_scale))) / y_scale
    noise_low, noise_high = np.array(
        priors.get('noise', (1e-4 * y_scale, 0.3 * y_scale))) / y_scale
    rho_low, rho_high = priors.get('rho', (-0.99, 0.999))
    if not -1.0 < rho_low < rho_high < 1.0:
        raise ValueError('rho prior bounds must satisfy -1 < low < high < 1')
    nu_low, nu_high = priors.get('nu', (2.0, 100.0))
    if not 0.0 < nu_low < nu_high:
        raise ValueError('nu prior bounds must satisfy 0 < low < high')

    # unit-cube layout: contributions[0:K], locations[K:2K], dps[2K:3K],
    # skews[3K:4K] (if vary_skew), then offset (if fit_offset), noise, rho
    # (if ar1), and nu (if likelihood='student_t'). dps and skews are drawn
    # before locations so that a 'mean' window can derive the location from
    # the sampled dp and skew.
    i_next = 4 * K if vary_skew else 3 * K
    i_offset = i_next if fit_offset else None
    i_next += 1 if fit_offset else 0
    i_noise = i_next
    i_next += 1
    i_rho = i_next if ar1 else None
    i_next += 1 if ar1 else 0
    i_nu = i_next if likelihood == 'student_t' else None
    i_next += 1 if likelihood == 'student_t' else 0
    ndim = i_next

    def prior_transform(u):
        theta = np.empty(ndim)
        for k in range(K):  # contributions
            low, high = contribution_bounds[k]
            theta[k] = low + (high - low) * u[k]
        for k in range(K):  # dispersions, log-uniform
            low, high = dp_bounds[k]
            theta[2 * K + k] = np.exp(np.log(low)
                                      + (np.log(high) - np.log(low))
                                      * u[2 * K + k])
        if vary_skew:
            for k in range(K):
                low, high = skew_bounds[k]
                theta[3 * K + k] = low + (high - low) * u[3 * K + k]
            skew_vals = theta[3 * K:4 * K]
        else:
            skew_vals = np.zeros(K)
        if mean_bounds is not None:  # window on the mean coercivity
            delta = skew_vals / np.sqrt(1.0 + skew_vals ** 2)
            shift = theta[2 * K:3 * K] * delta * np.sqrt(2.0 / np.pi)
            for k in range(K):
                low, high = mean_bounds[k]
                mean_log = low + (high - low) * u[K + k]
                theta[K + k] = mean_log - shift[k]  # location = mean - shift
        elif location_bounds is not None:  # window on the location parameter
            for k in range(K):
                low, high = location_bounds[k]
                theta[K + k] = low + (high - low) * u[K + k]
        else:  # components ordered by mean coercivity (weakly informative)
            theta[K:2 * K] = _ordered_mean_locations(
                u[K:2 * K], theta[2 * K:3 * K], skew_vals,
                location_range[0], location_range[1])
        if fit_offset:
            theta[i_offset] = (offset_low
                               + (offset_high - offset_low) * u[i_offset])
        theta[i_noise] = np.exp(np.log(noise_low)
                                + (np.log(noise_high) - np.log(noise_low))
                                * u[i_noise])
        if ar1:
            theta[i_rho] = rho_low + (rho_high - rho_low) * u[i_rho]
        if likelihood == 'student_t':  # degrees of freedom, log-uniform
            theta[i_nu] = np.exp(np.log(nu_low)
                                 + (np.log(nu_high) - np.log(nu_low))
                                 * u[i_nu])
        return theta

    def unpack(theta):
        c = theta[:K]
        loc = theta[K:2 * K]
        dp = theta[2 * K:3 * K]
        skew = theta[3 * K:4 * K] if vary_skew else np.zeros(K)
        offset = theta[i_offset] if fit_offset else 0.0
        noise = theta[i_noise]
        rho = theta[i_rho] if ar1 else 0.0
        nu = theta[i_nu] if likelihood == 'student_t' else None
        return c, loc, dp, skew, offset, noise, rho, nu

    def loglike(theta):
        c, loc, dp, skew, offset, noise, rho, nu = unpack(theta)
        params = np.column_stack([c, loc, dp, skew])
        model = _forward(params, offset)
        value = _residual_loglike(model - ys, noise, rho=rho, nu=nu,
                                  gap_ratio=gap_ratio)
        return value if np.isfinite(value) else -1e300

    sampler = dynesty.NestedSampler(loglike, prior_transform, ndim,
                                    nlive=nlive, sample=sample, rstate=rng)
    sampler.run_nested(dlogz=dlogz, print_progress=verbose)
    ns_results = sampler.results
    samples = ns_results.samples_equal(rstate=rng)

    # per-draw derived quantities (analytic, vectorized)
    contributions = samples[:, :K] * y_scale
    locations = samples[:, K:2 * K]
    dps = samples[:, 2 * K:3 * K]
    skews = samples[:, 3 * K:4 * K] if vary_skew else np.zeros_like(locations)
    offsets = (samples[:, i_offset] * y_scale if fit_offset
               else np.zeros(len(samples)))
    noises = samples[:, i_noise] * y_scale
    rhos = samples[:, i_rho] if ar1 else None
    nus = samples[:, i_nu] if likelihood == 'student_t' else None
    deltas = skews / np.sqrt(1.0 + skews ** 2)
    means_log = locations + dps * deltas * np.sqrt(2.0 / np.pi)
    sd_logs = dps * np.sqrt(1.0 - 2.0 * deltas ** 2 / np.pi)
    proportions = contributions / contributions.sum(axis=1, keepdims=True)
    # per-draw medians and modes (vectorized root/mode finding) so the Bayes
    # summary carries the same quantity set as the bootstrap summaries
    medians_log = locations + dps * _skewnormal_median_z(skews)
    modes_log = locations + dps * _skewnormal_mode_z(skews)
    derived = {
        'contribution': contributions,
        'proportion': proportions,
        'location': locations,
        'dp': dps,
        'skew': skews,
        'sd_log': sd_logs,
        'B_mean_mT': 10 ** means_log,
        'B_median_mT': 10 ** medians_log,
        'B_peak_mT': 10 ** modes_log,
    }

    param_summary = _summarize_component_samples(derived, K)

    # posterior mass against the component prior bounds, each in the
    # coordinate in which its prior is uniform. The noise-model parameters
    # are not checked: rho near 1 is common and expected in measurement
    # space, and its posterior is available in the samples.
    binding_entries = []
    for k in range(K):
        if mean_bounds is not None:
            binding_entries.append(('mean_log10_B', k + 1, means_log[:, k],
                                    *mean_bounds[k], False))
        elif location_bounds is not None:
            binding_entries.append(('location', k + 1, locations[:, k],
                                    *location_bounds[k], False))
        else:
            binding_entries.append(('mean_log10_B', k + 1, means_log[:, k],
                                    *location_range, False))
        binding_entries.append(('dp', k + 1, dps[:, k], *dp_bounds[k], True))
        if vary_skew:
            binding_entries.append(('skew', k + 1, skews[:, k],
                                    *skew_bounds[k], False))
    prior_binding = _prior_binding_table(binding_entries)
    if prior_binding['binding'].any():
        flagged = prior_binding[prior_binding['binding']]
        described = ', '.join(
            f'{row.parameter} (component {row.component})'
            + (' at its lower bound' if row.frac_at_low >= row.frac_at_high
               else ' at its upper bound')
            for row in flagged.itertuples())
        warnings.warn(
            f'Bayesian unmixing: posterior piled against prior bounds: '
            f'{described}. The result there reflects the prior window as '
            f'much as the data; see result["bayes"]["prior_binding"].')

    # posterior-median parameter table in the standard result format
    median_params = np.column_stack([
        np.median(contributions, axis=0), np.median(locations, axis=0),
        np.median(dps, axis=0), np.median(skews, axis=0)])
    offset_median = float(np.median(offsets))
    rows = []
    for comp in range(K):
        c_med, loc_med, dp_med, skew_med = median_params[comp]
        stats_comp = skewnormal_stats(loc_med, dp_med, skew_med)
        rows.append({
            'contribution': c_med,
            'se_contribution': contributions[:, comp].std(),
            'location': loc_med,
            'se_location': locations[:, comp].std(),
            'dp': dp_med,
            'se_dp': dps[:, comp].std(),
            'skew': skew_med,
            'se_skew': skews[:, comp].std(),
            'sd_log': stats_comp['std'],
            'log10_B_mean': stats_comp['mean'],
            'B_mean_mT': 10 ** stats_comp['mean'],
            'B_median_mT': 10 ** stats_comp['median'],
            'B_peak_mT': 10 ** stats_comp['mode'],
        })
    params = pd.DataFrame(rows, index=pd.RangeIndex(1, K + 1,
                                                    name='component'))
    total = params['contribution'].sum()
    params.insert(1, 'proportion', params['contribution'] / total)

    y_fit = _forward(median_params, offset_median)
    residuals = y - y_fit
    rss = float(np.sum(residuals ** 2))
    tss = float(np.sum((y - y.mean()) ** 2))
    n_params = ndim
    stats = {
        'n': n_data,
        'n_params': n_params,
        'dof': n_data - n_params,
        'rss': rss,
        'r_squared': 1.0 - rss / tss if tss > 0 else np.nan,
        'reduced_chi_square': (rss / (n_data - n_params)
                               if n_data > n_params else np.nan),
        'aic': np.nan,  # use logz for Bayesian model comparison
        'bic': np.nan,
        'logz': float(ns_results.logz[-1]),
        'logzerr': float(ns_results.logzerr[-1]),
        'total_contribution': float(params['contribution'].sum()),
        'measured_remanence': measured_remanence,
    }

    # posterior model bands from a subset of equally weighted draws
    x_grid = np.linspace(x.min(), x.max(), n_grid)
    n_draws = min(n_posterior_curves, len(samples))
    draw_index = rng.choice(len(samples), size=n_draws, replace=False)
    total_curves = np.empty((n_draws, n_grid))
    comp_curves = np.empty((n_draws, K, n_grid))
    for j, index in enumerate(draw_index):
        draw_params = np.column_stack([
            contributions[index], locations[index], dps[index],
            skews[index]])
        comps = _forward_components(x_grid, draw_params)
        comp_curves[j] = comps
        total_curves[j] = comps.sum(axis=0) + offsets[index]
    curves = _percentile_curve_bands(x_grid, total_curves, comp_curves)

    initial_df = pd.DataFrame(median_params, columns=UNMIX_PARAM_COLUMNS)
    noise_samples = {'offset': offsets, 'noise': noises}
    if ar1:
        noise_samples['rho'] = rhos
    if likelihood == 'student_t':
        noise_samples['nu'] = nus
    return {
        'method': 'bayes',
        'space': space,
        'curve_type': curve_type,
        'n_components': K,
        'success': True,
        'message': (f'nested sampling converged '
                    f'(logz = {stats["logz"]:.2f} '
                    f'+/- {stats["logzerr"]:.2f})'),
        'params': params,
        'offset': offset_median,
        'se_offset': float(np.std(offsets)),
        'x': x,
        'y': y,
        'y_fit': y_fit,
        'residuals': residuals,
        'weights': None,
        'stats': stats,
        'initial_parameters': initial_df,
        'vary_skew': vary_skew,
        'bayes': {
            'param_summary': param_summary,
            'samples': {**{name: values for name, values in derived.items()},
                        **noise_samples},
            'logz': stats['logz'],
            'logzerr': stats['logzerr'],
            'noise': float(np.median(noises)),
            'rho': float(np.median(rhos)) if ar1 else None,
            'nu': float(np.median(nus)) if likelihood == 'student_t' else None,
            'likelihood': likelihood,
            'ar1': ar1,
            'prior_binding': prior_binding,
            'ncall': int(ns_results.ncall.sum()),
            'niter': int(ns_results.niter),
            'nlive': nlive,
            'curves': curves,
        },
    }


def _unmix_method_bayes(x, magnetization, n_components=None,
                        initial_parameters=None, curve_type='backfield',
                        vary_skew=False, priors=None, **kwargs):
    """
    Registered 'bayes' method: nested-sampling posterior from
    unmix_coercivity_bayes. The data space is set by the `space` keyword,
    passed through **kwargs: 'curve' (measurement space, the default) or
    'spectrum'. If initial_parameters are supplied (e.g. from the interactive
    widget) and no explicit priors are given, per-component location and
    dispersion priors are centered on them.
    """
    # a priors dict from mineral_priors() carries one entry per component
    # (as a 'mean' or 'location' window), so n_components can be inferred
    if n_components is None and priors is not None:
        for key in ('mean', 'location'):
            if priors.get(key) is not None:
                n_components = len(priors[key])
                break
    if initial_parameters is not None:
        if n_components is None:
            n_components = len(initial_parameters)
        if priors is None:
            table = _unmix_parameters_to_array(initial_parameters)
            order = np.argsort(table[:, 1])
            table = table[order]
            priors = {
                'location': [(row[1] - max(3 * row[2], 0.3),
                              row[1] + max(3 * row[2], 0.3))
                             for row in table],
                'dp': [(max(row[2] / 4, 0.02), min(row[2] * 4, 1.5))
                       for row in table],
            }
    if n_components is None:
        raise ValueError('specify n_components, initial_parameters, or priors')
    return unmix_coercivity_bayes(x, magnetization,
                                  n_components=n_components,
                                  curve_type=curve_type,
                                  vary_skew=vary_skew, priors=priors,
                                  **kwargs)


UNMIXING_METHODS['bayes'] = _unmix_method_bayes


# Coercivity component prior library
# ------------------------------------------------------------------------------------------------------------------
# Characteristic coercivity ranges for common remanence-carrying magnetic
# mineral components, for use as informative priors in Bayesian unmixing
# (unmix_coercivity_bayes) or as initial parameters for the least-squares
# methods. Covered minerals: magnetite (igneous, detrital, eolian,
# pedogenic/extracellular, and biogenic soft/hard), maghemite (pure/soft and
# oxidized-magnetite/hard), the ferrimagnetic iron sulphides greigite and
# pyrrhotite, and the antiferromagnetic hematite (pigmentary/detrital).
#
# GOETHITE is deliberately NOT included. It does not magnetically saturate even
# in ~57 T fields (Roberts 2025, p. 337; only ~2-10% of its Mr is acquired by
# 3 T), so an ordinary backfield or IRM coercivity spectrum sees only an
# ambiguous low-coercivity tail that overlaps hematite and cannot quantify
# goethite; a fitted "goethite" component would be a poorly-constrained minimum
# estimate that invites over-interpretation. A high-coercivity component that
# might be goethite is better flagged and confirmed by independent thermal or
# low-temperature methods (see goethite_removal).
#
# Each entry gives, as (low, high) bounds of a uniform prior:
#   'B_median_mT' : the characteristic (median ~ mean) coercivity window, mT.
#                   mineral_priors passes this to unmix_coercivity_bayes as a
#                   'mean' window, so it constrains the component's MEAN
#                   coercivity (10**B_mean_mT) directly, whatever its skew.
#   'dp'          : the dispersion (one standard deviation of the log10-field
#                   distribution), log10 units.
#   'skew'        : the Azzalini skew-normal shape parameter (alpha), SIGNED
#                   by the physical asymmetry (see below). NB alpha is not the
#                   moment skewness; |alpha|~2-5 gives a visibly skewed
#                   component, alpha=0 is a symmetric log-Gaussian.
#
# SOURCES AND SHAPE CONVENTIONS:
#  * Numeric coercivity (B_median) and width (dp) ranges: the magnetite-family
#    and maghemite/loess values are from Egli (2003; 2004a Stud. Geophys.
#    Geod. 48, 391-446) component analysis of AF-demagnetized ARM/IRM (MDF and
#    DP), cross-checked against the grain-size systematics in Roberts (2025)
#    "Mineral Magnetism" (magnetite pp. 105-141, maghemite pp. 284-321).
#    Hematite, greigite, and pyrrhotite coercivity ranges are from Roberts
#    (2025) (hematite pp. 182-228, 267-283; sulphides pp. 356-416).
#    IMPORTANT: Roberts (2025) does NOT tabulate DP
#    or skew; the dp windows are therefore taken from / consistent with Egli
#    (2003, 2004a,b), Robertson & France (1994), and Kruiver et al. (2001),
#    not from Roberts, and are deliberately broad.
#  * SKEW SIGN (Roberts 2025, p. 117; Egli 2003, 2004b): coercivity
#    distributions of stable-SD, MD, and interacting magnetite (and maghemite)
#    are NEGATIVELY (left-) skewed on the log-field axis -- a heavier
#    low-field tail -- so those entries use alpha in roughly [-5, 0].
#    Pyrrhotite is POSITIVELY (right-) skewed (a hard, high-field tail; Roberts
#    p. 374), so alpha in roughly [-1, 5]. Greigite (SD) is near-symmetric,
#    left-skewed when SP/MD is present
#    (Roberts pp. 405-406). Hematite is variable (pigmentary components are
#    often fit skew-right, Maxbauer et al. 2016), so a broad two-sided window
#    is used. These signs are qualitative in Roberts; no numeric skew exists
#    to cite.
#
# IMPORTANT CAVEATS:
#  * A coercivity prior constrains a WINDOW, it does not identify a mineral.
#    The windows overlap: greigite (both saturate <0.3 T) and non-SD
#    pyrrhotite overlap magnetite/maghemite (Roberts pp. 405-407, 374), and
#    hard SD / metamorphic pyrrhotite overlaps pigmentary hematite.
#  * The characteristic coercivity depends on HOW it is measured, and the
#    ordering is systematic. For submicron magnetite Dunlop (1986, EPSL 78,
#    288-295, doi:10.1016/0012-821X(86)90068-3) measured Hc < MDF (the AF
#    median destructive field, i.e. the
#    Egli values) < Bcr (the backfield remanent coercive force) < the median
#    IRM-acquisition field, with the backfield Bcr running ~1.3-1.5x and the
#    acquisition median ~2x the AF-MDF (e.g. a 0.1-0.2 um PSD magnetite: MDF
#    ~18 mT, Bcr ~27-28 mT, acquisition ~39-41 mT). rockmagpy unmixing fits
#    the backfield or IRM coercivity distribution, whose median is the Bcr or
#    acquisition field, so a window taken from an AF-demagnetization component
#    analysis (the magnetite family, from Egli) sits somewhat low for these
#    curves. Treat the windows as soft, approximate priors, not calibrations,
#    and read the finer-is-harder-but-narrower trend of Dunlop (1986) as the
#    reason biogenic/pedogenic (fine) magnetite has both higher coercivity and
#    lower dp than coarse detrital magnetite.
#  * Pyrrhotite does not fully saturate in ordinary laboratory fields (>2 T to
#    saturate; Roberts p. 374), so a typical backfield/IRM experiment (<= 2-5
#    T) captures only its lower-coercivity part and UNDERESTIMATES its
#    contribution; pass field_max_mT to keep priors within the measured range
#    and read any such contribution as a minimum. (Goethite is unsaturated even
#    at 57 T, far more extreme, and is excluded from the library for that
#    reason -- see the header.)
#  * Hematite coercivity is grain-size controlled (Ozdemir & Dunlop 2014,
#    Hc ~ d^-0.61): across the fitting-relevant range of ~100s of nm
#    (pigmentary, fine specular) to ~100s of um (coarse specular) it runs from
#    ~1 T down to ~100-200 mT, so finer hematite is harder. (The very soft
#    Bcr of mm-scale single crystals is not a natural sedimentary population.)
#    Al-substitution raises hematite coercivity up to ~7-13 mol% Al and then
#    lowers it at high substitution, but this trend is strongly confounded by
#    covarying grain size (Roberts pp. 271-272).
#  * Component fitting near the SP/SD threshold can produce a spurious
#    low-coercivity component (Heslop et al., 2004); an unexpectedly soft
#    component should be checked against independent evidence.
#  * Ranges are deliberately generous (roughly the spread of the cited
#    populations, not a single sample). Narrow them with the `tighten`
#    argument of mineral_priors only when justified by independent data.
COERCIVITY_COMPONENT_LIBRARY = {
    'magnetite_pedogenic': {
        'B_median_mT': (10.0, 25.0), 'dp': (0.25, 0.40),
        'skew': (-5.0, 0.0),
        'source': 'Egli (2004a) components PD/EX (MDF ~17-18 mT, DP ~0.3); '
                  'Roberts (2025) p. 112 (unstrained, fine, soft) -- note '
                  'Roberts p. 285/301 considers pedogenic ferrimagnet often '
                  'to be maghemite rather than magnetite',
        'note': 'ultrafine SP-SSD magnetite; soft, narrow, left-skewed'},
    'magnetite_detrital': {
        'B_median_mT': (15.0, 45.0), 'dp': (0.30, 0.45),
        'skew': (-5.0, 0.0),
        'source': 'Egli (2004a) component D (AF MDF ~25-33 mT, DP ~0.35-0.40); '
                  'Dunlop (1986, doi:10.1016/0012-821X(86)90068-3) measured '
                  'submicron PSD magnetite (0.1-0.22 um) backfield Bcr ~27-28 '
                  'mT and median IRM-acquisition field ~39-41 mT, with broader '
                  'spectra for coarser grains; Roberts (2025) pp. 112, 121',
        'note': 'coarse detrital magnetite in water-lain sediments; '
                'broad/mixed, left-skewed. Backfield Bcr and IRM-acquisition '
                'medians run above the AF MDF (see the library caveats)'},
    'magnetite_igneous': {
        'B_median_mT': (8.0, 45.0), 'dp': (0.20, 0.50),
        'skew': (-5.0, 0.0),
        'source': 'Roberts (2025) pp. 112-113 (grain-size systematics; SD '
                  'peak Bc ~15 mT; igneous grains stressed -> higher/more '
                  'variable coercivity than grown crystals)',
        'note': 'primary magmatic (titano)magnetite; broad and grain-size '
                'dependent, from low-coercivity coarse PSD-MD grains to finer '
                'PSD/SD grains; oxidation to titanomaghemite raises coercivity '
                '(see maghemite_oxidized)'},
    'magnetite_eolian': {
        'B_median_mT': (18.0, 45.0), 'dp': (0.20, 0.40),
        'skew': (-5.0, 0.0),
        'source': 'Egli (2004a) component ED (aeolian dust; MDF ~28 mT); '
                  'Roberts (2025) does not give an eolian-specific value',
        'note': 'aeolian / loess detrital magnetite (often partly '
                'maghemitized)'},
    'magnetite_biogenic_soft': {
        'B_median_mT': (25.0, 55.0), 'dp': (0.10, 0.25),
        'skew': (-5.0, 0.0),
        'source': 'Egli (2004a) component BS (MDF ~45 mT, DP ~0.17); '
                  'Roberts (2025) pp. 119-121',
        'note': 'biogenic soft magnetite (equant magnetosomes); diagnostic '
                'narrow DP (~0.1-0.2)'},
    'magnetite_biogenic_hard': {
        'B_median_mT': (50.0, 100.0), 'dp': (0.08, 0.22),
        'skew': (-5.0, 0.0),
        'source': 'Egli (2004a) component BH (MDF ~73 mT, DP ~0.11); '
                  'Roberts (2025) pp. 119-121',
        'note': 'biogenic hard magnetite (elongated magnetosome chains); '
                'diagnostic very narrow DP'},
    'magnetite': {
        'B_median_mT': (8.0, 100.0), 'dp': (0.15, 0.50),
        'skew': (-5.0, 0.0),
        'source': 'generic magnetite window spanning the specific entries '
                  '(coarse soft ~10 mT to fine/oxidized hard ~100 mT); '
                  'Egli (2004a); Dunlop (1986, '
                  'doi:10.1016/0012-821X(86)90068-3) measured submicron '
                  'magnetite backfield Bcr ~27-50 mT and IRM-acquisition '
                  'medians ~39-68 mT (0.22 um PSD to SD), finer grains harder '
                  'but with narrower spectra; Roberts (2025) pp. 105-141',
        'note': 'broad default for stoichiometric-to-partly-oxidized '
                'magnetite when the grain population is unknown; left-skewed. '
                'Use the specific entries (detrital, biogenic, ...) when the '
                'population is known, or maghemite_oxidized for a distinctly '
                'harder (surface-oxidized) magnetite'},
    'maghemite': {
        'B_median_mT': (10.0, 40.0), 'dp': (0.15, 0.35),
        'skew': (-5.0, 0.5),
        'source': 'Roberts (2025) pp. 300-301 (pure gamma-Fe2O3: modal '
                  'coercivity ~14 mT equant to ~34 mT elongated; saturates '
                  '<100-200 mT)',
        'note': 'pure maghemite is SOFT, softer than magnetite; skewed '
                'distributions with a high-field tail. Distinct from the '
                'harder oxidized-magnetite phase (maghemite_oxidized)'},
    'maghemite_oxidized': {
        'B_median_mT': (45.0, 90.0), 'dp': (0.15, 0.35),
        'skew': (-5.0, 0.0),
        'source': 'Roberts (2025) pp. 300-301 (surface-maghemitized magnetite '
                  'Bcr ~52 mT, harder than either endmember; harder in '
                  'coarser grains); Egli (2004a) loess component L',
        'note': 'low-temperature (surface) oxidized magnetite (core-shell); '
                'HARDER than either pure magnetite or pure maghemite'},
    'greigite': {
        'B_median_mT': (25.0, 95.0), 'dp': (0.15, 0.35),
        'skew': (-3.0, 1.0),
        'source': 'Roberts (2025) pp. 401, 405-406 (SD Bcr ~75 mT [60-95], '
                  'SD+MD ~45 mT, MD ~24.5 mT; saturates <0.3 T)',
        'note': 'authigenic ferrimagnetic iron sulfide; SD SFD near-'
                'symmetric and narrow, left-skewed when SP/MD present; '
                'overlaps magnetite (both saturate <0.3 T)'},
    'pyrrhotite': {
        'B_median_mT': (25.0, 200.0), 'dp': (0.20, 0.50),
        'skew': (-1.0, 5.0),
        'source': 'Roberts (2025) pp. 369, 373-374, 383 (4C: Bc 16-70 mT by '
                  'grain size; FORC peaks ~30 mT MD to ~75-125 mT fine SD; '
                  'metamorphic/3C to >300-400 mT; needs >2 T to saturate)',
        'note': 'monoclinic 4C (+3C) pyrrhotite; medium- to high-coercivity, '
                'strongly grain-size/polytype dependent, right-skewed (hard '
                'tail); backfield under-samples the hard fraction, so '
                'contributions are minimum estimates'},
    'hematite_pigmentary': {
        'B_median_mT': (150.0, 800.0), 'dp': (0.35, 0.95),
        'skew': (-2.0, 4.0),
        'source': 'Ozdemir & Dunlop (2014, JGR 119, 2582-2594, '
                  'doi:10.1002/2013JB010739): fine (~100s nm) SD hematite, '
                  'Hc ~150-350 mT for 0.12-0.45 um and up to ~670 mT near '
                  '0.1 um, Hcr/Hc ~1.45-1.62 -> Bcr ~220 mT to ~1 T; '
                  'Roberts (2025) pp. 190, 197, 224; Maxbauer et al. (2016) '
                  'red-bed pigmentary hematite (often fit skew-right)',
        'note': 'fine pigmentary/authigenic hematite (~100s of nm); intrinsic '
                'coercivity is high (fine SD) but the natural population is '
                'broad and often SP-affected, so the bulk median is variable '
                'and often lower; commonly skew-right; non-saturating in '
                'ordinary fields, so the median is a lower bound'},
    'hematite_detrital': {
        'B_median_mT': (400.0, 1500.0), 'dp': (0.18, 0.40),
        'skew': (-2.0, 3.0),
        'source': 'Ozdemir & Dunlop (2014, doi:10.1002/2013JB010739): '
                  'Hc ~ d^-0.61 over the fitting-relevant ~100s nm - 100s um '
                  'range, so fine specular is hard (several 100 mT to ~1 T) '
                  'and coarser specular softer (down to ~100-200 mT); '
                  'Roberts (2025) pp. 197, 224 (stable-SD, narrow, high '
                  'unblocking 660-680 C); Swanson-Hysell et al. (2019)',
        'note': 'detrital / specular (specularite) hematite spanning ~100s '
                'of nm to ~100s of um; well-crystallized and narrower (lower '
                'dp) than pigmentary hematite, harder when finer. Coercivity '
                'is grain-size controlled (finer = harder), so a coarser '
                'specular population overlaps the pigmentary window'},
    'hematite': {
        'B_median_mT': (150.0, 1500.0), 'dp': (0.20, 0.90),
        'skew': (-2.0, 4.0),
        'source': 'Ozdemir & Dunlop (2014, doi:10.1002/2013JB010739): over '
                  'the fitting-relevant ~100s nm - 100s um range hematite Hc '
                  'varies continuously as ~d^-0.61 (fine SD hard, coarser '
                  'specular softer); Roberts (2025); Heslop (2015)',
        'note': 'generic hematite window spanning the pigmentary and '
                'specular/detrital natural populations (~100s of nm to ~100s '
                'of um); coercivity is grain-size controlled. Use the specific '
                'entries when the population is known'},
}


def mineral_priors(mineral_names, tighten=1.0, widen=1.0, field_max_mT=None,
                   overrides=None):
    """
    Build a Bayesian-unmixing prior dictionary from named mineral components.

    Converts a list of component names from COERCIVITY_COMPONENT_LIBRARY
    into the `priors` dictionary accepted by unmix_coercivity_bayes, with a
    mean-coercivity, dispersion, and skew window per component. The mean
    window constrains the component's mean coercivity directly (the
    skew-normal location is derived from the sampled dp and skew), so the
    window is meaningful whatever the fitted skew. Components are sorted by
    their central coercivity so the returned order matches the (low-to-high
    coercivity) component ordering of the fit.

    The library windows are broad starting points; real samples often need
    them adapted. Use `tighten` to narrow every window, `widen` to broaden
    every window, and `overrides` to replace specific windows outright when
    a mineral in your samples sits outside its library range (for example a
    harder, finer-grained magnetite, or a hematite whose low-coercivity
    shoulder starts below the library's detrital-hematite window). A typical
    workflow is to fit unconstrained first, see where the components land,
    and then set the windows accordingly.

    Because these are informative priors on an ill-posed decomposition, they
    should be treated as soft constraints; see the caveats in the
    COERCIVITY_COMPONENT_LIBRARY documentation.

    Parameters
    ----------
    mineral_names : list of str
        Component names, each a key of COERCIVITY_COMPONENT_LIBRARY (e.g.
        ['magnetite_detrital', 'hematite_pigmentary', 'hematite_detrital']).
    tighten : float
        Factor (>= 1) by which to narrow every window about its center; 1
        keeps the library width.
    widen : float
        Factor (>= 1) by which to broaden every window about its center; 1
        keeps the library width. tighten and widen compose (net width factor
        = widen / tighten).
    field_max_mT : float, optional
        Maximum applied field of the measurement (mT). Coercivity upper
        bounds are clipped to this value, so that components whose window
        extends past the measured field (e.g. hard hematite or pyrrhotite in
        a 1-2 T experiment) are not given prior support the data cannot
        constrain.
    overrides : dict, optional
        Per-mineral window replacements, mapping a mineral name to a dict
        with any of 'B_median_mT', 'dp', 'skew' as (low, high) tuples. The
        replacement window is used in place of the library value (before
        tighten/widen and field clipping are applied), letting you anchor to
        the library for most minerals while tuning the ones your samples
        require.

    Returns
    -------
    dict
        A priors dictionary with 'mean', 'dp', and 'skew' keys, each a list
        of (low, high) tuples in the order of increasing coercivity, suitable
        for `unmix_coercivity_bayes(..., priors=...)`. The 'mean' window
        constrains each component's MEAN coercivity (log10 mT) -- so a library
        window means what it says regardless of the component's skew. The
        chosen component names, in the same order, are returned under the
        'components' key.
    """
    if isinstance(mineral_names, str):
        mineral_names = [mineral_names]
    if tighten < 1:
        raise ValueError('tighten must be >= 1')
    if widen < 1:
        raise ValueError('widen must be >= 1')
    overrides = overrides or {}
    scale = widen / tighten  # > 1 broadens, < 1 narrows

    def _rescale(low, high):
        center = 0.5 * (low + high)
        half = 0.5 * (high - low) * scale
        return center - half, center + half

    entries = []
    for name in mineral_names:
        if name not in COERCIVITY_COMPONENT_LIBRARY:
            raise KeyError(
                f"unknown mineral component '{name}'; available: "
                f'{sorted(COERCIVITY_COMPONENT_LIBRARY)}')
        entry = {**COERCIVITY_COMPONENT_LIBRARY[name], **overrides.get(name, {})}
        b_low, b_high = _rescale(*entry['B_median_mT'])
        b_low = max(b_low, 1e-3)  # keep positive for log10
        if field_max_mT is not None:
            # clip the upper bound to the measured field, but refuse to clip a
            # window whose lower bound is already at or above it: that would
            # collapse the window to zero width and silently pin the component
            # at exactly log10(field_max_mT). Such a component sits entirely
            # beyond the measured field and cannot be constrained here.
            if b_low >= field_max_mT:
                raise ValueError(
                    f"component '{name}': its coercivity window starts at "
                    f"{b_low:g} mT, at or above the maximum applied field "
                    f"({field_max_mT:g} mT), so this experiment cannot "
                    f"constrain {name}. Remove it from the mineral list, "
                    f"widen the field range, or supply an override window.")
            b_high = min(b_high, field_max_mT)
        entries.append((name, np.sqrt(b_low * b_high),
                        (np.log10(b_low), np.log10(b_high)),
                        _rescale(*entry['dp']), _rescale(*entry['skew'])))
    entries.sort(key=lambda item: item[1])

    return {
        'components': [item[0] for item in entries],
        'mean': [item[2] for item in entries],
        'dp': [item[3] for item in entries],
        'skew': [item[4] for item in entries],
    }


def _format_mT_axis(ax):
    """Label a log10(B) axis with field values in mT: a tick at each decade, minor ticks at 2-9 times it."""
    from matplotlib.ticker import FixedLocator, FuncFormatter, MultipleLocator

    def _fmt(value, _pos):
        field = 10 ** value
        return f'{field:g}' if field < 1000 else f'{field:.0f}'
    decades = np.arange(-3, 7)                          # 1 µT to 10 T and beyond, whatever the limits become
    ax.xaxis.set_major_locator(MultipleLocator(1))
    ax.xaxis.set_minor_locator(FixedLocator((decades[:, None] + np.log10(np.arange(2, 10))[None, :]).ravel()))
    ax.xaxis.set_major_formatter(FuncFormatter(_fmt))


# mineral family (for grouping/colouring the prior library) inferred from the
# component name, and a colour per family
_COERCIVITY_FAMILY_COLORS = {
    'magnetite': '#1f77b4', 'maghemite': '#17becf', 'Fe-sulfide': '#2ca02c',
    'hematite': '#d62728', 'other': '#7f7f7f'}


def _coercivity_family(name):
    """Mineral family of a COERCIVITY_COMPONENT_LIBRARY component name."""
    if name.startswith('magnetite'):
        return 'magnetite'
    if name.startswith('maghemite'):
        return 'maghemite'
    if name in ('greigite', 'pyrrhotite'):
        return 'Fe-sulfide'
    if name.startswith('hematite'):
        return 'hematite'
    return 'other'


def coercivity_prior_table(minerals=None):
    """
    Summarize the coercivity-component prior library as a table.

    Parameters
    ----------
    minerals : list of str, optional
        Component names, each a key of COERCIVITY_COMPONENT_LIBRARY. Defaults
        to the whole library, ordered by central (geometric-mean) coercivity.

    Returns
    -------
    pandas.DataFrame
        One row per component with its family, mean-coercivity window (mT),
        dispersion window (dp, log10 units), skew (Azzalini alpha) window, the
        implied distribution asymmetry, and the leading literature source.
    """
    names = list(minerals) if minerals is not None \
        else list(COERCIVITY_COMPONENT_LIBRARY)
    rows = []
    for name in names:
        if name not in COERCIVITY_COMPONENT_LIBRARY:
            raise KeyError(f"unknown mineral component '{name}'")
        entry = COERCIVITY_COMPONENT_LIBRARY[name]
        b_lo, b_hi = entry['B_median_mT']
        sk_lo, sk_hi = entry['skew']
        sk_c = 0.5 * (sk_lo + sk_hi)
        asymmetry = ('left (low-field tail)' if sk_c < -0.3 else
                     'right (high-field tail)' if sk_c > 0.3 else
                     'near-symmetric')
        rows.append({
            'component': name,
            'family': _coercivity_family(name),
            'mean coercivity (mT)': f'{b_lo:g}-{b_hi:g}',
            'dp (log10)': f"{entry['dp'][0]:g}-{entry['dp'][1]:g}",
            'skew (alpha)': f'{sk_lo:g}-{sk_hi:g}',
            'asymmetry': asymmetry,
            'central coercivity (mT)': float(np.sqrt(b_lo * b_hi)),
            'source': entry['source'].split(';')[0],
        })
    table = pd.DataFrame(rows).sort_values('central coercivity (mT)')
    return table.reset_index(drop=True)


def plot_coercivity_prior_library(minerals=None, field_range=(1.0, 5e3),
                                  n_grid=400, figsize=None, ax=None):
    """
    Visualize the coercivity-component prior library.

    Draws, for each named mineral component, the skew-normal coercivity
    distribution implied by the centre of its library windows (mean
    coercivity, dispersion, and skew) as a ridgeline over a shared log field
    axis, with the mean-coercivity window drawn as a bar at the baseline and
    a dot at its centre. Components are coloured by mineral family and ordered
    by central coercivity, so the coercivity ranges of the different minerals,
    their characteristic widths and skews, and -- importantly -- their
    overlaps (the reason a coercivity prior constrains a window rather than
    identifying a mineral) are all legible at a glance.

    Parameters
    ----------
    minerals : list of str, optional
        Component names to show (default: the whole library).
    field_range : tuple
        (min, max) field in mT for the coercivity axis (default 1-5000).
    n_grid : int
        Number of points for the density curves.
    figsize : tuple, optional
        Figure size; a default is chosen from the number of components.
    ax : matplotlib.axes.Axes, optional
        Axis to draw on; a new figure is created if omitted.

    Returns
    -------
    tuple
        (fig, ax).
    """
    from matplotlib.patches import Patch
    names = list(minerals) if minerals is not None \
        else list(COERCIVITY_COMPONENT_LIBRARY)
    rows = []
    for name in names:
        entry = COERCIVITY_COMPONENT_LIBRARY[name]
        b_lo, b_hi = entry['B_median_mT']
        dp_c = 0.5 * (entry['dp'][0] + entry['dp'][1])
        sk_c = 0.5 * (entry['skew'][0] + entry['skew'][1])
        rows.append((name, b_lo, b_hi, float(np.sqrt(b_lo * b_hi)), dp_c,
                     sk_c, _coercivity_family(name)))
    rows.sort(key=lambda r: r[3])

    x_grid = np.linspace(np.log10(field_range[0]), np.log10(field_range[1]),
                         n_grid)
    if figsize is None:
        figsize = (8.5, 0.7 * len(rows) + 1.2)
    if ax is None:
        fig, ax = plt.subplots(figsize=figsize)
    else:
        fig = ax.figure
    for i, (name, b_lo, b_hi, b_c, dp_c, sk_c, family) in enumerate(rows):
        color = _COERCIVITY_FAMILY_COLORS.get(family, 'grey')
        # representative shape: centre coercivity is the MEAN, so derive the
        # skew-normal location from the central dp and skew
        delta = sk_c / np.sqrt(1.0 + sk_c ** 2)
        loc = np.log10(b_c) - dp_c * delta * np.sqrt(2.0 / np.pi)
        density = skewnormal_pdf(x_grid, loc, dp_c, sk_c)
        density = density / density.max() * 0.85
        ax.fill_between(x_grid, i, i + density, color=color, alpha=0.5, lw=0)
        ax.plot(x_grid, i + density, color=color, lw=1)
        ax.plot([np.log10(b_lo), np.log10(b_hi)], [i, i], color=color,
                lw=3.5, solid_capstyle='butt')
        ax.plot(np.log10(b_c), i, 'o', color=color, ms=4, zorder=5)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([r[0] for r in rows], fontsize=8.5)
    _format_mT_axis(ax)
    decades = range(int(np.floor(np.log10(field_range[0]))),
                    int(np.ceil(np.log10(field_range[1]))) + 1)
    ax.set_xticks([d for d in decades])
    ax.set_xticks([np.log10(m * 10.0 ** d) for d in decades
                   for m in range(2, 10)], minor=True)
    ax.set_xlabel('coercivity (mT)')
    ax.set_xlim(np.log10(field_range[0]), np.log10(field_range[1]))
    ax.set_ylim(-0.6, len(rows) + 0.2)
    ax.grid(axis='x', alpha=0.25)
    families_present = [f for f in _COERCIVITY_FAMILY_COLORS
                        if any(r[6] == f for r in rows)]
    ax.legend(handles=[Patch(color=_COERCIVITY_FAMILY_COLORS[f], label=f)
                       for f in families_present],
              fontsize=8, loc='lower right', framealpha=0.9,
              title='mineral family')
    fig.tight_layout()
    return fig, ax


def _unmixing_component_colors(b_means_mT, color_by, class_boundaries,
                               class_colors):
    """Assign a color to each component, by fit order or coercivity class."""
    n = len(b_means_mT)
    if color_by == 'component':
        return [f'C{i}' for i in range(n)]
    if color_by not in ('class', 'coercivity'):
        raise ValueError("color_by must be 'component', 'class', or "
                         "'coercivity'")
    if class_boundaries is None:
        raise ValueError("class_boundaries is required when color_by='class'")
    boundaries = np.sort(np.atleast_1d(class_boundaries).astype(float))
    n_classes = len(boundaries) + 1
    if class_colors is None:
        class_colors = (['royalblue', 'crimson'] if n_classes == 2
                        else [plt.get_cmap('coolwarm')(t)
                              for t in np.linspace(0, 1, n_classes)])
    if len(class_colors) != n_classes:
        raise ValueError(f'class_colors must have {n_classes} entries '
                         f'({len(boundaries)} boundaries + 1)')
    # component in class k when its mean coercivity exceeds the k-th boundary;
    # a component exactly on a boundary is assigned to the lower class
    class_index = np.searchsorted(boundaries, np.asarray(b_means_mT),
                                  side='left')
    return [class_colors[k] for k in class_index]


def _result_is_spectrum(result):
    """
    Whether result['x']/result['y'] hold the coercivity spectrum rather than
    the measured curve, i.e. the fit was done in spectrum space. Plot helpers
    use this so they do not differentiate an already-differentiated spectrum.
    """
    method = result.get('method')
    if method in ('spectrum', 'maxunmix'):
        return True
    if method == 'bayes':
        return result.get('space') == 'spectrum'
    return False


def _result_spectrum(result):
    """Return (x_mid, spectrum) for a result, without double-differentiating a
    spectrum-space fit whose x/y are already the spectrum."""
    x, y = result['x'], result['y']
    if _result_is_spectrum(result):
        return x, y
    return coercivity_spectrum_from_curve(x, y, result['curve_type'])


def plot_coercivity_unmixing(result, show_components=True,
                             show_bootstrap=True, show_initial=False,
                             n_grid=300, figsize=None, title=None,
                             color_by='component', class_boundaries=None,
                             class_colors=None):
    """
    Plot an unmixing result in its fitted data space.

    For spectrum-space fits a single panel shows the data, total model, and
    components. For measurement-space (curve) fits an upper panel shows the
    measured curve with the cumulative model and a lower panel shows the
    finite-difference spectrum of the data with the implied component
    density curves. Bootstrap 95% bands are drawn when present.

    Parameters
    ----------
    result : dict
        Result from unmix_coercivity_spectrum, unmix_backfield_curve, or
        unmixing_bootstrap.
    show_components : bool
        Draw the individual components (default True).
    show_bootstrap : bool
        Draw bootstrap confidence bands if available (default True).
    show_initial : bool
        Also draw the model implied by the initial parameters (dotted),
        useful for judging how far the optimizer moved (default False).
    n_grid : int
        Number of points for smooth model curves.
    figsize : tuple, optional
        Figure size; defaults depend on the number of panels.
    title : str, optional
        Figure title.
    color_by : str
        How to color the components. 'component' (default) colors by fit
        order (C0, C1, ...). 'class' (or the alias 'coercivity') colors
        each component by the coercivity class its mean field falls into,
        so the mineralogy is read directly and a second component of the
        same mineral does not take a different color; requires
        class_boundaries.
    class_boundaries : float or sequence of float, optional
        Coercivity cut points in mT that partition the components into
        classes when color_by='class' (e.g. 200 for a magnetite/hematite
        split, or [30, 300] for three classes).
    class_colors : sequence, optional
        One color per class (length = number of boundaries + 1). Defaults
        to blue/red for two classes, or a diverging colormap otherwise.

    Returns
    -------
    tuple
        (fig, axes) with axes a list of the panel axes.
    """
    method = result['method']
    curve_type = result['curve_type']
    params = result['params']
    param_arr = params[UNMIX_PARAM_COLUMNS].to_numpy()
    x, y = result['x'], result['y']
    x_grid = np.linspace(x.min(), x.max(), n_grid)
    component_colors = _unmixing_component_colors(
        params['B_mean_mT'].to_numpy(), color_by, class_boundaries,
        class_colors)
    boot = None
    band_label = '95% bootstrap band'
    if show_bootstrap:
        if 'bootstrap' in result:
            boot = result['bootstrap']
        elif 'bayes' in result:
            boot = result['bayes']
            band_label = '95% credible band'

    plot_as_curve = (method in ('curve', 'bayes')
                     and result.get('space', 'curve') != 'spectrum')
    n_panels = 2 if plot_as_curve else 1
    if figsize is None:
        figsize = (8, 4.5 * n_panels)
    fig, axes = plt.subplots(nrows=n_panels, ncols=1, figsize=figsize,
                             sharex=True)
    axes = list(np.atleast_1d(axes))

    def _component_label(i):
        row = params.loc[i]
        return (f'component {i}: {row["B_mean_mT"]:.0f} mT, '
                f'DP {row["sd_log"]:.2f}, {row["proportion"] * 100:.0f}%')

    if plot_as_curve:
        ax_curve, ax_spec = axes
        ax_curve.scatter(x, y, c='grey', s=12, label='measurements')
        ax_curve.plot(x_grid, coercivity_curve_model(
            x_grid, param_arr, offset=result['offset'],
            curve_type=curve_type), c='k', label='model')
        if show_components:
            comps = coercivity_curve_components(x_grid, param_arr,
                                                curve_type=curve_type)
            for i in range(len(params)):
                ax_curve.plot(x_grid, comps[i] + result['offset'],
                              c=component_colors[i], alpha=0.8)
        if boot is not None:
            curves = boot['curves']
            ax_curve.fill_between(curves['x_grid'], curves['total_p2_5'],
                                  curves['total_p97_5'], color='k',
                                  alpha=0.2, label=band_label)
        ax_curve.set_ylabel('magnetization')
        ax_curve.legend(fontsize=9)
        # implied spectrum panel from finite differences of the data
        x_mid, spec = coercivity_spectrum_from_curve(x, y, curve_type)
        ax_spec.scatter(x_mid, spec, c='grey', s=12,
                        label='finite-difference spectrum')
        ax_spec.plot(x_grid, coercivity_spectrum_model(x_grid, param_arr,
                                                       curve_type),
                     c='k', label='model')
        if show_components:
            comps = coercivity_spectrum_components(x_grid, param_arr,
                                                   curve_type)
            for i, comp_index in enumerate(params.index):
                ax_spec.plot(x_grid, comps[i], c=component_colors[i],
                             label=_component_label(comp_index))
        if show_initial:
            init_arr = _unmix_parameters_to_array(
                result['initial_parameters'])
            ax_spec.plot(x_grid, coercivity_spectrum_model(x_grid, init_arr,
                                                           curve_type),
                         c='k', ls=':', alpha=0.6, label='initial model')
        ax_spec.set_ylabel('dM/dlog$_{10}$(B)')
        ax_spec.set_xlabel('field (mT)')
        ax_spec.legend(fontsize=9)
    else:
        ax_spec = axes[0]
        ax_spec.scatter(x, y, c='grey', s=12, label='coercivity spectrum')
        if boot is not None:
            curves = boot['curves']
            ax_spec.fill_between(curves['x_grid'], curves['total_p2_5'],
                                 curves['total_p97_5'], color='k', alpha=0.2,
                                 label=band_label)
            if show_components:
                for i in range(len(params)):
                    ax_spec.fill_between(curves['x_grid'],
                                         curves['components_p2_5'][i],
                                         curves['components_p97_5'][i],
                                         color=component_colors[i], alpha=0.2)
        ax_spec.plot(x_grid, coercivity_spectrum_model(x_grid, param_arr,
                                                       curve_type),
                     c='k', label='model')
        if show_components:
            comps = coercivity_spectrum_components(x_grid, param_arr,
                                                   curve_type)
            for i, comp_index in enumerate(params.index):
                ax_spec.plot(x_grid, comps[i], c=component_colors[i],
                             label=_component_label(comp_index))
        if show_initial:
            init_arr = _unmix_parameters_to_array(
                result['initial_parameters'])
            ax_spec.plot(x_grid, coercivity_spectrum_model(x_grid, init_arr,
                                                           curve_type),
                         c='k', ls=':', alpha=0.6, label='initial model')
        ax_spec.set_ylabel('dM/dlog$_{10}$(B)')
        ax_spec.set_xlabel('field (mT)')
        ax_spec.legend(fontsize=9)

    for ax in axes:
        _format_mT_axis(ax)
    if title is not None:
        fig.suptitle(title)
    fig.tight_layout()
    return fig, axes


def _unmixing_samples(result):
    """
    Return the per-draw parameter samples from a bootstrap or Bayesian result.

    Both unmixing_bootstrap and unmix_coercivity_bayes attach a dictionary of
    posterior/bootstrap draws (one array of shape (n_draws, n_components) per
    tracked quantity). This helper returns that dictionary along with a label
    describing the uncertainty source, or raises if the result carries no
    draws.

    Returns
    -------
    tuple
        (samples, source_label) where samples maps quantity name -> array of
        shape (n_draws, n_components) and source_label is 'bootstrap' or
        'posterior'.
    """
    if 'bayes' in result:
        return result['bayes']['samples'], 'posterior'
    if 'bootstrap' in result:
        return result['bootstrap']['param_samples'], 'bootstrap'
    raise ValueError('result has no bootstrap or Bayesian draws; run '
                     'unmixing_bootstrap or method="bayes" first')


def plot_unmixing_posterior(result, quantity='B_mean_mT', bins=40,
                            figsize=None, colors=None):
    """
    Plot marginal uncertainty distributions of a component quantity.

    Draws one histogram per component of the requested derived quantity from
    the bootstrap or Bayesian draws, with the median and 95% interval marked.
    This visualizes how tightly each component parameter is constrained,
    including asymmetric and multimodal uncertainties that a single
    standard-error value cannot convey.

    Parameters
    ----------
    result : dict
        Result from unmixing_bootstrap or unmix_coercivity_bayes.
    quantity : str
        Name of the quantity to plot (e.g. 'B_mean_mT', 'proportion',
        'sd_log', 'location', 'dp', 'skew'). Must be present in the draws.
    bins : int
        Number of histogram bins.
    figsize : tuple, optional
        Figure size; defaults to (7, 2.2 * n_components).
    colors : list, optional
        Per-component colors; defaults to the matplotlib C0, C1, ... cycle.

    Returns
    -------
    tuple
        (fig, axes).
    """
    samples, source = _unmixing_samples(result)
    if quantity not in samples:
        raise KeyError(f"'{quantity}' is not in the draws; available: "
                       f'{sorted(samples)}')
    values = np.asarray(samples[quantity])
    # per-component quantities are 2-D (n_draws, n_components); global
    # quantities such as 'offset' and 'noise' are 1-D (n_draws,) -- show those
    # as a single histogram rather than splitting by component
    per_component = values.ndim > 1
    if not per_component:
        values = values[:, None]
    K = values.shape[1]
    log_x = quantity in ('B_mean_mT', 'B_median_mT', 'B_peak_mT')
    if figsize is None:
        figsize = (7, 2.2 * K)
    if colors is None:
        colors = [f'C{i}' for i in range(K)]
    fig, axes = plt.subplots(K, 1, figsize=figsize, squeeze=False)
    axes = axes.ravel()
    for i in range(K):
        column = values[:, i]
        median = np.median(column)
        low, high = np.percentile(column, [2.5, 97.5])
        if log_x:
            bin_edges = np.logspace(np.log10(column.min()),
                                    np.log10(column.max()), bins)
            axes[i].set_xscale('log')
        else:
            bin_edges = bins
        axes[i].hist(column, bins=bin_edges, color=colors[i], alpha=0.6,
                     density=True)
        axes[i].axvline(median, color='k', lw=1.2,
                        label=f'median {median:.3g}')
        axes[i].axvline(low, color='k', ls='--', lw=0.9)
        axes[i].axvline(high, color='k', ls='--', lw=0.9,
                        label=f'95%: [{low:.3g}, {high:.3g}]')
        axes[i].set_ylabel(f'component {i + 1}' if per_component else 'density')
        axes[i].legend(fontsize=8)
    axes[-1].set_xlabel(f'{quantity} ({source} draws)')
    fig.tight_layout()
    return fig, axes


def plot_unmixing_tradeoff(result, x='B_mean_mT', y='proportion',
                           component=None, figsize=(5, 5), colors=None):
    """
    Scatter two component quantities across draws to reveal parameter trade-offs.

    Overlapping coercivity components trade parameters against one another;
    plotting one quantity against another across the bootstrap or posterior
    draws exposes these correlations (and any multimodality) that marginal
    intervals hide. By default every component is shown; pass a component
    index to isolate one.

    Parameters
    ----------
    result : dict
        Result from unmixing_bootstrap or unmix_coercivity_bayes.
    x, y : str
        Quantity names for the two axes (e.g. 'B_mean_mT', 'proportion',
        'sd_log').
    component : int, optional
        1-based component index to plot alone; if None, all components are
        overlaid.
    figsize : tuple
        Figure size.
    colors : list, optional
        Per-component colors.

    Returns
    -------
    tuple
        (fig, ax).
    """
    samples, source = _unmixing_samples(result)
    for name in (x, y):
        if name not in samples:
            raise KeyError(f"'{name}' is not in the draws; available: "
                           f'{sorted(samples)}')
    xv = np.asarray(samples[x])
    yv = np.asarray(samples[y])
    # global quantities ('offset', 'noise') are 1-D; treat them as a single
    # column so they can be paired with per-component quantities (broadcast
    # across components) or with each other (a single scatter)
    if xv.ndim == 1:
        xv = xv[:, None]
    if yv.ndim == 1:
        yv = yv[:, None]
    Kx, Ky = xv.shape[1], yv.shape[1]
    K = max(Kx, Ky)
    components = range(K) if component is None else [component - 1]
    if colors is None:
        colors = [f'C{i}' for i in range(K)]
    fig, ax = plt.subplots(figsize=figsize)
    for i in components:
        # a global (single-column) quantity is reused for every component
        xi = xv[:, min(i, Kx - 1)]
        yi = yv[:, min(i, Ky - 1)]
        ax.scatter(xi, yi, s=6, alpha=0.25, color=colors[i],
                   edgecolors='none', label=f'component {i + 1}')
    if x in ('B_mean_mT', 'B_median_mT', 'B_peak_mT'):
        ax.set_xscale('log')
    if y in ('B_mean_mT', 'B_median_mT', 'B_peak_mT'):
        ax.set_yscale('log')
    ax.set_xlabel(x)
    ax.set_ylabel(y)
    ax.set_title(f'parameter trade-off ({source} draws)')
    if component is None and K > 1:
        ax.legend(fontsize=8)
    fig.tight_layout()
    return fig, ax


def plot_unmixing_ensemble(result, space='spectrum', n_draws=200, n_grid=300,
                           show_components=True, figsize=(8, 5), title=None,
                           colors=None, random_seed=None):
    """
    Overlay many draws of the model curves to visualize decomposition spread.

    Rather than a single best fit with an error band, this draws the total
    model and (optionally) the individual components for many bootstrap or
    posterior samples, so the full range of decompositions consistent with
    the data is visible directly -- including cases where components exchange
    coercivity or amplitude between draws.

    Parameters
    ----------
    result : dict
        Result from unmixing_bootstrap or unmix_coercivity_bayes.
    space : str
        'spectrum' (dM/dlog10 B) or 'curve' (measurement space).
    n_draws : int
        Number of draws to overlay (capped at the number available).
    n_grid : int
        Number of field points for the smooth curves.
    show_components : bool
        Overlay per-component curves in addition to the total.
    figsize : tuple
        Figure size.
    title : str, optional
        Figure title.
    colors : list, optional
        Per-component colors.
    random_seed : None, int, or numpy.random.Generator
        Seed for choosing which draws to plot.

    Returns
    -------
    tuple
        (fig, ax).
    """
    assert space in ('spectrum', 'curve'), \
        "space must be 'spectrum' or 'curve'"
    samples, source = _unmixing_samples(result)
    rng = _resolve_rng(random_seed)
    curve_type = result['curve_type']
    x, y = result['x'], result['y']
    x_grid = np.linspace(x.min(), x.max(), n_grid)

    contribution = np.asarray(samples['contribution'])
    location = np.asarray(samples['location'])
    dp = np.asarray(samples['dp'])
    skew = np.asarray(samples['skew'])
    n_available, K = contribution.shape
    if colors is None:
        colors = [f'C{i}' for i in range(K)]
    offset_draws = np.asarray(result['bayes']['samples']['offset']) \
        if ('bayes' in result and space == 'curve') else None

    n_plot = min(n_draws, n_available)
    idx = rng.choice(n_available, size=n_plot, replace=False)

    fig, ax = plt.subplots(figsize=figsize)
    # data
    if space == 'spectrum':
        x_mid, spectrum = _result_spectrum(result)
        ax.scatter(x_mid, spectrum, s=10, c='grey', alpha=0.5, zorder=3,
                   label='data spectrum')
    else:
        ax.scatter(x, y, s=10, c='grey', alpha=0.5, zorder=3, label='data')

    for draw, j in enumerate(idx):
        params = np.column_stack([contribution[j], location[j], dp[j],
                                  skew[j]])
        if space == 'spectrum':
            total = coercivity_spectrum_model(x_grid, params, curve_type)
            comps = (coercivity_spectrum_components(x_grid, params,
                                                    curve_type)
                     if show_components else None)
        else:
            offset = offset_draws[j] if offset_draws is not None \
                else result['offset']
            total = coercivity_curve_model(x_grid, params, offset=offset,
                                           curve_type=curve_type)
            comps = (coercivity_curve_components(x_grid, params,
                                                 curve_type=curve_type)
                     if show_components else None)
        ax.plot(x_grid, total, color='k', alpha=0.04, lw=0.8,
                label='model draws' if draw == 0 else None)
        if comps is not None:
            for i in range(K):
                ax.plot(x_grid, comps[i], color=colors[i], alpha=0.04,
                        lw=0.8,
                        label=f'component {i + 1}' if draw == 0 else None)
    ax.set_xlabel('field (mT)')
    ax.set_ylabel('dM/dlog$_{10}$(B)' if space == 'spectrum'
                  else 'magnetization')
    _format_mT_axis(ax)
    ax.set_title(title if title is not None
                 else f'ensemble of {n_plot} {source} draws')
    # legend with opaque proxies
    handles, labels = ax.get_legend_handles_labels()
    for handle in handles:
        handle.set_alpha(1.0)
    ax.legend(handles, labels, fontsize=8)
    fig.tight_layout()
    return fig, ax


def plot_unmixing_multistart(result, max_solutions=6, space='spectrum',
                              n_grid=300, figsize=None, colors=None,
                              marker_scale='uniform'):
    """
    Visualize the distinct solutions found by a multi-start analysis.

    Produces a panel of small multiples, one per distinct solution (ordered
    best-fit first), each showing that solution's decomposition against the
    data, plus a final parameter-space map that places every solution's
    components on a coercivity-versus-proportion plot. Together these make
    the non-uniqueness of the decomposition concrete: how many genuinely
    different solutions the data admit and how each partitions the spectrum.

    Parameters
    ----------
    result : dict
        Result from unmixing_multistart (carries a 'multistart' entry).
    max_solutions : int
        Maximum number of distinct solutions to draw as small multiples
        (the best-fitting solutions are shown).
    space : str
        'spectrum' (dM/dlog10 B) or 'curve' (measurement space) for the
        decomposition panels.
    n_grid : int
        Number of field points for the smooth model curves.
    figsize : tuple, optional
        Figure size; a default is chosen from the panel count.
    colors : list, optional
        Per-solution colors; defaults to the tab10 cycle.
    marker_scale : str
        How the solution-map markers are sized: 'uniform' (default, all
        equal, so no solution is visually privileged), 'n_hits' (size scaled
        into a bounded range by the number of starts that reached each
        solution), or 'weight' (size scaled by Akaike weight). On low-noise
        data the Akaike weight collapses onto the lowest-RSS solution, so
        'uniform' or 'n_hits' better reflect that the solutions are
        alternatives; 'weight' is informative mainly when the noise is large
        enough to spread support across solutions. The number of starts that
        reached each solution is annotated on the map in every case.

    Returns
    -------
    tuple
        (fig, axes).
    """
    if 'multistart' not in result:
        raise ValueError('result has no multistart analysis; run '
                         'unmixing_multistart first')
    assert space in ('spectrum', 'curve'), \
        "space must be 'spectrum' or 'curve'"
    assert marker_scale in ('uniform', 'n_hits', 'weight'), \
        "marker_scale must be 'uniform', 'n_hits', or 'weight'"
    multistart = result['multistart']
    solutions = multistart['solutions']
    solution_results = multistart['results']
    curve_type = result['curve_type']
    x, y = result['x'], result['y']
    x_grid = np.linspace(x.min(), x.max(), n_grid)

    # order solutions by Akaike weight (descending)
    order = np.argsort(solutions['akaike_weight'].to_numpy())[::-1]
    n_show = min(max_solutions, len(order))
    order = order[:n_show]
    if colors is None:
        cmap = plt.get_cmap('tab10')
        colors = [cmap(i % 10) for i in range(len(solution_results))]

    n_panels = n_show + 1  # decompositions + parameter map
    n_cols = min(3, n_panels)
    n_rows = int(np.ceil(n_panels / n_cols))
    if figsize is None:
        figsize = (4.2 * n_cols, 3.2 * n_rows)
    fig, axes = plt.subplots(n_rows, n_cols, figsize=figsize, squeeze=False)
    axes_flat = axes.ravel()

    if space == 'spectrum':
        x_data, y_data = _result_spectrum(result)
    else:
        x_data, y_data = x, y

    for panel, sol_idx in enumerate(order):
        ax = axes_flat[panel]
        fit = solution_results[sol_idx]
        params = fit['params'][UNMIX_PARAM_COLUMNS].to_numpy()
        n_hits = int(solutions['n_hits'].iloc[sol_idx])
        ax.scatter(x_data, y_data, s=8, c='lightgrey', zorder=1)
        if space == 'spectrum':
            total = coercivity_spectrum_model(x_grid, params, curve_type)
            comps = coercivity_spectrum_components(x_grid, params, curve_type)
        else:
            total = coercivity_curve_model(x_grid, params,
                                           offset=fit.get('offset', 0.0),
                                           curve_type=curve_type)
            comps = coercivity_curve_components(x_grid, params,
                                                curve_type=curve_type)
        for i in range(len(params)):
            ax.plot(x_grid, comps[i], color=colors[sol_idx], lw=1.2,
                    alpha=0.9)
        ax.plot(x_grid, total, color='k', lw=1.2)
        ax.set_title(f'solution {sol_idx + 1}: {n_hits} starts',
                     fontsize=9, color=colors[sol_idx])
        _format_mT_axis(ax)
        ax.set_xlabel('field (mT)', fontsize=8)
        ax.tick_params(labelsize=7)

    # parameter-space map panel
    ax_map = axes_flat[n_show]
    shown_hits = solutions['n_hits'].to_numpy()[order]
    hit_min, hit_max = shown_hits.min(), shown_hits.max()
    component_cols = [c for c in solutions.columns
                      if c.startswith('B_mean_mT_c')]
    for sol_idx in order:
        row = solutions.iloc[sol_idx]
        n_hits = int(row['n_hits'])
        if marker_scale == 'weight':
            size = 30 + 300 * row['akaike_weight']
        elif marker_scale == 'n_hits':
            # bounded 40-160 pt^2 so a large basin does not dominate the panel
            frac = ((n_hits - hit_min) / (hit_max - hit_min)
                    if hit_max > hit_min else 0.5)
            size = 40 + 120 * frac
        else:  # 'uniform'
            size = 60
        points = []
        for col in component_cols:
            suffix = col.split('_c')[-1]
            proportion = row.get(f'proportion_c{suffix}', np.nan)
            ax_map.scatter(row[col], proportion, s=size,
                           color=colors[sol_idx], alpha=0.7,
                           edgecolors='k', linewidths=0.5)
            if np.isfinite(row[col]) and np.isfinite(proportion):
                points.append((row[col], proportion))
        # annotate the number of starts at the solution's highest-coercivity
        # component, so the basin size is always readable
        if points:
            bx, by = max(points, key=lambda bp: bp[0])
            ax_map.annotate(f'n={n_hits}', (bx, by),
                            textcoords='offset points', xytext=(5, 3),
                            fontsize=6.5, color=colors[sol_idx])
    # x-data are already in mT (not log10 units), so a plain log scale is used
    ax_map.set_xscale('log')
    ax_map.set_xlabel('component mean coercivity (mT)', fontsize=8)
    ax_map.set_ylabel('proportion', fontsize=8)
    _map_titles = {
        'uniform': 'solution map (n = starts reaching each)',
        'n_hits': 'solution map (size ~ starts reaching each)',
        'weight': 'solution map (size = Akaike weight)',
    }
    ax_map.set_title(_map_titles[marker_scale], fontsize=9)
    ax_map.tick_params(labelsize=7)

    for ax in axes_flat[n_panels:]:
        ax.axis('off')
    fig.tight_layout()
    return fig, axes_flat[:n_panels]


def coercivity_unmixing_interactive(x, magnetization, n_components=2,
                                    method='spectrum',
                                    curve_type='backfield', vary_skew=True,
                                    figsize=(9, 5)):
    """
    Interactive widget for choosing initial unmixing parameters visually.

    Initial parameter choices strongly influence nonlinear unmixing fits.
    This widget shows the coercivity spectrum with a live model built from
    per-component sliders (peak field in mT on a log scale, proportion of
    the total remanence, dispersion DP, and skew). Sliders are seeded from
    automatic peak detection. Pressing "Fit" runs the chosen optimizer
    (spectrum- or measurement-space) starting from the current slider
    values and overlays the optimized model.

    *Important*: run `%matplotlib widget` in the notebook first so the
    figure updates live.

    Parameters
    ----------
    x : array-like
        log10 of field values (mT), e.g. 'log_dc_field' from
        process_backfield_data.
    magnetization : array-like
        Remanence curve values at x (e.g. 'magn_mass_shift').
    n_components : int
        Number of components (default 2).
    method : str
        'spectrum' or 'curve' -- the fitting approach used by the Fit
        button.
    curve_type : str
        'backfield' or 'acquisition'.
    vary_skew : bool
        Include skew sliders and let the fit vary skew (default True).
    figsize : tuple
        Figure size.

    Returns
    -------
    dict
        A live handle with keys 'initial_parameters' (DataFrame updated as
        sliders move; pass to the unmixing functions) and 'result' (filled
        with the standardized result dictionary after Fit is pressed).
    """
    _check_ipywidgets()
    assert method in ('spectrum', 'curve'), \
        "method must be 'spectrum' or 'curve'"
    x = np.asarray(x, dtype=float)
    M = np.asarray(magnetization, dtype=float)
    x_mid, spectrum = coercivity_spectrum_from_curve(x, M, curve_type)
    # remanence measured by the curve: the spectrum area, halved for a
    # backfield curve, so slider proportions map to component remanences
    total_remanence = (trapezoid(spectrum, x_mid)
                       / _remanence_curve_factor(curve_type))
    x_grid = np.linspace(x.min(), x.max(), 300)

    auto = estimate_coercivity_components(x_mid, spectrum, n_components,
                                          curve_type=curve_type)
    handle = {'initial_parameters': None, 'result': None}

    fig, ax = plt.subplots(figsize=figsize)
    fig.canvas.header_visible = False

    sliders = []
    for i in range(n_components):
        peak_mT = 10 ** auto['location'][i]
        proportion_0 = min(auto['contribution'][i] / total_remanence, 1.0)
        column = [
            widgets.FloatLogSlider(value=peak_mT, base=10,
                                   min=x.min(), max=x.max(), step=0.01,
                                   description=f'B{i + 1} (mT)',
                                   continuous_update=False),
            widgets.FloatSlider(value=round(proportion_0, 2), min=0.0,
                                max=1.0, step=0.01,
                                description=f'proportion{i + 1}',
                                continuous_update=False),
            widgets.FloatSlider(value=round(auto['dp'][i], 2), min=0.02,
                                max=1.2, step=0.01,
                                description=f'DP{i + 1}',
                                continuous_update=False),
        ]
        if vary_skew:
            column.append(widgets.FloatSlider(value=0.0, min=-8.0, max=8.0,
                                              step=0.1,
                                              description=f'skew{i + 1}',
                                              continuous_update=False))
        sliders.append(column)

    fit_button = widgets.Button(description='Fit from these values',
                                button_style='primary')
    output = Output()

    def slider_parameters():
        rows = []
        for column in sliders:
            rows.append({
                'contribution': column[1].value * total_remanence,
                'location': np.log10(column[0].value),
                'dp': column[2].value,
                'skew': column[3].value if vary_skew else 0.0,
            })
        return pd.DataFrame(rows)

    def redraw(*_args):
        parameters = slider_parameters()
        handle['initial_parameters'] = parameters
        ax.clear()
        ax.scatter(x_mid, spectrum, c='grey', s=10, alpha=0.6,
                   label='coercivity spectrum')
        arr = parameters[UNMIX_PARAM_COLUMNS].to_numpy()
        comps = coercivity_spectrum_components(x_grid, arr, curve_type)
        for i in range(n_components):
            ax.plot(x_grid, comps[i], c=f'C{i}', ls='--', alpha=0.8,
                    label=f'component {i + 1}')
        ax.plot(x_grid, comps.sum(axis=0), c='k', ls='--', alpha=0.8,
                label='total (manual)')
        if handle['result'] is not None:
            fitted = handle['result']['params'][UNMIX_PARAM_COLUMNS].to_numpy()
            fitted_comps = coercivity_spectrum_components(x_grid, fitted,
                                                          curve_type)
            for i in range(n_components):
                ax.plot(x_grid, fitted_comps[i], c=f'C{i}')
            ax.plot(x_grid, fitted_comps.sum(axis=0), c='k',
                    label='total (fitted)')
        ax.set_xlabel('field (mT)')
        ax.set_ylabel('dM/dlog$_{10}$(B)')
        _format_mT_axis(ax)
        ax.legend(fontsize=8)
        fig.canvas.draw_idle()

    def run_fit(_button):
        parameters = slider_parameters()
        with output:
            output.clear_output()
            try:
                if method == 'spectrum':
                    handle['result'] = unmix_coercivity_spectrum(
                        x_mid, spectrum, initial_parameters=parameters,
                        vary_skew=vary_skew, curve_type=curve_type)
                else:
                    handle['result'] = unmix_backfield_curve(
                        x, M, initial_parameters=parameters,
                        curve_type=curve_type, vary_skew=vary_skew)
            except (ValueError, RuntimeError) as error:
                print(f'fit failed: {error}')
                return
            stats = handle['result']['stats']
            print(f"fit success: {handle['result']['success']}, "
                  f"R^2 = {stats['r_squared']:.5f}, "
                  f"AIC = {stats['aic']:.1f}, BIC = {stats['bic']:.1f}")
            display(handle['result']['params'].round(4))
        redraw()

    for column in sliders:
        for slider in column:
            slider.observe(redraw, names='value')
    fit_button.on_click(run_fit)

    display(HBox([VBox(column) for column in sliders]))
    display(fit_button)
    display(output)
    redraw()
    return handle


def coercivity_components_table(result, experiment, specimen, Bcr=np.nan):
    """
    Lay out one unmixing result as the tidy components table the specimens
    writer takes: one row per component, with the experiment's identity and
    the fit statistics repeated on each row.

    This is the table unmix_backfield_experiments builds for every
    experiment it processes; use it to record a single unmix_coercivity
    result with add_unmixing_to_specimens_table.

    Parameters
    ----------
    result : dict
        Output of unmix_coercivity (any method), optionally carrying the
        'bootstrap' or 'bayes' uncertainty summary.
    experiment : str
        MagIC experiment name the curve came from.
    specimen : str
        Specimen the experiment belongs to.
    Bcr : float, optional
        Coercivity of remanence of the curve in tesla (from
        process_backfield_data); recorded in mT as 'Bcr_mT'. NaN when unknown.

    Returns
    -------
    pandas.DataFrame
        One row per component: experiment, specimen, method, n_components,
        component, success, Bcr_mT, rss, r_squared, aic, bic,
        total_contribution, measured_remanence, the component's parameters
        (proportion, B_mean_mT, sd_log, skew, ...) and, when the
        result carries an uncertainty summary, their std and 2.5/97.5
        percentiles.
    """
    stats = result['stats']
    rows = []
    for comp_index, prow in result['params'].iterrows():
        row = {
            'experiment': experiment,
            'specimen': specimen,
            'method': result['method'],
            'curve_type': result.get('curve_type', 'backfield'),
            'n_components': result['n_components'],
            'component': comp_index,
            'success': result['success'],
            'Bcr_mT': Bcr * 1e3 if np.isfinite(Bcr) else np.nan,
            'rss': stats['rss'],
            'r_squared': stats['r_squared'],
            'aic': stats['aic'],
            'bic': stats['bic'],
            # absent from methods registered without the diagnostic
            'total_contribution': stats.get('total_contribution', np.nan),
            'measured_remanence': stats.get('measured_remanence', np.nan),
        }
        row.update(prow.to_dict())
        uncertainty = result.get('bootstrap') or result.get('bayes')
        if uncertainty is not None:
            summary_row = uncertainty['param_summary'].loc[comp_index]
            for name in ['proportion', 'B_mean_mT', 'sd_log']:
                row[f'{name}_std'] = summary_row[f'{name}_std']
                row[f'{name}_p2_5'] = summary_row[f'{name}_p2_5']
                row[f'{name}_p97_5'] = summary_row[f'{name}_p97_5']
        rows.append(row)
    return pd.DataFrame(rows)


def unmix_backfield_experiments(measurements, experiments=None,
                                n_components=2, method=DEFAULT_UNMIX_METHOD,
                                initial_parameters=None,
                                vary_skew=DEFAULT_UNMIX_VARY_SKEW,
                                n_boot=0, resample='cases',
                                proportion=1.0, noise_level=None,
                                smooth_mode='spline', smooth_frac=0.0,
                                drop_first=False, field='treat_dc_field',
                                magnetization='magn_mass', random_seed=None,
                                verbose=True, **method_kwargs):
    """
    Batch coercivity unmixing of backfield experiments in a MagIC
    measurements table.

    Each experiment is processed with process_backfield_data and unmixed
    with the requested method (any name registered in UNMIXING_METHODS,
    dispatched through unmix_coercivity). When initial parameters are not
    supplied they are estimated automatically per experiment; supplying a
    common initial-parameter table (or a per-experiment dict, e.g. built
    with coercivity_unmixing_interactive) enforces a consistent starting
    model across specimens, which aids comparability of the resulting
    components.

    Parameters
    ----------
    measurements : pandas.DataFrame
        MagIC measurements table (must include 'experiment', 'specimen',
        'method_codes', and the field/magnetization columns).
    experiments : list, optional
        Experiment names to process. Defaults to all experiments whose
        method_codes include 'LP-BCR-BF'.
    n_components : int
        Number of components fit to each experiment (default 2).
    method : str
        Registered unmixing method name: 'spectrum', 'curve', 'maxunmix',
        or a custom method added with register_unmixing_method.
    initial_parameters : pandas.DataFrame or dict, optional
        Either a single initial-parameter table applied to every
        experiment, or a dict mapping experiment name -> table. Experiments
        missing from the dict fall back to automatic estimation.
    vary_skew : bool
        Whether skew parameters vary during fitting.
    n_boot : int
        If > 0, ensure each result carries a bootstrap with this many
        replicates (methods that bootstrap internally, like 'maxunmix',
        are not re-bootstrapped).
    resample, proportion, noise_level : see unmixing_bootstrap.
    smooth_mode, smooth_frac, drop_first : see process_backfield_data.
        The defaults (spline with smooth_frac=0) leave the data unsmoothed.
    field, magnetization : str
        Column names in the measurements table.
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible bootstraps, MAX UnMix resampling and
        Bayesian nested sampling. A random_seed given in method_kwargs
        takes precedence.
    verbose : bool
        Print progress and failures.
    **method_kwargs
        Additional keyword arguments passed to the unmixing method.

    Returns
    -------
    tuple
        (components_df, results) where components_df is a tidy DataFrame
        with one row per experiment and component (parameters, derived
        coercivities, uncertainties, fit statistics including the
        experiment's total_contribution and measured_remanence, and Bcr) and
        results
        is a dict mapping experiment name -> full result dictionary.
    """
    if method not in UNMIXING_METHODS:
        raise ValueError(f"unknown unmixing method '{method}'; available: "
                         f'{sorted(UNMIXING_METHODS)}')
    if experiments is None:
        is_backfield = measurements['method_codes'].astype(str).str.contains(
            'LP-BCR-BF', na=False)
        experiments = list(pd.unique(
            measurements.loc[is_backfield, 'experiment']))
    if len(experiments) == 0:
        raise ValueError('no backfield experiments found')
    rng = _resolve_rng(random_seed)

    results = {}
    rows = []
    failures = []
    for experiment_name in experiments:
        experiment = measurements[
            measurements['experiment'] == experiment_name].copy()
        if len(experiment) == 0:
            failures.append((experiment_name, 'experiment not found'))
            continue
        specimen = (experiment['specimen'].iloc[0]
                    if 'specimen' in experiment.columns else '')
        try:
            processed, Bcr = process_backfield_data(
                experiment, field=field, magnetization=magnetization,
                smooth_mode=smooth_mode, smooth_frac=smooth_frac,
                drop_first=drop_first)
            x = processed['log_dc_field'].to_numpy()
            M = processed['magn_mass_shift'].to_numpy()
            if smooth_frac > 0:
                x_s = processed['smoothed_log_dc_field'].to_numpy()
                M_s = processed['smoothed_magn_mass_shift'].to_numpy()
            else:
                x_s, M_s = x, M

            if isinstance(initial_parameters, dict):
                initial = initial_parameters.get(experiment_name)
            else:
                initial = initial_parameters
            if initial is not None:
                initial = initial.copy()

            # The finite-difference least-squares methods ('spectrum',
            # 'maxunmix') fit the optionally smoothed curve, because
            # differentiating the raw curve amplifies its noise. The
            # measurement-space ('curve') and Bayesian methods fit the
            # unsmoothed data so their noise models -- the Bayesian methods
            # infer an explicit noise level -- see the true measurement noise;
            # feeding them the denoised curve would understate the noise and
            # yield overconfident credible intervals. (A Bayesian fit with
            # space='spectrum' differentiates the curve it is given
            # internally, so it too must receive the unsmoothed data.)
            x_fit, M_fit = ((x_s, M_s) if method in ('spectrum', 'maxunmix')
                            else (x, M))
            if method == 'maxunmix':
                method_kwargs.setdefault('n_boot', n_boot if n_boot > 0
                                         else 100)
            # the stochastic methods draw from the batch generator, so a
            # seeded batch is reproducible end to end
            if method in ('maxunmix', 'bayes'):
                method_kwargs.setdefault('random_seed', rng)
            result = unmix_coercivity(
                x_fit, M_fit, method=method, n_components=n_components,
                initial_parameters=initial, vary_skew=vary_skew,
                **method_kwargs)
            if n_boot > 0 and 'bootstrap' not in result and 'bayes' not in result:
                result = unmixing_bootstrap(
                    result, n_boot=n_boot, resample=resample,
                    proportion=proportion, noise_level=noise_level,
                    random_seed=rng)
        except (ValueError, RuntimeError, KeyError) as error:
            failures.append((experiment_name, str(error)))
            if verbose:
                print(f'  {experiment_name}: FAILED ({error})')
            continue

        results[experiment_name] = result
        stats = result['stats']
        rows.extend(coercivity_components_table(
            result, experiment_name, specimen, Bcr=Bcr).to_dict('records'))
        if verbose:
            summary = ', '.join(
                f"{prow['B_mean_mT']:.0f} mT ({prow['proportion'] * 100:.0f}%)"
                for _i, prow in result['params'].iterrows())
            print(f'  {experiment_name} ({specimen}): {summary}, '
                  f"R^2 = {stats['r_squared']:.4f}")

    components_df = pd.DataFrame(rows)
    if verbose and failures:
        print(f'{len(failures)} experiment(s) failed: '
              f'{[name for name, _reason in failures]}')
    return components_df, results


def aggregate_by_class(components, boundaries_mT, class_names=None,
                       coercivity_column='B_mean_mT',
                       proportion_column='proportion',
                       contribution_column='contribution',
                       group_column='experiment',
                       passthrough=('specimen', 'Bcr_mT', 'r_squared'),
                       mode='integrate'):
    """
    Aggregate fitted unmixing components into coercivity classes.

    Divides the fitted remanence among classes defined by one or more
    coercivity cut points, per experiment. With mode='integrate' (default)
    each component's distribution is integrated across the classes: class
    k receives sum_i p_i [F_i(b_k+1) - F_i(b_k)], where p_i is the
    component's proportion (or contribution) and F_i its skew-normal CDF in
    log10(B/mT), so a component that straddles a cut point is divided
    between the classes. The class fractions are then those of the fitted
    distribution as a whole, which does not depend on how many components
    the optimizer used or how it split one mineral's distribution. With
    mode='assign' (the behavior of earlier versions) each component is
    placed whole in the class that holds its `coercivity_column` value,
    which agrees with integration only when the components lie well inside
    the classes. Typical use is a magnetite/hematite split at a single
    boundary, but any number of classes is supported.

    Parameters
    ----------
    components : pandas.DataFrame
        Tidy component table, e.g. from unmix_backfield_experiments (one row
        per experiment and component).
    boundaries_mT : float or sequence of float
        Coercivity cut point(s) in mT. A single value gives two classes; a
        sequence of k values gives k+1 classes. With mode='assign' a
        component is placed in the class between the cut points that bracket
        its coercivity, and one exactly on a boundary goes to the lower
        class.
    class_names : sequence of str, optional
        Names for the classes, in order of increasing coercivity (length =
        number of boundaries + 1). Defaults to 'class_1', 'class_2', ...;
        for a two-class split you would typically pass e.g.
        ['magnetite', 'hematite'].
    coercivity_column : str
        With mode='assign', the column used to classify each component
        (default 'B_mean_mT').
    proportion_column : str
        Column summed to give each class's remanence fraction (default
        'proportion').
    contribution_column : str
        Column summed to give each class's absolute remanence (fitted
        contributions are component remanences for backfield and IRM
        acquisition curves alike); skipped if the column is absent.
    group_column : str
        Column identifying each specimen/experiment to aggregate within
        (default 'experiment').
    passthrough : sequence of str
        Columns copied through unchanged (first value per group), e.g.
        specimen name and fit statistics. Missing columns are ignored.
    mode : {'integrate', 'assign'}
        'integrate' (default) needs the components' 'location', 'dp' and
        'skew' columns (as unmix_backfield_experiments and
        coercivity_components_table give them); 'assign' needs only
        `coercivity_column`.

    Returns
    -------
    pandas.DataFrame
        One row per group with the passthrough columns and, for each class,
        a '{name}_fraction' column and (when contributions are present) a
        '{name}_remanence' column.
    """
    if mode not in ('integrate', 'assign'):
        raise ValueError("mode must be 'integrate' or 'assign'")
    if mode == 'integrate':
        missing = [col for col in ('location', 'dp', 'skew') if col not in components.columns]
        if missing:
            raise KeyError(f"mode='integrate' needs the component parameters {missing}; "
                           "pass mode='assign' to classify whole components by "
                           f"'{coercivity_column}'")
    elif coercivity_column not in components.columns:
        raise KeyError(f"components has no '{coercivity_column}' column")
    boundaries = np.sort(np.atleast_1d(boundaries_mT).astype(float))
    edges = np.concatenate([[-np.inf], boundaries, [np.inf]])
    n_classes = len(edges) - 1
    if class_names is None:
        class_names = [f'class_{i + 1}' for i in range(n_classes)]
    if len(class_names) != n_classes:
        raise ValueError(f'class_names must have {n_classes} entries '
                         f'({len(boundaries)} boundaries + 1)')
    has_contribution = contribution_column in components.columns

    rows = []
    for group_name, group in components.groupby(group_column):
        row = {group_column: group_name}
        for col in passthrough:
            if col in group.columns:
                row[col] = group[col].iloc[0]
        if mode == 'integrate':
            # share of each component's distribution in each class
            with np.errstate(divide='ignore'):
                log_edges = np.log10(np.clip(edges, 0, None))
            cdf = np.array([[skewnormal_cdf(edge, loc, dp, skew) if np.isfinite(edge)
                             else (0.0 if edge < 0 else 1.0) for edge in log_edges]
                            for loc, dp, skew in group[['location', 'dp', 'skew']].to_numpy(dtype=float)])
            shares = np.diff(cdf, axis=1)
        else:
            b = group[coercivity_column].to_numpy()
            shares = np.column_stack([(b > edges[k]) & (b <= edges[k + 1])
                                      for k in range(n_classes)]).astype(float)
        for k, name in enumerate(class_names):
            row[f'{name}_fraction'] = float(
                np.sum(group[proportion_column].to_numpy(dtype=float) * shares[:, k]))
            if has_contribution:
                row[f'{name}_remanence'] = float(
                    np.sum(group[contribution_column].to_numpy(dtype=float) * shares[:, k]))
        rows.append(row)
    return pd.DataFrame(rows)


def parse_specimen_description(description):
    """
    Parse a MagIC specimens 'description' cell into (text, dict).

    The description convention used here stores free text and a
    machine-readable JSON dictionary separated by ' | '. Legacy cells that
    contain a Python dict repr (from older rockmagpy versions) are parsed
    with ast.literal_eval.

    Parameters
    ----------
    description : str or NaN
        Contents of the description cell.

    Returns
    -------
    tuple
        (text, data) where text is the free-text portion (str, possibly
        empty) and data is the parsed dictionary (possibly empty).
    """
    if description is None or (isinstance(description, float)
                               and np.isnan(description)):
        return '', {}
    description = str(description).strip()
    if not description:
        return '', {}
    text, data = description, {}
    if ' | ' in description:
        candidate_text, candidate_json = description.split(' | ', 1)
        try:
            data = json.loads(candidate_json)
            return candidate_text, data
        except (json.JSONDecodeError, ValueError):
            pass
    for parser in (json.loads, ast.literal_eval):
        try:
            parsed = parser(description)
            if isinstance(parsed, dict):
                return '', parsed
        except (ValueError, SyntaxError):
            continue
    return text, data


def _unmixing_component_record(row):
    """Build the JSON-serializable record for one unmixing component row."""
    record = {
        'component': int(row['component']),
        'B_mean_mT': round(float(row['B_mean_mT']), 2),
        'B_median_mT': round(float(row['B_median_mT']), 2),
        'DP': round(float(row['sd_log']), 4),
        'skew': round(float(row['skew']), 4),
        'proportion': round(float(row['proportion']), 4),
        'contribution': float(row['contribution']),
    }
    if 'B_mean_mT_p2_5' in row.index and pd.notna(row['B_mean_mT_p2_5']):
        record['B_mean_mT_95CI'] = [round(float(row['B_mean_mT_p2_5']), 2),
                                    round(float(row['B_mean_mT_p97_5']), 2)]
        record['proportion_95CI'] = [round(float(row['proportion_p2_5']), 4),
                                     round(float(row['proportion_p97_5']), 4)]
    return record


# Marker written into (and matched from) the JSON 'description' of specimens
# rows that add_unmixing_to_specimens_table(mode='rows') creates, so a re-run
# removes exactly its own previous component rows -- and never an original
# specimen row that merely carries a mode='description' payload or a rem_cmf.
_UNMIXING_ROW_MARKER = 'coercivity_unmixing_component_row'


def _match_specimen_rows(specimens_df, experiment_name, specimen_name):
    """Boolean mask of specimens rows matching an experiment (or specimen).

    An 'experiments' cell may hold a single name or a colon-delimited list,
    so cells are split on ':' and each token compared exactly -- a substring
    match would let experiment 'EXP1' also claim 'EXP10'.
    """
    name = str(experiment_name)
    if 'experiments' in specimens_df.columns:
        mask = specimens_df['experiments'].apply(
            lambda cell: name in str(cell).split(':'))
    else:
        mask = pd.Series(False, index=specimens_df.index)
    if not mask.any() and 'specimen' in specimens_df.columns:
        mask = specimens_df['specimen'] == specimen_name
    return mask


#: the specimens columns of paleomagnetic results (a direction, an intensity,
#: an anisotropy tensor), which a rock-magnetic result never shares a row with
_PALEOMAG_RESULT_PREFIXES = ('dir_dec', 'dir_inc', 'int_abs', 'aniso_s')


def _rock_magnetic_rows(specimens_df, experiment_name):
    """Boolean mask of the rows a rock-magnetic result of an experiment may
    be written to: those that name the experiment (`_match_specimen_rows`)
    and hold no direction, intensity or anisotropy tensor. A specimen row of
    a converted study can list every experiment of the specimen beside its
    directional result; its method codes describe that result."""
    mask = _match_specimen_rows(specimens_df, experiment_name, None)
    columns = [col for col in specimens_df.columns if str(col).startswith(_PALEOMAG_RESULT_PREFIXES)]
    if columns:
        holds = specimens_df[columns].apply(pd.to_numeric, errors='coerce').notna().any(axis=1)
        mask = pd.Series(mask.to_numpy() & ~holds.to_numpy(), index=specimens_df.index)
    return mask


def _specimen_of_experiment(specimens_df, experiment_name):
    """The specimen of the first row that names the experiment, or None."""
    named = _match_specimen_rows(specimens_df, experiment_name, None)
    if named.any() and 'specimen' in specimens_df.columns:
        return specimens_df.loc[named.to_numpy(), 'specimen'].iloc[0]
    return None


# columns that describe a specimen rather than a result: a row added for a
# new result carries these over from the specimen's existing row and nothing
# else (method codes, descriptions and result columns belong to the result)
_SPECIMEN_IDENTITY_COLUMNS = ('specimen', 'sample', 'citations',
                              'weight', 'volume', 'geologic_classes',
                              'geologic_types', 'lithologies')


def _merge_method_codes(existing, codes):
    """Colon-delimited method codes: those in `existing`, then any of `codes`
    (a colon-delimited string) not already among them."""
    merged = []
    for cell in (existing, codes):
        if cell is None or (isinstance(cell, float) and np.isnan(cell)) or cell is pd.NA:
            continue
        for code in str(cell).split(':'):
            code = code.strip()
            if code and code not in merged:
                merged.append(code)
    return ':'.join(merged)


def _specimen_identity_row(specimens_df, specimen_name, experiment_name, method_codes,
                           require_specimen=True):
    """A new specimens row for one experiment's result.

    The row takes the identity columns (`_SPECIMEN_IDENTITY_COLUMNS`) of the
    specimen's first row, never its method codes, description or results,
    and is keyed to `experiment_name` with `method_codes`. With
    `require_specimen`, a specimen that has no row in the table raises a
    ValueError rather than getting a row without its sample and citations.
    """
    row = {}
    own = (specimens_df.loc[specimens_df['specimen'] == specimen_name]
           if 'specimen' in specimens_df.columns else specimens_df.iloc[:0])
    if len(own):
        template = own.iloc[0]
        row = {col: template[col] for col in _SPECIMEN_IDENTITY_COLUMNS
               if col in template.index and pd.notna(template[col])}
    elif require_specimen:
        raise ValueError(
            f"specimen '{specimen_name}' not found in the specimens table, so no row can be "
            f"added for experiment '{experiment_name}'; describe the specimen first")
    row['specimen'] = specimen_name
    row['experiments'] = str(experiment_name)
    row['method_codes'] = method_codes
    return row


def _append_specimen_row(specimens_df, row):
    """The table with `row` (a dict) appended; text columns stay text."""
    for col in ('experiments', 'method_codes', 'description'):
        if col in specimens_df.columns:
            specimens_df[col] = specimens_df[col].astype(object)
    return pd.concat([specimens_df, pd.DataFrame([row])], ignore_index=True)


def _set_row_method_codes(specimens_df, position, codes):
    """Add `codes` to the method codes of the row at `position` (in place)."""
    if 'method_codes' not in specimens_df.columns:
        specimens_df['method_codes'] = pd.Series([None] * len(specimens_df), dtype=object,
                                                 index=specimens_df.index)
    specimens_df['method_codes'] = specimens_df['method_codes'].astype(object)
    col = specimens_df.columns.get_loc('method_codes')
    specimens_df.iloc[position, col] = _merge_method_codes(specimens_df.iloc[position, col], codes)


def _write_description_record(specimens_df, position, record, replaces=()):
    """Merge `record` into the JSON part of the description cell at `position`
    (in place), keeping its free text ('text | JSON' convention).

    Keys that start with one of `replaces` are the writer's own: they are
    removed before `record` is merged, so that a result saved again does not
    keep entries of the earlier save that the new one does not have (a
    fitting window that is no longer used, an uncertainty that is not
    defined). Keys of other writers are kept."""
    if 'description' not in specimens_df.columns:
        specimens_df['description'] = pd.Series([None] * len(specimens_df), dtype=object,
                                                index=specimens_df.index)
    specimens_df['description'] = specimens_df['description'].astype(object)
    col = specimens_df.columns.get_loc('description')
    text, data = parse_specimen_description(specimens_df.iloc[position, col])
    if replaces:
        data = {key: value for key, value in data.items() if not str(key).startswith(tuple(replaces))}
    data.update(_to_native_python(record))
    payload = json.dumps(data)
    specimens_df.iloc[position, col] = f'{text} | {payload}' if text else payload


def _same_transition(old_temp, old_window, new_temp, new_window):
    """Whether two estimates of one experiment, branch and method are of the same transition.

    Each estimate was made in a temperature window (the interval searched or
    fitted); they are of the same transition when each lies inside the
    other's window. A run with two transitions (magnetite near 580 °C and
    hematite near 680 °C) gives two estimates when the window of the second
    is set around its own drop, and they are saved to two rows; refining the
    window of one transition keeps it on its row. An earlier save that did
    not record its window is taken to be the same transition.
    """
    if old_window is None or old_temp is None:
        return True
    old_window = [float(v) for v in old_window]
    return (old_window[0] <= float(new_temp) <= old_window[1]
            and float(new_window[0]) <= float(old_temp) <= float(new_window[1]))


#: the prefixes of the specimens columns that hold a result (not a qualifier of one)
_RESULT_COLUMN_PREFIXES = ('dir_dec', 'dir_inc', 'int_abs', 'hyst_', 'rem_', 'susc_', 'aniso_s', 'critical_temp')


def _holds_results(row):
    """Whether a specimens row holds a number in a result column (a direction, an intensity, a hysteresis,
    remanence or susceptibility parameter, a tensor, a critical temperature)."""
    for column, value in row.items():
        if str(column).startswith(_RESULT_COLUMN_PREFIXES) and str(column) != 'critical_temp_type':
            if pd.notna(pd.to_numeric(pd.Series([value]), errors='coerce').iloc[0]):
                return True
    return False


def _critical_temp_row(specimens_df, experiment_name, specimen_name, method_codes,
                       critical_temp_type, same_estimate):
    """Find or add the specimens row for one critical-temperature estimate.

    A row of the experiment is reused when its description shows it holds
    an earlier save of the same estimate (`same_estimate(description dict)`),
    or when it holds no result and no SM- estimation code yet; a row that
    holds a direction, an intensity or another result (a specimen row of a
    converted study that lists every experiment, say) is never written
    into.
    Otherwise a row is added from the specimen's identity columns, so that
    a second estimate never replaces the first. The row of an earlier save
    of the same estimate is replaced whatever its critical_temp_type: the
    type is the analyst's interpretation of the estimate, which may change.

    Returns
    -------
    specimens_df, position
        The table (with any added row) and the position of the row.
    """
    if 'experiments' in specimens_df.columns:
        matches = np.flatnonzero(specimens_df['experiments'].apply(
            lambda cell: pd.notna(cell) and str(experiment_name) in str(cell).split(':')).to_numpy(dtype=bool))
    else:
        matches = np.array([], dtype=int)
    empty_row = None
    for position in matches:
        row = specimens_df.iloc[position]
        _, data = parse_specimen_description(row.get('description'))
        old_type = row.get('critical_temp_type')
        old_type = None if old_type is None or pd.isna(old_type) or str(old_type).strip() == '' else str(old_type)
        if same_estimate(data):
            return specimens_df, int(position)
        has_temp = pd.notna(pd.to_numeric(pd.Series([row.get('critical_temp')]), errors='coerce').iloc[0])
        has_estimate = any(code.strip().startswith('SM-')
                           for code in str(row.get('method_codes', '')).split(':'))
        if empty_row is None and not has_temp and old_type is None and not has_estimate \
                and not _holds_results(row):
            empty_row = int(position)
    if empty_row is not None:
        return specimens_df, empty_row
    if specimen_name is None or (isinstance(specimen_name, float) and np.isnan(specimen_name)) \
            or str(specimen_name) == '':
        raise ValueError(
            f"no row of experiment '{experiment_name}' can take the estimate and no specimen "
            "name is known to add one")
    specimens_df = _append_specimen_row(
        specimens_df, _specimen_identity_row(specimens_df, specimen_name, experiment_name, method_codes))
    return specimens_df, len(specimens_df) - 1


def add_unmixing_to_specimens_table(specimens_df, components_df, mode='rows',
                                    protocol_code=None):
    """
    Record coercivity unmixing results in a MagIC specimens table.

    Two recording conventions are supported:

    - mode='rows' (default, conformant with the MagIC data model): one new
      specimens row is appended per experiment and component, populating
      the controlled-vocabulary columns rem_cmf (component median field,
      in tesla), rem_cd (component dispersion, log10 units), and
      rem_n_comp (number of components in the model), along with specimen
      identity columns copied from the matching existing row. The full
      parameter set (proportion, skew, confidence intervals, ...) is
      stored as JSON in each new row's 'description' cell. Rows from a
      previous call for the same experiments are replaced.
    - mode='description': the matching existing specimens rows are updated
      in place, storing the complete unmixing model as JSON under the
      'coercivity_unmixing' key in 'description' (any existing free text
      is preserved with a 'text | json' convention readable by
      parse_specimen_description).

    Parameters
    ----------
    specimens_df : pandas.DataFrame
        MagIC specimens table.
    components_df : pandas.DataFrame
        Tidy components table from unmix_backfield_experiments.
    mode : str
        'rows' or 'description'.
    protocol_code : str, optional
        Laboratory-protocol method code of the unmixed curves, written to the
        component rows (e.g. 'LP-IRM-DCD' for a DC demagnetization curve).
        Default None: LP-IRM for an IRM acquisition curve (``curve_type``
        'acquisition' in components_df) and LP-BCR-BF for a backfield curve.
        The curve type is also recorded in the description.

    Returns
    -------
    pandas.DataFrame
        The updated specimens table. With mode='description' the input
        table is also modified in place; with mode='rows' a new table is
        returned (pandas cannot append rows in place).
    """
    assert mode in ('rows', 'description'), \
        "mode must be 'rows' or 'description'"
    if 'description' not in specimens_df.columns:
        specimens_df['description'] = np.nan
    specimens_df['description'] = specimens_df['description'].astype(object)

    if mode == 'description':
        for experiment_name, group in components_df.groupby('experiment'):
            first = group.iloc[0]
            unmix_record = {
                'method': f"rockmagpy_{first['method']}",
                'software_version': pmagpy_version,
                'n_components': int(first['n_components']),
                'r_squared': round(float(first['r_squared']), 5),
                'components': [_unmixing_component_record(row)
                               for _i, row in group.iterrows()],
            }
            mask = _match_specimen_rows(specimens_df, experiment_name,
                                        first['specimen'])
            for idx in specimens_df.index[mask]:
                text, data = parse_specimen_description(
                    specimens_df.at[idx, 'description'])
                data['coercivity_unmixing'] = unmix_record
                payload = json.dumps(data)
                specimens_df.at[idx, 'description'] = (
                    f'{text} | {payload}' if text else payload)
        return specimens_df

    # mode == 'rows': one MagIC specimens row per component.
    # 'experiments' is deliberately NOT copied from the template: the template
    # row may list several experiments (colon-delimited), but a component
    # result derives from just this backfield experiment, so each new row's
    # 'experiments' is set to the single experiment_name below. Copying the
    # full colon-delimited string instead would also break the exact-match
    # cleanup, causing rows to accumulate on re-runs.
    identity_columns = ['specimen', 'sample', 'citations',
                        'result_quality', 'weight', 'volume']
    new_rows = []
    processed_experiments = []
    for experiment_name, group in components_df.groupby('experiment'):
        first = group.iloc[0]
        mask = _match_specimen_rows(specimens_df, experiment_name,
                                    first['specimen'])
        template = (specimens_df.loc[mask].iloc[0]
                    if mask.any() else pd.Series(dtype=object))
        processed_experiments.append(str(experiment_name))
        for _i, row in group.iterrows():
            new_row = {col: template[col] for col in identity_columns
                       if col in template.index and pd.notna(template[col])}
            new_row.setdefault('specimen', first['specimen'])
            new_row.setdefault('experiments', str(experiment_name))
            curve_type = row.get('curve_type', 'backfield')
            if pd.isna(curve_type):
                curve_type = 'backfield'
            new_row['method_codes'] = protocol_code or (
                'LP-IRM' if curve_type == 'acquisition' else 'LP-BCR-BF')
            new_row['software_packages'] = pmagpy_version
            new_row['rem_cmf'] = float(row['B_median_mT']) * 1e-3  # tesla
            new_row['rem_cd'] = float(row['sd_log'])
            new_row['rem_n_comp'] = int(row['n_components'])
            if pd.notna(row.get('Bcr_mT')):
                new_row['rem_bcr'] = float(row['Bcr_mT']) * 1e-3  # tesla
            record = {'coercivity_unmixing': {
                'method': f"rockmagpy_{row['method']}",
                'software_version': pmagpy_version,
                'experiment': str(experiment_name),
                'curve_type': curve_type,
                'record_type': _UNMIXING_ROW_MARKER,
                'n_components': int(row['n_components']),
                'r_squared': round(float(row['r_squared']), 5),
                'component': _unmixing_component_record(row),
            }}
            new_row['description'] = json.dumps(record)
            new_rows.append(new_row)

    # Drop only the component rows a PREVIOUS mode='rows' call created for these
    # experiments. Rows are identified by the explicit marker this function
    # writes, never by a generic 'coercivity_unmixing' string or a populated
    # rem_cmf -- so an original specimen row carrying a mode='description'
    # payload (or an independently populated rem_cmf) is never removed.
    is_previous = specimens_df['description'].astype(str).str.contains(
        _UNMIXING_ROW_MARKER, na=False, regex=False)
    if 'experiments' in specimens_df.columns:
        processed_set = set(processed_experiments)
        # split on ':' so a row is matched whether its 'experiments' cell holds
        # the single experiment_name (as newly written) or a colon-delimited
        # list (e.g. a legacy row from before this fix), without the substring
        # false positives a plain str.contains would introduce
        in_processed = specimens_df['experiments'].apply(
            lambda cell: bool(set(str(cell).split(':')) & processed_set))
        is_previous = is_previous & in_processed
    kept = specimens_df.loc[~is_previous]
    combined = pd.concat([kept, pd.DataFrame(new_rows)], ignore_index=True)
    if 'rem_n_comp' in combined.columns:
        combined['rem_n_comp'] = pd.to_numeric(
            combined['rem_n_comp'], errors='coerce').round().astype('Int64')
    return combined


# Day plot functions
# ------------------------------------------------------------------------------------------------------------------
def plot_day_magic(specimen_data, 
                   by ='specimen',
                   Mr = 'hyst_mr_mass',
                   Ms = 'hyst_ms_mass',
                   Bcr = 'rem_bcr',
                   Bc = 'hyst_bc',
                   **kwargs):
    """
    Function to plot a Day plot from a MagIC specimens table.

    Parameters
    ----------
    specimen_data : pandas.DataFrame
        DataFrame containing the specimens data.
    by : str
        Column name to group by (default is 'specimen').
    Mr : str
        Column name for the remanence (default is 'hyst_mr_mass').
    Ms : str
        Column name for the saturation magnetization (default is 'hyst_ms_mass').
    Bcr : str
        Column name for the coercivity (default is 'hyst_bcr').
    Bc : str
        Column name for the coercivity of remanence (default is 'hyst_bc').
    **kwargs : keyword arguments
        Additional arguments to pass to the plotting function.

    Returns
    -------
    ax : matplotlib.axes.Axes
        The axes object containing the plot.
    """
    summary_sats = specimen_data.groupby(by).agg({Mr: 'mean', Ms: 'mean', Bcr: 'mean', Bc: 'mean'}).reset_index()
    summary_sats = summary_sats.dropna()

    fig, ax = plot_day(Mr = summary_sats[Mr],
                       Ms = summary_sats[Ms],
                       Bcr = summary_sats[Bcr],
                       Bc = summary_sats[Bc], 
                       **kwargs)
    return fig, ax
    
def plot_day(Mr, Ms, Bcr, Bc, 
             Mr_Ms_lower=0.05, Mr_Ms_upper=0.5, Bc_Bcr_lower=1.5, Bc_Bcr_upper=4, 
             plot_day_lines = True, 
             plot_MD_slope=True,
             plot_SP_SD_mixing=[10, 15, 25, 30],
             plot_SD_MD_mixing=True,
             color='black', marker='o', 
             label = 'sample', alpha=1, 
             lc='black', lw=0.5, 
             legend=True, figsize=(8,6),
             show_plot=True, return_figure=True):
    '''
    function to plot given Ms, Mr, Bc, Bcr values either as single values or list/array of values 
        plots Mr/Ms vs Bc/Bcr. 

    Parameters
    ----------
    Ms : float or array-like
        saturation magnetization
    Mr : float or array-like
        remanent magnetization
    Bc : float or array-like
        coercivity
    Bcr : float or array-like
        coercivity of remanence
    color : str, optional
        color of the points. The default is 'black'.
    marker : str, optional
        marker style of the points. The default is 'o'.
    label : str, optional
        label for the points. The default is 'sample'.
    alpha : float, optional
        transparency of the points. The default is 1.
    lc : str, optional
        color of the lines. The default is 'black'.
    lw : float, optional
        line width of the lines. The default is 0.5.
    legend : bool, optional
        whether to show the legend. The default is True.
    figsize : tuple, optional
        size of the figure. The default is (6,6).
    show_plot : bool, optional
        whether to show the plot. The default is True.
    return_figure : bool, optional
        whether to return the figure and axes objects. The default is True, so that a different function (plot_day_MagIC) can use it.

    Returns
    -------
    tuple or None
        - If return_figure is True (default), returns (fig, ax).
        - Otherwise, returns None.

    '''
    # force numpy arrays
    Ms = np.asarray(Ms)
    Mr = np.asarray(Mr)
    Bc = np.asarray(Bc)
    Bcr = np.asarray(Bcr)
    Bcr_Bc = Bcr/Bc
    Mr_Ms = Mr/Ms
    fig, ax = plt.subplots(figsize = figsize)
    # plotting SD, PSD, MD regions
    if plot_day_lines:
        ax.axhline(Mr_Ms_lower, color = lc, lw = lw)
        ax.axhline(Mr_Ms_upper, color = lc, lw = lw)
        ax.axvline(Bc_Bcr_lower, color = lc, lw = lw)
        ax.axvline(Bc_Bcr_upper, color = lc, lw = lw)
        ax.text(1.1, 0.55, 'SD', color = 'k', fontsize = 12)
        ax.text(2.0, 0.06, 'PSD', color = 'k', fontsize = 12)
        ax.text(5.0, 0.006, 'MD', color = 'k', fontsize = 12)
    
    if plot_MD_slope:
        MD_Bcr_Bc = np.linspace(4, 20, 100)
        MD_Mr_Ms = 1/MD_Bcr_Bc * 45/480
        ax.plot(MD_Bcr_Bc, MD_Mr_Ms, color = lc, lw = lw, label = 'MD slope')
    # the SP saturation curve bounds both mixing curves
    Bcr_Bc_SP, Mr_Ms_SP = SP_saturation_curve()
    if len(plot_SP_SD_mixing) > 0:
        ax.plot(Bcr_Bc_SP, Mr_Ms_SP, color = lc, lw = lw, ls='--', label = 'SP saturation curve')
        for i, SP_size in enumerate(plot_SP_SD_mixing):
            mixing_Bcr_Bc, mixing_Mr_Ms = SP_SD_mixture(SP_size)
            # filter out anything above the SP saturation curve
            Mr_Ms_SP_cutoff = np.interp(mixing_Bcr_Bc, Bcr_Bc_SP, Mr_Ms_SP)
            mask = mixing_Mr_Ms < Mr_Ms_SP_cutoff
            mixing_Bcr_Bc = mixing_Bcr_Bc[mask]
            mixing_Mr_Ms = mixing_Mr_Ms[mask]
            ax.plot(mixing_Bcr_Bc, mixing_Mr_Ms, color = 'C'+str(i), lw = lw, ls='--', label = f'SP size {SP_size} nm')
    if plot_SD_MD_mixing:
        # get the SD/MD mixing curve
        mixing_Bcr_Bc, mixing_Mr_Ms = SD_MD_mixture()
        # filter out anything above the SP saturation curve
        Mr_Ms_SP_cutoff = np.interp(mixing_Bcr_Bc, Bcr_Bc_SP, Mr_Ms_SP)
        mask = mixing_Mr_Ms < Mr_Ms_SP_cutoff
        mixing_Bcr_Bc = mixing_Bcr_Bc[mask]
        mixing_Mr_Ms = mixing_Mr_Ms[mask]
        ax.plot(mixing_Bcr_Bc, mixing_Mr_Ms, color = 'k', lw = lw, ls='-.', label = 'SD/MD mixture')
    
    # plot the data
    ax.scatter(Bcr_Bc, Mr_Ms, color = color, marker = marker, label = label, alpha=alpha)
    ax.set_xlim(1, 100)
    ax.set_ylim(0.005, 1)
    ax.set_xscale('log')
    ax.set_yscale('log')
    ax.set_xticks([1, 2, 5, 10, 20, 50, 100], [1, 2, 5, 10, 20, 50, 100])
    ax.set_yticks([0.01, 0.02, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 1], [0.01, 0.02, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 1])
    ax.set_xlabel('B$_{cr}$/B$_{c}$', fontsize=12)
    ax.set_ylabel('M$_{r}$/M$_{s}$', fontsize=12)
    ax.set_title('Day plot', fontsize=14)

    if legend:
        ax.legend(loc='lower right', fontsize=10)
    if show_plot:
        plt.show()
    if return_figure:
        return fig, ax
    return None


def plot_neel_magic(specimen_data, 
                   by ='specimen',
                   Mr = 'hyst_mr_mass',
                   Ms = 'hyst_ms_mass',
                   Bcr = 'rem_bcr',
                   Bc = 'hyst_bc',
                   **kwargs):
    """
    Function to plot a Day plot from a MagIC specimens table.

    Parameters
    ----------
    specimen_data : pandas.DataFrame
        DataFrame containing the specimens data.
    by : str
        Column name to group by (default is 'specimen').
    Mr : str
        Column name for the remanence (default is 'hyst_mr_mass').
    Ms : str
        Column name for the saturation magnetization (default is 'hyst_ms_mass').
    Bcr : str
        Column name for the coercivity (default is 'hyst_bcr').
    Bc : str
        Column name for the coercivity of remanence (default is 'hyst_bc').
    **kwargs : keyword arguments
        Additional arguments to pass to the plotting function.

    Returns
    -------
    ax : matplotlib.axes.Axes
        The axes object containing the plot.
    """
    summary_stats = specimen_data.groupby(by).agg({Mr: 'mean', Ms: 'mean', Bcr: 'mean', Bc: 'mean'}).reset_index()
    summary_stats = summary_stats.dropna()

    ax = plot_neel(Mr = summary_stats[Mr],
                Ms = summary_stats[Ms],
                Bc = summary_stats[Bc], 
                **kwargs)
    return ax


def plot_neel(Mr, Ms, Bc, color='black', marker = 'o', label = 'sample', alpha=1, lc = 'black', lw=0.5, legend=True, axis_scale='linear', figsize = (5, 5)):
    """
    Generate a Néel plot (squareness-coercivity) of Mr/Ms versus Bc from hysteresis data.

    This plot shows the ratio of remanent to saturation magnetization
    (Mr/Ms) plotted against the coercivity (Bc). It is useful for 
    characterizing magnetic domain states in rock magnetic samples.

    Parameters
    ----------
    Mr : array-like
        Saturation remanence values of the samples.
    Ms : array-like
        Saturation magnetization values of the samples.
    Bc : array-like
        Coercivity values of the samples.
    color : str, optional
        Color of the scatter points. Default is "black".
    marker : str, optional
        Marker style for scatter points. Default is "o".
    label : str, optional
        Label for the sample to be displayed in the legend. Default is "sample".
    alpha : float, optional
        Transparency of the scatter points. Default is 1 (opaque).
    lc : str, optional
        Color of the grid lines. Default is "black".
    lw : float, optional
        Line width of the grid lines. Default is 0.5.
    legend : bool, optional
        Whether to show the legend. Default is True.
    axis_scale : str, optional
        Scale for both axes: "linear" or "log". Default is "linear".
    figsize : tuple of int, optional
        Figure size in inches (width, height). Default is (5, 5).

    Returns
    -------
    matplotlib.axes.Axes
        The matplotlib axes object containing the plot.
    """
    assert axis_scale in ['linear', 'log'], "axis_scale must be 'linear' or 'log'"
    # force numpy arrays
    Ms = np.asarray(Ms)
    Mr = np.asarray(Mr)
    Bc = np.asarray(Bc)
    Mr_Ms = Mr/Ms
    _, ax = plt.subplots(figsize = figsize)
    ax.scatter(Bc, Mr_Ms, color = color, marker = marker, label = label, alpha=alpha, zorder = 100)
    ax.set_xlabel('B$_c$ (T)', fontsize=12)
    ax.set_ylabel('M$_r$/M$_s$', fontsize=12)
    if axis_scale == 'linear':
        ax.set_xscale('linear')   
        ax.set_yscale('linear')
    else:
        ax.set_xscale('log')   
        ax.set_yscale('log')
    if legend:
        ax.legend(loc='upper left', fontsize=12)

    ax.grid(True, which='both', linestyle='--', linewidth=lw, color=lc)
    return ax



def Langevin(alpha):
    '''
    Langevin function

    Parameters
    ----------
    alpha : float
        Langevin alpha value

    Returns
    -------
    L : float
        Langevin function value
    '''
    return 1 / np.tanh(alpha) - 1 / alpha


def magnetite_Ms(T):
    '''
    Magnetite saturation magnetization calculation

    Parameters
    ----------
    T : float
        temperature in Celsius

    Returns
    -------
    Ms : float
        saturation magnetization value
    '''
    return 737.384 * 51.876 * (580 - T)**0.4


def chi_SP(SP_size, T):
    '''
    SP size distribution function

    Parameters
    ----------
    SP_size : float
        size of the superparamagnetic particle in nm
    T : float
        temperature in Kelvin

    Returns
    -------
    chi : float
        susceptibility value
    '''
    mu0 = 4 * np.pi * 1e-7
    k = 1.38064852e-23
    Ms = magnetite_Ms(T - 273.15)
    V = 4/3*np.pi*(SP_size/2)**3 / 1e27
    return mu0 * V * Ms**2 / 3 / k / T


def SP_SD_mixture(SP_size, SD_Mr_Ms = 0.5, SD_Bcr_Bc = 1.25, X_sd = 3, T = 300):
    '''
    function to calculate the SP/SD mixture curve according to Dunlop (2002)

    Parameters
    ----------
    SP_size : float
        size of the superparamagnetic particle in nm
    SD_Mr_Ms : float, optional
        remanent to saturation magnetization ratio. The default is 0.5.
    SD_Bcr_Bc : float, optional
        remanent coercivity to coercivity ratio. The default is 1.25.
    X_sd : float, optional
        approximate Mrs/Bc slope. The default is 3 for magnetite
    T : float, optional
        temperature in Kelvin. The default is 300.

    Returns
    -------
    Bcr_Bc : numpy.ndarray
        coercivity ratio array
    Mrs_Ms : numpy.ndarray
        saturation magnetization ratio array
    '''
    f_sd = 1/np.logspace(0, 2, 100)
    f_sp = 1 - f_sd
    Mrs_Ms = f_sd * SD_Mr_Ms
    X_sp = chi_SP(SP_size, T)
    Bcr_Bc = 1 / (f_sd * X_sd / (f_sd * X_sd + f_sp * X_sp)) * SD_Bcr_Bc

    return Bcr_Bc, Mrs_Ms


def SP_saturation_curve(SD_Mr_Ms=0.5, SD_Bcr_Bc = 1.25):
    '''
    function to calculate the SP saturation curve according to Dunlop (2002)

    Parameters
    ----------
    SD_Mr_Ms : float, optional
        saturation magnetization ratio. The default is 0.5.
    SD_Bcr_Bc : float, optional
        remanence coercivity to coercivity ratio. The default is 1.25.
    Returns
    -------
    Bcr_Bc : numpy.ndarray
        coercivity ratio array
    Mrs_Ms : numpy.ndarray
        saturation magnetization ratio array
    '''
    f_sp = np.linspace(0, 1/3, 100)
    f_sd = 1 - f_sp
    Mrs_Ms = f_sd * SD_Mr_Ms
    Bcr_Bc = 1 / (1 - (f_sp/f_sd) / SD_Mr_Ms) * SD_Bcr_Bc
    return Bcr_Bc, Mrs_Ms


def SD_MD_mixture(Mr_Ms_SD = 0.5, Mr_Ms_MD = 0.019,
                  Bc_SD = 400, Bc_MD = 43,
                  Bcr_SD = 500, Bcr_MD = 230,
                  X_sd = 0.6, X_MD = 0.209,
                  Xr_SD = 0.48, Xr_MD = 0.039):
    '''
    function to calculate the SD/MD mixture curve according to Dunlop (2002)

    Parameters
    ----------
    Mr_Ms_SD : float
        remanent to saturation magnetization ratio for SD. The default is 0.5.
    Mr_Ms_MD : float
        remanent to saturation magnetization ratio for MD. The default is 0.019.
    Bc_SD : float
        coercivity for SD. The default is 400.
    Bc_MD : float
        coercivity for MD. The default is 43.
    Bcr_SD : float
        coercivity of remanence for SD. The default is 500.
    Bcr_MD : float
        coercivity of remanence for MD. The default is 230.
    X_sd : float
        approximate Mrs/Bc slope for SD. The default is 0.6.
    X_MD : float
        approximate Mrs/Bc slope for MD. The default is 0.209.
    Xr_SD : float
        approximate Mrs/Bcr slope for SD. The default is 0.48.
    Xr_MD : float
        approximate Mrs/Bcr slope for MD. The default is 0.039.

    Returns
    -------
    Bcr_Bc : numpy.ndarray
        coercivity ratio array
    Mrs_Ms : numpy.ndarray
        saturation magnetization ratio array

    * the default values are fro the IRM database
    '''
    f_sd = np.linspace(0, 1, 100)
    f_md = 1 - f_sd
    Mrs_Ms = f_sd * Mr_Ms_SD + f_md * Mr_Ms_MD
    Bc = (f_sd * X_sd * Bc_SD + f_md * X_MD * Bc_MD) / (f_sd * X_sd + f_md * X_MD)
    Bcr = (f_sd * Xr_SD * Bcr_SD + f_md * Xr_MD * Bcr_MD) / (f_sd * Xr_SD + f_md * Xr_MD)
    Bcr_Bc = Bcr / Bc
    return Bcr_Bc, Mrs_Ms
