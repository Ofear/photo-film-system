"""PFS shared contracts.

Read docs/02-INTERFACES.md before changing anything here. This package is owned by S1;
every other section consumes it read-only and files a Contract Change Request rather than
editing it (docs/08 §1).
"""

from .version import CONTRACT_VERSION

__all__ = ["CONTRACT_VERSION"]
