"""Innkjøp og Verktøy tegnes bare når fanen er åpen, for å holde antall
meldinger per kjøring under Streamlits websocket-kø (500). Verdiene i de to
fanene skal overleve fanebytte.

    python -m unittest tests.test_app_hovedfaner -b
"""
import logging
import os
import tempfile
import unittest
from unittest import mock

logging.getLogger("streamlit").setLevel(logging.ERROR)

from streamlit.testing.v1 import AppTest

_APP_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
_OPPSKRIFT, _VERKTOY = "🍺 Oppskrift", "🔧 Verktøy"


class TestHovedfaner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        miljo = mock.patch.dict(os.environ, {"KVERNHAUG_RECIPES_DIR": tmp.name})
        miljo.start()
        self.addCleanup(miljo.stop)
        self.at = AppTest.from_file(_APP_PY, default_timeout=60)

    def _vis(self, fane):
        self.at.session_state["hovedfane"] = fane
        self.at.run()
        self.assertEqual(len(self.at.exception), 0, self.at.exception)

    def _har(self, nokkel):
        return any(w.key == nokkel for w in self.at.number_input)

    def test_lukkede_faner_tegnes_ikke(self):
        self._vis(_OPPSKRIFT)
        self.assertFalse(self._har("abv_calc_og"))
        self.assertFalse(any(w.key == "smart_handleliste_vis_alt" for w in self.at.checkbox))

    def test_verdi_i_lukket_fane_bevares(self):
        self._vis(_VERKTOY)
        self.at.number_input(key="abv_calc_og").set_value(1.077)
        self._vis(_VERKTOY)
        self._vis(_OPPSKRIFT)
        self.assertFalse(self._har("abv_calc_og"))
        self._vis(_VERKTOY)
        self.assertEqual(self.at.number_input(key="abv_calc_og").value, 1.077)


if __name__ == "__main__":
    unittest.main()
