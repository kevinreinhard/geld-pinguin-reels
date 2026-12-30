"""Schnitt für Motorrad Kompass: Ranglisten-Video mit Bewegtgrafik.

Aufruf: python motorrad/render.py build/motorrad/plan.json

Der Plan nennt je Abschnitt (intro, modell, outro) die Tondatei und die Fotos, dazu wenn vorhanden die
Wortzeiten ("woerter") und Stichworte ("punkte"). Fehlen sie, kommen die gesprochenen Zahlen ins Bild oder nichts.

Jedes Bild wird hier gezeichnet (Kamerafahrt auf dem Foto, darüber die Grafik) und als Rohbild an ffmpeg gegeben.
Eine Einstellung ist ein Prozess, es laufen so viele gleichzeitig wie Kerne da sind. Gerechnet wird in ganzen
Bildern, damit Bild und Ton auch nach neun Minuten noch zusammenpassen.

Die Bausteine im ersten Teil (Zahlen, Stichworte, Schnittplan, Kamera, Schriftbilder) nutzt auch short-render.py.
"""
import json
import os
import re
import subprocess
import sys
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, ImageOps

W, H, FPS = 1920, 1080, 30
# Lautstärke wie bei geld.pinguin (src/render.js). Der Spitzenwert liegt tiefer, weil AAC beim Kodieren überschiesst:
# Mit -1.5 kam ein langes Video auf -1.4 dBTP. loudnorm rechnet mit 192 kHz, darum zurück auf 44100.
TON_FILTER = "loudnorm=I=-16:TP=-1.8:LRA=11,aresample=44100,apad"
DUNKEL, AKZENT, WEISS, GRAU = (16, 20, 24), (255, 107, 26), (255, 255, 255), (200, 205, 210)

