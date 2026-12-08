"""Urenoverzicht apotheek: notities -> AI -> controle -> Excel in het vaste format."""

import json
import re
import time as clock
from datetime import date, datetime, time

import pandas as pd
import requests
import streamlit as st

import uren_core as uc

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"
FALLBACK = ["gemini-flash-latest", "gemini-2.5-flash"]

PROMPT = """Je zet werknotities van een bezorger van een apotheek om naar gestructureerde diensten.
De notities gaan over de periode {start} t/m {eind}. Gebruik het jaar dat bij die periode past.

Elke regel in de notities is meestal één dienst, bijvoorbeeld:
"Maandag 30 november: 17:15 tot 20:15 (15 stops) 0 N.T spoed 1"
- Begin- en eindtijd staan na de datum.
- Tussen haakjes staat het aantal stops, soms met een opmerking (bijv. "auto ophalen").
- Het getal vóór "N.T" is het aantal adressen waar niemand thuis was.
- "spoed" (meestal avond) of "route" (overdag), gevolgd door een nummer, bijv. "1", "2", "1 & 2", "2/3".
- "+1 uur" of iets vergelijkbaars betekent extra uren bovenop de tijden.

Regels:
- Verzin niets. Ontbreekt een getal, gebruik dan null.
- Neem opmerkingen tussen haakjes letterlijk over in "opmerking" (zonder het aantal stops).
- Typfouten zoals "stopts" of "N.t" gewoon goed interpreteren.

Geef alleen JSON: een lijst met objecten met precies deze velden:
{{"datum": "YYYY-MM-DD", "start": "HH:MM", "eind": "HH:MM", "stops": int|null, "nt": int|null,
"soort": "spoed"|"route", "nummer": "tekst", "extra_uren": getal, "opmerking": "tekst"}}

Notities:
{notities}"""


@st.cache_data(ttl=3600, show_spinner=False)
def modellen(key: str) -> list:
    try:
        r = requests.get(LIST_URL, headers={"x-goog-api-key": key}, timeout=20)
        r.raise_for_status()
    except Exception:
        return []
    namen = []
    for m in r.json().get("models", []):
        n = m.get("name", "").replace("models/", "")
        if "generateContent" in m.get("supportedGenerationMethods", []) and "flash" in n and not any(
                x in n for x in ["image", "tts", "audio", "live", "embedding", "exp", "preview"]):
            namen.append(n)

    def versie(n):
        g = re.findall(r"\d+(?:\.\d+)?", n)
        return float(g[0]) if g else 0.0

    # Voor deze eenvoudige omzettaak: snelle lite-modellen eerst, daarna de rest (nieuwste eerst)
    return sorted(set(namen), key=lambda n: ("lite" not in n, -versie(n), len(n)))


def vraag_gemini(prompt: str) -> str:
    key = st.secrets.get("GEMINI_API_KEY", "")
    if not key:
        raise RuntimeError("Geen GEMINI_API_KEY gevonden in de Streamlit-secrets.")
    laatst = st.session_state.get("uren_model")
    kandidaten = list(dict.fromkeys(([laatst] if laatst else []) + modellen(key)[:4] + FALLBACK))[:5]
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    fouten = []
    for model in kandidaten:
        try:
            r = requests.post(API_URL.format(model=model), headers={"x-goog-api-key": key}, json=body, timeout=60)
        except requests.exceptions.RequestException:
            fouten.append(f"{model}: time-out")
            continue
        if r.status_code == 200:
            st.session_state["uren_model"] = model
            parts = r.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        fouten.append(f"{model}: {r.status_code}")
    raise RuntimeError("Gemini gaf een fout: " + " | ".join(fouten))


def naar_tijd(x):
    if isinstance(x, time):
        return x
    h, m = re.match(r"\s*(\d{1,2})[:.](\d{2})", str(x)).groups()
    return time(int(h), int(m))


def naar_dienst(r: dict) -> dict:
    datum = r["datum"]
    if not isinstance(datum, date):
        datum = datetime.strptime(str(datum)[:10], "%Y-%m-%d").date()
    leeg = lambda v: v is None or (isinstance(v, float) and pd.isna(v)) or v == ""
    return {
        "datum": datum,
        "start": naar_tijd(r["start"]),
        "eind": naar_tijd(r["eind"]),
        "stops": None if leeg(r.get("stops")) else int(r["stops"]),
        "nt": None if leeg(r.get("nt")) else int(r["nt"]),
        "soort": str(r.get("soort") or "spoed").lower(),
        "nummer": "" if leeg(r.get("nummer")) else str(r["nummer"]).strip(),
        "extra_uren": 0.0 if leeg(r.get("extra_uren")) else float(r["extra_uren"]),
        "opmerking": "" if leeg(r.get("opmerking")) else str(r["opmerking"]).strip(),
    }


def sleutel(d):
    return (d["datum"], d["start"], d["eind"], d["stops"], d["nt"], d["soort"], d["nummer"].replace(" ", ""))


def naar_df(diensten):
    return pd.DataFrame([{
        "datum": d["datum"], "start": d["start"].strftime("%H:%M"), "eind": d["eind"].strftime("%H:%M"),
        "stops": d["stops"], "nt": d["nt"], "soort": d["soort"], "nummer": d["nummer"],
        "extra_uren": d["extra_uren"], "opmerking": d["opmerking"]} for d in diensten])


