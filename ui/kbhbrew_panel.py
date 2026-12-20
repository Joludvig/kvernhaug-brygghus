# ui/kbhbrew_panel.py
"""
PRI 3B2 -- minimal Streamlit-UI for den nye Core `.kbhbrew` V1-arbeids-
flyten (docs/development/CORE_KBHBREW_V1.md), koblet til den allerede
merged/testede PRI 3B1-motoren (modules/kbhbrew.py) og lagringen
(modules/kbhbrew_storage.py). Tre smale, eksplisitte handlinger:

  1. render_kbhbrew_create_panel() -- kalles fra ui/brewday_panel.py.
     Fryser gjeldende oppskrift/utstyr/spådde verdier som et NYTT,
     historisk brygg -- KUN på eksplisitt knappeklikk, aldri bare fordi
     Bryggdag-fanen rendres/rerendres. En input-sikkerhets-preflight
     (Chief review, PR #30 blocker 3) nekter opprettelsen -- viser en
     tydelig feil, skriver ingenting -- hvis utstyrsprofilen ikke er
     bekreftet lagret, eller hvis oppskriften refererer en malt-/humle-/
     gjær-ID som ikke finnes i gjeldende masterdata.
  2. render_kbhbrew_import_panel() -- kalles fra app.py under
     "🔧 Verktøy". Opplasting -> forhåndsvisning (parse_kbhbrew_json,
     skriver ingenting) -> eksplisitt "Importer brygg" (kbhbrew_storage.
     importer_kbhbrew(), som selv håndhever duplikat-/DEMO_MODE-policy).
  3. render_kbhbrew_export_panel() -- kalles fra app.py under
     "🔧 Verktøy". Kilde er UTELUKKENDE hent_alle_brews() (den NYE Core
     V1-butikken) -- rører aldri recipes/_logs/ (legacy).

Ingen ny snapshot-/valideringslogikk bygges her -- alt kaller inn i den
eksisterende, testede motoren/lagringslaget. Rene formaterings-/
utvalgshjelpere (predicted-bygging, eksport-label/-filnavn) er flyttet
til modules/kbhbrew_ui.py, slik at de kan enhetstestes uten en
Streamlit-kontekst (se tests/test_kbhbrew_ui_helpers.py).

App A1 (issue #170) -- `_AKTIV_BREW_ID_NOKKEL` er PROMOTERT fra en
ren visnings-bekreftelse til det eneste in-session målet Bryggdag Steg
4/5 sine målefelt (ui/brewday_panel.py) og Brygghistorikk-forvalget
(ui/kbhbrew_history_panel.py) leser/skriver via aktiv_brew_id()/
sett_aktiv_brew_id() under. _sinkroniser_aktiv_brew_mot_oppskrift()
ugyldiggjør pekeren FØR noen av de to leser den i en gitt kjøring, hvis
gjeldende oppskrifts identitet ikke lenger matcher det aktive bryggets
egen `recipeId` -- se modules/kbhbrew_ui.py::aktiv_brew_matcher_recipe().
"""
import json

import streamlit as st

from config import DEMO_MODE
from modules.equipment import equipment_kilde_er_lagret, lagre_equipment, last_equipment
from modules.kbh_contract import UgyldigOppskriftForEksport
from modules.kbhbrew import UgyldigKbhbrewForImport, parse_kbhbrew_json
from modules.kbhbrew_storage import (
    eksporter_kbhbrew,
    hent_alle_brews,
    hent_brew,
    importer_kbhbrew,
    opprett_og_lagre_ny_brew,
)
from modules.kbhbrew_ui import (
    aktiv_brew_matcher_recipe,
    bygg_brew_eksport_filnavn,
    bygg_predicted_fra_ctx,
    manglende_ingrediens_ider,
    sorter_brews_for_eksport,
)
from ui.i18n import t

_AKTIV_BREW_ID_NOKKEL = "_aktiv_kbhbrew_brew_id"
_IMPORT_FIL_ID_NOKKEL = "kbhbrew_import_preview_file_id"
_VIS_UTSTYR_SNARVEI_NOKKEL = "_vis_kbhbrew_utstyr_bekreft_snarvei"


