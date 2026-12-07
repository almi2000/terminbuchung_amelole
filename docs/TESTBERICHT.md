# Prüfung der ersten Implementierung

Zwei unabhängige Agenten haben Code und Kundenabläufe geprüft. Der Codeprüfer hat 11 Regressionstests ergänzt. Der simulierte Kunde hat sechs API-Abläufe getestet. Zusammen mit drei Basistests bestehen lokal 20 Tests. Ein zusätzlicher PostgreSQL-Test wird lokal mangels Server übersprungen und in GitHub Actions mit einem PostgreSQL-Service ausgeführt.

Geprüft wurden Deduplizierung bei parallelem Eingang, atomare Jobreservierung, Lease-Verlust, verlorene Antwort nach Ticketanlage, Authentifizierung, Schemafehler aus Bedrock, fremde Ticket-IDs, IMAP-Fehler, Folgeantwort mit Foto, manuelle Übernahme, mehrdeutige Zuordnung, mehrere Anliegen und Pause/Wiederaufnahme. Ein zusätzlicher echter HTTP-Smoke-Test hat den Dienst auf dem Cloud-Computer gestartet und Nachricht→Worker→Ticket geprüft.

Bei der Prüfung gefundene und behobene Fehler waren eine fehlende Ticket-ID in der Eingangsansicht, ein Claim-Rennen mit bereits erledigten Jobs und eine mögliche Verarbeitung fehlerhafter IMAP-Nachrichten vor ihrer Kennzeichnung als Prüffall. Die initiale PostgreSQL-Schemaanlage ist mit einer Advisory-Lock serialisiert.

Die lokalen Prüfungen verwenden SQLite und simulierte Ticket-/Modelladapter. Echte IMAP-, AWS-Bedrock- und Kunden-Ticketverbindungen benötigen die noch fehlenden Werte und Vertragsprüfung. Docker ist auf diesem Cloud-Computer nicht verfügbar. Der GitHub-Workflow enthält Compose-Validierung, Imagebau und den PostgreSQL-Test. Sein tatsächliches Ergebnis muss beim jeweiligen Commit geprüft werden.

Fachliche Grenzen dieser Version sind die Bedienung der Prüffälle über API, Dringlichkeitskennzeichnung ohne fertigen Benachrichtigungskanal, fehlende Termin-/Wiedervorlagenautomation, ausschließlich vorbereitete Antwortentwürfe und ein noch anzupassender Ticket-HTTP-Vertrag. Diese Punkte sind vor einer entsprechenden Kundenzusage einzuplanen.
