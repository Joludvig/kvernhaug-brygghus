"""
Regresjonstester (Heimdall AP1b, T15): en bevisst redigering av en
standardprofil i ui/process_panel.py skal aldri forkastes stille.

normaliser_prosessprofil() holder (bevisst) kjente standardprofiler
kanoniske. Panelet må derfor forfremme til Egendefinert ved ENHVER
strukturell redigering, og forfremmelsen må beholde dekoksjon/dobbelmesk.

Alle filer skrives til en midlertidig KVERNHAUG_RECIPES_DIR.
"""
import json
import logging
import os
import tempfile
import unittest
from unittest import mock

logging.getLogger("streamlit").setLevel(logging.ERROR)

from streamlit.testing.v1 import AppTest

from modules import kbhbrew_storage, recipe_storage
from modules.brewday_calc import lag_brewday_plan
from modules.equipment import last_equipment
from modules.kbh_contract import recipe_to_kbhrecipe_payload
from modules.process_profiles import (
    hent_standardprofil, normaliser_prosessprofil, sjekk_utstyrsbegrensninger,
)
from modules.recipe import bygg_recipe_object

_APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_process_panel_app.py")

_MALT = [{"id": "weyermann_munich_1", "mengde": 5.0}]
_HUMLE = [{"id": "tettnang", "gram": 30, "tid": 60}]


def _ny_at(profil_id):
    at = AppTest.from_file(_APP, default_timeout=30)
    at.run()
    at.selectbox(key="valgt_prosess_id").select(profil_id).run()
    return at


def _steg_key(at, felt, indeks):
    rev = at.session_state["_process_widget_revision"]
    nokkel = f"mash_{felt}_{rev}_{indeks}"
    # Kommentarfeltet bærer i tillegg språket i nøkkelen (#548).
    return f"{nokkel}_no" if felt == "comment" else nokkel


_APP_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")


def _aktiv(at):
    return at.session_state["aktiv_prosessprofil"]


def _rediger_koketid(at):
    at.number_input(key="prosess_boil_minutes_input").set_value(90).run()


def _rediger_skylling(at):
    at.selectbox(key="prosess_sparge_method_input").select("no_sparge").run()


def _rediger_kommentar(at):
    at.text_input(key=_steg_key(at, "comment", 0)).input("Min egen kommentar").run()


def _sjekk_koketid(test, profil):
    test.assertEqual(profil["boil_minutes"], 90)


def _sjekk_skylling(test, profil):
    test.assertEqual(profil["sparge_method"], "no_sparge")


def _sjekk_kommentar(test, profil):
    test.assertEqual(profil["mash_steps"][0]["kommentar"], "Min egen kommentar")


_REDIGERINGER = {
    "koketid": (_rediger_koketid, _sjekk_koketid),
    "skyllemetode": (_rediger_skylling, _sjekk_skylling),
    "kommentar": (_rediger_kommentar, _sjekk_kommentar),
}


def _sjekk_overlever(test, at, sjekker):
    """Verdiene skal stå etter en ubeslektet rerun OG etter normalisering
    (det brewday_panel/water_panel/sidebar gjør med profilen)."""
    at.checkbox(key="prosess_historisk_autentisitet").set_value(True).run()
    test.assertFalse(at.exception)
    for profil in (_aktiv(at), normaliser_prosessprofil(_aktiv(at))):
        test.assertEqual(profil["process_id"], "egendefinert")
        for sjekk in sjekker:
            sjekk(test, profil)


class TestRedigeringAvStandardprofilBevares(unittest.TestCase):

    def test_hver_redigering_for_seg(self):
        for profil_id in ("enkel_infusjon", "hochkurz", "enkel_dekoksjon", "reiterated_mash"):
            for navn, (rediger, sjekk) in _REDIGERINGER.items():
                with self.subTest(profil=profil_id, redigering=navn):
                    at = _ny_at(profil_id)
                    rediger(at)
                    _sjekk_overlever(self, at, [sjekk])

    def test_alle_tre_samlet(self):
        at = _ny_at("hochkurz")
        for rediger, _ in _REDIGERINGER.values():
            rediger(at)
        _sjekk_overlever(self, at, [sjekk for _, sjekk in _REDIGERINGER.values()])
        self.assertEqual(
            [(s["temperatur"], s["varighet"]) for s in _aktiv(at)["mash_steps"]],
            [(63.0, 40), (70.0, 30), (77.0, 10)],
        )

    def test_temperatur_varighet_og_stegtype_forfremmer_fortsatt(self):
        redigeringer = {
            "temperatur": lambda at: at.number_input(key=_steg_key(at, "temp", 0)).set_value(61.0).run(),
            "varighet": lambda at: at.number_input(key=_steg_key(at, "time", 0)).set_value(45).run(),
            "stegtype": lambda at: at.selectbox(key=_steg_key(at, "type", 0)).select("mashout").run(),
        }
        for navn, rediger in redigeringer.items():
            with self.subTest(redigering=navn):
                at = _ny_at("hochkurz")
                rediger(at)
                self.assertEqual(_aktiv(at)["process_id"], "egendefinert")

    def test_uten_redigering_forblir_standardprofilen_kanonisk(self):
        for profil_id in ("enkel_infusjon", "hochkurz", "enkel_dekoksjon", "reiterated_mash"):
            with self.subTest(profil=profil_id):
                at = _ny_at(profil_id)
                at.checkbox(key="prosess_historisk_autentisitet").set_value(True).run()
                at.text_area(key="prosess_brukernotater_input").input("Bare et notat").run()
                self.assertEqual(at.session_state["valgt_prosess_id"], profil_id)
                forventet = hent_standardprofil(profil_id)
                forventet["brukernotater"] = "Bare et notat"
                self.assertEqual(normaliser_prosessprofil(_aktiv(at)), forventet)


