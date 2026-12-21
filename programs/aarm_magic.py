#!/usr/bin/env python
import sys
import pmagpy.pmag as pmag
from pmagpy import ipmag


def main():
    """
    NAME
        aarm_magic.py

    DESCRIPTION
        Converts AARM  data to best-fit tensor (6 elements plus sigma)
         Original program ARMcrunch written to accomodate ARM anisotropy data
          collected from 6 axial directions (+X,+Y,+Z,-X,-Y,-Z) using the
          off-axis remanence terms to construct the tensor. A better way to
          do the anisotropy of ARMs is to use 9 or 15 measurements in
          the Hext rotational scheme.

    SYNTAX
        aarm_magic.py [-h][command line options]

    OPTIONS
        -h prints help message and quits
        -f FILE: specify input file, default is aarm_measurements.txt
        -fsp FILE: specimen input file, default is specimens.txt (optional)
        -Fsp FILE: specify output file, default is specimens.txt
        -Fsi FILE: same as -Fsp (retained for backward compatibility)
        -WD DIR: output directory, default is current directory
        -ID DIR: input directory, default is the output directory
        -DM DATA_MODEL: MagIC 3 only, default is 3
        -crd [s,g,t]: additionally write geographic or tilt-corrected tensors
                      (default s; -1, 0, 100 are equivalent)
        -fsa FILE: MagIC 3 samples file, default is samples.txt; required for g or t

    INPUT
        Input for the present program is a series of baseline, ARM pairs.
      The baseline should be the AF demagnetized state (3 axis demag is
      preferable) for the following ARM acquisition. The order of the
      measurements is determined by complete, unique numeric treat_step_num or
      sequence values; if both are provided, they must agree. If neither is
      provided, file order is used. Each specimen must have at most one
      experiment and alternating LT-AF-Z baseline and LT-AF-I in-field steps.
      The in-field positions must be in this order:

           +X, +Y, +Z, -X, -Y, -Z (for 6 positions)
           positions 1,2,3, 6,7,8, 11,12,13 (for 9 positions)
           positions 1-15 (for 15 positions)

    OUTPUT
        Specimen-coordinate tensors (aniso_tilt_correction = -1) are merged
        into the specimen table. With -crd g or t, the requested rotated
        tensor is also written (correction 0 or 100). Other records are retained;
        existing AARM frames not requested are not recalculated.
    """
    # initialize some parameters
    args = sys.argv

    if "-h" in args:
        print(main.__doc__)
        sys.exit()

    try:
        data_model_num = float(pmag.get_named_arg("-DM", 3))
    except ValueError:
        print("-E- Only MagIC data model 3 is supported")
        sys.exit(1)
    dir_path = pmag.get_named_arg('-WD', '.')
    input_dir_path = pmag.get_named_arg('-ID', '')
    infile = pmag.get_named_arg('-f', 'aarm_measurements.txt')

    if data_model_num != 3:
        print("-E- Only MagIC data model 3 is supported")
        sys.exit(1)
    spec_infile = pmag.get_named_arg("-fsp", "specimens.txt")
    spec_outfile = pmag.get_named_arg(
        "-Fsp", pmag.get_named_arg("-Fsi", "specimens.txt"))
    samp_file = pmag.get_named_arg("-fsa", "samples.txt")
    coord = pmag.get_named_arg("-crd", "s")
    ran, message = ipmag.aarm_magic(infile, dir_path, input_dir_path,
                                    spec_infile, spec_outfile, samp_file, coord)
    if not ran:
        print("-E- {}".format(message))
        sys.exit(1)


if __name__ == "__main__":
    main()
