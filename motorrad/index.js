/**
 * Motorrad Kompass: ein Ranglisten-Video von der Recherche bis zur fertigen Datei.
 *
 *   node motorrad/index.js                 nächstes Thema aus themen.json
 *   node motorrad/index.js --thema "..."   bestimmtes Thema
 *   node motorrad/index.js --muster        festes Musterskript, kein Modellaufruf (Schnittprobe)
 *
 * Ergebnis in build/motorrad: video.mp4, thumbnail.jpg, meta.json, kontrolle/.
 * Hochgeladen wird hier nichts - das macht ein eigener Schritt, sobald der
 * Kanal ein Zugriffstoken hat.
 */
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { mitNachholen } from "./fotos.js";

const B = "build/motorrad";
const ANZAHL = 7; // Modelle im Video
const KANDIDATEN = 12; // recherchiert werden mehr, weil nicht jedes genug Fotos hat
const MIN_BILDER = 3;
const NACHHOL_MIN = 20; // so lange dürfen überlastete Fotosuchen wiederholt werden; der Workflow bricht nach 75 Minuten ab
const STIMME = { voice: "de-DE-FlorianMultilingualNeural", rate: "+3%" };

const args = process.argv.slice(2);
const muster = args.includes("--muster");
// Recherche eines frueheren Laufs wiederverwenden (spart Websuche und Zeit, wenn nur ein spaeterer Schritt scheiterte)
const blattArg = args.includes("--faktenblatt") ? args[args.indexOf("--faktenblatt") + 1] : "";
const nurMeta = args.includes("--nur-meta"); // meta.json aus vorhandenem Skript und Plan neu schreiben
const themaArg = args.includes("--thema") ? args[args.indexOf("--thema") + 1] : "";

const lies = (p) => JSON.parse(fs.readFileSync(p, "utf8"));
const schreib = (p, d) => fs.writeFileSync(p, JSON.stringify(d, null, 1));
const kuerzel = (name) =>
  name.toLowerCase().normalize("NFD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);

function naechstesThema() {
  if (themaArg) return themaArg;
  const erledigt = fs.existsSync("data/motorrad-historie.json")
    ? lies("data/motorrad-historie.json").map((e) => e.thema)
    : [];
  const frei = lies("motorrad/themen.json").filter((t) => !erledigt.includes(t));
  if (!frei.length) throw new Error("themen.json ist aufgebraucht.");
  return frei[0];
}

/** Fotos von Commons holen; mit `pruefen` wählt Claude die brauchbaren aus. */
async function holeBilder(modell, pruefen) {
  const roh = execFileSync(
    "python",
    ["motorrad/commons.py", JSON.stringify(modell.suchbegriffe), `${B}/bilder`, kuerzel(modell.name), "10"],
    { encoding: "utf8", stdio: ["ignore", "pipe", "inherit"], maxBuffer: 1 << 24 },
  );
  const kandidaten = JSON.parse(roh);
  if (!kandidaten.length) return [];
  let gut = kandidaten.map((_, i) => i);
  if (pruefen) {
    const { waehleBilder } = await import("./skript.js");
    gut = await waehleBilder(
      modell.name,
      kandidaten.map((k) => fs.readFileSync(k.vorschau).toString("base64")),
    );
  }
  return [...new Set(gut)].slice(0, 6).map((i) => ({
    ...kandidaten[i],
    credit: `Foto: ${kandidaten[i].autor} · ${kandidaten[i].lizenz} · Wikimedia Commons`,
  }));
}

function sprich(text, name) {
  const cfg = `${B}/ton/${name}.json`;
  const audio = `${B}/ton/${name}.mp3`;
  schreib(cfg, { text, ...STIMME, audio, words: `${B}/ton/${name}-woerter.json` });
  const aus = execFileSync("python", ["src/tts.py", cfg], { encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] });
  console.log(`  Ton ${name}: ${aus.trim()}`);
  return { audio, woerter: `${B}/ton/${name}-woerter.json` };
}