def _brew_oppskrift_navn(brew):
    """App A4-4 (issue #248) -- felles kilde for et brygg sitt
    brukervendte visningsnavn: ALLTID fra det aktuelle brygget sitt EGET,
    frosne snapshot (`brew["snapshot"]["recipe"]["navn"]`), aldri fra
    gjeldende editor-/session-tilstand (`_last_loaded_recipe` m.fl.) --
    et gammelt/importert/aktivt brygg skal beskrive SEG SELV, uansett
    hva som for øvrig er lastet i Bryggkortet akkurat nå.

    Chief review (PR #249, review 5190987416) -- `_skann_alle_brews()` i
    modules/kbhbrew_storage.py godtar enhver dekodet dict med en truthy
    `brewId`, og validerer IKKE at `snapshot`/`snapshot.recipe` faktisk
    er dict-er eller at `navn` er en brukbar streng. Denne hjelperen må
    derfor sjekke type explisitt i HVERT lag (brew/snapshot/recipe/navn)
    før den kjeder .get()-kall videre -- ellers krasjer UI-et på et
    legacy/korrupt lokalt brygg (f.eks. snapshot="bad" eller
    recipe=None). Faller ALLTID trygt tilbake til
    `kbhbrew.oppskrift_ukjent_fallback` i stedet, uten å røre selve
    lagrings-/valideringslogikken i modules/kbhbrew_storage.py."""
    if not isinstance(brew, dict):
        return t("kbhbrew.oppskrift_ukjent_fallback")
    snapshot = brew.get("snapshot")
    if not isinstance(snapshot, dict):
        return t("kbhbrew.oppskrift_ukjent_fallback")
    recipe = snapshot.get("recipe")
    if not isinstance(recipe, dict):
        return t("kbhbrew.oppskrift_ukjent_fallback")
    navn = recipe.get("navn")
    if not isinstance(navn, str) or not navn.strip():
        return t("kbhbrew.oppskrift_ukjent_fallback")
    return navn


def aktiv_brew_id():
    """Nøytral, delt leser for `_AKTIV_BREW_ID_NOKKEL` -- App A1 (issue
    #170) sitt "eneste in-session mål for Bryggdag-målinger". Andre
    moduler (ui/brewday_panel.py, ui/kbhbrew_history_panel.py) leser/
    skriver denne UTELUKKENDE via denne og sett_aktiv_brew_id() i stedet
    for å kjenne til selve nøkkelstrengen, slik at identitetskontrakten
    forblir definert ETT sted."""
    return st.session_state.get(_AKTIV_BREW_ID_NOKKEL)


def sett_aktiv_brew_id(brew_id):
    """Skriver (eller, med `brew_id` som en falsy verdi, fjerner) det
    aktive brygg-målet. Samme peker som "▶️ Start nytt brygg" allerede
    setter -- kalt herfra også når Brygghistorikk-panelet eksplisitt
    velger et ANNET brygg (issue #170 "Identity safety": Steg 4/5 og
    Historikk skal aldri stille være uenige om målet)."""
    if brew_id:
        st.session_state[_AKTIV_BREW_ID_NOKKEL] = brew_id
    else:
        st.session_state.pop(_AKTIV_BREW_ID_NOKKEL, None)


def _sinkroniser_aktiv_brew_mot_oppskrift():
    """Selvhelbreder/ugyldiggjør `_AKTIV_BREW_ID_NOKKEL` FØR noe annet i
    Bryggdag-fanen (Steg 4/5-målefeltene, Brygghistorikk-forvalget) leser
    den i DENNE kjøringen (App A1, issue #170 "Identity safety"):

      - brygget finnes ikke lenger lokalt (slettet utenfor økten) --
        selvhelbreder (eksisterende oppførsel, uendret);
      - gjeldende oppskrifts identitet (`_last_loaded_recipe_file`,
        samme peker som `ui/kbhbrew_panel.py:105` allerede bruker som
        `recipe_id` ved opprettelse) matcher IKKE lenger det aktive
        bryggets EGEN `recipeId` -- et oppskriftsbytte/import skal ALDRI
        la påfølgende Steg 4/5-målinger stille feste seg til et brygg
        fra en ANNEN oppskrift.

    Returnerer det (fortsatt gyldige) aktive brygg-objektet, eller None
    -- ALDRI en exception, samme "ren self-heal"-prinsipp som før."""
    brew_id = aktiv_brew_id()
    if not brew_id:
        return None
    brew = hent_brew(brew_id)
    if brew is None or not aktiv_brew_matcher_recipe(brew, st.session_state.get("_last_loaded_recipe_file")):
        sett_aktiv_brew_id(None)
        return None
    return brew


