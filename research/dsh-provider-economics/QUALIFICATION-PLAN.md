# Minimaler empirischer Qualifikationsplan

**Ziel:** Die wirtschaftlich und betrieblich besten Cloudflare-Fallback-Provider an ohnehin anstehenden produktiven DSH-Sessions validieren, ohne separate kostenpflichtige Benchmarks. Keine Änderung am aktiven Preset oder an laufenden Sessions ohne separate Freigabe.

**Kandidaten (vorläufig):** Cloudflare (Referenz) + Morph + Pareto Inference + DeepInfra. Optional Relace statt Pareto, wenn Abortability Pflicht ist; optional Parasail, wenn der 50 %-Rabatt dauerhaft bestätigt ist. Alle Kandidaten sind fp8, ZDR/keine Retention, nicht provisional und unterstützen Tools/Parallel-Tools/Reasoning.

## Phase 0 – Messbasis herstellen

**Ziel:** Ohne Routingänderung die Kosten-, Cache- und Qualitätsmessung korrigieren.

- Cost-Meter auf OpenRouter-Generation-Metadaten und Preis-Historie umstellen; den veralteten Custom-Preis entfernen.
- Reasoning-Tokens, Upstream-Provider, Generation-ID und Cache-Discount für alle Calls erfassen (siehe [TELEMETRY-GAPS.md](TELEMETRY-GAPS.md)).
- Neues Allowlist-Preset als Review-Artefakt vorbereiten; **nicht aktivieren**.
- Akzeptanz: Kostenrekonstruktion innerhalb von 2 % des Key-Verbrauchs; Reasoning-Coverage > 95 %; Upstream-Provider für erfolgreiche Calls vollständig; keine Secrets/Prompts in der Telemetrie.

## Phase 1 – Canary an bestehenden Sessions

**Design:** Eine kleine, klar abgegrenzte Gruppe von 10–20 Sessions oder ein Projekt über das neue Allowlist-Preset routen. Die Auswahl erfolgt nach Risiko, nicht nach Modellqualität: bevorzugt kurze bis mittlere Engineering-Sessions mit bekanntem Kontext und seltenem Abbruch. Cloudflare bleibt für alle übrigen Sessions und als Vergleichsgruppe aktiv. Die Canary-Gruppe wird vorab dokumentiert; die Zuordnung erfolgt ohne Änderung an laufenden Sessions.

**Messgrößen (pro Provider, aus Generation-Metadaten und Session-Logs):**

- Tatsächliche Kosten pro Session und pro Request (inkl. Cache-Discount).
- Token-Mix: uncached Input, Cache-Read, Output, Reasoning; Cache-Hit-Rate token- und request-gewichtet.
- Latenz (TTFT), Generation Time, Durchsatz.
- Fehler: 429, 402, Transport, Timeout, Invalid-Tool-Arguments; Retry-Anzahl.
- Qualität: Invalid-Tool-Arg-Rate, Output-Tokens pro Call, Reasoning-Anteil, Abbrüche.
- Abort-Verhalten: Bei nicht abortable Providern (Pareto) prüfen, ob abgebrochene Requests weiterlaufen und Kosten erzeugen.
- Datenpolitik: `training=false`, `retainsPrompts=false`, ZDR; keine Moderation.

**Akzeptanzkriterien (Vorschlag, vor Canary zu bestätigen):**

| Kriterium | Schwelle |
|---|---|
| Cache-Hit-Rate relativ zu Cloudflare auf vergleichbarem Session-Mix | ≥ 95 % relativ; absolut mindestens ~93 % für Morph/Pareto, ~95–96 % für Relace/DeepInfra |
| Kosten pro Session bei gleichem Token-Mix | ≤ Cloudflare; oder ≤ +5 % bei nachweisbar besserer Verfügbarkeit |
| Invalid-Tool-Arg-Rate | ≤ 0,5 % (Cloudflare: 0,23 %, 34/14.771) |
| Output-Tokens pro Call | ≤ +10 % gegenüber Cloudflare |
| TTFT / Generation Time p50/p95 | nicht schlechter als +25 % gegenüber Cloudflare |
| Neue 429/402/Transportfehler | keine, die nicht auch bei Cloudflare auftreten |
| Datenpolitik | training=false, retainsPrompts=false, ZDR, keine Moderation |
| Abortability | akzeptiert oder Provider ausgeschlossen |

**Auswertung:** Die Canary-Daten werden mit denselben Skripten ausgewertet (`analyze_workload.py`, `cost_model.py`, `simulate_routing.py`). Die Provider-Zuordnung erfolgt über die Generation-Metadaten, nicht über den konfigurierten Routennamen. Die Ergebnisse werden nur aggregiert berichtet; keine Prompts, Session-IDs oder Projektpfade.

## Phase 2 – Kontrollierte Ausweitung

**Design:** Wenn die Akzeptanzkriterien erfüllt sind, Allowlist für weitere Sessions/Projekte öffnen. Wöchentliche Auswertung der tatsächlichen Kosten, Cache-Hit-Rate, Fehler und Qualität. Cloudflare bleibt Referenz und Rollback.

**Rollback-Kriterien:**

- Cache-Hit-Rate relativ zu Cloudflare < 90 % über eine Woche.
- Kosten pro Session > +10 % gegenüber Cloudflare bei gleichem Token-Mix.
- Invalid-Tool-Arg-Rate > 1 % oder deutliche Zunahme der Abbrüche.
- Neue 429/402/Transportfehler, die die Produktion beeinträchtigen.
- Datenpolitik-Verstoß oder unerwartete Moderation.

**Rollback:** Neues Preset deaktivieren, Cloudflare-only-Preset wieder verwenden. Keine Änderung an laufenden Sessions; die Umstellung erfolgt beim nächsten Session-Start.

## Phase 3 – Primärwechsel (nur mit separater Freigabe)

**Bedingungen:** Morph/Pareto erreichen über 2–4 Wochen mindestens ~89 % absolute Cache-Hit-Rate (Cloudflare: 97,8 %), vergleichbare Tool-Call-Qualität und Output-Token-Mengen, und die Verfügbarkeit ist praktisch validiert. Die erwartete Ersparnis liegt bei aktuellen Preisen bei 26–32 USD pro 10-Tage-Historie (52–62 %), aber nur bei erhaltener Cache-Effizienz.

**Entscheidung:** Explizit dokumentieren, mit Rollback-Preset und Owner. Kein Merge, keine Aktivierung ohne Freigabe. Die aktuelle Empfehlung bleibt: Cloudflare primär, Allowlist als Fallback, session-persistentes Failover als nächste Ausbaustufe.

## Zeitplan und Aufwand

- Phase 0: 1–2 Tage (Telemetrie/Cost-Meter; keine Inference-Kosten).
- Phase 1: 1–2 Wochen Canary mit normalen Sessions; keine separaten Benchmarks.
- Phase 2: 2–4 Wochen Ausweitung; wöchentliche Review.
- Phase 3: nur nach separater Freigabe.

## Datenschutz und Autorisierung

- Keine kostenpflichtigen Inference-Experimente.
- Keine Änderung an aktivem Preset, Produktionsrouting oder laufenden Sessions ohne Freigabe.
- Keine Rohdaten, Prompts, Session-IDs oder Projektpfade in Berichten oder Repository-Artefakten.
- Keine Übertragung privater Session-Inhalte an externe Dienste; die Generation-API erhält nur Generation-IDs.
- API-Keys und Credentials werden nicht geloggt.
