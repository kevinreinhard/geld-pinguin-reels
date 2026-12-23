/** commons.py endet mit 75 (EX_TEMPFAIL), wenn Wikimedia überlastet ist. Das heisst nicht «keine Fotos». */
export const istUeberlastet = (fehler) => fehler?.status === 75;

const PAUSE_MS = 60000;
const schlafe = (ms) => new Promise((fertig) => setTimeout(fertig, ms));

/**
 * Ruft `tue(eintrag, index)` für jeden Eintrag auf. Wirft es wegen Überlastung, kommt der Eintrag nach den
 * anderen nochmals dran, bis `genug()` gilt oder das Zeitbudget verbraucht ist. Andere Fehler gehen durch.
 * Vor jeder neuen Runde liegt eine Pause, damit Wikimedia Abstand bekommt.
 * Rückgabe: die Einträge, die bis zuletzt ohne Antwort blieben oder nicht mehr an die Reihe kamen.
 */
export async function mitNachholen(liste, tue, { budgetMin, genug, jetzt = Date.now, warte = schlafe }) {
  const ende = jetzt() + budgetMin * 60000;
  let offen = [...liste.entries()];
  let gestoert = false;
  do {
    const nochmals = [];
    for (const [i, eintrag] of offen) {
      if (genug()) break;
      if (gestoert && jetzt() >= ende) {
        nochmals.push([i, eintrag]);
        continue;
      }
      try {
        await tue(eintrag, i);
      } catch (e) {
        if (!istUeberlastet(e)) throw e;
        gestoert = true;
        nochmals.push([i, eintrag]);
        console.log(`  ${eintrag.name}: Wikimedia überlastet, später nochmals`);
      }
    }
    offen = nochmals;
    if (offen.length && !genug() && jetzt() < ende) await warte(Math.min(PAUSE_MS, ende - jetzt()));
  } while (offen.length && !genug() && jetzt() < ende);
  return offen.map(([, eintrag]) => eintrag);
}