SCHRIFTEN = {
    "titel": ["assets/fonts/Anton-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "C:/Windows/Fonts/impact.ttf"],
    "fett": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"],
    # Die hinteren springen für Zeichen ein, die den vorderen fehlen: Fotografen heissen auch ウェルワィ.
    "normal": ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
               "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "C:/Windows/Fonts/YuGothM.ttc"],
}


# ---------------------------------------------------------------- Bewegung

def anteil(t, start, dauer):
    """Wie weit eine Bewegung ist, die bei `start` beginnt und `dauer` Sekunden braucht: 0 bis 1."""
    return min(1.0, max(0.0, (t - start) / dauer))


def weich(p):
    """Schnell los, sanft an."""
    return 1 - (1 - p) ** 3


def feder(p):
    """Wie `weich`, schiesst aber leicht über das Ziel hinaus."""
    return 1 + 2.2 * (p - 1) ** 3 + 1.2 * (p - 1) ** 2


def sichtbar(t, start, ende, ein=0.35, aus=0.2):
    """0 = weg, 1 = steht; läuft weich ein und wieder aus."""
    return weich(anteil(t, start, ein)) * (1 - anteil(t, ende - aus, aus))


# ---------------------------------------------------------------- Zahlen und Stichworte

EINHEIT = r"(PS|kW|Nm|kg|km/h|km|mm|cm³|cm|ccm|l|Liter|€|Euro|%)(?![\w/³])"
ZAHL = r"\d{1,3}(?:\.\d{3})+|\d+(?:,\d+)?"


def _messung(wert):
    """Der eine Messwert mit Einheit in einer Kennzahl, sonst None (Jahre, Spannen, reiner Text)."""
    if len(re.findall(ZAHL, wert)) != 1:
        return None
    return re.search(rf"({ZAHL})\s*{EINHEIT}", wert)


def _als_zahl(text):
    return float(text.replace(".", "").replace(",", "."))


def messwert(wert):
    treffer = _messung(wert)
    return (_als_zahl(treffer[1]), treffer[2]) if treffer else None


def zaehlwert(wert, p):
    """Text einer Kennzahl beim Hochzählen; bei p = 1 steht genau `wert` da."""
    treffer = _messung(wert)
    if p >= 1 or not treffer:
        return wert
    stellen = len(treffer[1].split(",")[1]) if "," in treffer[1] else 0
    zahl = f"{_als_zahl(treffer[1]) * p:.{stellen}f}".replace(".", ",")
    if "." in treffer[1] and len(zahl) > 3:
        zahl = f"{zahl[:-3]}.{zahl[-3:]}"
    return wert[: treffer.start(1)] + zahl + wert[treffer.end(1):]


def _kern(text):
    return re.sub(r"[\W_]", "", str(text).lower())


def lies_woerter(pfad):
    """Wortzeiten von src/tts.py. Einträge wie «48 PS» werden nach Zeichenzahl in Wörter aufgeteilt.
    Leer, wenn die Datei fehlt oder unbrauchbar ist: Das Video entsteht dann ohne Untertitel und Stichworte."""
    if not pfad or not os.path.exists(pfad):
        return []
    aus = []
    try:
        for w in lies(pfad):
            teile = w["text"].split()
            je = (w["end"] - w["start"]) / max(1, sum(map(len, teile)))
            start = w["start"]
            for i, teil in enumerate(teile):
                ende = w["end"] if i == len(teile) - 1 else start + je * len(teil)
                aus.append({"text": teil, "start": start, "end": ende})
                start = ende
    except (ValueError, KeyError, TypeError, AttributeError) as fehler:
        print(f"  Wortzeiten in {pfad} unbrauchbar ({fehler!r}), weiter ohne.", file=sys.stderr)
        return []
    return aus


def anker_zeit(anker, woerter):
    """Wann die Textstelle `anker` gesprochen wird; None, wenn sie nicht vorkommt."""
    gesucht, kette, anfang = _kern(anker), "", {}
    for w in woerter:
        anfang.setdefault(len(kette), w["start"])
        kette += _kern(w["text"])
    stelle = kette.find(gesucht) if gesucht else -1
    while stelle >= 0 and stelle not in anfang:
        stelle = kette.find(gesucht, stelle + 1)
    return anfang[stelle] if stelle >= 0 else None


SATZPAUSE_S = 0.45  # ab dieser Pause beginnt ein neuer Satz
GESPROCHENE_EINHEIT = {"ps", "euro", "kilo", "kilogramm", "kilometer", "millimeter", "zentimeter", "liter", "kubik",
                       "kubikzentimeter", "newtonmeter", "prozent"}
# Diese Wörter gehören zur Zahl: «bis zu 600 Euro» ist etwas anderes als «600 Euro».
VORSATZ = {"rund", "ab", "über", "unter", "fast", "knapp", "etwa", "circa", "gut", "mindestens", "höchstens", "maximal",
           "alle", "nur", "bis", "zu", "nach", "um"}


VERNEINT = {"nicht", "kein", "keine", "keinen", "als"}  # «nicht über 3000 Euro», «weniger als 3000 Euro»


def gesprochene_zahlen(woerter):
    """Rückfall ohne Stichworte: jede gesprochene Zahl mit Einheit, wörtlich samt Einschränkung oder Spanne.
    Was sich gekürzt anders liest als gesprochen, fällt weg."""
    ist_zahl = lambda i: i >= 0 and re.fullmatch(ZAHL, woerter[i]["text"])
    wort = lambda i: _kern(woerter[i]["text"]) if i >= 0 else ""
    aus = []
    for i in range(1, len(woerter)):
        if wort(i) not in GESPROCHENE_EINHEIT or not ist_zahl(i - 1):
            continue
        teile, von = [woerter[i - 1]["text"], woerter[i]["text"]], i - 1
        if ist_zahl(i - 3) and (wort(i - 2) == "bis" or (wort(i - 2) == "und" and wort(i - 4) == "zwischen")):
            teile, von = [woerter[i - 3]["text"], "bis", *teile], i - 3
        satz = lambda k: woerter[k]["start"] - woerter[k - 1]["end"] > SATZPAUSE_S or woerter[k - 1]["text"][-1] in ".!?"
        while von > 0 and wort(von - 1) in VORSATZ and not satz(von):
            von -= 1
            teile.insert(0, woerter[von]["text"])
        if wort(von - 1) not in VERNEINT:
            aus.append({"start": woerter[von]["start"], "text": " ".join(teile).strip(".,:;!?"), "zeichen": ""})
    return aus


def zahlen_belegt(text, woerter, kennzahlen=()):
    """Steht im Text eine Zahl, die weder gesprochen noch als Kennzahl gezeigt wird, ist sie nicht geprüft."""
    quelle = " ".join([w["text"] for w in woerter] + [k["wert"] for k in kennzahlen])
    zahlen = lambda s: {z.replace(".", "") for z in re.findall(ZAHL, s)}
    return zahlen(text) <= zahlen(quelle)


ORDNUNG = {"erstens": "1", "zweitens": "2", "drittens": "3", "viertens": "4", "fünftens": "5"}


def satzanfaenge(woerter):
    """Zeiten, zu denen nach einer deutlichen Sprechpause ein neuer Satz beginnt."""
    return [w["start"] for vor, w in zip(woerter, woerter[1:]) if w["start"] - vor["end"] > SATZPAUSE_S]


def kennzahl_zeit(woerter, kennzahlen, ab, bis):
    """Wann zwischen `ab` und `bis` zum ersten Mal eine der Kennzahlen gesprochen wird, sonst None."""
    werte = {z.replace(".", "") for k in kennzahlen for z in re.findall(ZAHL, k["wert"])}
    for p in gesprochene_zahlen(woerter):
        if ab <= p["start"] <= bis and werte & {z.replace(".", "") for z in re.findall(ZAHL, p["text"])}:
            return p["start"]
    return None


def stichworte(punkte, woerter, kennzahlen=(), dauer=3.2, abstand=1.6):
    """Einblendungen mit Start und Ende. Unbrauchbare Angaben fallen weg; bleibt keine, kommen die Zahlen."""
    aus = []
    for p in punkte if isinstance(punkte, list) else []:
        if not isinstance(p, dict) or not isinstance(p.get("text"), str) or not _kern(p["text"]):
            continue
        start = anker_zeit(p.get("anker") or "", woerter)
        if start is not None and zahlen_belegt(p["text"], woerter, kennzahlen):
            aus.append({"start": start, "text": p["text"].strip(), "zeichen": p["zeichen"] if isinstance(p.get("zeichen"), str) else ""})
    aus.sort(key=lambda p: p["start"])
    # Wird aufgezählt («Erstens … Zweitens …»), trägt das erste Stichwort danach die Nummer.
    for w in woerter:
        nummer = ORDNUNG.get(_kern(w["text"]))
        folgt = next((p for p in aus if w["start"] <= p["start"] < w["start"] + 4), None) if nummer else None
        if folgt:
            folgt["zeichen"] = nummer
    aus = sorted(aus or gesprochene_zahlen(woerter), key=lambda p: p["start"])
    fertig = []
    for p in aus:
        if fertig and p["start"] - fertig[-1]["start"] < abstand:
            continue
        if fertig:
            fertig[-1]["ende"] = min(fertig[-1]["ende"], p["start"])
        # Mit dem nächsten Satz ist der Punkt vorbei, sonst steht das alte Stichwort schon beim neuen Thema.
        satz = next((s for s in satzanfaenge(woerter) if s > p["start"] + 1.2), 1e9)
        fertig.append({**p, "ende": min(p["start"] + dauer, satz)})
    return fertig


# ---------------------------------------------------------------- Schnittplan

def schnitte(gesamt, woerter, takt, fest=()):
    """Startbilder der Einstellungen: rund alle `takt` Sekunden, auf einem Wortanfang, am liebsten nach einer Pause."""
    kandidaten = {}
    for vor, w in zip([None, *woerter], woerter):
        kandidaten[round(w["start"] * FPS)] = min(0.5, w["start"] - vor["end"]) if vor else 0
    schritt = takt * FPS
    grenzen = sorted({0, *(f for f in fest if 0 < f < gesamt)}) + [gesamt]
    aus = []
    for von, bis in zip(grenzen, grenzen[1:]):
        aus.append(von)
        while bis - aus[-1] > 1.6 * schritt:
            ziel = aus[-1] + schritt
            frei = [k for k in kandidaten if 0.65 * schritt <= k - aus[-1] <= 1.4 * schritt and bis - k >= 0.6 * schritt]
            aus.append(min(frei, key=lambda k: abs(k - ziel) / schritt - kandidaten[k]) if frei else round(ziel))
    return aus


# ---------------------------------------------------------------- Kamera

# Start und Ziel je Fahrt: Bildmitte (x, y als Anteil des Fotos) und Zoom.
FAHRTEN = {
    "heraus": ((0.5, 0.60, 1.50), (0.5, 0.58, 1.10)),
    "detail-links": ((0.46, 0.5, 1.02), (0.30, 0.60, 1.38)),
    "schwenk-rechts": ((0.24, 0.52, 1.14), (0.72, 0.52, 1.14)),
    "detail-rechts": ((0.54, 0.5, 1.02), (0.70, 0.60, 1.38)),
    "schwenk-links": ((0.76, 0.52, 1.14), (0.28, 0.52, 1.14)),
    "hinein": ((0.5, 0.5, 1.02), (0.5, 0.56, 1.26)),
}
FOLGE = ["heraus", "detail-links", "schwenk-rechts", "hinein", "detail-rechts", "schwenk-links"]
SCHNITTARTEN = ["hart", "stoss", "wisch"]
STOSS_BILDER, WISCH_BILDER = 7, 4


def ausschnitt(groesse, ziel, fahrt, n, bilder, ein, aus):
    """Kasten im Foto für Bild `n` und die Bewegungsunschärfe (1 = scharf)."""
    breit, hoch = groesse
    p = n / max(1, bilder - 1)
    p = 0.55 * weich(p) + 0.45 * p  # greift sofort zu und treibt dann weiter, statt stehen zu bleiben
    x, y, zoom = (a + (b - a) * p for a, b in zip(*FAHRTEN[fahrt]))
    if ziel[1] > ziel[0]:
        zoom = 1 + (zoom - 1) / 2  # hochkant ist der Ausschnitt schon eng, sonst bleibt vom Motorrad nur ein Teil
    versatz, unscharf = 0.0, 1
    if ein == "stoss" and n < STOSS_BILDER:
        zoom *= 1 + 0.16 * (1 - n / STOSS_BILDER) ** 2
    rest = bilder - 1 - n
    for art, bild, richtung in ((ein, n, -1), (aus, rest, 1)):
        if art == "wisch" and bild < WISCH_BILDER:
            q = (1 - bild / WISCH_BILDER) ** 2
            versatz, unscharf = richtung * 0.4 * q, 1 + round(22 * q)
    kasten_h = min(hoch, breit * ziel[1] / ziel[0]) / zoom
    kasten_b = kasten_h * ziel[0] / ziel[1]
    links = min(max(x * breit - kasten_b / 2 + versatz * kasten_b, 0), breit - kasten_b)
    oben = min(max(y * hoch - kasten_h / 2, 0), hoch - kasten_h)
    return (links, oben, links + kasten_b, oben + kasten_h), unscharf


def foto_bilder(datei, ziel, fahrt, bilder, ein, aus):
    foto = ImageOps.exif_transpose(Image.open(datei)).convert("RGB")
    # Einmal gut vergrössern, danach je Bild nur noch schnell ausschneiden: das braucht viel weniger Rechenzeit.
    faktor = max(ziel[0] / foto.width, ziel[1] / foto.height) * 1.15
    foto = foto.resize((round(foto.width * faktor), round(foto.height * faktor)), Image.Resampling.LANCZOS)
    for n in range(bilder):
        kasten, unscharf = ausschnitt(foto.size, ziel, fahrt, n, bilder, ein, aus)
        yield verwischt(foto.resize(ziel, Image.Resampling.BILINEAR, box=kasten), unscharf)


def verwischt(bild, staerke):
    if staerke <= 1:
        return bild
    return bild.resize((bild.width // staerke, bild.height), Image.Resampling.BOX).resize(bild.size, Image.Resampling.BILINEAR)


def clip_bilder(datei, nutz, bilder, ziel, rueckwaerts):
    """Der geprüfte Anfang eines Kling-Clips, auf `bilder` gestreckt und formatfüllend beschnitten."""
    laenge = bilder / FPS
    nutz = min(nutz, laenge)
    raum = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_space", "-of",
                           "default=nw=1:nk=1", datei], capture_output=True, text=True).stdout.strip()
    # Ohne Angabe nimmt ffmpeg bt601 an, HD-Clips sind aber bt709; die Farben kämen sonst verschoben an.
    matrix = ":in_color_matrix=bt709" if raum in ("", "unknown") else ""
    filter_ = (
        f"trim=0:{nutz:.3f},setpts=PTS-STARTPTS{',reverse' if rueckwaerts else ''},setpts={laenge / nutz:.4f}*PTS,fps={FPS},"
        f"scale={ziel[0]}:{ziel[1]}:force_original_aspect_ratio=increase:flags=lanczos{matrix},crop={ziel[0]}:{ziel[1]}"
    )
    groesse = ziel[0] * ziel[1] * 3
    prozess = subprocess.Popen(["ffmpeg", "-v", "error", "-i", datei, "-vf", filter_, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                               stdout=subprocess.PIPE)
    letztes = None
    try:
        for _ in range(bilder):
            roh = prozess.stdout.read(groesse)
            if len(roh) == groesse:
                letztes = Image.frombytes("RGB", ziel, roh)
            if letztes is None:
                raise RuntimeError(f"Clip {datei} liefert keine Bilder.")
            yield letztes.copy()  # fehlt am Ende ein Bild, bleibt das letzte stehen
    finally:
        prozess.stdout.close()
        prozess.wait()


# ---------------------------------------------------------------- Schriftbilder

@lru_cache(maxsize=256)
def schrift(art, groesse, nr=0):
    """Die `nr`-te vorhandene Schrift dieser Art; None, wenn es so viele nicht gibt."""
    da = [pfad for pfad in SCHRIFTEN[art] if os.path.exists(pfad)]
    if nr < len(da):
        return ImageFont.truetype(da[nr], groesse)
    return None if nr else ImageFont.load_default(groesse)


def kennt(font, zeichen):
    bild, kaestchen = font.getmask(zeichen), font.getmask("\U0010ffff")  # dieses Zeichen gibt es in keiner Schrift
    return (bild.size, bytes(bild)) != (kaestchen.size, bytes(kaestchen))


@lru_cache(maxsize=1024)
def schrift_fuer(zeichen, art):
    """Nummer der ersten Schrift, die das Zeichen kennt; None, wenn es überall ein Kästchen wäre."""
    nr = 0
    while font := schrift(art, 40, nr):
        if kennt(font, zeichen):
            return nr
        nr += 1
    return None


def laeufe(text, art, groesse):
    """Der Text in Stücken, jedes mit einer Schrift, die seine Zeichen kennt."""
    stuecke = []
    for zeichen in text:
        # Leer- und Zusatzzeichen haben kein eigenes Bild und bleiben beim Zeichen davor, wenn dessen Schrift sie kennt.
        bleibt = stuecke and _bildlos(zeichen) and kennt(schrift(art, 40, stuecke[-1][0]), zeichen)
        nr = stuecke[-1][0] if bleibt else schrift_fuer(zeichen, art) or 0
        if stuecke and stuecke[-1][0] == nr:
            stuecke[-1][1] += zeichen
        else:
            stuecke.append([nr, zeichen])
    return [(schrift(art, groesse, nr), stueck) for nr, stueck in stuecke]


def _bildlos(zeichen):
    return unicodedata.category(zeichen) in ("Zs", "Zl", "Zp", "Mn", "Mc", "Me", "Cc", "Cf")


def nachweis(credit):
    """Der Bildnachweis, wie er im Bild stehen kann. Fehlt für den Namen jede Schrift, verweist er auf die
    Beschreibung (dort steht jeder Name), statt Kästchen zu zeigen."""
    return " · ".join(
        "Foto: Name in der Beschreibung" if any(schrift_fuer(z, "normal") is None for z in teil) else teil
        for teil in credit.split(" · "))


def textbreite(text, art, groesse):
    return sum(font.getlength(stueck) for font, stueck in laeufe(text, art, groesse))


def passend(text, art, groesse, breite, kleinste=14):
    """Grösste Schriftgrösse bis `groesse`, bei der der Text in `breite` passt."""
    while groesse > kleinste and textbreite(text, art, groesse) > breite:
        groesse -= 2
    return groesse


def umbruch(text, art, groesse, breite):
    zeilen, zeile = [], ""
    for wort in text.split():
        probe = (zeile + " " + wort).strip()
        if zeile and textbreite(probe, art, groesse) > breite:
            zeilen.append(zeile)
            zeile = wort
        else:
            zeile = probe
    return zeilen + ([zeile] if zeile else [])


@lru_cache(maxsize=64)  # im laufenden Video für jedes Bild gleich
def gesetzt(text, art, groesse, breite, zeilen):
    """Grösse und Zeilen, damit der Text in `breite` und höchstens `zeilen` Zeilen passt."""
    while True:
        umbrochen = umbruch(text, art, groesse, breite)
        if groesse <= 24 or (len(umbrochen) <= zeilen and all(textbreite(z, art, groesse) <= breite for z in umbrochen)):
            # Zeilen ausgleichen, damit kein einzelnes Wort allein in der letzten Zeile steht.
            while breite > 10 and len(schmaler := umbruch(text, art, groesse, breite * 0.96)) == len(umbrochen) and \
                    max(textbreite(z, art, groesse) for z in schmaler) <= breite * 0.96:
                umbrochen, breite = schmaler, breite * 0.96
            return groesse, umbrochen
        groesse -= 4


@lru_cache(maxsize=512)
def text_bild(text, art, groesse, farbe=WEISS, kontur=0):
    """Text auf durchsichtigem Grund. Die Höhe hängt nur von der Schrift ab, damit Zeilen auf einer Linie stehen."""
    auf, ab = schrift(art, groesse).getmetrics()
    grund = (0, 0, 0) if kontur else farbe
    bild = Image.new("RGBA", (int(textbreite(text, art, groesse)) + 2 * kontur + 4, auf + ab + 2 * kontur), (*grund, 0))
    x = kontur + 1
    for font, stueck in laeufe(text, art, groesse):
        ImageDraw.Draw(bild).text((x, kontur + auf), stueck, font=font, fill=farbe, stroke_width=kontur,
                                  stroke_fill=(0, 0, 0), anchor="ls")
        x += font.getlength(stueck)
    return bild


@lru_cache(maxsize=128)
def kasten_bild(breite, hoehe, farbe, radius=14, leiste=""):
    """Kasten mit runden Ecken, dazu wahlweise eine farbige Leiste oben oder links."""
    bild = Image.new("RGBA", (breite, hoehe), (*farbe[:3], 0))
    z = ImageDraw.Draw(bild)
    z.rounded_rectangle([0, 0, breite - 1, hoehe - 1], radius=radius, fill=farbe)
    if leiste == "oben":
        z.rectangle([0, 0, breite - 1, 7], fill=AKZENT)
    if leiste == "links":
        z.rectangle([0, 0, 11, hoehe - 1], fill=AKZENT)
    return bild


@lru_cache(maxsize=16)
def zeichen_bild(art, groesse):
    """Kleines Bildzeichen zum Stichwort; unbekannte Arten geben None."""
    g = 200
    bild = Image.new("RGBA", (g, g), (*WEISS, 0))
    z = ImageDraw.Draw(bild)
    if art.isdigit():
        z.text((100, 104), art, font=schrift("titel", 190), fill=WEISS, anchor="mm")
    elif art == "warnung":
        z.polygon([(100, 14), (190, 180), (10, 180)], fill=WEISS)
        z.rectangle([91, 72, 109, 130], fill=AKZENT)
        z.ellipse([89, 142, 111, 164], fill=AKZENT)
    elif art == "geld":
        z.ellipse([12, 12, 188, 188], fill=WEISS)
        z.text((100, 100), "€", font=schrift("fett", 130), fill=AKZENT, anchor="mm")
    elif art == "pruefen":
        z.ellipse([20, 20, 132, 132], outline=WEISS, width=22)
        z.line([(120, 120), (178, 178)], fill=WEISS, width=30)
    elif art == "gut":
        z.line([(24, 106), (80, 160), (178, 44)], fill=WEISS, width=30, joint="curve")
    else:
        return None
    return bild.resize((groesse, groesse), Image.Resampling.LANCZOS)


def setze(bild, schicht, x, y, deck=1.0, skala=1.0):
    """Schicht auf das Bild legen; `skala` vergrössert um die Mitte."""
    if deck <= 0 or schicht is None:
        return
    if skala != 1:
        neu = (max(1, round(schicht.width * skala)), max(1, round(schicht.height * skala)))
        x, y = x + (schicht.width - neu[0]) / 2, y + (schicht.height - neu[1]) / 2
        schicht = schicht.resize(neu, Image.Resampling.BILINEAR)
    maske = schicht.getchannel("A")
    if deck < 1:
        maske = maske.point([round(i * deck) for i in range(256)])
    bild.paste(schicht.convert("RGB"), (round(x), round(y)), maske)


def zeichne_kennzahlen(bild, t, kennzahlen, start, ende, x, y, breite, hoehe, abstand, gross):
    """Bis zu drei Kästen, die nacheinander von unten kommen und hochzählen."""
    anzahl = len(kennzahlen)
    feld = (breite - abstand * (anzahl - 1)) // max(1, anzahl)
    rand = round(feld * 0.07)
    for i, k in enumerate(kennzahlen):
        ab = start + 0.14 * i
        if not ab <= t < ende:
            continue
        deck = min(1, anteil(t, ab, 0.15)) * (1 - anteil(t, ende - 0.2, 0.2))
        links = x + i * (feld + abstand)
        oben = y + round(70 * (1 - feder(anteil(t, ab, 0.4))))
        setze(bild, kasten_bild(feld, hoehe, (*DUNKEL, 235), leiste="oben"), links, oben, deck)
        label = k["label"].upper()
        setze(bild, text_bild(label, "fett", passend(label, "fett", round(gross * 0.39), feld - 2 * rand), GRAU),
              links + rand, oben + round(hoehe * 0.13), deck)
        groesse = passend(k["wert"], "titel", gross, feld - 2 * rand)
        stand = zaehlwert(k["wert"], weich(anteil(t, ab + 0.1, 0.9)))
        setze(bild, text_bild(stand, "titel", groesse), links + rand, oben + round(hoehe * 0.36), deck)


def zeichne_stichwort(bild, t, punkt, x, y, breite, gross):
    """Balken mit Zeichen und Stichwort, der von links hereinfährt; der Text folgt kurz danach."""
    deck = sichtbar(t, punkt["start"], punkt["ende"], ein=0.12, aus=0.18)
    if deck <= 0:
        return
    rand = round(gross * 0.3)
    marke = zeichen_bild(punkt["zeichen"], gross)
    vorn = gross + 2 * rand if marke else round(gross * 0.22)
    groesse, zeilen = gesetzt(punkt["text"].upper(), "titel", gross, breite - vorn - 2 * rand, 2)
    zeile_h = round(groesse * 1.28)
    hoehe = max(zeile_h * len(zeilen) + rand, gross + 2 * rand)
    laenge = vorn + 2 * rand + round(max(textbreite(z, "titel", groesse) for z in zeilen))
    p = feder(anteil(t, punkt["start"], 0.35))
    links = x - round((1 - p) * laenge)
    setze(bild, kasten_bild(laenge, hoehe, (*DUNKEL, 240)), links, y, deck)
    setze(bild, kasten_bild(vorn, hoehe, (*AKZENT, 255)), links, y, deck)
    if marke:
        puls = 1 + 0.25 * (1 - weich(anteil(t, punkt["start"] + 0.15, 0.4)))
        setze(bild, marke, links + rand, y + (hoehe - gross) // 2, deck, puls)
    for i, zeile in enumerate(zeilen):
        q = weich(anteil(t, punkt["start"] + 0.12 + 0.08 * i, 0.25))
        setze(bild, text_bild(zeile, "titel", groesse), links + vorn + rand - round(30 * (1 - q)),
              y + (hoehe - zeile_h * len(zeilen)) // 2 + i * zeile_h - round(groesse * 0.12), deck * q)


def zeichne_schlagzeile(bild, t, start, text, x, y, breite, gross, zeilen, mittig=False):
    """Grosse Schrift, vom ersten Bild an ganz lesbar; über rund eine Sekunde schlägt Wort für Wort ein. Rückgabe: Unterkante."""
    groesse, umbrochen = gesetzt(text.upper(), "titel", gross, breite, zeilen)
    zeile_h, nr, je = round(groesse * 1.24), 0, min(0.25, 1 / max(1, len(text.split())))
    for i, zeile in enumerate(umbrochen):
        links = x + ((breite - textbreite(zeile, "titel", groesse)) / 2 if mittig else 0)
        for wort in zeile.split():
            ab = start + je * nr
            nr += 1
            schlag = 0.13 * (1 - weich(anteil(t, ab, 0.25))) if t >= ab else 0
            farbe = AKZENT if i == len(umbrochen) - 1 and len(umbrochen) > 1 else WEISS
            setze(bild, text_bild(wort, "titel", groesse, farbe, 4), links - 5, y + i * zeile_h - 4, 1, 1 + schlag)
            links += textbreite(wort + " ", "titel", groesse)
    return y + len(umbrochen) * zeile_h


# ---------------------------------------------------------------- Rechnen

def ffmpeg(*argumente):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *argumente], check=True)


def tondauer(pfad):
    aus = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", pfad],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(aus.strip())


def lies(pfad):
    with open(pfad, encoding="utf-8") as f:
        return json.load(f)


def rechne_clip(ziel, groesse, crf, quelle, zeichne):
    """Zeichnet jedes Bild aus `quelle` mit `zeichne(bild, n)` fertig und kodiert es."""
    prozess = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{groesse[0]}x{groesse[1]}", "-r", str(FPS),
         "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709",
         "-color_primaries", "bt709", "-color_trc", "bt709", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), ziel],
        stdin=subprocess.PIPE)
    try:
        for n, bild in enumerate(quelle):
            zeichne(bild, n)
            prozess.stdin.write(bild.tobytes())
    finally:
        prozess.stdin.close()
        fertig = prozess.wait()
    if fertig:
        raise RuntimeError(f"ffmpeg brach bei {ziel} ab ({fertig}).")


