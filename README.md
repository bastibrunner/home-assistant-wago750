# WAGO 750 für Home Assistant

Integration für WAGO-Feldbuskoppler der Serie 750 über Modbus TCP. Sie nutzt die Bibliothek [python-750-plc](https://github.com/bastibrunner/python-750-plc) (`wg750xxx.core`).

| Modul                    | In Home Assistant                                              |
| ------------------------ | -------------------------------------------------------------- |
| Digitale Eingänge        | Binärsensor oder, in den Optionen ausgewählt, Taster-Ereignis  |
| Digitale Ausgänge        | Schalter                                                       |
| Analoge Eingänge, Zähler | Messwert mit Einheit oder, solange keiner angelegt ist, Rohwert |
| Analoge Ausgänge         | Dimmbares Licht oder, solange keines angelegt ist, Zahl        |
| DALI (750-641)           | Lampen, vorhandene Gruppen und Szenen, Ausfälle                |

**DALI ist zunächst aus.** Auch das Lesen sendet Befehle an die Lampen, und nur ein Programm darf das Modul steuern. Erst in den Optionen einschalten, wenn OpenHAB kein DALI mehr benutzt.

Entitäten werden anhand der Position ihres Moduls erkannt. Haben sich die Module geändert, startet die Integration nicht, bis das unter „Neu konfigurieren“ bestätigt ist.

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

## Taster und Licht

Die Vorlage [taster_licht.yaml](blueprints/automation/wago750/taster_licht.yaml) verbindet Taster mit einem Licht: Kurz drücken schaltet, halten dimmt, doppelt drücken ist frei belegbar. Sie funktioniert mit Dimmern, DALI-Lampen und Gruppen.

1. Den Ordner `blueprints/automation/wago750` nach `config/blueprints/automation/` kopieren.
2. In den Optionen der Integration die Eingänge als Taster auswählen.
3. Unter „Einstellungen → Automatisierungen & Szenen → Blueprints“ eine Automatisierung daraus erstellen und Taster und Licht auswählen.

Ein kurzer Druck wirkt erst nach etwa einer halben Sekunde, weil so lange auf einen zweiten Druck gewartet wird. Für Taster, die in den Optionen unter „Taster ohne Doppeldruck“ ausgewählt sind, entfällt das Warten.

Meldet ein Taster beim Loslassen ein Halten, öffnet sein Kontakt beim Drücken. Dann den Eingang in den Optionen unter „Umgekehrte Eingänge“ auswählen.

## Gruppen und Szenen

Ist DALI eingeschaltet, gibt es im Menü der Integration „Gruppe hinzufügen“ und „Szene hinzufügen“. Beide werden in den Lampen gespeichert, deshalb reagieren alle Lampen gleichzeitig. Pro DALI-Modul sind je 16 möglich.

- **Szene:** Zuerst das Licht einstellen, dann die Szene hinzufügen. Gespeichert wird die aktuelle Helligkeit.
- **Löschen:** Wird ein Eintrag gelöscht, verschwindet er auch aus den Lampen. Ist DALI dabei ausgeschaltet, bleibt er dort gespeichert.
- **Schon vorhandene** Gruppen und Szenen erscheinen mit ihrer Nummer am DALI-Modul. Sie lassen sich benutzen und umbenennen, aber nicht über das Menü ändern oder löschen.
- Kennen die Lampen einen Eintrag nicht mehr, erscheint ein Hinweis unter „Reparaturen“.

Nach jedem Hinzufügen, Umbenennen oder Löschen, auch von Messwerten und Dimmern, verbindet sich die Integration neu. Ihre Geräte sind dann kurz nicht verfügbar.

## Noch offen

- Impulse an digitalen Eingängen zählen, zum Beispiel vom Gaszähler
- Zählerstände setzen
- Aktionen: Lampe blinken lassen, neue Lampen suchen, Dimmzeit
- Test an der echten Anlage
- Version 0.3.0 der Bibliothek veröffentlichen; bis dahin funktioniert nur der Entwicklungsaufbau unten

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
