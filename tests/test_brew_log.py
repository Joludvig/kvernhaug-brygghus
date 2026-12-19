"""Bryggeloggen (Heimdall AP1c-I2). Kun syntetiske data, alltid i en
midlertidig KVERNHAUG_RECIPES_DIR."""
import json
import multiprocessing
import os
import tempfile
import unittest
from unittest import mock

from modules import brew_log, kbhbrew_storage
from modules.equipment import last_equipment
from modules.recipe import bygg_recipe_object

ORIGIN = "brew-00000000-0000-4000-8000-000000000001"


def _csv(*rader):
    linjer = ["tidspunkt,metrikk,verdi,enhet"]
    for rad in rader:
        tid, verdi, *rest = rad
        metrikk, enhet = (rest + ["temperature", "C"][len(rest):])[:2]
        linjer.append(f"{tid},{metrikk},{verdi},{enhet}")
    return ("\n".join(linjer) + "\n").encode("utf-8")


def _t(klokke):
    return f"2030-01-05T{klokke}:00Z"


KJELE = _csv(
    (_t("09:00"), 65.8), (_t("09:01"), 66.0), (_t("09:02"), 66.1), (_t("09:03"), 66.0),
    (_t("09:04"), 66.0), (_t("09:05"), 65.9), (_t("09:20"), 64.9),
    (_t("09:00"), 66.0, "setpoint"),
)
TERMOMETER = _csv((_t("09:00"), 65.2))
OVERLAPP = _csv((_t("09:01"), 66.02), (_t("09:02"), 67.4), (_t("09:06"), 65.9))


def _lag_brygg(mappe, origin=ORIGIN):
    """Et ekte lagret .kbhbrew-brygg med kjent originBrewId."""
    brew = kbhbrew_storage.opprett_og_lagre_ny_brew(
        bygg_recipe_object(
            "Syntetisk logg", 20.0, 0.75, [{"id": "weyermann_munich_1", "mengde": 5.0}], [],
            "safale_us_05", 1.050, 1.012, 5.0, 20, 8, {},
        ), {}, {}, {}, last_equipment(), {"og": 1.050},
    )
    sti = os.path.join(mappe, "_kbhbrew", f"{brew['brewId']}.json")
    brew["originBrewId"] = origin
    with open(sti, "w", encoding="utf-8") as f:
        json.dump(brew, f)
    return sti


