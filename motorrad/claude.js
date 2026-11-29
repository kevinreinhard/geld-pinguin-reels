/**
 * Ein Claude-Aufruf, der immer über ein Werkzeug antwortet.
 *
 * Opus 5.5 lehnt erzwungene Werkzeugwahl ab (400), deshalb "auto" plus klare
 * Anweisung im Auftrag und notfalls eine Nachfrage. Die Websuche läuft auf
 * Anthropics Seite; eine lange Suchrunde endet mit "pause_turn" und wird
 * einfach weitergeschickt.
 */
import Anthropic from "@anthropic-ai/sdk";

const client = new Anthropic({ maxRetries: 4 });

export const MODELL = "claude-opus-5-5";
/** Bildauswahl und Bildkontrolle (Entscheid A06, 29.11.2026): halber Preis, Skripte bleiben bei MODELL. */
export const BILDMODELL = "claude-sonnet-5-5";

/** Summe über alle Aufrufe eines Laufs, damit die Kosten im Protokoll nachzurechnen sind. */
export const verbrauch = { aufrufe: 0, eingabe: 0, ausgabe: 0, suchen: 0 };

export async function frage({ system, inhalt, werkzeug, websuche = 0, effort = "medium", maxTokens = 32000, modell = MODELL }) {
  const tools = [werkzeug];
  if (websuche) tools.push({ type: "web_search_20260209", name: "web_search", max_uses: websuche });

  const messages = [{ role: "user", content: inhalt }];

  for (let runde = 1; runde <= 8; runde++) {
    const antwort = await client.beta.messages
      .stream({
        model: modell,
        max_tokens: maxTokens,
        // Lehnt ein Sicherheitsfilter ab, übernimmt das Ersatzmodell im selben Aufruf.
        betas: ["server-side-fallback-2026-07-01"],
        fallbacks: "default",
        thinking: { type: "adaptive" },
        output_config: { effort },
        system,
        tools,
        messages,
      })
      .finalMessage();

    verbrauch.aufrufe++;
    verbrauch.eingabe += antwort.usage?.input_tokens ?? 0;
    verbrauch.ausgabe += antwort.usage?.output_tokens ?? 0;
    verbrauch.suchen += antwort.usage?.server_tool_use?.web_search_requests ?? 0;

    if (antwort.stop_reason === "refusal") {
      throw new Error(`Modell hat abgelehnt (${antwort.stop_details?.category ?? "unbekannt"}).`);
    }

    const ruf = antwort.content.find((b) => b.type === "tool_use" && b.name === werkzeug.name);
    if (ruf) return ruf.input;

    if (antwort.stop_reason === "max_tokens") {
      throw new Error(`Antwort abgeschnitten (max_tokens) vor ${werkzeug.name}.`);
    }

    messages.push({ role: "assistant", content: antwort.content });
    if (antwort.stop_reason === "pause_turn") continue;
    messages.push({ role: "user", content: `Gib das Ergebnis jetzt über das Werkzeug ${werkzeug.name} ab.` });
  }
  throw new Error(`Kein Aufruf von ${werkzeug.name} nach 8 Runden.`);
}
