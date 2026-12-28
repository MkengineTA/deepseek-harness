# DSH Historical Telemetry, Provider Economics & Failover Optimization

**Status:** Forschungsartefakt. Keine Änderung am produktiven Routing, an aktiven Presets oder laufenden Sessions. Keine kostenpflichtigen Inference-Experimente. Keine Rohdaten im Repository.

**Datenstand:** 2026-12-28, 17:43 UTC (18:43 CET). **Modell:** `deepseek/deepseek-v4.1-flash-1214` (canonical `deepseek/deepseek-v4.1-flash-20261214`). **Aktueller Primärprovider:** Cloudflare, per OpenRouter-Preset `deepseek-1214-cloudflare` mit `only: ["cloudflare"]`, `allow_fallbacks: false` gepinnt.

**Artefakte:** [Management Summary](MANAGEMENT-SUMMARY.de.md) · [Provider-Matrix](data/provider-matrix.csv) · [Workload Summary](data/workload-summary.json) · [Kostenszenarien](data/cost-scenarios.csv) · [Routing-Simulation](data/routing-strategies.csv) · [Telemetrielücken](TELEMETRY-GAPS.md) · [Qualifikationsplan](QUALIFICATION-PLAN.md)

## Kernaussagen

1. Die beobachtete Cache-Hit-Rate von 98–99 % ist im Kern bestätigt: 97,79 % token-gewichtet über alle abgerechneten Calls, 98,19 % über erfolgreiche Calls, 98,52 % bei weniger als 60 s Abstand. Sie ist aber nicht uniform: Nach 30–60 min Inaktivität fällt sie deutlich, konsistent mit der 60-min-Sticky-Session-Grenze von OpenRouter.
2. Die abendlichen Rate Limits sind **kein 18:00-Uhr-Muster**. Der 18:00-Uhr-Block hatte null Rate-Limit-Events. Die Cluster liegen bei 23:00, 17:00, 15:00 und 20:00 Uhr; der Vorfall am 28.12. zwischen 17:04 und 17:22 CET ist der aktuelle „gegen 18 Uhr“-Vorfall. Alle 337 429-Versuche nennen Cloudflare und `upstream_provider_shared_pool`, nicht das Account- oder OpenRouter-Limit.
3. Die lokale Kostenrechnung ist nicht die tatsächliche Abrechnung. Das Cost-Meter nutzt einen veralteten Custom-Preis und meldet 16,87 USD; tatsächlich abgerechnet wurden 18,08 USD (OpenRouter-Generation-Metadaten plus geschätzte Attempts/Compaction). Der aktuelle Cloudflare-Tarif würde für dieselbe Historie 50,73 USD kosten. Die Differenz ist für die Provider-Entscheidung zentral.
4. Reasoning-Tokens werden von DSH um rund 60 % untererfasst: 3,53 M lokal gemeldet gegenüber 8,65 M für erfolgreiche Calls laut OpenRouter (60,9 % der Output-Tokens). Das ändert die Gesamtkosten nicht, weil Reasoning in den Output-Tokens enthalten ist, verfälscht aber Workload-Profil und Provider-Vergleiche mit separater Reasoning-Abrechnung.
5. Unter dem aktuellen Preisniveau sind mehrere fp8-Provider deutlich günstiger als Cloudflare: Pareto Inference (19,13 USD), Morph (24,48 USD), Doubleword (25,69 USD), Parasail (26,13 USD, rabattabhängig) und Krea (27,59 USD) gegenüber Cloudflare (50,73 USD). Der Vorteil ist jedoch fragil: Ein relativer Cache-Verlust von 10 % lässt den Vorteil von Morph/Pareto verschwinden.
6. Die richtige Failover-Strategie ist **session-persistent**, nicht per Request. Per-Request-Fallback kostet in der Historie 3,29 USD mehr (Morph) und erzeugt 360 Provider-Wechsel; session-persistentes Failover spart 12,87 USD (Morph) bzw. 15,10 USD (Pareto) bei 19 Wechseln und vermeidet dieselbe Stall-Zeit.
7. Empfehlung: Cloudflare vorerst primär lassen, aber ein neues Allowlist-Preset mit Cloudflare + Morph + Pareto Inference + DeepInfra vorbereiten und kontrolliert validieren. Datenpolitik-Filter (`data_collection: "deny"`, `zdr: true`), `quantizations: ["fp8"]` und `require_parameters: true` sind Pflicht, weil ohne diese Filter auch Trainingsanbieter geroutet werden können.

## 1. Bestandsaufnahme und Datenerschließung

### 1.1 DSH-Architektur und Telemetriepfad

DSH persistiert Sessions als `session.v4.jsonl.zstd` (JSONL, Event-Stream). Die für diese Analyse relevanten Events sind:

- `assistant/message`: erfolgreicher Modell-Call mit `usage` (Input, Output, Cache Read, Cache Write, Reasoning), `source.replayState.response` (Provider-Route, Modell, `responseModel`, `responseId`, `stopReason`) und Stream-Timings.
- `assistant/attempt`: fehlgeschlagener Versuch mit Stream-Usage, Finish-Grund und Fehlercode; kein Provider, Modell oder `responseId`.
- `llm/retry`: Retry-Entscheidung mit Fehlercode, Provider, Retry-Index, `delayMs` und Policy-Key; die 429-Metadaten stecken im Fehlertext.
- `compaction/summary`: Compaction-Call mit `usage`, Provider und Modell, aber ohne `responseId`.
- `session/title-llm-request`: Titel-Request ohne Usage und ohne `responseId`.
- `request/header`, `request/context`: Provider-/Modellkonfiguration, Reasoning-Effort, `maxTokens`, Tool-Anzahl, Kontextfenster.
- `subagent/catalog`, `subagent/descriptor`: Eltern-Kind-Beziehung und Subagent-Metadaten; das Kind selbst hat nur `delegationDepth`.

Die Token-Meterung liegt in `packages/llm/token-meter` (Projektionen für `uncachedInputTokens`, `outputTokens`, `cacheReadTokens`, `cacheWriteTokens`); die Provider-Anbindung in `packages/llm/llm-pi-ai`. Das lokale Cost-Meter ist ein separates Plugin (`dsh-cost-meter`) mit eigener Ledger- und Detail-Cache-Struktur. Die aktuelle Web-Profilkonfiguration routet über `openrouter-cloudflare` mit dem Modell `@preset/deepseek-1214-cloudflare`; das OpenRouter-Preset ist der eigentliche Routing-Ort.

### 1.2 Datenquellen und Abdeckung

| Quelle | Umfang | Verwendung | Einschränkung |
|---|---:|---|---|
| Session-Logs `~/.dsh/sessions` | 63 Dateien, ca. 1,5 GB komprimiert | Session-, Call-, Attempt-, Retry-, Compaction- und Turn-Events | Kein tatsächlicher Upstream-Provider, keine Abrechnungskosten, kein `Retry-After` |
| OpenRouter Generation API | 14.769 Generation-IDs, alle aus dem 10-Tage-Fenster erfolgreich abgerufen | Tatsächliche Tokens, Cache-Discount, Kosten, Provider, Latenz, Finish-Grund | Keine IDs für fehlgeschlagene Attempts, Compaction und Titel-Calls; Retention jenseits von 10 Tagen nicht getestet |
| OpenRouter Models/Endpoints API | 70 Endpoints, 48 Provider für exakt das Modell | Preise, Quantisierung, Kontext, Output-Limit, Parameter, Caching | Momentaufnahme; Preise und Verfügbarkeit ändern sich |
| OpenRouter Provider-Katalog (public frontend API) | 109 Provider | Trainings-/Retention-Policy, ZDR-Flags, Headquarters, Datacenters, Provisional-Status, Abortability, Moderation | OpenRouter-eigene Einschätzung, keine Rechtsprüfung |
| Modellseite (öffentliche Provider-Tabelle) | 70 Zeilen | Latenz, Throughput, Uptime, Privacy-Tag | Punkt-in-Zeit; Messfenster nicht immer spezifiziert |
| OpenRouter Presets API | 2 Presets, read-only | Aktuelle Routing-Konfiguration (`deepseek-1214-cloudflare`) | Inference-Key, kein Management-Key; keine Änderung vorgenommen |
| Lokales Cost-Meter-Ledger | 10 Tage, 15.319 Calls | Vergleich der lokalen Kostenrechnung | Veralteter Custom-Preis; `apiCost` ist keine tatsächliche Abrechnung |
| OpenRouter Key-/Credits-API | Key-Monatsverbrauch 18,48 USD um 18:02 UTC | Validierung der tatsächlichen Kosten | Account-weite Credits enthalten weitere Keys; Key-Usage ist die passende Referenz |

**API-Limits und Berechtigungen:** Die Generation-API ist read-only und verursacht keine Inferenzkosten. 14.769 IDs wurden mit 8 Workern und ca. 27 Requests/s abgerufen; es traten keine 429-Fehler auf. Der verwendete Key ist ein Inference-Key (`is_management_key: false`) mit einem endlichen Credit-Limit; das Lesen der Presets war damit möglich, das Ändern nicht. Der Generation-Endpunkt lieferte alle geprüften IDs aus dem 10-Tage-Fenster; eine Retention jenseits von 10 Tagen wurde nicht geprüft. Es wurden keine Prompt- oder Completion-Inhalte an die API gesendet.

### 1.3 Feldgranularität und Lücken

| Feld | Verfügbarkeit | Granularität / Quelle | Lücke oder Risiko |
|---|---|---|---|
| Session-ID | vollständig | Session-Header | Für Artefakte anonymisiert |
| Request-/Generation-ID | erfolgreiche Calls: ja; Attempts/Compaction/Titel: nein | `assistant/message` → `responseId` | Fehlgeschlagene Versuche und Compaction nicht über Generation-API nachprüfbar |
| Zeitstempel und Reihenfolge | vollständig | Event-`time`, `seq`, Turn/Step | Retry-Zeitpunkt und Request-Start sind getrennt; Step-Start kann durch Tool-Laufzeit verzerrt sein |
| Modell / Modellversion | konfiguriertes Modell und `responseModel` | Session-Event, Request-Header | Tatsächlicher Upstream-Provider nur über Generation-API |
| Orchestrator / Implementer | abgeleitet | Eltern-Kind-Katalog und `delegationDepth` | Kein explizites Rollenfeld; Eltern-Kind nur im Eltern-Log |
| Input-/Output-Tokens | vollständig | `usage` | Zwei Calls ohne Generation-ID; lokale Werte sonst exakt gegen OpenRouter validiert |
| Reasoning-Tokens | teilweise | `usage.reasoningTokens`; true Wert über OpenRouter | Feld erst ab 23.12. 19:58 UTC; 60 % Untererfassung |
| Cached / Uncached / Cache Write | uncached und cache read vollständig; cache write immer 0 | `usage` | Cache Write für andere Provider nicht beobachtet; Cache-Discount nur über OpenRouter |
| Tatsächliche Kosten | nein | Nur OpenRouter-Generation-API | Cost-Meter nutzt manuellen Preis; keine Kosten im Session-Log |
| Kontextlänge und -entwicklung | vollständig | `usage`-Prompt-Tokens; `request/context` | Provider-seitige Kappung nicht explizit geloggt |
| TTFT / Geschwindigkeit / Dauer | vollständig | Stream-Timings und OpenRouter `latency`/`generation_time` | Lokale Stream-Zeit enthält Agent-Overhead; Generation-ID-Zeit hat Sekundenauflösung |
| HTTP-Status / Rate Limits / Retries | teilweise | Fehlercodes und 429-Metadaten in Attempts/Retries/Turn-End | Kein `Retry-After`-Header; 402-Key-Limit separat erkennbar |
| Providerwechsel | keine beobachtet | Aktuelles Preset pinnt Cloudflare | Fallback-Verhalten nicht historisch beobachtet |
| Tool-Calling / Reasoning-Kompatibilität | teilweise | Tool-Call-Zähler, Reasoning-Blöcke, Fehlercodes; Provider-Parameter über API | Keine providerübergreifende Qualitätsmessung |
| Parallelität / Überlagerung | vollständig | Session- und Request-Zeitstempel | Maximal 7 aktive Sessions (5-min-Fenster), 12 gleichzeitige Requests |

