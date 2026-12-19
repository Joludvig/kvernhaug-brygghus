# modules/brew_log.py
"""
Bryggelogg (.kbhbrewlog): tidsserie og hendelser ved siden av et lagret
.kbhbrew-brygg. Heimdall AP1c-I2.

App-lokal kontrakt, ikke Core V1. .kbhbrew og det frosne snapshotet røres
aldri; koblingen er `originBrewId`.

Lagring: recipes/_kbhbrew_logg/<sha256(originBrewId)[:32]>/<segmentId>.json
Ett segment per import, manuell hendelse, tilbaketrekking eller gjenoppretting.
Et segment skrives én gang og overskrives ALDRI, så samtidige skrivere kan ikke slette hverandres bidrag.
Loggen settes sammen ved lesing (sammenstill()); duplikater, konflikter og
mulige datagap beregnes der og lagres ikke.

Importsegment:
  format "kbhbrewlog", version 1, originBrewId, segmentId "imp-<32 hex>",
  kind "import", sourceId, importedAt, sourceSha256, fileName,
  sourceTimezone (None når filen selv oppga tidssone), skippedEmpty,
  unit "C", samples [{t, metric, value}]
Hendelsessegment:
  format, version, originBrewId, segmentId "ev-<32 hex>", kind "event",
  type, t, planStep (indeks i snapshot.recipe.prosess.mash_steps), text,
  source "manual"
Tilbaketrekking (angre en import eller hendelse uten å slette noe):
  format, version, originBrewId, segmentId "rt-<32 hex>", kind "retraction",
  retracts (imp-/ev-id i SAMME brygg), retractedAt, reason
Gjenoppretting (opphever bestemte tilbaketrekkinger):
  format, version, originBrewId, segmentId "rs-<32 hex>", kind "restore",
  restores [rt-id, ...] (minst én, unike), restoredAt, reason

Aktiv tilstand: en import eller hendelse er inaktiv når minst én
tilbaketrekking av den ikke er nevnt i noen gjenoppretting. Regelen bruker
verken klokkeslett eller rekkefølge. En gjenoppretting opphever bare det den
kjente til, så en samtidig tilbaketrekking står ved lag. Verken
tilbaketrekkinger eller gjenopprettinger kan selv trekkes tilbake.

Alle tidspunkt lagres i UTC med den oppløsningen kilden oppga. Ukjente felt
bevares.

Nøytral CSV: UTF-8, overskrift `tidspunkt,metrikk,verdi,enhet`, metrikk
"temperature"/"setpoint", enhet "C"/"F", desimalpunktum. Tom verdi hoppes
over og telles. Enhver annen feil avviser hele filen.
"""
import csv
import hashlib
import io
import json
import math
import os
import re
import statistics
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import DEMO_MODE
from modules.kbhbrew_storage import finnes_brew_med_origin

FORMAT = "kbhbrewlog"
VERSJON = 1
CSV_OVERSKRIFT = ["tidspunkt", "metrikk", "verdi", "enhet"]
METRIKKER = ("temperature", "setpoint")
STEGHENDELSER = ("step_start", "step_end")
HENDELSESTYPER = STEGHENDELSER + ("note", "deviation", "action")

# Foreløpige verdier (Chief-godkjent). Brukes kun ved lesing og kan endres
# uten å migrere lagrede data.
TOLERANSE_C = 0.05
GAP_FAKTOR = 3
GAP_MINSTE_SEKUNDER = 300
GAP_MINSTE_MAALINGER = 5
SANNSYNLIG_OMRAADE_C = (-10.0, 105.0)

