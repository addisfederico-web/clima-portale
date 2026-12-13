"""Clima medio di ogni comune italiano dalle rianalisi Copernicus ERA5 ed ERA5-Land.

Per gli ultimi 30 anni completi (es. 1996-2025) calcola per ogni comune e per ogni mese:
  - ore di sole, radiazione solare globale e quota di radiazione diretta, nuvolosità,
    temperatura media                                                                 (ERA5, ~28 km)
  - precipitazioni, neve                                                              (ERA5-Land, ~9 km)
La temperatura viene da ERA5, che fornisce la quota della sua griglia, ed è corretta per la differenza
di quota tra la griglia e il comune (6,5 °C ogni 1.000 m). ERA5-Land mensile non fornisce l'orografia,
quindi da ERA5-Land si prendono solo piogge e neve.

Scrive:
  dati/clima_mensile.csv          medie mensili del periodo per comune (12 righe per comune)
  dati/clima_annuale.csv          medie annuali del periodo per comune
  dati/clima_storico_annuale.csv  valori anno per anno per comune (per i grafici)
  dati/clima_stato.json           periodo, fonti, data di elaborazione

Richiede la chiave del Climate Data Store nella variabile d'ambiente CDS_API_KEY.
I punti dei comuni (centro abitato e quota della casa comunale) vengono da meteo-portale.
"""

import calendar
import math
import csv
import io
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

import numpy as np
import requests
from scipy.spatial import cKDTree

import eccodes

PUNTI_URL = os.environ.get(
    "PUNTI_URL",
    "https://raw.githubusercontent.com/addisfederico-web/meteo-portale/main/dati/punti_comuni.csv",
)
CDS_URL = "https://cds.climate.copernicus.eu/api"
AREA = [47.2, 6.5, 35.4, 18.6]  # N, O, S, E: tutta l'Italia
ANNI = int(os.environ.get("ANNI", "30"))
CARTELLA = "dati"
SCARICATI = os.environ.get("CARTELLA_GRIB", "grib")
GRADIENTE = 0.0065
G = 9.80665

# Le medie mensili ERA5 non contengono la durata del soleggiamento: le ore di sole si stimano dal rapporto
# tra radiazione diretta reale e radiazione diretta a cielo sereno, moltiplicato per le ore astronomiche
# di sole del mese (vedi ore_astronomiche).
ERA5 = ("reanalysis-era5-single-levels-monthly-means", [
    "total_cloud_cover", "surface_solar_radiation_downwards", "total_sky_direct_solar_radiation_at_surface",
    "clear_sky_direct_solar_radiation_at_surface", "2m_temperature", "total_precipitation", "snowfall",
    "geopotential", "land_sea_mask",
])
ERA5_LAND = ("reanalysis-era5-land-monthly-means", [
    "2m_temperature", "total_precipitation", "snowfall",
])


def periodo():
    ultimo = datetime.now(timezone.utc).year - 1
    return list(range(ultimo - ANNI + 1, ultimo + 1))


_client = None
_lavori = None


def client():
    global _client
    if _client is None:
        from ecmwf.datastores import Client
        chiave = (os.environ.get("CDS_API_KEY") or "").strip().strip('"').strip("'")
        if chiave.lower().startswith("key:"):
            chiave = chiave[4:].strip()
        if ":" in chiave:  # vecchio formato "UID:chiave" del Climate Data Store
            chiave = chiave.split(":", 1)[1].strip()
        if not chiave:
            sys.exit("Manca la chiave del Climate Data Store (CDS_API_KEY)")
        _client = Client(url=CDS_URL, key=chiave, progress=False)
    return _client


