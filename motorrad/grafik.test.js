// node --test motorrad/grafik.test.js   Die Muster müssen zeigen, was die Grafik kann: mit und ohne die neuen Felder.
import test from "node:test";
import assert from "node:assert";
import fs from "node:fs";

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
