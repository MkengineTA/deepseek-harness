# Management Summary – DSH Historical Telemetry, Provider Economics & Failover Optimization

**Datenstand:** 2026-12-28, 17:43 UTC (18:43 CET) · **Modell:** `deepseek/deepseek-v4.1-flash-1214` (canonical `deepseek/deepseek-v4.1-flash-20261214`) · **Aktueller Primärprovider:** Cloudflare, per OpenRouter-Preset `deepseek-1214-cloudflare` mit `only: ["cloudflare"]`, `allow_fallbacks: false` gepinnt.

## 1. Was die Daten zeigen

- **Datenbasis:** 63 DSH-Sessions, davon 60 mit abgerechneter Nutzung, über 10 Tage (19.–28.12.2026). 14.771 erfolgreiche Modell-Calls, davon 14.769 mit OpenRouter-Generation-Metadaten; 486 fehlgeschlagene Versuche, 59 Compactions, 469 Retry-Events. Ein Nutzer, vier Projektverzeichnisse; 83 % der historischen Kosten entfallen auf Engineering-Workloads. Alle Calls liefen über Cloudflare.
- **Cache-Hit-Rate:** 97,79 % token-gewichtet über alle abgerechneten Calls, 98,19 % über erfolgreiche Calls, 98,52 % bei einem Abstand von unter 60 s zum vorherigen Request. Session-Median 97,72 %, p90 99,03 %, p95 99,15 %. Die beobachteten 98–99 % sind im Kern bestätigt, aber nicht uniform: Nach 30–60 min Inaktivität fällt die Hit-Rate auf 81 %, nach 4–24 h auf 14 % (kleine Stichproben; konsistent mit der 60-min-Sticky-Session-Grenze). Der erste Request einer Session erreicht 70,6 %, weil System-Prompt und Tool-Definitionen geteilt werden. Der initiale Cache-Aufbau kostet bei aktuellen Preisen zusammen nur etwa **0,071 USD** (0,14 % der Gesamtkosten).
- **Rate Limits:** 337 429-Versuche, alle mit `provider_name: Cloudflare`, `limit_source: upstream_provider_shared_pool`, `is_byok: false`; 328 Retries, 189 betroffene Steps, 19 Sessions, 9 finale 429-Turn-Fehler. Kumulierte Stall-Zeit **2.865,9 s (47,8 min)**, netto nach Abzug einer normalen Request-Dauer **1.926 s (32,1 min)**. Das Muster ist **nicht 18:00 Uhr**: 18:00 Uhr hatte 0 Rate-Limit-Events; die Cluster liegen bei 23:00 Uhr (23./27.12.), 17:00 Uhr (28.12.), 15:00 Uhr (21.12.) und 20:00 Uhr (22.12.). Der Vorfall am 28.12. zwischen 17:04 und 17:22 CET erklärt die Wahrnehmung „gegen 18 Uhr“; ein 18:00-only-Routing hätte nur 5,1 min Stall vermieden. Parallelität ist kein starker Prädiktor: Rate-Limit-Events traten bei im Mittel 2,27 aktiven Sessions auf, alle Requests bei 2,31.
- **Kosten:** Tatsächlich abgerechnet **18,08 USD** für die Historie (erfolgreiche Calls 15,67 USD, invalide Tool-Argumente 1,72 USD, Compactions 0,70 USD). Der OpenRouter-Key-Monatsverbrauch lag um 18:02 UTC bei **18,48 USD**; die 2,2 % Differenz ist mit Snapshot-Zeitpunkt, Titel-Calls und nicht zugeordneten Calls erklärbar. Das lokale Cost-Meter meldet **16,87 USD**, weil es einen veralteten Custom-Preis ($0,075 Input / $0,0001 Cache / $0,30 Output) verwendet. Es unterschätzt die tatsächlichen historischen Kosten um rund 7 % und die **aktuellen** Cloudflare-Kosten um rund 3×. Der aktuelle Cloudflare-Tarif ($0,15 Input / $0,0038 Cache / $0,12 Output) ergibt auf dieselbe Historie **50,73 USD**. Die Preise haben sich mehrfach geändert: 19.–23.12. $0,075/$0,0001/$0,30; 24.–26.12. $0,075/$0/$0,30; 26.–28.12. $0,125/$0/$0,20; seit 28.12. 16:02 UTC $0,15/$0,0038/$0,12.
- **Reasoning:** DSH meldet 3,53 M Reasoning-Tokens; OpenRouter meldet für erfolgreiche Calls 8,65 M (60,9 % der Output-Tokens). Das Feld fehlt vor dem 23.12. 19:58 UTC und ist danach zu 95–97 % befüllt. Die 60 % Untererfassung ändert die Gesamtkosten nicht, weil Reasoning eine Teilmenge der Output-Tokens ist; sie verfälscht aber das Workload-Profil und jeden Provider-Vergleich mit separater Reasoning-Abrechnung.
- **Marktübersicht:** 70 Endpoints von 48 Providern für exakt dieses Modell. 25 Endpoints sind core-qualifiziert (fp8 oder besser, keine Trainings-/Retention-Policy, nicht provisional, Kontext ≥ 1 M, Output ≥ 131 k, Tools/Parallel-Tools/Reasoning, implizites Caching). 16 sind operational-qualifiziert (zusätzlich abortable, keine Moderation).

