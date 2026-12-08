"""Kernfuncties voor het urenoverzicht apotheek: periode, controle en Excel-export.

Een dienst is een dict met de sleutels:
datum (date), start (time), eind (time), stops (int|None), nt (int|None),
soort ('spoed'|'route'), nummer (str, bijv. '1', '1 & 2', '2/3'), extra_uren (float), opmerking (str).
"""

import io
import re
from datetime import date, datetime, time, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

MAANDEN = {
    "januari": 1, "februari": 2, "maart": 3, "april": 4, "mei": 5, "juni": 6,
    "juli": 7, "augustus": 8, "september": 9, "oktober": 10, "november": 11, "december": 12,
}


def periode_voor(inlever_jaar: int, inlever_maand: int):
    """Periode die je rond de 10e inlevert: van de 10e van de vorige maand t/m de 9e van deze maand."""
    eind = date(inlever_jaar, inlever_maand, 9)
    vorige = (date(inlever_jaar, inlever_maand, 1) - timedelta(days=1))
    return date(vorige.year, vorige.month, 10), eind


def uren(d: dict) -> float:
    s = datetime.combine(date.today(), d["start"])
    e = datetime.combine(date.today(), d["eind"])
    return round((e - s).total_seconds() / 3600 + (d.get("extra_uren") or 0), 2)


# ---------- Alternatief zonder AI: vaste regels (regex) ----------
REGEL = re.compile(
    r"(?P<dag>\d{1,2})\s+(?P<maand>[a-z]+)\s*:\s*"
    r"(?P<start>\d{1,2})[:.](?P<smin>\d{2})\s*tot\s*(?P<eind>\d{1,2})[:.](?P<emin>\d{2})"
    r"\s*\((?P<haakjes>[^)]*)\)\s*(?P<nt>\d+)?\s*n\.?\s*t\.?\s*(?P<soort>spoed|route)\s*(?P<nummer>.*)$",
    re.I,
)


def parse_regels(tekst: str, periode_start: date, periode_eind: date):
    """Zet notities om met vaste regels. Geeft (diensten, niet_herkend)."""
    diensten, fout = [], []
    for regel in tekst.splitlines():
        r = regel.strip()
        if not r:
            continue
        m = REGEL.search(r.lower())
        if not m or m.group("maand") not in MAANDEN:
            fout.append(r)
            continue
        maand = MAANDEN[m.group("maand")]
        jaar = periode_start.year if maand == periode_start.month else periode_eind.year
        stops = re.search(r"(\d+)\s*stop", m.group("haakjes"))
        opm = re.sub(r"\d*\s*stop\w*", "", m.group("haakjes")).strip(" ,en")
        diensten.append({
            "datum": date(jaar, maand, int(m.group("dag"))),
            "start": time(int(m.group("start")), int(m.group("smin"))),
            "eind": time(int(m.group("eind")), int(m.group("emin"))),
            "stops": int(stops.group(1)) if stops else None,
            "nt": int(m.group("nt")) if m.group("nt") else None,
            "soort": m.group("soort").lower(),
            "nummer": m.group("nummer").strip(),
            "extra_uren": 0.0,
            "opmerking": opm,
        })
    return diensten, fout


# ---------- Controle ----------
def controleer(diensten, periode_start: date, periode_eind: date):
    """Geeft per dienst een lijst waarschuwingen (zelfde volgorde)."""
    meldingen = []
    gezien = {}
    for i, d in enumerate(diensten):
        w = []
        if not (periode_start <= d["datum"] <= periode_eind):
            w.append("valt buiten de periode")
        if d["eind"] <= d["start"]:
            w.append("eindtijd ligt vóór begintijd")
        else:
            u = uren(d)
            if u > 10:
                w.append(f"{u} uur is erg lang")
            if u < 1:
                w.append(f"{u} uur is erg kort")
        if d["stops"] is None:
            w.append("aantal stops ontbreekt")
        if d["nt"] is None:
            w.append("N.T ontbreekt")
        avond = d["start"] >= time(16, 0)
        if avond and d["soort"] == "route":
            w.append("route in de avond?")
        if not avond and d["soort"] == "spoed":
            w.append("spoed overdag?")
        sleutel = (d["datum"], d["start"])
        if sleutel in gezien:
            w.append(f"dubbel met regel {gezien[sleutel] + 1}")
        gezien[sleutel] = i
        meldingen.append(w)
    return meldingen


# ---------- Excel in het vaste format ----------
def maak_excel(diensten) -> bytes:
    diensten = sorted(diensten, key=lambda d: (d["datum"], d["start"]))
    wb = Workbook()
    ws = wb.active
    ws.title = "Urenoverzicht"
    kop = ["Datum", "Starttijd", "Eindtijd", "Totaal uren", "Stops", "N.T", "Spoed"]
    for c, t in enumerate(kop, 1):
        ws.cell(1, c, t).font = Font(name="Calibri", size=11, bold=True)
    for i, d in enumerate(diensten, start=2):
        ws.cell(i, 1, datetime.combine(d["datum"], time())).number_format = "dd\\-mm\\-yyyy"
        ws.cell(i, 2, d["start"]).number_format = "h:mm"
        ws.cell(i, 3, d["eind"]).number_format = "h:mm"
        extra = d.get("extra_uren") or 0
        formule = f"=(C{i}-B{i})*24" + (f"+{extra:g}" if extra else "")
        ws.cell(i, 4, formule).number_format = "0.00"
        if d["stops"] is not None:
            ws.cell(i, 5, d["stops"]).number_format = "0"
        ws.cell(i, 6, d["nt"] if d["nt"] is not None else 0).number_format = "0"
        label = f"Route {d['nummer']}" if d["soort"] == "route" else d["nummer"]
        if d.get("opmerking"):
            label = f"{label} ({d['opmerking']})".strip()
        g = ws.cell(i, 7, label)
        g.number_format = "@"
        g.alignment = Alignment(horizontal="right")
    laatste = len(diensten) + 1
    t = laatste + 1
    ws.cell(t, 3, "Totaal")
    ws.cell(t, 4, f"=SUM(D2:D{laatste})").number_format = "0.00"
    k = t + 2
    ws.cell(k, 3, "Aantal keer gewerkt (km-vergoeding)").alignment = Alignment(horizontal="right")
    ws.cell(k, 4, f"=SUMPRODUCT(1/COUNTIF(A2:A{laatste},A2:A{laatste}))").number_format = "0"
    ws.cell(k, 5, "aantal verschillende werkdagen")
    m = k + 1
    ws.cell(m, 3, "Maaltijdvergoeding")
    ws.cell(m, 4, f"=SUMPRODUCT((COUNTIF(A2:A{laatste},A2:A{laatste})>1)/COUNTIF(A2:A{laatste},A2:A{laatste}))").number_format = "0"
    dubbel = sorted({d["datum"] for d in diensten if sum(x["datum"] == d["datum"] for x in diensten) > 1})
    if dubbel:
        ws.cell(m, 5, "dag- en avonddienst op: " + ", ".join(x.strftime("%d-%m") for x in dubbel))
    for col, w in {"A": 16, "B": 13, "C": 13, "D": 14, "E": 10, "F": 9, "G": 40}.items():
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def samenvatting(diensten):
    dagen = {d["datum"] for d in diensten}
    dubbel = {d["datum"] for d in diensten if sum(x["datum"] == d["datum"] for x in diensten) > 1}
    return {
        "diensten": len(diensten),
        "uren": round(sum(uren(d) for d in diensten if d["eind"] > d["start"]), 2),
        "werkdagen": len(dagen),
        "maaltijd": len(dubbel),
    }