def parallel(funktion, auftraege):
    """Ein Prozess je Kern; ein Fehler in einer Einstellung bricht den Lauf ab."""
    kerne = int(os.environ.get("RENDER_KERNE") or os.cpu_count() or 2)
    with ProcessPoolExecutor(max_workers=kerne) as pool:
        yield from pool.map(funktion, auftraege)


def liste(arbeit, name, dateien):
    pfad = os.path.join(arbeit, name)
    with open(pfad, "w", encoding="utf-8") as f:
        for datei in dateien:
            f.write("file '" + os.path.abspath(datei).replace("\\", "/") + "'\n")
    return pfad


# ---------------------------------------------------------------- Ranglisten-Video

WISCH_ZU, WISCH_AUF = 0.3, 0.35  # Sekunden der Blende beim Platzwechsel
KENN_S, VERGLEICH_S = 5.0, 5.0
LUECKE_S = 8  # länger soll im Abschnitt eines Modells nichts Neues fehlen
SCHLUSS_S = 5.5  # so lange steht die Frage am Ende
TAKT_S = {"intro": 2.4, "modell": 4.2, "outro": 3.6}
CHIP_Y, STICHWORT_Y = 50, 176


def wisch_steht(seg):
    """So lange füllt die Farbfläche das Bild; beim Sieger länger, damit er ein eigener Moment wird."""
    return 1.3 if seg.get("rang") == 1 else 0.55