class TestDekoksjonOgDobbelmeskBeholdes(unittest.TestCase):

    def test_dekoksjon_beholdes_ved_redigert_koketid(self):
        at = _ny_at("enkel_dekoksjon")
        kanonisk = hent_standardprofil("enkel_dekoksjon")["decoction_steps"]
        _rediger_koketid(at)
        self.assertEqual(_aktiv(at)["decoction_steps"], kanonisk)

    def test_redigert_dekoksjonstemperatur_bevares(self):
        at = _ny_at("enkel_dekoksjon")
        at.number_input(key="prosess_dek_til_input").set_value(72.0).run()
        _sjekk_overlever(self, at, [])
        self.assertEqual(_aktiv(at)["decoction_steps"][0]["til_temp_c"], 72.0)
        # Editoren skal fortsatt være tilgjengelig etter forfremmelsen.
        at.number_input(key="prosess_dek_koketid_input").set_value(15).run()
        self.assertEqual(_aktiv(at)["decoction_steps"][0]["koketid_min"], 15)
        self.assertEqual(_aktiv(at)["decoction_steps"][0]["til_temp_c"], 72.0)

    def test_dobbelmesk_beholdes_og_andel_bevares(self):
        at = _ny_at("reiterated_mash")
        _rediger_koketid(at)
        self.assertEqual(_aktiv(at)["reiterated_mash"], {"mesk_1_andel": 0.5})
        at.slider(key="prosess_mesk1_andel_input").set_value(0.6).run()
        self.assertAlmostEqual(_aktiv(at)["reiterated_mash"]["mesk_1_andel"], 0.6)

    def test_redigert_andel_alene_forfremmer(self):
        at = _ny_at("reiterated_mash")
        at.slider(key="prosess_mesk1_andel_input").set_value(0.6).run()
        _sjekk_overlever(self, at, [])
        self.assertAlmostEqual(_aktiv(at)["reiterated_mash"]["mesk_1_andel"], 0.6)

    def test_lagret_egendefinert_med_dekoksjon_mister_den_ikke_ved_lasting(self):
        lagret = hent_standardprofil("enkel_dekoksjon")
        lagret["process_id"] = "egendefinert"
        at = _ny_at("enkel_infusjon")
        at.session_state["aktiv_prosessprofil"] = lagret
        at.session_state["_last_loaded_recipe"] = "Lagret med dekoksjon"
        at.run()
        self.assertEqual(_aktiv(at)["decoction_steps"], lagret["decoction_steps"])

    def test_bytte_til_tom_egendefinert_arver_ikke_dekoksjon(self):
        at = _ny_at("enkel_dekoksjon")
        at.selectbox(key="valgt_prosess_id").select("egendefinert").run()
        self.assertIsNone(_aktiv(at)["decoction_steps"])
        self.assertIsNone(_aktiv(at)["reiterated_mash"])

    def test_utstyrsvarsel_for_dobbelmesk_folger_data_ikke_profil_id(self):
        profil = hent_standardprofil("reiterated_mash")
        eq = dict(last_equipment(), kettle_capacity_l=5.0)
        varsler = sjekk_utstyrsbegrensninger(profil, 6.0, eq)
        profil["process_id"] = "egendefinert"
        self.assertEqual(sjekk_utstyrsbegrensninger(profil, 6.0, eq), varsler)