def render_kbhbrew_create_panel(ctx, malt_database, humle_database, gjaer_database):
    """Ett eksplisitt "Start nytt brygg"-knappeklikk fryser `ctx["recipe"]`
    (allerede bygget av modules/recipe_context.py::bygg_recipe_context()
    for DENNE renderingen -- samme gjeldende oppskrift Bryggdag-fanen
    allerede viser) + gjeldende utstyrsprofil + predicted-verdier som et
    NYTT Core V1-brygg, via den eksisterende 3B1-lagringen. Skjules helt
    i DEMO_MODE (persistent skriving), samme mønster som "Lagre
    endringer"-seksjonen i ui/recipe_card.py.

    `brewId`-en til sist opprettede brygg beholdes i session_state
    (`_AKTIV_BREW_ID_NOKKEL`). Opprinnelig (PRI 3B2) KUN for en
    vedvarende bekreftelse på tvers av senere reruns -- App A1 (issue
    #170) PROMOTERER den samme nøkkelen til det eneste in-session målet
    Steg 4/5 sine målefelt og Brygghistorikk-forvalget skriver til/leser
    fra (se aktiv_brew_id()/sett_aktiv_brew_id() over). Den hindrer
    fortsatt ALDRI et NYTT, eksplisitt klikk fra å opprette et NYTT
    batch (flere reelle brygg fra samme oppskrift er gyldig historikk,
    se issue). Selve dedupliseringen mot en utilsiktet Streamlit-rerun
    følger av at opprettelsen kun kan nås inne i `if st.button(...)`-
    blokken -- `st.button()` returnerer kun True i akkurat den kjøringen
    knappen faktisk ble trykket i."""
    if DEMO_MODE:
        return

    st.markdown(f"**{t('kbhbrew.start_ny_brew_tittel')}**")
    st.caption(t("kbhbrew.start_ny_brew_beskrivelse"))
    if st.button("▶️ Start nytt brygg", key="kbhbrew_start_ny_brew_btn"):
        manglende = manglende_ingrediens_ider(
            ctx.get("recipe"), malt_database, humle_database, gjaer_database,
        )
        if not equipment_kilde_er_lagret():
            st.error(
                "❌ Kunne ikke starte nytt brygg — fant ingen bekreftet utstyrsprofil "
                "(mangler eller korrupt). En ubekreftet standardprofil skal aldri fryses "
                "som om den var ditt faktiske utstyr. Gå til «🔧 Verktøy» → «⚙️ "
                "Utstyrsprofil» og trykk «💾 Lagre utstyrsprofil» først."
            )
            st.session_state[_VIS_UTSTYR_SNARVEI_NOKKEL] = True
        elif manglende:
            st.error(t("kbhbrew.manglende_ingrediens_feil", ider=", ".join(manglende)))
        else:
            try:
                brew = opprett_og_lagre_ny_brew(
                    ctx.get("recipe"), malt_database, humle_database, gjaer_database,
                    last_equipment(), bygg_predicted_fra_ctx(ctx),
                    recipe_id=st.session_state.get("_last_loaded_recipe_file"),
                )
            except UgyldigOppskriftForEksport as e:
                st.error(f"❌ Kunne ikke starte nytt brygg — oppskriften er ikke gyldig for eksport: {e}")
            else:
                sett_aktiv_brew_id(brew["brewId"])
                st.toast(t("kbhbrew.nytt_brygg_toast", oppskriftsnavn=_brew_oppskrift_navn(brew)), icon="🍺")

    # App A4-2 (issue #244) -- fjerner første-gangs-dødvekten fra sikkerhets-
    # sperren over UTEN å svekke den: sperren ("if not equipment_kilde_er_lagret()")
    # forblir uendret og nekter fortsatt en .kbhbrew-opprettelse mot en ubekreftet
    # standardprofil. Denne knappen er KUN en eksplisitt snarvei til den samme,
    # allerede eksisterende lagringsveien (lagre_equipment(last_equipment())) som
    # ui/equipment_panel.py sin "💾 Lagre utstyrsprofil" bruker -- ingen ny
    # utstyrsmodell, ingen ny sperrelogikk. Flagget må leve i session_state (ikke
    # bare nestes inne i "if st.button(...)"-blokken over) fordi selve
    # bekreftelsesklikket trigger en NY rendering der "▶️ Start nytt brygg" sin
    # egen st.button() på nytt returnerer False -- uten flagget ville rendering av
    # DENNE knappen (og dermed klikket på den) aldri nå frem. Flagget skjules
    # automatisk igjen så snart equipment_kilde_er_lagret() blir True (enten via
    # denne snarveien eller via selve Verktøy-panelet) -- brukeren må uansett
    # trykke "▶️ Start nytt brygg" på nytt for faktisk å opprette et brygg.
    if st.session_state.get(_VIS_UTSTYR_SNARVEI_NOKKEL) and not equipment_kilde_er_lagret():
        st.caption(t("kbhbrew.bekreft_standardutstyr_hjelp"))
        if st.button(t("kbhbrew.bekreft_standardutstyr_btn"), key="kbhbrew_bekreft_standardutstyr_btn"):
            lagre_equipment(last_equipment())
            st.session_state.pop(_VIS_UTSTYR_SNARVEI_NOKKEL, None)
            st.toast(t("kbhbrew.standardutstyr_bekreftet_ok"), icon="⚙️")
            st.rerun()

    aktiv_brew = _sinkroniser_aktiv_brew_mot_oppskrift()
    if aktiv_brew is not None:
        # App A3 (issue #237, fiks A3-2) -- "aktiv" er tidligere brukt BÅDE
        # om denne øktens Bryggdag-skrivemål OG om brygget sin egen lagrede
        # status: active. Teksten skiller nå eksplisitt mellom de to: selve
        # skrivemålet ("skriver til") og den lagrede statusen (samme
        # brew_history.status.*-nøkler som Brygghistorikk-panelet selv
        # bruker) vises som to atskilte deler -- et Ferdig/Forkastet brygg
        # skal ALDRI kunne fremstå som om det har lagringsstatus "Aktiv"
        # bare fordi det er denne øktens gjeldende mål (se docs/development/
        # app_a3_state_orientation_preflight.md Section 8, funn A3-2).
        st.success(
            t("kbhbrew.skriver_til", oppskriftsnavn=_brew_oppskrift_navn(aktiv_brew), opprettet=aktiv_brew.get("createdAt", "-"))
            + "  ·  " + t("brew_history.status_label") + ": **"
            + t(f"brew_history.status.{aktiv_brew.get('status')}") + "**"
        )


