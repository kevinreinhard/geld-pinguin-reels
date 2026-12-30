"""Schnitt für die Shorts von Motorrad Kompass: hochkant, ein Modell, unter einer Minute.

Aufruf: python motorrad/short-render.py build/motorrad-shorts/1/plan.json

Aufbau des Bildes (1080x1920): Das Foto füllt das ganze Hochformat, rund alle 2 Sekunden wechselt auf einem
Wortanfang die Einstellung und mit ihr die Kamerabewegung. Darüber laufen:
  - Einstieg: die Frage steht im ersten Bild und schlägt dann Wort für Wort ein
  - danach oben je Punkt ein Stichwort, sobald er gesprochen wird, und die drei Kennzahlen, die hochzählen
  - Schluss: die Frage nach dem nächsten Modell und die Kennzahlen nochmals
  - immer: Untertitel mit hervorgehobenem gesprochenem Wort und der Bildnachweis
Hat ein Bild einen Kling-Clip ("video", "max" in Sekunden), läuft statt der Fahrt der geprüfte Anfang des Clips.
Rechts und ganz unten bleibt frei, dort liegen die Knöpfe und der Titel von YouTube.

Die Bausteine (Zahlen, Stichworte, Kamera, Schriftbilder) stehen in render.py.
"""
import json
import os
import re
import sys
from functools import lru_cache

from PIL import Image

from render import (AKZENT, DUNKEL, FOLGE, FPS, SCHNITTARTEN, TON_FILTER, WEISS, ZAHL, anker_zeit, anteil, clip_bilder, ffmpeg,
                    foto_bilder, kasten_bild, kennzahl_zeit, lies, lies_woerter, liste, nachweis, parallel, passend, rechne_clip, schnitte, setze,
                    stichworte, text_bild, textbreite, tondauer, umbruch, weich, zahlen_belegt, zeichne_kennzahlen, zeichne_schlagzeile,
                    zeichne_stichwort)

W, H = 1080, 1920
RAND = 50
NUTZBAR = 900  # rechts davon liegen die Knöpfe von YouTube
KOPF_Y, STICHWORT_Y, KENN_Y, UNTERTITEL_Y = 226, 330, 1260, 1450
TAKT_S = 2.2
EINSTIEG_S = 2.6  # rund so lange steht die Frage
KENN_S = 3.0
SCHLUSS_S = 3.0  # Schlusskarte, wenn der Schlusssatz im Ton nicht zu finden ist
SCHLUSSSATZ = "Welches Modell als Nächstes"  # schreibt skript.js wörtlich vor
FRAGE_OHNE = "Gebraucht ein guter Kauf?"  # wenn das Skript keine Frage mitgibt


def frage_von(plan, woerter):
    """Die Frage für den Einstieg. Eine Zahl darin muss gesprochen werden oder eine Kennzahl sein."""
    for text in (plan.get("frage"), plan.get("hook")):
        if isinstance(text, str) and text.strip().endswith("?") and zahlen_belegt(text, woerter, plan.get("kennzahlen", [])):
            return text.strip()
    return FRAGE_OHNE


def gruppen(woerter):
    """Untertitel in kurzen Happen: höchstens drei Wörter oder 18 Zeichen, neue Gruppe nach einer Sprechpause."""
    aus, aktuell = [], []
    for w in woerter:
        text = " ".join(x["text"] for x in aktuell + [w])
        pause = aktuell and w["start"] - aktuell[-1]["end"] > 0.35
        if aktuell and (len(aktuell) == 3 or len(text) > 18 or pause):
            aus.append(aktuell)
            aktuell = []
        aktuell.append(w)
    if aktuell:
        aus.append(aktuell)
    return aus


@lru_cache(maxsize=2)
def verlauf(voll):
    """Deckkraft je Zeile: oben von 140 auf 0 (bis Zeile 760, nur mit `voll`), unten von 0 auf 150 (Zeile 1150 bis 1600)."""
    maske = Image.new("L", (1, H))
    maske.putdata([round(max(140 * (1 - y / 760) if voll else 0, 150 * min(1, (y - 1150) / 450), 0)) for y in range(H)])
    return maske.resize((W, H))


