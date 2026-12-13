# MIAB-MCP installieren

Die Referenzinstallation verwendet Mail-in-a-Box v78, Roundcube 1.6.20 und Dovecot 2.3.16. Für eine vorhandene Installation folge der [Upgrade-Anleitung](OAUTH.de.md#upgrade).

## Erstinstallation

Führe diesen Befehl in der Bash-Konsole deiner MIAB-Box aus:

~~~bash
(set -o pipefail; curl -fsSL https://github.com/HanSolo72/miab-mcp/releases/latest/download/setup.sh | sudo bash -s -- install --language de)
~~~

Die Option `--language` gilt ausschließlich für die Konsolenausgaben des Setup-Skripts bei der Installation und Deinstallation. Roundcube verwendet die Sprache, die der jeweilige Nutzer in seinen Roundcube-Einstellungen gewählt hat.

Das Skript lädt das aktuelle stabile Release von GitHub, prüft die SHA-256-Prüfsumme und aktiviert die Integration. Sind `python3-venv` und `ca-certificates` bereits installiert, überspringt es APT. Muss es Pakete nachinstallieren, wartet es bei einer APT-Sperre bis zu zwei Minuten. Falls APT dann noch belegt ist, starte denselben Befehl erneut, sobald der andere Paketvorgang fertig ist.

Die Einrichtung übernimmt den primären Hostnamen aus `/etc/mailinabox.conf`. Falls eine Abfrage erscheint, gib den Hostnamen aus deiner Mailclient-Konfiguration ein. Nach erfolgreicher Aktivierung erscheinen die öffentliche MCP-URL und die installierte Version.

1. Melde dich in Roundcube an und öffne **Einstellungen → MCP-Zugriff → MCP-Zugriff einrichten**.
2. Füge die öffentliche MCP-URL im Client hinzu. Melde dich mit dem gewünschten Postfach an und bestätige in Roundcube die freigegebenen Ordner und Tools. Standardmäßig ist `INBOX` ausgewählt.
3. Rufe im Client `list_folders` auf und prüfe, ob die freigegebenen Ordner angezeigt werden.

Die Einrichtung erzeugt die geschützte Konfiguration und den Signaturschlüssel. Siehe [Beispielkonfiguration](examples/config.example.json) und [Beschreibung der Felder](docs/architecture.md#configuration-example).

Die [OAuth-Anleitung](OAUTH.de.md) beschreibt den ersten Abruf, Widerruf, Rückbau und den Test nach einem MIAB-Update.

## Deinstallation

Führe diesen Befehl auf der MIAB-Box aus:

~~~bash
(set -o pipefail; curl -fsSL https://github.com/HanSolo72/miab-mcp/releases/latest/download/setup.sh | sudo bash -s -- uninstall --language de)
~~~

Der Einzeiler lädt nur das kleine Setup-Skript. Das Installationsarchiv und seine Prüfsumme sind für die Deinstallation überflüssig.

Der Befehl entfernt die Roundcube-Integration und die öffentlichen MCP-Routen und stoppt die MCP-Dienste. Er verschiebt Programmdateien, Konfiguration und OAuth-Datenbank in ein geschütztes Verzeichnis unter `/root/miab-mcp-backup.*`. Nach der Erfolgsmeldung erscheinen der Sicherungspfad und eine Warnung. Enthält die Sicherung Datenbank und Konfiguration, enthält sie auch den Schlüssel für die Postfachpasswörter. Schütze die Sicherung wie Zugangsdaten.

Lade Roundcube neu. Webmail bleibt erreichbar und der Menüpunkt **MCP-Zugriff** verschwindet.