def lavori():
    """Richieste dell'utente sul CDS (in coda, in corso, completate) con la richiesta originale."""
    global _lavori
    if _lavori is None:
        c = client()
        _lavori = []
        for job in c.get_jobs(status=["failed", "rejected"], limit=20).json.get("jobs", []):
            print(f"Richiesta non riuscita: {job.get('jobID')} {job.get('processID')} {job.get('status')} "
                  f"del {job.get('created')}: {str(job.get('message') or job.get('detail') or '')[:300]}")
            try:
                rem = c.get_remote(job["jobID"])
                rem.get_results()
            except Exception as e:  # noqa: BLE001 - il messaggio del CDS spiega il rifiuto
                testo = getattr(getattr(e, "response", None), "text", "") or str(e)
                print(f"  motivo: {testo[:800]}")
        for job in c.get_jobs(status=["accepted", "running", "successful"], limit=200).json.get("jobs", []):
            try:
                remoto = c.get_remote(job["jobID"])
                _lavori.append((job.get("processID"), job.get("status"), remoto))
            except Exception as e:  # noqa: BLE001
                print(f"  richiesta {job.get('jobID')}: {e}")
    return _lavori


def richieste(dataset, variabili, anni):
    out = []
    for i in range(0, len(anni), 10):
        gruppo = anni[i:i + 10]
        out.append((gruppo, {
            "product_type": ["monthly_averaged_reanalysis"], "variable": variabili,
            "year": [str(a) for a in gruppo], "month": [f"{m:02d}" for m in range(1, 13)], "time": ["00:00"],
            "data_format": "grib", "download_format": "unarchived", "area": AREA}))
    return out


def scarica(dataset, variabili, anni, destinazione):
    """Richieste di 10 anni al CDS, senza attendere: la coda del CDS può durare ore. Le richieste già inviate
    (anche da esecuzioni precedenti) si riconoscono dal contenuto; si scarica solo quando sono tutte pronte.
    Restituisce True se il file è completo, False se qualche richiesta è ancora in coda."""
    if os.path.exists(destinazione) and os.path.getsize(destinazione) > 0:
        return True
    c = client()
    attesa = 0
    # il CDS accetta poche richieste in coda per dataset e utente ("request data sequentially"):
    # se ce n'è già una in coda per questo dataset non se ne inviano altre
    # richieste in coda da oltre 12 ore senza partire: si annullano (verranno reinviate una alla volta)
    adesso = datetime.now(timezone.utc)
    for i, (ds, stato, rem) in enumerate(list(lavori())):
        try:
            creata = rem.created_at
            if isinstance(creata, str):
                creata = datetime.fromisoformat(creata.replace("Z", "+00:00"))
            if creata and creata.tzinfo is None:
                creata = creata.replace(tzinfo=timezone.utc)
        except Exception:  # noqa: BLE001
            continue
        if ds == dataset and stato == "accepted" and creata and (adesso - creata).total_seconds() > 12 * 3600:
            print(f"{dataset}: richiesta {rem.request_id} in coda dal {creata:%d/%m %H:%M} senza partire: la annullo")
            try:
                rem.delete()
            except Exception as e:  # noqa: BLE001
                print(f"  non annullata: {e}")
            _lavori.remove((ds, stato, rem))
    in_coda = any(ds == dataset and stato in ("accepted", "running") for ds, stato, _ in lavori())
    parti = []
    for gruppo, r in richieste(dataset, variabili, anni):
        # ogni decennio si scarica appena è pronto e si conserva (release "era5-grezzi"): il CDS cancella i
        # risultati dopo qualche giorno, e la coda per i decenni successivi può durare più di così
        parte = os.path.join(SCARICATI, "decenni", f"{dataset}_{gruppo[0]}-{gruppo[-1]}.grib")
        parti.append(parte)
        if os.path.exists(parte) and os.path.getsize(parte) > 0:
            continue
        trovata = [(stato, rem) for ds, stato, rem in lavori() if ds == dataset and rem.request == r]
        fatta = next((rem for stato, rem in trovata if stato == "successful"), None)
        if fatta is not None:
            os.makedirs(os.path.dirname(parte), exist_ok=True)
            try:
                fatta.download(parte + ".tmp")
                os.replace(parte + ".tmp", parte)
                print(f"{dataset} {gruppo[0]}-{gruppo[-1]}: scaricato {os.path.getsize(parte) / 1e6:.1f} MB")
                continue
            except requests.HTTPError as e:  # risultato scaduto sul CDS: si richiede di nuovo
                print(f"{dataset} {gruppo[0]}-{gruppo[-1]}: risultato non più disponibile sul CDS ({e}), "
                      "lo richiedo di nuovo")
                try:
                    fatta.delete()
                except Exception:  # noqa: BLE001
                    pass
                trovata = [(st, rm) for st, rm in trovata if rm is not fatta]
        attesa += 1
        if any(st in ("accepted", "running") for st, _ in trovata):
            print(f"{dataset} {gruppo[0]}-{gruppo[-1]}: in coda al CDS")
        elif in_coda:
            print(f"{dataset} {gruppo[0]}-{gruppo[-1]}: in attesa che finisca la richiesta in coda")
        else:
            rem = c.submit(dataset, r)
            in_coda = True
            print(f"{dataset} {gruppo[0]}-{gruppo[-1]}: richiesta inviata ({rem.request_id})")
    if attesa:
        return False
    with open(destinazione + ".tmp", "wb") as uscita:
        for parte in parti:
            with open(parte, "rb") as f:
                uscita.write(f.read())  # i file GRIB si possono concatenare
    os.replace(destinazione + ".tmp", destinazione)
    print(f"{dataset}: completo {os.path.getsize(destinazione) / 1e6:.1f} MB")
    return True


