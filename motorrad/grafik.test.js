// node --test motorrad/grafik.test.js   Die Muster müssen zeigen, was die Grafik kann: mit und ohne die neuen Felder.
import test from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import { beschreibung, schlussfrage } from "./index.js";

const lies = (p) => JSON.parse(fs.readFileSync(p, "utf8"));
const shorts = lies("motorrad/shorts-muster.json").map((e) => e.skript);
const lang = lies("motorrad/muster.json").skript.modelle;

test("jeder Anker im Muster steht wörtlich im gesprochenen Text", () => {
  for (const s of [...shorts, ...lang]) {
    for (const p of s.punkte ?? []) {
      assert.ok(s.text.includes(p.anker), p.anker);
      assert.ok(p.text.length <= 24, p.text);
    }
  }
});
test("je ein Muster mit und ohne Stichworte, damit auch der Rückfall geprüft wird", () => {
  for (const satz of [shorts, lang]) {
    assert.ok(satz.some((s) => s.punkte?.length));
    assert.ok(satz.some((s) => !s.punkte));
  }
});
test("skript.js und render.py kennen dieselben Zeichen", () => {
  const erlaubt = fs.readFileSync("motorrad/skript.js", "utf8").match(/zeichen: \{ type: "string", enum: (\[.*?\])/)[1];
  const gemalt = [...fs.readFileSync("motorrad/render.py", "utf8").matchAll(/if art == "(\w+)":\n {8}z\./g)].map((m) => m[1]);
  assert.deepEqual(JSON.parse(erlaubt).filter((z) => z !== "ohne").sort(), gemalt.sort());
});

const bilder = (anzahl) =>
  Array.from({ length: anzahl }, (_, i) => ({ titel: `Foto ${i} eines Motorrads.jpg`, autor: "ウェルワィ", lizenz: "CC BY-SA 4.0" }));
const modelle = (anzahl, jeModell) =>
  Array.from({ length: anzahl }, (_, m) => ({
    name: `Modell ${m}`,
    quellen: Array.from({ length: jeModell }, (_, q) => `https://beispiel.de/modell-${m}/${"lang-".repeat(10)}${q}`),
  }));
const jeModell = (text, anzahl) => Array.from({ length: anzahl }, (_, m) => text.split(`beispiel.de/modell-${m}/`).length - 1);
const bytes = (text) => Buffer.byteLength(text);

test("Quellen: ist Platz, stehen alle da, auch beim letzten Modell", () => {
  assert.deepEqual(jeModell(beschreibung({ beschreibung: "Text." }, modelle(5, 6), bilder(3)), 5), [6, 6, 6, 6, 6]);
});
test("Quellen: wird es eng, verliert jedes Modell gleich viele, die Bildnachweise bleiben alle", () => {
  const text = beschreibung({ beschreibung: "Text." }, modelle(7, 6), bilder(35));
  const anzahl = jeModell(text, 7);
  assert.ok(anzahl[0] >= 1 && anzahl[0] < 6, String(anzahl));
  assert.equal(new Set(anzahl).size, 1, String(anzahl));
  assert.equal(text.split("ウェルワィ").length - 1, 35);
  assert.ok(bytes(text) <= 4900, String(bytes(text)));
  const eineMehr = modelle(7, 6).reduce((summe, m) => summe + bytes(m.quellen[0]) + 1, 0);
  assert.ok(bytes(text) + eineMehr > 4900, "Platz für eine weitere Quelle je Modell blieb frei");
});
test("Quellen: reicht der Platz nicht für die erste Quelle, kommt je Modell die kürzeste", () => {
  const eng = modelle(5, 0).map((m, i) => ({ ...m, quellen: [`https://beispiel.de/modell-${i}/${"x".repeat(900)}`, `https://beispiel.de/modell-${i}/kurz`] }));
  const text = beschreibung({ beschreibung: "Text." }, eng, bilder(20));
  assert.deepEqual(jeModell(text, 5), [1, 1, 1, 1, 1]);
  assert.ok(bytes(text) <= 4900);
});
test("Quellen: passt nicht einmal eine je Modell, bleiben so viele wie möglich", () => {
  const eng = modelle(5, 0).map((m, i) => ({ quellen: [`https://beispiel.de/modell-${i}/${"x".repeat(300 + i)}`] }));
  const anzahl = jeModell(beschreibung({ beschreibung: "Text." }, eng, bilder(57)), 5);
  assert.deepEqual(anzahl, [1, 1, 0, 0, 0]);
});
test("Quellen: Modelle ohne oder mit gemeinsamer Quelle stören nicht", () => {
  const text = beschreibung({ beschreibung: "Text." }, [{ quellen: ["https://a.de/1"] }, {}, { quellen: ["https://a.de/1", "https://b.de/2"] }], bilder(1));
  assert.equal(text.split("https://a.de/1").length - 1, 1);
  assert.ok(text.includes("https://b.de/2"));
  assert.ok(!beschreibung({ beschreibung: "Text." }, [{}], bilder(1)).includes("Quellen:"));
});
test("Bildnachweise allein über der Grenze brechen ab, statt gekürzt zu werden", () => {
  assert.throws(() => beschreibung({ beschreibung: "Text." }, modelle(1, 1), bilder(80)), /4900/);
});
test("Schlussfrage ist die gesprochene Frage, wörtlich", () => {
  const faelle = [
    ["Nimm die Prüfpunkte mit. Mit welchem Motorrad warst du zum ersten Mal in den Alpen? Schreib es in die Kommentare.", "Mit welchem Motorrad warst du zum ersten Mal in den Alpen?"],
    ["Was zählt? Die Technik. Reichen dir 2.500 Euro?", "Reichen dir 2.500 Euro?"],
    ["Und jetzt du: «Welche fährst du?» Schreib es uns.", "Und jetzt du: «Welche fährst du?»"],
    ["Das war es. Welches würdest du nehmen? Und warum? Schreib es uns.", "Welches würdest du nehmen? Und warum?"],
    ["Fazit steht. Würdest du für ca. 3000 Euro zugreifen? Schreib es uns.", "Würdest du für ca. 3000 Euro zugreifen?"],
    ["Fazit steht. Was war dein 1. Motorrad?! Schreib es uns.", "Was war dein 1. Motorrad?!"],
    ["Nimm die 650. Welche fährst du (oder dein Partner?) Schreib es uns.", "Welche fährst du (oder dein Partner?)"],
    ["Die Honda bleibt für mich auf Platz 1. Welches würdest du nehmen? Schreib es uns.", "Welches würdest du nehmen?"],
    ["Am meisten Spass macht die Yamaha MT-07. Welche fährst du?", "Welche fährst du?"],
    ["Alle gehen mit der Klasse A. Welche fährst du?", "Welche fährst du?"],
    ["Fazit steht. Was hältst du von z. B. einer BMW?", "Was hältst du von z. B. einer BMW?"],
    ["Fazit steht. Was kostete dich zur 1. Inspektion alles?", "Was kostete dich zur 1. Inspektion alles?"],
    ["Danke fürs Zuschauen.", undefined],
    [lies("motorrad/muster.json").skript.outro, "Welches Motorrad fehlt dir in dieser Liste?"],
  ];
  for (const [outro, soll] of faelle) assert.equal(schlussfrage(outro), soll);
});
