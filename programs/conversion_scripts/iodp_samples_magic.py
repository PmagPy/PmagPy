#!/usr/bin/env python
#import pmag,sys,string
import sys
import pmagpy.command_line_extractor as extractor
from pmagpy import convert_2_magic as convert

def main():
    """
    iodp_samples_magic.py
    OPTIONS:
        -f FILE, input csv file
        -Fsa FILE, output samples file for updating, default is to overwrite existing samples file
        -key KEY, column of the composite depth (CCSF), written to composite_depth;
            default: the CCSF column of the file, if it has one. core_depth is the
            depth CSF-A; a CSF-A or CSF-B column is not taken as composite depth.
    """
    if "-h" in sys.argv:
        print(main.__doc__)
        sys.exit()

    dataframe = extractor.command_line_dataframe([['WD', False, '.'], ['ID', False, '.'], ['f', True, ''], ['Fsa', False, 'samples.txt'], ['key', False, '']])
    args = sys.argv
    checked_args = extractor.extract_and_check_args(args, dataframe)
    samp_file, output_samp_file, output_dir_path, input_dir_path, comp_depth_key = extractor.get_vars(
        ['f', 'Fsa', 'WD', 'ID', 'key'], checked_args)
    ran, error = convert.iodp_samples_csv(samp_file, samp_file=output_samp_file, dir_path=output_dir_path,
                                          input_dir_path=input_dir_path, comp_depth_key=comp_depth_key)
    if not ran:
        print("-W- " + error)
        sys.exit(1)


if __name__ == "__main__":
    main()