def titel_s(seg):
    return wisch_steht(seg) + 2.6 if seg["typ"] == "modell" else 3.2


def vergleiche(segmente, nr):
    """Kennzahlen dieses Modells neben den schon gezeigten Plätzen, die mit den meisten Plätzen zuerst: [(Label, Zeilen)].
    Kommende Plätze fehlen absichtlich, sonst verriete die Grafik die Rangliste."""
    aus = []
    for k in segmente[nr].get("kennzahlen", [])[:3]:
        eigen = messwert(k["wert"])
        if not eigen:
            continue
        zeilen = []
        for seg in segmente[: nr + 1]:
            for anderes in seg.get("kennzahlen", [])[:3]:
                wert = messwert(anderes["wert"])
                if wert and wert[1] == eigen[1] and anderes["label"].lower() == k["label"].lower():
                    zeilen.append({"rang": seg["rang"], "name": seg["name"], "wert": anderes["wert"], "zahl": wert[0]})
        if len(zeilen) > 1:
            aus.append((k["label"], zeilen))
    return sorted(aus, key=lambda v: -len(v[1]))


def verteile(anzahl, belegt, bis):
    """Startzeiten für `anzahl` Einblendungen, jeweils in der Mitte der längsten Lücke über LUECKE_S."""
    aus, belegt = [], sorted(belegt)
    for _ in range(anzahl):
        ende, luecken = belegt[0][1], []
        for von, neu in [*belegt[1:], (bis, bis)]:
            luecken.append((von - ende, ende))
            ende = max(ende, neu)
        laenge, ab = max(luecken)
        if laenge <= LUECKE_S:
            break
        aus.append(ab + (laenge - VERGLEICH_S) / 2)
        belegt = sorted([*belegt, (aus[-1], aus[-1] + VERGLEICH_S)])
    return aus


