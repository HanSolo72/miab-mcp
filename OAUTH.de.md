# MIAB-MCP 1.0.1 aktualisieren und testen

Die Anleitung gilt für MIAB v78 mit Roundcube 1.6.20 und Dovecot 2.3.16. Für eine Erstinstallation nutze die [Installationsanleitung](INSTALL.de.md).

<a id="upgrade"></a>

## Auf 1.0.1 aktualisieren

Sichere vor dem Upgrade die aktuelle Programminstallation, Konfiguration und OAuth-Datenbank. Die [Hinweise zur Sicherung](docs/architecture.md#stored-data-and-credentials) beschreiben, welche Dateien zusammengehören.

Lege `miab-mcp-1.0.1.tar.gz` und die zugehörige `.sha256`-Datei in `/root` auf der MIAB-Box ab. Führe diesen Block in der SSH-Konsole als `root` aus.

~~~bash
mkdir -p -m 700 /root/miab-mcp-upload &&
cd /root &&
sed 's/\r$//' miab-mcp-1.0.1.tar.gz.sha256 | sha256sum -c - &&
cd /root/miab-mcp-upload &&
tar -xzf /root/miab-mcp-1.0.1.tar.gz &&
cd miab-mcp-1.0.1 &&
systemctl stop miab-mcp-oauth.service miab-mcp.service &&
bash install.sh &&
bash /opt/miab-mcp/roundcube.sh enable &&
bash /opt/miab-mcp/oauth.sh enable
~~~

Die Installation meldet `Installed MIAB-MCP v1.0.1.`. Nach erfolgreicher HTTPS-Aktivierung erscheinen `HTTPS check passed for MCP and both OAuth metadata routes.` und `MCP URL:`. Die öffentliche URL bleibt dieselbe. Das Upgrade übernimmt die bisherigen Postfach-IDs, OAuth-Verbindungen, Ordnerfreigaben, Widerrufe und Verlaufseinträge. Vorhandene Verbindungen behalten ihre Tool-Freigaben.

Ab 1.0.1 löscht der Dienst das gespeicherte Postfachpasswort, sobald die letzte aktive Verbindung widerrufen wird oder abläuft. Eingerichtete Postfächer ohne genehmigten Client haben eine Frist von 24 Stunden. Für bestehende Postfächer ohne erfasste Freigabe beginnt die Frist bei der Migration. Meldet Roundcube einen abgelaufenen Zugang, richte den Postfachzugriff erneut ein und genehmige dann eine neue Verbindung.

### Alte Klartextkonten entfernen

Wenn das Journal alte `accounts` in `config.json` meldet, führe diesen Befehl als `root` auf der aktualisierten Installation mit ihrer bestehenden OAuth-Datenbank aus.

~~~bash
cd /opt/miab-mcp &&
.venv/bin/python -m miab_mcp.configure scrub-legacy-accounts
~~~

Der Befehl prüft die Zugangsdaten fehlender Konten über IMAPS, importiert diese in die verschlüsselte Datenbank und entfernt anschließend `accounts` atomar aus `config.json`. Die übrigen Einstellungen, der Eigentümer und die Dateirechte bleiben erhalten. Vorhandene Datenbankeinträge haben Vorrang, auch bei deaktiviertem Postfachzugriff. Der Befehl kann wiederholt werden. Frühere Sicherungen können weiterhin Klartextpasswörter enthalten.

Bei der Migration ordnet `token_digest` alten dateibasierten Konten ihre Ordnerfreigaben und ihren Widerrufsstatus aus `grants.db` zu. Die OAuth-Token liegen in einem separaten Speicher.

## Sprache und installierte Version prüfen

1. Stelle Roundcube unter **Einstellungen → Benutzeroberfläche → Sprache** auf Georgisch und speichere. Öffne **Einstellungen → MCP-Zugriff**. Der Menüpunkt sollte `MCP წვდომა` lauten. Auf der Seite steht über den Verbindungen `MIAB-MCP v1.0.1`.
2. Wiederhole den Wechsel mit Französisch und Deutsch. Prüfe `Accès MCP` und `MCP-Zugriff`.
3. Wechsle auf Russisch. Prüfe den Menüpunkt `Доступ MCP` sowie die kyrillischen Tool-Bezeichnungen und Schaltertexte. Spanisch und Italienisch stehen ebenfalls zur Verfügung.

Die öffentliche OAuth-Zwischenseite und die Antworten an einen MCP-Client verwenden dessen HTTP-Sprachpräferenz. [Sprachauswahl](docs/i18n.md)

## Direkten Versand mit zwei eigenen Testpostfächern prüfen

1. Melde dich im sendenden Testpostfach B an. Prüfe unter **Einstellungen → Spezialordner → Gesendet** den Zielordner und öffne danach **Einstellungen → MCP-Zugriff**, um ihn zu synchronisieren. Bei einer Ordnerauswahl müssen **Gesendet** und für Antworten der Ordner mit der Originalmail freigegeben sein.
2. Aktiviere **E-Mails versenden** für den gewünschten Connector. Falls er die Tool-Liste zwischenspeichert, lade sie neu. Bei alten Verbindungen ohne bearbeitbare Rechte ist einmalig eine neue OAuth-Zustimmung nötig.
3. Bitte den Client um eine Vorschau für eine neue Testmail an dein anderes Testpostfach. Er soll bis zu deiner Bestätigung warten. Prüfe Absender, Empfänger, Betreff und Text. Bestätige anschließend ausdrücklich den Versand der angezeigten Nachricht.
4. Prüfe `status: accepted` und `sent_copy: saved`. Öffne die Nachricht im Empfängerpostfach und die Kopie in **Gesendet** beim Absender.
5. Leite den Test für eine Antwort auf eine vorhandene Nachricht zwischen den beiden Postfächern ein. Prüfe Empfänger und Antwortzitat in der Vorschau. Bestätige und kontrolliere nach Empfang den Gesprächsbezug sowie die Kopie in **Gesendet**.
6. Schalte **E-Mails versenden** aus und prüfe, dass Versandvorschauen und Versandaufrufe der Verbindung abgewiesen werden.

Eine Vorschau gilt fünf Minuten und löst höchstens einen SMTP-Versuch aus. Bei `uncertain` prüfe zunächst den Empfang. Bei `accepted` mit `sent_copy: failed` hat SMTP die Mail angenommen. Prüfe die Kopie getrennt vom Versand. [Tool-Referenz](docs/mcp-tools.md)

Die lokalen Tests prüfen Freigabe und Trennung der Postfächer, parallele und wiederholte Aufrufe, Ablehnungen, einen unklaren Ausgang und den Fehler bei der Kopie. Auf der Zielbox wurde Port 587 mit STARTTLS, gültigem Zertifikat und angebotenem SMTP AUTH von außen geprüft. Der Praxistest bestätigte den Empfang der Testmail und der Antwort, beide Kopien in **Gesendet**, die Verknüpfung über die Kopfzeilen und `tool_not_allowed` nach Entzug der Versandberechtigung. [MIAB-v78-Postfix-Setup](https://github.com/mail-in-a-box/mailinabox/blob/v78/setup/mail-postfix.sh#L75-L103)

## Den Roundcube-Entwurfsordner übernehmen

Wenn das Postfach seinen Entwurfsordner bereits synchronisiert hat, kannst du nach dem Upgrade direkt erneut einen Entwurf anlegen. Der Dienst kann auch einen bereits im IMAP-Format gespeicherten Ordnernamen auflösen. Für die erste Synchronisierung öffne mit deinem Postfach **Einstellungen → MCP-Zugriff**. Das Plugin übernimmt den Ordner aus **Einstellungen → Spezialordner → Entwürfe**. Dabei werden auch Ordnernamen mit Umlauten korrekt übernommen. Künftige Änderungen dort werden beim Speichern synchronisiert. Die bestehende OAuth-Verbindung bleibt nutzbar. Nutzt sie eine Ordnerauswahl, gib ihr den eingestellten Ordner frei.

Bis zur ersten Synchronisierung verwendet der Dienst die bisherige IMAP-Ordnererkennung. Danach meldet das Tool einen Fehler, wenn der gewählte Ordner fehlt, kein eigener Ordner ist oder die Verbindung ihn nicht nutzen darf. Bereits vorhandene Entwürfe bleiben in ihrem bisherigen Ordner.

## Neue Mails, Antworten und Weiterleitungen als Entwurf prüfen

1. Melde dich mit Testpostfach B bei Roundcube an. Öffne **Einstellungen → MCP-Zugriff → Tools für diese Verbindung ändern** und schalte **Entwürfe erstellen** ein. Bestätige und speichere. Gib bei ausgewählten Ordnern auch **Entwürfe** und den Ordner der Testmail frei. Bei Verbindungen mit bearbeitbaren Tool-Rechten reicht der Schalter. Lade bei Bedarf die Tool-Liste des Clients neu.
2. Bitte Grok oder ChatGPT: „Speichere eine Mail mit dem Betreff MCP-Entwurf und dem Text Dies ist ein Test als Entwurf.“ Öffne sie unter **Entwürfe** in Roundcube. Prüfe Betreff und Text. Empfänger kannst du beim Erstellen angeben oder später in Roundcube ergänzen.
3. Bitte den Client, eine Antwort auf eine vorhandene Testmail als Entwurf zu speichern. Prüfe Empfänger, Betreff und das Klartextzitat unter der Antwort. Speichere zum Vergleich eine zweite Antwort ausdrücklich **ohne Zitat** (`quote_original=false`). Die Antwort übernimmt `Reply-To` oder `From` und verknüpft sich über `In-Reply-To` und `References` mit der Originalnachricht.
4. Bitte den Client, eine Testmail mit PDF als normale Weiterleitung zu entwerfen. Prüfe, dass der Originaltext unter deinem Begleittext steht und die PDF direkt am Entwurf hängt. HTML-Text wird als Klartext eingefügt.
5. Bitte den Client, dieselbe Nachricht ausdrücklich **als Anlage** weiterzuleiten und als Entwurf zu speichern. Dafür übergibt er `forward_format="attachment"`. In diesem Entwurf hängt die vollständige Originalmail samt Kopfzeilen und Anhängen als `forwarded-message.eml`.
6. Prüfe, dass durch die Aufrufe keine Nachricht in **Gesendet** hinzugekommen ist. Schalte **Entwürfe erstellen** aus und prüfe, ob ein weiterer Aufruf abgewiesen wird.

`create_draft` legt bearbeitbare Nur-Text-Entwürfe per IMAP ab. Der Dienst verwendet den synchronisierten Roundcube-Entwurfsordner. Antworten und Weiterleitungen brauchen eine gültige Referenz auf eine Mail in einem freigegebenen Ordner. Weiterleitungen unterstützen Originalnachrichten bis zu 2 MB. Falls IMAP das Speichern nicht bestätigt, prüfe **Entwürfe** vor einem erneuten Aufruf.

## Neue Ordner in Grok und Roundcube prüfen

1. Bitte Grok im Testpostfach, den Ordner `MCP-Test` anzulegen, ohne einen Elternordner vorzugeben. Er sollte unter **Posteingang** erscheinen. Lade die Roundcube-Mailansicht bei Bedarf neu.
2. Bitte Grok, einen zweiten Ordner ausdrücklich auf der obersten Ebene anzulegen. Das Tool verwendet dafür `parent=""`. Für einen anderen Elternordner gib seinen tatsächlichen IMAP-Namen aus `list_folders` an.
3. Prüfe unter **Einstellungen → Ordner**, dass der Abonnementschalter für beide Ordner eingeschaltet ist. Bereits vorhandene Ordner kannst du dort manuell abonnieren.

Für den Standard muss der Posteingang freigegeben sein. Die oberste Ebene ist nur bei **Alle eigenen Ordner, auch neue** verfügbar. Bei einer Auswahlfreigabe musst du den neuen Ordner weiterhin ausdrücklich für den Connector freigeben. Liefert das Tool `subscribed: false`, ist der Ordner angelegt und du kannst das Abonnement in Roundcube einschalten.

## Tool-Rechte und erneute OAuth-Anmeldung prüfen

Mit **Anzeigename ändern** neben einer aktiven Verbindung kannst du ihr einen eigenen Namen geben, etwa **Grok privat**. Roundcube zeigt den registrierten OAuth-Clientnamen darunter an. Lass das Feld beim Speichern leer, um zum registrierten Namen zurückzukehren. Der Anzeigename gilt für diese Verbindung und bleibt beim ausdrücklichen Ersetzen der Verbindung erhalten.

1. Starte in Grok die erneute Anmeldung des vorhandenen Konnektors für Postfach B. Wähle auf der Roundcube-Zustimmungsseite unter **Bestehende Verbindung ersetzen** den gewünschten Eintrag anhand von Registrierungszeit und letzter Nutzung. Bestätige die angezeigte Ordner- und Tool-Auswahl. Prüfe, dass die Anzahl der Verbindungen gleich bleibt und der Konnektor wieder eine Testmail lesen kann.
2. Öffne in Roundcube **Einstellungen → MCP-Zugriff → Tools für diese Verbindung ändern**. Aktiviere **Lesestatus ändern**, bestätige und speichere. Lass Grok seine Tools neu laden, falls es die Tool-Liste zwischenspeichert. Prüfe `set_read_status` an einer Testmail.
3. Schalte **Lesestatus ändern** wieder aus und speichere. Der nächste Aufruf dieses Tools wird abgewiesen. Die weiterhin freigegebenen Lese-Tools funktionieren mit derselben Verbindung.

Roundcube bietet einen bestehenden Eintrag zum Ersetzen an, wenn er aktiv ist, zum selben Postfach gehört und Clientname sowie registrierte Rücksprungadresse übereinstimmen. **Neue Verbindung anlegen** bleibt verfügbar. Gleichnamige Einträge bleiben einzeln bestehen, bis du sie ausdrücklich ersetzt oder widerrufst.

Lokal geprüft sind Tool-Änderungen mit demselben Token, der Ersatz bei unterschiedlichen Client-IDs sowie die Sperre alter Zugriffs- und Refresh-Tokens. Das erneute Anmelden und Aktualisieren der Tool-Liste in Grok auf deiner MIAB-Box sind der Praxistest.

## Mit einem dritten Testpostfach prüfen

1. Melde dich mit einem dritten vorhandenen MIAB-Postfach in Roundcube an. Wähle **Einstellungen → MCP-Zugriff → MCP-Zugriff einrichten** und bestätige. Gib bei **Ordner für neue Verbindungen** den Posteingang und mindestens einen weiteren eigenen Ordner frei.
2. Füge die öffentliche URL als MCP-Connector in Grok oder ChatGPT hinzu. Melde dich bei der Zustimmung mit dem dritten Postfach an. Aktiviere neben den Lese-Tools ausdrücklich **Lesestatus ändern** und **Ordner erstellen**. Du kannst diese Rechte auch später mit den Tool-Schaltern einschalten.
3. Lege in beiden freigegebenen Ordnern Testmails ab, deren **Nachrichtentext** denselben Begriff mit Umlaut enthält, etwa „Überweisung“. Verwende nach Möglichkeit eine Textmail und eine HTML- oder Multipart-Mail. Lege eine weitere Mail mit dem Begriff in einen ausgeklammerten Ordner. Lass den Client über `search_messages` mit `body="Überweisung"` und ohne Ordnerangabe suchen. Prüfe Treffer, Ordner und unveränderten Lesestatus. Der ausgeklammerte Ordner darf keine Treffer liefern.
4. Lass über `set_read_status` eine gefundene Mail als gelesen und danach wieder als ungelesen markieren. Prüfe beide Zustände in Roundcube.
5. Lass `create_folder` mit `name="MCP-Test"` und einem vorhandenen freigegebenen `parent` aufrufen. Kontrolliere den zurückgegebenen Ordnernamen unter **Einstellungen → Ordner**. Im Modus „Ausgewählte eigene Ordner“ musst du den neuen Ordner anschließend ausdrücklich freigeben, wenn der Connector darauf zugreifen soll.
6. Melde dich aus Roundcube ab und wiederhole einen MCP-Abruf. Prüfe außerdem, dass eine bestehende OAuth-Verbindung eines älteren Testpostfachs weiterhin funktioniert. Deaktiviere danach bei Bedarf den MCP-Zugriff des dritten Postfachs und prüfe, ob dessen alte Verbindung abgewiesen wird.

`body` verwendet die native IMAP-Suche von Dovecot. Welche Texte in HTML- und Multipart-Mails gefunden werden und wie schnell die Suche läuft, hängt von der Dovecot-Konfiguration auf der Box ab. Die Textextraktion aus einzelnen Anhängen bleibt über `read_attachment` verfügbar. Die Suchlaufzeit steht als `duration_ms` im Dienstjournal.

~~~bash
journalctl -u miab-mcp-oauth.service --since '15 minutes ago' --no-pager | grep 'tool=search_messages'
~~~

Lokal geprüft sind die Einrichtung eines dritten simulierten Postfachs, Upgrade der Kontozuordnung, Passwortaktualisierung und Widerruf, UTF-8-Suchfilter und Pagination, Lesen/Ungelesen sowie Haupt- und Unterordner. Der Live-Test mit Dovecot 2.3.16 und die Messung der Suchlaufzeit auf der Box stehen aus.

## IMAP-Zugang und Passwortwechsel

Roundcube übergibt den IMAP-Zugang aus der bestehenden Sitzung nach Bestätigung über seine lokale Verwaltungsschnittstelle. Der MCP-Dienst prüft ihn gegen den konfigurierten MIAB-Host über IMAPS. Er speichert die Zugangsdaten verschlüsselt in `/var/lib/miab-mcp/oauth.db` und verwendet einen separat abgeleiteten Schlüssel aus der geschützten Konfiguration `/etc/miab-mcp/config.json`. Der Dienst authentifiziert sich bei IMAP mit dem jeweiligen Konto und braucht die Roundcube-Sitzung nach der Einrichtung nicht mehr.

Nach einem Passwortwechsel melde dich mit dem neuen Passwort in Roundcube an und wähle **IMAP-Zugang aktualisieren**. Die bestehenden OAuth-Verbindungen können danach weiterarbeiten. **MCP-Zugriff deaktivieren** entfernt den aktiven Zugang aus der Datenbank und widerruft alle Verbindungen des Postfachs.

## MIAB-Update und Rückbau

Wenn der Menüpunkt oder die HTTPS-Route nach einem MIAB-Update fehlt, führe folgende Befehle aus und teste eine bestehende Verbindung.

~~~bash
bash /opt/miab-mcp/roundcube.sh enable &&
bash /opt/miab-mcp/oauth.sh enable
~~~

### Integration abschalten und Rückbau prüfen

Sichere eine konsistente Kopie der OAuth-Datenbank zusammen mit der Konfiguration, aus der der Schlüssel abgeleitet wird. Die [Architekturdokumentation](docs/architecture.md#stored-data-and-credentials) nennt die zugehörigen Dateien.

Führe diese Befehle als `root` aus. Sie entfernen die öffentlichen Routen und die Roundcube-Integration und stoppen anschließend den lokalen Verwaltungsdienst.

~~~bash
bash /opt/miab-mcp/oauth.sh disable &&
bash /opt/miab-mcp/roundcube.sh disable &&
systemctl disable --now miab-mcp.service
~~~

Die lokalen Ports 18765 und 18766 sollen geschlossen sein. Der öffentliche MCP-Endpunkt und beide OAuth-Metadatenrouten sollen HTTP 404 liefern. Lade Roundcube neu und prüfe, ob Webmail funktioniert und **MCP-Zugriff** aus den Einstellungen verschwunden ist. Die installierten Dateien, OAuth-Daten und E-Mails bleiben erhalten. Entwürfe lassen sich weiter in Roundcube bearbeiten.

Um eine abgeschaltete Installation wieder zu aktivieren, führe `roundcube.sh enable` und `oauth.sh enable` aus `/opt/miab-mcp` aus. Nach einem fehlgeschlagenen Upgrade stoppe beide MCP-Dienste und stelle Programmdateien, Konfiguration und OAuth-Datenbank aus derselben Sicherung vor dem Upgrade wieder her. Führe erst dann die Aktivierungsbefehle aus und prüfe eine bestehende Verbindung.
