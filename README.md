# Hausverwaltung-Assistent

Ein eigenständiger E-Mail-Worker mit REST-API, dauerhaftem Eingang und Bedrock-Anbindung. Läuft neben einem bestehenden Ticketsystem in einem separaten Docker-Compose-Projekt. Die erste Version legt Tickets an, ergänzt Nachrichten mit Anhängen und speichert Antwortentwürfe. Mitarbeiter prüfen unklare Fälle über die authentifizierte API. Die interaktive API-Dokumentation liegt unter /docs.

## Schnellstart ohne externe Dienste

Python 3.12 oder neuer verwenden. Im Projektverzeichnis:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
export APP_MODE=demo
export ASSISTANT_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uvicorn app.api:create_app --factory --host 127.0.0.1 --port 8010
```

Das Token im selben Terminal behalten. In einem zweiten Terminal dasselbe Token setzen. Nachricht einliefern und einen Arbeitsschritt auslösen:

```sh
curl -H "Authorization: Bearer $ASSISTANT_API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"provider_id":"mail-1","message_id":"<mail-1@example.test>","sender":"mieter@example.test","subject":"Wasser im Bad","body":"In Wohnung 3 tropft Wasser von der Decke."}' \
  http://127.0.0.1:8010/messages
curl -X POST -H "Authorization: Bearer $ASSISTANT_API_TOKEN" http://127.0.0.1:8010/demo/process
curl -H "Authorization: Bearer $ASSISTANT_API_TOKEN" http://127.0.0.1:8010/demo/tickets
```

Eine Folgeantwort verwendet eine neue provider_id/message_id und `references: ["<mail-1@example.test>"]`. Anhänge werden als `{"name":"foto.jpg","content_type":"image/jpeg","data_base64":"..."}` in `attachments` übergeben. Demodaten liegen in assistant.db. Für automatische Verarbeitung zusätzlich `python -m app.worker` starten. Der Demomodus nutzt einen ausdrücklich einfachen, deterministischen Simulator. Semikolongetrennte Betreffzeilen ergeben mehrere Anliegen. Das Wort „unklar“ im Betreff erzeugt einen Prüffall. Die Demo trifft keine zuverlässigen fachlichen Entscheidungen.

## Bedienung

Alle Datenendpunkte verlangen `Authorization: Bearer <ASSISTANT_API_TOKEN>`.

| Endpunkt | Bedienung |
|---|---|
| POST /messages | Eingang speichern oder ID eines bereits gespeicherten Eingangs zurückgeben |
| GET /messages | Status, Vorschlag, erzeugte Ticket-IDs, Aktionsresultate und Fehlergrund lesen. Inhalt kann personenbezogene Daten enthalten. |
| PUT /pause | `{"paused":true}` stoppt neue Workeraktionen. Bereits laufende Aufrufe können abschließen. Eingang wird weiterhin gespeichert. |
| POST /messages/{id}/retry | Einen fehlgeschlagenen Job mit unverändertem Aktionsplan erneut starten |
| POST /messages/{id}/resolve | Einen Prüffall mit `{"plan":{"concerns":[...]}}` auflösen. Je Anliegen summary, disposition new/existing, ticket_id bei existing, draft und urgent übergeben. |
| GET /health | Authentifizierter Datenbank- und Pausenzustand |

Ein Prüffall muss von einem Mitarbeiter gelesen werden. Im Plan alle Anliegen als new oder existing zuordnen und den vollständigen Plan zurücksenden. Nach bereits versuchten Ticketaktionen ist eine Änderung des Plans gesperrt. Solche Konflikte müssen anhand der Ticket-API abgeglichen werden. Nach Übernahme eines Tickets durch einen Mitarbeiter werden Nachrichten weiterhin angehängt, Entwürfe aber unterdrückt. Die Live-Ticket-API muss diese Prüfung innerhalb ihrer Aktion implementieren.

## Docker auf dem Zielserver

1. `.env.example` nach `.env` kopieren und Token/Passwort ersetzen. Das PostgreSQL-Passwort für diese URL-Konfiguration alphanumerisch halten.
2. `docker network create hausverwaltung-intern` einmal ausführen.
3. Netz und Alias beim tatsächlichen Ticket-Service ergänzen. Siehe deploy/ticket-network.example.yaml. Private Netze erhalten.
4. Im Assistentenprojekt `docker compose config` und danach `docker compose up -d --build` ausführen.
5. API ist unter 127.0.0.1:8010 erreichbar. Externe Nutzung braucht einen entsprechend authentifizierten Reverse Proxy mit TLS.

Die Projekte starten unabhängig voneinander. Eine vorübergehend unerreichbare Ticket-API führt zu begrenzten Wiederholungen. Ein API-Neustart löscht keine Daten. Die erste Schemaanlage ist unter PostgreSQL durch eine Advisory-Lock zwischen API und Worker serialisiert. Der Postfachabruf verwendet eine Datenbank-Lease gegen parallelen Abruf.

## Live-Anbindung

`APP_MODE=live` aktivieren, sobald Ticketvertrag und Bedrock-Konfiguration geprüft sind. `TICKET_API_BASE_URL` nutzt den Netzalias und internen Port des Ticket-Containers. Die benötigten API-Fähigkeiten und die vorläufigen Pfade stehen in docs/API.md. Den Adapter an vorhandene Pfade anpassen. Ohne atomare Deduplizierung im Ticketsystem darf die automatische Wiederholung von Schreibaktionen nicht produktiv aktiviert werden.

Bedrock verwendet boto3 Converse mit Standard-AWS-Credential-Chain. Eine IAM-Rolle oder zur Laufzeit bereitgestellte AWS-Zugangsdaten verwenden. AWS_REGION und BEDROCK_MODEL_ID konfigurieren. Das Modell muss Converse, Systemnachrichten und die eingesetzte Inferenzkonfiguration unterstützen. Eine vorgeschaltete eigene Bedrock-API benötigt einen zusätzlichen Adapter. Der Code ruft derzeit Bedrock direkt auf.

Optional IMAP_HOST, IMAP_USER und IMAP_PASSWORD für SSL-IMAP setzen. Für Microsoft/Google mit ausschließlich OAuth muss der Authentifizierungsadapter erweitert werden. Die erste erfolgreiche Aktivierung merkt sich das aktuelle Postfachende und beginnt mit danach eintreffenden Nachrichten. Keine automatische historische Übernahme. Ein UIDVALIDITY-Wechsel stoppt den Abruf und verlangt manuelle Klärung. Der letzte erfolgreiche Abruf und ein Fehlerindikator erscheinen unter /health. Zu große/ungültige Nachrichten und HTML-only-Mails erscheinen als Prüffälle. Spätere Nachrichten werden weiter abgerufen. Das Original bleibt im Postfach. Nachrichten bis 25 MB werden zusätzlich als original_base64 gespeichert. HTML wird noch nicht in Text umgewandelt. Kein SMTP-Versand.

## Tests und Betriebsgrenzen

`python -m pytest -q` ausführen. SQLite wird für lokale, dateibasierte Tests verwendet. Docker/PostgreSQL und echte Anbieter werden auf der Zielumgebung separat geprüft. Interne Tests und Kundenabläufe stehen in tests/. Dieser Stand ist ein Integrationsprototyp. Termine/Wiedervorlagen im Ticketsystem, eine grafische Prüfliste, automatische externe Eskalationen und Bildauswertung sind weitere Ausbauschritte.

Die Instanz ist für genau einen Kunden und ein Postfach ausgelegt. API und Worker müssen dieselbe Datenbank verwenden. Backups müssen die vollständige PostgreSQL-Datenbank enthalten, da auch Anhänge dort gespeichert werden. Vor einer schemaändernden Folgeversion eine explizite Migration und Wiederherstellungsprobe ergänzen. Aktuell gibt es nur die initiale Schemaanlage. Ein gesundes /health bestätigt die Datenbankerreichbarkeit. Es bestätigt weder die Postfachsynchronisation noch Bedrock- oder Ticket-Erreichbarkeit.
