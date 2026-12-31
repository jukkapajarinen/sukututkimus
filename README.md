# Sukututkimus

Pajarisen suvun tutkimus Taipaleen ortodoksisen seurakunnan kirkonkirjoista, jotka ovat vapaasti saatavilla Kansallisarkiston [Astiassa](https://astia.narc.fi/).

- [Sukunimihaku](https://www.jukkapajarinen.com/sukututkimus/)
- [Sukupuu](https://www.jukkapajarinen.com/sukututkimus/sukupuu.html)
- [Pajaristen yhdistetty sukupuu](https://www.jukkapajarinen.com/sukututkimus/pajarinen.html)

## Web

Sivut ovat pelkkää HTML:ää. Paikallisesti: `python3 -m http.server`.

## Python

`./download.py` lataa kirjat Astiasta ja `./ocr.py` lukee niiden käsialan tekstiksi omalla koneella. Tarvitaan [uv](https://docs.astral.sh/uv/) ja poppler-utils.
