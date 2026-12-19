import copy

import streamlit as st
from modules.equipment import last_equipment
from modules.brewday_calc import beregn_vann
from modules.process_profiles import (
    tilgjengelige_profiler, hent_standardprofil, normaliser_prosessprofil,
    anbefal_prosess, sjekk_utstyrsbegrensninger, avviker_fra_standardprofil,
    beregn_dekoksjon_uttak, beregn_reiterated_mash,
    INFUSJON, MASHOUT, DEKOKSJON_UTTAK, DEKOKSJON_RETUR,
    BATCH_SPARGE, NO_SPARGE, FLY_SPARGE, _SPARGE_NAVN,
    profiltekst_visning, profilnavn_visning, sparge_navn,
    mesketrinn_kommentar_visning, vanskelighetsgrad_visning,
)
from bryggeskole import pilot_mashing as _pilot_mesking
from ui.i18n import gjeldende_sprak, t

# De to eksisterende, verifiserte Mesking-læringsbolkene denne Learn ->
# Plan-broen viser (issue #352) — nøyaktig disse to, i denne
# rekkefølgen, per V2_2_G1A_MASH_LEARN_PLAN_CONTRACT.md §7.1. Ingen ny
# undervisningstekst forfattes her; broen gjenbruker
# bryggeskole.pilot_mashing sin egen read_pilot_file()/render_chunk()
# uendret, akkurat som ui/bryggeskole_panel.py allerede gjør.
_LAER_BRO_CHUNK_IDER = ("CHUNK-MASH-B", "CHUNK-MASH-C")

_STEGTYPE_KEYS = [INFUSJON, MASHOUT, DEKOKSJON_UTTAK, DEKOKSJON_RETUR]
_SPARGE_KEYS = [BATCH_SPARGE, NO_SPARGE, FLY_SPARGE]


_ANDRE_PROFIL_WIDGET_NOKLER = [
    "prosess_boil_minutes_input", "prosess_sparge_method_input",
    "prosess_brukernotater_input", "prosess_dek_fra_input",
    "prosess_dek_til_input", "prosess_dek_koketid_input",
    "prosess_dek_auto", "prosess_dek_uttak_input", "prosess_mesk1_andel_input",
]

# Meskesteg-widgetnøklene bærer et REVISJONSNUMMER
# (_process_widget_revision). Dette gjør at et profilbytte/en reparasjon
# fysisk BYTTER UT widget-instansene (ny nøkkel = ny widget for
# Streamlit) i stedet for å stole utelukkende på at en eksplisitt
# slette-rutine har fjernet akkurat de gamle nøklene i tide — mer robust
# mot fremtidige hull i den logikken.
_MESKESTEG_WIDGET_PREFIKSER = ("mash_temp_", "mash_time_", "mash_type_", "mash_comment_", "mash_delete_",
                              "mash_up_", "mash_down_", "mash_dup_")


def _fjern_meskesteg_widget_state():
    """Fjerner ALLE meskesteg-widgetnøkler, uansett revisjonsnummer — trygt
    siden de bygges opp igjen fra prosess_mash_steps rett etterpå."""
    for k in [k for k in st.session_state if k.startswith(_MESKESTEG_WIDGET_PREFIKSER)]:
        del st.session_state[k]


def _ny_widget_revisjon():
    """Bumper revisjonstelleren som inngår i meskesteg-widgetnøklene, og
    rydder samtidig bort de gamle nøklene. Kalles ved ETHVERT
    profilbytte/reparasjon og enhver endring av stegrekken (legg til, slett,
    flytt, dupliser)."""
    st.session_state["_process_widget_revision"] = st.session_state.get("_process_widget_revision", 0) + 1
    _fjern_meskesteg_widget_state()
    return st.session_state["_process_widget_revision"]