class Buehne:
    """Zeichnet die ganze Grafik des Shorts; `t` in Sekunden ab Videobeginn."""

    def __init__(self, plan, woerter, gesamt):
        self.name = plan["name"].upper()
        self.kennzahlen = plan.get("kennzahlen", [])[:3]
        self.frage = frage_von(plan, woerter)
        hook = plan.get("hook") or ""
        self.hook = hook if hook != self.frage and zahlen_belegt(hook, woerter, self.kennzahlen) else ""
        dauer = gesamt / FPS
        satz = anker_zeit(SCHLUSSSATZ, woerter)
        self.schluss = satz if satz and dauer / 2 < satz < dauer - 1.5 else dauer - SCHLUSS_S
        # Der Einstieg endet mit dem ersten Schnitt, der auf einen Wortanfang fällt.
        starts = schnitte(gesamt, woerter, EINSTIEG_S)
        self.einstieg = min(starts[1] if len(starts) > 1 else gesamt, 3.4 * FPS) / FPS
        self.schnitte = schnitte(gesamt, woerter, TAKT_S, [round(self.einstieg * FPS), round(self.schluss * FPS)])
        self.punkte = [p for p in stichworte(plan.get("punkte"), woerter, self.kennzahlen)
                       if self.einstieg <= p["start"] < self.schluss - 0.8]
        # Die Kästen kommen, wenn eine der Zahlen gesprochen wird, sonst gleich nach dem Einstieg.
        ab = kennzahl_zeit(woerter, self.kennzahlen, self.einstieg, self.schluss - 1.5) or self.einstieg + 0.15
        self.kenn = (ab, min(ab + KENN_S, self.schluss))
        self.durchgehend = self.schluss - self.kenn[1] < 2  # so kurz vor dem Schluss bleiben sie bis zum Ende stehen
        self.punkte = [p for p in self.punkte if not (ab - 0.5 <= p["start"] < self.kenn[1] and re.search(ZAHL, p["text"]))]
        for p in self.punkte:
            p["ende"] = min(p["ende"], self.schluss)
        self.gruppen = gruppen(woerter)

    def zeichne(self, bild, t, credit):
        voll = t < self.einstieg or t >= self.schluss
        bild.paste(DUNKEL, (0, 0, W, H), verlauf(voll))
        if credit:
            credit = nachweis(credit)
            groesse = passend(credit, "normal", 20, NUTZBAR - RAND - 10, kleinste=18)
            for i, zeile in enumerate(reversed(umbruch(credit, "normal", groesse, NUTZBAR - RAND - 10))):
                setze(bild, text_bild(zeile, "normal", groesse, WEISS, 2), RAND, KENN_Y - 40 - 26 * i)
        if t < self.einstieg:
            self.kopf_einstieg(bild, t)
        elif t < self.schluss:
            self.kopf_schlicht(bild, t)
            for p in self.punkte:
                zeichne_stichwort(bild, t, p, RAND, STICHWORT_Y, W - 2 * RAND, 92)
            self.kaesten(bild, t, self.kenn[0], 1e9 if self.durchgehend else self.kenn[1])
        else:
            self.kopf_schluss(bild, t - self.schluss)
            self.kaesten(bild, t, self.kenn[0] if self.durchgehend else self.schluss + 0.1, 1e9)
        self.untertitel(bild, t)

    def kaesten(self, bild, t, start, ende):
        zeichne_kennzahlen(bild, t, self.kennzahlen, start, ende, RAND, KENN_Y, NUTZBAR - RAND, 172, 14, 74)

    def kopf_einstieg(self, bild, t):
        setze(bild, text_bild(self.name, "titel", passend(self.name, "titel", 60, W - 2 * RAND - 34), AKZENT), RAND + 34, KOPF_Y)
        unten = zeichne_schlagzeile(bild, t, 0, self.frage, RAND + 34, 320, W - 2 * RAND - 60, 150, 3)
        if self.hook:
            p = weich(anteil(t, 1.0, 0.3))
            text = text_bild(self.hook, "fett", passend(self.hook, "fett", 42, NUTZBAR - RAND - 44), WEISS, 2)
            setze(bild, text, RAND + 34 - round(60 * (1 - p)), unten + 16, p)
        # Der Strich wächst mit der Frage nach unten.
        bild.paste(AKZENT, (RAND, KOPF_Y + 10, RAND + 10, KOPF_Y + 10 + round((unten - KOPF_Y - 10) * weich(anteil(t, -0.1, 0.6)))))

    def kopf_schlicht(self, bild, t):
        p = weich(anteil(t, self.einstieg, 0.3))
        text = text_bild(self.name, "titel", passend(self.name, "titel", 40, 600))
        x = RAND - round((1 - p) * 300)
        setze(bild, kasten_bild(text.width + 50, 72, (*DUNKEL, 215), leiste="links"), x, KOPF_Y + 6, p)
        setze(bild, text, x + 30, KOPF_Y + 6 + (72 - text.height) // 2, p)

    def kopf_schluss(self, bild, t):
        setze(bild, text_bild(self.name, "titel", passend(self.name, "titel", 60, W - 2 * RAND - 34), AKZENT), RAND + 34, KOPF_Y)
        unten = zeichne_schlagzeile(bild, t, 0, SCHLUSSSATZ + "?", RAND + 34, 320, W - 2 * RAND - 60, 130, 3)
        setze(bild, text_bild("Schreib es in die Kommentare", "fett", 42, WEISS, 2), RAND + 34, unten + 16, anteil(t, 0.8, 0.3))
        bild.paste(AKZENT, (RAND, KOPF_Y + 10, RAND + 10, KOPF_Y + 10 + round((unten - KOPF_Y - 10) * weich(anteil(t, -0.1, 0.5)))))

    def untertitel(self, bild, t):
        for i, gruppe in enumerate(self.gruppen):
            ende = min(gruppe[-1]["end"] + 0.6, self.gruppen[i + 1][0]["start"] if i + 1 < len(self.gruppen) else 1e9)
            if gruppe[0]["start"] <= t < ende:
                break
        else:
            return
        texte = [w["text"].upper() for w in gruppe]
        breite = NUTZBAR - RAND - 50  # der Kasten um das gesprochene Wort steht seitlich über
        groesse = passend(" ".join(texte), "titel", 92, breite)
        luecke = textbreite(" ", "titel", groesse) + 8
        lagen = [textbreite(x, "titel", groesse) for x in texte]
        x = RAND + 25 + (breite - sum(lagen) - luecke * (len(texte) - 1)) / 2
        jetzt = max(k for k, w in enumerate(gruppe) if w["start"] <= t)
        for k, (text, lage) in enumerate(zip(texte, lagen)):
            schicht = text_bild(text, "titel", groesse, WEISS, 5)
            y = UNTERTITEL_Y + (92 - groesse) * 0.75
            if k == jetzt:
                p = weich(anteil(t, gruppe[k]["start"], 0.12))
                kasten = kasten_bild(round(lage) + 28, round(groesse * 1.32), (*AKZENT, 255))
                setze(bild, kasten, x - 14, y + groesse * 0.12, 1, 0.8 + 0.2 * p)
            setze(bild, schicht, x - 6, y - 5)
            x += lage + luecke


@lru_cache(maxsize=1)
def buehne(plan_pfad, gesamt):
    plan = lies(plan_pfad)
    return Buehne(plan, lies_woerter(plan.get("woerter")), gesamt)


def einstellung(auftrag):
    b = buehne(auftrag["plan"], auftrag["gesamt"])
    if auftrag["video"]:
        quelle = clip_bilder(auftrag["video"], auftrag["max"], auftrag["bilder"], (W, H), auftrag["zweite_runde"])
    else:
        quelle = foto_bilder(auftrag["foto"], (W, H), auftrag["fahrt"], auftrag["bilder"], auftrag["ein"], auftrag["aus"])
    rechne_clip(auftrag["ziel"], (W, H), 20, quelle,
                lambda bild, n: b.zeichne(bild, (auftrag["start"] + n) / FPS, auftrag["credit"]))
    return auftrag["ziel"]


def main():
    plan = lies(sys.argv[1])
    ordner = os.path.dirname(sys.argv[1])
    arbeit = os.path.join(ordner, "schnitt")
    os.makedirs(arbeit, exist_ok=True)

    gesamt = round((tondauer(plan["audio"]) + 0.7) * FPS)
    starts = buehne(sys.argv[1], gesamt).schnitte
    auftraege = []
    for n, (start, ende) in enumerate(zip(starts, starts[1:] + [gesamt])):
        eintrag, runde = plan["bilder"][n % len(plan["bilder"])], n // len(plan["bilder"])
        auftraege.append({
            "plan": sys.argv[1], "gesamt": gesamt, "start": start, "bilder": ende - start,
            "foto": eintrag["datei"], "credit": eintrag.get("credit", ""), "video": eintrag.get("video"), "max": eintrag.get("max"),
            # Kommt ein Bild wieder, bekommt das Foto eine andere Fahrt und der Clip läuft rückwärts.
            "fahrt": FOLGE[(n + runde) % len(FOLGE)], "zweite_runde": runde % 2 == 1,
            "ein": "hart" if n == 0 else SCHNITTARTEN[1 + n % 2],
            "aus": "hart" if ende == gesamt else SCHNITTARTEN[1 + (n + 1) % 2],
            "ziel": os.path.join(arbeit, f"clip-{n:02d}.mp4"),
        })
    clips = list(parallel(einstellung, auftraege))

    dauer = gesamt / FPS
    video = os.path.join(ordner, "video.mp4")
    ffmpeg("-f", "concat", "-safe", "0", "-i", liste(arbeit, "clips.txt", clips), "-i", plan["audio"],
           "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", TON_FILTER, "-t", f"{dauer:.4f}",
           "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart", video)

    kontrolle = os.path.join(ordner, "kontrolle")
    os.makedirs(kontrolle, exist_ok=True)
    for i, stelle in enumerate([0.04, 0.5, 0.92]):
        ffmpeg("-ss", f"{dauer * stelle:.2f}", "-i", video, "-frames:v", "1", "-vf", "scale=540:-1",
               os.path.join(kontrolle, f"bild-{i}.jpg"))

    print(json.dumps({"ok": True, "dauer": round(dauer, 1), "einstellungen": len(clips)}))


if __name__ == "__main__":
    main()