### 1.4 Schemaversionen, Selektion und Deduplizierung

- **Reasoning-Feld:** Erste lokale Beobachtung am 23.12.2026 19:58 UTC; davor fehlt `reasoningTokens` vollständig. Ab dem 24.12. sind 95–97 % der Calls befüllt. Die OpenRouter-Metadaten zeigen, dass der Provider Reasoning-Tokens auch vorher gemeldet hat. Das ist ein DSH-Telemetrie-Rollout, kein Providerfehler.
- **Modellalias:** `responseModel` erscheint sowohl als `deepseek/deepseek-v4.1-flash-1214` als auch als canonical `deepseek/deepseek-v4.1-flash-20261214`; inhaltlich dasselbe Modell.
- **Ledger vs. Session-Logs:** Das Cost-Meter-Ledger enthält 15.319 Calls; die Session-Logs 15.312 abgerechnete Calls (14.769 erfolgreiche Calls mit Usage + 484 Attempts mit Usage + 59 Compactions). Die Differenz sind wenige Calls aus den neun Sessions, die im Ledger nicht enthalten sind. Die Token-Summen stimmen bis auf <0,1 % überein; die Kosten weichen wegen des veralteten Preises ab.
- **Generation-IDs:** 14.769 eindeutige IDs, keine Duplikate; 14.771 erfolgreiche Calls, zwei ohne Generation-ID. Die Generation-API lieferte für alle 14.769 Datensätze.
- **Selektionsverzerrung:** Ein Nutzer, zehn Tage, vier Projektverzeichnisse, überwiegend Engineering, alle Calls über Cloudflare. Es gibt keine Beobachtung eines alternativen Providers, keine Randomisierung und keine kausale Identifikation. Die Rate-Limit-Episoden sind beobachtet, aber nicht experimentell variiert. Die Aussagen über andere Provider sind kontrafaktisch und hängen von nicht beobachteter Cache-, Qualitäts- und Verfügbarkeitswirkung ab.

## 2. Empirisches Workload-Profil

### 2.1 Umfang, Verteilung und Kosten

| Kennzahl | Wert |
|---|---:|
| Sessions | 63 |
| Sessions mit abgerechneter Nutzung | 60 |
| Erfolgreiche Modell-Calls | 14.771 |
| Davon mit OpenRouter-Generation-Metadaten | 14.769 |
| Fehlgeschlagene Versuche | 486 |
| Compactions | 59 |
| Retry-Events | 469 |
| Input-Tokens (uncached, alle abgerechneten Calls) | 154.110.487 |
| Cache-Read-Tokens | 6.807.795.264 |
| Cache-Write-Tokens | 0 |
| Output-Tokens | 14.547.109 |
| Reasoning-Tokens (true, erfolgreiche Calls) | 8.653.587 |
| Reasoning-Tokens (lokal gemeldet, alle Calls) | 3.534.156 |
| Tatsächliche historische Kosten | 18,08 USD |
| Key-Monatsverbrauch (18:02 UTC) | 18,48 USD |
| Lokales Cost-Meter | 16,87 USD |
| Aktueller Cloudflare-Tarif auf dieselbe Historie | 50,73 USD |

Die Verteilung ist stark konzentriert: Die teuersten 5 % der Sessions (3 von 60) verursachen 31,2 % der aktuellen Kosten, die teuersten 10 % (6 Sessions) 52,6 %, die teuersten 20 % (12 Sessions) 75,5 %. Die teuerste Session hatte 1.585 abgerechnete Calls, 26,5 M uncached Input-Tokens, 810 M Cache-Read-Tokens und 1,45 M Output-Tokens; bei aktuellem Tarif kostet sie 7,23 USD. Der Median liegt bei 0,19 USD, das p90 bei 3,06 USD, das p95 bei 3,85 USD, das p99 bei 5,69 USD. Optimierungen an langen Sessions wirken daher stärker als solche an kurzen.

**Input-/Output-Verhältnis:** Uncached Input zu Output beträgt 10,6; Prompt (uncached + cached) zu Output beträgt 478,6. Der Output-Anteil an allen Tokens ist mit 0,21 % sehr klein. Der Cache-Read-Preis dominiert die Kosten, nicht der Output-Preis. Das ist die zentrale ökonomische Eigenschaft dieses Workloads.

**Reasoning:** Für erfolgreiche Calls sind 8.653.587 Reasoning-Tokens gemeldet, das sind 60,9 % der 14.208.008 Output-Tokens. Die lokale DSH-Meldung umfasst nur 3.468.223 Reasoning-Tokens für dieselben Calls. Die Differenz ist kein Nullwert, sondern eine fehlende Erfassung. Für Attempts und Compaction kommen lokal 14.632 bzw. 51.301 Reasoning-Tokens hinzu; diese Werte sind vermutlich ebenfalls unvollständig. Der wahre Reasoning-Anteil über alle abgerechneten Calls liegt bei mindestens 59,9 %. Da Reasoning in den Output-Tokens enthalten ist, ändert die Untererfassung die Gesamtkosten nicht; sie ändert aber die Aussage „24 % der Output-Tokens sind Reasoning“ zu „rund 60 %“. Provider, die Reasoning separat oder mit anderem Tokenisierungsverhalten abrechnen, müssen mit den echten Reasoning-Werten verglichen werden.

### 2.2 Cache-Effizienz

| Kennzahl | Wert |
|---|---:|
| Token-gewichtet, alle abgerechneten Calls | 97,79 % |
| Token-gewichtet, erfolgreiche Calls | 98,19 % |
| Requests mit Cache-Read > 0 | 96,60 % |
| Session-Median | 97,72 % |
| Session-p90 / p95 / p99 | 99,03 % / 99,15 % / 99,40 % |
| Sessions mit ≥ 98 % | 27 von 60 |
| Sessions mit ≥ 99 % | 7 von 60 |
| Erster Request pro Session | 70,56 % |
| Requests mit < 60 s Abstand | 98,52 % |

**Abhängigkeit vom Abstand:** 0–60 s: 98,52 %; 1–5 min: 94,41 %; 5–15 min: 97,12 %; 15–30 min: 99,48 %; 30–60 min: 81,21 %; 1–2 h: 99,92 % (n = 1); 2–4 h: 25,24 %; 4–24 h: 13,97 %; > 24 h: 31,06 %; erster Request: 70,56 %. Die langen Abstände haben nur 1–15 Beobachtungen; die Richtung ist konsistent mit einem Cache-/Sticky-Routing-Ablauf um 60 min, aber die Stichprobe ist klein. Für die Provider-Wahl bedeutet das: Eine kürzere Cache-Persistenz als Cloudflare würde vor allem Sessions mit Pausen treffen.

**Initialer Cache-Aufbau:** Über 60 Sessions hatten die ersten Requests 1.605.584 Prompt-Tokens, davon 472.720 uncached und 1.132.864 cached (70,56 % Hit-Rate). Bei aktuellem Tarif kostet der uncached Anteil 0,0709 USD; ohne Cache wären es 0,2408 USD; die Cache-Ersparnis beträgt 0,1656 USD. Der initiale Aufbau ist mit 0,14 % der aktuellen Gesamtkosten vernachlässigbar. Der hohe First-Request-Hit kommt von geteilten System-Prompt- und Tool-Definitionen.

### 2.3 Rollen und Workload-Klassen

Die Rollen sind strukturell abgeleitet: **Orchestrator** = Session mit Kind-Sessions, **Implementer** = Subagent-Session (`delegationDepth > 0`), **Solo** = alles andere. Die Klassen sind eine explorative Keyword-Heuristik aus Titel und Tool-Mix; 49 von 63 Sessions hatten einen Titel, 14 nicht. Die Klassifikation ist nicht validiert und dient nur der Orientierung.

| Gruppe | Sessions | Abgerechnete Calls | Tatsächliche Kosten | Aktuelle Kosten | Cache-Hit | Reasoning-Anteil* |
|---|---:|---:|---:|---:|---:|---:|
| Orchestrator | 5 | 2.443 | 4,06 USD | 10,29 USD | 96,20 % | 61,8 % |
| Implementer | 12 | 582 | 0,57 USD | 0,93 USD | 97,21 % | 77,4 % |
| Solo | 43 | 12.287 | 13,45 USD | 39,51 USD | 98,09 % | 59,0 % |
| Engineering | 28 | 12.379 | 15,03 USD | 43,08 USD | 97,72 % | 59,5 % |
| Other | 15 | 1.634 | 1,75 USD | 4,55 USD | 98,15 % | 61,5 % |
| Research | 6 | 520 | 0,63 USD | 1,41 USD | 97,37 % | 65,5 % |
| Review | 11 | 779 | 0,67 USD | 1,68 USD | 98,59 % | 70,6 % |

\*Reasoning-Anteil nur für erfolgreiche Calls; Attempts/Compaction sind nicht enthalten. Die Implementer-Sessions sind output- und reasoning-lastiger (77,4 % Reasoning-Anteil) und haben die niedrigste Cache-Hit-Rate. Die Orchestrator-Sessions tragen die meisten Compactions (39 von 59) und die höchsten Gesamtkosten pro Session. Die Klasse „Engineering“ dominiert mit 83,1 % der tatsächlichen Kosten; Research und Review sind zusammen nur 7,2 %. Das ist wichtig für die Rangliste: Sie muss primär Engineering-Sessions optimieren, nicht Research-Sessions.

### 2.4 Request-Größen, Kontext und Performance

| Metrik | Median | p90 | p95 | p99 | Maximum |
|---|---:|---:|---:|---:|---:|
| Prompt-Tokens pro Call | 484.306 | 742.642 | 794.882 | 830.252 | 840.652 |
| Output-Tokens pro Call | 439 | 2.120 | 3.385 | 8.348 | 46.485 |
| TTFT (OpenRouter `latency`) | 2,11 s | 3,12 s | 3,80 s | 17,77 s | 62,41 s |
| Generation Time | 4,82 s | 17,34 s | 27,52 s | 60,87 s | 379,29 s |
| Durchsatz (Output / Generation Time) | 95,4 tok/s | 142,1 | 154,8 | 184,7 | 729,7 |

