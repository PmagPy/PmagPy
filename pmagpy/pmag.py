import bisect
import math
import os
import sys
import time
import importlib
import warnings

import numpy as np
from numpy import linalg
import pandas as pd
from .mapping import map_magic
from pmagpy import contribution_builder as cb
from . import find_pmag_dir
from pmag_env import set_env
# SPD.lib.leastsq_jacobian (Arai curvature) pulls in scipy.optimize, about a
# quarter of the time it takes to import this module; it is imported by
# get_curve() when needed.

WARNINGS = {'cartopy': False}


def _resolve_rng(random_seed):
    """Return a numpy random Generator.

    Parameters
    ----------
    random_seed : None, int, or numpy.random.Generator
        If None, returns a Generator with fresh entropy (non-reproducible).
        If int, returns a seeded Generator (reproducible).
        If already a Generator, returns it unchanged. This allows parent
        functions to thread a single Generator through call chains via the
        same ``random_seed`` parameter, keeping one shared RNG state.

    Raises
    ------
    TypeError
        If random_seed is not None, an integer, or a numpy.random.Generator.
    """
    if random_seed is None or isinstance(random_seed, (int, np.integer)):
        return np.random.default_rng(random_seed)
    if isinstance(random_seed, np.random.Generator):
        return random_seed
    raise TypeError(
        f"random_seed must be None, an int, or a numpy.random.Generator, "
        f"got {type(random_seed).__name__}"
    )


def get_version():
    """
    Determines the version of PmagPy installed on your machine.

    Returns
    -------
    version : string of pmagpy version, such as "pmagpy-3.8.8"
        
    Examples
    --------
    >>> pmag.get_version()
    'pmagpy-4.2.106'
    """
    version = find_pmag_dir.get_version()
    return version


def sort_diclist(undecorated, sort_on):
    """
    Sort a list of dictionaries by the value in each dictionary for the sorting key.

    Parameters
    ----------
    undecorated : list of dicts
    sort_on : str, numeric
        key that is present in all dicts to sort on

    Returns
    -------
    Ordered list of dicts

    Examples
    --------
    >>> lst = [{'key1': 10, 'key2': 2}, {'key1': 1, 'key2': 20}]
    >>> sort_diclist(lst, 'key1')
    [{'key2': 20, 'key1': 1}, {'key2': 2, 'key1': 10}]
    >>> sort_diclist(lst, 'key2')
    """
    decorated = [(len(dict_[sort_on]) if hasattr(dict_[sort_on], '__len__') else dict_[
                  sort_on], index) for (index, dict_) in enumerate(undecorated)]
    decorated.sort()
    return[undecorated[index] for (key, index) in decorated]


def get_dictitem(In, k, v, flag, float_to_int=False):
    """ 
    Returns a list of dictionaries from list In with key (k)  = value (v) . 
    
    CASE INSENSITIVE # allowed keywords:
        requires that the value of k in the dictionaries contained in In be castable to string and requires that v be castable to a string if flag is T,F, 
        has or not and requires they be castable to float if flag is eval, min, or max.
        float_to_int goes through the relvant values in In and truncates them,
        (like "0.0" to "0") for evaluation, default is False

    Parameters
    ----------
    In : list of dictionaries
    k : key to test
    v : key value to test
    flag : [T,F,has, or not]
    float_to int : if True, truncates to integer
    
    Returns
    -------
    List of dictionaries that meet conditions
        
    Examples
    --------
    >>> In=[{'specimen':'abc01b01','dec':'10.3','inc':'43','int':'5.2e-6'},  
         {'specimen':'abc01b02','dec':'12.3','inc':'42','int':'4.9e-6'}]
    >>> k = 'specimen'
    >>> v = 'abc01b02'
    >>> flag='T'
    >>> get_dictitem(In,k,v,flag)
    [{'specimen': 'abc01b02', 'dec': '12.3', 'inc': '42', 'int': '4.9e-6'}]
    """
    if float_to_int:
        try:
            v = str(math.trunc(float(v)))
        except ValueError:  # catches non floatable strings
            pass
        except TypeError:  # catches None
            pass
        fixed_In = []
        for dictionary in In:
            if k in dictionary:
                val = dictionary[k]
                try:
                    val = str(math.trunc(float(val)))
                except ValueError:  # catches non floatable strings
                    pass
                except TypeError:  # catches None
                    pass
                dictionary[k] = val
            fixed_In.append(dictionary)
        In = fixed_In
    if flag == "T":
        # return that which is
        return [dictionary for dictionary in In if k in list(dictionary.keys()) and str(dictionary[k]).lower() == str(v).lower()]
    if flag == "F":
        # return that which is not
        return [dictionary for dictionary in In if k in list(dictionary.keys()) and str(dictionary[k]).lower() != str(v).lower()]
    if flag == "has":
        # return that which is contained
        return [dictionary for dictionary in In if k in list(dictionary.keys()) and str(v).lower() in str(dictionary[k]).lower()]
    if flag == "not":
        # return that which is not contained
        return [dictionary for dictionary in In if k in list(dictionary.keys()) and str(v).lower() not in str(dictionary[k]).lower()]
    if flag == "eval":
        A = [dictionary for dictionary in In if k in list(dictionary.keys(
        )) and dictionary[k] != '']  # find records with no blank values for key
        # return that which is
        return [dictionary for dictionary in A if k in list(dictionary.keys()) and float(dictionary[k]) == float(v)]
    if flag == "min":
        A = [dictionary for dictionary in In if k in list(dictionary.keys(
        )) and dictionary[k] != '']  # find records with no blank values for key
        # return that which is greater than
        return [dictionary for dictionary in A if k in list(dictionary.keys()) and float(dictionary[k]) >= float(v)]
    if flag == "max":
        A = [dictionary for dictionary in In if k in list(dictionary.keys(
        )) and dictionary[k] != '']  # find records with no blank values for key
        # return that which is less than
        return [dictionary for dictionary in A if k in list(dictionary.keys()) and float(dictionary[k]) <= float(v)]
    if flag == 'not_null':
        return [dictionary for dictionary in In if dictionary[k]]


def get_dictkey(In, k, dtype):
    """
    Returns list of given key (k) from input list of dictionaries (In) in data typed dtype.
    
    Parameters
    ----------
    In : list of dictionaries to work on
    k : key to return
    dtype : str
        "" : returns string value
        "f" : returns float
        "int" : returns integer
    
    Returns
    -------
    Out : List of values of the key specified to return
        
    Examples
    --------
    >>> In=[{'specimen':'abc01b01','dec':'10.3','inc':'43','int':'5.2e-6'},  
         {'specimen':'abc01b02','dec':'12.3','inc':'42','int':'4.9e-6'}]
    >>> k = 'specimen'
    >>> dtype = ''
    >>> get_dictkey(In,k,dtype)
    ['abc01b01', 'abc01b02']
    """
    Out = []
    for d in In:
        if dtype == '':
            Out.append(d[k])
        if dtype == 'f':
            if d[k] == "":
                Out.append(0)
            elif d[k] is None:
                Out.append(0)
            else:
                Out.append(float(d[k]))
        if dtype == 'int':
            if d[k] == "":
                Out.append(0)
            elif d[k] is None:
                Out.append(0)
            else:
                Out.append(int(d[k]))
    return Out


def find(f, seq):
    """
    Returns input value (f) if it is in the given array (seq). 
    
    Parameters 
    ----------
    f : string value
    seq : array of strings

    Returns
    -------
    String value 'f' if it is found in seq.
        
    Examples
    --------
    >>> A = ['11', '12', '13', '14']
    >>> find('11',A)
    '11'
    """
    for item in seq:
        if f in item:
            return item
    return ""


#: sample orientation methods in order of preference (set_priorities, sample_orientation)
SO_PRIORITY = ('SO-SUN', 'SO-GPS-DIFF', 'SO-SUN-SIGHT', 'SO-SIGHT', 'SO-SIGHT-BS',
               'SO-CMD-NORTH', 'SO-MAG', 'SO-SM', 'SO-REC', 'SO-V', 'SO-CORE', 'SO-NO')


def _number(value):
    """value as a float, NaN when it is blank or not a number"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return np.nan


def sample_orientation(rows, sample='', data_model=3):
    """
    Choose a sample's orientation from its rows of a samples table.

    A samples table may hold several rows for one sample: its field
    orientation, one row per orientation method, and rows of results (a
    sample mean direction) that carry the sample's method codes but no
    azimuth or dip. The numbers decide: only rows that give both azimuth and
    dip are used, and rows flagged orientation_quality 'b' are skipped. The
    first such row is used. Method codes only break a tie between such rows:
    a row whose orientation method ranks higher in SO_PRIORITY (SO-SUN before
    SO-MAG, ...) is used before the first, and rows that give a different
    orientation are reported. The bedding is that of the chosen row or,
    failing that, of the first other row of the sample that gives both
    bed_dip_direction and bed_dip.

    Parameters
    ----------
    rows : list of dicts, the sample's rows
    sample : sample name, for the warnings
    data_model : 3 (azimuth, dip, method_codes, orientation_quality) or 2
        (sample_azimuth, sample_dip, magic_method_codes,
        sample_orientation_flag, sample_bed_dip_direction, sample_bed_dip)

    Returns
    -------
    dict with azimuth, dip, bed_dip_direction and bed_dip (NaN where not
    given), method_codes (the SO- codes of the chosen row), row (the chosen
    row, or None when no row gives an azimuth and dip) and warnings (a list
    of messages about rows that disagree)
    """
    if data_model == 3:
        az_key, dip_key, meth_key, or_key = 'azimuth', 'dip', 'method_codes', 'orientation_quality'
        bed_dir_key, bed_dip_key = 'bed_dip_direction', 'bed_dip'
    else:
        az_key, dip_key, meth_key, or_key = 'sample_azimuth', 'sample_dip', 'magic_method_codes', 'sample_orientation_flag'
        bed_dir_key, bed_dip_key = 'sample_bed_dip_direction', 'sample_bed_dip'
    rows = [row for row in rows if str(row.get(or_key, '')).strip() != 'b']
    result = {'azimuth': np.nan, 'dip': np.nan, 'bed_dip_direction': np.nan, 'bed_dip': np.nan,
              'method_codes': [], 'row': None, 'warnings': []}
    candidates = []
    for position, row in enumerate(rows):
        azimuth, dip = _number(row.get(az_key)), _number(row.get(dip_key))
        if np.isnan(azimuth) or np.isnan(dip):
            continue
        codes = [code.strip() for code in str(row.get(meth_key, '') or '').split(':')]
        so_codes = [code for code in codes if code.startswith('SO-')]
        ranks = [SO_PRIORITY.index(code) for code in so_codes if code in SO_PRIORITY]
        candidates.append((min(ranks) if ranks else len(SO_PRIORITY), position, row, so_codes, azimuth, dip))
    chosen = None
    if candidates:
        candidates.sort(key=lambda candidate: (candidate[0], candidate[1]))
        _, _, chosen, codes, azimuth, dip = candidates[0]
        result.update(azimuth=azimuth, dip=dip, method_codes=codes, row=chosen)
        others = {(round(c[4], 1), round(c[5], 1)) for c in candidates} - {(round(azimuth, 1), round(dip, 1))}
        if others:
            result['warnings'].append('sample {}: {} orientation rows disagree; azimuth/dip {:g}/{:g} ({}) was used'.format(
                sample, len(candidates), azimuth, dip, ':'.join(codes) or 'no SO- method'))
    bed_rows = ([chosen] if chosen is not None else []) + [row for row in rows if row is not chosen]
    beddings = [(_number(row.get(bed_dir_key)), _number(row.get(bed_dip_key))) for row in bed_rows]
    beddings = [b for b in beddings if not (np.isnan(b[0]) or np.isnan(b[1]))]
    if beddings:
        result['bed_dip_direction'], result['bed_dip'] = beddings[0]
        if len({(round(d, 1), round(b, 1)) for d, b in beddings}) > 1:
            result['warnings'].append('sample {}: its rows give different bedding; dip direction/dip {:g}/{:g} was used'.format(
                sample, beddings[0][0], beddings[0][1]))
    return result


def get_orient(samp_data, er_sample_name, **kwargs):
    """
    Returns orientation and orientation method of input sample (er_sample_name).

    The orientation is chosen by sample_orientation: from the sample's rows
    that give an azimuth and dip, by orientation method (SO_PRIORITY), with
    the bedding of another row of the sample where the chosen row has none.

    Parameters
    ----------
    samp_data : PmagPy list of dicts or pandas DataFrame
    er_sample_name : string for the sample name
    data_model : 3 for MagIC 3 column names (keyword; default data model 2)

    Returns
    -------
    orient : the chosen row of the sample (a copy), with its bedding filled in
        from another row where it has none; without an oriented row, the
        sample's first row (not flagged bad), or a blank record
    az_type : the highest-ranked orientation method (SO_PRIORITY) of the chosen
        row, or 'SO-NO' when it has none
    """
    if isinstance(samp_data, pd.DataFrame):
        samp_data = (samp_data.T.apply(dict))
    data_model = 3 if kwargs.get('data_model') == 3 else 2
    if data_model == 3:
        samp_key, az_key, dip_key, disc_key = 'sample', 'azimuth', 'dip', 'description'
        bed_dir_key, bed_dip_key, or_key = 'bed_dip_direction', 'bed_dip', 'orientation_quality'
    else:
        samp_key, az_key, dip_key, disc_key = 'er_sample_name', 'sample_azimuth', 'sample_dip', 'sample_description'
        bed_dir_key, bed_dip_key, or_key = 'sample_bed_dip_direction', 'sample_bed_dip', 'sample_orientation_flag'
    rows = get_dictitem(samp_data, samp_key, er_sample_name, 'T')
    choice = sample_orientation(rows, er_sample_name, data_model)
    for warning in choice['warnings']:
        print('-W- ' + warning)
    if choice['row'] is None:
        print("no orientation data for sample ", er_sample_name)
        usable = [row for row in rows if str(row.get(or_key, '')).strip() != 'b']
        orient = dict(usable[0]) if usable else {samp_key: er_sample_name, az_key: "", dip_key: "", disc_key: ""}
        return orient, "SO-NO"
    orient = dict(choice['row'])
    if not np.isnan(choice['bed_dip']):
        orient[bed_dir_key], orient[bed_dip_key] = choice['bed_dip_direction'], choice['bed_dip']
    codes = choice['method_codes']
    ranked = [code for code in SO_PRIORITY if code in codes]
    az_type = ranked[0] if ranked else 'SO-NO'
    return orient, az_type


def EI(inc):
    """
    Given a mean inclination value of a distribution of directions, this
    function calculates the expected elongation of this distribution using a
    best-fit polynomial of the TK03 GAD secular variation model (Tauxe and
    Kent, 2004).

    Parameters
    ----------
    inc : Integer or float
        Inclination in degrees.

    Returns
    -------
    elongation : float

    Examples
    ---------
    >>> pmag.EI(20)
    2.4863973732
    >>> pmag.EI(90)
    1.0241570135500004
    """
    poly_tk03 = [3.15976125e-06,  -3.52459817e-04,  -
                 1.46641090e-02,   2.89538539e+00]
    return poly_tk03[0] * inc**3 + poly_tk03[1] * inc**2 + poly_tk03[2] * inc + poly_tk03[3]


def find_f(data):
    """
    Given a distribution of directions, this function determines parameters
    (elongation, inclination, flattening factor, and elongation direction) that
    are consistent with the TK03 secular variation model.

    Parameters
    ----------
    data : array of declination, inclination pairs

    Returns
    -------
    Es : list of elongation values
    Is : list of inclination values
    Fs : list of flattening factors
    V2s : list of elongation directions (relative to the distribution)

    The function will return a zero list ([0]) for each of these parameters if the directions constitute a pathological distribution.

    Examples
    --------
    >>> directions = np.array([[140,21],[127,23],[142,19],[136,22]])
    >>> Es, Is, Fs, V2s = pmag.find_f(directions)
    """
    rad = np.pi/180.
    Es, Is, Fs, V2s = [], [], [], []
    ppars = doprinc(data)
    D = ppars['dec']
    data=np.array(data)
    Decs, Incs = data.transpose()[0], data.transpose()[1]
    Tan_Incs = np.tan(Incs * rad)
    for f in np.arange(1., .2, -.01):
        U = np.arctan((1./f) * Tan_Incs)/ rad
        fdata = np.array([Decs, U]).transpose()
        ppars = doprinc(fdata)
        Fs.append(f)
        Es.append(ppars["tau2"] / ppars["tau3"])
        ang = angle([D, 0], [ppars["V2dec"], 0])
        if 180. - ang < ang:
            ang = 180. - ang
        V2s.append(ang)
        Is.append(abs(ppars["inc"]))
        if EI(abs(ppars["inc"])) <= Es[-1]:
            del Es[-1]
            del Is[-1]
            del Fs[-1]
            del V2s[-1]
            if len(Fs) > 0:
                for f in np.arange(Fs[-1], .2, -.005):
                    U = np.arctan((1./ f) * Tan_Incs)/ rad
                    fdata = np.array([Decs, U]).transpose()
                    ppars = doprinc(fdata)
                    Fs.append(f)
                    Es.append(ppars["tau2"] / ppars["tau3"])
                    Is.append(abs(ppars["inc"]))
                    ang = angle([D, 0], [ppars["V2dec"], 0])
                    if 180. - ang < ang:
                        ang = 180. - ang
                    V2s.append(ang)
                    if EI(abs(ppars["inc"])) <= Es[-1]:
                        return Es, Is, Fs, V2s
    return [0], [0], [0], [0]

  
def convert_lat(Recs, data_model=2.5):
    """
    Derive paleolatitude from latitude, an existing value, or inclination.
    
    Parameters
    ----------
    Recs : list of dictionaries
        Ages used for latitude selection must be in Ma.
    data_model : float
        Use 3 for DM3 fields; the default preserves legacy field behavior.
    
    Returns
    -------
    New : list of dictionaries with the estimate in paleolat (DM3) or model_lat
    """
    New = []
    for rec in Recs:
        if data_model == 3:
            if (rec.get('age') not in ('', None) and float(rec['age']) < 5.
                    and rec.get('lat') not in ('', None)):
                rec['paleolat'] = rec['lat']
            elif rec.get('paleolat') not in ('', None):
                pass
            elif rec.get('model_lat') not in ('', None):
                rec['paleolat'] = rec['model_lat']
            elif rec.get('dir_inc') not in ('', None):
                rec['paleolat'] = '%7.1f' % plat(float(rec['dir_inc']))
            else:
                continue
            New.append(rec)
            continue
        if 'model_lat' in list(rec.keys()) and rec['model_lat'] != "":
            New.append(rec)
        elif 'average_age' in list(rec.keys()) and rec['average_age'] != "" and float(rec['average_age']) <= 5.:
            if 'site_lat' in list(rec.keys()) and rec['site_lat'] != "":
                rec['model_lat'] = rec['site_lat']
                New.append(rec)
        elif 'average_inc' in list(rec.keys()) and rec['average_inc'] != "":
            rec['model_lat'] = '%7.1f' % (plat(float(rec['average_inc'])))
            New.append(rec)
    return New


def convert_ages(Recs, data_model=3, precision=4):
    r"""
    Converts ages and their bounds and uncertainties to Millions of years ago, Ma.
    AD dates are converted to years before present with present as 1950,
    the BP convention also used by age_to_BP. Converting an AD range reverses
    its order, so age_low and age_high are swapped to keep age_low the younger
    bound.
    
    Parameters
    ----------
    Recs : list of dictionaries in data model by data_model
    data_model : MagIC data model (default is 3)
    precision : number of digits after the decimal in scientific notation

    Raises
    ------
    ValueError
        If an age has a missing or unsupported unit.
    
    Returns
    -------
    New : list of dictionaries with the converted ages
    
    Examples 
    --------
    >>> sites = pd.read_csv('data_files/convert_ages/sites.txt',sep='\t',header=1) # create a dataframe from example file
    >>> sites_age = sites.dropna(subset=['age'])     # drop all rows that have nan in the age column since our function does not work with nans
    >>> sites_dict = sites_age.to_dict('records')    # 'records' to return list like values within dict
    >>> sites_ages_converted = pmag.convert_ages(sites_dict)
    >>> sites_ages_converted_df = pd.DataFrame.from_dict(sites_ages_converted)   # convert new age converted list of dictionaries back to a dataframe
    >>> print('ORIGINAL FILE: \n',sites_age['age'].head())
    >>> print('CONVERTED AGES FILE: \n',sites_ages_converted_df['age'].head());   
    ORIGINAL FILE: 
    1    100.0
    3    625.0
    5    625.0
    7    750.0
    9    800.0
    Name: age, dtype: float64
    CONVERTED AGES FILE: 
     0    1.8500e-03
    1    1.3250e-03
    2    1.3250e-03
    3    1.2000e-03
    4    1.1500e-03
    Name: age, dtype: object
    """
    if data_model == 3:
        site_key = 'site'
        agekey = "age"
        keybase = ""
    else:
        site_key = 'er_site_names'
        agekey = find('age', list(rec.keys()))
        if agekey != "":
            keybase = agekey.split('_')[0] + '_'

    unit_scales = {
        'Ga': 1000., 'Ma': 1., 'ka': 0.001, 'Ka': 0.001,
        'Years AD (+/-)': 1e-6, 'Years Cal AD (+/-)': 1e-6,
        'Years BP': 1e-6, 'Years Cal BP': 1e-6,
    }
    ad_units = ('Years AD (+/-)', 'Years Cal AD (+/-)')
    New = []
    for rec in Recs:
        age = ''
        if rec.get(keybase + 'age', '') != "":
            age = float(rec[keybase + "age"])
        elif rec.get(keybase + 'age_low', '') != "" and rec.get(keybase + 'age_high', '') != '':
            age = np.mean([float(rec[keybase + 'age_high']),
                           float(rec[keybase + "age_low"])])
        if age != '':
            unit = rec.get(keybase + 'age_unit', '')
            if unit not in unit_scales:
                raise ValueError("Unsupported or missing age unit: {}".format(unit))
            converted = {}
            for field in ('age', 'age_low', 'age_high', 'age_sigma'):
                value = age if field == 'age' else rec.get(keybase + field, '')
                if value != '':
                    value = float(value)
                    if unit in ad_units and field != 'age_sigma':
                        value = age_to_BP(value, unit)
                    converted[field] = value * unit_scales[unit]
            if unit in ad_units and ('age_low' in converted or 'age_high' in converted):
                # a later AD year is a younger age, so the bounds swap
                converted['age_low'], converted['age_high'] = (
                    converted.get('age_high', ''), converted.get('age_low', ''))
            for field, value in converted.items():
                if value != '':
                    rec[keybase + field] = '%10.*e' % (precision, value)
                else:
                    rec[keybase + field] = ''
            rec[keybase + 'age_unit'] = 'Ma'
            New.append(rec)
        else:
            if 'site_key' in list(rec.keys()):
                print('problem in convert_ages:', rec['site_key'])
            elif 'er_site_name' in list(rec.keys()):
                print('problem in convert_ages:', rec['site_key'])
            else:
                print('problem in convert_ages:', rec)
        if len(New) == 0:
            print('no age key:', rec)
    return New


# Converting from 2.5 --> 3.0

def convert_meas_2_to_3(meas_data_2):
    NewMeas = []
# step through records
    for rec in meas_data_2:
        NewMeas.append(map_magic.convert_meas('magic3', rec))
    return NewMeas


def convert_items(data, mapping):
    """
    This function maps a given set of dictionsaries to the new given map and outputs an updated dictionary.
    
    Parameters
    ----------
    data : list of dicts (each dict a record for one item)
    mapping : mapping with column names to swap into the records
        
    Returns
    -------
    new_recs : updated list of dicts
    """
    new_recs = []
    for rec in data:
        new_rec = map_magic.mapping(rec, mapping)
        new_recs.append(new_rec)
    return new_recs


def convert_directory_2_to_3(meas_fname="magic_measurements.txt", input_dir=".",
                             output_dir=".", meas_only=False, data_model=None):
    """
    Convert 2.0 measurements file into 3.0 measurements file.
    Merge and convert specimen, sample, site, and location data.
    Also translates criteria data and the rock magnetic tables
    (rmag_anisotropy, rmag_hysteresis, rmag_remanence, rmag_susceptibility,
    rmag_results -> rows of specimens/samples/sites, see convert_rmag_2_to_3).

    Parameters
    ----------
    meas_name : name of measurement file (do not include full path,
        default is "magic_measurements.txt")
    input_dir : name of input directory (default is ".")
    output_dir : name of output directory (default is ".")
    meas_only : boolean, convert only measurement data (default is False)
    data_model : data_model3.DataModel object (default is None)

    Returns
    -------
    NewMeas : 3.0 measurements data (output of pmag.convert_items)
    upgraded : list of files successfully upgraded to 3.0
    no_upgrade: list of 2.5 files not upgraded to 3.0
    """
    convert = {'specimens': map_magic.spec_magic2_2_magic3_map,
               'samples': map_magic.samp_magic2_2_magic3_map,
               'sites': map_magic.site_magic2_2_magic3_map,
               'locations': map_magic.loc_magic2_2_magic3_map,
               'ages': map_magic.age_magic2_2_magic3_map}
    full_name = os.path.join(input_dir, meas_fname)
    if not os.path.exists(full_name):
        print("-W- {} is not a file".format(full_name))
        return False, False, False
    # read in data model 2.5 measurements file
    data2, filetype = magic_read(full_name)
    # convert list of dicts to 3.0
    NewMeas = convert_items(data2, map_magic.meas_magic2_2_magic3_map)
    # write 3.0 output to file
    ofile = os.path.join(output_dir, 'measurements.txt')
    magic_write(ofile, NewMeas, 'measurements')
    upgraded = []
    if os.path.exists(ofile):
        print("-I- 3.0 format measurements file was successfully created: {}".format(ofile))
        upgraded.append("measurements.txt")
    else:
        print("-W- 3.0 format measurements file could not be created")
    #
    no_upgrade = []
    if not meas_only:
        # try to convert specimens, samples, sites, & locations
        for dtype in ['specimens', 'samples', 'sites', 'locations', 'ages']:
            mapping = convert[dtype]
            res = convert_and_combine_2_to_3(
                dtype, mapping, input_dir, output_dir, data_model)
            if res:
                upgraded.append(res)
        # try to upgrade criteria file
        if os.path.exists(os.path.join(input_dir, 'pmag_criteria.txt')):
            crit_file = convert_criteria_file_2_to_3(input_dir=input_dir,
                                                     output_dir=output_dir,
                                                     data_model=data_model)[0]
            if crit_file:
                upgraded.append(crit_file)
            else:
                no_upgrade.append("pmag_criteria.txt")
        # rock magnetic tables -> rows of specimens (samples, sites)
        rmag_done, rmag_written, rmag_left = convert_rmag_2_to_3(input_dir, output_dir, data_model)
        if rmag_done:
            print("-I- {} -> {}".format(", ".join(rmag_done), ", ".join(
                "{} {} rows".format(n, dtype) for dtype, n in rmag_written.items()) or "no rows"))
        for dtype in rmag_written:
            if dtype + ".txt" not in upgraded:
                upgraded.append(dtype + ".txt")
        no_upgrade.extend(rmag_left)
        # create list of all un-upgradeable files
        for fname in os.listdir(input_dir):
            if fname in ['measurements.txt', 'specimens.txt', 'samples.txt',
                         'sites.txt', 'locations.txt']:
                continue
            elif 'rmag' in fname and fname not in rmag_done:
                no_upgrade.append(fname)
            elif fname in ['pmag_results.txt', 'er_synthetics.txt', 'er_images.txt',
                           'er_plots.txt']:
                no_upgrade.append(fname)

    return NewMeas, upgraded, no_upgrade


def convert_and_combine_2_to_3(dtype, map_dict, input_dir=".", output_dir=".", data_model=None):
    """
    Read in er_*.txt file and pmag_*.txt file in working directory.
    Combine the data, then translate headers from 2.5 --> 3.0.
    Last, write out the data in 3.0.

    Parameters
    ----------
    dtype : string for input type (specimens, samples, sites, etc.)
    map_dict : dictionary with format {header2_format: header3_format, ...} (from mapping.map_magic module)
    input_dir : input directory, default "."
    output_dir : output directory, default "."
    data_model : data_model3.DataModel object, default None

    Returns
    -------
    output_file_name with 3.0 format data (or None if translation failed)
    """
    # read in er_ data & make DataFrame
    er_file = os.path.join(input_dir, 'er_{}.txt'.format(dtype))
    er_data, er_dtype = magic_read(er_file)
    if len(er_data):
        er_df = pd.DataFrame(er_data)
        if dtype == 'ages':
            pass
            # remove records with blank ages
            #er_data = get_dictitem(er_data, 'age', '', "F")
            #er_df = pd.DataFrame(er_data)
        else:
            er_df.index = er_df['er_{}_name'.format(dtype[:-1])]
    else:
        er_df = pd.DataFrame()
    #
    if dtype == 'ages':
        full_df = er_df
    else:
        # read in pmag_ data & make DataFrame
        pmag_file = os.path.join(input_dir, 'pmag_{}.txt'.format(dtype))
        pmag_data, pmag_dtype = magic_read(pmag_file)
        if len(pmag_data):
            pmag_df = pd.DataFrame(pmag_data)
            pmag_df.index = pmag_df['er_{}_name'.format(dtype[:-1])]
        else:
            pmag_df = pd.DataFrame()
        # combine the two Dataframes
        full_df = pd.concat([er_df, pmag_df], sort=True)
        # sort the DataFrame so that all records from one item are together
        full_df.sort_index(inplace=True)

    # fix the column names to be 3.0
    full_df.rename(columns=map_dict, inplace=True)
    # create a MagicDataFrame object, providing the dataframe and the data type
    new_df = cb.MagicDataFrame(dtype=dtype, df=full_df, dmodel=data_model)
    # write out the data to file
    if len(new_df.df):
        new_df.write_magic_file(dir_path=output_dir)
        return dtype + ".txt"
    else:
        print("-I- No {} data found.".format(dtype))
        return None


# the 2.5 rock magnetic tables and where their rows go in 3.0: a result row goes to
# the finest table whose 2.5 name column holds exactly one name
RMAG_TABLES = ('rmag_anisotropy', 'rmag_hysteresis', 'rmag_remanence',
               'rmag_susceptibility', 'rmag_results')
RMAG_RESULT_LEVELS = (('er_specimen_names', 'specimens'), ('er_sample_names', 'samples'),
                      ('er_site_names', 'sites'))
# the 2.5 columns that fold into one 3.0 cell, built by convert_rmag_record rather than renamed
ANISOTROPY_S_COLUMNS = tuple('anisotropy_s{}'.format(i) for i in range(1, 7))
ANISOTROPY_V_PARTS = ('dec', 'inc', 'eta_dec', 'eta_inc', 'eta_semi_angle',
                      'zeta_dec', 'zeta_inc', 'zeta_semi_angle')


def rmag_2_to_3_map(table, dtype='specimens', data_model=None):
    """
    The column translation for one 2.5 rock magnetic table, read off the 3.0
    data model's ``previous_columns``.

    Parameters
    ----------
    table : str
        2.5 table name (one of RMAG_TABLES)
    dtype : str
        3.0 table the rows go to (specimens, samples or sites)
    data_model : data_model3.DataModel, optional

    Returns
    -------
    mapping : dict
        {2.5 column: 3.0 column}; the columns that several 2.5 values fold into
        (anisotropy_s1..s6 -> aniso_s, anisotropy_t1/v1_* -> aniso_v1) are left
        out, and columns whose 2.5 type was a list are kept as lists
    """
    if data_model is None:
        from . import data_model3 as dm3
        data_model = dm3.DataModel()
    dm = data_model.dm[dtype]
    mapping = {}
    for label, row in dm.iterrows():
        if not isinstance(row['previous_columns'], list):
            continue
        for previous in row['previous_columns']:
            if previous['table'] != table:
                continue
            old = previous['column']
            if old in ANISOTROPY_S_COLUMNS or label in ('aniso_v1', 'aniso_v2', 'aniso_v3'):
                continue
            if old not in mapping:                 # the first 3.0 home listed wins (external_database_ids)
                mapping[old] = label
    return mapping


def convert_rmag_record(table, rec, mapping, list_columns=()):
    """
    One 2.5 rock magnetic record -> one 3.0 record.

    Parameters
    ----------
    table : str
        2.5 table the record came from
    rec : dict
        the 2.5 record
    mapping : dict
        from rmag_2_to_3_map
    list_columns : iterable of str
        3.0 columns of type List, whose ``a : b`` cells are tidied to ``a:b``

    Returns
    -------
    new_rec : dict
        the 3.0 record; ``aniso_s`` joined from anisotropy_s1..s6, ``aniso_v1..v3``
        joined as tau:dec:inc[:eta/zeta:eta_dec:eta_inc:eta_semi_angle:zeta_dec:zeta_inc:zeta_semi_angle]
    """
    new_rec = {}
    for old, value in rec.items():
        if old in mapping and value not in ('', None):
            new = mapping[old]
            value = str(value).strip()
            if new in list_columns:
                value = ':'.join(part.strip() for part in value.split(':') if part.strip())
            new_rec[new] = value
    if table == 'rmag_anisotropy':
        s = [str(rec.get(col, '')).strip() for col in ANISOTROPY_S_COLUMNS]
        if all(s):
            new_rec['aniso_s'] = ':'.join(s)
    if table == 'rmag_results':
        for i in (1, 2, 3):
            parts = {part: str(rec.get('anisotropy_v{}_{}'.format(i, part), '')).strip()
                     for part in ANISOTROPY_V_PARTS}
            tau = str(rec.get('anisotropy_t{}'.format(i), '')).strip()
            if not (tau or parts['dec']):
                continue
            cell = [tau, parts['dec'], parts['inc']]
            if any(parts[p] for p in ANISOTROPY_V_PARTS[2:]):
                cell += ['eta/zeta'] + [parts[p] for p in ANISOTROPY_V_PARTS[2:]]
            new_rec['aniso_v{}'.format(i)] = ':'.join(cell)
    return new_rec


def rmag_result_level(rec):
    """
    The 3.0 table an rmag_results record belongs to: specimens when it names one
    specimen, samples when it names one sample, sites when one site, else None.
    """
    for column, dtype in RMAG_RESULT_LEVELS:
        names = [n.strip() for n in str(rec.get(column, '')).split(':') if n.strip()]
        if len(names) == 1:
            return dtype
        if len(names) > 1:
            return None if dtype == 'sites' else rmag_result_level({k: v for k, v in rec.items() if k != column})
    return None


def _merge_rmag_result(result, rows):
    """
    Fold a translated rmag_results record into the row of the same item it
    describes -- the anisotropy row of the same type and tilt correction, or
    the hysteresis row when the result holds hysteresis ratios -- filling only
    what that row lacks. Returns True when merged.
    """
    name_col = [c for c in ('specimen', 'sample', 'site') if c in result]
    if not name_col:
        return False
    name = result[name_col[0]]
    wants_aniso = 'aniso_type' in result or any(k.startswith('aniso_v') for k in result)
    wants_hyst = any(k.startswith('hyst_') for k in result)
    for row in rows:
        if row.get(name_col[0]) != name:
            continue
        if wants_aniso:
            same = ('aniso_s' in row and row.get('aniso_type', '') == result.get('aniso_type', '')
                    and str(row.get('aniso_tilt_correction', '')) == str(result.get('aniso_tilt_correction', '')))
        elif wants_hyst:
            same = any(k.startswith('hyst_') for k in row)
        else:
            same = False
        if same:
            for key, value in result.items():
                if key == 'method_codes' and row.get(key):
                    codes = row[key].split(':')
                    row[key] = ':'.join(codes + [c for c in value.split(':') if c not in codes])
                elif not row.get(key):
                    row[key] = value
            return True
    return False


def convert_rmag_2_to_3(input_dir=".", output_dir=".", data_model=None):
    """
    Translate the 2.5 rock magnetic tables (rmag_anisotropy, rmag_hysteresis,
    rmag_remanence, rmag_susceptibility, rmag_results) into rows of the 3.0
    specimens (samples, sites) tables, appended to those already in output_dir.

    Anisotropy tensors become ``aniso_s`` cells and their eigenparameters from
    rmag_results ``aniso_v1..v3`` on the same row (matched by specimen, type and
    tilt correction); hysteresis, remanence and susceptibility parameters are
    renamed per the data model's previous_columns; results naming one sample or
    site go to the samples or sites table. Identical rows are written once.

    Parameters
    ----------
    input_dir : str
        directory with the 2.5 tables
    output_dir : str
        directory with the 3.0 tables (specimens.txt etc. are rewritten with the new rows)
    data_model : data_model3.DataModel, optional

    Returns
    -------
    translated : list of str
        2.5 files translated
    written : dict
        {3.0 table name: number of rows added}
    left : list of str
        notes on rows that could not be placed (results naming several sites)
    """
    if data_model is None:
        from . import data_model3 as dm3
        data_model = dm3.DataModel()
    translated, left = [], []
    new_rows = {'specimens': [], 'samples': [], 'sites': []}
    results = []
    for table in RMAG_TABLES:
        fname = os.path.join(input_dir, table + '.txt')
        if not os.path.exists(fname):
            continue
        data, filetype = magic_read(fname)
        if not data:
            continue
        translated.append(table + '.txt')
        if table == 'rmag_results':
            results = data
            continue
        mapping = rmag_2_to_3_map(table, 'specimens', data_model)
        lists = set(data_model.dm['specimens'].index[data_model.dm['specimens']['type'] == 'List'])
        for rec in data:
            new_rows['specimens'].append(convert_rmag_record(table, rec, mapping, lists))
    maps = {}
    for rec in results:
        dtype = rmag_result_level(rec)
        if dtype is None:
            left.append('rmag_results.txt row for {} names several sites'.format(
                rec.get('er_site_names') or rec.get('er_location_names') or '?'))
            continue
        if dtype not in maps:
            maps[dtype] = (rmag_2_to_3_map('rmag_results', dtype, data_model),
                           set(data_model.dm[dtype].index[data_model.dm[dtype]['type'] == 'List']))
        new_rec = convert_rmag_record('rmag_results', rec, *maps[dtype])
        if not _merge_rmag_result(new_rec, new_rows[dtype]):
            new_rows[dtype].append(new_rec)
    written = {}
    for dtype, rows in new_rows.items():
        if not rows:
            continue
        rows = [dict(t) for t in {tuple(sorted(r.items())) for r in rows}]        # identical rows once
        rows.sort(key=lambda r: (r.get(dtype[:-1], ''), r.get('aniso_type', ''), r.get('aniso_tilt_correction', '')))
        ofile = os.path.join(output_dir, dtype + '.txt')
        existing = magic_read(ofile)[0] if os.path.exists(ofile) else []
        df = pd.DataFrame(existing + rows)
        new_df = cb.MagicDataFrame(dtype=dtype, df=df, dmodel=data_model)
        new_df.write_magic_file(dir_path=output_dir)
        written[dtype] = len(rows)
    return translated, written, left


def convert_criteria_file_2_to_3(fname="pmag_criteria.txt", input_dir=".",
                                 output_dir=".", data_model=None):
    """
    Convert a criteria file from 2.5 to 3.0 format and write it out to file

    Parameters
    ----------
    fname : string of filename (default "pmag_criteria.txt")
    input_dir : string of input directory (default ".")
    output_dir : string of output directory (default ".")
    data_model : data_model.DataModel object (default None)

    Returns
    -------
    outfile : string output criteria filename, or False
    crit_container : cb.MagicDataFrame with 3.0 criteria table
    """
    # get criteria from infile
    fname = os.path.join(input_dir, fname)
    if not os.path.exists(fname):
        return False, None
    orig_crit, warnings = read_criteria_from_file(fname, initialize_acceptance_criteria(),
                                                  data_model=2, return_warnings=True)
    converted_crit = {}
    # get data model including criteria map
    if not data_model:
        from . import data_model3 as dm3
        DM = dm3.DataModel()
    else:
        DM = data_model
    crit_map = DM.crit_map
    # drop all empty mappings
    stripped_crit_map = crit_map.dropna(axis='rows')
    # go through criteria and get 3.0 name and criterion_operation
    for crit in orig_crit:
        if orig_crit[crit]['value'] in [-999, '-999', -999.]:
            continue
        if crit in stripped_crit_map.index:
            criterion_operation = stripped_crit_map.loc[crit]['criteria_map']['criterion_operation']
            table_col = stripped_crit_map.loc[crit]['criteria_map']['table_column']
            orig_crit[crit]['criterion_operation'] = criterion_operation
            converted_crit[table_col] = orig_crit[crit]
        else:
            print('-W- Could not convert {} to 3.0, skipping'.format(crit))
    # switch axes
    converted_df = pd.DataFrame(converted_crit).transpose()
    # name the index
    converted_df.index.name = "table_column"
    # rename columns to 3.0 values
    # 'category' --> criterion (uses defaults from initalize_default_criteria)
    # 'pmag_criteria_code' --> criterion (uses what's actually in the translated file)
    converted_df.rename(columns={'pmag_criteria_code': 'criterion', 'er_citation_names': 'citations',
                                 'criteria_definition': 'description', 'value': 'criterion_value'},
                        inplace=True)
    # drop unused columns
    valid_cols = DM.dm['criteria'].index
    drop_cols = set(converted_df.columns) - set(valid_cols)
    converted_df.drop(drop_cols, axis='columns', inplace=True)
    # move 'table_column' from being the index to being a column
    converted_df['table_column'] = converted_df.index
    crit_container = cb.MagicDataFrame(dtype='criteria', df=converted_df)
    crit_container.write_magic_file(dir_path=output_dir)
    return "criteria.txt", crit_container


def getsampVGP(SampRec, SiteNFO, data_model=2.5):
    if float(data_model) == 3.0:
        site = get_dictitem(SiteNFO, 'site', SampRec['site'], 'T')
        if len(site) > 1:
            lat, lon, i = None, None, 0
            while lat is None or lon is None or i >= len(site):
                if site[i]['lat'] is not None:
                    lat = float(site[i]['lat'])
                if site[i]['lon'] is not None:
                    lon = float(site[i]['lon'])
                i += 1
        else:
            lat = float(site[0]['lat'])
            lon = float(site[0]['lon'])
        dec = float(SampRec['dir_dec'])
        inc = float(SampRec['dir_inc'])
        if SampRec['dir_alpha95'] != "":
            a95 = float(SampRec['dir_alpha95'])
        else:
            a95 = 0
        plon, plat, dp, dm = dia_vgp(dec, inc, a95, lat, lon)
        ResRec = {}
        ResRec['result_name'] = 'VGP Sample: ' + SampRec['sample']
        ResRec['location'] = SampRec['location']
        ResRec['citations'] = "This study"
        ResRec['site'] = SampRec['site']
        ResRec['dir_dec'] = SampRec['dir_dec']
        ResRec['dir_inc'] = SampRec['dir_inc']
        ResRec['dir_alpha95'] = SampRec['dir_alpha95']
        ResRec['dir_tilt_correction'] = SampRec['dir_tilt_correction']
        ResRec['dir_comp_name'] = SampRec['dir_comp_name']
        ResRec['vgp_lat'] = '%7.1f' % (plat)
        ResRec['vgp_lon'] = '%7.1f' % (plon)
        ResRec['vgp_dp'] = '%7.1f' % (dp)
        ResRec['vgp_dm'] = '%7.1f' % (dm)
        ResRec['method_codes'] = SampRec['method_codes'] + ":DE-DI"
        return ResRec
    else:
        site = get_dictitem(SiteNFO, 'er_site_name',
                            SampRec['er_site_name'], 'T')
        if len(site) > 1:
            lat, lon, i = None, None, 0
            while lat is None or lon is None or i >= len(site):
                if site[i]['site_lat'] is not None:
                    lat = float(site[i]['site_lat'])
                if site[i]['site_lon'] is not None:
                    lon = float(site[i]['site_lon'])
                i += 1
        else:
            lat = float(site[0]['site_lat'])
            lon = float(site[0]['site_lon'])
        dec = float(SampRec['sample_dec'])
        inc = float(SampRec['sample_inc'])
        if SampRec['sample_alpha95'] != "":
            a95 = float(SampRec['sample_alpha95'])
        else:
            a95 = 0
        plon, plat, dp, dm = dia_vgp(dec, inc, a95, lat, lon)
        ResRec = {}
        ResRec['pmag_result_name'] = 'VGP Sample: ' + SampRec['er_sample_name']
        ResRec['er_location_names'] = SampRec['er_location_name']
        ResRec['er_citation_names'] = "This study"
        ResRec['er_site_name'] = SampRec['er_site_name']
        ResRec['average_dec'] = SampRec['sample_dec']
        ResRec['average_inc'] = SampRec['sample_inc']
        ResRec['average_alpha95'] = SampRec['sample_alpha95']
        ResRec['tilt_correction'] = SampRec['sample_tilt_correction']
        ResRec['pole_comp_name'] = SampRec['sample_comp_name']
        ResRec['vgp_lat'] = '%7.1f' % (plat)
        ResRec['vgp_lon'] = '%7.1f' % (plon)
        ResRec['vgp_dp'] = '%7.1f' % (dp)
        ResRec['vgp_dm'] = '%7.1f' % (dm)
        ResRec['magic_method_codes'] = SampRec['magic_method_codes'] + ":DE-DI"
        return ResRec


def getsampVDM(SampRec, SampNFO):
    samps = get_dictitem(SampNFO, 'er_sample_name',
                         SampRec['er_sample_name'], 'T')
    if len(samps) > 0:
        samp = samps[0]
        lat = float(samp['sample_lat'])
        int = float(SampRec['sample_int'])
        vdm = b_vdm(int, lat)
        if 'sample_int_sigma' in list(SampRec.keys()) and SampRec['sample_int_sigma'] != "":
            sig = b_vdm(float(SampRec['sample_int_sigma']), lat)
            sig = '%8.3e' % (sig)
        else:
            sig = ""
    else:
        print('could not find sample info for: ', SampRec['er_sample_name'])
        return {}
    ResRec = {}
    ResRec['pmag_result_name'] = 'V[A]DM Sample: ' + SampRec['er_sample_name']
    ResRec['er_location_names'] = SampRec['er_location_name']
    ResRec['er_citation_names'] = "This study"
    ResRec['er_site_names'] = SampRec['er_site_name']
    ResRec['er_sample_names'] = SampRec['er_sample_name']
    if 'sample_dec' in list(SampRec.keys()):
        ResRec['average_dec'] = SampRec['sample_dec']
    else:
        ResRec['average_dec'] = ""
    if 'sample_inc' in list(SampRec.keys()):
        ResRec['average_inc'] = SampRec['sample_inc']
    else:
        ResRec['average_inc'] = ""
    ResRec['average_int'] = SampRec['sample_int']
    ResRec['vadm'] = '%8.3e' % (vdm)
    ResRec['vadm_sigma'] = sig
    ResRec['magic_method_codes'] = SampRec['magic_method_codes']
    ResRec['model_lat'] = samp['sample_lat']
    return ResRec


def getfield(irmunits, coil, treat):
    
    # calibration of ASC Impulse magnetizer
    if coil == "3":
        m, b = 0.0071, -0.004  # B=mh+b where B is in T, treat is in Volts
    if coil == "2":
        m, b = 0.00329, -0.002455  # B=mh+b where B is in T, treat is in Volts
    if coil == "1":
        m, b = 0.0002, -0.0002  # B=mh+b where B is in T, treat is in Volts
    return float(treat) * m + b


def sortbykeys(input, sort_list):
    Output = []
    List = []  # get a list of what to be sorted by second key
    for rec in input:
        if rec[sort_list[0]] not in List:
            List.append(rec[sort_list[0]])
    for current in List:  # step through input finding all records of current
        Currents = []
        for rec in input:
            if rec[sort_list[0]] == current:
                Currents.append(rec)
        Current_sorted = sort_diclist(Currents, sort_list[1])
        for rec in Current_sorted:
            Output.append(rec)
    return Output


def get_list(data, key):  # return a colon delimited list of unique key values
    keylist = []
    for rec in data:
        keys = rec[key].split(':')
        for k in keys:
            if k not in keylist:
                keylist.append(k)
    keystring = ""
    if len(keylist) == 0:
        return keystring
    for k in keylist:
        keystring = keystring + ':' + k
    return keystring[1:]


def orient(mag_azimuth, field_dip, or_con):
    """
    Uses specified orientation convention to convert user supplied orientations
    to laboratory azimuth and plunge. 
    
    Parameters
    -----------
    mag_azimuth: float
        orientation of the field orientation arrow with respect to north
    field_dip : float
        dip (or hade) or field arrow.
            if hade, with respect to vertical down
            if inclination, with respect to horizontal (positive down)
    or_con : int
        orientation convention : int
    
    Samples are oriented in the field with a "field arrow" and measured in the laboratory with a "lab arrow". The lab arrow is the positive X direction of the right handed coordinate system of the specimen measurements. The lab and field arrows may  not be the same. In the MagIC database, we require the orientation (azimuth and plunge) of the X direction of the measurements (lab arrow). Here are some popular conventions that convert the field arrow azimuth (mag_azimuth in the orient.txt file) and dip (field_dip in orient.txt) to the azimuth and plunge  of the laboratory arrow (sample_azimuth and sample_dip in er_samples.txt). The two angles, mag_azimuth and field_dip are explained below.

        [1] Standard Pomeroy convention of azimuth and hade (degrees from vertical down)
            of the drill direction (field arrow).  lab arrow azimuth= sample_azimuth = mag_azimuth;
            lab arrow dip = sample_dip =-field_dip. i.e. the lab arrow dip is minus the hade.
        [2] Field arrow is the strike  of the plane orthogonal to the drill direction,
            Field dip is the hade of the drill direction.  Lab arrow azimuth = mag_azimuth-90
            Lab arrow dip = -field_dip
        [3] Lab arrow is the same as the drill direction;
            hade was measured in the field.
            Lab arrow azimuth = mag_azimuth; Lab arrow dip = 90-field_dip
        [4] lab azimuth and dip are same as mag_azimuth, field_dip : use this for unoriented samples too
        [5] Same as AZDIP convention explained below -
            azimuth and inclination of the drill direction are mag_azimuth and field_dip;
            lab arrow is as in [1] above.
            lab azimuth is same as mag_azimuth,lab arrow dip=field_dip-90
        [6] Lab arrow azimuth = mag_azimuth-90; Lab arrow dip = 90-field_dip
        
    Returns
    -------
    azimuth and dip of lab arrow
    """
    or_con = str(or_con)
    if mag_azimuth == -999:
        return "", ""
    if or_con == "1":  # lab_mag_az=mag_az;  sample_dip = -dip
        return mag_azimuth, -field_dip
    if or_con == "2":
        return mag_azimuth - 90., -field_dip
    if or_con == "3":  # lab_mag_az=mag_az;  sample_dip = 90.-dip
        return mag_azimuth, 90. - field_dip
    if or_con == "4":  # lab_mag_az=mag_az;  sample_dip = dip
        return mag_azimuth, field_dip
    if or_con == "5":  # lab_mag_az=mag_az;  sample_dip = dip-90.
        return mag_azimuth, field_dip - 90.
    if or_con == "6":  # lab_mag_az=mag_az-90.;  sample_dip = 90.-dip
        return mag_azimuth - 90., 90. - field_dip
    if or_con == "7":  # lab_mag_az=mag_az;  sample_dip = 90.-dip
        return mag_azimuth - 90., 90. - field_dip
    if or_con == "8":  # lab_mag_az=(mag_az-180)%360;  sample_dip = 90.-dip
        return (mag_azimuth - 180.)%360, 90. - field_dip
    print("Error in orientation convention")


def get_Sb(data):
    """
    Returns vgp scatter for a data set.
    
    Parameters
    ----------
    data : data set as a list or a pandas dataframe 
    
    Returns
    -------
    float value of the vgp scatter
    """
    Sb, N = 0., 0.
    for rec in data:
        delta = 90. - abs(rec['vgp_lat'])
        if rec['average_k'] != 0:
            k = rec['average_k']
            L = rec['average_lat'] * np.pi / 180.  # latitude in radians
            Nsi = rec['average_nn']
            K = k / (2. * (1. + 3. * np.sin(L)**2) /
                            (5. - 3. * np.sin(L)**2))
            Sw = 81. / np.sqrt(K)
        else:
            Sw, Nsi = 0, 1.
        Sb += delta**2. - (Sw**2) / Nsi
        N += 1.
    return np.sqrt(Sb / float(N - 1.))


def get_sb_df(df, mm97=False):
    """
    Calculates Sf for a dataframe with VGP Lat., and optional Fisher's k, site latitude and N information can be used to correct for within site scatter (McElhinny & McFadden, 1997)

    Parameters
    ----------
    df : Pandas Dataframe with columns
        REQUIRED:
            vgp_lat :  VGP latitude
        ONLY REQUIRED for MM97 correction:
            dir_k : Fisher kappa estimate
            dir_n : number of specimens (samples) per site
            lat : latitude of the site
    mm97 : if True, will do the correction for within site scatter

    Returns
    -------
    Sf : float value for the Sf
    """
    df['delta'] = 90.-df.vgp_lat
    Sp2 = np.sum(df.delta**2)/(df.shape[0]-1)
    if 'dir_k' in df.columns and mm97:
        ks = df.dir_k
        Ns = df.dir_n
        Ls = np.radians(df.lat)
        A95s = 140./np.sqrt(ks*Ns)
        Sw2_n = 0.335*(A95s**2)*(2.*(1.+3.*np.sin(Ls)**2)**2 /
                                 (5.+3.*np.sin(Ls)**2))
        return np.sqrt(Sp2-Sw2_n.mean())
    else:
        return np.sqrt(Sp2)


def default_criteria(nocrit):
    Crits = {}
    critkeys = ['magic_experiment_names', 'measurement_step_min', 'measurement_step_max', 'measurement_step_unit', 'specimen_polarity', 'specimen_nrm', 'specimen_direction_type', 'specimen_comp_nmb', 'specimen_mad', 'specimen_alpha95', 'specimen_n', 'specimen_int_sigma', 'specimen_int_sigma_perc', 'specimen_int_rel_sigma', 'specimen_int_rel_sigma_perc', 'specimen_int_mad', 'specimen_int_n', 'specimen_w', 'specimen_q', 'specimen_f', 'specimen_fvds', 'specimen_b_sigma', 'specimen_b_beta', 'specimen_g', 'specimen_dang', 'specimen_md', 'specimen_ptrm', 'specimen_drat', 'specimen_drats', 'specimen_rsc', 'specimen_viscosity_index', 'specimen_magn_moment', 'specimen_magn_volume', 'specimen_magn_mass', 'specimen_int_dang', 'specimen_int_ptrm_n', 'specimen_delta', 'specimen_theta', 'specimen_gamma', 'specimen_frac', 'specimen_gmax', 'specimen_scat', 'sample_polarity', 'sample_nrm', 'sample_direction_type', 'sample_comp_nmb', 'sample_sigma', 'sample_alpha95', 'sample_n', 'sample_n_lines', 'sample_n_planes',
                'sample_k', 'sample_r', 'sample_tilt_correction', 'sample_int_sigma', 'sample_int_sigma_perc', 'sample_int_rel_sigma', 'sample_int_rel_sigma_perc', 'sample_int_n', 'sample_magn_moment', 'sample_magn_volume', 'sample_magn_mass', 'site_polarity', 'site_nrm', 'site_direction_type', 'site_comp_nmb', 'site_sigma', 'site_alpha95', 'site_n', 'site_n_lines', 'site_n_planes', 'site_k', 'site_r', 'site_tilt_correction', 'site_int_sigma', 'site_int_sigma_perc', 'site_int_rel_sigma', 'site_int_rel_sigma_perc', 'site_int_n', 'site_magn_moment', 'site_magn_volume', 'site_magn_mass', 'average_age_min', 'average_age_max', 'average_age_sigma', 'average_age_unit', 'average_sigma', 'average_alpha95', 'average_n', 'average_nn', 'average_k', 'average_r', 'average_int_sigma', 'average_int_rel_sigma', 'average_int_rel_sigma_perc', 'average_int_n', 'average_int_nn', 'vgp_dp', 'vgp_dm', 'vgp_sigma', 'vgp_alpha95', 'vgp_n', 'vdm_sigma', 'vdm_n', 'vadm_sigma', 'vadm_n', 'criteria_description', 'er_citation_names']
    for key in critkeys:
        Crits[key] = ''  # set up dictionary with all possible
    Crits['pmag_criteria_code'] = 'ACCEPT'
    Crits['criteria_definition'] = 'acceptance criteria for study'
    Crits['er_citation_names'] = 'This study'
    if nocrit == 0:  # use default criteria
        #
        # set some sort of quasi-reasonable default criteria
        #
        Crits['specimen_mad'] = '5'
        Crits['specimen_dang'] = '10'
        Crits['specimen_int_n'] = '4'
        Crits['specimen_int_ptrm_n'] = '2'
        Crits['specimen_drats'] = '20'
        Crits['specimen_b_beta'] = '0.1'
        Crits['specimen_md'] = '15'
        Crits['specimen_fvds'] = '0.7'
        Crits['specimen_q'] = '1.0'
        Crits['specimen_int_dang'] = '10'
        Crits['specimen_int_mad'] = '10'
        Crits['sample_alpha95'] = '5'
        Crits['site_int_n'] = '2'
        Crits['site_int_sigma'] = '5e-6'
        Crits['site_int_sigma_perc'] = '15'
        Crits['site_n'] = '5'
        Crits['site_n_lines'] = '4'
        Crits['site_k'] = '50'
    return [Crits]


def grade(PmagRec, ACCEPT, type, data_model=2.5):
    """
    Finds the 'grade' (pass/fail; A/F) of a record (specimen,sample,site) given the acceptance criteria
    """
    GREATERTHAN = ['specimen_q', 'site_k', 'site_n', 'site_n_lines', 'site_int_n', 'measurement_step_min', 'specimen_int_ptrm_n', 'specimen_fvds', 'specimen_frac', 'specimen_f', 'specimen_n', 'specimen_int_n', 'sample_int_n', 'average_age_min', 'average_k', 'average_r', 'specimen_magn_moment',
                   'specimen_magn_volume', 'specimen_rsc', 'sample_n', 'sample_n_lines', 'sample_n_planes', 'sample_k', 'sample_r', 'site_magn_moment', 'site_magn_volume', 'site_magn_mass', 'site_r']  # these statistics must be exceede to pass, all others must be less than (except specimen_scat, which must be true)
    ISTRUE = ['specimen_scat']
    kill = []  # criteria that kill the record
    sigma_types = ['sample_int_sigma', 'sample_int_sigma_perc', 'site_int_sigma',
                   'site_int_sigma_perc', 'average_int_sigma', 'average_int_sigma_perc']
    sigmas = []
    accept = {}
    if type == 'specimen_int':
        USEKEYS = ['specimen_q', 'measurement_step_min', 'measurement_step_max', 'specimen_int_ptrm_n', 'specimen_fvds', 'specimen_frac', 'specimen_f', 'specimen_int_n', 'specimen_magn_moment',
                   'specimen_magn_volume', 'specimen_rsc', 'specimen_scat', 'specimen_drats', 'specimen_int_mad', 'specimen_int_dang', 'specimen_md', 'specimen_b_beta', 'specimen_w', 'specimen_gmax']
        if data_model == 3.0:
            USEKEYS = [map_magic.spec_magic2_2_magic3_map[k] for k in USEKEYS]
    elif type == 'specimen_dir':
        USEKEYS = ['measurement_step_min', 'measurement_step_max', 'specimen_mad',
                   'specimen_n', 'specimen_magn_moment', 'specimen_magn_volume']
        if data_model == 3.0:
            USEKEYS = [map_magic.spec_magic2_2_magic3_map[k] for k in USEKEYS]
    elif type == 'sample_int':
        USEKEYS = ['sample_int_n', 'sample_int_sigma', 'sample_int_sigma_perc']
        if data_model == 3.0:
            USEKEYS = [map_magic.samp_magic2_2_magic3_map[k] for k in USEKEYS]
    elif type == 'sample_dir':
        USEKEYS = ['sample_alpha95', 'sample_n', 'sample_n_lines',
                   'sample_n_planes', 'sample_k', 'sample_r']
        if data_model == 3.0:
            USEKEYS = [map_magic.samp_magic2_2_magic3_map[k] for k in USEKEYS]
    elif type == 'site_int':
        USEKEYS = ['site_int_sigma', 'site_int_sigma_perc', 'site_int_n']
        if data_model == 3.0:
            USEKEYS = [map_magic.site_magic2_2_magic3_map[k] for k in USEKEYS]
    elif type == 'site_dir':
        USEKEYS = ['site_alpha95', 'site_k', 'site_n',
                   'site_n_lines', 'site_n_planes', 'site_r']
        if data_model == 3.0:
            USEKEYS = [map_magic.site_magic2_2_magic3_map[k] for k in USEKEYS]

    for key in list(ACCEPT.keys()):
        if ACCEPT[key] != "" and key in USEKEYS:
            if key in ISTRUE and ACCEPT[key] == 'TRUE' or ACCEPT[key] == 'True':
                # this is because Excel always capitalizes True to TRUE and
                # python doesn't recognize that as a boolean.  never mind
                ACCEPT[key] = '1'
            elif ACCEPT[key] == 'FALSE' or ACCEPT[key] == 'False':
                ACCEPT[key] = '0'
            elif eval(ACCEPT[key]) == 0:
                ACCEPT[key] = ""
            accept[key] = ACCEPT[key]
    for key in sigma_types:
        if key in USEKEYS and key in list(accept.keys()) and key in list(PmagRec.keys()):
            sigmas.append(key)
    if len(sigmas) > 1:
        if PmagRec[sigmas[0]] == "" or PmagRec[sigmas[1]] == "":
            kill.append(sigmas[0])
            kill.append(sigmas[1])
        elif eval(PmagRec[sigmas[0]]) > eval(accept[sigmas[0]]) and eval(PmagRec[sigmas[1]]) > eval(accept[sigmas[1]]):
            kill.append(sigmas[0])
            kill.append(sigmas[1])
    elif len(sigmas) == 1 and sigmas[0] in list(accept.keys()):
        if PmagRec[sigmas[0]] > accept[sigmas[0]]:
            kill.append(sigmas[0])
    for key in list(accept.keys()):
        if accept[key] != "":
            if key not in list(PmagRec.keys()) or PmagRec[key] == '':
                kill.append(key)
            elif key not in sigma_types:
                if key in ISTRUE:  # boolean must be true
                    if PmagRec[key] != '1':
                        kill.append(key)
                if key in GREATERTHAN:
                    if eval(str(PmagRec[key])) < eval(str(accept[key])):
                        kill.append(key)
                else:
                    if eval(str(PmagRec[key])) > eval(str(accept[key])):
                        kill.append(key)
    return kill


#: the columns of a MagIC 3 criteria table, the four required ones first
CRITERIA_COLUMNS = ('criterion', 'table_column', 'criterion_operation', 'criterion_value', 'description', 'citations')
#: the tables a MagIC 3 criterion may judge (its table_column is "<table>.<column>")
CRITERIA_TABLES = ('specimens', 'samples', 'sites', 'locations', 'measurements')


def default_criteria_table():
    """
    PmagPy's default acceptance criteria as a MagIC 3 criteria table.

    The values are those of default_criteria (the -dcr defaults of the
    command-line programs and Pmag GUI), written in the data model 3
    vocabulary of the data model's criteria_map. Directional criteria are
    named DE-SPEC, DE-SAMP and DE-SITE and intensity criteria IE-SPEC and
    IE-SITE, as PmagPy's programs name them. Superseded for data model 3:
    default_criteria and grade, which work on data model 2 records.

    Returns
    -------
    pandas.DataFrame with the columns of CRITERIA_COLUMNS
    """
    rows = [
        ("DE-SPEC", "specimens.dir_mad_free", "<=", "5", "Criteria for selection of specimen direction"),
        ("DE-SAMP", "samples.dir_alpha95", "<=", "5", "Criteria for selection of sample direction"),
        ("DE-SITE", "sites.dir_n_samples", ">=", "5", "Criteria for selection of site direction"),
        ("DE-SITE", "sites.dir_n_specimens_lines", ">=", "4", "Criteria for selection of site direction"),
        ("DE-SITE", "sites.dir_k", ">=", "50", "Criteria for selection of site direction"),
        ("IE-SPEC", "specimens.int_n_measurements", ">=", "4", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_n_ptrm", ">=", "2", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_drats", "<=", "20", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_b_beta", "<=", "0.1", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_maxdev", "<=", "15", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_fvds", ">=", "0.7", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_q", ">=", "1.0", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_dang", "<=", "10", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_mad_free", "<=", "10", "Criteria for selection of specimen intensity"),
        ("IE-SITE", "sites.int_n_samples", ">=", "2", "Criteria for selection of site intensity"),
        ("IE-SITE", "sites.int_abs_sigma", "<=", "5e-6", "Criteria for selection of site intensity"),
        ("IE-SITE", "sites.int_abs_sigma_perc", "<=", "15", "Criteria for selection of site intensity"),
    ]
    table = pd.DataFrame(rows, columns=list(CRITERIA_COLUMNS[:5]))
    table["citations"] = "This study"
    return table


def split_table_column(table_column):
    """
    Split a criterion's table_column into its table and column.

    A table written in the singular ("site.dir_polarity", as older files have
    it) is taken as the plural it means, and the slip is reported.

    Parameters
    ----------
    table_column : "<table>.<column>", e.g. "specimens.dir_mad_free"

    Returns
    -------
    (table, column, problem): problem is "" when table_column is well formed,
    otherwise a description of what is wrong
    """
    text = str(table_column).strip()
    if "." not in text:
        return "", "", "'{}' is not written as table.column".format(text)
    table, column = text.split(".", 1)
    if table in CRITERIA_TABLES:
        return table, column, ""
    if table + "s" in CRITERIA_TABLES:
        return table + "s", column, "the table is '{}', not '{}'".format(table + "s", table)
    return table, column, "no MagIC table '{}'".format(table)


def criterion_mask(values, operation, value):
    """
    Which cells of a column satisfy one MagIC 3 criterion, "<operation> <value>".

    Blank cells never pass: a record without the statistic fails the
    criterion, as grade has always ruled, but blanks are reported apart so a
    caller can tell "not computed" from "rejected". The operations <, <=, >
    and >= compare numbers; = (or equals) compares numbers when both sides
    are numbers and the text otherwise; begins with, ends with, contains and
    does not contain work on the cell as written.

    Parameters
    ----------
    values : pandas.Series, the column judged (numbers or text)
    operation : the criterion_operation
    value : the criterion_value

    Returns
    -------
    (passing, blank, problem): two boolean Series on the index of values, and
    a description of why the criterion cannot be evaluated ("" when it can;
    then nothing passes)
    """
    text = values.fillna("").astype(str).str.strip()
    blank = text == ""
    value = str(value).strip()
    op = str(operation).strip()
    none = pd.Series(False, index=values.index)
    if op in ("<", "<=", ">", ">="):
        threshold = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
        if pd.isna(threshold):
            return none, blank, "'{}' is not a number to compare with {}".format(value, op)
        numbers = pd.to_numeric(text, errors="coerce")
        passing = {"<": numbers < threshold, "<=": numbers <= threshold,
                   ">": numbers > threshold, ">=": numbers >= threshold}[op]
        return passing.fillna(False).astype(bool), blank, ""
    if op in ("=", "equals"):
        threshold = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
        numbers = pd.to_numeric(text, errors="coerce")
        passing = (numbers == threshold) | (text == value) if not pd.isna(threshold) else text == value
        return passing.fillna(False).astype(bool) & ~blank, blank, ""
    if op == "begins with":
        return text.str.startswith(value) & ~blank, blank, ""
    if op == "ends with":
        return text.str.endswith(value) & ~blank, blank, ""
    if op == "contains":
        return text.str.contains(value, regex=False) & ~blank, blank, ""
    if op == "does not contain":
        return ~text.str.contains(value, regex=False) & ~blank, blank, ""
    return none, blank, "'{}' is not a criterion operation the data model knows".format(op)


def rows_passing_criteria(table_df, criteria, table, criterion=None, blank_fails=True):
    """
    The rows of a MagIC 3 table that satisfy every criterion aimed at it.

    Parameters
    ----------
    table_df : pandas.DataFrame, a MagIC 3 table (specimens, samples, sites,
        locations or measurements)
    criteria : pandas.DataFrame, a MagIC 3 criteria table (CRITERIA_COLUMNS)
    table : which table table_df is, e.g. "specimens"
    criterion : judge by the rows of this criterion name only (e.g. "DE-SPEC");
        None (default) applies every criterion that names the table
    blank_fails : if True (default), a row without a value in a judged column
        fails that criterion, as grade rules; if False such a row passes it,
        so a criterion applies only where the statistic exists

    Returns
    -------
    boolean pandas.Series on the index of table_df. With no applicable
    criterion every row passes. A criterion naming a column the table lacks
    counts as a blank cell in every row; a criterion that cannot be evaluated
    (an unknown operation, a threshold that is not a number) passes no row.
    """
    ok = pd.Series(True, index=table_df.index)
    criteria = criteria.fillna("").astype(str)
    for _, row in criteria.iterrows():
        if criterion is not None and row.get("criterion", "").strip() != criterion:
            continue
        judged_table, column, _ = split_table_column(row.get("table_column", ""))
        if judged_table != table or not column:
            continue
        values = table_df[column] if column in table_df.columns else pd.Series("", index=table_df.index)
        passing, blank, _ = criterion_mask(values, row.get("criterion_operation", ""), row.get("criterion_value", ""))
        ok &= passing if blank_fails else passing | blank
    return ok


def flip(di_block, combine=False):
    """
    Determines 'normal' direction along the principle eigenvector, then flips 
    the reverse mode to the antipode.

    Parameters
    ----------
    di_block : nested list of directions
    combine : whether to return directions as one di_block (default is False)
        
    Returns
    -------
    D1 : normal mode
    D2 : flipped reverse mode as two DI blocks
    If combine=True one combined D1 + D2 di_block will be returned
    """
    ppars = doprinc(di_block)  # get principle direction
    if combine:
        D3 = []
    D1, D2 = [], []
    for rec in di_block:
        ang = angle([rec[0], rec[1]], [ppars['dec'], ppars['inc']])
        if ang > 90.:
            d, i = (rec[0] - 180.) % 360., -rec[1]
            D2.append([d, i])
            if combine:
                D3.append([d, i])
        else:
            D1.append([rec[0], rec[1]])
            if combine:
                D3.append([rec[0], rec[1]])
    if combine:
        return D3
    else:
        return D1, D2


def lat_from_pole(ref_loc_lon, ref_loc_lat, pole_plon, pole_plat):
    """
    Paleolatitude of a location from a paleomagnetic pole: 90 degrees minus
    the angle between the location and the pole.

    Parameters
    ----------
    ref_loc_lon, ref_loc_lat : longitude and latitude of the location in degrees
    pole_plon, pole_plat : longitude and latitude of the pole in degrees

    Returns
    -------
    paleolatitude of the location in degrees

    Examples
    --------
    >>> pmag.lat_from_pole(45, 30, 0, 90)
    30.0
    """
    return float(90 - angle((pole_plon, pole_plat), (ref_loc_lon, ref_loc_lat))[0])


#: the present geographic north pole, (latitude, longitude): the default reference for polarity
PRESENT_NORTH_POLE = (90., 0.)

#: the default angle in degrees from the reference pole (or its antipode) beyond which a VGP is transitional
POLARITY_CUTOFF = 45.


def polarity_axis(directions):
    """
    The common axis of a set of directions or VGPs: the principal eigenvector
    of their orientation tensor (doprinc), pointed toward the majority.

    Unlike a Fisher mean of a set of mixed polarity, the axis does not depend
    on how many of the directions are reversed.

    Parameters
    ----------
    directions : list of [dec, inc] (or [lon, lat]) pairs in degrees

    Returns
    -------
    [dec, inc] of the axis; [0, 90] for an empty set, the direction itself
    for a single one
    """
    block = [[float(d), float(i)] for d, i in directions]
    if not block:
        return [0., 90.]
    if len(block) == 1:
        return block[0]
    principal = doprinc(block)
    axis = [float(principal['dec']), float(principal['inc'])]
    angles = np.array([angle([d, i], axis)[0] for d, i in block], dtype=float)
    if (angles > 90.).sum() * 2 > len(block):
        axis = list(antipode(*axis))
    return axis


def vgp_polarity_axis(vgps, reference_pole=PRESENT_NORTH_POLE):
    """
    The axis a set of VGPs is brought to a common polarity about: their
    principal axis (polarity_axis), pointed at the hemisphere of a reference
    north pole.

    Which end of the principal axis is the north pole the VGPs record is not
    the majority's to say but the reference pole's: the present geographic
    north pole by default, or a pole given for the age of the rocks. VGPs more
    than 90 degrees from the axis are the reversed ones.

    Parameters
    ----------
    vgps : list of [lon, lat] pairs in degrees
    reference_pole : (latitude, longitude) of the reference north pole

    Returns
    -------
    [lon, lat] of the axis
    """
    axis = [float(v) for v in polarity_axis(vgps)]
    if angle(axis, [float(reference_pole[1]), float(reference_pole[0])])[0] > 90.:
        axis = list(antipode(*axis))
    return axis


def polarity_flips(directions, reference=None):
    """
    Which directions (or VGPs) are on the far side of a reference axis: those
    more than 90 degrees from it, to be replaced by their antipodes to bring
    the set to a common polarity.

    Parameters
    ----------
    directions : list of [dec, inc] (or [lon, lat]) pairs in degrees
    reference : [dec, inc] of the axis; default the set's own polarity_axis

    Returns
    -------
    boolean array, True for the directions to be inverted
    """
    block = [[float(d), float(i)] for d, i in directions]
    if not block:
        return np.zeros(0, dtype=bool)
    axis = [float(v) for v in (reference if reference is not None else polarity_axis(block))]
    return np.array([angle([d, i], axis)[0] > 90. for d, i in block], dtype=bool)


def vgp_polarity(vgp_lat, vgp_lon=None, reference_pole=PRESENT_NORTH_POLE, cutoff=POLARITY_CUTOFF):
    """
    The polarity of a VGP or pole relative to a reference north pole, in the
    codes of MagIC's dir_polarity (an optional column): 'n' within cutoff
    degrees of the reference pole, 'r' within cutoff degrees of its antipode,
    otherwise 't' (transitional).

    What counts as transitional is a convention. The default of 45 degrees is
    the common one in paleosecular variation studies (e.g. McElhinny and
    McFadden, 1997). A cutoff of None (or 90) gives 'n' or 'r' only.

    Parameters
    ----------
    vgp_lat, vgp_lon : the VGP or pole in degrees; the longitude may be left out
        only when the reference is the present north pole
    reference_pole : (latitude, longitude) of the reference north pole
    cutoff : angle in degrees from the reference pole or its antipode, more than
        0 and at most 90, default 45. It is an angle from the pole (a colatitude
        for the present north pole), not a VGP latitude: the 55 of the Demag GUI
        through PmagPy 4.6 is a VGP latitude of 35. With None, as with 90, no VGP is 't'

    Returns
    -------
    'n', 'r' or 't'; '' when the VGP is not given

    Examples
    --------
    >>> pmag.vgp_polarity(70.), pmag.vgp_polarity(20.), pmag.vgp_polarity(-80.)
    ('n', 't', 'r')
    >>> pmag.vgp_polarity(20., cutoff=None)
    'n'
    """
    cutoff = 90. if cutoff is None else float(cutoff)
    if not 0. < cutoff <= 90.:
        raise ValueError('cutoff must be None, or more than 0 and at most 90 degrees, not {}'.format(cutoff))
    if vgp_lat is None or np.isnan(float(vgp_lat)):
        return ''
    ref_lat, ref_lon = float(reference_pole[0]), float(reference_pole[1])
    if vgp_lon is None or np.isnan(float(vgp_lon)):
        if ref_lat != 90.:
            return ''
        vgp_lon = 0.
    distance = angle([float(vgp_lon), float(vgp_lat)], [ref_lon, ref_lat])[0]
    if distance <= cutoff:
        return 'n'
    return 'r' if distance >= 180. - cutoff else 't'


def antipode(dec, inc):
    """
    The antipode of a direction (or of a pole, as longitude and latitude).

    Parameters
    ----------
    dec, inc : declination and inclination in degrees, numbers or arrays

    Returns
    -------
    dec, inc of the antipode: (dec + 180) modulo 360 and -inc

    Examples
    --------
    >>> pmag.antipode(10., 20.)
    (190.0, -20.0)
    """
    dec, inc = np.asarray(dec, dtype=float), np.asarray(inc, dtype=float)
    anti_dec, anti_inc = (dec + 180.) % 360., -inc
    if anti_dec.ndim == 0:
        return float(anti_dec), float(anti_inc)
    return anti_dec, anti_inc


def ellipse_points(pars, lower=True, npts=201):
    """
    Points on a confidence ellipse about a direction (as pmagplotlib.plot_ell
    draws it).

    Parameters
    ----------
    pars : [Pdec, Pinc, beta, Bdec, Binc, gamma, Gdec, Ginc]: the direction at
        the centre, the semi-angle beta and the direction of one axis, and the
        semi-angle gamma and the direction of the other, in degrees. An
        ellipse with a semi-angle above 90 degrees is drawn about the antipode
        with the supplements of its semi-angles.
    lower : if True (default), the centre and axes are taken in the lower
        hemisphere
    npts : number of points around the ellipse

    Returns
    -------
    list of [dec, inc] of the points; inc is negative where the ellipse
    crosses into the upper hemisphere

    Examples
    --------
    An ellipse with equal semi-angles is a small circle:
    >>> points = pmag.ellipse_points([30, 40, 10, 120, 0, 10, 30, -50])
    >>> round(pmag.angle([30, 40], points[0])[0], 6)
    10.0
    """
    Pdec, Pinc, beta, Bdec, Binc, gamma, Gdec, Ginc = (float(p) for p in pars[:8])
    if beta > 90. or gamma > 90:
        beta, gamma = 180. - beta, 180. - gamma
        Pdec, Pinc = Pdec - 180., -Pinc
    columns = []
    for dec, inc in ((Bdec, Binc), (Gdec, Ginc), (Pdec, Pinc)):
        x = np.asarray(dir2cart((dec, inc, 1.0)), dtype=float).ravel()
        if lower and x[2] < 0:
            x = -x
        columns.append(x)
    t = np.column_stack(columns)
    psi = np.linspace(0., 2. * np.pi, npts)
    v = np.column_stack([np.sin(np.radians(beta)) * np.cos(psi), np.sin(np.radians(gamma)) * np.sin(psi)])
    v = np.column_stack([v, np.sqrt(np.clip(1. - v[:, 0]**2 - v[:, 1]**2, 0., None))])
    points = np.asarray(cart2dir(v @ t.T), dtype=float).reshape(-1, 3)
    return [[dec, inc] for dec, inc in points[:, :2].tolist()]


def _lon_convention(lons):
    """Map longitudes in 0-360 back to the convention of ``lons``: 0-360 when
    any exceeds 180, -180-180 when any is negative, else as they are."""
    lons = np.asarray(lons, dtype=float)
    if (lons > 180.).any():
        return lambda x: float(x % 360.)
    if (lons < 0.).any():
        return lambda x: float((x + 180.) % 360. - 180.)
    return lambda x: float(x)


def lon_bounds(lons):
    """
    The western and eastern bounds of the smallest arc of longitude that
    contains all the given longitudes, as a location's lon_w and lon_e.

    The arc is the circle less the largest gap between neighbouring
    longitudes, so that sites on either side of 180 (or of 0) degrees give a
    narrow arc rather than one spanning the globe. The bounds are given in the
    convention of the input (0 to 360 when any longitude exceeds 180, -180 to
    180 when any is negative). Where the arc crosses the edge of that
    convention, lon_w is greater than lon_e: the arc runs east from lon_w
    across the edge to lon_e.

    Parameters
    ----------
    lons : longitudes in degrees (NaN are ignored)

    Returns
    -------
    lon_w, lon_e : floats, or (nan, nan) without any longitude

    Examples
    --------
    >>> pmag.lon_bounds([0, 100, 200])
    (0.0, 200.0)
    >>> pmag.lon_bounds([-179, 179])
    (179.0, -179.0)
    """
    lons = np.asarray(lons, dtype=float).ravel()
    lons = lons[np.isfinite(lons)]
    if not len(lons):
        return np.nan, np.nan
    convention = _lon_convention(lons)
    circle = np.sort(lons % 360.)
    gaps = np.diff(np.concatenate([circle, [circle[0] + 360.]]))
    largest = int(np.argmax(gaps))
    west, east = circle[(largest + 1) % len(circle)], circle[largest]
    return convention(west), convention(east)


def mean_position(lats, lons):
    """
    The mean of geographic positions: the position of their mean unit vector
    (the direction of a Fisher mean), not the average of their latitudes and
    longitudes, which fails across 180 degrees or a change of convention
    (-91.7 and 268.3 are the same meridian).

    Parameters
    ----------
    lats, lons : latitudes and longitudes in degrees

    Returns
    -------
    lat, lon : floats; the longitude in the convention of the input (0 to 360
        when any exceeds 180, -180 to 180 when any is negative)

    Examples
    --------
    >>> pmag.mean_position([10, 20], [179, -179])
    (15.03..., 180.0)
    """
    lats = np.asarray(lats, dtype=float).ravel()
    lons = np.asarray(lons, dtype=float).ravel()
    keep = np.isfinite(lats) & np.isfinite(lons)
    if not keep.any():
        return np.nan, np.nan
    lats, lons = lats[keep], lons[keep]
    if len(lats) == 1:
        return float(lats[0]), float(lons[0])
    mean = fisher_mean(np.column_stack([lons, lats]).tolist())
    return float(mean['inc']), _lon_convention(lons)(mean['dec'])


def age_span(age=(), age_sigma=(), age_low=(), age_high=(), age_unit=()):
    """
    The age range spanned by a set of dated units (the sites of a location,
    say): from the smallest of their age_low, age and age - age_sigma to the
    largest of their age_high, age and age + age_sigma.

    Ages are not converted between units: units that differ give no span,
    and nor do units given for some dated units and not for others.

    Parameters
    ----------
    age, age_sigma, age_low, age_high : sequences of numbers (or text that
        reads as numbers; blanks and NaN are ignored), one per unit, of equal
        length where given
    age_unit : sequence of the units' age_unit (blank where not given)

    Returns
    -------
    span : dict with age_low, age_high and, where the units give one,
        age_unit; empty without any age
    problem : '' or why there is no span (the units differ)

    Examples
    --------
    >>> pmag.age_span(age=[100, 300], age_sigma=[10, 20], age_unit=['Ma', 'Ma'])
    ({'age_low': 90.0, 'age_high': 320.0, 'age_unit': 'Ma'}, '')
    """
    columns = [pd.to_numeric(pd.Series(list(values), dtype=object), errors='coerce')
               for values in (age, age_sigma, age_low, age_high)]
    n = max(len(c) for c in columns)
    age, sigma, low, high = (c.reindex(range(n)) for c in columns)
    unit = pd.Series(list(age_unit), dtype=object).reindex(range(n))
    unit = unit.where(unit.notna(), '').astype(str).str.strip().replace('nan', '')
    dated = (age.notna() | low.notna() | high.notna()).to_numpy()
    units = set(unit[dated & (unit != '').to_numpy()])
    if len(units) > 1:
        return {}, 'the ages are in more than one unit: {}'.format(', '.join(sorted(units)))
    if units and (dated & (unit == '').to_numpy()).any():
        return {}, 'some ages are in {} and others have no age_unit'.format(units.pop())
    lows = pd.concat([low, age, age - sigma.fillna(0)]).dropna()
    highs = pd.concat([high, age, age + sigma.fillna(0)]).dropna()
    if not len(lows) or not len(highs):
        return {}, ''
    span = {'age_low': float(lows.min()), 'age_high': float(highs.max())}
    if units:
        span['age_unit'] = units.pop()
    return span, ''


def dia_vgp(*args):  # new function interface by J.Holmes, SIO, 6/1/2011
    """
    Converts directional data (declination, inclination, alpha95) at a given
    location (Site latitude, Site longitude) to pole position (pole longitude,
    pole latitude, dp, dm).

    Parameters
    ----------
    Takes input as (Dec, Inc, a95, Site latitude, Site longitude)
    Input can be as individual values (5 parameters)
    or
    as a list of lists: [[Dec, Inc, a95, lat, lon],[Dec, Inc, a95, lat, lon]]

    Returns
    -------
    if input is individual values for one pole the return is:
    pole longitude, pole latitude, dp, dm

    if input is list of lists the return is:
    list of pole longitudes, list of pole latitudes, list of dp, list of dm
    
    Examples
    --------
    >>> pmag.dia_vgp(4, 41, 0, 33, -117)
    (41.68629415047637, 79.86259998889103, 0.0, 0.0)

    dp and dm approximate the confidence oval of the pole only for small
    alpha95: they are NaN where alpha95 is 90 degrees or more, or not a number.
    """
    # test whether arguments are one 2-D list or 5 floats
    if len(args) == 1:  # args comes in as a tuple of multi-dim lists.
        largs = list(args).pop()  # scrap the tuple.
        # reorganize the lists so that we get columns of data in each var.
        (decs, dips, a95s, slats, slongs) = list(zip(*largs))
    else:
        # When args > 1, we are receiving five floats. This usually happens when the invoking script is
        # executed in interactive mode.
        (decs, dips, a95s, slats, slongs) = (args)

    # We send all incoming data to numpy in an array form. Even if it means a
    # 1x1 matrix. That's OKAY. Really.
    (dec, dip, a95, slat, slong) = (np.array(decs), np.array(dips), np.array(a95s),
                                    np.array(slats), np.array(slongs))  # package columns into arrays
    rad = np.pi / 180.  # convert to radians
    dec, dip, a95, slat, slong = dec * rad, dip * \
        rad, a95 * rad, slat * rad, slong * rad
    p = np.arctan2(2.0, np.tan(dip))
    plat = np.arcsin(np.sin(slat) * np.cos(p) +
                     np.cos(slat) * np.sin(p) * np.cos(dec))
    beta = (np.sin(p) * np.sin(dec)) / np.cos(plat)

    # -------------------------------------------------------------------------
    # The deal with "boolmask":
    # We needed a quick way to assign matrix values based on a logic decision, in this case setting boundaries
    # on out-of-bounds conditions. Creating a matrix of boolean values the size of the original matrix and using
    # it to "mask" the assignment solves this problem nicely. The downside to this is that Numpy complains if you
    # attempt to mask a non-matrix, so we have to check for array type and do a normal assignment if the type is
    # scalar. These checks are made before calculating for the rest of the function.
    # -------------------------------------------------------------------------

    boolmask = beta > 1.  # create a mask of boolean values
    if isinstance(beta, np.ndarray):
        beta[boolmask] = 1.  # assigns 1 only to elements that mask TRUE.
    # Numpy gets upset if you try our masking trick with a scalar or a 0-D
    # matrix.
    else:
        if boolmask:
            beta = 1.
    boolmask = beta < -1.
    if isinstance(beta, np.ndarray):
        beta[boolmask] = -1.  # assigns -1 only to elements that mask TRUE.
    else:
        if boolmask:
            beta = -1.

    beta = np.arcsin(beta)
    plong = slong + np.pi - beta
    if (np.cos(p) > np.sin(slat) * np.sin(plat)).any():
        boolmask = (np.cos(p) > (np.sin(slat) * np.sin(plat)))
        if isinstance(plong, np.ndarray):
            plong[boolmask] = (slong + beta)[boolmask]
        else:
            if boolmask:
                plong = slong + beta

    boolmask = (plong < 0)
    if isinstance(plong, np.ndarray):
        plong[boolmask] = plong[boolmask] + 2 * np.pi
    else:
        if boolmask:
            plong = plong + 2 * np.pi

    boolmask = (plong > 2 * np.pi)
    if isinstance(plong, np.ndarray):
        plong[boolmask] = plong[boolmask] - 2 * np.pi
    else:
        if boolmask:
            plong = plong - 2 * np.pi

    dm = np.rad2deg(a95 * (np.sin(p) / np.cos(dip)))
    dp = np.rad2deg(a95 * ((1 + 3 * (np.cos(p)**2)) / 2))
    undefined = ~(np.asarray(a95s, dtype=float) < 90.)
    dm = np.where(undefined, np.nan, dm)
    dp = np.where(undefined, np.nan, dp)
    plat = np.rad2deg(plat)
    plong = np.rad2deg(plong)
    return plong.tolist(), plat.tolist(), dp.tolist(), dm.tolist()


def get_curve(araiblock,**kwargs):
#   curvature stuff
    import SPD.lib.leastsq_jacobian as lib_k
    pars={}
    first_Z,first_I=araiblock[0],araiblock[1]
    first_Z=np.array(first_Z).transpose()
    first_I=np.array(first_I).transpose()
    x_Arai=first_I[3]/first_Z[3][0]
    y_Arai=first_Z[3]/first_Z[3][0]
    krv_data=lib_k.AraiCurvature(x=x_Arai,y=y_Arai)
    pars['int_k']=krv_data[0]
    pars['int_k_sse']=krv_data[3]
    # segment
    if 'start' in kwargs.keys() and 'end' in kwargs.keys():
        start=kwargs['start']
        end=kwargs['end']
        x_Arai_segment = x_Arai[start:end + 1]  # chosen segent in the Arai plot
        y_Arai_segment = y_Arai[start:end + 1]  # chosen segent in the Arai plot
        krv_data=lib_k.AraiCurvature(x=x_Arai_segment,y=y_Arai_segment)
        pars['int_k_prime']=krv_data[0]
        pars['int_k_prime_sse']=krv_data[3]
    return pars

def dovds(data):
    """
    Calculates vector difference sum for demagnetization data.
    
    Parameters
    ----------
    data : nested array of data 
    
    Returns
    -------
    vds : vector difference of data as a float
    
    Examples
    --------
    >>> data = np.array([  [16.0,    43.0, 21620.33],
           [30.5,    53.6, 12922.58],
            [6.9,    33.2, 15780.08],
          [352.5,    40.2, 33947.52], 
          [354.2,    45.1, 19725.45]])
    >>> pmag.dovds(data)
    69849.6597634
    """
    vds, X = 0, []
    for rec in data:
        X.append(dir2cart(rec))
    for k in range(len(X) - 1):
        xdif = X[k + 1][0] - X[k][0]
        ydif = X[k + 1][1] - X[k][1]
        zdif = X[k + 1][2] - X[k][2]
        vds += np.sqrt(xdif**2 + ydif**2 + zdif**2)
    vds += np.sqrt(X[-1][0]**2 + X[-1][1]**2 + X[-1][2]**2)
    return vds


def vspec_magic(data):
    """
    Takes average vector of replicate measurements.
    """
    vdata, Dirdata, step_meth = [], [], ""
    if len(data) == 0:
        return vdata
    treat_init = ["treatment_temp", "treatment_temp_decay_rate", "treatment_temp_dc_on", "treatment_temp_dc_off", "treatment_ac_field", "treatment_ac_field_decay_rate", "treatment_ac_field_dc_on",
                  "treatment_ac_field_dc_off", "treatment_dc_field", "treatment_dc_field_decay_rate", "treatment_dc_field_ac_on", "treatment_dc_field_ac_off", "treatment_dc_field_phi", "treatment_dc_field_theta"]
    treats = []
#
# find keys that are used
#
    for key in treat_init:
        if key in list(data[0].keys()):
            treats.append(key)  # get a list of keys
    stop = {}
    stop["er_specimen_name"] = "stop"
    for key in treats:
        stop[key] = ""  # tells program when to quit and go home
    data.append(stop)
#
# set initial states
#
    DataState0, newstate = {}, 0
    for key in treats:
        DataState0[key] = data[0][key]  # set beginning treatment
    k, R = 1, 0
    for i in range(k, len(data)):
        FDirdata, Dirdata, DataStateCurr, newstate = [], [], {}, 0
        for key in treats:  # check if anything changed
            DataStateCurr[key] = data[i][key]
            if DataStateCurr[key].strip() != DataState0[key].strip():
                newstate = 1  # something changed
        if newstate == 1:
            if i == k:  # sample is unique
                vdata.append(data[i - 1])
            else:  # measurement is not unique
                # print "averaging: records " ,k,i
                for l in range(k - 1, i):
                    if 'orientation' in data[l]['measurement_description']:
                        data[l]['measurement_description'] = ""
                    Dirdata.append([float(data[l]['measurement_dec']), float(
                        data[l]['measurement_inc']), float(data[l]['measurement_magn_moment'])])
                    FDirdata.append(
                        [float(data[l]['measurement_dec']), float(data[l]['measurement_inc'])])
                dir, R = vector_mean(Dirdata)
                Fpars = fisher_mean(FDirdata)
                vrec = data[i - 1]
                vrec['measurement_dec'] = '%7.1f' % (dir[0])
                vrec['measurement_inc'] = '%7.1f' % (dir[1])
                vrec['measurement_magn_moment'] = '%8.3e' % (R / (i - k + 1))
                vrec['measurement_csd'] = '%7.1f' % (Fpars['csd'])
                vrec['measurement_positions'] = '%7.1f' % (Fpars['n'])
                vrec['measurement_description'] = 'average of multiple measurements'
                if "magic_method_codes" in list(vrec.keys()):
                    meths = vrec["magic_method_codes"].strip().split(":")
                    if "DE-VM" not in meths:
                        meths.append("DE-VM")
                    methods = ""
                    for meth in meths:
                        methods = methods + meth + ":"
                    vrec["magic_method_codes"] = methods[:-1]
                else:
                    vrec["magic_method_codes"] = "DE-VM"
                vdata.append(vrec)
# reset state to new one
            for key in treats:
                DataState0[key] = data[i][key]  # set beginning treatment
            k = i + 1
            if data[i]["er_specimen_name"] == "stop":
                del data[-1]  # get rid of dummy stop sign
                return vdata, treats  # bye-bye


def vspec_magic3(data):
    """
    Takes average vector of replicate measurements.

    Consecutive records with the same treatment are averaged into the last of
    them. The direction is that of the vector mean weighted by magn_moment or,
    without moments, by magn_volume or magn_mass; each of the three columns gets
    the length of its own vector mean, so that moment, volume and mass
    normalized values of a record stay in proportion. A column that is blank in
    some of the averaged records is left blank.
    """
    vdata, step_meth = [], ""
    if len(data) == 0:
        return vdata
    intensity_cols = ["magn_moment", "magn_volume", "magn_mass"]
    treat_init = ["treat_temp", "treat_temp_decay_rate", "treat_temp_dc_on", "treat_temp_dc_off", "treat_ac_field", "treat_ac_field_decay_rate", "treat_ac_field_dc_on",
                  "treat_ac_field_dc_off", "treat_dc_field", "treat_dc_field_decay_rate", "treat_dc_field_ac_on", "treat_dc_field_ac_off", "treat_dc_field_phi", "treat_dc_field_theta",'description']
    treats = []
#
# find keys that are used
#
    for key in treat_init:
        if key in list(data[0].keys()):
            treats.append(key)  # get a list of keys
    stop = {}
    stop["specimen"] = "stop"
    for key in treats:
        stop[key] = ""  # tells program when to quit and go home
    data.append(stop)
#
# set initial states
#
    DataState0, newstate = {}, 0
    for key in treats:
        DataState0[key] = data[0][key]  # set beginning treatment
    k, R = 1, 0
    for i in range(k, len(data)):
        FDirdata, DataStateCurr, newstate = [], {}, 0
        for key in treats:  # check if anything changed
            DataStateCurr[key] = data[i][key]
            DataStateCurr[key] = str(DataStateCurr[key])
            DataState0[key] = str(DataState0[key])
            if DataStateCurr[key].strip() != DataState0[key].strip():
                newstate = 1  # something changed
        if newstate == 1:
            if i == k:  # sample is unique
                vdata.append(data[i - 1])
            else:  # measurement is not unique
                # print "averaging: records " ,k,i
                for l in range(k - 1, i):
                    if 'orientation' in data[l]['description']:
                        data[l]['description'] = ""
                    FDirdata.append(
                        [float(data[l]['dir_dec']), float(data[l]['dir_inc'])])
                Fpars = fisher_mean(FDirdata)
                vrec = data[i - 1]
                # vector mean with each intensity column that all records have
                dir, means = None, {}
                for col in intensity_cols:
                    values = [str(rec.get(col, "")).strip() for rec in data[k - 1:i]]
                    if "" in values:
                        if col in vrec:
                            means[col] = ""
                        continue
                    col_dir, R = vector_mean([direction + [float(value)] for direction, value
                                              in zip(FDirdata, values)])
                    means[col] = '%8.3e' % (R / (i - k + 1))
                    if dir is None:
                        dir = col_dir
                if dir is None:
                    dir, R = vector_mean([direction + [1.] for direction in FDirdata])
                vrec['dir_dec'] = '%7.1f' % (dir[0])
                vrec['dir_inc'] = '%7.1f' % (dir[1])
                vrec.update(means)
                vrec['dir_csd'] = '%7.1f' % (Fpars['csd'])
                vrec['meas_n_orient'] = '%7.1f' % (Fpars['n'])
                descr=vrec['description']+': average of multiple measurements'
                descr=descr.strip(':')
                vrec['description'] =descr

                if "method_codes" in list(vrec.keys()):
                    meths = vrec["method_codes"].strip().split(":")
                    if "DE-VM" not in meths:
                        meths.append("DE-VM")
                    methods = ""
                    for meth in meths:
                        methods = methods + meth + ":"
                    vrec["method_codes"] = methods[:-1]
                else:
                    vrec["method_codes"] = "DE-VM"
                vdata.append(vrec)
# reset state to new one
            for key in treats:
                DataState0[key] = data[i][key]  # set beginning treatment
            k = i + 1
            if data[i]["specimen"] == "stop":
                del data[-1]  # get rid of dummy stop sign
                return vdata, treats  # bye-bye


def get_specs(data):
    """
    Takes a magic format file and returns a list of unique specimen names.
    """
    # sort the specimen names
    speclist = set()
    for rec in data:
        try:
            spec = rec["er_specimen_name"]
        except KeyError as e:
            spec = rec["specimen"]
        speclist.add(spec)
    return sorted(speclist)


def vector_mean(data):
    """
    Calculates the vector mean of a given set of vectors.
    
    Parameters
    ----------
    data :  nested array of [dec,inc,intensity]

    Returns
    -------
    dir : array of [dec, inc, 1]
    R : resultant vector length
    
    Examples 
    --------
    >>> data=np.loadtxt('data_files/vector_mean/vector_mean_example.dat')
    >>> Dir,R=pmag.vector_mean(data)
    >>> data.shape[0],Dir[0],Dir[1],R  
    (100, 1.2702459152657795, 49.62123008281823, 2289431.9813831896)
    
    >>> data = np.array([[16.0,    43.0, 21620.33],
           [30.5,    53.6, 12922.58],
            [6.9,    33.2, 15780.08],
          [352.5,    40.2, 33947.52], 
          [354.2,    45.1, 19725.45]])
    >>> pmag.vector_mean(data)
    (array([ 3.875568482416763, 43.02570375878505 ,  1.]),
     102107.93048882612)
    """
    Xbar = np.zeros((3))
    X = dir2cart(data).transpose()
    for i in range(3):
        Xbar[i] = X[i].sum()
    R = np.sqrt(Xbar[0]**2+Xbar[1]**2+Xbar[2]**2)
    Xbar = Xbar/R
    dir = cart2dir(Xbar)
    return dir, R


def mark_samp(Samps, data, crd):

    return Samps


def find_dmag_rec(s, data, **kwargs):
    """
    Returns demagnetization data for specimen s from the data. Excludes other
    kinds of experiments and "bad" measurements.

    Parameters
    ----------
    s : specimen name
    data : DataFrame with measurement data
    **kwargs :
        version : if not 3, assume data model = 2.5
        
    Returns
    -------
    datablock : nested list of data for zijderveld plotting
        [[tr, dec, inc, int, ZI, flag],...]
        tr : treatment step
        dec : declination
        inc : inclination
        int : intensity
        ZI : whether zero-field first or infield-first step
        flag : g or b , default is set to 'g'
    units : list of units found ['T','K','J'] for tesla, kelvin or joules
    """
    if 'version' in list(kwargs.keys()) and kwargs['version'] == 3:
        # data model 3 keeps the good/bad flag of a measurement in 'quality'
        flag_key = 'quality' if 'quality' in data.columns else 'flag'
        # convert dataframe to list of dictionaries
        data = data.to_dict('records')
        spec_key, dec_key, inc_key = 'specimen', 'dir_dec', 'dir_inc'
        temp_key, ac_key = 'treat_temp', 'treat_ac_field'
        meth_key = 'method_codes'
        power_key, time_key = 'treat_mw_power', 'treat_mw_time'
        Mkeys = ['magn_moment', 'magn_volume', 'magn_mass', 'magnitude']
        # just look in the intensity column
        inst_key = 'instrument_codes'
    else:
        spec_key, dec_key, inc_key = 'er_specimen_name', 'measurement_dec', 'measurement_inc'
        flag_key = 'measurement_flag'
        flag_key, temp_key, ac_key = 'measurement_flag', 'treatment_temp', 'treatment_ac_field'
        meth_key = 'magic_method_codes'
        power_key, time_key = 'treatment_mw_power', 'treatment_mw_time'
        Mkeys = ['measurement_magn_moment', 'measurement_magn_volume',
                 'measurement_magn_mass', 'measurement_magnitude']
        inst_key = 'magic_instrument_codes'

    EX = ["LP-AN-ARM", "LP-AN-TRM", "LP-ARM-AFD", "LP-ARM2-AFD", "LP-TRM-AFD",
          "LP-TRM", "LP-TRM-TD", "LP-X"]  # list of excluded lab protocols
    INC = ["LT-NO", "LT-AF-Z", "LT-T-Z",
           "LT-M-Z", "LP-PI-TRM-IZ", "LP-PI-M-IZ"]
    datablock, tr = [], ""
    therm_flag, af_flag, mw_flag = 0, 0, 0
    units = []
    spec_meas = get_dictitem(data, spec_key, s, 'T')
    for rec in spec_meas:
        if flag_key not in list(rec.keys()) or rec[flag_key] != 'b':
            rec[flag_key] = 'g'
        skip = 1
        tr = ""
        meths = rec[meth_key].split(":")
        methods = []
        for m in meths:
            methods.append(m.strip())  # get rid of the stupid spaces!
        for meth in methods:
            if meth.strip() in INC:
                skip = 0
        for meth in EX:
            if meth in methods:
                skip = 1
        if skip == 0:
            if "LT-NO" in methods:
                tr = float(rec[temp_key])
            if "LT-AF-Z" in methods:
                af_flag = 1
                try:
                    tr = float(rec[ac_key])
                except (KeyError, ValueError):
                    tr = 0
                if "T" not in units:
                    units.append("T")
            if "LT-T-Z" in methods:
                therm_flag = 1
                tr = float(rec[temp_key])
                if "K" not in units:
                    units.append("K")
            if "LT-M-Z" in methods:
                mw_flag = 1
                tr = float(rec[power_key]) * float(rec[time_key])
                if "J" not in units:
                    units.append("J")
            # looking for in-field first thellier or microwave data -
            # otherwise, just ignore this
            if "LP-PI-TRM-IZ" in methods or "LP-PI-M-IZ" in methods:
                ZI = 0
            else:
                ZI = 1
            if tr != "":
                dec, inc, int = "", "", ""
                if dec_key in list(rec.keys()) and cb.not_null(rec[dec_key], False):
                    dec = float(rec[dec_key])
                if inc_key in list(rec.keys()) and cb.not_null(rec[inc_key], False):
                    inc = float(rec[inc_key])
                for key in Mkeys:
                    if key in list(rec.keys()) and cb.not_null(rec[key], False):
                        int = float(rec[key])
                if inst_key not in list(rec.keys()):
                    rec[inst_key] = ''
                datablock.append(
                    [tr, dec, inc, int, ZI, rec[flag_key], rec[inst_key]])
    if therm_flag == 1:
        for k in range(len(datablock)):
            if datablock[k][0] == 0.:
                datablock[k][0] = 273.
    if af_flag == 1:
        for k in range(len(datablock)):
            if datablock[k][0] >= 273 and datablock[k][0] <= 323:
                datablock[k][0] = 0.
    meas_units = ""
    if len(units) > 0:
        for u in units:
            meas_units = meas_units + u + ":"
        meas_units = meas_units[:-1]
    return datablock, meas_units


def open_file(infile, verbose=True):
    """
    Open file and return a list of the file's lines.
    Try to use utf-8 encoding, and if that fails use Latin-1.

    Parameters
    ----------
    infile : str
        full path to file

    Returns
    -------
    data: list
        all lines in the file
    """
    try:
        with open(infile, "r", encoding="utf-8") as f:
            lines = list(f.readlines())
    # file might not exist
    except FileNotFoundError:
        if verbose:
            print(
                '-W- You are trying to open a file: {} that does not exist'.format(infile))
        return []
    # encoding might be wrong
    except UnicodeDecodeError:
        try:
            with open(infile, "r", encoding="Latin-1") as f:
                print(
                    '-I- Using less strict decoding for {}, output may have formatting errors'.format(infile))
                lines = list(f.readlines())
        # if file exists, and encoding is correct, who knows what the problem is
        except Exception as ex:
            print("-W- ", type(ex), ex)
            return []
    except Exception as ex:
        print("-W- ", type(ex), ex)
        return []
    # don't leave a blank line at the end; an empty file (e.g. one left by
    # an interrupted write) gives an empty list, not an IndexError
    i = 0
    while i < 10 and lines:
        if not len(lines[-1].strip("\n").strip("\t")):
            lines = lines[:-1]
            i += 1
        else:
            i = 10
    return lines


def magic_read(infile, data=None, return_keys=False, verbose=False):
    """
    Reads a Magic template file, returns data in a list of dictionaries.

    Parameters
    ----------
    Required:
        infile : the MagIC formatted tab delimited data file
            first line contains 'tab' in the first column and the data file type in the second (e.g., measurements, specimen, sample, etc.)
    Optional:
        data : data read in with, e.g., file.readlines()
    Returns
    -------
        list of dictionaries, file type
    """
    if infile:
        if not os.path.exists(infile):
            if return_keys:
                return [], 'empty_file', []
            return [], 'empty_file'
    hold, magic_data, magic_record, magic_keys = [], [], {}, []
    if data:
        lines = list(data)
    elif (not data) and (not infile):
        if return_keys:
            return [], 'empty_file', []
        return [], 'empty_file'
    else:
        # if the file doesn't exist, end here
        if not os.path.exists(infile):
            if return_keys:
                return [], 'bad_file', []
            return [], 'bad_file'
        # use custom pmagpy open_file
        lines = open_file(infile, verbose=verbose)
    if not lines:
        if return_keys:
            return [], 'bad_file', []
        return [], 'bad_file'
    d_line = lines[0][:-1].strip('\n').strip('\r').strip('\t')
    if not d_line:
        if return_keys:
            return [], 'empty_file', []
        return [], 'empty_file'
    if d_line[0] == "s" or d_line[1] == "s":
        delim = 'space'
    elif d_line[0] == "t" or d_line[1] == "t":
        delim = 'tab'
    else:
        print('-W- error reading {}. Check that this is a MagIC-format file'.format(infile))
        if return_keys:
            return [], 'bad_file', []
        return [], 'bad_file'
    if delim == 'space':
        file_type = d_line.split()[1]
    if delim == 'tab':
        file_type = d_line.split('\t')[1]
    if file_type == 'delimited':
        if delim == 'space':
            file_type = d_line.split()[2]
        if delim == 'tab':
            file_type = d_line.split('\t')[2]
    line = lines[1].strip('\n').strip('\r')
    if delim == 'space':
        line = line.split()  # lines[1][:-1].split()
    if delim == 'tab':
        line = line.split('\t')  # lines[1][:-1].split('\t')
    for key in line:
        magic_keys.append(key)
    lines = lines[2:]
    if len(lines) < 1:
        if return_keys:
            return [], 'empty_file', []
        return [], 'empty_file'
    for line in lines[:-1]:
        line.replace('\n', '')
        if delim == 'space':
            rec = line[:-1].split()
        if delim == 'tab':
            rec = line[:-1].split('\t')
        hold.append(rec)
    line = lines[-1].replace('\n', '').replace('\r', '')
    if delim == 'space':
        rec = line[:-1].split()
    if delim == 'tab':
        rec = line.split('\t')
    hold.append(rec)
    for rec in hold:
        magic_record = {}
        if len(magic_keys) > len(rec):
            # pad rec with empty strings if needed
            for i in range(len(magic_keys) - len(rec)):
                rec.append('')
        if len(magic_keys) != len(rec):
            # ignores this warning when reading the dividers in an upload.txt
            # composite file
            if rec != ['>>>>>>>>>>'] and 'delimited' not in rec[0]:
                print("Warning: Uneven record lengths detected in {}: ".format(infile))
                print('keys:', magic_keys)
                print('record:', rec)
        # modified by Ron Shaar:
        # add a health check:
        # if len(magic_keys) > len(rec): take rec
        # if len(magic_keys) < len(rec): take magic_keys
        # original code: for k in range(len(rec)):
        # channged to: for k in range(min(len(magic_keys),len(rec))):
        for k in range(min(len(magic_keys), len(rec))):
            magic_record[magic_keys[k]] = rec[k].strip('\n').strip('\r')
        magic_data.append(magic_record)
    magictype = file_type.lower().split("_")
    Types = ['er', 'magic', 'pmag', 'rmag']
    if magictype in Types:
        file_type = file_type.lower()
    if return_keys:
        return magic_data, file_type, magic_keys
    return magic_data, file_type


def magic_read_dict(path, data=None, sort_by_this_name=None, return_keys=False):
    """
    Read a magic-formatted tab-delimited file and returns a dictionary of dictionaries, with this format:
    
    {'Z35.5a': {'specimen_weight': '1.000e-03', 'er_citation_names': 'This study', 'specimen_volume': '', 'er_location_name': '', 'er_site_name': 'Z35.', 'er_sample_name': 'Z35.5', 'specimen_class': '', 'er_specimen_name': 'Z35.5a', 'specimen_lithology': '', 'specimen_type': ''}, ....}
    return data, file_type, and keys (if return_keys is true)
    """
    DATA = {}
    #fin = open(path, 'r')
    #first_line = fin.readline()
    lines = open_file(path)
    if not lines:
        if return_keys:
            return {}, 'empty_file', None
        else:
            return {}, 'empty_file'
    first_line = lines.pop(0)
    if first_line[0] == "s" or first_line[1] == "s":
        delim = ' '
    elif first_line[0] == "t" or first_line[1] == "t":
        delim = '\t'
    else:
        print('-W- error reading ', path)
        if return_keys:
            return {}, 'bad_file', None
        else:
            return {}, 'bad_file'

    file_type = first_line.strip('\n').strip('\r').split(delim)[1]

    item_type = file_type
    #item_type = file_type.split('_')[1][:-1]
    if sort_by_this_name:
        pass
    elif item_type == 'age':
        sort_by_this_name = "by_line_number"
    else:
        sort_by_this_name = item_type
    line = lines.pop(0)
    header = line.strip('\n').strip('\r').split(delim)
    counter = 0
    for line in lines:
        tmp_data = {}
        tmp_line = line.strip('\n').strip('\r').split(delim)
        for i in range(len(header)):
            if i < len(tmp_line):
                tmp_data[header[i]] = tmp_line[i].strip()
            else:
                tmp_data[header[i]] = ""
        if sort_by_this_name == "by_line_number":
            DATA[counter] = tmp_data
            counter += 1
        else:
            if tmp_data[sort_by_this_name] != "":
                DATA[tmp_data[sort_by_this_name]] = tmp_data
    if return_keys:
        return DATA, file_type, header
    else:
        return DATA, file_type


def sort_magic_data(magic_data, sort_name):
    """
    Sort magic_data by header.
    
    Parameters
    ----------
    magic_data : table from a MagIC upload (or downloaded) txt file
    sort_name : str
        name of header to sort by, ('er_specimen_name' for example)
    
    Returns 
    -------
    magic_data : sorted table by indicated sort_name
    """
    magic_data_sorted = {}
    for rec in magic_data:
        name = rec[sort_name]
        if name not in list(magic_data_sorted.keys()):
            magic_data_sorted[name] = []
        magic_data_sorted[name].append(rec)
    return magic_data_sorted


def putout(ofile, keylist, Rec):
    """
    Writes out a magic format record to ofile.
    """
    pmag_out = open(ofile, 'a')
    outstring = ""
    for key in keylist:
        try:
            outstring = outstring + '\t' + str(Rec[key]).strip()
        except:
            print(key, Rec[key])
            # raw_input()
    outstring = outstring + '\n'
    pmag_out.write(outstring[1:])
    pmag_out.close()


def first_rec(ofile, Rec, file_type):
    """
    Opens the file ofile as a magic template file with headers as the keys to Rec.
    
    Parameters
    ----------
    ofile : string with the path of the input file
    """
    keylist = []
    opened = False
    # sometimes Windows needs a little extra time to open a file
    # or else it throws an error
    while not opened:
        try:
            pmag_out = open(ofile, 'w')
            opened = True
        except IOError:
            time.sleep(1)
    outstring = "tab \t" + file_type + "\n"
    pmag_out.write(outstring)
    keystring = ""
    for key in list(Rec.keys()):
        keystring = keystring + '\t' + key.strip()
        keylist.append(key)
    keystring = keystring + '\n'
    pmag_out.write(keystring[1:])
    pmag_out.close()
    return keylist


def magic_write(ofile, Recs, file_type, dataframe=False,append=False):
    """
    Writes out a magic format list of dictionaries to ofile.

    Parameters
    ----------
    ofile : path to output file
    Recs : list of dictionaries in MagIC format OR pandas dataframe
    file_type : MagIC table type (e.g., specimens)
    dataframe : boolean
        if True, Recs is a pandas dataframe which must be converted
            to a list of dictionaries
    append : boolean
        if True, file will be appended to named file

    Returns
    -------
    [True,False] : True if successful
    ofile : same as input

    Effects
    -------
    writes a MagIC formatted file from Recs
    """
    if len(Recs) < 1:
        print('No records to write to file {}'.format(ofile))
        return False, ""
    if dataframe: # convert to traditional list of dictionaries
        Recs = Recs.astype(object).fillna("")
        Recs=Recs.to_dict('records')
    if os.path.split(ofile)[0] != "" and not os.path.isdir(os.path.split(ofile)[0]):
        os.mkdir(os.path.split(ofile)[0])
    if append:
        pmag_out = open(ofile, 'a', errors='backslashreplace')
    else:
        pmag_out = open(ofile, 'w+', errors="backslashreplace")
    outstring = "tab \t" + file_type
    outstring = outstring.strip("\n").strip(
        "\r") + "\n"  # make sure it's clean for Windows
    pmag_out.write(outstring)
    keystring = ""
    keylist = []
    for key in list(Recs[0].keys()):
        keylist.append(key)
    keylist.sort()
    for key in keylist:
        keystring = keystring + '\t' + key.strip()
    keystring = keystring + '\n'
    pmag_out.write(keystring[1:])
    for Rec in Recs:
        outstring = ""
        for key in keylist:
            try:
                outstring = outstring + '\t' + str(Rec[key]).strip()
            except KeyError:
                if 'er_specimen_name' in list(Rec.keys()):
                    print(Rec['er_specimen_name'])
                elif 'specimen' in list(Rec.keys()):
                    print(Rec['specimen'])
                elif 'er_specimen_names' in list(Rec.keys()):
                    print('specimen names:', Rec['er_specimen_names'])
                print("No data for %s" % key)
                # just skip it:
                outstring = outstring + "\t"
                # raw_input()
        outstring = outstring + '\n'
        pmag_out.write(outstring[1:])
    pmag_out.close()
    print(len(Recs), ' records written to file ', ofile)
    return True, ofile


def dotilt(dec, inc, bed_az, bed_dip):
    """
    Does a tilt correction on a direction (dec,inc) using bedding dip direction
    and bedding dip.

    Parameters
    ----------
    dec : declination directions in degrees
    inc : inclination direction in degrees
    bed_az : bedding dip direction
    bed_dip : bedding dip

    Returns
    -------
    dec,inc : a tuple of rotated dec, inc values

    Examples
    --------
    >>> pmag.dotilt(91.2,43.1,90.0,20.0)
    (90.952568837153436, 23.103411670066617)
    """
    rad = np.pi / 180.  # converts from degrees to radians
    X = dir2cart([dec, inc, 1.])  # get cartesian coordinates of dec,inc
    # get some sines and cosines of new coordinate system
    sa, ca = -np.sin(bed_az * rad), np.cos(bed_az * rad)
    cdp, sdp = np.cos(bed_dip * rad), np.sin(bed_dip * rad)
    # do the rotation
    xc = X[0] * (sa * sa + ca * ca * cdp) + X[1] * \
        (ca * sa * (1. - cdp)) + X[2] * sdp * ca
    yc = X[0] * ca * sa * (1. - cdp) + X[1] * \
        (ca * ca + sa * sa * cdp) - X[2] * sa * sdp
    zc = X[0] * ca * sdp - X[1] * sdp * sa - X[2] * cdp
    # convert back to direction:
    Dir = cart2dir([xc, yc, -zc])
    # return declination, inclination of rotated direction
    return Dir[0], Dir[1]


def dotilt_V(indat):
    """
    Does a tilt correction on an array with rows of [dec, inc, bedding dip direction, bedding dip].

    Parameters
    ----------
    indat : nested array of [[dec1, inc1, bed_az1, bed_dip1],[dec2,inc2,bed_az2,bed_dip2]...]
        declination, inclination, bedding dip direction and bedding dip

    Returns
    -------
    dec, inc : arrays of rotated declination, inclination
        
    Examples
    --------
    >>> pmag.dotilt_V(np.array([[91.2,43.1,90.0,20.0],[92.0,40.4,90.5,21.3]]))
    (array([90.95256883715344, 91.70884991139725]),
     array([23.103411670066613, 19.105747819853423]))
    """
    indat = indat.transpose()
    # unpack input array into separate arrays
    dec, inc, bed_az, bed_dip = indat[0], indat[1], indat[2], indat[3]
    rad = np.pi/180.  # convert to radians
    Dir = np.array([dec, inc]).transpose()
    X = dir2cart(Dir).transpose()  # get cartesian coordinates
    N = np.size(dec)

    # get some sines and cosines of new coordinate system
    sa, ca = -np.sin(bed_az * rad), np.cos(bed_az * rad)
    cdp, sdp = np.cos(bed_dip * rad), np.sin(bed_dip * rad)
    # do the rotation
    xc = X[0] * (sa * sa + ca * ca * cdp) + X[1] * \
        (ca * sa * (1. - cdp)) + X[2] * sdp * ca
    yc = X[0] * ca * sa * (1. - cdp) + X[1] * \
        (ca * ca + sa * sa * cdp) - X[2] * sa * sdp
    zc = X[0] * ca * sdp - X[1] * sdp * sa - X[2] * cdp
    # convert back to direction:
    cart = np.array([xc, yc, -zc]).transpose()
    Dir = cart2dir(cart).transpose()
    # return declination, inclination arrays of rotated direction
    return Dir[0], Dir[1]


def dogeo(dec, inc, az, pl):
    """
    Rotates declination and inclination into geographic coordinates using the
    azimuth and plunge of the X direction (lab arrow) of a specimen.

    Parameters
    ----------
    dec : declination in specimen coordinates
    inc : inclination in specimen coordinates

    Returns
    -------
    rotated_direction : tuple of declination, inclination in geographic coordinates

    Examples
    --------
    >>> pmag.dogeo(0.0,90.0,0.0,45.5)
    (180.0, 44.5)
    """
    A1, A2, A3 = [], [], []  # set up lists for rotation vector
    # put dec inc in direction list and set  length to unity
    Dir = [dec, inc, 1.]
    X = dir2cart(Dir)  # get cartesian coordinates
    #
    #   set up rotation matrix
    #
    A1 = dir2cart([az, pl, 1.])
    A2 = dir2cart([az + 90., 0, 1.])
    A3 = dir2cart([az - 180., 90. - pl, 1.])
    #
    # do rotation
    #
    xp = A1[0] * X[0] + A2[0] * X[1] + A3[0] * X[2]
    yp = A1[1] * X[0] + A2[1] * X[1] + A3[1] * X[2]
    zp = A1[2] * X[0] + A2[2] * X[1] + A3[2] * X[2]
    #
    # transform back to dec,inc
    #
    Dir_geo = cart2dir([xp, yp, zp])
    return Dir_geo[0], Dir_geo[1]    # send back declination and inclination


def dogeo_V(indat):
    """
    Rotates declination and inclination into geographic coordinates using the
    azimuth and plunge of the X direction (lab arrow) of a specimen.

    Parameters
    ----------
    indat : array of lists 
        data format: [dec, inc, az, pl] 

    Returns
    -------
    two arrays : 
        an array of declinations
        an array of inclinations
        
    Examples
    --------
    >>> pmag.dogeo_V(np.array([[0.0,90.0,0.0,45.5],[0.0,90.0,0.0,45.5]]))
    (array([180., 180.]), array([44.5, 44.5]))
    """
    indat = indat.transpose()
    # unpack input array into separate arrays
    dec, inc, az, pl = indat[0], indat[1], indat[2], indat[3]
    Dir = np.array([dec, inc]).transpose()
    X = dir2cart(Dir).transpose()  # get cartesian coordinates
    N = np.size(dec)
    A1 = dir2cart(np.array([az, pl, np.ones(N)]).transpose()).transpose()
    A2 = dir2cart(
        np.array([az + 90., np.zeros(N), np.ones(N)]).transpose()).transpose()
    A3 = dir2cart(
        np.array([az - 180., 90. - pl, np.ones(N)]).transpose()).transpose()

# do rotation
#
    xp = A1[0] * X[0] + A2[0] * X[1] + A3[0] * X[2]
    yp = A1[1] * X[0] + A2[1] * X[1] + A3[1] * X[2]
    zp = A1[2] * X[0] + A2[2] * X[1] + A3[2] * X[2]
    cart = np.array([xp, yp, zp]).transpose()
#
# transform back to dec,inc
#
    Dir_geo = cart2dir(cart).transpose()
    # send back declination and inclination arrays
    return Dir_geo[0], Dir_geo[1]


def dodirot(D, I, Dbar, Ibar):
    """
    Rotate a direction (declination, inclination) by the difference between
    dec = 0 and inc = 90 and the provided desired mean direction.

    Parameters
    ----------
    D : declination to be rotated
    I : inclination to be rotated
    Dbar : declination of desired mean
    Ibar : inclination of desired mean

    Returns
    -------
    drot, irot : rotated declination and inclination
        
    Examples
    --------
    >>> pmag.dodirot(0,90,5,85)
    (5.0, 85.0)
    """
    drot, irot = dogeo(D, I, Dbar, 90. - Ibar)
    drot = (drot-180.) % 360. 
    return drot, irot


def dodirot_V(di_array, Dbar, Ibar):
    """
    Rotate an array of declination, inclination pairs by the difference between
    dec = 0 and inc = 90 and the provided desired mean direction

    Parameters
    ----------
    di_array : numpy array of [[Dec1,Inc1],[Dec2,Inc2],....]
    Dbar : declination of desired mean
    Ibar : declination of desired mean

    Returns
    -------
    array 
        Rotated decs and incs: [[rot_Dec1,rot_Inc1],[rot_Dec2,rot_Inc2],....]
    
    Examples
    --------
    >>> di_array = np.array([[0,90],[0,90],[0,90]])
    >>> pmag.dodirot_V(di_array,5,15)
    array([[ 5.               , 15.000000000000002],
        [ 5.               , 15.000000000000002],
        [ 5.               , 15.000000000000002]])
    """
    N = di_array.shape[0]
    DipDir, Dip = np.ones(N, dtype=np.float64).transpose(
    )*(Dbar-180.), np.ones(N, dtype=np.float64).transpose()*(90.-Ibar)
    di_array = di_array.transpose()
    data = np.array([di_array[0], di_array[1], DipDir, Dip]).transpose()
    drot, irot = dotilt_V(data)
    drot = (drot-180.) % 360. 
    return np.column_stack((drot, irot))


def find_samp_rec(s, data, az_type):
    """
    Find the orientation info for samp s
    """
    datablock, or_error, bed_error = [], 0, 0
    orient = {}
    orient["sample_dip"] = ""
    orient["sample_azimuth"] = ""
    orient['sample_description'] = ""
    for rec in data:
        if rec["er_sample_name"].lower() == s.lower():
            if 'sample_orientation_flag' in list(rec.keys()) and rec['sample_orientation_flag'] == 'b':
                orient['sample_orientation_flag'] = 'b'
                return orient
            if "magic_method_codes" in list(rec.keys()) and az_type != "0":
                methods = rec["magic_method_codes"].replace(" ", "").split(":")
                if az_type in methods and "sample_azimuth" in list(rec.keys()) and rec["sample_azimuth"] != "":
                    orient["sample_azimuth"] = float(rec["sample_azimuth"])
                if "sample_dip" in list(rec.keys()) and rec["sample_dip"] != "":
                    orient["sample_dip"] = float(rec["sample_dip"])
                if "sample_bed_dip_direction" in list(rec.keys()) and rec["sample_bed_dip_direction"] != "":
                    orient["sample_bed_dip_direction"] = float(
                        rec["sample_bed_dip_direction"])
                if "sample_bed_dip" in list(rec.keys()) and rec["sample_bed_dip"] != "":
                    orient["sample_bed_dip"] = float(rec["sample_bed_dip"])
            else:
                if "sample_azimuth" in list(rec.keys()):
                    orient["sample_azimuth"] = float(rec["sample_azimuth"])
                if "sample_dip" in list(rec.keys()):
                    orient["sample_dip"] = float(rec["sample_dip"])
                if "sample_bed_dip_direction" in list(rec.keys()):
                    orient["sample_bed_dip_direction"] = float(
                        rec["sample_bed_dip_direction"])
                if "sample_bed_dip" in list(rec.keys()):
                    orient["sample_bed_dip"] = float(rec["sample_bed_dip"])
                if 'sample_description' in list(rec.keys()):
                    orient['sample_description'] = rec['sample_description']
        if orient["sample_azimuth"] != "":
            break
    return orient


def Vdiff(D1, D2):
    """
    Calculates the vector difference between two directions D1, D2.
    
    Parameters
    ----------
    D1 : Direction 1 as an array of [declination, inclination] pair or pairs
    D2 : Direction 2 as an array of [declination, inclination] pair or pairs
    
    Returns
    ------
    array 
        The vector difference between D1 and D2
        
    Examples
    --------
    >>> pmag.Vdiff([350.0,10.0],[320.0,20.0])
    array([ 60.00000000000001 , -18.61064009110688 ,   0.527588019973717])
    """
    A = dir2cart([D1[0], D1[1], 1.])
    B = dir2cart([D2[0], D2[1], 1.])
    C = []
    for i in range(3):
        C.append(A[i] - B[i])
    return cart2dir(C)


def angle(D1, D2):
    """
    Calculate the angle between two directions.

    Parameters
    ----------
    D1 : Direction 1 as an array of [declination, inclination] pair or pairs
    D2 : Direction 2 as an array of [declination, inclination] pair or pairs
        Any third column (intensity) is ignored. D1 and D2 must have the same
        number of directions, or one of them must be a single direction that
        is compared against every direction in the other.

    Returns
    -------
    angles : array
        angle in degrees between each pair of directions, with one element
        per pair

    Raises
    ------
    ValueError
        if D1 and D2 contain different numbers of directions and neither is
        a single direction

    Examples
    --------
    >>> pmag.angle([350.0,10.0],[320.0,20.0])
    array([ 30.59060998])

    >>> pmag.angle([[350.0,10.0],[320.0,20.0]],[[345,13],[340,14]])
    array([ 5.744522410794302, 20.026413431433475])

    >>> pmag.angle([[350.0,10.0],[320.0,20.0]],[345,13])
    array([ 5.744522410794302, 24.938515705411056])
    """
    D1 = np.array(D1)
    if len(D1.shape) > 1:
        D1 = D1[:, 0:2]  # strip off intensity
    else:
        D1 = D1[:2]
    D2 = np.array(D2)
    if len(D2.shape) > 1:
        D2 = D2[:, 0:2]  # strip off intensity
    else:
        D2 = D2[:2]
    X1 = dir2cart(D1)  # convert to cartesian from polar
    X2 = dir2cart(D2)
    if X1.shape[0] != X2.shape[0] and 1 not in (X1.shape[0], X2.shape[0]):
        raise ValueError("D1 and D2 must contain the same number of directions "
                         "or one of them must be a single direction, got "
                         f"{X1.shape[0]} and {X2.shape[0]}")
    # dot products of unit vectors, clipped because roundoff can push them past +/-1
    cos_angles = np.clip(np.sum(X1 * X2, axis=1), -1., 1.)
    return np.degrees(np.arccos(cos_angles))


def cart2dir(cart):
    """
    Converts a direction in cartesian coordinates into declinations and inclination.

    Parameters
    ----------
    cart : list of [x,y,z] or list of lists [[x1,y1,z1],[x2,y2,z2]...]

    Returns
    -------
    direction_array : array of [declination, inclination, intensity]

    Examples
    --------
    >>> pmag.cart2dir([0,1,0])
    array([ 90.,   0.,   1.])
    """
    cart = np.array(cart)
    if not np.iscomplexobj(cart):
        # integer components (e.g. microA/m read from a .col file) would overflow when squared
        cart = np.asarray(cart, dtype=float)
    rad = np.pi/180.  # constant to convert degrees to radians
    if len(cart.shape) > 1:
        Xs, Ys, Zs = cart[:, 0], cart[:, 1], cart[:, 2]
    else:  # single vector
        Xs, Ys, Zs = cart[0], cart[1], cart[2]
    if np.iscomplexobj(Xs):
        Xs = Xs.real
    if np.iscomplexobj(Ys):
        Ys = Ys.real
    if np.iscomplexobj(Zs):
        Zs = Zs.real
    Rs = np.sqrt(Xs**2 + Ys**2 + Zs**2)  # calculate resultant vector length
    # calculate declination taking care of correct quadrants (arctan2) and
    # making modulo 360.
    Decs = (np.arctan2(Ys, Xs) / rad) % 360.
    try:
        # calculate inclination (converting to degrees) #
        Incs = np.arcsin(Zs / Rs) / rad
    except:
        print('trouble in cart2dir')  # most likely division by zero somewhere
        return np.zeros(3)
    
    direction_array = np.array([Decs, Incs, Rs]).transpose()  # directions list
    
    return direction_array  # return the directions list


def tauV(T):
    """
    Gets the eigenvalues (tau) and eigenvectors (V) from 3x3 matrix T.
    
    Parameters
    ----------
    T : 3x3 matrix 
        
    Returns
    -------
    t : eigenvalues for the given matrix (T), normalized by the absolute value
        of its trace, in decreasing order (negative for a negative trace)
    V : eigenvectors for the given matrix (T), in the order of t
        
    Examples 
    --------
    >>> T = [[2,4,6],
             [10,2,5],
             [1,7,8]]
    >>> pmag.tauV(T)
    ([(1.2709559412652764+0j),
      (-0.13547797063263817+0.11627030078868397j),
      (-0.13547797063263817-0.11627030078868397j)],
     [array([0.473150982577391+0.j, 0.600336609447566+0.j,
         0.644766704353637+0.j]),
      array([-0.006695867252108+0.161305398937403j,
          0.801217123829199+0.j               ,
         -0.567608562961462-0.09903218351161j ]),
      array([-0.006695867252108-0.161305398937403j,
          0.801217123829199-0.j               ,
         -0.567608562961462+0.09903218351161j ])])
    """
    t, V, tr = [], [], 0.
    evalues, evectmps = linalg.eig(T)
    # a symmetric tensor has real eigenvalues; eig hands them back as complex with a zero
    # imaginary part, which would otherwise be discarded with a ComplexWarning downstream
    if np.iscomplexobj(evalues) and not np.any(evalues.imag) and not np.any(evectmps.imag):
        evalues, evectmps = evalues.real, evectmps.real
    # to make compatible with Numeric convention
    evectors = np.transpose(evectmps)
    for tau in evalues:
        tr += tau
    if tr == 0:
        return t, V
    # normalized by the absolute value of the trace, so that the order of the
    # eigenvalues is that of the tensor: for a negative trace (a diamagnetic
    # susceptibility) they stay negative, and the first is the largest (the
    # least negative), as AGICO's Ax1
    evalues = evalues / abs(tr)
    # sort evalues, evectors in decreasing order
    for k in sorted(range(3), key=lambda k: -np.real(evalues[k])):
        t.append(evalues[k])
        V.append(evectors[k])
    return t, V


def Tmatrix(X):
    """
    Gets the orientation matrix (T) from data in X.
    
    Parameters
    ----------
    X : nested lists of input data 
    
    Returns
    -------
    T : orientation matrix as a nested list
    
    Examples 
    --------
    >>> X = [[1., 0.8, 5.], [0.5, 0.2, 2.], [1.4, 0.6, 0.1]]
    >>> pmag.Tmatrix(X)
    [[3.21, 1.74, 6.14], [1.74, 1.04, 4.46], [6.14, 4.46, 29.01]]
    """
    T = [[0., 0., 0.], [0., 0., 0.], [0., 0., 0.]]
    for row in X:
        for k in range(3):
            for l in range(3):
                T[k][l] += row[k] * row[l]
    return T


def dir2cart(d):
    """
    Converts a list or array of vector directions in degrees (declination,
    inclination) to an array of the direction in cartesian coordinates (x,y,z).

    Parameters
    ----------
    d : list or array of [dec,inc] or [dec,inc,intensity]

    Returns
    -------
    cart : array of [x,y,z]

    Examples
    --------
    >>> pmag.dir2cart([200,40,1])
    array([-0.71984631, -0.26200263,  0.64278761])
    
    >>> pmag.dir2cart([200,40])
    array([[-0.719846310392954, -0.262002630229385,  0.642787609686539]])
    
    >>> data = np.array([  [16.0,    43.0, 21620.33],
           [30.5,    53.6, 12922.58],
            [6.9,    33.2, 15780.08],
          [352.5,    40.2, 33947.52], 
          [354.2,    45.1, 19725.45]])
    >>> pmag.dir2cart(data)
    array([[15199.574113612794 ,  4358.407742577491 , 14745.029604010038 ],
       [ 6607.405832448041 ,  3892.0594770716   , 10401.304487835589 ],
       [13108.574245285025 ,  1586.3117853121191,  8640.591471770322 ],
       [25707.154931463603 , -3384.411152593326 , 21911.687763162565 ],
       [13852.355235322588 , -1407.0709331498472, 13972.322052043308 ]])
    """
    rad = np.pi/180.
    ints = np.ones(len(d)).transpose()  # get an array of ones to plug into dec,inc pairs
    d = np.array(d).astype('float')
    if len(d.shape) > 1:  # array of vectors
        decs, incs = d[:, 0] * rad, d[:, 1] * rad
        if d.shape[1] == 3:
            ints = d[:, 2]  # take the given lengths
    else:  # single vector
        decs, incs = np.array(float(d[0])) * rad, np.array(float(d[1])) * rad
        if len(d) == 3:
            ints = np.array(d[2])
        else:
            ints = np.array([1.])
    cart = np.array([ints * np.cos(decs) * np.cos(incs), ints *
                     np.sin(decs) * np.cos(incs), ints * np.sin(incs)])
    cart = np.array([ints * np.cos(decs) * np.cos(incs), ints *
                     np.sin(decs) * np.cos(incs), ints * np.sin(incs)]).transpose()
    return cart


def dms2dd(d):
    """
    Converts a list or array of degree, minute, second locations to an array of decimal degrees. 
    
    Parameters
    ----------
    d : list or array of [deg, min, sec]
    
    Returns
    -------
    d : input list or array 
    dd : int 
        decimal degree corresponding to d
        
    Examples
    --------
    >>> pmag.dms2dd([60,35,15])
    60 35 15
    array(60.587500000000006)
    
    >>> data = np.array([  [16.0,    43.0, 33],
           [30.5,    53.6, 58],
            [6.9,    33.2, 8],
          [352.5,    40.2, 52], 
          [354.2,    45.1, 45]])
    >>> pmag.dms2dd(data)
    [ 16.   30.5   6.9 352.5 354.2] [43.  53.6 33.2 40.2 45.1] [33. 58.  8. 52. 45.]
    array([ 16.72583333333333 ,  31.409444444444446,   7.455555555555557,
           353.18444444444447 , 354.96416666666664 ])
    """
    # converts list or array of degree, minute, second locations to array of
    # decimal degrees
    d = np.array(d)
    if len(d.shape) > 1:  # array of angles
        degs, mins, secs = d[:, 0], d[:, 1], d[:, 2]
        print(degs, mins, secs)
    else:  # single vector
        degs, mins, secs = np.array(d[0]), np.array(d[1]), np.array(d[2])
        #print(degs, mins, secs)
    dd = np.array(degs + (mins / 60.0) + (secs / 3600.0)).transpose()
    return dd


def findrec(s, data):
    """
    Finds all the records belonging to s in data.
    
    Parameters
    ----------
    s : str
        data value of interest
    data : nested list of data 
        eg. [[treatment,dec,inc,int,quality],...]
    
    Returns
    -------
    datablock : nested list of data relating to s
    
    Examples 
    --------
    >>> data = [['treatment','dec','inc','int','quality'],['treatment1','dec1','inc1','int1','quality1']]
    >>> pmag.findrec('treatment', data)
    [['dec', 'inc', 'int', 'quality']]
    """
    datablock = []
    for rec in data:
        if s == rec[0]:
            datablock.append([rec[1], rec[2], rec[3], rec[4]])
    return datablock


def domean(data, start, end, calculation_type):
    """
    Gets average direction using Fisher or principal component analysis (line or plane) methods.

    Parameters
    ----------
    data : nest list of data
        eg. [[treatment,dec,inc,int,quality],...]
    start : step being used as start of fit (often temperature minimum)
    end : step being used as end of fit (often temperature maximum)
    calculation_type : string describing type of calculation to be made
    'DE-BFL' (line), 'DE-BFL-A' (line-anchored), 'DE-BFL-O' (line-with-origin),
    'DE-VM' (vector mean), 'DE-BFP' (plane), 'DE-FM' (Fisher mean)

    Returns
    -------
    mpars : dictionary
        The keys within are "specimen_n","measurement_step_min", "measurement_step_max","specimen_mad","specimen_dec","specimen_inc".

    Notes
    -----
    Lines and planes are principal component fits (Kirschvink, 1980). A free
    line ('DE-BFL') is fit about the centre of mass of the selected steps; an
    anchored line ('DE-BFL-A') is the principal eigenvector of the orientation
    tensor taken about the origin, and its MAD is calculated from the same
    tensor. Free lines point along the vector removed between the first and
    last steps. Anchored lines point toward the selected steps (along their
    vector sum), whichever of the first and last steps is the larger.
    'specimen_dang' is not returned for anchored lines. A line with the
    origin ('DE-BFL-O') is a free line fit to the selected steps and the
    origin, which is added as a point: the line passes through the centre of
    mass of the N steps and the origin, the mean of N + 1 points.
    'specimen_n' is the number of steps, N: the origin is not a
    measurement, and the method code says it was used. A vector mean
    ('DE-VM') is the direction of the sum of the selected steps, including
    their intensities; it has no MAD, and its 'specimen_dang' is -1.
    """
    mpars = {}
    datablock = []
    start0, end0 = start, end
    # indata = [rec.append('g') if len(rec)<6 else rec for rec in indata] #
    # this statement doesn't work!
    indata = []
    for rec in data:
        if len(rec) < 6:
            rec.append('g')
        indata.append(rec)
    if indata[start0][5] == 'b':
        print("Can't select 'bad' point as start for PCA")
    flags = [x[5] for x in indata]
    bad_before_start = flags[:start0].count('b')
    bad_in_mean = flags[start0:end0 + 1].count('b')
    start = start0 - bad_before_start
    end = end0 - bad_before_start - bad_in_mean
    datablock = [x for x in indata if x[5] == 'g']
    if indata[start0] != datablock[start]:
        print('problem removing bad data in pmag.domean start of datablock shifted:\noriginal: %d\nafter removal: %d' % (
            start0, indata.index(datablock[start])))
    if indata[end0] != datablock[end]:
        print('problem removing bad data in pmag.domean end of datablock shifted:\noriginal: %d\nafter removal: %d' % (
            end0, indata.index(datablock[end])))
    mpars["calculation_type"] = calculation_type
    rad = np.pi/180.
    if end > len(datablock) - 1 or end < start:
        end = len(datablock) - 1
    control, data, X, Nrec = [], [], [], float(end - start + 1)
    cm = [0., 0., 0.]
#
#  get cartesian coordinates
#
    fdata = []
    for k in range(start, end + 1):
        if calculation_type in ('DE-BFL', 'DE-BFL-A', 'DE-BFL-O', 'DE-VM'):  # lines and vector means use intensity
            data = [datablock[k][1], datablock[k][2], datablock[k][3]]
        else:
            data = [datablock[k][1], datablock[k][2], 1.0]  # unit weight
        fdata.append(data)
        cart = dir2cart(data)
        X.append(cart)
    if calculation_type == 'DE-BFL-O':  # include origin as point
        X.append([0., 0., 0.])
        # the origin is one of the points: the centre of mass is the mean of
        # the selected steps and the origin (not of the steps alone)
        Nrec += 1.
    if calculation_type == 'DE-FM':  # for fisher means
        fpars = fisher_mean(fdata)
        mpars["specimen_direction_type"] = 'l'
        mpars["specimen_dec"] = fpars["dec"]
        mpars["specimen_inc"] = fpars["inc"]
        mpars["specimen_alpha95"] = fpars["alpha95"]
        mpars["specimen_n"] = fpars["n"]
        mpars["specimen_r"] = fpars["r"]
        mpars["measurement_step_min"] = indata[start0][0]
        mpars["measurement_step_max"] = indata[end0][0]
        mpars["center_of_mass"] = cm
        mpars["specimen_dang"] = -1
        return mpars
    if calculation_type == 'DE-VM':  # vector mean, including the magnitudes of the steps
        Dir, R = vector_mean(fdata)
        mpars["specimen_direction_type"] = 'l'
        mpars["specimen_dec"] = Dir[0]
        mpars["specimen_inc"] = Dir[1]
        mpars["specimen_n"] = len(fdata)
        mpars["measurement_step_min"] = indata[start0][0]
        mpars["measurement_step_max"] = indata[end0][0]
        mpars["center_of_mass"] = cm  # the mean is drawn through the origin
        mpars["specimen_dang"] = -1
        return mpars
#
#   get center of mass for principal components (DE-BFL or DE-BFP)
#
    for cart in X:
        for l in range(3):
            cm[l] += cart[l] / Nrec
    mpars["center_of_mass"] = cm

#
#   transform to center of mass (if best-fit line)
#
    if calculation_type != 'DE-BFP':
        mpars["specimen_direction_type"] = 'l'
    if calculation_type == 'DE-BFL' or calculation_type == 'DE-BFL-O':  # not for planes or anchored lines
        for k in range(len(X)):
            for l in range(3):
                X[k][l] = X[k][l] - cm[l]
    else:
        mpars["specimen_direction_type"] = 'p'

#
#   put in T matrix
#
    T = np.array(Tmatrix(X))
#
#   get sorted evals/evects
#
    t, V = tauV(T)
    if t == []:
        mpars["specimen_direction_type"] = "Error"
        print("Error in calculation")
        return mpars
    v1, v3 = V[0], V[2]
    # eigenvalues that are zero can come out slightly negative from rounding: for a free line
    # through two steps the centred points are collinear and the second and third are zero, and
    # a negative sum would make the MAD NaN instead of 0
    if t[2] < 0:
        t[2] = 0  # make positive
    if t[1] < 0:
        t[1] = 0
    if calculation_type == 'DE-BFL-A':
        # anchored line: the principal eigenvector of the orientation tensor
        # taken about the origin (Kirschvink, 1980). The line passes through
        # the origin, so it points toward the selected steps (along their
        # vector sum); the vector removed between the first and last steps,
        # used for free lines, reverses when the last step is the larger
        v1 = np.array(v1).real
        control = np.sum([dir2cart(step) for step in fdata], axis=0)
        if np.dot(v1, control) == 0:  # steps balanced about the origin
            control = np.array(dir2cart(fdata[0])) - np.array(dir2cart(fdata[-1]))
        if np.dot(v1, control) < 0:
            v1 = -v1
        Dir = cart2dir(v1)
        mpars["specimen_direction_type"] = 'l'
        mpars["specimen_dec"] = Dir[0]
        mpars["specimen_inc"] = Dir[1]
        mpars["specimen_n"] = len(fdata)
        mpars["measurement_step_min"] = indata[start0][0]
        mpars["measurement_step_max"] = indata[end0][0]
        mpars["center_of_mass"] = cm
        s1 = np.sqrt(t[0])
        MAD = np.arctan(np.sqrt(t[1] + t[2]) / s1) / rad
        if np.iscomplexobj(MAD):
            MAD = MAD.real
        mpars["specimen_mad"] = MAD
        return mpars
    if calculation_type != 'DE-BFP':
        #
        #   get control vector for principal component direction
        #
        rec = [datablock[start][1], datablock[start][2], datablock[start][3]]
        P1 = dir2cart(rec)
        rec = [datablock[end][1], datablock[end][2], datablock[end][3]]
        P2 = dir2cart(rec)
#
#   get right direction along principal component
##
        for k in range(3):
            control.append(P1[k] - P2[k])
        # changed by rshaar
        # control is taken as the center of mass
        # control=cm

        dot = 0
        for k in range(3):
            dot += v1[k] * control[k]
        if dot < -1:
            dot = -1
        if dot > 1:
            dot = 1
        if np.arccos(dot) > (np.pi / 2.):
            for k in range(3):
                v1[k] = -v1[k]
#   get right direction along principal component
#
        s1 = np.sqrt(t[0])
        Dir = cart2dir(v1)
        MAD = np.arctan(np.sqrt(t[1] + t[2]) / s1) / rad
        if np.iscomplexobj(MAD):
            MAD = MAD.real
    if calculation_type == "DE-BFP":
        Dir = cart2dir(v3)
        MAD = (np.arctan(np.sqrt((t[2] / t[1]) + (t[2] / t[0]))) / rad)
        if np.iscomplexobj(MAD):
            MAD = MAD.real
#
#   get angle with  center of mass
#
    CMdir = cart2dir(cm)
    Dirp = [Dir[0], Dir[1], 1.]
    dang = angle(CMdir, Dirp)
    mpars["specimen_dec"] = Dir[0]
    mpars["specimen_inc"] = Dir[1]
    mpars["specimen_mad"] = MAD
    # the number of steps in the fit: for DE-BFL-O the origin is not a measurement (its use is
    # given by the method code)
    mpars["specimen_n"] = len(fdata)
    mpars["specimen_dang"] = dang[0]
    mpars["measurement_step_min"] = indata[start0][0]
    mpars["measurement_step_max"] = indata[end0][0]
    return mpars



#: method codes of the zero-field steps of a demagnetization experiment (and of the NRM)
DEMAG_STEP_CODES = ('LT-NO', 'LT-AF-Z', 'LT-T-Z', 'LT-M-Z', 'LT-LT-Z')
#: experiments whose steps are never demagnetization data, though they may carry those codes
DEMAG_EXCLUDED_PROTOCOLS = ('LP-AN-ARM', 'LP-AN-TRM', 'LP-ARM', 'LP-ARM-AFD', 'LP-ARM2-AFD', 'LP-IRM-AFD',
                            'LP-TRM-AFD', 'LP-TRM', 'LP-TRM-TD', 'LP-X', 'LP-PI-ARM')
#: the columns of a demagnetization step table holding each coordinate system's directions
DEMAG_COORD_COLUMNS = {-1: ('dec_s', 'inc_s'), 0: ('dec_g', 'inc_g'), 100: ('dec_t', 'inc_t')}
#: the method codes of a fit in each coordinate system (dir_tilt_correction)
DEMAG_COORD_CODES = {-1: ['DA-DIR'], 0: ['DA-DIR-GEO'], 100: ['DA-DIR-GEO', 'DA-DIR-TILT']}


def _demag_blank(value):
    """True for None, NaN and blank text"""
    if value is None:
        return True
    if isinstance(value, float) and np.isnan(value):
        return True
    return isinstance(value, str) and value.strip() == ''


def _demag_number(value, default=np.nan):
    """value as a float; default when it is blank or not a number"""
    try:
        return default if _demag_blank(value) else float(value)
    except (TypeError, ValueError):
        return default



def plane_best_fit_vectors(records):
    """
    The best-fit vectors of the planes of a set of directions (McFadden and
    McElhinny, 1988): the point of each plane's great circle that the
    combined mean of lines and planes places its direction at (dolnp's bfv).
    A plane alone has no mean to converge on: its vector is the point of its
    circle closest to the direction dolnp starts from (lnp_start_vector: its
    last demagnetization step, end_dec/end_inc, or its stored best-fit
    vector).

    Parameters
    ----------
    records : list of dicts with dir_dec, dir_inc and dir_type ('l' or 'p'),
        and, where known, end_dec/end_inc or dir_bfv_dec/dir_bfv_inc

    Returns
    -------
    list of (dec, inc), one per plane in the order of records; empty without a plane
    """
    if not records:
        return []
    if len(records) == 1:
        rec = records[0]
        if rec.get('dir_type') != 'p':
            return []
        pole = dir2cart([float(rec['dir_dec']), float(rec['dir_inc']), 1.0])
        dec, inc = cart2dir(vclose(pole, lnp_start_vector(records)))[:2]
        return [(float(dec), float(inc))]
    return [(float(dec), float(inc)) for dec, inc in dolnp(records, 'dir_type', numeric=True)['bfv']]

def demag_display_value(value, unit, treat_type=''):
    """
    A treatment in the units it is shown in: mT for an AF field (T), degrees C
    for a temperature (K), as given otherwise; 0 for the NRM.
    """
    if treat_type == 'NRM':
        return 0.0
    if unit == 'T':
        return value * 1e3
    if unit == 'K':
        return value - 273.
    return value


def demag_step_label(value, unit, treat_type=''):
    """
    The label of a demagnetization step: 'NRM', '10 mT', '500°C', '20 J'.

    Examples
    --------
    >>> pmag.demag_step_label(0.01, 'T')
    '10 mT'
    >>> pmag.demag_step_label(773., 'K')
    '500°C'
    """
    if treat_type == 'NRM':
        return 'NRM'
    value = demag_display_value(value, unit, treat_type)
    if unit == 'T':
        return '{:g} mT'.format(value)
    if unit == 'K':
        return '{:.0f}°C'.format(value)
    if unit == 'J':
        return '{:g} J'.format(value)
    return '{:g}'.format(value)


def demag_step_table(rows, intensity_column='magn_moment', azimuth=np.nan, dip=np.nan,
                     bed_dip_direction=np.nan, bed_dip=np.nan, positions=None, warnings=None):
    """
    The demagnetization steps of one specimen from its rows of a MagIC
    measurements table, in measurement order, with their directions in
    specimen, geographic and tilt-corrected coordinates.

    The steps are the NRM and the zero-field steps (DEMAG_STEP_CODES: AF,
    thermal, microwave, low-temperature) of experiments that are not
    anisotropy, TRM, ARM or IRM experiments (DEMAG_EXCLUDED_PROTOCOLS). A row
    without a direction is left out, and so is a row without an intensity or
    a treatment (which warnings says). Repeated steps are kept, as measured:
    the quality column says which are flagged bad.

    Parameters
    ----------
    rows : DataFrame of the specimen's measurement rows, or a dict of
        their columns as lists (quicker for many specimens)
    intensity_column : the column the moments are read from, default
        'magn_moment' (magn_volume, magn_mass, magn_uncal)
    azimuth, dip : the orientation of the specimen's x direction (as in a
        MagIC samples table); without them there are no geographic or
        tilt-corrected directions
    bed_dip_direction, bed_dip : the bedding; without it there are no
        tilt-corrected directions
    positions : the rows' positions in the measurements table, default the
        DataFrame's index where it is of integers (as pandas.read_csv gives
        it), otherwise 0, 1, 2 ...
    warnings : a list the reasons for leaving rows out are appended to

    Returns
    -------
    DataFrame, one row per step: sequence (0, 1, 2 ...), meas_pos,
    measurement, experiment, treat_type ('NRM', 'AF', 'T', 'MW'), treat_value
    (SI: T, K, J), treat_unit, dec_s, inc_s, moment, csd, quality ('g' or
    'b'), method_codes, label, treat_display (mT, degrees C), moment_norm
    (moment / NRM), dec_g, inc_g, dec_t, inc_t (NaN where the orientation
    does not give them); empty when there is no step
    """
    if isinstance(rows, pd.DataFrame):
        if positions is None and pd.api.types.is_integer_dtype(rows.index):
            positions = rows.index.tolist()
        rows = {name: rows[name].tolist() for name in rows.columns}
    n = len(next(iter(rows.values()))) if rows else 0
    if positions is None:
        positions = list(range(n))

    def column(name):
        values = rows.get(name)
        return list(values) if values is not None else [None] * n

    method_codes, decs, incs = column('method_codes'), column('dir_dec'), column('dir_inc')
    moments, ac_fields, temps = column(intensity_column), column('treat_ac_field'), column('treat_temp')
    mw_powers, mw_times, step_nums = column('treat_mw_power'), column('treat_mw_time'), column('treat_step_num')
    csds, qualities, names = column('dir_csd'), column('quality'), column('measurement')
    experiments, specimens = column('experiment'), column('specimen')

    def name_of(i):
        return names[i] if not _demag_blank(names[i]) else positions[i]

    cols = {key: [] for key in ('meas_pos', 'measurement', 'experiment', 'treat_type', 'treat_value',
                                'treat_unit', 'dec_s', 'inc_s', 'moment', 'csd', 'quality', 'method_codes')}
    for i in range(n):
        codes = [c.strip() for c in str(method_codes[i] if not _demag_blank(method_codes[i]) else '').split(':')
                 if c.strip()]
        if any(c in DEMAG_EXCLUDED_PROTOCOLS for c in codes) or not any(c in DEMAG_STEP_CODES for c in codes):
            continue
        dec, inc = _demag_number(decs[i]), _demag_number(incs[i])
        if np.isnan(dec) or np.isnan(inc):
            continue
        moment = _demag_number(moments[i])
        specimen = specimens[i] if specimens[i] is not None else '?'
        if np.isnan(moment):
            if warnings is not None:
                warnings.append('{}: measurement {} has no {}; step skipped'.format(
                    specimen, name_of(i), intensity_column))
            continue
        if 'LT-NO' in codes:
            treat_type, value, unit = 'NRM', 0.0, ''
        elif 'LT-AF-Z' in codes or 'LT-T-Z' in codes or 'LT-LT-Z' in codes:
            treat_type, unit = ('AF', 'T') if 'LT-AF-Z' in codes else ('T', 'K')
            value = _demag_number(ac_fields[i] if treat_type == 'AF' else temps[i])
            if np.isnan(value):
                if warnings is not None:
                    warnings.append('{}: measurement {} has no {}; step skipped'.format(
                        specimen, name_of(i), 'treat_ac_field' if treat_type == 'AF' else 'treat_temp'))
                continue
        elif 'LT-M-Z' in codes:
            power, time = _demag_number(mw_powers[i]), _demag_number(mw_times[i])
            value = power * time if not (np.isnan(power) or np.isnan(time)) else _demag_number(step_nums[i], 0.0)
            treat_type, unit = 'MW', 'J'
        else:
            continue
        quality = 'g' if _demag_blank(qualities[i]) else str(qualities[i]).strip()
        cols['meas_pos'].append(int(positions[i]))
        cols['measurement'].append('' if _demag_blank(names[i]) else str(names[i]))
        cols['experiment'].append('' if _demag_blank(experiments[i]) else str(experiments[i]))
        cols['treat_type'].append(treat_type)
        cols['treat_value'].append(value)
        cols['treat_unit'].append(unit)
        cols['dec_s'].append(dec)
        cols['inc_s'].append(inc)
        cols['moment'].append(moment)
        cols['csd'].append(_demag_number(csds[i]))
        cols['quality'].append('b' if quality == 'b' else 'g')
        cols['method_codes'].append(':'.join(codes))
    n_steps = len(cols['meas_pos'])
    if n_steps == 0:
        return pd.DataFrame()
    # the NRM takes the unit of the protocol after it (or, failing that, before it)
    units = list(cols['treat_unit'])
    last = ''
    for i in range(n_steps - 1, -1, -1):
        if units[i]:
            last = units[i]
        else:
            units[i] = last
    last = ''
    for i in range(n_steps):
        if units[i]:
            last = units[i]
        else:
            units[i] = last
    values, types = cols['treat_value'], cols['treat_type']
    moments = np.asarray(cols['moment'], dtype=float)
    nrm = moments[0]

    def text(key):
        return np.array(cols[key], dtype=object)

    table = {'sequence': np.arange(n_steps), 'meas_pos': np.asarray(cols['meas_pos'], dtype=np.int64),
             'measurement': text('measurement'), 'experiment': text('experiment'),
             'treat_type': text('treat_type'), 'treat_value': np.asarray(values, dtype=float),
             'treat_unit': np.array(units, dtype=object),
             'dec_s': np.asarray(cols['dec_s'], dtype=float), 'inc_s': np.asarray(cols['inc_s'], dtype=float),
             'moment': moments, 'csd': np.asarray(cols['csd'], dtype=float), 'quality': text('quality'),
             'method_codes': text('method_codes'),
             'label': np.array([demag_step_label(v, u, t) for v, u, t in zip(values, units, types)], dtype=object),
             'treat_display': np.asarray([demag_display_value(v, u, t) for v, u, t in zip(values, units, types)],
                                         dtype=float),
             'moment_norm': moments / nrm if nrm else moments}
    blank = np.full(n_steps, np.nan)
    dec_g, inc_g, dec_t, inc_t = blank, blank.copy(), blank.copy(), blank.copy()
    azimuth, dip = _demag_number(azimuth), _demag_number(dip)
    bed_dip_direction, bed_dip = _demag_number(bed_dip_direction), _demag_number(bed_dip)
    if not (np.isnan(azimuth) or np.isnan(dip)):
        geo = np.column_stack([table['dec_s'], table['inc_s'], np.full(n_steps, azimuth), np.full(n_steps, dip)])
        dec_g, inc_g = (np.asarray(a, dtype=float) for a in dogeo_V(geo))
        if not (np.isnan(bed_dip_direction) or np.isnan(bed_dip)):
            tilt = np.column_stack([dec_g, inc_g, np.full(n_steps, bed_dip_direction), np.full(n_steps, bed_dip)])
            dec_t, inc_t = (np.asarray(a, dtype=float) for a in dotilt_V(tilt))
    table.update(dec_g=dec_g, inc_g=inc_g, dec_t=dec_t, inc_t=inc_t)
    return pd.DataFrame(table)


def demag_protocol_codes(steps):
    """The MagIC codes of the demagnetization protocols of a step table (LP-DIR-AF, LP-DIR-T, LP-DIR-M)."""
    types = set(steps['treat_type'])
    return [code for kind, code in (('AF', 'LP-DIR-AF'), ('T', 'LP-DIR-T'), ('MW', 'LP-DIR-M'))
            if kind in types]


def fit_demag_steps(steps, imin, imax, fit_type, coord=-1, mad_min_steps=3):
    """
    A line, plane or Fisher mean fit to the steps imin to imax of a
    demagnetization step table (demag_step_table), by domean, with the bounds
    and statistics as a MagIC specimens table records them.

    A bound on a step flagged bad moves inward to the nearest good step, and
    the bad steps between the bounds are left out. A fit needs two good steps
    (three for a plane). The MAD of a free line through fewer than
    mad_min_steps steps is NaN, as two points fit a line exactly; DANG is NaN
    for a plane and a Fisher mean.

    Parameters
    ----------
    steps : a step table (demag_step_table)
    imin, imax : the first and last step of the fit (positions in steps)
    fit_type : 'DE-BFL' (line), 'DE-BFL-A' (anchored), 'DE-BFL-O' (with the
        origin), 'DE-BFP' (plane) or 'DE-FM' (Fisher mean)
    coord : -1 (specimen), 0 (geographic) or 100 (tilt-corrected coordinates)
    mad_min_steps : the fewest steps a free line's MAD is given for, default 3

    Returns
    -------
    dict with imin, imax (the bounds used), dir_dec, dir_inc,
    dir_n_measurements, dir_mad_free, dir_dang, dir_alpha95, center_of_mass,
    meas_step_min, meas_step_max, meas_step_unit (SI: T, K, J; the NRM is 0,
    or 273 K in a thermal experiment), fit_type, dir_tilt_correction and
    method_codes (the protocols of the steps fitted, the fit type and the
    coordinate system); None when there are too few good steps, the steps have
    no directions in coord, or domean gives no direction
    """
    dec_col, inc_col = DEMAG_COORD_COLUMNS[coord]
    if dec_col not in steps.columns or not steps[dec_col].notna().any():
        return None
    quality = steps['quality'].to_numpy()
    imin, imax = int(imin), int(imax)
    while imin < imax and quality[imin] == 'b':
        imin += 1
    while imax > imin and quality[imax] == 'b':
        imax -= 1
    n_good = int((quality[imin:imax + 1] == 'g').sum())
    if imax <= imin or n_good < 2 or (fit_type == 'DE-BFP' and n_good < 3):
        return None
    block = [[t, d, i, m, 0, q] for t, d, i, m, q in
             zip(steps['treat_value'].tolist(), steps[dec_col].tolist(), steps[inc_col].tolist(),
                 steps['moment_norm'].tolist(), steps['quality'].tolist())]
    mpars = domean(block, imin, imax, fit_type)
    if mpars.get('specimen_direction_type') == 'Error' or 'specimen_dec' not in mpars:
        return None

    def bound(index):
        unit = steps['treat_unit'].iat[index]
        if steps['treat_type'].iat[index] == 'NRM':
            return (273. if unit == 'K' else 0.0), unit
        return float(steps['treat_value'].iat[index]), unit

    (vmin, umin), (vmax, umax) = bound(imin), bound(imax)
    codes = set(demag_protocol_codes(steps.iloc[imin:imax + 1])) | {fit_type} | set(DEMAG_COORD_CODES[coord])
    dang = _demag_number(mpars.get('specimen_dang'))
    if fit_type in ('DE-FM', 'DE-BFP') or dang < 0:
        dang = np.nan
    mad = _demag_number(mpars.get('specimen_mad'))
    if fit_type == 'DE-BFL' and int(mpars['specimen_n']) < mad_min_steps:
        mad = np.nan
    return {'imin': imin, 'imax': imax, 'dir_dec': float(mpars['specimen_dec']),
            'dir_inc': float(mpars['specimen_inc']), 'dir_n_measurements': int(mpars['specimen_n']),
            'dir_mad_free': mad, 'dir_dang': dang, 'dir_alpha95': _demag_number(mpars.get('specimen_alpha95')),
            'center_of_mass': tuple(float(v) for v in mpars.get('center_of_mass', (0, 0, 0))),
            'meas_step_min': vmin, 'meas_step_max': vmax,
            'meas_step_unit': umin if umin == umax else '{}:{}'.format(umin, umax),
            'fit_type': fit_type, 'dir_tilt_correction': coord,
            'method_codes': ':'.join(sorted(codes))}


def anchored_line_stored_as_vector_mean(data, start, end, dec, inc, tolerance=0.1):
    """
    Checks whether a direction stored as an anchored line (DE-BFL-A) is the
    vector mean of its steps, as PmagPy computed anchored lines until they
    became anchored principal components (#963).

    Parameters
    ----------
    data : nested list of demagnetization data, as for domean
    start : index of the first step of the fit
    end : index of the last step of the fit
    dec : stored declination of the fit
    inc : stored inclination of the fit
    tolerance : angle in degrees within which the stored direction matches
        a fit (default 0.1, for directions stored to one decimal place)

    Returns
    -------
    float or None
        if the stored direction is the vector mean of the steps (DE-VM) and
        not their anchored line, the angle in degrees between the stored
        direction and the anchored line refit to the steps; otherwise None
    """
    anchored = domean(data, start, end, 'DE-BFL-A')
    vector_mean = domean(data, start, end, 'DE-VM')
    stored = [float(dec), float(inc), 1.]
    to_anchored = angle(stored, [anchored['specimen_dec'], anchored['specimen_inc'], 1.])[0]
    to_vector_mean = angle(stored, [vector_mean['specimen_dec'], vector_mean['specimen_inc'], 1.])[0]
    if to_vector_mean <= tolerance < to_anchored:
        return to_anchored
    return None


def fit_line_position(steps, dec, inc, calculation_type='DE-BFL'):
    """
    Finds where the line of a domean fit passes and how far along it each
    step of the fit projects, for drawing the fit on a Zijderveld diagram.

    Parameters
    ----------
    steps : array of the X, Y, Z coordinates of the steps of the fit, one
        row for each step (dir2cart)
    dec, inc : direction of the fit, in the coordinates of steps
    calculation_type : calculation_type of domean (default 'DE-BFL')

    Returns
    -------
    center : X, Y, Z of a point on the line. This is the origin for anchored
        lines ('DE-BFL-A') and means ('DE-FM', 'DE-VM'), the center of mass
        of the steps and the origin for a line with the origin ('DE-BFL-O'),
        and the center of mass of the steps otherwise.
    direction : X, Y, Z of the unit vector along dec, inc
    along : distance from center, in the sense of direction, of the projection
        of each step onto the line

    Examples
    --------
    >>> steps = [[3., 1., 0.], [2., 1., 0.], [1., 1., 0.]]
    >>> center, direction, along = pmag.fit_line_position(steps, 0, 0)
    >>> center, along
    (array([2., 1., 0.]), array([ 1.,  0., -1.]))
    """
    steps = np.asarray(steps, dtype=float).reshape(-1, 3)
    if calculation_type in ('DE-BFL-A', 'DE-FM', 'DE-VM'):
        center = np.zeros(3)
    elif calculation_type == 'DE-BFL-O':
        center = np.vstack([steps, np.zeros(3)]).mean(axis=0)
    else:
        center = steps.mean(axis=0)
    direction = dir2cart([dec, inc, 1.])
    return center, direction, (steps - center) @ direction


def circ(dec, dip, alpha,npts=201):
    """
    Calculates points on an circle about dec and dip with angle alpha.

    Parameters
    ----------
    dec : float
        declination of vector
    dip : float
        dip of vector
    alpha : float
        angle of small circle - 90 if vector is pole to great circle
    npts : int
        number of points on the circle, default 201
    
    Returns
    -------
    D_out, I_out : list
        declinations and inclinations along small (great) circle about dec, dip
            
    Examples
    --------
    >>> pmag.circ(50,10,10,5)
    ([60.15108171104812,
      50.0,
      39.848918288951864,
      49.99999999999999,
      60.15108171104812],
     [9.846551939834077, 0.0, 9.846551939834077, 20.0, 9.846551939834079])
    """
    D_out, I_out = [], []
    dec, dip, alpha = np.radians(dec), np.radians(dip), np.radians(alpha)
    dec1 = dec + np.pi/2.
    isign = 1
    if dip != 0:
        isign = abs(dip)/ dip
    dip1 = dip - isign * (np.pi/ 2.)
    t = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]
    v = [0, 0, 0]
    t[0][2] = np.cos(dec) * np.cos(dip)
    t[1][2] = np.sin(dec) * np.cos(dip)
    t[2][2] = np.sin(dip)
    t[0][1] = np.cos(dec) * np.cos(dip1)
    t[1][1] = np.sin(dec) * np.cos(dip1)
    t[2][1] = np.sin(dip1)
    t[0][0] = np.cos(dec1)
    t[1][0] = np.sin(dec1)
    t[2][0] = 0
    for i in range(npts):
        psi = float(i) * np.pi / ((npts-1)/2)
        v[0] = np.sin(alpha) * np.cos(psi)
        v[1] = np.sin(alpha) * np.sin(psi)
        v[2] = np.sqrt(abs(1. - v[0]**2 - v[1]**2))
        elli = [0, 0, 0]
        for j in range(3):
            for k in range(3):
                elli[j] = elli[j] + t[j][k] * v[k]
        Dir = cart2dir(elli)
        D_out.append(Dir[0])
        I_out.append(Dir[1])
    return D_out, I_out


def int_pars(x, y, vds, **kwargs):
    """
    This function calculates York regression and paleointensity parameters
    (with Tauxe Fvds), building a dictionary which is used in PintPars.

    Parameters
    ----------
    x : x values of TRM and NRM points on the Arai plot
    y : y values of TRM and NRM points on the Arai plot
    vds : vector difference sum (from pmag.dovds)
    **kwargs

    Returns
    -------
    pars : dctionary of regression and paleointensity parameters
    errcode : bool
        0 if no errors, 1 if too few points 

    """
    # first do linear regression a la York
    # do Data Model 3 way:
    if 'version' in list(kwargs.keys()) and kwargs['version'] == 3:
        n_key = 'int_n_measurements'
        b_key = 'int_b'
        sigma_key = 'int_b_sigma'
        f_key = 'int_f'
        fvds_key = 'int_fvds'
        g_key = 'int_g'
        q_key = 'int_q'
        b_beta_key = 'int_b_beta'

    else:  # version 2
        n_key = 'specimen_int_n'
        b_key = 'specimen_b'
        sigma_key = 'specimen_b_sigma'
        f_key = 'specimen_f'
        fvds_key = 'specimen_fvds'
        g_key = 'specimen_g'
        q_key = 'specimen_q'
        b_beta_key = 'specimen_b_beta'

    xx, yer, xer, xyer, yy, xsum, ysum, xy = 0., 0., 0., 0., 0., 0., 0., 0.
    xprime, yprime = [], []
    pars = {}
    pars[n_key] = len(x)
    n = float(len(x))
    if n <= 2:
        print("shouldn't be here at all!")
        return pars, 1
    for i in range(len(x)):
        xx += x[i]**2.
        yy += y[i]**2.
        xy += x[i] * y[i]
        xsum += x[i]
        ysum += y[i]
    xsig = np.sqrt((xx - (xsum**2 / n)) / (n - 1.))
    ysig = np.sqrt((yy - (ysum**2 / n)) / (n - 1.))
    sum = 0
    for i in range(int(n)):
        yer += (y[i] - (ysum / n))**2.
        xer += (x[i] - (xsum / n))**2.
        xyer += (y[i] - (ysum / n)) * (x[i] - (xsum / n))
    slop = -np.sqrt(yer / xer)
    pars[b_key] = slop
    s1 = 2. * yer - 2. * slop * xyer
    s2 = (n - 2.) * xer
    sigma = np.sqrt(s1 / s2)
    pars[sigma_key] = sigma
    s = (xy - (xsum * ysum / n)) / (xx - (xsum**2 / n))
    r = (s * xsig) / ysig
    pars["specimen_rsc"] = r**2.
    ytot = abs(ysum / n - slop * xsum / n)
    for i in range(int(n)):
        xprime.append(((slop * x[i] + y[i] - ytot) / (2. * slop)))
        yprime.append(((slop * x[i] + y[i] - ytot) / 2.) + ytot)
    sumdy, dy = 0, []
    dyt = abs(yprime[0] - yprime[int(n) - 1])
    for i in range((int(n) - 1)):
        dy.append(abs(yprime[i + 1] - yprime[i]))
        sumdy += dy[i]**2.
    f = dyt / ytot
    pars[f_key] = f
    pars["specimen_ytot"] = ytot
    ff = dyt / vds
    pars[fvds_key] = ff
    ddy = (1. / dyt) * sumdy
    g = 1. - ddy / dyt
    pars[g_key] = g
    q = abs(slop) * f * g / sigma
    pars[q_key] = q
    pars[b_beta_key] = -sigma / slop
    return pars, 0


def PintPars(datablock, araiblock, zijdblock, start, end, accept, **kwargs):
    """
    Calculate the paleointensity with magic parameters and make some definitions.
    
    Uses functions int_pars and dovds
    """
    if 'version' in list(kwargs.keys()) and kwargs['version'] == 3:
        meth_key = 'method_codes'
        beta_key = 'int_b_beta'
        temp_key, min_key, max_key = 'treat_temp', 'meas_step_min', 'meas_step_max'
        dc_theta_key, dc_phi_key = 'treat_dc_field_theta', 'treat_dc_field_phi'
        # convert dataframe to list of dictionaries
        datablock = datablock.to_dict('records')
        z_key = 'int_z'
        drats_key = 'int_drats'
        drat_key = 'int_drat'
        md_key = 'int_md'
        dec_key = 'dir_dec'
        inc_key = 'dir_inc'
        mad_key = 'int_mad_free'
        dang_key = 'int_dang'
        ptrm_key = 'int_n_ptrm'
        theta_key = 'int_theta'
        gamma_key = 'int_gamma'
        delta_key = 'int_delta'
        frac_key = 'int_frac'
        gmax_key = 'int_gmax'
        scat_key = 'int_scat'
    else:
        beta_key = 'specimen_b_beta'
        meth_key = 'magic_method_codes'
        temp_key, min_key, max_key = 'treatment_temp', 'measurement_step_min', 'measurement_step_max'
        z_key = 'specimen_z'
        drats_key = 'specimen_drats'
        drat_key = 'specimen_drat'
        md_key = 'specimen_md'
        dec_key = 'specimen_dec'
        inc_key = 'specimen_inc'
        mad_key = 'specimen_int_mad'
        dang_key = 'specimen_dang'
        ptrm_key = 'specimen_int_ptrm_n'
        theta_key = 'specimen_theta'
        gamma_key = 'specimen_gamma'
        delta_key = 'specimen_delta'
        frac_key = 'specimen_frac'
        gmax_key = 'specimen_gmax'
        scat_key = 'specimen_scat'

    first_Z, first_I, zptrm_check, ptrm_check, ptrm_tail = [], [], [], [], []
    methcode, ThetaChecks, DeltaChecks, GammaChecks = "", "", "", ""
    zptrm_check = []
    first_Z, first_I, ptrm_check, ptrm_tail, zptrm_check, GammaChecks = araiblock[
        0], araiblock[1], araiblock[2], araiblock[3], araiblock[4], araiblock[5]
    if len(araiblock) > 6:
        # used only for perpendicular method of paleointensity
        ThetaChecks = araiblock[6]
        # used only for perpendicular  method of paleointensity
        DeltaChecks = araiblock[7]
    xi, yi, diffcum = [], [], 0
    xiz, xzi, yiz, yzi = [], [], [], []
    Nptrm, dmax = 0, -1e-22
    # A check after heating above the fit range cannot assess that range.
    # Retain the heating history across consecutive lower-temperature checks.
    ptrm_starts, zptrm_starts = {}, {}
    if len(ptrm_check) or len(zptrm_check):
        peak_temp = float('-inf')
        for rec in datablock:
            temperature = rec.get(temp_key)
            if temperature is None or temperature == "":
                continue
            temperature = float(temperature)
            methods = [m.strip() for m in rec.get(meth_key, "").split(":")]
            # the highest temperature before each check at a temperature, in the order of the checks
            if "LT-PTRM-I" in methods:
                ptrm_starts.setdefault(temperature, []).append(peak_temp)
            if "LT-PTRM-Z" in methods:
                zptrm_starts.setdefault(temperature, []).append(peak_temp)
            peak_temp = max(peak_temp, temperature)
# check if even zero and infield steps
    if len(first_Z) > len(first_I):
        maxe = len(first_I) - 1
    else:
        maxe = len(first_Z) - 1
    if end == 0 or end > maxe:
        end = maxe
# get the MAD, DANG, etc. for directional data
    bstep = araiblock[0][start][0]
    estep = araiblock[0][end][0]
    zstart, zend = 0, len(zijdblock)
    for k in range(len(zijdblock)):
        zrec = zijdblock[k]
        if zrec[0] == bstep:
            zstart = k
        if zrec[0] == estep:
            zend = k
    PCA = domean(zijdblock, zstart, zend, 'DE-BFL')
    D, Diz, Dzi, Du = [], [], [], []  # list of NRM vectors, and separated by zi and iz
    for rec in zijdblock:
        D.append((rec[1], rec[2], rec[3]))
        Du.append((rec[1], rec[2]))
        if rec[4] == 1:
            Dzi.append((rec[1], rec[2]))  # if this is ZI step
        else:
            Diz.append((rec[1], rec[2]))  # if this is IZ step
# calculate the vector difference sum
    vds = dovds(D)
    b_zi, b_iz = [], []
# collect data included in ZigZag calculation
    if end + 1 >= len(first_Z):
        stop = end - 1
    else:
        stop = end
    for k in range(start, end + 1):
        for l in range(len(first_I)):
            irec = first_I[l]
            if irec[0] == first_Z[k][0]:
                xi.append(irec[3])
                yi.append(first_Z[k][3])
    kwargs['start']=start
    kwargs['end']=end
    pars, errcode = int_pars(xi, yi, vds,**kwargs)
    if errcode == 1:
        return pars, errcode
#    for k in range(start,end+1):
    for k in range(len(first_Z) - 1):
        for l in range(k):
            # only go down to 10% of NRM.....
            if (first_Z[k][3] / vds) > 0.1:
                irec = first_I[l]
                if irec[4] == 1 and first_I[l + 1][4] == 0:  # a ZI step
                    xzi = irec[3]
                    yzi = first_Z[k][3]
                    xiz = first_I[l + 1][3]
                    yiz = first_Z[k + 1][3]
                    slope = np.arctan2((yzi - yiz), (xiz - xzi))
                    r = np.sqrt((yzi - yiz)**2 + (xiz - xzi)**2)
                    if r > .1 * vds:
                        b_zi.append(slope)  # suppress noise
                elif irec[4] == 0 and first_I[l + 1][4] == 1:  # an IZ step
                    xiz = irec[3]
                    yiz = first_Z[k][3]
                    xzi = first_I[l + 1][3]
                    yzi = first_Z[k + 1][3]
                    slope = np.arctan2((yiz - yzi), (xzi - xiz))
                    r = np.sqrt((yiz - yzi)**2 + (xzi - xiz)**2)
                    if r > .1 * vds:
                        b_iz.append(slope)  # suppress noise
#
    ZigZag, Frat, Trat = -1, 0, 0
    if len(Diz) > 2 and len(Dzi) > 2:
        ZigZag = 0
        dizp = fisher_mean(Diz)  # get Fisher stats on IZ steps
        dzip = fisher_mean(Dzi)  # get Fisher stats on ZI steps
        dup = fisher_mean(Du)  # get Fisher stats on all steps
#
# if directions are TOO well grouped, can get false positive for ftest, so
# angles must be > 3 degrees apart.
#
        if angle([dizp['dec'], dizp['inc']], [dzip['dec'], dzip['inc']]) > 3.:
            F = (dup['n'] - 2.) * (dzip['r'] + dizp['r'] - dup['r']) / \
                (dup['n'] - dzip['r'] - dizp['r']
                 )  # Watson test for common mean
            nf = 2. * (dup['n'] - 2.)  # number of degees of freedom
            ftest = fcalc(2, nf)
            Frat = F / ftest
            if Frat > 1.:
                ZigZag = Frat  # fails zigzag on directions
                methcode = "SM-FTEST"
# now do slopes
    if len(b_zi) > 2 and len(b_iz) > 2:
        bzi_m, bzi_sig = gausspars(b_zi)  # mean, std dev
        biz_m, biz_sig = gausspars(b_iz)
        n_zi = float(len(b_zi))
        n_iz = float(len(b_iz))
        b_diff = abs(bzi_m - biz_m)  # difference in means
#
# avoid false positives - set 3 degree slope difference here too
        if b_diff > 3 * np.pi / 180.:
            nf = n_zi + n_iz - 2.  # degrees of freedom
            svar = ((n_zi - 1.) * bzi_sig**2 +
                            (n_iz - 1.) * biz_sig**2) / nf
            T = (b_diff) / np.sqrt(
                svar * ((1.0 / n_zi) + (1.0 / n_iz)))  # student's t
            ttest = tcalc(nf, .05)  # t-test at 95% conf.
            Trat = T / ttest
            if Trat > 1 and Trat > Frat:
                ZigZag = Trat  # fails zigzag on directions
                methcode = "SM-TTEST"
    pars[z_key] = ZigZag
    pars[meth_key] = methcode
# do drats
    # A repeat check needs an original in-field step at the same temperature.
    infield_steps = {rec[0] for rec in first_I}
    ptrm_check = [rec for rec in ptrm_check if rec[0] in infield_steps]
    zptrm_check = [rec for rec in zptrm_check if rec[0] in infield_steps]
    def start_of(starts, step, seen):
        """the highest temperature before the next check at step (the checks are in the order of measurement)"""
        k = seen.get(step, 0)
        seen[step] = k + 1
        previous = starts.get(step, [step])
        return previous[min(k, len(previous) - 1)]
    if len(ptrm_check) != 0:
        diffcum, drat_max, seen = 0, 0, {}
        for prec in ptrm_check:
            step = prec[0]
            check_start = start_of(ptrm_starts, step, seen)
            endbak = end
            zend = end
            while zend > len(zijdblock) - 1:
                zend = zend - 2  # don't count alteration that happens after this step
            # Preprocessed callers may not supply raw check records.
            if step < estep and check_start <= estep:
                Nptrm += 1
                for irec in first_I:
                    if irec[0] == step:
                        break
                diffcum += prec[3] - irec[3]
                if abs(prec[3] - irec[3]) > drat_max:
                    drat_max = abs(prec[3] - irec[3])
        pars[drats_key] = (100 * abs(diffcum) / first_I[zend][3])
        pars[drat_key] = (100 * abs(drat_max) / first_I[zend][3])
    elif len(zptrm_check) != 0:
        diffcum, seen = 0, {}
        for prec in zptrm_check:
            step = prec[0]
            check_start = start_of(zptrm_starts, step, seen)
            endbak = end
            zend = end
            while zend > len(zijdblock) - 1:
                zend = zend - 1
            if step < estep and check_start <= estep:
                Nptrm += 1
                for irec in first_I:
                    if irec[0] == step:
                        break
                diffcum += prec[3] - irec[3]
        pars[drats_key] = (100 * abs(diffcum) / first_I[zend][3])
    else:
        pars[drats_key] = -1
        pars[drat_key] = -1
# and the pTRM tails
    if len(ptrm_tail) != 0:
        for trec in ptrm_tail:
            step = trec[0]
            for irec in first_I:
                if irec[0] == step:
                    break
            if abs(trec[3]) > dmax:
                dmax = abs(trec[3])
        pars[md_key] = (100 * dmax / vds)
    else:
        pars[md_key] = -1
    pars[min_key] = bstep
    pars[max_key] = estep
    pars[dec_key] = PCA["specimen_dec"]
    pars[inc_key] = PCA["specimen_inc"]
    pars[mad_key] = PCA["specimen_mad"]
    pars[dang_key] = PCA["specimen_dang"]
    pars[ptrm_key] = Nptrm
# and the ThetaChecks
    if ThetaChecks != "":
        t = 0
        for theta in ThetaChecks:
            if theta[0] >= bstep and theta[0] <= estep and theta[1] > t:
                t = theta[1]
        pars[theta_key] = t
    else:
        pars[theta_key] = -1
# and the DeltaChecks
    if DeltaChecks != "":
        d = 0
        for delta in DeltaChecks:
            if delta[0] >= bstep and delta[0] <= estep and delta[1] > d:
                d = delta[1]
        pars[delta_key]
    else:
        pars[delta_key] = -1
    pars[gamma_key] = -1
    if GammaChecks != "":
        for gamma in GammaChecks:
            if gamma[0] <= estep:
                pars['specimen_gamma'] = gamma[1]

    # --------------------------------------------------------------
    # From here added By Ron Shaar 11-Dec 2012
    # New parameters defined in Shaar and Tauxe (2012):
    # FRAC (specimen_frac) - ranges from 0. to 1.
    # SCAT (specimen_scat) - takes 1/0
    # gap_max (specimen_gmax) - ranges from 0. to 1.
    # --------------------------------------------------------------

    # --------------------------------------------------------------
    # FRAC is similar to Fvds, but the numerator is the vds fraction:
    # FRAC= [ vds (start,end)] / total vds ]
    # gap_max= max [ (vector difference) /  vds (start,end)]
    # --------------------------------------------------------------

    # collect all zijderveld data to arrays and calculate VDS

    z_temperatures = [row[0] for row in zijdblock]
    zdata = []                # array of zero-fields measurements in Cartezian coordinates
    # array of vector differences (for vds calculation)
    vector_diffs = []
    NRM = zijdblock[0][3]     # NRM

    for k in range(len(zijdblock)):
        DIR = [zijdblock[k][1], zijdblock[k][2], (zijdblock[k][3] / NRM)]
        cart = dir2cart(DIR)
        zdata.append(np.array([cart[0], cart[1], cart[2]]))
        if k > 0:
            vector_diffs.append(
                np.sqrt(sum((np.array(zdata[-2]) - np.array(zdata[-1]))**2)))
    # last vector difference: from the last point to the origin.
    vector_diffs.append(np.sqrt(sum(np.array(zdata[-1])**2)))
    vds = sum(vector_diffs)  # vds calculation
    zdata = np.array(zdata)
    vector_diffs = np.array(vector_diffs)

    # calculate the vds within the chosen segment
    vector_diffs_segment = vector_diffs[zstart:zend]
    # FRAC calculation
    FRAC = sum(vector_diffs_segment) / vds
    pars[frac_key] = FRAC

    # gap_max calculation
    max_FRAC_gap = max(vector_diffs_segment / sum(vector_diffs_segment))
    pars[gmax_key] = max_FRAC_gap

    # ---------------------------------------------------------------------
    # Calculate the "scat box"
    # all data-points, pTRM checks, and tail-checks, should be inside a "scat box"
    # ---------------------------------------------------------------------

    # initialization
    # fail scat due to arai plot data points
    pars["fail_arai_beta_box_scatter"] = False
    pars["fail_ptrm_beta_box_scatter"] = False  # fail scat due to pTRM checks
    pars["fail_tail_beta_box_scatter"] = False  # fail scat due to tail checks
    pars[scat_key] = "t"  # Pass by default

    # --------------------------------------------------------------
    # collect all Arai plot data points in arrays

    x_Arai, y_Arai, t_Arai, steps_Arai = [], [], [], []
    NRMs = araiblock[0]
    PTRMs = araiblock[1]
    ptrm_checks = araiblock[2]
    ptrm_tail = araiblock[3]

    PTRMs_temperatures = [row[0] for row in PTRMs]
    NRMs_temperatures = [row[0] for row in NRMs]
    NRM = NRMs[0][3]

    for k in range(len(NRMs)):
        index_pTRMs = PTRMs_temperatures.index(NRMs[k][0])
        x_Arai.append(PTRMs[index_pTRMs][3] / NRM)
        y_Arai.append(NRMs[k][3] / NRM)
        t_Arai.append(NRMs[k][0])
        if NRMs[k][4] == 1:
            steps_Arai.append('ZI')
        else:
            steps_Arai.append('IZ')
    x_Arai = np.array(x_Arai)
    y_Arai = np.array(y_Arai)

    # --------------------------------------------------------------
    # collect all pTRM check to arrays

    x_ptrm_check, y_ptrm_check, ptrm_checks_temperatures, = [], [], []
    x_ptrm_check_starting_point, y_ptrm_check_starting_point, ptrm_checks_starting_temperatures = [], [], []

    for k in range(len(ptrm_checks)):
        if ptrm_checks[k][0] in NRMs_temperatures:
            # find the starting point of the pTRM check:
            for i in range(len(datablock)):
                rec = datablock[i]
                if "LT-PTRM-I" in rec[meth_key] and float(rec[temp_key]) == ptrm_checks[k][0]:
                    starting_temperature = (float(datablock[i - 1][temp_key]))
                    try:
                        index = t_Arai.index(starting_temperature)
                        x_ptrm_check_starting_point.append(x_Arai[index])
                        y_ptrm_check_starting_point.append(y_Arai[index])
                        ptrm_checks_starting_temperatures.append(
                            starting_temperature)

                        index_zerofield = zerofield_temperatures.index(
                            ptrm_checks[k][0])
                        x_ptrm_check.append(ptrm_checks[k][3] / NRM)
                        y_ptrm_check.append(zerofields[index_zerofield][3] / NRM)
                        ptrm_checks_temperatures.append(ptrm_checks[k][0])

                        break
                    except:
                        pass

    x_ptrm_check_starting_point = np.array(x_ptrm_check_starting_point)
    y_ptrm_check_starting_point = np.array(y_ptrm_check_starting_point)
    ptrm_checks_starting_temperatures = np.array(
        ptrm_checks_starting_temperatures)
    x_ptrm_check = np.array(x_ptrm_check)
    y_ptrm_check = np.array(y_ptrm_check)
    ptrm_checks_temperatures = np.array(ptrm_checks_temperatures)

    # --------------------------------------------------------------
    # collect tail checks to arrays

    x_tail_check, y_tail_check, tail_check_temperatures = [], [], []
    x_tail_check_starting_point, y_tail_check_starting_point, tail_checks_starting_temperatures = [], [], []

    for k in range(len(ptrm_tail)):
        if ptrm_tail[k][0] in NRMs_temperatures:

            # find the starting point of the pTRM check:
            for i in range(len(datablock)):
                rec = datablock[i]
                if "LT-PTRM-MD" in rec[meth_key] and float(rec[temp_key]) == ptrm_tail[k][0]:
                    starting_temperature = (float(datablock[i - 1][temp_key]))
                    try:

                        index = t_Arai.index(starting_temperature)
                        x_tail_check_starting_point.append(x_Arai[index])
                        y_tail_check_starting_point.append(y_Arai[index])
                        tail_checks_starting_temperatures.append(
                            starting_temperature)

                        index_infield = infield_temperatures.index(
                            ptrm_tail[k][0])
                        x_tail_check.append(infields[index_infield][3] / NRM)
                        y_tail_check.append((ptrm_tail[k][3] / NRM) + (zerofields[index_infield][3] / NRM))
                        tail_check_temperatures.append(ptrm_tail[k][0])

                        break
                    except:
                        pass

    x_tail_check = np.array(x_tail_check)
    y_tail_check = np.array(y_tail_check)
    tail_check_temperatures = np.array(tail_check_temperatures)
    x_tail_check_starting_point = np.array(x_tail_check_starting_point)
    y_tail_check_starting_point = np.array(y_tail_check_starting_point)
    tail_checks_starting_temperatures = np.array(
        tail_checks_starting_temperatures)

    # --------------------------------------------------------------
    # collect the chosen segment in the Arai plot to arrays

    x_Arai_segment = x_Arai[start:end + 1]  # chosen segent in the Arai plot
    y_Arai_segment = y_Arai[start:end + 1]  # chosen segent in the Arai plot

    # --------------------------------------------------------------
    # collect pTRM checks in segment to arrays
    # notice, this is different than the conventional DRATS.
    # for scat calculation we take only the pTRM checks which were carried out
    # before reaching the highest temperature in the chosen segment

    x_ptrm_check_for_SCAT, y_ptrm_check_for_SCAT = [], []
    for k in range(len(ptrm_checks_temperatures)):
        if ptrm_checks_temperatures[k] >= pars[min_key] and ptrm_checks_starting_temperatures <= pars[max_key]:
            x_ptrm_check_for_SCAT.append(x_ptrm_check[k])
            y_ptrm_check_for_SCAT.append(y_ptrm_check[k])

    x_ptrm_check_for_SCAT = np.array(x_ptrm_check_for_SCAT)
    y_ptrm_check_for_SCAT = np.array(y_ptrm_check_for_SCAT)

    # --------------------------------------------------------------
    # collect Tail checks in segment to arrays
    # for scat calculation we take only the tail checks which were carried out
    # before reaching the highest temperature in the chosen segment

    x_tail_check_for_SCAT, y_tail_check_for_SCAT = [], []

    for k in range(len(tail_check_temperatures)):
        if tail_check_temperatures[k] >= pars[min_key] and tail_checks_starting_temperatures[k] <= pars[max_key]:
            x_tail_check_for_SCAT.append(x_tail_check[k])
            y_tail_check_for_SCAT.append(y_tail_check[k])

    x_tail_check_for_SCAT = np.array(x_tail_check_for_SCAT)
    y_tail_check_for_SCAT = np.array(y_tail_check_for_SCAT)

    # --------------------------------------------------------------
    # calculate the lines that define the scat box:

    # if threshold value for beta is not defined, then scat cannot be calculated (pass)
    # in this case, scat pass
    if beta_key in list(accept.keys()) and accept[beta_key] != "":
        b_beta_threshold = float(accept[beta_key])
        b = pars[b_key]             # best fit line
        cm_x = np.mean(np.array(x_Arai_segment))  # x center of mass
        cm_y = np.mean(np.array(y_Arai_segment))  # y center of mass
        a = cm_y - b * cm_x

        # lines with slope = slope +/- 2*(specimen_b_beta)

        two_sigma_beta_threshold = 2 * b_beta_threshold
        two_sigma_slope_threshold = abs(two_sigma_beta_threshold * b)

        # a line with a  shallower  slope  (b + 2*beta*b) passing through the center of mass
        # y=a1+b1x
        b1 = b + two_sigma_slope_threshold
        a1 = cm_y - b1 * cm_x

        # bounding line with steeper  slope (b - 2*beta*b) passing through the center of mass
        # y=a2+b2x
        b2 = b - two_sigma_slope_threshold
        a2 = cm_y - b2 * cm_x

        # lower bounding line of the 'beta box'
        # y=intercept1+slop1x
        slop1 = a1 / (a2 / b2)
        intercept1 = a1

        # higher bounding line of the 'beta box'
        # y=intercept2+slop2x

        slop2 = a2 / (a1 / b1)
        intercept2 = a2

        pars['specimen_scat_bounding_line_high'] = [intercept2, slop2]
        pars['specimen_scat_bounding_line_low'] = [intercept1, slop1]

        # --------------------------------------------------------------
        # check if the Arai data points are in the 'box'

        # the two bounding lines
        ymin = intercept1 + x_Arai_segment * slop1
        ymax = intercept2 + x_Arai_segment * slop2

        # arrays of "True" or "False"
        check_1 = y_Arai_segment > ymax
        check_2 = y_Arai_segment < ymin

        # check if at least one "True"
        if (sum(check_1) + sum(check_2)) > 0:
            pars["fail_arai_beta_box_scatter"] = True

        # --------------------------------------------------------------
        # check if the pTRM checks data points are in the 'box'

        if len(x_ptrm_check_for_SCAT) > 0:

            # the two bounding lines
            ymin = intercept1 + x_ptrm_check_for_SCAT * slop1
            ymax = intercept2 + x_ptrm_check_for_SCAT * slop2

            # arrays of "True" or "False"
            check_1 = y_ptrm_check_for_SCAT > ymax
            check_2 = y_ptrm_check_for_SCAT < ymin

            # check if at least one "True"
            if (sum(check_1) + sum(check_2)) > 0:
                pars["fail_ptrm_beta_box_scatter"] = True

        # --------------------------------------------------------------
        # check if the tail checks data points are in the 'box'

        if len(x_tail_check_for_SCAT) > 0:

            # the two bounding lines
            ymin = intercept1 + x_tail_check_for_SCAT * slop1
            ymax = intercept2 + x_tail_check_for_SCAT * slop2

            # arrays of "True" or "False"
            check_1 = y_tail_check_for_SCAT > ymax
            check_2 = y_tail_check_for_SCAT < ymin

            # check if at least one "True"
            if (sum(check_1) + sum(check_2)) > 0:
                pars["fail_tail_beta_box_scatter"] = True

        # --------------------------------------------------------------
        # check if specimen_scat is PASS or FAIL:

        if pars["fail_tail_beta_box_scatter"] or pars["fail_ptrm_beta_box_scatter"] or pars["fail_arai_beta_box_scatter"]:
            pars[scat_key] = 'f'
        else:
            pars[scat_key] = 't'
    krv_pars=get_curve(araiblock,**kwargs)
    for key in krv_pars:
        pars[key]=krv_pars[key]
    return pars, 0


def dosundec(sundata):
    """
    Returns the declination for a given set of suncompass data.
    
    Parameters
    ----------
    sundata : dictionary with these keys:
        date: time string with the format 'yyyy:mm:dd:hr:min'
        delta_u: hours to SUBTRACT from local time for Universal time
            (fractional offsets such as 5.5 are allowed)
        lat: latitude of location (negative for south)
        lon: longitude of location (negative for west)
        shadow_angle: shadow angle of the desired direction with respect to the sun.
    
    Returns
    -------
    sunaz : the declination of the desired direction with respect to true north
    
    Notes
    -----
    The azimuth of the sun is calculated from its local hour angle and
    declination with atan2, which gives the correct quadrant at any time of
    day. The azimuth of the shadow (the sun's azimuth + 180) plus the shadow
    angle is returned.
    
    A UserWarning is issued if the sun is more than 1 degree below the
    horizon at the given time, when it cannot cast a shadow. This usually
    means that the time, the date or delta_u is wrong. The azimuth is still
    returned.

    Examples
    --------
    >>> sundata={'date':'1994:05:23:16:9','delta_u':3,'lat':35,'lon':33,'shadow_angle':68}
    >>> pmag.dosundec(sundata)
    154.13766831762484
    """
    timedate = sundata["date"]
    timedate = timedate.split(":")
    year = int(timedate[0])
    mon = int(timedate[1])
    day = int(timedate[2])
    hours = float(timedate[3])
    min = float(timedate[4])
    du = float(sundata["delta_u"])
    hrs = hours - du
    if hrs > 24:
        day += 1
        hrs = hrs - 24
    if hrs < 0:
        day = day - 1
        hrs = hrs + 24
    julian_day = julian(mon, day, year)
    utd = (hrs + (min / 60)) / 24
    greenwich_hour_angle, delta = gha(julian_day, utd)
    # local hour angle of the sun: zero at local apparent noon, increasing
    # westward through the afternoon
    H = np.radians(greenwich_hour_angle + float(sundata["lon"]))
    lat = np.radians(float(sundata["lat"]))
    delta = np.radians(delta)
    # a shadow is impossible once the center of the sun is more than about
    # 0.83 degrees (refraction + semidiameter) below the geometric horizon
    sun_altitude = np.degrees(np.arcsin(np.sin(lat) * np.sin(delta) +
                                        np.cos(lat) * np.cos(delta) * np.cos(H)))
    if sun_altitude < -1:
        warnings.warn('the sun is {:.1f} degrees below the horizon at {} (local time, '
                      'delta_u = {}), so no sun compass reading is possible; check the '
                      'time, date and delta_u'.format(-sun_altitude, sundata["date"],
                                                      sundata["delta_u"]),
                      UserWarning, stacklevel=2)
# now do spherical trig to get azimuth to sun (clockwise from true north).
# atan2 resolves the quadrant, including when the sun is on the poleward side of
# the east-west line in the early morning and late afternoon. The previous
# arcsin solution chose the quadrant by comparing delta with lat, which is only
# correct near local noon.
    sun_azimuth = np.degrees(np.arctan2(-np.sin(H) * np.cos(delta),
                                        np.cos(lat) * np.sin(delta) -
                                        np.sin(lat) * np.cos(delta) * np.cos(H)))
    # the shadow points away from the sun
    shadow_azimuth = sun_azimuth + 180.
    sunaz = (shadow_azimuth + float(sundata["shadow_angle"])) % 360.  # mod 360
    return sunaz


def gha(julian_day, f):
    """
    Returns greenwich hour angle.
    
    Parameters
    ----------
    julian_day : int, julian day number of the date (as returned by julian,
        which is the julian day at noon)
    f : float
        fraction of the day in Universal Time, (hrs + (min/60))/24
    
    Returns
    -------
    H: float, Greenwich hour angle of the sun in degrees
    delta: float, declination of the sun in degrees
    
    Examples
    --------
    >>> julianday = pmag.julian(10,20,2000)
    >>> pmag.gha(julianday, 0.5)
    (3.8138097463153713, -10.54983694801999)
    """
    rad = np.pi/180.
    # days since J2000.0 (2000-01-01 12:00 UT). julian_day is the julian day at
    # noon, so the julian date at 0 h UT, from which f is counted, is
    # julian_day - 0.5
    d = julian_day - 0.5 + f - 2451545.0
    L = 280.460 + 0.9856474 * d
    g = 357.528 + 0.9856003 * d
    L = L % 360.
    g = g % 360.
# ecliptic longitude
    lamb = L + 1.915 * np.sin(g * rad) + .02 * np.sin(2 * g * rad)
# obliquity of ecliptic
    epsilon = 23.439 - 0.0000004 * d
# right ascension (in same quadrant as lambda)
    t = (np.tan((epsilon * rad) / 2))**2
    r = 1 / rad
    rl = lamb * rad
    alpha = lamb - r * t * np.sin(2 * rl) + \
        (r / 2) * t * t * np.sin(4 * rl)
#       alpha=mod(alpha,360.0)
# declination
    delta = np.sin(epsilon * rad) * np.sin(lamb * rad)
    delta = np.arcsin(delta) / rad
# equation of time
    eqt = (L - alpha)
#
    utm = f * 24 * 60
    H = (utm / 4) + eqt + 180
    H = H % 360.0
    return H, delta



def julian(mon, day, year):
    """
    Returns julian day.
    
    Parameters
    ----------
    mon : int, month
    day : int, day
    year : int, year
    
    Returns
    -------
    julian_day : Julian day as a flt
    
    Examples
    --------
    >>> pmag.julian(10,20,2000)
    2451838
    """
    ig = 15 + 31 * (10 + 12 * 1582)
    if year == 0:
        print("Julian no can do")
        return
    if year < 0:
        year = year + 1
    if mon > 2:
        julian_year = year
        julian_month = mon + 1
    else:
        julian_year = year - 1
        julian_month = mon + 13
    j1 = int(365.25 * julian_year)
    j2 = int(30.6001 * julian_month)
    j3 = day + 1720995
    julian_day = j1 + j2 + j3
    if day + 31 * (mon + 12 * year) >= ig:
        jadj = int(0.01 * julian_year)
        julian_day = julian_day + 2 - jadj + int(0.25 * jadj)
    return julian_day


def fillkeys(Recs):
    """
    Reconciles keys of dictionaries within Recs.
    
    Parameters
    ----------
    Recs : list of dictionaries in MagIC format OR pandas dataframe
    
    Returns
    -------
    input Recs 
    keylist : list of keys found in Recs
    """
    keylist, OutRecs = [], []
    for rec in Recs:
        for key in list(rec.keys()):
            if key not in keylist:
                keylist.append(key)
    for rec in Recs:
        for key in keylist:
            if key not in list(rec.keys()):
                rec[key] = ""
        OutRecs.append(rec)
    return OutRecs, keylist


def fisher_mean(data):
    """
    Calculates the Fisher mean and associated parameter from a di_block.

    Parameters
    ----------
    data : nested list of [dec,inc] or [dec,inc,intensity]

    Returns
    -------
    fpars : dictionary containing the Fisher mean and statistics with keys
        dec : mean declination
        inc : mean inclination
        r : resultant vector length
        n : number of data points
        k : Fisher k value
        csd : Fisher circular standard deviation
        alpha95 : Fisher circle of 95% confidence
        
    Examples
    --------
    >>> data = [[150,-45],[151,-46],[145,-38],[146,-41]]
    >>> pmag.fisher_mean(data)
    {'dec': 147.87247771265734,
    'inc': -42.52872729473035,
    'n': 4,
    'r': 3.9916088992115832,
    'k': 357.52162626162925,
    'alpha95': 4.865886096375297,
    'csd': 4.283846101842065}   
    """
    data = np.asarray(data)
    N = data.shape[0]
    fpars = {}
    
    if N < 2: 
        return {'dec': data[0][0], 
                'inc': data[0][1]}
    
    # use only dec, inc values even if intensity values are provided
    # so that calculations are on unit vectors
    dir_data = data[:, :2].copy()

    X = np.array(dir2cart(dir_data))
    Xbar = X.sum(axis=0)
    R = np.linalg.norm(Xbar)
    Xbar = Xbar/R
    dir = cart2dir(Xbar)

    fpars["dec"] = dir[0]
    fpars["inc"] = dir[1]
    fpars["n"] = N
    fpars["r"] = R
    
    if N != R:
        k = (N - 1.) / (N - R)
        fpars["k"] = k
        csd = 81./np.sqrt(k)
    else:
        fpars['k'] = 'inf'
        csd = 0.
    b = 20.**(1./(N - 1.)) - 1
    a = 1 - b * (N - R) / R
    if a < -1:
        a = -1
    a95 = np.degrees(np.arccos(a))
    fpars["alpha95"] = a95
    fpars["csd"] = csd
    if a < 0:
        fpars["alpha95"] = 180.0
    return fpars


def gausspars(data):
    """
    Compute the mean and standard deviation of a one-dimensional array of numerical data.

    This function calculates the arithmetic mean and the standard deviation
    (using N - 1 in the denominator) for a single series of observations.

    Parameters
    ----------
    data : array_like
        One-dimensional list or array of numerical data.

    Returns
    -------
    tuple of (float, float)
        Mean and standard deviation of the input data. The standard deviation is
        calculated with N - 1 degrees of freedom.

    Notes
    -----
    - If the input array is empty, returns a tuple of two empty strings.
    - If the array contains a single observation, returns the observation as the mean
      and 0 as the standard deviation.
    - The standard deviation is computed using the `ddof` parameter in NumPy, which
      stands for *delta degrees of freedom*. The divisor in the calculation is
      ``N - ddof``, where ``N`` is the number of observations. Here, ``ddof=1`` is
      used so that the result is the **sample standard deviation**, the conventional
      choice when the data represent a sample from a larger population.

    Examples
    --------
    >>> data = np.array([54.15, 49.08, 50.62, 49.44, 49.64])
    >>> mean, stdev = pmag.gausspars(data)
    >>> print("Mean:", mean)
    >>> print("Standard deviation:", stdev)
    Mean: 50.586
    Standard deviation: 2.072409225997607
    """
    data = np.asarray(data)
    N = len(data)

    if N < 1:
        return "", ""
    if N == 1:
        return float(data[0]), 0.0

    mean = np.mean(data)
    stdev = np.std(data, ddof=1)
    return mean, stdev


def calculate_k(R,N):
    """
    Calculates the the Fisher concentration parameter (k) based on the number of
    vectors and the resultant vector length. This calculation occurs within the
    fisher_mean() function. Use of this function can be helpful when R and N
    are available, but the vectors themselves are not.

    Parameters
    ----------
    R : Resultant vector length
    N : Number of vectors

    Returns
    -------
    k : Fisher concentration parameter
    
    Examples
    --------
    >>> n,r = 3, 4.335
    >>> pmag.calculate_k(r,n)
    -1.4981273408
    """
    if N != R:
        k = (N - 1.) / (N - R)
    else:
        k = 'inf'
    return k


def calculate_r(alpha95,N):
    """
    Calculates the resultant vector length (R) based on the number of vectors
    and provided Fisher alpha95. Doing so can be useful for conducting
    statistical tests that require R when it is not provided.

    Parameters
    ----------
    alpha95 : Fisher alpha_95 value
    N : number of vectors

    Returns
    -------
    R : resultant vector length
    
    Examples 
    --------
    >>> alpha95, N = 6.41, 3
    >>> pmag.calculate_r(alpha95,N)
    2.994608233588127
    """
    R = ((20**(1/(N-1))-1)*N)/((20**(1/(N-1)))-np.cos(np.deg2rad(alpha95)))
    return R


def weighted_mean(data):
    """
    Calculates the weighted mean of data.
    
    Parameters
    ----------
    data : array of data 
    
    Returns
    -------
    mean : mean of the data as a float
    stdev : standard deviation of the data as a float
    
    Examples
    --------
    >>> data = np.array([  [16.0,    43.0, 33],
           [30.5,    53.6, 58],
            [6.9,    33.2, 8],
          [352.5,    40.2, 52], 
          [354.2,    45.1, 45]])
    >>> pmag.weighted_mean(data)
    (152.00743840074387, 81.7174866362813)
    """
    W, N, mean, d = 0, len(data), 0, 0
    if N < 1:
        return "", ""
    if N == 1:
        return data[0][0], 0
    for x in data:
        W += x[1]  # sum of the weights
    for x in data:
        mean += (float(x[1]) * float(x[0])) / float(W)
    for x in data:
        d += (float(x[1]) / float(W)) * (float(x[0]) - mean)**2
    stdev = np.sqrt(d * (1 / float(N - 1)))
    return mean, stdev



def lnpbykey(data, key0, key1):  # calculate a fisher mean of key1 data for a group of key0
    PmagRec = {}
    if len(data) > 1:
        for rec in data:
            rec['dec'] = float(rec[key1 + '_dec'])
            rec['inc'] = float(rec[key1 + '_inc'])
        fpars = dolnp(data, key1 + '_direction_type')
        PmagRec[key0 + "_dec"] = fpars["dec"]
        PmagRec[key0 + "_inc"] = fpars["inc"]
        PmagRec[key0 + "_n"] = (fpars["n_total"])
        PmagRec[key0 + "_n_lines"] = fpars["n_lines"]
        PmagRec[key0 + "_n_planes"] = fpars["n_planes"]
        PmagRec[key0 + "_r"] = fpars["R"]
        PmagRec[key0 + "_k"] = fpars["K"]
        PmagRec[key0 + "_alpha95"] = fpars["alpha95"]
        if int(PmagRec[key0 + "_n_planes"]) > 0:
            PmagRec["magic_method_codes"] = "DE-FM-LP"
        elif int(PmagRec[key0 + "_n_lines"]) > 2:
            PmagRec["magic_method_codes"] = "DE-FM"
    elif len(data) == 1:
        PmagRec[key0 + "_dec"] = data[0][key1 + '_dec']
        PmagRec[key0 + "_inc"] = data[0][key1 + '_inc']
        PmagRec[key0 + "_n"] = '1'
        if data[0][key1 + '_direction_type'] == 'l':
            PmagRec[key0 + "_n_lines"] = '1'
            PmagRec[key0 + "_n_planes"] = '0'
        if data[0][key1 + '_direction_type'] == 'p':
            PmagRec[key0 + "_n_planes"] = '1'
            PmagRec[key0 + "_n_lines"] = '0'
        PmagRec[key0 + "_alpha95"] = ""
        PmagRec[key0 + "_r"] = ""
        PmagRec[key0 + "_k"] = ""
        PmagRec[key0 + "_direction_type"] = "l"
    return PmagRec


def fisher_by_pol(data):
    """
    Do fisher mean after splitting data into two polarity domains.
    
    Parameters
    ----------
    data: list of dictionaries with 'dec' and 'inc'
    
    Returns 
    -------
    three dictionaries:
        'A'= polarity 'A'
        'B = polarity 'B'
        'ALL'= switching polarity of 'B' directions, and calculate fisher mean of all data
        
    Examples
    --------
    >>> data = [{'dec':-45,'inc':150}, {'dec':-44,'inc':150},{'dec':-45.3,'inc':149}]
    >>> pmag.fisher_by_pol(data)
    {'B': {'dec': 135.23515314555496,
      'inc': 30.334504880687444,
      'n': 3,
      'r': 2.9997932987279383,
      'k': 9675.799186195498,
      'alpha95': 1.2533447889568254,
      'csd': 0.8234582703442529,
      'sites': '',
      'locs': ''},
     'All': {'dec': 315.23515314555493,
      'inc': -30.334504880687444,
      'n': 3,
      'r': 2.999793298727938,
      'k': 9675.79918617471,
      'alpha95': 1.2533447889582796,
      'csd': 0.8234582703451375,
      'sites': '',
      'locs': ''}}
    """
    # code modified from eqarea_ell.py b rshaar 1/23/2014
    FisherByPoles = {}
    DIblock, nameblock, locblock = [], [], []
    for rec in data:
        if 'dec' in list(rec.keys()) and 'inc' in list(rec.keys()):
            # collect data for fisher calculation
            DIblock.append([float(rec["dec"]), float(rec["inc"])])
        else:
            continue
        if 'name' in list(rec.keys()):
            nameblock.append(rec['name'])
        else:
            nameblock.append("")
        if 'loc' in list(rec.keys()):
            locblock.append(rec['loc'])
        else:
            locblock.append("")

    ppars = doprinc(np.array(DIblock))  # get principal directions
    # choose the northerly declination principe component ("normal")
    reference_DI = [ppars['dec'], ppars['inc']]
    # make reference direction in northern hemisphere
    if reference_DI[0] > 90 and reference_DI[0] < 270:
        reference_DI[0] = (reference_DI[0] + 180.) % 360
        reference_DI[1] = reference_DI[1] * -1.
    nDIs, rDIs, all_DI, npars, rpars = [], [], [], [], []
    nlist, rlist, alllist = "", "", ""
    nloclist, rloclist, allloclist = "", "", ""
    for k in range(len(DIblock)):
        if angle([DIblock[k][0], DIblock[k][1]], reference_DI) > 90.:
            rDIs.append(DIblock[k])
            rlist = rlist + ":" + nameblock[k]
            if locblock[k] not in rloclist:
                rloclist = rloclist + ":" + locblock[k]
            all_DI.append([(DIblock[k][0] + 180.) % 360., -1. * DIblock[k][1]])
            alllist = alllist + ":" + nameblock[k]
            if locblock[k] not in allloclist:
                allloclist = allloclist + ":" + locblock[k]
        else:
            nDIs.append(DIblock[k])
            nlist = nlist + ":" + nameblock[k]
            if locblock[k] not in nloclist:
                nloclist = nloclist + ":" + locblock[k]
            all_DI.append(DIblock[k])
            alllist = alllist + ":" + nameblock[k]
            if locblock[k] not in allloclist:
                allloclist = allloclist + ":" + locblock[k]

    for mode in ['A', 'B', 'All']:
        if mode == 'A' and len(nDIs) > 2:
            fpars = fisher_mean(nDIs)
            fpars['sites'] = nlist.strip(':')
            fpars['locs'] = nloclist.strip(':')
            FisherByPoles[mode] = fpars
        elif mode == 'B' and len(rDIs) > 2:
            fpars = fisher_mean(rDIs)
            fpars['sites'] = rlist.strip(':')
            fpars['locs'] = rloclist.strip(':')
            FisherByPoles[mode] = fpars
        elif mode == 'All' and len(all_DI) > 2:
            fpars = fisher_mean(all_DI)
            fpars['sites'] = alllist.strip(':')
            fpars['locs'] = allloclist.strip(':')
            FisherByPoles[mode] = fpars
    return FisherByPoles


def dolnp3_0(Data):
    """
    Compute the Fisher mean for a list of dicts using data-model 3.0 keys.
    Translates 3.0-style records (with `dir_dec`, `dir_inc`, `dir_tilt_correction`,
    and `method_codes` containing `DE-BFP` for planes) into the 2.5-style format
    that dolnp() expects, then calls dolnp() and returns the result.

    Used by demag_gui.py for computing sample- and site-level Fisher means
    when saving MagIC tables.

    Parameters
    ----------
    Data : nested list of dictionaries with keys
        dir_dec
        dir_inc
        dir_tilt_correction
        method_codes

    Returns
    -------
        ReturnData : dictionary with keys
            dec : fisher mean dec of data in Data
            inc : fisher mean inc of data in Data
            n_lines : number of directed lines [method_code = DE-BFL or DE-FM]
            n_planes : number of best fit planes [method_code = DE-BFP]
            alpha95  : fisher confidence circle from Data
            R : fisher R value of Data
            K : fisher k value of Data
    Effects
        prints to screen in case of no data
    """
    if len(Data) == 0:
        print("This function requires input Data have at least 1 entry")
        return {}
    if len(Data) == 1:
        ReturnData = {}
        ReturnData["dec"] = Data[0]['dir_dec']
        ReturnData["inc"] = Data[0]['dir_inc']
        ReturnData["n_total"] = '1'
        if "DE-BFP" in Data[0]['method_codes']:
            ReturnData["n_lines"] = '0'
            ReturnData["n_planes"] = '1'
        else:
            ReturnData["n_planes"] = '0'
            ReturnData["n_lines"] = '1'
        ReturnData["alpha95"] = ""
        ReturnData["R"] = ""
        ReturnData["K"] = ""
        return ReturnData
    else:
        LnpData = []
        for n, d in enumerate(Data):
            LnpData.append({})
            LnpData[n]['dec'] = d['dir_dec']
            LnpData[n]['inc'] = d['dir_inc']
            LnpData[n]['tilt_correction'] = d['dir_tilt_correction']
            if 'method_codes' in list(d.keys()):
                if "DE-BFP" in d['method_codes']:
                    LnpData[n]['dir_type'] = 'p'
                else:
                    LnpData[n]['dir_type'] = 'l'
        # get a sample average from all specimens
        ReturnData = dolnp(LnpData, 'dir_type')
        return ReturnData


def dolnp(data, direction_type_key, numeric=False):
    """
    Returns fisher mean, a95 for data using the method of McFadden and McElhinny 1988 for lines and planes.
    Handles both data-model 3.0 (dir_dec, dir_inc, method_codes) and 2.5 (dec, inc, magic_method_codes) records.

    Parameters
    ----------
    data : list of dicts with keys:
        Data model 3.0: dir_dec, dir_inc, dir_tilt_correction, method_codes
        Data model 2.5: dec, inc, tilt_correction, magic_method_codes
        A plane may also carry end_dec and end_inc: the direction of the
        last demagnetization step of its fit, in the same coordinate system,
        or its stored best-fit vector, dir_bfv_dec and dir_bfv_inc (see
        lnp_start_vector).
    direction_type_key : key for line/plane classification ('direction_type', 'dir_type', etc.).
        If absent from records, classification falls back to checking method_codes for DE-BFP.
    numeric : if True, return numbers rather than formatted strings, with the
        best-fit vectors of the planes (default False: strings, as before)

    Returns
    -------
    dict with keys: dec, inc, n_total, n_lines, n_planes, alpha95, R, K,
    tilt_correction. By default these are strings formatted for display
    (dec, inc and alpha95 to 0.1, K to a whole number, R to 4 decimals).
    With numeric=True they are floats (n_total, n_lines and n_planes ints;
    alpha95, R and K NaN where undefined, K inf for a perfect fit), and bfv
    is the list of [dec, inc] of the best-fit vector on each plane (the point
    of its great circle used in the mean, MagIC's dir_bfv_dec and
    dir_bfv_inc), in the order of the planes in data.

    Notes
    -----
    The iteration of McFadden and McElhinny (1988) starts from the mean of
    the lines. Without lines, it starts from the resultant of the planes'
    last demagnetization steps (end_dec, end_inc), so that the mean is the
    intersection of the great circles toward which the demagnetization paths
    move. The two intersections of a set of great circles are antipodal, and
    the poles to the planes alone do not tell them apart: without end
    directions or best-fit vectors the iteration starts from D = 180,
    I = -45 and the polarity of the mean is arbitrary.

    alpha95 can exceed 90 degrees for poorly grouped data; it is reported as
    calculated (up to 180). With M lines and N planes, k and alpha95 have
    M + N/2 - 1 degrees of freedom: for M + N/2 <= 1 (two planes and no
    line) the great circles intersect exactly whatever their scatter, and
    alpha95 and K are NaN ('nan' in the strings).

    Effects
    -------
    prints to screen in case of no data
    """
    if len(data) == 0:
        print("This function requires input Data have at least 1 entry")
        return {}
    dec_key = 'dir_dec' if 'dir_dec' in data[0] else 'dec'
    inc_key = 'dir_inc' if dec_key == 'dir_dec' else 'inc'
    meth_key = 'method_codes' if dec_key == 'dir_dec' else 'magic_method_codes'
    if len(data) == 1:
        tilt_key = 'dir_tilt_correction' if dec_key == 'dir_dec' else 'tilt_correction'
        rec = data[0]
        tc = str(rec[tilt_key]) if tilt_key in rec else '-1'
        # Line/plane classification mirrors process_data_for_mean: when
        # direction_type_key is present it is authoritative; only otherwise do we
        # fall back to checking method_codes for DE-BFP.
        if direction_type_key in rec:
            is_plane = rec[direction_type_key] == 'p'
        else:
            is_plane = "DE-BFP" in rec.get(meth_key, '')
        n_lines, n_planes = (0, 1) if is_plane else (1, 0)
        if numeric:
            return {"dec": float(rec[dec_key]), "inc": float(rec[inc_key]), "n_total": 1,
                    "n_lines": n_lines, "n_planes": n_planes, "alpha95": np.nan, "R": np.nan,
                    "K": np.nan, "tilt_correction": tc, "bfv": []}
        return {
            "dec": '%7.1f ' % float(rec[dec_key]),
            "inc": '%7.1f ' % float(rec[inc_key]),
            "n_total": '%i ' % 1,
            "n_lines": '%i ' % n_lines,
            "n_planes": '%i ' % n_planes,
            "alpha95": "", "R": "", "K": "",
            "tilt_correction": tc,
        }
    if 'dir_dec' in data[0].keys():
        tilt_key = 'dir_tilt_correction'  # this is data model 3.0
    else:
        tilt_key = 'tilt_correction'  # this is data model 3.0
    if tilt_key in list(data[0].keys()):
        tc = str(data[0][tilt_key])
    else:
        tc = '-1'
    dirV = [0, 0, 0]
    fpars = {}

    # sort data  into lines and planes and collect cartesian coordinates
    fdata, n_lines, L, n_planes, E = process_data_for_mean(
        data, direction_type_key)
    XV = []
    if n_planes != 0:
        V = lnp_start_vector(data, E)
        XV = calculate_best_fit_vectors(L, E, V, n_planes)
# calculating overall mean direction and R
        U = E[:]
        for dir in XV:
            for c in range(3):
                U[c] = U[c] + dir[c]
        R = np.sqrt(U[0]**2 + U[1]**2 + U[2]**2)
        for c in range(3):
            U[c] = U[c] / R
# get dec and inc of solution points on gt circles
        dirV = cart2dir(U)
# calculate modified Fisher stats fo fit
        n_total = n_lines + n_planes
        NP = n_lines + 0.5 * n_planes
        if NP <= 1. or not R > 0:
            a95, K = np.nan, np.nan
        elif n_total - R > 0:
            K = (NP - 1.) / (n_total - R)
            fac = (20.**(1. / (NP - 1.)) - 1.)
            fac = fac * (NP - 1.) / K
            a = 1. - (fac / R)
            a95 = np.degrees(np.arccos(np.clip(a, -1., 1.)))
        else:
            a95 = 0.
            K = 'inf'
    else:
        fdir = fisher_mean(fdata)
        n_total, R, K, a95 = fdir["n"], fdir["r"], fdir["k"], fdir["alpha95"]
        dirV[0], dirV[1] = fdir["dec"], fdir["inc"]
    if numeric:
        return {"dec": float(dirV[0]), "inc": float(dirV[1]), "n_total": int(n_total),
                "n_lines": int(n_lines), "n_planes": int(n_planes), "alpha95": float(a95),
                "R": float(R), "K": np.inf if K == 'inf' else float(K), "tilt_correction": tc,
                "bfv": [[float(v) for v in cart2dir(x)[:2]] for x in XV]}
    fpars["tilt_correction"] = tc
    fpars["n_total"] = '%i ' % (n_total)
    fpars["n_lines"] = '%i ' % (n_lines)
    fpars["n_planes"] = '%i ' % (n_planes)
    fpars["R"] = '%5.4f ' % (R)
    if K != 'inf':
        fpars["K"] = '%6.0f ' % (K)
    else:
        fpars["K"] = K
    fpars["alpha95"] = '%7.1f ' % (a95)
    fpars["dec"] = '%7.1f ' % (dirV[0])
    fpars["inc"] = '%7.1f ' % (dirV[1])
    return fpars


def _row_number(value):
    """value as a float; NaN when it is blank or not a number"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return np.nan


def _row_numbers(df, col):
    """a column of a frame as floats (NaN where blank), or all NaN when the frame has no such column"""
    if col not in df.columns:
        return np.full(len(df), np.nan)
    return pd.to_numeric(df[col], errors='coerce').to_numpy(dtype=float)


def lone_plane_means(means):
    """
    Which rows of a table of means (a MagIC samples, sites or locations
    table) rest on a single plane and no line: their dir_dec and dir_inc are
    the pole of that plane, not a direction, so they enter a mean of means as
    a plane, and they have no VGP.

    Parameters
    ----------
    means : DataFrame with dir_n_specimens_lines and dir_n_specimens_planes
        (a row without them is not a lone plane)

    Returns
    -------
    boolean array, one value per row
    """
    lines = np.nan_to_num(_row_numbers(means, 'dir_n_specimens_lines'), nan=0.)
    planes = np.nan_to_num(_row_numbers(means, 'dir_n_specimens_planes'), nan=0.)
    return (lines == 0) & (planes == 1)


def direction_means(directions, by, n_column='dir_n_specimens'):
    """
    The mean direction of each group of rows of a table of directions, by
    the method of McFadden and McElhinny (1988) for lines and planes (dolnp),
    as the rows of a MagIC samples, sites or locations table.

    The rows are taken as they are: choosing them (quality, criteria,
    components, coordinate system) and bringing them to a common polarity
    (common_polarity) is for the caller.

    Parameters
    ----------
    directions : DataFrame, one row per direction averaged, with
        dir_dec, dir_inc
        dir_type : 'l' for a line, 'p' for a plane, whose dir_dec and dir_inc
            are its pole (default 'l')
        end_dec, end_inc or dir_bfv_dec, dir_bfv_inc : where known, the
            direction that tells which intersection of a set of planes is
            the mean (see lnp_start_vector)
        specimen, sample, site (or specimens, samples, sites, colon-delimited
            lists) : the names averaged, listed in the means
        dir_n_specimens_lines, dir_n_specimens_planes, dir_n_specimens,
            dir_n_samples : where the rows are themselves means, the counts
            they rest on, which are summed
    by : column name or list of column names the rows are grouped by
        (e.g. ['site', 'dir_comp_name', 'dir_tilt_correction'])
    n_column : the column that receives the number of rows averaged:
        'dir_n_specimens' (the rows are specimen directions, default),
        'dir_n_samples' (sample means) or 'dir_n_sites' (site means)

    Returns
    -------
    DataFrame, one row per group: the columns of by, dir_dec, dir_inc,
    dir_alpha95, dir_k, dir_r (NaN where undefined, dir_k inf for a perfect
    fit), n_column, dir_n_specimens, dir_n_specimens_lines,
    dir_n_specimens_planes, dir_n_samples where the rows say, the names
    averaged (specimens, samples, sites; not those of a column of by),
    method_codes (DE-FM, or DE-FM-LP when planes are averaged) and end_dec,
    end_inc: the direction a mean of the group's planes starts from
    (lnp_start_vector; NaN without planes), so that a mean of a single plane
    keeps its polarity when it is averaged again. end_dec and end_inc are not
    MagIC columns.
    """
    by = [by] if isinstance(by, str) else list(by)
    if not len(directions):
        return pd.DataFrame()
    df = directions.reset_index(drop=True)
    specimen_rows = n_column == 'dir_n_specimens'
    means = []
    for keys, group in df.groupby(by, sort=False, dropna=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        records = []
        for _, row in group.iterrows():
            rec = {'dir_dec': float(row['dir_dec']), 'dir_inc': float(row['dir_inc']),
                   'dir_type': 'p' if str(row.get('dir_type', 'l')).strip() == 'p' else 'l'}
            for col in ('end_dec', 'end_inc', 'dir_bfv_dec', 'dir_bfv_inc'):
                if col in row.index:
                    rec[col] = _row_number(row[col])
            records.append(rec)
        lnp = dolnp(records, 'dir_type', numeric=True)
        mean = dict(zip(by, keys))
        mean.update(dir_dec=lnp['dec'], dir_inc=lnp['inc'], dir_alpha95=lnp['alpha95'], dir_k=lnp['K'],
                    dir_r=lnp['R'])
        mean[n_column] = lnp['n_total']
        if specimen_rows:
            mean.update(dir_n_specimens_lines=lnp['n_lines'], dir_n_specimens_planes=lnp['n_planes'])
        else:
            for col in ('dir_n_specimens_lines', 'dir_n_specimens_planes', 'dir_n_specimens', 'dir_n_samples'):
                values = _row_numbers(group, col)
                if col != n_column and np.isfinite(values).any():
                    mean[col] = int(np.nansum(values))
            if 'dir_n_specimens' not in mean and {'dir_n_specimens_lines', 'dir_n_specimens_planes'} <= set(mean):
                mean['dir_n_specimens'] = mean['dir_n_specimens_lines'] + mean['dir_n_specimens_planes']
        if 'sample' in group.columns and 'dir_n_samples' not in mean:
            mean['dir_n_samples'] = len({str(s).strip() for s in group['sample']} - {'', 'nan'})
        for singular, plural in (('specimen', 'specimens'), ('sample', 'samples'), ('site', 'sites')):
            if singular in by:
                continue
            names = []
            if singular in group.columns:
                names += [str(value).strip() for value in group[singular]]
            if plural in group.columns:
                names += [name.strip() for value in group[plural] for name in str(value).split(':')]
            names = [n for n in dict.fromkeys(names) if n not in ('', 'nan')]
            if names:
                mean[plural] = ':'.join(names)
        mean['method_codes'] = 'DE-FM-LP' if lnp['n_planes'] else 'DE-FM'
        planes = [rec for rec in records if rec['dir_type'] == 'p' and any(
            np.isfinite(rec.get(dec, np.nan)) and np.isfinite(rec.get(inc, np.nan))
            for dec, inc in (('end_dec', 'end_inc'), ('dir_bfv_dec', 'dir_bfv_inc')))]
        mean['end_dec'], mean['end_inc'] = np.nan, np.nan
        if planes:
            mean['end_dec'], mean['end_inc'] = [float(v) for v in cart2dir(lnp_start_vector(planes))[:2]]
        means.append(mean)
    return pd.DataFrame(means)


def mean_vgps(means, lat='lat', lon='lon'):
    """
    The VGPs of a table of mean directions (dia_vgp), for the rows that have
    a direction (not the pole of a lone plane, see lone_plane_means) and a
    position.

    Parameters
    ----------
    means : DataFrame with dir_dec, dir_inc, dir_alpha95 and the site
        latitude and longitude
    lat, lon : the columns of the latitude and longitude (default 'lat', 'lon')

    Returns
    -------
    a copy of means with vgp_lat, vgp_lon (0 to 360), vgp_dp and vgp_dm
    (NaN where the row has no VGP; dp and dm NaN without an alpha95 or with
    one of 90 degrees or more)
    """
    means = means.copy()
    for col in ('vgp_lat', 'vgp_lon', 'vgp_dp', 'vgp_dm'):
        means[col] = np.nan
    if not len(means):
        return means
    dec, inc, a95 = (_row_numbers(means, col) for col in ('dir_dec', 'dir_inc', 'dir_alpha95'))
    site_lat, site_lon = _row_numbers(means, lat), _row_numbers(means, lon)
    has = np.isfinite(dec) & np.isfinite(inc) & np.isfinite(site_lat) & np.isfinite(site_lon) \
        & ~lone_plane_means(means)
    for i in np.flatnonzero(has):
        plon, plat, dp, dm = dia_vgp(dec[i], inc[i], a95[i], site_lat[i], site_lon[i])
        means.iloc[i, [means.columns.get_loc(c) for c in ('vgp_lat', 'vgp_lon', 'vgp_dp', 'vgp_dm')]] = \
            [float(plat), float(plon) % 360., float(dp), float(dm)]
    return means


def common_polarity(rows, axis=None, reference_pole=PRESENT_NORTH_POLE, flip=False):
    """
    A table of directions and their VGPs brought to a common polarity, the
    direction of a row inverted exactly when its VGP is.

    A line with a VGP (vgp_lon, vgp_lat) is reversed when its VGP is more
    than 90 degrees from the axis: by default the principal axis of the rows'
    VGPs pointed at the hemisphere of reference_pole (vgp_polarity_axis). A
    line without a VGP follows the mean of the lines decided by their VGPs
    or, when none has a VGP, the principal axis of the directions. A plane
    (dir_type 'p') has no polarity and is left as it is.

    Parameters
    ----------
    rows : DataFrame with dir_dec, dir_inc and, where known, dir_type,
        vgp_lon and vgp_lat
    axis : [lon, lat] the VGPs are unified about, default None: that of the
        rows' own VGPs (give one to decide the polarity of several groups,
        e.g. the locations of a study, about one axis)
    reference_pole : (latitude, longitude) of the north pole that decides
        which polarity is normal, default the present geographic north pole
    flip : invert the lines once they are unified: the other polarity

    Returns
    -------
    rows : a copy with the directions (and VGPs) of the inverted lines replaced
        by their antipodes
    flipped : boolean array, True for the rows inverted
    """
    n = len(rows)
    dirs = np.column_stack([_row_numbers(rows, 'dir_dec'), _row_numbers(rows, 'dir_inc')]) if n \
        else np.zeros((0, 2))
    vgps = np.column_stack([_row_numbers(rows, 'vgp_lon'), _row_numbers(rows, 'vgp_lat')]) if n \
        else np.zeros((0, 2))
    kinds = rows['dir_type'].astype(str).str.strip() if 'dir_type' in rows.columns else pd.Series(['l'] * n)
    lines = (kinds != 'p').to_numpy()
    decided = lines & np.isfinite(vgps).all(axis=1)
    flipped = np.zeros(n, dtype=bool)
    if decided.any():
        if axis is None:
            axis = vgp_polarity_axis(vgps[decided].tolist(), reference_pole)
        flipped[decided] = polarity_flips(vgps[decided].tolist(), axis)
    rest = lines & ~decided
    if rest.any():
        reference = None
        if decided.any():
            known = [list(antipode(*d)) if f else list(d) for d, f in zip(dirs[decided], flipped[decided])]
            mean = fisher_mean(known) if len(known) > 1 else {'dec': known[0][0], 'inc': known[0][1]}
            reference = [float(mean['dec']), float(mean['inc'])]
        if reference is not None or rest.sum() > 1:
            flipped[rest] = polarity_flips(dirs[rest].tolist(), reference)
    if flip:
        flipped[lines] = ~flipped[lines]
    return _invert_rows(rows, flipped), flipped


def _invert_rows(rows, flipped):
    """rows with the directions and VGPs of the flipped ones replaced by their antipodes"""
    rows = rows.copy()
    for col in ('dir_dec', 'dir_inc', 'vgp_lon', 'vgp_lat'):
        if col in rows.columns:
            rows[col] = _row_numbers(rows, col)
    dirs = np.column_stack([_row_numbers(rows, 'dir_dec'), _row_numbers(rows, 'dir_inc')])
    vgps = np.column_stack([_row_numbers(rows, 'vgp_lon'), _row_numbers(rows, 'vgp_lat')])
    for i in np.flatnonzero(flipped):
        rows.iloc[i, rows.columns.get_loc('dir_dec')], rows.iloc[i, rows.columns.get_loc('dir_inc')] = \
            [float(v) for v in antipode(*dirs[i])]
        if np.isfinite(vgps[i]).all():
            lon, lat = antipode(*vgps[i])
            rows.iloc[i, rows.columns.get_loc('vgp_lon')] = float(lon) % 360.
            rows.iloc[i, rows.columns.get_loc('vgp_lat')] = float(lat)
    return rows


def location_means(site_means, by, unify=True, polarity_by=None, reference_pole=PRESENT_NORTH_POLE,
                   flip=False, n_column='dir_n_sites'):
    """
    The mean direction and paleomagnetic pole of each group of site means
    (a location, a component, a coordinate system), as the rows of a MagIC
    locations table.

    The site means are brought to a common polarity (common_polarity: a
    site's direction is inverted exactly when its VGP is), averaged as lines
    and planes (direction_means; a site mean of a single plane enters as a
    plane, see lone_plane_means), and their VGPs give the pole, a Fisher mean
    of two or more VGPs.

    Parameters
    ----------
    site_means : DataFrame of site means (a MagIC sites table), already
        chosen: dir_dec, dir_inc, vgp_lon, vgp_lat, the counts
        (dir_n_specimens_lines ...), and lat, lon for the paleolatitude
    by : column or columns the site means are grouped by
        (e.g. ['location', 'dir_comp_name', 'dir_tilt_correction'])
    unify : bring the site means to a common polarity, default True
    polarity_by : columns the polarity axis is taken over, default None:
        each group's own VGPs. ['dir_comp_name', 'dir_tilt_correction'], for
        example, decides every location of a study about one axis per
        component.
    reference_pole : (latitude, longitude) of the north pole that decides
        which polarity is normal, default the present geographic north pole
    flip : report the other polarity (the antipodes of the unified means)
    n_column : the column that receives the number of means averaged,
        default 'dir_n_sites'

    Returns
    -------
    DataFrame, one row per group: the columns of direction_means and, with
    two or more VGPs, pole_lat, pole_lon, pole_alpha95, pole_k, pole_r,
    pole_n_sites, pole_reversed_perc (the share of the VGPs inverted) and,
    where the sites have positions, paleolat (that of the mean of the
    positions of the sites with VGPs, lat_from_pole); method_codes gains
    DE-VGP with a pole. dir_reversed_perc, not a MagIC column, is the share
    of the lines inverted. pole_reversed_perc is left out when the means are not unified.
    """
    by = [by] if isinstance(by, str) else list(by)
    if not len(site_means):
        return pd.DataFrame()
    rows = site_means.reset_index(drop=True).copy()
    if 'dir_type' not in rows.columns:
        rows['dir_type'] = np.where(lone_plane_means(rows), 'p', 'l')
    for col in ('dir_dec', 'dir_inc', 'vgp_lon', 'vgp_lat'):
        rows[col] = _row_numbers(rows, col)

    def scope_key(values):
        """the values of polarity_by as a key, a blank and NaN alike"""
        return tuple('' if pd.isna(value) else value for value in values)

    axes = {}
    if unify and polarity_by:
        lines = rows[(rows['dir_type'] != 'p') & rows['vgp_lon'].notna() & rows['vgp_lat'].notna()]
        for keys, scope in lines.groupby(list(polarity_by), sort=False, dropna=False):
            axes[scope_key(keys if isinstance(keys, tuple) else (keys,))] = vgp_polarity_axis(
                scope[['vgp_lon', 'vgp_lat']].values.tolist(), reference_pole)
    out = []
    for keys, group in rows.groupby(by, sort=False, dropna=False):
        if unify:
            axis = None
            if polarity_by:
                axis = axes.get(scope_key(group[col].iloc[0] for col in polarity_by))
            group, flipped = common_polarity(group, axis, reference_pole, flip)
        else:
            flipped = (group['dir_type'] != 'p').to_numpy() & flip
            group = _invert_rows(group, flipped)
        mean = direction_means(group, by, n_column).iloc[0].to_dict()
        lines = (group['dir_type'] != 'p').to_numpy()
        mean['dir_reversed_perc'] = 100. * flipped[lines].mean() if lines.any() else 0.
        vgp = lines & group['vgp_lon'].notna().to_numpy() & group['vgp_lat'].notna().to_numpy()
        if vgp.sum() > 1:
            block = group.loc[vgp, ['vgp_lon', 'vgp_lat']].astype(float).values.tolist()
            pole = fisher_mean(block)
            mean.update(pole_lat=float(pole['inc']), pole_lon=float(pole['dec']) % 360.,
                        pole_alpha95=float(pole['alpha95']), pole_k=float(pole['k']), pole_r=float(pole['r']),
                        pole_n_sites=int(vgp.sum()))
            if unify:
                mean['pole_reversed_perc'] = 100. * flipped[vgp].mean()
            site_lat, site_lon = _row_numbers(group, 'lat')[vgp], _row_numbers(group, 'lon')[vgp]
            placed = np.isfinite(site_lat) & np.isfinite(site_lon)
            if placed.any():
                position = [[o, a] for o, a in zip(site_lon[placed], site_lat[placed])]
                centre = fisher_mean(position) if len(position) > 1 else {'dec': position[0][0],
                                                                         'inc': position[0][1]}
                mean['paleolat'] = float(lat_from_pole(float(centre['dec']), float(centre['inc']),
                                                       mean['pole_lon'], mean['pole_lat']))
            mean['method_codes'] += ':DE-VGP'
        out.append(mean)
    return pd.DataFrame(out)


def vclose(L, V):
    """
    Returns the point of the great circle with pole L that is closest to the
    direction V (McFadden and McElhinny, 1988).

    If V is the pole of the circle (or its antipode), every point of the
    circle is 90 degrees from it; a fixed point of the circle is returned
    rather than a division by zero.

    Parameters
    ----------
    L : cartesian components of the pole to the great circle
    V : cartesian components of the direction

    Returns
    -------
    list of the three cartesian components of a unit vector on the circle

    Examples
    --------
    >>> np.round(pmag.vclose([0., 0., 1.], [1., 0., 1.]), 6)
    array([1., 0., 0.])
    """
    L = np.asarray(L, dtype=float).ravel()
    L = L / np.linalg.norm(L)
    V = np.asarray(V, dtype=float).ravel()
    X = V - np.dot(V, L) * L
    beta = np.linalg.norm(X)
    if beta <= 1e-12 * np.linalg.norm(V):
        X = np.cross(L, np.eye(3)[np.argmin(np.abs(L))])
        beta = np.linalg.norm(X)
    return list(X / beta)


def lnp_start_vector(data, E=None):
    """
    Returns the direction that the iteration of McFadden and McElhinny (1988)
    for lines and planes starts from.

    With lines, the iteration starts from their mean, as McFadden and
    McElhinny (1988) describe. Without lines, it starts from the resultant of
    the last demagnetization steps of the planes' fits (the end_dec and
    end_inc of the records), that is, from the direction toward which the
    demagnetization paths move along their great circles. A plane without
    end_dec and end_inc contributes its stored best-fit vector (dir_bfv_dec,
    dir_bfv_inc of the MagIC specimens table) instead, if it has one. The
    iteration converges to the intersection of the great circles nearest the
    start, so this start sets the polarity of a mean of planes alone. Without
    lines or either direction, the start is D = 180, I = -45, as in earlier
    versions of PmagPy, and the polarity of the mean is arbitrary.

    Parameters
    ----------
    data : list of dicts as for dolnp; planes may carry end_dec and end_inc,
        the direction of the last demagnetization step of the fit in the
        coordinate system of dec and inc, or dir_bfv_dec and dir_bfv_inc
    E : sum of the unit vectors of the lines (as process_data_for_mean
        returns it), default None: no lines

    Returns
    -------
    list of the three cartesian components of a unit vector

    Examples
    --------
    >>> planes = [{'dir_dec': 90., 'dir_inc': 0., 'dir_type': 'p', 'end_dec': 10., 'end_inc': 50.},
    ...           {'dir_dec': 0., 'dir_inc': -30., 'dir_type': 'p', 'end_dec': 340., 'end_inc': 55.}]
    >>> np.round(pmag.cart2dir(pmag.lnp_start_vector(planes)), 1)
    array([355.9,  53.5,   1. ])
    """
    if E is not None:
        E = np.asarray(E, dtype=float)
        norm = np.linalg.norm(E)
        if norm > 0:
            return list(E / norm)
    ends = np.zeros(3)
    for rec in data:
        for dec_key, inc_key in (('end_dec', 'end_inc'), ('dir_bfv_dec', 'dir_bfv_inc')):
            try:
                end_dec, end_inc = float(rec[dec_key]), float(rec[inc_key])
            except (KeyError, TypeError, ValueError):
                continue
            if np.isfinite(end_dec) and np.isfinite(end_inc):
                ends += np.asarray(dir2cart([end_dec, end_inc, 1.]), dtype=float).ravel()
                break
    norm = np.linalg.norm(ends)
    if norm > 0:
        return list(ends / norm)
    return list(np.asarray(dir2cart([180., -45., 1.]), dtype=float).ravel())


def _lnp_resultant(poles, E, m):
    """
    The resultant of the lines and of the points of the great circles
    closest to the unit vector m, its length R and the points themselves
    (the function that McFadden and McElhinny's (1988) iteration maximizes).
    Returns None if m is the pole of one of the circles.
    """
    projections = m - (poles @ m)[:, None] * poles
    lengths = np.linalg.norm(projections, axis=1)
    if np.any(lengths < 1e-12):
        return None
    points = projections / lengths[:, None]
    return E + points.sum(axis=0), lengths, points


def _lnp_newton(poles, E, m, tolerance, max_steps=100):
    """
    Newton's method on the sphere for the direction m that maximizes the
    length of the resultant of the lines and of the points of the great
    circles closest to m, R(m) = E.m + sum_k sqrt(1 - (m.p_k)**2), from a
    start that the iteration of McFadden and McElhinny (1988) has brought
    near a maximum. Where R curves upward (as it can along nearly parallel
    circles), the sign of that curvature is reversed, so that each step
    still climbs (saddle-free Newton), and every step is shortened until R
    increases. Returns the direction, or None if it does not converge.
    """
    for _ in range(max_steps):
        found = _lnp_resultant(poles, E, m)
        if found is None:
            return None
        resultant, lengths, points = found
        R = np.dot(m, resultant)
        # an orthonormal basis of the plane tangent to the sphere at m
        tangent = np.linalg.svd(np.eye(3) - np.outer(m, m))[0][:, :2]
        gradient = tangent.T @ resultant
        hessian = -R * np.eye(2)
        for pole, length, point in zip(poles, lengths, points):
            hessian += tangent.T @ (np.eye(3) - np.outer(pole, pole) - np.outer(point, point)) @ tangent / length
        curvatures, axes = np.linalg.eigh(hessian)
        concave = np.all(curvatures < 0)
        curvatures = -np.maximum(np.abs(curvatures), 1e-9 * R)
        step = -axes @ ((axes.T @ gradient) / curvatures)
        if np.linalg.norm(step) > 0.5:  # at most about 30 degrees at a time
            step = step * 0.5 / np.linalg.norm(step)
        for _ in range(40):
            trial = m + tangent @ step
            trial = trial / np.linalg.norm(trial)
            found = _lnp_resultant(poles, E, trial)
            if found is not None and np.dot(trial, found[0]) >= R:
                break
            step = step / 2.
        else:
            trial = m  # no step increases R: m is at the maximum, to rounding
        moved = np.linalg.norm(trial - m)
        m = trial
        if moved <= tolerance:
            return m if concave else None
    return None


def calculate_best_fit_vectors(L, E, V, n_planes, tolerance=1e-6, max_iterations=10000):
    """
    Calculates the best fit vectors for a set of plane interpretations used in fisher mean calculations.

    The points on the great circles are those of the iteration of McFadden
    and McElhinny (1988): each is moved in turn to the point of its circle
    closest to the resultant of the lines and the other points. These passes
    bring the points near the maximum of the resultant that is nearest the
    start V; Newton's method on the sphere then finds that maximum. The
    passes alone converge slowly for great circles that are nearly parallel,
    whose intersection is poorly defined: there the maximum is flat, and a
    pass can move the points by thousandths of a degree while they are still
    degrees from it.

    Parameters
    ----------
    L : a list of the "EL, EM, EN" array of MM88 or the cartisian form of dec and inc of the plane interpretation
    E : the sum of the cartisian coordinates of all the line fits to be used in the mean
    V : initial direction to start iterating from to get plane best fits (see lnp_start_vector)
    n_planes : number of planes
    tolerance : the iteration stops when the mean direction moves by less
        than this angle (degrees) in one step, default 1e-6
    max_iterations : the most passes over the planes if Newton's method
        cannot be used, default 10000; a warning is issued if the points have
        not converged by then

    Returns
    -------
    XV : nested list of n_plane by 3 dimension where the 3 are the cartisian dimension of the best fit vector
    """
    poles = np.asarray(L, dtype=float).reshape(-1, 3)[:n_planes]
    poles = poles / np.linalg.norm(poles, axis=1)[:, None]
    V = np.asarray(V, dtype=float).ravel()
    E = np.asarray(E, dtype=float).ravel()
    U = E.copy()
    XV = [np.asarray(vclose(pole, V), dtype=float) for pole in poles]
    U = U + np.sum(XV, axis=0)
    step_tolerance = np.radians(tolerance)

    def one_pass():
        """One pass of McFadden and McElhinny (1988); returns the largest move of a point."""
        nonlocal U
        largest_step = 0.
        for k in range(n_planes):
            U = U - XV[k]
            norm = np.linalg.norm(U)
            if norm == 0:  # a single plane without lines: nothing to move toward
                U = U + XV[k]
                continue
            # the point of great circle k closest to the resultant of the others (MM88 eq. 20)
            closest = U / norm - np.dot(U / norm, poles[k]) * poles[k]
            if np.linalg.norm(closest) <= 1e-12:  # the resultant is the circle's pole: no closest point
                U = U + XV[k]
                continue
            new = closest / np.linalg.norm(closest)
            largest_step = max(largest_step, np.linalg.norm(new - XV[k]))
            XV[k] = new
            U = U + new
        return largest_step

    # passes until the points settle near a maximum (the stopping rule of earlier versions of PmagPy)
    passes = 0
    while passes < max_iterations:
        passes += 1
        if one_pass() <= np.radians(0.1):
            break
    if n_planes + (np.linalg.norm(E) > 0) < 2 or not np.linalg.norm(U) > 0:
        return [list(x) for x in XV]
    mean = _lnp_newton(poles, E, U / np.linalg.norm(U), step_tolerance)
    if mean is not None:
        return [list(x) for x in _lnp_resultant(poles, E, mean)[2]]
    # Newton's method failed (R is not concave here): continue the passes
    while passes < max_iterations:
        passes += 1
        if one_pass() <= step_tolerance:
            break
    else:
        warnings.warn("the lines-and-planes iteration did not converge within %d passes" % max_iterations)
    return [list(x) for x in XV]


def process_data_for_mean(data, direction_type_key):
    """
    Takes a list of dicts with dec and inc as well as direction_type if possible or method_codes and sorts the data into lines and planes and process it for fisher means
    
    Parameters
    ----------
    data : list of dicts with dec inc and some manner of PCA type info
    direction_type_key : key that indicates the direction type variable in the dictionaries of data
    
    Returns
    -------
    tuple with values: list of lists with [dec, inc, 1.] for all lines
                       number of line
                       list of lists with [EL,EM,EN] of all planes
                       number of planes
                       list of sum of the cartezian components of all lines
    """
    dec_key, inc_key, meth_key = 'dec', 'inc', 'magic_method_codes'  # data model 2.5
    if 'dir_dec' in data[0].keys():  # this is data model 3.0
        dec_key, inc_key, meth_key = 'dir_dec', 'dir_inc', 'method_codes'

    n_lines, n_planes = 0, 0
    L, fdata = [], []
    E = [0, 0, 0]

    # sort data  into lines and planes and collect cartesian coordinates
    for rec in data:
        cart = dir2cart([float(rec[dec_key]), float(rec[inc_key])])[0]
        if direction_type_key in list(rec.keys()):
            if rec[direction_type_key] == 'p':  # this is a pole to a plane
                n_planes += 1
                L.append(cart)  # this is the "EL, EM, EN" array of MM88
            else:  # this is a line
                n_lines += 1
                # collect data for fisher calculation
                fdata.append([float(rec[dec_key]), float(rec[inc_key]), 1.])
                E[0] += cart[0]
                E[1] += cart[1]
                E[2] += cart[2]
        elif 'method_codes' in list(rec.keys()):
            if "DE-BFP" in rec[meth_key]:  # this is a pole to a plane
                n_planes += 1
                L.append(cart)  # this is the "EL, EM, EN" array of MM88
            else:  # this is a line
                n_lines += 1
                # collect data for fisher calculation
                fdata.append([rec[dec_key], rec[inc_key], 1.])
                E[0] += cart[0]
                E[1] += cart[1]
                E[2] += cart[2]
        elif meth_key in list(rec.keys()):
            if "DE-BFP" in rec[meth_key]:  # this is a pole to a plane
                n_planes += 1
                L.append(cart)  # this is the "EL, EM, EN" array of MM88
            else:  # this is a line
                n_lines += 1
                # collect data for fisher calculation
                fdata.append([rec[dec_key], rec[inc_key], 1.])
                E[0] += cart[0]
                E[1] += cart[1]
                E[2] += cart[2]
        else:
                # EVERYTHING IS A LINE!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
            n_lines += 1
            # collect data for fisher calculation
            fdata.append([rec[dec_key], rec[inc_key], 1.])
            E[0] += cart[0]
            E[1] += cart[1]
            E[2] += cart[2]

    return fdata, n_lines, L, n_planes, E


def b_vdm(B, lat):
    """
    Converts a magnetic field value of list of values to  virtual dipole moment (VDM)
    or a virtual axial dipole moment (VADM).
    
    Parameters
    ----------
    B: local magnetic field strength in tesla, as a value or list of values
    lat: latitude of site in degrees

    Returns
    -------
    Vs : VDM or V(A)DM in units of Am^2

    Examples
    --------
    >>> pmag.b_vdm(33e-6,22)*1e-21
    71.58815974511788
    """
    # changed radius of the earth from 3.367e6 3/12/2010
    fact = ((6.371e6)**3) * 1e7
    colat = np.radians(90. - lat)
    B = np.array(B).astype('float')
    Vs= fact * B / (np.sqrt(1 + 3 * (np.cos(colat)**2)))
    return Vs


def vdm_b(vdm, lat):
    """
    Converts a virtual dipole moment (VDM) or a virtual axial dipole moment
    (VADM) to a local magnetic field value 

    Parameters
    ----------
    vdm : V(A)DM in units of Am^2
    lat: latitude of site in degrees

    Returns
    -------
    B: local magnetic field strength in tesla
    
    Examples 
    --------
    >>> pmag.vdm_b(65, 20)
    2.9215108300460446e-26
    """
    rad = np.pi/180.
    # changed radius of the earth from 3.367e6 3/12/2010
    fact = ((6.371e6)**3) * 1e7
    colat = (90. - lat) * rad
    return vdm * (np.sqrt(1 + 3 * (np.cos(colat)**2))) / fact

def binglookup(w1i,w2i):
    """
    Bingham statistics lookup table.
    
    Parameters
    ----------
    w1i,w2i : initial values for w1 and w2
    
    Returns
    -------
    k1,k2 : k1 and k2 for Bingham distribution
    
    Examples 
    --------
    >>> pmag.binglookup(0.12,0.15)
    (-4.868, -3.7289999999999996)
    """
    ## find PYTHONPATH
    #pdirs=os.environ['PYTHONPATH'].split(os.pathsep)
    #pdir=""
    #for d in pdirs:
    #    if pdir=="" and  'PmagPy' in d and 'programs' not in d:
    #        pdir=d
    #bingtab=pd.read_csv(pdir+'/pmagpy/bingtab.txt',sep='\t',header=0)
    #k1_df=bingtab.drop_duplicates(subset=['w2'],keep='first')
    #k2_df=bingtab.drop_duplicates(subset=['w2'],keep='last')
    k1_dict={'w2': {0: 0.02,
  2: 0.04,
  4: 0.06,
  6: 0.08,
  8: 0.1,
  10: 0.12,
  12: 0.14,
  14: 0.16,
  16: 0.18,
  18: 0.2,
  20: 0.22,
  22: 0.24,
  24: 0.26,
  26: 0.28,
  28: 0.3,
  30: 0.32,
  32: 0.34,
  34: 0.36,
  36: 0.38,
  38: 0.4,
  40: 0.42,
  42: 0.44,
  44: 0.46},
 '0.02': {0: -25.55,
  2: -25.56,
  4: -25.58,
  6: -25.6,
  8: -25.62,
  10: -25.63,
  12: -25.64,
  14: -25.65,
  16: -25.65,
  18: -25.64,
  20: -25.63,
  22: -25.61,
  24: -25.59,
  26: -25.57,
  28: -25.54,
  30: -25.5,
  32: -25.46,
  34: -25.42,
  36: -25.37,
  38: -25.31,
  40: -25.5,
  42: -25.19,
  44: -25.12},
 '0.04': {0: '',
  2: -13.11,
  4: -13.14,
  6: -13.16,
  8: -13.18,
  10: -13.19,
  12: -13.2,
  14: -13.2,
  16: -13.19,
  18: -13.18,
  20: -13.17,
  22: -23.14,
  24: -13.12,
  26: -13.09,
  28: -13.05,
  30: -13.01,
  32: -12.96,
  34: -12.91,
  36: -12.86,
  38: -12.8,
  40: -12.73,
  42: -12.66,
  44: -12.58},
 '0.06': {0: '',
  2: '',
  4: -9.043,
  6: -9.065,
  8: -9.08,
  10: -9.087,
  12: -9.087,
  14: -9.081,
  16: -9.068,
  18: -9.05,
  20: -9.027000000000001,
  22: -8.999,
  24: -8.966000000000001,
  26: -8.927999999999999,
  28: -8.886000000000001,
  30: -8.839,
  32: -8.788,
  34: -8.731,
  36: -8.67,
  38: -8.604,
  40: -8.532,
  42: -8.454,
  44: -8.371},
 '0.08': {0: '',
  2: '',
  4: '',
  6: -7.035,
  8: -7.042000000000001,
  10: -7.041,
  12: -7.0329999999999995,
  14: -7.019,
  16: -6.999,
  18: -6.974,
  20: -6.944,
  22: -6.91,
  24: -6.87,
  26: -6.827000000000001,
  28: -6.778,
  30: -6.725,
  32: -6.667999999999999,
  34: -6.606,
  36: -6.539,
  38: -6.466,
  40: -6.388,
  42: -6.305,
  44: -6.215},
 '0.10': {0: '',
  2: '',
  4: '',
  6: '',
  8: -5.797000000000001,
  10: -5.789,
  12: -5.773,
  14: -5.752000000000001,
  16: -5.726,
  18: -5.694,
  20: -5.6579999999999995,
  22: -5.617999999999999,
  24: -5.5729999999999995,
  26: -5.523,
  28: -5.468999999999999,
  30: -5.4110000000000005,
  32: -5.348,
  34: -5.28,
  36: -5.207000000000001,
  38: -5.126,
  40: -5.045,
  42: -4.955,
  44: ''},
 '0.12': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: -4.917,
  12: -4.896,
  14: -4.868,
  16: -4.836,
  18: -4.7989999999999995,
  20: -4.757,
  22: -4.711,
  24: -4.6610000000000005,
  26: -4.606,
  28: -4.547,
  30: -4.484,
  32: -4.415,
  34: -4.342,
  36: -4.263,
  38: -4.178999999999999,
  40: -4.0889999999999995,
  42: -3.992,
  44: ''},
 '0.14': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: -4.231,
  14: -4.198,
  16: -4.16,
  18: -4.118,
  20: -4.071000000000001,
  22: -4.021,
  24: -3.965,
  26: -3.906,
  28: -3.842,
  30: -3.773,
  32: -3.699,
  34: -3.62,
  36: -3.536,
  38: -3.446,
  40: -3.3489999999999998,
  42: '',
  44: ''},
 '0.16': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: -3.659,
  16: -3.616,
  18: -3.57,
  20: -3.5180000000000002,
  22: -3.463,
  24: -3.403,
  26: -3.338,
  28: -3.2689999999999997,
  30: -3.195,
  32: -3.116,
  34: -3.032,
  36: -2.9410000000000003,
  38: -2.845,
  40: -2.741,
  42: '',
  44: ''},
 '0.18': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: -3.16,
  18: -3.109,
  20: -3.053,
  22: -2.9930000000000003,
  24: -2.928,
  26: -2.859,
  28: -2.785,
  30: -2.7060000000000004,
  32: -2.6210000000000004,
  34: -2.531,
  36: -2.434,
  38: -2.33,
  40: '',
  42: '',
  44: ''},
 '0.20': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: -2.7089999999999996,
  20: -2.6489999999999996,
  22: -2.5839999999999996,
  24: -2.515,
  26: -2.441,
  28: -2.3609999999999998,
  30: -2.2769999999999997,
  32: -2.186,
  34: -2.089,
  36: -1.986,
  38: -1.874,
  40: '',
  42: '',
  44: ''},
 '0.22': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: '',
  20: -2.289,
  22: -2.22,
  24: -2.146,
  26: -2.066,
  28: -1.9809999999999999,
  30: -1.891,
  32: -1.794,
  34: -1.69,
  36: -1.579,
  38: '',
  40: '',
  42: '',
  44: ''},
 '0.24': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: '',
  20: '',
  22: -1.8880000000000001,
  24: -1.8090000000000002,
  26: -1.724,
  28: -1.6340000000000001,
  30: -1.537,
  32: -1.433,
  34: -1.3219999999999998,
  36: -1.202,
  38: '',
  40: '',
  42: '',
  44: ''},
 '0.26': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: '',
  20: '',
  22: '',
  24: -1.4969999999999999,
  26: -1.406,
  28: -1.3090000000000002,
  30: -1.206,
  32: -1.094,
  34: -0.9740000000000001,
  36: '',
  38: '',
  40: '',
  42: '',
  44: ''},
 '0.28': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: '',
  20: '',
  22: '',
  24: '',
  26: -1.1059999999999999,
  28: -1.002,
  30: -0.8909999999999999,
  32: -0.7709999999999999,
  34: -0.642,
  36: '',
  38: '',
  40: '',
  42: '',
  44: ''},
 '0.30': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: '',
  20: '',
  22: '',
  24: '',
  26: '',
  28: -0.708,
  30: -0.588,
  32: -0.45899999999999996,
  34: '',
  36: '',
  38: '',
  40: '',
  42: '',
  44: ''},
 '0.32': {0: '',
  2: '',
  4: '',
  6: '',
  8: '',
  10: '',
  12: '',
  14: '',
  16: '',
  18: '',
  20: '',
  22: '',
  24: '',
  26: '',
  28: '',
  30: -0.292,
  32: -0.152,
  34: '',
  36: '',
  38: '',
  40: '',
  42: '',
  44: ''}}
    k2_dict={'w2': {1: 0.02,
  3: 0.04,
  5: 0.06,
  7: 0.08,
  9: 0.1,
  11: 0.12,
  13: 0.14,
  15: 0.16,
  17: 0.18,
  19: 0.2,
  21: 0.22,
  23: 0.24,
  25: 0.26,
  27: 0.28,
  29: 0.3,
  31: 0.32,
  33: 0.34,
  35: 0.36,
  37: 0.38,
  39: 0.4,
  41: 0.42,
  43: 0.44,
  45: 0.46},
 '0.02': {1: -25.55,
  3: -13.09,
  5: -8.996,
  7: -6.977,
  9: -5.76,
  11: -4.923,
  13: -4.295,
  15: -3.7960000000000003,
  17: -3.3810000000000002,
  19: -3.025,
  21: -2.7119999999999997,
  23: -2.431,
  25: -2.175,
  27: -1.939,
  29: -1.7180000000000002,
  31: -1.51,
  33: -1.3119999999999998,
  35: -1.123,
  37: -0.94,
  39: -0.762,
  41: -0.589,
  43: -0.418,
  45: -0.25},
 '0.04': {1: '',
  3: -13.11,
  5: -9.019,
  7: -6.999,
  9: -5.777,
  11: -4.934,
  13: -4.301,
  15: -3.7960000000000003,
  17: -3.375,
  19: -3.014,
  21: -2.695,
  23: -2.41,
  25: -2.149,
  27: -1.9080000000000001,
  29: -1.682,
  31: -1.47,
  33: -1.2670000000000001,
  35: -1.073,
  37: -0.885,
  39: -0.7020000000000001,
  41: -0.523,
  43: -0.34700000000000003,
  45: -0.17300000000000001},
 '0.06': {1: '',
  3: '',
  5: -9.043,
  7: -7.02,
  9: -5.791,
  11: -4.941,
  13: -4.301,
  15: -3.79,
  17: -3.363,
  19: -2.997,
  21: -2.673,
  23: -2.3819999999999997,
  25: -2.117,
  27: -1.871,
  29: -1.641,
  31: -1.423,
  33: -1.216,
  35: -1.0170000000000001,
  37: -0.8240000000000001,
  39: -0.636,
  41: -0.452,
  43: -0.27,
  45: -0.09},
 '0.08': {1: '',
  3: '',
  5: '',
  7: -7.035,
  9: -5.797999999999999,
  11: -4.941,
  13: -4.294,
  15: -3.7769999999999997,
  17: -3.345,
  19: -2.9730000000000003,
  21: -2.6439999999999997,
  23: -2.349,
  25: -2.0780000000000003,
  27: -1.828,
  29: -1.5959999999999999,
  31: -1.371,
  33: -1.159,
  35: -9.555,
  37: -0.757,
  39: -0.564,
  41: -0.374,
  43: -0.18600000000000003,
  45: 0.0},
 '0.10': {1: '',
  3: '',
  5: '',
  7: '',
  9: -5.797000000000001,
  11: -4.933,
  13: -4.279,
  15: -3.7560000000000002,
  17: -3.319,
  19: -2.9419999999999997,
  21: -2.609,
  23: -2.309,
  25: -2.0340000000000003,
  27: -1.7790000000000001,
  29: -1.54,
  31: -1.3130000000000002,
  33: -1.0959999999999999,
  35: -0.887,
  37: -0.684,
  39: -0.486,
  41: -0.29,
  43: -0.09699999999999999,
  45: ''},
 '0.12': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: -4.917,
  13: -4.258,
  15: -3.7289999999999996,
  17: -3.287,
  19: -2.905,
  21: -2.568,
  23: -2.263,
  25: -1.984,
  27: -1.725,
  29: -1.4809999999999999,
  31: -1.25,
  33: -1.028,
  35: -0.8140000000000001,
  37: -0.606,
  39: -0.402,
  41: -0.2,
  43: 0.0,
  45: ''},
 '0.14': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: -4.231,
  15: -3.697,
  17: -3.2489999999999997,
  19: -2.863,
  21: -2.521,
  23: -2.2119999999999997,
  25: -1.929,
  27: -1.665,
  29: -1.4169999999999998,
  31: -1.181,
  33: -0.955,
  35: -0.736,
  37: -0.522,
  39: -0.312,
  41: -0.10400000000000001,
  43: '',
  45: ''},
 '0.16': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: -3.659,
  17: -3.207,
  19: -2.8160000000000003,
  21: -2.47,
  23: -2.157,
  25: -1.869,
  27: -1.601,
  29: -1.348,
  31: -1.1079999999999999,
  33: -0.8759999999999999,
  35: -0.6509999999999999,
  37: -0.43200000000000005,
  39: -0.215,
  41: 0.0,
  43: '',
  45: ''},
 '0.18': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: -3.16,
  19: -2.765,
  21: -2.414,
  23: -2.097,
  25: -1.805,
  27: -1.5319999999999998,
  29: -1.274,
  31: -1.028,
  33: -0.7909999999999999,
  35: -0.561,
  37: -0.335,
  39: -0.111,
  41: '',
  43: '',
  45: ''},
 '0.20': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: -2.7089999999999996,
  21: -2.354,
  23: -2.032,
  25: -1.735,
  27: -1.4580000000000002,
  29: -1.195,
  31: -0.9440000000000001,
  33: -0.701,
  35: -0.46399999999999997,
  37: -0.231,
  39: -0.0,
  41: '',
  43: '',
  45: ''},
 '0.22': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: '',
  21: -2.289,
  23: -1.963,
  25: -1.661,
  27: -1.3780000000000001,
  29: -1.11,
  31: -0.853,
  33: -0.604,
  35: -0.36,
  37: -0.12,
  39: '',
  41: '',
  43: '',
  45: ''},
 '0.24': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: '',
  21: '',
  23: -1.8880000000000001,
  25: -1.5819999999999999,
  27: -1.294,
  29: -1.02,
  31: -0.7559999999999999,
  33: -0.5,
  35: -0.249,
  37: 0.0,
  39: '',
  41: '',
  43: '',
  45: ''},
 '0.26': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: '',
  21: '',
  23: '',
  25: -1.4969999999999999,
  27: -1.203,
  29: -0.9229999999999999,
  31: -0.653,
  33: -0.389,
  35: -0.129,
  37: '',
  39: '',
  41: '',
  43: '',
  45: ''},
 '0.28': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: '',
  21: '',
  23: '',
  25: '',
  27: -1.1059999999999999,
  29: -0.8190000000000001,
  31: -0.541,
  33: -0.26899999999999996,
  35: 0.0,
  37: '',
  39: '',
  41: '',
  43: '',
  45: ''},
 '0.30': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: '',
  21: '',
  23: '',
  25: '',
  27: '',
  29: -0.708,
  31: -0.42100000000000004,
  33: -0.14,
  35: '',
  37: '',
  39: '',
  41: '',
  43: '',
  45: ''},
 '0.32': {1: '',
  3: '',
  5: '',
  7: '',
  9: '',
  11: '',
  13: '',
  15: '',
  17: '',
  19: '',
  21: '',
  23: '',
  25: '',
  27: '',
  29: '',
  31: -0.292,
  33: 0.0,
  35: '',
  37: '',
  39: '',
  41: '',
  43: '',
  45: ''}}
    k1_df=pd.DataFrame(k1_dict)
    k2_df=pd.DataFrame(k2_dict)
    w1, w2 = 0., 0.
    wstart, incr = 0.01, 0.02
    if w1i < wstart:
        w1 = round((wstart + incr/2.),2)
    if w2i < wstart:
        w2 = round((wstart + incr/2.),2)
    wnext = wstart + incr
    while wstart < 0.5:
        if w1i >= wstart and w1i < wnext:
            w1 = round((wstart + incr/2.),2)
        if w2i >= wstart and w2i < wnext:
            w2 = round((wstart + incr/2.),2)
        wstart += incr
        wnext += incr
    wnext = wstart + incr
    w1 = '%4.2f' % w1
    k1=k1_df.loc[k1_df['w2']==w2][w1].values[0]
    k2=k2_df.loc[k2_df['w2']==w2][w1].values[0]
    return k1,k2

def binglookup_old(w1i, w2i):
    """
    Bingham statistics lookup table.
    """
    K = {'0.06': {'0i.02': ['-25.58', '-8.996'], '0.06': ['-9.043', '-9.043'], '0.04': ['-13.14', '-9.019']}, '0.22': {'0.08': ['-6.944', '-2.644'], '0.02': ['-25.63', '-2.712'], '0.20': ['-2.649', '-2.354'], '0.06': ['-9.027', '-2.673'], '0.04': ['-13.17', '-2.695'], '0.14': ['-4.071', '-2.521'], '0.16': ['-3.518', '-2.470'], '0.10': ['-5.658', '-2.609'], '0.12': ['-4.757', '-2.568'], '0.18': ['-3.053', '-2.414'], '0.22': ['-2.289', '-2.289']}, '0.46': {'0.02': ['-25.12', '-0.250'], '0.08': ['-6.215', '0.000'], '0.06': ['-8.371', '-0.090'], '0.04': ['-12.58', '-0.173']}, '0.44': {'0.08': ['-6.305', '-0.186'], '0.02': ['-25.19', '-0.418'], '0.06': ['-8.454', '-0.270'], '0.04': ['-12.66', '-0.347'], '0.10': ['-4.955', '-0.097'], '0.12': ['-3.992', '0.000']}, '0.42': {'0.08': ['-6.388', '-0.374'], '0.02': ['-25.5', '-0.589'], '0.06': ['-8.532', '-0.452'], '0.04': ['-12.73', '-0.523'], '0.14': ['-3.349', '-0.104'], '0.16': ['-2.741', '0.000'], '0.10': ['-5.045', '-0.290'], '0.12': ['-4.089', '-0.200']}, '0.40': {'0.08': ['-6.466', '-0.564'], '0.02': ['-25.31', '-0.762'], '0.20': ['-1.874', '-0.000'], '0.06': ['-8.604', '-0.636'], '0.04': ['-12.80', '-0.702'], '0.14': ['-3.446', '-0.312'], '0.16': ['-2.845', '-0.215'], '0.10': ['-5.126', '-0.486'], '0.12': ['-4.179', '-0.402'], '0.18': ['-2.330', '-0.111']}, '0.08': {'0.02': ['-25.6', '-6.977'], '0.08': ['-7.035', '-7.035'], '0.06': ['-9.065', '-7.020'], '0.04': ['-13.16', '-6.999']}, '0.28': {'0.08': ['-6.827', '-1.828'], '0.28': ['-1.106', '-1.106'], '0.02': ['-25.57', '-1.939'], '0.20': ['-2.441', '-1.458'], '0.26': ['-1.406', '-1.203'], '0.24': ['-1.724', '-1.294'], '0.06': ['-8.928', '-1.871'], '0.04': ['-13.09', '-1.908'], '0.14': ['-3.906', '-1.665'], '0.16': ['-3.338', '-1.601'], '0.10': ['-5.523', '-1.779'], '0.12': ['-4.606', '-1.725'], '0.18': ['-2.859', '-1.532'], '0.22': ['-2.066', '-1.378']}, '0.02': {'0.02': ['-25.55', '-25.55']}, '0.26': {'0.08': ['-6.870', '-2.078'], '0.02': ['-25.59', '-2.175'], '0.20': ['-2.515', '-1.735'], '0.26': ['-1.497', '-1.497'], '0.24': ['-1.809', '-1.582'], '0.06': ['-8.96 6', '-2.117'], '0.04': ['-13.12', '-2.149'], '0.14': ['-3.965', '-1.929'], '0.16': ['-3.403', '-1.869'], '0.10': ['-5.573', '-2.034'], '0.12': ['-4.661', '-1.984'], '0.18': ['-2.928', '-1.805'], '0.22': ['-2.1 46', '-1.661']}, '0.20': {'0.08': ['-6.974', '-2.973'], '0.02': ['-25.64', '-3.025'], '0.20': ['-2.709', '-2.709'], '0.06': ['-9.05', '-2.997'], '0.04': ['-13.18', '-3.014'], '0.14': ['-4.118', '-2.863'], '0.1 6': ['-3.570', '-2.816'], '0.10': ['-5.694', '-2.942'], '0.12': ['-4.799', '-2.905'], '0.18': ['-3.109', '-2.765']}, '0.04': {'0.02': ['-25.56', '-13.09'], '0.04': ['-13.11', '-13.11']}, '0.14': {'0.08': ['-7.  033', '-4.294'], '0.02': ['-25.64', '-4.295'], '0.06': ['-9.087', '-4.301'], '0.04': ['-13.20', '-4.301'], '0.14': ['-4.231', '-4.231'], '0.10': ['-5.773', '-4.279'], '0.12': ['-4.896', '-4.258']}, '0.16': {'0 .08': ['-7.019', '-3.777'], '0.02': ['-25.65', '-3.796'], '0.06': ['-9.081', '-3.790'], '0.04': ['-13.20', '-3.796'], '0.14': ['-4.198', '-3.697'], '0.16': ['-3.659', '-3.659'], '0.10': ['-5.752', '-3.756'], ' 0.12': ['-4.868', '-3.729']}, '0.10': {'0.02': ['-25.62', '-5.760'],
                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     '0.08': ['-7.042', '-5.798'], '0.06': ['-9.080', '-5.791'], '0.10': ['-5.797', '-5.797'], '0.04': ['-13.18', '-5.777']}, '0.12': {'0.08': [' -7.041', '-4.941'], '0.02': ['-25.63', '-4.923'], '0.06': ['-9.087', '-4.941'], '0.04': ['-13.19', '-4.934'], '0.10': ['-5.789', '-4.933'], '0.12': ['-4.917', '-4.917']}, '0.18': {'0.08': ['-6.999', '-3.345'], '0.02': ['-25.65', '-3.381'], '0.06': ['-9.068', '-3.363'], '0.04': ['-13.19', '-3.375'], '0.14': ['-4.160', '-3.249'], '0.16': ['-3.616', '-3.207'], '0.10': ['-5.726', '-3.319'], '0.12': ['-4.836', '-3.287'], '0.18': ['-3.160', '-3.160']}, '0.38': {'0.08': ['-6.539', '-0.757'], '0.02': ['-25.37', '-0.940'], '0.20': ['-1.986', '-0.231'], '0.24': ['-1.202', '0.000'], '0.06': ['-8.670', '-0.824'], '0.04': ['-12.86', '-0.885'], '0.14': ['-3.536', '-0.522'], '0.16': ['-2.941', '-0.432'], '0.10': ['-5.207', '-0.684'], '0.12': ['-4.263', '-0.606'], '0.18': ['-2.434', '-0.335'], '0.22': ['-1.579', '-0.120']}, '0.36': {'0.08': ['-6.606', '-9.555'], '0.28': ['-0.642', '0.000'], '0.02': ['-25.42', '-1.123'], '0.20': ['-2.089', '-0.464'], '0.26': ['-0.974', '-0.129'], '0.24': ['-1.322', '-0.249'], '0.06': ['-8.731', '-1.017'], '0.04': ['-12.91', '-1.073'], '0.14': ['-3.620', '-0.736'], '0.16': ['-3.032', '-0.651'], '0.10': ['-5.280', '-0.887'], '0.12': ['-4.342', '-0.814'], '0.18': ['-2.531', '-0.561'], '0.22': ['-1.690', '-0.360']}, '0.34 ': {'0.08': ['-6.668', '-1.159'], '0.28': ['-0.771', '-0.269'], '0.02': ['-25.46', '-1.312'], '0.20': ['-2.186', '-0.701'], '0.26': ['-1.094', '-0.389'], '0.24': ['-1.433', '-0.500'], '0.06': ['-8.788', '-1.21 6'], '0.32': ['-0.152', '0.000'], '0.04': ['-12.96', '-1.267'], '0.30': ['-0.459', '-0.140'], '0.14': ['-3.699', '-0.955'], '0.16': ['-3.116', '-0.876'], '0.10': ['-5.348', '-1.096'], '0.12': ['-4.415', '-1.02 8'], '0.18': ['-2.621', '-0.791'], '0.22': ['-1.794', '-0.604']}, '0.32': {'0.08': ['-6.725', '-1.371'], '0.28': ['-0.891', '-0.541'], '0.02': ['-25.50', '-1.510'], '0.20': ['-2.277', '-0.944'], '0.26': ['-1.2 06', '-0.653'], '0.24': ['-1.537', '-0.756'], '0.06': ['-8.839', '-1.423'], '0.32': ['-0.292', '-0.292'], '0.04': ['-13.01', '-1.470'], '0.30': ['-0.588', '-0.421'], '0.14': ['-3.773', '-1.181'], '0.16': ['-3.  195', '-1.108'], '0.10': ['-5.411', '-1.313'], '0.12': ['-4.484', '-1.250'], '0.18': ['-2.706', '-1.028'], '0.22': ['-1.891', '-0.853']}, '0.30': {'0.08': ['-6.778', '-1.596'], '0.28': ['-1.002', '-0.819'], '0 .02': ['-25.54', '-1.718'], '0.20': ['-2.361', '-1.195'], '0.26': ['-1.309', '-0.923'], '0.24': ['-1.634', '-1.020'], '0.06': ['-8.886', '-1.641'], '0.04': ['-13.05', '-1.682'], '0.30': ['-0.708', '-0.708'], ' 0.14': ['-3.842', '-1.417'], '0.16': ['-3.269', '-1.348'], '0.10': ['-5.469', '-1.540'], '0.12': ['-4.547', '-1.481'], '0.18': ['-2.785', '-1.274'], '0.22': ['-1.981', '-1.110']}, '0.24': {'0.08': ['-6.910', ' -2.349'], '0.02': ['-25.61', '-2.431'], '0.20': ['-2.584', '-2.032'], '0.24': ['-1.888', '-1.888'], '0.06': ['-8.999', '-2.382'], '0.04': ['-23.14', '-2.410'], '0.14': ['-4.021', '-2.212'], '0.16': ['-3.463', '-2.157'], '0.10': ['-5.618', '-2.309'], '0.12': ['-4.711', '-2.263'], '0.18': ['-2.993', '-2.097'], '0.22': ['-2.220', '-1.963']}}
    w1, w2 = 0., 0.
    print (w1i,w2i)
    wstart, incr = 0.01, 0.02
    if w1i < wstart:
        w1 = '%4.2f' % (wstart + incr/2.)
    if w2i < wstart:
        w2 = '%4.2f' % (wstart + (incr / 2.))
    wnext = wstart + incr
    while wstart < 0.5:
        if w1i >= wstart and w1i < wnext:
            w1 = '%4.2f' % (wstart + (incr / 2.))
        if w2i >= wstart and w2i < wnext:
            w2 = '%4.2f' % (wstart + (incr / 2.))
        wstart += incr
        wnext += incr
    wnext = wstart + incr
    k1, k2 = float(K[w2][w1][0]), float(K[w2][w1][1])
    return k1, k2


def cdfout(data, file):
    """
    spits out the cdf for data to file
    """
    f = open(file, "w")
    data.sort()
    for j in range(len(data)):
        y = float(j) / float(len(data))
        out = str(data[j]) + ' ' + str(y) + '\n'
        f.write(out)
    f.close()


def dobingham(di_block):
    """
    Calculates the Bingham mean and associated statistical parameters from
    directions that are input as a di_block.

    Parameters
    ----------
    di_block : a nested list of [dec,inc] or [dec,inc,intensity]

    Returns
    -------
    bpars : dictionary containing the Bingham mean and associated statistics
    dictionary keys
        dec : mean declination
        inc : mean inclination
        n : number of datapoints
        Eta : major ellipse
        Edec : declination of major ellipse axis
        Einc : inclination of major ellipse axis
        Zeta : minor ellipse
        Zdec : declination of minor ellipse axis
        Zinc : inclination of minor ellipse axis

    """
    control, X, bpars = [], [], {}
    N = len(di_block)
    if N < 2:
        return bpars
#
#  get cartesian coordinates
#
    for rec in di_block:
        X.append(dir2cart([rec[0], rec[1], 1.]))
#
#   put in T matrix
#
    T = np.array(Tmatrix(X))
    t, V = tauV(T)
    w1, w2, w3 = t[2], t[1], t[0]
    k1, k2 = binglookup(w1, w2)
    PDir = cart2dir(V[0])
    EDir = cart2dir(V[1])
    ZDir = cart2dir(V[2])
    if PDir[1] < 0:
        PDir[0] += 180.
        PDir[1] = -PDir[1]
    PDir[0] = PDir[0] % 360.
    bpars["dec"] = PDir[0]
    bpars["inc"] = PDir[1]
    bpars["Edec"] = EDir[0]
    bpars["Einc"] = EDir[1]
    bpars["Zdec"] = ZDir[0]
    bpars["Zinc"] = ZDir[1]
    bpars["n"] = N
#
#  now for Bingham ellipses.
#
    fac1, fac2 = -2 * N * (k1) * (w3 - w1), -2 * N * (k2) * (w3 - w2)
    sig31, sig32 = np.sqrt(1. / fac1), np.sqrt(1. / fac2)
    bpars["Zeta"], bpars["Eta"] = 2.45 * sig31 * \
        180. / np.pi, 2.45 * sig32 * 180. / np.pi
    return bpars


def scoreit(pars, PmagSpecRec, accept, text, verbose):
    """
    This function produces a grade for a given set of data. Used in microwave_magic.py.
    """
    s = PmagSpecRec["er_specimen_name"]
    PmagSpecRec["measurement_step_min"] = '%8.3e' % (
        pars["measurement_step_min"])
    PmagSpecRec["measurement_step_max"] = '%8.3e' % (
        pars["measurement_step_max"])
    PmagSpecRec["measurement_step_unit"] = pars["measurement_step_unit"]
    PmagSpecRec["specimen_int_n"] = '%i' % (pars["specimen_int_n"])
    PmagSpecRec["specimen_lab_field_dc"] = '%8.3e' % (
        pars["specimen_lab_field_dc"])
    PmagSpecRec["specimen_int"] = '%8.3e ' % (pars["specimen_int"])
    PmagSpecRec["specimen_b"] = '%5.3f ' % (pars["specimen_b"])
    PmagSpecRec["specimen_q"] = '%5.1f ' % (pars["specimen_q"])
    PmagSpecRec["specimen_f"] = '%5.3f ' % (pars["specimen_f"])
    PmagSpecRec["specimen_fvds"] = '%5.3f' % (pars["specimen_fvds"])
    PmagSpecRec["specimen_b_beta"] = '%5.3f' % (pars["specimen_b_beta"])
    PmagSpecRec["specimen_int_mad"] = '%7.1f' % (pars["specimen_int_mad"])
    PmagSpecRec["specimen_dec"] = '%7.1f' % (pars["specimen_dec"])
    PmagSpecRec["specimen_inc"] = '%7.1f' % (pars["specimen_inc"])
    PmagSpecRec["specimen_int_dang"] = '%7.1f ' % (pars["specimen_int_dang"])
    PmagSpecRec["specimen_drats"] = '%7.1f ' % (pars["specimen_drats"])
    PmagSpecRec["specimen_int_ptrm_n"] = '%i ' % (pars["specimen_int_ptrm_n"])
    PmagSpecRec["specimen_rsc"] = '%6.4f ' % (pars["specimen_rsc"])
    PmagSpecRec["specimen_md"] = '%i ' % (int(pars["specimen_md"]))
    PmagSpecRec["specimen_b_sigma"] = '%5.3f ' % (pars["specimen_b_sigma"])
    if 'specimen_scat' in list(pars.keys()):
        PmagSpecRec['specimen_scat'] = pars['specimen_scat']
    if 'specimen_gmax' in list(pars.keys()):
        PmagSpecRec['specimen_gmax'] = '%5.3f' % (pars['specimen_gmax'])
    if 'specimen_frac' in list(pars.keys()):
        PmagSpecRec['specimen_frac'] = '%5.3f' % (pars['specimen_frac'])
    # PmagSpecRec["specimen_Z"]='%7.1f'%(pars["specimen_Z"])
  # check score
    #
    kill = grade(PmagSpecRec, accept, 'specimen_int')
    Grade = ""
    if len(kill) == 0:
        Grade = 'A'
    else:
        Grade = 'F'
    pars["specimen_grade"] = Grade
    if verbose == 0:
        return pars, kill
    diffcum = 0
    if pars['measurement_step_unit'] == 'K':
        outstr = "specimen     Tmin  Tmax  N  lab_field  B_anc  b  q  f(coe)  Fvds  beta  MAD  Dang  Drats  Nptrm  Grade  R  MD%  sigma  Gamma_max \n"
        pars_out = (s, (pars["measurement_step_min"] - 273), (pars["measurement_step_max"] - 273), (pars["specimen_int_n"]), 1e6 * (pars["specimen_lab_field_dc"]), 1e6 * (pars["specimen_int"]), pars["specimen_b"], pars["specimen_q"], pars["specimen_f"], pars["specimen_fvds"],
                    pars["specimen_b_beta"], pars["specimen_int_mad"], pars["specimen_int_dang"], pars["specimen_drats"], pars["specimen_int_ptrm_n"], pars["specimen_grade"], np.sqrt(pars["specimen_rsc"]), int(pars["specimen_md"]), pars["specimen_b_sigma"], pars['specimen_gamma'])
        outstring = '%s %4.0f %4.0f %i %4.1f %4.1f %5.3f %5.1f %5.3f %5.3f %5.3f  %7.1f %7.1f %7.1f %s %s %6.3f %i %5.3f %7.1f' % pars_out + '\n'
    elif pars['measurement_step_unit'] == 'J':
        outstr = "specimen     Wmin  Wmax  N  lab_field  B_anc  b  q  f(coe)  Fvds  beta  MAD  Dang  Drats  Nptrm  Grade  R  MD%  sigma  ThetaMax DeltaMax GammaMax\n"
        pars_out = (s, (pars["measurement_step_min"]), (pars["measurement_step_max"]), (pars["specimen_int_n"]), 1e6 * (pars["specimen_lab_field_dc"]), 1e6 * (pars["specimen_int"]), pars["specimen_b"], pars["specimen_q"], pars["specimen_f"], pars["specimen_fvds"], pars["specimen_b_beta"],
                    pars["specimen_int_mad"], pars["specimen_int_dang"], pars["specimen_drats"], pars["specimen_int_ptrm_n"], pars["specimen_grade"], np.sqrt(pars["specimen_rsc"]), int(pars["specimen_md"]), pars["specimen_b_sigma"], pars["specimen_theta"], pars["specimen_delta"], pars["specimen_gamma"])
        outstring = '%s %4.0f %4.0f %i %4.1f %4.1f %5.3f %5.1f %5.3f %5.3f %5.3f  %7.1f %7.1f %7.1f %s %s %6.3f %i %5.3f %7.1f %7.1f %7.1f' % pars_out + '\n'
    if pars["specimen_grade"] != "A":
        print('\n killed by:')
        for k in kill:
            print(k, ':, criterion set to: ',
                  accept[k], ', specimen value: ', pars[k])
        print('\n')
    print(outstr)
    print(outstring)
    return pars, kill


def doflip(dec, inc):
    """
    Flips upper hemisphere data to lower hemisphere.
    
    Parameters
    ----------
    dec : float
        declination
    inc : float
        inclination
    
    Returns 
    -------
    tuple
        containing the flipped declination and inclination 
        
    Examples
    -------
    >>> pmag.doflip(30,-45)
    (210.0, 45)
    """
    if inc < 0:
        inc = -inc
        dec = (dec + 180.) % 360.
    return dec, inc


def doreverse(dec, inc):
    """
    Calculates the antipode of a direction.
    
    Parameters
    ----------
    dec: float
        declination
    inc: float 
        inclination
        
    Returns 
    -------
    dec: float
        antipode of the declination
    inc: float 
        antipode of the inclination
    
    Examples
    --------
    >>> pmag.doreverse(30,45)
    (210.0, -45)
    """
    inc = -inc
    dec = (dec + 180.) % 360.
    return dec, inc


def doreverse_list(decs, incs):
    """
    Calculates the antipode of list of directions.
    
    Parameters
    ----------
    decs : list of declinations
    incs : list of inclinations
    
    Returns
    -------
    decs_flipped : antipode list of declinations
    incs_flipped : antipode list of inclinations
    
    Examples 
    --------
    >>> pmag.doreverse_list([30,32,70,54],[60,62,0,10])
    ([210.0, 212.0, 250.0, 234.0], [-60, -62, 0, -10])
    """
    incs_flipped = [-i for i in incs]
    decs_flipped = [(dec + 180.) % 360. for dec in decs]
    return decs_flipped, incs_flipped


def doincfish(inc, method='mcfadden_reid'):
    """
    Calculates Fisher mean inclination from inclination-only data.

    Parameters
    ----------
    inc: list of inclination values
    method : str, default 'mcfadden_reid'
        'mcfadden_reid' : the estimator of McFadden and Reid (1982), with
            asymmetric confidence limits after McElhinny and McFadden (2000).
            Its fitness equation can have no solution for steep, scattered
            data, in which case an absolute-minimum fallback is used and a
            warning is printed.
        'arason_levi' : the maximum likelihood estimator of Arason and Levi
            (2010, doi:10.1111/j.1365-246X.2010.04671.x), which is robust for
            steep data. The angular standard deviation and alpha95 follow
            their eqs 22 and 23; the implementation reproduces the numerical
            example of their Table 2 (Im = 71.85, kappa = 32.45,
            alpha95 = 9.17). A maximum at inclination 90 indicates that a
            unique solution does not exist for the data (their Section 7);
            the profile-likelihood limits then bound the plausible range.

    Returns
    -------
    dict
        'n' : number of inclination values supplied
        'ginc' : gaussian mean of inclinations
        'inc' : estimated Fisher mean
        'r' : estimated Fisher R value
        'k' : estimated Fisher kappa
        'alpha95': estimated confidence limit
        'upper_confidence_limit' : estimated upper confidence limit of inclination
        'lower_confidence_limit' : estimated lower confidence limit of inclination
        'csd' : estimated circular standard deviation
        With method='arason_levi', two additional keys
        'profile_lower_confidence_limit' and 'profile_upper_confidence_limit'
        give a 95% interval on the mean inclination from the profile
        likelihood (the marginal-likelihood style interval recommended by
        Arason and Levi for near-vertical solutions).

    Examples
    --------
    >>> pmag.doincfish([62.4, 61.6, 50.2, 65.2, 53.2, 61.4, 74.0, 60.0, 52.6, 71.8])
    {'n': 10,
     'ginc': 61.239999999999995,
     'inc': 62.18,
     'r': 9.828974184785405,
     'k': 52.623634558953846,
     'upper_confidence_limit': 66.49823541535572,
     'lower_confidence_limit': 55.9733682324565,
     'alpha95': 5.2624335914496125,
     'csd': 11.165922232016465}
    """

    if method == 'arason_levi':
        return _doincfish_arason_levi(inc)
    if method != 'mcfadden_reid':
        raise ValueError("method must be 'mcfadden_reid' or 'arason_levi'")
    abinc = []
    for i in inc:
        abinc.append(abs(i))
    MI, std = gausspars(abinc)  # get mean inc and standard deviation
    fpars = {}
    N = len(inc)  # number of data
    fpars['n'] = N
    fpars['ginc'] = MI
    inc = np.array(inc)
    coinc = np.deg2rad(90. - np.abs(inc))  # sum over all incs (but take only positive inc)
    SCOi = np.cos(coinc).sum()
    SSOi = np.sin(coinc).sum()
    min_misfit,min_curvature = np.inf,0.
    Oo = np.deg2rad(np.arange(0,90,0.01))
    t1 = N*np.cos(Oo)
    t2 = (np.sin(Oo)**2. - np.cos(Oo)**2.) * SCOi
    t3 = 2. * np.sin(Oo) * np.cos(Oo) * SSOi
    misfit = t1+t2-t3
    idx_zeros = np.argwhere(np.diff(np.sign(misfit)))
    if len(idx_zeros)==0:
        idx_zeros = np.argmin(abs(misfit))
        print("No zeros found to fitness function of McFadden and Reid 1982, returning absolute minimum which is at %.3f instead.\nThis likely indicates that your inclinations are too steep for this method; consider doincfish(inc, method='arason_levi')."%misfit[idx_zeros])
    # roots as a flat array: ravel handles both argwhere's (m, 1) output and
    # the scalar index assigned by the no-zero fallback
    ML_zeros = np.ravel(Oo[idx_zeros])
    ML_matrix = (np.ones([len(coinc), 1]) @ ML_zeros.reshape(1, ML_zeros.size)).T
    # second derivative U of McFadden and Reid (1982, eq. 19a): negative only
    # at the true likelihood maximum, positive at the spurious roots
    U = 0.5 * N * ((1 / (np.sin(ML_zeros) ** 2)) - (
                np.cos(ML_matrix - coinc).sum(axis=1) / (N - np.cos(ML_matrix - coinc).sum(axis=1))))
    i_root = np.argmin(U)
    if U[i_root] > 0:
        print("Warning: no root of the McFadden and Reid 1982 fitness "
              "function has negative curvature (their eq. 19a), so the "
              "returned inclination is not a likelihood maximum; consider "
              "doincfish(inc, method='arason_levi').")
    Oo = ML_zeros[i_root]
    C = np.cos(Oo-coinc).sum()
    S = np.sin(Oo-coinc).sum()
    k = (N - 1.) / (2. * (N - C))
    Imle = 90. - np.rad2deg(Oo)
    fpars["inc"] = Imle
    fpars["r"], R = (2. * C - N), (2 * C - N)
    fpars["k"] = k
    f = fcalc(2, N - 1)  # the 'g' of MM2000
    a95 = np.rad2deg(np.arccos(1. - (0.5) * (S / C) ** 2 - (f * (N - C)) / (C * (N - 1))))
    # calculating the upper and lower confidence intervals
    lower_confidence_limit = Imle + (180 * S) / (np.pi * C) - a95
    upper_confidence_limit = Imle + (180 * S) / (np.pi * C) + a95
    csd = 81. / np.sqrt(k)

    # the upper and lower confidence intervals as values
    fpars["upper_confidence_limit"] = upper_confidence_limit
    fpars["lower_confidence_limit"] = lower_confidence_limit
    fpars["alpha95"] = a95
    fpars["csd"] = csd
    return fpars


def _doincfish_arason_levi(inc):
    """
    Maximum likelihood mean inclination for inclination-only data, called by
    doincfish(inc, method='arason_levi').

    Follows Arason and Levi (2010), doi:10.1111/j.1365-246X.2010.04671.x:
    with declinations unknown, each inclination is described by the marginal
    Fisher likelihood (their eq. 2), and the mean inclination and precision
    parameter are found by maximizing the joint log-likelihood (their eq. 5)
    numerically over a grid refined by golden-section search. The angular
    standard deviation and alpha95 follow their eqs 22 and 23. Profile
    likelihood confidence limits (chi-squared, one degree of freedom) are
    also returned: for near-vertical solutions, where a unique maximum does
    not exist (their Section 7), they bound the plausible inclination range
    in the spirit of the marginal-likelihood interval of Enkin and Watson
    (1996) that Arason and Levi recommend.

    Validated against the numerical example of Arason and Levi (2010,
    Table 2): the nine Icelandic lava-flow inclinations of Fisher (1953)
    give Im = 71.85, kappa = 32.45, alpha95 = 9.17.
    """
    from scipy.special import ive
    from scipy.optimize import minimize_scalar

    inc = np.abs(np.array(inc, dtype=np.float64))
    n = inc.size
    cotheta = np.deg2rad(90. - inc)  # co-inclinations of the data

    def loglike(theta0, logk):
        """Marginal Fisher log-likelihood at mean co-inclination theta0."""
        k = np.exp(logk)
        x = k * np.sin(cotheta) * np.sin(theta0)
        log_bessel = np.log(ive(0, x)) + np.abs(x)
        log_norm = np.log(k) - (k + np.log1p(-np.exp(-2. * k)))
        return np.sum(log_norm + k * np.cos(cotheta) * np.cos(theta0)
                      + log_bessel)

    def profile(theta0):
        """Log-likelihood maximized over kappa at fixed mean co-inclination."""
        best = minimize_scalar(lambda logk: -loglike(theta0, logk),
                               bounds=(-3., 12.), method='bounded')
        return -best.fun, best.x

    # coarse grid over the mean co-inclination, refined by golden section
    thetas = np.deg2rad(np.arange(0., 90.5, 0.5))
    profiles = np.array([profile(t)[0] for t in thetas])
    i_best = int(np.argmax(profiles))
    lo = thetas[max(0, i_best - 1)]
    hi = thetas[min(thetas.size - 1, i_best + 1)]
    refine = minimize_scalar(lambda t: -profile(t)[0], bounds=(lo, hi),
                             method='bounded')
    theta_ml = refine.x
    ll_max, logk_ml = profile(theta_ml)

    # 95% profile-likelihood interval: 2*(ll_max - ll) <= chi2_95(1) = 3.841
    threshold = ll_max - 0.5 * 3.841
    above = profiles >= threshold
    if above.any():
        # outermost grid points inside the interval, with the threshold
        # crossings interpolated linearly between the bracketing grid points
        i_lo = int(np.argmax(above))
        i_hi = int(above.size - 1 - np.argmax(above[::-1]))
        theta_lo = thetas[i_lo]
        if i_lo > 0:
            frac = ((profiles[i_lo] - threshold)
                    / (profiles[i_lo] - profiles[i_lo - 1]))
            theta_lo = thetas[i_lo] - frac * (thetas[i_lo] - thetas[i_lo - 1])
        theta_hi = thetas[i_hi]
        if i_hi < thetas.size - 1:
            frac = ((profiles[i_hi] - threshold)
                    / (profiles[i_hi] - profiles[i_hi + 1]))
            theta_hi = thetas[i_hi] + frac * (thetas[i_hi + 1] - thetas[i_hi])
        profile_upper = 90. - np.rad2deg(theta_lo)
        profile_lower = 90. - np.rad2deg(theta_hi)
    else:
        profile_upper = profile_lower = 90. - np.rad2deg(theta_ml)

    inc_ml = 90. - np.rad2deg(theta_ml)
    k = float(np.exp(logk_ml))

    # angular standard deviation and alpha95, Arason & Levi (2010) eqs 22, 23
    cos_t63 = 1. + np.log(1. - 0.63 * (1. - np.exp(-2. * k))) / k
    csd = np.rad2deg(np.arccos(np.clip(cos_t63, -1., 1.)))
    cos_a95 = 1. - ((n - 1.) / (n * (k - 1.) + 1.)) * (20.**(1. / (n - 1.)) - 1.)
    a95 = np.rad2deg(np.arccos(np.clip(cos_a95, -1., 1.)))

    if logk_ml > 11.9:
        print("Arason & Levi kappa estimate is at the upper search bound "
              "(~1.6e5): the inclinations are nearly identical and kappa "
              "is effectively unconstrained from above.")
    if inc_ml > 89.99:
        print("Arason & Levi maximum is at the vertical: a unique solution "
              "does not exist for these data (their Section 7); the true "
              "inclination is probably steep and kappa is likely a lower "
              "limit. Use the profile confidence limits.")

    fpars = {'n': n,
             'ginc': inc.mean(),
             'inc': inc_ml,
             'r': n - (n - 1.) / k,
             'k': k,
             'alpha95': a95,
             'csd': csd,
             'upper_confidence_limit': min(90., inc_ml + a95),
             'lower_confidence_limit': inc_ml - a95,
             'profile_lower_confidence_limit': profile_lower,
             'profile_upper_confidence_limit': profile_upper}
    return fpars


def dokent(data, NN, distribution_95=False):
    """
    Gets Kent parameters for data.
    
    Parameters
    ----------
    data :  nested pairs of [Dec,Inc]
    NN  : normalization
        Number of data for Kent ellipse
        NN is 1 for Kent ellipses of bootstrapped mean directions
    distribution_95 : the default behavior (distribution_95=False) is for
        the function to return the confidence region for the mean direction.
        if distribution_95=True what instead will be returned is the parameters
        associated with the region containing 95% of the directions.

    Returns
    -------
    kpars dictionary keys
        dec : mean declination
        inc : mean inclination
        n : number of datapoints
        Zeta : major ellipse
        Zdec : declination of major ellipse axis
        Zinc : inclination of major ellipse axis
        Eta : minor ellipse
        Edec : declination of minor ellipse axis
        Einc : inclination of minor ellipse axis
    """
    X, kpars = [], {}
    N = len(data)
    if N < 2:
        return kpars
#
#  get fisher mean and convert to co-inclination (theta)/dec (phi) in radians
#
    fpars = fisher_mean(data)
    pbar = fpars["dec"] * np.pi / 180.
    tbar = (90. - fpars["inc"]) * np.pi / 180.
#
#   initialize matrices
#
    H = [[0., 0., 0.], [0., 0., 0.], [0., 0., 0.]]
    w = [[0., 0., 0.], [0., 0., 0.], [0., 0., 0.]]
    b = [[0., 0., 0.], [0., 0., 0.], [0., 0., 0.]]
    gam = [[0., 0., 0.], [0., 0., 0.], [0., 0., 0.]]
    xg = []
#
#  set up rotation matrix H
#
    H = [[np.cos(tbar) * np.cos(pbar), -np.sin(pbar), np.sin(tbar) * np.cos(pbar)], [np.cos(tbar)
                                                                                     * np.sin(pbar), np.cos(pbar), np.sin(pbar) * np.sin(tbar)], [-np.sin(tbar), 0., np.cos(tbar)]]
#
#  get cartesian coordinates of data
#
    for rec in data:
        X.append(dir2cart([rec[0], rec[1], 1.]))
#
#   put in T matrix
#
    T = Tmatrix(X)
    for i in range(3):
        for j in range(3):
            T[i][j] = T[i][j] / float(NN)
#
# compute B=H'TH
#
    for i in range(3):
        for j in range(3):
            for k in range(3):
                w[i][j] += T[i][k] * H[k][j]
    for i in range(3):
        for j in range(3):
            for k in range(3):
                b[i][j] += H[k][i] * w[k][j]

# get the upper 2x2 matrix of B as BL
    BL = np.array(b)[np.ix_([0,1],[0,1])]
# compute the eigenvalues of BL
    BL_ei = np.linalg.eig(BL)[0]
#
# choose a rotation w about North pole to diagonalize upper part of B
#
    psi = 0.5 * np.arctan(2. * b[0][1] / (b[0][0] - b[1][1]))
    w = [[np.cos(psi), -np.sin(psi), 0],
         [np.sin(psi), np.cos(psi), 0], [0., 0., 1.]]
    for i in range(3):
        for j in range(3):
            gamtmp = 0.
            for k in range(3):
                gamtmp += H[i][k] * w[k][j]
            gam[i][j] = gamtmp
    for i in range(N):
        xg.append([0., 0., 0.])
        for k in range(3):
            xgtmp = 0.
            for j in range(3):
                xgtmp += gam[j][k] * X[i][j]
            xg[i][k] = xgtmp
# compute asymptotic ellipse parameters
#
    xmu, sigma1, sigma2 = 0., 0., 0.
    for i in range(N):
        xmu += xg[i][2]
        sigma1 = sigma1 + xg[i][0]**2
        sigma2 = sigma2 + xg[i][1]**2
    xmu = xmu / float(N)
    sigma1 = sigma1/float(N)
    sigma2 = sigma2/float(N)
    
    if not distribution_95:
        g = -2.0 * np.log(0.05) / (float(NN) * xmu**2)
    if distribution_95:
        g = -2.0 * np.log(0.05) / (xmu**2)
    
    if np.sqrt(sigma1 * g) < 1:
        eta = np.arcsin(np.sqrt(sigma1 * g))
    if np.sqrt(sigma2 * g) < 1:
        zeta = np.arcsin(np.sqrt(sigma2 * g))
    if np.sqrt(sigma1 * g) >= 1.:
        eta = np.pi/2.0
    if np.sqrt(sigma2 * g) >= 1.:
        zeta = np.pi/2.0
#
#  convert Kent parameters to directions,angles
#
    kpars["dec"] = fpars["dec"]
    kpars["inc"] = fpars["inc"]
    kpars["n"] = NN
    if eta > zeta:
        eta, zeta = zeta, eta
        EDir = cart2dir([gam[0][1], gam[1][1], gam[2][1]])
        ZDir = cart2dir([gam[0][0], gam[1][0], gam[2][0]])
    else:
        ZDir = cart2dir([gam[0][1], gam[1][1], gam[2][1]])
        EDir = cart2dir([gam[0][0], gam[1][0], gam[2][0]])
    kpars["Zdec"] = ZDir[0]
    kpars["Zinc"] = ZDir[1]
    kpars["Edec"] = EDir[0]
    kpars["Einc"] = EDir[1]
    if kpars["Zinc"] < 0:
        kpars["Zinc"] = -kpars["Zinc"]
        kpars["Zdec"] = (kpars["Zdec"] + 180.) % 360.
    if kpars["Einc"] < 0:
        kpars["Einc"] = -kpars["Einc"]
        kpars["Edec"] = (kpars["Edec"] + 180.) % 360.
    kpars["Zeta"] = zeta * 180. / np.pi
    kpars["Eta"] = eta * 180. / np.pi
    kpars['R1'] = fpars['r']/N        
    kpars['R2'] = abs(BL_ei[0]-BL_ei[1])
    return kpars


def doprinc(data):
    """
    Gets principal components from data in form of a list of [dec,inc,int] data.

    Parameters
    ----------
    data : nested list of dec, inc and optionally intensity vectors

    Returns
    -------
    ppars : dictionary with the principal components
        dec : principal direction declination
        inc : principal direction inclination
        V2dec : intermediate eigenvector declination
        V2inc : intermediate eigenvector inclination
        V3dec : minor eigenvector declination
        V3inc : minor eigenvector inclination
        tau1 : major eigenvalue
        tau2 : intermediate eigenvalue
        tau3 : minor eigenvalue
        N  : number of points
    """
    ppars = {}
    rad = np.pi/180.
    X = dir2cart(data)
    # for rec in data:
    #    dir=[]
    #    for c in rec: dir.append(c)
    #    cart= (dir2cart(dir))
    #    X.append(cart)
#   put in T matrix
#
    T = np.array(Tmatrix(X))
#
#   get sorted evals/evects
#
    t, V = tauV(T)
    Pdir = cart2dir(V[0])
    #ppars['Edir'] = cart2dir(V[1])  # elongation direction - this is V2dec!
    dec, inc = doflip(Pdir[0], Pdir[1])
    ppars['dec'] = dec
    ppars['inc'] = inc
    ppars['N'] = len(data)
    ppars['tau1'] = t[0]
    ppars['tau2'] = t[1]
    ppars['tau3'] = t[2]
    Pdir = cart2dir(V[1])
    dec, inc = doflip(Pdir[0], Pdir[1])
    ppars['V2dec'] = dec
    ppars['V2inc'] = inc
    Pdir = cart2dir(V[2])
    dec, inc = doflip(Pdir[0], Pdir[1])
    ppars['V3dec'] = dec
    ppars['V3inc'] = inc
    return ppars


def pt_rot(EP, Lats, Lons):
    """
    Rotates points on a globe by an Euler pole rotation using method of
    Cox and Hart 1986, box 7-3.

    Parameters
    ----------
    EP : Euler pole list [lat,lon,angle] specifying the location of the pole;
    the angle is for a counterclockwise rotation about the pole
    Lats : list of latitudes of points to be rotated
    Lons : list of longitudes of points to be rotated

    Returns
    -------
    RLats : list of rotated latitudes
    RLons : list of rotated longitudes
    """
# gets user input of Rotation pole lat,long, omega for plate and converts
# to radians
    E = dir2cart([EP[1], EP[0], 1.])  # EP is pole lat,lon omega
    omega = np.radians(EP[2])  # convert to radians
    RLats, RLons = [], []
    for k in range(len(Lats)):
        if Lats[k] <= 90.:  # peel off delimiters
            # converts to rotation pole to cartesian coordinates
            A = dir2cart([Lons[k], Lats[k], 1.])
# defines cartesian coordinates of the pole A
            R = [[0., 0., 0.], [0., 0., 0.], [0., 0., 0.]]
            R[0][0] = E[0] * E[0] * (1 - np.cos(omega)) + np.cos(omega)
            R[0][1] = E[0] * E[1] * (1 - np.cos(omega)) - E[2] * np.sin(omega)
            R[0][2] = E[0] * E[2] * (1 - np.cos(omega)) + E[1] * np.sin(omega)
            R[1][0] = E[1] * E[0] * (1 - np.cos(omega)) + E[2] * np.sin(omega)
            R[1][1] = E[1] * E[1] * (1 - np.cos(omega)) + np.cos(omega)
            R[1][2] = E[1] * E[2] * (1 - np.cos(omega)) - E[0] * np.sin(omega)
            R[2][0] = E[2] * E[0] * (1 - np.cos(omega)) - E[1] * np.sin(omega)
            R[2][1] = E[2] * E[1] * (1 - np.cos(omega)) + E[0] * np.sin(omega)
            R[2][2] = E[2] * E[2] * (1 - np.cos(omega)) + np.cos(omega)
# sets up rotation matrix
            Ap = [0, 0, 0]
            for i in range(3):
                for j in range(3):
                    Ap[i] += R[i][j] * A[j]
# does the rotation
            Prot = cart2dir(Ap)
            RLats.append(Prot[1])
            RLons.append(Prot[0])
        else:  # preserve delimiters
            RLats.append(Lats[k])
            RLons.append(Lons[k])
    return RLats, RLons


def fshdev(k, random_seed=None):
    """
    Generate a random draw from a Fisher distribution with mean declination
    of 0 and inclination of 90 with a specified kappa.

    Parameters
    ----------
    k : single number or an array of values
        kappa (precision parameter) of the distribution
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    dec, inc : declination and inclination of random Fisher distribution draw
               if k is an array, dec, inc are returned as arrays, otherwise, single values

    Examples
    --------
    >>> pmag.fshdev(8)
    (334.3434290469283, 61.06963783415771)
    """
    rng = _resolve_rng(random_seed)
    k = np.array(k)
    if len(k.shape) != 0:
        n = k.shape[0]
    else:
        n = 1
    R1 = rng.random(size=n)
    R2 = rng.random(size=n)
    L = np.exp(-2 * k)
    a = R1 * (1 - L) + L
    fac = np.sqrt(-np.log(a)/(2 * k))
    inc = 90. - np.degrees(2 * np.arcsin(fac))
    dec = np.degrees(2 * np.pi * R2)
    if n == 1:
        return dec[0], inc[0]  # preserve backward compatibility
    else:
        return dec, inc

def kentdev(kappa, beta, n=1000, random_seed=None):
    """
    Generate a random draw from a Kent distribution with mean declination
    of 0 and inclination of 90, elongated along -90 to 90 longitude
    with a specified kappa and beta.

    Parameters
    ----------
    kappa : kappa (precision parameter) of the distribution
    beta : beta ellipticity of the contours of equal probability of the distribution
    n : number of samples to redraw
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    dec, inc : declination and inclination of random Kent distribution draw

    Examples
    --------
    >>> pmag.kentdev(30,0.2,3)
    ([249.6338265814872, 243.60784772662754, 273.37935292238103],
     [74.05222965175194, 80.43784483273899, 82.34979130960458])
    """
    rng = _resolve_rng(random_seed)

    # initialize dec, inc lists to be reported
    decs = []
    incs = []
    
    # Normalization constant given kappa and beta
    normalization = np.log(2*np.pi)+kappa-np.log(np.sqrt((kappa-2*beta)*(kappa+2*beta)))

    # Variables for the sampler
    a = 4*(kappa-2*beta)
    b = 4*(kappa+2*beta)
    gamma = (b-a)/2

    if(b>0):
        c2 = 0.5*b/(b-gamma)
    else:
        c2 = 0

    lam1 = np.sqrt(a+2*np.sqrt(gamma))
    lam2 = np.sqrt(b)
    
    # effective samples
    N=0
    
    while N<n:
        v1=rng.random()
        v2=rng.random()
        u1=rng.random()
        u2=rng.random()

        try:
            x1 = -np.log(1-v1*(1-np.exp(-lam1)))/lam1
        except:
            x1 = v1

        try:
            x2 = -np.log(1-v2*(1-np.exp(-lam2)))/lam2
        except:
            x2=v2

        if (x1*x1+x2*x2)>1:
            continue

        ratio1 = np.exp(-0.5*(a*x1*x1+gamma*x1*x1*x1*x1)-1+lam1*x1)

        if u1 > ratio1:
            continue

        ratio2 = np.exp(-0.5*(b*x2*x2-gamma*x2*x2*x2*x2)-c2+lam2*x2)

        if u2 > ratio2:
            continue
        
        sign1 = [-1 if rng.random()-0.5 < 0 else 1][0]
        sign2 = [-1 if rng.random()-0.5 < 0 else 1][0]

        x1=x1*sign1
        x2=x2*sign2

        theta=np.arccos(1-2*(x1*x1+x2*x2))
        phi=np.arctan2(x2, x1)
        ct=np.cos(theta)
        st=np.sin(theta)
        cp=np.cos(phi)
        sp=np.sin(phi)
        x=ct
        y=st*cp
        z=st*sp
    
        d,i,_ = cart2dir([x,y,z])
        drot, irot = dodirot(d, i, 0, 0)
        
        decs.append(drot)
        incs.append(irot)
        N = N + 1
    return decs, incs

def lowes(data):
    """
    Gets Lowe's power spectrum from gauss coefficients.

    Parameters
    ----------
    data : nested list of [[l,m,g,h],...] as from pmag.unpack()

    Returns
    -------
    Ls : list of degrees l
    Rs : power at degree l
    """
    lmax = data[-1][0]
    Ls = list(range(1, lmax+1))
    Rs = []
    recno = 0
    for l in Ls:
        pow = 0
        for m in range(0, l + 1):
            pow += (l + 1) * ((1e-3 * data[recno][2])
                              ** 2 + (1e-3 * data[recno][3])**2)
            recno += 1
        Rs.append(pow)
    return Ls, Rs


def magnetic_lat(inc):
    """
    Calculates the magnetic latitude from inclination.
    
    Parameters
    ----------
    inc : single float or array 
        inclination value(s)
    
    Returns
    -------
    paleo_lat : single float or array
        magnetic latitude from the given inclination(s) 
    
    Examples 
    --------
    >>> pmag.magnetic_lat(35)
    19.29534273533122
    
    >>> pmag.magnetic_lat([35,60,20])
    array([19.29534273533122 , 40.8933946491309  , 10.314104815618196])
    """
    paleo_lat = np.degrees(np.arctan(0.5 * np.tan(np.radians(inc))))
    return paleo_lat


def check_F(AniSpec):
    """
    Hext's F test of a specimen's anisotropy tensor, deciding whether
    doaniscorr corrects for it.

    F = 0.4 sum((tau_i - tau_bar)**2) / sigma**2 against F(5, nf), with
    nf = n - 6 for AMS and 3n - 6 for a remanence; for a remanence tensor
    sigma is multiplied by the design factor of aniso_hext_sigma_factor
    (9 and 15 positions), as in aniso_specimen_hext.

    Parameters
    ----------
    AniSpec : dict with anisotropy_s1 ... anisotropy_s6, anisotropy_type and,
        for the test, anisotropy_sigma and anisotropy_n

    Returns
    -------
    chi, chi_inv : the tensor and its inverse when the test is passed (or not
        made, for want of sigma); the identity twice when it is not passed
    """
    s = np.zeros(6)
    s[0] = float(AniSpec["anisotropy_s1"])
    s[1] = float(AniSpec["anisotropy_s2"])
    s[2] = float(AniSpec["anisotropy_s3"])
    s[3] = float(AniSpec["anisotropy_s4"])
    s[4] = float(AniSpec["anisotropy_s5"])
    s[5] = float(AniSpec["anisotropy_s6"])
    if 'anisotropy_sigma' in list(AniSpec.keys()) and 'anisotropy_n' in list(AniSpec.keys()):
        if AniSpec['anisotropy_type'] == 'AMS':
            nf = int(AniSpec["anisotropy_n"]) - 6
        else:
            nf = 3 * int(AniSpec["anisotropy_n"]) - 6
        sigma = float(AniSpec["anisotropy_sigma"]) * aniso_hext_sigma_factor(AniSpec['anisotropy_type'],
                                                                             int(AniSpec["anisotropy_n"]))
        F = 0.4 * deviatoric_sum_of_squares(s) / (sigma**2)
        Fcrit = fcalc(5, nf)
        if F > Fcrit:  # anisotropic
            chi = np.array(
                [[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])
            chi_inv = linalg.inv(chi)
            # trace=chi_inv[0][0]+chi_inv[1][1]+chi_inv[2][2] # don't normalize twice
            # chi_inv=3.*chi_inv/trace
        else:  # isotropic
            # make anisotropy tensor identity tensor
            chi_inv = np.array([[1., 0, 0], [0, 1., 0], [0, 0, 1.]])
            chi = chi_inv
    else:  # no sigma key available - just do the correction
        print('WARNING: NO FTEST ON ANISOTROPY PERFORMED BECAUSE OF MISSING SIGMA - DOING CORRECTION ANYWAY')
        chi = np.array(
            [[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])
        chi_inv = linalg.inv(chi)
    return chi, chi_inv



#: field directions (declination, inclination in specimen coordinates) of the standard
#: remanence anisotropy schemes, in the order they are measured
ANISO_POSITIONS = {
    6: [(0., 0.), (90., 0.), (0., 90.), (180., 0.), (270., 0.), (0., -90.)],
    9: [(315., 0.), (225., 0.), (180., 0.), (90., -45.), (270., -45.), (270., 0.),
        (180., 45.), (180., -45.), (0., -90.)],
    15: [(315., 0.), (225., 0.), (180., 0.), (135., 0.), (45., 0.), (90., -45.), (270., -45.),
         (270., 0.), (270., 45.), (90., 45.), (180., 45.), (180., -45.), (0., -90.), (0., -45.),
         (0., 45.)],
}


def aniso_design(directions):
    """
    Design matrix of a remanence anisotropy experiment (ATRM, AARM, AIRM).

    A unit field along the direction of position i gives the moment
    M_i = chi H_i, with chi the symmetric tensor of elements s1..s6
    (s11, s22, s33, s12, s23, s13). Each position contributes three rows to the
    design matrix A, and the least-squares tensor of the measured components K
    (in the order of the positions) is B K, with B = (A^T A)^-1 A^T.

    Parameters
    ----------
    directions : the declination and inclination of the field in each position,
        in specimen coordinates, as an (n, 2) array; or 6, 9 or 15 for the
        standard schemes of ANISO_POSITIONS

    Returns
    -------
    A : (3n, 6) design matrix
    B : (6, 3n) least-squares inverse
    H : (n, 3) unit field vectors

    Raises
    ------
    ValueError : with fewer than six positions, or positions that do not
        determine all six elements (e.g. all in one plane)
    """
    if np.ndim(directions) == 0:
        directions = ANISO_POSITIONS[int(directions)]
    directions = np.asarray(directions, dtype=float)
    n = len(directions)
    if n < 6:
        raise ValueError('a tensor has six elements: {} field positions cannot determine it'.format(n))
    H = np.array([dir2cart([dec, inc, 1.]) for dec, inc in directions], dtype=float)
    A = np.zeros((3 * n, 6))
    for i, (a, b, c) in enumerate(H):
        A[3 * i] = [a, 0, 0, b, 0, c]
        A[3 * i + 1] = [0, b, 0, a, c, 0]
        A[3 * i + 2] = [0, 0, c, 0, b, a]
    if np.linalg.matrix_rank(A) < 6:
        raise ValueError('the field positions do not determine all six tensor elements')
    B = np.linalg.inv(A.T @ A) @ A.T
    return A, B, H


def fit_aniso_tensor(moments, directions):
    """
    Best-fit remanence anisotropy tensor of moments acquired in unit fields.

    The tensor is normalized to a trace of 1, and sigma is the standard
    deviation of the normalized fit, sqrt(sum of squared residuals / nf) with
    nf = 3n - 6 (Hext, 1963), the sigma that dohext takes.

    Parameters
    ----------
    moments : the Cartesian moment acquired in each position, baseline removed,
        as an (n, 3) array or the 3n components in order
    directions : field directions as aniso_design takes them: an (n, 2) array
        of declination, inclination, or 6, 9 or 15 for a standard scheme

    Returns
    -------
    dict with
        s : the six elements s1..s6, normalized to a trace of 1
        trace : the trace of the unnormalized tensor, in the units of moments
        sigma : the standard deviation of the fit (NaN when nf is 0)
        nf : degrees of freedom, 3n - 6
        n_positions : n

    Raises
    ------
    ValueError : when the number of moments does not match the positions, the
        positions do not determine the tensor, or the trace is zero
    """
    A, B, H = aniso_design(directions)
    K = np.asarray(moments, dtype=float).reshape(-1)
    if len(K) != A.shape[0]:
        raise ValueError('{} moment components for {} field positions'.format(len(K), len(H)))
    raw = B @ K
    trace = float(raw[0] + raw[1] + raw[2])
    if trace == 0:
        raise ValueError('the fitted tensor has a trace of zero')
    s = raw / trace
    nf = 3 * len(H) - 6
    residual = K / trace - A @ s
    sigma = float(np.sqrt(np.sum(residual ** 2) / nf)) if nf > 0 else np.nan
    return {'s': s, 'trace': trace, 'sigma': sigma, 'nf': nf, 'n_positions': len(H)}


def susceptibility_design(directions):
    """
    Design matrix of a susceptibility anisotropy (AMS) experiment.

    The susceptibility measured along a unit direction h is the scalar
    k = h^T chi h, so each position contributes one row
    [h1^2, h2^2, h3^2, 2 h1 h2, 2 h2 h3, 2 h1 h3] over the six elements
    s1..s6 (s11, s22, s33, s12, s23, s13), Jelinek's design. design(15) is
    this matrix for the fifteen positions of ANISO_POSITIONS[15].

    Parameters
    ----------
    directions : the declination and inclination of each measurement
        direction, in specimen coordinates, as an (n, 2) array; or 15 for the
        fifteen-position scheme of ANISO_POSITIONS

    Returns
    -------
    A : (n, 6) design matrix
    B : (6, n) least-squares inverse
    H : (n, 3) unit measurement directions

    Raises
    ------
    ValueError : with fewer than six positions, or positions that do not
        determine all six elements
    """
    if np.ndim(directions) == 0:
        directions = ANISO_POSITIONS[int(directions)]
    directions = np.asarray(directions, dtype=float)
    n = len(directions)
    if n < 6:
        raise ValueError('a tensor has six elements: {} measurement positions cannot determine it'.format(n))
    H = np.array([dir2cart([dec, inc, 1.]) for dec, inc in directions], dtype=float)
    A = np.column_stack([H[:, 0] ** 2, H[:, 1] ** 2, H[:, 2] ** 2,
                         2 * H[:, 0] * H[:, 1], 2 * H[:, 1] * H[:, 2], 2 * H[:, 0] * H[:, 2]])
    if np.linalg.matrix_rank(A) < 6:
        raise ValueError('the measurement positions do not determine all six tensor elements')
    B = np.linalg.inv(A.T @ A) @ A.T
    return A, B, H


def fit_susceptibility_tensor(chi, directions):
    """
    Best-fit susceptibility anisotropy tensor of susceptibilities measured
    along known directions (the generalization of dok15_s to any positions).

    The tensor is normalized by the absolute value of its trace (a trace of
    1, or of -1 for a diamagnetic specimen, whose tensor keeps its sign), and
    sigma is the standard deviation of the normalized fit, sqrt(sum of
    squared residuals / nf) with nf = n - 6, one scalar per position. For the
    fifteen positions of ANISO_POSITIONS[15] this is dok15_s: s is its sbar,
    sigma its sigma and trace / 3 its bulk susceptibility.

    Parameters
    ----------
    chi : the n susceptibilities
    directions : measurement directions as susceptibility_design takes them

    Returns
    -------
    dict with
        s : the six elements s1..s6, normalized by the absolute value of
            the trace (trace 1, or -1 for a negative trace)
        trace : the trace of the unnormalized tensor (three times the bulk
            susceptibility), in the units of chi
        sigma : the standard deviation of the fit (NaN when nf is 0)
        nf : degrees of freedom, n - 6
        n_positions : n

    Raises
    ------
    ValueError : when the number of values does not match the positions, the
        positions do not determine the tensor, or the trace is zero
    """
    A, B, H = susceptibility_design(directions)
    chi = np.asarray(chi, dtype=float).reshape(-1)
    if len(chi) != A.shape[0]:
        raise ValueError('{} susceptibilities for {} measurement positions'.format(len(chi), len(H)))
    raw = B @ chi
    trace = float(raw[0] + raw[1] + raw[2])
    if trace == 0:
        raise ValueError('the fitted tensor has a trace of zero')
    s = raw / abs(trace)
    nf = len(H) - 6
    residual = chi / abs(trace) - A @ s
    sigma = float(np.sqrt(np.sum(residual ** 2) / nf)) if nf > 0 else np.nan
    return {'s': s, 'trace': trace, 'sigma': sigma, 'nf': nf, 'n_positions': len(H)}


#: the method codes of the remanence anisotropy experiments: the experiment,
#: its in-field (acquisition) steps and its zero-field (baseline) steps
ANISO_PROTOCOLS = {
    'AARM': {'code': 'LP-AN-ARM', 'in_field': 'LT-AF-I', 'zero_field': 'LT-AF-Z'},
    'ATRM': {'code': 'LP-AN-TRM', 'in_field': 'LT-T-I', 'zero_field': 'LT-T-Z'},
}
#: the measurements columns a susceptibility is read from, in order of preference
AMS_CHI_COLUMNS = ('susc_chi_volume', 'susc_chi_mass', 'susc_chi_qdr_volume', 'susc_chi_qdr_mass')
AMS_CHI_UNITS = {'susc_chi_volume': 'SI', 'susc_chi_mass': 'm^3/kg', 'susc_chi_qdr_volume': 'SI',
                 'susc_chi_qdr_mass': 'm^3/kg'}


def _code_sets(rows):
    """The method codes of each row of a measurements frame, as sets."""
    if 'method_codes' not in rows.columns:
        return pd.Series([set()] * len(rows), index=rows.index, dtype=object)
    return rows['method_codes'].fillna('').astype(str).str.split(':').apply(
        lambda codes: {code.strip() for code in codes if code.strip()})


def _aniso_order(rows):
    """
    The rows of an anisotropy experiment in measurement order: by
    treat_step_num and sequence where the rows give them (both, when given,
    must agree), else as they stand. A column that is given must be complete,
    numeric and without repeats.
    """
    order = None
    for column in ('treat_step_num', 'sequence'):
        if column not in rows.columns:
            continue
        values = rows[column].fillna('').astype(str).str.strip()
        if not (values != '').any():
            continue
        numeric = pd.to_numeric(values, errors='coerce')
        if not np.isfinite(numeric.to_numpy(dtype=float)).all() or numeric.duplicated().any():
            raise ValueError('missing, invalid, or duplicate {} values'.format(column))
        column_order = numeric.sort_values(kind='stable').index.tolist()
        if order is not None and order != column_order:
            raise ValueError('conflicting treat_step_num and sequence order')
        order = column_order
    return rows.loc[order] if order is not None else rows


def _one_experiment(rows):
    """Raise unless the rows name one experiment (or none at all)."""
    if 'experiment' not in rows.columns:
        return ''
    experiments = rows['experiment'].fillna('').astype(str).str.strip()
    if (experiments != '').any() and ((experiments == '').any() or experiments.nunique() != 1):
        raise ValueError('missing or multiple experiment names in the anisotropy measurements')
    return experiments.iloc[0] if len(experiments) else ''


def _aniso_positions(rows, phi_column, theta_column, schemes, what):
    """
    The direction of each position of an anisotropy experiment: from the
    rows' phi and theta columns where they are given and not all the same,
    else the standard scheme for the number of rows (in measurement order).
    """
    if {phi_column, theta_column} <= set(rows.columns):
        phi = pd.to_numeric(rows[phi_column], errors='coerce')
        theta = pd.to_numeric(rows[theta_column], errors='coerce')
        if phi.notna().all() and theta.notna().all() and phi.nunique() + theta.nunique() > 2:
            return np.column_stack([phi.to_numpy(dtype=float), theta.to_numpy(dtype=float)])
    n = len(rows)
    if n not in schemes:
        raise ValueError('{} {} without {}/{} match no standard scheme (n={})'.format(
            n, what, phi_column, theta_column, ','.join(str(k) for k in schemes)))
    return np.array(ANISO_POSITIONS[n], dtype=float)


def _repeated_position(directions, tolerance=1.):
    """The first position (dec, inc) measured more than once, or None."""
    H = np.array([dir2cart([dec, inc, 1.]) for dec, inc in directions], dtype=float)
    close = H @ H.T > np.cos(np.radians(tolerance))
    for i in range(len(H)):
        if close[i, :i].any():
            return tuple(directions[i])
    return None


def _moments(rows, intensity_column):
    """Cartesian moments of measurement rows (dir_dec, dir_inc and the intensity column)."""
    values = rows[['dir_dec', 'dir_inc', intensity_column]].apply(pd.to_numeric, errors='coerce')
    if values.isna().any().any():
        raise ValueError('measurements without a direction or {}'.format(intensity_column))
    return np.array([dir2cart(list(v)) for v in values.to_numpy(dtype=float)], dtype=float).reshape(-1, 3)


def aniso_measurement_tensor(measurements, aniso_type, baseline=True, temperature=None,
                             intensity_column='magn_moment'):
    """
    The anisotropy tensor of one specimen from its measurements: the
    reduction ipmag.atrm_magic and ipmag.aarm_magic write to the specimens
    table, and the PmagPy apps show.

    AARM (LP-AN-ARM): each in-field step (LT-AF-I) follows the zero-field step
    (LT-AF-Z) that AF demagnetized the specimen before it, and that step's
    remanence is subtracted from it. The rows must alternate zero field, in
    field, in measurement order.

    ATRM (LP-AN-TRM): the in-field steps (LT-T-I) are heatings to one
    temperature, and the zero-field heating to that temperature (LT-T-Z)
    measures the remanence above it, which every in-field step carries: the
    mean of the experiment's zero-field steps is subtracted from each. Without
    one, the zero-field step at the same temperature in the specimen's other
    experiments (the Thellier experiment) serves, as in the Thellier GUI,
    provided nothing was heated above that temperature in between (judged by
    sequence where the rows have it); without either, the steps are fit as
    measured. The last LT-PTRM-I step is the alteration check: the percent
    difference between the magnitudes of the check and of the in-field step
    in the same position, both less the baseline, relative to their mean
    (aniso_alt).

    AMS (LP-AN-MS, in the method codes or the experiment name): one
    susceptibility per position (the first of AMS_CHI_COLUMNS the rows give)
    along meas_orient_phi/theta, fit by fit_susceptibility_tensor.

    A remanence position's field direction is its treat_dc_field_phi/theta
    (meas_orient_phi/theta for AMS) where the rows give them, else the
    standard scheme of ANISO_POSITIONS for the number of positions, taken in
    measurement order (treat_step_num, sequence). Each position is measured
    once: a repeat of a position is the alteration check and is coded
    LT-PTRM-I.

    Parameters
    ----------
    measurements : the specimen's rows of the measurements table (a
        DataFrame, any experiments: the protocol's rows are picked by method
        code, and an ATRM may take its baseline from the others)
    aniso_type : 'AARM', 'ATRM' or 'AMS'
    baseline : subtract the zero-field baseline (remanence types)
    temperature : for an ATRM measured at more than one temperature, the
        treat_temp (K) of the run to reduce
    intensity_column : the moment column to read (magn_moment, or magn_mass or
        magn_volume where the table has no moment)

    Returns
    -------
    dict with fit_aniso_tensor's (fit_susceptibility_tensor's for AMS) s,
    trace, sigma, nf and n_positions, and
        directions : (n, 2) dec, inc of each position
        moments : (n, 3) the moments fit, baseline removed (AMS: the n
            susceptibilities)
        n_baselines : how many positions had a baseline subtracted
        baseline_source : 'experiment', 'other experiment' (ATRM) or ''
        alteration : aniso_alt in percent (ATRM with a check), else NaN
        first_moment, check_moment : the magnitudes it compares (else NaN)
        temperature : the ATRM treat_temp (K), else NaN
        experiment : the experiment name ('' when not given)

    Raises
    ------
    ValueError : when the specimen has no measurements of the type, or they
        cannot be reduced (too few positions, ambiguous order or positions,
        a missing AARM baseline, more than one ATRM temperature)
    """
    rows = measurements.reset_index(drop=True)
    if 'specimen' in rows.columns and rows['specimen'].astype(str).nunique() > 1:
        raise ValueError('measurements of more than one specimen')
    aniso_type = str(aniso_type).upper()
    if aniso_type == 'AMS':
        return _ams_measurement_tensor(rows)
    if aniso_type not in ANISO_PROTOCOLS:
        raise ValueError('aniso_type must be AARM, ATRM or AMS, not {!r}'.format(aniso_type))
    protocol = ANISO_PROTOCOLS[aniso_type]
    codes = _code_sets(rows)
    in_protocol = codes.apply(lambda c: protocol['code'] in c)
    is_check = codes.apply(lambda c: 'LT-PTRM-I' in c)
    in_field = in_protocol & codes.apply(lambda c: protocol['in_field'] in c) & ~is_check
    zero_field = in_protocol & codes.apply(
        lambda c: any(code == protocol['zero_field'] or code.startswith(protocol['zero_field'] + '-')
                      for code in c)) & ~in_field & ~is_check
    if not in_protocol.any():
        raise ValueError('no {} measurements'.format(protocol['code']))
    out = {'n_baselines': 0, 'baseline_source': '', 'alteration': np.nan, 'first_moment': np.nan,
           'check_moment': np.nan, 'temperature': np.nan}
    temps = pd.to_numeric(rows['treat_temp'], errors='coerce') if 'treat_temp' in rows.columns \
        else pd.Series(np.nan, index=rows.index)
    if aniso_type == 'ATRM':
        at_temp = pd.Series(True, index=rows.index)
        run_temps = np.unique(np.round(temps[in_field].dropna().to_numpy(), 1))
        if temperature is not None:
            run_temps = [float(temperature)]
        elif len(run_temps) > 1:
            raise ValueError('ATRM in-field steps at more than one temperature ({} K): '
                             'reduce one run at a time'.format(', '.join('{:g}'.format(t) for t in run_temps)))
        if len(run_temps):
            out['temperature'] = float(run_temps[0])
            at_temp = (temps - out['temperature']).abs() < 0.5
        run = rows[in_protocol & (in_field | zero_field | is_check) & at_temp]
    else:
        run = rows[in_protocol]
    out['experiment'] = _one_experiment(run)
    run = _aniso_order(run)
    steps = run[in_field[run.index]]
    n = len(steps)
    if n < 6:
        raise ValueError('{} in-field ({}) steps: a tensor needs at least six positions '
                         '(standard schemes n=6,9,15)'.format(n, protocol['in_field']))
    directions = _aniso_positions(steps, 'treat_dc_field_phi', 'treat_dc_field_theta',
                                  ANISO_POSITIONS, 'in-field ({}) steps'.format(protocol['in_field']))
    repeated = _repeated_position(directions)
    if repeated is not None:
        raise ValueError('the field position {:g}, {:g} is measured more than once; a repeat of a position '
                         'is the alteration check (LT-PTRM-I)'.format(*repeated))
    moments = _moments(steps, intensity_column)
    base = np.zeros(3)
    if aniso_type == 'AARM' and baseline:
        treatments = [{protocol['zero_field'] if code.startswith(protocol['zero_field'] + '-') else code
                       for code in codes[i] if code.startswith('LT-')} for i in run.index]
        pairs = [{protocol['zero_field']}, {protocol['in_field']}] * n
        if treatments == pairs + [{protocol['zero_field']}]:
            run = run.iloc[:-1]                  # a last baseline whose in-field step was not measured
        elif treatments != pairs:
            raise ValueError('the AARM experiment must have one {} baseline before each {} step'.format(
                protocol['zero_field'], protocol['in_field']))
        baselines = _moments(run[zero_field[run.index]], intensity_column)
        moments = moments - baselines
        out['n_baselines'], out['baseline_source'] = n, 'experiment'
    elif aniso_type == 'ATRM' and baseline:
        zeros = run[zero_field[run.index]]
        if len(zeros):
            out['baseline_source'] = 'experiment'
        else:
            zeros = _atrm_baseline_elsewhere(rows, codes, in_protocol, temps, out['temperature'], steps)
            if len(zeros):
                out['baseline_source'] = 'other experiment'
        if len(zeros):
            base = _moments(zeros, intensity_column).mean(axis=0)
            moments = moments - base
            out['n_baselines'] = n
    fit = fit_aniso_tensor(moments, directions)
    if aniso_type == 'ATRM':
        checks = run[is_check[run.index]]
        if len(checks):
            check = checks.iloc[[-1]]
            phi = pd.to_numeric(check.get('treat_dc_field_phi', pd.Series([np.nan])), errors='coerce').iloc[0]
            theta = pd.to_numeric(check.get('treat_dc_field_theta', pd.Series([np.nan])), errors='coerce').iloc[0]
            if np.isfinite(phi) and np.isfinite(theta):
                h = dir2cart([phi, theta, 1.])
                H = np.array([dir2cart([d, i, 1.]) for d, i in directions])
                same = np.flatnonzero(H @ h > np.cos(np.radians(1.)))
                if len(same):
                    first = float(np.linalg.norm(moments[same[0]]))
                    repeat = float(np.linalg.norm(_moments(check, intensity_column)[0] - base))
                    out['first_moment'], out['check_moment'] = first, repeat
                    out['alteration'] = 100 * abs(first - repeat) / np.mean([first, repeat])
    fit.update(out)
    fit['directions'], fit['moments'] = directions, moments
    return fit


def _atrm_baseline_elsewhere(rows, codes, in_protocol, temps, temperature, steps):
    """
    The zero-field heatings to an ATRM's temperature outside the ATRM
    experiment, which measured the remanence above it, when nothing was heated
    above that temperature between them and the ATRM (judged by sequence;
    without sequence numbers, every one serves, as in the Thellier GUI).
    """
    if not np.isfinite(temperature):
        return rows.iloc[0:0]
    candidates = rows[~in_protocol & codes.apply(lambda c: 'LT-T-Z' in c) & ((temps - temperature).abs() < 0.5)]
    if not len(candidates) or 'sequence' not in rows.columns:
        return candidates
    sequence = pd.to_numeric(rows['sequence'], errors='coerce')
    if sequence[candidates.index].isna().any() or sequence[steps.index].isna().any():
        return candidates
    start = sequence[steps.index].min()
    keep = []
    for i in candidates.index:
        between = (sequence > sequence[i]) & (sequence < start)
        if not (temps[between] > temperature + 0.5).any() and sequence[i] < start:
            keep.append(i)
    return candidates.loc[keep]


def _ams_measurement_tensor(rows):
    """aniso_measurement_tensor for a susceptibility anisotropy (AMS)."""
    blank = pd.Series('', index=rows.index)
    codes = _code_sets(rows)
    experiment = rows['experiment'] if 'experiment' in rows.columns else blank
    chi = pd.Series(np.nan, index=rows.index, dtype=float)
    for column in AMS_CHI_COLUMNS:
        if column in rows.columns:
            chi = chi.where(chi.notna(), pd.to_numeric(rows[column], errors='coerce'))
    is_ams = codes.apply(lambda c: 'LP-AN-MS' in c) | experiment.fillna('').astype(str).str.contains(
        'LP-AN-MS', regex=False)
    run = rows[is_ams & chi.notna()]
    if not len(run):
        raise ValueError('no LP-AN-MS susceptibility measurements')
    for column in ('treat_step_num', 'measurement'):
        if column in run.columns:
            order = pd.to_numeric(run[column], errors='coerce')
            if order.notna().all():
                run = run.iloc[np.argsort(order.to_numpy(), kind='stable')]
                break
    if len(run) < 6:
        raise ValueError('{} susceptibility positions: a tensor needs at least six'.format(len(run)))
    directions = _aniso_positions(run, 'meas_orient_phi', 'meas_orient_theta', (15,), 'susceptibility positions')
    values = chi[run.index].to_numpy(dtype=float)
    fit = fit_susceptibility_tensor(values, directions)
    experiments = sorted(run['experiment'].dropna().astype(str).unique()) if 'experiment' in run.columns else []
    fit.update({'n_baselines': 0, 'baseline_source': '', 'alteration': np.nan, 'first_moment': np.nan,
                'check_moment': np.nan, 'temperature': np.nan, 'experiment': ':'.join(experiments),
                'directions': directions, 'moments': values})
    return fit


def aniso_shape_parameters(tau):
    """
    Shape parameters of an anisotropy ellipsoid, under their MagIC column names.

    Parameters
    ----------
    tau : eigenvalues tau1 >= tau2 >= tau3, on any positive scale (every
        parameter is a ratio)

    Returns
    -------
    dict with
        aniso_p : P = tau1/tau3
        aniso_pp : Jelinek's (1981) corrected degree P'
        aniso_t : Jelinek's shape T, -1 (prolate) to +1 (oblate)
        aniso_l, aniso_f : lineation L = tau1/tau2 and foliation F = tau2/tau3
        aniso_ll, aniso_ff : ln L and ln F
        aniso_fl : F/L
        aniso_vg : Graham's V in degrees, sin V = sqrt((tau2-tau3)/(tau1-tau3))
        aniso_perc : 100 (tau1-tau3)/(tau1+tau2+tau3)
        aniso_total : 100 (tau1-tau3)/mean
        U : Jelinek's (1981) and Lisle's (1985) shape parameter
            (2 tau2 - tau1 - tau3)/(tau1 - tau3), -1 to +1
        q : Granar's (1958) q = (tau1 - tau2)/((tau1 + tau2)/2 - tau3)
        T, V, U and q are NaN for an isotropic tensor. U and q, which AGICO's
        software reports, have no MagIC column; E (k2^2/(k1 k3)) is F/L,
        aniso_fl.

    Raises
    ------
    ValueError : if an eigenvalue is not positive
    """
    t1, t2, t3 = (float(t) for t in tau)
    if min(t1, t2, t3) <= 0:
        raise ValueError('eigenvalues must be positive to take their ratios, got {}'.format(tau))
    eta = np.log([t1, t2, t3])
    L, F = t1 / t2, t2 / t3
    params = {'aniso_p': t1 / t3,
              'aniso_pp': float(np.exp(np.sqrt(2 * np.sum((eta - eta.mean()) ** 2)))),
              'aniso_l': L, 'aniso_f': F, 'aniso_ll': float(np.log(L)), 'aniso_ff': float(np.log(F)),
              'aniso_fl': F / L,
              'aniso_perc': 100 * (t1 - t3) / (t1 + t2 + t3),
              'aniso_total': 100 * (t1 - t3) / ((t1 + t2 + t3) / 3)}
    if t1 > t3:
        params['aniso_t'] = float((2 * eta[1] - eta[0] - eta[2]) / (eta[0] - eta[2]))
        params['aniso_vg'] = float(np.degrees(np.arcsin(np.sqrt((t2 - t3) / (t1 - t3)))))
        params['U'] = float((2 * t2 - t1 - t3) / (t1 - t3))
        params['q'] = float((t1 - t2) / ((t1 + t2) / 2 - t3))
    else:
        params.update({'aniso_t': np.nan, 'aniso_vg': np.nan, 'U': np.nan, 'q': np.nan})
    return params


def aniso_correction_factor(s, dec, inc, lab_field_dec=0., lab_field_inc=-90.):
    """
    Remanence anisotropy correction of a paleointensity (Selkin et al., 2000).

    The inverse tensor applied to the remanence gives the direction of the
    ancient field; the intensity is scaled by the ratio of the tensor's response
    along the laboratory field to its response along that ancient field. The
    factor does not depend on the scale of the tensor.

    Parameters
    ----------
    s : the six tensor elements s1..s6 (s11, s22, s33, s12, s23, s13)
    dec, inc : direction of the remanence, in the coordinates of the tensor
    lab_field_dec, lab_field_inc : direction of the laboratory field, in the
        same coordinates; default along -z (0, -90)

    Returns
    -------
    factor : the factor that multiplies the intensity
    ancient_dec, ancient_inc : direction of the ancient field
    """
    s = [float(v) for v in s]
    chi = np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])
    ancient = np.linalg.solve(chi, dir2cart([dec, inc, 1.]))
    ancient_dir = cart2dir(ancient)
    ancient_unit = ancient / ancient_dir[2]
    lab_unit = dir2cart([lab_field_dec, lab_field_inc, 1.])
    factor = np.linalg.norm(chi @ lab_unit) / np.linalg.norm(chi @ ancient_unit)
    return float(factor), float(ancient_dir[0] % 360.), float(ancient_dir[1])


# ----------------------------------------------------------------------------
# Anisotropy tensors over MagIC tables: a specimens table's tensors in one
# frame, the statistics of a group of them, and the rows they are written to
# ----------------------------------------------------------------------------
#: MagIC's aniso_tilt_correction of each frame: specimen, geographic, tilt-corrected
ANISO_COORDINATES = {'s': -1, 'g': 0, 't': 100}
ANISO_COORDINATE_NAMES = {'s': 'specimen', 'g': 'geographic', 't': 'tilt-corrected'}
ANISO_S_ELEMENTS = ['s11', 's22', 's33', 's12', 's23', 's13']
ANISO_SHAPE_COLUMNS = ['aniso_p', 'aniso_pp', 'aniso_t', 'aniso_l', 'aniso_f', 'aniso_ll', 'aniso_ff',
                       'aniso_fl', 'aniso_vg', 'aniso_perc', 'aniso_total']
#: shape parameters AGICO's software reports that have no MagIC column (aniso_shape_parameters)
ANISO_SHAPE_EXTRA = ['U', 'q']
ANISO_EIGEN_COLUMNS = ['tau1', 'tau2', 'tau3', 'v1_dec', 'v1_inc', 'v2_dec', 'v2_inc', 'v3_dec', 'v3_inc']
#: the laboratory protocol of each anisotropy type, for the method codes of its rows
ANISO_TYPE_METHOD_CODES = {'AMS': 'LP-AN-MS', 'AARM': 'LP-AN-ARM', 'ATRM': 'LP-AN-TRM', 'AIRM': 'LP-AN-IRM'}
#: the columns a group mean writes on its sites or samples row
ANISO_MEAN_COLUMNS = ['aniso_type', 'aniso_tilt_correction', 'aniso_v1', 'aniso_v2', 'aniso_v3',
                      *ANISO_SHAPE_COLUMNS, 'aniso_ftest', 'aniso_ftest12', 'aniso_ftest23',
                      'aniso_ftest_quality', 'aniso_n_specimens', 'aniso_n_samples', 'method_codes', 'description',
                      'specimens']
#: the columns a specimen's tensor writes on its specimens row
ANISO_TENSOR_COLUMNS = ['aniso_type', 'aniso_tilt_correction', 'aniso_s', 'aniso_s_mean', 'aniso_s_unit',
                        'aniso_s_n_measurements', 'aniso_s_sigma', 'aniso_v1', 'aniso_v2', 'aniso_v3',
                        *ANISO_SHAPE_COLUMNS, 'aniso_ftest', 'aniso_ftest12', 'aniso_ftest23',
                        'aniso_ftest_quality', 'aniso_alt', 'method_codes', 'description', 'experiments']


def aniso_parse_s(text):
    """
    The six elements of an aniso_s cell.

    Parameters
    ----------
    text : colon-delimited s11:s22:s33:s12:s23:s13 (spaces around the colons
        allowed), or a sequence of six numbers

    Returns
    -------
    float array of length 6

    Raises
    ------
    ValueError when the cell does not hold six numbers
    """
    parts = [p.strip() for p in text.split(':')] if isinstance(text, str) else list(text)
    if len(parts) != 6:
        raise ValueError('an anisotropy tensor has six elements, got {}: {!r}'.format(len(parts), text))
    try:
        return np.array([float(p) for p in parts], dtype=float)
    except (TypeError, ValueError) as ex:
        raise ValueError('could not read the tensor {!r}: {}'.format(text, ex)) from None


def aniso_format_s(s, precision=8):
    """The aniso_s cell of a six-element tensor, without negative zeros."""
    return ':'.join('{:.{}f}'.format(round(float(v), precision) + 0.0, precision) for v in s)


def aniso_eigen(s):
    """
    Eigenvalues (descending) and lower-hemisphere eigenvector directions of a
    tensor: doseigs, with the eigenvalues on the tensor's own scale rather than
    divided by the absolute value of its trace, so that a tensor in SI keeps
    its values. The order is algebraic: for a diamagnetic tensor (negative
    eigenvalues) the first is the least negative, AGICO's Ax1.

    Parameters
    ----------
    s : six-element tensor (array or aniso_s string)

    Returns
    -------
    tau : array of the three eigenvalues
    directions : (3, 2) array of declination, inclination
    """
    s = aniso_parse_s(s) if isinstance(s, str) else np.asarray(s, dtype=float)
    trace = s[0] + s[1] + s[2]
    if trace == 0:
        raise ValueError("the tensor's trace is zero, so it has no eigenvalues on its own scale")
    tau, directions = doseigs(s)
    tau = np.real(np.asarray(tau, dtype=float)) * abs(trace)
    order = np.argsort(tau)[::-1]
    return tau[order], np.asarray(directions, dtype=float)[order]


#: aniso_tensor_sign's values, in words
ANISO_SIGN_NAMES = {1: 'positive', -1: 'diamagnetic', 0: 'mixed-sign'}


def aniso_tensor_sign(s):
    """
    The sign of a tensor's principal values.

    Parameters
    ----------
    s : six-element tensor (array or aniso_s string), on any scale

    Returns
    -------
    1 when all three are positive, -1 when all three are negative (the
    susceptibility of a diamagnetic specimen), 0 when they have both signs
    or one is zero (an out-of-phase susceptibility, or a mean susceptibility
    near zero where para- and diamagnetic contributions nearly cancel)
    """
    s = aniso_parse_s(s) if isinstance(s, str) else np.asarray(s, dtype=float)
    A = np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])
    w = np.linalg.eigvalsh(A)
    if np.all(w > 0):
        return 1
    if np.all(w < 0):
        return -1
    return 0


def aniso_sign_note(sign, mean=None, unit='SI'):
    """
    The description note of a tensor whose principal values are not all
    positive (aniso_tensor_sign -1 or 0); '' for a positive tensor.

    Parameters
    ----------
    sign : aniso_tensor_sign's value
    mean : the signed mean susceptibility (aniso_s_mean), when known
    unit : the unit of mean

    Returns
    -------
    str: for a diamagnetic tensor, that it is normalized by the absolute
    value of its trace (trace -1), its axes are in algebraic order and its
    shape parameters come from the absolute principal values ordered by
    magnitude (AGICO's convention); for a mixed-sign tensor, that it has no
    shape parameters
    """
    given = mean is not None and np.isfinite(float(mean))
    mean_text = 'mean susceptibility {:.4g} {}'.format(float(mean), unit) if given else ''
    if sign == -1:
        return '; '.join(filter(None, [
            'diamagnetic' + (': ' + mean_text if mean_text else ''),
            'tensor normalized by the absolute value of its trace (trace -1)',
            'principal axes in algebraic order, V1 the least negative susceptibility (AGICO Ax1)',
            "P, P', L, F, T from the absolute principal values ordered by magnitude, as AGICO prints them"]))
    if sign == 0:
        return '; '.join(filter(None, [
            'principal susceptibilities of both signs' + (' (' + mean_text + ')' if mean_text else ''),
            'principal axes in algebraic order', 'no shape parameters']))
    return ''


def aniso_eigenparameters(s, warn=True):
    """
    Eigenvalues, eigenvector directions and shape parameters of one tensor.

    The eigenvalues are in algebraic order (aniso_eigen). The shape
    parameters are ratios of the eigenvalues: for a diamagnetic tensor (all
    three negative) they are computed as AGICO prints them ("principal values
    positive") and as Hrouda (2004) describes, from the absolute values
    ordered by magnitude, so that the most negative susceptibility is the
    "k1" of P, P', L, F and T (P = |tau3|/|tau1|, L = |tau3|/|tau2|,
    F = |tau2|/|tau1|, P' > 1); a tensor whose eigenvalues have both signs
    has none.

    Parameters
    ----------
    s : six-element tensor (array or aniso_s string)
    warn : warn about a tensor whose eigenvalues have both signs, default True

    Returns
    -------
    dict with tau1, tau2, tau3, v1_dec, v1_inc ... v3_inc (lower hemisphere),
    aniso_shape_parameters' parameters (NaN for a mixed-sign tensor) and sign
    (aniso_tensor_sign: 1, -1 diamagnetic, 0 mixed-sign)
    """
    tau, V = aniso_eigen(s)
    out = {'tau1': float(tau[0]), 'tau2': float(tau[1]), 'tau3': float(tau[2])}
    for i, (dec, inc) in enumerate(V, start=1):
        out['v{}_dec'.format(i)], out['v{}_inc'.format(i)] = dec, inc
    if min(tau) > 0:
        out.update(aniso_shape_parameters(tau))
        out['sign'] = 1
    elif max(tau) < 0:
        out.update(aniso_shape_parameters(sorted(np.abs(tau), reverse=True)))
        out['sign'] = -1
    else:
        if warn:
            warnings.warn('a tensor whose principal values have both signs ({:.4g}, {:.4g}, {:.4g}) has no '
                          'shape parameters'.format(*tau))
        out.update(dict.fromkeys(ANISO_SHAPE_COLUMNS + ANISO_SHAPE_EXTRA, np.nan))
        out['sign'] = 0
    return out


def _aniso_real(params):
    """dohext works in complex64; the imaginary parts of a symmetric tensor's statistics are zero"""
    out = {}
    for key, value in params.items():
        if isinstance(value, (complex, np.complexfloating)):
            value = float(np.real(value))
        elif isinstance(value, np.floating):
            value = float(value)
        out[key] = value
    return out


def aniso_rotate_s(s, azimuth, dip, bed_dip_direction=None, bed_dip=None, coordinates='g'):
    """
    A specimen-frame tensor in geographic or tilt-corrected coordinates
    (dosgeo, then dostilt).

    Parameters
    ----------
    s : six-element tensor in specimen coordinates
    azimuth, dip : the orientation of the specimen's x axis (samples.txt azimuth, dip)
    bed_dip_direction, bed_dip : bedding, needed for coordinates 't'
    coordinates : 'g' geographic or 't' tilt-corrected

    Returns
    -------
    the rotated six-element tensor
    """
    s = aniso_parse_s(s) if isinstance(s, str) else np.asarray(s, dtype=float)
    if coordinates not in ('g', 't'):
        raise ValueError("coordinates must be 'g' (geographic) or 't' (tilt-corrected)")
    if not (np.isfinite(azimuth) and np.isfinite(dip)):
        raise ValueError("the sample's azimuth and dip are needed to rotate a tensor out of specimen coordinates")
    geo = np.asarray(dosgeo(list(s), float(azimuth), float(dip)), dtype=float)
    if coordinates == 'g':
        return geo
    if bed_dip_direction is None or bed_dip is None or not (np.isfinite(bed_dip_direction) and np.isfinite(bed_dip)):
        raise ValueError('bed_dip_direction and bed_dip are needed for tilt-corrected coordinates')
    return np.asarray(dostilt(list(geo), float(bed_dip_direction), float(bed_dip)), dtype=float)


def _specimen_orientations(specimens):
    """specimen -> (azimuth, dip) from the specimens table rows that give both (the first, where they differ)"""
    if specimens is None or not {'specimen', 'azimuth', 'dip'} <= set(specimens.columns):
        return {}
    sub = pd.DataFrame({'specimen': specimens['specimen'].astype(str),
                        'azimuth': pd.to_numeric(specimens['azimuth'], errors='coerce'),
                        'dip': pd.to_numeric(specimens['dip'], errors='coerce')}).dropna()
    return {name: (float(rows['azimuth'].iloc[0]), float(rows['dip'].iloc[0]))
            for name, rows in sub.groupby('specimen', sort=False)}


def _sample_orientations(samples):
    """
    sample -> {'azimuth', 'dip', 'bed_dip_direction', 'bed_dip'}: the orientation
    and the bedding, each pair from the first row of the samples table that gives
    both (a MagIC 3 table can hold several rows per sample, not all of them
    oriented); NaN where no row gives the pair
    """
    if samples is None or 'sample' not in samples.columns:
        return {}
    numbers = pd.DataFrame({'sample': samples['sample'].astype(str)})
    for column in ('azimuth', 'dip', 'bed_dip_direction', 'bed_dip'):
        numbers[column] = pd.to_numeric(samples[column], errors='coerce') if column in samples.columns else np.nan
    out = {}
    for name, rows in numbers.groupby('sample', sort=False):
        record = {}
        for pair in (('azimuth', 'dip'), ('bed_dip_direction', 'bed_dip')):
            given = rows[rows[list(pair)].notna().all(axis=1)]
            for column in pair:
                record[column] = float(given[column].iloc[0]) if len(given) else np.nan
        out[name] = record
    return out


def _is_blank(value):
    """an empty MagIC cell: NaN, None or text that is empty, 'nan' or 'None'"""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() in ('', 'nan', 'None')
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _first_given(values):
    """the first non-blank value of a sequence, or NaN"""
    for value in values:
        if not _is_blank(value):
            return value
    return np.nan


def specimen_hierarchy(specimens, samples=None, sites=None):
    """
    Each specimen's sample, site and location.

    A MagIC 3 specimens table names only the sample; the site is the
    sample's in the samples table and the location the site's in the sites
    table. A specimens table that also carries site or location columns
    (some older tables do) is used first, and the dedicated tables fill
    what it leaves blank. A specimen with several rows takes the first value
    its rows give.

    Parameters
    ----------
    specimens : MagIC specimens table (specimen, sample)
    samples : MagIC samples table (sample, site), default None
    sites : MagIC sites table (site, location), default None

    Returns
    -------
    DataFrame, one row per specimen in the order of the specimens table:
    specimen, sample, site, location (NaN where nothing gives them)
    """
    columns = ['specimen', 'sample', 'site', 'location']
    if specimens is None or 'specimen' not in specimens.columns or not len(specimens):
        return pd.DataFrame(columns=columns)

    def lookup(table, key, value):
        if table is None or key not in table.columns or value not in table.columns:
            return {}
        out = {}
        for name, given in zip(table[key].astype(str), table[value]):
            if name not in out and not _is_blank(given):
                out[name] = given
        return out

    rows = specimens.reindex(columns=columns)
    rows = rows.assign(specimen=rows['specimen'].astype(str))
    own = {column: lookup(rows, 'specimen', column) for column in columns[1:]}
    sample_site = lookup(samples, 'sample', 'site')
    site_location = lookup(sites, 'site', 'location')
    sample_location = lookup(samples, 'sample', 'location')
    out = []
    for name in pd.unique(rows['specimen']):
        sample, site, location = (own[column].get(name, np.nan) for column in columns[1:])
        if _is_blank(site) and not _is_blank(sample):
            site = sample_site.get(str(sample), np.nan)
        if _is_blank(location) and not _is_blank(site):
            location = site_location.get(str(site), np.nan)
        if _is_blank(location) and not _is_blank(sample):
            location = sample_location.get(str(sample), np.nan)
        out.append({'specimen': name, 'sample': sample, 'site': site, 'location': location})
    return pd.DataFrame(out, columns=columns)


def _aniso_mean_susceptibility(stored, s, unit):
    """a tensor's aniso_s_mean: the stored value, else a third of the trace of a tensor stored in its units"""
    try:
        value = float(stored)
    except (TypeError, ValueError):
        value = np.nan
    if np.isfinite(value):
        return value
    if not _is_blank(unit) and str(unit).strip() in ('SI', 'Am^2', 'Am2', 'm^3/kg', 'm3/kg'):
        return float((s[0] + s[1] + s[2]) / 3.)
    return np.nan


def aniso_tensor_table(specimens, samples=None, coordinates='s', sites=None, unlabelled='s'):
    """
    Every anisotropy tensor of a specimens table in one coordinate frame,
    with its eigenparameters.

    Each tensor row of the table is a tensor: a specimen may have tensors of
    several types (AMS beside an AARM or ATRM) and repeated measurements of
    one type, and each gives a row of the result, numbered by repeat within
    its specimen and type. A specimens table may also hold a tensor in
    several frames (one row each, told apart by aniso_tilt_correction; a row
    without one is taken to be in the frame `unlabelled`, the specimen frame
    unless told otherwise: some contributions store geographic tensors without
    saying so). Where a specimen has rows
    of a type in the requested frame, those rows are used as they are;
    otherwise each of its specimen-frame rows of that type is rotated
    (aniso_rotate_s) with the specimen's own azimuth and dip where its rows
    of the specimens table give them (a piece cut from an oriented sample in
    its own direction), else with its sample's; the bedding is always the
    sample's. A sample's orientation and bedding are each taken from the
    first of its rows in the samples table that gives them. Rows without
    aniso_s are left out; a specimen whose tensor cannot be put in the frame
    is left out with a warning, and is named with the reason in the result's
    attrs['left_out']. Each specimen's site and location are
    specimen_hierarchy's: the samples and sites tables fill what the
    specimens table does not give (a MagIC 3 specimens table has no site or
    location column).

    The tensors are given as stored: MagIC allows tensors normalized by their
    trace and tensors in SI, m^3/kg or Am^2 (aniso_s_unit), and the
    statistics (aniso_specimen_hext, aniso_group_statistics) normalize them.
    The statistics of a group take one tensor per specimen and type: see
    aniso_average_repeats.

    Parameters
    ----------
    specimens : MagIC specimens table (aniso_s and, where present,
        aniso_tilt_correction, aniso_type, aniso_s_sigma,
        aniso_s_n_measurements, aniso_s_unit, experiments, sample, site,
        location, azimuth, dip)
    samples : MagIC samples table with site, azimuth, dip and, for tilt
        correction, bed_dip_direction, bed_dip (default None)
    coordinates : 's' specimen, 'g' geographic or 't' tilt-corrected
    sites : MagIC sites table with location, for each specimen's location
        (default None)
    unlabelled : the frame ('s', 'g' or 't') of tensor rows without an
        aniso_tilt_correction, default 's'

    Returns
    -------
    DataFrame, one row per tensor: specimen, sample, site, location,
    aniso_type, repeat (1, 2 ... within the specimen and type), n_repeats,
    row (the index of its row in specimens), aniso_s_sigma,
    aniso_s_n_measurements, aniso_s_unit, experiments, aniso_s_mean (the
    mean susceptibility as stored, or a third of the trace of a tensor stored
    in its units, else NaN), coordinates, source
    ('table' for a row in the frame, 'rotated' for one rotated here), s (the
    six-element array), s11 ... s13, and the aniso_eigenparameters (sign 1
    for a positive tensor, -1 for a diamagnetic one, 0 for one whose
    principal values have both signs, which has no shape parameters and is
    named in a warning); attrs['left_out'] is {specimen: why it is not in
    the frame}
    """
    if coordinates not in ANISO_COORDINATES:
        raise ValueError('coordinates must be one of {}'.format(sorted(ANISO_COORDINATES)))
    columns = (['specimen', 'sample', 'site', 'location', 'aniso_type', 'repeat', 'n_repeats', 'row',
                'aniso_s_sigma', 'aniso_s_n_measurements', 'aniso_s_unit', 'experiments',
                'aniso_s_mean', 'coordinates', 'source', 's'] + ANISO_S_ELEMENTS + ANISO_EIGEN_COLUMNS
               + ANISO_SHAPE_COLUMNS + ANISO_SHAPE_EXTRA + ['sign'])
    if specimens is None or 'aniso_s' not in specimens.columns:
        empty = pd.DataFrame(columns=columns)
        empty.attrs['left_out'] = {}
        return empty
    rows = specimens[specimens['aniso_s'].notna() & (specimens['aniso_s'].astype(str).str.strip() != '')].copy()
    if not len(rows):
        empty = pd.DataFrame(columns=columns)
        empty.attrs['left_out'] = {}
        return empty
    for column in ('sample', 'site', 'location', 'aniso_type', 'aniso_s_sigma', 'aniso_s_n_measurements',
                   'aniso_s_unit', 'aniso_s_mean', 'experiments'):
        if column not in rows.columns:
            rows[column] = np.nan
    frame = pd.to_numeric(rows['aniso_tilt_correction'], errors='coerce') \
        if 'aniso_tilt_correction' in rows.columns else pd.Series(np.nan, index=rows.index)
    if unlabelled not in ANISO_COORDINATES:
        raise ValueError('unlabelled must be one of {}'.format(sorted(ANISO_COORDINATES)))
    rows['_frame'] = frame.fillna(ANISO_COORDINATES[unlabelled])
    rows['_type'] = rows['aniso_type'].where(rows['aniso_type'].notna(), '').astype(str).str.strip()

    hierarchy = specimen_hierarchy(specimens, samples, sites).set_index('specimen')
    sample_orientations = _sample_orientations(samples)
    own_orientations = _specimen_orientations(specimens)
    unknown = {'azimuth': np.nan, 'dip': np.nan, 'bed_dip_direction': np.nan, 'bed_dip': np.nan}

    wanted = ANISO_COORDINATES[coordinates]
    out, left_out = [], {}
    for (specimen, aniso_type), group in rows.groupby(['specimen', '_type'], sort=False):
        in_frame = group[group['_frame'] == wanted]
        tensors = []
        if len(in_frame):
            tensors = [(row, aniso_parse_s(row['aniso_s']), 'table') for _, row in in_frame.iterrows()]
        else:
            own = group[group['_frame'] == ANISO_COORDINATES['s']]
            if coordinates == 's' or not len(own):
                why = ('no tensor in {} coordinates, and none in specimen coordinates to rotate'
                       .format(ANISO_COORDINATE_NAMES[coordinates]))
                left_out[specimen] = '; '.join(filter(None, [left_out.get(specimen),
                                                             '{}: {}'.format(aniso_type, why) if aniso_type
                                                             else why]))
                continue
            for _, row in own.iterrows():
                o = sample_orientations.get(str(row['sample']), unknown)
                azimuth, dip = own_orientations.get(str(specimen), (o['azimuth'], o['dip']))
                try:
                    s = aniso_rotate_s(aniso_parse_s(row['aniso_s']), azimuth, dip, o['bed_dip_direction'],
                                       o['bed_dip'], coordinates=coordinates)
                except ValueError as ex:
                    left_out[specimen] = '; '.join(filter(None, [left_out.get(specimen),
                                                                 '{}: {}'.format(aniso_type, ex) if aniso_type
                                                                 else str(ex)]))
                    tensors = []
                    break
                tensors.append((row, s, 'rotated'))
        place = hierarchy.loc[str(specimen)]
        for repeat, (row, s, source) in enumerate(tensors, start=1):
            sample = place['sample'] if _is_blank(row['sample']) else row['sample']
            record = {'specimen': specimen, 'sample': sample, 'site': place['site'], 'location': place['location'],
                      'aniso_type': row['aniso_type'], 'repeat': repeat, 'n_repeats': len(tensors),
                      'row': row.name,
                      'aniso_s_sigma': pd.to_numeric(row['aniso_s_sigma'], errors='coerce'),
                      'aniso_s_n_measurements': pd.to_numeric(row['aniso_s_n_measurements'], errors='coerce'),
                      'aniso_s_unit': row['aniso_s_unit'], 'experiments': row['experiments'],
                      'aniso_s_mean': _aniso_mean_susceptibility(row['aniso_s_mean'], s, row['aniso_s_unit']),
                      'coordinates': coordinates, 'source': source, 's': s}
            record.update(dict(zip(ANISO_S_ELEMENTS, s)))
            record.update(aniso_eigenparameters(s, warn=False))
            out.append(record)
    mixed = list(dict.fromkeys(str(r['specimen']) for r in out if r['sign'] == 0))
    if mixed:
        warnings.warn('{} specimen(s) with principal susceptibilities of both signs, which have no shape '
                      'parameters: {}'.format(len(mixed), ', '.join(mixed)))
    if left_out:
        warnings.warn('{} specimen(s) left out of the {} tensors: {}'.format(
            len(left_out), ANISO_COORDINATE_NAMES[coordinates],
            '; '.join('{} ({})'.format(name, why) for name, why in left_out.items())))
    table = pd.DataFrame(out, columns=columns)
    table.attrs['left_out'] = left_out
    return table


def aniso_normalize_s(s, sigma=None):
    """
    A tensor normalized by its trace (the MagIC convention for aniso_s), with
    its sigma in the same units.

    MagIC tensors may be stored in SI, m^3/kg or Am^2 (aniso_s_unit); the
    statistics of Hext (1963) and the group means assume a trace of 1. A
    diamagnetic tensor (negative trace) is divided by the magnitude of its
    trace (trace -1), so that it keeps its sign and the order of its
    eigenvalues, as AGICO norms it.

    Parameters
    ----------
    s : six-element tensor (array or aniso_s string)
    sigma : its standard deviation in the units of s (default None)

    Returns
    -------
    the normalized tensor (float array), or (tensor, sigma) when sigma is given

    Raises
    ------
    ValueError when the trace is zero or not finite
    """
    s = aniso_parse_s(s) if isinstance(s, str) else np.asarray(s, dtype=float)
    trace = s[0] + s[1] + s[2]
    if not np.isfinite(trace) or trace == 0:
        raise ValueError('a tensor with a trace of {} cannot be normalized'.format(trace))
    if sigma is None:
        return s / abs(trace)
    return s / abs(trace), float(sigma) / abs(trace)


def aniso_average_repeats(tensors):
    """
    One tensor per specimen and anisotropy type: the mean of the specimen's
    repeated measurements of that type, each normalized by its trace.

    The tensors of a group's statistics (aniso_group_statistics) are taken as
    independent specimens, so a specimen measured twice must enter once.

    Parameters
    ----------
    tensors : aniso_tensor_table's result

    Returns
    -------
    DataFrame with aniso_tensor_table's columns, one row per specimen and
    aniso_type; a specimen's row with n_repeats > 1 holds the mean
    normalized tensor and its eigenparameters, with aniso_s_unit
    'Normalized by trace', repeat 0, row and experiments of its repeats
    joined, and no aniso_s_sigma or aniso_s_n_measurements (the Hext
    statistics of a specimen are those of one measurement)
    """
    if not len(tensors) or 'n_repeats' not in tensors.columns or not (tensors['n_repeats'] > 1).any():
        return tensors.copy()
    out = []
    keys = tensors['aniso_type'].where(tensors['aniso_type'].notna(), '').astype(str)
    for _, group in tensors.groupby([tensors['specimen'], keys], sort=False):
        if len(group) == 1:
            out.append(group.iloc[0].to_dict())
            continue
        record = group.iloc[0].to_dict()
        signs = {int(np.sign(t[0] + t[1] + t[2])) for t in group['s']}
        if len(signs) > 1:
            warnings.warn('{}: its repeated {} tensors have mean susceptibilities of both signs; their mean, '
                          'each normalized by the absolute value of its trace, is not meaningful'
                          .format(record['specimen'], record['aniso_type']))
        s = np.mean([aniso_normalize_s(t) for t in group['s']], axis=0)
        record.update({'repeat': 0, 'n_repeats': len(group), 's': s, 'aniso_s_sigma': np.nan,
                       'aniso_s_n_measurements': np.nan, 'aniso_s_unit': 'Normalized by trace',
                       'row': ':'.join(str(r) for r in group['row']),
                       'experiments': ':'.join(str(e) for e in group['experiments'] if not _is_blank(e)) or np.nan,
                       'source': ':'.join(dict.fromkeys(group['source'].astype(str)))})
        record.update(dict(zip(ANISO_S_ELEMENTS, s)))
        record.update(aniso_eigenparameters(s, warn=False))
        out.append(record)
    table = pd.DataFrame(out, columns=tensors.columns)
    table.attrs = dict(tensors.attrs)
    return table


def aniso_degrees_of_freedom(n_measurements, aniso_type=''):
    """
    The degrees of freedom of a specimen's tensor fit: n - 6 for AMS, whose
    positions each measure one susceptibility (dok15_s), 3n - 6 for a
    remanence anisotropy, whose positions each measure a moment vector.
    """
    n = int(n_measurements)
    return n - 6 if str(aniso_type).upper() == 'AMS' else 3 * n - 6


def aniso_hext_sigma_factor(aniso_type='', n_measurements=None, directions=None):
    """
    The factor on a remanence tensor's sigma that gives Hext's statistics the
    variance of the experiment's design.

    dohext's F tests and confidence semi-angles take the variance of each
    off-diagonal tensor element to be sigma**2 / 4, as in Jelinek's
    15-position AMS design and the 6-position remanence design. In a
    remanence design of design matrix A (aniso_design), the least-squares
    elements have the covariance sigma**2 (A^T A)^-1 (linear error
    propagation): c sigma**2 off the diagonal and 2 c sigma**2 on it, with
    c = 1/4 for 6 positions, 1/6 for 9 and 1/10 for 15. With sigma
    multiplied by sqrt(c / 0.25), the factor returned, the F tests reject an
    isotropic tensor and the ellipses cover the true axes at their nominal
    rates for 9 and 15 positions too; without it, F is too small (2.5 times
    for 15 positions) and the ellipses too large.

    Parameters
    ----------
    aniso_type : 'AMS' (factor 1), or a remanence type (AARM, ATRM, AIRM, or
        '' as aniso_degrees_of_freedom takes it)
    n_measurements : the number of field positions: 6, 9 or 15 for the
        standard schemes of ANISO_POSITIONS
    directions : the (n, 2) field directions of the positions, when known
        (aniso_measurement_tensor's); they decide the design in place of n

    Returns
    -------
    float: sqrt(c / 0.25), with c the mean variance factor of the
    off-diagonal elements; 1 for AMS, and for a remanence experiment whose
    positions are not known (a number of positions other than 6, 9 or 15
    without directions)
    """
    if str(aniso_type).upper() == 'AMS':
        return 1.
    if directions is None:
        if n_measurements is None or int(n_measurements) not in ANISO_POSITIONS:
            return 1.
        directions = int(n_measurements)
    A, _, _ = aniso_design(directions)
    c = float(np.mean(np.diag(np.linalg.inv(A.T @ A))[3:]))
    return float(np.sqrt(c / 0.25))


def aniso_hext_factor_note(factor, n_positions):
    """The description note of a remanence tensor whose Hext statistics have a design factor"""
    return ('Hext F tests and ellipses with aniso_s_sigma x {:.4f}, the element variance of the {}-position '
            'design (aniso_hext_sigma_factor)'.format(float(factor), int(n_positions)))


def aniso_specimen_hext(s, sigma, n_measurements, aniso_type='', directions=None):
    """
    Hext statistics of one specimen's tensor from its own measurement scatter.

    For a remanence tensor, sigma is first multiplied by the design factor
    of aniso_hext_sigma_factor (0.8165 for 9 positions, 0.6325 for 15, 1 for
    6 and for AMS), so that the F tests and ellipses have the variance of the
    experiment's design rather than that of the 15-position AMS design that
    dohext assumes.

    Parameters
    ----------
    s : the six-element tensor, as stored (normalized here by its trace,
        aniso_normalize_s)
    sigma : aniso_s_sigma, the standard deviation of the fit, in the units of s
    n_measurements : aniso_s_n_measurements, the positions measured
    aniso_type : decides the degrees of freedom (aniso_degrees_of_freedom)
        and the design factor
    directions : the field directions of a remanence experiment, when known
        (aniso_measurement_tensor's): the design factor is that of these
        positions rather than of the standard scheme of n_measurements

    Returns
    -------
    dohext's dictionary (real-valued): eigenvalues, eigenvectors, the F
    statistics with their critical values and the semi-angles e12, e23, e13;
    and sigma_factor, the design factor applied
    """
    nf = aniso_degrees_of_freedom(n_measurements, aniso_type)
    if nf <= 0:
        raise ValueError('Hext statistics need more positions than the six a tensor has elements')
    s, sigma = aniso_normalize_s(s, sigma)
    factor = aniso_hext_sigma_factor(aniso_type, n_measurements, directions)
    hpars = _aniso_real(dohext(nf, sigma * factor, list(s)))
    hpars['sigma_factor'] = factor
    return hpars


#: the ellipses (and F tests) of a group's Hext statistics: what aniso_group_statistics' hext_ellipse names
ANISO_HEXT_ELLIPSES = {
    'mean': 'Jelinek (1978) confidence of the mean (covariance of the tensors / N, Hotelling T^2)',
    'dispersion': 'dispersion of the tensors (sbar sigma, as aniso_magic)',
}


def _aniso_gradient(a, b):
    """the gradient of a^T S b with respect to the six elements s11, s22, s33, s12, s23, s13 of S"""
    return np.array([a[0] * b[0], a[1] * b[1], a[2] * b[2], a[0] * b[1] + a[1] * b[0],
                     a[1] * b[2] + a[2] * b[1], a[0] * b[2] + a[2] * b[0]])


def _hotelling_f(x):
    """
    Hotelling's one-sample test that the mean of the rows of x (N, p) is zero:
    F = (N - p) / (p (N - 1)) T^2 against F(p, N - p) (its 95% quantile);
    NaN when N <= p or the covariance is singular.
    """
    from scipy import stats
    x = np.asarray(x, dtype=float)
    N, p = x.shape
    if N <= p:
        return np.nan, np.nan
    m = x.mean(axis=0)
    C = np.atleast_2d(np.cov(x.T))
    try:
        t2 = N * float(m @ np.linalg.solve(C, m))
    except np.linalg.LinAlgError:
        return np.nan, np.nan
    if not np.isfinite(t2):
        return np.nan, np.nan
    return (N - p) / (p * (N - 1.)) * t2, round(float(stats.f.ppf(0.95, p, N - p)), 4)


def aniso_mean_confidence(Ss):
    """
    Jelinek (1978) statistics of the mean of a group of tensors: 95%
    confidence ellipses about its eigenvectors, confidence intervals of its
    eigenvalues, and F tests of its eigenvalues.

    These are the "Hext-Jelinek" group statistics of AGICO's Anisoft. The
    sample covariance of the six elements of the N tensors, divided by N, is
    the covariance of the mean tensor (Jelinek 1978, eqs. 13-14); it is
    propagated to first order through the eigenvalue decomposition of the
    mean (eqs. 20-27, the linear perturbation of Hext 1963 that Constable
    and Tauxe 1990 also describe), and the regions are those of Hotelling's
    T^2 (eqs. 36-41). Jelinek normalizes the tensors by their mean
    susceptibility (trace 3) and PmagPy by their trace (trace 1): the angles
    and F statistics do not depend on the scale, the eigenvalues and their
    intervals are a third of his. Unlike
    dohext on sbar's sigma (the 'dispersion' of aniso_group_statistics,
    legacy aniso_magic), this uses the full covariance of the elements and
    shrinks as 1/sqrt(N). In simulations of groups of 6, 10 and 30 tensors
    (symmetric scatter, AMS measurement noise and scatter of the axes) the
    ellipses about V1 and V3 contain the true axes in 94-96% of groups and
    the F tests reject true null hypotheses in 4-7%, against 93-100% and
    0-1% for the dispersion. As Constable and Tauxe (1990) show, a
    linearization gives regions that are too small when the uncertainty of
    the mean is not small compared to the differences between its
    eigenvalues; the bootstrap does not rely on it.

    Ellipses: to first order the mean V_i moves toward V_j (j != i) by the
    angle e_j^T dS e_i / (tau_i - tau_j). With Cv the 2 x 2 covariance of
    the two angles of V_i, the region is d^T Cv^-1 d <= 2 (N - 1) / (N - 2)
    F(2, N - 2), drawn as an ellipse whose semi-angles zeta >= eta lie along
    the eigenvectors of Cv (it need not be aligned with the other two
    eigenvectors), each the arctangent of the semi-axis in the tangent plane
    (Jelinek 1978, eqs. 38-41). e_ij is the half-width of the region of V_i
    toward V_j (the same for V_j toward V_i).

    Eigenvalues: the variance of tau_i is e_i^T dS e_i's (eq. 34), and its
    95% interval tau_i +- s(tau_i) t(N - 1) (eq. 35).

    F tests (Hotelling's one-sample test, F = (N - p) / (p (N - 1)) T^2):
    F, that the mean tensor is isotropic, on the five deviatoric
    coordinates of the tensors, against F(5, N - 5) (NaN for N < 6); F12 and
    F23, that tau1 = tau2 (tau2 = tau3), on the two deviatoric coordinates of
    the tensors in the plane of V1 and V2 (V2 and V3), against F(2, N - 2)
    (F12_crit).

    Parameters
    ----------
    Ss : (N, 6) tensors normalized by the absolute value of their trace, N >= 3

    Returns
    -------
    dict with dohext's keys (F, F_crit, F12, F23, F12_crit, v1_dec ...
    v3_inc, t1, t2, t3, e12, e23, e13), the ellipse of each eigenvector as
    sbootpars gives the bootstrap's (v1_zeta, v1_zeta_dec, v1_zeta_inc,
    v1_eta, v1_eta_dec, v1_eta_inc ...), the standard deviation of each
    eigenvalue (t1_sigma, t2_sigma, t3_sigma) and its 95% confidence
    interval (t1_95, t2_95, t3_95: (low, high)), n, and ellipse 'mean'.
    The critical values are the quantiles of the F and t distributions
    (scipy.stats), not fcalc's table, which stops at 200 degrees of freedom.

    Raises
    ------
    ValueError with fewer than three tensors
    """
    Ss = np.asarray(Ss, dtype=float)
    N = len(Ss)
    if N < 3:
        raise ValueError('a confidence region of the mean needs at least three tensors')
    from scipy import stats
    mean = Ss.mean(axis=0)
    A = np.array([[mean[0], mean[3], mean[5]], [mean[3], mean[1], mean[4]], [mean[5], mean[4], mean[2]]])
    evalues, evectors = np.linalg.eigh(A)
    order = np.argsort(evalues)[::-1]
    lam, E = evalues[order], evectors[:, order]
    E = E * np.where(E[2] < 0, -1., 1.)        # each eigenvector in the lower hemisphere, as dohext's
    C = np.cov(Ss.T) / N
    f2 = float(stats.f.ppf(0.95, 2, N - 2))
    crit = 2. * (N - 1.) / (N - 2.) * f2
    t_crit = float(stats.t.ppf(0.975, N - 1))
    hpars = {'n': int(N), 'ellipse': 'mean', 'F12_crit': '%s' % round(f2, 4)}
    trace = abs(lam.sum())
    for i in range(3):
        dec, inc = cart2dir(E[:, i])[:2]
        hpars['v{}_dec'.format(i + 1)], hpars['v{}_inc'.format(i + 1)] = float(dec), float(inc)
        tau = float(lam[i] / trace)
        g = _aniso_gradient(E[:, i], E[:, i])
        sigma = float(np.sqrt(max(float(g @ C @ g), 0.))) / trace
        hpars['t{}'.format(i + 1)] = tau
        hpars['t{}_sigma'.format(i + 1)] = sigma
        hpars['t{}_95'.format(i + 1)] = (tau - t_crit * sigma, tau + t_crit * sigma)

    def semi_angle(variance):
        return float(np.degrees(np.arctan(np.sqrt(crit * max(variance, 0.))))) if np.isfinite(variance) else 90.

    with np.errstate(divide='ignore', invalid='ignore'):
        for i in range(3):
            j, k = [m for m in range(3) if m != i]
            G = np.array([_aniso_gradient(E[:, j], E[:, i]) / (lam[i] - lam[j]),
                          _aniso_gradient(E[:, k], E[:, i]) / (lam[i] - lam[k])])
            Cv = G @ C @ G.T
            key = 'v{}'.format(i + 1)
            if not np.all(np.isfinite(Cv)):
                for name in ('zeta', 'eta'):
                    hpars[key + '_' + name] = 90.
                hpars[key + '_zeta_dec'], hpars[key + '_zeta_inc'] = [float(x) for x in cart2dir(E[:, j])[:2]]
                hpars[key + '_eta_dec'], hpars[key + '_eta_inc'] = [float(x) for x in cart2dir(E[:, k])[:2]]
                continue
            w, U = np.linalg.eigh(Cv)
            for name, col in (('zeta', 1), ('eta', 0)):
                axis = U[0, col] * E[:, j] + U[1, col] * E[:, k]
                hpars[key + '_' + name] = semi_angle(w[col])
                hpars[key + '_' + name + '_dec'], hpars[key + '_' + name + '_inc'] = \
                    [float(x) for x in cart2dir(axis)[:2]]
        for i, j in ((0, 1), (1, 2), (0, 2)):
            g = _aniso_gradient(E[:, j], E[:, i]) / (lam[i] - lam[j])
            hpars['e{}{}'.format(i + 1, j + 1)] = semi_angle(float(g @ C @ g))
    deviatoric = np.column_stack([(Ss[:, 0] - Ss[:, 1]) / np.sqrt(2.),
                                  (Ss[:, 0] + Ss[:, 1] - 2. * Ss[:, 2]) / np.sqrt(6.),
                                  np.sqrt(2.) * Ss[:, 3], np.sqrt(2.) * Ss[:, 4], np.sqrt(2.) * Ss[:, 5]])
    F, F_crit = _hotelling_f(deviatoric)
    hpars['F'], hpars['F_crit'] = F, '%s' % F_crit
    for name, (i, j) in (('F12', (0, 1)), ('F23', (1, 2))):
        a, b = E[:, i], E[:, j]
        plane = np.column_stack([(Ss @ _aniso_gradient(a, a) - Ss @ _aniso_gradient(b, b)) / np.sqrt(2.),
                                 Ss @ _aniso_gradient(a, b) / np.sqrt(2.)])
        hpars[name] = _hotelling_f(plane)[0]
    return hpars


def aniso_group_statistics(Ss, hext=True, bootstrap=False, parametric=False, n_bootstraps=1000, random_seed=None,
                           hext_ellipse='mean', mixed_signs=False):
    """
    The mean tensor of a group of specimens and its confidence estimates.

    Each tensor is normalized by the absolute value of its trace, so that a
    diamagnetic tensor (negative mean susceptibility) keeps its sign (trace
    -1) and its axes their algebraic order; the mean of diamagnetic tensors
    is a diamagnetic tensor, whose shape parameters aniso_eigenparameters
    takes from the absolute eigenvalues ordered by magnitude. Positive and
    diamagnetic tensors would partly cancel in a mean, which describes
    neither, so a group that mixes them is refused unless mixed_signs is
    True: average the diamagnetic specimens with each other.

    Parameters
    ----------
    Ss : sequence of six-element tensors (at least two; arrays or aniso_s
        strings), as stored: each is normalized by its trace
        (aniso_normalize_s), so that tensors in SI or Am^2 are neither
        weighted by their bulk value nor scaled out of the statistics. One
        tensor per specimen (aniso_average_repeats)
    hext : Hext (1963) statistics of the mean: F tests and the ellipses
        about the mean eigenvectors, as hext_ellipse decides, default True
    bootstrap : bootstrap the tensors (s_boot) for the eigenvalue
        distributions and the ellipses of sbootpars, default False. The
        bootstrap ellipses under-cover for small groups (in simulations
        73-77% of groups of 6 and 82-86% of 10 contain the true V1 in the
        nominal 95% ellipse)
    parametric : draw each bootstrap tensor from a normal distribution about
        the resampled tensor (the parametric bootstrap), default False
    n_bootstraps : number of bootstrap draws, default 1000
    random_seed : seed (or Generator) for a reproducible bootstrap
    hext_ellipse : 'mean' (default): the 95% confidence statistics of the
        mean tensor (aniso_mean_confidence: the covariance of the tensors
        divided by N, Hotelling's T^2), None for fewer than three tensors;
        'dispersion': dohext on sbar's sigma, the scatter of the individual
        tensors without 1/N (legacy aniso_magic), whose ellipses describe
        the spread of the tensors rather than the uncertainty of the mean
    mixed_signs : average tensors of positive and of negative mean
        susceptibility together (with a warning), default False: such a
        group raises a ValueError

    Returns
    -------
    dict with n, s (the mean tensor), sigma and nf (sbar), the mean's
    aniso_eigenparameters (sign: -1 for a diamagnetic mean), n_negative
    (the tensors of negative mean susceptibility), mixed_signs (True when
    the group mixes the two signs), hext_ellipse, hext (aniso_mean_confidence's or
    dohext's dictionary, with ellipse 'mean' or 'dispersion'; or None) and
    bootstrap (None, or params from sbootpars, taus (n_bootstraps, 3)
    eigenvalues, vectors (n_bootstraps, 3, 2) dec/inc of the eigenvectors,
    parametric and n_bootstraps)
    """
    if hext_ellipse not in ANISO_HEXT_ELLIPSES:
        raise ValueError('hext_ellipse is one of {}, not {!r}'.format(', '.join(ANISO_HEXT_ELLIPSES), hext_ellipse))
    Ss = np.asarray([aniso_parse_s(s) if isinstance(s, str) else s for s in Ss], dtype=float)
    if Ss.ndim != 2 or Ss.shape[1] != 6:
        raise ValueError('Ss must be a sequence of six-element tensors')
    if len(Ss) < 2:
        raise ValueError('the statistics of a group need at least two tensors')
    traces = Ss[:, 0] + Ss[:, 1] + Ss[:, 2]
    n_negative, n_positive = int(np.sum(traces < 0)), int(np.sum(traces > 0))
    if n_negative and n_positive:
        message = ('{} of the {} tensors have a negative mean susceptibility (diamagnetic) and {} a positive one; '
                   'normalized by the absolute values of their traces they partly cancel in a mean'
                   .format(n_negative, len(Ss), n_positive))
        if not mixed_signs:
            raise ValueError(message + ': average the diamagnetic specimens with each other, or pass '
                             'mixed_signs=True to average them together')
        warnings.warn(message + ': averaged together (mixed_signs=True)')
    n_mixed = sum(aniso_tensor_sign(s) == 0 for s in Ss)
    if n_mixed:
        warnings.warn('{} of the {} tensors have principal values of both signs: normalized by the absolute value '
                      'of a trace near zero, such a tensor can dominate the mean'.format(n_mixed, len(Ss)))
    Ss = np.array([aniso_normalize_s(s) for s in Ss])
    nf, sigma, avs = sbar(Ss)
    mean_s = np.asarray(avs, dtype=float)
    result = {'n': int(len(Ss)), 's': mean_s, 'sigma': float(sigma), 'nf': int(nf), 'hext_ellipse': hext_ellipse,
              'n_negative': n_negative, 'mixed_signs': bool(n_negative and n_positive)}
    result.update(aniso_eigenparameters(mean_s))
    result['hext'] = None
    if hext and hext_ellipse == 'dispersion':
        result['hext'] = dict(_aniso_real(dohext(nf, sigma, list(mean_s))), ellipse='dispersion')
    elif hext and len(Ss) >= 3:
        result['hext'] = aniso_mean_confidence(Ss)
    result['bootstrap'] = None
    if bootstrap:
        _, _, taus, vectors = s_boot(Ss, 1 if parametric else 0, int(n_bootstraps), random_seed=random_seed)
        taus, vectors = np.real(np.asarray(taus)).astype(float), np.real(np.asarray(vectors)).astype(float)
        result['bootstrap'] = {'params': _aniso_real(sbootpars(taus, vectors)), 'taus': taus, 'vectors': vectors,
                               'parametric': bool(parametric), 'n_bootstraps': int(n_bootstraps)}
    return result


def aniso_bootstrap_eigenvalue_bounds(taus, level=0.95):
    """The bootstrap confidence bounds of the three eigenvalues: {'tau1': (lo, hi), ...}"""
    taus = np.asarray(taus, dtype=float)
    lo, hi = (1 - level) / 2, 1 - (1 - level) / 2
    return {'tau{}'.format(i + 1): (float(np.quantile(taus[:, i], lo)), float(np.quantile(taus[:, i], hi)))
            for i in range(3)}


def aniso_hext_ellipses(hpars):
    """
    The Hext confidence ellipses about V1, V2 and V3 as arrays of (dec, inc)
    points: with dohext's semi-angles e12, e13, e23 along the other two
    eigenvectors (the pairing ipmag.plot_aniso draws); for the confidence
    of a group's mean (aniso_mean_confidence, which gives v1_zeta ...), with
    their own semi-angles and axes.
    """
    h = hpars
    if 'v1_zeta' in h:
        return aniso_bootstrap_ellipses(h, h)
    return {'v1': np.asarray(ellipse_points([h['v1_dec'], h['v1_inc'], h['e12'], h['v2_dec'], h['v2_inc'],
                                             h['e13'], h['v3_dec'], h['v3_inc']])),
            'v2': np.asarray(ellipse_points([h['v2_dec'], h['v2_inc'], h['e23'], h['v3_dec'], h['v3_inc'],
                                             h['e12'], h['v1_dec'], h['v1_inc']])),
            'v3': np.asarray(ellipse_points([h['v3_dec'], h['v3_inc'], h['e13'], h['v1_dec'], h['v1_inc'],
                                             h['e23'], h['v2_dec'], h['v2_inc']]))}


def aniso_bootstrap_ellipses(hpars, bpars):
    """
    The bootstrap (Kent) ellipses about the mean eigenvectors as arrays of
    (dec, inc) points: centred on hpars' eigenvectors (dohext) with the zeta
    and eta semi-angles and directions of sbootpars (bpars).
    """
    out = {}
    for v in ('v1', 'v2', 'v3'):
        out[v] = np.asarray(ellipse_points([hpars[v + '_dec'], hpars[v + '_inc'], bpars[v + '_zeta'],
                                            bpars[v + '_zeta_dec'], bpars[v + '_zeta_inc'], bpars[v + '_eta'],
                                            bpars[v + '_eta_dec'], bpars[v + '_eta_inc']]))
    return out


#: the confidence-ellipse type of an aniso_v cell: two semi-angles, each with its direction (MagIC's
#: upgrade of the data model 2.5 anisotropy_v*_eta_* and anisotropy_v*_zeta_* columns)
ANISO_V_ELLIPSE = 'eta/zeta'


def aniso_axis_ellipses(pars):
    """
    The confidence ellipse about each eigenvector as two semi-angles with
    their directions.

    Parameters
    ----------
    pars : dohext's dictionary (an ellipse about V_i with the semi-angles
        e_ij toward the other two eigenvectors), or one that gives v1_zeta,
        v1_zeta_dec ... v3_eta_inc (aniso_mean_confidence, sbootpars)

    Returns
    -------
    {'v1': (eta, eta_dec, eta_inc, zeta, zeta_dec, zeta_inc), 'v2': ..., 'v3': ...}
    in degrees; for dohext's, eta is the semi-angle toward the other
    eigenvector of lower index and zeta toward the higher (V1: e12 toward V2,
    e13 toward V3; V2: e12 toward V1, e23 toward V3; V3: e13 toward V1, e23
    toward V2), the order of the site means ipmag.aniso_magic wrote to MagIC
    """
    out = {}
    if 'v1_zeta' in pars:
        for v in ('v1', 'v2', 'v3'):
            out[v] = tuple(float(np.real(pars['{}_{}'.format(v, k)]))
                           for k in ('eta', 'eta_dec', 'eta_inc', 'zeta', 'zeta_dec', 'zeta_inc'))
        return out
    pairs = {'v1': (('e12', 'v2'), ('e13', 'v3')), 'v2': (('e12', 'v1'), ('e23', 'v3')),
             'v3': (('e13', 'v1'), ('e23', 'v2'))}
    for v, ((eta, eta_axis), (zeta, zeta_axis)) in pairs.items():
        out[v] = tuple(float(np.real(x)) for x in (pars[eta], pars[eta_axis + '_dec'], pars[eta_axis + '_inc'],
                                                   pars[zeta], pars[zeta_axis + '_dec'], pars[zeta_axis + '_inc']))
    return out


def aniso_eigenparameter_cell(tau, dec, inc, ellipse=None):
    """
    An aniso_v1 / aniso_v2 / aniso_v3 cell: tau:dec:inc, and with an
    ellipse (aniso_axis_ellipses' tuple for the axis) the MagIC data model 3
    form tau:dec:inc:eta/zeta:eta_dec:eta_inc:eta:zeta_dec:zeta_inc:zeta
    """
    cell = '{:.6f}:{:.1f}:{:.1f}'.format(tau, dec, inc)
    if ellipse is None:
        return cell
    eta, eta_dec, eta_inc, zeta, zeta_dec, zeta_inc = (float(x) for x in ellipse)
    return cell + ':{}:{:.1f}:{:.1f}:{:.2f}:{:.1f}:{:.1f}:{:.2f}'.format(
        ANISO_V_ELLIPSE, eta_dec % 360., eta_inc, eta, zeta_dec % 360., zeta_inc, zeta)


def aniso_parse_v(cell):
    """
    An aniso_v1 / aniso_v2 / aniso_v3 cell as numbers.

    Parameters
    ----------
    cell : tau:dec:inc, optionally followed by a confidence ellipse in the
        data model 3 form (ellipse type, then eta_dec:eta_inc:eta and
        zeta_dec:zeta_inc:zeta), or in the form PmagPy's k15 converter
        writes (dec:inc:semi-angle of the two other axes, without a type)

    Returns
    -------
    dict with tau, dec, inc and ellipse: None, or {'type', 'eta', 'eta_dec',
    'eta_inc', 'zeta', 'zeta_dec', 'zeta_inc'} (NaN where a value is blank)

    Raises
    ------
    ValueError when the cell does not start with three numbers
    """
    if not isinstance(cell, str) or _is_blank(cell):
        raise ValueError('an aniso_v cell holds tau:dec:inc, got {!r}'.format(cell))
    parts = [p.strip() for p in cell.split(':')]

    def number(text):
        try:
            return float(text)
        except ValueError:
            return np.nan

    try:
        tau, dec, inc = (float(p) for p in parts[:3])
    except ValueError:
        raise ValueError('an aniso_v cell starts with tau:dec:inc, got {!r}'.format(cell)) from None
    out = {'tau': tau, 'dec': dec, 'inc': inc, 'ellipse': None}
    rest = parts[3:]
    if len(rest) == 7 and np.isnan(number(rest[0])):
        values = [number(p) for p in rest[1:]]
        out['ellipse'] = {'type': rest[0], 'eta_dec': values[0], 'eta_inc': values[1], 'eta': values[2],
                          'zeta_dec': values[3], 'zeta_inc': values[4], 'zeta': values[5]}
    elif len(rest) == 6:
        values = [number(p) for p in rest]
        out['ellipse'] = {'type': 'k15', 'eta_dec': values[0], 'eta_inc': values[1], 'eta': values[2],
                          'zeta_dec': values[3], 'zeta_inc': values[4], 'zeta': values[5]}
    return out


def aniso_mean_record(stats, aniso_type, coordinates, specimens=None, samples=None):
    """
    The MagIC sites or samples columns of a group's mean tensor.

    The eigenvectors go to aniso_v1 ... aniso_v3 with their 95% confidence
    ellipses in the data model 3 form (aniso_eigenparameter_cell): the Hext
    statistics' ellipses when the statistics have them, else the
    bootstrap's. The tables have no column for the mean tensor itself, the
    eigenvalue intervals or a second set of ellipses, so those go into
    description as 'text | {json}' (the convention of the rock-magnetic
    writers).

    Parameters
    ----------
    stats : aniso_group_statistics' result
    aniso_type : AMS, AARM, ATRM ...
    coordinates : 's', 'g' or 't', the frame of the tensors
    specimens : names of the specimens in the mean, for the specimens column
    samples : names of their samples, for a site's aniso_n_samples (leave
        None for a sample mean: the samples table has no such column)

    Returns
    -------
    dict: aniso_type, aniso_tilt_correction, aniso_v1 ... aniso_v3 of the
    mean tensor, the shape parameters, aniso_n_specimens (and
    aniso_n_samples), with Hext statistics aniso_ftest, aniso_ftest12,
    aniso_ftest23, aniso_ftest_quality ('g' when F exceeds its critical
    value; left out when a test is not defined, as F for fewer than six
    tensors with the confidence of the mean), method_codes (the protocol,
    AE-H for Hext, AE-BS or AE-BS-P for a bootstrap), description and
    specimens. MagIC has one code for Hext statistics, so which they are
    (stats' hext 'ellipse': 'mean', Jelinek's (1978) confidence of the mean,
    or 'dispersion') is written in the description, in words and as
    hext.ellipse of its JSON, as is which ellipses the aniso_v cells hold
    (aniso_v_ellipses: 'hext' or 'bootstrap')
    """
    import json
    record = {'aniso_type': aniso_type, 'aniso_tilt_correction': ANISO_COORDINATES[coordinates]}
    h = stats.get('hext')
    b = stats.get('bootstrap')
    if h is not None:
        ellipses, cells_from = aniso_axis_ellipses(h), 'hext'
    elif b is not None:
        ellipses, cells_from = aniso_axis_ellipses(b['params']), 'bootstrap'
    else:
        ellipses, cells_from = {}, None
    for i in (1, 2, 3):
        record['aniso_v{}'.format(i)] = aniso_eigenparameter_cell(stats['tau{}'.format(i)], stats['v{}_dec'.format(i)],
                                                                  stats['v{}_inc'.format(i)],
                                                                  ellipses.get('v{}'.format(i)))
    record.update({key: round(float(stats[key]), 6) for key in ANISO_SHAPE_COLUMNS})
    record['aniso_n_specimens'] = int(stats['n'])
    if samples is not None:
        record['aniso_n_samples'] = len(set(str(name) for name in samples if not _is_blank(name)))
    codes = [ANISO_TYPE_METHOD_CODES[aniso_type]] if aniso_type in ANISO_TYPE_METHOD_CODES else ['LP-AN']
    detail = {'s': [round(float(x), 8) for x in stats['s']], 'n_specimens': int(stats['n'])}
    for key in ('nf', 'sigma'):
        if key in stats:
            detail[key] = round(float(stats[key]), 8) if key == 'sigma' else int(stats[key])
    if cells_from is not None:
        detail['aniso_v_ellipses'] = cells_from
    text = 'mean {} tensor of {} specimens'.format(aniso_type, stats['n'])
    if stats.get('mixed_signs'):
        text += ('; {} of them diamagnetic, averaged with the others, each normalized by the absolute value of '
                 'its trace'.format(stats['n_negative']))
    if stats.get('sign', 1) != 1:
        text += '; ' + aniso_sign_note(stats['sign'])
    if h is not None:
        def number(value, digits):
            value = float(value)
            return round(value, digits) if np.isfinite(value) else None

        for column, key in (('aniso_ftest', 'F'), ('aniso_ftest12', 'F12'), ('aniso_ftest23', 'F23')):
            if number(h[key], 4) is not None:
                record[column] = number(h[key], 4)
        if number(h['F'], 4) is not None and np.isfinite(float(h['F_crit'])):
            record['aniso_ftest_quality'] = 'g' if float(h['F']) > float(h['F_crit']) else 'b'
        codes.append('AE-H')
        ellipse = h.get('ellipse', 'dispersion')
        text += '; Hext F tests and 95% ellipses: ' + ANISO_HEXT_ELLIPSES[ellipse]
        detail['hext'] = {'ellipse': ellipse, 'F': number(h['F'], 4), 'F_crit': number(h['F_crit'], 4),
                          'F12': number(h['F12'], 4), 'F23': number(h['F23'], 4),
                          'F12_crit': number(h['F12_crit'], 4),
                          'e12': number(h['e12'], 2), 'e13': number(h['e13'], 2), 'e23': number(h['e23'], 2)}
        if 't1_95' in h:
            detail['hext'].update({'tau{}_95'.format(i): [round(float(x), 6) for x in h['t{}_95'.format(i)]]
                                   for i in (1, 2, 3)})
        if 'v1_zeta' in h:
            detail['hext'].update({'{}_{}'.format(v, k): number(h['{}_{}'.format(v, k)], 2 if k in ('zeta', 'eta')
                                                                 else 1)
                                   for v in ('v1', 'v2', 'v3')
                                   for k in ('zeta', 'zeta_dec', 'zeta_inc', 'eta', 'eta_dec', 'eta_inc')})
    if b is not None:
        codes.append('AE-BS-P' if b['parametric'] else 'AE-BS')
        p = b['params']
        bounds = aniso_bootstrap_eigenvalue_bounds(b['taus'])
        detail['bootstrap'] = {'n_bootstraps': int(b['n_bootstraps']), 'parametric': bool(b['parametric']),
                               **{'{}_{}'.format(v, k): round(float(p['{}_{}'.format(v, k)]), 2)
                                  for v in ('v1', 'v2', 'v3') for k in ('zeta', 'eta')},
                               **{'tau{}_95'.format(i): [round(x, 6) for x in bounds['tau{}'.format(i)]]
                                  for i in (1, 2, 3)}}
    if cells_from is not None:
        text += '; aniso_v1-3 hold the {} ellipses'.format('Hext' if cells_from == 'hext' else 'bootstrap 95%')
    record['method_codes'] = ':'.join(codes)
    record['description'] = '{} | {}'.format(text, json.dumps(detail))
    if specimens is not None:
        record['specimens'] = ':'.join(str(name) for name in specimens)
    return record


#: leading parts of MagIC column names that hold a result rather than a description of the specimen,
#: sample or site the row is about
_MAGIC_RESULT_PREFIXES = ('dir_', 'vgp_', 'pole_', 'int_', 'aniso_', 'hyst_', 'rem_', 'meas_', 'vadm', 'vdm',
                          'pdm', 'padm', 'paleolat', 'critical_temp', 'susc_', 'curie', 'magn_', 'treat_',
                          'result_')
#: columns of a result row that belong to that result: its method codes, citation, members, field tests
_MAGIC_RESULT_COLUMNS = ('method_codes', 'citations', 'software_packages', 'description', 'analysts',
                         'experiments', 'measurements', 'criteria', 'result_names', 'timestamp', 'row_id',
                         'specimens', 'samples', 'sites', 'locations', 'conglomerate_test', 'contact_test',
                         'fold_test', 'fold_test_significance', 'reversal_test', 'rock_magnetic_test')
#: columns that mean something only together, so they are always taken from one row
#: (an age from one row and its unit from another can turn 1730 AD into 1730 ka)
MAGIC_COLUMN_GROUPS = (('age', 'age_unit', 'age_sigma', 'age_low', 'age_high'),
                       ('lat', 'lon'),
                       ('lat_s', 'lat_n', 'lon_w', 'lon_e'),
                       ('bed_dip', 'bed_dip_direction'),
                       ('azimuth', 'dip'))
#: what a new mean row takes from the level below when its table has no row for the group:
#: the columns the samples table shares with the sites table, and the specimens table with the samples table
ANISO_MEAN_METADATA_FROM_BELOW = {
    'site': ('geologic_classes', 'geologic_types', 'lithologies', 'lat', 'lon', 'bed_dip', 'bed_dip_direction'),
    'sample': ('geologic_classes', 'geologic_types', 'lithologies'),
}


def _is_magic_metadata_column(column):
    """True for a column that describes what a row is about (its place, age, rock) rather than a result"""
    return not (column.startswith(_MAGIC_RESULT_PREFIXES) or column in _MAGIC_RESULT_COLUMNS)


def _magic_rows_metadata(rows, columns):
    """
    The metadata of a group of rows as one record: each column's first
    non-blank value, except that the members of each MAGIC_COLUMN_GROUPS
    group come from one row (the first that gives the group's leading column,
    else the first that gives any of it).
    """
    columns = [c for c in columns if c in rows.columns]
    grouped = {c for group in MAGIC_COLUMN_GROUPS for c in group}
    record = {}
    for column in columns:
        if column in grouped:
            continue
        given = [v for v in rows[column] if not _is_blank(v)]
        if given:
            record[column] = given[0]
    for group in MAGIC_COLUMN_GROUPS:
        members = [c for c in group if c in columns]
        if not members:
            continue
        gives = rows[members].apply(lambda values: values.map(lambda v: not _is_blank(v))).astype(bool)
        lead = gives[members[0]] if members[0] == group[0] else gives.any(axis=1)
        chosen = rows[lead] if lead.any() else rows[gives.any(axis=1)]
        if len(chosen):
            source = chosen.iloc[0]
            record.update({c: source[c] for c in members if not _is_blank(source[c])})
    return record


def _fill_blank_metadata(table, index, metadata):
    """Write metadata into the blank cells of one row; a column group only into a row that has none of it."""
    grouped = {c for group in MAGIC_COLUMN_GROUPS for c in group}
    for column, value in metadata.items():
        if column not in grouped and _is_blank(table.at[index, column]):
            table.at[index, column] = value
    for group in MAGIC_COLUMN_GROUPS:
        members = [c for c in group if c in metadata]
        if members and all(_is_blank(table.at[index, c]) for c in group if c in table.columns):
            for column in members:
                table.at[index, column] = metadata[column]


def aniso_add_mean_to_table(table, level, name, record, parent=None, below=None):
    """
    Put a group's mean tensor (aniso_mean_record) on its row of a sites or
    samples table.

    MagIC tables hold several rows per site or sample (a direction, an
    intensity ...), so the mean has a row of its own: an existing row of the
    group with the same aniso_type and aniso_tilt_correction is replaced,
    otherwise a row is added with citations 'This study'.

    The mean's row describes the same site or sample as the group's other
    rows, so it carries their metadata: location or site, age, position,
    rock type and every other column that is not a result (columns that
    belong together, such as an age and its unit or a latitude and
    longitude, from one row). When the table has no row for the group, the
    metadata come from the group's rows of the table below (`below`: the
    samples of a site, the specimens of a sample; the columns of
    ANISO_MEAN_METADATA_FROM_BELOW), and `parent` names what is still
    missing. A replaced row keeps what it has and gets only its blank
    metadata cells filled. Nothing else on the table is touched.

    Parameters
    ----------
    table : the sites or samples DataFrame; None or empty starts one
    level : 'site' or 'sample', the table's key column
    name : the group's name
    record : aniso_mean_record's columns
    parent : identifying columns for a new row when neither the table nor
        `below` gives them (e.g. {'location': 'McMurdo'}), default None
    below : the table one level down, default None: for a site mean the
        samples table (rows with site == name), for a sample mean the
        specimens table (rows with sample == name)

    Returns
    -------
    a new DataFrame
    """
    if level not in ('site', 'sample'):
        raise ValueError('a mean belongs to a site or a sample, not {!r}'.format(level))
    table = pd.DataFrame(columns=[level]) if table is None or not len(table) else table.copy()
    if level not in table.columns:
        raise ValueError('the table has no {!r} column'.format(level))
    for column in record:
        if column not in table.columns:
            table[column] = np.nan
    table = table.astype(object)
    group = table[table[level].astype(str) == str(name)]
    if len(group):
        metadata = _magic_rows_metadata(group, [c for c in table.columns
                                                if c != level and _is_magic_metadata_column(c)])
    elif below is not None and level in below.columns:
        members = below[below[level].astype(str) == str(name)]
        metadata = _magic_rows_metadata(members, ANISO_MEAN_METADATA_FROM_BELOW[level]) if len(members) else {}
    else:
        metadata = {}
    for column, value in (parent or {}).items():
        if _is_blank(metadata.get(column)):
            metadata[column] = value
    frame = pd.to_numeric(group['aniso_tilt_correction'], errors='coerce') if len(group) else pd.Series(dtype=float)
    same = group[(group['aniso_type'].astype(str) == str(record['aniso_type']))
                 & (frame == float(record['aniso_tilt_correction']))] if len(group) else group
    if len(same):
        index = same.index[0]
        for column in ANISO_MEAN_COLUMNS:      # the whole result, so a re-save without Hext clears the F tests
            if column in table.columns:
                table.at[index, column] = record.get(column, np.nan)
        for column, value in record.items():
            table.at[index, column] = value
        for column in metadata:
            if column not in table.columns:
                table[column] = np.nan
        _fill_blank_metadata(table, index, metadata)
        return table.reset_index(drop=True)
    row = {level: name, 'citations': 'This study', **metadata}
    row.update(record)
    for column in row:
        if column not in table.columns:
            table[column] = np.nan
    return pd.concat([table, pd.DataFrame([row], columns=table.columns)], ignore_index=True).astype(object)


def _has_method_code(series, code):
    """which rows of a method_codes column hold code"""
    return series.fillna('').astype(str).str.split(':').apply(lambda codes: code in [c.strip() for c in codes])


def aniso_ams_rows(measurements):
    """
    The susceptibility-anisotropy rows of a measurements table: LP-AN-MS in
    the method codes or the experiment name, with a susceptibility (a bulk
    value without the code is not one).
    """
    blank = pd.Series('', index=measurements.index)
    codes = measurements['method_codes'] if 'method_codes' in measurements.columns else blank
    experiment = measurements['experiment'] if 'experiment' in measurements.columns else blank
    is_ams = _has_method_code(codes, 'LP-AN-MS') | experiment.fillna('').astype(str).str.contains('LP-AN-MS',
                                                                                                 regex=False)
    chi = pd.Series(np.nan, index=measurements.index, dtype=float)
    for column in AMS_CHI_COLUMNS:
        if column in measurements.columns:
            chi = chi.where(chi.notna(), pd.to_numeric(measurements[column], errors='coerce'))
    return measurements[is_ams & chi.notna()]


def aniso_specimen_tensor(measurements, aniso_type, baseline=True):
    """
    One specimen's anisotropy tensor from its measurements
    (aniso_measurement_tensor), with its eigenparameters and Hext statistics.

    Parameters
    ----------
    measurements : all the specimen's rows of the measurements table
    aniso_type : 'AMS', 'AARM' or 'ATRM'
    baseline : subtract the zero-field baseline (remanence protocols), default True

    A susceptibility tensor may have a negative trace (a diamagnetic
    specimen): it is normalized by the absolute value of its trace and keeps
    its sign (aniso_eigenparameters gives its axes and shape parameters). A
    remanence tensor must have a positive trace.

    Returns
    -------
    dict with s (normalized by the absolute value of its trace), s_mean (a
    third of the raw trace, signed) and s_mean_unit (SI, m^3/kg or Am^2),
    sigma, nf, n_positions,
    the aniso_eigenparameters, hext (aniso_specimen_hext, or None when nf is
    0 or the fit is exact), specimen, experiments, n_baselines and alteration
    (aniso_alt, NaN without a check)

    Raises
    ------
    ValueError when the protocol's rows are missing or cannot be fit
    """
    if aniso_type not in ('AMS', *ANISO_PROTOCOLS):
        raise ValueError('tensors are reduced for AMS, AARM and ATRM, not {!r}'.format(aniso_type))
    core = aniso_measurement_tensor(measurements, aniso_type, baseline=baseline)
    if aniso_type != 'AMS' and core['trace'] <= 0:
        raise ValueError('the fitted tensor has a non-positive trace: the measurements do not look like '
                         'an acquisition')
    s, sigma, nf = core['s'], core['sigma'], core['nf']
    if aniso_type == 'AMS':
        given = [c for c in AMS_CHI_COLUMNS if c in measurements.columns
                 and pd.to_numeric(aniso_ams_rows(measurements)[c], errors='coerce').notna().any()]
        s_mean_unit = AMS_CHI_UNITS[given[0]] if given else ''
    else:
        s_mean_unit = 'Am^2'
    fit = {'s': s, 's_mean': core['trace'] / 3, 's_mean_unit': s_mean_unit, 'sigma': sigma, 'nf': nf,
           'n_positions': core['n_positions']}
    fit.update(aniso_eigenparameters(s))
    fit['hext'] = aniso_specimen_hext(s, sigma, core['n_positions'], aniso_type,
                                      directions=None if aniso_type == 'AMS' else core['directions']) \
        if nf > 0 and sigma > 1e-10 else None
    fit['specimen'] = str(measurements['specimen'].iloc[0]) if 'specimen' in measurements.columns else ''
    fit['experiments'] = core['experiment']
    fit['n_baselines'] = core['n_baselines']
    fit['alteration'] = core['alteration']
    return fit


def aniso_tensor_record(fit, aniso_type, unit='Normalized by trace'):
    """
    The specimens table columns of one specimen's tensor (aniso_specimen_tensor).

    With Hext statistics, aniso_v1 ... aniso_v3 carry the 95% confidence
    ellipse of each eigenvector in the data model 3 form
    (aniso_eigenparameter_cell, aniso_axis_ellipses).

    aniso_s holds the tensor normalized by the absolute value of its trace,
    so aniso_s_unit is 'Normalized by trace'; aniso_s_mean, a third of the
    trace before normalization, is in the units of the measurements (SI or
    m^3/kg for AMS, Am^2 for a remanence), which the description gives, as
    the table has no unit column for it. aniso_s_sigma is the sigma of the
    fit; for 9 and 15 positions the F tests are computed with it times the
    design factor (aniso_hext_sigma_factor), which the description also
    gives.

    A diamagnetic tensor (negative trace) has a trace of -1, its axes in
    algebraic order and its shape parameters from the absolute principal
    values ordered by magnitude, which the description says
    (aniso_sign_note). A tensor whose principal values have both signs is
    written in the units of the measurements (aniso_s_unit SI or m^3/kg,
    aniso_s_sigma in those units too), since neither its trace nor any other
    norm is a meaningful scale; it has no shape parameters, and the
    description says so.
    """
    sign = aniso_tensor_sign(fit['s'])
    s, sigma = np.asarray(fit['s'], dtype=float), float(fit['sigma'])
    scale = 1.
    if sign == 0 and fit.get('s_mean_unit') in ('SI', 'm^3/kg'):
        # in the units of the measurements: s times the absolute value of the trace
        scale = abs(3 * float(fit['s_mean']))
        s, sigma, unit = s * scale, sigma * scale, fit['s_mean_unit']
    normalized = unit == 'Normalized by trace'
    record = {'aniso_type': aniso_type, 'aniso_tilt_correction': -1,
              'aniso_s': aniso_format_s(s) if normalized else ':'.join('{:.6e}'.format(float(v)) for v in s),
              'aniso_s_mean': float(fit['s_mean']), 'aniso_s_unit': unit,
              'aniso_s_n_measurements': int(fit['n_positions'])}
    if not np.isfinite(sigma):
        record['aniso_s_sigma'] = np.nan
    else:
        record['aniso_s_sigma'] = round(sigma, 8) if normalized else float('{:.6e}'.format(sigma))
    h = fit.get('hext')
    ellipses = aniso_axis_ellipses(h) if h is not None else {}
    for i in (1, 2, 3):
        tau = fit['tau{}'.format(i)] * scale
        cell = aniso_eigenparameter_cell(tau, fit['v{}_dec'.format(i)], fit['v{}_inc'.format(i)],
                                         ellipses.get('v{}'.format(i)))
        if not normalized:
            cell = '{:.6e}'.format(tau) + cell[cell.index(':'):]
        record['aniso_v{}'.format(i)] = cell
    record.update({key: round(float(fit[key]), 6) for key in ANISO_SHAPE_COLUMNS})
    codes = [ANISO_TYPE_METHOD_CODES.get(aniso_type, 'LP-AN')]
    if h is not None:
        record.update({'aniso_ftest': round(float(h['F']), 4), 'aniso_ftest12': round(float(h['F12']), 4),
                       'aniso_ftest23': round(float(h['F23']), 4),
                       'aniso_ftest_quality': 'g' if float(h['F']) > float(h['F_crit']) else 'b'})
        codes.append('AE-H')
    notes = ['Critical F: {:.4f}'.format(float(h['F_crit']))] if h is not None else []
    if h is not None and abs(h.get('sigma_factor', 1.) - 1.) > 1e-9:
        notes.append(aniso_hext_factor_note(h['sigma_factor'], fit['n_positions']))
    if fit.get('s_mean_unit'):
        notes.append('aniso_s_mean in {}'.format(fit['s_mean_unit']))
    if sign != 1:
        notes.append(aniso_sign_note(sign, fit['s_mean'], fit.get('s_mean_unit') or 'SI'))
        if sign == 0:
            notes.append('tensor in {}, not normalized'.format(unit) if unit != 'Normalized by trace'
                         else 'tensor normalized by the absolute value of its trace')
    if notes:
        record['description'] = '; '.join(notes)
    if np.isfinite(fit.get('alteration', np.nan)):
        record['aniso_alt'] = round(float(fit['alteration']), 2)
    record['method_codes'] = ':'.join(codes)
    if fit.get('experiments'):
        record['experiments'] = fit['experiments']
    return record


def aniso_reduce_measurements(measurements, aniso_type, baseline=True, specimens=None):
    """
    Every specimen's anisotropy tensor from a measurements table.

    Parameters
    ----------
    measurements : the MagIC measurements table
    aniso_type : 'AMS', 'AARM' or 'ATRM', the rows to reduce
    baseline : subtract the zero-field baseline (remanence protocols), default True
    specimens : names to reduce, default None: every specimen with the protocol's rows

    Returns
    -------
    tensors : DataFrame, one aniso_tensor_record row per specimen (specimen
        first, then sample where the measurements name it)
    problems : {specimen: why it could not be reduced}
    """
    if aniso_type == 'AMS':
        rows = aniso_ams_rows(measurements)
    elif aniso_type in ANISO_PROTOCOLS:
        rows = measurements[_has_method_code(measurements['method_codes'], ANISO_PROTOCOLS[aniso_type]['code'])] \
            if 'method_codes' in measurements.columns else measurements.iloc[0:0]
    else:
        raise ValueError('tensors are reduced for AMS, AARM and ATRM, not {!r}'.format(aniso_type))
    names = list(dict.fromkeys(rows['specimen'].astype(str))) if len(rows) else []
    if specimens is not None:
        wanted = [str(name) for name in specimens]
        names = [name for name in names if name in wanted]
    records, problems = [], {}
    for name in names:
        mine = rows[rows['specimen'].astype(str) == name]
        try:
            fit = aniso_specimen_tensor(measurements[measurements['specimen'].astype(str) == name], aniso_type,
                                        baseline=baseline)
        except ValueError as ex:
            problems[name] = str(ex)
            continue
        sample = mine['sample'].dropna() if 'sample' in mine.columns else pd.Series(dtype=object)
        records.append({'specimen': name, 'sample': str(sample.iloc[0]) if len(sample) else np.nan,
                        **aniso_tensor_record(fit, aniso_type)})
    columns = ['specimen', 'sample', *ANISO_TENSOR_COLUMNS]
    tensors = pd.DataFrame(records, columns=columns) if records else pd.DataFrame(columns=columns)
    return tensors.dropna(axis=1, how='all') if len(tensors) else tensors, problems


def aniso_add_tensors_to_specimens_table(specimens, tensors, samples=None):
    """
    Put reduced tensors (aniso_reduce_measurements) on a specimens table.

    A specimen's row that already carries a tensor of the same aniso_type in
    specimen coordinates (aniso_tilt_correction -1, or blank, as
    aniso_tensor_table reads it) is replaced (its tensor columns cleared first); a
    specimen with rows but no such tensor gets a row of its own, copying the
    sample of its first row; a specimen the table does not know gets a new
    row with the sample the tensors carry or, failing that, the one samples
    lists it under. New rows carry citations 'This study'.

    A specimen's rows of the same aniso_type in geographic or tilt-corrected
    coordinates hold its tensor rotated out of the specimen frame, and
    aniso_tensor_table uses such a row in place of a rotation, so they follow
    the new tensor: each is replaced by the new tensor rotated
    (aniso_rotate_s) with the specimen's own azimuth and dip where the
    specimens table gives them, else its sample's, and the sample's bedding.
    Where samples does not give what the rotation needs, the old tensor is
    taken off that row (the row is dropped when nothing else is on it), with
    a warning, rather than left beside a different specimen-frame tensor.
    Nothing else on the table is touched.

    Parameters
    ----------
    specimens : the MagIC specimens table; None or empty starts one
    tensors : aniso_reduce_measurements' tensors
    samples : the MagIC samples table, for a new specimen's sample and the
        orientation and bedding of the geographic and tilt-corrected rows
        (default None)

    Returns
    -------
    a new, object-dtype DataFrame; attrs['rotated'] lists the (specimen,
    aniso_tilt_correction) rows given the rotated new tensor and
    attrs['removed'] is {specimen: why its old geographic or tilt-corrected
    tensor was taken off}
    """
    table = pd.DataFrame(columns=['specimen']) if specimens is None or not len(specimens) else specimens.copy()
    if 'specimen' not in table.columns:
        raise ValueError("the specimens table has no 'specimen' column")
    for column in ['specimen', 'sample', 'citations', *ANISO_TENSOR_COLUMNS]:
        if column not in table.columns:
            table[column] = np.nan
    table = table.astype(object)
    new_rows = []
    for _, tensor in tensors.iterrows():
        record = {k: v for k, v in tensor.items()
                  if k not in ('specimen', 'sample') and not (isinstance(v, float) and np.isnan(v))}
        name = str(tensor['specimen'])
        mine = table[table['specimen'].astype(str) == name]
        if len(mine):
            # a tensor row without a frame is in specimen coordinates, as aniso_tensor_table reads it
            frame = pd.to_numeric(mine['aniso_tilt_correction'], errors='coerce')
            has_tensor = mine['aniso_s'].notna() & (mine['aniso_s'].astype(str).str.strip() != '')
            specimen_frame = (frame == ANISO_COORDINATES['s']) | (frame.isna() & has_tensor)
            same = mine[(mine['aniso_type'].astype(str) == str(record['aniso_type'])) & specimen_frame]
        else:
            same = mine
        if len(same):
            index = same.index[0]
            old_codes = table.at[index, 'method_codes']
            for column in ANISO_TENSOR_COLUMNS:
                table.at[index, column] = record.get(column, np.nan)
            table.at[index, 'method_codes'] = _aniso_merge_method_codes(old_codes, record.get('method_codes'))
            table.at[index, 'citations'] = table.at[index, 'citations'] if pd.notna(table.at[index, 'citations']) \
                else 'This study'
            continue
        row = {'specimen': name, 'citations': 'This study'}
        if len(mine) and pd.notna(mine.iloc[0]['sample']):
            row['sample'] = mine.iloc[0]['sample']
        elif 'sample' in tensor.index and pd.notna(tensor['sample']):
            row['sample'] = tensor['sample']
        elif samples is not None and 'specimens' in samples.columns and 'sample' in samples.columns:
            listed = samples[samples['specimens'].fillna('').astype(str).str.split(':')
                             .apply(lambda names: name in [n.strip() for n in names])]
            if len(listed):
                row['sample'] = listed.iloc[0]['sample']
        row.update(record)
        new_rows.append(row)
    if new_rows:
        table = pd.concat([table, pd.DataFrame(new_rows, columns=table.columns)], ignore_index=True)
    table = table.astype(object)
    rotated, removed, emptied = _aniso_follow_rotated_rows(table, tensors, samples)
    table = table.drop(index=emptied).reset_index(drop=True)
    if removed:
        warnings.warn('{} specimen(s) had a geographic or tilt-corrected tensor that could not be rotated from '
                      'the new one and was taken off: {}'.format(
                          len(removed), '; '.join('{} ({})'.format(name, why) for name, why in removed.items())))
    table.attrs['rotated'] = rotated
    table.attrs['removed'] = removed
    return table


def _aniso_merge_method_codes(old, new):
    """
    The method codes of a tensor row given a new tensor: the new reduction's
    codes, after the row's other codes (a lab protocol such as LP-X) less
    its anisotropy estimation codes (AE-*), which the new reduction decides.
    """
    kept = [] if _is_blank(old) else [c.strip() for c in str(old).split(':')
                                      if c.strip() and not c.strip().startswith('AE-')]
    added = [] if _is_blank(new) else [c.strip() for c in str(new).split(':') if c.strip()]
    return ':'.join(dict.fromkeys(kept + added)) or np.nan


def _aniso_follow_rotated_rows(table, tensors, samples):
    """
    Give the geographic and tilt-corrected rows of each re-reduced specimen
    its new tensor rotated, in place (aniso_add_tensors_to_specimens_table).

    Returns
    -------
    rotated : [(specimen, aniso_tilt_correction)] of the rows rewritten
    removed : {specimen: why its tensor was taken off a row}
    emptied : the index of rows left with nothing on them once their tensor
        was taken off
    """
    rotated, removed, emptied = [], {}, []
    if not len(tensors):
        return rotated, removed, emptied
    frame = pd.to_numeric(table['aniso_tilt_correction'], errors='coerce')
    names = table['specimen'].astype(str)
    types = table['aniso_type'].astype(str)
    sample_orientations = _sample_orientations(samples)
    own_orientations = _specimen_orientations(table)
    unknown = {'azimuth': np.nan, 'dip': np.nan, 'bed_dip_direction': np.nan, 'bed_dip': np.nan}
    frame_letters = {value: key for key, value in ANISO_COORDINATES.items()}
    others_columns = [c for c in table.columns if c not in ANISO_TENSOR_COLUMNS
                      and c not in ('specimen', 'sample', 'citations', 'software_packages', 'result_quality',
                                    'result_type')
                      and not _is_magic_metadata_column(c)]
    aniso_columns = [c for c in ANISO_TENSOR_COLUMNS if c.startswith('aniso_')]
    for _, tensor in tensors.iterrows():
        name, aniso_type = str(tensor['specimen']), str(tensor['aniso_type'])
        others = table.index[(names == name) & (types == aniso_type)
                             & frame.isin([ANISO_COORDINATES['g'], ANISO_COORDINATES['t']])]
        if not len(others):
            continue
        record = {k: v for k, v in tensor.items() if k not in ('specimen', 'sample') and not _is_blank(v)}
        sample = _first_given(table.loc[names == name, 'sample'])
        o = sample_orientations.get(str(sample), unknown)
        azimuth, dip = own_orientations.get(name, (o['azimuth'], o['dip']))
        for index in others:
            coordinates = frame_letters[int(frame[index])]
            # a row that also holds another result keeps that result's method codes, description ...
            shared = any(not _is_blank(table.at[index, c]) for c in others_columns)
            columns = aniso_columns if shared else ANISO_TENSOR_COLUMNS
            try:
                s = aniso_rotate_s(aniso_parse_s(record['aniso_s']), azimuth, dip, o['bed_dip_direction'],
                                   o['bed_dip'], coordinates=coordinates)
            except ValueError as ex:
                for column in columns:
                    table.at[index, column] = np.nan
                removed[name] = '{} tensor: {}'.format(ANISO_COORDINATE_NAMES[coordinates], ex)
                if not shared:
                    emptied.append(index)
                continue
            eigen = aniso_eigenparameters(s, warn=False)
            old_codes = table.at[index, 'method_codes'] if 'method_codes' in table.columns else np.nan
            for column in columns:
                table.at[index, column] = record.get(column, np.nan)
            if 'method_codes' in columns:
                table.at[index, 'method_codes'] = _aniso_merge_method_codes(old_codes, record.get('method_codes'))
            table.at[index, 'aniso_tilt_correction'] = ANISO_COORDINATES[coordinates]
            table.at[index, 'aniso_s'] = aniso_format_s(s)
            for i in (1, 2, 3):
                table.at[index, 'aniso_v{}'.format(i)] = aniso_eigenparameter_cell(
                    eigen['tau{}'.format(i)], eigen['v{}_dec'.format(i)], eigen['v{}_inc'.format(i)])
            rotated.append((name, ANISO_COORDINATES[coordinates]))
    return rotated, removed, emptied


def doaniscorr(spec_rec, aniso_rec=None, lab_field_dec=0., lab_field_inc=-90.):
    """
    Correct a specimen's paleointensity direction and intensity for remanence
    anisotropy, using data model 3 columns.

    The tensor goes through check_F first: when aniso_s_sigma and
    aniso_s_n_measurements are present and the Hext F test is not significant,
    the tensor is treated as isotropic and the direction and intensity are
    returned unchanged (method code DA-AC-NN, tested but none needed). Otherwise
    the remanence is multiplied by the inverse tensor to recover the ancient
    field direction, and the intensity is scaled by the ratio of the tensor's
    response along the laboratory field to its response along that ancient
    field direction (Selkin et al., 2000). Without a sigma, the correction is
    applied regardless and check_F prints a warning.

    Apply it once per specimen: the function does not check whether the row
    has already been corrected (int_corr 'c' or a DA-AC- method code), and a
    second call corrects the direction and intensity again.

    Args:
        spec_rec (dict or pandas.Series): specimens row with 'dir_dec',
            'dir_inc' and 'int_abs' in specimen coordinates (the coordinates
            of the tensor), and optionally 'method_codes' and
            'dir_tilt_correction' (which, if given, must be -1).
        aniso_rec (dict or pandas.Series): row holding the tensor: 'aniso_s'
            (colon-delimited c11, c22, c33, c12, c23, c13, normalized so that
            c11 + c22 + c33 = 1 as in MagIC), 'aniso_type' (AMS, AARM, ATRM,
            AIRM) and, for the F test, 'aniso_s_sigma' and
            'aniso_s_n_measurements'. Default: spec_rec itself, since data
            model 3 keeps the tensor on the specimen's row.
        lab_field_dec, lab_field_inc (float): direction of the laboratory
            field in specimen coordinates; default along -z (0, -90), the
            common convention for TRM acquisition along the specimen axis.

    Returns:
        dict: a copy of spec_rec with 'dir_dec', 'dir_inc' and 'int_abs'
        corrected (floats), 'int_corr' set to 'c', 'int_corr_aniso' the
        factor applied to the intensity (1.0 when none was needed), and
        DA-AC-<aniso_type>, or DA-AC-NN, added to 'method_codes'.

    Raises:
        ValueError: if spec_rec gives a dir_tilt_correction other than -1
            (geographic or tilt-corrected directions cannot be corrected with
            a tensor in specimen coordinates), or if aniso_s does not hold six
            values.
    """
    tilt_correction = spec_rec.get('dir_tilt_correction', None) if hasattr(spec_rec, 'get') else None
    if tilt_correction not in (None, '') and tilt_correction == tilt_correction:  # NaN: not given
        if float(tilt_correction) != -1:
            raise ValueError(
                'doaniscorr needs the direction in specimen coordinates (dir_tilt_correction -1), '
                'the coordinates of the anisotropy tensor; got dir_tilt_correction {!r}'.format(tilt_correction))
    if aniso_rec is None:
        aniso_rec = spec_rec
    out = dict(spec_rec)
    aniso_type = str(aniso_rec['aniso_type']).strip()
    s = [float(v) for v in str(aniso_rec['aniso_s']).split(':')]
    if len(s) != 6:
        raise ValueError('aniso_s must hold six colon-delimited values, got {!r}'.format(aniso_rec['aniso_s']))
    # check_F takes the data model 2.5 keys
    ani = {'anisotropy_s{}'.format(k + 1): s[k] for k in range(6)}
    ani['anisotropy_type'] = aniso_type
    sigma = aniso_rec.get('aniso_s_sigma', None) if hasattr(aniso_rec, 'get') else None
    n_meas = aniso_rec.get('aniso_s_n_measurements', None) if hasattr(aniso_rec, 'get') else None
    if sigma not in (None, '') and n_meas not in (None, '') and sigma == sigma and n_meas == n_meas:
        ani['anisotropy_sigma'] = float(sigma)
        ani['anisotropy_n'] = int(float(n_meas))
    chi, chi_inv = check_F(ani)
    dec, inc, intensity = float(spec_rec['dir_dec']), float(spec_rec['dir_inc']), float(spec_rec['int_abs'])
    if np.allclose(chi, np.identity(3)):  # F test not passed: isotropic
        new_dec, new_inc, factor = dec, inc, 1.
        aniso_code = 'DA-AC-NN'
    else:
        factor, new_dec, new_inc = aniso_correction_factor(s, dec, inc, lab_field_dec, lab_field_inc)
        aniso_code = 'DA-AC-' + aniso_type
    out['dir_dec'] = new_dec
    out['dir_inc'] = new_inc
    out['int_abs'] = intensity * factor
    out['int_corr'] = 'c'
    out['int_corr_aniso'] = factor
    codes = str(out.get('method_codes', '') or '')
    if codes in ('', 'nan'):
        out['method_codes'] = aniso_code
    else:
        out['method_codes'] = codes.strip(':') + ':' + aniso_code
    return out

def vfunc(pars_1, pars_2):
    """
    Calculate the Watson Vw test statistic. Calculated as 2*(Sw-Rw)

    Parameters
    ----------
    pars_1 : dictionary of Fisher statistics from population 1
    pars_2 : dictionary of Fisher statistics from population 2

    Returns
    -------
    Vw : Watson's Vw statistic
    """
    cart_1 = dir2cart([pars_1["dec"], pars_1["inc"], pars_1["r"]])
    cart_2 = dir2cart([pars_2['dec'], pars_2['inc'], pars_2["r"]])
    Sw = pars_1['k'] * pars_1['r'] + pars_2['k'] * pars_2['r']  # k1*r1+k2*r2
    xhat_1 = pars_1['k'] * cart_1[0] + pars_2['k'] * cart_2[0]  # k1*x1+k2*x2
    xhat_2 = pars_1['k'] * cart_1[1] + pars_2['k'] * cart_2[1]  # k1*y1+k2*y2
    xhat_3 = pars_1['k'] * cart_1[2] + pars_2['k'] * cart_2[2]  # k1*z1+k2*z2
    Rw = np.sqrt(xhat_1**2 + xhat_2**2 + xhat_3**2)
    return 2 * (Sw - Rw)


def vgp_di(plat, plong, slat, slong):
    """
    Converts a pole position (pole latitude, pole longitude) to a direction
    (declination, inclination) at a given location (slat, slong) assuming a
    dipolar field.

    Parameters
    ----------
    plat : latitude of pole (vgp latitude)
    plong : longitude of pole (vgp longitude)
    slat : latitude of site
    slong : longitude of site

    Returns
    -------
    dec,inc : tuple of declination and inclination
    """
    plong = plong % 360
    slong = slong % 360
    signdec = 1.
    delphi = abs(plong - slong)
    if delphi != 0:
        signdec = (plong - slong) / delphi
    if slat == 90.:
        slat = 89.99
    thetaS = np.radians(90. - slat)
    thetaP = np.radians(90. - plat)
    delphi = np.radians(delphi)
    cosp = np.cos(thetaS) * np.cos(thetaP) + np.sin(thetaS) * \
        np.sin(thetaP) * np.cos(delphi)
    thetaM = np.arccos(cosp)
    cosd = (np.cos(thetaP) - np.cos(thetaM) *
                    np.cos(thetaS)) / (np.sin(thetaM) * np.sin(thetaS))
    C = abs(1. - cosd**2)
    if C != 0:
        dec = -np.arctan(cosd/np.sqrt(abs(C))) + (np.pi/2.)
    else:
        dec = np.arccos(cosd)
    if -np.pi < signdec * delphi and signdec < 0:
        dec = 2. * np.pi - dec  # checking quadrant
    if signdec * delphi > np.pi:
        dec = 2. * np.pi - dec
    dec = np.degrees(dec) % 360.
    inc = np.degrees(np.arctan2(2. * np.cos(thetaM), np.sin(thetaM)))
    return dec, inc


def watsonsV(Dir1, Dir2):
    """
    Calculates Watson's V statistic for two sets of directions
    """
    counter, NumSims = 0, 500
#
# first calculate the fisher means and cartesian coordinates of each set of Directions
#
    pars_1 = fisher_mean(Dir1)
    pars_2 = fisher_mean(Dir2)
#
# get V statistic for these
#
    V = vfunc(pars_1, pars_2)
#
# do monte carlo simulation of datasets with same kappas, but common mean
#
    Vp = []  # set of Vs from simulations
    print("Doing ", NumSims, " simulations")
    for k in range(NumSims):
        counter += 1
        if counter == 50:
            print(k + 1)
            counter = 0
        Dirp = []
# get a set of N1 fisher distributed vectors with k1, calculate fisher stats
        for i in range(pars_1["n"]):
            Dirp.append(fshdev(pars_1["k"]))
        pars_p1 = fisher_mean(Dirp)
# get a set of N2 fisher distributed vectors with k2, calculate fisher stats
        Dirp = []
        for i in range(pars_2["n"]):
            Dirp.append(fshdev(pars_2["k"]))
        pars_p2 = fisher_mean(Dirp)
# get the V for these
        Vk = vfunc(pars_p1, pars_p2)
        Vp.append(Vk)
#
# sort the Vs, get Vcrit (95th one)
#
    Vp.sort()
    k = int(.95 * NumSims)
    return V, Vp[k]


def dimap(D, I):
    """
    Function to map directions  to x,y pairs in equal area projection.

    Parameters
    ----------
    D : list or array of declinations (as float)
    I : list or array or inclinations (as float)

    Returns
    -------
    XY : x, y values of directions for equal area projection [x,y]
    """
    try:
        D = float(D)
        I = float(I)
    except TypeError:  # is an array
        return dimap_V(D, I)
# DEFINE FUNCTION VARIABLES
    # initialize equal area projection x,y
    XY = [0., 0.]

# GET CARTESIAN COMPONENTS OF INPUT DIRECTION
    X = dir2cart([D, I, 1.])

# CHECK IF Z = 1 AND ABORT
    if X[2] == 1.0:
        return XY                       # return [0,0]

# TAKE THE ABSOLUTE VALUE OF Z
    if X[2] < 0:
        # this only works on lower hemisphere projections
        X[2] = -X[2]

# CALCULATE THE X,Y COORDINATES FOR THE EQUAL AREA PROJECTION
    # from Collinson 1983
    R = np.sqrt(1. - X[2]) / (np.sqrt(X[0]**2 + X[1]**2))
    XY[1], XY[0] = X[0] * R, X[1] * R

# RETURN XY[X,Y]
    return XY


def dimap_V(D, I):
    """
    Maps declinations and inclinations into equal area projections.

    Parameters 
    ----------
    D, I : numpy arrays
    
    Returns
    -------
    XY : array of equal area projections
    
    Examples
    --------
    >>> pmag.dimap_V([35,60,20],[70,80,-10])
    array([[0.140856382055789, 0.20116376126988 ],
       [0.106743548942519, 0.061628416716219],
       [0.310909633795401, 0.85421719834377 ]])
    """
# GET CARTESIAN COMPONENTS OF INPUT DIRECTION
    DI = np.array([D, I]).transpose()
    X = dir2cart(DI).transpose()
# CALCULATE THE X,Y COORDINATES FOR THE EQUAL AREA PROJECTION
    # from Collinson 1983
    R = np.sqrt(1. - abs(X[2]))/(np.sqrt(X[0]**2 + X[1]**2))
    XY = np.array([X[1] * R, X[0] * R]).transpose()

# RETURN XY[X,Y]
    return XY


def getmeths(method_type):
    """
    Returns MagIC method codes available for a given type.
    
    Parameters
    ----------
    method_type : str
    
    Returns
    -------
    meths : specified methods codes for the given type 
    """
    meths = []
    if method_type == 'GM':
        meths.append('GM-PMAG-APWP')
        meths.append('GM-ARAR')
        meths.append('GM-ARAR-AP')
        meths.append('GM-ARAR-II')
        meths.append('GM-ARAR-NI')
        meths.append('GM-ARAR-TF')
        meths.append('GM-CC-ARCH')
        meths.append('GM-CC-ARCHMAG')
        meths.append('GM-C14')
        meths.append('GM-FOSSIL')
        meths.append('GM-FT')
        meths.append('GM-INT-L')
        meths.append('GM-INT-S')
        meths.append('GM-ISO')
        meths.append('GM-KAR')
        meths.append('GM-PMAG-ANOM')
        meths.append('GM-PMAG-POL')
        meths.append('GM-PBPB')
        meths.append('GM-RATH')
        meths.append('GM-RBSR')
        meths.append('GM-RBSR-I')
        meths.append('GM-RBSR-MA')
        meths.append('GM-SMND')
        meths.append('GM-SMND-I')
        meths.append('GM-SMND-MA')
        meths.append('GM-CC-STRAT')
        meths.append('GM-LUM-TH')
        meths.append('GM-UPA')
        meths.append('GM-UPB')
        meths.append('GM-UTH')
        meths.append('GM-UTHHE')
    else:
        pass
    return meths


def first_up(ofile, Rec, file_type):
    """
    Writes the header for a MagIC template file.
    """
    keylist = []
    pmag_out = open(ofile, 'a')
    outstring = "tab \t" + file_type + "\n"
    pmag_out.write(outstring)
    keystring = ""
    for key in list(Rec.keys()):
        keystring = keystring + '\t' + key
        keylist.append(key)
    keystring = keystring + '\n'
    pmag_out.write(keystring[1:])
    pmag_out.close()
    return keylist


# returns dictionary with average intensities from list of arbitrary
# dictinaries.
def average_int(data, keybase, outkey):
    Ints, DataRec = [], {}
    for r in data:
        Ints.append(float(r[keybase + '_int']))
    if len(Ints) > 1:
        b, sig = gausspars(Ints)
        sigperc = 100. * sig / b
        DataRec[outkey + "_int_sigma"] = '%8.3e ' % (sig)
        DataRec[outkey + "_int_sigma_perc"] = '%5.1f ' % (sigperc)
    else:  # if only one, just copy over specimen data
        b = Ints[0]
        DataRec[outkey + "_int_sigma"] = ''
        DataRec[outkey + "_int_sigma_perc"] = ''
    DataRec[outkey + "_int"] = '%8.3e ' % (b)
    DataRec[outkey + "_int_n"] = '%i ' % (len(data))
    return DataRec


def get_age(Rec, sitekey, keybase, Ages, DefaultAge):
    """
    Finds the age record for a given site.
    """
    site = Rec[sitekey]
    gotone = 0
    if len(Ages) > 0:
        for agerec in Ages:
            if agerec["er_site_name"] == site:
                if "age" in list(agerec.keys()) and agerec["age"] != "":
                    Rec[keybase + "age"] = agerec["age"]
                    gotone = 1
                if "age_unit" in list(agerec.keys()):
                    Rec[keybase + "age_unit"] = agerec["age_unit"]
                if "age_sigma" in list(agerec.keys()):
                    Rec[keybase + "age_sigma"] = agerec["age_sigma"]
    if gotone == 0 and len(DefaultAge) > 1:
        sigma = 0.5 * (float(DefaultAge[1]) - float(DefaultAge[0]))
        age = float(DefaultAge[0]) + sigma
        Rec[keybase + "age"] = '%10.4e' % (age)
        Rec[keybase + "age_sigma"] = '%10.4e' % (sigma)
        Rec[keybase + "age_unit"] = DefaultAge[2]
    return Rec
#


def gaussdev(mean, sigma, N=1, random_seed=None):
    """
    Generate random samples drawn from a Gaussian (normal) distribution.

    This function samples from a normal distribution with a specified mean and
    standard deviation, returning a NumPy array of length ``N``.

    Parameters
    ----------
    mean : float
        Mean (center) of the normal distribution.
    sigma : float
        Standard deviation of the normal distribution.
    N : int, optional
        Number of random samples to generate. Defaults to 1.
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    ndarray
        NumPy array of length ``N`` containing random samples drawn from the
        specified normal distribution. If ``N=1``, the returned array has shape
        ``(1,)``.

    Notes
    -----
    This function is a thin convenience wrapper around ``numpy.random.normal``.
    Its primary purpose is to provide a default of ``N=1`` and to ensure that
    the return value is always a NumPy array, even when generating a single
    sample. Pass an integer ``random_seed`` for reproducible results.

    Examples
    --------
    Generate six samples from a normal distribution with mean 5.5 and standard
    deviation 1.2:

    >>> pmag.gaussdev(5.5, 1.2, 6, random_seed=42)
    array([6.096056983613479, 5.334082838594578, 6.277226245720831,
        7.327635827689631, 5.219015950331997, 5.219035651660984])

    Generate a single sample:

    >>> pmag.gaussdev(5.5, 1.2, 1, random_seed=42)
    array([6.096056983613479])
    """
    rng = _resolve_rng(random_seed)
    return rng.normal(mean, sigma, N)


def get_unf(N=100, random_seed=None):
    """
    Generates N uniformly distributed directions
    using the way described in Fisher et al. (1987).

    Parameters
    ----------
    N : number of directions, default is 100
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    array of nested dec, inc pairs

    Examples
    --------
    >>> pmag.get_unf(5)
    array([[ 62.916547703466684, -30.751721919151798],
       [145.94851610484855 ,  76.45636268514875 ],
       [312.61910867788174 , -67.24338629811932 ],
       [ 61.71574344812653 ,  -4.005335509042522],
       [ 15.867001505749716,  -1.404412703673322]])
    """
    rng = _resolve_rng(random_seed)
# get uniform directions  [dec,inc]
    z = rng.uniform(-1., 1., size=N)
    t = rng.uniform(0., 360., size=N)  # decs
    i = np.arcsin(z) * 180. / np.pi  # incs
    return np.array([t, i]).transpose()

# def get_unf(N): #Jeff's way
    """
     subroutine to retrieve N uniformly distributed directions
    """
#    nmax,k=5550,66   # initialize stuff for uniform distribution
#    di,xn,yn,zn=[],[],[],[]
##
# get uniform direcctions (x,y,z)
#    for  i in range(1,k):
#        m = int(2*float(k)*np.sin(np.pi*float(i)/float(k)))
#        for j in range(m):
#            x=np.sin(np.pi*float(i)/float(k))*np.cos(2.*np.pi*float(j)/float(m))
#            y=np.sin(np.pi*float(i)/float(k))*np.sin(2.*np.pi*float(j)/float(m))
#            z=np.cos(np.pi*float(i)/float(k))
#            r=np.sqrt(x**2+y**2+z**2)
#            xn.append(x/r)
#            yn.append(y/r)
#            zn.append(z/r)
##
# select N random phi/theta from unf dist.
#
#    while len(di)<N:
#        ind=random.randint(0,len(xn)-1)
#        dir=cart2dir((xn[ind],yn[ind],zn[ind]))
#        di.append([dir[0],dir[1]])
#    return di
##


def s2a(s):
    """
    Convert 6 element "s" list to 3x3 a matrix (see Tauxe 1998). 
    
    Parameters
    ----------
    s : six element list of floats
    
    Returns 
    -------
    a : 3x3 matrix as an array
    
    Examples 
    --------
    >>> pmag.s2a([1,2,3,4,5,6])
    array([[1., 4., 6.],
       [4., 2., 5.],
       [6., 5., 3.]], dtype=float32)
    """
    a = np.zeros((3, 3,), 'f')  # make the a matrix
    for i in range(3):
        a[i][i] = s[i]
    a[0][1], a[1][0] = s[3], s[3]
    a[1][2], a[2][1] = s[4], s[4]
    a[0][2], a[2][0] = s[5], s[5]
    return a
#


def a2s(a):
    """
    Convert 3x3 a matrix to 6 element "s" list  (see Tauxe 1998).
    
    Parameters
    ----------
    a : 3x3 matrix as an array
    
    Returns
    -------
    s : list of six elements based on a
    
    Examples
    --------
    >>> pmag.a2s([[1, 4, 6],
                  [4, 2, 5],
                  [6, 5, 3]])
    array([1., 2., 3., 4., 5., 6.], dtype=float32)
    """
    s = np.zeros((6,), 'f')  # make the a matrix
    for i in range(3):
        s[i] = a[i][i]
    s[3] = a[0][1]
    s[4] = a[1][2]
    s[5] = a[0][2]
    return s


def doseigs(s):
    """
    Convert s format for eigenvalues and eigenvectors.

    Parameters
    ----------
    s : the six tensor elements as a list 
        (s=[x11,x22,x33,x12,x23,x13])

    Returns
    -------
    A three element array and a nested list of dec, inc pairs
    tau : three element array ([t1,t2,t3])
        tau is a list of the eigenvalues, normalized by the absolute value of
        the trace, in decreasing order: for a negative trace (a diamagnetic
        susceptibility) they are negative and t1 is the least negative
    V : second array ([[V1_dec,V1_inc],[V2_dec,V2_inc],[V3_dec,V3_inc]])
        is an list of the eigenvector directions
        
    Examples
    --------
    >>> pmag.doseigs([1,2,3,4,5,6])
    ([2.0213989019565983, -0.3389652269921433, -0.6824336749644551],
     [[44.5969691682584, 40.451229138625685],
      [295.45006627456917, 21.04129007306957],
      [185.08075250341668, 42.138918159055486]])
    """
#
    s = np.asarray(s, dtype=float)  # the a matrix of Tauxe (1998), in float64
    A = np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])
    evalues, evectors = np.linalg.eigh(A)
    normalized = evalues / abs(np.trace(A))
    order = np.argsort(normalized, kind='stable')[::-1]  # descending, as tauV
    tau = [float(t) for t in normalized[order]]
    V = [evectors[:, k] for k in order]
    Vdirs = []
    for v in V:  # convert from cartesian to direction
        Vdir = cart2dir(v)
        if Vdir[1] < 0:
            Vdir[1] = -Vdir[1]
            Vdir[0] = (Vdir[0] + 180.) % 360.
        Vdirs.append([Vdir[0], Vdir[1]])
    return tau, Vdirs
#
#


def doeigs_s(tau, Vdirs):
    """
    Gets elements of s from eigenvaulues - note that this is very unstable.
     
    Parameters
    ----------
    tau : 3 element array
        list of eigenvalues in decreasing order: [t1,t2,t3]
    V : list of the eigenvector directions
        [[V1_dec,V1_inc],[V2_dec,V2_inc],[V3_dec,V3_inc]]

    Returns
    -------
    The six tensor elements as a list:
        s = [x11,x22,x33,x12,x23,x13]
    
    Examples
    --------
    >>> pmag.doeigs_s([2.2, -0.33, -0.68],
         [[44.59, 40.45],
          [295.45, 21.04],
          [185.08, 42.13]])
    array([0.22194667, 0.3905577 , 0.57749563, 0.7154779 , 0.8923144 ,
       1.0629525 ], dtype=float32)
    """
    t = np.zeros((3, 3,), 'f')  # initialize the tau diagonal matrix
    V = []
    for j in range(3):
        t[j][j] = tau[j]  # diagonalize tau
    for k in range(3):
        V.append(dir2cart([Vdirs[k][0], Vdirs[k][1], 1.0]))
    V = np.transpose(V)
    tmp = np.dot(V, t)
    chi = np.dot(tmp, np.transpose(V))
    return a2s(chi)

#
#


def fcalc(col, row):
    """
    Looks up an F-test stastic from F tables F(col,row), where row is number of degrees of freedom - this is 95% confidence (p=0.05).

    Parameters
    ----------
    col : degrees of freedom column
    row : degrees of freedom row

    Returns
    -------
    F : value for 95% confidence from the F-table
    
    Examples
    --------
    >>> pmag.fcalc(3,4.8)
    6.5915
    """
#
    if row > 200:
        row = 200
    if col > 20:
        col = 20
    ftest = np.array([[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
                      [1, 161.469, 199.493, 215.737, 224.5, 230.066, 234.001, 236.772, 238.949, 240.496, 241.838,
                       242.968, 243.88, 244.798, 245.26, 245.956, 246.422, 246.89, 247.36, 247.596, 248.068],
                      [2, 18.5128, 18.9995, 19.1642, 19.2467, 19.2969, 19.3299, 19.3536, 19.371, 19.3852, 19.3963,
                       19.4043, 19.4122, 19.4186, 19.425, 19.4297, 19.4329, 19.4377, 19.4409, 19.4425, 19.4457],
                      [3, 10.1278, 9.5522, 9.2767, 9.1173, 9.0133, 8.9408, 8.8868, 8.8452, 8.8124, 8.7857,
                       8.7635, 8.7446, 8.7287, 8.715, 8.7028, 8.6923, 8.683, 8.6745, 8.667, 8.6602],
                      [4, 7.7087, 6.9444, 6.5915, 6.3882, 6.2561, 6.1631, 6.0943, 6.0411, 5.9988, 5.9644,
                       5.9359, 5.9117, 5.8912, 5.8733, 5.8578, 5.844, 5.8319, 5.8211, 5.8113, 5.8025],
                      [5, 6.608, 5.7861, 5.4095, 5.1922, 5.0503, 4.9503, 4.8759, 4.8184, 4.7725, 4.735,
                       4.7039, 4.6777, 4.6552, 4.6358, 4.6187, 4.6038, 4.5904, 4.5785, 4.5679, 4.5581],
                      [6, 5.9874, 5.1433, 4.757, 4.5337, 4.3874, 4.2838, 4.2067, 4.1468, 4.099, 4.06,
                       4.0275, 3.9999, 3.9764, 3.956, 3.9381, 3.9223, 3.9083, 3.8957, 3.8844, 3.8742],
                      [7, 5.5914, 4.7374, 4.3469, 4.1204, 3.9715, 3.866, 3.787, 3.7257, 3.6767, 3.6366,
                       3.603, 3.5747, 3.5504, 3.5292, 3.5107, 3.4944, 3.4799, 3.4669, 3.4552, 3.4445],
                      [8, 5.3177, 4.459, 4.0662, 3.8378, 3.6875, 3.5806, 3.5004, 3.4381, 3.3881, 3.3472,
                       3.313, 3.2839, 3.259, 3.2374, 3.2184, 3.2017, 3.1867, 3.1733, 3.1613, 3.1503],
                      [9, 5.1174, 4.2565, 3.8626, 3.6331, 3.4817, 3.3738, 3.2928, 3.2296, 3.1789, 3.1373,
                       3.1025, 3.0729, 3.0475, 3.0255, 3.0061, 2.989, 2.9737, 2.96, 2.9476, 2.9365],
                      [10, 4.9647, 4.1028, 3.7083, 3.4781, 3.3258, 3.2171, 3.1355, 3.0717, 3.0204, 2.9782,
                       2.9429, 2.913, 2.8872, 2.8648, 2.845, 2.8276, 2.812, 2.7981, 2.7855, 2.774],
                      [11, 4.8443, 3.9823, 3.5875, 3.3567, 3.2039, 3.0946, 3.0123, 2.948, 2.8962, 2.8536,
                       2.8179, 2.7876, 2.7614, 2.7386, 2.7186, 2.7009, 2.6851, 2.6709, 2.6581, 2.6464],
                      [12, 4.7472, 3.8853, 3.4903, 3.2592, 3.1059, 2.9961, 2.9134, 2.8486, 2.7964, 2.7534,
                       2.7173, 2.6866, 2.6602, 2.6371, 2.6169, 2.5989, 2.5828, 2.5684, 2.5554, 2.5436],
                      [13, 4.6672, 3.8055, 3.4106, 3.1791, 3.0255, 2.9153, 2.8321, 2.7669, 2.7144, 2.6711,
                       2.6347, 2.6037, 2.5769, 2.5536, 2.5331, 2.5149, 2.4987, 2.4841, 2.4709, 2.4589],
                      [14, 4.6001, 3.7389, 3.3439, 3.1122, 2.9582, 2.8477, 2.7642, 2.6987, 2.6458, 2.6021,
                       2.5655, 2.5343, 2.5073, 2.4837, 2.463, 2.4446, 2.4282, 2.4134, 2.4, 2.3879],
                      [15, 4.543, 3.6824, 3.2874, 3.0555, 2.9013, 2.7905, 2.7066, 2.6408, 2.5877, 2.5437,
                       2.5068, 2.4753, 2.4481, 2.4244, 2.4034, 2.3849, 2.3683, 2.3533, 2.3398, 2.3275],
                      [16, 4.494, 3.6337, 3.2389, 3.0069, 2.8524, 2.7413, 2.6572, 2.5911, 2.5377, 2.4935,
                       2.4564, 2.4247, 2.3973, 2.3733, 2.3522, 2.3335, 2.3167, 2.3016, 2.288, 2.2756],
                      [17, 4.4513, 3.5916, 3.1968, 2.9647, 2.81, 2.6987, 2.6143, 2.548, 2.4943, 2.4499,
                       2.4126, 2.3807, 2.3531, 2.329, 2.3077, 2.2888, 2.2719, 2.2567, 2.2429, 2.2303],
                      [18, 4.4139, 3.5546, 3.1599, 2.9278, 2.7729, 2.6613, 2.5767, 2.5102, 2.4563, 2.4117,
                       2.3742, 2.3421, 2.3143, 2.29, 2.2686, 2.2496, 2.2325, 2.2172, 2.2033, 2.1906],
                      [19, 4.3808, 3.5219, 3.1274, 2.8951, 2.7401, 2.6283, 2.5435, 2.4768, 2.4227, 2.378,
                       2.3402, 2.308, 2.28, 2.2556, 2.2341, 2.2149, 2.1977, 2.1823, 2.1683, 2.1555],
                      [20, 4.3512, 3.4928, 3.0984, 2.8661, 2.7109, 2.599, 2.514, 2.4471, 2.3928, 2.3479,
                       2.31, 2.2776, 2.2495, 2.2249, 2.2033, 2.184, 2.1667, 2.1511, 2.137, 2.1242],
                      [21, 4.3248, 3.4668, 3.0725, 2.8401, 2.6848, 2.5727, 2.4876, 2.4205, 2.3661, 2.3209,
                       2.2829, 2.2504, 2.2222, 2.1975, 2.1757, 2.1563, 2.1389, 2.1232, 2.109, 2.096],
                      [22, 4.3009, 3.4434, 3.0492, 2.8167, 2.6613, 2.5491, 2.4638, 2.3965, 2.3419, 2.2967,
                       2.2585, 2.2258, 2.1975, 2.1727, 2.1508, 2.1313, 2.1138, 2.098, 2.0837, 2.0707],
                      [23, 4.2794, 3.4221, 3.028, 2.7955, 2.64, 2.5276, 2.4422, 2.3748, 2.3201, 2.2747,
                       2.2364, 2.2036, 2.1752, 2.1503, 2.1282, 2.1086, 2.091, 2.0751, 2.0608, 2.0476],
                      [24, 4.2597, 3.4029, 3.0088, 2.7763, 2.6206, 2.5082, 2.4226, 2.3551, 2.3003, 2.2547,
                       2.2163, 2.1834, 2.1548, 2.1298, 2.1077, 2.088, 2.0703, 2.0543, 2.0399, 2.0267],
                      [25, 4.2417, 3.3852, 2.9913, 2.7587, 2.603, 2.4904, 2.4047, 2.3371, 2.2821, 2.2365,
                       2.1979, 2.1649, 2.1362, 2.1111, 2.0889, 2.0691, 2.0513, 2.0353, 2.0207, 2.0075],
                      [26, 4.2252, 3.369, 2.9752, 2.7426, 2.5868, 2.4741, 2.3883, 2.3205, 2.2655, 2.2197,
                       2.1811, 2.1479, 2.1192, 2.094, 2.0716, 2.0518, 2.0339, 2.0178, 2.0032, 1.9898],
                      [27, 4.21, 3.3542, 2.9603, 2.7277, 2.5719, 2.4591, 2.3732, 2.3053, 2.2501, 2.2043,
                       2.1656, 2.1323, 2.1035, 2.0782, 2.0558, 2.0358, 2.0179, 2.0017, 1.987, 1.9736],
                      [28, 4.196, 3.3404, 2.9467, 2.7141, 2.5581, 2.4453, 2.3592, 2.2913, 2.236, 2.1901,
                       2.1512, 2.1179, 2.0889, 2.0636, 2.0411, 2.021, 2.0031, 1.9868, 1.972, 1.9586],
                      [29, 4.1829, 3.3276, 2.9341, 2.7014, 2.5454, 2.4324, 2.3463, 2.2783, 2.2229, 2.1768,
                       2.1379, 2.1045, 2.0755, 2.05, 2.0275, 2.0074, 1.9893, 1.973, 1.9582, 1.9446],
                      [30, 4.1709, 3.3158, 2.9223, 2.6896, 2.5335, 2.4205, 2.3343, 2.2662, 2.2107, 2.1646,
                       2.1255, 2.0921, 2.0629, 2.0374, 2.0148, 1.9946, 1.9765, 1.9601, 1.9452, 1.9317],
                      [31, 4.1597, 3.3048, 2.9113, 2.6787, 2.5225, 2.4094, 2.3232, 2.2549, 2.1994, 2.1531,
                       2.1141, 2.0805, 2.0513, 2.0257, 2.003, 1.9828, 1.9646, 1.9481, 1.9332, 1.9196],
                      [32, 4.1491, 3.2945, 2.9011, 2.6684, 2.5123, 2.3991, 2.3127, 2.2444, 2.1888, 2.1425,
                       2.1033, 2.0697, 2.0404, 2.0147, 1.992, 1.9717, 1.9534, 1.9369, 1.9219, 1.9083],
                      [33, 4.1392, 3.2849, 2.8915, 2.6589, 2.5027, 2.3894, 2.303, 2.2346, 2.1789, 2.1325,
                       2.0933, 2.0596, 2.0302, 2.0045, 1.9817, 1.9613, 1.943, 1.9264, 1.9114, 1.8977],
                      [34, 4.13, 3.2759, 2.8826, 2.6499, 2.4936, 2.3803, 2.2938, 2.2253, 2.1696, 2.1231,
                       2.0838, 2.05, 2.0207, 1.9949, 1.972, 1.9516, 1.9332, 1.9166, 1.9015, 1.8877],
                      [35, 4.1214, 3.2674, 2.8742, 2.6415, 2.4851, 2.3718, 2.2852, 2.2167, 2.1608, 2.1143,
                       2.0749, 2.0411, 2.0117, 1.9858, 1.9629, 1.9424, 1.924, 1.9073, 1.8922, 1.8784],
                      [36, 4.1132, 3.2594, 2.8663, 2.6335, 2.4771, 2.3637, 2.2771, 2.2085, 2.1526, 2.1061,
                       2.0666, 2.0327, 2.0032, 1.9773, 1.9543, 1.9338, 1.9153, 1.8986, 1.8834, 1.8696],
                      [37, 4.1055, 3.2519, 2.8588, 2.6261, 2.4696, 2.3562, 2.2695, 2.2008, 2.1449, 2.0982,
                       2.0587, 2.0248, 1.9952, 1.9692, 1.9462, 1.9256, 1.9071, 1.8904, 1.8752, 1.8613],
                      [38, 4.0981, 3.2448, 2.8517, 2.619, 2.4625, 2.349, 2.2623, 2.1935, 2.1375, 2.0909,
                       2.0513, 2.0173, 1.9877, 1.9617, 1.9386, 1.9179, 1.8994, 1.8826, 1.8673, 1.8534],
                      [39, 4.0913, 3.2381, 2.8451, 2.6123, 2.4558, 2.3422, 2.2555, 2.1867, 2.1306, 2.0839,
                       2.0442, 2.0102, 1.9805, 1.9545, 1.9313, 1.9107, 1.8921, 1.8752, 1.8599, 1.8459],
                      [40, 4.0848, 3.2317, 2.8388, 2.606, 2.4495, 2.3359, 2.249, 2.1802, 2.124, 2.0773,
                       2.0376, 2.0035, 1.9738, 1.9476, 1.9245, 1.9038, 1.8851, 1.8682, 1.8529, 1.8389],
                      [41, 4.0786, 3.2257, 2.8328, 2.6, 2.4434, 2.3298, 2.2429, 2.174, 2.1178, 2.071,
                       2.0312, 1.9971, 1.9673, 1.9412, 1.9179, 1.8972, 1.8785, 1.8616, 1.8462, 1.8321],
                      [42, 4.0727, 3.2199, 2.8271, 2.5943, 2.4377, 2.324, 2.2371, 2.1681, 2.1119, 2.065,
                       2.0252, 1.991, 1.9612, 1.935, 1.9118, 1.8909, 1.8722, 1.8553, 1.8399, 1.8258],
                      [43, 4.067, 3.2145, 2.8216, 2.5888, 2.4322, 2.3185, 2.2315, 2.1625, 2.1062, 2.0593,
                       2.0195, 1.9852, 1.9554, 1.9292, 1.9059, 1.885, 1.8663, 1.8493, 1.8338, 1.8197],
                      [44, 4.0617, 3.2093, 2.8165, 2.5837, 2.4271, 2.3133, 2.2262, 2.1572, 2.1009, 2.0539,
                       2.014, 1.9797, 1.9499, 1.9236, 1.9002, 1.8794, 1.8606, 1.8436, 1.8281, 1.8139],
                      [45, 4.0566, 3.2043, 2.8115, 2.5787, 2.4221, 2.3083, 2.2212, 2.1521, 2.0958, 2.0487,
                       2.0088, 1.9745, 1.9446, 1.9182, 1.8949, 1.874, 1.8551, 1.8381, 1.8226, 1.8084],
                      [46, 4.0518, 3.1996, 2.8068, 2.574, 2.4174, 2.3035, 2.2164, 2.1473, 2.0909, 2.0438,
                       2.0039, 1.9695, 1.9395, 1.9132, 1.8898, 1.8688, 1.85, 1.8329, 1.8173, 1.8031],
                      [47, 4.0471, 3.1951, 2.8024, 2.5695, 2.4128, 2.299, 2.2118, 2.1427, 2.0862, 2.0391,
                       1.9991, 1.9647, 1.9347, 1.9083, 1.8849, 1.8639, 1.845, 1.8279, 1.8123, 1.798],
                      [48, 4.0426, 3.1907, 2.7981, 2.5653, 2.4085, 2.2946, 2.2074, 2.1382, 2.0817, 2.0346,
                       1.9946, 1.9601, 1.9301, 1.9037, 1.8802, 1.8592, 1.8402, 1.8231, 1.8075, 1.7932],
                      [49, 4.0384, 3.1866, 2.7939, 2.5611, 2.4044, 2.2904, 2.2032, 2.134, 2.0774, 2.0303,
                       1.9902, 1.9558, 1.9257, 1.8992, 1.8757, 1.8547, 1.8357, 1.8185, 1.8029, 1.7886],
                      [50, 4.0343, 3.1826, 2.79, 2.5572, 2.4004, 2.2864, 2.1992, 2.1299, 2.0734, 2.0261,
                       1.9861, 1.9515, 1.9214, 1.8949, 1.8714, 1.8503, 1.8313, 1.8141, 1.7985, 1.7841],
                      [51, 4.0303, 3.1788, 2.7862, 2.5534, 2.3966, 2.2826, 2.1953, 2.126, 2.0694, 2.0222,
                       1.982, 1.9475, 1.9174, 1.8908, 1.8673, 1.8462, 1.8272, 1.8099, 1.7942, 1.7798],
                      [52, 4.0266, 3.1752, 2.7826, 2.5498, 2.3929, 2.2789, 2.1916, 2.1223, 2.0656, 2.0184,
                       1.9782, 1.9436, 1.9134, 1.8869, 1.8633, 1.8422, 1.8231, 1.8059, 1.7901, 1.7758],
                      [53, 4.023, 3.1716, 2.7791, 2.5463, 2.3894, 2.2754, 2.1881, 2.1187, 2.062, 2.0147,
                       1.9745, 1.9399, 1.9097, 1.8831, 1.8595, 1.8383, 1.8193, 1.802, 1.7862, 1.7718],
                      [54, 4.0196, 3.1683, 2.7757, 2.5429, 2.3861, 2.272, 2.1846, 2.1152, 2.0585, 2.0112,
                       1.971, 1.9363, 1.9061, 1.8795, 1.8558, 1.8346, 1.8155, 1.7982, 1.7825, 1.768],
                      [55, 4.0162, 3.165, 2.7725, 2.5397, 2.3828, 2.2687, 2.1813, 2.1119, 2.0552, 2.0078,
                       1.9676, 1.9329, 1.9026, 1.876, 1.8523, 1.8311, 1.812, 1.7946, 1.7788, 1.7644],
                      [56, 4.0129, 3.1618, 2.7694, 2.5366, 2.3797, 2.2656, 2.1781, 2.1087, 2.0519, 2.0045,
                       1.9642, 1.9296, 1.8993, 1.8726, 1.8489, 1.8276, 1.8085, 1.7912, 1.7753, 1.7608],
                      [57, 4.0099, 3.1589, 2.7665, 2.5336, 2.3767, 2.2625, 2.1751, 2.1056, 2.0488, 2.0014,
                       1.9611, 1.9264, 1.896, 1.8693, 1.8456, 1.8244, 1.8052, 1.7878, 1.772, 1.7575],
                      [58, 4.0069, 3.1559, 2.7635, 2.5307, 2.3738, 2.2596, 2.1721, 2.1026, 2.0458, 1.9983,
                       1.958, 1.9233, 1.8929, 1.8662, 1.8424, 1.8212, 1.802, 1.7846, 1.7687, 1.7542],
                      [59, 4.0039, 3.1531, 2.7608, 2.5279, 2.371, 2.2568, 2.1693, 2.0997, 2.0429, 1.9954,
                       1.9551, 1.9203, 1.8899, 1.8632, 1.8394, 1.8181, 1.7989, 1.7815, 1.7656, 1.751],
                      [60, 4.0012, 3.1504, 2.7581, 2.5252, 2.3683, 2.254, 2.1665, 2.097, 2.0401, 1.9926,
                       1.9522, 1.9174, 1.887, 1.8603, 1.8364, 1.8151, 1.7959, 1.7784, 1.7625, 1.748],
                      [61, 3.9985, 3.1478, 2.7555, 2.5226, 2.3657, 2.2514, 2.1639, 2.0943, 2.0374, 1.9899,
                       1.9495, 1.9146, 1.8842, 1.8574, 1.8336, 1.8122, 1.793, 1.7755, 1.7596, 1.745],
                      [62, 3.9959, 3.1453, 2.753, 2.5201, 2.3631, 2.2489, 2.1613, 2.0917, 2.0348, 1.9872,
                       1.9468, 1.9119, 1.8815, 1.8547, 1.8308, 1.8095, 1.7902, 1.7727, 1.7568, 1.7422],
                      [63, 3.9934, 3.1428, 2.7506, 2.5176, 2.3607, 2.2464, 2.1588, 2.0892, 2.0322, 1.9847,
                       1.9442, 1.9093, 1.8789, 1.852, 1.8282, 1.8068, 1.7875, 1.77, 1.754, 1.7394],
                      [64, 3.9909, 3.1404, 2.7482, 2.5153, 2.3583, 2.244, 2.1564, 2.0868, 2.0298, 1.9822,
                       1.9417, 1.9068, 1.8763, 1.8495, 1.8256, 1.8042, 1.7849, 1.7673, 1.7514, 1.7368],
                      [65, 3.9885, 3.1381, 2.7459, 2.513, 2.356, 2.2417, 2.1541, 2.0844, 2.0274, 1.9798,
                       1.9393, 1.9044, 1.8739, 1.847, 1.8231, 1.8017, 1.7823, 1.7648, 1.7488, 1.7342],
                      [66, 3.9862, 3.1359, 2.7437, 2.5108, 2.3538, 2.2395, 2.1518, 2.0821, 2.0251, 1.9775,
                       1.937, 1.902, 1.8715, 1.8446, 1.8207, 1.7992, 1.7799, 1.7623, 1.7463, 1.7316],
                      [67, 3.9841, 3.1338, 2.7416, 2.5087, 2.3516, 2.2373, 2.1497, 2.0799, 2.0229, 1.9752,
                       1.9347, 1.8997, 1.8692, 1.8423, 1.8183, 1.7968, 1.7775, 1.7599, 1.7439, 1.7292],
                      [68, 3.9819, 3.1317, 2.7395, 2.5066, 2.3496, 2.2352, 2.1475, 2.0778, 2.0207, 1.973,
                       1.9325, 1.8975, 1.867, 1.84, 1.816, 1.7945, 1.7752, 1.7576, 1.7415, 1.7268],
                      [69, 3.9798, 3.1297, 2.7375, 2.5046, 2.3475, 2.2332, 2.1455, 2.0757, 2.0186, 1.9709,
                       1.9303, 1.8954, 1.8648, 1.8378, 1.8138, 1.7923, 1.7729, 1.7553, 1.7393, 1.7246],
                      [70, 3.9778, 3.1277, 2.7355, 2.5027, 2.3456, 2.2312, 2.1435, 2.0737, 2.0166, 1.9689,
                       1.9283, 1.8932, 1.8627, 1.8357, 1.8117, 1.7902, 1.7707, 1.7531, 1.7371, 1.7223],
                      [71, 3.9758, 3.1258, 2.7336, 2.5007, 2.3437, 2.2293, 2.1415, 2.0717, 2.0146, 1.9669,
                       1.9263, 1.8912, 1.8606, 1.8336, 1.8096, 1.7881, 1.7686, 1.751, 1.7349, 1.7202],
                      [72, 3.9739, 3.1239, 2.7318, 2.4989, 2.3418, 2.2274, 2.1397, 2.0698, 2.0127, 1.9649,
                       1.9243, 1.8892, 1.8586, 1.8316, 1.8076, 1.786, 1.7666, 1.7489, 1.7328, 1.7181],
                      [73, 3.9721, 3.1221, 2.73, 2.4971, 2.34, 2.2256, 2.1378, 2.068, 2.0108, 1.9631,
                       1.9224, 1.8873, 1.8567, 1.8297, 1.8056, 1.784, 1.7646, 1.7469, 1.7308, 1.716],
                      [74, 3.9703, 3.1204, 2.7283, 2.4954, 2.3383, 2.2238, 2.1361, 2.0662, 2.009, 1.9612,
                       1.9205, 1.8854, 1.8548, 1.8278, 1.8037, 1.7821, 1.7626, 1.7449, 1.7288, 1.714],
                      [75, 3.9685, 3.1186, 2.7266, 2.4937, 2.3366, 2.2221, 2.1343, 2.0645, 2.0073, 1.9595,
                       1.9188, 1.8836, 1.853, 1.8259, 1.8018, 1.7802, 1.7607, 1.7431, 1.7269, 1.7121],
                      [76, 3.9668, 3.117, 2.7249, 2.4921, 2.3349, 2.2204, 2.1326, 2.0627, 2.0055, 1.9577,
                       1.917, 1.8819, 1.8512, 1.8241, 1.8, 1.7784, 1.7589, 1.7412, 1.725, 1.7102],
                      [77, 3.9651, 3.1154, 2.7233, 2.4904, 2.3333, 2.2188, 2.131, 2.0611, 2.0039, 1.956,
                       1.9153, 1.8801, 1.8494, 1.8223, 1.7982, 1.7766, 1.7571, 1.7394, 1.7232, 1.7084],
                      [78, 3.9635, 3.1138, 2.7218, 2.4889, 2.3318, 2.2172, 2.1294, 2.0595, 2.0022, 1.9544,
                       1.9136, 1.8785, 1.8478, 1.8206, 1.7965, 1.7749, 1.7554, 1.7376, 1.7214, 1.7066],
                      [79, 3.9619, 3.1123, 2.7203, 2.4874, 2.3302, 2.2157, 2.1279, 2.0579, 2.0006, 1.9528,
                       1.912, 1.8769, 1.8461, 1.819, 1.7948, 1.7732, 1.7537, 1.7359, 1.7197, 1.7048],
                      [80, 3.9604, 3.1107, 2.7188, 2.4859, 2.3287, 2.2142, 2.1263, 2.0564, 1.9991, 1.9512,
                       1.9105, 1.8753, 1.8445, 1.8174, 1.7932, 1.7716, 1.752, 1.7342, 1.718, 1.7032],
                      [81, 3.9589, 3.1093, 2.7173, 2.4845, 2.3273, 2.2127, 2.1248, 2.0549, 1.9976, 1.9497,
                       1.9089, 1.8737, 1.8429, 1.8158, 1.7916, 1.77, 1.7504, 1.7326, 1.7164, 1.7015],
                      [82, 3.9574, 3.1079, 2.716, 2.483, 2.3258, 2.2113, 2.1234, 2.0534, 1.9962, 1.9482,
                       1.9074, 1.8722, 1.8414, 1.8143, 1.7901, 1.7684, 1.7488, 1.731, 1.7148, 1.6999],
                      [83, 3.956, 3.1065, 2.7146, 2.4817, 2.3245, 2.2099, 2.122, 2.052, 1.9947, 1.9468,
                       1.906, 1.8707, 1.8399, 1.8127, 1.7886, 1.7669, 1.7473, 1.7295, 1.7132, 1.6983],
                      [84, 3.9546, 3.1051, 2.7132, 2.4803, 2.3231, 2.2086, 2.1206, 2.0506, 1.9933, 1.9454,
                       1.9045, 1.8693, 1.8385, 1.8113, 1.7871, 1.7654, 1.7458, 1.728, 1.7117, 1.6968],
                      [85, 3.9532, 3.1039, 2.7119, 2.479, 2.3218, 2.2072, 2.1193, 2.0493, 1.9919, 1.944,
                       1.9031, 1.8679, 1.8371, 1.8099, 1.7856, 1.7639, 1.7443, 1.7265, 1.7102, 1.6953],
                      [86, 3.9519, 3.1026, 2.7106, 2.4777, 2.3205, 2.2059, 2.118, 2.048, 1.9906, 1.9426,
                       1.9018, 1.8665, 1.8357, 1.8085, 1.7842, 1.7625, 1.7429, 1.725, 1.7088, 1.6938],
                      [87, 3.9506, 3.1013, 2.7094, 2.4765, 2.3193, 2.2047, 2.1167, 2.0467, 1.9893, 1.9413,
                       1.9005, 1.8652, 1.8343, 1.8071, 1.7829, 1.7611, 1.7415, 1.7236, 1.7073, 1.6924],
                      [88, 3.9493, 3.1001, 2.7082, 2.4753, 2.318, 2.2034, 2.1155, 2.0454, 1.9881, 1.94,
                       1.8992, 1.8639, 1.833, 1.8058, 1.7815, 1.7598, 1.7401, 1.7223, 1.706, 1.691],
                      [89, 3.9481, 3.0988, 2.707, 2.4741, 2.3169, 2.2022, 2.1143, 2.0442, 1.9868, 1.9388,
                       1.8979, 1.8626, 1.8317, 1.8045, 1.7802, 1.7584, 1.7388, 1.7209, 1.7046, 1.6896],
                      [90, 3.9469, 3.0977, 2.7058, 2.4729, 2.3157, 2.2011, 2.1131, 2.043, 1.9856, 1.9376,
                       1.8967, 1.8613, 1.8305, 1.8032, 1.7789, 1.7571, 1.7375, 1.7196, 1.7033, 1.6883],
                      [91, 3.9457, 3.0965, 2.7047, 2.4718, 2.3146, 2.1999, 2.1119, 2.0418, 1.9844, 1.9364,
                       1.8955, 1.8601, 1.8292, 1.802, 1.7777, 1.7559, 1.7362, 1.7183, 1.702, 1.687],
                      [92, 3.9446, 3.0955, 2.7036, 2.4707, 2.3134, 2.1988, 2.1108, 2.0407, 1.9833, 1.9352,
                       1.8943, 1.8589, 1.828, 1.8008, 1.7764, 1.7546, 1.735, 1.717, 1.7007, 1.6857],
                      [93, 3.9435, 3.0944, 2.7025, 2.4696, 2.3123, 2.1977, 2.1097, 2.0395, 1.9821, 1.934,
                       1.8931, 1.8578, 1.8269, 1.7996, 1.7753, 1.7534, 1.7337, 1.7158, 1.6995, 1.6845],
                      [94, 3.9423, 3.0933, 2.7014, 2.4685, 2.3113, 2.1966, 2.1086, 2.0385, 1.981, 1.9329,
                       1.892, 1.8566, 1.8257, 1.7984, 1.7741, 1.7522, 1.7325, 1.7146, 1.6982, 1.6832],
                      [95, 3.9412, 3.0922, 2.7004, 2.4675, 2.3102, 2.1955, 2.1075, 2.0374, 1.9799, 1.9318,
                       1.8909, 1.8555, 1.8246, 1.7973, 1.7729, 1.7511, 1.7314, 1.7134, 1.6971, 1.682],
                      [96, 3.9402, 3.0912, 2.6994, 2.4665, 2.3092, 2.1945, 2.1065, 2.0363, 1.9789, 1.9308,
                       1.8898, 1.8544, 1.8235, 1.7961, 1.7718, 1.75, 1.7302, 1.7123, 1.6959, 1.6809],
                      [97, 3.9392, 3.0902, 2.6984, 2.4655, 2.3082, 2.1935, 2.1054, 2.0353, 1.9778, 1.9297,
                       1.8888, 1.8533, 1.8224, 1.7951, 1.7707, 1.7488, 1.7291, 1.7112, 1.6948, 1.6797],
                      [98, 3.9381, 3.0892, 2.6974, 2.4645, 2.3072, 2.1925, 2.1044, 2.0343, 1.9768, 1.9287,
                       1.8877, 1.8523, 1.8213, 1.794, 1.7696, 1.7478, 1.728, 1.71, 1.6936, 1.6786],
                      [99, 3.9371, 3.0882, 2.6965, 2.4636, 2.3062, 2.1916, 2.1035, 2.0333, 1.9758, 1.9277,
                       1.8867, 1.8513, 1.8203, 1.7929, 1.7686, 1.7467, 1.7269, 1.709, 1.6926, 1.6775],
                      [100, 3.9361, 3.0873, 2.6955, 2.4626, 2.3053, 2.1906, 2.1025, 2.0323, 1.9748, 1.9267,
                       1.8857, 1.8502, 1.8193, 1.7919, 1.7675, 1.7456, 1.7259, 1.7079, 1.6915, 1.6764],
                      [101, 3.9352, 3.0864, 2.6946, 2.4617, 2.3044, 2.1897, 2.1016, 2.0314, 1.9739, 1.9257,
                       1.8847, 1.8493, 1.8183, 1.7909, 1.7665, 1.7446, 1.7248, 1.7069, 1.6904, 1.6754],
                      [102, 3.9342, 3.0854, 2.6937, 2.4608, 2.3035, 2.1888, 2.1007, 2.0304, 1.9729, 1.9248,
                       1.8838, 1.8483, 1.8173, 1.7899, 1.7655, 1.7436, 1.7238, 1.7058, 1.6894, 1.6744],
                      [103, 3.9333, 3.0846, 2.6928, 2.4599, 2.3026, 2.1879, 2.0997, 2.0295, 1.972, 1.9238,
                       1.8828, 1.8474, 1.8163, 1.789, 1.7645, 1.7427, 1.7229, 1.7048, 1.6884, 1.6733],
                      [104, 3.9325, 3.0837, 2.692, 2.4591, 2.3017, 2.187, 2.0989, 2.0287, 1.9711, 1.9229,
                       1.8819, 1.8464, 1.8154, 1.788, 1.7636, 1.7417, 1.7219, 1.7039, 1.6874, 1.6723],
                      [105, 3.9316, 3.0828, 2.6912, 2.4582, 2.3009, 2.1861, 2.098, 2.0278, 1.9702, 1.922,
                       1.881, 1.8455, 1.8145, 1.7871, 1.7627, 1.7407, 1.7209, 1.7029, 1.6865, 1.6714],
                      [106, 3.9307, 3.082, 2.6903, 2.4574, 2.3, 2.1853, 2.0971, 2.0269, 1.9694, 1.9212,
                       1.8801, 1.8446, 1.8136, 1.7862, 1.7618, 1.7398, 1.72, 1.702, 1.6855, 1.6704],
                      [107, 3.9299, 3.0812, 2.6895, 2.4566, 2.2992, 2.1845, 2.0963, 2.0261, 1.9685, 1.9203,
                       1.8792, 1.8438, 1.8127, 1.7853, 1.7608, 1.7389, 1.7191, 1.7011, 1.6846, 1.6695],
                      [108, 3.929, 3.0804, 2.6887, 2.4558, 2.2984, 2.1837, 2.0955, 2.0252, 1.9677, 1.9195,
                       1.8784, 1.8429, 1.8118, 1.7844, 1.7599, 1.738, 1.7182, 1.7001, 1.6837, 1.6685],
                      [109, 3.9282, 3.0796, 2.6879, 2.455, 2.2976, 2.1828, 2.0947, 2.0244, 1.9669, 1.9186,
                       1.8776, 1.8421, 1.811, 1.7835, 1.7591, 1.7371, 1.7173, 1.6992, 1.6828, 1.6676],
                      [110, 3.9274, 3.0788, 2.6872, 2.4542, 2.2968, 2.1821, 2.0939, 2.0236, 1.9661, 1.9178,
                       1.8767, 1.8412, 1.8102, 1.7827, 1.7582, 1.7363, 1.7164, 1.6984, 1.6819, 1.6667],
                      [111, 3.9266, 3.0781, 2.6864, 2.4535, 2.2961, 2.1813, 2.0931, 2.0229, 1.9653, 1.917,
                       1.8759, 1.8404, 1.8093, 1.7819, 1.7574, 1.7354, 1.7156, 1.6975, 1.681, 1.6659],
                      [112, 3.9258, 3.0773, 2.6857, 2.4527, 2.2954, 2.1806, 2.0924, 2.0221, 1.9645, 1.9163,
                       1.8751, 1.8396, 1.8085, 1.7811, 1.7566, 1.7346, 1.7147, 1.6967, 1.6802, 1.665],
                      [113, 3.9251, 3.0766, 2.6849, 2.452, 2.2946, 2.1798, 2.0916, 2.0213, 1.9637, 1.9155,
                       1.8744, 1.8388, 1.8077, 1.7803, 1.7558, 1.7338, 1.7139, 1.6958, 1.6793, 1.6642],
                      [114, 3.9243, 3.0758, 2.6842, 2.4513, 2.2939, 2.1791, 2.0909, 2.0206, 1.963, 1.9147,
                       1.8736, 1.8381, 1.8069, 1.7795, 1.755, 1.733, 1.7131, 1.695, 1.6785, 1.6633],
                      [115, 3.9236, 3.0751, 2.6835, 2.4506, 2.2932, 2.1784, 2.0902, 2.0199, 1.9623, 1.914,
                       1.8729, 1.8373, 1.8062, 1.7787, 1.7542, 1.7322, 1.7123, 1.6942, 1.6777, 1.6625],
                      [116, 3.9228, 3.0744, 2.6828, 2.4499, 2.2925, 2.1777, 2.0895, 2.0192, 1.9615, 1.9132,
                       1.8721, 1.8365, 1.8054, 1.7779, 1.7534, 1.7314, 1.7115, 1.6934, 1.6769, 1.6617],
                      [117, 3.9222, 3.0738, 2.6821, 2.4492, 2.2918, 2.177, 2.0888, 2.0185, 1.9608, 1.9125,
                       1.8714, 1.8358, 1.8047, 1.7772, 1.7527, 1.7307, 1.7108, 1.6927, 1.6761, 1.6609],
                      [118, 3.9215, 3.0731, 2.6815, 2.4485, 2.2912, 2.1763, 2.0881, 2.0178, 1.9601, 1.9118,
                       1.8707, 1.8351, 1.804, 1.7765, 1.752, 1.7299, 1.71, 1.6919, 1.6754, 1.6602],
                      [119, 3.9208, 3.0724, 2.6808, 2.4479, 2.2905, 2.1757, 2.0874, 2.0171, 1.9594, 1.9111,
                       1.87, 1.8344, 1.8032, 1.7757, 1.7512, 1.7292, 1.7093, 1.6912, 1.6746, 1.6594],
                      [120, 3.9202, 3.0718, 2.6802, 2.4472, 2.2899, 2.175, 2.0868, 2.0164, 1.9588, 1.9105,
                       1.8693, 1.8337, 1.8026, 1.775, 1.7505, 1.7285, 1.7085, 1.6904, 1.6739, 1.6587],
                      [121, 3.9194, 3.0712, 2.6795, 2.4466, 2.2892, 2.1744, 2.0861, 2.0158, 1.9581, 1.9098,
                       1.8686, 1.833, 1.8019, 1.7743, 1.7498, 1.7278, 1.7078, 1.6897, 1.6732, 1.6579],
                      [122, 3.9188, 3.0705, 2.6789, 2.446, 2.2886, 2.1737, 2.0855, 2.0151, 1.9575, 1.9091,
                       1.868, 1.8324, 1.8012, 1.7736, 1.7491, 1.727, 1.7071, 1.689, 1.6724, 1.6572],
                      [123, 3.9181, 3.0699, 2.6783, 2.4454, 2.288, 2.1731, 2.0849, 2.0145, 1.9568, 1.9085,
                       1.8673, 1.8317, 1.8005, 1.773, 1.7484, 1.7264, 1.7064, 1.6883, 1.6717, 1.6565],
                      [124, 3.9176, 3.0693, 2.6777, 2.4448, 2.2874, 2.1725, 2.0842, 2.0139, 1.9562, 1.9078,
                       1.8667, 1.831, 1.7999, 1.7723, 1.7478, 1.7257, 1.7058, 1.6876, 1.6711, 1.6558],
                      [125, 3.9169, 3.0687, 2.6771, 2.4442, 2.2868, 2.1719, 2.0836, 2.0133, 1.9556, 1.9072,
                       1.866, 1.8304, 1.7992, 1.7717, 1.7471, 1.725, 1.7051, 1.6869, 1.6704, 1.6551],
                      [126, 3.9163, 3.0681, 2.6765, 2.4436, 2.2862, 2.1713, 2.083, 2.0126, 1.955, 1.9066,
                       1.8654, 1.8298, 1.7986, 1.771, 1.7464, 1.7244, 1.7044, 1.6863, 1.6697, 1.6544],
                      [127, 3.9157, 3.0675, 2.6759, 2.443, 2.2856, 2.1707, 2.0824, 2.0121, 1.9544, 1.906,
                       1.8648, 1.8291, 1.7979, 1.7704, 1.7458, 1.7237, 1.7038, 1.6856, 1.669, 1.6538],
                      [128, 3.9151, 3.0669, 2.6754, 2.4424, 2.285, 2.1701, 2.0819, 2.0115, 1.9538, 1.9054,
                       1.8642, 1.8285, 1.7974, 1.7698, 1.7452, 1.7231, 1.7031, 1.685, 1.6684, 1.6531],
                      [129, 3.9145, 3.0664, 2.6749, 2.4419, 2.2845, 2.1696, 2.0813, 2.0109, 1.9532, 1.9048,
                       1.8636, 1.828, 1.7967, 1.7692, 1.7446, 1.7225, 1.7025, 1.6843, 1.6677, 1.6525],
                      [130, 3.914, 3.0659, 2.6743, 2.4414, 2.2839, 2.169, 2.0807, 2.0103, 1.9526, 1.9042,
                       1.863, 1.8273, 1.7962, 1.7685, 1.744, 1.7219, 1.7019, 1.6837, 1.6671, 1.6519],
                      [131, 3.9134, 3.0653, 2.6737, 2.4408, 2.2834, 2.1685, 2.0802, 2.0098, 1.9521, 1.9037,
                       1.8624, 1.8268, 1.7956, 1.768, 1.7434, 1.7213, 1.7013, 1.6831, 1.6665, 1.6513],
                      [132, 3.9129, 3.0648, 2.6732, 2.4403, 2.2829, 2.168, 2.0796, 2.0092, 1.9515, 1.9031,
                       1.8619, 1.8262, 1.795, 1.7674, 1.7428, 1.7207, 1.7007, 1.6825, 1.6659, 1.6506],
                      [133, 3.9123, 3.0642, 2.6727, 2.4398, 2.2823, 2.1674, 2.0791, 2.0087, 1.951, 1.9026,
                       1.8613, 1.8256, 1.7944, 1.7668, 1.7422, 1.7201, 1.7001, 1.6819, 1.6653, 1.65],
                      [134, 3.9118, 3.0637, 2.6722, 2.4392, 2.2818, 2.1669, 2.0786, 2.0082, 1.9504, 1.902,
                       1.8608, 1.8251, 1.7939, 1.7662, 1.7416, 1.7195, 1.6995, 1.6813, 1.6647, 1.6494],
                      [135, 3.9112, 3.0632, 2.6717, 2.4387, 2.2813, 2.1664, 2.0781, 2.0076, 1.9499, 1.9015,
                       1.8602, 1.8245, 1.7933, 1.7657, 1.7411, 1.719, 1.6989, 1.6808, 1.6641, 1.6488],
                      [136, 3.9108, 3.0627, 2.6712, 2.4382, 2.2808, 2.1659, 2.0775, 2.0071, 1.9494, 1.901,
                       1.8597, 1.824, 1.7928, 1.7651, 1.7405, 1.7184, 1.6984, 1.6802, 1.6635, 1.6483],
                      [137, 3.9102, 3.0622, 2.6707, 2.4378, 2.2803, 2.1654, 2.077, 2.0066, 1.9488, 1.9004,
                       1.8592, 1.8235, 1.7922, 1.7646, 1.74, 1.7178, 1.6978, 1.6796, 1.663, 1.6477],
                      [138, 3.9098, 3.0617, 2.6702, 2.4373, 2.2798, 2.1649, 2.0766, 2.0061, 1.9483, 1.8999,
                       1.8586, 1.823, 1.7917, 1.7641, 1.7394, 1.7173, 1.6973, 1.6791, 1.6624, 1.6471],
                      [139, 3.9092, 3.0613, 2.6697, 2.4368, 2.2794, 2.1644, 2.0761, 2.0056, 1.9478, 1.8994,
                       1.8581, 1.8224, 1.7912, 1.7635, 1.7389, 1.7168, 1.6967, 1.6785, 1.6619, 1.6466],
                      [140, 3.9087, 3.0608, 2.6692, 2.4363, 2.2789, 2.1639, 2.0756, 2.0051, 1.9473, 1.8989,
                       1.8576, 1.8219, 1.7907, 1.763, 1.7384, 1.7162, 1.6962, 1.678, 1.6613, 1.646],
                      [141, 3.9083, 3.0603, 2.6688, 2.4359, 2.2784, 2.1634, 2.0751, 2.0046, 1.9469, 1.8984,
                       1.8571, 1.8214, 1.7901, 1.7625, 1.7379, 1.7157, 1.6957, 1.6775, 1.6608, 1.6455],
                      [142, 3.9078, 3.0598, 2.6683, 2.4354, 2.2779, 2.163, 2.0747, 2.0042, 1.9464, 1.8979,
                       1.8566, 1.8209, 1.7897, 1.762, 1.7374, 1.7152, 1.6952, 1.6769, 1.6603, 1.645],
                      [143, 3.9073, 3.0594, 2.6679, 2.435, 2.2775, 2.1625, 2.0742, 2.0037, 1.9459, 1.8975,
                       1.8562, 1.8204, 1.7892, 1.7615, 1.7368, 1.7147, 1.6946, 1.6764, 1.6598, 1.6444],
                      [144, 3.9068, 3.0589, 2.6675, 2.4345, 2.277, 2.1621, 2.0737, 2.0033, 1.9455, 1.897,
                       1.8557, 1.82, 1.7887, 1.761, 1.7364, 1.7142, 1.6941, 1.6759, 1.6592, 1.6439],
                      [145, 3.9064, 3.0585, 2.667, 2.4341, 2.2766, 2.1617, 2.0733, 2.0028, 1.945, 1.8965,
                       1.8552, 1.8195, 1.7882, 1.7605, 1.7359, 1.7137, 1.6936, 1.6754, 1.6587, 1.6434],
                      [146, 3.906, 3.0581, 2.6666, 2.4337, 2.2762, 2.1612, 2.0728, 2.0024, 1.9445, 1.8961,
                       1.8548, 1.819, 1.7877, 1.7601, 1.7354, 1.7132, 1.6932, 1.6749, 1.6582, 1.6429],
                      [147, 3.9055, 3.0576, 2.6662, 2.4332, 2.2758, 2.1608, 2.0724, 2.0019, 1.9441, 1.8956,
                       1.8543, 1.8186, 1.7873, 1.7596, 1.7349, 1.7127, 1.6927, 1.6744, 1.6578, 1.6424],
                      [148, 3.9051, 3.0572, 2.6657, 2.4328, 2.2753, 2.1604, 2.072, 2.0015, 1.9437, 1.8952,
                       1.8539, 1.8181, 1.7868, 1.7591, 1.7344, 1.7123, 1.6922, 1.6739, 1.6573, 1.6419],
                      [149, 3.9046, 3.0568, 2.6653, 2.4324, 2.2749, 2.1599, 2.0716, 2.0011, 1.9432, 1.8947,
                       1.8534, 1.8177, 1.7864, 1.7587, 1.734, 1.7118, 1.6917, 1.6735, 1.6568, 1.6414],
                      [150, 3.9042, 3.0564, 2.6649, 2.4319, 2.2745, 2.1595, 2.0711, 2.0006, 1.9428, 1.8943,
                       1.853, 1.8172, 1.7859, 1.7582, 1.7335, 1.7113, 1.6913, 1.673, 1.6563, 1.641],
                      [151, 3.9038, 3.056, 2.6645, 2.4315, 2.2741, 2.1591, 2.0707, 2.0002, 1.9424, 1.8939,
                       1.8526, 1.8168, 1.7855, 1.7578, 1.7331, 1.7109, 1.6908, 1.6726, 1.6558, 1.6405],
                      [152, 3.9033, 3.0555, 2.6641, 2.4312, 2.2737, 2.1587, 2.0703, 1.9998, 1.942, 1.8935,
                       1.8521, 1.8163, 1.785, 1.7573, 1.7326, 1.7104, 1.6904, 1.6721, 1.6554, 1.64],
                      [153, 3.903, 3.0552, 2.6637, 2.4308, 2.2733, 2.1583, 2.0699, 1.9994, 1.9416, 1.8931,
                       1.8517, 1.8159, 1.7846, 1.7569, 1.7322, 1.71, 1.6899, 1.6717, 1.6549, 1.6396],
                      [154, 3.9026, 3.0548, 2.6634, 2.4304, 2.2729, 2.1579, 2.0695, 1.999, 1.9412, 1.8926,
                       1.8513, 1.8155, 1.7842, 1.7565, 1.7318, 1.7096, 1.6895, 1.6712, 1.6545, 1.6391],
                      [155, 3.9021, 3.0544, 2.6629, 2.43, 2.2725, 2.1575, 2.0691, 1.9986, 1.9407, 1.8923,
                       1.8509, 1.8151, 1.7838, 1.7561, 1.7314, 1.7091, 1.6891, 1.6708, 1.654, 1.6387],
                      [156, 3.9018, 3.054, 2.6626, 2.4296, 2.2722, 2.1571, 2.0687, 1.9982, 1.9403, 1.8918,
                       1.8505, 1.8147, 1.7834, 1.7557, 1.7309, 1.7087, 1.6886, 1.6703, 1.6536, 1.6383],
                      [157, 3.9014, 3.0537, 2.6622, 2.4293, 2.2717, 2.1568, 2.0684, 1.9978, 1.94, 1.8915,
                       1.8501, 1.8143, 1.7829, 1.7552, 1.7305, 1.7083, 1.6882, 1.6699, 1.6532, 1.6378],
                      [158, 3.901, 3.0533, 2.6618, 2.4289, 2.2714, 2.1564, 2.068, 1.9974, 1.9396, 1.8911,
                       1.8497, 1.8139, 1.7826, 1.7548, 1.7301, 1.7079, 1.6878, 1.6695, 1.6528, 1.6374],
                      [159, 3.9006, 3.0529, 2.6615, 2.4285, 2.271, 2.156, 2.0676, 1.997, 1.9392, 1.8907,
                       1.8493, 1.8135, 1.7822, 1.7544, 1.7297, 1.7075, 1.6874, 1.6691, 1.6524, 1.637],
                      [160, 3.9002, 3.0525, 2.6611, 2.4282, 2.2706, 2.1556, 2.0672, 1.9967, 1.9388, 1.8903,
                       1.8489, 1.8131, 1.7818, 1.754, 1.7293, 1.7071, 1.687, 1.6687, 1.6519, 1.6366],
                      [161, 3.8998, 3.0522, 2.6607, 2.4278, 2.2703, 2.1553, 2.0669, 1.9963, 1.9385, 1.8899,
                       1.8485, 1.8127, 1.7814, 1.7537, 1.7289, 1.7067, 1.6866, 1.6683, 1.6515, 1.6361],
                      [162, 3.8995, 3.0518, 2.6604, 2.4275, 2.27, 2.155, 2.0665, 1.9959, 1.9381, 1.8895,
                       1.8482, 1.8124, 1.781, 1.7533, 1.7285, 1.7063, 1.6862, 1.6679, 1.6511, 1.6357],
                      [163, 3.8991, 3.0515, 2.6601, 2.4271, 2.2696, 2.1546, 2.0662, 1.9956, 1.9377, 1.8892,
                       1.8478, 1.812, 1.7806, 1.7529, 1.7282, 1.7059, 1.6858, 1.6675, 1.6507, 1.6353],
                      [164, 3.8987, 3.0512, 2.6597, 2.4268, 2.2693, 2.1542, 2.0658, 1.9953, 1.9374, 1.8888,
                       1.8474, 1.8116, 1.7803, 1.7525, 1.7278, 1.7055, 1.6854, 1.6671, 1.6503, 1.6349],
                      [165, 3.8985, 3.0508, 2.6594, 2.4264, 2.2689, 2.1539, 2.0655, 1.9949, 1.937, 1.8885,
                       1.8471, 1.8112, 1.7799, 1.7522, 1.7274, 1.7052, 1.685, 1.6667, 1.6499, 1.6345],
                      [166, 3.8981, 3.0505, 2.6591, 2.4261, 2.2686, 2.1536, 2.0651, 1.9945, 1.9367, 1.8881,
                       1.8467, 1.8109, 1.7795, 1.7518, 1.727, 1.7048, 1.6846, 1.6663, 1.6496, 1.6341],
                      [167, 3.8977, 3.0502, 2.6587, 2.4258, 2.2683, 2.1533, 2.0648, 1.9942, 1.9363, 1.8878,
                       1.8464, 1.8105, 1.7792, 1.7514, 1.7266, 1.7044, 1.6843, 1.6659, 1.6492, 1.6338],
                      [168, 3.8974, 3.0498, 2.6584, 2.4254, 2.268, 2.1529, 2.0645, 1.9939, 1.936, 1.8874,
                       1.846, 1.8102, 1.7788, 1.7511, 1.7263, 1.704, 1.6839, 1.6656, 1.6488, 1.6334],
                      [169, 3.8971, 3.0495, 2.6581, 2.4251, 2.2676, 2.1526, 2.0641, 1.9936, 1.9357, 1.8871,
                       1.8457, 1.8099, 1.7785, 1.7507, 1.7259, 1.7037, 1.6835, 1.6652, 1.6484, 1.633],
                      [170, 3.8967, 3.0492, 2.6578, 2.4248, 2.2673, 2.1523, 2.0638, 1.9932, 1.9353, 1.8868,
                       1.8454, 1.8095, 1.7781, 1.7504, 1.7256, 1.7033, 1.6832, 1.6648, 1.6481, 1.6326],
                      [171, 3.8965, 3.0488, 2.6575, 2.4245, 2.267, 2.152, 2.0635, 1.9929, 1.935, 1.8864,
                       1.845, 1.8092, 1.7778, 1.75, 1.7252, 1.703, 1.6828, 1.6645, 1.6477, 1.6323],
                      [172, 3.8961, 3.0485, 2.6571, 2.4242, 2.2667, 2.1516, 2.0632, 1.9926, 1.9347, 1.8861,
                       1.8447, 1.8088, 1.7774, 1.7497, 1.7249, 1.7026, 1.6825, 1.6641, 1.6473, 1.6319],
                      [173, 3.8958, 3.0482, 2.6568, 2.4239, 2.2664, 2.1513, 2.0628, 1.9923, 1.9343, 1.8858,
                       1.8443, 1.8085, 1.7771, 1.7493, 1.7246, 1.7023, 1.6821, 1.6638, 1.647, 1.6316],
                      [174, 3.8954, 3.0479, 2.6566, 2.4236, 2.266, 2.151, 2.0626, 1.9919, 1.934, 1.8855,
                       1.844, 1.8082, 1.7768, 1.749, 1.7242, 1.7019, 1.6818, 1.6634, 1.6466, 1.6312],
                      [175, 3.8952, 3.0476, 2.6563, 2.4233, 2.2658, 2.1507, 2.0622, 1.9916, 1.9337, 1.8852,
                       1.8437, 1.8078, 1.7764, 1.7487, 1.7239, 1.7016, 1.6814, 1.6631, 1.6463, 1.6309],
                      [176, 3.8948, 3.0473, 2.6559, 2.423, 2.2655, 2.1504, 2.0619, 1.9913, 1.9334, 1.8848,
                       1.8434, 1.8075, 1.7761, 1.7483, 1.7236, 1.7013, 1.6811, 1.6628, 1.646, 1.6305],
                      [177, 3.8945, 3.047, 2.6556, 2.4227, 2.2652, 2.1501, 2.0616, 1.991, 1.9331, 1.8845,
                       1.8431, 1.8072, 1.7758, 1.748, 1.7232, 1.7009, 1.6808, 1.6624, 1.6456, 1.6302],
                      [178, 3.8943, 3.0467, 2.6554, 2.4224, 2.2649, 2.1498, 2.0613, 1.9907, 1.9328, 1.8842,
                       1.8428, 1.8069, 1.7755, 1.7477, 1.7229, 1.7006, 1.6805, 1.6621, 1.6453, 1.6298],
                      [179, 3.8939, 3.0465, 2.6551, 2.4221, 2.2646, 2.1495, 2.0611, 1.9904, 1.9325, 1.8839,
                       1.8425, 1.8066, 1.7752, 1.7474, 1.7226, 1.7003, 1.6801, 1.6618, 1.645, 1.6295],
                      [180, 3.8936, 3.0462, 2.6548, 2.4218, 2.2643, 2.1492, 2.0608, 1.9901, 1.9322, 1.8836,
                       1.8422, 1.8063, 1.7749, 1.7471, 1.7223, 1.7, 1.6798, 1.6614, 1.6446, 1.6292],
                      [181, 3.8933, 3.0458, 2.6545, 2.4216, 2.264, 2.149, 2.0605, 1.9899, 1.9319, 1.8833,
                       1.8419, 1.806, 1.7746, 1.7468, 1.7219, 1.6997, 1.6795, 1.6611, 1.6443, 1.6289],
                      [182, 3.8931, 3.0456, 2.6543, 2.4213, 2.2638, 2.1487, 2.0602, 1.9896, 1.9316, 1.883,
                       1.8416, 1.8057, 1.7743, 1.7465, 1.7217, 1.6994, 1.6792, 1.6608, 1.644, 1.6286],
                      [183, 3.8928, 3.0453, 2.654, 2.421, 2.2635, 2.1484, 2.0599, 1.9893, 1.9313, 1.8827,
                       1.8413, 1.8054, 1.774, 1.7462, 1.7214, 1.6991, 1.6789, 1.6605, 1.6437, 1.6282],
                      [184, 3.8925, 3.045, 2.6537, 2.4207, 2.2632, 2.1481, 2.0596, 1.989, 1.9311, 1.8825,
                       1.841, 1.8051, 1.7737, 1.7459, 1.721, 1.6987, 1.6786, 1.6602, 1.6434, 1.6279],
                      [185, 3.8923, 3.0448, 2.6534, 2.4205, 2.263, 2.1479, 2.0594, 1.9887, 1.9308, 1.8822,
                       1.8407, 1.8048, 1.7734, 1.7456, 1.7208, 1.6984, 1.6783, 1.6599, 1.643, 1.6276],
                      [186, 3.892, 3.0445, 2.6531, 2.4202, 2.2627, 2.1476, 2.0591, 1.9885, 1.9305, 1.8819,
                       1.8404, 1.8045, 1.7731, 1.7453, 1.7205, 1.6981, 1.678, 1.6596, 1.6428, 1.6273],
                      [187, 3.8917, 3.0442, 2.6529, 2.4199, 2.2624, 2.1473, 2.0588, 1.9882, 1.9302, 1.8816,
                       1.8401, 1.8042, 1.7728, 1.745, 1.7202, 1.6979, 1.6777, 1.6593, 1.6424, 1.627],
                      [188, 3.8914, 3.044, 2.6526, 2.4197, 2.2621, 2.1471, 2.0586, 1.9879, 1.9299, 1.8814,
                       1.8399, 1.804, 1.7725, 1.7447, 1.7199, 1.6976, 1.6774, 1.659, 1.6421, 1.6267],
                      [189, 3.8912, 3.0437, 2.6524, 2.4195, 2.2619, 2.1468, 2.0583, 1.9877, 1.9297, 1.8811,
                       1.8396, 1.8037, 1.7722, 1.7444, 1.7196, 1.6973, 1.6771, 1.6587, 1.6418, 1.6264],
                      [190, 3.8909, 3.0435, 2.6521, 2.4192, 2.2617, 2.1466, 2.0581, 1.9874, 1.9294, 1.8808,
                       1.8393, 1.8034, 1.772, 1.7441, 1.7193, 1.697, 1.6768, 1.6584, 1.6416, 1.6261],
                      [191, 3.8906, 3.0432, 2.6519, 2.4189, 2.2614, 2.1463, 2.0578, 1.9871, 1.9292, 1.8805,
                       1.8391, 1.8032, 1.7717, 1.7439, 1.719, 1.6967, 1.6765, 1.6581, 1.6413, 1.6258],
                      [192, 3.8903, 3.043, 2.6516, 2.4187, 2.2611, 2.1461, 2.0575, 1.9869, 1.9289, 1.8803,
                       1.8388, 1.8029, 1.7714, 1.7436, 1.7188, 1.6964, 1.6762, 1.6578, 1.641, 1.6255],
                      [193, 3.8901, 3.0427, 2.6514, 2.4184, 2.2609, 2.1458, 2.0573, 1.9866, 1.9286, 1.88,
                       1.8385, 1.8026, 1.7712, 1.7433, 1.7185, 1.6961, 1.6759, 1.6575, 1.6407, 1.6252],
                      [194, 3.8899, 3.0425, 2.6512, 2.4182, 2.2606, 2.1456, 2.057, 1.9864, 1.9284, 1.8798,
                       1.8383, 1.8023, 1.7709, 1.7431, 1.7182, 1.6959, 1.6757, 1.6572, 1.6404, 1.6249],
                      [195, 3.8896, 3.0422, 2.6509, 2.418, 2.2604, 2.1453, 2.0568, 1.9861, 1.9281, 1.8795,
                       1.838, 1.8021, 1.7706, 1.7428, 1.7179, 1.6956, 1.6754, 1.657, 1.6401, 1.6247],
                      [196, 3.8893, 3.042, 2.6507, 2.4177, 2.2602, 2.1451, 2.0566, 1.9859, 1.9279, 1.8793,
                       1.8377, 1.8018, 1.7704, 1.7425, 1.7177, 1.6953, 1.6751, 1.6567, 1.6399, 1.6244],
                      [197, 3.8891, 3.0418, 2.6504, 2.4175, 2.26, 2.1448, 2.0563, 1.9856, 1.9277, 1.879,
                       1.8375, 1.8016, 1.7701, 1.7423, 1.7174, 1.6951, 1.6748, 1.6564, 1.6396, 1.6241],
                      [198, 3.8889, 3.0415, 2.6502, 2.4173, 2.2597, 2.1446, 2.0561, 1.9854, 1.9274, 1.8788,
                       1.8373, 1.8013, 1.7699, 1.742, 1.7172, 1.6948, 1.6746, 1.6562, 1.6393, 1.6238],
                      [199, 3.8886, 3.0413, 2.65, 2.417, 2.2595, 2.1444, 2.0558, 1.9852, 1.9272, 1.8785,
                       1.837, 1.8011, 1.7696, 1.7418, 1.7169, 1.6946, 1.6743, 1.6559, 1.6391, 1.6236],
                      [200, 3.8883, 3.041, 2.6497, 2.4168, 2.2592, 2.1441, 2.0556, 1.9849, 1.9269, 1.8783, 1.8368, 1.8008, 1.7694, 1.7415, 1.7166, 1.6943, 1.6741, 1.6557, 1.6388, 1.62]])
    return ftest[int(row)][int(col)]


def tcalc(nf, p):
    """
    T-table for nf degrees of freedom (95% confidence).
    
    Parameters
    ----------
    nf : degrees of freedom
    p : either 0.05 or 0.01
    
    Returns
    -------
    t value or 0 if given an invalid p value
    
    Examples
    --------
    >>> pmag.tcalc(8,0.05)
    2.3646
    
    >>> pmag.tcalc(8,0.07)
    0
    
    >>> pmag.tcalc(8,0.01)
    3.4995
    """
#
    if p == .05:
        if nf > 2:
            t = 4.3027
        if nf > 3:
            t = 3.1824
        if nf > 4:
            t = 2.7765
        if nf > 5:
            t = 2.5706
        if nf > 6:
            t = 2.4469
        if nf > 7:
            t = 2.3646
        if nf > 8:
            t = 2.3060
        if nf > 9:
            t = 2.2622
        if nf > 10:
            t = 2.2281
        if nf > 11:
            t = 2.2010
        if nf > 12:
            t = 2.1788
        if nf > 13:
            t = 2.1604
        if nf > 14:
            t = 2.1448
        if nf > 15:
            t = 2.1315
        if nf > 16:
            t = 2.1199
        if nf > 17:
            t = 2.1098
        if nf > 18:
            t = 2.1009
        if nf > 19:
            t = 2.0930
        if nf > 20:
            t = 2.0860
        if nf > 21:
            t = 2.0796
        if nf > 22:
            t = 2.0739
        if nf > 23:
            t = 2.0687
        if nf > 24:
            t = 2.0639
        if nf > 25:
            t = 2.0595
        if nf > 26:
            t = 2.0555
        if nf > 27:
            t = 2.0518
        if nf > 28:
            t = 2.0484
        if nf > 29:
            t = 2.0452
        if nf > 30:
            t = 2.0423
        if nf > 31:
            t = 2.0395
        if nf > 32:
            t = 2.0369
        if nf > 33:
            t = 2.0345
        if nf > 34:
            t = 2.0322
        if nf > 35:
            t = 2.0301
        if nf > 36:
            t = 2.0281
        if nf > 37:
            t = 2.0262
        if nf > 38:
            t = 2.0244
        if nf > 39:
            t = 2.0227
        if nf > 40:
            t = 2.0211
        if nf > 41:
            t = 2.0195
        if nf > 42:
            t = 2.0181
        if nf > 43:
            t = 2.0167
        if nf > 44:
            t = 2.0154
        if nf > 45:
            t = 2.0141
        if nf > 46:
            t = 2.0129
        if nf > 47:
            t = 2.0117
        if nf > 48:
            t = 2.0106
        if nf > 49:
            t = 2.0096
        if nf > 50:
            t = 2.0086
        if nf > 51:
            t = 2.0076
        if nf > 52:
            t = 2.0066
        if nf > 53:
            t = 2.0057
        if nf > 54:
            t = 2.0049
        if nf > 55:
            t = 2.0040
        if nf > 56:
            t = 2.0032
        if nf > 57:
            t = 2.0025
        if nf > 58:
            t = 2.0017
        if nf > 59:
            t = 2.0010
        if nf > 60:
            t = 2.0003
        if nf > 61:
            t = 1.9996
        if nf > 62:
            t = 1.9990
        if nf > 63:
            t = 1.9983
        if nf > 64:
            t = 1.9977
        if nf > 65:
            t = 1.9971
        if nf > 66:
            t = 1.9966
        if nf > 67:
            t = 1.9960
        if nf > 68:
            t = 1.9955
        if nf > 69:
            t = 1.9949
        if nf > 70:
            t = 1.9944
        if nf > 71:
            t = 1.9939
        if nf > 72:
            t = 1.9935
        if nf > 73:
            t = 1.9930
        if nf > 74:
            t = 1.9925
        if nf > 75:
            t = 1.9921
        if nf > 76:
            t = 1.9917
        if nf > 77:
            t = 1.9913
        if nf > 78:
            t = 1.9908
        if nf > 79:
            t = 1.9905
        if nf > 80:
            t = 1.9901
        if nf > 81:
            t = 1.9897
        if nf > 82:
            t = 1.9893
        if nf > 83:
            t = 1.9890
        if nf > 84:
            t = 1.9886
        if nf > 85:
            t = 1.9883
        if nf > 86:
            t = 1.9879
        if nf > 87:
            t = 1.9876
        if nf > 88:
            t = 1.9873
        if nf > 89:
            t = 1.9870
        if nf > 90:
            t = 1.9867
        if nf > 91:
            t = 1.9864
        if nf > 92:
            t = 1.9861
        if nf > 93:
            t = 1.9858
        if nf > 94:
            t = 1.9855
        if nf > 95:
            t = 1.9852
        if nf > 96:
            t = 1.9850
        if nf > 97:
            t = 1.9847
        if nf > 98:
            t = 1.9845
        if nf > 99:
            t = 1.9842
        if nf > 100:
            t = 1.9840
        return t
#
    elif p == .01:
        if nf > 2:
            t = 9.9250
        if nf > 3:
            t = 5.8408
        if nf > 4:
            t = 4.6041
        if nf > 5:
            t = 4.0321
        if nf > 6:
            t = 3.7074
        if nf > 7:
            t = 3.4995
        if nf > 8:
            t = 3.3554
        if nf > 9:
            t = 3.2498
        if nf > 10:
            t = 3.1693
        if nf > 11:
            t = 3.1058
        if nf > 12:
            t = 3.0545
        if nf > 13:
            t = 3.0123
        if nf > 14:
            t = 2.9768
        if nf > 15:
            t = 2.9467
        if nf > 16:
            t = 2.9208
        if nf > 17:
            t = 2.8982
        if nf > 18:
            t = 2.8784
        if nf > 19:
            t = 2.8609
        if nf > 20:
            t = 2.8453
        if nf > 21:
            t = 2.8314
        if nf > 22:
            t = 2.8188
        if nf > 23:
            t = 2.8073
        if nf > 24:
            t = 2.7970
        if nf > 25:
            t = 2.7874
        if nf > 26:
            t = 2.7787
        if nf > 27:
            t = 2.7707
        if nf > 28:
            t = 2.7633
        if nf > 29:
            t = 2.7564
        if nf > 30:
            t = 2.7500
        if nf > 31:
            t = 2.7440
        if nf > 32:
            t = 2.7385
        if nf > 33:
            t = 2.7333
        if nf > 34:
            t = 2.7284
        if nf > 35:
            t = 2.7238
        if nf > 36:
            t = 2.7195
        if nf > 37:
            t = 2.7154
        if nf > 38:
            t = 2.7116
        if nf > 39:
            t = 2.7079
        if nf > 40:
            t = 2.7045
        if nf > 41:
            t = 2.7012
        if nf > 42:
            t = 2.6981
        if nf > 43:
            t = 2.6951
        if nf > 44:
            t = 2.6923
        if nf > 45:
            t = 2.6896
        if nf > 46:
            t = 2.6870
        if nf > 47:
            t = 2.6846
        if nf > 48:
            t = 2.6822
        if nf > 49:
            t = 2.6800
        if nf > 50:
            t = 2.6778
        if nf > 51:
            t = 2.6757
        if nf > 52:
            t = 2.6737
        if nf > 53:
            t = 2.6718
        if nf > 54:
            t = 2.6700
        if nf > 55:
            t = 2.6682
        if nf > 56:
            t = 2.6665
        if nf > 57:
            t = 2.6649
        if nf > 58:
            t = 2.6633
        if nf > 59:
            t = 2.6618
        if nf > 60:
            t = 2.6603
        if nf > 61:
            t = 2.6589
        if nf > 62:
            t = 2.6575
        if nf > 63:
            t = 2.6561
        if nf > 64:
            t = 2.6549
        if nf > 65:
            t = 2.6536
        if nf > 66:
            t = 2.6524
        if nf > 67:
            t = 2.6512
        if nf > 68:
            t = 2.6501
        if nf > 69:
            t = 2.6490
        if nf > 70:
            t = 2.6479
        if nf > 71:
            t = 2.6469
        if nf > 72:
            t = 2.6458
        if nf > 73:
            t = 2.6449
        if nf > 74:
            t = 2.6439
        if nf > 75:
            t = 2.6430
        if nf > 76:
            t = 2.6421
        if nf > 77:
            t = 2.6412
        if nf > 78:
            t = 2.6403
        if nf > 79:
            t = 2.6395
        if nf > 80:
            t = 2.6387
        if nf > 81:
            t = 2.6379
        if nf > 82:
            t = 2.6371
        if nf > 83:
            t = 2.6364
        if nf > 84:
            t = 2.6356
        if nf > 85:
            t = 2.6349
        if nf > 86:
            t = 2.6342
        if nf > 87:
            t = 2.6335
        if nf > 88:
            t = 2.6329
        if nf > 89:
            t = 2.6322
        if nf > 90:
            t = 2.6316
        if nf > 91:
            t = 2.6309
        if nf > 92:
            t = 2.6303
        if nf > 93:
            t = 2.6297
        if nf > 94:
            t = 2.6291
        if nf > 95:
            t = 2.6286
        if nf > 96:
            t = 2.6280
        if nf > 97:
            t = 2.6275
        if nf > 98:
            t = 2.6269
        if nf > 99:
            t = 2.6264
        if nf > 100:
            t = 2.6259
        return t
        return t
    else:
        return 0
#


def sbar(Ss):
    """
    Calculate average s,sigma from a list of S's.
    
    Parameters
    ----------
    Ss : nested list of lists
        each list is a six element tensors
    
    Returns
    -------
    nf : degrees of freedom
    sigma : sigma of the list
    avs : the original list
    
    Examples
    --------
    >>> Ss = [[0.33586472,0.32757074,0.33656454,0.0056526,0.00449771,-0.00036542], [0.33815295,0.32601482,0.33583224,0.00754076,0.00405271,-0.0001627],
        [0.33806428,0.32925552,0.33268023,0.00480824,-0.00168595,0.0009308], [0.33939844,0.32750368,0.33309788,0.00763409,0.00264978,0.00070303],
        [0.3348785,0.32816416,0.33695734,0.00574405,0.00278172,-0.00073475], [0.33485019,0.32948497,0.33566481,0.00597801,0.00426423,-0.00040056]]
    >>> pmag.sbar(Ss)
    (30,
     0.0018030794236146297,
     [0.33686818,
      0.3279989816666667,
      0.33513284,
      0.0062262916666666656,
      0.002760033333333333,
      -4.933333333333345e-06])
    """
    if isinstance(Ss, list):
        Ss = np.array(Ss)
    npts = Ss.shape[0]
    Ss = Ss.transpose()

    avd, avs = [], []
    # D=np.array([Ss[0],Ss[1],Ss[2],Ss[3]+0.5*(Ss[0]+Ss[1]),Ss[4]+0.5*(Ss[1]+Ss[2]),Ss[5]+0.5*(Ss[0]+Ss[2])]).transpose()
    D = np.array([Ss[0], Ss[1], Ss[2], Ss[3] + 0.5 * (Ss[0] + Ss[1]),
                  Ss[4] + 0.5 * (Ss[1] + Ss[2]), Ss[5] + 0.5 * (Ss[0] + Ss[2])])
    for j in range(6):
        avd.append(np.average(D[j]))
        avs.append(np.average(Ss[j]))
    D = D.transpose()
    # for s in Ss:
    #    print 'from sbar: ',s
    #    D.append(s[:]) # append a copy of s
    #    D[-1][3]=D[-1][3]+0.5*(s[0]+s[1])
    #    D[-1][4]=D[-1][4]+0.5*(s[1]+s[2])
    #    D[-1][5]=D[-1][5]+0.5*(s[0]+s[2])
    #    for j in range(6):
    #        avd[j]+=(D[-1][j])/float(npts)
    #        avs[j]+=(s[j])/float(npts)
#   calculate sigma
    nf = (npts - 1) * 6  # number of degrees of freedom
    s0 = 0
    Dels = (D - avd)**2
    s0 = np.sum(Dels)
    sigma = np.sqrt(s0/float(nf))
    return nf, sigma, avs


def deviatoric_sum_of_squares(s):
    """
    Returns the sum of the squared deviations of a tensor's eigenvalues from
    their mean, sum((tau_i - tau_bar)**2), from its six elements.

    This is the squared norm of the deviatoric part of the tensor, computed
    from the elements in float64 without the eigenvalues: for a weakly
    anisotropic tensor the difference sum(tau_i**2) - 3 tau_bar**2 of two
    numbers near 1/3 loses most of its digits. It is in the units of s
    squared and does not depend on the coordinate system.

    Parameters
    ----------
    s : [x11, x22, x33, x12, x23, x13], the six tensor elements

    Returns
    -------
    float

    Examples
    --------
    >>> pmag.deviatoric_sum_of_squares([0.34, 0.33, 0.33, 0., 0., 0.])  # (2/300)**2 + 2 (1/300)**2
    6.666666666666678e-05
    """
    s = np.asarray(s, dtype=float)
    mean = (s[0] + s[1] + s[2]) / 3.
    return float(np.sum((s[:3] - mean)**2) + 2. * np.sum(s[3:6]**2))


def dohext(nf, sigma, s):
    """
    Calculates hext parameters for nf, sigma and s.

    Parameters
    ----------
    nf :  number of degrees of freedom (measurements - 6)
    sigma : the sigma of the measurements
    s : [x11,x22,x33,x12,x23,x13] - the six tensor elements

    Returns
    -------
    hpars : dictionary of Hext statistics with keys:
        'F_crit' : critical value for anisotropy
        'F12_crit' : critical value for tau1>tau2, tau2>3
        'F' : value of F
        'F12' : value of F12
        'F23' : value of F23
        'v1_dec': declination of principal eigenvector
        'v1_inc': inclination of principal eigenvector
        'v2_dec': declination of major eigenvector
        'v2_inc': inclination of major eigenvector
        'v3_dec': declination of minor eigenvector
        'v3_inc': inclination of minor eigenvector
        't1': principal eigenvalue
        't2': major eigenvalue
        't3': minor eigenvalue
        'e12': angle of confidence ellipse of principal eigenvector in direction of major eigenvector
        'e23': angle of confidence ellipse of major eigenvector in direction of minor eigenvector
        'e13': angle of confidence ellipse of principal eigenvector in direction of minor eigenvector

    If working with data set with no sigmas and the average is desired, use nf,sigma,avs=pmag.sbar(Ss) as input
    
    Examples
    --------
    >>> pmag.dohext(30, 0.00027464, [0.33586472,0.32757074,0.33656454,0.0056526,0.00449771,-0.00036542])
    {'F_crit': '2.5335',
     'F12_crit': '3.3158',
     'F': 820.3187648029844,
     'F12': 74.9724929741935,
     'F23': 1167.2957286467627,
     'v1_dec': 38.36049351352922,
     'v1_inc': 36.10622082069439,
     'v2_dec': 183.62758535946153,
     'v2_inc': 48.41030800466407,
     'v3_dec': 294.8243274471698,
     'v3_inc': 17.791536580766255,
     't1': 0.3399986644458438,
     't2': 0.3366356420123773,
     't3': 0.3233656935417791,
     'e12': 6.002647177828449,
     'e23': 1.5264886505938604,
     'e13': 1.2179524650160725}

    Notes
    -----
    sigma is in the units of s. F = 0.4 sum((tau_i - tau_bar)**2) / sigma**2
    (Hext, 1963), with the sum taken from the deviatoric part of s in float64
    (deviatoric_sum_of_squares), and F12, F23 and the e_ij from the
    eigenvalues of s in its own units, so the statistics do not depend on
    the coordinate system or on whether s is normalized by its trace. t1, t2
    and t3 are the eigenvalues normalized by the absolute value of the
    trace, in decreasing order: for a diamagnetic tensor (negative trace)
    they are negative, t1 the least negative (AGICO's Ax1), and F12, F23
    and the e_ij follow that order.
    """
    hpars = {}
    hpars['F_crit'] = '0'
    hpars['F12_crit'] = '0'
    hpars["F"] = 0
    hpars["F12"] = 0
    hpars["F23"] = 0
    hpars["v1_dec"] = -1
    hpars["v1_inc"] = -1
    hpars["v2_dec"] = -1
    hpars["v2_inc"] = -1
    hpars["v3_dec"] = -1
    hpars["v3_inc"] = -1
    hpars["t1"] = -1
    hpars["t2"] = -1
    hpars["t3"] = -1
    hpars["e12"] = -1
    hpars["e23"] = -1
    hpars["e13"] = -1
    if nf < 0 or sigma == 0:
        return hpars
    f = np.sqrt(2. * fcalc(2, nf))
    s = np.asarray(s, dtype=float)
    tau, Vdir = doseigs(s)
    # eigenvalues in the units of s and sigma (tau is normalized by the absolute value of the trace)
    lam = np.asarray(tau, dtype=float) * abs(s[0] + s[1] + s[2])
    hpars['F_crit'] = '%s' % (fcalc(5, nf))
    hpars['F12_crit'] = '%s' % (fcalc(2, nf))
    hpars["F"] = 0.4 * deviatoric_sum_of_squares(s) / (sigma**2)
    hpars["F12"] = 0.5 * ((lam[0] - lam[1]) / sigma)**2
    hpars["F23"] = 0.5 * ((lam[1] - lam[2]) / sigma)**2
    hpars["v1_dec"] = Vdir[0][0]
    hpars["v1_inc"] = Vdir[0][1]
    hpars["v2_dec"] = Vdir[1][0]
    hpars["v2_inc"] = Vdir[1][1]
    hpars["v3_dec"] = Vdir[2][0]
    hpars["v3_inc"] = Vdir[2][1]
    hpars["t1"] = tau[0]
    hpars["t2"] = tau[1]
    hpars["t3"] = tau[2]
    hpars["e12"] = np.arctan(
        (f * sigma) / (2 * abs(lam[0] - lam[1]))) * 180. / np.pi
    hpars["e23"] = np.arctan(
        (f * sigma) / (2 * abs(lam[1] - lam[2]))) * 180. / np.pi
    hpars["e13"] = np.arctan(
        (f * sigma) / (2 * abs(lam[0] - lam[2]))) * 180. / np.pi
    return hpars
#
#


def design(npos):
    """
    Make a design matrix for an anisotropy experiment. 
    
    Parameters
    ----------
    npos : number of measurement positions.
        either 15 or 6

    Returns
    -------
    A : design matrix array for the given number of positions
    B : suseptibilities array
    
    Examples
    --------
    >>> pmag.design(10)
    measurement protocol not supported yet 

    >>> pmag.design(15)
    (array([[ 0.5,  0.5,  0. , -1. ,  0. ,  0. ],
        [ 0.5,  0.5,  0. ,  1. ,  0. ,  0. ],
        [ 1. ,  0. ,  0. ,  0. ,  0. ,  0. ],
        [ 0.5,  0.5,  0. , -1. ,  0. ,  0. ],
        [ 0.5,  0.5,  0. ,  1. ,  0. ,  0. ],
        [ 0. ,  0.5,  0.5,  0. , -1. ,  0. ],
        [ 0. ,  0.5,  0.5,  0. ,  1. ,  0. ],
        [ 0. ,  1. ,  0. ,  0. ,  0. ,  0. ],
        [ 0. ,  0.5,  0.5,  0. , -1. ,  0. ],
        [ 0. ,  0.5,  0.5,  0. ,  1. ,  0. ],
        [ 0.5,  0. ,  0.5,  0. ,  0. , -1. ],
        [ 0.5,  0. ,  0.5,  0. ,  0. ,  1. ],
        [ 0. ,  0. ,  1. ,  0. ,  0. ,  0. ],
        [ 0.5,  0. ,  0.5,  0. ,  0. , -1. ],
        [ 0.5,  0. ,  0.5,  0. ,  0. ,  1. ]]),
     array([[ 0.15,  0.15,  0.4 ,  0.15,  0.15, -0.1 , -0.1 , -0.1 , -0.1 ,
         -0.1 ,  0.15,  0.15, -0.1 ,  0.15,  0.15],
        [ 0.15,  0.15, -0.1 ,  0.15,  0.15,  0.15,  0.15,  0.4 ,  0.15,
          0.15, -0.1 , -0.1 , -0.1 , -0.1 , -0.1 ],
        [-0.1 , -0.1 , -0.1 , -0.1 , -0.1 ,  0.15,  0.15, -0.1 ,  0.15,
          0.15,  0.15,  0.15,  0.4 ,  0.15,  0.15],
        [-0.25,  0.25,  0.  , -0.25,  0.25,  0.  ,  0.  ,  0.  ,  0.  ,
          0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ],
        [ 0.  ,  0.  ,  0.  ,  0.  ,  0.  , -0.25,  0.25,  0.  , -0.25,
          0.25,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ],
        [ 0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,
          0.  , -0.25,  0.25,  0.  , -0.25,  0.25]]))
    """
    if npos == 15:
        #
        # rotatable design of Jelinek for kappabridge (see Tauxe, 1998)
        #
        A = np.array([[.5, .5, 0, -1., 0, 0], [.5, .5, 0, 1., 0, 0], [1, .0, 0, 0, 0, 0], [.5, .5, 0, -1., 0, 0], [.5, .5, 0, 1., 0, 0], [0, .5, .5, 0, -1., 0], [0, .5, .5, 0, 1., 0], [0, 1., 0, 0, 0, 0],
                      [0, .5, .5, 0, -1., 0], [0, .5, .5, 0, 1., 0], [.5, 0, .5, 0, 0, -1.], [.5, 0, .5, 0, 0, 1.], [0, 0, 1., 0, 0, 0], [.5, 0, .5, 0, 0, -1.], [.5, 0, .5, 0, 0, 1.]])  # design matrix for 15 measurement positions
    elif npos == 6:
        A = np.array([[1., 0, 0, 0, 0, 0], [0, 1., 0, 0, 0, 0], [0, 0, 1., 0, 0, 0], [.5, .5, 0, 1., 0, 0], [
                     0, .5, .5, 0, 1., 0], [.5, 0, .5, 0, 0, 1.]])  # design matrix for 6 measurement positions

    else:
        print("measurement protocol not supported yet ")
        return
    B = np.dot(np.transpose(A), A)
    B = linalg.inv(B)
    B = np.dot(B, np.transpose(A))
    return A, B
#
#


def dok15_s(k15):
    """
    Calculates least-squares matrix for 15 measurements from Jelinek [1976].
    
    Parameters
    ----------
    k15 : k15 value
    
    Returns
    -------
    sbar : array of six 15 element tensors
    sigma : array of sigma, standard deviation, of the measurement
    bulk : array of bulk susptibility 
    
    Examples
    --------
    >>> pmag.dok15_s(0.5)
    (array([[ 0.75,  0.75,  2.  ,  0.75,  0.75, -0.5 , -0.5 , -0.5 , -0.5 ,
         -0.5 ,  0.75,  0.75, -0.5 ,  0.75,  0.75],
        [ 0.75,  0.75, -0.5 ,  0.75,  0.75,  0.75,  0.75,  2.  ,  0.75,
          0.75, -0.5 , -0.5 , -0.5 , -0.5 , -0.5 ],
        [-0.5 , -0.5 , -0.5 , -0.5 , -0.5 ,  0.75,  0.75, -0.5 ,  0.75,
          0.75,  0.75,  0.75,  2.  ,  0.75,  0.75],
        [-1.25,  1.25,  0.  , -1.25,  1.25,  0.  ,  0.  ,  0.  ,  0.  ,
          0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ],
        [ 0.  ,  0.  ,  0.  ,  0.  ,  0.  , -1.25,  1.25,  0.  , -1.25,
          1.25,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ],
        [ 0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,  0.  ,
          0.  , -1.25,  1.25,  0.  , -1.25,  1.25]]),
     array([6.101001739241042, 6.101001739241042, 6.101001739241042,
        6.101001739241042, 6.101001739241042, 6.101001739241042,
        6.101001739241042, 6.101001739241042, 6.101001739241042,
        6.101001739241042, 6.10100173924104 , 6.10100173924104 ,
        6.101001739241042, 6.10100173924104 , 6.10100173924104 ]),
     array([0.033333333333333, 0.033333333333333, 0.033333333333333,
        0.033333333333333, 0.033333333333333, 0.033333333333333,
        0.033333333333333, 0.033333333333333, 0.033333333333333,
        0.033333333333333, 0.033333333333333, 0.033333333333333,
        0.033333333333333, 0.033333333333333, 0.033333333333333]))
    """
#
    A, B = design(15)  # get design matrix for 15 measurements
    sbar = np.dot(B, k15)  # get mean s
    t = (sbar[0] + sbar[1] + sbar[2])  # trace
    bulk = t / 3.  # bulk susceptibility
    Kbar = np.dot(A, sbar)  # get best fit values for K
    dels = k15 - Kbar  # get deltas
    # normalize by the absolute value of the trace: the tensor of a diamagnetic
    # specimen keeps its sign (trace -1), and its largest axis is the least negative
    dels, sbar = dels / abs(t), sbar / abs(t)
    So = sum(dels**2)
    sigma = np.sqrt(So / 9.)  # standard deviation
    return sbar, sigma, bulk
#


def cross(v, w):
    """
    Cross product of two vectors.
    
    Parameters
    ----------
    v : 3 value vector list
    w : 3 value vector list
    
    Returns
    -------
    [x, y, z] : cross product resultant vector
    
    Examples 
    --------
    >>> pmag.cross([3,6,0],[1,5,1])
    [6, -3, 9]
    """
    x = v[1] * w[2] - v[2] * w[1]
    y = v[2] * w[0] - v[0] * w[2]
    z = v[0] * w[1] - v[1] * w[0]
    return [x, y, z]
#


def dosgeo(s, az, pl):
    """
    Rotates matrix a to its azimuth and plunge. 
    
    Parameters
    ----------
    s : [x11,x22,x33,x12,x23,x13] - the six tensor elements
    az : the azimuth of the specimen X direction
    pl : the plunge (inclination) of the specimen X direction

    Returns
    -------
    s_rot : [x11,x22,x33,x12,x23,x13] after rotation
    
    Examples
    --------
    >>> pmag.dosgeo([0.33586472,0.32757074,0.33656454,0.0056526,0.00449771,-0.00036542],12,33)
    array([ 0.33509237  ,  0.3288845   ,  0.33602312  ,  0.0038898108,
        0.0066036563, -0.0018823999], dtype=float32)
    """
#
    a = s2a(s)  # convert to 3,3 matrix
#  first get three orthogonal axes
    X1 = dir2cart((az, pl, 1.))
    X2 = dir2cart((az + 90, 0., 1.))
    X3 = cross(X1, X2)
    A = np.transpose([X1, X2, X3])
    b = np.zeros((3, 3,), 'f')  # initialize the b matrix
    for i in range(3):
        for j in range(3):
            dum = 0
            for k in range(3):
                for l in range(3):
                    dum += A[i][k] * A[j][l] * a[k][l]
            b[i][j] = dum
    s_rot = a2s(b)  # after rotation
    return s_rot
#
#


def dostilt(s, bed_az, bed_dip):
    """
    Rotates "s" tensor to stratigraphic coordinates

    Parameters
    ----------
    s : [x11,x22,x33,x12,x23,x13] - the six tensor elements
    bed_az : bedding dip direction
    bed_dip :  bedding dip

    Returns
    -------
    s_rot : [x11,x22,x33,x12,x23,x13] - after rotation
    
    Examples 
    --------
    >>> pmag.dostilt([0.33586472,0.32757074,0.33656454,0.0056526,0.00449771,-0.00036542],20,38)
    array([ 0.33473614  ,  0.32911453  ,  0.33614933  ,  0.0075679934,
        0.0020322995, -0.0014457355], dtype=float32)
    """
    # columns of R: the north, east and down axes after the tilt correction
    R = np.transpose([dir2cart([*dotilt(dec, inc, bed_az, bed_dip), 1.])
                      for dec, inc in ((0., 0.), (90., 0.), (0., 90.))])
    return a2s(R.dot(s2a(s)).dot(R.T))


def sbootpars(Taus, Vs):
    """
    Get bootstrap parameters for s data from bootstrap eigenvalues and eigenvectors.
    
    Parameters
    ----------
    Taus : nested list of eigenvalues
    Vs : nested list of eigenvectors
    
    Returns 
    -------
    bpars : dictionary of bootstrap parameters for the bootstrap eigenvalues and eigenvectors.
    
    Examples 
    --------
    >>> Taus = [[0.89332515, 0.2421235, -0.13544868], [1.2330734, 0.033398163, -0.26647156]]
    >>> Vs = [[[16.71852040881784, 22.059363998317398],
           [122.30845200565045, 33.55240424468586],
           [259.90057243022835, 48.06963167162283]],
          [[36.31805058172574, 15.477280574403938],
           [183.99811452360234, 71.85809815162672],
           [303.738439079619, 9.23224775163199]]]
    >>> pmag.sbootpars(Taus, Vs)
    {'t1_sigma': 0.24023829147126252,
     't2_sigma': 0.1475911011981474,
     't3_sigma': 0.09264716693859128,
     'v1_dec': 26.711662224665808,
     'v1_inc': 19.026277799227568,
     'v1_zeta': 24.690888880899667,
     'v1_eta': 1.249303736510881e-14,
     'v1_zeta_dec': 290.06398627901706,
     'v1_zeta_inc': 18.55700265945684,
     'v1_eta_dec': 159.07273109103403,
     'v1_eta_inc': 62.89733254726475,
     'v2_dec': 137.92012533786792,
     'v2_inc': 55.87313967394276,
     'v2_zeta': 1.250107785929978e-14,
     'v2_eta': 75.07258147484707,
     'v2_zeta_dec': 20.268001361016218,
     'v2_zeta_inc': 17.460349183865556,
     'v2_eta_dec': 280.5183204912709,
     'v2_eta_inc': 28.297554981599696,
     'v3_dec': 286.25118089868266,
     'v3_inc': 30.42076774734727,
     'v3_zeta': 2.4071834979709793e-14,
     'v3_eta': 85.83440673704222,
     'v3_zeta_dec': 40.186767906504166,
     'v3_zeta_inc': 34.642182695768,
     'v3_eta_dec': 166.24042846510952,
     'v3_eta_inc': 40.4243181226488}
    """
#
    Tau1s, Tau2s, Tau3s = [], [], []
    V1s, V2s, V3s = [], [], []
    nb = len(Taus)
    bpars = {}
    for k in range(nb):
        Tau1s.append(Taus[k][0])
        Tau2s.append(Taus[k][1])
        Tau3s.append(Taus[k][2])
        V1s.append(Vs[k][0])
        V2s.append(Vs[k][1])
        V3s.append(Vs[k][2])
    x, sig = gausspars(Tau1s)
    bpars["t1_sigma"] = sig
    x, sig = gausspars(Tau2s)
    bpars["t2_sigma"] = sig
    x, sig = gausspars(Tau3s)
    bpars["t3_sigma"] = sig
    V1s=flip(V1s,combine=True)
    kpars = dokent(V1s, len(V1s))
    bpars["v1_dec"] = kpars["dec"]
    bpars["v1_inc"] = kpars["inc"]
    bpars["v1_zeta"] = (kpars["Zeta"] * np.sqrt(nb)) % 360.
    bpars["v1_eta"] = (kpars["Eta"] * np.sqrt(nb)) % 360.
    bpars["v1_zeta_dec"] = kpars["Zdec"]
    bpars["v1_zeta_inc"] = kpars["Zinc"]
    bpars["v1_eta_dec"] = kpars["Edec"]
    bpars["v1_eta_inc"] = kpars["Einc"]
    V2s=flip(V2s,combine=True)
    kpars = dokent(V2s, len(V2s))
    bpars["v2_dec"] = kpars["dec"]
    bpars["v2_inc"] = kpars["inc"]
    bpars["v2_zeta"] = (kpars["Zeta"] * np.sqrt(nb)) % 360.
    bpars["v2_eta"] = (kpars["Eta"] * np.sqrt(nb)) % 360.
    bpars["v2_zeta_dec"] = kpars["Zdec"]
    bpars["v2_zeta_inc"] = kpars["Zinc"]
    bpars["v2_eta_dec"] = kpars["Edec"]
    bpars["v2_eta_inc"] = kpars["Einc"]
    V3s=flip(V3s,combine=True)
    kpars = dokent(V3s, len(V3s))
    bpars["v3_dec"] = kpars["dec"]
    bpars["v3_inc"] = kpars["inc"]
    bpars["v3_zeta"] = (kpars["Zeta"] * np.sqrt(nb)) % 360.
    bpars["v3_eta"] = (kpars["Eta"] * np.sqrt(nb)) % 360.
    bpars["v3_zeta_dec"] = kpars["Zdec"]
    bpars["v3_zeta_inc"] = kpars["Zinc"]
    bpars["v3_eta_dec"] = kpars["Edec"]
    bpars["v3_eta_inc"] = kpars["Einc"]
    return bpars


def apseudo(Ss, ipar, sigma, random_seed=None):
    """
    This function draws a bootstrap sample of Ss, for use in pmag.s_boot.

    Parameters
    ----------
    Ss : six element tensor as a list
    ipar : boolean (True, False, or zero value)
    sigma : sigma of Ss
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    BSs : array
        bootstrap sample of Ss

    Examples
    --------
    >>> pmag.apseudo(np.array([2,2,1,6,1,1]),0,0)
    array([1, 2, 1, 2, 2, 1])
    """
    rng = _resolve_rng(random_seed)
    Ss = np.array(Ss)   # added 9/9/22 for consistency with other functions using the variable "Ss"
    Is = rng.integers(0, len(Ss), size=len(Ss))

    if not ipar: # ipar == 0:
        BSs = Ss[Is]
    else:  # need to recreate measurement - then do the parametric stuffr
        A, B = design(6)  # get the design matrix for 6 measurementsa
        K, BSs = [], []
        for k in range(len(Ss)):
            K.append(np.dot(A, Ss[k][0:6]))
        Pars = rng.normal(K, sigma)
        for k in range(len(Ss)):
            BSs.append(np.dot(B, Pars[k]))
    return np.array(BSs)


def s_boot(Ss, ipar=0, nb=1000, random_seed=None):
    """
    Returns bootstrap parameters for S data.

    Parameters
    ----------
    Ss : nested array of [[x11 x22 x33 x12 x23 x13],....] data
    ipar : if True, do a parametric bootstrap
    nb : number of bootstraps
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    Tmean : average eigenvalues
    Vmean : average eigvectors
    Taus : bootstrapped eigenvalues
    Vs :  bootstrapped eigenvectors

    Examples
    --------
    >>> Ss = [[0.33586472,0.32757074,0.33656454,0.0056526,0.00449771,-0.00036542], [0.33815295,0.32601482,0.33583224,0.00754076,0.00405271,-0.0001627],
        [0.33806428,0.32925552,0.33268023,0.00480824,-0.00168595,0.0009308], [0.33939844,0.32750368,0.33309788,0.00763409,0.00264978,0.00070303],
        [0.3348785,0.32816416,0.33695734,0.00574405,0.00278172,-0.00073475], [0.33485019,0.32948497,0.33566481,0.00597801,0.00426423,-0.00040056]]
    >>> pmag.s_boot(Ss,0,2)
    ([0.34040287, 0.3353659, 0.32423124],
     [[29.594002551414974, 14.457521581993113],
      [166.31028417625646, 70.4972100801602],
      [296.2343306258123, 12.805665338949966]],
     [[0.34002233, 0.33413905, 0.32583863], [0.34043044, 0.33551994, 0.32404962]],
     [[[26.298051965057486, 5.235004519419732],
       [183.15464080261913, 84.30971842978398],
       [296.0941733228108, 2.224044816930646]],
      [[28.798353815000212, 14.686330248560294],
       [166.21187481069492, 70.40546729047502],
       [295.4174263407004, 12.681162985818712]]])
    """
    rng = _resolve_rng(random_seed)
    Ss = np.array(Ss)
    npts = Ss.shape[0]
    nf, Sigma, avs = sbar(Ss)
    Tmean, Vmean = doseigs(avs)
    Taus, Vs = [], []
    for k in range(int(float(nb))):
        BSs = apseudo(Ss, ipar, Sigma, random_seed=rng)
        nf, sigma, avbs = sbar(BSs)
        tau, Vdirs = doseigs(avbs)
        Taus.append(tau)
        Vs.append(Vdirs)
    return Tmean, Vmean, Taus, Vs

#


def designAARM(npos):
    #
    """
    Calculates B matrix for AARM calculations.
    
    Parameters
    ----------
    npos : number of positions
        9 is the only number of positions valid.
        
    Returns
    -------
    B : B matrix as an array
    H : Field directions
    tmpH : tmpH matrix
    """
    if npos != 9:
        print('Sorry - only 9 positions available')
        return
    Dec = [315., 225., 180., 
           135., 45., 90., 
           270., 270., 270., 
           90., 180., 180., 
           0., 0., 0.]
    Dip = [0., 0., 0., 
           0., 0., -45., 
           -45., 0., 45., 
           45., 45., -45., 
           -90., -45., 45.]
    index9 = [0, 1, 2, 5, 6, 7, 10, 11, 12]
    H = []
    for ind in range(15):
        Dir = [Dec[ind], Dip[ind], 1.]
        H.append(dir2cart(Dir))  # 15 field directionss
#
# make design matrix A
#
    A = np.zeros((npos * 3, 6), 'f')
    tmpH = np.zeros((npos, 3), 'f')  # define tmpH
    if npos == 9:
        for i in range(9):
            k = index9[i]
            ind = i * 3
            A[ind][0] = H[k][0]
            A[ind][3] = H[k][1]
            A[ind][5] = H[k][2]
            ind = i * 3 + 1
            A[ind][3] = H[k][0]
            A[ind][1] = H[k][1]
            A[ind][4] = H[k][2]
            ind = i * 3 + 2
            A[ind][5] = H[k][0]
            A[ind][4] = H[k][1]
            A[ind][2] = H[k][2]
            for j in range(3):
                tmpH[i][j] = H[k][j]
        At = np.transpose(A)
        ATA = np.dot(At, A)
        ATAI = linalg.inv(ATA)
        B = np.dot(ATAI, At)
    else:
        print("B matrix not yet supported")
        return
    return B, H, tmpH
#


def designATRM(npos):
    #
    """
    Calculates B matrix for ATRM calculations.
    
    Parameters
    ----------
    npos : number of positions
        6 and greater number of positions valid.
        
    Returns
    -------
    B : B matrix as an array
    H : Field directions
    tmpH : tmpH matrix
    """
    # if npos!=6:
    #    print 'Sorry - only 6 positions available'
    Dec = [0, 0,  0, 90, 180, 270, 0]  # for shuhui only
    Dip = [90, -90, 0, 0, 0, 0, 90]
    Dec = [0, 90, 0, 180, 270, 0, 0, 90, 0]
    Dip = [0, 0, 90, 0, 0, -90, 0, 0, 90]
    H = []
    for ind in range(6):
        Dir = [Dec[ind], Dip[ind], 1.]
        H.append(dir2cart(Dir))  # 6 field directionss
#
# make design matrix A
#
    A = np.zeros((npos * 3, 6), 'f')
    tmpH = np.zeros((npos, 3), 'f')  # define tmpH
    # if npos == 6:
    #    for i in range(6):
    for i in range(6):
        ind = i * 3
        A[ind][0] = H[i][0]
        A[ind][3] = H[i][1]
        A[ind][5] = H[i][2]
        ind = i * 3 + 1
        A[ind][3] = H[i][0]
        A[ind][1] = H[i][1]
        A[ind][4] = H[i][2]
        ind = i * 3 + 2
        A[ind][5] = H[i][0]
        A[ind][4] = H[i][1]
        A[ind][2] = H[i][2]
        for j in range(3):
            tmpH[i][j] = H[i][j]
    At = np.transpose(A)
    ATA = np.dot(At, A)
    ATAI = linalg.inv(ATA)
    B = np.dot(ATAI, At)
    # else:
    #    print "B matrix not yet supported"
    return B, H, tmpH

#


#
#


def cleanup(first_I, first_Z):
    """
     cleans up unbalanced steps
     failure can be from unbalanced final step, or from missing steps,
     this takes care of  missing steps
    """
    cont = 0
    Nmin = len(first_I)
    if len(first_Z) < Nmin:
        Nmin = len(first_Z)
    for kk in range(Nmin):
        if first_I[kk][0] != first_Z[kk][0]:
            print("\n WARNING: ")
            if first_I[kk] < first_Z[kk]:
                del first_I[kk]
            else:
                del first_Z[kk]
            print("Unmatched step number: ", kk + 1, '  ignored')
            cont = 1
        if cont == 1:
            return first_I, first_Z, cont
    return first_I, first_Z, cont
#
#


def sortarai(datablock, s, Zdiff, **kwargs):
    """
    Sorts data block in to first_Z, first_I, etc.

    Parameters
    ----------
    datablock : Pandas DataFrame with Thellier-Tellier type data
    s : specimen name
    Zdiff : if True, take difference in Z values instead of vector difference
            NB:  this should always be False
    **kwargs :
        version : data model.  if not 3, assume data model = 2.5

    Returns
    -------
    araiblock : [first_Z, first_I, ptrm_check,
                 ptrm_tail, zptrm_check, GammaChecks]
    field : lab field (in tesla)
    """
    if 'version' in list(kwargs.keys()) and kwargs['version'] == 3:
        dec_key, inc_key = 'dir_dec', 'dir_inc'
        Mkeys = ['magn_moment', 'magn_volume', 'magn_mass', 'magnitude']
        meth_key = 'method_codes'
        temp_key, dc_key = 'treat_temp', 'treat_dc_field'
        dc_theta_key, dc_phi_key = 'treat_dc_field_theta', 'treat_dc_field_phi'
        # convert dataframe to list of dictionaries
        datablock = datablock.to_dict('records')
    else:
        dec_key, inc_key = 'measurement_dec', 'measurement_inc'
        Mkeys = ['measurement_magn_moment', 'measurement_magn_volume',
                 'measurement_magn_mass', 'measurement_magnitude']
        meth_key = 'magic_method_codes'
        temp_key, dc_key = 'treatment_temp', 'treatment_dc_field'
        dc_theta_key, dc_phi_key = 'treatment_dc_field_theta', 'treatment_dc_field_phi'
    first_Z, first_I, zptrm_check, ptrm_check, ptrm_tail = [], [], [], [], []
    field, phi, theta = "", "", ""
    starthere = 0
    Treat_I, Treat_Z, Treat_PZ, Treat_PI, Treat_M = [], [], [], [], []
    ISteps, ZSteps, PISteps, PZSteps, MSteps = [], [], [], [], []
    GammaChecks = []  # comparison of pTRM direction acquired and lab field
    rec = datablock[0]
    for key in Mkeys:
        # the first magnitude column that holds a value: a table of several
        # experiments can have a magnitude column that is empty for this specimen
        if key in list(rec.keys()) and not pd.isnull(rec[key]) and str(rec[key]).strip() != "":
            momkey = key
            break
# first find all the steps
    for k in range(len(datablock)):
        rec = datablock[k]
        temp = float(rec[temp_key])
        methcodes = []
        tmp = rec[meth_key].split(":")
        for meth in tmp:
            methcodes.append(meth.strip())
        if 'LT-T-I' in methcodes and 'LP-TRM' not in methcodes and 'LP-PI-TRM' in methcodes:
            Treat_I.append(temp)
            ISteps.append(k)
            if field == "":
                field = float(rec[dc_key])
            if phi == "":
                phi = float(rec[dc_phi_key])
                theta = float(rec[dc_theta_key])
# stick  first zero field stuff into first_Z
        if 'LT-NO' in methcodes:
            Treat_Z.append(temp)
            ZSteps.append(k)
        if 'LT-T-Z' in methcodes:
            Treat_Z.append(temp)
            ZSteps.append(k)
        if 'LT-PTRM-Z' in methcodes:
            Treat_PZ.append(temp)
            PZSteps.append(k)
        if 'LT-PTRM-I' in methcodes:
            Treat_PI.append(temp)
            PISteps.append(k)
        if 'LT-PTRM-MD' in methcodes:
            Treat_M.append(temp)
            MSteps.append(k)
        if 'LT-NO' in methcodes:
            dec = float(rec[dec_key])
            inc = float(rec[inc_key])
            st = float(rec[momkey])
            first_I.append([273, 0., 0., 0., 1])
            first_Z.append([273, dec, inc, st, 1])  # NRM step
    for temp in Treat_I:  # look through infield steps and find matching Z step
        if temp in Treat_Z:  # found a match
            istep = ISteps[Treat_I.index(temp)]
            irec = datablock[istep]
            methcodes = []
            tmp = irec[meth_key].split(":")
            for meth in tmp:
                methcodes.append(meth.strip())
            # take last record as baseline to subtract
            brec = datablock[istep - 1]
            zstep = ZSteps[Treat_Z.index(temp)]
            zrec = datablock[zstep]
    # sort out first_Z records
            if "LP-PI-TRM-IZ" in methcodes:
                ZI = 0
            else:
                ZI = 1
            dec = float(zrec[dec_key])
            inc = float(zrec[inc_key])
            st = float(zrec[momkey])
            first_Z.append([temp, dec, inc, st, ZI])
    # sort out first_I records
            try:
                idec = float(irec[dec_key])
                iinc = float(irec[inc_key])
                istr = float(irec[momkey])
            except TypeError as ex:
                raise Exception('Malformed data of some sort for dec/inc/moment in measurement: {}.  You must fix this before proceeding.\n           Bad record: {}'.format(irec.get('measurement', ''), irec))
            X = dir2cart([idec, iinc, istr])
            BL = dir2cart([dec, inc, st])
            I = []
            for c in range(3):
                I.append((X[c] - BL[c]))
            if I[2] != 0:
                iDir = cart2dir(I)
                if Zdiff == 0:
                    first_I.append([temp, iDir[0], iDir[1], iDir[2], ZI])
                else:
                    first_I.append([temp, 0., 0., I[2], ZI])
                gamma = angle([iDir[0], iDir[1]], [phi, theta])
            else:
                first_I.append([temp, 0., 0., 0., ZI])
                gamma = 0.0
# put in Gamma check (infield trm versus lab field)
            if 180. - gamma < gamma:
                gamma = 180. - gamma
            GammaChecks.append([temp - 273., gamma])
    zero_field = ('LT-NO', 'LT-T-Z', 'LT-PTRM-MD', 'LT-PTRM-AC')
    for temp, step in zip(Treat_PI, PISteps):  # each pTRM check
        rec = datablock[step]
        dec = float(rec[dec_key])
        inc = float(rec[inc_key])
        st = float(rec[momkey])
        # the baseline to subtract: the last zero-field step before the check, or the record before it
        # (an in-field step at a higher temperature), past any checks in between
        codes = lambda k: {code.strip() for code in datablock[k][meth_key].split(':')}
        base = step - 1
        while base > 0 and not codes(base) & set(zero_field):
            if 'LT-T-I' in codes(base) and float(datablock[base][temp_key]) > temp:
                break  # a check right after an in-field step at a higher temperature: as before
            base -= 1
        brec = datablock[base]
        pdec = float(brec[dec_key])
        pinc = float(brec[inc_key])
        pint = float(brec[momkey])
        X = dir2cart([dec, inc, st])
        prevX = dir2cart([pdec, pinc, pint])
        I = []
        for c in range(3):
            I.append(X[c] - prevX[c])
        dir1 = cart2dir(I)
        if Zdiff == 0:
            ptrm_check.append([temp, dir1[0], dir1[1], dir1[2]])
        else:
            ptrm_check.append([temp, 0., 0., I[2]])
# in case there are zero-field pTRM checks (not the SIO way)
    for temp in Treat_PZ:
        step = PZSteps[Treat_PZ.index(temp)]
        rec = datablock[step]
        dec = float(rec[dec_key])
        inc = float(rec[inc_key])
        st = float(rec[momkey])
        brec = datablock[step - 1]
        pdec = float(brec[dec_key])
        pinc = float(brec[inc_key])
        pint = float(brec[momkey])
        X = dir2cart([dec, inc, st])
        prevX = dir2cart([pdec, pinc, pint])
        I = []
        for c in range(3):
            I.append(X[c] - prevX[c])
        dir2 = cart2dir(I)
        zptrm_check.append([temp, dir2[0], dir2[1], dir2[2]])
    # get pTRM tail checks together -
    for temp in Treat_M:
        # tail check step - just do a difference in magnitude!
        step = MSteps[Treat_M.index(temp)]
        rec = datablock[step]
        st = float(rec[momkey])
        if temp in Treat_Z:
            step = ZSteps[Treat_Z.index(temp)]
            brec = datablock[step]
            pint = float(brec[momkey])
#        X=dir2cart([dec,inc,st])
#        prevX=dir2cart([pdec,pinc,pint])
#        I=[]
#        for c in range(3):I.append(X[c]-prevX[c])
#        d=cart2dir(I)
#        ptrm_tail.append([temp,d[0],d[1],d[2]])
            # difference - if negative, negative tail!
            ptrm_tail.append([temp, 0, 0, st - pint])
        else:
            print(
                s, '  has a tail check with no first zero field step - check input file! for step', temp - 273.)
#
# final check
#
    if len(first_Z) != len(first_I):
        print(len(first_Z), len(first_I))
        print(" Something wrong with this specimen! Better fix it or delete it ")
        input(" press return to acknowledge message")
    araiblock = (first_Z, first_I, ptrm_check,
                 ptrm_tail, zptrm_check, GammaChecks)
    return araiblock, field


def sortmwarai(datablock, exp_type):
    """
     sorts microwave double heating data block in to first_Z, first_I, etc.
    """
    first_Z, first_I, ptrm_check, ptrm_tail, zptrm_check = [], [], [], [], []
    field, phi, theta = "", "", ""
    POWT_I, POWT_Z, POWT_PZ, POWT_PI, POWT_M = [], [], [], [], []
    ISteps, ZSteps, PZSteps, PISteps, MSteps = [], [], [], [], []
    rad = np.pi/180.
    ThetaChecks = []
    DeltaChecks = []
    GammaChecks = []
# first find all the steps
    for k in range(len(datablock)):
        rec = datablock[k]
        powt = int(float(rec["treatment_mw_energy"]))
        methcodes = []
        tmp = rec["magic_method_codes"].split(":")
        for meth in tmp:
            methcodes.append(meth.strip())
        if 'LT-M-I' in methcodes and 'LP-MRM' not in methcodes:
            POWT_I.append(powt)
            ISteps.append(k)
            if field == "":
                field = float(rec['treatment_dc_field'])
            if phi == "":
                phi = float(rec['treatment_dc_field_phi'])
                theta = float(rec['treatment_dc_field_theta'])
        if 'LT-M-Z' in methcodes:
            POWT_Z.append(powt)
            ZSteps.append(k)
        if 'LT-PMRM-Z' in methcodes:
            POWT_PZ.append(powt)
            PZSteps.append(k)
        if 'LT-PMRM-I' in methcodes:
            POWT_PI.append(powt)
            PISteps.append(k)
        if 'LT-PMRM-MD' in methcodes:
            POWT_M.append(powt)
            MSteps.append(k)
        if 'LT-NO' in methcodes:
            dec = float(rec["measurement_dec"])
            inc = float(rec["measurement_inc"])
            st = float(rec["measurement_magn_moment"])
            first_I.append([0, 0., 0., 0., 1])
            first_Z.append([0, dec, inc, st, 1])  # NRM step
    if exp_type == "LP-PI-M-D":
        # now look trough infield steps and  find matching Z step
        for powt in POWT_I:
            if powt in POWT_Z:
                istep = ISteps[POWT_I.index(powt)]
                irec = datablock[istep]
                methcodes = []
                tmp = irec["magic_method_codes"].split(":")
                for meth in tmp:
                    methcodes.append(meth.strip())
                # take last record as baseline to subtract
                brec = datablock[istep - 1]
                zstep = ZSteps[POWT_Z.index(powt)]
                zrec = datablock[zstep]
    # sort out first_Z records
                if "LP-PI-M-IZ" in methcodes:
                    ZI = 0
                else:
                    ZI = 1
                dec = float(zrec["measurement_dec"])
                inc = float(zrec["measurement_inc"])
                st = float(zrec["measurement_magn_moment"])
                first_Z.append([powt, dec, inc, st, ZI])
    # sort out first_I records
                idec = float(irec["measurement_dec"])
                iinc = float(irec["measurement_inc"])
                istr = float(irec["measurement_magn_moment"])
                X = dir2cart([idec, iinc, istr])
                BL = dir2cart([dec, inc, st])
                I = []
                for c in range(3):
                    I.append((X[c] - BL[c]))
                iDir = cart2dir(I)
                first_I.append([powt, iDir[0], iDir[1], iDir[2], ZI])
# put in Gamma check (infield trm versus lab field)
                gamma = angle([iDir[0], iDir[1]], [phi, theta])
                GammaChecks.append([powt, gamma])
    elif exp_type == "LP-PI-M-S":
        # find last zero field step before first infield step
        lzrec = datablock[ISteps[0] - 1]
        irec = datablock[ISteps[0]]
        ndec = float(lzrec["measurement_dec"])
        ninc = float(lzrec["measurement_inc"])
        nstr = float(lzrec["measurement_magn_moment"])
        NRM = dir2cart([ndec, ninc, nstr])
        fdec = float(irec["treatment_dc_field_phi"])
        finc = float(irec["treatment_dc_field_theta"])
        Flab = dir2cart([fdec, finc, 1.])
        for step in ISteps:
            irec = datablock[step]
            rdec = float(irec["measurement_dec"])
            rinc = float(irec["measurement_inc"])
            rstr = float(irec["measurement_magn_moment"])
            theta1 = angle([ndec, ninc], [rdec, rinc])
            theta2 = angle([rdec, rinc], [fdec, finc])
            powt = int(float(irec["treatment_mw_energy"]))
            ThetaChecks.append([powt, theta1 + theta2])
            p = (180. - (theta1 + theta2))
            nstr = rstr * (np.sin(theta2 * rad)/np.sin(p * rad))
            tmstr = rstr * (np.sin(theta1 * rad)/np.sin(p * rad))
            first_Z.append([powt, ndec, ninc, nstr, 1])
            first_I.append([powt, dec, inc, tmstr, 1])
# check if zero field steps are parallel to assumed NRM
        for step in ZSteps:
            zrec = datablock[step]
            powt = int(float(zrec["treatment_mw_energy"]))
            zdec = float(zrec["measurement_dec"])
            zinc = float(zrec["measurement_inc"])
            delta = angle([ndec, ninc], [zdec, zinc])
            DeltaChecks.append([powt, delta])
    # get pTRMs together - take previous record and subtract
    for powt in POWT_PI:
        step = PISteps[POWT_PI.index(powt)]
        rec = datablock[step]
        dec = float(rec["measurement_dec"])
        inc = float(rec["measurement_inc"])
        st = float(rec["measurement_magn_moment"])
        brec = datablock[step - 1]  # take last record as baseline to subtract
        pdec = float(brec["measurement_dec"])
        pinc = float(brec["measurement_inc"])
        pint = float(brec["measurement_magn_moment"])
        X = dir2cart([dec, inc, st])
        prevX = dir2cart([pdec, pinc, pint])
        I = []
        for c in range(3):
            I.append(X[c] - prevX[c])
        dir1 = cart2dir(I)
        ptrm_check.append([powt, dir1[0], dir1[1], dir1[2]])
    # get zero field pTRM  checks together
    for powt in POWT_PZ:
        step = PZSteps[POWT_PZ.index(powt)]
        rec = datablock[step]
        dec = float(rec["measurement_dec"])
        inc = float(rec["measurement_inc"])
        st = float(rec["measurement_magn_moment"])
        brec = datablock[step - 1]
        pdec = float(brec["measurement_dec"])
        pinc = float(brec["measurement_inc"])
        pint = float(brec["measurement_magn_moment"])
        X = dir2cart([dec, inc, st])
        prevX = dir2cart([pdec, pinc, pint])
        I = []
        for c in range(3):
            I.append(X[c] - prevX[c])
        dir2 = cart2dir(I)
        zptrm_check.append([powt, dir2[0], dir2[1], dir2[2]])
    # get pTRM tail checks together -
    for powt in POWT_M:
        step = MSteps[POWT_M.index(powt)]  # tail check step
        rec = datablock[step]
#        dec=float(rec["measurement_dec"])
#        inc=float(rec["measurement_inc"])
        st = float(rec["measurement_magn_moment"])
        step = ZSteps[POWT_Z.index(powt)]
        brec = datablock[step]
#        pdec=float(brec["measurement_dec"])
#        pinc=float(brec["measurement_inc"])
        pint = float(brec["measurement_magn_moment"])
#        X=dir2cart([dec,inc,st])
#        prevX=dir2cart([pdec,pinc,pint])
#        I=[]
#        for c in range(3):I.append(X[c]-prevX[c])
#        d=cart2dir(I)
 #       ptrm_tail.append([powt,d[0],d[1],d[2]])
        # just do absolute magnitude difference # not vector diff
        ptrm_tail.append([powt, 0, 0, st - pint])
    #  check
    #
        if len(first_Z) != len(first_I):
            print(len(first_Z), len(first_I))
            print(" Something wrong with this specimen! Better fix it or delete it ")
            input(" press return to acknowledge message")
            print(MaxRec)
    araiblock = (first_Z, first_I, ptrm_check, ptrm_tail,
                 zptrm_check, GammaChecks, ThetaChecks, DeltaChecks)
    return araiblock, field

    #


def docustom(lon, lat, alt, gh):
    """
    Passes the coefficients to the Malin and Barraclough
    routine (function pmag.magsyn) to calculate the field from the coefficients.

    Parameters
    ----------
    lon : east longitude in degrees (0 to 360 or -180 to 180)
    lat : latitude in degrees (-90 to 90)
    alt : height above the WGS84 ellipsoid in km (geodetic coordinates,
          itype = 1); within about 0.1 km of height above sea level
    gh : list of gauss coefficients ordered g10, g11, h11, g20, ..., for
         every degree up to the maximum degree N: N(N + 2) coefficients (120
         for degree 10, 195 for degree 13). pmag.read_gh_file reads them from
         a file of l m g h rows.
    
    Returns
    -------
    x : north component of the magnetic field in nT
    y : east component of the magnetic field in nT
    z : downward component of the magnetic field in nT
    f : total magnetic field in nT
    
    Examples
    --------
    >>> gh = pmag.doigrf(30,70,10,2022,coeffs=True)
    >>> pmag.docustom(30,70,10,gh)
    (10025.394015333486, 2816.456251419654, 53146.727473256484, 54157.322608262686)

    Raises
    ------
    ValueError
        If gh does not hold N(N + 2) coefficients for some degree N >= 1
        (magsyn would otherwise ignore the coefficients of an incomplete
        last degree).
    """
    nmax = int(np.floor(np.sqrt(len(gh) + 1))) - 1
    if nmax < 1 or nmax * (nmax + 2) != len(gh):
        raise ValueError(
            "gh must hold the coefficients of complete degrees, N(N + 2) of "
            "them (3, 8, 15, ..., 120 for degree 10, 195 for degree 13); "
            "got {}".format(len(gh)))
    model, date, itype = 0, 0, 1
    sv = np.zeros(4*len(gh))
    colat = 90. - lat
    x, y, z, f = magsyn(gh, sv, model, date, itype, alt, colat, lon)
    return x, y, z, f


def read_gh_file(ghfile):
    """
    Reads Gauss coefficients from a file with one row per (l, m) term.

    Parameters
    ----------
    ghfile : path to a whitespace-delimited file of l m g h rows (degree,
        order, g and h in nT), ordered by l and then m, with a row for every
        m from 0 to l. The h of m = 0 rows is ignored (it is zero by
        definition); pmag.unpack gives rows in this form.

    Returns
    -------
    gh : list of coefficients ordered g10, g11, h11, g20, ..., as docustom
        and magsyn take them
    """
    lmgh = np.atleast_2d(np.loadtxt(ghfile))
    gh = []
    for l, m, g, h in lmgh[:, :4]:
        gh.append(g)
        if m != 0:
            gh.append(h)
    return gh


def doigrf(lon, lat, alt, date, **kwargs):
    """
    Calculates the interpolated (<=2025) or extrapolated (>2025) main field and
    secular variation coefficients and passes them to the Malin and Barraclough
    routine (function pmag.magsyn) to calculate the field from the coefficients.

    Parameters
    ----------
    lon : east longitude in degrees (0 to 360 or -180 to 180)
    lat : latitude in degrees (-90 to 90)
    alt : height above the WGS84 ellipsoid in km (geodetic coordinates,
          itype = 1); within about 0.1 km of height above sea level
    date : Required date in years and decimals of a year (A.D.)

    Optional Parameters
    -------------------
    coeffs : if True, then return the gh coefficients
    mod  : model to use ('arch3k','cals3k','pfm9k','pfm9k.2','hfm10k','cals10k.2','cals10k.1b','cals10k','shadif14k','shawq2k','shawqIA','ggf100k')
        arch3k (Korte et al., 2009)
        cals3k (Korte and Constable, 2011)
        cals10k.1b (Korte et al., 2011)
        cals10k (legacy alias for cals10k.1b)
        pfm9k  (Nilsson et al., 2014)
        pfm9k.2 (Nilsson et al., 2022) [posterior mean, from -7500 to 2000 only]
        hfm.OL1.A1 (Constable et al., 2016)
        cals10k.2 (Constable et al., 2016)
        shadif14k (Pavon-Carrasco et al., 2014)
        shawq2k (Campuzano et al., 2019)
        shawqIA (Osete et al., 2020)
        ggf100k (Panovska et al., 2018) [from -98050 to 1990 only]
          NB : arch3k, cals3k, cals10k.1b and pfm9k are constrained to agree
               with gufm1 (Jackson et al., 2000) for the past four centuries
    Raises
    ------
    ValueError
        If mod is not a supported field model.
    Returns
    -------
    x : north component of the magnetic field in nT
    y : east component of the magnetic field in nT
    z : downward component of the magnetic field in nT
    f : total magnetic field in nT
    gh : list of gauss coefficients
        only if coeffs=True

    By default, IGRF14 coefficients are used between 1900 and 2025
    from http://www.ngdc.noaa.gov/IAGA/vmod/igrf.html.


    To check the results you can run the interactive program at the NGDC
    www.ngdc.noaa.gov/geomag-web
    
    Examples
    --------
    >>> pmag.doigrf(30,70,10,2022)
    (9976.230485795884, 2894.0953495955855, 53257.760341374116, 54261.31217707065)
    
    >>> pmag.doigrf(30,70,10,2022,coeffs=True)
    array([-2.94048e+04, -1.45090e+03,  4.65250e+03, -2.49960e+03,
        2.98200e+03, -2.99160e+03,  1.67700e+03, -7.34600e+02,
        1.36320e+03, -2.38120e+03, -8.21000e+01,  1.23620e+03,
        2.41900e+02,  5.25700e+02, -5.43400e+02,  9.03000e+02,
        8.09500e+02,  2.81900e+02,  8.63000e+01, -1.58400e+02,
       -3.09400e+02,  1.99700e+02,  4.80000e+01, -3.49700e+02, ...
    """
    from . import coefficients as cf
    gh, sv = [], []
    colat = 90. - lat
#! convert to colatitude for MB routine
    if lon < 0:
        lon = lon + 360.
# ensure all positive east longitudes
    itype = 1
    model_name = kwargs.get('mod')
    model_loaders = {
        'arch3k': cf.get_arch3k,
        'cals3k': cf.get_cals3k,
        'pfm9k': cf.get_pfm9k,
        'pfm9k.2': cf.get_pfm9k_2,
        'hfm10k': cf.get_hfm10k,
        'cals10k.2': cf.get_cals10k_2,
        'cals10k.1b': cf.get_cals10k,
        'cals10k': cf.get_cals10k,
        'shadif14k': cf.get_shadif14k,
        'shawq2k': cf.get_shawq2k,
        'shawqIA': cf.get_shawqIA,
        'ggf100k': cf.get_ggf100k,
    }
    if 'mod' in kwargs:
        if not isinstance(model_name, str) or model_name not in model_loaders:
            valid_models = ', '.join(model_loaders)
            raise ValueError(
                "Unknown field model {!r}. Valid models are: {}".format(
                    model_name, valid_models))
        psvmodels, psvcoeffs = model_loaders[model_name]()
    models, igrf14coeffs = cf.get_igrf14()
# use geodetic coordinates
    if 'models' in kwargs:
        if model_name is not None:
            return psvmodels, psvcoeffs
        else:
            return models, igrf14coeffs
    if model_name == 'ggf100k':
        # GGF100k is stored as cubic B-splines in time (Panovska et al., 2018):
        # psvmodels holds the 606 knots and psvcoeffs the 602 spline
        # coefficients, so the rows are not Gauss coefficients at epochs.
        # The model is valid for the past 100 ka; the range below is the one
        # given in the header of the distributed model file.
        from scipy.interpolate import BSpline
        start, end = -98050, 1990
        if date < start or date > end:
            raise ValueError("ggf100k is only valid from %s to %s"
                             % (start, end))
        spline = BSpline(np.array(psvmodels, dtype=float),
                         np.array(psvcoeffs, dtype=float), 3)
        gh = spline(date)
        sv = spline.derivative()(date)
        x, y, z, f = magsyn(gh, sv, date, date, itype, alt, colat, lon)
        if 'coeffs' in list(kwargs.keys()):
            return gh
        return x, y, z, f
    if model_name == 'pfm9k.2':
        # pfm9k.2 is tabulated every 50 years over its whole range, so it is
        # used up to 2000 rather than handing over to IGRF at 1900.
        start, end = psvmodels[0], psvmodels[-1]
        if date < start or date > end:
            raise ValueError("pfm9k.2 is only valid from %s to %s"
                             % (start, end))
        i = min(bisect.bisect_right(psvmodels, date) - 1, len(psvmodels) - 2)
        model = psvmodels[i]
        gh = psvcoeffs[i]
        sv = (psvcoeffs[i + 1] - gh) / float(psvmodels[i + 1] - model)
        x, y, z, f = magsyn(gh, sv, model, date, itype, alt, colat, lon)
        if 'coeffs' in list(kwargs.keys()):
            return gh + sv * (date - model)
        return x, y, z, f
    if date < -100000:
        print('too old')
        return
    if model_name == 'shadif14k':
        if date < -10000:
            incr = 100
        else:
            incr = 50
        model = date - date % incr
        gh = psvcoeffs[psvmodels.index(int(model))]
        sv = (psvcoeffs[psvmodels.index(int(model + incr))] - gh)/ float(incr)
        x, y, z, f = magsyn(gh, sv, model, date, itype, alt, colat, lon)
    elif date < -1000:
        if model_name in ('cals10k', 'cals10k.1b'):
            incr = 50
        elif model_name == 'shawqIA':
            incr = 25
        else:
            incr = 10
        model = date - date % incr
        gh = psvcoeffs[psvmodels.index(int(model))]
        sv = (psvcoeffs[psvmodels.index(int(model + incr))] - gh)/float(incr)
        x, y, z, f = magsyn(gh, sv, model, date, itype, alt, colat, lon)
    elif date < 1900:
        if model_name in ('cals10k', 'cals10k.1b'):
            incr = 50
        elif model_name == 'shawq2k' or model_name == 'shawqIA':
            incr = 25
        else:
            incr = 10
        epoch = int(date - date % incr)
        gh = psvcoeffs[psvmodels.index(epoch)]
        if epoch + incr < 1900:
            sv = (psvcoeffs[psvmodels.index(epoch + incr)] - gh)/float(incr)
         
        else:
            field2 = igrf14coeffs[models.index(1940)][0:120]
            sv = (field2 - gh)/float(1940 - epoch)
        x, y, z, f = magsyn(gh, sv, epoch, date, itype, alt, colat, lon)
    else:
        model = date - date % 5
        if date <=2030:
            gh = np.array(igrf14coeffs[models.index(model)])
            if date<2030:
                sv = (np.array(igrf14coeffs[models.index(model + 5)]) - gh)/5.
            else:
                sv = (np.zeros(len(igrf14coeffs[models.index(model)])))
            x, y, z, f = magsyn(gh, sv, model, date, itype, alt, colat, lon)
        else:
            print ('model not available past 2030')
            x,y,z,f=0,0,0,0
    if 'coeffs' in list(kwargs.keys()):
        return gh
    return x, y, z, f


def unpack(gh):
    """
    Unpacks gh list into l m g h type list.

    Parameters
    ----------
    gh : list of gauss coefficients (as returned by, e.g., doigrf)

    Returns
    -------
    data : nested list of [[l,m,g,h],...]
    
    Examples
    --------
    >>> gh = pmag.doigrf(30,70,10,2022,coeffs=True)
    >>> pmag.unpack(gh)
    [[1, 0, -29404.8, 0],
     [1, 1, -1450.9, 4652.5],
     [2, 0, -2499.6, 0],
     [2, 1, 2982.0, -2991.6],
     [2, 2, 1677.0, -734.6],
     [3, 0, 1363.2, 0],
     [3, 1, -2381.2, -82.1],
     [3, 2, 1236.2, 241.9],
     [3, 3, 525.7, -543.4], ...
    """
    data = []
    k, l = 0, 1
    while k + 1 < len(gh):
        for m in range(l + 1):
            if m == 0:
                data.append([l, m, gh[k], 0])
                k += 1
            else:
                data.append([l, m, gh[k], gh[k + 1]])
                k += 2
        l += 1
    return data


def magsyn(gh, sv, b, date, itype, alt, colat, elong):
    """
    Computes x, y, z, and f for a given date and position, from the
    spherical harmonic coefficients of the International Geomagnetic
    Reference Field (IGRF).
    From Malin and Barraclough (1981), Computers and Geosciences, V.7, 401-405.
 
    Parameters
    ----------
    gh : main field values for date (calc. in igrf subroutine), ordered
         g10, g11, h11, g20, ... The synthesis uses every complete degree in
         gh: a model of maximum degree N has N(N + 2) coefficients (120 for
         degree 10, 195 for the degree-13 IGRF models from 2000 on).
    sv : secular variation coefficients (calc. in igrf subroutine), at least
         as many as the coefficients used from gh
    b : date of dgrf (or igrf) field prior to required date
    date : Required date in years and decimals of a year (A.D.)
    itype : 1, if geodetic coordinates are used, 2 if geocentric
    alt : itype = 1 : height above mean sea level in km 
          itype = 2 : radial distance from the center of the earth 
    colat : colatitude in degrees (0 to 180)
    elong : east longitude in degrees (0 to 360)
 
    Returns
    -------
    x : north component of the magnetic force in nT
    y : east component of the magnetic force in nT
    z : downward component of the magnetic force in nT
    f : total magnetic force in nT
        
    note: the coordinate system for x,y, and z is the same as that specified by itype
    """
# Modified 4/9/97 to use DGRFs from 1945 to 1990 IGRF
# Modified 10/13/06 to use  1995 DGRF, 2005 IGRF and sv coefficient
# for extrapolation beyond 2005. Coefficients from Barton et al. PEPI, 97: 23-26
# (1996), via web site for NOAA, World Data Center A. Modified to use
#degree and
# order 10 as per notes in Malin and Barraclough (1981).
# coefficients for DGRF 1995 and IGRF 2005 are from http://nssdcftp.gsfc.nasa.gov/models/geomagnetic/igrf/fortran_code/
# Modified to sum to the maximum degree of the coefficients passed in rather
# than stopping at degree 10, so that the degree-13 IGRF models (2000 on) are
# synthesized in full. Coefficient sets of degree 10 are unaffected.
# igrf subroutine calculates
# the proper main field and secular variation coefficients (interpolated between
# dgrf values or extrapolated from 1995 sv values as appropriate).

#
#       real gh(120),sv(120),p(66),q(66),cl(10),sl(10)
#               real begin,dateq
# maximum degree nmax: the largest complete degree in gh, which holds
# nmax*(nmax + 2) coefficients (degree 10: 120; degree 13: 195).
# npq: number of (n, m) terms with 0 <= m <= n <= nmax (66 for degree 10).
    nmax = int(np.floor(np.sqrt(len(gh) + 1))) - 1
    if nmax < 1:
        raise ValueError("magsyn needs at least the 3 degree-1 coefficients; "
                         "got {}".format(len(gh)))
    npq = (nmax + 1) * (nmax + 2) // 2
    p = np.zeros((npq), 'f')
    q = np.zeros((npq), 'f')
    cl = np.zeros((nmax), 'f')
    sl = np.zeros((nmax), 'f')
    begin = b
    t = date - begin
    r = alt
    one = colat * 0.0174532925
    ct = np.cos(one)
    st = np.sin(one)
    one = elong * 0.0174532925
    cl[0] = np.cos(one)
    sl[0] = np.sin(one)
    x, y, z = 0.0, 0.0, 0.0
    cd, sd = 1.0, 0.0
    l, ll, m, n = 1, 0, 1, 0
    if itype != 2:
        #
        # if required, convert from geodectic to geocentric
        a2 = 40680925.0
        b2 = 40408585.0
        one = a2 * st * st
        two = b2 * ct * ct
        three = one + two
        rho = np.sqrt(three)
        r = np.sqrt(alt * (alt + 2.0 * rho) + (a2 * one + b2 * two) / three)
        cd = (alt + rho) / r
        sd = (a2 - b2) / rho * ct * st / r
        one = ct
        ct = ct * cd - st * sd
        st = st * cd + one * sd
    ratio = 6371.2 / r
    rr = ratio * ratio
#
# compute Schmidt quasi-normal coefficients p and x(=q)
    p[0] = 1.0
    p[2] = st
    q[0] = 0.0
    q[2] = ct
    for k in range(1, npq):
        if n < m:   # else go to 2
            m = 0
            n = n + 1
            rr = rr * ratio
            fn = n
            gn = n - 1
# 2
        fm = m
        if k != 2:  # else go to 4
            if m == n:   # else go to 3
                one = np.sqrt(1.0 - (0.5 / fm))
                j = k - n - 1
                p[k] = one * st * p[j]
                q[k] = one * (st * q[j] + ct * p[j])
                cl[m - 1] = cl[m - 2] * cl[0] - sl[m - 2] * sl[0]
                sl[m - 1] = sl[m - 2] * cl[0] + cl[m - 2] * sl[0]
            else:
                # 3
                gm = m * m
                one = np.sqrt(fn * fn - gm)
                two = np.sqrt(gn * gn - gm) / one
                three = (fn + gn) / one
                i = k - n
                j = i - n + 1
                p[k] = three * ct * p[i] - two * p[j]
                q[k] = three * (ct * q[i] - st * p[i]) - two * q[j]
#
# synthesize x, y, and z in geocentric coordinates.
# 4
        one = (gh[l - 1] + sv[ll + l - 1] * t) * rr
        if m != 0:  # else go to 7
            two = (gh[l] + sv[ll + l] * t) * rr
            three = one * cl[m - 1] + two * sl[m - 1]
            x = x + three * q[k]
            z = z - (fn + 1.0) * three * p[k]
            if st != 0.0:  # else go to 5
                y = y + (one * sl[m - 1] - two * cl[m - 1]) * fm * p[k] / st
            else:
                # 5
                y = y + (one * sl[m - 1] - two * cl[m - 1]) * q[k] * ct
            l = l + 2
        else:
            # 7
            x = x + one * q[k]
            z = z - (fn + 1.0) * one * p[k]
            l = l + 1
        m = m + 1
#
# convert to coordinate system specified by itype
    one = x
    x = x * cd + z * sd
    z = z * cd - one * sd
    f = np.sqrt(x * x + y * y + z * z)
#
    return x, y, z, f
#
#


def measurements_methods(meas_data, noave):
    """
    Get list of unique specs
    """
#
    version_num = get_version()
    sids = get_specs(meas_data)
# list  of measurement records for this specimen
#
# step through spec by spec
#
    SpecTmps, SpecOuts = [], []
    for spec in sids:
        TRM, IRM3D, ATRM, CR = 0, 0, 0, 0
        expcodes = ""
# first collect all data for this specimen and do lab treatments
        # list  of measurement records for this specimen
        SpecRecs = get_dictitem(meas_data, 'er_specimen_name', spec, 'T')
        for rec in SpecRecs:
            if 'measurement_flag' not in list(rec.keys()):
                rec['measurement_flag'] = 'g'
            tmpmeths = rec['magic_method_codes'].split(":")
            meths = []
            if "LP-TRM" in tmpmeths:
                TRM = 1  # catch these suckers here!
            if "LP-IRM-3D" in tmpmeths:
                IRM3D = 1  # catch these suckers here!
            elif "LP-AN-TRM" in tmpmeths:
                ATRM = 1  # catch these suckers here!
            elif "LP-CR-TRM" in tmpmeths:
                CR = 1  # catch these suckers here!
#
# otherwise write over existing method codes
#
# find NRM data (LT-NO)
#
            elif float(rec["measurement_temp"]) >= 273. and float(rec["measurement_temp"]) < 323.:
                # between 0 and 50C is room T measurement
                if ("measurement_dc_field" not in list(rec.keys()) or float(rec["measurement_dc_field"]) == 0 or rec["measurement_dc_field"] == "") and ("measurement_ac_field" not in list(rec.keys()) or float(rec["measurement_ac_field"]) == 0 or rec["measurement_ac_field"] == ""):
                    # measurement done in zero field!
                    if "treatment_temp" not in list(rec.keys()) or rec["treatment_temp"].strip() == "" or (float(rec["treatment_temp"]) >= 273. and float(rec["treatment_temp"]) < 298.):
                        # between 0 and 50C is room T treatment
                        if "treatment_ac_field" not in list(rec.keys()) or rec["treatment_ac_field"] == "" or float(rec["treatment_ac_field"]) == 0:
                            # no AF
                            # no IRM!
                            if "treatment_dc_field" not in list(rec.keys()) or rec["treatment_dc_field"] == "" or float(rec["treatment_dc_field"]) == 0:
                                if "LT-NO" not in meths:
                                    meths.append("LT-NO")
                            elif "LT-IRM" not in meths:
                                meths.append("LT-IRM")  # it's an IRM
#
# find AF/infield/zerofield
#
                        # no ARM
                        elif "treatment_dc_field" not in list(rec.keys()) or rec["treatment_dc_field"] == "" or float(rec["treatment_dc_field"]) == 0:
                            if "LT-AF-Z" not in meths:
                                meths.append("LT-AF-Z")
                        else:  # yes ARM
                            if "LT-AF-I" not in meths:
                                meths.append("LT-AF-I")
#
# find Thermal/infield/zerofield
#
                    elif float(rec["treatment_temp"]) >= 323:  # treatment done at  high T
                        if TRM == 1:
                            if "LT-T-I" not in meths:
                                # TRM - even if zero applied field!
                                meths.append("LT-T-I")
                        # no TRM
                        elif "treatment_dc_field" not in list(rec.keys()) or rec["treatment_dc_field"] == "" or float(rec["treatment_dc_field"]) == 0.:
                            if "LT-T-Z" not in meths:
                                # don't overwrite if part of a TRM experiment!
                                meths.append("LT-T-Z")
                        else:  # yes TRM
                            if "LT-T-I" not in meths:
                                meths.append("LT-T-I")
#
# find low-T infield,zero field
#
                    else:  # treatment done at low T
                        # no field
                        if "treatment_dc_field" not in list(rec.keys()) or rec["treatment_dc_field"] == "" or float(rec["treatment_dc_field"]) == 0:
                            if "LT-LT-Z" not in meths:
                                meths.append("LT-LT-Z")
                        else:  # yes field
                            if "LT-LT-I" not in meths:
                                meths.append("LT-LT-I")
                if "measurement_chi_volume" in list(rec.keys()) or "measurement_chi_mass" in list(rec.keys()):
                    if "LP-X" not in meths:
                        meths.append("LP-X")
                # measurement in presence of dc field and not susceptibility;
                # hysteresis!
                elif "measurement_lab_dc_field" in list(rec.keys()) and rec["measurement_lab_dc_field"] != 0:
                    if "LP-HYS" not in meths:
                        hysq = input("Is this a hysteresis experiment? [1]/0")
                        if hysq == "" or hysq == "1":
                            meths.append("LP-HYS")
                        else:
                            metha = input(
                                "Enter the lab protocol code that best describes this experiment ")
                            meths.append(metha)
                methcode = ""
                for meth in meths:
                    methcode = methcode + meth.strip() + ":"
                rec["magic_method_codes"] = methcode[:-1]  # assign them back
#
# done with first pass, collect and assign provisional method codes
            if "measurement_description" not in list(rec.keys()):
                rec["measurement_description"] = ""
            rec["er_citation_names"] = "This study"
            SpecTmps.append(rec)
# ready for second pass through, step through specimens, check whether ptrm, ptrm tail checks, or AARM, etc.
#
    for spec in sids:
        MD, pTRM, IZ, ZI = 0, 0, 0, 0  # these are flags for the lab protocol codes
        expcodes = ""
        NewSpecs, SpecMeths = [], []
        experiment_name, measnum = "", 1
        if IRM3D == 1:
            experiment_name = "LP-IRM-3D"
        if ATRM == 1:
            experiment_name = "LP-AN-TRM"
        if CR == 1:
            experiment_name = "LP-CR"
        NewSpecs = get_dictitem(SpecTmps, 'er_specimen_name', spec, 'T')
#
# first look for replicate measurements
#
        Ninit = len(NewSpecs)
        if noave != 1:
            # averages replicate measurements, returns treatment keys that are
            # being used
            vdata, treatkeys = vspec_magic(NewSpecs)
            if len(vdata) != len(NewSpecs):
                # print spec,'started with ',Ninit,' ending with ',len(vdata)
                NewSpecs = vdata
                # print "Averaged replicate measurements"
#
# now look through this specimen's records - try to figure out what experiment it is
#
        if len(NewSpecs) > 1:  # more than one meas for this spec - part of an unknown experiment
            SpecMeths = get_list(NewSpecs, 'magic_method_codes').split(":")
            # TRM steps, could be TRM acquisition, Shaw or a Thellier
            # experiment or TDS experiment
            if "LT-T-I" in SpecMeths and experiment_name == "":
                #
                # collect all the infield steps and look for changes in dc field vector
                #
                Steps, TI = [], 1
                for rec in NewSpecs:
                    methods = get_list(
                        NewSpecs, 'magic_method_codes').split(":")
                    if "LT-T-I" in methods:
                        Steps.append(rec)  # get all infield steps together
                rec_bak = Steps[0]
                if "treatment_dc_field_phi" in list(rec_bak.keys()) and "treatment_dc_field_theta" in list(rec_bak.keys()):
                    # at least there is field orientation info
                    if rec_bak["treatment_dc_field_phi"] != "" and rec_bak["treatment_dc_field_theta"] != "":
                        phi0, theta0 = rec_bak["treatment_dc_field_phi"], rec_bak["treatment_dc_field_theta"]
                        for k in range(1, len(Steps)):
                            rec = Steps[k]
                            phi, theta = rec["treatment_dc_field_phi"], rec["treatment_dc_field_theta"]
                            if phi != phi0 or theta != theta0:
                                ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                if "LT-AF-I" in SpecMeths and "LT-AF-Z" in SpecMeths:  # must be Shaw :(
                    experiment_name = "LP-PI-TRM:LP-PI-ALT-AFARM"
                elif TRM == 1:
                    experiment_name = "LP-TRM"
            else:
                TI = 0  # no infield steps at all
            if "LT-T-Z" in SpecMeths and experiment_name == "":  # thermal demag steps
                if TI == 0:
                    experiment_name = "LP-DIR-T"  # just ordinary thermal demag
                elif TRM != 1:  # heart pounding - could be some  kind of TRM normalized paleointensity or LP-TRM-TD experiment
                    Temps = []
                    for step in Steps:  # check through the infield steps - if all at same temperature, then must be a demag of a total TRM with checks
                        if step['treatment_temp'] not in Temps:
                            Temps.append(step['treatment_temp'])
                    if len(Temps) > 1:
                        experiment_name = "LP-PI-TRM"  # paleointensity normalized by TRM
                    else:
                        # thermal demag of a lab TRM (could be part of a
                        # LP-PI-TDS experiment)
                        experiment_name = "LP-TRM-TD"
                TZ = 1
            else:
                TZ = 0  # no zero field steps at all
            if "LT-AF-I" in SpecMeths:  # ARM steps
                Steps = []
                for rec in NewSpecs:
                    tmp = rec["magic_method_codes"].split(":")
                    methods = []
                    for meth in tmp:
                        methods.append(meth.strip())
                    if "LT-AF-I" in methods:
                        Steps.append(rec)  # get all infield steps together
                rec_bak = Steps[0]
                if "treatment_dc_field_phi" in list(rec_bak.keys()) and "treatment_dc_field_theta" in list(rec_bak.keys()):
                    # at least there is field orientation info
                    if rec_bak["treatment_dc_field_phi"] != "" and rec_bak["treatment_dc_field_theta"] != "":
                        phi0, theta0 = rec_bak["treatment_dc_field_phi"], rec_bak["treatment_dc_field_theta"]
                        ANIS = 0
                        for k in range(1, len(Steps)):
                            rec = Steps[k]
                            phi, theta = rec["treatment_dc_field_phi"], rec["treatment_dc_field_theta"]
                            if phi != phi0 or theta != theta0:
                                ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                        if ANIS == 1:
                            experiment_name = "LP-AN-ARM"
                if experiment_name == "":  # not anisotropy of ARM - acquisition?
                    field0 = rec_bak["treatment_dc_field"]
                    ARM = 0
                    for k in range(1, len(Steps)):
                        rec = Steps[k]
                        field = rec["treatment_dc_field"]
                        if field != field0:
                            ARM = 1
                    if ARM == 1:
                        experiment_name = "LP-ARM"
                AFI = 1
            else:
                AFI = 0  # no ARM steps at all
            if "LT-AF-Z" in SpecMeths and experiment_name == "":  # AF demag steps
                if AFI == 0:
                    experiment_name = "LP-DIR-AF"  # just ordinary AF demag
                else:  # heart pounding - a pseudothellier?
                    experiment_name = "LP-PI-ARM"
                AFZ = 1
            else:
                AFZ = 0  # no AF demag at all
            if "LT-IRM" in SpecMeths:  # IRM
                Steps = []
                for rec in NewSpecs:
                    tmp = rec["magic_method_codes"].split(":")
                    methods = []
                    for meth in tmp:
                        methods.append(meth.strip())
                    if "LT-IRM" in methods:
                        Steps.append(rec)  # get all infield steps together
                rec_bak = Steps[0]
                if "treatment_dc_field_phi" in list(rec_bak.keys()) and "treatment_dc_field_theta" in list(rec_bak.keys()):
                    # at least there is field orientation info
                    if rec_bak["treatment_dc_field_phi"] != "" and rec_bak["treatment_dc_field_theta"] != "":
                        phi0, theta0 = rec_bak["treatment_dc_field_phi"], rec_bak["treatment_dc_field_theta"]
                        ANIS = 0
                        for k in range(1, len(Steps)):
                            rec = Steps[k]
                            phi, theta = rec["treatment_dc_field_phi"], rec["treatment_dc_field_theta"]
                            if phi != phi0 or theta != theta0:
                                ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                        if ANIS == 1:
                            experiment_name = "LP-AN-IRM"
                if experiment_name == "":  # not anisotropy of IRM - acquisition?
                    field0 = rec_bak["treatment_dc_field"]
                    IRM = 0
                    for k in range(1, len(Steps)):
                        rec = Steps[k]
                        field = rec["treatment_dc_field"]
                        if field != field0:
                            IRM = 1
                    if IRM == 1:
                        experiment_name = "LP-IRM"
                IRM = 1
            else:
                IRM = 0  # no IRM at all
            if "LP-X" in SpecMeths:  # susceptibility run
                Steps = get_dictitem(
                    NewSpecs, 'magic_method_codes', 'LT-X', 'has')
                if len(Steps) > 0:
                    rec_bak = Steps[0]
                    if "treatment_dc_field_phi" in list(rec_bak.keys()) and "treatment_dc_field_theta" in list(rec_bak.keys()):
                        # at least there is field orientation info
                        if rec_bak["treatment_dc_field_phi"] != "" and rec_bak["treatment_dc_field_theta"] != "":
                            phi0, theta0 = rec_bak["treatment_dc_field_phi"], rec_bak["treatment_dc_field_theta"]
                            ANIS = 0
                            for k in range(1, len(Steps)):
                                rec = Steps[k]
                                phi, theta = rec["treatment_dc_field_phi"], rec["treatment_dc_field_theta"]
                                if phi != phi0 or theta != theta0:
                                    ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                            if ANIS == 1:
                                experiment_name = "LP-AN-MS"
            else:
                CHI = 0  # no susceptibility at all
    #
    # now need to deal with special thellier experiment problems - first clear up pTRM checks and  tail checks
    #
            if experiment_name == "LP-PI-TRM":  # is some sort of thellier experiment
                rec_bak = NewSpecs[0]
                tmp = rec_bak["magic_method_codes"].split(":")
                methbak = []
                for meth in tmp:
                    methbak.append(meth.strip())  # previous steps method codes
                for k in range(1, len(NewSpecs)):
                    rec = NewSpecs[k]
                    tmp = rec["magic_method_codes"].split(":")
                    meths = []
                    for meth in tmp:
                        # get this guys method codes
                        meths.append(meth.strip())
    #
    # check if this is a pTRM check
    #
                    if float(rec["treatment_temp"]) < float(rec_bak["treatment_temp"]):  # went backward
                        if "LT-T-I" in meths and "LT-T-Z" in methbak:  # must be a pTRM check after first z
                            #
                            # replace LT-T-I method code with LT-PTRM-I
                            #
                            methcodes = ""
                            for meth in meths:
                                if meth != "LT-T-I":
                                    methcode = methcode + meth.strip() + ":"
                            methcodes = methcodes + "LT-PTRM-I"
                            meths = methcodes.split(":")
                            pTRM = 1
                        elif "LT-T-Z" in meths and "LT-T-I" in methbak:  # must be pTRM check after first I
                            #
                            # replace LT-T-Z method code with LT-PTRM-Z
                            #
                            methcodes = ""
                            for meth in meths:
                                if meth != "LT-T-Z":
                                    methcode = methcode + meth + ":"
                            methcodes = methcodes + "LT-PTRM-Z"
                            meths = methcodes.split(":")
                            pTRM = 1
                    methcodes = ""
                    for meth in meths:
                        methcodes = methcodes + meth.strip() + ":"
                    # attach new method code
                    rec["magic_method_codes"] = methcodes[:-1]
                    rec_bak = rec  # next previous record
                    tmp = rec_bak["magic_method_codes"].split(":")
                    methbak = []
                    for meth in tmp:
                        # previous steps method codes
                        methbak.append(meth.strip())
    #
    # done with assigning pTRM checks.  data should be "fixed" in NewSpecs
    #
    # now let's find out which steps are infield zerofield (IZ) and which are zerofield infield (ZI)
    #
                rec_bak = NewSpecs[0]
                tmp = rec_bak["magic_method_codes"].split(":")
                methbak = []
                for meth in tmp:
                    methbak.append(meth.strip())  # previous steps method codes
                if "LT-NO" not in methbak:  # first measurement is not NRM
                    if "LT-T-I" in methbak:
                        IZorZI = "LP-PI-TRM-IZ"  # first pair is IZ
                    if "LT-T-Z" in methbak:
                        IZorZI = "LP-PI-TRM-ZI"  # first pair is ZI
                    if IZorZI not in methbak:
                        methbak.append(IZorZI)
                    methcode = ""
                    for meth in methbak:
                        methcode = methcode + meth + ":"
                    # fix first heating step when no NRM
                    NewSpecs[0]["magic_method_codes"] = methcode[:-1]
                else:
                    IZorZI = ""  # first measurement is NRM and not one of a pair
                for k in range(1, len(NewSpecs)):  # hunt through measurements again
                    rec = NewSpecs[k]
                    tmp = rec["magic_method_codes"].split(":")
                    meths = []
                    for meth in tmp:
                        # get this guys method codes
                        meths.append(meth.strip())
    #
    # check if this start a new temperature step of a infield/zerofield pair
    #
                    if float(rec["treatment_temp"]) > float(rec_bak["treatment_temp"]) and "LT-PTRM-I" not in methbak:  # new pair?
                        if "LT-T-I" in meths:  # infield of this pair
                            IZorZI = "LP-PI-TRM-IZ"
                            IZ = 1  # at least one IZ pair
                        elif "LT-T-Z" in meths:  # zerofield
                            IZorZI = "LP-PI-TRM-ZI"
                            ZI = 1  # at least one ZI pair
                    # new pair after out of sequence PTRM check?
                    elif float(rec["treatment_temp"]) > float(rec_bak["treatment_temp"]) and "LT-PTRM-I" in methbak and IZorZI != "LP-PI-TRM-ZI":
                        if "LT-T-I" in meths:  # infield of this pair
                            IZorZI = "LP-PI-TRM-IZ"
                            IZ = 1  # at least one IZ pair
                        elif "LT-T-Z" in meths:  # zerofield
                            IZorZI = "LP-PI-TRM-ZI"
                            ZI = 1  # at least one ZI pair
                    # stayed same temp
                    if float(rec["treatment_temp"]) == float(rec_bak["treatment_temp"]):
                        if "LT-T-Z" in meths and "LT-T-I" in methbak and IZorZI == "LP-PI-TRM-ZI":  # must be a tail check
                            #
                            # replace LT-T-Z method code with LT-PTRM-MD
                            #
                            methcodes = ""
                            for meth in meths:
                                if meth != "LT-T-Z":
                                    methcode = methcode + meth + ":"
                            methcodes = methcodes + "LT-PTRM-MD"
                            meths = methcodes.split(":")
                            MD = 1
    # fix method codes
                    if "LT-PTRM-I" not in meths and "LT-PTRM-MD" not in meths and IZorZI not in meths:
                        meths.append(IZorZI)
                    newmeths = []
                    for meth in meths:
                        if meth not in newmeths:
                            newmeths.append(meth)  # try to get unique set
                    methcode = ""
                    for meth in newmeths:
                        methcode = methcode + meth + ":"
                    rec["magic_method_codes"] = methcode[:-1]
                    rec_bak = rec  # moving on to next record, making current one the backup
                    # get last specimen's method codes in a list
                    methbak = rec_bak["magic_method_codes"].split(":")

    #
    # done with this specimen's records, now  check if any pTRM checks or MD checks
    #
                if pTRM == 1:
                    experiment_name = experiment_name + ":LP-PI-ALT-PTRM"
                if MD == 1:
                    experiment_name = experiment_name + ":LP-PI-BT-MD"
                if IZ == 1 and ZI == 1:
                    experiment_name = experiment_name + ":LP-PI-BT-IZZI"
                if IZ == 1 and ZI == 0:
                    experiment_name = experiment_name + ":LP-PI-IZ"  # Aitken method
                if IZ == 0 and ZI == 1:
                    experiment_name = experiment_name + ":LP-PI-ZI"  # Coe method
                IZ, ZI, pTRM, MD = 0, 0, 0, 0  # reset these for next specimen
                for rec in NewSpecs:  # fix the experiment name for all recs for this specimen and save in SpecOuts
                    # assign an experiment name to all specimen measurements
                    # from this specimen
                    if experiment_name != "":
                        rec["magic_method_codes"] = rec["magic_method_codes"] + \
                            ":" + experiment_name
                    rec["magic_experiment_name"] = spec + ":" + experiment_name
                    rec['measurement_number'] = '%i' % (
                        measnum)  # assign measurement numbers
                    measnum += 1
                    #rec['sequence'] = '%i'%(seqnum)
                    #seqnum += 1
                    SpecOuts.append(rec)
            elif experiment_name == "LP-PI-TRM:LP-PI-ALT-AFARM":  # is a Shaw experiment!
                ARM, TRM = 0, 0
                for rec in NewSpecs:  # fix the experiment name for all recs for this specimen and save in SpecOuts
                    # assign an experiment name to all specimen measurements from this specimen
                    # make the second ARM in Shaw experiments LT-AF-I-2, stick
                    # in the AF of ARM and TRM codes
                    meths = rec["magic_method_codes"].split(":")
                    if ARM == 1:
                        if "LT-AF-I" in meths:
                            del meths[meths.index("LT-AF-I")]
                            meths.append("LT-AF-I-2")
                            ARM = 2
                        if "LT-AF-Z" in meths and TRM == 0:
                            meths.append("LP-ARM-AFD")
                    if TRM == 1 and ARM == 1:
                        if "LT-AF-Z" in meths:
                            meths.append("LP-TRM-AFD")
                    if ARM == 2:
                        if "LT-AF-Z" in meths:
                            meths.append("LP-ARM2-AFD")
                    newcode = ""
                    for meth in meths:
                        newcode = newcode + meth + ":"
                    rec["magic_method_codes"] = newcode[:-1]
                    if "LT-AF-I" in meths:
                        ARM = 1
                    if "LT-T-I" in meths:
                        TRM = 1
                    rec["magic_method_codes"] = rec["magic_method_codes"] + \
                        ":" + experiment_name
                    rec["magic_experiment_name"] = spec + ":" + experiment_name
                    rec['measurement_number'] = '%i' % (
                        measnum)  # assign measurement numbers
                    #rec['sequence'] = '%i'%(seqnum)
                    #seqnum += 1
                    measnum += 1
                    SpecOuts.append(rec)
            else:  # not a Thellier-Thellier  or a Shaw experiemnt
                for rec in NewSpecs:
                    if experiment_name == "":
                        rec["magic_method_codes"] = "LT-NO"
                        rec["magic_experiment_name"] = spec + ":LT-NO"
                        rec['measurement_number'] = '%i' % (
                            measnum)  # assign measurement numbers
                        #rec['sequence'] = '%i'%(seqnum)
                        #seqnum += 1
                        measnum += 1
                    else:
                        if experiment_name not in rec['magic_method_codes']:
                            rec["magic_method_codes"] = rec["magic_method_codes"] + \
                                ":" + experiment_name
                            rec["magic_method_codes"] = rec["magic_method_codes"].strip(
                                ':')
                        rec['measurement_number'] = '%i' % (
                            measnum)  # assign measurement numbers
                        #rec['sequence'] = '%i'%(seqnum)
                        #seqnum += 1
                        measnum += 1
                        rec["magic_experiment_name"] = spec + \
                            ":" + experiment_name
                    rec["magic_software_packages"] = version_num
                    SpecOuts.append(rec)
        else:
            NewSpecs[0]["magic_experiment_name"] = spec + ":" + \
                NewSpecs[0]['magic_method_codes'].split(':')[0]
            NewSpecs[0]["magic_software_packages"] = version_num
            # just copy over the single record as is
            SpecOuts.append(NewSpecs[0])
    return SpecOuts


def _warn_checks_above_peak(records):
    """
    For measurements_methods3: warn about a pTRM check coded by the converter at a
    temperature that no earlier record of the specimen reached, which is likely a
    mislabelled step; it is kept as a check, as the file labels it.
    """
    peak = None
    for rec in records:
        try:
            temperature = float(rec.get("treat_temp", ""))
        except ValueError:
            continue
        if rec.get("_ptrm_check") and peak is not None and temperature > peak:
            print('-W- {}: a pTRM check at {:g} C follows no heating to that temperature (the highest so far is '
                  '{:g} C); it is kept as a check, as the file labels it'.format(
                      rec.get("specimen", ""), temperature - 273, peak - 273))
        peak = temperature if peak is None else max(peak, temperature)


def _keep_check_marks_of_whole_runs(records):
    """
    For measurements_methods3: leave the "_tail_check" or "_ptrm_check" mark
    only on runs of consecutive records with the same treatment (the replicates
    vspec_magic3 averages) in which every record is marked.
    """
    if not records:
        return
    keys = [key for key in ["treat_temp", "treat_temp_decay_rate", "treat_temp_dc_on", "treat_temp_dc_off",
                            "treat_ac_field", "treat_ac_field_decay_rate", "treat_ac_field_dc_on",
                            "treat_ac_field_dc_off", "treat_dc_field", "treat_dc_field_decay_rate",
                            "treat_dc_field_ac_on", "treat_dc_field_ac_off", "treat_dc_field_phi",
                            "treat_dc_field_theta", 'description'] if key in records[0]]
    state = lambda rec: tuple(str(rec.get(key, "")).strip() for key in keys)
    run = [records[0]]
    for rec in records[1:] + [None]:
        if rec is not None and state(rec) == state(run[-1]):
            run.append(rec)
            continue
        for mark in ("_tail_check", "_ptrm_check"):
            if not all(r.get(mark) for r in run):
                for r in run:
                    r.pop(mark, None)
        run = [rec]


def _records_by_specimen(recs):
    """
    Group measurement records by specimen name.

    Args:
        recs (list): measurement records (dicts)

    Returns:
        dict: specimen name: list of records
    """
    groups = {}
    for rec in recs:
        if 'specimen' in rec:
            groups.setdefault(rec['specimen'], []).append(rec)
    return groups


def measurements_methods3(meas_data, noave,savelast=False):
    """
    Add necessary method codes, experiment names, sequence, etc.
    """
#
    if noave:
        noave = 1
    else:
        noave = 0
    if savelast:
        noave=0
    version_num = get_version()
    seqnum = 0
    sids = get_specs(meas_data)
# list  of measurement records for this specimen
#
# step through spec by spec
#
    SpecTmps, SpecOuts = [], []
    recs_of = _records_by_specimen(meas_data)
    for spec in sids:
        TRM, IRM3D, ATRM, CR, AC = 0, 0, 0, 0, 0
        expcodes = ""
# first collect all data for this specimen and do lab treatments
        # list  of measurement records for this specimen
        SpecRecs = recs_of[spec]
        for rec in SpecRecs:
            if 'quality' not in list(rec.keys()):
                rec['quality'] = 'g'
            tmpmeths = rec['method_codes'].split(":")
            # a pTRM tail check coded by the converter: the passes below tell tail checks from
            # the order of the steps, and miss one that does not follow the in-field step at
            # its temperature (e.g. after an additivity check, as in the MT4 protocol of
            # ThellierTool); it is marked here and given its code after them
            if "LT-PTRM-MD" in tmpmeths:
                rec["_tail_check"] = True
            # likewise a pTRM check that does not follow a zero-field step at a higher temperature
            # (e.g. two checks in a row, or one after the in-field step at its temperature)
            if "LT-PTRM-I" in tmpmeths:
                rec["_ptrm_check"] = True
            meths = []
            if 'LP-HYS' in tmpmeths:
                HYS = 1  # catch these!
            if "LP-TRM" in tmpmeths:
                TRM = 1  # catch these suckers here!
            if "LP-IRM-3D" in tmpmeths:
                IRM3D = 1  # catch these suckers here!
            elif "LP-AN-TRM" in tmpmeths:
                ATRM = 1  # catch these suckers here!
            elif "LP-CR-TRM" in tmpmeths:
                CR = 1  # catch these suckers here!
            elif "LT-PTRM-AC" in tmpmeths:
                AC = 1  # catch these suckers here!
# Bypass overwriting method codes if "B" and "D" demag types used by Scott Bogue have been used
            elif rec['method_codes'] == "LP-ARM:LT-NO:LP-DIR-AF" or rec['method_codes'] == "LP-ARM-AFD:LT-AF-Z:LP-DIR-AF":
                pass
# microwave steps have no temperature, so the rules below would take them for NRMs and IRMs
            elif any(code.startswith(("LT-M-", "LT-PMRM")) for code in tmpmeths):
                meths = [code for code in tmpmeths if code.startswith("LT-")]
#
# otherwise write over existing method codes
#
# find NRM data (LT-NO)
#
      
            elif float(rec["meas_temp"]) >= 273. and float(rec["meas_temp"]) <= 323.:
                # between 0 and 50C is room T measurement
                if ("meas_dc_field" not in list(rec.keys()) or float(rec["meas_dc_field"]) == 0 or rec["meas_dc_field"] == "") and ("meas_ac_field" not in list(rec.keys()) or float(rec["meas_ac_field"]) == 0 or rec["meas_ac_field"] == ""):
                    # measurement done in zero field!
                    if "treat_temp" not in list(rec.keys()) or str(rec["treat_temp"]).strip() == "" or (float(rec["treat_temp"]) >= 273. and float(rec["treat_temp"]) < 298.):
                        # between 0 and 50C is room T treatment
                        if "treat_ac_field" not in list(rec.keys()) or str(rec["treat_ac_field"]) == "" or float(rec["treat_ac_field"]) == 0:
                            # no AF
                            # no IRM!
                            if "treat_dc_field" not in list(rec.keys()) or str(rec["treat_dc_field"]) == "" or float(rec["treat_dc_field"]) == 0:
                                if "LT-NO" not in meths:
                                    meths.append("LT-NO")
                            elif "LT-IRM" not in meths:
                                meths.append("LT-IRM")  # it's an IRM
#
# find AF/infield/zerofield
#
                        # no ARM
                        elif "treat_dc_field" not in list(rec.keys()) or rec["treat_dc_field"] == "" or float(rec["treat_dc_field"]) == 0:
                            if "LT-AF-Z" not in meths:
                                meths.append("LT-AF-Z")
                        else:  # yes ARM
                            if "LT-AF-I" not in meths:
                                meths.append("LT-AF-I")
#
# find Thermal/infield/zerofield
#
                    elif (rec is SpecRecs[0] and not TRM and 298 <= float(rec["treat_temp"]) <= 303.15
                          and not any(code in tmpmeths for code in ("LT-T-I", "LT-PTRM-I", "LT-PTRM-MD", "LT-PTRM-Z"))
                          and ("treat_dc_field" not in rec or str(rec["treat_dc_field"]).strip() == ""
                               or float(rec["treat_dc_field"]) == 0)):
                        # a first step at 25 to 30C is the NRM at room temperature (e.g. jr6 T25, 2G 25C)
                        meths.append("LT-NO")
                    elif 298 <= float(rec["treat_temp"]) <= 323 and any(code.startswith("LT-") for code in tmpmeths):
                        # 25 to 50C: an NRM or a heating, as the converter coded it
                        meths.extend(code for code in tmpmeths if code.startswith("LT-"))
                    elif float(rec["treat_temp"]) >= 298:  # treatment done at  high T
                        if TRM == 1:
                            if "LT-T-I" not in meths:
                                # TRM - even if zero applied field!
                                meths.append("LT-T-I")
                        # no TRM
                        elif "treat_dc_field" not in list(rec.keys()) or rec["treat_dc_field"] == "" or float(rec["treat_dc_field"]) == 0.:
                            if "LT-T-Z" not in meths:
                                # don't overwrite if part of a TRM experiment!
                                meths.append("LT-T-Z")
                        else:  # yes TRM
                            if "LT-T-I" not in meths:
                                meths.append("LT-T-I")
#
# find low-T infield,zero field
#
                    else:  # treatment done at low T
                        # no field
                        if "treat_dc_field" not in list(rec.keys()) or rec["treat_dc_field"] == "" or float(rec["treat_dc_field"]) == 0:
                            if "LT-LT-Z" not in meths:
                                meths.append("LT-LT-Z")
                        else:  # yes field
                            if "LT-LT-I" not in meths:
                                meths.append("LT-LT-I")

                if "susc_chi_volume" in list(rec.keys()) or "susc_chi_mass" in list(rec.keys()):
                    if "LP-X" not in meths:
                        meths.append("LP-X")
                # measurement in presence of dc field and not susceptibility;
                # hysteresis!
                elif "meas_lab_dc_field" in list(rec.keys()) and rec["meas_lab_dc_field"] != 0:
                    # if "LP-HYS" not in meths:
                    #    hysq = input("Is this a hysteresis experiment? [1]/0")
                    #    if hysq == "" or hysq == "1":
                    #        meths.append("LP-HYS")
                    #    else:
                    #        metha = input(
                    #            "Enter the lab protocol code that best describes this experiment ")
                    #        meths.append(metha)
                    if HYS:
                        meths.append("LP-HYS")
                methcode = ""
                for meth in meths:
                    methcode = methcode + meth.strip() + ":"
                rec["method_codes"] = methcode[:-1]  # assign them back
#
# done with first pass, collect and assign provisional method codes
            if "description" not in list(rec.keys()):
                rec["description"] = ""
            if "standard" not in list(rec.keys()):
                rec["standard"] = "s"
            rec["citations"] = "This study"
            SpecTmps.append(rec)
# ready for second pass through, step through specimens, check whether ptrm, ptrm tail checks, or AARM, etc.
#
    recs_of = _records_by_specimen(SpecTmps)
    for spec in sids:
        MD, pTRM, IZ, ZI = 0, 0, 0, 0  # these are flags for the lab protocol codes
        expcodes = ""
        NewSpecs, SpecMeths = [], []
        experiment_name, measnum = "", 0
        if IRM3D == 1:
            experiment_name = "LP-IRM-3D"
        if ATRM == 1:
            experiment_name = "LP-AN-TRM"
        if CR == 1:
            experiment_name = "LP-CR"
        NewSpecs = list(recs_of[spec])
#
# first look for replicate measurements
#
        Ninit = len(NewSpecs)
        _warn_checks_above_peak(NewSpecs)
        if savelast:
            NewSpecs=NewSpecs[-1] # just keep thelast one
        elif not noave:
            # vspec_magic3 averages each run of consecutive records with the same treatment and
            # keeps the last record of the run; it is a tail check only if every record of the
            # run is one (a zero-field step and the tail check after it are averaged together)
            _keep_check_marks_of_whole_runs(NewSpecs)
            # averages replicate measurements, returns treatment keys that are
            # being used
            vdata, treatkeys = vspec_magic3(NewSpecs)
            if len(vdata) != len(NewSpecs):
                # print spec,'started with ',Ninit,' ending with ',len(vdata)
                NewSpecs = vdata
                # print "Averaged replicate measurements"
#
# now look through this specimen's records - try to figure out what experiment it is
#
        if len(NewSpecs) > 1:  # more than one meas for this spec - part of an unknown experiment
            SpecMeths = get_list(NewSpecs, 'method_codes').split(":")
            # TRM steps, could be TRM acquisition, Shaw or a Thellier
            # experiment or TDS experiment
            if "LT-T-I" in SpecMeths and experiment_name == "":
                #
                # collect all the infield steps and look for changes in dc field vector
                #
                Steps, TI = [], 1
                for rec in NewSpecs:
                    methods = get_list(NewSpecs, 'method_codes').split(":")
                    if "LT-T-I" in methods:
                        Steps.append(rec)  # get all infield steps together
                rec_bak = Steps[0]
                if "treat_dc_field_phi" in list(rec_bak.keys()) and "treat_dc_field_theta" in list(rec_bak.keys()):
                    # at least there is field orientation info
                    if rec_bak["treat_dc_field_phi"] != "" and rec_bak["treat_dc_field_theta"] != "":
                        phi0, theta0 = rec_bak["treat_dc_field_phi"], rec_bak["treat_dc_field_theta"]
                        for k in range(1, len(Steps)):
                            rec = Steps[k]
                            phi, theta = rec["treat_dc_field_phi"], rec["treat_dc_field_theta"]
                            if phi != phi0 or theta != theta0:
                                ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                if "LT-AF-I" in SpecMeths and "LT-AF-Z" in SpecMeths:  # must be Shaw :(
                    experiment_name = "LP-PI-TRM:LP-PI-ALT-AFARM"
                elif TRM == 1:
                    experiment_name = "LP-TRM"
            else:
                TI = 0  # no infield steps at all
            if ("LT-T-Z" in SpecMeths or "LT-LT-Z" in SpecMeths) and experiment_name == "":  # thermal demag steps
                if TI == 0:
                    experiment_name = "LP-DIR-T"  # just ordinary thermal demag
                    # alternating field and then thermal demagnetization (AF steps
                    # after a low-temperature demagnetization are not LP-DIR-AFT)
                    step_codes = [rec['method_codes'].split(':') for rec in NewSpecs]
                    first_af = next((k for k, c in enumerate(step_codes) if "LT-AF-Z" in c), None)
                    first_t = next((k for k, c in enumerate(step_codes) if "LT-T-Z" in c), None)
                    if first_af is not None and first_t is not None and first_af < first_t:
                        experiment_name = "LP-DIR-AFT"
                elif TRM != 1:  # heart pounding - could be some  kind of TRM normalized paleointensity or LP-TRM-TD experiment
                    Temps = []
                    for step in Steps:  # check through the infield steps - if all at same temperature, then must be a demag of a total TRM with checks
                        if step['treat_temp'] not in Temps:
                            Temps.append(step['treat_temp'])
                    if len(Temps) > 1:
                        experiment_name = "LP-PI-TRM"  # paleointensity normalized by TRM
                    else:
                        # thermal demag of a lab TRM (could be part of a
                        # LP-PI-TDS experiment)
                        experiment_name = "LP-TRM-TD"
                TZ = 1
            else:
                TZ = 0  # no zero field steps at all
            if "LT-AF-I" in SpecMeths:  # ARM steps
                Steps = []
                for rec in NewSpecs:
                    tmp = rec["method_codes"].split(":")
                    methods = []
                    for meth in tmp:
                        methods.append(meth.strip())
                    if "LT-AF-I" in methods:
                        Steps.append(rec)  # get all infield steps together
                rec_bak = Steps[0]
                if "treat_dc_field_phi" in list(rec_bak.keys()) and "treat_dc_field_theta" in list(rec_bak.keys()):
                    # at least there is field orientation info
                    if rec_bak["treat_dc_field_phi"] != "" and rec_bak["treat_dc_field_theta"] != "":
                        phi0, theta0 = rec_bak["treat_dc_field_phi"], rec_bak["treat_dc_field_theta"]
                        ANIS = 0
                        for k in range(1, len(Steps)):
                            rec = Steps[k]
                            phi, theta = rec["treat_dc_field_phi"], rec["treat_dc_field_theta"]
                            if phi != phi0 or theta != theta0:
                                ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                        if ANIS == 1:
                            experiment_name = "LP-AN-ARM"
                if experiment_name == "":  # not anisotropy of ARM - acquisition?
                    field0 = rec_bak["treat_dc_field"]
                    ARM = 0
                    for k in range(1, len(Steps)):
                        rec = Steps[k]
                        field = rec["treat_dc_field"]
                        if field != field0:
                            ARM = 1
                    if ARM == 1:
                        experiment_name = "LP-ARM"
                AFI = 1
            else:
                AFI = 0  # no ARM steps at all
            if "LT-AF-Z" in SpecMeths and experiment_name == "":  # AF demag steps
                if AFI == 0:
                    experiment_name = "LP-DIR-AF"  # just ordinary AF demag
                else:  # heart pounding - a pseudothellier?
                    experiment_name = "LP-PI-ARM"
                AFZ = 1
            else:
                AFZ = 0  # no AF demag at all
            if "LT-IRM" in SpecMeths:  # IRM
                Steps = []
                for rec in NewSpecs:
                    tmp = rec["method_codes"].split(":")
                    methods = []
                    for meth in tmp:
                        methods.append(meth.strip())
                    if "LT-IRM" in methods:
                        Steps.append(rec)  # get all infield steps together
                rec_bak = Steps[0]
                if "treat_dc_field_phi" in list(rec_bak.keys()) and "treat_dc_field_theta" in list(rec_bak.keys()):
                    # at least there is field orientation info
                    if rec_bak["treat_dc_field_phi"] != "" and rec_bak["treat_dc_field_theta"] != "":
                        phi0, theta0 = rec_bak["treat_dc_field_phi"], rec_bak["treat_dc_field_theta"]
                        ANIS = 0
                        for k in range(1, len(Steps)):
                            rec = Steps[k]
                            phi, theta = rec["treat_dc_field_phi"], rec["treat_dc_field_theta"]
                            if phi != phi0 or theta != theta0:
                                ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                        if ANIS == 1:
                            experiment_name = "LP-AN-IRM"
                if experiment_name == "":  # not anisotropy of IRM - acquisition?
                    field0 = rec_bak["treat_dc_field"]
                    IRM = 0
                    for k in range(1, len(Steps)):
                        rec = Steps[k]
                        field = rec["treat_dc_field"]
                        if field != field0:
                            IRM = 1
                    if IRM == 1:
                        experiment_name = "LP-IRM"
                IRM = 1
            else:
                IRM = 0  # no IRM at all
            if "LP-X" in SpecMeths:  # susceptibility run
                Steps = get_dictitem(NewSpecs, 'method_codes', 'LT-X', 'has')
                if len(Steps) > 0:
                    rec_bak = Steps[0]
                    if "treat_dc_field_phi" in list(rec_bak.keys()) and "treat_dc_field_theta" in list(rec_bak.keys()):
                        # at least there is field orientation info
                        if rec_bak["treat_dc_field_phi"] != "" and rec_bak["treat_dc_field_theta"] != "":
                            phi0, theta0 = rec_bak["treat_dc_field_phi"], rec_bak["treat_dc_field_theta"]
                            ANIS = 0
                            for k in range(1, len(Steps)):
                                rec = Steps[k]
                                phi, theta = rec["treat_dc_field_phi"], rec["treat_dc_field_theta"]
                                if phi != phi0 or theta != theta0:
                                    ANIS = 1   # if direction changes, is some sort of anisotropy experiment
                            if ANIS == 1:
                                experiment_name = "LP-AN-MS"
            else:
                CHI = 0  # no susceptibility at all
    #
    # now need to deal with special thellier experiment problems - first clear up pTRM checks and  tail checks
    #
            if experiment_name == "LP-PI-TRM":  # is some sort of thellier experiment
                rec_bak = NewSpecs[0]
                tmp = rec_bak["method_codes"].split(":")
                methbak = []
                for meth in tmp:
                    methbak.append(meth.strip())  # previous steps method codes
                for k in range(1, len(NewSpecs)):
                    rec = NewSpecs[k]
                    tmp = rec["method_codes"].split(":")
                    meths = []
                    for meth in tmp:
                        # get this guys method codes
                        meths.append(meth.strip())
    #
    # check if this is a pTRM check
    #
                    if float(rec["treat_temp"]) < float(rec_bak["treat_temp"]):  # went backward
                        if "LT-PTRM-AC" in rec['method_codes']:
                            methcodes = methcodes + "LT-PTRM-AC"
                        elif "LT-T-I" in meths and "LT-T-Z" in methbak:  # must be a pTRM check after first z
                            #
                            # replace LT-T-I method code with LT-PTRM-I
                            #
                            methcodes = ""
                            for meth in meths:
                                if meth != "LT-T-I":
                                    methcode = methcode + meth.strip() + ":"
                            methcodes = methcodes + "LT-PTRM-I"
                            meths = methcodes.split(":")
                            pTRM = 1
                        elif "LT-T-Z" in meths and "LT-T-I" in methbak:  # must be pTRM check after first I
                            #
                            # replace LT-T-Z method code with LT-PTRM-Z
                            #
                            methcodes = ""
                            for meth in meths:
                                if meth != "LT-T-Z":
                                    methcode = methcode + meth + ":"
                            methcodes = methcodes + "LT-PTRM-Z"
                            meths = methcodes.split(":")
                            pTRM = 1
                    if rec.pop("_ptrm_check", False) and "LT-T-I" in meths:
                        meths[meths.index("LT-T-I")] = "LT-PTRM-I"
                        pTRM = 1
                    methcodes = ""
                    for meth in meths:
                        methcodes = methcodes + meth.strip() + ":"
                    # attach new method code
                    rec["method_codes"] = methcodes[:-1]
                    rec_bak = rec  # next previous record
                    tmp = rec_bak["method_codes"].split(":")
                    methbak = []
                    for meth in tmp:
                        # previous steps method codes
                        methbak.append(meth.strip())
    #
    # done with assigning pTRM checks.  data should be "fixed" in NewSpecs
    #
    # now let's find out which steps are infield zerofield (IZ) and which are zerofield infield (ZI)
    #
                rec_bak = NewSpecs[0]
                tmp = rec_bak["method_codes"].split(":")
                methbak = []
                for meth in tmp:
                    methbak.append(meth.strip())  # previous steps method codes
                if "LT-NO" not in methbak:  # first measurement is not NRM
                    if "LT-T-I" in methbak:
                        IZorZI = "LP-PI-TRM-IZ"  # first pair is IZ
                    if "LT-T-Z" in methbak:
                        IZorZI = "LP-PI-TRM-ZI"  # first pair is ZI
                    if IZorZI not in methbak:
                        methbak.append(IZorZI)
                    methcode = ""
                    for meth in methbak:
                        methcode = methcode + meth + ":"
                    # fix first heating step when no NRM
                    NewSpecs[0]["method_codes"] = methcode[:-1]
                else:
                    IZorZI = ""  # first measurement is NRM and not one of a pair
                zero_field_temps = [float(NewSpecs[0]["treat_temp"])] if "LT-T-Z" in methbak else []
                for k in range(1, len(NewSpecs)):  # hunt through measurements again
                    rec = NewSpecs[k]
                    tmp = rec["method_codes"].split(":")
                    meths = []
                    for meth in tmp:
                        # get this guys method codes
                        meths.append(meth.strip())
                    # an in-field step at a temperature of a zero-field step still to come
                    new_temp = float(rec["treat_temp"]) not in zero_field_temps and any(
                        "LT-T-Z" in later["method_codes"].split(":") and
                        float(later["treat_temp"]) == float(rec["treat_temp"]) for later in NewSpecs[k + 1:])
                    if "LT-T-Z" in meths:
                        zero_field_temps.append(float(rec["treat_temp"]))
    #
    # check if this start a new temperature step of a infield/zerofield pair
    #
                    # new pair? (a tail check coded by the converter is not one)
                    if rec.get("_tail_check"):
                        pass
                    elif float(rec["treat_temp"]) > float(rec_bak["treat_temp"]) and "LT-PTRM-I" not in methbak:
                        if "LT-T-I" in meths:  # infield of this pair
                            IZorZI = "LP-PI-TRM-IZ"
                            IZ = 1  # at least one IZ pair
                        elif "LT-T-Z" in meths:  # zerofield
                            IZorZI = "LP-PI-TRM-ZI"
                            ZI = 1  # at least one ZI pair
                    # new pair after out of sequence PTRM check?
                    elif float(rec["treat_temp"]) > float(rec_bak["treat_temp"]) and "LT-PTRM-I" in methbak and (
                            IZorZI != "LP-PI-TRM-ZI" or ("LT-T-I" in meths and new_temp)):
                        if "LT-T-I" in meths:  # infield of this pair
                            IZorZI = "LP-PI-TRM-IZ"
                            IZ = 1  # at least one IZ pair
                        elif "LT-T-Z" in meths:  # zerofield
                            IZorZI = "LP-PI-TRM-ZI"
                            ZI = 1  # at least one ZI pair
                    if float(rec["treat_temp"]) == float(rec_bak["treat_temp"]):  # stayed same temp
                        if "LT-T-Z" in meths and "LT-T-I" in methbak and IZorZI == "LP-PI-TRM-ZI":  # must be a tail check
                            #
                            # replace LT-T-Z method code with LT-PTRM-MD
                            #
                            methcodes = ""
                            for meth in meths:
                                if meth != "LT-T-Z":
                                    methcode = methcode + meth + ":"
                            methcodes = methcodes + "LT-PTRM-MD"
                            meths = methcodes.split(":")
                            MD = 1
                    if rec.pop("_tail_check", False) and "LT-PTRM-MD" not in meths:
                        # a tail check that the order of the steps did not show, coded as one is above
                        meths = ["LT-PTRM-MD"]
                        MD = 1
    # fix method codes
                    if "LT-PTRM-I" not in meths and "LT-PTRM-MD" not in meths and IZorZI not in meths:
                        meths.append(IZorZI)
                    newmeths = []
                    for meth in meths:
                        if meth not in newmeths:
                            newmeths.append(meth)  # try to get uniq set
                    methcode = ""
                    for meth in newmeths:
                        methcode = methcode + meth + ":"
                    rec["method_codes"] = methcode[:-1]
                    rec_bak = rec  # moving on to next record, making current one the backup
                    # get last specimen's method codes in a list
                    methbak = rec_bak["method_codes"].split(":")

    #
    # done with this specimen's records, now  check if any pTRM checks or MD checks
    #
                if pTRM == 1:
                    experiment_name = experiment_name + ":LP-PI-ALT-PTRM"
                if MD == 1:
                    experiment_name = experiment_name + ":LP-PI-BT-MD"
                if IZ == 1 and ZI == 1:
                    experiment_name = experiment_name + ":LP-PI-BT-IZZI"
                if IZ == 1 and ZI == 0:
                    experiment_name = experiment_name + ":LP-PI-IZ"  # Aitken method
                if IZ == 0 and ZI == 1:
                    experiment_name = experiment_name + ":LP-PI-ZI"  # Coe method
                IZ, ZI, pTRM, MD = 0, 0, 0, 0  # reset these for next specimen
                for rec in NewSpecs:  # fix the experiment name for all recs for this specimen and save in SpecOuts
                    # assign an experiment name to all specimen measurements
                    # from this specimen
                    if experiment_name != "":
                        rec["method_codes"] = rec["method_codes"] + \
                            ":" + experiment_name
                    rec["experiment"] = spec + ":" + experiment_name
                    rec['treat_step_num'] = '%i' % (
                        measnum)  # assign measurement numbers
                    rec['sequence'] = '%i' % (seqnum)
                    seqnum += 1
                    measnum += 1
                    SpecOuts.append(rec)
            elif experiment_name == "LP-PI-TRM:LP-PI-ALT-AFARM":  # is a Shaw experiment!
                ARM, TRM = 0, 0
                for rec in NewSpecs:  # fix the experiment name for all recs for this specimen and save in SpecOuts
                    # assign an experiment name to all specimen measurements from this specimen
                    # make the second ARM in Shaw experiments LT-AF-I-2, stick
                    # in the AF of ARM and TRM codes
                    meths = rec["method_codes"].split(":")
                    if ARM == 1:
                        if "LT-AF-I" in meths:
                            del meths[meths.index("LT-AF-I")]
                            meths.append("LT-AF-I-2")
                            ARM = 2
                        if "LT-AF-Z" in meths and TRM == 0:
                            meths.append("LP-ARM-AFD")
                    if TRM == 1 and ARM == 1:
                        if "LT-AF-Z" in meths:
                            meths.append("LP-TRM-AFD")
                    if ARM == 2:
                        if "LT-AF-Z" in meths:
                            meths.append("LP-ARM2-AFD")
                    newcode = ""
                    for meth in meths:
                        newcode = newcode + meth + ":"
                    rec["method_codes"] = newcode[:-1]
                    if "LT-AF-I" in meths:
                        ARM = 1
                    if "LT-T-I" in meths:
                        TRM = 1
                    rec["method_codes"] = rec["method_codes"] + \
                        ":" + experiment_name
                    rec["experiment"] = spec + ":" + experiment_name
                    rec['treat_step_num'] = '%i' % (
                        measnum)  # assign measurement numbers
                    rec['sequence'] = '%i' % (seqnum)
                    seqnum += 1
                    measnum += 1
                    SpecOuts.append(rec)
            else:  # not a Thellier-Thellier  or a Shaw experiemnt
                for rec in NewSpecs:
                    if experiment_name == "":
                        # a single treatment step (ARM, IRM, TRM...) measured with NRMs keeps its code
                        if not any(code.startswith("LT-") and code != "LT-NO"
                                   for code in rec["method_codes"].split(":")):
                            rec["method_codes"] = "LT-NO"
                        rec["experiment"] = spec + ":LT-NO"
                        rec['treat_step_num'] = '%i' % (
                            measnum)  # assign measurement numbers
                        rec['sequence'] = '%i' % (seqnum)
                        seqnum += 1
                        measnum += 1
                    else:
                        if experiment_name not in rec['method_codes']:
                            rec["method_codes"] = rec["method_codes"] + \
                                ":" + experiment_name
                            rec["method_codes"] = rec["method_codes"].strip(
                                ':')
                        rec['treat_step_num'] = '%i' % (
                            measnum)  # assign measurement numbers
                        rec['sequence'] = '%i' % (seqnum)
                        seqnum += 1
                        measnum += 1
                        rec["experiment"] = spec + ":" + experiment_name
                    rec["software_packages"] = version_num
                    SpecOuts.append(rec)
        else:
            NewSpecs[0]["experiment"] = spec + ":" + \
                NewSpecs[0]['method_codes'].split(':')[0]
            NewSpecs[0]["software_packages"] = version_num
            # just copy over the single record as is
            SpecOuts.append(NewSpecs[0])
    # added to get rid of colons in experiment names
    SpecOutsNoColons=[]
    num=1
    for rec in SpecOuts:
        experiment=rec['experiment']
        newex=experiment.replace(':','_')
        rec['experiment']=newex
        rec['measurement']=newex+'-'+str(num)
        num+=1
        SpecOutsNoColons.append(rec)
    for rec in SpecOutsNoColons:
        rec.pop("_tail_check", None)  # marks not used (e.g. outside a Thellier experiment)
        rec.pop("_ptrm_check", None)
    return SpecOutsNoColons


def parse_samp_con(samp_con, Z=1):
    """
    Split a sample naming convention such as "4-2" or "7-3" into the
    convention and its number of characters, as parse_site uses them:
    4-Z takes the site name to be the sample name without its last Z - 1
    characters, 7-Z takes it to be the first Z characters of the sample name.

    Parameters
    ----------
    samp_con : str
        naming convention, e.g. "1", "4-2", "7-3"
    Z : int
        number of characters returned for conventions other than 4 and 7

    Returns
    -------
    convention : str, e.g. "4"
    Z : int
    message : str, empty unless the convention is 4 or 7 without a number of
        characters, or with one that would give empty site names (4-1 or 7-0)

    Examples
    --------
    >>> pmag.parse_samp_con("7-4")
    ('7', 4, '')
    >>> pmag.parse_samp_con("2")
    ('2', 1, '')
    """
    convention, _, chars = str(samp_con).strip().partition("-")
    convention = convention.strip()
    if convention not in ("4", "7"):
        return convention, Z, ""
    chars = chars.strip()
    if not chars.isdecimal():
        return convention, Z, ("naming convention option [{0}] must be in form "
                               "{0}-Z where Z is an integer".format(convention))
    Z = int(chars)
    if (convention == "4" and Z < 2) or (convention == "7" and Z < 1):
        return convention, Z, ("naming convention {}-{} would give empty site names "
                               "(4-Z removes the last Z - 1 characters of the sample name, "
                               "7-Z keeps the first Z)".format(convention, Z))
    return convention, Z, ""


def parse_site(sample, convention, Z):
    """
    Parse the site name from the sample name using the specified convention
    """
    convention = str(convention)
    site = sample  # default is that site = sample
#
#
# Sample is final letter on site designation eg:  TG001a (used by SIO lab
# in San Diego)
    if convention == "1":
        return sample[:-1]  # peel off terminal character
#
# Site-Sample format eg:  BG94-1  (used by PGL lab in Beijing)
#
    if convention == "2":
        parts = sample.strip('-').split('-')
        return parts[0]
#
# Sample is XXXX.YY where XXX is site and YY is sample
#
    if convention == "3":
        parts = sample.split('.')
        return parts[0]
#
# Sample is XXXXYYY where XXX is site desgnation and YYY is Z long integer
#
    if convention == "4":
        k = int(Z) - 1
        return sample[0:-k]  # peel off Z characters from site

    if convention == "5":  # sample == site
        return sample

    if convention == "6":  # should be names in orient.txt
        print("-W- Finding names in orient.txt is not currently supported")

    if convention == "7":  # peel off Z characters for site
        k = int(Z)
        return sample[0:k]

    if convention == "8":  # split by '_', return spec/sample/site
        parts=sample.split('_')
        spec=sample
        samp=parts[0]+'_'+parts[1]
        site=parts[0]
        return (spec,samp,site)


    print("Error in site parsing routine")
    return


def get_samp_con():
    """
    Get sample naming convention.
    """
#
    samp_con, Z = "", ""
    while samp_con == "":
        samp_con = input("""
        Sample naming convention:
            [1] XXXXY: where XXXX is an arbitrary length site designation and Y
                is the single character sample designation.  e.g., TG001a is the
                first sample from site TG001.    [default]
            [2] XXXX-YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            [3] XXXX.YY: YY sample from site XXXX (XXX, YY of arbitrary length)
            [4-Z] XXXX[YYY]:  YYY is sample designation with Z characters from site XXX
            [5] site name same as sample
            [6] site is entered under a separate column
            [7-Z] [XXXX]YYY:  XXXX is site designation with Z characters with sample name XXXXYYYY
            NB: all others you will have to customize your self
                 or e-mail ltauxe@ucsd.edu for help.
            select one:
""")
    #
        if samp_con == "" or samp_con == "1":
            samp_con, Z = "1", 1
        if "4" in samp_con:
            if "-" not in samp_con:
                print("option [4] must be in form 4-Z where Z is an integer")
                samp_con = ""
            else:
                Z = samp_con.split("-")[1]
                samp_con = "4"
        if "7" in samp_con:
            if "-" not in samp_con:
                print("option [7] must be in form 7-Z where Z is an integer")
                samp_con = ""
            else:
                Z = samp_con.split("-")[1]
                samp_con = "7"
        if not samp_con.isdigit() or int(samp_con) > 7:
            print("Try again\n ")
            samp_con = ""
    return samp_con, Z


def get_tilt(dec_geo, inc_geo, dec_tilt, inc_tilt):
    """
    Return the bedding orientation (dip direction, dip) such that applying
    pmag.dotilt to (dec_geo, inc_geo) with that bedding yields
    (dec_tilt, inc_tilt). This is the inverse of pmag.dotilt.

    Parameters
    ----------
    dec_geo : declination in geographic coordinates
    inc_geo : inclination in geographic coordinates
    dec_tilt : declination in tilt-corrected coordinates
    inc_tilt : inclination in tilt-corrected coordinates

    Returns
    -------
    DipDir, Dip : tuple of dip direction (degrees, 0-360) and dip
        (degrees, 0-90). When the geographic and tilt-corrected
        directions are identical (no tilt), bedding is undefined and
        the function returns (0.0, 0.0).

    Examples
    --------
    >>> pmag.get_tilt(85,110,80.2,112.3)
    (223.67057238530975, 2.95374920443805)
    """
    GCart = np.asarray(dir2cart([dec_geo, inc_geo, 1.]), dtype=float)
    TCart = np.asarray(dir2cart([dec_tilt, inc_tilt, 1.]), dtype=float)
    # No tilt: bedding is undefined; return a horizontal-bedding answer.
    if np.allclose(GCart, TCart):
        return 0.0, 0.0
    # Strike axis is the horizontal unit vector S with G·S = T·S, i.e.
    # (G - T) · S = 0. Equivalently, S is perpendicular to the horizontal
    # projection of (G - T): if Dh = (Gx - Tx, Gy - Ty), then S is one of
    # ±(Dh.y, -Dh.x, 0) / |Dh|.
    Dx, Dy = GCart[0] - TCart[0], GCart[1] - TCart[1]
    Dh = np.sqrt(Dx * Dx + Dy * Dy)
    if Dh < 1e-12:
        # G and T share their horizontal direction but differ vertically —
        # not produced by a normal bedding tilt; treat as degenerate.
        return 0.0, 0.0
    SCart = np.array([Dy / Dh, -Dx / Dh, 0.])
    # Two strike directions are mathematically equidistant; dotilt's
    # rotation axis is the one for which the rotation from G to T around
    # +S (right-hand rule) is positive — i.e. (G × T) · S > 0.
    if np.dot(np.cross(GCart, TCart), SCart) < 0:
        SCart = -SCart
    SDir = cart2dir(SCart)
    # dotilt rotates around an axis at azimuth (dip_direction + 90°),
    # so dip direction = strike azimuth - 90°.
    DipDir = (SDir[0] - 90.) % 360.
    # Dip is the rotation angle around the strike axis. Use spherical
    # law of cosines on the triangle (G, T, strike): G and T are both
    # at angle d from S, and the angle at S equals the dip.
    cosd = GCart[0] * SCart[0] + GCart[1] * SCart[1]
    cosTheta = float(np.dot(GCart, TCart))
    Dip = np.degrees(np.arccos((cosTheta - cosd**2) / (1. - cosd**2)))
    return DipDir, Dip


def _unit_vectors(decs, incs):
    """unit vectors (n x 3) of declinations and inclinations in degrees"""
    decs, incs = np.radians(decs), np.radians(incs)
    return np.column_stack([np.cos(decs) * np.cos(incs), np.sin(decs) * np.cos(incs),
                            np.sin(incs)])


def _angles_between(decs1, incs1, decs2, incs2):
    """angles in degrees between two sets of directions, element by element"""
    dots = np.sum(_unit_vectors(decs1, incs1) * _unit_vectors(decs2, incs2), axis=1)
    return np.degrees(np.arccos(np.clip(dots, -1., 1.)))


def _azpl_misfits(pairs, az, pl):
    """angles in degrees between the geographic directions of pairs of
    [cdec, cinc, gdec, ginc] and the specimen directions rotated with (az, pl)"""
    n = len(pairs)
    gdec, ginc = dogeo_V(np.column_stack([pairs[:, 0], pairs[:, 1], np.full(n, az), np.full(n, pl)]))
    return _angles_between(gdec, ginc, pairs[:, 2], pairs[:, 3])


def _refine_azpl(pairs, az, pl):
    """
    Least-squares (az, pl) for pairs of [cdec, cinc, gdec, ginc], starting
    from (az, pl). Also returns the change in (az, pl), in degrees, along
    which the misfit grows the least, and the root mean square misfit
    (in radians) that a change of one degree in that direction adds.
    """
    from scipy.optimize import least_squares
    n = len(pairs)
    observed = _unit_vectors(pairs[:, 2], pairs[:, 3])

    def residuals(params):
        gdec, ginc = dogeo_V(np.column_stack([pairs[:, 0], pairs[:, 1],
                                              np.full(n, params[0]), np.full(n, params[1])]))
        return (_unit_vectors(gdec, ginc) - observed).ravel()

    fit = least_squares(residuals, [az, pl])
    eigenvalues, eigenvectors = np.linalg.eigh(fit.jac.T @ fit.jac)
    az, pl = fit.x
    return (float(az) % 360., (float(pl) + 180.) % 360. - 180., eigenvectors[:, 0],
            np.sqrt(max(eigenvalues[0], 0.) / n))


def _azpl_axes_angle(az1, pl1, az2, pl2):
    """the larger of the angles between the X axes and between the Y axes of
    two sample orientations, in degrees"""
    axes1 = _unit_vectors([az1, az1 + 90.], [pl1, 0.])
    axes2 = _unit_vectors([az2, az2 + 90.], [pl2, 0.])
    return np.degrees(np.arccos(np.clip(np.sum(axes1 * axes2, axis=1), -1., 1.))).max()


def get_azpl_from_pairs(pairs, tolerance=0.2, separation=5.):
    """
    Recover the sample orientation (azimuth and plunge of the specimen X axis)
    from several pairs of specimen and geographic directions, so that
    dogeo(cdec, cinc, az, pl) gives (gdec, ginc) for all of them.

    One pair has two solutions (see get_azpl), and a general rotation fitted to
    the pairs ignores the constraint built into dogeo (the Y axis is
    horizontal), so it is not determined when the directions are close to
    parallel. Instead, both solutions of every pair are tried on all the pairs,
    and the one with the smallest root mean square misfit is refined by least
    squares on all of them.

    Parameters
    ----------
    pairs : list of [cdec, cinc, gdec, ginc]
        specimen and geographic directions of the same vectors, e.g. the
        demagnetization steps of the specimens of one sample
    tolerance : float
        root mean square misfit in degrees below which a second orientation
        fits as well as the returned one (default 0.2)
    separation : float
        angle in degrees by which the X or Y axis of a second orientation must
        differ from the returned one to be reported as an alternative
        (default 5)

    Returns
    -------
    az : float
        azimuth of the X axis (0-360)
    pl : float
        plunge of the X axis (positive down, -180 to 180)
    misfit : float
        largest angle in degrees between a given geographic direction and the
        specimen direction rotated with (az, pl)
    alternative : tuple or None
        (az, pl) of an orientation that differs by more than separation and
        fits with a root mean square misfit within tolerance or twice that of
        the returned one, so that the pairs cannot tell the two apart (as for
        one direction, or directions that are all close to parallel); None if
        there is none. The root mean square is used so that one poor step, such
        as a weak one near the origin, does not make an orientation ambiguous

    Examples
    --------
    >>> pairs = [[d, i] + list(pmag.dogeo(d, i, 120., 60.)) for d, i in [[10., 20.], [200., -45.]]]
    >>> az, pl, misfit, alternative = pmag.get_azpl_from_pairs(pairs)
    >>> round(az, 6), round(pl, 6), alternative
    (120.0, 60.0, None)
    """
    pairs = np.atleast_2d(np.asarray(pairs, dtype=float))
    if pairs.size == 0:
        raise ValueError('get_azpl_from_pairs needs at least one pair of directions')
    candidates = []
    for cdec, cinc, gdec, ginc in pairs:
        for az, pl in _azpl_candidates(cdec, cinc, gdec, ginc):
            misfits = _azpl_misfits(pairs, az, pl)
            candidates.append((np.sqrt(np.mean(misfits ** 2)), az, pl))
    candidates.sort(key=lambda c: c[0])
    az, pl, weakest, sensitivity = _refine_azpl(pairs, *candidates[0][1:])
    misfits = _azpl_misfits(pairs, az, pl)
    misfit = misfits.max()
    within = max(tolerance, 2. * np.sqrt(np.mean(misfits ** 2)))
    alternative = None
    # a continuum of solutions: e.g. directions along the specimen Y axis
    # leave the plunge undetermined
    if sensitivity * separation < np.radians(within):
        other_az, other_pl = az + 2. * separation * weakest[0], pl + 2. * separation * weakest[1]
        alternative = (float(other_az) % 360., (float(other_pl) + 180.) % 360. - 180.)
    # a second, separate solution: e.g. the two solutions of one direction
    for rms, other_az, other_pl in candidates[1:]:
        if alternative is not None or rms > within + separation:
            break  # sorted: the rest fit worse still
        if _azpl_axes_angle(az, pl, other_az, other_pl) <= separation:
            continue
        other_az, other_pl = _refine_azpl(pairs, other_az, other_pl)[:2]
        if _azpl_axes_angle(az, pl, other_az, other_pl) <= separation:
            continue
        if np.sqrt(np.mean(_azpl_misfits(pairs, other_az, other_pl) ** 2)) <= within:
            alternative = (other_az, other_pl)
    return az, pl, float(misfit), alternative


def get_tilt_from_pairs(pairs):
    """
    Recover the bedding orientation (dip direction, dip) from several pairs of
    geographic and tilt-corrected directions, so that dotilt(dec_geo, inc_geo,
    dip_direction, dip) gives (dec_tilt, inc_tilt) for all of them.

    get_tilt solves for one pair, which is poorly determined when that
    direction is close to the strike of the bedding (or to the geographic
    direction itself). The solution of every pair, and horizontal bedding, are
    tried on all the pairs, and the one with the smallest root mean square
    misfit is returned.

    Parameters
    ----------
    pairs : list of [dec_geo, inc_geo, dec_tilt, inc_tilt]

    Returns
    -------
    dip_direction : float
        bedding dip direction (0-360)
    dip : float
        bedding dip
    misfit : float
        largest angle in degrees between a given tilt-corrected direction and
        the geographic direction corrected with (dip_direction, dip)

    Examples
    --------
    >>> pairs = [[d, i] + list(pmag.dotilt(d, i, 200., 45.)) for d, i in [[10., 20.], [200., -45.]]]
    >>> dip_direction, dip, misfit = pmag.get_tilt_from_pairs(pairs)
    >>> round(dip_direction, 6), round(dip, 6)
    (200.0, 45.0)
    """
    pairs = np.atleast_2d(np.asarray(pairs, dtype=float))
    if pairs.size == 0:
        raise ValueError('get_tilt_from_pairs needs at least one pair of directions')
    n = len(pairs)
    candidates = [(0., 0.)] + [get_tilt(*pair) for pair in pairs]
    scored = []
    for dip_direction, dip in candidates:
        tdec, tinc = dotilt_V(np.column_stack([pairs[:, 0], pairs[:, 1],
                                               np.full(n, dip_direction), np.full(n, dip)]))
        misfits = _angles_between(tdec, tinc, pairs[:, 2], pairs[:, 3])
        scored.append((np.sqrt(np.mean(misfits ** 2)), misfits.max(), dip_direction, dip))
    _, misfit, dip_direction, dip = min(scored, key=lambda s: s[0])
    return float(dip_direction) % 360., float(dip), float(misfit)


def _azpl_candidates(cdec, cinc, gdec, ginc):
    """
    The orientations (az, pl) for which dogeo(cdec, cinc, az, pl) gives
    (gdec, ginc): two in general, with plunges in [-180, 180); one, with
    plunge 0, when the specimen direction is along the +/- y axis and the
    plunge is undetermined. See get_azpl.
    """
    X = np.asarray(dir2cart([cdec, cinc, 1.]), dtype=float)
    Xp = np.asarray(dir2cart([gdec, ginc, 1.]), dtype=float)
    a, b = float(X[0]), float(X[2])
    zp = float(Xp[2])
    # Solve a*sin(pl) + b*cos(pl) = zp for pl by writing the LHS as
    # R*sin(pl + phi) with R = sqrt(a^2 + b^2), phi = atan2(b, a).
    r2 = a * a + b * b
    if r2 < 1e-12:
        # Specimen direction along +/- y axis: plunge has no effect on
        # how X maps to Xp, so it is undetermined. Default to pl = 0.
        plunges = [0.0]
    else:
        R = np.sqrt(r2)
        phi = np.arctan2(b, a)
        s = np.arcsin(np.clip(zp / R, -1.0, 1.0))
        # Two candidate plunges; both round-trip exactly through dogeo.
        plunges = [(raw + np.pi) % (2 * np.pi) - np.pi
                   for raw in (s - phi, np.pi - s - phi)]
    solutions = []
    for pl_rad in plunges:
        # With pl known, az comes from the 2D rotation
        #     [xp, yp] = R(az) . [u, v]
        # where u = cos(pl)*X[0] - sin(pl)*X[2] and v = X[1].
        u = np.cos(pl_rad) * a - np.sin(pl_rad) * b
        v = float(X[1])
        xp, yp = float(Xp[0]), float(Xp[1])
        az_deg = float(np.degrees(np.arctan2(yp * u - xp * v,
                                             xp * u + yp * v)))
        # Wrap to [0, 360); guard against tiny negative float values that
        # would otherwise alias to 360.
        if az_deg < 0:
            az_deg += 360.
        if az_deg >= 360.:
            az_deg -= 360.
        solutions.append((az_deg, float(np.degrees(pl_rad))))
    return solutions


def get_azpl(cdec, cinc, gdec, ginc):
    """
    Recover the sample-orientation azimuth and plunge (az, pl) such that
    pmag.dogeo(cdec, cinc, az, pl) yields (gdec, ginc). This is the
    inverse of pmag.dogeo.

    Parameters
    ----------
    cdec : specimen declination
    cinc : specimen inclination
    gdec : geographic declination
    ginc : geographic inclination

    Returns
    -------
    az, pl : tuple of azimuth (degrees, 0-360) and plunge (degrees).

    Notes
    -----
    The forward map (az, pl) -> (gdec, ginc) for a fixed specimen
    direction is generally 2-to-1: two distinct (az, pl) pairs produce
    the same geographic direction. To match the previous function's
    convention (and the conventional drill range), the lower of the two
    valid plunges is returned. When the specimen direction lies along
    the +/- y axis the plunge is undetermined; this function returns 0
    in that case.

    Examples
    --------
    >>> pmag.get_azpl(85, 110, 80.2, 112.3)
    (324.08509406620256, -12.050207555689255)
    """
    candidates = _azpl_candidates(cdec, cinc, gdec, ginc)
    # Match the previous function's scan range pl in [-90, 180]
    # degrees; otherwise accept the smaller candidate.
    in_range = [c for c in candidates if -90. - 1e-7 <= c[1] <= 180. + 1e-7]
    return min(in_range or candidates, key=lambda c: c[1])


def set_priorities(SO_methods, ask):
    """
    Figure out which sample_azimuth to use, if multiple orientation methods
    """
    # if ask set to 1, then can change priorities
    SO_methods = [meth.strip() for meth in SO_methods]
    SO_defaults = list(SO_PRIORITY)
    SO_priorities, prior_list = [], []
    if len(SO_methods) >= 1:
        for l in range(len(SO_defaults)):
            if SO_defaults[l] in SO_methods:
                SO_priorities.append(SO_defaults[l])
    pri, change = 0, "1"
    if ask == 1:
        print("""These methods of sample orientation were found:
      They have been assigned a provisional priority (top = zero, last = highest number) """)
        for m in range(len(SO_defaults)):
            if SO_defaults[m] in SO_methods:
                SO_priorities[SO_methods.index(SO_defaults[m])] = pri
                pri += 1
        while change == "1":
            prior_list = SO_priorities
            for m in range(len(SO_methods)):
                print(SO_methods[m], SO_priorities[m])
            change = input("Change these?  1/[0] ")
            if change != "1":
                break
        SO_priorities = []
        for l in range(len(SO_methods)):
            print(SO_methods[l])
            print(" Priority?   ", prior_list)
            pri = int(input())
            SO_priorities.append(pri)
            del prior_list[prior_list.index(pri)]
    return SO_priorities


def get_EOL(file):
    """
    Find EOL of input file (whether mac,PC or unix format)
    """
    f = open(file, 'r')
    firstline = f.read(350)
    EOL = ""
    for k in range(350):
        if firstline[k:k + 2] == "\r\n":
            print(file, ' appears to be a dos file')
            EOL = '\r\n'
            break
    if EOL == "":
        for k in range(350):
            if firstline[k] == "\r":
                print(file, ' appears to be a mac file')
                EOL = '\r'
    if EOL == "":
        print(file, " appears to be a  unix file")
        EOL = '\n'
    f.close()
    return EOL


def makelist(List):
    """
    Makes a colon delimited list from List.
    
    Parameters
    ----------
    List : any list of strings or numbers
    
    Returns
    -------
    colon delimited list
    
    Examples 
    --------
    >>> pmag.makelist(["mT","T","Am"])
    'mT:T:Am'
    """
    clist = ""
    for element in List:
        clist = clist + element + ":"
    return clist[:-1]


def getvec(gh, lat, lon):
    """
    Evaluates the vector at a given latitude and longitude for a specified
    set of coefficients.

    Parameters
    ----------
    gh : a list of gauss coefficients
    lat : latitude of location
    long : longitude of location

    Returns
    -------
    vec : direction as an array [dec, inc, intensity]
    
    Examples 
    --------
    >>> gh = pmag.doigrf(30,70,10,2022,coeffs=True)
    >>> pmag.getvec(gh, 30,70)
    array([2.025879013093989e+00, 4.737001077378558e+01,
       4.830093295236430e+04])
    """
    sv = []
    pad = 120 - len(gh)
    for x in range(pad):
        gh.append(0.)
    for x in range(len(gh)):
        sv.append(0.)
#! convert to colatitude for MB routine
    itype = 1
    colat = 90. - lat
    date, alt = 2000., 0.  # use a dummy date and altitude
    x, y, z, f = magsyn(gh, sv, date, date, itype, alt, colat, lon)
    vec = cart2dir([x, y, z])
    vec[2] = f
    return vec


def s_l(l, alpha=27.7):
    """
    Get sigma as a function of degree l from Constable and Parker (1988)

    Parameters
    ----------
    l : int
        degree of spherical harmonic expansion
    alpha : float
        alpha parameter for CP88 model, default is 27.7 in CP88
        
    Returns
    -------
    sigma corresponding to degree l
    
    Examples
    --------
    >>> pmag.s_l(4)
    0.36967732888223936    
    """
    a2 = alpha**2
    c_a = 0.547
    s_l = np.sqrt(((c_a**(2. * l)) * a2)/ ((l + 1.) * (2. * l + 1.)))
    return s_l


def mktk03(terms, G2, G3, G1=-18e3, verbose=False, random_seed=None):
    """
    Generates a list of gauss coefficients drawn from the TK03 distribution.

    Parameters
    ----------
    terms : int
            number of terms to return
    G2 : int
         ratio of axial quadrupole term to dipole term
    G3 : int
         ratio of axial octupole term to dipole term
    G1 : float
         value of the axial dipole, default is -18e3 (in nT)
    verbose : default is False
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    gh : list
        list of l,m,g,h field model generated by TK03
    """
    rng = _resolve_rng(random_seed)
    gh = []
    g10, beta, afact = G1, 3.8, 2.4
    g20 = G2 * g10
    g30 = G3 * g10
    alpha = g10/afact
    s1 = s_l(1, alpha=alpha)
    s10 = beta * s1
    gnew = rng.normal(g10, s10)
    if verbose:
        print(1, 0, gnew, 0)
    gh.append(gnew)
    gh.append(rng.normal(0, s1))
    gnew = gh[-1]
    gh.append(rng.normal(0, s1))
    hnew = gh[-1]
    if verbose:
        print(1, 1, gnew, hnew)
    for l in range(2, terms + 1):
        for m in range(l + 1):
            OFF = 0.0
            if l == 2 and m == 0:
                OFF = g20
            if l == 3 and m == 0:
                OFF = g30
            s = s_l(l, alpha=alpha)
            j = (l - m) % 2
            if j == 1: # dipole family
                s = s * beta
            gh.append(rng.normal(OFF, s))
            gnew = gh[-1]
            if m == 0:
                hnew = 0
            else:
                gh.append(rng.normal(0, s))
                hnew = gh[-1]
            if verbose:
                print(l, m, gnew, hnew)
    return gh


def pinc(lat):
    """
    Calculate paleoinclination from latitude using dipole formula: tan(I) = 2tan(lat). 
    
    Parameters
    ----------
    lat : either a single value or an array of latitudes

    Returns
    -------
    array of inclinations
    
    Examples
    --------
    >>> lats = [45,40,60,80, -30,55]
    >>> np.round(pmag.pinc(lats),1)
    array([ 63.4,  59.2,  73.9,  85. , -49.1,  70.7])
    """
    tanl = np.tan(np.radians(lat))
    inc = np.arctan(2. * tanl)
    return np.degrees(inc)


def plat(inc):
    """
    Calculate paleolatitude from inclination using dipole formula: tan(I) = 2tan(lat).
    
    Parameters
    ----------
    inc : either a single value or an array of inclinations

    Returns
    -------
    array of latitudes
    
    Examples
    --------
    >>> incs = [63.4,59.2,73.9,85,-49.1,70.7]
    >>> np.round(pmag.plat(incs))
    array([ 45.,  40.,  60.,  80., -30.,  55.])
    """
    tani = np.tan(np.radians(inc))
    lat = np.arctan(tani/2.)
    return np.degrees(lat)


def pseudo(DIs, random_seed=None):
    """
    Draw a bootstrap sample of directions returning as many bootstrapped samples
    as in the input directions.

    Parameters
    ----------
    DIs : nested list of dec, inc lists (known as a di_block)
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    Bootstrap_directions : nested list of dec, inc lists that have been
    bootstrapped resampled

    Examples
    --------
    >>> di_block = ([[-45,150],
     [-40,150],
     [-38,145]])
    >>> pmag.pseudo(di_block,10)
    array([[-40, 150],
       [-40, 150],
       [-45, 150]])
    """
    rng = _resolve_rng(random_seed)
    Inds = rng.integers(len(DIs), size=len(DIs))
    D = np.array(DIs)
    return D[Inds]


def di_boot(DIs, nb=5000, random_seed=None):
    """
    Returns bootstrap means for Directional data.

    Parameters
    ----------
    DIs : nested list of Dec,Inc pairs
    nb : number of bootstrap pseudosamples, default is 5000
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    BDIs : nested list of bootstrapped mean Dec,Inc pairs

    Examples
    --------
    >>> di_block = ([[-45,150],
     [-40,150],
     [-38,145]])
    >>> pmag.di_boot(di_block,5)
    [[136.66619627955163, 30.021001931432338],
     [138.33380372044837, 30.02100193143235],
     [140.64213759144877, 31.669596401508702],
     [136.66619627955163, 30.021001931432338],
     [139.58053739971953, 33.378250658618654]]
    """
    rng = _resolve_rng(random_seed)
    BDIs = []
    for k in range(nb):
        pDIs = pseudo(DIs, random_seed=rng)
        bfpars = fisher_mean(pDIs)
        BDIs.append([bfpars['dec'], bfpars['inc']])
    return BDIs


def dir_df_boot(dir_df, nb=5000, par=False, random_seed=None):
    """
    Performs a bootstrap for direction DataFrame with optional parametric bootstrap

    Parameters
    ----------
    dir_df : Pandas DataFrame with columns:
        dir_dec : mean declination
        dir_inc : mean inclination
      Required for parametric bootstrap
        dir_n : number of data points in mean
        dir_k : Fisher k statistic for mean
    nb : number of bootstraps, default is 5000
    par : if True, do a parameteric bootstrap
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    BDIs : nested list of bootstrapped mean Dec,Inc pairs

    Examples
    --------
    >>> dir_df = pd.DataFrame()
    >>> dir_df['dir_inc'] = [30,75,-113,-127,104]
    >>> dir_df['dir_dec'] = [50,100,78,48,87]
    >>> pmag.dir_df_boot(dir_df,nb=4)
    [[249.0092732274716, 47.78774025782868],
     [52.15562660104691, 14.523345688004293],
     [214.5976992675414, 49.79280429500907],
     [119.6384153360684, 86.17066958304461]]

    >>> dir_df['dir_n'] = [4,15,2,36,55]
    >>> dir_df['dir_k'] = [1.2,3.0,0.4,0.4,0.8]
    >>> pmag.dir_df_boot(dir_df,3,par=True)
    [[43.54318517848151, 53.40671924110994],
     [278.5836582875345, 25.159165079114043],
     [276.59474232833645, -22.88695795286902]]
    """
    rng = _resolve_rng(random_seed)
    N = dir_df.dir_dec.values.shape[0]  # number of data points
    BDIs = []
    for k in range(nb):
        indices = rng.integers(0, N, size=N)
        pdir_df = dir_df.iloc[indices].reset_index(drop=True)
        if par:  # do a parametric bootstrap
            for i in pdir_df.index:  # set through the pseudosample
                n = pdir_df.loc[i, 'dir_n']  # get number of samples/site
                # get ks for each sample
                ks = np.ones(shape=n)*pdir_df.loc[i, 'dir_k']
                # draw a fisher distributed set of directions
                decs, incs = fshdev(ks, random_seed=rng)
                di_block = np.column_stack((decs, incs))
                #  rotate them to the mean
                di_block = dodirot_V(
                    di_block, pdir_df.loc[i, 'dir_dec'], pdir_df.loc[i, 'dir_inc'])
                # get the new mean direction for the pseudosample
                fpars = fisher_mean(di_block)
                # replace the pseudo sample mean direction
                pdir_df.loc[i, 'dir_dec'] = fpars['dec']
                pdir_df.loc[i, 'dir_inc'] = fpars['inc']
        # get bootstrap mean bootstrap sample
        bfpars = dir_df_fisher_mean(pdir_df)
        BDIs.append([bfpars['dec'], bfpars['inc']])
    return BDIs


def dir_df_fisher_mean(dir_df):
    """
    Calculates fisher mean for Pandas dataframe.

    Parameters
    ----------
    dir_df: pandas data frame with columns:
        dir_dec : declination
        dir_inc : inclination
    
    Returns
    -------
    fpars : dictionary containing the Fisher mean and statistics
        dec : mean declination
        inc : mean inclination
        r : resultant vector length
        n : number of data points
        k : Fisher k value
        csd : Fisher circular standard deviation
        alpha95 : Fisher circle of 95% confidence
    
    """
    N = dir_df.dir_dec.values.shape[0]  # number of data points
    fpars = {}
    if N < 2:
        return fpars
    dirs = dir_df[['dir_dec', 'dir_inc']].values
    X = dir2cart(dirs).transpose()
    Xbar = np.array([X[0].sum(), X[1].sum(), X[2].sum()])
    R = np.sqrt(Xbar[0]**2+Xbar[1]**2+Xbar[2]**2)
    Xbar = Xbar/R
    dir = cart2dir(Xbar)
    fpars["dec"] = dir[0]
    fpars["inc"] = dir[1]
    fpars["n"] = N
    fpars["r"] = R
    if N != R:
        k = (N - 1.) / (N - R)
        fpars["k"] = k
        csd = 81./np.sqrt(k)
    else:
        fpars['k'] = 'inf'
        csd = 0.
    b = 20.**(1./(N - 1.)) - 1
    a = 1 - b * (N - R) / R
    if a < -1:
        a = -1
    a95 = np.degrees(np.arccos(a))
    fpars["alpha95"] = a95
    fpars["csd"] = csd
    if a < 0:
        fpars["alpha95"] = 180.0
    return fpars


def pseudosample(x, random_seed=None):
    """
    Draw a bootstrap sample of x.

    Parameters
    ----------
    x : list
        Data to bootstrap resample.
    random_seed : None, int, or numpy.random.Generator
        Seed for reproducible random number generation (default is None).

    Returns
    -------
    BXs : list
        Bootstrap sample of x (same length as x).
    """
    rng = _resolve_rng(random_seed)
    Inds = rng.integers(0, len(x), size=len(x))
    return [x[i] for i in Inds]


def get_plate_data(plate):
    """
    Returns the pole list for a given plate

    Parameters
    ----------
    plate : string (options: AF, ANT, AU, EU, GL, IN, NA, SA)

    Returns
    -------
    apwp : string with format
        0.0        90.00    0.00
        1.0        88.38  182.20
        2.0        86.76  182.20
        ...

    """
    from . import poles
    apwp = poles.get_apwp(plate)
    return apwp


def bc02(data):
    """
    Get APWP from Besse and Courtillot 2002 paper

    Parameters
    ----------
    Takes input as [plate, site_lat, site_lon, age]
    plate : string (options: AF, ANT, AU, EU, GL, IN, NA, SA)
    site_lat : float
    site_lon : float
    age : float in Myr

    Returns
    -------
    pole_lat : pole latitude
    pole_lon : pole longitude
    """
    plate, site_lat, site_lon, age = data[0], data[1], data[2], data[3]
    apwp = get_plate_data(plate)
    recs = apwp.split()
    #
    # put it into  usable form in plate_data
    #
    k, plate_data = 0, []
    while k < len(recs) - 3:
        rec = [float(recs[k]), float(recs[k + 1]), float(recs[k + 2])]
        plate_data.append(rec)
        k = k + 3

    #
    # find the right pole for the age
    #
    for i in range(len(plate_data)):
        if age >= plate_data[i][0] and age <= plate_data[i + 1][0]:
            if (age - plate_data[i][0]) < (plate_data[i][0] - age):
                rec = i
            else:
                rec = i + 1
            break
    pole_lat = plate_data[rec][1]
    pole_lon = plate_data[rec][2]
    return pole_lat, pole_lon


def linreg(x, y):
    """
    Does a linear regression
    """
    if len(x) != len(y):
        print('x and y must be same length')
        return
    xx, yy, xsum, ysum, xy, n, sum = 0, 0, 0, 0, 0, len(x), 0
    linpars = {}
    for i in range(n):
        xx += x[i] * x[i]
        yy += y[i] * y[i]
        xy += x[i] * y[i]
        xsum += x[i]
        ysum += y[i]
        xsig = np.sqrt((xx - (xsum**2 / n)) / (n - 1.))
        ysig = np.sqrt((yy - (ysum**2 / n)) / (n - 1.))
    linpars['slope'] = (xy - (xsum * ysum / n)) / (xx - (xsum**2) / n)
    linpars['b'] = (ysum - linpars['slope'] * xsum) / n
    linpars['r'] = (linpars['slope'] * xsig) / ysig
    for i in range(n):
        a = y[i] - linpars['b'] - linpars['slope'] * x[i]
        sum += a
    linpars['sigma'] = sum /(n - 2.)
    linpars['n'] = n
    return linpars


def interval_overlap(interval_a, interval_b):
    """
    Determine the extent of overlap between two ranges of numbers 
    
    Parameters
    ----------
    interval_a : a list of [min, max]
    interval_b : a list of [min, max]
    
    Returns
    -------
    overlap : the amount of overlap between interval_a and interval_b
    """
    a0,a1 = interval_a
    b0,b1 = interval_b
    overlap = max(0,min(a1,b1)-max(a0,b0))
    return overlap


def squish(incs, f):
    """
    Returns 'flattened' inclination, assuming factor, f and King (1955) formula:
    tan (I_o) = f tan (I_f)

    Parameters
    ----------
    incs : array of inclination (I_f)  data to flatten
    f : flattening factor

    Returns
    -------
    I_o :  inclinations after flattening
    """
    incs = np.radians(incs)
    I_o = f * np.tan(incs)  # multiply tangent by flattening factor
    return np.degrees(np.arctan(I_o))


def unsquish(incs, f):
    r"""
    Restore (``unsquish``) inclinations using the King (1955) inclination-shallowing
    correction.

    King (1955) described the relationship between the inclination of a specimen’s
    magnetization (:math:`I_o`, the *observed* inclination) and the inclination of
    the field in which the magnetization was acquired (:math:`I_f`) as:

    .. math::

       \tan(I_o) = f \, \tan(I_f)

    where :math:`f` is the flattening factor (:math:`0 < f \le 1`). When
    :math:`f < 1`, the observed inclination is shallower than the original field
    inclination due to compaction-related flattening.

    This function inverts King's equation to estimate the original inclination from
    observed inclinations:

    .. math::

       \tan(I_f) = \frac{\tan(I_o)}{f}

    Parameters
    ----------
    incs : array_like
        One-dimensional list or NumPy array of observed inclinations (:math:`I_o`)
        in degrees, typically measured from remanent magnetization directions.
    f : float
        Flattening factor (:math:`0 < f \le 1`). Values less than 1 indicate
        inclination shallowing; smaller values correspond to stronger flattening.

    Returns
    -------
    ndarray
        NumPy array of ``unsquished_incs`` (restored inclinations) in degrees with
        the same shape as ``incs``.

    Examples
    --------
    Basic usage with a list of observed inclinations (degrees):

    >>> incs = [63.4, 59.2, 73.9, 85.1, -49.1, 70.7]
    >>> unsquished = pmag.unsquish(incs, 0.6)
    >>> print(np.round(unsquished, 1))
    [ 73.3  70.3  80.2  87.1 -62.5  78.1]

    Loading inclinations from a data file where they are stored as the second column:

    >>> directions = np.loadtxt('data_files/unsquish/unsquish_example.dat')
    >>> incs = directions[:, 1]  # extract the inclination column
    >>> unsquished = pmag.unsquish(incs, 0.61)
    >>> print(np.round(unsquished[:5], 1))  # show first 5 results
    [33.5 30.5 22.7 40.6 33.7]
    """
    incs = np.radians(incs)
    unsquished_incs = np.tan(incs) / f
    return np.degrees(np.arctan(unsquished_incs))


def get_ts(ts):
    """
    returns GPTS timescales.
    options are:  ck95, gts04, gts12, gts20
    returns timescales and Chron labels
    """
    if ts == 'ck95':
        TS = [0, 0.780, 0.990, 1.070, 1.770, 1.950, 2.140, 2.150, 2.581, 3.040, 3.110, 3.220, 3.330, 3.580, 4.180, 4.290, 4.480, 4.620, 4.800, 4.890, 4.980, 5.230, 5.894, 6.137, 6.269, 6.567, 6.935, 7.091, 7.135, 7.170, 7.341, 7.375, 7.432, 7.562, 7.650, 8.072, 8.225, 8.257, 8.699, 9.025, 9.230, 9.308, 9.580, 9.642, 9.740, 9.880, 9.920, 10.949, 11.052, 11.099, 11.476, 11.531, 11.935, 12.078, 12.184, 12.401, 12.678, 12.708, 12.775, 12.819, 12.991, 13.139, 13.302, 13.510, 13.703, 14.076, 14.178, 14.612, 14.800, 14.888, 15.034, 15.155, 16.014, 16.293, 16.327, 16.488, 16.556, 16.726, 17.277, 17.615, 18.281, 18.781, 19.048, 20.131, 20.518, 20.725, 20.996, 21.320, 21.768, 21.859, 22.151, 22.248, 22.459, 22.493, 22.588,
              22.750, 22.804, 23.069, 23.353, 23.535, 23.677, 23.800, 23.999, 24.118, 24.730, 24.781, 24.835, 25.183, 25.496, 25.648, 25.823, 25.951, 25.992, 26.554, 27.027, 27.972, 28.283, 28.512, 28.578, 28.745, 29.401, 29.662, 29.765, 30.098, 30.479, 30.939, 33.058, 33.545, 34.655, 34.940, 35.343, 35.526, 35.685, 36.341, 36.618, 37.473, 37.604, 37.848, 37.920, 38.113, 38.426, 39.552, 39.631, 40.130, 41.257, 41.521, 42.536, 43.789, 46.264, 47.906, 49.037, 49.714, 50.778, 50.946, 51.047, 51.743, 52.364, 52.663, 52.757, 52.801, 52.903, 53.347, 55.904, 56.391, 57.554, 57.911, 60.920, 61.276, 62.499, 63.634, 63.976, 64.745, 65.578, 67.610, 67.735, 68.737, 71.071, 71.338, 71.587, 73.004, 73.291, 73.374, 73.619, 79.075, 83.000]
        Labels = [['C1n', 0], ['C1r', 0.78], ['C2', 1.77], ['C2An', 2.581], ['C2Ar', 3.58], ['C3n', 4.18], ['C3r', 5.23], ['C3An', 5.894], ['C3Ar', 6.567], ['C3Bn', 6.935], ['C3Br', 7.091], ['C4n', 7.432], ['C4r', 8.072], ['C4An', 8.699], ['C4Ar', 9.025], ['C5n', 9.74], ['C5r', 10.949], ['C5An', 11.935], ['C5Ar', 12.401], ['C5AAn', 12.991], ['C5AAr', 13.139], ['C5ABn', 13.302], ['C5ABr', 13.51], ['C5ACn', 13.703], ['C5ACr', 14.076], ['C5ADn', 14.178], ['C5ADr', 14.612], ['C5Bn', 14.8], ['C5Br', 15.155], ['C5Cn', 16.014], ['C5Cr', 16.726], ['C5Dn', 17.277], ['C5Dr', 17.615], ['C5En', 18.281], ['C5Er', 18.781], ['C6n', 19.048], ['C6r', 20.131], ['C6An', 20.518], ['C6Ar', 21.32], ['C6AAn', 21.768], ['C6AAr', 21.859], ['C6Bn', 22.588], ['C6Br', 23.069], ['C6Cn', 23.353], ['C6Cr', 24.118], ['C7n', 24.73], ['C7r', 25.183], ['C7A', 25.496], ['C8n', 25.823], ['C8r', 26.554], [
            'C9n', 27.027], ['C9r', 27.972], ['C10n', 28.283], ['C10r', 28.745], ['C11n', 29.401], ['C11r', 30.098], ['C12n', 30.479], ['C12r', 30.939], ['C13n', 33.058], ['C13r', 33.545], ['C15n', 34.655], ['C15r', 34.94], ['C16n', 35.343], ['C16r', 36.341], ['C17n', 36.618], ['C17r', 38.113], ['C18n', 38.426], ['C18r', 40.13], ['C19n', 41.257], ['C19r', 41.521], ['C20n', 42.536], ['C20r', 43.789], ['C21n', 46.264], ['C21r', 47.906], ['C22n', 49.037], ['C22r', 49.714], ['C23n', 50.778], ['C23r', 51.743], ['C24n', 52.364], ['C24r', 53.347], ['C25n', 55.904], ['C25r', 56.391], ['C26n', 57.554], ['C26r', 57.911], ['C27n', 60.92], ['C27r', 61.276], ['C28n', 62.499], ['C28r', 63.634], ['C29n', 63.976], ['C29r', 64.745], ['C30n', 65.578], ['C30r', 67.61], ['C31n', 67.735], ['C31r', 68.737], ['C32n', 71.071], ['C32r', 73.004], ['C33n', 73.619], ['C33r', 79.075], ['C34n', 83]]
        return TS, Labels
    if ts == 'gts04':
        TS = [0, 0.781, 0.988, 1.072, 1.778, 1.945, 2.128, 2.148, 2.581, 3.032, 3.116, 3.207, 3.33, 3.596, 4.187, 4.3, 4.493, 4.631, 4.799, 4.896, 4.997, 5.235, 6.033, 6.252, 6.436, 6.733, 7.14, 7.212, 7.251, 7.285, 7.454, 7.489, 7.528, 7.642, 7.695, 8.108, 8.254, 8.3, 8.769, 9.098, 9.312, 9.409, 9.656, 9.717, 9.779, 9.934, 9.987, 11.04, 11.118, 11.154, 11.554, 11.614, 12.014, 12.116, 12.207, 12.415, 12.73, 12.765, 12.82, 12.878, 13.015, 13.183, 13.369, 13.605, 13.734, 14.095, 14.194, 14.581, 14.784, 14.877, 15.032, 15.16, 15.974, 16.268, 16.303, 16.472, 16.543, 16.721, 17.235, 17.533, 17.717, 17.74, 18.056, 18.524, 18.748, 20, 20.04, 20.213, 20.439, 20.709, 21.083, 21.159, 21.403, 21.483, 21.659, 21.688, 21.767,
              21.936, 21.992, 22.268, 22.564, 22.754, 22.902, 23.03, 23.249, 23.375, 24.044, 24.102, 24.163, 24.556, 24.915, 25.091, 25.295, 25.444, 25.492, 26.154, 26.714, 27.826, 28.186, 28.45, 28.525, 28.715, 29.451, 29.74, 29.853, 30.217, 30.627, 31.116, 33.266, 33.738, 34.782, 35.043, 35.404, 35.567, 35.707, 36.276, 36.512, 37.235, 37.345, 37.549, 37.61, 37.771, 38.032, 38.975, 39.041, 39.464, 40.439, 40.671, 41.59, 42.774, 45.346, 47.235, 48.599, 49.427, 50.73, 50.932, 51.057, 51.901, 52.648, 53.004, 53.116, 53.167, 53.286, 53.808, 56.665, 57.18, 58.379, 58.737, 61.65, 61.983, 63.104, 64.128, 64.432, 65.118, 65.861, 67.696, 67.809, 68.732, 70.961, 71.225, 71.474, 72.929, 73.231, 73.318, 73.577, 79.543, 84]
        Labels = [['C1n', 0.000], ['C1r', 0.781], ['C2', 1.778], ['C2An', 2.581], ['C2Ar', 3.596], ['C3n', 4.187], ['C3r', 5.235], ['C3An', 6.033], ['C3Ar', 6.733], ['C3Bn', 7.140], ['C3Br', 7.212], ['C4n', 7.528], ['C4r', 8.108], ['C4An', 8.769], ['C4Ar', 9.098], ['C5n', 9.779], ['C5r', 11.040], ['C5An', 12.014], ['C5Ar', 12.415], ['C5AAn', 13.015], ['C5AAr', 13.183], ['C5ABn', 13.369], ['C5ABr', 13.605], ['C5ACn', 13.734], ['C5ACr', 14.095], ['C5ADn', 14.194], ['C5ADr', 14.581], ['C5Bn', 14.784], ['C5Br', 15.160], ['C5Cn', 15.974], ['C5Cr', 16.721], ['C5Dn', 17.235], ['C5Dr', 17.533], ['C5En', 18.056], ['C5Er', 18.524], ['C6n', 18.748], ['C6r', 19.772], ['C6An', 20.040], ['C6Ar', 20.709], ['C6AAn', 21.083], ['C6AAr', 21.159], ['C6Bn', 21.767], ['C6Br', 22.268], ['C6Cn', 22.564], ['C6Cr', 23.375], ['C7n', 24.044], ['C7r', 24.556], ['C7A', 24.919], ['C8n', 25.295], [
            'C8r', 26.154], ['C9n', 26.714], ['C9r', 27.826], ['C10n', 28.186], ['C11n', 29.451], ['C11r', 30.217], ['C12n', 30.627], ['C12r', 31.116], ['C13n', 33.266], ['C13r', 33.738], ['C15n', 34.782], ['C15r', 35.043], ['C16n', 35.404], ['C16r', 36.276], ['C17n', 36.512], ['C17r', 37.771], ['C18n', 38.032], ['C18r', 39.464], ['C19n', 40.439], ['C19r', 40.671], ['C20n', 41.590], ['C20r', 42.774], ['C21n', 45.346], ['C21r', 47.235], ['C22n', 48.599], ['C22r', 49.427], ['C23n', 50.730], ['C23r', 51.901], ['C24n', 52.648], ['C24r', 53.808], ['C25n', 56.665], ['C25r', 57.180], ['C26n', 58.379], ['C26r', 58.737], ['C27n', 61.650], ['C27r', 61.938], ['C28n', 63.104], ['C28r', 64.128], ['C29n', 64.432], ['C29r', 65.118], ['C30n', 65.861], ['C30r', 67.696], ['C31n', 67.809], ['C31r', 68.732], ['C32n', 70.961], ['C32r', 72.929], ['C33n', 73.577], ['C33r', 79.543], ['C34n', 84.000]]
        return TS, Labels
    if ts == 'gts12':
        TS = [0, 0.781, 0.988, 1.072, 1.173, 1.185, 1.778, 1.945, 2.128, 2.148, 2.581, 3.032, 3.116, 3.207, 3.330, 3.596, 4.187, 4.300, 4.493, 4.631, 4.799, 4.896, 4.997, 5.235, 6.033, 6.252, 6.436, 6.733, 7.140, 7.212, 7.251, 7.285, 7.454, 7.489, 7.528, 7.642, 7.695, 8.108, 8.254, 8.300, 8.771, 9.105, 9.311, 9.426, 9.647, 9.721, 9.786, 9.937, 9.984, 11.056, 11.146, 11.188, 11.592, 11.657, 12.049, 12.174, 12.272, 12.474, 12.735, 12.770, 12.829, 12.887, 13.032, 13.183, 13.363, 13.608, 13.739, 14.070, 14.163, 14.609, 14.775, 14.870, 15.032, 15.160, 15.974, 16.268, 16.303, 16.472, 16.543, 16.721, 17.235, 17.533, 17.717, 17.740, 18.056, 18.524, 18.748, 19.722, 20.040, 20.213, 20.439, 20.709, 21.083, 21.159, 21.403, 21.483, 21.659,
              21.688, 21.767, 21.936, 21.992, 22.268, 22.564, 22.754, 22.902, 23.030, 23.233, 23.295, 23.962, 24.000, 24.109, 24.474, 24.761, 24.984, 25.099, 25.264, 25.304, 25.987, 26.420, 27.439, 27.859, 28.087, 28.141, 28.278, 29.183, 29.477, 29.527, 29.970, 30.591, 31.034, 33.157, 33.705, 34.999, 35.294, 35.706, 35.892, 36.051, 36.700, 36.969, 37.753, 37.872, 38.093, 38.159, 38.333, 38.615, 39.627, 39.698, 40.145, 41.154, 41.390, 42.301, 43.432, 45.724, 47.349, 48.566, 49.344, 50.628, 50.835, 50.961, 51.833, 52.620, 53.074, 53.199, 53.274, 53.416, 53.983, 57.101, 57.656, 58.959, 59.237, 62.221, 62.517, 63.494, 64.667, 64.958, 65.688, 66.398, 68.196, 68.369, 69.269, 71.449, 71.689, 71.939, 73.649, 73.949, 74.049, 74.309, 79.900, 83.64]
        Labels = [['C1n', 0.000], ['C1r', 0.781], ['C2n', 1.778], ['C2r', 1.945], ['C2An', 2.581], ['C2Ar', 3.596], ['C3n', 4.187], ['C3r', 5.235], ['C3An', 6.033], ['C3Ar', 6.733], ['C3Bn', 7.140], ['C3Br', 7.212], ['C4n', 7.528], ['C4r', 8.108], ['C4An', 8.771], ['C4Ar', 9.105], ['C5n', 9.786], ['C5r', 11.056], ['C5An', 12.049], ['C5Ar', 12.474], ['C5AAn', 13.032], ['C5AAr', 13.183], ['C5ABn', 13.363], ['C5ABr', 13.608], ['C5ACn', 13.739], ['C5ACr', 14.070], ['C5ADn', 14.163], ['C5ADr', 14.609], ['C5Bn', 14.775], ['C5Br', 15.160], ['C5Cn', 15.974], ['C5Cr', 16.721], ['C5Dn', 17.235], ['C5Dr', 17.533], ['C5En', 18.056], ['C5Er', 18.524], ['C6n', 18.748], ['C6r', 19.722], ['C6An', 20.040], ['C6Ar', 20.709], ['C6AAn', 21.083], ['C6AAr', 21.159], ['C6Bn', 21.767], ['C6Br', 22.268], ['C6Cn', 22.564], ['C6Cr', 23.295], ['C7n', 23.962], ['C7r', 24.474], ['C7An', 24.761], ['C7Ar', 24.984], ['C8n', 25.099], [
            'C8r', 25.987], ['C9n', 26.420], ['C9r', 27.439], ['C10n', 27.859], ['C10r', 28.278], ['C11n', 29.183], ['C11r', 29.970], ['C12n', 30.591], ['C12r', 31.034], ['C13n', 33.157], ['C13r', 33.705], ['C15n', 34.999], ['C15r', 35.294], ['C16n', 35.706], ['C16r', 36.700], ['C17n', 36.969], ['C17r', 38.333], ['C18n', 38.615], ['C18r', 40.145], ['C19n', 41.154], ['C19r', 41.390], ['C20n', 42.301], ['C20r', 43.432], ['C21n', 45.724], ['C21r', 47.349], ['C22n', 48.566], ['C22r', 49.344], ['C23n', 50.628], ['C23r', 51.833], ['C24n', 52.620], ['C24r', 53.983], ['C25n', 57.101], ['C25r', 57.656], ['C26n', 58.959], ['C26r', 59.237], ['C27n', 62.221], ['C27r', 62.517], ['C28n', 63.494], ['C28r', 64.667], ['C29n', 64.958], ['C29r', 65.688], ['C30n', 66.398], ['C30r', 68.196], ['C31n', 68.369], ['C31r', 69.269], ['C32n', 71.449], ['C32r', 73.649], ['C33n', 74.309], ['C33r', 79.900], ['C34n', 83.64]]
        return TS, Labels
    if ts == 'gts20':
        TS=[ 0.   ,  0.773,  0.99 ,  1.07 ,  1.18 ,  1.215,  1.775,  1.934,
        2.116,  2.14 ,  2.595,  3.032,  3.116,  3.207,  3.33 ,  3.596,
        4.187,  4.3  ,  4.493,  4.631,  4.799,  4.896,  4.997,  5.235,  6.023,
        6.272,  6.386,  6.727,  7.104,  7.214,  7.262,  7.305,  7.456,
        7.499,  7.537,  7.65 ,  7.701,  8.125,  8.257,  8.3  ,  8.771,
        9.105,  9.311,  9.426,  9.647,  9.721,  9.786,  9.937,  9.984,
       11.056, 11.146, 11.188, 11.592, 11.657, 12.049, 12.174, 12.272,
       12.474, 12.735, 12.77 , 12.829, 12.887, 13.032, 13.183, 13.363,
       13.608, 13.739, 14.07 , 14.163, 14.609, 14.775, 14.87 , 15.032,
       15.16, 15.974, 16.268, 16.303, 16.472, 16.543, 16.721, 17.235,
       17.533, 17.717, 17.74 , 18.007, 18.497, 18.636, 19.535, 19.979,
       20.182, 20.448, 20.765, 21.13 , 21.204, 21.441, 21.519, 21.691,
       21.722, 21.806, 21.985, 22.042, 22.342, 22.621, 22.792, 22.973,
       23.04 , 23.212, 23.318, 24.025, 24.061, 24.124, 24.459, 24.654,
       24.766, 25.099, 25.264, 25.304, 25.987, 26.42 , 27.439, 27.859,
       28.087, 28.141, 28.278, 29.183, 29.477, 29.527, 29.97 , 30.591,
       30.977, 33.214, 33.726, 35.102, 35.336, 35.58 , 35.718, 35.774,
       36.351, 36.573,37.385, 37.53 , 37.781, 37.858, 38.081, 38.398,
       39.582, 39.666, 40.073, 41.03 , 41.18 , 42.196, 43.45 , 46.235,
       47.76 , 48.878, 49.666, 50.767, 50.996, 51.047, 51.724, 52.54 ,
       52.93 , 53.02 , 53.12 , 53.25 , 53.9  , 57.101, 57.656, 58.959,
       59.237, 62.278, 62.53 , 63.537, 64.645, 64.862, 65.7  , 66.38 ,
       68.178, 68.351, 69.271, 71.451, 71.691, 71.851, 73.651, 73.951,
       74.051, 74.201, 79.9  , 82.875] 
        Labels=[['C1n', 0.0], ['C1r', 0.773], ['C2n', 1.775], ['C2r', 1.934], ['C2An', 2.595], ['C2Ar', 3.596], ['C3n', 4.187], ['C3r', 5.235], ['C3An', 6.023], ['C3Ar', 6.727], ['C3Bn', 7.104], ['C3Br', 7.214], ['C4n', 7.537], ['C4r', 8.125], ['C4An', 8.771], ['C4Ar', 9.105], ['C5n', 9.786], ['C5r', 11.056], ['C5An', 12.049], ['C5Ar', 12.474], ['C5AAn', 13.032], ['C5AAr', 13.183], ['C5ABn', 13.363], ['C5ABr', 13.608], ['C5ACn', 13.739], ['C5ACr', 14.07], ['C5ADn', 14.163], ['C5ADr', 14.609], ['C5Bn', 14.775], ['C5Br', 15.16], ['C5Cn', 15.974], ['C5Cr', 16.721], ['C5Dn', 17.235], ['C5En', 18.007], ['C5Er', 18.497], ['C6n', 18.636], ['C6r', 19.535], ['C6An', 19.979], ['C6Ar', 20.765], ['C6AAn', 21.13], ['C6Bn', 21.806], ['C6Br', 22.342], ['C6Cn', 22.621], ['C6Cr', 23.318], ['C7n', 24.025], ['C7r', 24.459], ['C7An', 24.654], ['C7Ar', 24.766], ['C8n', 25.099], ['C8r', 25.987], ['C9n', 26.42], ['C9r', 27.439], ['C10n', 27.859], ['C10r', 28.278], ['C11n', 29.183], ['C11r', 29.97], ['C12n', 30.591], ['C12r', 30.977], ['C13n', 33.214], ['C13r', 33.726], ['C15n', 35.102], ['C15r', 35.336], ['C16n', 35.58], ['C16r', 36.351],['C17n', 36.573], ['C17r', 38.081], ['C18n', 38.398], ['C18r', 40.073], ['C19n', 41.03], ['C19r', 41.18], ['C20n', 42.196], ['C20r', 43.45], ['C21n', 46.235], ['C21r', 47.76], ['C22n', 48.878], ['C22r', 49.666], ['C23n', 50.767], ['C23r', 51.724], ['C24n', 52.54], ['C24r', 53.9], ['C25n', 57.101], ['C25r', 57.656], ['C26n', 58.959], ['C26r', 59.237], ['C27n', 62.278], ['C27r', 62.53], ['C28n', 63.537], ['C28r', 64.645], ['C29n', 64.862], ['C29r', 65.7], ['C30n', 66.38], ['C30r', 68.178], ['C31n', 68.351], ['C31r', 69.271], ['C32n', 71.451], ['C32r', 73.651], ['C33n', 74.201], ['C33r', 79.9]] 
        return TS, Labels
    return


def execute(st, **kwargs):
    """
    Work around for Python3 exec function which doesn't allow changes to the local namespace because of scope.
    This breaks a lot of the old functionality in the code which was originally in Python2. So this function
    runs just like exec except that it returns the output of the input statement to the local namespace. It may
    break if you start feeding it multiline monoliths of statements (haven't tested) but you shouldn't do that
    anyway (bad programming).

    Parameters
    -----------
    st : the statement you want executed and for which you want the return
    kwargs : anything that may need to be in this namespace to execute st

    Returns
    -------
    The return value of executing the input statement
    """
    namespace = kwargs
    exec("b = {}".format(st), namespace)
    return namespace['b']

# Functions for dealing with acceptance criteria


def initialize_acceptance_criteria(**kwargs):
    """
    Initializes a dictionary of acceptance criteria with default null values.

    This function is used by thellier_gui and demag_gui to set up the
    criteria for accepting or rejecting paleomagnetic data at different
    levels (specimen, sample, site, etc.).

    Returns
    -------
    dict
        A dictionary where each key is a specific criterion name (e.g., 'specimen_n').
        The value for each key is another dictionary containing the metadata for that
        criterion, with the following structure:

        'category' : str
            The category of the criterion (e.g., 'DE-SPEC', 'DE-SAMP').
        'criterion_name' : str
            The MagIC name for the criterion.
        'value' : int, float, or str
            The threshold value for the criterion.
            - Numerical value for standard criteria.
            - String for a flag.
            - 1 for True, 0 for False for boolean criteria.
            - -999 indicates Not Applicable (N/A).
        'threshold_type' : str or list
            Specifies how the threshold is applied.
            - 'low': A lower bound (the measured value must be greater).
            - 'high': An upper bound (the measured value must be less).
            - list of str (e.g., ['n', 'r']): A list of acceptable flag values.
            - 'bool': A boolean flag.
        'decimal_points' : int
            The number of decimal points for rounding when displaying the value.
            - A value of -999 formats floats with an exponent and 3 decimal places.
    """
    acceptance_criteria = {}
    # --------------------------------
    # 'DE-SPEC'
    # --------------------------------
    # low cutoff value
    category = 'DE-SPEC'
    for crit in ['specimen_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    category = 'DE-SPEC'
    for crit in ['specimen_mad', 'specimen_dang', 'specimen_alpha95']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        acceptance_criteria[crit]['decimal_points'] = 1

    # flag
    for crit in ['specimen_direction_type']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        if crit == 'specimen_direction_type':
            acceptance_criteria[crit]['threshold_type'] = ['l', 'p']
        if crit == 'specimen_polarity':
            acceptance_criteria[crit]['threshold_type'] = [
                'n', 'r', 't', 'e', 'i']
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'DE-SAMP'
    # --------------------------------

    # low cutoff value
    category = 'DE-SAMP'
    for crit in ['sample_n', 'sample_n_lines', 'sample_n_planes']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    category = 'DE-SAMP'
    for crit in ['sample_r', 'sample_alpha95', 'sample_sigma', 'sample_k', 'sample_tilt_correction']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['sample_tilt_correction']:
            acceptance_criteria[crit]['decimal_points'] = 0
        elif crit in ['sample_alpha95']:
            acceptance_criteria[crit]['decimal_points'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # flag
    for crit in ['sample_direction_type', 'sample_polarity']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        if crit == 'sample_direction_type':
            acceptance_criteria[crit]['threshold_type'] = ['l', 'p']
        if crit == 'sample_polarity':
            acceptance_criteria[crit]['threshold_type'] = [
                'n', 'r', 't', 'e', 'i']
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'DE-SITE'
    # --------------------------------

    # low cutoff value
    category = 'DE-SITE'
    for crit in ['site_n', 'site_n_lines', 'site_n_planes']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['site_k', 'site_r', 'site_alpha95', 'site_sigma', 'site_tilt_correction']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['site_tilt_correction']:
            acceptance_criteria[crit]['decimal_points'] = 0
        else:
            acceptance_criteria[crit]['decimal_points'] = 1

    # flag
    for crit in ['site_direction_type', 'site_polarity']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        if crit == 'site_direction_type':
            acceptance_criteria[crit]['threshold_type'] = ['l', 'p']
        if crit == 'site_polarity':
            acceptance_criteria[crit]['threshold_type'] = [
                'n', 'r', 't', 'e', 'i']
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'DE-STUDY'
    # --------------------------------
    category = 'DE-STUDY'
    # low cutoff value
    for crit in ['average_k', 'average_n', 'average_nn', 'average_nnn', 'average_r']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        if crit in ['average_n', 'average_nn', 'average_nnn']:
            acceptance_criteria[crit]['decimal_points'] = 0
        elif crit in ['average_alpha95']:
            acceptance_criteria[crit]['decimal_points'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # high cutoff value
    for crit in ['average_alpha95', 'average_sigma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['average_alpha95']:
            acceptance_criteria[crit]['decimal_points'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'IE-SPEC' (a long list from SPD.v.1.0)
    # --------------------------------
    category = 'IE-SPEC'

    # low cutoff value
    for crit in ['specimen_int_n', 'specimen_f', 'specimen_fvds', 'specimen_frac', 'specimen_q', 'specimen_w', 'specimen_r_sq', 'specimen_int_ptrm_n',
                 'specimen_int_ptrm_tail_n', 'specimen_ac_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0
        if crit in ['specimen_int_n', 'specimen_int_ptrm_n', 'specimen_int_ptrm_tail_n', 'specimen_ac_n']:
            acceptance_criteria[crit]['decimal_points'] = 0
        elif crit in ['specimen_f', 'specimen_fvds', 'specimen_frac', 'specimen_q']:
            acceptance_criteria[crit]['decimal_points'] = 2
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # high cutoff value
    for crit in ['specimen_b_sigma', 'specimen_b_beta', 'specimen_g', 'specimen_gmax', 'specimen_k', 'specimen_k_sse', 'specimen_k_prime', 'specimen_k_prime_sse',
                 'specimen_coeff_det_sq', 'specimen_z', 'specimen_z_md', 'specimen_int_mad', 'specimen_int_mad_anc', 'specimen_int_alpha', 'specimen_alpha', 'specimen_alpha_prime',
                 'specimen_theta', 'specimen_int_dang', 'specimen_int_crm', 'specimen_ptrm', 'specimen_dck', 'specimen_drat', 'specimen_maxdev', 'specimen_cdrat',
                 'specimen_drats', 'specimen_mdrat', 'specimen_mdev', 'specimen_dpal', 'specimen_tail_drat', 'specimen_dtr', 'specimen_md', 'specimen_dt', 'specimen_dac', 'specimen_gamma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['specimen_int_mad', 'specimen_int_mad_anc', 'specimen_int_dang', 'specimen_drat', 'specimen_cdrat', 'specimen_drats', 'specimen_tail_drat', 'specimen_dtr', 'specimen_md', 'specimen_dac', 'specimen_gamma']:
            acceptance_criteria[crit]['decimal_points'] = 1
        elif crit in ['specimen_gmax']:
            acceptance_criteria[crit]['decimal_points'] = 2
        elif crit in ['specimen_b_sigma', 'specimen_b_beta', 'specimen_g', 'specimen_k', 'specimen_k_prime']:
            acceptance_criteria[crit]['decimal_points'] = 3
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # flags
    for crit in ['specimen_scat']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = 'bool'
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'IE-SAMP'
    # --------------------------------
    category = 'IE-SAMP'

    # low cutoff value
    for crit in ['sample_int_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['sample_int_rel_sigma', 'sample_int_rel_sigma_perc', 'sample_int_sigma', 'sample_int_sigma_perc']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['sample_int_rel_sigma_perc', 'sample_int_sigma_perc']:
            acceptance_criteria[crit]['decimal_points'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'IE-SITE'
    # --------------------------------
    category = 'IE-SITE'

    # low cutoff value
    for crit in ['site_int_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['site_int_rel_sigma', 'site_int_rel_sigma_perc', 'site_int_sigma', 'site_int_sigma_perc']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['site_int_rel_sigma_perc', 'site_int_sigma_perc']:
            acceptance_criteria[crit]['decimal_points'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'IE-STUDY'
    # --------------------------------
    category = 'IE-STUDY'
    # low cutoff value
    for crit in ['average_int_n', 'average_int_n', 'average_int_nn', 'average_int_nnn', ]:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['average_int_rel_sigma', 'average_int_rel_sigma_perc', 'average_int_sigma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        if crit in ['average_int_rel_sigma_perc']:
            acceptance_criteria[crit]['decimal_points'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'NPOLE'
    # --------------------------------
    category = 'NPOLE'
    # flags
    for crit in ['site_polarity']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = ['n', 'r']
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'NPOLE'
    # --------------------------------
    category = 'RPOLE'
    # flags
    for crit in ['site_polarity']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = ['n', 'r']
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'VADM'
    # --------------------------------
    category = 'VADM'
    # low cutoff value
    for crit in ['vadm_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        if crit in ['vadm_n']:
            acceptance_criteria[crit]['decimal_points'] = 0
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'VADM'
    # --------------------------------
    category = 'VADM'
    # low cutoff value
    for crit in ['vadm_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['vadm_sigma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'VADM'
    # --------------------------------
    category = 'VDM'
    # low cutoff value
    for crit in ['vdm_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['vdm_sigma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'VGP'
    # --------------------------------
    category = 'VDM'
    # low cutoff value
    for crit in ['vgp_n']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = 0

    # high cutoff value
    for crit in ['vgp_alpha95', 'vgp_dm', 'vgp_dp', 'vgp_sigma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        if crit in ['vgp_alpha95']:
            acceptance_criteria[crit]['decimal_points', 'vgp_dm', 'vgp_dp'] = 1
        else:
            acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'AGE'
    # --------------------------------
    category = 'AGE'
    # low cutoff value
    for crit in ['average_age_min']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "low"
        acceptance_criteria[crit]['decimal_points'] = -999

    # high cutoff value
    for crit in ['average_age_max', 'average_age_sigma']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        acceptance_criteria[crit]['decimal_points'] = -999

    # flags
    for crit in ['average_age_unit']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = [
            'Ga', 'Ka', 'Ma', 'Years AD (+/-)', 'Years BP', 'Years Cal AD (+/-)', 'Years Cal BP']
        acceptance_criteria[crit]['decimal_points'] = -999

    # --------------------------------
    # 'ANI'
    # --------------------------------
    category = 'ANI'
    # high cutoff value
    for crit in ['anisotropy_alt', 'sample_aniso_mean', 'site_aniso_mean']:  # value is in percent
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = "high"
        acceptance_criteria[crit]['decimal_points'] = 3

    # flags

    for crit in ['specimen_aniso_ftest_flag']:
        acceptance_criteria[crit] = {}
        acceptance_criteria[crit]['category'] = category
        acceptance_criteria[crit]['criterion_name'] = crit
        acceptance_criteria[crit]['value'] = -999
        acceptance_criteria[crit]['threshold_type'] = 'bool'
        acceptance_criteria[crit]['decimal_points'] = -999

    return(acceptance_criteria)


def read_criteria_from_file(path, acceptance_criteria, **kwargs):
    """
    Read accceptance criteria from magic criteria file
    # old format:
    multiple lines.  pmag_criteria_code defines the type of criteria

    to deal with old format this function reads all the lines and ignore empty cells.
    i.e., the program assumes that in each column there is only one value (in one of the lines)

    special case in the old format:
        specimen_dang has a value and pmag_criteria_code is IE-specimen.
        The program assumes that the user means specimen_int_dang
    # New format for thellier_gui and demag_gui:
    one long line. pmag_criteria_code=ACCEPT

    path is the full path to the criteria file

    the function takes exiting acceptance_criteria
    and updtate it with criteria from file

    output:
    acceptance_criteria={}
    acceptance_criteria[MagIC Variable Names]={}
    acceptance_criteria[MagIC Variable Names]['value']:
        a number for acceptance criteria value
        -999 for N/A
        1/0 for True/False or Good/Bad
    acceptance_criteria[MagIC Variable Names]['threshold_type']:
        "low":  lower cutoff value i.e. crit>=value pass criteria
        "high": high cutoff value i.e. crit<=value pass criteria
        [string1,string2,....]: for flags
    acceptance_criteria[MagIC Variable Names]['decimal_points']:number of decimal points in rounding
            (this is used in displaying criteria in the dialog box)

    """
    warnings = []
    acceptance_criteria_list = list(acceptance_criteria.keys())
    if 'data_model' in list(kwargs.keys()) and kwargs['data_model'] == 3:
        crit_data = acceptance_criteria  # data already read in
    else:
        crit_data, file_type = magic_read(path)
        if 'criteria' not in file_type:
            if 'empty' in file_type:
                print('-W- No criteria found: {} '.format(path))
            else:
                print(
                    '-W- {} could not be read and may be improperly formatted...'.format(path))
    for rec in crit_data:
        # gather metadata
        metadata_dict = {'pmag_criteria_code': '',
                         'criteria_definition': '', 'er_citation_names': ''}
        for metadata in metadata_dict:
            if metadata in rec:
                metadata_dict[metadata] = rec[metadata]
        # check each record for correct name and compatibility
        for crit in list(rec.keys()):
            if crit == 'anisotropy_ftest_flag' and crit not in list(rec.keys()):
                crit = 'specimen_aniso_ftest_flag'  # convert legacy criterion to 2.5
            rec[crit] = rec[crit].strip('\n')
            if crit in ['pmag_criteria_code', 'criteria_definition', 'magic_experiment_names', 'er_citation_names']:
                continue
            elif rec[crit] == "":
                continue

            # this catches all the ones that are being overwritten
            if crit in acceptance_criteria:
                if acceptance_criteria[crit]['value'] not in [-999, '-999', -999]:

                    print(
                        "-W- You have multiple different criteria that both use column: {}.\nThe last will be used:\n{}.".format(crit, rec))
                    warn_string = 'multiple criteria for column: {} (only last will be used)'.format(
                        crit)
                    if warn_string not in warnings:
                        warnings.append(warn_string)
            if crit == "specimen_dang" and "pmag_criteria_code" in list(rec.keys()) and "IE-SPEC" in rec["pmag_criteria_code"]:
                crit = "specimen_int_dang"
                print("-W- Found backward compatibility problem with selection criteria specimen_dang. Cannot be associated with IE-SPEC. Program assumes that the statistic is specimen_int_dang")
                if 'specimen_int_dang' not in acceptance_criteria:
                    acceptance_criteria["specimen_int_dang"] = {}
                acceptance_criteria["specimen_int_dang"]['value'] = float(
                    rec["specimen_dang"])

            elif crit not in acceptance_criteria_list:
                print(
                    "-W- WARNING: criteria code %s is not supported by PmagPy GUI. please check" % crit)
                acceptance_criteria[crit] = {}
                acceptance_criteria[crit]['value'] = rec[crit]
                acceptance_criteria[crit]['threshold_type'] = "inherited"
                acceptance_criteria[crit]['decimal_points'] = -999
                acceptance_criteria[crit]['category'] = None
            # boolean flag
            elif acceptance_criteria[crit]['threshold_type'] == 'bool':
                if str(rec[crit]) in ['1', 'g', 'True', 'TRUE']:
                    acceptance_criteria[crit]['value'] = True
                else:
                    acceptance_criteria[crit]['value'] = False

            # criteria as flags
            elif isinstance(acceptance_criteria[crit]['threshold_type'], list):
                if str(rec[crit]) in acceptance_criteria[crit]['threshold_type']:
                    acceptance_criteria[crit]['value'] = str(rec[crit])
                else:
                    print(
                        "-W- WARNING: data %s from criteria code  %s and is not supported by PmagPy GUI. please check" % (crit, rec[crit]))
            elif float(rec[crit]) == -999:
                pass
            else:
                acceptance_criteria[crit]['value'] = float(rec[crit])
            # add in metadata to each record
            acceptance_criteria[crit].update(metadata_dict)
    if "return_warnings" in kwargs:
        return (acceptance_criteria, warnings)
    else:
        return(acceptance_criteria)


def write_criteria_to_file(path, acceptance_criteria, **kwargs):
    bad_vals = ['-999', -999, -999.]
    acceptance_criteria = {k: v for k, v in list(acceptance_criteria.items(
    )) if v.get('value') and v.get('value') not in bad_vals}
    crit_list = list(acceptance_criteria.keys())
    crit_list.sort()
    if 'data_model' in list(kwargs.keys()) and kwargs['data_model'] == 3:
        code_key = 'criterion'
        definition_key = 'description'
        citation_key = 'citations'
    else:
        code_key = 'pmag_criteria_code'
        definition_key = 'criteria_definition'
        citation_key = 'er_citation_names'
    recs = []  # data_model 3 has a list of dictionaries, data_model 2.5 has just one record
    rec = {}
    rec[code_key] = "ACCEPT"
    rec[definition_key] = "acceptance criteria for study"
    rec[citation_key] = "This study"
    for crit in crit_list:
        if 'category' in list(acceptance_criteria[crit].keys()):
            # ignore criteria that are not in MagIc model 2.5 or 3.0
            if acceptance_criteria[crit]['category'] != 'thellier_gui':
                # need to make a list of these dictionaries
                if 'data_model' in list(kwargs.keys()) and kwargs['data_model'] == 3:
                    rec = {}
                    rec[definition_key] = "acceptance criteria for study"
                    rec[citation_key] = "This study"
                    rec[code_key] = "IE-SPEC"
                    if 'sample' in crit:
                        rec[code_key] = "IE-SAMP"
                    if 'site' in crit:
                        rec[code_key] = "IE-SITE"
                    rec[definition_key] = "acceptance criteria for study"
                    rec[citation_key] = "This study"
                    crit3_0 = map_magic.convert_intensity_criteria(
                        'magic3', crit)
                    rec['table_column'] = crit3_0
                    if acceptance_criteria[crit]['threshold_type'] == 'low':
                        op = '>='
                    elif acceptance_criteria[crit]['threshold_type'] == 'high':
                        op = '<='
                    elif acceptance_criteria[crit]['threshold_type'] == 'bool':
                        op = '='
                    else:
                        op = '?'
                    rec['criterion_operation'] = op
                    value_key = 'criterion_value'
                else:
                    value_key = crit

        # fix True/False typoes
                if isinstance(acceptance_criteria[crit]["value"], str):
                    if acceptance_criteria[crit]["value"] == "TRUE":
                        acceptance_criteria[crit]["value"] = "True"
                    if acceptance_criteria[crit]["value"] == "FALSE":
                        acceptance_criteria[crit]["value"] = "False"
                if isinstance(acceptance_criteria[crit]["value"], str):
                    if acceptance_criteria[crit]["value"] != "-999" and acceptance_criteria[crit]['value'] != "":
                        rec[value_key] = acceptance_criteria[crit]['value']
                elif isinstance(acceptance_criteria[crit]["value"], int):
                    if acceptance_criteria[crit]["value"] != -999:
                        rec[value_key] = "%.i" % (
                            acceptance_criteria[crit]["value"])
                    elif isinstance(acceptance_criteria[crit]["value"], float):
                        if float(acceptance_criteria[crit]["value"]) == -999:
                            continue
                if 'decimal_points' in acceptance_criteria[crit] in list(acceptance_criteria[crit].keys()):
                    decimal_points = acceptance_criteria[crit]['decimal_points']
                    if decimal_points != -999:
                        val = acceptance_criteria[crit]['value']
                        rec[value_key] = str(round(val, int(decimal_points)))
                        # command="rec[value_key]='%%.%sf'%%(acceptance_criteria[crit]['value'])"%(decimal_points)
                        # exec command
                else:
                    rec[value_key] = str(acceptance_criteria[crit]["value"])
                if isinstance(acceptance_criteria[crit]["value"], bool):
                    rec[value_key] = str(acceptance_criteria[crit]["value"])
                # need to make a list of these dictionaries
                if 'data_model' in list(kwargs.keys()) and kwargs['data_model'] == 3:
                    if eval(rec[value_key]) != -999:
                        recs.append(rec)
            else:
                print("-W- WARNING: statistic {} not written to file".format(crit))
    # need to make a list of these dictionaries
    if 'data_model' in list(kwargs.keys()) and kwargs['data_model'] == 3:
        if 'prior_crits' in list(kwargs.keys()):
            prior_crits = kwargs['prior_crits']
            included = {rec['table_column'] for rec in recs}
            for rec in prior_crits:
                if 'criterion' in list(rec.keys()) and 'IE-' not in rec['criterion']:
                    if rec['criterion'] == 'ACCEPT' and rec['table_column'] in included:
                        # ignore intensity criteria converted from ACCEPT to
                        # IE-*
                        pass
                    else:
                        # preserve non-intensity related criteria
                        recs.append(rec)
        magic_write(path, recs, 'criteria')
    else:
        magic_write(path, [rec], 'pmag_criteria')


# Helpers for command-line programs

def add_flag(var, flag):
    """
    For use when calling command-line scripts from within a program.
    if a variable is present, add its proper command_line flag.
    return a string.
    """
    if var:
        var = flag + " " + str(var)
    else:
        var = ""
    return var


def get_named_arg(name, default_val=None, reqd=False):
    """
    Extract the value after a command-line flag such as '-f' and return it.
    If the command-line flag is missing, return default_val.
    If reqd == True and the command-line flag is missing, throw an error.

    Parameters
    ----------
    name : str
        command line flag, e.g. "-f"
    default_val
        value to use if command line flag is missing, e.g. "measurements.txt"
        default is None
    reqd : bool
        throw error if reqd==True and command line flag is missing.
        if reqd == True, default_val will be ignored.
        default is False.

    Returns
    -------
    Desired value from sys.argv if available, otherwise default_val.
    """
    if name in sys.argv:  # if the command line flag is found in sys.argv
        ind = sys.argv.index(name)
        return sys.argv[ind + 1]
    if reqd:  # if arg is required but not present
        raise MissingCommandLineArgException(name)
    return default_val  # if arg is not provided but has a default value, return that value


def get_flag_arg_from_sys(name, true=True, false=False):
    if name in sys.argv:
        return true
    else:
        return false


# Miscellaneous helpers

def merge_recs_headers(recs):
    """
    Take a list of recs [rec1,rec2,rec3....], each rec is a dictionary.
    make sure that all recs have the same headers.
    """
    headers = []
    for rec in recs:
        keys = list(rec.keys())
        for key in keys:
            if key not in headers:
                headers.append(key)
    for rec in recs:
        for header in headers:
            if header not in list(rec.keys()):
                rec[header] = ""
    return recs


def resolve_file_name(fname, dir_path='.'):
    """
    Parse file name information and output full path.
    Allows input as:
    fname == /path/to/file.txt
    or
    fname == file.txt, dir_path == /path/to
    Either way, returns /path/to/file.txt.
    Used in conversion scripts.

    Parameters
    ----------
    fname : str
        short filename or full path to file
    dir_path : str
        directory, optional

    Returns
    -------
    full_file : str
        full path/to/file.txt
    """
    if not fname:
        return ''
    file_dir_path, file_name = os.path.split(fname)
    if (not file_dir_path) or (file_dir_path == '.'):
        full_file = os.path.join(dir_path, fname)
    else:
        full_file = fname
    return os.path.realpath(full_file)


def remove_files(file_list, WD='.'):
    for f in file_list:
        full_file = os.path.join(WD, f)
        if os.path.isfile(full_file):
            os.remove(full_file)


def get_attr(obj, attr='name'):
    try:
        name = obj.__getattribute__(attr)
    except AttributeError:
        name = str(obj)
    return name


def adjust_val_to_360(val):
    """
    Take in a single numeric (or null) argument.
    Return argument adjusted to be between
    0 and 360 degrees.
    """
    if not val and (val != 0):
        return None
    else:
        try:
            return float(val) % 360
        except ValueError:
            return val


def adjust_to_360(val, key):
    """
    Take in a value and a key.  If the key is of the type:
    declination/longitude/azimuth/direction, adjust it to be within
    the range 0-360 as required by the MagIC data model
    """
    CheckDec = ['_dec', '_lon', '_azimuth', 'dip_direction']
    adjust = False
    for dec_key in CheckDec:
        if dec_key in key:
            if key.endswith(dec_key) or key.endswith('_'):
                adjust = True
    if not val:
        return ''
    elif not adjust:
        return val
    elif adjust:
        new_val = float(val) % 360
        if new_val != float(val):
            print('-I- adjusted {} {} to 0=>360.: {}'.format(key, val, new_val))
        return new_val


def adjust_all_to_360(dictionary):
    """
    Take a dictionary and check each key/value pair.
    If this key is of type: declination/longitude/azimuth/direction,
    adjust it to be within 0-360 as required by the MagIC data model
    """
    for key in dictionary:
        dictionary[key] = adjust_to_360(dictionary[key], key)
    return dictionary


def get_test_WD():
    """
    Find proper working directory to run tests.
    With developer install, tests should be run from PmagPy directory.
    Otherwise, assume pip install, and run tests from sys.prefix,
    where data_files are installed by setuptools.
    """
    WD = os.getcwd()
    if 'PmagPy' not in WD:
        WD = sys.prefix
    return WD


class MissingCommandLineArgException(Exception):

    def __init__(self, message):
        self.message = "{} is a required option! Please provide this information and try again".format(
            message)

    def __str__(self):
        return self.message


def do_mag_map(date, lon_0=0, alt=0, file="", mod="cals10k",resolution='low'):
    """
    Returns lists of declination, inclination and intensities for lat/lon grid for
    desired model and date.

    Parameters
    ----------
    date = Required date in decimal years (Common Era, negative for Before Common Era) - NB: only dates prior to 2025 supported

    Optional Parameters
    -------------------
    mod  = model to use ('arch3k','cals3k','pfm9k','pfm9k.2','hfm10k','cals10k.2','shadif14k','cals10k.1b','cals10k','shawq2k','shawqIA','ggf100k','custom')
           cals10k is a legacy alias for cals10k.1b
    file = l m g h formatted filefor custom model
    lon_0 : central longitude for Hammer projection
    alt  = altitude
    resolution = ['low','high'] default is low

    Returns
    -------
    Bdec=list of declinations
    Binc=list of inclinations
    B = list of total field intensities in nT
    Br = list of radial field intensities
    lons = list of longitudes evaluated
    lats = list of latitudes evaluated

    """
    if date>=2025:
        print ('only dates prior to 2020 supported')
        return
    if resolution=='low':
        incr = 10  # we can vary to the resolution of the model
    elif resolution=='high':
        incr = 2  # we can vary to the resolution of the model
    if lon_0 == 180:
        lon_0 = 179.99
    if lon_0 > 180:
        lon_0 = lon_0-360.
    # get some parameters for our arrays of lat/lon
    lonmax = (lon_0 + 180.) % 360 + incr
    lonmin = (lon_0 - 180.)
    latmax = 90 + incr
    # make a 1D array of longitudes (like elons)
    lons = np.arange(lonmin, lonmax, incr)
    # make a 1D array of longitudes (like elats)
    lats = np.arange(-90, latmax, incr)
    # set up some containers for the field elements
    B = np.zeros((len(lats), len(lons)))
    Binc = np.zeros((len(lats), len(lons)))
    Bdec = np.zeros((len(lats), len(lons)))
    Brad = np.zeros((len(lats), len(lons)))
    if mod == 'custom' and file != '':
        gh = []
        lmgh = np.loadtxt(file).transpose()
        gh.append(lmgh[2][0])
        for i in range(1, lmgh.shape[1]):
            gh.append(lmgh[2][i])
            if lmgh[1][i] != 0:
                gh.append(lmgh[3][i])
        while len(gh)<120:
            gh.append(0)

    for j in range(len(lats)):  # step through the latitudes
        for i in range(len(lons)):  # and the longitudes
            # get the field elements
            if mod == 'custom':
                x, y, z, f = docustom(lons[i], lats[j], alt, gh)
            else:
                x, y, z, f = doigrf(
                    lons[i], lats[j], alt, date, mod=mod, file=file)
            # turn them into polar coordinates
            Dec, Inc, Int = cart2dir([x, y, z])
            if mod != 'custom':
                # convert the string to microtesla (from nT)
                B[j][i] = Int * 1e-3
            else:
                B[j][i] = Int  # convert the string to microtesla (from nT)
            Binc[j][i] = Inc  # store the inclination value
            if Dec > 180:
                Dec = Dec-360.
            Bdec[j][i] = Dec  # store the declination value
            if mod != 'custom':
                Brad[j][i] = z*1e-3
            else:
                Brad[j][i] = z
    return Bdec, Binc, B, Brad, lons, lats  # return the arrays.


def doeqdi(x, y, UP=False):
    """
    Takes digitized x,y, data and returns the dec,inc, assuming an
    equal area projection.
   
    Parameters
    ----------
    x : array of digitized x from point on equal area projection
    y : array of  igitized y from point on equal area projection
    UP : if True, is an upper hemisphere projection
    
    Returns
    -------
    dec : declination
    inc : inclination
    """
    xp, yp = y, x  # need to switch into geographic convention
    r = np.sqrt(xp**2+yp**2)
    z = 1.-r**2
    t = np.arcsin(z)
    if UP == 1:
        t = -t
    p = np.arctan2(yp, xp)
    dec, inc = np.degrees(p) % 360, np.degrees(t)
    return dec, inc


def separate_directions(di_block):
    """
    Separates set of directions into two modes based on principal direction

    Parameters
    ----------
    di_block : block of nested dec,inc pairs

    Returns
    -------
    mode_1_block,mode_2_block :  two arrays of nested dec,inc pairs
    """
    ppars = doprinc(di_block)
    di_df = pd.DataFrame(di_block)  # turn into a data frame for easy filtering
    di_df.columns = ['dec', 'inc']
    di_df['pdec'] = ppars['dec']
    di_df['pinc'] = ppars['inc']
    di_df['angle'] = angle(di_df[['dec', 'inc']].values,
                           di_df[['pdec', 'pinc']].values)
    mode1_df = di_df[di_df['angle'] <= 90]
    mode2_df = di_df[di_df['angle'] > 90]
    mode1 = mode1_df[['dec', 'inc']].values.tolist()
    mode2 = mode2_df[['dec', 'inc']].values.tolist()
    return np.array(mode1), np.array(mode2)


def dovandamme(vgp_df):
    """
    Determine the S_b value for VGPs using the Vandamme (1994) method
    for determining cutoff value for "outliers".
    
    Parameters
    ----------
    vgp_df : pandas DataFrame with required column "vgp_lat"
             This should be in the desired coordinate system and assumes one polarity

    Returns
    -------
    vgp_df : after applying cutoff
    cutoff : colatitude cutoff
    S_b : S_b of vgp_df  after applying cutoff
    """
    vgp_df['delta'] = 90.-vgp_df['vgp_lat'].values
    ASD = np.sqrt(np.sum(vgp_df.delta**2)/(vgp_df.shape[0]-1))
    A = 1.8 * ASD + 5.
    delta_max = vgp_df.delta.max()
    if (delta_max<A):
        return vgp_df, A, ASD
    while delta_max > A:
        delta_max = vgp_df.delta.max()
        if delta_max < A:
            return vgp_df, A, ASD
        vgp_df = vgp_df[vgp_df.delta < delta_max]
        ASD = np.sqrt(np.sum(vgp_df.delta**2)/(vgp_df.shape[0]-1))
        A = 1.8 * ASD + 5.


def scalc_vgp_df(vgp_df, anti=0, rev=0, cutoff=180., kappa=0, n=0, spin=0, v=0, boot=False, mm97=False, nb=1000, verbose=True,
                 random_seed=None):
    """
    Calculates Sf for a dataframe with VGP Lat., and optional Fisher's k,
    site latitude and N information can be used to correct for within site
    scatter (McElhinny & McFadden, 1997)

    Parameters
    ----------
    vgp_df : Pandas Dataframe with columns
        REQUIRED:
        vgp_lat :  VGP latitude
        ONLY REQUIRED for MM97 correction:
        dir_k : Fisher kappa estimate
        dir_n_samples : number of samples per site
        lat : latitude of the site
        mm97 : if True, will do the correction for within site scatter
        OPTIONAL:
        boot : if True. do bootstrap
        nb : number of bootstraps, default is 1000
    anti : Boolean
        if True, take antipodes of reverse poles
    spin : Boolean
        if True, transform data to spin axis
    rev : Boolean
        if True, take only reverse poles
    v : Boolean
        if True, filter data with Vandamme (1994) cutoff
    boot : Boolean
        if True, use bootstrap for confidence 95% interval
    mm97 : Boolean
        if True, use McFadden McElhinny 1997 correction for S
    nb : int
        number of bootstrapped pseudosamples for confidence estimate
    verbose : Boolean
        if True, print messages
    random_seed : None, int, or numpy.random.Generator, optional
        Seed for reproducible bootstrap resampling (default None).

    Returns
    -------
    N : number of VGPs used in calculation
    S_B : S value
    low : 95% confidence lower bound [0 if boot=0]
    high : 95% confidence upper bound [0 if boot=0]
    cutoff : cutoff used in calculation of  S
    """
    vgp_df['delta'] = 90.-vgp_df.vgp_lat.values
    # filter by cutoff, kappa, and n if desired
    if v: 
        vgp_df = vgp_df[vgp_df.delta <= cutoff]
    if mm97:
        vgp_df = vgp_df[vgp_df.dir_k >= kappa]
    if n:
        vgp_df = vgp_df[vgp_df.dir_n_samples >= n]
    if spin:  # do transformation to pole
        Pvgps = vgp_df[['vgp_lon', 'vgp_lat']].values
        ppars = doprinc(Pvgps)
        Bdirs = np.full((Pvgps.shape[0]), ppars['dec']-180.)
        Bdips = np.full((Pvgps.shape[0]), 90.-ppars['inc'])
        Pvgps = np.column_stack((Pvgps, Bdirs, Bdips))
        lons, lats = dotilt_V(Pvgps)
        vgp_df['vgp_lon'] = lons
        vgp_df['vgp_lat'] = lats
        vgp_df['delta'] = 90.-vgp_df.vgp_lat
    if anti:
        if verbose: 
            print('flipping reverse')
        vgp_rev = vgp_df[vgp_df.vgp_lat < 0]
        vgp_norm = vgp_df[vgp_df.vgp_lat >= 0]
        vgp_anti = vgp_rev
        vgp_anti['vgp_lat'] = -vgp_anti['vgp_lat']
        vgp_anti['vgp_lon'] = (vgp_anti['vgp_lon']-180) % 360
        vgp_df = pd.concat([vgp_norm, vgp_anti], sort=True)
    if rev:
        vgp_df = vgp_df[vgp_df.vgp_lat < 0]  # use only reverse data
    if v:
        vgp_df, cutoff, S_v = dovandamme(vgp_df)  # do vandamme cutoff
    S_B = get_sb_df(vgp_df, mm97=mm97)  # get
    N = vgp_df.shape[0]
    SBs, low, high = [], 0, 0
    if boot:
        rng = _resolve_rng(random_seed)
        for i in range(nb):  # now do bootstrap
            idx = rng.integers(0, N, N)
            bs_df = vgp_df.iloc[idx]
            Sb_bs = get_sb_df(bs_df)
            SBs.append(Sb_bs)
        SBs.sort()
        low = SBs[int(.025 * nb)]
        high = SBs[int(.975 * nb)]
    return N, S_B, low, high, cutoff


def watsons_f(DI1, DI2):
    """
    Calculates Watson's F statistic (equation 11.16 in Essentials text book).

    Parameters
    ----------
    DI1 : nested array of [Dec,Inc] pairs
    DI2 : nested array of [Dec,Inc] pairs

    Returns
    -------
    F : Watson's F
    Fcrit : critical value from F table
    
    Examples
    --------
    >>> D1= [[-45,150],[-40,150],[-38,145]]
    >>> D2= [[-43,140],[-39,130],[-38,145]]
    >>> pmag.watsons_f(D1,D2)
    (3.7453156915587567, 4.459)
    """
    # first calculate R for the combined data set, then R1 and R2 for each individually.
    # create a new array from two smaller ones
    DI = np.concatenate((DI1, DI2), axis=0)
    fpars = fisher_mean(DI)  # re-use our functionfrom problem 1b
    fpars1 = fisher_mean(DI1)
    fpars2 = fisher_mean(DI2)
    N = fpars['n']
    R = fpars['r']
    R1 = fpars1['r']
    R2 = fpars2['r']
    F = (N-2.)*((R1+R2-R)/(N-R1-R2))
    Fcrit = fcalc(2, 2*(N-2))
    return F, Fcrit


def apwp(data, print_results=False):
    """
    Calculates expected pole positions and directions for given plate, location and age.
    
    Parameters
    ----------
    data : [plate,lat,lon,age]
        plate : [NA, SA, AF, IN, EU, AU, ANT, GL]
            NA : North America
            SA : South America
            AF : Africa
            IN : India
            EU : Eurasia
            AU : Australia
            ANT: Antarctica
            GL : Greenland
            lat/lon : latitude/longitude in degrees N/E
            age : age in millions of years
    print_results : if True will print out nicely formatted results
    
    Returns
    -------
    if print_results is False, [Age,Paleolat, Dec, Inc, Pole_lat, Pole_lon]
    """
    pole_lat, pole_lon = bc02(data)  # get the pole for these parameters
    # get the declination and inclination for that pole
    ExpDec, ExpInc = vgp_di(pole_lat, pole_lon, data[1], data[2])
    # convert the inclination to paleo latitude
    paleo_lat = magnetic_lat(ExpInc)
    if print_results:
        # print everything out
        print(' Age   Paleolat.   Dec.   Inc.   Pole_lat.  Pole_Long.')
        print('%7.1f %7.1f %7.1f %7.1f %7.1f  %7.1f\n'
              % (data[3], paleo_lat, ExpDec, ExpInc, pole_lat, pole_lon))

    else:
        return [data[3], paleo_lat, ExpDec, ExpInc, pole_lat, pole_lon]


def chart_maker(Int, Top, start=100, outfile='chart.txt'):
    """
    Makes a chart for performing IZZI experiments. Print out the file and
    tape it to the oven.  This chart will help keep track of the different
    steps.
    Z : performed in zero field - enter the temperature XXX.0 in the sio
        formatted measurement file created by the LabView program
    I : performed in the lab field written at the top of the form
    P : a pTRM step - performed at the temperature and in the lab field.

    Parameters
    ----------
    Int : list of intervals [e.g., 50,10,5]
    Top : list of upper bounds for each interval [e.g., 500, 550, 600]
    start : first temperature step, default is 100
    outfile : name of output file, default is 'chart.txt'

    Returns
    -------
    creates a file with:
         file:  write down the name of the measurement file
         field:  write down the lab field for the infield steps (in uT)
         the type of step (Z: zerofield, I: infield, P: pTRM step
         temperature of the step and code for SIO-like treatment steps
             XXX.0   [zero field]
             XXX.1   [in field]
             XXX.2   [pTRM check] - done in a lab field
         date : date the step was performed
         run # : an optional run number
         zones I-III : field in the zones in the oven
         start : time the run was started
         sp :  time the setpoint was reached
         cool : time cooling started

    """
    low, k, iz = start, 0, 0
    Tzero = []
    f = open('chart.txt', 'w')
    vline = '\t%s\n' % (
        '   |      |        |         |          |       |    |      |')
    hline = '______________________________________________________________________________\n'
    f.write('file:_________________    field:___________uT\n\n\n')
    f.write('%s\n' % (
        '               date | run# | zone I | zone II | zone III | start | sp | cool|'))
    f.write(hline)
    f.write('\t%s' % ('   0.0'))
    f.write(vline)
    f.write(hline)
    for k in range(len(Top)):
        for t in range(low, Top[k]+Int[k], Int[k]):
            if iz == 0:
                Tzero.append(t)  # zero field first step
                f.write('%s \t %s' % ('Z', str(t)+'.'+str(iz)))
                f.write(vline)
                f.write(hline)
                if len(Tzero) > 1:
                    f.write('%s \t %s' % ('P', str(Tzero[-2])+'.'+str(2)))
                    f.write(vline)
                    f.write(hline)
                iz = 1
                # infield after zero field first
                f.write('%s \t %s' % ('I', str(t)+'.'+str(iz)))
                f.write(vline)
                f.write(hline)

#                f.write('%s \t %s'%('T',str(t)+'.'+str(3))) # print second zero field (tail check)
#                f.write(vline)
#                f.write(hline)

            elif iz == 1:
                # infield first step
                f.write('%s \t %s' % ('I', str(t)+'.'+str(iz)))
                f.write(vline)
                f.write(hline)
                iz = 0
                # zero field step (after infield)
                f.write('%s \t %s' % ('Z', str(t)+'.'+str(iz)))
                f.write(vline)
                f.write(hline)
        try:
            low = Top[k]+Int[k+1]  # increment to next temp step
        except:
            f.close()
    print("output stored in: chart.txt")

def import_cartopy():
    """
    Try to import cartopy and print out a help message
    if it is not installed

    Returns
    -------
    has_cartopy : bool
    cartopy : cartopy package if available else None
    """
    # cartopy breaks Pyinstaller as of 9/16/20
    if set_env.IS_FROZEN and not set_env.IS_WIN:
        return False, None
    cartopy = None
    has_cartopy = True
    try:
        cartopy = importlib.import_module('cartopy')
        WARNINGS['has_cartopy'] = True
    except ImportError:
        has_cartopy = False
        if not WARNINGS['cartopy']:
            print('-W- cartopy is not installed')
            print('    If you want to make maps, install using conda:')
            print('    conda install cartopy')
    WARNINGS['cartopy'] = True
    return has_cartopy, cartopy


def age_to_BP(age, age_unit):
    """
    Convert an age value into the equivalent in time Before Present(BP) where Present is 1950.

    Parameters
    ----------
    age : age as a float
    age_unit : age unit as a str, valid strings:
        (Years AD (+/-), Years Cal AD (+/-), Years BP, ka, Ma, or Ga)
    
    Returns
    -------
    ageBP : age before present
    """
    ageBP = -1e9
    if age_unit == "Years AD (+/-)" or age_unit == "Years Cal AD (+/-)":
        if age < 0:
            age = age+1  # to correct for there being no 0 AD
        ageBP = 1950-age
    elif age_unit == "Years BP" or age_unit == "Years Cal BP":
        ageBP = age
    elif age_unit == "ka":
        ageBP = age*1000
    elif age_unit == "Ma":
        ageBP = age*1e6
    elif age_unit == "Ga":
        ageBP = age*1e9
    else:
        print("Age unit invalid. Age set to -1.0e9")

    return ageBP


def vocab_convert(vocab, standard, key=''):
    """
    Converts MagIC database terms (method codes, geologic_types, etc) to other standards.
    May not be comprehensive for each standard. Terms added to standards as people need them
    and may not be up-to-date.

    'key' can be used to distinguish vocab terms that exist in two different lists.

    Returns
    -------
    value of the MagIC vocab in the standard requested

    Examples
    --------
    >>> pmag.vocab_convert('Egypt','GEOMAGIA') 
    '1'
    """
    places_to_geomagia = {
        'Egypt':                 "1",
        'Japan':                 "2",
        'France':                "3",
        'Ukraine':               "5",
        'India':                 "6",
        'China':                 "7",
        'Finland':               "8",
        'Greece':                "9",
        'Italy':                 "11",
        'Switzerland':           "12",
        'Bulgaria':              "13",
        'Syria':                 "14",
        'Hungary':               "15",
        'East Pacific Ridge':    "17",
        'Hawaii':                "18",
        'Morocco':               "19",
        'Australia':             "20",
        'Georgia':               "21",
        'Azerbaijan':            "22",
        'Spain':                 "24",
        'England':               "25",
        'Czech Republic':        "26",
        'Mexico':                "27",
        'Iraq':                  "28",
        'Israel':                "29",
        'Iran':                  "30",
        'Uzbekistan':            "31",
        'Turkmenistan':          "32",
        'Mongolia':              "33",
        'Iceland':               "34",
        'New Zealand':           "35",
        'Amsterdam Island':      "36",
        'Guadeloupe':            "37",
        'Mid Atlantic Ridge':    "38",
        'Austria':               "39",
        'Belgium':               "40",
        'Romania':               "41",
        'Guatemala':             "42",
        'El Salvador':           "43",
        'Canary Islands':        "45",
        'Moldova':               "46",
        'Latvia':                "47",
        'Lithuania':             "48",
        'Russia':                "49",
        'Germany':               "51",
        'Martinique':            "52",
        'Netherlands':           "53",
        'Turkey':                "54",
        'Denmark':               "55",
        'Cameroon':              "56",
        'Honduras':              "57",
        'Jordan':                "58",
        'Brazil':                "59",
        'Estonia':               "61",
        'Sweden':                "62",
        'Peru':                  "63",
        'Bolivia':               "64",
        'Ecuador':               "65",
        'Ontario':               "66",
        'New Mexico':            "67",
        'Arizona':               "68",
        'California':            "69",
        'Colorado':              "70",
        'Utah':                  "71",
        'Washington':            "72",
        'Oregon':                "73",
        'British Columbia':      "74",
        'Idaho':                 "75",
        'Arkansas':              "76",
        'Tennessee':             "78",
        'Serbia':                "79",
        'Kosovo':                "80",
        'Portugal':              "81",
        'Thailand':              "82",
        'South Korea':           "83",
        'Kazakhstan':            "84",
        'Nebraska':              "85",
        'La Reunion':            "86",
        'Cyprus':                "87",
        'Papua New Guinea':      "88",
        'Vanuatu':               "89",
        'Fiji':                  "90",
        'Argentina':             "91",
        'Tunisia':               "92",
        'Mali':                  "93",
        'Senegal':               "95",
        'Alaska':                "96",
        'North Atlantic':        "97",
        'South Atlantic':        "98",
        'Beaufort Sea':          "99",
        'Chukchi Sea':           "100",
        'Kyrgyzstan':            "101",
        'Indonesia':             "102",
        'Azores':                "103",
        'Quebec':                "104",
        'Norway':                "105",
        'Northern Ireland':      "106",
        'Wales':                 "107",
        'Scotland':              "108",
        'Virginia':              "109",
        'North West Pacific':    "110",
        'Mediterranean':         "111",
        'Slovakia':              "121",
        'Poland':                "124"
    }

    geologic_types_to_geomagia = {
        "Baked Clay":                                  "2",
        "Tile":                                        "3",
        "Lava":                                        "4",
        "Pottery":                                     "5",
        "Sun Dried Object":                            "6",
        "Porcelain":                                   "7",
        "Ceramic":                                     "8",
        "Kiln":                                        "9",
        "Oven or Hearth (GEOMAGIA Only)":              "10",
        "Mixed Archeological Objects":                 "11",
        "Slag":                                        "12",
        "Baked Rock":                                  "13",
        "Fresco":                                      "14",
        "Mosaic":                                      "15",
        "Wall":                                        "16",
        "Bath":                                        "17",
        "Burnt Floor":                                 "18",
        "Funeral Pyre":                                "19",
        "Hypocaust":                                   "20",
        "Burnt Pit":                                   "21",
        "Bell Mould":                                  "22",
        "Smoking Chamber":                             "23",
        "Baked Mud":                                   "24",
        "Volcanic Ash":                                "25",
        "Burnt Structure":                             "26",
        "Burnt Castle Wall":                           "27",
        "Charcoal Pile":                               "28",
        "Burnt Earth":                                 "29",
        "Vitrified Object":                            "30",
        "Unbaked Sediment":                            "31",
        "Tuyere":                                      "32",
        "Sauna":                                       "33",
        "Pit Structure":                               "35",
        "Room":                                        "36",
        "Pit House":                                   "37",
        "Salt Kiln":                                   "38",
        "Burnt Sediment":                              "39",
        "Archeological Ashes":                         "40",
        "Volcanic Other or Undefined (GEOMAGIA Only)": "41",
        "Mural":                                       "42",
        "Vitrified Stone":                             "43",
        "Soil":                                        "44",
        "Kamadogu":                                    "45",
        "Foundry":                                     "46",
        "Obsidian":                                    "47",
        "Chert":                                       "48",
        "Burnt daub":                                  "49",
        "Amphora":                                     "50",
        "Granite":                                     "51",
        "Volcanic Glass":                              "52",
        "Furnace":                                     "53",
        "Roasting Pit":                                "54"

    }

#   Some of the simple method code mappings are done here

    method_codes_to_geomagia = {
        "GM-NO":        "0",
        "GM-CC-ARCH":   "101",
        "GM-C14-CAL":   "102",
        "GM-C14-UNCAL": "103",
        "GM-LUM-TH":    "104",
        "GM-HIST":      "105",
        "GM-PMAG-ARCH": "106",
        "GM-ARAR":      "107",
        "GM-CC-TEPH":   "108",
        "GM-CC-STRAT":  "109",
        "GM-CC-REL":    "110",
        "GM-DENDRO":    "111",
        "GM-RATH":      "112",
        "GM-KAR":       "113",
        "GM-UTH":       "114",
        "GM-FT":        "115",
        "GM-C14-AMS":   "116",
        "GM-LUM-OS":    "117",
        "GM-HE3":       "118",
        "GM-VARVE":     "119",
        "GM-CS137":     "120",
        "GM-USD-PB210": "121",
        "GM-C14-BETA":  "122",
        "GM-O18":       "123",
        "GM-PA":        "124"
    }

    standard = standard.lower()
    standard_value = ""
    if standard == "geomagia":
        if vocab in places_to_geomagia.keys():
            standard_value = places_to_geomagia[vocab]
        if vocab in geologic_types_to_geomagia.keys():
            standard_value = geologic_types_to_geomagia[vocab]
        if vocab in method_codes_to_geomagia.keys():
            standard_value = method_codes_to_geomagia[vocab]
    if standard_value == "":
        if vocab=='':
            standard_value="Fail:vocab_to_convert_is_null"
        elif vocab.isspace() or vocab!='':
            standard_value="Fail:vocab_to_convert_is_all_whitespace"
        else:
            print("pmag.vocab_convert:Magic vocab '", vocab, "' not found for standard ", standard, sep='')
            return(vocab)
    return standard_value


def fix_directories(input_dir_path, output_dir_path):
    """
    Take arguments input/output directories and fixes them.
    If no input_directory, default to output_dir_path for both.
    Then return realpath for both values.

    Parameters
    ----------
    input_dir_path : str
    output_dir_path : str

    Returns
    -------
    input_dir_path, output_dir_path
    """
    if not input_dir_path:
        input_dir_path = output_dir_path
    input_dir_path = os.path.realpath(input_dir_path)
    output_dir_path = os.path.realpath(output_dir_path)
    return input_dir_path, output_dir_path


def form_Mhat(mhat):
    """
    Calculate the Mhat matrix based on data set 
    according to Equation 4 of Heslop et al., 2023.

    Parameters:
        mhat (ndarray): Cartesian coordinates of estimated sample mean direction

    Returns:
        ndarray: Mhat matrix according to the equation 4 of Heslop et al., 2023.

    Raises:
        ValueError: If the data sets have incompatible shapes.
    """
    b = mhat[0:2][:,np.newaxis].astype(float)
    c = mhat[2]

    if c==0:
        A1 = np.eye(2)-(b @ b.conj().T)
    else:
        A1 = c/np.abs(c)*np.eye(2)-c/(np.abs(c)+np.abs(c)**2)*(b @ b.conj().T)

    A2 = -b
    Mhat = np.hstack((A1,A2))
    return Mhat


def form_Ghat(X,Mhat):
    """
    Form the Ghat matrix based on a collection of directions X and the Mhat matrix 
    according to Equation 5 of Heslop et al., 2023

    Parameters:
        X (ndarray): Cartesian coordinates of directions
        Mhat (ndarray): Mhat matrix for mean direction.

    Returns:
        ndarray: Ghat matrix according to equation 5 of Heslop et al., 2023.

    """
    
    #input - X, collection of directions (one per column)
    #input - Mhat, Mhat matrix for mean direction
    #output - Ghat matrix according to equation 5

    n = np.shape(X)[1]
    term1 = np.power(np.linalg.norm(np.sum(X,axis=1)/n),-2)/n
    X = np.asarray(X, dtype=float)
    Mhat_T = Mhat.T
    Ghat = np.zeros((2,2))

    for u in range(2):
        for v in range(2):
            for i in range(n):
                Ghat[u,v] += (Mhat_T[:,u] @ X[:,i]) * (X[:,i] @ Mhat_T[:,v])
            Ghat[u,v] *= term1

    return Ghat

def form_Q(a,b):
    """
    Creates the rotation matrix Q so that Qb = a
    (according to equations (9) and (10)Heslop et al., 2023)

    If a and b are parallel, Q is the identity. If they are antiparallel, the
    rotation is not unique and Q is a half turn about one axis perpendicular to a.

    Parameters:
        a (ndarray): Destination direction (unit vector).
        b (ndarray): Starting direction (unit vector).

    Returns:
        ndarray: Rotation matrix Q.

    Raises:
        ValueError: If a or b is a zero vector.

    """

    
    #input - a, destination direction (unit vector)
    #input - b, starting direction (unit vector)
    #output - Q, rotation matrix so Qb = a
    
    a = np.asarray(a, dtype=float).reshape(3,1)
    b = np.asarray(b, dtype=float).reshape(3,1)

    n = np.cross(a[:, 0], b[:, 0])
    cos_ab = (a.T @ b).item()
    if not np.any(n):
        if cos_ab > 0:
            return np.eye(3)
        if cos_ab == 0:
            # a x b and a.b both vanish only when a or b is a zero vector
            raise ValueError("form_Q requires nonzero direction vectors")
        # A half turn may use any axis perpendicular to the antipodal pair.
        axis = np.cross(a[:, 0], np.eye(3)[np.argmin(np.abs(a))])
        axis /= np.linalg.norm(axis)
        return 2 * np.outer(axis, axis) - np.eye(3)

    # (a x b) x a is the part of b perpendicular to a. Unlike b - a(a.b), it stays
    # perpendicular to a to working precision when b is nearly parallel or antiparallel to a.
    c = np.cross(n, a[:, 0]).reshape(3,1)
    c /= np.linalg.norm(c)

    # arctan2 is accurate near 0 and 180 degrees, where arccos of a rounded dot product is not
    alpha = np.arctan2(np.linalg.norm(n), cos_ab)
    A = a @ c.T - c @ a.T

    Q = np.eye(3)+np.multiply(np.sin(alpha),A)+np.multiply(np.cos(alpha)-1, a @ a.T + c @ c.T)

    return Q

def find_CMDT_CR(Ahat,Tc,mhat12):
    """
    Find the sequence of points along the confidence region of the Common Mean Direction Test (CMDT-CR)
    of Heslop et al., 2023. Provides a collection of points on the boundary of the 1- 𝛼
    confidence region for the common mean direction according to the procedure in Appendix B.
     N.B: find_CMDT_CR should only be used if null hypothesis of common mean direction cannot be rejected

    Parameters:
        Ahat (ndarray): Combined covariance matrix.
        Tc (float): T value on the boundary of the confidence region.
        mhat12 (ndarray): Estimated common mean direction.

    Returns:
        ndarray: Sequence of points along the confidence region.

    """ 
    #Ahat - combined covariance matrix
    #input - Tc, T value on the boundary of the confidence region
    #input - mhat12, estimated common mean direction
    #output - mCI, sequence of points along confidence region
    
    [D,V] = np.linalg.eig(Ahat)
    
    idx=np.flip(np.argsort(D))
    D = D[idx]
    V = V[:,idx]
        
    mCI = np.zeros((3,201))
    y = np.zeros((3,1))
    for i in range(201):
            theta = i*np.pi/100

            ylen = np.zeros(201)
            phi = np.linspace(0,np.pi/2,201)
            for j in range(201):
                y[0] = np.sin(phi[j])*np.cos(theta)*np.sqrt(Tc)/np.sqrt(D[0])
                y[1] = np.sin(phi[j])*np.sin(theta)*np.sqrt(Tc)/np.sqrt(D[1])
                y[2] = np.cos(phi[j])*np.sqrt(Tc)/np.sqrt(D[2])
                ylen[j] = np.linalg.norm(y)

            idx = np.argsort(ylen)
            phi0 = np.interp(1.0,ylen[idx],phi[idx])
            y[0] = np.sin(phi0)*np.cos(theta)*np.sqrt(Tc)/np.sqrt(D[0])
            y[1] = np.sin(phi0)*np.sin(theta)*np.sqrt(Tc)/np.sqrt(D[1])
            y[2] = np.cos(phi0)*np.sqrt(Tc)/np.sqrt(D[2])

            mCI[:,i] = (V @ y).ravel()
    
    #Check if points are in the correct hemisphere
    mCIbar = np.mean(mCI,axis=1)/np.linalg.norm(np.mean(mCI,axis=1))
    if np.arctan2(np.linalg.norm(np.cross(mhat12.T,mCIbar)),np.dot(mhat12.T,mCIbar))>np.pi/2:
        mCI *= -1
        
    return mCI

def find_T(m,n,Mhat,Ghat):

    """
    Calculates the T value estimated from Equation 6.

    Parameters:
        m: numpy matrix representing the direction under consideration.
        n: int, number of observations.
        Mhat: numpy matrix representing the Mhat matrix for mean direction.
        Ghat: numpy matrix representing the covariance matrix.

    Returns:
        numpy array: T value estimated from Equation 6 of Heslop et al., 2023

    Raises:
        None
    """
    
    #input - m, direction under consideration
    #input - n, number of observations
    #input - Mhat, Mhat matrix for mean direction
    #input - Ghat matrix representing covariance
    #output - T value estimated from Equation 6
    
    m = m[:,np.newaxis].astype(float)

    if not np.isfinite(Ghat).all():
        return np.inf
    if np.linalg.cond(Ghat) > 1e12:
        return np.inf
    return (n * m.T @ Mhat.T @ np.linalg.inv(Ghat) @ Mhat @ m).item()

def find_CR(mhat,Mhat,Ghat,n,Tc):
    """
    Calculates the closed confidence region boundary, mCI.

    Parameters:
        mhat: numpy array representing the mean direction of the original data set.
        Mhat: numpy matrix representing the Mhat matrix for mean direction.
        Ghat: numpy matrix representing the covariance matrix.
        n: int, number of observations.
        Tc: float, critical T value on the confidence region boundary.

    Returns:
        numpy array: closed confidence region boundary, mCI.

    Raises:
        None
    """
    
    #input - mhat, mean direction of original data set
    #input - Mhat, Mhat matrix for mean direction
    #input - Ghat, matrix representing covariance
    #input - n, number of observations
    #input - Tc, critical T value on confidence region boundary
    #output - mCI, closed confidence region boundary
    
    C = n * Mhat.T @ np.linalg.inv(Ghat) @ Mhat
    [D,V] = np.linalg.eig(C)

    idx=np.flip(np.argsort(D))
    D = D[idx]
    V = V[:,idx]

    mCI = np.zeros((3,201))
    y = np.zeros((3,1))
    for i in range(201):
            theta = i*np.pi/100
            y[0] = np.cos(theta)*np.sqrt(Tc)/np.sqrt(D[0])
            y[1] = np.sin(theta)*np.sqrt(Tc)/np.sqrt(D[1])
            y[2] = np.sqrt(1-y[0]**2-y[1]**2)
            mCI[:,i] = (V @ y).ravel()
    
    mCIbar = np.mean(mCI,axis=1)/np.linalg.norm(np.mean(mCI,axis=1))
    if np.arctan2(np.linalg.norm(np.cross(mhat,mCIbar)),np.dot(mhat,mCIbar))>np.pi/2:
        mCI *= -1
        
    return mCI

def main():
    print("Full PmagPy documentation is available at: https://pmagpy.github.io/PmagPy-docs/")