def _fjern_alle_profil_widget_state():
    """Fjerner widget-nøklene for koketid/skyllemetode/dekoksjon/
    dobbeltmesk/notater (samme Streamlit-gotcha som for meskestegene: en
    widgets egen lagrede verdi vinner over et nytt `value=` så lenge
    nøkkelen ikke slettes først). Meskesteg-widgetene håndteres separat
    via _ny_widget_revisjon()."""
    for k in _ANDRE_PROFIL_WIDGET_NOKLER:
        st.session_state.pop(k, None)


def _init_state_for_profile(profil):
    """(Re)initialiserer redigerbare felter i session_state fra en valgt
    profil — kalles KUN når profilvalget faktisk har endret seg (eller når
    en korrupt/inkonsistent kandidat er reparert), slik at brukerens egne
    redigeringer innenfor samme profil ikke overskrives ved hver rerun.

    Widgetene initialiseres HERFRA — fra den allerede normaliserte
    `profil["mash_steps"]` — ALDRI omvendt (widgetene skal aldri kunne
    skrive en gammel verdi tilbake OVER en nettopp normalisert profil)."""
    _ny_widget_revisjon()
    _fjern_alle_profil_widget_state()
    st.session_state["prosess_mash_steps"] = [dict(s) for s in profil["mash_steps"]]
    st.session_state["prosess_boil_minutes"] = profil["boil_minutes"]
    st.session_state["prosess_sparge_method"] = profil["sparge_method"]
    st.session_state["prosess_brukernotater"] = profil.get("brukernotater", "")

    # Dekoksjon/dobbelmesk følger profilens DATA, slik at de overlever
    # forfremmelse til "egendefinert" og senere lasting.
    st.session_state["prosess_har_dekoksjon"] = bool(profil.get("decoction_steps"))
    st.session_state["prosess_har_reiterated"] = bool(profil.get("reiterated_mash"))
    # Alt panelet ikke selv redigerer (flere dekoksjonstrinn, navn, ukjente
    # felt) hentes herfra når den aktive profilen bygges opp igjen.
    st.session_state["prosess_kilde_profil"] = copy.deepcopy(profil)

    dek = (profil.get("decoction_steps") or [None])[0]
    st.session_state["prosess_dek_uttak"] = dek["uttak_liter"] if dek else None
    st.session_state["prosess_dek_fra"] = dek["fra_temp_c"] if dek else 63.0
    st.session_state["prosess_dek_til"] = dek["til_temp_c"] if dek else 70.0
    st.session_state["prosess_dek_koketid"] = dek["koketid_min"] if dek else 12

    rm = profil.get("reiterated_mash")
    st.session_state["prosess_mesk1_andel"] = rm["mesk_1_andel"] if rm else 0.5
    _sett_profil_widgets()


def _sett_profil_widgets():
    """Setter widgetverdiene EKSPLISITT fra profilen. Å bare slette nøklene
    er ikke nok i nettleseren: widgeten beholder samme identitet og sender
    sin gamle verdi tilbake, som da overskriver den lastede profilen."""
    ss = st.session_state
    ss["prosess_boil_minutes_input"] = int(ss["prosess_boil_minutes"])
    ss["prosess_sparge_method_input"] = ss["prosess_sparge_method"]
    ss["prosess_brukernotater_input"] = ss["prosess_brukernotater"]
    ss["prosess_dek_fra_input"] = float(ss["prosess_dek_fra"])
    ss["prosess_dek_til_input"] = float(ss["prosess_dek_til"])
    ss["prosess_dek_koketid_input"] = int(ss["prosess_dek_koketid"])
    ss["prosess_dek_auto"] = ss["prosess_dek_uttak"] is None
    if ss["prosess_dek_uttak"] is not None:
        ss["prosess_dek_uttak_input"] = float(ss["prosess_dek_uttak"])
    ss["prosess_mesk1_andel_input"] = float(ss["prosess_mesk1_andel"])