@lru_cache(maxsize=1)
def verlauf_links(breite=1250, staerke=235):
    """Dunkler Verlauf von links, damit weisse Schrift auf jedem Foto lesbar bleibt."""
    maske = Image.new("L", (breite, 1))
    maske.putdata([int(staerke * (1 - x / breite) ** 1.3) for x in range(breite)])
    return maske.resize((breite, H))


def verdunkle(bild, deck):
    bild.paste((0, 0, 0), (0, 0, W, H), Image.new("L", (W, H), round(deck)))


class Buehne:
    """Zeichnet die Grafik eines Abschnitts; Zeiten in Sekunden ab Beginn des Abschnitts."""

    def __init__(self, segmente, nr, woerter, dauer):
        self.seg, self.dauer = segmente[nr], dauer
        self.typ = self.seg["typ"]
        self.modelle = [s for s in segmente if s["typ"] == "modell"]
        self.naechster = segmente[nr + 1] if nr + 1 < len(segmente) else None
        self.kennzahlen = self.seg.get("kennzahlen", [])[:3]
        self.titel, self.steht = titel_s(self.seg), wisch_steht(self.seg)
        self.kenn = (self.titel, min(dauer - 0.5, self.titel + KENN_S))
        punkte = []
        if self.typ == "modell":
            punkte = stichworte(self.seg.get("punkte"), woerter, self.kennzahlen, dauer=4.5, abstand=2.4)
            # Solange die Kästen stehen, wäre dieselbe Zahl doppelt im Bild.
            punkte = [p for p in punkte if p["start"] >= self.kenn[1] or not re.search(ZAHL, p["text"])]
        elif self.typ == "intro":
            # Nennt der Einstieg, was verglichen wird («Leistung, Gewicht …»), erscheint es im Bild.
            labels = dict.fromkeys(k["label"] for m in self.modelle for k in m.get("kennzahlen", [])[:3])
            punkte = [p for p in stichworte([{"anker": x, "text": x, "zeichen": "gut"} for x in labels], woerter, abstand=0.5)
                      if p["zeichen"]]
        # Während Titel und Schlagzeile stehen, bleibt der Platz für sie frei.
        self.punkte = [p for p in punkte if self.titel <= p["start"] < dauer - 1.2]
        for p in self.punkte:
            p["ende"] = min(p["ende"], dauer - 0.5)
        self.vergleiche = []
        if self.typ == "modell":
            alle = vergleiche(segmente, nr)
            belegt = [self.kenn, *((p["start"], p["ende"]) for p in self.punkte)]
            self.vergleiche = list(zip(alle, verteile(len(alle), belegt, dauer - 1)))

    def zeichne(self, bild, t, credit):
        getattr(self, "_" + self.typ)(bild, t)
        for p in self.punkte:
            zeichne_stichwort(bild, t, p, 60, STICHWORT_Y, 1000, 84)
        self.blende(bild, t)  # vor dem Bildnachweis, damit der auch auf der Farbfläche steht
        if credit:
            text = text_bild(nachweis(credit), "normal", 22)
            setze(bild, kasten_bild(text.width + 32, 46, (0, 0, 0, 150), radius=0), W - text.width - 32, H - 46)
            setze(bild, text, W - text.width - 16, H - 40)

    def blende(self, bild, t):
        """Farbfläche beim Platzwechsel: Sie schliesst am Ende eines Abschnitts und öffnet am Anfang des nächsten."""
        zu = self.dauer - WISCH_ZU
        if self.typ == "modell" and t < self.steht + WISCH_AUF:
            links = round(W * weich(anteil(t, self.steht, WISCH_AUF)))
            if links < W:
                bild.paste(DUNKEL, (max(0, links - 60), 0, W, H))
                bild.paste(AKZENT, (links, 0, W, H))
        elif self.naechster and self.naechster["typ"] == "modell" and t >= zu:
            rechts = round(W * weich(anteil(t, zu, WISCH_ZU - 1 / FPS)))
            bild.paste(DUNKEL, (0, 0, min(W, rechts + 60), H))
            if rechts:
                bild.paste(AKZENT, (0, 0, rechts, H))
            return
        else:
            return
        weg = 1 - anteil(t, self.steht, 0.12)
        sieger = self.seg["rang"] == 1
        text = text_bild(f"PLATZ {self.seg['rang']}", "titel", 440 if sieger else 380)
        setze(bild, text, (W - text.width) / 2, (H - text.height) / 2 - (120 if sieger else 20), weg,
              1 + 0.35 * (1 - weich(anteil(t, 0, 0.25))))
        if sieger:
            name = text_bild(self.seg["name"], "titel", passend(self.seg["name"], "titel", 170, W - 300), DUNKEL)
            setze(bild, name, (W - name.width) / 2, 720, weg * anteil(t, 0.4, 0.08), 1 + 0.5 * (1 - weich(anteil(t, 0.4, 0.25))))

    def _intro(self, bild, t):
        if t < self.titel:
            verdunkle(bild, 100 * (1 - anteil(t, self.titel - 0.25, 0.25)))
            unten = zeichne_schlagzeile(bild, t, 0, self.seg["titelzeile"], 160, 330, W - 320, 132, 3, mittig=True)
            klein = text_bild("MOTORRAD KOMPASS", "fett", 44, AKZENT)
            setze(bild, klein, (W - klein.width) / 2, unten + 20, anteil(t, 0.5, 0.3))
            return
        self.raetsel(bild, t - self.titel)
        if self.dauer > self.titel + 20:
            self.raetsel(bild, t - self.dauer + 5)  # nochmals, kurz bevor der erste Platz kommt

    def _modell(self, bild, t):
        name = self.seg["name"]
        if t < self.titel:
            deck = 1 - anteil(t, self.titel - 0.25, 0.25)
            maske = verlauf_links()
            bild.paste((0, 0, 0), (0, 0, maske.width, H), maske if deck == 1 else maske.point([round(i * deck) for i in range(256)]))
            los = self.steht + 0.15
            p = weich(anteil(t, los, 0.4))
            hoch = round(210 * p)
            if hoch:
                bild.paste(AKZENT, (90, 900 - hoch, 102, 900))
            q = weich(anteil(t, los + 0.12, 0.4))
            setze(bild, text_bild(name, "titel", passend(name, "titel", 170, 1150)), 130 - round(160 * (1 - q)), 700, q * deck)
        else:
            text = text_bild(f"#{self.seg['rang']}  {name}", "titel", passend(f"#{self.seg['rang']}  {name}", "titel", 54, 900))
            p = weich(anteil(t, self.titel, 0.35))
            x = 60 - round((1 - p) * 400)
            setze(bild, kasten_bild(text.width + 64, 96, (*DUNKEL, 225), leiste="links"), x, CHIP_Y, p)
            setze(bild, text, x + 36, CHIP_Y + (96 - text.height) // 2, p)
        zeichne_kennzahlen(bild, t, self.kennzahlen, *self.kenn, 120, 760, W - 240, 200, 30, 96)
        for vergleich, ab in self.vergleiche:
            self.balken(bild, t - ab, *vergleich)
        self.plaetze(bild)

    def _outro(self, bild, t):
        frage_ab = max(0, self.dauer - SCHLUSS_S)
        if t >= frage_ab:
            verdunkle(bild, 140)
            unten = zeichne_schlagzeile(bild, t, frage_ab, self.seg.get("frage") or "Welches Motorrad fehlt?",
                                        160, 400, W - 320, 150, 2, mittig=True)
            klein = text_bild("Schreib es in die Kommentare", "fett", 44, AKZENT)
            setze(bild, klein, (W - klein.width) / 2, unten + 20, anteil(t, frage_ab + 0.5, 0.3))
            return
        verdunkle(bild, 120)
        # Alle Plätze nochmals, von hinten nach vorn wie im Video.
        zeile_h = min(140, 860 // max(1, len(self.modelle)))
        oben = (H - zeile_h * len(self.modelle)) // 2 - 10
        schritt = min(0.5, (frage_ab - 1) / max(1, len(self.modelle))) if frage_ab > 1 else 0
        for i, m in enumerate(sorted(self.modelle, key=lambda m: m["rang"])):
            ab = 0.2 + schritt * (len(self.modelle) - 1 - i)
            p = feder(anteil(t, ab, 0.4))
            deck = anteil(t, ab, 0.15)
            x, y, hoch = 260 - round(500 * (1 - p)), oben + i * zeile_h, zeile_h - 14
            setze(bild, kasten_bild(1400, hoch, (*DUNKEL, 230)), x, y, deck)
            setze(bild, kasten_bild(120, hoch, (*(AKZENT if m["rang"] == 1 else (70, 78, 86)), 255)), x, y, deck)
            rang = text_bild(str(m["rang"]), "titel", round(hoch * 0.6))
            setze(bild, rang, x + 60 - rang.width / 2, y + (hoch - rang.height) / 2, deck)
            name = text_bild(m["name"], "titel", passend(m["name"], "titel", round(hoch * 0.55), 1200))
            setze(bild, name, x + 156, y + (hoch - name.height) / 2, deck)

    def raetsel(self, bild, t):
        """Ein Feld je Platz mit Fragezeichen; die Markierung wandert einmal zu Platz 1, dann ist Schluss."""
        anzahl = len(self.modelle)
        luecke = 24
        feld = min(200, (W - 120) // max(1, anzahl) - luecke)
        schritt = min(0.6, 2.8 / max(1, anzahl))
        los = 0.12 * anzahl + 0.4
        weg = 1 - anteil(t, los + schritt * anzahl + 0.6, 0.25)
        if t < 0 or not weg:
            return
        links = (W - anzahl * feld - (anzahl - 1) * luecke) / 2
        for i, m in enumerate(self.modelle):
            p = feder(anteil(t, 0.12 * i, 0.4))
            deck = anteil(t, 0.12 * i, 0.15) * weg
            seit = t - los - schritt * i  # so lange ist die Markierung schon da
            dran = 0 <= seit < schritt or (i == anzahl - 1 and seit >= 0)
            hub = 1 + 0.12 * (1 - anteil(seit, 0, 0.5)) if dran else 1
            x, y = links + i * (feld + luecke), 740 + 160 * (1 - p)
            setze(bild, kasten_bild(feld, 220, (*(AKZENT if dran else DUNKEL), 235)), x, y, deck, hub)
            for text, art, groesse, oben in ((f"PLATZ {m['rang']}", "fett", passend(f"PLATZ {m['rang']}", "fett", 30, feld - 20), 18), ("?", "titel", 120, 42)):
                schicht = text_bild(text, art, groesse)
                setze(bild, schicht, x + (feld - schicht.width) / 2, y + oben, deck, hub)

    def plaetze(self, bild):
        """Leiste unten links: welche Plätze schon dran waren und welche noch kommen."""
        for i, m in enumerate(self.modelle):
            dran, vorbei = m["rang"] == self.seg["rang"], m["rang"] > self.seg["rang"]
            x, y = 60 + i * 92, 968  # endet über dem Bildnachweis
            setze(bild, kasten_bild(80, 62, (*(AKZENT if dran else (70, 78, 86) if vorbei else DUNKEL), 235), radius=8), x, y)
            nummer = text_bild(str(m["rang"]), "titel", 40, WEISS if dran else GRAU)
            setze(bild, nummer, x + 40 - nummer.width / 2, y + 31 - nummer.height / 2)

    def balken(self, bild, t, label, zeilen):
        """Kennzahl im Vergleich mit den bisherigen Plätzen, rechts im Bild."""
        if not 0 <= t < VERGLEICH_S:
            return
        zeilen = zeilen[-7:]  # mehr Zeilen haben keinen Platz
        deck = sichtbar(t, 0, VERGLEICH_S)
        zeile_h, breite = 96, 900
        hoch = 112 + zeile_h * len(zeilen)
        x, y = W - 60 - breite + round(200 * (1 - weich(anteil(t, 0, 0.35)))), 960 - hoch
        setze(bild, kasten_bild(breite, hoch, (*DUNKEL, 235), leiste="oben"), x, y, deck)
        titel = f"{label} im Vergleich".upper()
        setze(bild, text_bild(titel, "fett", passend(titel, "fett", 38, breite - 60), GRAU), x + 30, y + 34, deck)
        groesster = max(z["zahl"] for z in zeilen) or 1
        for i, z in enumerate(zeilen):
            eigen = i == len(zeilen) - 1
            p = weich(anteil(t, 0.3 + 0.12 * i, 0.7))
            oben = y + 92 + i * zeile_h
            text = f"#{z['rang']} {z['name']}"
            setze(bild, text_bild(text, "fett", passend(text, "fett", 32, breite - 60), WEISS if eigen else GRAU), x + 30, oben, deck)
            lang = round((breite - 270) * z["zahl"] / groesster * p)
            if lang > 8:
                setze(bild, kasten_bild(lang, 34, (*(AKZENT if eigen else (110, 118, 126)), 255), radius=4), x + 30, oben + 44, deck)
            setze(bild, text_bild(zaehlwert(z["wert"], p), "titel", 44), x + 44 + max(lang, 0), oben + 26, deck)


@lru_cache(maxsize=2)
def buehne(plan_pfad, nr, dauer):
    segmente = lies(plan_pfad)["segmente"]
    return Buehne(segmente, nr, lies_woerter(segmente[nr].get("woerter")), dauer)


def einstellung(auftrag):
    b = buehne(auftrag["plan"], auftrag["abschnitt"], auftrag["dauer"])
    quelle = foto_bilder(auftrag["foto"], (W, H), auftrag["fahrt"], auftrag["bilder"], auftrag["ein"], auftrag["aus"])
    rechne_clip(auftrag["ziel"], (W, H), 23, quelle,
                lambda bild, n: b.zeichne(bild, (auftrag["start"] + n) / FPS, auftrag["credit"]))
    return auftrag["ziel"]


def vorschaubild(plan, ordner):
    quelle = plan["thumbnail"]
    bild = ImageOps.fit(ImageOps.exif_transpose(Image.open(quelle["bild"])).convert("RGB"), (1280, 720), Image.Resampling.LANCZOS)
    bild = bild.convert("RGBA")
    schicht = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    z = ImageDraw.Draw(schicht)
    for x in range(900):
        z.line([(x, 0), (x, 720)], fill=(0, 0, 0, int(240 * (1 - x / 900) ** 1.2)))
    bild = Image.alpha_composite(bild, schicht)
    z = ImageDraw.Draw(bild)
    woerter = quelle["text"].upper().split()[:3]
    # Anton ist deutlich höher als seine Nenngrösse: Zeilenhöhe messen statt schätzen.
    fonts = [schrift("titel", passend(wort, "titel", 150, 620, kleinste=80)) for wort in woerter]
    hoehen = [z.textbbox((0, 0), wort, font=f, stroke_width=6)[3] + 18 for wort, f in zip(woerter, fonts)]
    y = (720 - sum(hoehen)) // 2
    for i, (wort, font) in enumerate(zip(woerter, fonts)):
        z.text((60, y), wort, font=font, fill=AKZENT if i == len(woerter) - 1 else WEISS,
               stroke_width=6, stroke_fill=(0, 0, 0))
        y += hoehen[i]
    bild.convert("RGB").save(os.path.join(ordner, "thumbnail.jpg"), quality=92)


def main():
    plan = lies(sys.argv[1])
    ordner = os.path.dirname(sys.argv[1])
    arbeit = os.path.join(ordner, "schnitt")
    os.makedirs(arbeit, exist_ok=True)

    auftraege, toene, laufzeit = [], [], 0.0
    for a, abschnitt in enumerate(plan["segmente"]):
        pause = 0.8 if abschnitt["typ"] != "modell" else 0.5
        gesamt = round((tondauer(abschnitt["audio"]) + pause) * FPS)
        woerter = lies_woerter(abschnitt.get("woerter"))
        fest = [round(titel_s(abschnitt) * FPS)] if abschnitt["typ"] != "outro" else [gesamt - round(SCHLUSS_S * FPS)]
        starts = schnitte(gesamt, woerter, TAKT_S[abschnitt["typ"]], [f for f in fest if FPS < f < gesamt - FPS])
        for n, (start, ende) in enumerate(zip(starts, starts[1:] + [gesamt])):
            foto = abschnitt["bilder"][n % len(abschnitt["bilder"])]
            auftraege.append({
                "plan": sys.argv[1], "abschnitt": a, "dauer": gesamt / FPS, "start": start, "bilder": ende - start,
                "foto": foto["datei"], "credit": foto.get("credit", ""),
                # Kommt ein Foto wieder, bekommt es eine andere Fahrt, auch wenn Fotos und Fahrten gleich viele sind.
                "fahrt": FOLGE[(n + n // len(abschnitt["bilder"])) % len(FOLGE)],
                "ein": "hart" if n == 0 else SCHNITTARTEN[1 + n % 2],
                "aus": "hart" if ende == gesamt else SCHNITTARTEN[1 + (n + 1) % 2],
                "ziel": os.path.join(arbeit, f"clip-{a:02d}-{n:03d}.mp4"),
            })

        ton = os.path.join(arbeit, f"ton-{a:02d}.wav")
        ffmpeg("-i", abschnitt["audio"], "-af", "apad", "-t", f"{gesamt / FPS:.4f}", "-ar", "44100", "-ac", "2", ton)
        toene.append(ton)
        laufzeit += gesamt / FPS
        print(f"  Abschnitt {a + 1}/{len(plan['segmente'])} ({abschnitt['typ']}): {len(starts)} Einstellungen, {gesamt / FPS:.1f} s", flush=True)

    clips = []
    for clip in parallel(einstellung, auftraege):
        clips.append(clip)
        if len(clips) % 20 == 0:
            print(f"  {len(clips)}/{len(auftraege)} Einstellungen gerechnet", flush=True)

    video = os.path.join(ordner, "video.mp4")
    ffmpeg("-f", "concat", "-safe", "0", "-i", liste(arbeit, "clips.txt", clips),
           "-f", "concat", "-safe", "0", "-i", liste(arbeit, "ton.txt", toene),
           "-c:v", "copy", "-af", TON_FILTER, "-t", f"{laufzeit:.4f}",  # über den ganzen Ton, sonst springt die Lautstärke
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", video)

    vorschaubild(plan, ordner)

    # Einzelbilder für die Sichtkontrolle: je eines aus jeder Einstellungsart.
    kontrolle = os.path.join(ordner, "kontrolle")
    os.makedirs(kontrolle, exist_ok=True)
    for i, stelle in enumerate([0.01, 0.06, 0.14, 0.17, 0.35, 0.5, 0.7, 0.99]):
        ffmpeg("-ss", f"{max(0, min(laufzeit * stelle, laufzeit - 0.2)):.2f}", "-i", video, "-frames:v", "1", "-vf", "scale=960:-1",
               os.path.join(kontrolle, f"bild-{i}.jpg"))

    # Alle verwendeten Fotos auf einem Bogen: So fällt ein falsches Modell auf, ohne das Video durchzusehen.
    fotos = []
    for abschnitt in plan["segmente"]:
        if abschnitt["typ"] == "modell":
            fotos += [(abschnitt["name"], f["datei"]) for f in abschnitt["bilder"]]
    spalten = 6
    bogen = Image.new("RGB", (spalten * 320, ((len(fotos) + spalten - 1) // spalten) * 200), DUNKEL)
    z = ImageDraw.Draw(bogen)
    for i, (name, datei) in enumerate(fotos):
        x, y = (i % spalten) * 320, (i // spalten) * 200
        bogen.paste(ImageOps.fit(Image.open(datei).convert("RGB"), (320, 180)), (x, y))
        z.text((x + 6, y + 182), name[:34], font=schrift("normal", 14), fill=WEISS)
    bogen.save(os.path.join(kontrolle, "fotos.jpg"), quality=85)

    print(json.dumps({"ok": True, "dauer": round(laufzeit, 1), "einstellungen": len(clips)}))


if __name__ == "__main__":
    main()