Der maximale beobachtete Prompt liegt bei 840.652 Tokens, also unter 1 M. Provider mit 1.000.000 oder 1.040.000 Kontext sind für die beobachtete Historie ausreichend; die strengere 1.048.576-Grenze ist nicht zwingend. Der maximale Output liegt bei 46.485 Tokens, weit unter dem DSH-`maxTokens` von 131.072. Provider mit 131.072 Output-Limit sind kompatibel; Provider mit 65.536 oder 32.768 würden bei einem Request mit `max_tokens: 131072` von OpenRouters Routing ausgeschlossen oder müssten das Limit anpassen. Die lokale Stream-Validierung zeigt: First-Chunk minus Generation-Start median 2,71 s (p95 4,47 s), lokale Gesamtdauer minus OpenRouter-`generation_time` median +0,59 s (p95 +1,05 s). Die lokalen Stream-Timings sind konsistent mit den OpenRouter-Metadaten; die Step-TTFT (ab Step-Start) enthält Agent-Overhead und ist für Provider-Vergleiche ungeeignet.

**Performance nach Tageszeit:** Die Median-TTFT liegt über den Tag bei 1,7–2,5 s; der 23:00-Uhr-Block ist mit 3,46 s Median und 5,51 s p90 der schlechteste, gefolgt von 22:00 Uhr (2,44 s / 4,10 s). Der 18:00-Uhr-Block ist mit 1,71 s Median und 2,57 s p90 der beste. Das stützt die 23:00-Uhr-Episoden und widerspricht einem generellen 18:00-Uhr-Engpass.

### 2.5 Parallelität

Maximal 7 Sessions waren innerhalb eines 5-Minuten-Fensters aktiv; maximal 12 Requests liefen gleichzeitig. Die Verteilung der aktiven Sessions an abgetasteten Request-Zeitpunkten: 1 Session 372, 2 Sessions 633, 3 Sessions 355, 4 Sessions 81, 5 Sessions 32, 6 Sessions 55, 7 Sessions 4. Die Parallelität ist moderat. Rate-Limit-Events traten bei im Mittel 2,27 aktiven Sessions auf, alle Requests bei 2,31; Parallelität ist damit kein starker Prädiktor für die beobachteten 429er. Das spricht eher für eine Provider-Shared-Pool-Kapazität als für eine reine Account- oder Parallelitätsgrenze.

### 2.6 Rate Limits, Fehler und Tageszeit

**Fehlertaxonomie:**

| Kategorie | Attempts | Retries | Turn-Ends | Bewertung |
|---|---:|---:|---:|---|
| 429 Cloudflare, `upstream_provider_shared_pool` | 337 | 328 | 9 | Provider-Limit, nicht Account/OpenRouter |
| 402 `openrouter_key_limit` | 3 | 0 | 3 | OpenRouter-Key-/Credit-Limit; am 24.12. 14:21–14:22 CET |
| Transport (ECONNRESET/ETIMEDOUT) | 107 | 107 | 0 | Netzwerk/Transport |
| Timeout | 3 | 3 | 0 | Timeout |
| Invalid Tool Arguments | 34 | 31 | 0 | Modell-/Tool-Call-Qualität; Kosten 1,72 USD |
| Missing Credential | 1 | 0 | 0 | Konfiguration (DeepSeek-Route ohne Key) |
| Unbekannt | 1 | 0 | 0 | Ohne Fehlercode |
| Aborted | 0 | 0 | 5 | Session-/Nutzerabbruch |
| Completed | 0 | 0 | 122 | Normal |

Die 402-Fehler sind **nicht** Rate Limits. Sie entstanden am 24.12. und zeigen, dass das Key-/Credit-Limit bei einem Request mit `max_tokens: 131072` greifen kann, wenn nicht genug Credit für den Worst Case vorhanden ist. Das ist ein separater Betriebspunkt: Key-Limit oder `maxTokens` prüfen, nicht dem Provider zuschreiben.

**Rate-Limit-Episoden (Europe/Berlin):**

| Datum | Stunde | Retry-Events | Betroffene Steps | Betroffene Sessions | Retry-Delay | Stall | Finale Fehler |
|---|---:|---:|---:|---:|---:|---:|---:|
| 21.12. | 15 | 24 | 10 | 1 | 27,8 s | 141,1 s | 0 |
| 22.12. | 20 | 22 | 11 | 4 | 32,9 s | 479,4 s | 0 |
| 23.12. | 22 | 39 | 29 | 2 | 27,1 s | 365,4 s | 0 |
| 23.12. | 23 | 119 | 72 | 4 | 122,3 s | 1.011,9 s | 2 |
| 27.12. | 23 | 48 | 25 | 2 | 63,9 s | 349,6 s | 2 |
| 28.12. | 17 | 41 | 13 | 4 | 94,1 s | 157,7 s | 5 |

Der 18:00-Uhr-Block fehlt in der Tabelle, weil er **null** Rate-Limit-Retries hatte. Der 28.12.-Vorfall liegt mit 17:04–17:22 CET knapp vor 18:00 Uhr und ist die plausibelste Erklärung für die Wahrnehmung „gegen 18 Uhr“. Ein Routingfenster nur um 18:00 Uhr hätte in der Simulation 303 s (5,1 min) Stall vermieden; ein Fenster 17:00–23:00 Uhr hätte 1.751 s (29,2 min) vermieden, würde aber 46 Sessions auf den Fallback schicken. Die Rate-Limit-Ereignisse sind episodisch, nicht tageszeitlich stabil. Eine feste 18:00-Regel ist daher nicht empirisch gestützt.

**Kostenwirkung der 429er:** Die 429-Versuche selbst haben keine Token-Kosten (Usage 0). Der Schaden ist Zeit und Unterbrechung: 2.865,9 s kumulierte Stall-Zeit (47,8 min), 1.926,0 s netto nach Abzug einer normalen Request-Dauer von 5 s (32,1 min), 9 finale Turn-Fehler. Die Retry-Delays allein betragen rund 390 s (6,5 min). Die 402-Fehler und die Transportfehler sind separat zu betrachten; die Transportfehler haben ebenfalls keine Token-Kosten, kosten aber Zeit.

### 2.7 Tatsächliche Kosten, Ledger und Preis-Historie

Die tatsächliche Abrechnung wurde aus den OpenRouter-Generation-Metadaten rekonstruiert: erfolgreiche Calls 15,6673 USD; fehlgeschlagene Attempts mit Token-Verbrauch (nur Invalid-Tool-Arguments) 1,7169 USD; Compactions 0,7004 USD; Summe 18,0845 USD. Der Key-Monatsverbrauch um 18:02 UTC betrug 18,4836 USD; die Differenz von 0,3991 USD (2,2 %) ist mit Calls nach dem Session-Snapshot, Titel-Generierung und weiteren nicht zugeordneten Calls vereinbar. Der lokale Ledger meldete zum Analysezeitpunkt 16,8673 USD und liegt damit 7,2 % unter der tatsächlichen Historie. Der Grund ist ein einzelner Custom-Preis ($0,075 Input, $0,0001 Cache, $0,30 Output), der nur für die frühe Phase passt.

**Preis-Historie von Cloudflare (aus Generation-Metadaten):**

| Periode | Erster Call (UTC) | Letzter Call (UTC) | Input / M | Cache / M | Output / M | Calls | Tatsächliche Kosten |
|---|---|---|---:|---:|---:|---:|---:|
| P1 | 2026-12-19 21:02 | 2026-12-24 13:20 | 0,075 | 0,0001 | 0,30 | 7.511 | 6,688 USD |
| P2 | 2026-12-24 13:21 | 2026-12-26 22:34 | 0,075 | 0,00 | 0,30 | 4.259 | 4,382 USD |
| P3 | 2026-12-26 22:41 | 2026-12-28 15:14 | 0,125 | 0,00 | 0,20 | 2.708 | 3,511 USD |
| P4 | 2026-12-28 16:02 | 2026-12-28 17:43 | 0,150 | 0,0038 | 0,12 | 291 | 1,086 USD |

Die exakten Wechselzeitpunkte liegen zwischen dem letzten Call der alten und dem ersten Call der neuen Periode; die Lücken sind 23.12. 22:52 → 24.12. 13:21, 26.12. 22:34 → 22:41 und 28.12. 15:14 → 16:02 UTC. Der aktuelle Tarif ist der P4-Tarif. Die frühere Cost-Meter-Annahme entspricht ungefähr P1/P2 und ist für die aktuelle Kostenplanung unbrauchbar. Der aktuelle Cloudflare-Tarif auf die gesamte Historie ergibt 50,7318 USD; das ist die relevante Vergleichsbasis für die Provider-Entscheidung, nicht die 16,87 USD des Ledgers und nicht die 18,08 USD der historischen Abrechnung.

## 3. Aktuelle Provider-Marktübersicht

### 3.1 Modellidentität und Routing-Mechanik

**Hinweis zu Drittanbietern:** Die Nennung und Rangfolge von Providern ist keine Empfehlung im Sinne einer Garantie, Partnerschaft oder Zertifizierung. Sie basiert auf der dokumentierten Qualifikationsregel, den öffentlichen OpenRouter-Daten zum Datenstand und den historischen Tokenmengen; Preise, Verfügbarkeit und Qualität können sich ändern. Die Provider sind Dritte; es besteht keine Beziehung zu ihnen.

Alle 70 Endpoints liefern exakt `deepseek/deepseek-v4.1-flash-1214` (canonical `deepseek/deepseek-v4.1-flash-20261214`), Kontext 1.000.000–1.048.576, Output-Limit 32.768–943.718, Quantisierung fp8/fp4/mxfp4/unbekannt. Die vollständige Matrix mit Preisen, Limits, Parametern, Uptime, Latenz, Throughput, Privacy-Flags und Ausschlussgründen liegt in [provider-matrix.csv](data/provider-matrix.csv); die Ranking-Tabellen in [provider-ranking.csv](data/provider-ranking.csv) (kosteneffektive operative Alternativen) und [provider-ranking-all.csv](data/provider-ranking-all.csv) (alle operational-qualifizierten Alternativen).

OpenRouter bietet für die Provider-Auswahl: Default-Routing (effektiver Preis, Throughput, TTFT, Rate Limits, Reliability, Tool-Call-Qualität), `provider.order` (explizite Reihenfolge; **deaktiviert Sticky Routing**), `provider.only`/`ignore` (Allowlist/Blocklist), `provider.allow_fallbacks`, `provider.require_parameters`, `provider.data_collection` (`allow`/`deny`), `provider.zdr`, `provider.quantizations`, `provider.max_price`, `provider.sort` (`price`/`latency`/`throughput`), `preferred_min_throughput` und `preferred_max_latency`. Die Sticky-Routing-Logik nutzt `session_id` (DSH sendet die Session-ID bereits), bleibt 60 Minuten nach der letzten Aktivität bestehen und aktiviert sich bei jedem erfolgreichen Request, sobald `session_id` gesetzt ist. Sie wird **nicht** verwendet, wenn `provider.order` gesetzt ist. Das aktuelle Preset setzt `only: ["cloudflare"]` und `allow_fallbacks: false`; damit ist Cloudflare gepinnt und OpenRouter darf nicht ausweichen. Das ist die direkte Ursache dafür, dass die 429er als Retries beim selben Provider enden.

