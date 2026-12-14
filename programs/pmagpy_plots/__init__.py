"""
Figures of palaeomagnetic data that more than one application draws.

The shared toolkit (``pmagpy_panel``) knows nothing of the science, and an
application never imports another. A figure that two of them need, or an
application and the hub, lives here: above the toolkit, whose nets and colours
it uses, and below the applications. It computes nothing of its own; the numbers
come from ``pmagpy``.

Modules
-------
steps     a specimen's demagnetization steps: Zijderveld diagram, equal-area
          net, decay curve; with the fits they are given, or with none
logger    the same steps as a table that takes clicks
arai      the Arai plot of a paleointensity experiment, with its checks
tensors   anisotropy tensors: their eigenvectors on an equal-area net
"""
