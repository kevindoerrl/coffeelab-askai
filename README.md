# CoffeeLab AskAI

Stel vragen in gewone taal aan de CoffeeLab-data (minor DD&AIS, AI mini-opdracht 5).

**Werking:** vraag → Gemini (API) schrijft een SQL-query → de app voert die uit op de echte data (DuckDB) → Gemini schrijft een antwoord met advies. De query en de data achter elk antwoord zijn zichtbaar, en alle vragen zijn te downloaden als CSV-log.

## Online zetten (Streamlit Community Cloud, gratis)

1. Maak op github.com een nieuwe repository, bijvoorbeeld `coffeelab-askai` (Public).
2. Klik op **Add file → Upload files** en sleep de inhoud van deze map erin: `app.py`, `requirements.txt`, `README.md`, `.gitignore` en de map `data`. Klik op **Commit changes**.
3. Ga naar share.streamlit.io → **Create app** → kies de repository, branch `main`, bestand `app.py`.
4. Klik op **Advanced settings → Secrets** en plak:
   `GEMINI_API_KEY = "jouw-sleutel"`
   (gratis sleutel via aistudio.google.com → Get API key)
5. Klik op **Deploy**.

## Data

`data/` bevat de CoffeeLab-tabellen als Parquet: verkoop (745.045 orderregels), artikelen, klanten en kosten. Het is een virtuele dataset van de casus.

## Model

Standaard probeert de app `gemini-flash-latest`, en anders `gemini-2.5-flash` en `gemini-2.0-flash`. Een ander model kies je met `GEMINI_MODEL = "..."` in de Secrets.