def render_kbhbrew_import_panel():
    """Trygg opplasting -> forhåndsvisning -> eksplisitt import, speiler
    det allerede etablerte .kbhrecipe-mønsteret i ui/sidebar.py.
    `kbhbrew_import_preview_tekst` bevarer den RÅ, allerede analyserte
    filteksten kun for å sende akkurat den samme teksten videre til
    `importer_kbhbrew()` ved bekreftelse -- forhåndsvisningen alene
    skriver aldri noe."""
    if DEMO_MODE:
        st.info("Import av .kbhbrew-filer er deaktivert i demo-modus.")
        return

    st.write("---")
    st.subheader("📦 Importer .kbhbrew-fil")
    st.caption(t("kbhbrew.import_beskrivelse"))

    kbhbrew_fil = st.file_uploader(
        "Velg .kbhbrew-fil", type=["kbhbrew"], key="kbhbrew_import_uploader",
        label_visibility="collapsed",
    )

    # Samme forsvar som ui/sidebar.py sin .kbhrecipe-import (Chief review-fiks
    # PR #5): enhver endring i opplasterens tilstand (ny/fjernet fil)
    # ugyldiggjør en gammel forhåndsvisning/feil FØR den i det hele tatt vurderes
    # vist under.
    _fil_id = getattr(kbhbrew_fil, "file_id", None) if kbhbrew_fil is not None else None
    if st.session_state.get(_IMPORT_FIL_ID_NOKKEL) != _fil_id:
        st.session_state.pop("kbhbrew_import_preview", None)
        st.session_state.pop("kbhbrew_import_preview_tekst", None)
        st.session_state.pop("kbhbrew_import_feil", None)
        st.session_state[_IMPORT_FIL_ID_NOKKEL] = _fil_id

    if st.button("🔍 Analyser .kbhbrew-fil", key="kbhbrew_analyser_btn"):
        if kbhbrew_fil is None:
            st.warning("Velg en fil først.")
        else:
            try:
                kbhbrew_tekst = kbhbrew_fil.getvalue().decode("utf-8")
            except UnicodeDecodeError:
                st.session_state["kbhbrew_import_preview"] = None
                st.session_state["kbhbrew_import_feil"] = "Filen er ikke gyldig UTF-8-tekst."
            else:
                try:
                    preview = parse_kbhbrew_json(kbhbrew_tekst)
                except UgyldigKbhbrewForImport as e:
                    st.session_state["kbhbrew_import_preview"] = None
                    st.session_state["kbhbrew_import_feil"] = e.melding
                else:
                    st.session_state["kbhbrew_import_preview"] = preview
                    st.session_state["kbhbrew_import_preview_tekst"] = kbhbrew_tekst
                    st.session_state["kbhbrew_import_feil"] = None

    kbhbrew_feil = st.session_state.get("kbhbrew_import_feil")
    if kbhbrew_feil:
        st.error(f"❌ {kbhbrew_feil}")

    preview = st.session_state.get("kbhbrew_import_preview")
    if preview:
        snapshot_recipe = (preview.get("snapshot") or {}).get("recipe") or {}
        st.markdown("**Forhåndsvisning:**")
        st.caption(f"📛 Oppskrift: **{snapshot_recipe.get('navn', '(ukjent)')}**")
        st.caption(f"📅 Opprettet: **{preview.get('createdAt', '-')}**")
        if preview.get("brewedAt"):
            st.caption(f"🍺 Brygget: **{preview['brewedAt']}**")
        st.caption(f"🏷️ Status: **{preview.get('status')}**")
        st.caption(f"🆔 Origin-ID: `{preview.get('originBrewId')}`")

        if st.button("✅ Importer brygg", key="kbhbrew_bekreft_btn"):
            resultat = importer_kbhbrew(st.session_state.get("kbhbrew_import_preview_tekst"))
            if resultat.get("duplicate"):
                st.warning(
                    f"⚠️ Dette brygget (origin-ID `{resultat['originBrewId']}`) "
                    "er allerede importert lokalt — ingenting ble skrevet."
                )
            elif resultat.get("ok"):
                st.success(t("kbhbrew.import_bekreftet", oppskriftsnavn=_brew_oppskrift_navn(resultat.get("brew"))))
                st.session_state.pop("kbhbrew_import_preview", None)
                st.session_state.pop("kbhbrew_import_preview_tekst", None)
                st.session_state.pop("kbhbrew_import_feil", None)
                st.session_state.pop(_IMPORT_FIL_ID_NOKKEL, None)