class _MedMappe(unittest.TestCase):

    def setUp(self):
        self.mappe = self._ny_mappe()
        self.brew_sti = _lag_brygg(self.mappe)

    def _ny_mappe(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        miljo = mock.patch.dict(os.environ, {"KVERNHAUG_RECIPES_DIR": tmp.name})
        miljo.start()
        self.addCleanup(miljo.stop)
        return tmp.name

    def segmenter(self):
        segmenter, feil = brew_log.les_logg(ORIGIN)
        self.assertEqual(feil, [])
        return segmenter

    def logg(self):
        return brew_log.sammenstill(self.segmenter())

    def punkt(self, klokke, kilde="kjele", metrikk="temperature"):
        (p,) = [p for p in self.logg()["points"] if p["t"] == _t(klokke)
                and p["sourceId"] == kilde and p["metric"] == metrikk]
        return p

    def filer(self):
        ut = []
        for rot, _, filer in os.walk(os.path.join(self.mappe, "_kbhbrew_logg")):
            ut += [os.path.join(rot, f) for f in filer]
        return sorted(ut)


class TestSyntetiskEksempel(_MedMappe):

    def test_to_kilder_overlapp_konflikt_og_gap(self):
        brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        self.assertEqual([g["seconds"] for g in self.logg()["possibleGaps"]], [900.0])

        brew_log.importer_csv(ORIGIN, TERMOMETER, "handtermometer")
        brew_log.importer_csv(ORIGIN, OVERLAPP, "kjele")
        logg = self.logg()

        self.assertEqual(len(logg["points"]), 10)
        self.assertEqual(self.punkt("09:00")["value"], 65.8)
        self.assertEqual(self.punkt("09:00", "handtermometer")["value"], 65.2)
        self.assertEqual(self.punkt("09:00")["conflicts"], [])
        self.assertEqual(self.punkt("09:00", metrikk="setpoint")["value"], 66.0)
        self.assertEqual(self.punkt("09:01")["conflicts"], [])
        self.assertEqual(self.punkt("09:02")["value"], 66.1)
        self.assertEqual([c["value"] for c in self.punkt("09:02")["conflicts"]], [67.4])
        self.assertEqual([(g["from"], g["to"], g["seconds"]) for g in logg["possibleGaps"]],
                         [(_t("09:06"), _t("09:20"), 840.0)])
        # Ingenting er deduplisert bort i selve segmentene.
        self.assertEqual(sum(len(s["samples"]) for s in self.segmenter()), 12)

    def test_sammenstillingen_er_uavhengig_av_leserekkefolgen(self):
        brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        brew_log.importer_csv(ORIGIN, OVERLAPP, "kjele")
        segmenter = self.segmenter()
        self.assertEqual(brew_log.sammenstill(segmenter),
                         brew_log.sammenstill(segmenter[::-1]))

    def test_samme_fil_to_ganger_endrer_ingenting(self):
        forste = brew_log.importer_csv(ORIGIN, KJELE, "kjele", "a.csv")
        foer = {sti: open(sti, "rb").read() for sti in self.filer()}
        andre = brew_log.importer_csv(ORIGIN, KJELE, "kjele", "kopi av a.csv")
        self.assertEqual((forste["status"], andre["status"]), ("written", "identical"))
        self.assertEqual({sti: open(sti, "rb").read() for sti in self.filer()}, foer)

    def test_celsius_og_fahrenheit_gir_ingen_konflikt(self):
        brew_log.importer_csv(ORIGIN, _csv((_t("09:00"), 65.56)), "kjele")
        brew_log.importer_csv(ORIGIN, _csv((_t("09:00"), 150, "temperature", "F")), "kjele")
        self.assertEqual(len(self.logg()["points"]), 1)
        self.assertEqual(self.punkt("09:00")["conflicts"], [])

    def test_tomme_verdier_telles_og_usannsynlige_merkes(self):
        svar = brew_log.importer_csv(
            ORIGIN, _csv((_t("09:00"), ""), (_t("09:01"), 250)), "kjele")
        self.assertEqual((svar["samples"], svar["skippedEmpty"]), (1, 1))
        self.assertEqual(self.logg()["skippedEmpty"], 1)
        self.assertTrue(self.punkt("09:01")["outsideRange"])

    def test_faa_maalinger_gir_ingen_gapvurdering(self):
        brew_log.importer_csv(ORIGIN, _csv((_t("09:00"), 60), (_t("12:00"), 61)), "kjele")
        self.assertEqual(self.logg()["possibleGaps"], [])


class TestTid(_MedMappe):

    def _tider(self, *tider, tidssone=None):
        brew_log.importer_csv(ORIGIN, _csv(*[(t, 60) for t in tider]), "kjele",
                              tidssone=tidssone)
        return [p["t"] for p in self.logg()["points"]]

    def test_utc_med_bevart_opplosning(self):
        self.assertEqual(
            self._tider("2030-01-05T10:00:00.250+01:00", "2030-01-05T09:00:00.750Z"),
            ["2030-01-05T09:00:00.250000Z", "2030-01-05T09:00:00.750000Z"])

    def test_lokal_tid_med_valgt_tidssone(self):
        self.assertEqual(self._tider("2030-07-05 11:00", tidssone="Europe/Oslo"),
                         ["2030-07-05T09:00:00Z"])

    def test_tvetydig_ikke_eksisterende_og_naiv_tid_avvises(self):
        for tid, sone in (("2030-10-27T02:30:00", "Europe/Oslo"),
                          ("2030-03-31T02:30:00", "Europe/Oslo"),
                          ("2030-01-05T09:00:00", None),
                          ("2030-01-05T09:00:00.1234567Z", None),
                          ("2030-01-05", "Europe/Oslo")):
            with self.subTest(tid=tid), self.assertRaises(brew_log.UgyldigBrygglogg):
                self._tider(tid, tidssone=sone)
        self.assertEqual(self.filer(), [])

    def test_faktisk_start_krever_hendelse(self):
        brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        self.assertEqual(self.logg()["steps"], {})
        brew_log.registrer_hendelse(ORIGIN, "step_start", _t("09:02"), plan_steg=0)
        self.assertEqual(self.logg()["steps"], {0: {"start": [_t("09:02")], "end": []}})
        brew_log.registrer_hendelse(ORIGIN, "step_start", "2030-01-05T10:03", plan_steg=0,
                                    tidssone="Europe/Oslo")
        self.assertEqual(self.logg()["steps"][0]["start"], [_t("09:02"), _t("09:03")])
        with self.assertRaises(brew_log.UgyldigBrygglogg):
            brew_log.registrer_hendelse(ORIGIN, "step_end", _t("09:30"))


class TestUgyldigInndata(_MedMappe):

    def test_en_ugyldig_linje_avviser_hele_filen(self):
        god = (_t("09:00"), 60)
        for daarlig in ((_t("09:01"), "nan"), (_t("09:01"), "inf"), (_t("09:01"), "-inf"),
                        (_t("09:01"), "1e999"), (_t("09:01"), "1_000"), (_t("09:01"), "x"),
                        (_t("09:01"), 60, "gravity"), (_t("09:01"), 60, "temperature", "K"),
                        ("i går", 60)):
            with self.subTest(rad=daarlig):
                with self.assertRaisesRegex(brew_log.UgyldigBrygglogg, "linje 3"):
                    brew_log.importer_csv(ORIGIN, _csv(god, daarlig), "kjele")
        for data in (b"", b"a,b,c,d\n", b"\xff\xfe", _csv(god) + b'"uavsluttet'):
            with self.subTest(data=data), self.assertRaises(brew_log.UgyldigBrygglogg):
                brew_log.importer_csv(ORIGIN, data, "kjele")
        self.assertEqual(self.filer(), [])

    def test_ugyldig_sourceid_og_ukjent_brygg(self):
        for kilde in ("", "Kjele", "../x", "a" * 33, "kjele\n", None):
            with self.subTest(kilde=kilde), self.assertRaises(brew_log.UgyldigBrygglogg):
                brew_log.importer_csv(ORIGIN, KJELE, kilde)
        with self.assertRaisesRegex(brew_log.UgyldigBrygglogg, "kbhbrew"):
            brew_log.importer_csv("brew-finnes-ikke", KJELE, "kjele")
        self.assertEqual(self.filer(), [])

    def test_originbrewid_kan_ikke_styre_filstien(self):
        for origin in ("../../ute", "a/b", "a\\b", "..", "C:\\ute"):
            with self.subTest(origin=origin):
                _lag_brygg(self.mappe, origin)
                brew_log.importer_csv(origin, TERMOMETER, "kjele")
        rot = os.path.join(self.mappe, "_kbhbrew_logg")
        for sti in self.filer():
            self.assertEqual(os.path.dirname(os.path.dirname(sti)), rot)
        self.assertEqual(len(self.filer()), 5)
        self.assertEqual(sorted(os.listdir(self.mappe)), ["_kbhbrew", "_kbhbrew_logg"])

    def test_ugyldig_segmentid_i_importfil_skriver_ingenting(self):
        brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")
        fil = json.loads(brew_log.eksporter_logg(ORIGIN))
        god = fil["segments"][0]
        self._ny_mappe()
        _lag_brygg(os.environ["KVERNHAUG_RECIPES_DIR"])
        for segment_id in ("../../ute", "imp-" + "0" * 31 + "/", god["segmentId"] + "\n",
                           "imp-" + "A" * 32, "ev-" + "0" * 32, 7):
            with self.subTest(segment_id=segment_id):
                fil["segments"] = [god, dict(god, segmentId=segment_id)]
                with self.assertRaises(brew_log.UgyldigBrygglogg):
                    brew_log.importer_logg(json.dumps(fil), ORIGIN)
                self.assertEqual(brew_log.les_logg(ORIGIN), ([], []))

    def test_ugyldige_tall_i_importfil(self):
        brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")
        tekst = brew_log.eksporter_logg(ORIGIN)
        for tall in ("NaN", "Infinity", "-Infinity", "1e999", "true", '"65"'):
            with self.subTest(tall=tall), self.assertRaises(brew_log.UgyldigBrygglogg):
                brew_log.importer_logg(tekst.replace("65.2", tall), ORIGIN)

    def test_skadet_segment_rapporteres_og_overskrives_ikke(self):
        brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")
        (sti,) = self.filer()
        with open(sti, "w", encoding="utf-8") as f:
            f.write("{halv")
        segmenter, feil = brew_log.les_logg(ORIGIN)
        self.assertEqual((segmenter, len(feil)), ([], 1))
        self.assertEqual(brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")["status"],
                         "conflict")
        with open(sti, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{halv")
        with self.assertRaises(brew_log.UgyldigBrygglogg):
            brew_log.eksporter_logg(ORIGIN)


class TestEksportOgGjenimport(_MedMappe):

    def _fyll(self):
        brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        brew_log.importer_csv(ORIGIN, OVERLAPP, "kjele")
        brew_log.registrer_hendelse(ORIGIN, "note", _t("09:10"), tekst="Rørte om")

    def test_rundtur_er_identisk_og_bevarer_ukjente_felt(self):
        self._fyll()
        fil = json.loads(brew_log.eksporter_logg(ORIGIN))
        fil["segments"][0]["nyttFelt"] = {"æ": [1]}
        foer = brew_log.sammenstill(fil["segments"])
        self._ny_mappe()
        _lag_brygg(os.environ["KVERNHAUG_RECIPES_DIR"])

        svar = brew_log.importer_logg(json.dumps(fil), ORIGIN)

        self.assertEqual((svar["written"], svar["identical"], svar["conflicts"]), (3, 0, []))
        self.assertEqual(json.loads(brew_log.eksporter_logg(ORIGIN))["segments"],
                         fil["segments"])
        self.assertEqual(self.logg(), foer)

    def test_avbrutt_gjenimport_kan_kjores_paa_nytt(self):
        self._fyll()
        tekst = brew_log.eksporter_logg(ORIGIN)
        fasit = self.logg()
        self._ny_mappe()
        _lag_brygg(os.environ["KVERNHAUG_RECIPES_DIR"])
        ekte = brew_log._publiser_uten_overskriving
        kall = []

        def avbrytes(tmp_sti, sti):
            kall.append(sti)
            if len(kall) == 2:
                raise KeyboardInterrupt
            ekte(tmp_sti, sti)

        with mock.patch.object(brew_log, "_publiser_uten_overskriving", avbrytes), \
                self.assertRaises(KeyboardInterrupt):
            brew_log.importer_logg(tekst, ORIGIN)
        self.assertEqual(len(self.segmenter()), 1)

        svar = brew_log.importer_logg(tekst, ORIGIN)

        self.assertEqual((svar["written"], svar["identical"]), (2, 1))
        self.assertEqual(self.logg(), fasit)

    def test_ulikt_innhold_med_samme_id_meldes(self):
        self._fyll()
        fil = json.loads(brew_log.eksporter_logg(ORIGIN))
        hendelse = next(s for s in fil["segments"] if s["kind"] == "event")
        hendelse["text"] = "Noe annet"
        svar = brew_log.importer_logg(json.dumps(fil), ORIGIN)
        self.assertEqual(svar["conflicts"], [hendelse["segmentId"]])
        self.assertEqual(self.logg()["events"][0]["text"], "Rørte om")

    def test_demo_mode_skriver_ingenting(self):
        self._fyll()
        tekst = brew_log.eksporter_logg(ORIGIN)
        self._ny_mappe()
        _lag_brygg(os.environ["KVERNHAUG_RECIPES_DIR"])
        self.mappe = os.environ["KVERNHAUG_RECIPES_DIR"]
        with mock.patch.object(brew_log, "DEMO_MODE", True):
            self.assertIsNone(brew_log.importer_csv(ORIGIN, KJELE, "kjele")["status"])
            self.assertIsNone(brew_log.registrer_hendelse(ORIGIN, "note", _t("09:00")))
            self.assertTrue(brew_log.importer_logg(tekst, ORIGIN)["demo_mode"])
        self.assertFalse(os.path.exists(os.path.join(self.mappe, "_kbhbrew_logg")))

    def test_kbhbrew_er_byte_identisk(self):
        with open(self.brew_sti, "rb") as f:
            foer = f.read()
        self._fyll()
        brew_log.importer_logg(brew_log.eksporter_logg(ORIGIN), ORIGIN)
        self.logg()
        with open(self.brew_sti, "rb") as f:
            self.assertEqual(f.read(), foer)


class TestSegmentmetadata(_MedMappe):

    def test_ugyldige_segmenter_avvises_foer_skriving(self):
        brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")
        brew_log.registrer_hendelse(ORIGIN, "note", _t("09:10"))
        fil = json.loads(brew_log.eksporter_logg(ORIGIN))
        segment = {s["kind"]: s for s in fil["segments"]}
        self.mappe = self._ny_mappe()
        _lag_brygg(self.mappe)
        mangler = object()
        ugyldige = {
            "import": {
                "skippedEmpty": (mangler, None, True, -1, 1.0, "1", []),
                "sourceSha256": (mangler, None, 7, "", "a" * 63, "A" * 64, "a" * 64 + "\n"),
                "fileName": (mangler, None, 7),
                "sourceTimezone": (mangler, "", 1, False, []),
            },
            "event": {"source": (mangler, None, "", "sensor", 1)},
        }
        for slag, felter in ugyldige.items():
            for felt, verdier in felter.items():
                for verdi in verdier:
                    endret = dict(segment[slag], **{felt: verdi})
                    if verdi is mangler:
                        del endret[felt]
                    with self.subTest(felt=felt, verdi=endret.get(felt, "mangler")):
                        with self.assertRaises(brew_log.UgyldigBrygglogg):
                            brew_log.publiser_segment(endret)
                        with self.assertRaises(brew_log.UgyldigBrygglogg):
                            brew_log.importer_logg(
                                json.dumps(dict(fil, segments=[endret])), ORIGIN)
        self.assertEqual(self.filer(), [])
        # Ukjente tilleggsfelter godtas fortsatt.
        for s in segment.values():
            self.assertEqual(brew_log.publiser_segment(dict(s, nyttFelt=1)), "written")


class TestForhaandsvisning(_MedMappe):

    def test_viser_innholdet_uten_aa_skrive(self):
        data = _csv(("2030-01-05T10:00:00", 150, "temperature", "F"),
                    ("2030-01-05T10:05:00", 66, "setpoint", "C"),
                    ("2030-01-05T10:06:00", ""))
        foer = sorted(os.listdir(self.mappe))
        self.assertEqual(brew_log.analyser_csv(data, "Europe/Oslo"), {
            "samples": 2, "skippedEmpty": 1, "first": _t("09:00"), "last": _t("09:05"),
            "metrics": ["setpoint", "temperature"], "units": ["C", "F"],
            "selectedTimezone": "Europe/Oslo", "appliedTimezone": "Europe/Oslo",
        })
        self.assertIsNone(brew_log.analyser_csv(KJELE, "Europe/Oslo")["appliedTimezone"])
        self.assertEqual(sorted(os.listdir(self.mappe)), foer)

    def test_samme_validering_som_import(self):
        for data in (_csv((_t("09:00"), "nan")), _csv(("2030-01-05T10:00:00", 60))):
            with self.subTest(data=data):
                with self.assertRaises(brew_log.UgyldigBrygglogg) as vist:
                    brew_log.analyser_csv(data)
                with self.assertRaises(brew_log.UgyldigBrygglogg) as importert:
                    brew_log.importer_csv(ORIGIN, data, "kjele")
                self.assertEqual(str(vist.exception), str(importert.exception))


class TestVersjonOgBrygg(_MedMappe):

    def test_versjon_maa_vaere_heltallet_1(self):
        brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")
        fil = json.loads(brew_log.eksporter_logg(ORIGIN))
        (segment,) = fil["segments"]
        for versjon in (True, 1.0, "1", 2, None):
            with self.subTest(versjon=versjon):
                with self.assertRaises(brew_log.UgyldigBrygglogg):
                    brew_log.valider_segment(dict(segment, version=versjon))
                for endret in (dict(fil, version=versjon),
                               dict(fil, segments=[dict(segment, version=versjon)])):
                    with self.assertRaises(brew_log.UgyldigBrygglogg):
                        brew_log.importer_logg(json.dumps(endret), ORIGIN)

    def test_fil_for_annet_brygg_avvises_uten_aa_skrive(self):
        brew_log.importer_csv(ORIGIN, TERMOMETER, "kjele")
        tekst = brew_log.eksporter_logg(ORIGIN)
        _lag_brygg(self.mappe, "brew-annet")
        foer = self.filer()
        with self.assertRaisesRegex(brew_log.UgyldigBrygglogg, "annet brygg"):
            brew_log.importer_logg(tekst, "brew-annet")
        self.assertEqual(self.filer(), foer)


class TestTilbaketrekking(_MedMappe):

    def _innhold(self):
        return {sti: open(sti, "rb").read() for sti in self.filer()}

    def test_tilbaketrukket_import_tar_med_seg_konflikt_og_gap(self):
        brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        fasit = self.logg()
        feil = brew_log.importer_csv(ORIGIN, OVERLAPP, "kjele")
        foer = self._innhold()

        brew_log.trekk_tilbake(ORIGIN, feil["segmentId"], "feil fil")

        etter = self.logg()
        for felt in ("points", "possibleGaps", "skippedEmpty"):
            self.assertEqual(etter[felt], fasit[felt], felt)
        self.assertEqual([(r["retracts"], r["reason"]) for r in etter["retractions"]],
                         [(feil["segmentId"], "feil fil")])
        self.assertEqual({sti: data for sti, data in self._innhold().items() if sti in foer},
                         foer)

    def test_tilbaketrukket_step_start_gir_ingen_starttid(self):
        feil = brew_log.registrer_hendelse(ORIGIN, "step_start", _t("09:00"), plan_steg=0)
        brew_log.registrer_hendelse(ORIGIN, "step_start", _t("09:02"), plan_steg=0)
        brew_log.trekk_tilbake(ORIGIN, feil["segmentId"])
        logg = self.logg()
        self.assertEqual(logg["steps"], {0: {"start": [_t("09:02")], "end": []}})
        self.assertEqual(len(logg["events"]), 1)

    def test_gjentatt_tilbaketrekking_endrer_ingenting(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        brew_log.trekk_tilbake(ORIGIN, imp["segmentId"])
        foer = self.logg()
        brew_log.trekk_tilbake(ORIGIN, imp["segmentId"], "en gang til")
        etter = self.logg()
        self.assertEqual(etter.pop("retractions")[:1], foer.pop("retractions"))
        self.assertEqual(etter, foer)

    def test_samme_fil_paa_nytt_melder_at_den_er_trukket_tilbake(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        self.assertFalse(imp["retracted"])
        brew_log.trekk_tilbake(ORIGIN, imp["segmentId"])
        igjen = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        self.assertEqual((igjen["status"], igjen["retracted"]), ("identical", True))
        self.assertEqual(self.logg()["points"], [])
        # Riktig kilde gir en ny import, som er aktiv.
        ny = brew_log.importer_csv(ORIGIN, KJELE, "kjele-2")
        self.assertFalse(ny["retracted"])
        self.assertEqual(len(self.logg()["points"]), 8)

    def test_eksport_og_gjenimport_uansett_rekkefolge(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        brew_log.importer_csv(ORIGIN, TERMOMETER, "handtermometer")
        brew_log.trekk_tilbake(ORIGIN, imp["segmentId"])
        fasit = self.logg()
        fil = json.loads(brew_log.eksporter_logg(ORIGIN))
        self.assertEqual(sorted(s["kind"] for s in fil["segments"]),
                         ["import", "import", "retraction"])
        maal = [s for s in fil["segments"] if s["segmentId"] == imp["segmentId"]]
        resten = [s for s in fil["segments"] if s["segmentId"] != imp["segmentId"]]
        self._ny_mappe()
        _lag_brygg(os.environ["KVERNHAUG_RECIPES_DIR"])

        # Tilbaketrekkingen kommer før målet.
        brew_log.importer_logg(json.dumps(dict(fil, segments=resten)), ORIGIN)
        self.assertEqual(len(self.logg()["points"]), 1)
        brew_log.importer_logg(json.dumps(dict(fil, segments=maal)), ORIGIN)

        self.assertEqual(self.logg(), fasit)

    def test_ugyldige_referanser(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        rt = brew_log.trekk_tilbake(ORIGIN, imp["segmentId"])
        _lag_brygg(self.mappe, "brew-annet")
        foer = self.filer()
        for origin, maal in ((ORIGIN, "../x"), (ORIGIN, rt["segmentId"]), (ORIGIN, None),
                             (ORIGIN, "imp-" + "0" * 32), ("brew-annet", imp["segmentId"])):
            with self.subTest(origin=origin, maal=maal), \
                    self.assertRaises(brew_log.UgyldigBrygglogg):
                brew_log.trekk_tilbake(origin, maal)
        self.assertEqual(self.filer(), foer)

    def test_annet_brygg_paavirkes_aldri(self):
        _lag_brygg(self.mappe, "brew-annet")
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        annet = brew_log.importer_csv("brew-annet", KJELE, "kjele")
        self.assertEqual(imp["segmentId"], annet["segmentId"])
        rt = brew_log.trekk_tilbake(ORIGIN, imp["segmentId"])
        segmenter, _ = brew_log.les_logg("brew-annet")
        self.assertEqual(len(brew_log.sammenstill(segmenter)["points"]), 8)
        with self.assertRaisesRegex(brew_log.UgyldigBrygglogg, "flere brygg"):
            brew_log.sammenstill(segmenter + [rt])

    def test_demo_mode_skriver_ingen_tilbaketrekking(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")
        foer = self.filer()
        with mock.patch.object(brew_log, "DEMO_MODE", True):
            self.assertIsNone(brew_log.trekk_tilbake(ORIGIN, imp["segmentId"]))
        self.assertEqual(self.filer(), foer)


class TestGjenoppretting(_MedMappe):

    def _importer_og_trekk_tilbake(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")["segmentId"]
        brew_log.trekk_tilbake(ORIGIN, imp)
        return imp

    def _eksporter(self):
        return json.loads(brew_log.eksporter_logg(ORIGIN))

    def _ny_maskin(self, *filer):
        """Tom mappe der loggfilene importeres i gitt rekkefølge."""
        self.mappe = self._ny_mappe()
        _lag_brygg(self.mappe)
        for fil in filer:
            svar = brew_log.importer_logg(json.dumps(fil), ORIGIN)
            self.assertEqual(svar["conflicts"], [])

    def test_gjentatte_sykluser_uten_aa_roere_originaler(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")["segmentId"]
        fasit = self.logg()["points"]
        for runde in (1, 2):
            with self.subTest(runde=runde):
                brew_log.trekk_tilbake(ORIGIN, imp)
                self.assertEqual((self.logg()["points"], self.logg()["inactive"]), ([], [imp]))
                # Ordinær gjenimport gjenoppretter ikke.
                self.assertTrue(brew_log.importer_csv(ORIGIN, KJELE, "kjele")["retracted"])
                foer = {sti: open(sti, "rb").read() for sti in self.filer()}

                brew_log.gjenopprett(ORIGIN, imp, "trukket tilbake ved en feil")

                self.assertEqual((self.logg()["points"], self.logg()["inactive"]), (fasit, []))
                self.assertFalse(brew_log.importer_csv(ORIGIN, KJELE, "kjele")["retracted"])
                self.assertEqual({sti: open(sti, "rb").read() for sti in foer}, foer)
        logg = self.logg()
        self.assertEqual((len(logg["retractions"]), len(logg["restores"])), (2, 2))

    def test_opphever_alle_aapne_tilbaketrekkinger_av_hendelsen(self):
        ev = brew_log.registrer_hendelse(ORIGIN, "step_start", _t("09:00"), plan_steg=0)
        ider = [brew_log.trekk_tilbake(ORIGIN, ev["segmentId"])["segmentId"] for _ in range(2)]
        rs = brew_log.gjenopprett(ORIGIN, ev["segmentId"])
        self.assertEqual(rs["restores"], sorted(ider))
        self.assertEqual(self.logg()["steps"], {0: {"start": [_t("09:00")], "end": []}})

    def test_ingenting_aa_gjenopprette_skriver_ingenting(self):
        imp = brew_log.importer_csv(ORIGIN, KJELE, "kjele")["segmentId"]
        self.assertIsNone(brew_log.gjenopprett(ORIGIN, imp))
        brew_log.trekk_tilbake(ORIGIN, imp)
        brew_log.gjenopprett(ORIGIN, imp)
        foer = self.filer()
        self.assertIsNone(brew_log.gjenopprett(ORIGIN, imp))
        self.assertEqual(self.filer(), foer)

    def test_samtidig_tilbaketrekking_staar_ved_lag(self):
        imp = self._importer_og_trekk_tilbake()
        felles = self._eksporter()
        brew_log.gjenopprett(ORIGIN, imp)
        maskin_a = self._eksporter()
        self._ny_maskin(felles)
        brew_log.trekk_tilbake(ORIGIN, imp)  # har ikke sett gjenopprettingen
        maskin_b = self._eksporter()

        resultater = []
        for filer in ((maskin_a, maskin_b), (maskin_b, maskin_a)):
            self._ny_maskin(*filer)
            resultater.append(self.logg())
        self.assertEqual(resultater[0], resultater[1])
        self.assertEqual((resultater[0]["inactive"], resultater[0]["points"]), ([imp], []))

    def test_to_samtidige_gjenopprettinger_gir_samme_resultat(self):
        imp = self._importer_og_trekk_tilbake()
        felles = self._eksporter()
        brew_log.gjenopprett(ORIGIN, imp)
        maskin_a = self._eksporter()
        self._ny_maskin(felles)
        brew_log.gjenopprett(ORIGIN, imp)
        maskin_b = self._eksporter()

        resultater = []
        for filer in ((maskin_a, maskin_b), (maskin_b, maskin_a)):
            self._ny_maskin(*filer)
            resultater.append(self.logg())
        self.assertEqual(resultater[0], resultater[1])
        self.assertEqual((resultater[0]["inactive"], len(resultater[0]["points"])), ([], 8))

    def test_eksport_og_gjenimport_i_omvendt_rekkefolge(self):
        imp = self._importer_og_trekk_tilbake()
        brew_log.gjenopprett(ORIGIN, imp)
        fasit = self.logg()
        fil = self._eksporter()
        deler = {slag: dict(fil, segments=[s for s in fil["segments"] if s["kind"] == slag])
                 for slag in ("restore", "retraction", "import")}
        # Gjenopprettingen kommer før både tilbaketrekkingen og målet.
        self._ny_maskin(*deler.values())
        self.assertEqual(self.logg(), fasit)

    def test_ugyldige_referanser(self):
        imp = self._importer_og_trekk_tilbake()
        rt = self.logg()["retractions"][0]["segmentId"]
        _lag_brygg(self.mappe, "brew-annet")
        foer = self.filer()
        for origin, maal in ((ORIGIN, rt), (ORIGIN, "../x"), (ORIGIN, None),
                             (ORIGIN, "imp-" + "0" * 32), ("brew-annet", imp)):
            with self.subTest(origin=origin, maal=maal), \
                    self.assertRaises(brew_log.UgyldigBrygglogg):
                brew_log.gjenopprett(origin, maal)
        self.assertEqual(self.filer(), foer)

        gyldig = {"format": "kbhbrewlog", "version": 1, "originBrewId": ORIGIN,
                  "segmentId": "rs-" + "0" * 32, "kind": "restore", "restores": [rt],
                  "restoredAt": _t("10:00"), "reason": ""}
        brew_log.valider_segment(gyldig)
        for restores in ([], None, rt, [imp], [rt, rt], [rt, 7], [[rt]]):
            with self.subTest(restores=restores), \
                    self.assertRaises(brew_log.UgyldigBrygglogg):
                brew_log.valider_segment(dict(gyldig, restores=restores))
        with self.assertRaises(brew_log.UgyldigBrygglogg):
            brew_log.trekk_tilbake(ORIGIN, gyldig["segmentId"])

    def test_skadet_gjenoppretting_lar_maalet_forbli_inaktivt(self):
        imp = self._importer_og_trekk_tilbake()
        rs = brew_log.gjenopprett(ORIGIN, imp)
        (sti,) = [s for s in self.filer() if rs["segmentId"] in s]
        with open(sti, "w", encoding="utf-8") as f:
            f.write("{halv")
        segmenter, feil = brew_log.les_logg(ORIGIN)
        self.assertEqual(len(feil), 1)
        self.assertEqual(brew_log.sammenstill(segmenter)["inactive"], [imp])

    def test_demo_mode_skriver_ingen_gjenoppretting(self):
        imp = self._importer_og_trekk_tilbake()
        foer = self.filer()
        with mock.patch.object(brew_log, "DEMO_MODE", True):
            self.assertIsNone(brew_log.gjenopprett(ORIGIN, imp))
        self.assertEqual(self.filer(), foer)


def _samtidig_skriver(start, segment, resultater):
    """Egen prosess: vent til alle er klare, og publiser."""
    start.wait(60)
    resultater.put(brew_log.publiser_segment(segment))


class TestSamtidigSkriving(_MedMappe):
    """Ekte, separate prosesser som publiserer i samme øyeblikk."""

    ANTALL = 6

    def _kappløp(self, segmenter):
        ctx = multiprocessing.get_context("spawn")
        start, resultater = ctx.Barrier(len(segmenter)), ctx.Queue()
        prosesser = [ctx.Process(target=_samtidig_skriver, args=(start, s, resultater))
                     for s in segmenter]
        for p in prosesser:
            p.start()
        ut = [resultater.get(timeout=120) for _ in prosesser]
        for p in prosesser:
            p.join(60)
        self.assertEqual([p.exitcode for p in prosesser], [0] * len(segmenter))
        return sorted(ut)

    def _hendelse(self, nummer, tekst):
        return {"format": "kbhbrewlog", "version": 1, "originBrewId": ORIGIN,
                "segmentId": f"ev-{nummer:032x}", "kind": "event", "type": "note",
                "t": _t("09:00"), "planStep": None, "text": tekst, "source": "manual"}

    def test_forskjellige_segmenter(self):
        segmenter = [self._hendelse(i, f"nr {i}") for i in range(self.ANTALL)]
        self.assertEqual(self._kappløp(segmenter), ["written"] * self.ANTALL)
        self.assertEqual(self.segmenter(), segmenter)

    def test_samme_segment_med_likt_innhold(self):
        segmenter = [self._hendelse(1, "lik")] * self.ANTALL
        self.assertEqual(self._kappløp(segmenter),
                         ["identical"] * (self.ANTALL - 1) + ["written"])
        self.assertEqual(self.segmenter(), segmenter[:1])
        self.assertEqual(len(self.filer()), 1)

    def test_samme_segmentid_med_ulikt_innhold(self):
        segmenter = [self._hendelse(1, f"versjon {i}") for i in range(self.ANTALL)]
        self.assertEqual(self._kappløp(segmenter),
                         ["conflict"] * (self.ANTALL - 1) + ["written"])
        (lagret,) = self.segmenter()
        self.assertIn(lagret, segmenter)
        self.assertEqual(len(self.filer()), 1)


if __name__ == "__main__":
    unittest.main()
