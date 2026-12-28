# Telemetrielücken und Empfehlungen

**Bezug:** [REPORT.de.md](REPORT.de.md), Datenstand 2026-12-28 17:43 UTC. Die folgenden Lücken sind aus dem Abgleich von Session-Logs, lokalem Cost-Meter und OpenRouter-Generation-Metadaten belegt. Die Empfehlungen ändern nichts am produktiven Routing; sie sind Vorschläge für Folgearbeiten.

## Priorisierte Lücken

| Priorität | Lücke | Beleg aus dieser Analyse | Auswirkung | Empfehlung |
|---|---|---|---|---|
| P0 | Tatsächliche Kosten fehlen im Session-Log | Lokales Cost-Meter 16,87 USD vs. tatsächliche 18,08 USD; aktueller Cloudflare-Tarif 50,73 USD | Kostenentscheidungen um Faktor 3 verzerrt; Rabatte und Preisänderungen unsichtbar | OpenRouter-Generation-Kosten (`usage`, `total_cost`, `cache_discount`, Prompt-/Completion-Kosten) und Preisbasis pro Request erfassen; Cost-Meter auf Preis-Historie umstellen |
| P0 | Reasoning-Tokens unvollständig | 3,53 M lokal vs. 8,65 M OpenRouter; Feld erst ab 23.12. 19:58 UTC | Reasoning-Anteil um 60 % unterschätzt; Provider-Vergleiche mit separater Reasoning-Abrechnung falsch | `reasoning_tokens` für alle Calls und Provider erfassen; historisch aus der Generation-API backfillen; Tests für „0“ vs. „fehlt“ |
| P0 | Tatsächlicher Upstream-Provider fehlt | Session-Log zeigt nur `openrouter-cloudflare`; Generation-API zeigt `Cloudflare` | Fallback nicht messbar; Kosten/Qualität nicht zuzuordnen | `provider_name`, `endpoint_id` und `generation_id` aus der Provider-Response bzw. Generation-API erfassen |
| P0/P1 | Attempts, Compaction und Titel ohne Generation-ID | 486 Attempts, 59 Compactions, 30 Titel-Requests ohne `responseId` | Tatsächliche Kosten und Provider nicht nachprüfbar | Generation-ID/Provider auch für fehlgeschlagene Calls, Compaction und Titel erfassen; bei fehlender ID wenigstens Provider und Fehlermetadaten |
| P1 | Routing-Preset nicht im Log | Preset `deepseek-1214-cloudflare` nur extern lesbar | Routing-Änderungen nicht auditierbar; Sticky-Routing nicht nachvollziehbar | Preset-Slug/Version, `only`/`order`/`allow_fallbacks`, Quantisierungs- und Datenpolitikfilter (ohne Secrets) im Request-Header loggen |
| P1 | Kein `Retry-After`/Routing-Entscheid | 429-Metadaten vorhanden, Header nicht; 337 429-Versuche | Backoff und Routing nicht optimierbar | HTTP-Status, `Retry-After`, Provider-Fehlermetadaten und Routing-Entscheid erfassen |
| P1 | Cache-Write und Cache-Discount fehlen für andere Provider | Cloudflare: 0; OpenRouter: `cache_discount` | Cache-Kosten anderer Provider nicht vergleichbar | `cache_write_tokens` und `cache_discount` aus der Provider-Response erfassen; bei explizitem Caching Cache-Creation/Read-Tokens trennen |
| P1 | Eltern-Kind nur im Eltern-Log | Kind hat nur `delegationDepth` | Rollen/Lineage bei gelöschtem Eltern-Log verloren | `parentSessionId` im Kind-Header speichern |
| P1 | Keine Qualitätsmetriken | 34 Invalid-Tool-Argument-Attempts, 1,72 USD; nur Cloudflare beobachtet | Provider-Qualität nicht vergleichbar | Invalid-Tool-Arg-Rate, Output-Tokens, Reasoning-Tokens, Retry-Rate und Abbrüche pro Provider aggregieren |
| P2 | Keine Rolle/Workload-Klasse | Rollen/Klassen nur heuristisch abgeleitet; 14 Sessions ohne Titel | Segmentierung unsicher | Agent-Rolle/Preset und optionale Task-Klasse erfassen |
| P2 | Kein HTTP-Status bei Erfolg | Nur Fehlertexte; Erfolg wird aus dem Event-Typ abgeleitet | Status/Retries nicht vollständig | HTTP-Status und Provider-Response-Metadaten für alle Calls erfassen |
| P2 | Keine Provider-Preishistorie im Log | Vier Cloudflare-Preisperioden innerhalb von 10 Tagen | Kostenmodelle können alte und neue Preise nicht trennen | Preisbasis/Preisperioden-ID oder Preis-Snapshot pro Request speichern |

