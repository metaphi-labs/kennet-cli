import re

from metaphi._version import __version__

# The numeric release this build is on (a dev build of the next release reads as that release): what the service and
# version comparisons take; `__version__` is what a person is shown.
CLI_RELEASE = re.match(r"\d+\.\d+(?:\.\d+)?", __version__).group(0)

__all__ = ["CLI_RELEASE", "__version__"]
