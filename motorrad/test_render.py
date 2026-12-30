# python -B motorrad/test_render.py   (braucht Pillow und ffmpeg, kein Netz)
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageChops, ImageDraw

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HIER)
os.chdir(os.path.dirname(HIER))  # die Schriften liegen relativ zum Repo

import render as r  # noqa: E402

spec = importlib.util.spec_from_file_location("short_render", os.path.join(HIER, "short-render.py"))
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)


def gesprochen(text, je=0.3, pause=0.5):
    """Wörter mit Zeiten wie von src/tts.py: ohne Satzzeichen, nach jedem Satz eine Pause."""
    woerter, t = [], 0.1
    for wort in text.split():
        woerter.append({"text": wort.strip(".,?!:"), "start": t, "end": t + je - 0.02})
        t += je + (pause if wort[-1] in ".?!:" else 0)
    return woerter


TEXT = (
    "Diese Honda CB500F kostet dich 600 Euro extra. Drei Punkte bei jeder gebrauchten. Erstens rostet der Krümmer. "
    "Zweitens prüfe die Gabel auf Öl. Sie hat 48 PS und wiegt rund 190 Kilo. Welches Modell als Nächstes? "
    "Schreib es in die Kommentare."
)
KENNZAHLEN = [
    {"label": "Leistung", "wert": "48 PS"},
    {"label": "Gebraucht ab", "wert": "ab 3500 €"},
    {"label": "Sehr langes Label", "wert": "Sehr langer Wert 12"},
]
RAND_FRAGE = s.RAND + 34
PUNKTE = [
    {"anker": "rostet der Krümmer", "text": "Krümmer: Rost", "zeichen": "warnung"},
    {"anker": "prüfe die Gabel", "text": "Gabel auf Öl prüfen", "zeichen": "pruefen"},
]