def render_kbhbrew_export_panel():
    """Kilde er UTELUKKENDE hent_alle_brews() (den NYE Core V1-butikken)
    -- rører ALDRI recipes/_logs/ (legacy, uendret via
    modules/recipe_storage.py). Selve nedlastingsknappen genererer kun
    innhold i minnet ved rendring (samme mønster som .kbhrecipe-eksporten
    i ui/recipe_card.py) -- ingen fil skrives til disk av at panelet
    rendres."""
    if DEMO_MODE:
        st.info("Eksport av .kbhbrew-filer er deaktivert i demo-modus.")
        return

    st.write("---")
    st.subheader("📥 Eksporter lagret .kbhbrew-brygg")
    brews = hent_alle_brews()
    if not brews:
        st.caption(t("kbhbrew.export_tomt"))
        return

    valg = sorter_brews_for_eksport(brews)
    etiketter = dict(valg)
    brew_id = st.selectbox(
        "Velg brygg", options=[bid for bid, _ in valg],
        format_func=lambda bid: etiketter[bid],
        key="kbhbrew_eksport_valgt_id",
        persist_state="session",
    )
    if st.button("📦 Eksporter valgt brygg (.kbhbrew)", key="kbhbrew_eksport_btn"):
        try:
            konvolutt = eksporter_kbhbrew(brew_id)
        except ValueError as e:
            st.error(f"❌ Kunne ikke eksportere brygg: {e}")
        else:
            fil_navn = bygg_brew_eksport_filnavn(brews.get(brew_id), brew_id)
            st.download_button(
                label="📥 Last ned .kbhbrew",
                data=json.dumps(konvolutt, ensure_ascii=False, indent=2),
                file_name=fil_navn,
                mime="application/json",
                key="kbhbrew_eksport_last_ned_btn",
            )
