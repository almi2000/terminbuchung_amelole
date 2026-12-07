# Vorläufiger Vertrag zur Ticketintegration

Die tatsächlichen API-Adressen und Verträge liegen noch nicht vor. TicketHTTP in app/adapters.py implementiert folgenden anzupassenden Vertrag. Alle Aufrufe erfolgen mit Bearer-Token für genau eine Kundeninstanz. Die Ticket-API muss Berechtigungen und Kundenabgrenzung erzwingen.

- GET tickets?sender=...&subject=...&limit=20 liefert `{"tickets":[{"id":"...","summary":"..."}]}`.
- GET tickets/{id} liefert mindestens id und summary. Fehlende/fremde Tickets müssen abgewiesen werden.
- POST assistant-actions erhält Header Idempotency-Key und `{"message":<Incoming>,"concern":<Concern>}`. Die Modelle stehen in app/models.py. Bei disposition=new ein Ticket anlegen. Bei existing dem referenzierten Ticket zuordnen. Nachricht und Anhänge speichern und den Entwurf hinzufügen. urgent intern sichtbar markieren. Prüfe manuelle Übernahme innerhalb derselben Transaktion und unterdrücke dann den Entwurf. Keine E-Mail versenden und keinen Auftrag an Dritte erteilen.
- Die Antwort lautet `{"ticket_id":"...","draft_suppressed":false}`. Ergebnis und Schlüssel müssen atomar mit sämtlichen Änderungen gespeichert werden. Derselbe Schlüssel mit identischem Inhalt gibt dasselbe Ergebnis zurück. Gleicher Schlüssel mit abweichendem Inhalt muss 409 liefern. Der Eintrag muss mindestens über den gesamten Wiederholungs-/Wiederherstellungszeitraum erhalten bleiben.
- 409 und 422 führen zum Prüfzustand. 429, 5xx und Transportfehler werden begrenzt wiederholt. Vor Live-Betrieb differenzierte dauerhafte Fehlerbehandlung an den echten Vertrag anpassen.

Der atomare Endpunkt ist eine Integrationsentscheidung dieses Prototyps. Wenn deine API separate Endpunkte hat, implementiere stattdessen je Teilschritt einen persistierten Aktionsschlüssel und Abgleich. Prüfe den Vertrag gegen die echte Datenbank, insbesondere einen Verbindungsabbruch unmittelbar nach einem erfolgreichen Commit.
