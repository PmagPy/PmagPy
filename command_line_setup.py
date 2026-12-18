from setuptools import setup, find_packages
from pmagpy import version
from programs_list import programs_list

version_num = version.version.removeprefix('pmagpy-')
shared_version_requirement = f'pmagpy=={version_num}'

# skip the html header at the top of README.md
with open('README.md', encoding='utf-8') as f:
    lines = f.readlines()[14:]
    long_description = "".join(lines)


setup(
    name='pmagpy-cli',
    version=version_num,
    description='Analysis tools for paleo/rock magnetic data',
    long_description=long_description,
    long_description_content_type='text/markdown',
    url='https://github.com/PmagPy/PmagPy',
    author='PmagPy team',
    author_email='ltauxe@ucsd.edu',
    license='BSD-3-Clause',

    classifiers=[
        'Development Status :: 4 - Beta',
        'License :: OSI Approved :: BSD License',
        'Programming Language :: Python :: 3',
        'Programming Language :: Python :: 3.12',
        'Programming Language :: Python :: 3.13',
    ],

    keywords='geology paleomagnetism',

    python_requires='>=3.12',

    install_requires=[
        shared_version_requirement,
        'pillow',
        'appdirs',
    ],

    # cartopy and shapely are only needed for map-making.
    # Install with: pip install pmagpy-cli[maps]
    extras_require={
        'maps': ['pmagpy[maps]'],
    },

    packages=find_packages(exclude=['pmagpy', 'pmag_env']),
    include_package_data=True,

    entry_points={
        'console_scripts': programs_list,
    },
)