## 2. Top-5 und Routing-Empfehlung

**Wirtschaftlich (aktueller effektiver Preis, core-qualifiziert):**

| Rang | Provider | Kosten für die Historie | Mindest-Cache-Hit-Rate für Cloudflare-Parität | Anmerkung |
|---:|---|---:|---:|---|
| 1 | Pareto Inference (fp8) | 19,13 USD | 89,4 % | günstigster qualifizierter Anbieter; **nicht abortable** |
| 2 | Morph (fp8) | 24,48 USD | 89,0 % | abortable, robusteste Cache-Toleranz |
| 3 | Doubleword (fp8) | 25,69 USD | 90,3 % | nicht abortable |
| 4 | Parasail (fp8) | 26,13 USD | 93,0 % | 50 % Rabatt; bei Originalpreis 52,27 USD |
| 5 | Krea (fp8) | 27,59 USD | 93,3 % | nicht abortable |
| – | Cloudflare (fp8) | 50,73 USD | 97,8 % (Referenz) | aktueller Primärprovider |

**Betrieblich (konservativ, abortable, keine Moderation, kosteneffektiv):** Morph, Relace, DeepInfra, Makora, Particle AI. Parasail ist nur bei dauerhaftem 50 %-Rabatt eine sinnvolle Ergänzung; bei Originalpreis liegt es über Cloudflare. CoreWeave ist ein Reliability-/Performance-Fallback, aber teurer als Cloudflare.

**Empfohlenes minimales Allowlist-Set:** Cloudflare + **Morph** + **Pareto Inference** + **DeepInfra**. Optional Relace statt Pareto, wenn Abortability zwingend ist; optional Parasail, wenn der Rabatt dauerhaft ist. Für alle vier gilt: fp8, ZDR/keine Retention, keine Moderation, gute aktuelle Uptime. Pareto ist der wirtschaftlich beste, Morph der betrieblich robusteste, DeepInfra der etablierteste Reliability-Anker.

**Konkreter Vorschlag (nicht aktiviert, kein Produktionswechsel):** Neues OpenRouter-Preset mit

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

Dieses Preset nutzt OpenRouters Default-Routing und die `session_id`-basierte Sticky-Routing-Logik (60 min). **Kein `provider.order` setzen**, weil ein manuelles Ordering das Sticky-Routing deaktiviert. Wenn Cloudflare strikt primär bleiben muss, ist `order: ["cloudflare", "morph", "pareto-inference", "deepinfra"]` möglich; dann kostet jeder Fallback-Request Cache und in der Historie rund 3,29 USD mehr (per-Request-Fallback). Besser ist ein **session-persistentes Failover** in DSH: erst bei einem 429 die ganze Session auf den Fallback umschalten; das kostet 19 Wechsel statt 360 und spart in der Simulation 12,87 USD (Morph) bzw. 15,10 USD (Pareto), bei gleicher vermiedener Stall-Zeit.

**Datenpolitik:** Die Account-Datenpolitik muss vor einer Allowlist-Erweiterung geprüft werden. Unabhängig davon sind `data_collection: "deny"` und `zdr: true` im Preset Pflicht, weil OpenRouter ohne diese Filter auch Trainingsanbieter zulassen kann. Die aktuelle Cloudflare-Route ist davon nicht betroffen. Der Vorschlag enthält keine Änderung an Account, Preset oder laufenden Sessions.

## 3. Bedingungen für einen Primärwechsel

Morph oder Pareto können Cloudflare wirtschaftlich als Primärprovider ablösen, **wenn** sie auf unseren echten Sessions eine Cache-Hit-Rate von mindestens etwa **89 %** erreichen (Cloudflare: 97,8 %), Tool-Call-Qualität und Output-Token-Menge vergleichbar bleiben und die Verfügbarkeit praktisch validiert ist. Bei einem relativen Cache-Verlust von 10 % kostet session-persistentes Morph 50,98 USD (+0,25 USD) und Pareto 52,03 USD (+1,30 USD); der Vorteil verschwindet dann. Bei 5 % Verlust bleiben −6,31 USD bzw. −6,90 USD. Deshalb: **keine Primär-Umstellung auf Basis nominaler Preise**; zuerst eine kleine Canary-Validierung an ohnehin anstehenden Sessions, keine kostenpflichtigen Benchmarks.

## 4. Sofortige Maßnahmen (ohne Produktionsänderung)

1. **Cost-Meter korrigieren:** Preis-Historie statt eines einzelnen Custom-Preises; tatsächliche OpenRouter-Generation-Kosten (inkl. `cache_discount`) erfassen; die 3×-Abweichung sichtbar machen.
2. **Reasoning-Tokens vollständig erfassen:** `reasoning_tokens` für alle Provider/Calls; die 60 % Lücke schließen.
3. **Upstream-Provider und Generation-ID für alle Calls erfassen:** auch für fehlgeschlagene Versuche, Compaction und Titel-Generierung.
4. **Routing-Preset und Datenpolitik prüfen:** neues Allowlist-Preset vorbereiten, mit `data_collection: "deny"`, `zdr: true`, `quantizations: ["fp8"]`, `require_parameters: true`; zuerst an einer kleinen Canary-Gruppe testen.
5. **Session-persistentes Failover** als DSH-Plugin/Feature evaluieren; per-Request-Fallback ist wegen Cache-Verlust die schlechtere Strategie.
