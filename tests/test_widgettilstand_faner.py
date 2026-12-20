"""Widgetverdier som beholdes på tvers av fanebytte må aldri skrive gammel
beholdning, holde på en bekreftelse eller følge med til en annen råvare.

    python -m unittest tests.test_widgettilstand_faner -b
"""
import json
import logging
import os
import tempfile
import unittest
from unittest import mock

logging.getLogger("streamlit").setLevel(logging.ERROR)

from streamlit.testing.v1 import AppTest

from modules import pantry


def _humle_script():
    import streamlit as st
    from ui.humle_lager_panel import render_humle_lager_panel

    if st.session_state.get("vis", True):
        render_humle_lager_panel({"h1": {"display_name": "H1"}})


def _pantry_script():
    import streamlit as st
    from ui.pantry_panel import render_pantry_panel

    if st.session_state.get("vis", True):
        render_pantry_panel({}, {}, {}, {})


def _review_script():
    from ui.review_panel import render_review_panel

    render_review_panel()


class _Basis(unittest.TestCase):
    def _patch(self, mal, verdi):
        p = mock.patch(mal, verdi)
        p.start()
        self.addCleanup(p.stop)

    def _tmp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def _kjor(self):
        self.at.run()
        self.assertEqual(len(self.at.exception), 0, self.at.exception)

    def _fanebytte(self):
        self.at.session_state["vis"] = False
        self._kjor()
        self.at.session_state["vis"] = True
        self._kjor()


class TestHumlelager(_Basis):
    def setUp(self):
        self.lager = {"h1": 50.0}
        self._patch("ui.humle_lager_panel.DEMO_MODE", False)
        self._patch("ui.humle_lager_panel.les_lager", lambda: dict(self.lager))
        self._patch("ui.humle_lager_panel.lagre_lager", self._lagre)
        self.at = AppTest.from_function(_humle_script, default_timeout=60)
        self._kjor()

    def _lagre(self, lager):
        self.lager = dict(lager)

    def test_slettet_og_gjenopprettet_humle_beholder_ny_mengde(self):
        self.at.number_input(key="lager_input_h1").set_value(120)
        self._kjor()
        self.assertEqual(self.lager, {"h1": 120.0})
        self.at.button(key="lager_slett_h1").click()
        self._kjor()
        self.at.number_input(key="lager_ny_gram").set_value(30)
        self.at.button(key="lager_legg_til_btn").click()
        self._kjor()
        self._kjor()
        self.assertEqual(self.lager, {"h1": 30.0})

    def test_endring_utenfra_overskrives_ikke_etter_fanebytte(self):
        self.at.number_input(key="lager_input_h1").set_value(120)
        self._kjor()
        self.at.session_state["vis"] = False
        self._kjor()
        self.lager = {"h1": 10.0}
        self.at.session_state["vis"] = True
        self._kjor()
        self.assertEqual(self.lager, {"h1": 10.0})


