// node --test motorrad/fotos.test.js
import test from "node:test";
import assert from "node:assert";
import { mitNachholen } from "./fotos.js";

const MODELLE = [{ name: "A" }, { name: "B" }, { name: "C" }];
const ueberlastet = () => Object.assign(new Error("x"), { status: 75 });

// Uhr, die je Versuch eine Minute weiterläuft
async function lauf(antwort, budgetMin, ziel = 3) {
  let t = 0;
  const rufe = [];
  const fertig = [];
  const pausen = [];
  const offen = await mitNachholen(
    MODELLE,
    async (m, i) => {
      t += 60000;
      rufe.push(m.name + i);
      antwort(m, rufe.length);
      fertig.push(m.name);
    },
    { budgetMin, genug: () => fertig.length >= ziel, jetzt: () => t, warte: async (ms) => { pausen.push(ms); t += ms; } },
  );
  return { rufe, fertig, pausen, offen: offen.map((m) => m.name) };
}

test("überlastetes Modell kommt nach den anderen nochmals dran und behält seinen Index", async () => {
  const r = await lauf((m, n) => { if (n === 1) throw ueberlastet(); }, 20);
  assert.deepEqual(r.rufe, ["A0", "B1", "C2", "A0"]);
  assert.deepEqual(r.offen, []);
  assert.deepEqual(r.pausen, [60000]);
});
test("Dauerstörung endet mit dem Zeitbudget", async () => {
  const r = await lauf(() => { throw ueberlastet(); }, 5);  // 3 Versuche, 1 Minute Pause, 1 Versuch
  assert.equal(r.rufe.length, 4);
  assert.deepEqual(r.offen.sort(), ["A", "B", "C"]);
});
test("ohne Störung läuft jedes Modell genau einmal, auch über das Budget hinaus", async () => {
  assert.deepEqual((await lauf(() => {}, 0)).rufe, ["A0", "B1", "C2"]);
});
test("sind genug fertig, wird nicht mehr nachgeholt", async () => {
  const r = await lauf((m) => { if (m.name === "A") throw ueberlastet(); }, 20, 2);
  assert.deepEqual(r.rufe, ["A0", "B1", "C2"]);
  assert.deepEqual(r.pausen, []);
});
test("andere Fehler gehen durch", async () => {
  await assert.rejects(lauf(() => { throw new Error("kaputt"); }, 20), /kaputt/);
});
test("hört mitten in der Liste auf, sobald genug fertig sind", async () => {
  assert.deepEqual((await lauf(() => {}, 20, 1)).rufe, ["A0"]);
});
