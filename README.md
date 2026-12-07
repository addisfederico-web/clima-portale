# clima-portale

Zone climatiche, gradi giorno e clima medio (temperature, piogge, neve, ore di sole, radiazione solare, nuvolosità) di tutti i comuni italiani, collegati ai codici Istat attuali.

Per chi compra o affitta: i gradi giorno misurano quanto freddo fa durante l'anno, e quindi quanto si spende per scaldare casa. La zona climatica (A-F) stabilisce anche il periodo e le ore in cui si può accendere il riscaldamento.

## File

| File | Contenuto |
|---|---|
| `dati/zone_climatiche.csv` | Per ogni comune: codice Istat, sigla della provincia, altitudine della casa comunale, gradi giorno, zona climatica, periodo di accensione del riscaldamento e ore giornaliere massime |
| `fonti/tabella_A_DPR_412_1993_agg_2009.pdf` | Tabella A allegata al D.P.R. 412/1993, aggiornata al 31 ottobre 2009 |

La colonna `fonte` vale `tabella A` per i comuni presenti nella tabella. I comuni nati da fusioni dopo il 2009 non compaiono nella tabella: ricevono i valori di uno dei comuni soppressi da cui sono nati (indicato nella colonna).

| Zona | Gradi giorno | Accensione | Ore al giorno |
|---|---|---|---|
| A | fino a 600 | 1 dicembre - 15 marzo | 6 |
| B | 601 - 900 | 1 dicembre - 31 marzo | 8 |
| C | 901 - 1.400 | 15 novembre - 31 marzo | 10 |
| D | 1.401 - 2.100 | 1 novembre - 15 aprile | 12 |
| E | 2.101 - 3.000 | 15 ottobre - 15 aprile | 14 |
| F | oltre 3.000 | nessuna limitazione | - |

## Clima medio (ERA5)

| File | Contenuto |
|---|---|
| `dati/clima_mensile.csv` | Per ogni comune e mese, media degli ultimi 30 anni completi: temperatura media, precipitazioni (mm), neve (cm), ore di sole al giorno e nel mese, radiazione solare globale (kWh/m² al giorno), quota di radiazione diretta (%), nuvolosità (%) |
| `dati/clima_annuale.csv` | Per ogni comune, le stesse grandezze su base annua, più il mese più freddo, il più caldo, il più piovoso e il più soleggiato |
| `dati/clima_storico_annuale.csv` | Per ogni comune, i valori anno per anno del periodo, per i grafici dell'andamento |
| `dati/clima_stato.json` | Periodo, fonti e data di elaborazione |

Come si calcola (`clima_era5.py`):
- ore di sole, radiazione, nuvolosità e temperatura vengono da **ERA5** (griglia di circa 28 km); piogge e neve da **ERA5-Land** (circa 9 km), entrambe del Copernicus Climate Change Service;
- per ogni comune si usa il punto del centro abitato (da `meteo-portale`): il punto di griglia è il più vicino sulla terraferma;
- la temperatura è corretta per la differenza tra la quota della griglia e quella della casa comunale (6,5 °C ogni 1.000 m);
- la neve è stimata come 1 cm per ogni mm d'acqua;
- le ore di sole sono stimate: le medie mensili ERA5 non contengono la durata del soleggiamento, quindi si moltiplicano le ore astronomiche di sole del mese (sole sopra i 3°, alla latitudine del comune) per il rapporto tra la radiazione solare diretta reale e quella a cielo sereno;
- nelle piccole isole senza punti di terraferma nella griglia ERA5-Land (es. Capri, Ischia, Giglio) piogge e neve vengono da ERA5.

Le ore di sole e la quota di radiazione diretta sono i dati da usare, insieme all'orientamento delle facciate e alle ombre degli edifici, per stimare quanto sole riceve un immobile.

Il workflow `clima_era5.yml` gira una volta l'anno (20 febbraio) e scarica i dati dal Climate Data Store. Richiede il secret `CDS_API_KEY`: il Personal Access Token del proprio profilo su cds.climate.copernicus.eu, con la licenza dei dataset ERA5 accettata.

## Aggiornamento

La tabella cambia di rado (solo con decreti che la modificano). Il workflow `zone_climatiche.yml` la ricollega ogni mese all'elenco aggiornato dei comuni Istat, così fusioni e nuovi codici restano allineati.

Fonti: D.P.R. 26 agosto 1993, n. 412, Tabella A e successive modifiche; Copernicus Climate Change Service (C3S), ERA5 ed ERA5-Land. Contiene informazioni modificate del Copernicus Climate Change Service.