## Vorschlag für ein minimales Metadaten-Event

Das Event enthält keine Prompt-, Response-, Reasoning- oder Tool-Argument-Inhalte. Es ist nicht modell-sichtbar und kann als optionales, ignorierbares Session-Event oder als Sidecar-Store mit Retention geführt werden.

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
    "cost": {
      "total": 0.002679,
      "currency": "USD",
      "cacheDiscount": 0.101,
      "priceBasis": "cloudflare-2026-12-28T16:02Z"
    },
    "latencyMs": 2404,
    "generationTimeMs": 4009,
    "routing": {
      "preset": "deepseek-1214-cloudflare",
      "allowFallbacks": false,
      "sticky": true
    },
    "retry": {
      "attempt": 1,
      "errorCode": null,
      "httpStatus": 200,
      "retryAfterMs": null
    }
  }
}
```

**Hinweis:** Das Event darf keine Fehlermeldung mit Tool-Argumenten enthalten. Fehlermeldungen wie `Tool call "bash": Unterminated string ... Received arguments: ...` sind privat und dürfen nicht in Telemetrie oder Artefakte gelangen. Es reicht der Fehlercode plus die Provider-Metadaten.

## Backfill für historische Daten

Die OpenRouter-Generation-API lieferte für 14.769 IDs aus dem 10-Tage-Fenster vollständige Metadaten (Provider, Tokens, Cache-Discount, Kosten, Latenz, Finish-Grund). Ein Enrichment-Job kann diese Metadaten für bestehende `assistant/message`-Events nachtragen. Für Attempts, Compaction und Titel fehlt die Generation-ID; dort ist ein Backfill nur über die lokale Usage und die Preis-Historie möglich. Die Generation-API ist read-only, verursacht keine Inferenzkosten und akzeptiert keine Prompt-Inhalte. Die Retention jenseits von 10 Tagen wurde nicht geprüft.

## Abnahmekriterien für die Schließung

- Kostenrekonstruktion stimmt innerhalb von 2 % mit dem OpenRouter-Key-Verbrauch überein.
- Reasoning-Coverage > 95 % der erfolgreichen Calls; „fehlt“ ist von „0“ unterscheidbar.
- Upstream-Provider und Generation-ID sind für 100 % der erfolgreichen Calls vorhanden; für fehlgeschlagene Calls sind Provider und Fehlercode vorhanden.
- Rate-Limit-Metadaten (`provider_name`, `limit_source`, `is_byok`, HTTP-Status) sind für 100 % der 429-Events vorhanden.
- Keine Secrets, Prompts, Tool-Argumente oder personenbezogenen Daten in den Telemetrie-Artefakten.
- Ein Testfall deckt den Unterschied zwischen „Provider meldet 0 Reasoning-Tokens“ und „Provider meldet das Feld nicht“ ab.

## Was nicht getan werden sollte

- Keinen einzelnen manuellen Preis als Wahrheit für alle Zeiträume verwenden.
- Keine vollständigen Fehlermeldungen mit Tool-Argumenten speichern.
- Keine API-Keys oder Credentials in Telemetrie, Logs oder Artefakte schreiben.
- Keine Prompt-/Response-Inhalte an die Generation-API oder andere externe Dienste senden.
- Keine Kostenentscheidung auf nominale Preise stützen, ohne die Cache-Hit-Rate des Providers zu messen.
