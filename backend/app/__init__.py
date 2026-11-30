"""Reservoir solar feasibility API."""

import os

# pyarrow's default jemalloc pool never hands memory back to the OS (Overture building
# reads left ~690 MB resident on the 512 MB instance). Use malloc instead; this must run
# before pyarrow is first imported, so it lives in the package init.
os.environ.setdefault("ARROW_DEFAULT_MEMORY_POOL", "system")