# fullmatch brukes overalt: "$" ville godtatt et avsluttende linjeskift.
_SEGMENT_ID = re.compile(r"(imp|ev|rt|rs)-[0-9a-f]{32}")
_TILBAKETREKKBAR_ID = re.compile(r"(imp|ev)-[0-9a-f]{32}")
_TILBAKETREKKINGS_ID = re.compile(r"rt-[0-9a-f]{32}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_KILDE_ID = re.compile(r"[a-z0-9-]{1,32}")
_TIDSPUNKT = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d{1,6})?)?(Z|[+-]\d\d:?\d\d)?", re.ASCII)
_TALL = re.compile(r"[+-]?\d+(\.\d+)?([eE][+-]?\d+)?", re.ASCII)


_SLAG = {"imp": "import", "ev": "event", "rt": "retraction", "rs": "restore"}


class UgyldigBrygglogg(ValueError):
    pass


# ── Validering og normalisering ───────────────────────────────────────────

def _krev(betingelse, melding):
    if not betingelse:
        raise UgyldigBrygglogg(melding)


def _sjekk_format(data):
    # type(), ikke ==: True og 1.0 er lik 1 i Python.
    versjon = data.get("version")
    _krev(data.get("format") == FORMAT and type(versjon) is int and versjon == VERSJON,
          "ukjent format eller versjon")


def _origin_hash(origin_brew_id):
    _krev(isinstance(origin_brew_id, str) and origin_brew_id, "originBrewId mangler")
    try:
        data = origin_brew_id.encode("utf-8")
    except UnicodeEncodeError:
        raise UgyldigBrygglogg("originBrewId er ikke gyldig tekst") from None
    return hashlib.sha256(data).hexdigest()[:32]


def _sjekk_kilde_id(source_id):
    _krev(isinstance(source_id, str) and _KILDE_ID.fullmatch(source_id),
          "sourceId må være 1-32 tegn av a-z, 0-9 og bindestrek")


def _les_tidspunkt(tekst, tidssone=None):
    """Returnerer (UTC-tidspunkt, om `tidssone` måtte brukes)."""
    _krev(isinstance(tekst, str) and _TIDSPUNKT.fullmatch(tekst),
          f"ugyldig tidspunkt: {tekst!r}")
    try:
        verdi = datetime.fromisoformat(tekst.replace("Z", "+00:00"))
    except ValueError:
        raise UgyldigBrygglogg(f"ugyldig tidspunkt: {tekst!r}") from None
    brukte_sone = verdi.tzinfo is None
    if brukte_sone:
        _krev(tidssone, f"tidspunkt uten tidssone: {tekst!r}")
        try:
            sone = ZoneInfo(tidssone)
        except (ZoneInfoNotFoundError, ValueError):
            raise UgyldigBrygglogg(f"ukjent tidssone: {tidssone!r}") from None
        tidlig, sen = (verdi.replace(tzinfo=sone, fold=f) for f in (0, 1))
        # Ulik forskyvning = klokkeslettet finnes to ganger eller ikke i det
        # hele tatt (overgang til/fra sommertid).
        _krev(tidlig.utcoffset() == sen.utcoffset(),
              f"tvetydig eller ikke-eksisterende lokalt klokkeslett: {tekst!r}")
        verdi = tidlig
    try:
        return verdi.astimezone(timezone.utc), brukte_sone
    except (OverflowError, ValueError):
        raise UgyldigBrygglogg(f"ugyldig tidspunkt: {tekst!r}") from None


def _utc_tekst(verdi):
    return verdi.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _sjekk_utc(tekst):
    _krev(isinstance(tekst, str) and tekst.endswith("Z"), f"tidspunkt må være UTC: {tekst!r}")
    return _les_tidspunkt(tekst)[0]


def _endelig_tall(verdi):
    if isinstance(verdi, bool) or not isinstance(verdi, (int, float)):
        return False
    try:
        return math.isfinite(verdi)
    except OverflowError:
        return False