### 3.2 Sechs benannte Provider im Detail

| Provider | Endpoint | Quantisierung | Input / Cache / Output pro M | Kontext / Output | Latenz / Throughput / Uptime | Privacy | Bewertung |
|---|---|---|---:|---|---|---|---|
| Cloudflare | `cloudflare/fp8` | fp8 | 0,15 / 0,0038 / 0,12 | 1.048.576 / 943.718 | 0,83 s / 118 tok/s / 100 % | ZDR, kein Training, keine Retention | Aktueller Primär; beobachtete 429er; aktueller Preis deutlich über dem Cost-Meter |
| ModelRun (Modular) | `modelrun/fp4` | **fp4** | 0,035 / 0,001 / 0,22 | 1.048.576 / 131.072 | 1,03 s / 89 tok/s / 100 % | ZDR, kein Training, keine Retention | Wirtschaftlich attraktiv (15,40 USD), aber fp4-Qualitätsrisiko; Output-Limit genau 131.072 |
| DeepInfra | `deepinfra/fp8` | fp8 | 0,098 / 0,0029 / 0,294 | 1.048.576 / 393.216 | 0,44 s / 144 tok/s / 100 % | ZDR, kein Training, keine Retention | Reliability-Anker; 39,12 USD; benötigt ≥96,0 % Cache-Hit-Rate |
| Sail Research | `sail-research/fp4` | **fp4** | 0,09 / 0,0006 / 0,24 | 1.048.576 / 384.000 | 0,82 s / 170 tok/s / 100 % | ZDR, kein Training, keine Retention | Sehr günstige Cache-Kosten (21,45 USD), aber fp4-Qualitätsrisiko |
| Pareto Inference | `pareto-inference/fp8` | fp8 | 0,0549 / 0,001098 / 0,2196 | 1.048.576 / 943.718 | 0,91 s / 105 tok/s / 100 % | ZDR, kein Training, keine Retention | Wirtschaftlich bester qualifizierter Anbieter (19,13 USD); **nicht abortable** |
| DeepSeek | `deepseek` | unbekannt | 0,15 / 0,003 / 0,60 | 1.048.576 / 393.216 | 0,96 s / 199 tok/s / 99,87 % | **Training: ja; Retention: ja** | Ausgeschlossen wegen Datenpolitik; zudem teurer (52,27 USD, mit Peak 57,00 USD) |

**Cloudflare:** Der aktuelle Tarif ist $0,15 Input, $0,0038 Cache, $0,12 Output. Die beobachtete Cache-Hit-Rate ist die Stärke; der Output-Preis ist der niedrigste unter den qualifizierten Anbietern. Die Rate Limits sind Provider-Shared-Pool-Limits. Der Preis ist seit 28.12. 16:02 UTC etwa doppelt so hoch wie in der frühen Phase. Cloudflare bleibt als Primärprovider sinnvoll, solange die Alternativen nicht praktisch validiert sind, aber die Kostenrechnung muss korrigiert werden.

**ModelRun/Modular:** Der Endpoint ist fp4 und damit nicht „unveränderte Modellqualität“ im strengen Sinn. Das Output-Limit von exakt 131.072 passt zum aktuellen `maxTokens`, aber nicht mehr, wenn DSH das Limit erhöht. Der Preis ist sehr attraktiv; als Watchlist-Kandidat für eine spätere Qualitätsprüfung geeignet, nicht für die strenge Allowlist.

**DeepInfra:** Etablierter Anbieter, fp8, ZDR, abortable, 100 % aktuelle Uptime, gute Latenz. Der Preis liegt über Morph/Pareto, aber unter Cloudflare. Die Cache-Toleranz ist gering: Es benötigt mindestens 96,0 % Cache-Hit-Rate, um Cloudflares Baseline-Kosten zu erreichen. Als Reliability-Anker in der Allowlist geeignet, nicht als wirtschaftlich bester Fallback.

**Sail Research:** Die Cache-Read-Kosten sind mit $0,0006/M die niedrigsten unter den qualifizierten fp8-nahen Anbietern; daraus resultiert ein attraktiver Preis von 21,45 USD. Die Quantisierung ist fp4; das ist der Ausschlussgrund für die strenge Qualitäts-Allowlist. Wenn fp4 für den Workload qualitativ akzeptabel wäre, wäre Sail Research ein wirtschaftlich interessanter Kandidat mit hoher Cache-Toleranz (95,2 %). Das muss praktisch validiert werden.

**Pareto Inference:** fp8, ZDR, keine Retention, 100 % Uptime, 105 tok/s, 0,91 s Latenz. Der wirtschaftlich beste qualifizierte Anbieter. Der einzige harte Nachteil ist `is_abortable: false`: Ein Abbruch eines laufenden Requests kann beim Provider weiterlaufen und Kosten erzeugen. Für kurze Engineering-Sessions mit seltenem Abbruch ist das akzeptabel; für lange Research-Sessions mit häufigen Abbrüchen ist Morph die betrieblich bessere Wahl.

**DeepSeek:** Die Datenpolitik ist der Ausschlussgrund: `training: true`, `retainsPrompts: true`, Privacy-Tag „Logs“. Ohne `data_collection: "deny"` oder eine Account-Änderung würde eine Allowlist mit DeepSeek private Prompts an einen trainierenden Anbieter routen. Zusätzlich ist DeepSeek teurer: 52,27 USD Basis, mit Zeitpreis-Overrides 57,00 USD. Die Peak-Fenster (werktags 01:00–04:00 und 06:00–10:00 UTC) treffen 8,9 % der Requests bzw. 10,0 % der Tokens; der Rest ist Off-Peak. Die Datenpolitik bleibt der Hauptgrund für den Ausschluss.

### 3.3 Qualifikationskriterien und Ausschlüsse

**Verbindliche Kriterien (core-qualifiziert):** exaktes Modell; fp8 oder besser; `training=false` und `retainsPrompts=false`; nicht provisional; nicht BYOK-only; Kontext ≥ 1 M; Output ≥ 131.072; Tools, Tool-Choice, Parallel-Tools, Reasoning, Reasoning-Effort und Max-Tokens unterstützt; implizites Caching; keine Moderation. **Operational-qualifiziert** zusätzlich: abortable. 25 Endpoints sind core-qualifiziert, 16 operational-qualifiziert.

**Ausgeschlossen trotz attraktiver Preise:**

- **Fireworks Spot/flex** (10,14 USD): Quantisierung unbekannt; erst nach Verifikation aufnehmen.
- **Baidu** (13,07 USD): Quantisierung unbekannt, Retention, 75 % Rabatt; bei Originalpreis 52,27 USD.
- **ModelRun** (15,40 USD): fp4.
- **Sail Research** (21,45 USD): fp4.
- **Hyperbolic** (22,14 USD): fp4, Retention.
- **Alchemy, Nex AGI, SiliconFlow, StreamLake**: provisional und/oder Retention; Alchemy 70 % Rabatt.
- **DeepSeek** (52,27 USD): Training und Retention.
- **Alibaba** (57,50 USD): Retention, nicht abortable, Zeitpreise.
- **Chutes, StepFun**: Retention.
- **Cohere**: Moderation erforderlich; 37,89 USD.
- **Doubleword, Krea, Pareto**: wirtschaftlich attraktiv, aber nicht abortable; nur aufnehmen, wenn Abortability kein Pflichtkriterium ist.
- **Particle AI**: fp8, abortable, aber benötigt ≥97,3 % Cache-Hit-Rate; Vorteil gegenüber Cloudflare ist marginal und nur bei nahezu gleicher Cache-Effizienz vorhanden.

### 3.4 Preisverifikation und Datenpolitik

Die API-Preise sind die **aktuellen effektiven** Preise nach Rabatt. Die Originalpreise stehen in der Matrix; rabattabhängige Kandidaten sind markiert. Das Modell-Level-Pricing in `/api/v1/models` ist der günstigste Endpoint, nicht der Preis des Cloudflare-Endpoints; es darf nicht für Cloudflare verwendet werden. Die tatsächlich abgerechneten Cloudflare-Kosten (Generation-API) weichen von einem einzelnen Nominalpreis ab, weil sich der Tarif mehrfach geändert hat. Cache-Write-Preise sind für dieses Modell nicht als separates Feld veröffentlicht; die Matrix enthält deshalb keine Cache-Write-Spalte. Ein konservatives Szenario berechnet den einzigartigen Prefix (Summe der maximalen Prompt-Größen pro Session, 25,0 M Tokens) zum Input-Preis und zeigt, dass Cache-Writes selbst im Worst Case nur wenige USD ausmachen. Die Performance-Werte (Latenz, Throughput, Uptime) sind eine Punkt-in-Zeit-Messung der öffentlichen Modellseite; sie sind keine historische Garantie. Die Privacy-Flags sind OpenRouters strukturierte Einschätzung, keine Rechtsprüfung; die Provider-Policy-URLs stehen in der Matrix.

**Datenpolitik:** Die Account-Datenpolitik ist nicht Teil der versionierten Artefakte und muss vor einer Allowlist-Erweiterung geprüft werden. Unabhängig davon sollte das Preset `data_collection: "deny"` und `zdr: true` setzen, weil OpenRouter ohne diese Filter auch Anbieter mit Trainings-/Retention-Policy zulassen kann. Die aktuelle Cloudflare-Route ist unproblematisch, weil Cloudflare `training=false` und `retainsPrompts=false` hat. Die Top-Kandidaten Morph, Pareto, DeepInfra, Relace und Makora sind ZDR/keine Retention; DeepSeek, Baidu, Alibaba, Hyperbolic, Chutes, StepFun und SiliconFlow sind es nicht.

## 4. Historisches kontrafaktisches Kostenmodell

### 4.1 Methode

Das Modell hält die historischen Tokenmengen fest: 154.110.487 uncached Input-Tokens, 6.807.795.264 Cache-Read-Tokens, 14.547.109 Output-Tokens, 0 Cache-Write-Tokens. Für jeden Endpoint mit Preisen $(p_i, p_c, p_o)$ in USD pro Million gilt:

- **Baseline (gleiche Cache-Effizienz):** `cost = (I*p_i + C*p_c + O*p_o)/1e6`.
- **Kein Cache:** `cost = ((I+C)*p_i + O*p_o)/1e6`.
- **Cache-Faktor f:** `cost = ((I + C*(1-f))*p_i + C*f*p_c + O*p_o)/1e6`; f = 0,9/0,8/0,5.
- **TTL:** Cache-Read-Tokens werden für Requests mit einem Abstand größer als die TTL auf 0 gesetzt und als uncached Input berechnet.
- **Cache-Write:** Zusätzlich wird der einzigartige Prefix (Summe der maximalen Prompt-Größen pro Session, 25,0 M Tokens) zum Input-Preis berechnet; das ist eine Obergrenze, weil nicht jeder Provider Cache-Writes separat berechnet.
- **Rabatt-Ablauf:** Originalpreise statt effektive Preise.
- **Zeitpreise:** Für DeepSeek/Alibaba werden die veröffentlichten UTC-Fenster pro Request angewendet; 8,9 % der Requests bzw. 10,0 % der Tokens liegen in den Peak-Fenstern.

