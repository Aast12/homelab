# requirements:
# pypdf==6.21.4

"""Import a file into Sure with the source that recognises it.

Add a source by writing its module in this folder and listing it in SOURCES.

Windmill entry point: f/finance/sure_import.
"""

from f.finance import briq, nubank
from f.finance.importer import run

SOURCES = (nubank, briq)


def main(file: bytes, filename: str = "", dry_run: bool = False) -> str:
    """Check a file and optionally import it into Sure."""
    return run(file, filename, dry_run, SOURCES)