export function beschreibung(skript, modelle, bilder) {
  const nachweise = [...new Map(bilder.map((b) => [b.titel, b])).values()].map(
    (b) => `${b.titel} – ${b.autor} – ${b.lizenz}`,
  );
  const text = (quellen) =>
    [
      skript.beschreibung,
      "Preise sind ungefähre Spannen vom deutschen Gebrauchtmarkt und ändern sich. Zustand und Wartungshistorie zählen mehr als das Modell.",
      "Die Sprecherstimme ist computergeneriert.",
      quellen.length ? "Quellen:\n" + [...new Set(quellen)].join("\n") : "",
      "Bildnachweise (Dateien auf commons.wikimedia.org unter dem genannten Namen, Bilder zugeschnitten):\n" +
        nachweise.join("\n"),
    ]
      .filter(Boolean)
      .join("\n\n")
      .replace(/[<>]/g, "");
  // YouTube nimmt höchstens 5000 Bytes, und ein japanisches Zeichen braucht drei. Die Bildnachweise sind Lizenzpflicht und
  // bleiben; gekürzt werden die Quellen, bei jedem Modell gleich weit, zuletzt auf seine kürzeste, soweit sie passen.
  const jeModell = modelle.map((m) => m.quellen ?? []);
  const stufen = [];
  for (let n = Math.max(1, ...jeModell.map((q) => q.length)); n; n--) stufen.push(jeModell.flatMap((q) => q.slice(0, n)));
  const nachLaenge = (a, b) => a.length - b.length;
  const kuerzeste = jeModell.flatMap((q) => [...q].sort(nachLaenge).slice(0, 1)).sort(nachLaenge);
  for (let n = kuerzeste.length; n >= 0; n--) stufen.push(kuerzeste.slice(0, n));
  const quellen = stufen.find((q) => Buffer.byteLength(text(q)) <= 4900);
  if (!quellen) throw new Error("Beschreibung mit Bildnachweisen länger als 4900 Bytes.");
  const fehlt = modelle.filter((m) => !m.quellen?.some((q) => quellen.includes(q))).map((m) => m.name);
  if (fehlt.length) console.warn(`ACHTUNG: Die Beschreibung nennt keine Quelle zu: ${fehlt.join(", ")}`);
  return text(quellen);
}