Die **Mindest-Cache-Hit-Rate** eines Providers ist die Hit-Rate, bei der seine Kosten die Cloudflare-Baseline (50,73 USD bei 97,79 % Hit-Rate) erreichen:

`H_req = (cost_CF - (P*p_i + O*p_o)) / (P*(p_c - p_i))`, mit `P = I + C`.

Die **Cache-Toleranz** ist `H_CF - H_req` in Prozentpunkten. Ein positiver Wert bedeutet: Der Provider kann gegenüber Cloudflare Cache-Effizienz verlieren und bleibt trotzdem günstiger.

### 4.2 Validierung gegen Cloudflare

Die Rekonstruktion ergibt 18,0845 USD für die Historie. Der Key-Monatsverbrauch um 18:02 UTC beträgt 18,4836 USD; die Differenz von 2,2 % ist mit dem Snapshot-Zeitpunkt und nicht zugeordneten Calls erklärbar. Das lokale Ledger liegt mit 16,8673 USD 7,2 % darunter, weil es den veralteten Custom-Preis verwendet. Der aktuelle Tarif auf dieselbe Historie ergibt 50,7318 USD. Die Abweichung ist also nicht Modellrauschen, sondern eine Preis-Historie: P1/P2 (0,075/0,0001/0,30 bzw. 0,075/0/0,30), P3 (0,125/0/0,20), P4 (0,15/0,0038/0,12). Die Validierung gegen die tatsächliche Abrechnung ist damit erfolgreich; die lokale Kostenrechnung ist es nicht.

### 4.3 Ergebnisse und Sensitivität

| Provider | Baseline | Cache-Verlust 10 % | Kein Cache | TTL 5 min | Cache-Write | Rabatt-Ablauf | H_req | Toleranz |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Cloudflare | 50,73 | 150,26 | 1.046,03 | 62,41 | 54,48 | 50,73 | 97,79 % | 0,00 pp |
| Pareto Inference | 19,13 | 55,76 | 385,40 | 23,43 | 20,50 | 19,13 | 89,35 % | 8,44 pp |
| Morph | 24,48 | 53,75 | 317,21 | 27,91 | 25,60 | 24,48 | 89,02 % | 8,77 pp |
| Doubleword | 25,69 | 58,36 | 352,46 | 29,52 | 26,94 | 25,69 | 90,29 % | 7,50 pp |
| Parasail | 26,13 | 76,17 | 526,51 | 32,00 | 28,01 | 52,27 | 92,98 % | 4,81 pp |
| Krea | 27,59 | 77,63 | 527,96 | 33,46 | 29,46 | 27,59 | 93,26 % | 4,52 pp |
| Relace | 34,85 | 101,56 | 702,01 | 42,67 | 37,35 | 34,85 | 95,46 % | 2,33 pp |
| DeepInfra | 39,12 | 103,86 | 686,54 | 46,72 | 41,57 | 39,12 | 96,03 % | 1,75 pp |
| Makora | 41,65 | 107,69 | 702,01 | 49,40 | 44,15 | 41,65 | 96,44 % | 1,34 pp |
| Particle AI | 48,90 | 84,70 | 406,86 | 53,10 | 50,34 | 48,90 | 97,29 % | 0,50 pp |

**Dominante Unsicherheit:** Die Cache-Effizienz. Ein relativer Verlust von 10 % (f = 0,9) erhöht Cloudflare von 50,73 auf 150,26 USD, Morph von 24,48 auf 53,75 USD und Pareto von 19,13 auf 55,76 USD. In diesem Szenario ist Morph der günstigste, Cloudflare liegt weit dahinter. Die Rangfolge kippt also nicht einfach zugunsten von Cloudflare; sie verschiebt sich zu den Anbietern mit dem niedrigsten Input-Preis. Ein relativer Verlust von 10 % entspricht ungefähr einem Rückgang der Cache-Hit-Rate von 97,8 % auf 88 %; die Cache-Toleranz-Tabelle zeigt, dass Morph/Pareto genau dort ihre Grenze haben. **Die 98–99 % Cache-Hit-Rate ist der eigentliche wirtschaftliche Vermögenswert, nicht der Nominalpreis.**

**TTL:** Ein 5-min-TTL-Szenario erhöht Cloudflare auf 62,41 USD, Morph auf 27,91 USD und Pareto auf 23,43 USD. Die TTL-Sensitivität ist kleiner als die Cache-Faktor-Sensitivität, weil der Großteil der Requests innerhalb von 60 s aufeinander folgt. Die beobachtete Hit-Rate sinkt jedoch nach 30–60 min Inaktivität; ein Provider mit kürzerer TTL wäre für Sessions mit Pausen schlechter.

**Cache-Writes:** Die Obergrenze von 25,0 M Tokens zum Input-Preis erhöht Cloudflare um 3,75 USD, Morph um 1,13 USD, Pareto um 1,37 USD. Die tatsächlichen Cache-Write-Kosten sind für Cloudflare null (Cache-Write-Tokens = 0); für Provider mit separater Cache-Write-Abrechnung ist das eine kleine, aber nicht vernachlässigbare Unsicherheit.

**Rabatt-Ablauf:** Parasail steigt von 26,13 auf 52,27 USD und ist dann nicht mehr günstiger als Cloudflare. Weitere rabattabhängige Kandidaten (Baidu, Alchemy, Anyscale, Inworld, Nex AGI, StepFun, StreamLake, Venice, Crusoe, Friendli) sind entweder nicht qualifiziert oder deutlich teurer. Die Rangliste sollte rabattabhängige Anbieter nur mit Bestätigung der Rabattdauer aufnehmen.

**Zeitpreise:** DeepSeek kostet 52,27 USD Basis und 57,00 USD mit Peak-Fenstern (+4,73 USD, +9,0 %); Alibaba 57,50 USD Basis und 62,70 USD mit Peak (+5,21 USD). Beide sind aus Datenpolitik-/Retention-Gründen ausgeschlossen. Die Zeitpreise sind ein zusätzliches Argument gegen sie.

### 4.4 Grenzen des Modells

Das Modell ist eine **kontrafaktische** Rechnung mit unveränderten historischen Tokenmengen. Es unterstellt, dass ein alternativer Provider dieselben Input-, Output- und Cache-Mengen erzeugt. Das ist nicht validiert: Unterschiedliche Inference-Implementierungen können Reasoning-, Output- und Tool-Call-Tokenmengen verändern. Die Cache-Hit-Rate eines alternativen Providers ist nicht beobachtet; die Szenarien f = 1,0/0,9/0,8/0,5 und TTL 60/15/5 min sind explizite Annahmen. Die Performance- und Uptime-Werte sind Momentaufnahmen. Die tatsächliche Abrechnung anderer Provider ist nicht bekannt; die Preise sind nominale OpenRouter-Endpoint-Preise. Die Modellqualität (fp8 vs. fp4 vs. unbekannt) ist nicht gemessen. Die Kosten für fehlgeschlagene Attempts und Compaction sind aus der Cloudflare-Preis-Historie geschätzt; für andere Provider können sie abweichen.

## 5. Historische Failover- und Routing-Simulation

### 5.1 Methode und Annahmen

Die Simulation spielt die beobachteten 15.312 abgerechneten Requests und die 189 Rate-Limit-Steps ab. Annahmen:

- Cloudflare-Baseline kostet 50,73 USD bei aktuellem Tarif.
- Ein Fallback-Request ist **kalt** (Cache-Read = 0, gesamter Prompt zum Input-Preis). Nach einem session-persistenten Wechsel sind Folgerequests warm und nutzen die beobachtete Cache-Read-Menge.
- Ein normaler Request dauert 5 s; die vermiedene Stall-Zeit ist `max(0, beobachtete Stall-Zeit − 5 s)` pro Rate-Limit-Step. Die beobachtete Stall-Zeit ist 2.865,9 s; netto 1.926,0 s.
- Alternative Provider sind im Basisszenario verfügbar; ihre eigene Rate-Limit-/Qualitätswirkung ist nicht beobachtet. Die Erfolgswahrscheinlichkeit wird in der Sensitivität variiert.
- Der Wechsel erfolgt bei einem 429; die Session bleibt beim Fallback. Per-Request-Fallback wechselt nur den einzelnen Request und kehrt danach zu Cloudflare zurück.
- „Automatische Allowlist“ ist als Bandbreite modelliert: untere Grenze = alle Sessions auf dem günstigsten qualifizierten Provider (Pareto), obere Grenze = Cloudflare-first mit session-persistentem Fallback (Morph). Der tatsächliche OpenRouter-Default-Router liegt dazwischen, abhängig von Provider-Gewichten und Performance.

### 5.2 Ergebnisse

| Strategie | Provider | Gesamtkosten | Delta vs. Cloudflare | Provider-Wechsel | Vermiedene Stall-Zeit | Fallback-Requests | Fallback-Sessions |
|---|---|---:|---:|---:|---:|---:|---:|
| Cloudflare-only | Cloudflare | 50,73 | 0,00 | 0 | 0 s | 0 | 0 |
| Per-Request-Fallback | Morph | 54,02 | +3,29 | 360 | 1.926 s | 180 | 19 |
| Per-Request-Fallback | Pareto | 54,94 | +4,21 | 360 | 1.926 s | 180 | 19 |
| Per-Request-Fallback | DeepInfra | 59,02 | +8,29 | 360 | 1.926 s | 180 | 19 |
| Session-persistent | Morph | 37,87 | −12,87 | 19 | 1.926 s | 6.344 | 19 |
| Session-persistent | Pareto | 35,63 | −15,10 | 19 | 1.926 s | 6.344 | 19 |
| Session-persistent | Parasail | 38,82 | −11,91 | 19 | 1.926 s | 6.344 | 19 |
| Session-persistent | Relace | 42,79 | −7,94 | 19 | 1.926 s | 6.344 | 19 |
| Session-persistent | DeepInfra | 44,84 | −5,89 | 19 | 1.926 s | 6.344 | 19 |
| All-Sessions | Morph | 24,52 | −26,21 | 0 | 1.926 s | 15.312 | 60 |
| All-Sessions | Pareto | 19,19 | −31,54 | 0 | 1.926 s | 15.312 | 60 |
| Automatische Allowlist, untere Grenze | Pareto | 19,19 | −31,54 | 0 | 1.926 s | 15.312 | 60 |
| Automatische Allowlist, obere Grenze | Morph | 37,87 | −12,87 | 19 | 1.926 s | 6.344 | 19 |
| Concurrency ≥ 2, Morph | Morph | 28,18 | −22,55 | 0 | 1.547,6 s | 12.284 | 46 |
| Concurrency ≥ 3, Morph | Morph | 38,38 | −12,36 | 0 | 491,7 s | 6.391 | 32 |
| Concurrency ≥ 4, Morph | Morph | 48,11 | −2,63 | 0 | 155,7 s | 2.103 | 19 |
| Concurrency ≥ 5, Morph | Morph | 49,00 | −1,74 | 0 | 133,8 s | 1.338 | 9 |
| Time 17–19, Morph | Morph | 43,72 | −7,01 | 0 | 542,7 s | 4.025 | 17 |
| Time 18–19, Morph | Morph | 46,42 | −4,31 | 0 | 303,2 s | 3.124 | 9 |
| Time 17–23, Morph | Morph | 33,50 | −17,23 | 0 | 1.750,6 s | 10.146 | 46 |
| Time 15–23, Morph | Morph | 29,66 | −21,07 | 0 | 1.799,1 s | 12.748 | 53 |
| Time 22–24, Morph | Morph | 41,76 | −8,97 | 0 | 332,8 s | 4.248 | 9 |

