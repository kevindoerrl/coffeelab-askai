"""CoffeeLab AskAI - stel vragen in gewone taal aan de CoffeeLab-data.

Werking:
1. De vraag gaat met een beschrijving van de tabellen naar Gemini (API).
2. Gemini schrijft een SQL-query (alleen lezen).
3. De app voert de query uit op de echte data (DuckDB).
4. Gemini schrijft op basis van de uitkomst een antwoord en een advies.
Elke stap is zichtbaar, zodat je de AI kunt controleren.
"""

import json
import re
import time
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd
import requests
import streamlit as st

DATA = Path(__file__).parent / "data"
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
FALLBACK_MODELS = ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash"]
MAX_ROWS = 200

SCHEMA = """
Tabel verkoop (745.045 orderregels, 2022-2023, feitentabel)
- ordernummer (tekst), artikelnummer (tekst, koppelt aan artikelen), artikel (artikelnaam)
- aantal (geheel getal), verkoopprijs (prijs per stuk in euro, excl. btw)
- bedrag (gefactureerde omzet van de regel in euro, excl. btw)
- klantnummer (tekst, koppelt aan klanten), factuurnummer (tekst)
- status (tekst: betaalstatus van de factuur)
- kostprijs_omzet (inkoopwaarde van de regel in euro)
- orderdatum, vervaldatum, factuurdatum (DATE)

Tabel artikelen (57 rijen)
- artikelnummer, artikelnaam, productgroep ('Koffie' of 'Koffiemachines'), subgroep
- lijstprijs (verkoopprijs volgens prijslijst), kostprijs, leveranciernummer

Tabel klanten (88 rijen, zakelijke klanten)
- klantnummer, klantnaam, postcode, plaats, provincie

Tabel kosten (1.964 kostenboekingen, 2022-2023)
- boekingsnummer, omschrijving, bedrag (euro), boekingsdatum (DATE)
- kostensoort (bijv. 'Personeelskosten', 'Organisatiekosten'), kostencategorie, grootboek
"""

SQL_PROMPT = """Je bent een data-analist voor CoffeeLab, een Nederlands B2B-bedrijf dat koffie en
koffiemachines verkoopt aan bedrijven. Zet de vraag van de gebruiker om in EEN DuckDB SQL-query.

Beschikbare tabellen:
{schema}

Regels:
- Alleen SELECT (eventueel met WITH). Nooit INSERT, UPDATE, DELETE, CREATE, DROP of COPY.
- Gebruik alleen de tabellen en kolommen hierboven.
- Gebruik duidelijke Nederlandse kolomnamen in de uitkomst (AS ...). Rond bedragen af op 0 decimalen.
- Lever compacte uitkomsten op (geaggregeerd, maximaal {max_rows} rijen).
- Als de vraag niet met deze data te beantwoorden is, geef dan als sql: null.

Antwoord uitsluitend met JSON in dit formaat:
{{"sql": "<query of null>", "uitleg": "<in 1 zin wat de query doet>"}}

Vraag: {question}"""

ADVICE_PROMPT = """Je bent een data-adviseur voor de CFO van CoffeeLab (B2B koffie en koffiemachines).
De gebruiker stelde een vraag. Daarvoor is deze SQL-query uitgevoerd op de echte bedrijfsdata:

Vraag: {question}
SQL: {sql}
Uitkomst ({n} rijen{trunc}):
{table}

Schrijf in het Nederlands, kort en zakelijk:
**Antwoord:** het directe antwoord met de belangrijkste cijfers uit de uitkomst.
**Advies:** 1 tot 3 concrete adviezen voor de CFO die volgen uit deze cijfers.
**Let op:** opvallende zaken of beperkingen (bijv. mogelijke datafouten of wat de data niet laat zien).

Gebruik ALLEEN cijfers die in de uitkomst staan. Verzin geen cijfers."""

EXAMPLES = [
    "Wat was de totale omzet per jaar en hoeveel procent groeide die?",
    "Welk deel van de omzet komt uit koffiemachines en welk deel uit koffie?",
    "In welke maand is de omzet het hoogst?",
    "Hoeveel klanten hadden we in 2022 en in 2023? Zijn er nieuwe klanten bijgekomen?",
    "Wijken de verkoopprijzen van koffiemachines af van de lijstprijs?",
    "Wie zijn de 5 grootste klanten op omzet in 2023?",
]


@st.cache_resource
def get_connection():
    con = duckdb.connect(database=":memory:")
    for name in ["verkoop", "artikelen", "klanten", "kosten"]:
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{(DATA / (name + '.parquet')).as_posix()}')")
    return con


def is_safe_select(sql: str) -> bool:
    s = re.sub(r"--.*?$|/\*.*?\*/", " ", sql, flags=re.S | re.M).strip().rstrip(";").strip()
    if ";" in s:
        return False
    if not re.match(r"^(select|with)\b", s, flags=re.I):
        return False
    forbidden = r"\b(insert|update|delete|create|drop|alter|copy|attach|detach|install|load|pragma|export|import|call|set)\b"
    if re.search(forbidden, s, flags=re.I):
        return False
    if re.search(r"read_(csv|parquet|json)|http|'/|\bglob\b", s, flags=re.I):
        return False
    return True


LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"


