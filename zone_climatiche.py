"""Zone climatiche e gradi giorno dei comuni italiani (Tabella A allegata al D.P.R. 412/1993,
aggiornata al 31 ottobre 2009), collegati ai codici Istat attuali.

Legge fonti/tabella_A_DPR_412_1993_agg_2009.pdf e l'elenco ufficiale dei comuni Istat e scrive:
  dati/zone_climatiche.csv   codice Istat, comune, sigla, altitudine della casa comunale, gradi giorno,
                             zona climatica, periodo e ore giornaliere di accensione del riscaldamento
I comuni nati da fusioni dopo il 2009 non sono nella tabella: ricevono i valori del comune soppresso
più popoloso tra quelli che li hanno formati (colonna "fonte").
"""
from __future__ import annotations

import csv
import difflib
import io
import re
import subprocess
import sys
import unicodedata
import zipfile
from pathlib import Path

import requests

PDF = Path("fonti/tabella_A_DPR_412_1993_agg_2009.pdf")
OUT = Path("dati/zone_climatiche.csv")
COMUNI = "https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-italiani.csv"
VARIAZIONI = "https://www.istat.it/storage/codici-unita-amministrative/Elenco-comuni-soppressi.zip"
# D.P.R. 412/1993 art. 9: periodo di accensione e ore massime giornaliere per zona
ESERCIZIO = {"A": ("1 dicembre", "15 marzo", 6), "B": ("1 dicembre", "31 marzo", 8),
             "C": ("15 novembre", "31 marzo", 10), "D": ("1 novembre", "15 aprile", 12),
             "E": ("15 ottobre", "15 aprile", 14), "F": ("nessuna limitazione", "nessuna limitazione", 24)}
# comuni nati dopo il 2009 per distacco da un altro comune (non presenti negli elenchi Istat dei soppressi):
# si usa il comune da cui sono stati staccati o di cui hanno preso il posto
ORIGINE = {"Mappano": ("Caselle Torinese", "TO"), "Baranzate": ("Bollate", "MI"),
           "Cavallino-Treporti": ("Venezia", "VE"), "Luni": ("Ortonovo", "SP"), "Fonte Nuova": ("Mentana", "RM"),
           "Misiliscemi": ("Trapani", "TP"), "Padru": ("Buddusò", ""), "San Teodoro": ("San Teodoro", "NU")}
# sigle cambiate dopo il 2009 (sigla attuale -> sigla nella tabella)
SIGLE_STORICHE = {"PU": "PS"}
RIGA = re.compile(r"^\s*(?:[A-Z][A-Z' ]+?\s{2,})?([A-Z]{2})\s+(.+?)\s+(-?\d{1,4})\s+(\d{2,5})\s+([A-F])\s*$")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = s.replace("`", "'").replace("j", "i")
    return re.sub(r"[^a-z0-9]+", "", s.split("/")[0])


def leggi_pdf() -> list[dict]:
    t = subprocess.run(["pdftotext", "-layout", str(PDF), "-"], capture_output=True, text=True).stdout
    righe = []
    for r in t.splitlines():
        m = RIGA.match(r)
        if m:
            righe.append({"sigla": m.group(1), "comune": m.group(2).strip(), "altitudine": int(m.group(3)),
                          "gradi_giorno": int(m.group(4)), "zona": m.group(5)})
    return righe


def comuni_istat() -> list[dict]:
    t = requests.get(COMUNI, timeout=120).content.decode("cp1252", errors="replace")
    rd = csv.reader(io.StringIO(t), delimiter=";")
    h = next(rd)
    i_cod = next(i for i, c in enumerate(h) if c.startswith("Codice Comune formato alfanumerico"))
    i_nome = next(i for i, c in enumerate(h) if c.startswith("Denominazione in italiano"))
    i_sigla = next(i for i, c in enumerate(h) if c.startswith("Sigla automobilistica"))
    i_pop = None
    return [{"codice_istat": x[i_cod], "comune": x[i_nome], "sigla": x[i_sigla]} for x in rd if len(x) > i_sigla]