**Interpretation:** Per-Request-Fallback ist die schlechteste Failover-Variante: Jeder Fallback-Request verliert den warmen Cache und kostet deshalb mehr als der Cloudflare-Request, obwohl die Fallback-Preise nominal niedriger sind. Session-persistentes Failover ist deutlich besser: Nur die erste Anfrage nach dem Wechsel ist kalt; danach greift der warme Cache des Fallbacks. In der Historie werden 19 Sessions umgeschaltet, 1.926 s Stall vermieden und je nach Provider 5,89–15,10 USD gespart. Der wirtschaftlich beste Fallback ist Pareto, der betrieblich robusteste Morph.

**Concurrency- und Zeitstrategien:** Eine Concurrency-Schwelle von ≥ 2 würde 46 Sessions auf Morph routen und 22,55 USD sparen, aber praktisch den Primärprovider verschieben. Eine Schwelle von ≥ 4 routet nur 19 Sessions und spart 2,63 USD bei 155,7 s vermiedener Stall-Zeit. Zeitfenster sind blunt: 18–19 Uhr vermeidet nur 303 s, weil die Rate Limits nicht um 18:00 Uhr liegen; 17–23 Uhr vermeidet 1.751 s, routet aber 46 Sessions um. Die beobachteten Episoden sind nicht stabil genug für eine feste Tageszeitregel. Ein session-persistentes Failover, das auf tatsächliche 429er reagiert, ist treffsicherer.

**Sensitivität:** Bei einem Cache-Faktor von 0,95 kostet session-persistentes Morph 44,42 USD (−6,31 USD) und Pareto 43,83 USD (−6,90 USD); bei 0,90 kostet Morph 50,98 USD (+0,25 USD) und Pareto 52,03 USD (+1,30 USD); bei 0,85 kostet Morph 57,54 USD (+6,80 USD). Die Kostenersparnis verschwindet also bei etwa 10 % relativem Cache-Verlust. Bei einer Fallback-Erfolgswahrscheinlichkeit von 95 % (statt 100 %) bleiben die Ersparnisse mit −12,22 USD (Morph) bzw. −14,35 USD (Pareto) erhalten; die vermiedene Stall-Zeit sinkt auf 1.829,7 s. Die Rangfolge ist gegenüber einer moderaten Verfügbarkeitsannahme robust, aber nicht gegenüber einem deutlichen Cache-Effizienzverlust.

**Grenzen:** Die Simulation nutzt die beobachtete Cloudflare-Fehlerhistorie als gegeben und nimmt an, dass der Fallback während dieser Episoden verfügbar ist. Das ist nicht beobachtet. Sie unterstellt gleiche Tokenmengen und Tool-Call-Qualität. Sie modelliert keine Provider-eigenen Rate Limits, keine Latenzänderung und keine Preisänderung während der Episode. Die Ergebnisse sind Szenarien, keine Prognosen. Die tatsächliche Wahl muss über eine kontrollierte Validierung an realen Sessions erfolgen.

## 6. Entscheidungsgrundlage und Provider-Ranking

### 6.1 Gewichtung

Die Qualifikation ist ein hartes Gate (Modellidentität, fp8, Datenpolitik, Kompatibilität, kein provisional, kein BYOK-only, Kontext/Output, Tools/Reasoning, Caching). Danach werden die Kriterien gewichtet:

- **Kosten 50 %:** Das primäre ökonomische Ziel; die Baseline-Kosten unter dem tatsächlichen Workload und die Cache-Toleranz sind die wichtigsten Unterscheidungsmerkmale.
- **Cache 20 %:** Die Cache-Effizienz ist die dominante Unsicherheit; ein Provider mit niedrigerem Nominalpreis, aber schlechterem Cache-Verhalten kann teurer werden. Die Cache-Toleranz wird als Score verwendet.
- **Verfügbarkeit 20 %:** Unterbrechungsfreie parallele Nutzung ist das operative Ziel; aktuelle Uptime, Abortability und Datenpolitik sind die beobachtbaren Proxys. Historische Verfügbarkeit der Alternativen ist nicht beobachtet.
- **Performance 10 %:** Latenz und Durchsatz sind für die UX wichtig, aber sekundär gegenüber Kosten und Verfügbarkeit; die aktuellen Werte der Kandidaten liegen in einer ähnlichen Größenordnung.

Die Gewichte sind bewusst transparent und nicht als exakte Präferenz zu lesen. Die Rangfolge wird in [ranking-sensitivity.csv](data/ranking-sensitivity.csv) für vier Gewichtssätze gezeigt. Die Top 3 (Morph, Relace, DeepInfra) bleiben über die geprüften Gewichtssätze stabil; die Plätze 4/5 tauschen zwischen Makora, Parasail und Particle AI. Die wirtschaftliche Rangliste ist unabhängig von der Gewichtung, weil sie nur die Kosten und die Qualifikation verwendet.

### 6.2 Wirtschaftliche Top-5 (aktueller effektiver Preis, core-qualifiziert)

| Rang | Provider | Kosten | H_req | Toleranz | Abortable | Rabatt | Bemerkung |
|---:|---|---:|---:|---:|---|---|---|
| 1 | Pareto Inference | 19,13 | 89,35 % | 8,44 pp | nein | nein | wirtschaftlich bester; nicht abortable |
| 2 | Morph | 24,48 | 89,02 % | 8,77 pp | ja | nein | betrieblich robustester |
| 3 | Doubleword | 25,69 | 90,29 % | 7,50 pp | nein | nein | wirtschaftlich stark, nicht abortable |
| 4 | Parasail | 26,13 | 92,98 % | 4,81 pp | ja | 50 % | bei Originalpreis 52,27; nur bei dauerhaftem Rabatt |
| 5 | Krea | 27,59 | 93,26 % | 4,52 pp | nein | nein | nicht abortable |

### 6.3 Betriebliche Top-5 (konservativ, abortable, keine Moderation, kosteneffektiv)

| Rang | Provider | Kosten (konservativ) | H_req | Toleranz | Begründung |
|---:|---|---:|---:|---:|---|
| 1 | Morph | 24,48 | 89,02 % | 8,77 pp | beste Kombination aus Kosten, Cache-Toleranz, Abortability und Datenpolitik |
| 2 | Relace | 34,85 | 95,46 % | 2,33 pp | abortable, fp8, ZDR; geringere Cache-Toleranz |
| 3 | DeepInfra | 39,12 | 96,03 % | 1,75 pp | etablierter Reliability-Anker; abortable, fp8, ZDR |
| 4 | Makora | 41,65 | 96,44 % | 1,34 pp | abortable, fp8, ZDR; geringe Cache-Toleranz |
| 5 | Particle AI | 48,90 | 97,29 % | 0,50 pp | abortable, fp8, ZDR; nur marginal günstiger als Cloudflare |

Parasail ist in dieser Liste nicht enthalten, weil der konservative Preis (52,27 USD) über Cloudflare liegt. Bei Bestätigung des 50 %-Rabatts ist es ein starker Kandidat für Platz 2. CoreWeave ist ein Reliability-/Performance-Fallback (226 tok/s, 99,94 % Uptime), aber mit 52,27 USD teurer als Cloudflare. Es ist keine wirtschaftliche Verbesserung, sondern eine Absicherung.

### 6.4 Konkrete Antworten

- **Wirtschaftlich bester Cloudflare-Fallback:** Pareto Inference (19,13 USD), mit dem Caveat „nicht abortable“.
- **Voraussichtlich zuverlässigster Fallback:** DeepInfra (etabliert, abortable, fp8, ZDR, 100 % aktuelle Uptime); die historische Verfügbarkeit ist nicht beobachtet. Morph ist der betrieblich beste Allrounder, aber weniger etabliert.
- **Bester Kandidat für lange Research-Sessions:** Morph (abortable, robusteste Cache-Toleranz, niedriger Input-Preis) für den operativen Einsatz; Pareto für rein ökonomische Optimierung, wenn Abbrüche selten sind. Research-Sessions haben in der Historie die niedrigste Cache-Hit-Rate (97,37 %) und einen hohen Reasoning-Anteil (65,5 %), weshalb Input-Preis und Cache-Toleranz wichtiger sind als der Output-Preis.
- **Bester Kandidat für kürzere Engineering-Sessions:** Morph; Cloudflare bleibt wegen des niedrigen Output-Preises für output-lastige Kurz-Sessions konkurrenzfähig, ist aber der Primärprovider.
- **Sinnvollste minimale Allowlist:** Cloudflare + Morph + Pareto Inference + DeepInfra. Optional Relace statt Pareto, wenn Abortability Pflicht ist; optional Parasail, wenn der Rabatt dauerhaft ist.
- **Ausgeschlossene Provider trotz attraktiver Preise:** Fireworks Spot/flex (Quantisierung unbekannt), Baidu (unbekannt + Retention), ModelRun (fp4), Sail Research (fp4), Hyperbolic (fp4 + Retention), Alchemy/Nex AGI/SiliconFlow/StreamLake (provisional + Retention), DeepSeek (Training + Retention), Alibaba (Retention + nicht abortable), Cohere (Moderation), Doubleword/Krea (nicht abortable, falls Abortability Pflicht).
- **Bedingungen, unter denen ein alternativer Provider Cloudflare als Primär wirtschaftlich übertrifft:** Morph/Pareto müssen auf echten Sessions mindestens etwa 89 % Cache-Hit-Rate erreichen (Cloudflare 97,8 %), vergleichbare Tool-Call-Qualität und Output-Token-Mengen zeigen und praktisch verfügbar sein. Bei 10 % relativem Cache-Verlust verlieren sie ihren Vorteil. Bei 5 % Verlust bleibt ein Vorteil von 6,31–6,90 USD. Die Entscheidung sollte erst nach einer Canary-Validierung fallen.

### 6.5 Empfohlene Routing-Strategie

**Kurzfristig (keine Produktionsänderung):** Cloudflare bleibt primär. Das Cost-Meter wird auf die tatsächliche Preis-Historie und die OpenRouter-Generation-Metadaten umgestellt; Reasoning-Tokens und Upstream-Provider werden vollständig erfasst. Ein neues Preset wird vorbereitet, aber nicht aktiviert:

```json
{
  "model": "deepseek/deepseek-v4.1-flash-1214",
  "provider": {
    "only": ["cloudflare", "morph", "pareto-inference", "deepinfra"],
    "allow_fallbacks": true,
    "require_parameters": true,
    "quantizations": ["fp8"],
    "data_collection": "deny",
    "zdr": true,
    "max_price": {"prompt": 0.15, "completion": 0.4}
  },
  "reasoning": {"enabled": true}
}
```

