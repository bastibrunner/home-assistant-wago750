# WAGO 750 für Home Assistant

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/dark_logo.svg">
  <img src="images/logo.svg" alt="Haus aus vier Klemmenmodulen und die Zahl 750" height="96">
</picture>

Integration für WAGO-Feldbuskoppler der Serie 750 über Modbus TCP. Sie nutzt die Bibliothek [python-750-plc](https://github.com/bastibrunner/python-750-plc) (`wg750xxx.core`).

| Modul                    | In Home Assistant                                              |
| ------------------------ | -------------------------------------------------------------- |
| Digitale Eingänge        | Taster, Schalter, Bewegungsmelder, Tür, Fenster und andere     |
| Digitale Ausgänge        | Schalter, Licht, Steckdose, Ventilator, Ventil, je zwei ein Rollo |
| Analoge Eingänge, Zähler | Messwert mit Einheit oder, solange keiner angelegt ist, Rohwert |
| Analoge Ausgänge         | Dimmbares Licht oder, solange keines angelegt ist, Zahl        |
| DALI (750-641)           | Lampen, Gruppen, Szenen, Ausfälle, Einrichtung der Lampen       |

**DALI ist zunächst aus.** Auch das Lesen sendet Befehle an die Lampen, und nur ein Programm darf das Modul steuern. Erst in den Optionen einschalten, wenn OpenHAB kein DALI mehr benutzt.

Entitäten werden anhand der Position ihres Moduls erkannt. Haben sich die Module geändert, startet die Integration nicht, bis das unter „Neu konfigurieren“ bestätigt ist.

## Installation

Voraussetzungen: Home Assistant 2026.10 oder neuer und [HACS](https://hacs.xyz/docs/use/). Home Assistant muss den Koppler über Modbus TCP erreichen, normalerweise Port 502.

1. In HACS oben rechts im Menü „Benutzerdefinierte Repositories“ öffnen, `https://github.com/bastibrunner/home-assistant-wago750` eintragen und als Typ „Integration“ wählen.
2. „WAGO 750“ suchen, herunterladen und Home Assistant neu starten.
3. Unter „Einstellungen → Geräte & Dienste → Integration hinzufügen“ „WAGO 750“ auswählen und die Adresse des Kopplers eintragen.
4. In den Optionen der Integration einstellen, wo Taster hängen, und an den Geräten der Module den Typ der übrigen Kanäle.

Ohne HACS: den Ordner `custom_components/wago750` nach `config/custom_components/` kopieren, neu starten und mit Schritt 3 weitermachen.

Das Einrichten liest nur und schaltet nichts. Steuert ein anderes Programm wie OpenHAB dieselben Ausgänge, dort zuerst die Regeln dafür abschalten.

## Kanäle und ihre Typen

Jeder Kanal ist ein eigenes Gerät und kann einen Namen und einen Raum bekommen. Was daran angeschlossen ist, steht am Gerät des **Moduls** unter „Konfiguration“. Der Typ bestimmt, welches Gerät entsteht:

| Kanal | Typen |
| --- | --- |
| Digitaler Eingang | Schalter, Taster, Bewegungs-, Präsenz-, Rauch-, Gas- und Wassermelder, Tür, Fenster, Garagentor, Erschütterung, Sabotagekontakt, Stör- und Betriebsmeldung, Dämmerungsschalter |
| Digitaler Ausgang | Schalter, Steckdose, Licht, Ventilator, Ventil |
| Analoger Eingang | Rohwert, Temperatur, Luftfeuchtigkeit, Strom, Spannung, Leistung, Druck, Beleuchtungsstärke, Sonstiges |
| Analoger Ausgang | Zahl, dimmbares Licht |
| Zähler | Rohwert, Wasser, Gas, Energie, Sonstiges |

Kanäle mit „Nicht benutzt“ bekommen kein Gerät.

- **Neue Entität:** Gehört der neue Typ zu einer anderen Art von Entität, zum Beispiel Licht statt Schalter, wird die alte ersetzt. Automatisierungen damit müssen angepasst werden.
- **Messwerte und Dimmer:** Der Typ legt einen Eintrag auf der Seite der Integration an, wie „Messwert hinzufügen“ und „Dimmer hinzufügen“. Dort stehen die Einzelheiten. Lässt sich die Umrechnung eines Messwerts nicht erraten, ist er bis dahin unbekannt, und unter „Reparaturen“ erscheint ein Hinweis.
- **Schutz:** Ein Messwert oder Dimmer mit eigenem Namen oder eigenen Einstellungen lässt sich nicht über den Typ entfernen, nur auf der Seite der Integration.
- **Rollos** brauchen zwei Relais und werden mit „Rollo hinzufügen“ angelegt.

Am Gerät eines digitalen Eingangs stehen unter „Konfiguration“ außerdem:

- **Umgekehrt:** vertauscht an und aus, zum Beispiel für Kontakte, die beim Drücken öffnen. Tür und Fenster gelten bei „an“ als offen.
- **Doppeldruck erkennen:** nur bei Tastern. Ausgeschaltet wirkt ein kurzer Druck sofort beim Loslassen.

Taster und diese beiden Einstellungen lassen sich auch für alle Eingänge zusammen in den Optionen der Steuerung ändern. Nach jeder Änderung verbindet sie sich neu, und fahrende Rollos halten an.

## Messwerte

Mit „Messwert hinzufügen“ bekommt ein analoger Eingang oder ein Zähler Namen, Einheit und Umrechnung. Der Messwert ersetzt den Rohwert, und an der Steuerung wird nichts geändert.

| Anschluss                                   | Signal              | Angaben                                    |
| ------------------------------------------- | ------------------- | ------------------------------------------ |
| Temperaturmodul 750-451, 750-460            | fester Wert         | 0,01 oder 0,1 °C, je nach Einstellung      |
| Fühler mit 0–10 V an 750-459                | ganzer Bereich      | Werte bei 0 V und 10 V, z. B. 0 und 50 °C  |
| Stromwandler mit 4–20 mA an 750-453         | 4–20 mA             | Werte bei 4 mA und 20 mA, z. B. 0 und 80 A |
| Zähler 750-404                              | fester Wert         | Menge pro Impuls, negativ bei Rückwärtslauf |

Der Dialog zeigt den aktuellen Rohwert des Moduls, damit sich die Umrechnung prüfen lässt. Bei 4–20 mA gilt ein Wert unter 3,6 mA als Drahtbruch, der Messwert ist dann unbekannt.

## Dimmer

Mit „Dimmer hinzufügen“ wird aus einem analogen Ausgang ein Licht. Einstellbar sind je Dimmer:

- **Dunkelster und hellster Wert:** Zahlen des Moduls, 32760 entspricht 10 V. Aus ist immer 0.
- **Dimmkurve:** 1 ist gleichmäßig. Je höher die Zahl, desto feiner die Stufen bei dunklem Licht. Es ist dieselbe Formel wie in den OpenHAB-Skripten `wago_dimmerkurve*.js`, dort heißen die Werte `dimMin`, `dimMax` und `b`.

## Rollos

Mit „Rollo hinzufügen“ werden aus zwei Relais ein Rollo mit Position. Die beiden Relais sind danach nicht mehr einzeln schaltbar und nie gleichzeitig an.

- **Laufzeiten:** Sekunden von einem Ende zum anderen, getrennt für auf und ab. Ohne sie fährt das Rollo nur ganz auf und zu.
- **Sperrkontakt:** eine Tür oder ein Fenster, auch aus einer anderen Integration. Ist der Kontakt offen oder sein Zustand unbekannt, fährt das Rollo nicht herunter; auf dem Weg nach unten hält es an. Hochfahren geht immer. Automatisierungen laufen dann ohne Fehler weiter, in der App erscheint eine Meldung.
- **Stromsensor:** nur zum Anlernen, auch aus einer anderen Integration und für mehrere Rollos derselbe.

Die Position wird aus der Laufzeit berechnet, auch wenn ein anderes Programm wie OpenHAB die Relais schaltet. Nach einem Absturz während der Fahrt ist sie unbekannt. Jede vollständige Fahrt bis zum Ende stellt sie wieder her, denn das Relais bleibt dabei etwas länger an als berechnet.

Die Aktion `wago750.move_shutter` fährt auf eine Position und kann mit „Sperre ignorieren“ auch bei offener Tür herunterfahren.

### Anlernen

Der Knopf „Anlernen“ am Rollo misst die Laufzeiten. Das Rollo fährt dabei nach oben, zwei- bis viermal ab und auf und danach zurück auf seine alte Position. Das dauert einige Minuten.

- Erkannt wird, wann der Strom beim Start steigt und am Endschalter wieder fällt. Der Sensor darf also auch das ganze Haus messen. Geräte, die nur für einige Sekunden angehen, stören meistens nicht.
- Gemessen wird, bis zwei Fahrten je Richtung übereinstimmen. Eine gestörte Fahrt wird wiederholt. Gelingt es nicht, bleiben die alten Laufzeiten, und unter „Reparaturen“ steht der Grund.
- Jeder andere Befehl an das Rollo bricht das Anlernen ab.
- Analoge Eingänge der WAGO werden dabei alle 100 ms ausgewertet. Andere Sensoren dürfen langsamer sein, sollten aber alle ein bis zwei Sekunden einen Wert melden. Dann stimmt die Laufzeit auf ein bis zwei Sekunden.
- Auch der Verbrauch des ganzen Hauses in Watt geht, zum Beispiel von einer Hausbatterie. Stromwandler für große Ströme sind oft zu ungenau: Ein Rollo braucht nur etwa 0,4 A.

In den Optionen lässt sich „Rollos regelmäßig anlernen“ einschalten: etwa einmal im Monat, eines nach dem anderen, nur in einem Zeitfenster und nur, wenn die ausgewählten Personen weg sind.

## Konfiguration sichern und übertragen

Unter „Einstellungen → Geräte & Dienste → WAGO 750“ das Zahnrad der Steuerung öffnen. Dort gibt es „Konfiguration herunterladen“ und „Konfiguration hochladen“. Die YAML-Datei lässt sich von Hand bearbeiten. Alles zu einem Kanal steht an einer Stelle, bei seinem Modul:

```yaml
version: 2
modules:
  1:
    type: DI
    size: 4
    channels:
      0: {name: Taster Flur, area: Flur, type: button, inverted: true}
      1: {name: Taster Rollo, type: button, double_tap: false}
      2: {name: Fenster Bad, type: window, inverted: true}
      3: unused # Kurzform, wenn es nur den Typ gibt
  2:
    type: DO
    size: 4
    channels:
      2: {name: Licht Keller, type: light}
  3:
    type: '459'
    size: 4
    channels:
      0: {name: Temperatur Bad, type: temperature, signal: full, low: 0, high: 50}
  4:
    type: '559'
    size: 4
    channels:
      0: {name: Licht Bad, type: dimmer, minimum: 4000, maximum: 28000, curve: 30}
shutters:
- {name: Rollo Bad, area: Bad, up: '2:0', down: '2:1', up_time: 22, down_time: 22}
learning:
  enabled: false
  persons: []
  from: '10:00:00'
  to: '15:00:00'
dali:
  enabled: false
  groups: []
  scenes: []
```

- **Kanäle:** Die Nummern beginnen bei 0. Kanäle ohne besondere Angaben fehlen beim Herunterladen. Ein falscher Typ wird mit der Liste der möglichen abgelehnt. Messwerte und Dimmer brauchen einen Namen, nicht benutzte Kanäle dürfen weder Namen noch Bereich haben.
- **Rollos:** Sie brauchen zwei Kanäle und haben deshalb einen eigenen Abschnitt. Ihre Relais dürfen nicht zugleich beim Modul stehen.
- **Prüfung:** Vor dem Übernehmen zeigt der Dialog, was neu ist, geändert und gelöscht wird. Passt etwas nicht, wird nichts geändert.
- **Fehlende Angaben:** Ein Modul oder Abschnitt, der in der Datei fehlt, bleibt unverändert. So lässt sich auch ein einzelnes Modul hochladen. Fehlt ein Kanal in `channels` seines Moduls, wird er zurückgesetzt. Fehlt ein Rollo, eine Gruppe oder eine Szene im vorhandenen Abschnitt, wird sie gelöscht; ein leerer Abschnitt (`shutters: []`) löscht alle.
- **Namen:** Es sind dieselben wie beim Umbenennen des Geräts in Home Assistant. Neue Entitäten bekommen eine passende ID, vorhandene behalten ihre.
- **Bereiche:** `area` ordnet einen Kanal, ein Rollo, eine Gruppe oder eine Szene einem Bereich in Home Assistant zu, gesucht nach Name oder Alias. Gibt es den Bereich noch nicht, wird er angelegt; der Dialog zeigt das vorher. Ohne `area` bleibt die Zuordnung, wie sie ist, `area: null` entfernt sie.
- **Wiedererkennen:** Einträge werden an ihrem Kanal erkannt, Messwerte, Dimmer und Rollos sonst am Namen. Entitäten, Verlauf und Automatisierungen bleiben dabei erhalten.
- **Andere Steuerung:** Die Module in der Datei müssen an denselben Positionen stecken. Adresse und Port stehen nur zur Information in der Datei. Nach einer Neuinstallation zuerst die Steuerung hinzufügen, dann die Datei hochladen.
- **DALI:** Was zu Gruppen und Szenen gehört, wird nur bei eingeschaltetem DALI gesichert und in die Lampen geschrieben. War DALI beim Hochladen aus, die Datei danach noch einmal hochladen. Einschalten muss man DALI im Dialog ausdrücklich.
- **Alte Dateien** mit `version: 1` werden nicht mehr angenommen. Die Konfiguration dann neu herunterladen.

Nicht enthalten sind Entitäts-IDs, Namen und Bereiche von DALI-Lampen und Modulen, geänderte Namen einzelner Entitäten, Automatisierungen, Positionen der Rollos sowie die übrigen Einstellungen der DALI-Lampen wie Grenzwerte und Dimmzeit. Bis auf die Lampeneinstellungen sichert das alles ein Backup von Home Assistant.

## Vorlagen für Automatisierungen

| Vorlage | Zweck |
| --- | --- |
| [taster_licht.yaml](blueprints/automation/wago750/taster_licht.yaml) | Kurz schaltet, halten dimmt, doppelt gibt volle Helligkeit |
| [taster_licht_timer.yaml](blueprints/automation/wago750/taster_licht_timer.yaml) | Kurz schaltet für eine bestimmte Zeit an, doppelt dauerhaft, lang aus |
| [bewegung_licht.yaml](blueprints/automation/wago750/bewegung_licht.yaml) | Bewegung schaltet für eine bestimmte Zeit an, nachts gedimmt |
| [taster_rollo.yaml](blueprints/automation/wago750/taster_rollo.yaml) | Ein Druck fährt, der nächste hält an, der übernächste kehrt um |

1. HACS bringt die Vorlagen nicht mit. Unter „Einstellungen → Automatisierungen & Szenen → Blueprints → Blueprint importieren“ die Adresse der Datei auf GitHub eintragen, zum Beispiel `https://github.com/bastibrunner/home-assistant-wago750/blob/main/blueprints/automation/wago750/taster_licht.yaml`.
2. In den Optionen der Integration die Eingänge als Taster auswählen.
3. Unter „Einstellungen → Automatisierungen & Szenen → Blueprints“ eine Automatisierung daraus erstellen.

Einige Vorlagen brauchen Helfer:

- **Timer**, je Licht einer. Schalten Bewegungsmelder und Taster dasselbe Licht, wählen beide denselben Timer.
- **Schalter als Merker für die Dimmrichtung**, je Licht einer. Nur damit wechselt die Richtung bei jedem Halten. Ohne ihn wird es über 75 % immer zuerst dunkler, sonst heller.
- **Schalter für den Nachtmodus**, einer für alle.

„Helligkeit beim Einschalten“ nimmt normalerweise die letzte Helligkeit. Mit Nachtmodus kann das am Morgen noch die gedimmte sein; dann dort einen festen Wert eintragen.

Ein kurzer Druck wirkt erst nach etwa einer halben Sekunde, weil so lange auf einen zweiten Druck gewartet wird. Für Taster, die in den Optionen unter „Taster ohne Doppeldruck“ ausgewählt sind, entfällt das Warten. Das passt gut für Rollos.

Meldet ein Taster beim Loslassen ein Halten, öffnet sein Kontakt beim Drücken. Dann den Eingang in den Optionen unter „Umgekehrte Eingänge“ auswählen.

## Gruppen und Szenen

Ist DALI eingeschaltet, gibt es im Menü der Integration „Gruppe hinzufügen“ und „Szene hinzufügen“. Beide werden in den Lampen gespeichert, deshalb reagieren alle Lampen gleichzeitig. Pro DALI-Modul sind je 16 möglich.

- **Szene:** Zuerst das Licht einstellen, dann die Szene hinzufügen. Gespeichert wird die aktuelle Helligkeit.
- **Löschen:** Wird ein Eintrag gelöscht, verschwindet er auch aus den Lampen. Ist DALI dabei ausgeschaltet, bleibt er dort gespeichert.
- **Schon vorhandene** Gruppen und Szenen erscheinen mit ihrer Nummer am DALI-Modul. Sie lassen sich benutzen und umbenennen, aber nicht über das Menü ändern oder löschen.
- Kennen die Lampen einen Eintrag nicht mehr, erscheint ein Hinweis unter „Reparaturen“.

Nach jedem Hinzufügen, Umbenennen oder Löschen, auch von Messwerten, Dimmern und Rollos, verbindet sich die Integration neu. Ihre Geräte sind dann kurz nicht verfügbar, und fahrende Rollos halten an.

## DALI-Lampen einrichten

An den Geräten gibt es:

- **Lampe:** „Identifizieren“ lässt sie blinken, „Dimmzeit“ stellt ein, wie lange sie für eine neue Helligkeit braucht.
- **DALI-Modul:** „Lampen suchen“ findet Lampen, die schon eine Nummer haben. „Neue Lampen anlernen“ gibt Lampen ohne Nummer eine freie.

Alles Weitere sind Aktionen, zu finden unter „Einstellungen → Entwicklerwerkzeuge → Aktionen“:

| Aktion                                             | Wirkung                                                                          |
| -------------------------------------------------- | -------------------------------------------------------------------------------- |
| `wago750.blink`                                    | Lampe oder Gruppe blinken lassen                                                 |
| `wago750.get_lamp_info`                            | Einstellungen, Zustand und Gerätedaten lesen                                     |
| `wago750.set_lamp_settings`                        | Grenzwerte, Dimmzeit, Helligkeit nach Stromausfall und bei gestörtem DALI-Bus    |
| `wago750.find_lamps`, `wago750.assign_new_lamps`   | wie die Knöpfe am DALI-Modul, nennen aber die neuen Nummern                      |
| `wago750.change_number`                            | Lampe bekommt eine andere Nummer; Name, Raum, Gruppen und Szenen bleiben         |
| `wago750.reset_lamp`                               | ⚠️ löscht Einstellungen, Gruppen und Szenen der Lampe                            |
| `wago750.separate_lamps`                           | ⚠️ neue Nummern für Lampen, die sich eine teilen                                 |
| `wago750.reassign_all_lamps`                       | ⚠️ neue Nummern für alle; Namen und Räume gehören danach zu anderen Lampen       |
| `wago750.delete_number`, `wago750.delete_all_numbers` | ⚠️ Lampen sind erst nach dem Anlernen wieder einzeln schaltbar                |

Die mit ⚠️ markierten verlangen eine Bestätigung. Einstellungen und Nummern ändern dürfen nur Administratoren. Während eine Lampe blinkt oder Nummern vergeben werden, reagiert kein anderes DALI-Licht.

## Noch offen

- Impulse an digitalen Eingängen zählen, zum Beispiel vom Gaszähler
- Zählerstände setzen
- Test an der echten Anlage: Ein Rollo wurde gefahren, das Anlernen in der jetzigen Fassung noch nicht

## Entwicklung

Die Bibliothek wird in `../python-wago750` erwartet, sonst `WAGO750_LIBRARY` setzen.

```bash
uv venv --python 3.14
uv pip install pytest-homeassistant-custom-component ruff
uv pip install -c .venv/lib/python3.14/site-packages/homeassistant/package_constraints.txt habluetooth bluetooth-adapters pymodbus pydantic numpy
uv pip install -e ../python-wago750
.venv/bin/python -m pytest
```

Home Assistant mit der Integration starten (`config/custom_components/wago750` muss auf `custom_components/wago750` zeigen):

```bash
.venv/bin/hass -c config --skip-pip-packages python-750-plc
```

## Lizenz

[MIT](LICENSE)

Das Logo ist ein eigener Entwurf. Dies ist ein privates Projekt ohne Verbindung zur WAGO GmbH & Co. KG; WAGO ist eine Marke dieses Unternehmens.