st.set_page_config(page_title="Urenoverzicht apotheek", page_icon="🚗", layout="wide")
st.title("🚗 Urenoverzicht apotheek")
st.caption("Plak je notities van de maand. De AI zet ze om, de app controleert ze, jij keurt goed, en je downloadt de Excel.")

vandaag = date.today()
c1, c2 = st.columns(2)
jaar = c1.number_input("Inleveren in jaar", 2025, 2030, vandaag.year if vandaag.day <= 20 else (vandaag.year + (vandaag.month == 12)))
maand = c2.selectbox("Inleveren in maand", list(range(1, 13)),
                     index=((vandaag.month if vandaag.day <= 20 else vandaag.month % 12 + 1) - 1),
                     format_func=lambda m: list(uc.MAANDEN)[m - 1].capitalize())
p_start, p_eind = uc.periode_voor(int(jaar), int(maand))
st.info(f"Periode: **{p_start:%d-%m-%Y}** t/m **{p_eind:%d-%m-%Y}**")

notities = st.text_area("Notities", height=260, placeholder="Maandag 30 november: 17:15 tot 20:15 (15 stops) 0 N.T spoed 1")

if st.button("Omzetten met AI", type="primary", disabled=not notities.strip()):
    st.session_state["t0"] = clock.time()
    with st.spinner("De AI leest je notities..."):
        try:
            ruw = json.loads(vraag_gemini(PROMPT.format(start=p_start, eind=p_eind, notities=notities)))
            ai = [naar_dienst(r) for r in ruw]
            regels, niet = uc.parse_regels(notities, p_start, p_eind)
            st.session_state["ai"] = ai
            st.session_state["check"] = (regels, niet)
            st.session_state["t_ai"] = round(clock.time() - st.session_state["t0"])
        except Exception as e:
            st.error(f"Er ging iets mis: {e}")

if "ai" in st.session_state:
    ai = st.session_state["ai"]
    regels, niet = st.session_state["check"]
    regel_sleutels = {sleutel(d) for d in regels}
    eens = sum(sleutel(d) in regel_sleutels for d in ai)
    st.subheader("1. Controleer de diensten")
    st.caption(f"AI herkende {len(ai)} diensten in {st.session_state.get('t_ai', '?')} sec "
               f"(model: {st.session_state.get('uren_model', '?')}). Controle met vaste regels: "
               f"{eens} van {len(ai)} regels identiek; {len(niet)} notitieregels niet herkend door de regels.")

    df = st.data_editor(
        naar_df(ai), num_rows="dynamic", width="stretch", key="editor",
        column_config={
            "datum": st.column_config.DateColumn("Datum", format="DD-MM-YYYY"),
            "start": st.column_config.TextColumn("Start"),
            "eind": st.column_config.TextColumn("Eind"),
            "stops": st.column_config.NumberColumn("Stops", step=1),
            "nt": st.column_config.NumberColumn("N.T", step=1),
            "soort": st.column_config.SelectboxColumn("Soort", options=["spoed", "route"]),
            "nummer": st.column_config.TextColumn("Nr."),
            "extra_uren": st.column_config.NumberColumn("Extra uren", step=0.25),
            "opmerking": st.column_config.TextColumn("Opmerking"),
        })
    try:
        diensten = [naar_dienst(r) for r in df.to_dict("records") if r.get("datum")]
    except Exception as e:
        st.error(f"Controleer de tabel: {e}")
        st.stop()

    meldingen = uc.controleer(diensten, p_start, p_eind)
    afwijkend = [sleutel(d) not in regel_sleutels for d in diensten]
    st.subheader("2. Meldingen")
    lijst = [f"**{d['datum']:%d-%m} {d['start']:%H:%M}**: {', '.join(w + (['wijkt af van regelcontrole'] if a else []))}"
             for d, w, a in zip(diensten, meldingen, afwijkend) if w or a]
    if lijst:
        for m in lijst:
            st.warning(m)
    else:
        st.success("Geen meldingen.")
    if niet:
        with st.expander("Notitieregels die de vaste regels niet herkenden"):
            st.code("\n".join(niet))

    s = uc.samenvatting(diensten)
    st.subheader("3. Samenvatting en download")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Diensten", s["diensten"])
    k2.metric("Totaal uren", f"{s['uren']:.2f}".replace(".", ","))
    k3.metric("Werkdagen (km)", s["werkdagen"])
    k4.metric("Maaltijdvergoeding", s["maaltijd"])

    def klaar():
        st.session_state["doorlooptijd"] = round(clock.time() - st.session_state.get("t0", clock.time()))

    st.download_button(
        "Download Excel", uc.maak_excel(diensten),
        f"Uren apotheek Kevin Doerrleben {p_eind.day} {list(uc.MAANDEN)[p_eind.month - 1].capitalize()}.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        type="primary", on_click=klaar)
    if "doorlooptijd" in st.session_state:
        st.caption(f"Doorlooptijd van omzetten tot download: {st.session_state['doorlooptijd']} seconden.")