class TestGyldigeProfildataForkastesIkke(unittest.TestCase):
    """Datakontrakten begrenser ikke antall dekoksjonstrinn, og
    "egendefinert" importeres uendret. Panelet må derfor bevare det det
    ikke selv redigerer."""

    def _last(self, profil, navn="Lastet oppskrift"):
        at = _ny_at("enkel_infusjon")
        at.session_state["aktiv_prosessprofil"] = profil
        at.session_state["_last_loaded_recipe"] = navn
        at.run()
        self.assertFalse(at.exception)
        return at

    def _profil_med_to_trinn(self):
        profil = hent_standardprofil("enkel_dekoksjon")
        profil["process_id"] = "egendefinert"
        profil["navn"] = "Min dobbeltdekoksjon"
        profil["beskrivelse"] = "Egen beskrivelse"
        profil["ukjent_felt"] = {"a": 1}
        forste = profil["decoction_steps"][0]
        forste["ekstra_nokkel"] = "bevares"
        profil["decoction_steps"].append(
            {"uttak_liter": 6.0, "fra_temp_c": 70, "til_temp_c": 76,
             "koketid_min": 10, "kommentar": "Andre uttak"})
        return profil

    def test_flere_dekoksjonstrinn_og_ukjente_felt_bevares(self):
        profil = self._profil_med_to_trinn()
        at = self._last(json.loads(json.dumps(profil)))
        for felt in ("navn", "beskrivelse", "ukjent_felt", "decoction_steps"):
            with self.subTest(felt=felt):
                self.assertEqual(_aktiv(at).get(felt), profil[felt])

    def test_redigering_av_forste_trinn_beholder_resten(self):
        profil = self._profil_med_to_trinn()
        at = self._last(json.loads(json.dumps(profil)))
        at.number_input(key="prosess_dek_til_input").set_value(72.0).run()
        trinn = _aktiv(at)["decoction_steps"]
        self.assertEqual(trinn[0]["til_temp_c"], 72.0)
        self.assertEqual(trinn[0]["ekstra_nokkel"], "bevares")
        self.assertEqual(trinn[1:], profil["decoction_steps"][1:])

    def test_forfremmet_navn_overlever_lasting(self):
        at = _ny_at("hochkurz")
        _rediger_koketid(at)
        lagret = json.loads(json.dumps(_aktiv(at)))
        self.assertEqual(self._last(lagret).session_state["aktiv_prosessprofil"]["navn"], lagret["navn"])