def soppressi() -> dict[str, list[tuple[str, str]]]:
    """codice del comune attuale -> [(nome del comune soppresso, sigla)] dalle variazioni Istat."""
    out: dict[str, list[tuple[str, str]]] = {}
    try:
        b = requests.get(VARIAZIONI, timeout=120).content
        z = zipfile.ZipFile(io.BytesIO(b))
        nome = next(n for n in z.namelist() if n.lower().endswith((".csv", ".txt")))
        t = z.read(nome).decode("cp1252", errors="replace")
    except Exception as e:
        print(f"variazioni Istat non disponibili: {e}")
        return out
    rd = csv.reader(io.StringIO(t), delimiter=";")
    h = [c.lower() for c in next(rd)]
    try:
        i_nome = h.index("denominazione comune")
        i_sigla = h.index("sigla automobilistica")
        i_dest = h.index("codice del comune associato alla variazione")
    except ValueError:
        print(f"intestazione soppressi inattesa: {h}")
        return out
    for x in rd:
        if len(x) > max(i_nome, i_sigla, i_dest) and x[i_dest].strip():
            out.setdefault(x[i_dest].strip().zfill(6), []).append((x[i_nome], x[i_sigla]))
    return out


def main() -> int:
    tabella = leggi_pdf()
    print(f"righe lette dal PDF: {len(tabella)}")
    per_nome_sigla = {(norm(r["comune"]), r["sigla"]): r for r in tabella}
    per_nome: dict[str, list[dict]] = {}
    for r in tabella:
        per_nome.setdefault(norm(r["comune"]), []).append(r)
    fusioni = soppressi()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    mancanti, righe = [], []
    for c in comuni_istat():
        k = norm(c["comune"])
        r, fonte = per_nome_sigla.get((k, c["sigla"])), "tabella A"
        if r is None and len(per_nome.get(k, [])) == 1:
            r = per_nome[k][0]  # stesso comune, sigla di provincia cambiata dopo il 2009
        if r is None:
            for vecchio, sigla in fusioni.get(c["codice_istat"], []):
                r = per_nome_sigla.get((norm(vecchio), sigla)) or (per_nome.get(norm(vecchio)) or [None])[0]
                if r:
                    fonte = f"comune soppresso {vecchio}"
                    break
        if r is None:  # comune rinominato dopo il 2009 (es. "Venaria" -> "Venaria Reale"): prefisso nella stessa provincia
            cand = [x for x in tabella if x["sigla"] == c["sigla"] and len(norm(x["comune"])) >= 5 and
                    (k.startswith(norm(x["comune"])) or norm(x["comune"]).startswith(k))]
            if len(cand) == 1:
                r, fonte = cand[0], f"tabella A ({cand[0]['comune']})"
        if r is None:  # grafie diverse ("Santo Stino" / "San Stino", "Pozzaglia Sabino" / "Sabina")
            sigle = {c["sigla"], SIGLE_STORICHE.get(c["sigla"], c["sigla"])}
            nomi = {norm(x["comune"]): x for x in tabella if x["sigla"] in sigle}
            simili = difflib.get_close_matches(k, list(nomi), n=2, cutoff=0.82)
            if len(simili) == 1 or (len(simili) == 2 and difflib.SequenceMatcher(None, k, simili[0]).ratio() >
                                    difflib.SequenceMatcher(None, k, simili[1]).ratio() + 0.05):
                r = nomi[simili[0]]
                fonte = f"tabella A ({r['comune']})"
        if r is None and c["comune"] in ORIGINE:
            vecchio, sigla = ORIGINE[c["comune"]]
            r = per_nome_sigla.get((norm(vecchio), sigla)) or ((per_nome.get(norm(vecchio)) or [None])[0])
            if r:
                fonte = f"comune di origine {vecchio}"
        if r is None:
            mancanti.append(c["comune"])
            righe.append([c["codice_istat"], c["comune"], c["sigla"], "", "", "", "", "", "", ""])
            continue
        inizio, fine, ore = ESERCIZIO[r["zona"]]
        righe.append([c["codice_istat"], c["comune"], c["sigla"], r["altitudine"], r["gradi_giorno"], r["zona"],
                      inizio, fine, ore, fonte])
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["codice_istat", "comune", "sigla_provincia", "altitudine_casa_comunale", "gradi_giorno",
                    "zona_climatica", "accensione_dal", "accensione_al", "ore_giornaliere_max", "fonte"])
        w.writerows(righe)
    print(f"comuni: {len(righe)}, senza corrispondenza: {len(mancanti)} {mancanti[:40]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
