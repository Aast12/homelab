"""The publish job refuses a bad BRIQ value before it contacts Windmill.

    cd windmill && python -m unittest discover -s tests
"""

import os
import pathlib
import runpy
import unittest
from unittest.mock import patch

PUBLISH = pathlib.Path(__file__).parents[2] / "k8s/apps/windmill/publish.py"
ENV = {"SURE_API_KEY": "key", "NUBANK_DEBIT": '{"statement_ref": "1", "sure_account_id": "a"}',
       "NUBANK_CREDIT": '{"statement_ref": "1", "sure_account_id": "a", "primary_holder": "h"}'}


class Briq(unittest.TestCase):
    def test_a_bad_value_stops_the_job_before_any_request(self):
        for value in ("", "not json", "[]", '"text"', "{}", '{"sure_account_id": ""}', '{"sure_account_id": "  "}',
                      '{"sure_account_id": 5}', '{"sure_account_id": null}'):
            with self.subTest(value=value), patch.dict(os.environ, {**ENV, "BRIQ": value}, clear=True), \
                    patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("contacted Windmill")):
                with self.assertRaises(SystemExit) as stop:
                    runpy.run_path(str(PUBLISH))
                self.assertEqual(stop.exception.code, "BRIQ must be a JSON object with sure_account_id")

    def test_a_missing_value_stops_the_job_before_any_request(self):
        with patch.dict(os.environ, ENV, clear=True), patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("contacted Windmill")):
            with self.assertRaises(KeyError):
                runpy.run_path(str(PUBLISH))


if __name__ == "__main__":
    unittest.main()