Dieses Preset nutzt Default-Routing und `session_id`-Sticky-Routing. Es setzt **kein** `order`, weil ein manuelles Ordering das Sticky-Routing deaktiviert. OpenRouter wählt dann innerhalb der Allowlist anhand von Preis, Durchsatz, Latenz, Rate Limits, Reliability und Tool-Call-Qualität; `session_id` hält Sessions beim selben Provider, solange der Cache warm ist. `quantizations: ["fp8"]` schließt fp4/mxfp4/unbekannt aus; `data_collection: "deny"` und `zdr: true` schließen Trainings-/Retention-Anbieter aus; `require_parameters: true` schließt Provider ohne Tools/Parallel-Tools/Reasoning-Effort aus; `max_price` begrenzt die teuren Fast-Tiers.

**Wenn Cloudflare strikt primär bleiben muss:** `order: ["cloudflare", "morph", "pareto-inference", "deepinfra"]` mit `allow_fallbacks: true`. Das ist einfach, deaktiviert aber Sticky Routing und führt bei intermittierenden 429ern zu per-Request-Cache-Verlust. In der Historie kostet das mit Morph 3,29 USD mehr, vermeidet aber 1.926 s Stall. Die bessere Lösung ist ein **session-persistentes Failover** in DSH: erst bei einem 429 die ganze Session auf den nächsten Provider umschalten, dann dort bleiben. Das kostet 19 statt 360 Wechsel und spart in der Historie 12,87 USD (Morph) bzw. 15,10 USD (Pareto). Dafür wäre ein kleines DSH-Plugin oder eine Erweiterung der Modell-/Provider-Auswahl nötig; das ist eine Entwicklungsaufgabe, keine Preset-Änderung.

**Datenpolitik:** `data_collection: "deny"` und `zdr: true` sind im vorgeschlagenen Preset gesetzt. Zusätzlich sollte die Account-Datenpolitik vor einer Allowlist-Erweiterung geprüft und bei Bedarf so eingestellt werden, dass Paid-Model-Training ausgeschlossen ist. Das ist eine Account-Änderung und wird hier nicht vorgenommen. Die aktuelle Cloudflare-Route ist davon nicht betroffen.

**Keine Produktionsänderung:** Das aktive Preset `deepseek-1214-cloudflare`, die Web-Profilkonfiguration und laufende Sessions wurden nicht verändert. Der Vorschlag ist ein Review-Artefakt.

## 7. Telemetrielücken und zukünftige Validierung

### 7.1 Telemetrielücken

| Lücke | Evidenz | Auswirkung | Empfehlung | Priorität |
|---|---|---|---|---|
| Tatsächliche Kosten fehlen im Session-Log | Cost-Meter 16,87 USD vs. tatsächlich 18,08 USD; aktueller Tarif 50,73 USD | Kostenentscheidungen um Faktor 3 verzerrt | OpenRouter-Generation-Kosten und Preisbasis pro Request erfassen; Cost-Meter auf Preis-Historie umstellen | P0 |
| Reasoning-Tokens unvollständig | 3,53 M lokal vs. 8,65 M OpenRouter; Feld erst ab 23.12. 19:58 UTC | Workload-Profil und Reasoning-Vergleiche falsch | `reasoning_tokens` für alle Calls/Provider erfassen; historisch aus Generation-API backfillen | P0 |
| Upstream-Provider fehlt | Session-Log zeigt nur Route `openrouter-cloudflare`; Generation-API zeigt tatsächlichen Provider | Fallback nicht messbar; Kosten/Qualität nicht zuzuordnen | Provider, Endpoint-ID und Generation-ID aus der Response-Metadaten erfassen | P0 |
| Attempts/Compaction/Titel ohne Generation-ID | 486 Attempts, 59 Compactions, 30 Titel-Requests ohne `responseId` | Tatsächliche Kosten und Provider nicht nachprüfbar | Generation-ID/Provider auch für fehlgeschlagene Calls, Compaction und Titel erfassen | P0/P1 |
| Routing-Preset nicht im Log | Preset `deepseek-1214-cloudflare` nur extern lesbar | Routing-Änderungen nicht auditierbar | Preset-Slug/Version und Provider-Filter (ohne Secrets) im Request-Header loggen | P1 |
| Kein `Retry-After`/Routing-Entscheid | 429-Metadaten vorhanden, Header nicht | Backoff/Routing nicht optimierbar | HTTP-Status, `Retry-After`, Provider-Fehler-Metadaten und Routing-Entscheid erfassen | P1 |
| Eltern-Kind nur im Eltern-Log | Kind hat nur `delegationDepth` | Rollen/Lineage bei gelöschtem Eltern-Log verloren | `parentSessionId` im Kind-Header speichern | P1 |
| Keine Rolle/Workload-Klasse | Rollen/Klassen nur heuristisch abgeleitet | Segmentierung unsicher | Agent-Rolle/Preset und optionale Task-Klasse erfassen | P2 |
| Kein Cache-Write/Discount für andere Provider | Cloudflare: 0; OpenRouter: `cache_discount` | Cache-Kosten anderer Provider nicht vergleichbar | Cache-Write-Tokens und Cache-Discount aus Provider-Response erfassen | P1 |
| Keine Qualitätsmetriken | Invalid-Tool-Args 34 Attempts; nur Cloudflare | Provider-Qualität nicht vergleichbar | Invalid-Tool-Arg-Rate, Output-Tokens, Reasoning-Tokens, Retry-Rate pro Provider messen | P1 |
| Kein HTTP-Status bei Erfolg | Nur Fehlertexte | Status/Retries nicht vollständig | HTTP-Status und Provider-Response-Metadaten für alle Calls erfassen | P2 |

**Vorschlag für ein minimales `provider/response`-Event (nur Metadaten, keine Inhalte):**

```json
{
  "type": "provider/response",
  "data": {
    "generationId": "gen-...",
    "provider": "cloudflare",
    "endpointId": "...",
    "model": "deepseek/deepseek-v4.1-flash-1214",
    "responseModel": "deepseek/deepseek-v4.1-flash-20261214",
    "httpStatus": 200,
    "finishReason": "tool_calls",
    "usage": {
      "inputTokens": 106,
      "outputTokens": 306,
      "cacheReadTokens": 691136,
      "cacheWriteTokens": 0,
      "reasoningTokens": 124
    },
    "cost": {"total": 0.002679, "currency": "USD", "cacheDiscount": 0.101},
    "latencyMs": 2404,
    "generationTimeMs": 4009,
    "routing": {"preset": "deepseek-1214-cloudflare", "allowFallbacks": false, "sticky": true},
    "retry": {"attempt": 1, "errorCode": null, "httpStatus": 200, "retryAfterMs": null}
  }
}
```

Das Event enthält keine Prompt-/Response-Inhalte. Es ist nicht modell-sichtbar und kann als optionales, ignorierbares Session-Event oder als Sidecar-Store mit Retention geführt werden. Für historische Sessions kann die Generation-API als Enrichment-Job dienen; die 14.769 geprüften IDs zeigen, dass das für mindestens 10 Tage funktioniert.

### 7.2 Minimaler Qualifikationsplan

**Phase 0 – Messbasis (ohne Produktionsänderung):** Cost-Meter auf Generation-Metadaten/Preis-Historie umstellen; Reasoning-Tokens, Upstream-Provider und Generation-IDs für Attempts/Compaction/Titel erfassen; ein neues Preset als Review-Artefakt vorbereiten. Akzeptanz: Die rekonstruierten Kosten stimmen innerhalb von 2 % mit dem Key-Verbrauch überein; Reasoning-Coverage > 95 %.

**Phase 1 – Canary an ohnehin anstehenden Sessions:** Eine kleine, klar abgegrenzte Gruppe (z. B. kurze Engineering-Sessions oder ein Projekt) über das neue Allowlist-Preset routen. Keine separaten kostenpflichtigen Benchmarks. Messgrößen pro Provider aus den Generation-Metadaten: tatsächliche Kosten, Cache-Hit-Rate, Input/Output/Reasoning-Tokens, Latenz, Fehlerrate, Invalid-Tool-Arg-Rate, Retry-Rate, Abbrüche. Akzeptanzkriterien:
- Cache-Hit-Rate ≥ 95 % relativ zu Cloudflare auf vergleichbarem Session-Mix (absolut mindestens ~93 % für Morph/Pareto; für Relace/DeepInfra mindestens ~95–96 %).
- Kosten pro Session ≤ Cloudflare-Kosten bei gleichem Token-Mix (oder ≤ +5 % bei nachweisbar besserer Verfügbarkeit).
- Invalid-Tool-Arg-Rate nicht schlechter als Cloudflares 0,23 % (34/14.771), idealerweise ≤ 0,5 %.
- Output-Token-Menge pro Call nicht mehr als +10 % gegenüber Cloudflare.
- Keine neuen 429-/402-/Transportfehler, die nicht auch bei Cloudflare auftreten; Uptime und Latenz vergleichbar.
- Datenpolitik: `training=false`, `retainsPrompts=false`, ZDR; keine Moderation; Abortability akzeptiert oder Provider ausgeschlossen.
- Abort-Verhalten: Bei nicht abortable Providern prüfen, ob abgebrochene Requests weiterlaufen und Kosten erzeugen.

**Phase 2 – Kontrollierte Ausweitung:** Wenn die Akzeptanzkriterien erfüllt sind, Allowlist für weitere Sessions/Projekte öffnen; wöchentlicher Vergleich der tatsächlichen Kosten, Cache-Hit-Rate und Qualität. Bei Cache-Verlust > 10 % relativ oder Kostenanstieg > 5 % zurückrollen.

**Phase 3 – Primärwechsel (nur mit separater Freigabe):** Erst wenn Morph/Pareto über mehrere Wochen bei mindestens 89 % Cache-Hit-Rate und vergleichbarer Qualität liegen, kann ein Primärwechsel geprüft werden. Die Entscheidung sollte explizit dokumentiert und mit einem Rollback-Preset abgesichert werden. Kein Merge, keine Aktivierung ohne Freigabe.

## 8. Methodik, Reproduzierbarkeit und Grenzen

### 8.1 Reproduzierbarkeit

Die Analyse ist als Python-3-Stdlib-Pipeline reproduzierbar. Die Rohdaten bleiben lokal unter `~/.dsh`; die Skripte schreiben nur Metadaten bzw. Aggregate. Die öffentlichen OpenRouter-Snapshots liegen unter [data/sources](data/sources). Die Aggregate unter [data](data) sind aus dem Datenstand 2026-12-28 17:43 UTC erzeugt.

