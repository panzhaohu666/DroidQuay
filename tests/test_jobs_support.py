"""Per-test output directories on Windows and other platforms."""

import shutil
import tempfile
import uuid
from pathlib import Path


def scratch(test):
    # Inherit the parent ACL even on Windows Python 3.13+ restricted tokens.
    parent = Path(tempfile.gettempdir()).resolve()
    folder = parent / ("droidquay-test-" + uuid.uuid4().hex)
    folder.mkdir()

    def cleanup():
        test.assertEqual(folder.resolve(), folder)
        test.assertEqual(folder.parent, parent)
        shutil.rmtree(folder)

    test.addCleanup(cleanup)
    return folder