class TestLagreOgGjenaapneIEkteApp(unittest.TestCase):
    """Rediger -> trykk lagreknappen -> ny sesjon -> last oppskriften."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        miljo = mock.patch.dict(os.environ, {"KVERNHAUG_RECIPES_DIR": tmp.name})
        miljo.start()
        self.addCleanup(miljo.stop)
        recipe_storage.lagre_oppskrift(bygg_recipe_object(
            "Syntetisk lagring", 20.0, 0.75, _MALT, [], "safale_us_05",
            1.050, 1.012, 5.0, 20, 8, {},
        ))

    def _aapne(self):
        at = AppTest.from_file(_APP_PY, default_timeout=60)
        at.run()
        at.sidebar.selectbox(key="sidebar_recipe_selector").select("Syntetisk lagring").run()
        self.assertFalse(at.exception)
        return at

    def _lagre_og_gjenaapne(self, at):
        at.button(key="lagre_endringer_btn").click().run()
        self.assertFalse(at.exception)
        lagret = recipe_storage.hent_alle_oppskrifter()["Syntetisk lagring"]["process_profile"]
        ny = self._aapne()
        self.assertEqual(_aktiv(ny), lagret)
        return ny

    def test_redigert_dekoksjon(self):
        at = self._aapne()
        at.selectbox(key="valgt_prosess_id").select("enkel_dekoksjon").run()
        at.number_input(key="prosess_dek_til_input").set_value(72.0).run()
        at.number_input(key="prosess_dek_koketid_input").set_value(15).run()
        ny = self._lagre_og_gjenaapne(at)
        self.assertEqual(ny.number_input(key="prosess_dek_til_input").value, 72.0)
        self.assertEqual(ny.number_input(key="prosess_dek_koketid_input").value, 15)

    def test_redigert_dobbelmesk(self):
        at = self._aapne()
        at.selectbox(key="valgt_prosess_id").select("reiterated_mash").run()
        at.slider(key="prosess_mesk1_andel_input").set_value(0.6).run()
        ny = self._lagre_og_gjenaapne(at)
        self.assertAlmostEqual(ny.slider(key="prosess_mesk1_andel_input").value, 0.6)

    def test_skyllemetode_paavirker_vannberegningen(self):
        at = self._aapne()
        at.selectbox(key="valgt_prosess_id").select("hochkurz").run()

        def vann():
            return lag_brewday_plan(
                _MALT, [], "safale_us_05", {}, 1.050, 20.0, {},
                process_profile=normaliser_prosessprofil(_aktiv(at)),
            )["vann"]

        def skjermtekst():
            return " ".join([c.value for c in at.caption] + [str(m.value) for m in at.metric]
                            + [m.value for m in at.markdown])

        foer = vann()
        _rediger_skylling(at)
        etter = vann()
        self.assertGreater(foer["sparge_vann_l"], 0)
        self.assertEqual(etter["sparge_vann_l"], 0.0)
        self.assertGreater(etter["mash_vann_l"], foer["mash_vann_l"])
        self.assertIn(f"{etter['mash_vann_l']:.1f}", skjermtekst())
        ny = self._lagre_og_gjenaapne(at)
        self.assertEqual(_aktiv(ny)["sparge_method"], "no_sparge")


class TestSpraakVedForfremmelse(unittest.TestCase):
    """Lagrede kommentarer er norske og skal aldri endres av språkvalget."""

    def _engelsk(self):
        at = AppTest.from_file(_APP)
        at.session_state["sprak"] = "en"
        at.run()
        at.selectbox(key="valgt_prosess_id").select("hochkurz").run()
        return at

    def test_engelsk_visning_alene_forfremmer_ikke(self):
        at = self._engelsk()
        at.run()
        self.assertEqual(_aktiv(at)["process_id"], "hochkurz")
        self.assertEqual(_aktiv(at)["mash_steps"], hent_standardprofil("hochkurz")["mash_steps"])

    def test_lagrede_kommentarer_er_uendret_etter_forfremmelse(self):
        at = self._engelsk()
        _rediger_koketid(at)
        self.assertEqual(_aktiv(at)["process_id"], "egendefinert")
        self.assertEqual(_aktiv(at)["mash_steps"], hent_standardprofil("hochkurz")["mash_steps"])


class TestRedigeringIEkteApp(unittest.TestCase):
    """app.py: brewday_panel normaliserer profilen ETTER prosesspanelet i
    samme kjøring — det var der redigeringen tidligere forsvant."""

    def test_koketid_og_skylling_overlever_brewday_panel(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"KVERNHAUG_RECIPES_DIR": tmp}):
            at = AppTest.from_file(_APP_PY, default_timeout=60)
            at.run()
            at.selectbox(key="valgt_prosess_id").select("hochkurz").run()
            _rediger_koketid(at)
            _rediger_skylling(at)
            at.run()
            self.assertFalse(at.exception)
            for _, sjekk in (_REDIGERINGER["koketid"], _REDIGERINGER["skyllemetode"]):
                sjekk(self, _aktiv(at))
            self.assertEqual(_aktiv(at)["process_id"], "egendefinert")


class TestRedigeringNaarPlanOgLagring(unittest.TestCase):
    """Fra panelet til bryggedagsplan, lagret oppskrift og frosset .kbhbrew."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        miljo = mock.patch.dict(os.environ, {"KVERNHAUG_RECIPES_DIR": tmp.name})
        miljo.start()
        self.addCleanup(miljo.stop)
        self.mappe = tmp.name

    def test_redigeringer_overlever_hele_kjeden(self):
        at = _ny_at("hochkurz")
        for rediger, _ in _REDIGERINGER.values():
            rediger(at)
        # Samme steg som ui/brewday_panel.py gjør før planen lages.
        profil = normaliser_prosessprofil(_aktiv(at))

        plan = lag_brewday_plan(
            _MALT, _HUMLE, "saflager_w3470", {}, 1.050, 23.0, {}, process_profile=profil,
        )
        self.assertEqual(plan["koketid_min"], 90)
        self.assertEqual(plan["maskeplan"][0]["label"], "Min egen kommentar")

        oppskrift = bygg_recipe_object(
            "Syntetisk T15", 23.0, 0.75, _MALT, _HUMLE, "saflager_w3470",
            1.050, 1.012, 5.0, 22, 12, {}, process_profile=profil,
        )
        filnavn = recipe_storage.lagre_oppskrift(oppskrift)
        with open(os.path.join(self.mappe, filnavn), encoding="utf-8") as f:
            lagret = json.load(f)["process_profile"]

        brew = kbhbrew_storage.opprett_og_lagre_ny_brew(
            oppskrift, {}, {}, {}, last_equipment(), {"og": 1.050},
        )
        frosset = kbhbrew_storage.hent_brew(brew["brewId"])["snapshot"]["recipe"]["prosess"]

        for navn, kandidat in (
            ("lagret oppskrift", normaliser_prosessprofil(lagret)),
            ("kbhrecipe", recipe_to_kbhrecipe_payload(oppskrift)["prosess"]),
            ("frosset kbhbrew", frosset),
        ):
            with self.subTest(ledd=navn):
                for _, sjekk in _REDIGERINGER.values():
                    sjekk(self, kandidat)


if __name__ == "__main__":
    unittest.main()
