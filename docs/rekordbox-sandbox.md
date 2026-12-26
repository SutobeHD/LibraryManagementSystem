# Änderungen im echten Rekordbox prüfen, ohne die Bibliothek zu gefährden

Das Skript `scripts/rb_sandbox.py` sichert deine Rekordbox-Ordner, startet Rekordbox auf
einer Kopie und spielt danach auf Wunsch alles wieder genau so zurück, wie es war. Es läuft
nur unter Windows. Beim ersten Mal probierst du es am besten einmal ganz durch, ohne etwas zu
prüfen.

## Bevor du anfängst

- Lass dieses Fenster mit der Anleitung offen oder druck sie aus: du bist gleich offline.
- Leg dein Handy bereit. Wenn hier „an Claude schicken“ steht, mach ein Foto der Ausgabe und
  schick es vom Handy. Der PC bleibt dabei offline.
- Auf der Windows-Platte muss Platz für zwei bis drei Kopien der Rekordbox-Ordner sein. Fehlt
  Platz, sagt das Skript, wie viel.
- Plane 30 bis 60 Minuten ein. Sichern, Prüfen und Zurückspielen lesen jede Datei und können
  jeweils mehrere Minuten ohne neue Ausgabe laufen.
- Öffne ein PowerShell-Fenster im Ordner des Projekts. Alle Befehle beginnen mit:

  ```powershell
  .\.venv\Scripts\python.exe scripts\rb_sandbox.py
  ```

  Unten steht dafür kurz `rb_sandbox`.

## Reihenfolge

Jede Sitzung beginnt wieder bei Schritt 1 und bekommt eine neue Sicherung.

1. **Alles schließen und offline gehen.** Beende Rekordbox (auch das Symbol unten rechts neben
   der Uhr) und die Library-Manager-App. Schalte WLAN aus und zieh das Netzwerkkabel. Bleibt
   ein Adapter an, etwa von einem VPN oder einer virtuellen Maschine, nennt ihn das Skript:
   Schalte ihn unter „Netzwerkverbindungen“ aus. Das Skript schaltet selbst nichts um.
2. **`rb_sandbox offline-check`** sagt, ob alles aus ist.
3. **`rb_sandbox backup`** sichert und prüft jede Datei. Am Ende steht ein Zeitstempel wie
   `20261231-235959`. Schreib ihn auf, alle weiteren Befehle brauchen ihn.
4. **`rb_sandbox probe STEMPEL`** legt in einer Kopie eine leere Playlist
   `LMS SANDBOX STEMPEL` an und startet Rekordbox damit. Schau nach, ob du diese Playlist
   siehst, leg eine zweite an, schließ Rekordbox und beantworte die Frage im Fenster.
   - *Probe bestanden:* Rekordbox arbeitet auf der Kopie. Das Skript zeigt drei Zeilen, mit
     denen du Rekordbox für die eigentliche Prüfung wieder auf der Kopie startest.
   - *Probe nicht bestanden:* Rekordbox hat deine echte Bibliothek geöffnet. Mach dort nichts
     weiter, führe `restore STEMPEL` aus und lies unten „Der Weg Tausch“.
5. **Deine Prüfung.** Lass daneben in einem zweiten Fenster
   `rb_sandbox offline-check --watch STEMPEL` laufen. Es meldet sich, wenn das Netzwerk angeht.
6. **`rb_sandbox restore STEMPEL`** brauchst du nur, wenn die echte Bibliothek verändert wurde.
7. **`rb_sandbox verify STEMPEL`** vergleicht alles mit der Sicherung. Erst wenn dort
   „Gleich“ steht, darfst du wieder online gehen. Vorher könnte Rekordbox die Teständerungen in
   die Cloud hochladen.

## Der Weg „Tausch“

Er gilt, wenn die Probe nicht bestanden ist. Dann öffnet Rekordbox immer deine echte
Bibliothek, und die Sicherung schützt sie:

1. Alles schließen, offline gehen, `rb_sandbox backup`. Direkt nach der Probe und ihrem
   `restore` gilt die Sicherung von dort weiter.
2. In einem zweiten Fenster `rb_sandbox offline-check --watch STEMPEL` starten.
3. Rekordbox ganz normal öffnen und prüfen. Danach Rekordbox und die App schließen.
4. `rb_sandbox restore STEMPEL` ist hier Pflicht, danach `rb_sandbox verify STEMPEL`. Erst bei
   „Gleich“ wieder online gehen.

## Was die Meldungen bedeuten

| Meldung | Bedeutung | Was du tust |
|---|---|---|
| `ABGEBROCHEN: ...` | Das Skript hat vorher angehalten. | Tu, was im Satz dahinter steht, und starte den Befehl erneut. |
| `Der PC ist online (...)` | Der genannte Adapter ist an. | Adapter ausschalten. |
| `NICHT gleich` | Die echten Ordner weichen von der Sicherung ab. | Offline bleiben, `restore STEMPEL`. |
| `Die Sitzung zählt nicht` | Netzwerk war an, oder außerhalb der gesicherten Ordner hat sich etwas geändert. | Offline bleiben und die Ausgabe an Claude schicken. |
| Rekordbox will sich offline nicht öffnen | Ohne Internet geht die Prüfung auf diesem PC nicht. | Nicht online gehen. Rekordbox schließen, `restore STEMPEL`, dann `verify STEMPEL`. |
| `wird noch von einem Programm benutzt` | Ein Ordner ließ sich nicht tauschen, es ist alles wie vorher. | Programm oder Explorer-Fenster schließen, `restore STEMPEL` erneut. |
| `Ein Zurückspielen wurde unterbrochen` | Ein früheres `restore` lief nicht zu Ende. | `restore` mit dem genannten Stempel starten. |
| `Die Sicherung ... ist beschädigt` | Mindestens eine Datei der Sicherung hat sich geändert. Deine Rekordbox-Ordner wurden nicht angefasst. | Nichts löschen, Meldung an Claude schicken. |
| `Rekordbox benutzt eine Datenbank an einem anderen Ort` | Deine Bibliothek liegt nicht im üblichen Ordner. | Keine Prüfung starten, Meldung an Claude schicken. |
| `Verknüpfungen, die NICHT gesichert sind` | In den Ordnern liegen Verweise auf andere Orte. | Keine Prüfung starten, Meldung an Claude schicken. |

Stürzt der PC während `restore` ab oder schließt du das Fenster: Starte Rekordbox nicht. Führe
nach dem Neustart denselben Befehl noch einmal aus, er macht dort weiter.

## Wo alles liegt und was du löschen darfst

- Gesichert werden `rekordbox`, `rekordbox6` und `rekordboxAgent` aus `%APPDATA%\Pioneer`.
  Deine Musikdateien gehören nicht dazu. Ändere in der Sitzung deshalb keine Tags: Auch
  Rekordbox auf der Kopie arbeitet mit deinen echten Musikdateien.
- Sicherungen und Kopie liegen in `%LOCALAPPDATA%\MusicLibraryManager\rb-sandbox`.
- `restore` löscht den ersetzten Ordner nicht, sondern benennt ihn um, zum Beispiel in
  `rekordbox.lms-replaced-20261231-235959`.
- Das Skript löscht keine Sicherung. Wenn alles wieder läuft, kannst du alte Sicherungen
  (`real-...`), abgebrochene (`....partial`) und die umbenannten Ordner selbst löschen.