def foto(ordner, name="foto.jpg", groesse=(1920, 1280)):
    """Foto mit Struktur überall, damit jede Kamerabewegung messbar ist."""
    pfad = os.path.join(ordner, name)
    Image.effect_noise((groesse[0] // 40, groesse[1] // 40), 90).resize(groesse, Image.BICUBIC).convert("RGB").save(pfad)
    return pfad


class Zahlen(unittest.TestCase):
    def test_endet_genau_auf_dem_wert(self):
        for wert in ["48 PS", "ab 3500 €", "ab 3.500 €", "16,5 l", "0000 €", "2013–2016", "Probe"]:
            self.assertEqual(r.zaehlwert(wert, 1), wert)

    def test_zaehlt_hoch_und_nie_ueber_den_wert(self):
        self.assertEqual(r.zaehlwert("48 PS", 0), "0 PS")
        stand = [int(r.zaehlwert("ab 3500 €", p / 20).split()[1]) for p in range(21)]
        self.assertEqual(stand, sorted(stand))
        self.assertEqual(stand[-1], 3500)
        self.assertGreater(len(set(stand)), 10)
        self.assertRegex(r.zaehlwert("ab 3.500 €", 0.9), r"^ab [\d.]+ €$")
        self.assertRegex(r.zaehlwert("16,5 l", 0.5), r"^\d+,\d l$")

    def test_jahre_und_spannen_zaehlen_nicht(self):
        for wert in ["2016", "ab 2016", "2013–2016", "35–48 PS", "Euro 5"]:
            self.assertEqual(r.zaehlwert(wert, 0.5), wert)

    def test_messwert_nur_mit_einheit(self):
        self.assertEqual(r.messwert("ab 3.500 €"), (3500.0, "€"))
        self.assertEqual(r.messwert("16,5 l"), (16.5, "l"))
        self.assertIsNone(r.messwert("2016"))
        self.assertIsNone(r.messwert("35–48 PS"))


class Stichworte(unittest.TestCase):
    def setUp(self):
        self.w = gesprochen(TEXT)

    def zeit(self, wort):
        return next(w["start"] for w in self.w if w["text"] == wort)

    def test_stichwort_kommt_wenn_die_stelle_gesprochen_wird(self):
        aus = r.stichworte(PUNKTE, self.w, KENNZAHLEN)
        self.assertEqual([p["start"] for p in aus], [self.zeit("rostet"), self.zeit("prüfe")])
        self.assertLessEqual(aus[0]["ende"], aus[1]["start"])

    def test_aufzaehlung_nummeriert_und_endet_mit_dem_satz(self):
        aus = r.stichworte(PUNKTE, self.w, KENNZAHLEN)
        self.assertEqual([p["zeichen"] for p in aus], ["1", "2"])
        self.assertIsNotNone(r.zeichen_bild("2", 90))
        self.assertLessEqual(aus[0]["ende"], self.zeit("Zweitens"))
        self.assertLessEqual(aus[1]["ende"], self.zeit("Sie"))

    def test_kennzahlen_kommen_wenn_die_zahl_faellt(self):
        self.assertEqual(r.kennzahl_zeit(self.w, KENNZAHLEN, 0, 99), self.zeit("48"))
        self.assertIsNone(r.kennzahl_zeit(self.w, KENNZAHLEN, 0, 2))
        plan = {"name": "X", "kennzahlen": KENNZAHLEN}
        b = s.Buehne(plan, self.w, round((self.w[-1]["end"] + 0.7) * r.FPS))
        self.assertEqual(b.kenn[0], self.zeit("48"))
        self.assertNotIn("48 PS", [p["text"] for p in b.punkte])

    def test_zeilen_sind_ausgeglichen(self):
        _, zeilen = r.gesetzt("VIEL SPIEL: FINGER WEG", "titel", 92, 780, 2)
        self.assertEqual(zeilen, ["VIEL SPIEL:", "FINGER WEG"])

    def test_anker_trifft_nur_ab_wortanfang(self):
        w = gesprochen("Die Kapsel sitzt. Danach 48 PS.")
        self.assertEqual(r.anker_zeit("PS", w), w[-1]["start"])
        self.assertIsNone(r.anker_zeit("apsel", w))
        self.assertIsNone(r.anker_zeit("", w))

    def test_ohne_punkte_kommen_die_gesprochenen_zahlen(self):
        for fehlt in (None, [], [{"anker": "steht nicht im Text", "text": "Weg"}], [{"text": "ohne Anker"}], ["kaputt"]):
            texte = [p["text"] for p in r.stichworte(fehlt, self.w, KENNZAHLEN)]
            self.assertEqual(texte, ["600 Euro", "48 PS"])  # 190 Kilo käme zu dicht hinterher

    def test_einschraenkung_und_spanne_bleiben_bei_der_zahl(self):
        faelle = {
            "Sie wiegt rund 190 Kilo": "rund 190 Kilo",
            "Sie kostet zwischen 3500 und 4500 Euro": "3500 bis 4500 Euro",
            "Sie kostet 3500 bis 4500 Euro": "3500 bis 4500 Euro",
            "Das kostet bis zu 600 Euro": "bis zu 600 Euro",
            "Es gab sie mit 35 und 48 PS": "48 PS",
            "Der Zustand ist gut. 48 PS reichen": "48 PS",
        }
        for satz, soll in faelle.items():
            self.assertEqual([p["text"] for p in r.gesprochene_zahlen(gesprochen(satz))], [soll])
        for satz in ("Zahle nicht über 3000 Euro", "Sie kostet weniger als 3000 Euro", "Das sind keine 48 PS"):
            self.assertEqual(r.gesprochene_zahlen(gesprochen(satz)), [], satz)

    def test_unbrauchbare_felder_fallen_weg(self):
        zahlen = r.stichworte(None, self.w)
        kaputt = [{"anker": "rostet", "text": x} for x in (5, ["a"], "\u200b", None)]
        for punkte in (5, True, "text", {"a": 1}, kaputt):
            self.assertEqual(r.stichworte(punkte, self.w), zahlen)
        self.assertEqual(r.stichworte([dict(PUNKTE[1], anker="Gabel", zeichen=["x"])], self.w)[0]["zeichen"], "2")
        for frage in (5, ["a?"], {"a": 1}, True):
            self.assertEqual(s.frage_von({"frage": frage}, self.w), s.FRAGE_OHNE)

    def test_kaputte_wortdatei_heisst_ohne_wortzeiten(self):
        with tempfile.TemporaryDirectory() as o:
            pfad = os.path.join(o, "w.json")
            for inhalt in ("", "null", '[{"text": "ohne Ende", "start": 1}]', '["x"]'):
                with open(pfad, "w", encoding="utf-8") as f:
                    f.write(inhalt)
                self.assertEqual(r.lies_woerter(pfad), [], inhalt)

    def test_hook_mit_ungeprueften_zahlen_faellt_weg(self):
        for hook, soll in (("Bei 40000 Kilometern wird es teuer", ""), ("600 Euro extra", "600 Euro extra")):
            self.assertEqual(s.Buehne({"name": "X", "hook": hook, "frage": "Gut?"}, self.w, 900).hook, soll)

    def test_zahlen_wie_die_sprachausgabe_sie_liefert(self):
        # Edge TTS fasst Zahl und Einheit zu einem Eintrag zusammen, gTTS lässt die Satzzeichen stehen.
        with tempfile.TemporaryDirectory() as o:
            pfad = os.path.join(o, "w.json")
            with open(pfad, "w", encoding="utf-8") as f:
                json.dump([{"text": "Mit 48 PS", "start": 1.0, "end": 2.0}, {"text": "kostet", "start": 2.1, "end": 2.4},
                           {"text": "sie", "start": 2.4, "end": 2.6}, {"text": "bis zu 3500 Euro.", "start": 4.0, "end": 6.0}], f)
            w = r.lies_woerter(pfad)
        self.assertEqual([x["text"] for x in w[:3]], ["Mit", "48", "PS"])
        self.assertEqual((w[0]["start"], w[2]["end"]), (1.0, 2.0))
        self.assertEqual([p["text"] for p in r.stichworte(None, w)], ["48 PS", "bis zu 3500 Euro"])
        self.assertEqual(r.lies_woerter(None), [])

    def test_stichwort_mit_erfundener_zahl_faellt_weg(self):
        falsch = [{"anker": "rostet der Krümmer", "text": "Krümmer 900 Euro", "zeichen": "geld"}, PUNKTE[1]]
        self.assertEqual([p["text"] for p in r.stichworte(falsch, self.w, KENNZAHLEN)], ["Gabel auf Öl prüfen"])
        # 60 steckt in 600, ist aber nicht gesagt worden
        teil = [{"anker": "rostet der Krümmer", "text": "nur 60 Euro"}, PUNKTE[1]]
        self.assertEqual(len(r.stichworte(teil, self.w, KENNZAHLEN)), 1)

    def test_frage_mit_rueckfall(self):
        self.assertEqual(s.frage_von({"frage": "Lohnt sich das?", "hook": "x"}, self.w), "Lohnt sich das?")
        self.assertEqual(s.frage_von({"hook": "2016 oder 2018?"}, gesprochen("2016 oder 2018?")), "2016 oder 2018?")
        self.assertEqual(s.frage_von({"hook": "Nur eine Probe"}, self.w), s.FRAGE_OHNE)
        self.assertEqual(s.frage_von({"frage": "Kostet sie 900 Euro?", "hook": "x"}, self.w), s.FRAGE_OHNE)


class Schnittplan(unittest.TestCase):
    def test_deckt_alle_bilder_und_liegt_auf_wortgrenzen(self):
        w = gesprochen(TEXT)
        gesamt = round((w[-1]["end"] + 0.7) * r.FPS)
        starts = r.schnitte(gesamt, w, 2.2)
        laengen = [b - a for a, b in zip(starts, starts[1:] + [gesamt])]
        self.assertEqual(starts[0], 0)
        self.assertEqual(sum(laengen), gesamt)
        self.assertTrue(all(1.2 * r.FPS <= n <= 3.6 * r.FPS for n in laengen), laengen)
        grenzen = {round(x["start"] * r.FPS) for x in w}
        self.assertTrue(set(starts[1:]) <= grenzen)

    def test_ohne_woerter_und_mit_festen_schnitten(self):
        starts = r.schnitte(900, [], 2.2, fest=[60, 800])
        self.assertTrue({0, 60, 800} <= set(starts))
        self.assertEqual(starts, sorted(set(starts)))


class Kamera(unittest.TestCase):
    def test_ausschnitt_bleibt_im_foto_und_hat_das_seitenverhaeltnis(self):
        for groesse in [(1920, 1080), (1920, 1600), (1600, 1067)]:
            for ziel in [(1080, 1920), (1920, 1080)]:
                for art in r.FAHRTEN:
                    for n in range(0, 66):
                        for ein in r.SCHNITTARTEN:
                            x0, y0, x1, y1 = r.ausschnitt(groesse, ziel, art, n, 66, ein, ein)[0]
                            self.assertTrue(-0.01 <= x0 < x1 <= groesse[0] + 0.01 and -0.01 <= y0 < y1 <= groesse[1] + 0.01)
                            self.assertAlmostEqual((x1 - x0) / (y1 - y0), ziel[0] / ziel[1], places=3)

    def test_jede_fahrt_bewegt_sich_bis_zum_schluss(self):
        for art in r.FAHRTEN:
            for n in (0, 30, 60):
                a = r.ausschnitt((1920, 1280), (1080, 1920), art, n, 66, "hart", "hart")[0]
                b = r.ausschnitt((1920, 1280), (1080, 1920), art, n + 5, 66, "hart", "hart")[0]
                self.assertGreater(max(abs(x - y) for x, y in zip(a, b)), 0.8, (art, n))


class ShortBild(unittest.TestCase):
    """Zeichnet die Grafik auf eine graue Fläche und misst, wo Farbe ankommt."""

    def setUp(self):
        self.w = gesprochen(TEXT)
        self.plan = {"name": "HONDA CB500F", "hook": "600 Euro extra", "frage": "Lohnt sich die gebrauchte noch?",
                     "kennzahlen": KENNZAHLEN, "punkte": PUNKTE}
        self.gesamt = round((self.w[-1]["end"] + 0.7) * r.FPS)
        self.b = s.Buehne(self.plan, self.w, self.gesamt)

    def bild(self, t, b=None, credit="Foto: Jemand · CC BY-SA 4.0 · Wikimedia Commons"):
        grau = Image.new("RGB", (s.W, s.H), (120, 120, 120))
        (b or self.b).zeichne(grau, t, credit)
        return grau

    def kanten(self, bild):
        """Bereich mit Schrift und Kästen: heller als die graue Fläche (die Verläufe machen nur dunkler)."""
        return bild.convert("L").point(lambda v: 255 if v > 150 else 0)

    def test_sichere_zone_in_jedem_moment(self):
        dreizeilig = dict(self.plan, frage="Welches Baujahr lohnt sich?", hook="W" * 36)
        lang = dict(self.plan, name="KAWASAKI VERSYS 1000 GRAND TOURER", frage="Gebrauchtmotorradkaufberatung wirklich nötig?",
                    punkte=[dict(PUNKTE[0], text="Gebrauchtmotorradkaufberatung mit sehr viel Text"), PUNKTE[1]])
        w = gesprochen(TEXT.replace("extra", "Gebrauchtmotorradkaufberatungsgespräch"))
        for b in (self.b, s.Buehne(lang, w, self.gesamt), s.Buehne(dreizeilig, self.w, self.gesamt)):
            for n in range(0, self.gesamt, 4):
                bild = self.kanten(self.bild(n / r.FPS, b))
                self.assertIsNone(bild.crop((901, 900, s.W, s.H)).getbbox(), f"Knöpfe verdeckt bei {n}")
                self.assertIsNone(bild.crop((0, 1601, s.W, s.H)).getbbox(), f"Titelzone verdeckt bei {n}")
                self.assertIsNone(bild.crop((0, 0, s.W, 200)).getbbox(), f"Kopfzone verdeckt bei {n}")

    def test_erstes_bild_zeigt_schon_die_frage(self):
        # So breit und hoch wie eine Sekunde später: Die ganze Frage ist da, nicht nur das erste Wort.
        kopf = [self.kanten(self.bild(t)).crop((RAND_FRAGE, 320, s.W, 700)).getbbox() for t in (0, 0.95)]
        for a, b in zip(*kopf):
            self.assertAlmostEqual(a, b, delta=40)

    def test_in_der_ersten_sekunde_bewegt_sich_die_grafik(self):
        bilder = [self.bild(n / r.FPS) for n in range(0, 30, 5)]
        for a, b in zip(bilder, bilder[1:]):
            self.assertIsNotNone(ImageChops.difference(a, b).crop((0, 200, s.W, 900)).getbbox())

    def test_nachweis_steht_in_jedem_moment(self):
        for n in range(0, self.gesamt, 10):
            mit, ohne = self.bild(n / r.FPS), self.bild(n / r.FPS, credit="")
            box = ImageChops.difference(mit, ohne).getbbox()
            self.assertIsNotNone(box, n)
            self.assertGreater(box[2] - box[0], 300)

    def test_langer_nachweis_bleibt_ganz_im_nutzbaren_bereich(self):
        credit = "Foto: " + "Wilhelmine " * 7 + "· CC BY-SA 4.0 · Wikimedia Commons · animiert mit KI"
        box = ImageChops.difference(self.bild(8, credit=credit), self.bild(8, credit="")).getbbox()
        self.assertLessEqual(box[2], 900)
        self.assertGreater(box[3] - box[1], 35)  # zwei Zeilen, nichts abgeschnitten

    def test_gesprochenes_wort_ist_hervorgehoben_und_wandert(self):
        gruppe = next(g for g in s.gruppen(self.w) if len(g) == 3)
        mitten = []
        for wort in gruppe:
            bild = self.bild((wort["start"] + wort["end"]) / 2).crop((0, s.UNTERTITEL_Y - 20, s.W, 1600))
            rot, _, blau = bild.split()
            box = ImageChops.subtract(rot, blau).point(lambda v: 255 if v > 150 else 0).getbbox()
            self.assertIsNotNone(box, wort)
            mitten.append((box[0] + box[2]) / 2)
        self.assertEqual(mitten, sorted(mitten))
        self.assertGreater(mitten[-1] - mitten[0], 100)

    def test_ohne_neue_felder_laeuft_es_auch(self):
        alt = {"name": "HONDA CB500F", "hook": "Nur eine Probe", "kennzahlen": KENNZAHLEN}
        for plan, w in ((alt, self.w), (dict(alt, kennzahlen=[]), self.w), (alt, [])):
            b = s.Buehne(plan, w, self.gesamt)
            for n in range(0, self.gesamt, 25):
                self.bild(n / r.FPS, b)


JAPANISCH = "Foto: ウェルワィ · CC BY 3.0 · Wikimedia Commons"
echt = r.zeichne_schlagzeile


class Nachweis(unittest.TestCase):
    """Fotografen heissen auch ウェルワィ; ein Kästchen statt des Namens ist kein Nachweis."""

    def setUp(self):
        self.leeren()
        self.addCleanup(self.leeren)

    def leeren(self):
        for f in (r.schrift, r.text_bild, r.schrift_fuer):
            f.cache_clear()

    def ohne_ersatz(self):
        """Wie auf dem GitHub-Runner: nur DejaVu (hier Arial), keine japanische Schrift."""
        return mock.patch.dict(r.SCHRIFTEN, {"normal": [p for p in r.SCHRIFTEN["normal"] if "DejaVu" in p or "arial" in p]})

    def test_jedes_zeichen_bekommt_eine_schrift_die_es_kennt(self):
        if r.nachweis(JAPANISCH) != JAPANISCH:
            self.skipTest("keine japanische Schrift auf diesem Rechner")
        for zeichen in "ウェルワィ":
            self.assertNotEqual(r.schrift_fuer(zeichen, "normal"), r.schrift_fuer("F", "normal"))
        # Verschiedene Namen geben verschiedene Bilder; als Kästchen sähen sie gleich aus.
        a, b = r.text_bild("ウェル", "normal", 22), r.text_bild("ルウェ", "normal", 22)
        self.assertNotEqual(a.tobytes(), b.tobytes())
        self.assertGreaterEqual(a.width, r.textbreite("ウェル", "normal", 22))

    def test_gezeichnet_wird_mit_der_schrift_die_geprueft_wurde(self):
        if r.nachweis(JAPANISCH) != JAPANISCH:
            self.skipTest("keine japanische Schrift auf diesem Rechner")
        ersatz = r.schrift("normal", 22, r.schrift_fuer("ウ", "normal"))
        self.assertEqual([(f.path, t) for f, t in r.laeufe("Max\u3000M", "normal", 22)],
                         [(r.schrift("normal", 22).path, "Max"), (ersatz.path, "\u3000"), (r.schrift("normal", 22).path, "M")])

    def test_ohne_passende_schrift_steht_ein_lesbarer_hinweis(self):
        with self.ohne_ersatz():
            self.assertEqual(r.nachweis(JAPANISCH), "Foto: Name in der Beschreibung · CC BY 3.0 · Wikimedia Commons")
            self.assertEqual(r.nachweis("Foto: Jürgen Müller · CC0 · Wikimedia Commons"), "Foto: Jürgen Müller · CC0 · Wikimedia Commons")

    def test_im_fertigen_bild_steht_nie_ein_kaestchen(self):
        def bild(credit):
            aus = Image.new("RGB", (r.W, r.H), (120, 120, 120))
            r.Buehne([{"typ": "intro", "titelzeile": "X"}], 0, [], 20).zeichne(aus, 10, credit)
            return aus.tobytes()
        with self.ohne_ersatz():
            self.assertEqual(bild(JAPANISCH), bild("Foto: Name in der Beschreibung · CC BY 3.0 · Wikimedia Commons"))

    def test_auch_der_short_zeigt_kein_kaestchen(self):
        def bild(credit):
            aus = Image.new("RGB", (s.W, s.H), (120, 120, 120))
            s.Buehne({"name": "X", "hook": "Y", "kennzahlen": KENNZAHLEN}, [], 150).zeichne(aus, 2, credit)
            return aus.tobytes()
        with self.ohne_ersatz():
            self.assertEqual(bild(JAPANISCH), bild("Foto: Name in der Beschreibung · CC BY 3.0 · Wikimedia Commons"))

    def test_private_und_unbekannte_zeichen_gelten_nicht_als_leer(self):
        with self.ohne_ersatz():
            for zeichen in "\ue000\U0001fae9\u20e3\u3000":
                self.assertEqual(r.nachweis(f"Foto: A{zeichen}"), "Foto: Name in der Beschreibung", hex(ord(zeichen)))
            self.assertEqual(r.nachweis("Foto: A\u200bB C"), "Foto: A\u200bB C")

    def test_bekannte_zeichen_sehen_aus_wie_bisher(self):
        text = "Foto: Jürgen Müller · CC BY-SA 4.0"
        font = r.schrift("normal", 22)
        auf, ab = font.getmetrics()
        soll = Image.new("RGBA", (int(font.getlength(text)) + 4, auf + ab), (*r.WEISS, 0))
        ImageDraw.Draw(soll).text((1, 0), text, font=font, fill=r.WEISS)
        self.assertEqual(r.text_bild(text, "normal", 22).tobytes(), soll.tobytes())


class LangBild(unittest.TestCase):
    def segment(self, rang, wert, **mehr):
        return {"typ": "modell", "rang": rang, "name": f"Modell {rang}", "bilder": [],
                "kennzahlen": [{"label": "Leistung", "wert": wert}, {"label": "Baujahr", "wert": "2016"}], **mehr}

    def test_vergleich_nur_mit_schon_gezeigten_plaetzen(self):
        segmente = [{"typ": "intro"}, self.segment(3, "48 PS"), self.segment(2, "73 PS"), self.segment(1, "95 PS"), {"typ": "outro"}]
        self.assertEqual(r.vergleiche(segmente, 1), [])
        [(label, zeilen)] = r.vergleiche(segmente, 2)
        self.assertEqual(label, "Leistung")
        self.assertEqual([z["rang"] for z in zeilen], [3, 2])
        self.assertEqual([z["wert"] for z in zeilen], ["48 PS", "73 PS"])

    def test_vergleich_mischt_keine_einheiten(self):
        self.assertEqual(r.vergleiche([self.segment(2, "48 PS"), self.segment(1, "35 kW")], 1), [])

    def test_vergleiche_fuellen_die_laengsten_luecken_ohne_ueberschneidung(self):
        belegt = [(4, 9), (12, 16)]
        aus = r.verteile(3, belegt, 50)
        self.assertEqual(len(aus), 3)
        alle = sorted([*belegt, *((a, a + r.VERGLEICH_S) for a in aus)])
        for (_, ende), (start, _) in zip(alle, [*alle[1:], (50, 50)]):
            self.assertTrue(0 <= start - ende <= r.LUECKE_S, alle)
        self.assertEqual(r.verteile(3, belegt, 20), [])

    def test_einstieg_nennt_was_verglichen_wird(self):
        w = gesprochen("Zwei Motorräder treten heute gegeneinander an und zwar ganz genau. Zuerst kommt die Leistung dran. Viel Spass.")
        b = r.Buehne([{"typ": "intro", "titelzeile": "X"}, self.segment(1, "48 PS")], 0, w, 9)
        self.assertEqual([p["text"] for p in b.punkte], ["Leistung"])
        ohne = r.Buehne([{"typ": "intro", "titelzeile": "X"}, self.segment(1, "48 PS")], 0, gesprochen(TEXT), 20)
        self.assertEqual(ohne.punkte, [])

    def test_alle_abschnitte_zeichnen_mit_und_ohne_neue_felder(self):
        w = gesprochen(TEXT)
        dauer = w[-1]["end"] + 0.5
        for mehr in ({}, {"punkte": PUNKTE}):
            segmente = [{"typ": "intro", "titelzeile": "Zwei Motorräder im sehr langen Vergleich mit vielen Wörtern"},
                        self.segment(2, "48 PS", **mehr), self.segment(1, "73 PS", **mehr), {"typ": "outro"}]
            for a in range(4):
                b = r.Buehne(segmente, a, w, dauer)
                for n in range(0, round(dauer * r.FPS), 15):
                    bild = Image.new("RGB", (r.W, r.H), (120, 120, 120))
                    b.zeichne(bild, n / r.FPS, "Foto: Jemand")


    def test_nachweis_steht_in_jedem_abschnitt(self):
        segmente = [{"typ": "intro", "titelzeile": "X"}, self.segment(1, "48 PS"), {"typ": "outro"}]
        for a in range(3):
            b = r.Buehne(segmente, a, [], 20)
            # Auch während der Blende am Anfang und am Ende des Abschnitts.
            for n in [*range(0, 120), 240, 360, *range(585, 600)]:
                mit, ohne = (Image.new("RGB", (r.W, r.H), (120, 120, 120)) for _ in range(2))
                b.zeichne(mit, n / r.FPS, "Foto: Jemand · CC BY-SA 4.0")
                b.zeichne(ohne, n / r.FPS, "")
                self.assertIsNotNone(ImageChops.difference(mit, ohne).crop((960, 1000, r.W, r.H)).getbbox(), (a, n))

    def schluss(self, frage, credit=""):
        segmente = [{"typ": "intro", "titelzeile": "X"}, self.segment(1, "48 PS"), {"typ": "outro", **({"frage": frage} if frage else {})}]
        bild = Image.new("RGB", (r.W, r.H), (120, 120, 120))
        texte = []
        with mock.patch.object(r, "zeichne_schlagzeile", side_effect=lambda *a, **k: (texte.append((a, k)), echt(*a, **k))[1]):
            r.Buehne(segmente, 2, [], 20).zeichne(bild, 19, credit)
        return bild, texte

    def test_schlussfrage_ist_die_gesprochene(self):
        self.assertEqual(self.schluss("Womit warst du in den Alpen?")[1][0][0][3], "Womit warst du in den Alpen?")
        self.assertEqual(self.schluss(None)[1][0][0][3], "Welches Motorrad fehlt?")  # Pläne ohne das neue Feld

    def test_umbruch_wird_nicht_fuer_jedes_bild_neu_gesucht(self):
        frage = "Mit welchem Motorrad warst du zum ersten Mal in den Alpen?"
        self.schluss(frage)
        with mock.patch.object(r, "umbruch", side_effect=AssertionError("neu gesucht")):
            self.schluss(frage)

    def test_lange_schlussfrage_bleibt_im_bild(self):
        leer = Image.new("RGB", (r.W, r.H), (120, 120, 120))
        r.verdunkle(leer, 140)
        lang = "Welches gebrauchte Motorrad mit wenig Kilometern würdest du deiner besten Freundin " * 3 + "empfehlen?"
        for frage in ("Warum?", "Mit welchem Motorrad warst du zum ersten Mal in den Alpen?", lang):
            links, oben, rechts, unten = ImageChops.difference(self.schluss(frage)[0], leer).getbbox()
            self.assertTrue(links >= 100 and rechts <= r.W - 100 and oben >= 100, (frage, links, oben, rechts, unten))
            self.assertLess(unten, r.H - 46, frage)  # über dem Bildnachweis

    def test_viele_plaetze_bleiben_im_bild(self):
        segmente = [self.segment(10 - i, f"{40 + i} PS") for i in range(10)]
        b = r.Buehne(segmente, 9, [], 60)
        vergleich, ab = b.vergleiche[0]
        bild = Image.new("RGB", (r.W, r.H), (120, 120, 120))
        b.balken(bild, 2, *vergleich)
        self.assertGreater(ImageChops.difference(bild, Image.new("RGB", (r.W, r.H), (120, 120, 120))).getbbox()[1], 100)


class Ganzes(unittest.TestCase):
    def dauer(self, pfad, strom):
        aus = subprocess.run(["ffprobe", "-v", "error", "-select_streams", strom, "-count_packets", "-show_entries",
                              "stream=nb_read_packets,duration,width,height", "-of", "json", pfad],
                             check=True, capture_output=True, text=True).stdout
        return json.loads(aus)["streams"][0]

    def test_short_vom_plan_bis_zur_datei_auch_mit_kling_clip(self):
        with tempfile.TemporaryDirectory() as o:
            bilder = [{"datei": foto(o, f"f{i}.jpg"), "credit": "Foto: Jemand"} for i in range(3)]
            clip = os.path.join(o, "clip.mp4")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=5:r=24", clip], check=True)
            bilder[1].update({"video": clip, "max": 2})
            ton = os.path.join(o, "ton.mp3")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=d=8", ton], check=True)
            woerter = os.path.join(o, "woerter.json")
            with open(woerter, "w", encoding="utf-8") as f:
                json.dump(gesprochen("Kostet dich das 600 Euro? Prüfe zuerst die Gabel. Danach ist Schluss mit der Probe."), f)
            plan = os.path.join(o, "plan.json")
            with open(plan, "w", encoding="utf-8") as f:
                json.dump({"name": "Probe", "hook": "x", "kennzahlen": KENNZAHLEN, "audio": ton, "woerter": woerter,
                           "bilder": bilder}, f)
            aus = subprocess.run([sys.executable, "-B", "motorrad/short-render.py", plan], check=True, capture_output=True, text=True).stdout
            ergebnis = json.loads(aus.strip().splitlines()[-1])
            bild = self.dauer(os.path.join(o, "video.mp4"), "v:0")
            soll = round((r.tondauer(ton) + 0.7) * r.FPS)
            self.assertEqual((bild["width"], bild["height"], int(bild["nb_read_packets"])), (1080, 1920, soll))
            self.assertGreaterEqual(ergebnis["einstellungen"], 3)
            self.assertAlmostEqual(float(self.dauer(os.path.join(o, "video.mp4"), "a:0")["duration"]), soll / r.FPS, delta=0.1)

    def test_fehler_beim_kodieren_bricht_ab(self):
        with tempfile.TemporaryDirectory() as o:
            bilder = (Image.new("RGB", (64, 64)) for _ in range(3))
            with self.assertRaises((RuntimeError, OSError)):
                r.rechne_clip(os.path.join(o, "fehlt", "x.mp4"), (64, 64), 23, bilder, lambda bild, n: None)

    def test_kaputter_clip_meldet_einen_fehler(self):
        with tempfile.TemporaryDirectory() as o:
            pfad = os.path.join(o, "kaputt.mp4")
            with open(pfad, "wb") as f:
                f.write(b"kein Video")
            with self.assertRaises(Exception):
                list(r.clip_bilder(pfad, 2, 30, (1080, 1920), False))


class Lautstaerke(unittest.TestCase):
    """Beide Programme vom Plan bis zur Datei, mit leisem Ton, der in jedem Abschnitt nach einer Sekunde Stille einsetzt."""

    def ton(self, ordner, name, pegel):
        pfad = os.path.join(ordner, name)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=color=pink:seed=1:r=24000:d=4",
                        "-af", f"tremolo=f=4:d=0.6,loudnorm=I={pegel}:TP=-3,adelay=1000", "-ar", "24000", "-ac", "1", pfad], check=True)
        return pfad

    def messung(self, pfad):
        aus = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", pfad, "-vn", "-af",
                              "silencedetect=noise=-50dB:d=0.4,ebur128=peak=true", "-f", "null", "-"],
                             check=True, capture_output=True, text=True).stderr
        ende = aus[aus.rindex("Summary:"):]
        return {"lufs": float(re.search(r"I:\s+(\S+) LUFS", ende)[1]), "spitze": float(re.search(r"Peak:\s+(\S+) dBFS", ende)[1]),
                "einsatz": [float(x) for x in re.findall(r"silence_end: (\S+)", aus)]}

    def pruefe(self, programm, ordner, plan, dauer, einsaetze):
        pfad = os.path.join(ordner, "plan.json")
        with open(pfad, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        subprocess.run([sys.executable, "-B", programm, pfad], check=True, capture_output=True)
        video = os.path.join(ordner, "video.mp4")
        m = self.messung(video)
        self.assertAlmostEqual(m["lufs"], -16, delta=1)
        self.assertLessEqual(m["spitze"], -1.5)
        aus = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                              "stream=codec_type,duration,sample_rate,nb_read_packets", "-of", "json", video],
                             check=True, capture_output=True, text=True).stdout
        strom = {x["codec_type"]: x for x in json.loads(aus)["streams"]}
        self.assertEqual(strom["audio"]["sample_rate"], "44100")
        self.assertEqual(int(strom["video"]["nb_read_packets"]), round(dauer * r.FPS))
        self.assertAlmostEqual(float(strom["audio"]["duration"]), dauer, delta=0.1)
        self.assertGreaterEqual(len(m["einsatz"]), len(einsaetze))
        for ist, soll in zip(m["einsatz"], einsaetze):
            self.assertAlmostEqual(ist, soll, delta=0.05)

    def test_short(self):
        with tempfile.TemporaryDirectory() as o:
            plan = {"name": "Probe", "hook": "x", "kennzahlen": KENNZAHLEN, "audio": self.ton(o, "ton.wav", -20),
                    "bilder": [{"datei": foto(o)}]}
            self.pruefe("motorrad/short-render.py", o, plan, 5.7, [1])

    def test_langes_video_als_ganzes(self):
        with tempfile.TemporaryDirectory() as o:
            bild = foto(o)
            segmente = [
                {"typ": "intro", "titelzeile": "X"},
                {"typ": "modell", "rang": 1, "name": "Probe 1", "kennzahlen": KENNZAHLEN[:1]},
                {"typ": "outro"},
            ]
            for i, segment in enumerate(segmente):
                segment.update({"audio": self.ton(o, f"{i}.wav", -20), "bilder": [{"datei": bild}]})
            plan = {"segmente": segmente, "thumbnail": {"bild": bild, "text": "Probe"}}
            self.pruefe("motorrad/render.py", o, plan, 5.8 + 5.5 + 5.8, [1, 6.8, 12.3])
            # Angepasst wird erst das Ganze: Je Abschnitt würde die Lautstärke an den Übergängen springen.
            self.assertAlmostEqual(self.messung(os.path.join(o, "schnitt", "ton-01.wav"))["lufs"], -20, delta=1.5)


if __name__ == "__main__":
    unittest.main()
