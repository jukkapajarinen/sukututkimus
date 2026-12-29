# Sukututkimus

Pajarisen suvun tutkimus Taipaleen ortodoksisen seurakunnan kirkonkirjoista. Vapaasti saatavilla on 70 kirjaa (14.1.2026) Kansallisarkiston [Astiasta](https://astia.narc.fi/); kirjan nimi on sen aineistoId.

| Sarja | Kirjoja |
|---|---|
| I A – Kirkon pääkirjat hakemistoineen | 24 |
| I B – Muuttaneiden luettelot (1878–1919) | 2 |
| I C – Metrikat (1806–1919) | 14 |
| I E – Kuulutettujen ja vihittyjen luettelot | 7 |
| I H – Muut luettelot | 2 |
| I J – Väestörekisteri-ilmoitukset (1809–1919) | 21 |

Kirjaluettelo: `transcriptions/index.json`. Lataus: `books/sources/<kirja>.sh`.

## Hakusivu

`index.html` hakee sukunimellä kaikista kirjoista: esiintymät, henkilöt syntymä- ja kuolinvuosineen sekä sukupuut. Etunimi, syntymävuosi ja kuolinvuosi rajaavat tuloksia (vuosi `1850` = ±1, väli `1840-1860`). Nimi löytyy suomeksi, venäjäksi ja taivutettuna (Pajarinen, Bajarisen, Паяриненъ); lähes samanlaiset muodot voi ottaa mukaan *Nimen muodot* -välilehdeltä. Jokaisesta löydöksestä on linkki tekstiin ja sivuun Astiassa.

Sivu on pelkkää HTML:ää ja lukee tekstit selaimessa, joten se toimii GitHub Pagesissa (Settings → Pages, `master`, `/`). Paikallisesti: `python3 -m http.server`.

Henkilöt ja sukulaisuudet on päätelty koneluetusta tekstistä: tarkista ne skannauksesta.

## Kirjojen lataus

PDF:t eivät ole repositoriossa (yhteensä kymmeniä gigatavuja). `download.py` lataa sivukuvat Astiasta tiedostojen `books/sources/<kirja>.sh` osoitteista ja kokoaa ne tiedostoksi `books/<sarja>/<kirja>.pdf`. Tarvitaan [uv](https://docs.astral.sh/uv/).

```
./download.py                # kaikki puuttuvat kirjat
./download.py 1298418760     # yksi kirja
```

Valmis PDF jätetään ennalleen. Keskeytys (Ctrl-C) on turvallinen: ladatut sivut säilyvät kansiossa `.download/`, ja seuraava ajo jatkaa niistä.

## OCR

`ocr.py` lukee käsialan tekstiksi omalla koneella, ilmaiseksi ja mitään lähettämättä, Kansallisarkiston [avoimilla malleilla](https://huggingface.co/Kansallisarkisto) (ladataan kerran, noin 5 Gt). Tarvitaan [uv](https://docs.astral.sh/uv/) ja poppler-utils.

```
./ocr.py                     # seuraava kierros kaikille kirjoille
./ocr.py 1298456595 60-70    # yksi kirja, valinnaisesti sivut
./ocr.py report 1298456595   # tulokset kierroksittain
tail -f ocr-data/run.log     # käynnissä olevan ajon eteneminen
pkill -f '/bin/python3? [.]/ocr[.]py'   # pysäytä; jatkuu samasta kohdasta
```

Tulos: `transcriptions/<sarja>/<kirja>/ocr-pass-<n>.json`, yksi tiedosto kierrosta kohden; `best` kertoo parhaan kierroksen. Sivun rivit ovat soluja vasemmalta oikealle, solu `[teksti, varmuus, x, y, l, k]`: varmuus alle `doubt` = epävarma, ja laatikko on rivin paikka sivun kuvassa (pikseleinä, 300 dpi, kuten Astian kuva). Hakusivu näyttää laatikoiden avulla löydetyn rivin ja nimen skannauksessa. `./ocr.py report` kirjoittaa tiedostot uudelleen ilman OCR:ää.

Jokainen kierros lukee epävarmat rivit uudelleen ja oppii varmoista riveistä. Kierroksia verrataan digihakemiston nimiin, ja paras merkitään. Korjaukset kirjoitetaan tiedostoon `<kirja>.corrections.tsv` (sivu, teksti tulosteessa, oikea teksti), ja seuraavat kierrokset oppivat niistä.

## Tekijä

[Jukka Pajarinen](https://www.jukkapajarinen.com) · [Lisenssi](LICENSE.md)