/** Die gesprochene Frage im Schluss, wörtlich (mit Nachfrage: «Welches? Und warum?»); undefined, wenn keine gestellt wird. */
export function schlussfrage(outro) {
  // Der Punkt nach Abkürzung oder Ordnungszahl («ca. 3000 Euro», «dein 1. Motorrad») beendet keinen Satz, der nach «Platz 1.»
  // oder «MT-07.» schon. Eine Ordnungszahl steht deshalb nur nach Artikel oder Fürwort.
  const ordnung = "(?:[dms]?ein|euer|unser|das|der|die|den|dem|zum|zur|vom|am|im|beim)\\p{L}{0,2}\\s\\d{1,2}";
  const keinEnde = `(?<![\\p{L}\\d])(?:${ordnung}|[zZ]|[zZ]\\.\\s?B|ca|Nr|bzw|vs|inkl)\\.`;
  const saetze = outro.trim().split(new RegExp(`(?<=[.!?][»«"“”)]?)(?<!${keinEnde})\\s+`, "u"));
  const istFrage = (satz) => /\?!?[»«"“”)]?$/.test(satz);
  const ende = saetze.findLastIndex(istFrage) + 1;
  const davor = saetze.slice(0, ende).findLastIndex((satz) => !istFrage(satz));
  return saetze.slice(davor + 1, ende).join(" ") || undefined;
}

function schreibMeta(thema, skript, modelle, segmente) {
  schreib(`${B}/meta.json`, {
    thema,
    titel: skript.titel,
    beschreibung: beschreibung(skript, modelle, segmente.flatMap((s) => s.bilder)),
    tags: (skript.tags ?? []).slice(0, 15),
    erzeugt: new Date().toISOString(),
  });
}

async function main() {
  if (nurMeta) {
    const plan = lies(`${B}/plan.json`);
    // Das Faktenblatt nennt auch Kandidaten, die nicht im Video sind; Pläne vor dem 30.12.2026 kennen nur dieses.
    schreibMeta(themaArg, lies(`${B}/skript.json`), plan.modelle ?? lies(`${B}/faktenblatt.json`), plan.segmente);
    console.log("meta.json neu geschrieben.");
    return;
  }
  for (const d of ["bilder", "ton"]) fs.mkdirSync(path.join(B, d), { recursive: true });

  let thema, modelle, skript;

  if (muster) {
    const m = lies("motorrad/muster.json");
    ({ thema, skript } = m);
    modelle = m.modelle;
    const ohneAntwort = await mitNachholen(
      modelle,
      async (modell) => {
        modell.bilder = await holeBilder(modell, false);
      },
      { budgetMin: NACHHOL_MIN, genug: () => false },
    );
    if (ohneAntwort.length) throw new Error(`Wikimedia überlastet, ${ohneAntwort.length} Modelle ohne Fotos - Abbruch.`);
  } else {
    const { recherche, schreibe, pruefe } = await import("./skript.js");
    thema = naechstesThema();
    console.log(`Thema: ${thema}\n1/5 Recherche ...`);
    const kandidaten = blattArg ? lies(blattArg) : await recherche(thema, KANDIDATEN);
    for (const k of kandidaten) delete k.bilder;
    schreib(`${B}/faktenblatt.json`, kandidaten);

    console.log("2/5 Bilder ...");
    modelle = [];
    const ohneAntwort = await mitNachholen(
      kandidaten,
      async (kandidat) => {
        kandidat.bilder = await holeBilder(kandidat, true);
        console.log(`  ${kandidat.name}: ${kandidat.bilder.length} brauchbare Fotos`);
        if (kandidat.bilder.length >= MIN_BILDER) modelle.push(kandidat);
      },
      { budgetMin: NACHHOL_MIN, genug: () => modelle.length === ANZAHL },
    );
    if (modelle.length < 5) {
      const grund = ohneAntwort.length ? `, ${ohneAntwort.length} offen, weil Wikimedia überlastet war` : "";
      throw new Error(`Nur ${modelle.length} Modelle mit genug Fotos${grund} - Abbruch.`);
    }

    console.log(`3/5 Skript für ${modelle.length} Modelle ...`);
    skript = await schreibe(thema, modelle);
    // Bis zu drei Überarbeitungen. Bleibt danach ein Befund, gibt es kein Video:
    // Der Kanal verspricht geprüfte Fakten, also geht ungeprüft nichts raus.
    for (let runde = 1; ; runde++) {
      schreib(`${B}/skript.json`, skript);
      const befunde = await pruefe(skript, modelle);
      schreib(`${B}/pruefung-${runde}.json`, befunde);
      // Nur schwere Befunde (falsche Zahl, falsche Sachaussage) halten das Video auf; Stilfragen nicht.
      const fehler = befunde.filter((b) => b.schwere === "schwer");
      console.log(`  Faktenprüfung Runde ${runde}: ${fehler.length} schwer, ${befunde.length - fehler.length} leicht`);
      if (!fehler.length) break;
      if (runde > 3) throw new Error(`Faktenprüfung nach 3 Überarbeitungen noch ${fehler.length} schwere Befunde - kein Video.`);
      skript = await schreibe(thema, modelle, fehler, skript);
    }
  }
  schreib(`${B}/skript.json`, skript);

  // Modelle des Skripts den Fotos zuordnen (Name aus dem Faktenblatt).
  const fotosVon = (m) => {
    const bilder = modelle[m.nr - 1]?.bilder;
    if (!bilder?.length) throw new Error(`Keine Fotos für «${m.name}» (nr ${m.nr}).`);
    return bilder;
  };

  console.log("4/5 Ton ...");
  const segmente = [];
  const titelbilder = skript.modelle.map((m) => fotosVon(m)[0]);
  segmente.push({ typ: "intro", titelzeile: skript.titel, ...sprich(skript.intro, "00-intro"), bilder: titelbilder });
  skript.modelle.forEach((m, i) => {
    segmente.push({
      typ: "modell",
      rang: m.rang,
      name: m.name,
      kennzahlen: m.kennzahlen,
      punkte: m.punkte, // fehlt in älteren Skripten; render.py zeigt dann die gesprochenen Zahlen
      ...sprich(m.text, `${String(i + 1).padStart(2, "0")}-${kuerzel(m.name)}`),
      bilder: fotosVon(m),
    });
  });
  const sieger = skript.modelle.at(-1);
  segmente.push({ typ: "outro", frage: schlussfrage(skript.outro), ...sprich(skript.outro, "99-outro"), bilder: [...titelbilder].reverse() });

  schreib(`${B}/plan.json`, {
    segmente,
    thumbnail: { bild: fotosVon(sieger)[0].datei, text: skript.thumbnailText },
    modelle: modelle.map(({ name, quellen }) => ({ name, quellen })),
  });

  // Vor dem Schnitt: Scheitert die Beschreibung, soll das nicht erst nach zehn Minuten Rechnen auffallen.
  schreibMeta(thema, skript, modelle, segmente);

  console.log("5/5 Schnitt ...");
  execFileSync("python", ["motorrad/render.py", `${B}/plan.json`], { stdio: "inherit" });
  console.log(`Fertig: ${B}/video.mp4 – «${skript.titel}»`);
}

// Nur beim direkten Aufruf: Ein Import (Tests) darf keinen Lauf mit bezahlten Modellaufrufen starten.
if (process.argv[1] && fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url))) {
  main().catch((e) => {
    console.error("FEHLER:", e.message);
    process.exit(1);
  });
}