def elimina_orfane(necessarie):
    """Elimina le richieste in coda che non servono più (di periodi o variabili diversi)."""
    for ds, stato, rem in lavori():
        if stato in ("accepted", "running") and (ds, rem.request) not in necessarie:
            print(f"Richiesta in coda non più necessaria: {rem.request_id} {ds}: la elimino")
            try:
                client().delete(rem.request_id)
            except Exception as e:  # noqa: BLE001
                print(f"  non eliminata: {e}")


def leggi_grib(percorso):
    """{shortName: {(anno, mese): valori}}, più lat/lon della griglia."""
    dati = defaultdict(dict)
    lat = lon = None
    tipi = Counter()
    with open(percorso, "rb") as f:
        while True:
            gid = eccodes.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                nome = eccodes.codes_get(gid, "shortName")
                tipi[(eccodes.codes_get(gid, "edition"), eccodes.codes_get(gid, "paramId"), nome,
                      eccodes.codes_get(gid, "name"), eccodes.codes_get(gid, "units"))] += 1
                data = str(eccodes.codes_get(gid, "dataDate"))
                valori = eccodes.codes_get_values(gid).astype(np.float64)
                if eccodes.codes_get(gid, "bitmapPresent"):
                    valori[valori == eccodes.codes_get(gid, "missingValue")] = np.nan
                if lat is None:
                    lat = eccodes.codes_get_array(gid, "latitudes")
                    lon = eccodes.codes_get_array(gid, "longitudes")
                    lon = np.where(lon > 180, lon - 360, lon)
                dati[nome][(int(data[:4]), int(data[4:6]))] = valori
            finally:
                eccodes.codes_release(gid)
    for (ed, pid, sn, nm, un), n in sorted(tipi.items()):
        print(f"  GRIB{ed} paramId {pid} {sn} '{nm}' [{un}]: {n} messaggi")
    print(f"{os.path.basename(percorso)}: {len(lat)} punti, variabili "
          + ", ".join(f"{k} ({len(v)} mesi)" for k, v in dati.items()))
    return dati, lat, lon


def xyz(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    return np.column_stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)])


def punti_vicini(punti, lat, lon, valido, max_km, ripiego=None):
    """Per ogni comune il punto di griglia valido (terraferma / dato presente) più vicino.
    Se non ce n'è uno entro max_km (piccole isole) e ripiego è dato, usa il punto più vicino tra quelli
    di ripiego (es. anche in mare)."""
    idx_validi = np.where(valido)[0]
    albero = cKDTree(xyz(lat[idx_validi], lon[idx_validi]))
    q = xyz(np.array([p["lat"] for p in punti]), np.array([p["lon"] for p in punti]))
    d, i = albero.query(q)
    km = d * 6371.0
    scelti = idx_validi[i]
    if ripiego is not None:
        idx_r = np.where(ripiego)[0]
        d2, i2 = cKDTree(xyz(lat[idx_r], lon[idx_r])).query(q)
        lontani = km > max_km
        scelti = np.where(lontani, idx_r[i2], scelti)
        km = np.where(lontani, d2 * 6371.0, km)
    lontani = int((km > max_km).sum()) if not isinstance(km, float) else 0
    print(f"  distanza dal punto di griglia: media {km.mean():.1f} km, massima {km.max():.1f} km"
          + (f", {lontani} comuni oltre {max_km} km: " if lontani else "")
          + ", ".join(punti[k]["comune"] for k in np.where(km > max_km)[0][:15]))
    return scelti