```sh
# 1. Session-Metadaten lokal extrahieren (privat halten; nicht committen)
python3 scripts/extract_sessions.py --out /tmp/dsh-telemetry --include-generation-ids

# 2. OpenRouter-Generation-Metadaten read-only abrufen (privat halten)
python3 scripts/fetch_generations.py \
  --calls /tmp/dsh-telemetry/calls.jsonl \
  --out /tmp/dsh-telemetry/generations.jsonl

# 3. Aggregate erzeugen
python3 scripts/analyze_workload.py \
  --data-dir /tmp/dsh-telemetry \
  --generations /tmp/dsh-telemetry/generations.jsonl \
  --provider-matrix data/provider-matrix.csv \
  --out data

python3 scripts/cost_model.py \
  --provider-matrix data/provider-matrix.csv \
  --workload data/workload-summary.json \
  --data-dir /tmp/dsh-telemetry \
  --out data

python3 scripts/simulate_routing.py \
  --data-dir /tmp/dsh-telemetry \
  --provider-matrix data/provider-matrix.csv \
  --out data/routing-strategies.csv
```

Die Provider-Matrix ist ohne API-Key reproduzierbar:

```sh
python3 scripts/build_provider_matrix.py --sources data/sources --out data/provider-matrix.csv
# oder mit Netzwerk:
python3 scripts/build_provider_matrix.py --sources data/sources --out data/provider-matrix.csv --fetch
```

**Versionen und Annahmen:** DSH 0.3.0-rc.4 (Session-Format v4); Python 3.12; OpenRouter-Snapshot 2026-12-28 17:45 UTC; Preise in USD pro Million Tokens; keine Zufallszahlen; kein Monte-Carlo; alle Skripte deterministisch. Die Rohdaten sind nicht im Repository; die Aggregate enthalten keine Session-IDs, Titel, Prompts, Tool-Argumente, Projektpfade oder Generation-IDs. Die aktuelle Session ist bis zum Datenstand enthalten; sie ist eine laufende Research-Session und kein Teil des produktiven Workloads, ihr Anteil ist klein (<1 %).

### 8.2 Grenzen und negative Ergebnisse

- **Keine kausale Identifikation:** Die Rate-Limits sind beobachtet, nicht experimentell variiert. Die 18:00-Uhr-Hypothese wird durch die Daten nicht gestützt; der 28.12.-Vorfall um 17:00–17:22 Uhr ist die plausibelste Erklärung der Wahrnehmung. Eine feste 18:00-Regel wäre falsch.
- **Keine alternative Provider-Beobachtung:** Alle historischen Calls liefen über Cloudflare. Die Kosten-, Cache-, Qualitäts- und Verfügbarkeitswerte der Alternativen sind nominal bzw. Momentaufnahmen, nicht empirisch für unseren Workload validiert.
- **Keine Qualitätsmessung:** fp8/fp4/unbekannt ist eine Quantisierungsangabe, keine gemessene Qualität. Tool-Call-Validität, Reasoning-Qualität und Output-Token-Menge können sich zwischen Providern unterscheiden. Die Invalid-Tool-Arg-Rate von Cloudflare (0,23 %) ist der einzige beobachtete Qualitätsproxy.
- **Cache-Hit-Rate der Alternativen unbekannt:** Die Szenarien f = 1,0/0,9/0,8/0,5 sind Annahmen. Die 98–99 % von Cloudflare sind nicht auf andere Provider übertragbar.
- **Preise und Rabatte:** Die Preise sind eine Momentaufnahme; Rabatte können auslaufen. Die Originalpreise sind in der Matrix; rabattabhängige Anbieter sind markiert. Die aktuelle Cloudflare-Preishistorie zeigt, wie schnell sich ein Tarif ändern kann.
- **Retention der Generation-API:** 10 Tage geprüft; ältere IDs nicht getestet. Die Aufbewahrungsfrist kann kürzer sein.
- **Fehlende Werte vs. Nullwerte:** Reasoning-Tokens fehlen vor dem 23.12.; sie sind nicht null. Cache-Write ist für Cloudflare tatsächlich 0; für andere Provider nicht beobachtet. Die 402-Fehler sind Key-Limits, keine Provider-Limits.
- **Klassifikation:** Rollen und Workload-Klassen sind heuristisch; die Klassen sind explorativ, nicht validiert. 14 Sessions hatten keinen Titel.
- **Kosten für Attempts/Compaction:** Für fehlgeschlagene Attempts und Compaction wurden die Cloudflare-Preis-Historie und die lokalen Usage-Werte verwendet; die tatsächliche Abrechnung dieser Calls ist nicht über die Generation-API prüfbar (keine Generation-ID). Die Größenordnung ist klein (1,72 USD + 0,70 USD), aber nicht exakt.
- **Snapshot-Zeitpunkt:** Die Key-Usage (18,48 USD) und der Ledger (16,87 USD) wurden zu einem späteren Zeitpunkt als der Session-Snapshot gelesen; die 2,2 %-Differenz ist damit teilweise erklärbar. Die Aussage „tatsächliche Kosten 18,08 USD“ bezieht sich auf den Session-Snapshot.

### 8.3 Quellen

**OpenRouter (abgerufen 2026-12-28):**
- Model-Endpoints: <https://openrouter.ai/api/v1/models/deepseek/deepseek-v4.1-flash-1214/endpoints>
- Modelle: <https://openrouter.ai/api/v1/models>
- Provider: <https://openrouter.ai/api/v1/providers>
- Public Provider-Katalog: <https://openrouter.ai/api/frontend/v1/public/catalog/all-providers>
- Modellseite: <https://openrouter.ai/deepseek/deepseek-v4.1-flash-1214>
- Presets: <https://openrouter.ai/api/v1/presets> (read-only)
- Generation-Metadaten: <https://openrouter.ai/api/v1/generation?id=...> (read-only)
- Prompt Caching / Sticky Routing: <https://openrouter.ai/docs/guides/best-practices/prompt-caching>
- Provider Routing: <https://openrouter.ai/docs/guides/routing/provider-selection>
- Provider Logging / Data Policy: <https://openrouter.ai/docs/guides/privacy/provider-logging>
- Presets: <https://openrouter.ai/docs/guides/features/presets>

**DSH-Repository (Stand 0.3.0-rc.4):**
- Token-Meter: [`packages/llm/token-meter/README.md`](../../packages/llm/token-meter/README.md)
- Provider-Adapter: [`packages/llm/llm-pi-ai/README.md`](../../packages/llm/llm-pi-ai/README.md)
- LLM-Typen: [`packages/llm/llm/src/types.ts`](../../packages/llm/llm/src/types.ts)
- Session-Format: [`packages/session/session-format-v0-to-v1/src/payload-validation.ts`](../../packages/session/session-format-v0-to-v1/src/payload-validation.ts)

**Lokale Daten (nicht im Repository):** `~/.dsh/sessions`, `~/.dsh/storages/cost-meter/ledger.json`, `~/.dsh/.credentials.yaml` (nur zur Laufzeit gelesen; keine Werte im Bericht), OpenRouter-Generation-Metadaten (privat).

### 8.4 Datenschutz und Autorisierung

- Keine Änderung am produktiven Routing, an aktiven Presets oder laufenden Sessions.
- Keine Löschung, Migration oder Veränderung historischer Session-Daten.
- Keine Offenlegung von API-Keys, Zugangsdaten, Prompts, Session-Inhalten oder personenbezogenen Daten in den Artefakten.
- Keine Übertragung privater Session-Inhalte an externe Dienste: Die Generation-API erhielt nur Generation-IDs; die Provider-APIs erhielten keine Session-Inhalte.
- Keine kostenpflichtigen Inference-Experimente; die Generation-API ist read-only.
- Keine Veröffentlichung privater Rohtelemetrie; die versionierten Artefakte enthalten nur Aggregate und öffentliche Provider-Daten.
- Der PR ist ein Review-Artefakt; kein Merge und keine Aktivierung ohne separate Freigabe.

## Anhang A – Artefaktübersicht

| Datei | Inhalt |
|---|---|
| [data/provider-matrix.csv](data/provider-matrix.csv) | 70 Endpoints mit Preisen, Quantisierung, Limits, Parametern, Performance, Privacy und Ausschlussgründen |
| [data/provider-ranking.csv](data/provider-ranking.csv) | Betriebliches Ranking der kosteneffektiven operational-qualifizierten Alternativen |
| [data/provider-ranking-all.csv](data/provider-ranking-all.csv) | Alle operational-qualifizierten Alternativen inkl. rabattabhängiger und teurerer Optionen |
| [data/cost-scenarios.csv](data/cost-scenarios.csv) | Kosten, Break-evens, Cache-Toleranz, Ränge und Scores pro Endpoint |
| [data/sensitivity.csv](data/sensitivity.csv) | Langformat der Kostenszenarien pro Provider |
| [data/ranking-sensitivity.csv](data/ranking-sensitivity.csv) | Rangfolge unter vier Gewichtssätzen |
| [data/workload-summary.json](data/workload-summary.json) | Aggregierte Workload-, Cache-, Kosten-, Performance- und Rate-Limit-Kennzahlen |
| [data/price-history.csv](data/price-history.csv) | Cloudflare-Preisperioden aus Generation-Metadaten |
| [data/rate-limit-episodes.csv](data/rate-limit-episodes.csv) | Rate-Limit-Episoden nach Datum/Stunde (Europe/Berlin) |
| [data/error-taxonomy.csv](data/error-taxonomy.csv) | Fehlercodes, HTTP-Status, Limit-Quelle |
| [data/cache-gap-bins.csv](data/cache-gap-bins.csv) | Cache-Hit-Rate nach Request-Abstand |
| [data/performance-by-hour.csv](data/performance-by-hour.csv) | TTFT/Generation-Time nach Stunde |
| [data/cost-concentration.csv](data/cost-concentration.csv) | Kostenkonzentration in den teuersten Sessions |
| [data/role-metrics.csv](data/role-metrics.csv) | Orchestrator/Implementer/Solo |
| [data/class-metrics.csv](data/class-metrics.csv) | Engineering/Research/Review/Other (heuristisch) |
| [data/routing-strategies.csv](data/routing-strategies.csv) | Strategie-Simulation |
| [data/routing-sensitivity.csv](data/routing-sensitivity.csv) | Cache-Faktor- und Erfolgswahrscheinlichkeits-Sensitivität |
| [data/figures/](data/figures) | SVG-Diagramme (Rate Limits pro Stunde, Cache-Hit vs. Abstand, Performance pro Stunde, Kostenkonzentration, Provider-Kosten, Cache-Toleranz) |
| [data/sources/](data/sources) | Öffentliche OpenRouter-Snapshots und Quellen-Metadaten |

## Anhang B – Management Summary

Die kompakte Fassung steht in [MANAGEMENT-SUMMARY.de.md](MANAGEMENT-SUMMARY.de.md). Kernpunkte: Die 98–99 % Cache-Hit-Rate sind im Kern bestätigt, aber nicht uniform; die Rate Limits sind episodisch und nicht auf 18:00 Uhr konzentriert; die lokale Kostenrechnung ist um Faktor 3 zu niedrig; Reasoning-Tokens werden um 60 % untererfasst; wirtschaftlich führen Pareto, Morph, Doubleword, Parasail und Krea, betrieblich Morph, Relace, DeepInfra, Makora und Particle AI; die richtige Failover-Strategie ist session-persistent, nicht per Request; Cloudflare sollte vorerst primär bleiben, aber ein qualifiziertes Allowlist-Preset mit Datenpolitik-Filtern vorbereitet und kontrolliert validiert werden.