def _utfor_strukturendring(steg_liste, handling, indeks):
    """Endrer stegrekken på stedet. Kalles sist i panelet, se der."""
    if handling == "slett":
        steg_liste.pop(indeks)
    elif handling == "bytt":  # bytt plass på steget og det under
        steg_liste[indeks], steg_liste[indeks + 1] = steg_liste[indeks + 1], steg_liste[indeks]
    elif handling == "dupliser":
        # deepcopy: ukjente, nøstede felt skal ikke deles mellom stegene.
        steg_liste.insert(indeks + 1, copy.deepcopy(steg_liste[indeks]))
    elif handling == "legg_til":
        steg_liste.append({"temperatur": 66.0, "varighet": 20, "stegtype": INFUSJON, "kommentar": ""})
    else:
        raise ValueError(f"Ukjent strukturendring: {handling}")


def _bygg_aktiv_profil(process_id, navn, mal):
    """Setter sammen den FULLSTENDIGE, aktive prosessprofilen fra gjeldende
    session_state — dette er objektet som lagres med oppskriften og brukes
    av bryggedagsplanen. Ingredienslisten (malt/humle/gjær) er aldri en del
    av dette objektet."""
    profil = {
        "process_id": process_id,
        "navn": navn,
        "beskrivelse": mal.get("beskrivelse", ""),
        "vanskelighetsgrad": mal.get("vanskelighetsgrad", "Middels"),
        # Uavhengig kopi — aldri samme listeobjekt som session_state
        # (som live-widgets fortsetter å mutere på senere reruns).
        "mash_steps": [dict(s) for s in st.session_state["prosess_mash_steps"]],
        "sparge_method": st.session_state["prosess_sparge_method"],
        "boil_minutes": st.session_state["prosess_boil_minutes"],
        "decoction_steps": None,
        "reiterated_mash": None,
        "anbefalte_stiler": mal.get("anbefalte_stiler", []),
        "utstyrsbegrensninger": mal.get("utstyrsbegrensninger", ""),
        "forventet_paavirkning": mal.get("forventet_paavirkning", ""),
        "ekstra_tid_min": mal.get("ekstra_tid_min", 0),
        "brukernotater": st.session_state["prosess_brukernotater"],
    }
    kilde = st.session_state.get("prosess_kilde_profil") or {}
    if process_id == "egendefinert" and kilde.get("process_id") == "egendefinert":
        # Lastet egendefinert profil: behold metadata og ukjente felt.
        redigerbare = ("process_id", "navn", "mash_steps", "sparge_method",
                       "boil_minutes", "brukernotater", "decoction_steps", "reiterated_mash")
        profil = {**profil, **copy.deepcopy({k: v for k, v in kilde.items() if k not in redigerbare})}
    if st.session_state.get("prosess_har_dekoksjon"):
        # Editoren viser bare første trinn; øvrige trinn bæres uendret med.
        trinn = copy.deepcopy(kilde.get("decoction_steps") or [{}])
        trinn[0].update({
            "uttak_liter": st.session_state["prosess_dek_uttak"],
            "fra_temp_c": st.session_state["prosess_dek_fra"],
            "til_temp_c": st.session_state["prosess_dek_til"],
            "koketid_min": st.session_state["prosess_dek_koketid"],
        })
        profil["decoction_steps"] = trinn
    if st.session_state.get("prosess_har_reiterated"):
        profil["reiterated_mash"] = {
            **(kilde.get("reiterated_mash") or {}),
            "mesk_1_andel": st.session_state["prosess_mesk1_andel"],
        }
    return profil


def _render_laer_bro(sprak):
    """Kontekstuell Learn -> Plan-bro (issue #352): en kollapset expander
    rett over meskesteg-editoren som viser CHUNK-MASH-B/C fra den
    eksisterende, verifiserte Mesking-piloten — read-only, ingen
    mastery-kall (evaluate_answer/apply_answer), ingen ny lagringstilstand.
    Ugyldig pilotinnhold (PilotContentError) skal aldri krasje Bryggdag-
    fanen, samme mønster som ui/bryggeskole_panel.py."""
    with st.expander(t("prosess.laer_bro.tittel"), expanded=False):
        try:
            pilot = _pilot_mesking.read_pilot_file()
        except _pilot_mesking.PilotContentError:
            st.error(t("bryggeskole.feil.innhold_ugyldig"))
            return
        chunker = {c["id"]: c for c in pilot["chunks"]}
        for chunk_id in _LAER_BRO_CHUNK_IDER:
            st.markdown(_pilot_mesking.render_chunk(chunker[chunk_id], sprak)["text"])
        st.caption(t("prosess.laer_bro.footer"))


