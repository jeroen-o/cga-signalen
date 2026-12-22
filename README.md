# CGA Signalen – redactietool

Tool voor de nieuwsbrief **CGA Signalen** van de Stichting Contactgroep Automatisering.
Live: https://jeroen-o.github.io/cga-signalen/

## Werkwijze

1. Elke vier weken (maandagochtend) verzamelt GitHub Actions 20 nieuwe artikelen en zet ze in `index.html`.
2. Open de tool, vink de artikelen aan, pas titel en samenvatting aan en bepaal de volgorde.
3. Download de nieuwsbrief als **PDF**, **Word (.docx)** of **Mailchimp-HTML** (in Mailchimp: nieuw e-mailontwerp → *Plak je code*).

Per artikel zijn er deelknoppen voor LinkedIn, Facebook en WhatsApp. Onder *Van de CGA* staan VIP Congres, Pitchstraat en Serviceproviderscongres; met *+ Eigen artikel* voeg je zelf een bericht toe.

Bij elk artikel kun je onder *Bewerken* een eigen foto toevoegen (komt in PDF en Word) of een afbeelding-URL invullen (komt ook in de Mailchimp-HTML).

Keuzes, teksten en foto's worden per ronde bewaard in de browser (IndexedDB) en staan er na verversen nog. Ze blijven op dat ene apparaat en in die ene browser; collega's zien ze niet. *Opnieuw beginnen* wist alles.

## Bestanden

| Bestand | Functie |
| --- | --- |
| `index.html` | De tool: één standalone bestand, zonder build-stap of externe bibliotheken. De artikelen staan in het blok `<script id="cga-data">`. |
| `bronnen.html` | Bronnenoverzicht: alle bronnen, hun koppeling, gewicht en het resultaat van de laatste ronde. Wordt bij elke ronde bijgewerkt. |
| `bronnen.json` | Bronnen, trefwoorden met gewicht (afgeleid van de CGA-doelstellingen), uitsluitingen en de cyclus van vier weken. |
| `scripts/verzamel.py` | Haalt feeds, nieuwspagina's en sitemaps op, scoort en kiest het aantal artikelen uit `bronnen.json` (nu 20). Alleen Python-standaardbibliotheek. |
| `data/artikelen.json` | De huidige selectie. |
| `data/historie.json` | Eerder aangeboden artikelen; die komen niet opnieuw voorbij. |
| `.github/workflows/verzamel.yml` | Planning. *Actions → Verzamel artikelen → Run workflow* haalt direct een nieuwe ronde op. |

## Aanpassen

- **Bron toevoegen**: regel in `bronnen.json` met `type` `rss` (feed), `html` (nieuwspagina met artikellinks, `patroon` is een regex op de link) of `sitemap`.
- **Relevantie bijsturen**: punten per trefwoord onder `trefwoorden`; woorden onder `uitsluiten` vallen altijd af.
- **Cyclus**: `cyclus_weken` en `cyclus_startdatum` (een maandag).

Deelnemers van de CGA hebben `"deelnemer": true`: van elk komt het nieuwste bericht (maximaal `aantal_deelnemers`) in het blok *Nieuws van deelnemers*, zonder trefwoordfilter. `python3 scripts/verzamel.py --alleen-deelnemers` ververst alleen dat blok en laat de lopende ronde staan.

Lokaal draaien:

```bash
python3 scripts/verzamel.py --forceer
```

```bash
python3 scripts/verzamel.py --forceer --droog
```

De samenvattingen komen uit de bron zelf (ingekort op een zinsgrens) en zijn bedoeld als startpunt; de redactie werkt ze in de tool bij.