def valider_segment(segment):
    """Kaster UgyldigBrygglogg hvis segmentet ikke følger kontrakten."""
    _krev(isinstance(segment, dict), "segmentet er ikke et objekt")
    _sjekk_format(segment)
    _origin_hash(segment.get("originBrewId"))
    segment_id = segment.get("segmentId")
    _krev(isinstance(segment_id, str) and _SEGMENT_ID.fullmatch(segment_id),
          f"ugyldig segmentId: {segment_id!r}")
    slag = segment.get("kind")
    _krev(slag == _SLAG[segment_id.split("-")[0]],
          "kind stemmer ikke med segmentId")
    if slag == "import":
        _sjekk_kilde_id(segment.get("sourceId"))
        _sjekk_utc(segment.get("importedAt"))
        sha = segment.get("sourceSha256")
        _krev(isinstance(sha, str) and _SHA256.fullmatch(sha), "ugyldig sourceSha256")
        _krev(isinstance(segment.get("fileName"), str), "fileName må være tekst")
        # Feltet må finnes; None betyr at CSV-filen selv oppga tidssonen.
        sone = segment.get("sourceTimezone", "")
        _krev(sone is None or (isinstance(sone, str) and sone), "ugyldig sourceTimezone")
        tomme = segment.get("skippedEmpty")
        _krev(type(tomme) is int and tomme >= 0, "skippedEmpty må være et heltall >= 0")
        _krev(segment.get("unit") == "C", "lagret enhet må være C")
        _krev(isinstance(segment.get("samples"), list), "samples mangler")
        for maaling in segment["samples"]:
            _krev(isinstance(maaling, dict) and maaling.get("metric") in METRIKKER,
                  "ukjent metrikk")
            _sjekk_utc(maaling.get("t"))
            _krev(_endelig_tall(maaling.get("value")), "verdien er ikke et endelig tall")
    elif slag == "retraction":
        maal = segment.get("retracts")
        _krev(isinstance(maal, str) and _TILBAKETREKKBAR_ID.fullmatch(maal),
              f"ugyldig referanse: {maal!r}")
        _sjekk_utc(segment.get("retractedAt"))
        _krev(isinstance(segment.get("reason"), str), "reason må være tekst")
    elif slag == "restore":
        maal = segment.get("restores")
        _krev(isinstance(maal, list) and maal
              and all(isinstance(m, str) and _TILBAKETREKKINGS_ID.fullmatch(m) for m in maal)
              and len(set(maal)) == len(maal),
              f"ugyldig referanseliste: {maal!r}")
        _sjekk_utc(segment.get("restoredAt"))
        _krev(isinstance(segment.get("reason"), str), "reason må være tekst")
    else:
        _krev(segment.get("type") in HENDELSESTYPER, "ukjent hendelsestype")
        _sjekk_utc(segment.get("t"))
        steg = segment.get("planStep")
        _krev(steg is None or (type(steg) is int and steg >= 0), "ugyldig planStep")
        _krev(steg is not None or segment["type"] not in STEGHENDELSER,
              "steghendelser krever planStep")
        _krev(isinstance(segment.get("text"), str), "text må være tekst")
        _krev(segment.get("source") == "manual", "source må være \"manual\"")
    try:
        json.dumps(segment, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise UgyldigBrygglogg("segmentet kan ikke lagres som gyldig JSON") from None


# ── Lagring ───────────────────────────────────────────────────────────────

def _loggmappe(origin_brew_id):
    rot = os.getenv("KVERNHAUG_RECIPES_DIR", "recipes")
    return os.path.join(rot, "_kbhbrew_logg", _origin_hash(origin_brew_id))


def _les_json(tekst):
    def avvis(konstant):
        raise UgyldigBrygglogg(f"ugyldig tallverdi: {konstant}")
    try:
        return json.loads(tekst, parse_constant=avvis)
    except UgyldigBrygglogg:
        raise
    except (ValueError, RecursionError):
        raise UgyldigBrygglogg("ugyldig JSON") from None


def _les_segmentfil(sti):
    with open(sti, "r", encoding="utf-8") as f:
        segment = _les_json(f.read())
    valider_segment(segment)
    return segment


def _innhold(segment):
    """Det som avgjør om to segmenter med samme id er like. Når samme fil
    importeres på nytt er kun tidspunktet for importen og filnavnet nytt."""
    utelat = ("importedAt", "fileName") if segment["kind"] == "import" else ()
    return json.dumps({k: v for k, v in segment.items() if k not in utelat},
                      sort_keys=True, ensure_ascii=False)


def _publiser_uten_overskriving(tmp_sti, sti):
    """Gir tmp-filen sitt endelige navn atomisk; FileExistsError hvis navnet
    er tatt. os.replace() kan ikke brukes her: den overskriver."""
    if os.name == "nt":
        os.rename(tmp_sti, sti)  # Windows: feiler hvis målet finnes
    else:
        os.link(tmp_sti, sti)    # POSIX: rename ville overskrevet, link gjør ikke


def publiser_segment(segment):
    """Lagrer ett segment. Returnerer "written", "identical" (fantes alt) eller
    "conflict" (samme segmentId med annet innhold; ingenting skrives).
    None i DEMO_MODE."""
    valider_segment(segment)
    if DEMO_MODE:
        return None
    mappe = _loggmappe(segment["originBrewId"])
    os.makedirs(mappe, exist_ok=True)
    sti = os.path.join(mappe, segment["segmentId"] + ".json")
    tmp_sti = os.path.join(mappe, f".{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp_sti, "x", encoding="utf-8") as f:
            json.dump(segment, f, ensure_ascii=False, indent=1, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        try:
            _publiser_uten_overskriving(tmp_sti, sti)
            return "written"
        except OSError:
            if not os.path.exists(sti):
                raise
    finally:
        if os.path.exists(tmp_sti):
            os.remove(tmp_sti)
    try:
        eksisterende = _les_segmentfil(sti)
    except ValueError:  # skadet fil: aldri overskriv
        return "conflict"
    return "identical" if _innhold(eksisterende) == _innhold(segment) else "conflict"


def les_logg(origin_brew_id):
    """Returnerer (segmenter, feil). En skadet fil rapporteres i `feil`, den
    hoppes ikke stille over."""
    mappe = _loggmappe(origin_brew_id)
    segmenter, feil = [], []
    if not os.path.isdir(mappe):
        return segmenter, feil
    for filnavn in sorted(os.listdir(mappe)):
        navn, endelse = os.path.splitext(filnavn)
        if endelse != ".json":
            continue  # halvskrevne .tmp-filer etter et avbrudd
        try:
            segment = _les_segmentfil(os.path.join(mappe, filnavn))
            _krev(segment["segmentId"] == navn
                  and segment["originBrewId"] == origin_brew_id,
                  "innholdet hører ikke til filnavn eller brygg")
        except (OSError, UnicodeDecodeError, UgyldigBrygglogg) as e:
            feil.append({"file": filnavn, "error": str(e)})
            continue
        segmenter.append(segment)
    return segmenter, feil


def _krev_lokalt_brygg(origin_brew_id):
    _krev(finnes_brew_med_origin(origin_brew_id),
          "fant ikke brygget lokalt; importer .kbhbrew-filen først")


# ── Aktiv tilstand ────────────────────────────────────────────────────────

def _aapne_tilbaketrekkinger(segmenter):
    """Tilbaketrekkingene som ingen gjenoppretting har opphevet. Eneste sted
    aktiv/inaktiv avgjøres."""
    opphevet = {m for s in segmenter if s["kind"] == "restore" for m in s["restores"]}
    return [s for s in segmenter
            if s["kind"] == "retraction" and s["segmentId"] not in opphevet]


def _inaktive(segmenter):
    return {s["retracts"] for s in _aapne_tilbaketrekkinger(segmenter)}


# ── Import og hendelser ───────────────────────────────────────────────────

def _les_csv(data, tidssone):
    try:
        tekst = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise UgyldigBrygglogg("filen er ikke UTF-8") from None
    leser = csv.reader(io.StringIO(tekst, newline=""), strict=True)
    maalinger, tomme, brukte_sone, enheter = [], 0, False, set()
    try:
        _krev(next(leser, None) == CSV_OVERSKRIFT,
              "linje 1: overskriften må være " + ",".join(CSV_OVERSKRIFT))
        for rad in leser:
            if not rad:
                continue
            try:
                _krev(len(rad) == 4, "feil antall kolonner")
                tidspunkt, metrikk, verdi, enhet = (c.strip() for c in rad)
                t, sone_brukt = _les_tidspunkt(tidspunkt, tidssone)
                brukte_sone = brukte_sone or sone_brukt
                _krev(metrikk in METRIKKER, f"ukjent metrikk: {metrikk!r}")
                if not verdi:
                    _krev(enhet in ("", "C", "F"), f"ukjent enhet: {enhet!r}")
                    tomme += 1
                    continue
                _krev(_TALL.fullmatch(verdi), f"ugyldig verdi: {verdi!r}")
                _krev(enhet in ("C", "F"), f"ukjent enhet: {enhet!r}")
                tall = float(verdi)
                if enhet == "F":
                    tall = (tall - 32) * 5 / 9
                _krev(math.isfinite(tall), f"ugyldig verdi: {verdi!r}")
                maalinger.append({"t": _utc_tekst(t), "metric": metrikk, "value": tall})
                enheter.add(enhet)
            except UgyldigBrygglogg as e:
                raise UgyldigBrygglogg(f"linje {leser.line_num}: {e}") from None
    except csv.Error as e:
        raise UgyldigBrygglogg(f"linje {leser.line_num}: {e}") from None
    return {"samples": maalinger, "skippedEmpty": tomme, "usedTimezone": brukte_sone,
            "units": sorted(enheter)}


def analyser_csv(data, tidssone=None):
    """Forhåndsvisning uten sideeffekter: samme parser og validering som
    importer_csv(), men ingenting leses fra eller skrives til disk.

    Returnerer {"samples", "skippedEmpty", "first", "last", "metrics", "units",
    "selectedTimezone", "appliedTimezone"}. `appliedTimezone` er None når
    filen selv oppga forskyvning."""
    fil = _les_csv(data, tidssone)
    tider = [_sjekk_utc(m["t"]) for m in fil["samples"]]
    return {
        "samples": len(tider), "skippedEmpty": fil["skippedEmpty"],
        "first": _utc_tekst(min(tider)) if tider else None,
        "last": _utc_tekst(max(tider)) if tider else None,
        "metrics": sorted({m["metric"] for m in fil["samples"]}),
        "units": fil["units"], "selectedTimezone": tidssone,
        "appliedTimezone": tidssone if fil["usedTimezone"] else None,
    }


def importer_csv(origin_brew_id, data, source_id, filnavn="", tidssone=None):
    """Importerer en nøytral CSV-fil (bytes) som ett segment. `tidssone`
    (f.eks. "Europe/Oslo") brukes kun for tidspunkt uten egen forskyvning.

    Returnerer {"status", "segmentId", "samples", "skippedEmpty", "retracted"},
    der status er som fra publiser_segment() (None i DEMO_MODE). `retracted`
    er True når akkurat denne importen er trukket tilbake og ikke
    gjenopprettet: ny import av samme fil gjenoppretter den aldri."""
    _origin_hash(origin_brew_id)
    _sjekk_kilde_id(source_id)
    fil = _les_csv(data, tidssone)
    maalinger, tomme = fil["samples"], fil["skippedEmpty"]
    _krev_lokalt_brygg(origin_brew_id)
    fil_hash = hashlib.sha256(data).hexdigest()
    sone = tidssone if fil["usedTimezone"] else None
    # JSON-liste: entydig, ingen verdi kan flyte over i neste.
    identitet = json.dumps([fil_hash, source_id, sone]).encode("utf-8")
    segment = {
        "format": FORMAT, "version": VERSJON, "originBrewId": origin_brew_id,
        "segmentId": "imp-" + hashlib.sha256(identitet).hexdigest()[:32],
        "kind": "import", "sourceId": source_id,
        "importedAt": _utc_tekst(datetime.now(timezone.utc)),
        "sourceSha256": fil_hash, "fileName": os.path.basename(filnavn),
        "sourceTimezone": sone, "skippedEmpty": tomme, "unit": "C",
        "samples": maalinger,
    }
    status = publiser_segment(segment)
    return {"status": status, "segmentId": segment["segmentId"],
            "samples": len(maalinger), "skippedEmpty": tomme,
            "retracted": segment["segmentId"] in _inaktive(les_logg(origin_brew_id)[0])}


def registrer_hendelse(origin_brew_id, hendelsestype, tidspunkt, plan_steg=None,
                       tekst="", tidssone=None):
    """Lagrer en manuell hendelse. `tidspunkt` oppgis alltid av kalleren --
    det finnes ingen "nå"-standard og ingenting utledes fra målingene.
    Returnerer segmentet, eller None i DEMO_MODE."""
    t, _ = _les_tidspunkt(tidspunkt, tidssone)
    segment = {
        "format": FORMAT, "version": VERSJON, "originBrewId": origin_brew_id,
        "segmentId": f"ev-{uuid.uuid4().hex}", "kind": "event",
        "type": hendelsestype, "t": _utc_tekst(t), "planStep": plan_steg,
        "text": tekst, "source": "manual",
    }
    valider_segment(segment)
    _krev_lokalt_brygg(origin_brew_id)
    status = publiser_segment(segment)
    _krev(status != "conflict", "kunne ikke lagre hendelsen")
    return None if status is None else segment


def trekk_tilbake(origin_brew_id, segment_id, begrunnelse=""):
    """Angrer en import eller hendelse ved å legge til et segment; originalen
    røres ikke. Målet må finnes i dette brygget. Gjentatte kall er ufarlige.
    Returnerer segmentet, eller None i DEMO_MODE."""
    segment = {
        "format": FORMAT, "version": VERSJON, "originBrewId": origin_brew_id,
        "segmentId": f"rt-{uuid.uuid4().hex}", "kind": "retraction",
        "retracts": segment_id,
        "retractedAt": _utc_tekst(datetime.now(timezone.utc)), "reason": begrunnelse,
    }
    valider_segment(segment)
    _krev_lokalt_brygg(origin_brew_id)
    _krev_segmentfil(origin_brew_id, segment_id)
    status = publiser_segment(segment)
    _krev(status != "conflict", "kunne ikke lagre tilbaketrekkingen")
    return None if status is None else segment


def _krev_segmentfil(origin_brew_id, segment_id):
    _krev(os.path.isfile(os.path.join(_loggmappe(origin_brew_id), segment_id + ".json")),
          "fant ikke segmentet i dette brygget")


def gjenopprett(origin_brew_id, segment_id, begrunnelse=""):
    """Gjør en tilbaketrukket import eller hendelse aktiv igjen ved å legge til
    ett segment som opphever alle åpne tilbaketrekkinger av den. `segment_id`
    er originalens id (imp-/ev-).

    Returnerer segmentet, eller None når ingenting skrives: ingen åpen
    tilbaketrekking, eller DEMO_MODE."""
    _krev(isinstance(segment_id, str) and _TILBAKETREKKBAR_ID.fullmatch(segment_id),
          f"ugyldig referanse: {segment_id!r}")
    _krev(isinstance(begrunnelse, str), "reason må være tekst")
    _krev_lokalt_brygg(origin_brew_id)
    _krev_segmentfil(origin_brew_id, segment_id)
    aapne = sorted(s["segmentId"]
                   for s in _aapne_tilbaketrekkinger(les_logg(origin_brew_id)[0])
                   if s["retracts"] == segment_id)
    if not aapne:
        return None
    segment = {
        "format": FORMAT, "version": VERSJON, "originBrewId": origin_brew_id,
        "segmentId": f"rs-{uuid.uuid4().hex}", "kind": "restore", "restores": aapne,
        "restoredAt": _utc_tekst(datetime.now(timezone.utc)), "reason": begrunnelse,
    }
    status = publiser_segment(segment)
    _krev(status != "conflict", "kunne ikke lagre gjenopprettingen")
    return None if status is None else segment


# ── Sammenstilling ────────────────────────────────────────────────────────

def _sammenstill_maalinger(importer):
    grupper = {}
    rekkefolge = sorted(importer, key=lambda s: (_sjekk_utc(s["importedAt"]), s["segmentId"]))
    for segment in rekkefolge:
        for maaling in segment["samples"]:
            nokkel = (segment["sourceId"], maaling["metric"], _sjekk_utc(maaling["t"]))
            grupper.setdefault(nokkel, []).append((maaling["value"], segment["segmentId"]))
    punkter = []
    for nokkel in sorted(grupper):
        source_id, metrikk, t = nokkel
        (verdi, segment_id), *resten = grupper[nokkel]
        punkt = {
            "sourceId": source_id, "metric": metrikk, "t": _utc_tekst(t),
            "value": verdi, "segmentId": segment_id,
            "conflicts": [{"value": v, "segmentId": s} for v, s in resten
                          if abs(v - verdi) > TOLERANSE_C + 1e-9],
        }
        if not SANNSYNLIG_OMRAADE_C[0] <= verdi <= SANNSYNLIG_OMRAADE_C[1]:
            punkt["outsideRange"] = True
        punkter.append(punkt)
    return punkter


def _mulige_gap(punkter):
    """Heuristikk: et uvanlig langt opphold sammenlignet med seriens eget
    typiske intervall. Sier ikke at sensor eller kommunikasjon har feilet."""
    serier = {}
    for p in punkter:
        serier.setdefault((p["sourceId"], p["metric"]), []).append(_sjekk_utc(p["t"]))
    gap = []
    for (source_id, metrikk), tider in sorted(serier.items()):
        if len(tider) < GAP_MINSTE_MAALINGER:
            continue
        avstander = [(b - a).total_seconds() for a, b in zip(tider, tider[1:])]
        grense = max(GAP_FAKTOR * statistics.median(avstander), GAP_MINSTE_SEKUNDER)
        gap += [{"sourceId": source_id, "metric": metrikk, "from": _utc_tekst(a),
                 "to": _utc_tekst(b), "seconds": s}
                for a, b, s in zip(tider, tider[1:], avstander) if s > grense]
    return gap


def sammenstill(segmenter):
    """Deterministisk sammenstilling av ETT brygg: samme segmenter gir samme
    resultat, uansett rekkefølgen de leses i. Inaktive segmenter inngår ikke i
    points, possibleGaps, events, steps eller skippedEmpty.

    points        én per (sourceId, metric, t); først importerte verdi vises,
                  avvik utover toleransen listes i `conflicts`
    possibleGaps  se _mulige_gap()
    events        manuelle hendelser sortert på tid
    steps         {planStep: {"start": [t, ...], "end": [t, ...]}} -- kun fra
                  registrerte hendelser; flere oppføringer vises alle
    skippedEmpty  antall tomme målinger hoppet over ved import
    retractions   alle tilbaketrekkinger (også opphevede), sortert på
                  registreringstid
    restores      gjenopprettingene, sortert på registreringstid
    inactive      sorterte id-er som er trukket tilbake nå
    """
    for segment in segmenter:
        valider_segment(segment)
    # Samme segmentId kan finnes i to brygg (samme CSV-fil), så segmenter fra
    # flere brygg må aldri blandes.
    _krev(len({s["originBrewId"] for s in segmenter}) <= 1, "segmenter fra flere brygg")
    tilbaketrekkinger = sorted((s for s in segmenter if s["kind"] == "retraction"),
                               key=lambda s: (_sjekk_utc(s["retractedAt"]), s["segmentId"]))
    gjenopprettinger = sorted((s for s in segmenter if s["kind"] == "restore"),
                              key=lambda s: (_sjekk_utc(s["restoredAt"]), s["segmentId"]))
    inaktive = _inaktive(segmenter)
    aktive = [s for s in segmenter if s["segmentId"] not in inaktive]
    importer = [s for s in aktive if s["kind"] == "import"]
    hendelser = sorted((s for s in aktive if s["kind"] == "event"),
                       key=lambda s: (_sjekk_utc(s["t"]), s["segmentId"]))
    steg = {}
    for h in hendelser:
        if h["type"] in STEGHENDELSER:
            felt = steg.setdefault(h["planStep"], {"start": [], "end": []})
            felt[h["type"].split("_")[1]].append(h["t"])
    punkter = _sammenstill_maalinger(importer)
    return {
        "points": punkter,
        "possibleGaps": _mulige_gap(punkter),
        "events": hendelser,
        "steps": steg,
        "skippedEmpty": sum(s["skippedEmpty"] for s in importer),
        "retractions": tilbaketrekkinger,
        "restores": gjenopprettinger,
        "inactive": sorted(inaktive),
    }


# ── Eksport og gjenimport ─────────────────────────────────────────────────

def eksporter_logg(origin_brew_id):
    """Innholdet i en .kbhbrewlog-fil (str). Feiler heller enn å utelate et
    skadet segment i stillhet."""
    segmenter, feil = les_logg(origin_brew_id)
    _krev(not feil, "loggen har skadede filer: " + ", ".join(f["file"] for f in feil))
    return json.dumps({
        "format": FORMAT, "version": VERSJON, "originBrewId": origin_brew_id,
        "exportedAt": _utc_tekst(datetime.now(timezone.utc)), "segments": segmenter,
    }, ensure_ascii=False, indent=1, allow_nan=False)


def importer_logg(tekst, forventet_origin):
    """Gjenimporterer en .kbhbrewlog-fil til brygget `forventet_origin`. En fil
    for et annet brygg avvises. Alt valideres før noe skrives.
    Avbrytes skrivingen, er hvert skrevet segment komplett og en ny import
    fullfører resten.

    Returnerer {"originBrewId", "written", "identical", "conflicts": [id]},
    eller {"originBrewId", "demo_mode": True}."""
    fil = _les_json(tekst)
    _krev(isinstance(fil, dict), "ukjent format eller versjon")
    _sjekk_format(fil)
    origin = fil.get("originBrewId")
    _origin_hash(origin)
    _krev(origin == forventet_origin, "loggfilen hører til et annet brygg")
    _krev(isinstance(fil.get("segments"), list), "segments mangler")
    sett = set()
    for segment in fil["segments"]:
        valider_segment(segment)
        _krev(segment["originBrewId"] == origin, "segment fra et annet brygg")
        _krev(segment["segmentId"] not in sett, "samme segmentId to ganger i filen")
        sett.add(segment["segmentId"])
    _krev_lokalt_brygg(origin)
    if DEMO_MODE:
        return {"originBrewId": origin, "demo_mode": True}
    resultat = {"originBrewId": origin, "written": 0, "identical": 0, "conflicts": []}
    for segment in fil["segments"]:
        status = publiser_segment(segment)
        if status == "conflict":
            resultat["conflicts"].append(segment["segmentId"])
        else:
            resultat[status] += 1
    return resultat