@st.cache_data(ttl=3600, show_spinner=False)
def available_models(key: str) -> list:
    """Vraag bij Google op welke Flash-modellen deze sleutel mag gebruiken, nieuwste eerst."""
    try:
        r = requests.get(LIST_URL, headers={"x-goog-api-key": key}, timeout=20)
        r.raise_for_status()
    except Exception:
        return []
    names = []
    for m in r.json().get("models", []):
        name = m.get("name", "").replace("models/", "")
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        if "flash" not in name or any(x in name for x in ["image", "tts", "audio", "live", "embedding", "exp", "preview"]):
            continue
        names.append(name)

    def version(n):
        nums = re.findall(r"\d+(?:\.\d+)?", n)
        return float(nums[0]) if nums else 0.0

    # nieuwste versie eerst; gewone Flash voor Flash-Lite
    return sorted(set(names), key=lambda n: (-version(n), "lite" in n, len(n)))


def ask_gemini(prompt: str, want_json: bool = False) -> str:
    key = st.secrets.get("GEMINI_API_KEY", "")
    if not key:
        raise RuntimeError("Geen GEMINI_API_KEY gevonden in de Streamlit-secrets.")
    preferred = st.secrets.get("GEMINI_MODEL", "")
    last_ok = st.session_state.get("model_used")
    models = ([last_ok] if last_ok else []) + ([preferred] if preferred else []) + available_models(key)[:4] + FALLBACK_MODELS
    models = list(dict.fromkeys(models))
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.1}}
    if want_json:
        body["generationConfig"]["responseMimeType"] = "application/json"
    errors = []
    for model in models:
        r = None
        for attempt in range(2):
            r = requests.post(API_URL.format(model=model), headers={"x-goog-api-key": key}, json=body, timeout=90)
            if r.status_code == 200:
                parts = r.json()["candidates"][0]["content"]["parts"]
                st.session_state["model_used"] = model
                return "".join(p.get("text", "") for p in parts if not p.get("thought"))
            if r.status_code == 429 and attempt == 0 and model == last_ok:
                time.sleep(5)
                continue
            break
        errors.append(f"{model}: {r.status_code} {r.text[:160]}")
        if r.status_code in (400, 401, 403) and "API key" in r.text:
            break
    raise RuntimeError("Gemini gaf een fout. " + " | ".join(errors))


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(json)?|```$", "", text, flags=re.M).strip()
    return json.loads(text)


def run_pipeline(question: str) -> dict:
    con = get_connection()
    result = {"tijd": datetime.now().strftime("%Y-%m-%d %H:%M"), "vraag": question}
    plan = parse_json(ask_gemini(SQL_PROMPT.format(schema=SCHEMA, max_rows=MAX_ROWS, question=question), want_json=True))
    sql = plan.get("sql")
    result["uitleg_query"] = plan.get("uitleg", "")
    result["sql"] = sql or ""
    if not sql:
        result["antwoord"] = "Deze vraag kan niet met de beschikbare data worden beantwoord."
        result["df"] = None
        return result
    if not is_safe_select(sql):
        raise RuntimeError("De AI maakte een query die niet alleen leest. Die is om veiligheidsredenen niet uitgevoerd.")
    df = con.execute(sql).fetchdf()
    result["df"] = df
    shown = df.head(MAX_ROWS)
    trunc = f", eerste {MAX_ROWS} getoond" if len(df) > MAX_ROWS else ""
    result["antwoord"] = ask_gemini(ADVICE_PROMPT.format(
        question=question, sql=sql, n=len(df), trunc=trunc, table=shown.to_csv(index=False)))
    return result


def show_result(res: dict):
    st.markdown(f"#### {res['vraag']}")
    st.markdown(res["antwoord"])
    df = res.get("df")
    if df is not None:
        with st.expander("Data achter het antwoord", expanded=True):
            st.dataframe(df, width="stretch", hide_index=True)
            num = df.select_dtypes("number").columns
            if 1 < len(df) <= 40 and len(num) >= 1 and len(df.columns) >= 2:
                label = df.columns[0]
                try:
                    st.bar_chart(df.set_index(label)[num[:1]])
                except Exception:
                    pass
    with st.expander("Hoe kwam de AI hieraan? (SQL)"):
        st.caption(res.get("uitleg_query", ""))
        st.code(res.get("sql") or "-", language="sql")


st.set_page_config(page_title="CoffeeLab AskAI", page_icon="☕", layout="wide")
st.title("☕ CoffeeLab AskAI")
st.caption("Stel een vraag in gewone taal over de verkoop-, klant- en kostendata van CoffeeLab (2022-2023). "
           "De AI maakt een query, voert die uit op de echte data en geeft een advies.")

if "log" not in st.session_state:
    st.session_state["log"] = []

with st.sidebar:
    st.subheader("Voorbeeldvragen")
    for q in EXAMPLES:
        if st.button(q, width="stretch"):
            st.session_state["pending"] = q
    st.divider()
    st.caption("Model: " + st.session_state.get("model_used", "nog niet gebruikt"))
    st.caption("Data: verkoop, artikelen, klanten en kosten van CoffeeLab (virtuele casus, minor DD&AIS).")
    if st.session_state["log"]:
        log_df = pd.DataFrame([{k: v for k, v in r.items() if k != "df"} for r in st.session_state["log"]])
        st.download_button("Download vragenlog (CSV)", log_df.to_csv(index=False).encode("utf-8"),
                           "askai_vragenlog.csv", "text/csv", width="stretch")

question = st.chat_input("Bijv. Welke productgroep groeide het hardst in 2023?")
question = question or st.session_state.pop("pending", None)

if question:
    with st.spinner("De AI maakt een query en analyseert de uitkomst..."):
        try:
            res = run_pipeline(question)
            st.session_state["log"].insert(0, res)
        except Exception as e:
            st.error(f"Er ging iets mis: {e}")

for res in st.session_state["log"]:
    show_result(res)
    st.divider()