def ore_astronomiche(lat, mese, soglia=3.0):
    """Ore medie al giorno con il sole sopra `soglia` gradi, a metà mese, per array di latitudini."""
    giorno = [15, 46, 74, 105, 135, 166, 196, 227, 258, 288, 319, 349][mese - 1]
    decl = math.radians(23.44) * math.sin(2 * math.pi * (284 + giorno) / 365)
    la = np.radians(lat)
    cos_h = (math.sin(math.radians(soglia)) - np.sin(la) * math.sin(decl)) / (np.cos(la) * math.cos(decl))
    return 2 * np.degrees(np.arccos(np.clip(cos_h, -1, 1))) / 15


def primo(dati, nome):
    """Il campo di una variabile invariante (orografia, maschera terra-mare)."""
    if nome not in dati or not dati[nome]:
        return None
    return dati[nome][sorted(dati[nome])[0]]


def r1(x):
    return "" if x is None or np.isnan(x) else round(float(x), 1)


def main():
    anni = periodo()
    os.makedirs(SCARICATI, exist_ok=True)

    with requests.get(PUNTI_URL, timeout=120) as r:
        r.raise_for_status()
        r.encoding = "utf-8"
        punti = list(csv.DictReader(io.StringIO(r.text)))
    for p in punti:
        p["lat"], p["lon"] = float(p["lat"]), float(p["lon"])
        p["alt"] = float(p["altitudine"]) if p["altitudine"] else np.nan
    alt = np.array([p["alt"] for p in punti])
    print(f"{len(punti)} comuni, periodo {anni[0]}-{anni[-1]}")

    f_era5 = os.path.join(SCARICATI, f"era5_{anni[0]}_{anni[-1]}.grib")
    f_land = os.path.join(SCARICATI, f"era5land_{anni[0]}_{anni[-1]}.grib")
    stato_p = os.path.join(CARTELLA, "clima_stato.json")
    if os.path.exists(stato_p) and os.environ.get("FORZA") != "1":
        with open(stato_p, encoding="utf-8") as f:
            st = json.load(f)
        if st.get("periodo") == f"{anni[0]}-{anni[-1]}":
            print(f"Medie {anni[0]}-{anni[-1]} già calcolate")
            return 0
    necessarie = [(ds, r) for ds, var in (ERA5, ERA5_LAND) for _, r in richieste(ds, var, anni)]
    elimina_orfane(necessarie)
    pronti = [scarica(*ERA5, anni, f_era5), scarica(*ERA5_LAND, anni, f_land)]
    if not all(pronti):
        print("Richieste ancora in coda al Climate Data Store: si riprova alla prossima esecuzione")
        return 0

    e5, lat5, lon5 = leggi_grib(f_era5)
    el, latl, lonl = leggi_grib(f_land)

    lsm = primo(e5, "lsm")
    i5 = punti_vicini(punti, lat5, lon5, lsm >= 0.5 if lsm is not None else np.ones(len(lat5), bool), 30,
                      ripiego=np.ones(len(lat5), bool))
    campione = el["2t"][sorted(el["2t"])[0]]
    il = punti_vicini(punti, latl, lonl, ~np.isnan(campione), 15)
    # piccole isole senza terraferma nella griglia ERA5-Land: piogge e neve da ERA5
    dist_l = np.degrees(np.arccos(np.clip(np.sum(
        xyz(latl[il], lonl[il]) * xyz(np.array([p["lat"] for p in punti]), np.array([p["lon"] for p in punti])),
        axis=1), -1, 1))) * 111.2
    da_era5 = dist_l > 15
    print(f"  {int(da_era5.sum())} comuni con piogge e neve da ERA5 (nessun punto ERA5-Land entro 15 km)")

    z5, zl = primo(e5, "z"), primo(el, "z")
    corr5 = GRADIENTE * (z5[i5] / G - alt) if z5 is not None else np.zeros(len(punti))
    corr5 = np.nan_to_num(corr5)
    if zl is not None:
        corrl = np.nan_to_num(GRADIENTE * (zl[il] / G - alt))
        fonte_temp = "ERA5-Land"
    else:
        corrl = None
        fonte_temp = "ERA5"
    print(f"Temperatura da {fonte_temp}")

    # serie mensili per comune: chiave (anno, mese) -> array per comune
    def serie(dati, nome, indici, conv):
        return {k: conv(v[indici], k) for k, v in dati.get(nome, {}).items() if k[0] in anni}

    giorni = lambda k: calendar.monthrange(*k)[1]
    plat = np.array([p["lat"] for p in punti])
    astro = {m: ore_astronomiche(plat, m) for m in range(1, 13)}

    def con_ripiego(nome):
        terra = serie(el, nome, il, lambda v, k: v)
        mare = serie(e5, nome, i5, lambda v, k: v)
        return {k: np.where(da_era5 | np.isnan(terra[k]), mare.get(k, np.nan), terra[k]) for k in terra}

    tp, sf = con_ripiego("tp"), con_ripiego("sf")
    fdir = serie(e5, "fdir", i5, lambda v, k: v)
    cdir = serie(e5, "cdir", i5, lambda v, k: v)
    s = {
        # le medie mensili delle variabili cumulate sono valori medi giornalieri
        "sole_giorno": {k: np.clip(fdir[k] / np.where(cdir[k] > 0, cdir[k], np.nan), 0, 1) * astro[k[1]]
                        for k in fdir if k in cdir},
        "nuvole": serie(e5, "tcc", i5, lambda v, k: v * 100),
        "radiazione": serie(e5, "ssrd", i5, lambda v, k: v / 3.6e6),
        "diretta": {k: v / 3.6e6 for k, v in fdir.items()},
        "precipitazione": {k: v * 1000 * giorni(k) for k, v in tp.items()},
        "neve": {k: v * 1000 * giorni(k) for k, v in sf.items()},  # mm d'acqua ≈ cm di neve
    }
    if corrl is not None:
        s["temperatura"] = serie(el, "2t", il, lambda v, k: v - 273.15 + corrl)
    else:
        s["temperatura"] = serie(e5, "2t", i5, lambda v, k: v - 273.15 + corr5)
    mancanti = [k for k, v in s.items() if not v]
    if mancanti:
        sys.exit(f"Variabili mancanti nei file scaricati: {mancanti}")

    os.makedirs(CARTELLA, exist_ok=True)
    intestazione = ["codice_istat", "comune", "sigla_provincia"]

    # medie mensili del periodo
    with open(os.path.join(CARTELLA, "clima_mensile.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(intestazione + ["mese", "temperatura_media", "precipitazione_mm", "neve_cm",
                                   "ore_sole_giorno", "ore_sole_mese", "radiazione_kwh_m2_giorno",
                                   "quota_radiazione_diretta", "nuvolosita_media"])
        medie = {}
        for nome, valori in s.items():
            for m in range(1, 13):
                arr = np.array([v for k, v in valori.items() if k[1] == m])
                medie[(nome, m)] = np.nanmean(arr, axis=0)
        for i, p in enumerate(punti):
            for m in range(1, 13):
                gm = {1: 31, 2: 28.25, 3: 31, 4: 30, 5: 31, 6: 30, 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}[m]
                rad, dirt = medie[("radiazione", m)][i], medie[("diretta", m)][i]
                w.writerow([p["codice_istat"], p["comune"], p["sigla_provincia"], m,
                            r1(medie[("temperatura", m)][i]), r1(medie[("precipitazione", m)][i]),
                            r1(medie[("neve", m)][i]), r1(medie[("sole_giorno", m)][i]),
                            r1(medie[("sole_giorno", m)][i] * gm), round(float(rad), 2),
                            r1(100 * dirt / rad) if rad > 0 else "", r1(medie[("nuvole", m)][i])])

    # valori anno per anno
    annuali = defaultdict(dict)  # anno -> nome -> array
    for anno in anni:
        chiavi = [(anno, m) for m in range(1, 13)]
        if not all(k in s["temperatura"] for k in chiavi):
            continue
        gg = np.array([giorni(k) for k in chiavi])[:, None]
        annuali[anno]["temperatura"] = np.average(np.array([s["temperatura"][k] for k in chiavi]), axis=0,
                                                  weights=gg[:, 0])
        annuali[anno]["precipitazione"] = np.sum([s["precipitazione"][k] for k in chiavi], axis=0)
        annuali[anno]["neve"] = np.sum([s["neve"][k] for k in chiavi], axis=0)
        annuali[anno]["ore_sole"] = np.sum(np.array([s["sole_giorno"][k] for k in chiavi]) * gg, axis=0)
        annuali[anno]["radiazione"] = np.sum(np.array([s["radiazione"][k] for k in chiavi]) * gg, axis=0)
        annuali[anno]["nuvole"] = np.average(np.array([s["nuvole"][k] for k in chiavi]), axis=0,
                                             weights=gg[:, 0])
    campi_anno = ["temperatura_media", "precipitazione_mm", "neve_cm", "ore_sole", "radiazione_kwh_m2",
                  "nuvolosita_media"]
    nomi_anno = ["temperatura", "precipitazione", "neve", "ore_sole", "radiazione", "nuvole"]

    with open(os.path.join(CARTELLA, "clima_storico_annuale.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(intestazione + ["anno"] + campi_anno)
        for i, p in enumerate(punti):
            for anno in sorted(annuali):
                w.writerow([p["codice_istat"], p["comune"], p["sigla_provincia"], anno]
                           + [r1(annuali[anno][n][i]) if n != "radiazione" else round(float(annuali[anno][n][i]))
                              for n in nomi_anno])

    anni_ok = sorted(annuali)
    with open(os.path.join(CARTELLA, "clima_annuale.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(intestazione + ["periodo"] + campi_anno + ["mese_piu_freddo", "mese_piu_caldo",
                                                              "mese_piu_piovoso", "mese_piu_soleggiato"])
        for i, p in enumerate(punti):
            media = {n: np.mean([annuali[a][n][i] for a in anni_ok]) for n in nomi_anno}
            temp_m = [medie[("temperatura", m)][i] for m in range(1, 13)]
            prec_m = [medie[("precipitazione", m)][i] for m in range(1, 13)]
            sole_m = [medie[("sole_giorno", m)][i] for m in range(1, 13)]
            w.writerow([p["codice_istat"], p["comune"], p["sigla_provincia"], f"{anni_ok[0]}-{anni_ok[-1]}"]
                       + [r1(media[n]) if n != "radiazione" else round(float(media[n])) for n in nomi_anno]
                       + [int(np.nanargmin(temp_m)) + 1, int(np.nanargmax(temp_m)) + 1,
                          int(np.nanargmax(prec_m)) + 1, int(np.nanargmax(sole_m)) + 1])

    stato = {
        "periodo": f"{anni_ok[0]}-{anni_ok[-1]}",
        "anni_completi": len(anni_ok),
        "comuni": len(punti),
        "fonte_temperatura": fonte_temp,
        "fonti": {
            "ERA5": "Copernicus Climate Change Service, ERA5 monthly averaged data on single levels",
            "ERA5-Land": "Copernicus Climate Change Service, ERA5-Land monthly averaged data",
        },
        "elaborato_il": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(os.path.join(CARTELLA, "clima_stato.json"), "w", encoding="utf-8") as f:
        json.dump(stato, f, ensure_ascii=False, indent=2)
    print(json.dumps(stato, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