class TestPantry(_Basis):
    def setUp(self):
        miljo = mock.patch.dict(os.environ, {"KVERNHAUG_PANTRY_DIR": self._tmp()})
        miljo.start()
        self.addCleanup(miljo.stop)
        self._patch("ui.pantry_panel.DEMO_MODE", False)
        self._patch("ui.pantry_panel._les_gammelt_humlelager", lambda: {"h1": 40})
        data = pantry.last_pantry()
        for navn in ("Første", "Andre"):
            data["items"].append(pantry.opprett_egendefinert_pantry_item(
                ingredient_type="humle", navn=navn, quantity=1.0, unit="g",
                storage_location="Kjeller", pantry=data,
            ))
        pantry.lagre_pantry(data)
        # Egne filnavn med ulike sekunder: nedtrekkslisten viser bare sekunder.
        for tidsstempel in ("20260101_100000", "20260102_100000"):
            with open(pantry._pantry_fil() + ".backup_" + tidsstempel, "w", encoding="utf-8") as f:
                json.dump(data, f)
        self.id1, self.id2 = [i["pantry_item_id"] for i in data["items"]]
        self.at = AppTest.from_function(_pantry_script, default_timeout=60)
        self._kjor()

    def _kryss_av(self, nokkel):
        self.at.checkbox(key=nokkel).set_value(True)
        self._kjor()
        self.assertTrue(self.at.checkbox(key=nokkel).value)

    def test_bekreftelser_overlever_ikke_fanebytte(self):
        for nokkel in ("pantry_backup_bekreft", "pantry_migrer_bekreft"):
            self._kryss_av(nokkel)
            self._fanebytte()
            self.assertFalse(self.at.checkbox(key=nokkel).value, nokkel)

    def test_bekreftelser_nullstilles_nar_lageret_endres(self):
        for nokkel in ("pantry_backup_bekreft", "pantry_migrer_bekreft"):
            self._kryss_av(nokkel)
            data = pantry.last_pantry()
            data["items"][0]["quantity"] += 1.0
            pantry.lagre_pantry(data)
            self._kjor()
            self.assertFalse(self.at.checkbox(key=nokkel).value, nokkel)

    def test_backupbekreftelse_nullstilles_ved_nytt_valg(self):
        self._kryss_av("pantry_backup_bekreft")
        valg = self.at.selectbox(key="pantry_backup_valgt")
        valg.select_index(1)
        self._kjor()
        self.assertFalse(self.at.checkbox(key="pantry_backup_bekreft").value)

    def _sted(self, item_id):
        return self.at.text_input(key=f"pantry_sted_{item_id}")

    def _rediger(self, item_id):
        self.at.button(key=f"pantry_rediger_{item_id}").click()
        self._kjor()

    def test_ulagret_redigering_overlever_fanebytte(self):
        self._rediger(self.id1)
        self._sted(self.id1).set_value("Loft")
        self._kjor()
        self._fanebytte()
        self.assertEqual(self._sted(self.id1).value, "Loft")

    def test_avsluttet_redigering_gjenbruker_ikke_gamle_verdier(self):
        for avslutt in (f"pantry_lukk_rediger_{self.id1}", f"pantry_rediger_{self.id2}"):
            self._rediger(self.id1)
            self._sted(self.id1).set_value("Loft")
            self._kjor()
            self.at.button(key=avslutt).click()
            self._kjor()
            self._rediger(self.id1)
            self.assertEqual(self._sted(self.id1).value, "Kjeller", avslutt)


class TestReview(_Basis):
    def setUp(self):
        mappe = self._tmp()

        def skriv(navn, innhold):
            sti = os.path.join(mappe, navn)
            with open(sti, "w", encoding="utf-8") as f:
                json.dump(innhold, f)
            return sti

        master = skriv("master.json", {k: {"display_name": k} for k in ("Aaa", "Bbb", "Ccc")})
        ventende = skriv("unmatched.json", [
            {"navn": "Malt X", "butikk": "Butikk 1", "pris": 1},
            {"navn": "Malt X", "butikk": "Butikk 2", "pris": 2},
        ])
        tom = skriv("tom.json", [])
        self._patch("ui.review_panel.MASTER_PATHS", {"malt": master, "humle": master, "gjaer": master})
        self._patch("ui.review_panel.UNMATCHED_PATHS", {"malt": ventende, "humle": tom, "gjaer": tom})
        self.at = AppTest.from_function(_review_script, default_timeout=60)
        self._kjor()

    def _forste(self, liste, prefiks):
        return next(w for w in liste if w.key.startswith(prefiks))

    def test_valg_folger_ikke_med_til_neste_ravare(self):
        self._forste(self.at.selectbox, "sel_malt_0").set_value("Ccc")
        self._forste(self.at.text_input, "ny_malt_0_").set_value("Endret navn")
        self._kjor()
        self.at.button(key="avvis_malt_0").click()
        self._kjor()
        self._kjor()
        self.assertEqual(self._forste(self.at.selectbox, "sel_malt_0").value, "Aaa")
        self.assertEqual(self._forste(self.at.text_input, "ny_malt_0_").value, "Malt X")


if __name__ == "__main__":
    unittest.main()
