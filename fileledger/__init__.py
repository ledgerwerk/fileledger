"""FileLedger public package surface."""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version

try:
    from ._version import __version__
except ImportError:  # source checkout before setuptools-scm generated _version.py
    try:
        __version__ = package_version("fileledger")
    except PackageNotFoundError:
        __version__ = "0.0.0"

__all__ = ["__version__"]