def render_process_panel(ctx, malt_database=None, humle_database=None):
    sprak = gjeldende_sprak()
    st.subheader(t("pr.tittel"))
    st.caption(t("pr.intro"))

    eq = last_equipment()
    total_malt_kg = sum(m.get("mengde", 0.0) for m in st.session_state.get("valgt_malt", []))
    stil_navn = ctx.get("brygger_stil", "").strip() or ctx["style_analysis"].get("stil", "")

    historisk = st.checkbox(
        t("pr.historisk"),
        key="prosess_historisk_autentisitet",
        help=t("pr.historisk.hjelp"),
    )

    anbefalt_id, begrunnelse = anbefal_prosess(
        stil_navn, ctx["recipe"]["stats"], total_malt_kg, eq,
        historisk_autentisitet=historisk, sprak=sprak,
    )
    anbefalt_navn = profilnavn_visning(hent_standardprofil(anbefalt_id)["navn"], sprak, anbefalt_id)
    st.info(t("pr.anbefalt", navn=anbefalt_navn) + "\n\n" + "\n".join(f"- {b}" for b in begrunnelse))

    profiler = tilgjengelige_profiler()
    id_til_navn = {p["process_id"]: p["navn"] for p in profiler}
    valgbare_id = list(id_til_navn.keys())

    # Panelets EGET utvalg (valgt_prosess_id/prosess_mash_steps) må resynkes
    # fra den faktisk lastede oppskriftens aktiv_prosessprofil hver gang en
    # NY/ANNEN oppskrift blir aktiv — ellers overskriver panelet (som kun
    # oppdager bytter via SIN EGEN selectbox) stille den nettopp lastede
    # profilen med hva som helst som lå igjen i session_state fra FØR
    # (se ui/sidebar.py, som setter aktiv_prosessprofil direkte ved lasting
    # uten å gå via denne selectboxen).
    _aktiv_oppskrift = st.session_state.get("_last_loaded_recipe")
    _raa_kandidat = st.session_state.get("aktiv_prosessprofil")
    _ny_oppskrift_lastet = st.session_state.get("_prosess_synced_for", "__aldri_synket__") != _aktiv_oppskrift

    # Selv UTEN at en ny oppskrift er lastet, kan aktiv_prosessprofil ha
    # blitt korrigert et annet sted (f.eks. ui/brewday_panel.py sin egen
    # normalisering) — eller være en rest fra FØR denne rettelsen fantes —
    # uten at panelets EGNE bytte-triggere fikk vite om det. Sammenlign
    # kandidaten mot sin egen normaliserte form: widgetene skal ALDRI vise
    # noe annet enn det den normaliserte profilen faktisk sier.
    _krever_reparasjon = False
    if _raa_kandidat and not _ny_oppskrift_lastet:
        _normalisert_sjekk = normaliser_prosessprofil(_raa_kandidat)
        if _normalisert_sjekk.get("mash_steps") != _raa_kandidat.get("mash_steps"):
            _krever_reparasjon = True

    if _ny_oppskrift_lastet or _krever_reparasjon:
        if _raa_kandidat:
            # normaliser_prosessprofil() er DEN ENE, felles kilden for å
            # gjøre en aktiv kandidat trygg — se modules/process_profiles.py.
            # For en kjent standardprofil (Hochkurz osv.) returnerer den
            # ALLTID standardmalens egne, kanoniske meskesteg — aldri det
            # som måtte ligge i session_state/en lagret fil fra før.
            _normalisert = normaliser_prosessprofil(_raa_kandidat)
            _start_id = _normalisert.get("process_id", "enkel_infusjon")
            _init_state_for_profile(_normalisert)
        else:
            _start_id = anbefalt_id
            _init_state_for_profile(hent_standardprofil(anbefalt_id))
        st.session_state["valgt_prosess_id"] = _start_id
        st.session_state["_prosess_forrige_id"] = _start_id
        st.session_state["_prosess_synced_for"] = _aktiv_oppskrift
        st.session_state.pop("_prosess_egendefinert_navn", None)
        if _start_id == "egendefinert":
            st.session_state["_prosess_egendefinert_navn"] = _normalisert.get("navn")
        if _krever_reparasjon:
            st.toast(t("pr.reparert"), icon="🛠️")

    # Språkbytte endrer valgtekstene i nedtrekkslistene. Nettleseren sender
    # ellers den GAMLE teksten tilbake ved neste interaksjon, og valget faller
    # til første alternativ. Sett derfor alle panelets widgetverdier på nytt.
    if st.session_state.get("_prosess_sprak", sprak) != sprak:
        _ny_widget_revisjon()
        _sett_profil_widgets()
        st.session_state["valgt_prosess_id"] = st.session_state["valgt_prosess_id"]
    st.session_state["_prosess_sprak"] = sprak

    # En "ventende" forfremmelse til Egendefinert (satt av redigerings-
    # deteksjonen lenger ned, i FORRIGE rerun) MÅ appliseres HER — FØR
    # selectboxen under instansieres. Streamlit tillater ikke å skrive til
    # st.session_state["valgt_prosess_id"] etter at widgeten med den nøkkelen
    # allerede er opprettet i SAMME kjøring.
    _pending_navn = st.session_state.pop("_prosess_pending_egendefinert_navn", None)
    if _pending_navn is not None:
        st.session_state["valgt_prosess_id"] = "egendefinert"
        st.session_state["_prosess_forrige_id"] = "egendefinert"
        st.session_state["_prosess_egendefinert_navn"] = _pending_navn

    # Tekstene til format_func slås opp FØR lambdaen (ikke inni den): lambdaen
    # kan kalles utenfor en skriptkjøring (f.eks. av AppTest), og ui.i18n.t
    # leser språket fra st.session_state ved kall.
    _anbefalt_suffiks = t("pr.anbefalt_suffiks")
    valgt_id = st.selectbox(
        t("pr.velg"),
        options=valgbare_id,
        format_func=lambda pid: profilnavn_visning(id_til_navn[pid], sprak, pid) + (_anbefalt_suffiks if pid == anbefalt_id else ""),
        key="valgt_prosess_id",
    )

    if st.session_state.get("_prosess_forrige_id") != valgt_id:
        _init_state_for_profile(hent_standardprofil(valgt_id))
        st.session_state["_prosess_forrige_id"] = valgt_id
        st.session_state.pop("_prosess_egendefinert_navn", None)

    mal = hent_standardprofil(valgt_id)
    navn_visning = st.session_state.get("_prosess_egendefinert_navn") or id_til_navn[valgt_id]

    info_col1, info_col2, info_col3 = st.columns(3)
    info_col1.metric(t("pr.vanskelighetsgrad"), vanskelighetsgrad_visning(mal["vanskelighetsgrad"], sprak))
    info_col2.metric(t("pr.ekstra_tid"), f"+{mal['ekstra_tid_min']} min" if mal["ekstra_tid_min"] else "—")
    info_col3.metric(t("pr.skyllemetode"), sparge_navn(st.session_state["prosess_sparge_method"], sprak))

    if mal.get("beskrivelse"):
        st.caption(profiltekst_visning("beskrivelse", mal["beskrivelse"], valgt_id, sprak))
    if mal.get("utstyrsbegrensninger"):
        st.caption(t("pr.utstyr", x=profiltekst_visning("utstyrsbegrensninger", mal["utstyrsbegrensninger"], valgt_id, sprak)))
    if mal.get("forventet_paavirkning"):
        st.caption(t("pr.paavirkning", x=profiltekst_visning("forventet_paavirkning", mal["forventet_paavirkning"], valgt_id, sprak)))

    _render_laer_bro(gjeldende_sprak())

    # ── Redigerbare meskesteg ────────────────────────────────────────────
    # Widgetnøklene bærer revisjonsnummeret (_process_widget_revision) —
    # se _ny_widget_revisjon(). Dette garanterer at widgetene ALLTID
    # rendres fra den (eventuelt nettopp reparerte) prosess_mash_steps satt
    # over, og aldri kan vise en fysisk gjenværende, gammel widget-verdi.
    revisjon = st.session_state.get("_process_widget_revision", 0)
    _stegtype_navn = {k: t(f"pp.stegtype.{k}") for k in _STEGTYPE_KEYS}
    with st.expander(t("pr.meskesteg"), expanded=False):
        steg_liste = st.session_state["prosess_mash_steps"]
        endring = None  # (handling, indeks), utføres nederst i panelet
        for i, steg in enumerate(steg_liste):
            c1, c2, c3, c4, c5, c6, c7, c8 = st.columns([1, 1, 1.3, 2.2, 0.45, 0.45, 0.45, 0.45])
            steg["temperatur"] = c1.number_input(
                t("pr.temp"), min_value=30.0, max_value=100.0, step=0.5,
                value=float(steg["temperatur"]), key=f"mash_temp_{revisjon}_{i}",
            )
            steg["varighet"] = c2.number_input(
                t("pr.min"), min_value=1, max_value=180, step=5,
                value=int(steg["varighet"]), key=f"mash_time_{revisjon}_{i}",
            )
            steg["stegtype"] = c3.selectbox(
                t("pr.type"), options=_STEGTYPE_KEYS,
                format_func=lambda k: _stegtype_navn[k],
                index=_STEGTYPE_KEYS.index(steg["stegtype"]) if steg["stegtype"] in _STEGTYPE_KEYS else 0,
                key=f"mash_type_{revisjon}_{i}",
            )
            # Standardprofilens kommentar vises i valgt språk, men det LAGREDE
            # steget beholder sin norske tekst så lenge brukeren ikke har
            # endret den (datakontrakten er uendret). Språket inngår i
            # widgetnøkkelen slik at et språkbytte gir en fersk widget i
            # riktig språk i stedet for å beholde den gamle visningsteksten.
            _lagret_kommentar = steg.get("kommentar", "")
            _vist_kommentar = mesketrinn_kommentar_visning(_lagret_kommentar, valgt_id, sprak)
            _ny_kommentar = c4.text_input(
                t("pr.kommentar"), value=_vist_kommentar, key=f"mash_comment_{revisjon}_{i}_{sprak}",
            )
            steg["kommentar"] = _lagret_kommentar if _ny_kommentar == _vist_kommentar else _ny_kommentar
            if c5.button("⬆️", key=f"mash_up_{revisjon}_{i}", help=t("pr.flytt_opp"),
                         disabled=i == 0):
                endring = ("bytt", i - 1)
            if c6.button("⬇️", key=f"mash_down_{revisjon}_{i}", help=t("pr.flytt_ned"),
                         disabled=i == len(steg_liste) - 1):
                endring = ("bytt", i)
            if c7.button("📄", key=f"mash_dup_{revisjon}_{i}", help=t("pr.dupliser_steg")):
                endring = ("dupliser", i)
            if c8.button("🗑️", key=f"mash_delete_{revisjon}_{i}", help=t("pr.fjern_steg"),
                         disabled=len(steg_liste) == 1):
                endring = ("slett", i)

        if st.button(t("pr.legg_til_steg"), key="prosess_legg_til_steg"):
            endring = ("legg_til", None)

    # Modellverdien brukes bare hvis widgeten ikke alt har en verdi (se
    # _sett_profil_widgets) -- derfor ingen value=/index= på disse.
    st.session_state.setdefault("prosess_boil_minutes_input", int(st.session_state["prosess_boil_minutes"]))
    st.session_state["prosess_boil_minutes"] = st.number_input(
        t("pr.total_koketid"),
        min_value=30, max_value=180, step=5,
        key="prosess_boil_minutes_input",
    )
    st.session_state.setdefault("prosess_sparge_method_input", st.session_state["prosess_sparge_method"])
    st.session_state["prosess_sparge_method"] = st.selectbox(
        t("pr.skyllemetode"),
        options=_SPARGE_KEYS,
        format_func=lambda k: sparge_navn(k, sprak),
        key="prosess_sparge_method_input",
    )

    # ── Dekoksjon ────────────────────────────────────────────────────────
    if st.session_state.get("prosess_har_dekoksjon"):
        with st.expander(t("pr.dek_tittel"), expanded=False):
            vann_est = beregn_vann(total_malt_kg, ctx["volum"], st.session_state["prosess_boil_minutes"], eq,
                                    sparge_method=st.session_state["prosess_sparge_method"])
            d1, d2, d3 = st.columns(3)
            st.session_state.setdefault("prosess_dek_fra_input", float(st.session_state["prosess_dek_fra"]))
            st.session_state.setdefault("prosess_dek_til_input", float(st.session_state["prosess_dek_til"]))
            st.session_state.setdefault("prosess_dek_koketid_input", int(st.session_state["prosess_dek_koketid"]))
            fra = d1.number_input(t("pr.dek_fra"), min_value=30.0, max_value=90.0, step=0.5,
                                   key="prosess_dek_fra_input")
            til = d2.number_input(t("pr.dek_til"), min_value=30.0, max_value=100.0, step=0.5,
                                   key="prosess_dek_til_input")
            koketid_dek = d3.number_input(t("pr.dek_koketid"), min_value=5, max_value=30, step=1,
                                           key="prosess_dek_koketid_input")
            st.session_state["prosess_dek_fra"] = fra
            st.session_state["prosess_dek_til"] = til
            st.session_state["prosess_dek_koketid"] = koketid_dek

            foreslatt = beregn_dekoksjon_uttak(vann_est["mash_vann_l"], fra, til)
            st.session_state.setdefault("prosess_dek_auto", st.session_state["prosess_dek_uttak"] is None)
            bruk_auto = st.checkbox(t("pr.dek_auto"), key="prosess_dek_auto")
            if bruk_auto:
                st.session_state["prosess_dek_uttak"] = None
                st.metric(t("pr.dek_foreslatt"), f"{foreslatt:.2f} L")
            else:
                st.session_state.setdefault(
                    "prosess_dek_uttak_input", float(st.session_state["prosess_dek_uttak"] or foreslatt))
                st.session_state["prosess_dek_uttak"] = st.number_input(
                    t("pr.dek_manuell"), min_value=0.0, max_value=50.0, step=0.5,
                    key="prosess_dek_uttak_input",
                )

    # ── Reiterated mash ──────────────────────────────────────────────────
    if st.session_state.get("prosess_har_reiterated"):
        with st.expander(t("pr.rm_tittel"), expanded=False):
            st.session_state.setdefault("prosess_mesk1_andel_input", float(st.session_state["prosess_mesk1_andel"]))
            andel = st.slider(
                t("pr.rm_andel"), min_value=0.1, max_value=0.9, step=0.05,
                key="prosess_mesk1_andel_input",
            )
            st.session_state["prosess_mesk1_andel"] = andel
            flyt = beregn_reiterated_mash(total_malt_kg, andel, eq, sprak)
            st.markdown(t(
                "pr.rm_flyt", m1=f"{flyt['malt_1_kg']:.2f}", v1=f"{flyt['vann_mesk_1_l']:.1f}",
                w1=f"{flyt['vort_1_l']:.1f}", m2=f"{flyt['malt_2_kg']:.2f}",
                v2=f"{flyt['vann_mesk_2_l']:.1f}", w2=f"{flyt['vort_2_l']:.1f}",
            ))
            for v in flyt["varsler"]:
                st.warning(v)

    # ── Utstyrsvarsler ───────────────────────────────────────────────────
    aktiv_profil = _bygg_aktiv_profil(valgt_id, navn_visning, mal)
    for varsel in sjekk_utstyrsbegrensninger(aktiv_profil, total_malt_kg, eq, sprak):
        st.warning(f"⚠️ {varsel}")

    # ── Humletid som overstiger total koketid ───────────────────────────
    # En humle kan ikke fysisk få lengre kontakt med kokende vørter enn
    # selve koken varer — endres total koketid (over) eller bryggemåte
    # til noe kortere enn en allerede valgt humles egen tid, er den
    # tilsetningen ikke lenger gjennomførbar som oppgitt. Muterer ALDRI
    # oppskriften automatisk — kun et varsel, brukeren avgjør selv om
    # humletiden eller koketiden skal justeres (se også
    # ui/brewday_panel.py, som viser konsekvensen i IBU-tallene).
    _total_koketid = st.session_state["prosess_boil_minutes"]
    _humle_over_koketid = [
        h for h in st.session_state.get("valgt_humle", [])
        if h.get("tid", 0) > _total_koketid
    ]
    if _humle_over_koketid:
        _humle_navn = ", ".join(
            f"{(humle_database or {}).get(h['id'], {}).get('display_name', h['id'])} ({h['tid']} min)"
            for h in _humle_over_koketid
        )
        st.warning(t(
            "pr.humle_over_varsel", n=len(_humle_over_koketid),
            koketid=_total_koketid, navn=_humle_navn,
        ))

    st.session_state.setdefault("prosess_brukernotater_input", st.session_state["prosess_brukernotater"])
    st.session_state["prosess_brukernotater"] = st.text_area(
        t("pr.notater"),
        key="prosess_brukernotater_input", height=80,
    )
    aktiv_profil["brukernotater"] = st.session_state["prosess_brukernotater"]

    # ── Rerun: strukturendring eller forfremmelse til Egendefinert ──────
    # Begge utføres HER, etter at alle widgetene over er lest: st.rerun() midt
    # i panelet forkaster verdier fra widgets som ennå ikke er tegnet.
    #
    # Standardprofiler er BEVISST alltid kanoniske (se
    # modules/process_profiles.py), så enhver redigering av en standard-
    # profil ville blitt overskrevet av normaliser_prosessprofil(). Ved
    # avvik i et strukturelt felt forfremmes profilen derfor til en
    # Egendefinert-variant ("Egendefinert – basert på X"). Etter en
    # strukturendring skjer forfremmelsen i neste kjøring.
    if endring is not None:
        _utfor_strukturendring(st.session_state["prosess_mash_steps"], *endring)
        _ny_widget_revisjon()
        st.rerun()

    if avviker_fra_standardprofil(aktiv_profil):
        # IKKE skriv til st.session_state["valgt_prosess_id"] her —
        # selectboxen med den nøkkelen er allerede instansiert denne
        # kjøringen. Legg igjen en "ventende" markør som appliseres FØR
        # selectboxen instansieres i NESTE kjøring (se toppen av funksjonen).
        _nytt_navn = f"Egendefinert – basert på {navn_visning}"
        st.session_state["_prosess_pending_egendefinert_navn"] = _nytt_navn
        # Ferske kommentarfelt: ellers holder widgetene den OVERSATTE teksten
        # (engelsk UI), som da ville blitt lagret som brukerens egen.
        _ny_widget_revisjon()
        st.toast(
            t("pr.redigering_oppdaget", navn=profilnavn_visning(_nytt_navn, sprak, "egendefinert")),
            icon="✏️",
        )
        st.rerun()

    st.session_state["aktiv_prosessprofil"] = aktiv_profil
    return aktiv_profil
