import base64
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


VERIFY = Path(__file__).resolve().parents[1] / "verify.rb"


class VerifyBackupTest(unittest.TestCase):
    def test_referenced_upload(self):
        original = b"statement"
        checksum = base64.b64encode(hashlib.md5(original).digest()).decode()
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            restore = bundle / "pg_restore"
            restore.write_text('#!/bin/sh\ncat "$5"\n')
            restore.chmod(0o700)
            (bundle / "db.dump").write_text(
                "COPY public.active_storage_blobs (checksum, key, byte_size) FROM stdin;\n"
                f"{checksum}\tabcd1234\t{len(original)}\n\\.\n"
            )
            for contents, error in [(original, None), (None, "missing"), (b"statemen?", "checksum"), (b"short", "size")]:
                with self.subTest(error=error):
                    with tarfile.open(bundle / "storage.tar.gz", "w:gz") as archive:
                        if contents is not None:
                            entry = tarfile.TarInfo("./ab/cd/abcd1234")
                            entry.size = len(contents)
                            archive.addfile(entry, io.BytesIO(contents))
                    result = subprocess.run(
                        ["ruby", VERIFY, bundle], capture_output=True, text=True,
                        env={**os.environ, "PATH": tmp + os.pathsep + os.environ["PATH"]},
                    )
                    if error:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(error, result.stderr)
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
