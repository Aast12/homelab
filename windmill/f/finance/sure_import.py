# requirements:
# pypdf==6.21.4

"""Import a file into Sure with the source that recognises it.

Add a source by writing its module in this folder and listing it in SOURCES.

Windmill entry point: f/finance/sure_import.
"""

import f.finance.briq as briq
import f.finance.nubank as nubank
from f.finance.importer import run

SOURCES = (nubank, briq)


def main(file: bytes, dry_run: bool = False) -> str:
    """Check a file and optionally import it into Sure."""
    return run(file, dry_run, SOURCES)
