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
- Die Library-Manager-App musst du aus diesem Projektordner schon einmal mit Internet gestartet
  haben. Der erste Start lädt Teile nach, das geht offline nicht.

### Ein PowerShell-Fenster öffnen

1. Öffne im Explorer den Projektordner. Das ist der Ordner, in dem `package.json` und die
   Ordner `scripts` und `.venv` liegen (`.venv` kann ausgeblendet sein).
2. Klick oben in die Adressleiste, tipp `powershell` und drück Enter. Es öffnet sich ein
   Fenster, das schon im richtigen Ordner steht.
3. Kopier die Zeilen aus dieser Anleitung einzeln hinein (Rechtsklick fügt ein) und drück Enter.

`$stempel` steht in den Zeilen für den Zeitstempel deiner Sicherung. Du gibst ihn in jedem
neuen Fenster einmal ein, mit deinen eigenen Zahlen:

```powershell
$stempel = "20261231-235959"
```

Nennt das Skript einen kurzen Befehl wie `restore 20261231-235959`, ist die ganze Zeile aus
dem passenden Schritt unten gemeint.

### Ein Programm im Task-Manager beenden

Rekordbox lässt manchmal Helfer laufen, vor allem `rekordboxAgent`. Meldet das Skript „Es
laufen noch Programme“ oder „Es laufen noch Helfer“: Drück Strg + Umschalt + Esc, öffne
„Details“, klick das genannte Programm an und wähl „Task beenden“. Mach das nur mit
Programmen, die das Skript nennt, und erst wenn Rekordbox und die App normal geschlossen sind.

## Reihenfolge

Jede Sitzung beginnt wieder bei Schritt 1 und bekommt eine neue Sicherung.

1. **Alles schließen und offline gehen.** Beende Rekordbox (auch das Symbol unten rechts neben
   der Uhr) und die Library-Manager-App. Schalte WLAN aus und zieh das Netzwerkkabel. Bleibt
   ein Adapter an, etwa von einem VPN oder einer virtuellen Maschine, nennt ihn das Skript:
   Schalte ihn unter „Netzwerkverbindungen“ aus. Das Skript schaltet selbst nichts um.
2. **Nachsehen, ob alles aus ist.**

   ```powershell
   .\.venv\Scripts\python.exe scripts\rb_sandbox.py offline-check
   ```

3. **Sichern.** Das kopiert und prüft jede Datei.

   ```powershell
   .\.venv\Scripts\python.exe scripts\rb_sandbox.py backup
   ```

   Am Ende steht ein Zeitstempel wie `20261231-235959`. Schreib ihn auf und gib die Zeile
   `$stempel = "..."` von oben mit deinen Zahlen ein.
4. **Probe: Arbeitet Rekordbox auf der Kopie?**

   ```powershell
   .\.venv\Scripts\python.exe scripts\rb_sandbox.py probe $stempel
   ```

   Das Skript legt in einer Kopie eine leere Playlist `LMS SANDBOX ...` mit deinem Zeitstempel
   an und startet Rekordbox. Halte diese Reihenfolge ein:

   1. Klick in Rekordbox noch nichts an. Schau nur, ob links diese Playlist steht.
   2. Beantworte zuerst die Frage im PowerShell-Fenster mit `j` oder `n`.
   3. Nach `j`: Leg in Rekordbox eine neue leere Playlist an und schließ Rekordbox.
      Nach `n`: Das ist deine echte Bibliothek. Ändere nichts und schließ Rekordbox.

   Danach steht das Ergebnis da:

   - *Probe bestanden:* Rekordbox arbeitet auf der Kopie. Weiter mit Schritt 5.
   - *Probe nicht bestanden:* Mach nichts weiter in Rekordbox. Führ Schritt 6 aus und lies
     unten „Der Weg Tausch“.
5. **Deine Prüfung.** Du brauchst zwei weitere PowerShell-Fenster.
   - *Zweites Fenster, der Netzwerk-Wächter:* Gib `$stempel = "..."` ein und dann die Zeile
     unten. Er meldet sich, wenn das Netzwerk angeht. Lass ihn laufen, solange du prüfst.

     ```powershell
     .\.venv\Scripts\python.exe scripts\rb_sandbox.py offline-check --watch $stempel
     ```

   - *Drittes Fenster, Rekordbox und die App:* Gib hier die Zeilen ein, die das Skript nach der
     bestandenen Probe zeigt: zuerst die drei mit `$env:`, dann die für die App und die für
     Rekordbox. **Starte auch die Library-Manager-App nur mit dieser Zeile, nie über ihr
     Symbol oder wie sonst.** Sonst schreibt sie in deine echte Bibliothek, während Rekordbox
     die Kopie zeigt.
   - Schau in beiden Programmen zuerst nach der Playlist `LMS SANDBOX ...`. Fehlt sie in
     einem, arbeitet dieses auf deiner echten Bibliothek: Ändere nichts und schließ es.
   - Solange die App in die Bibliothek schreibt, muss Rekordbox zu sein. Leg also erst in der App
     an, was du prüfen willst, und öffne dann Rekordbox.
   - *Zum Schluss:* Schließ Rekordbox und die App. **Drück dann im zweiten Fenster Enter**, damit
     der Wächter aufhört. Das muss sein, bevor du wieder online gehst.
6. **Zurückspielen** brauchst du nur, wenn die echte Bibliothek verändert wurde: nach einer nicht
   bestandenen Probe, auf dem Weg „Tausch“ oder wenn Schritt 7 „NICHT gleich“ meldet. Nimm dafür
   das erste Fenster.

   ```powershell
   .\.venv\Scripts\python.exe scripts\rb_sandbox.py restore $stempel
   ```

   Fragt das Skript „Wirklich auf diesen alten Stand zurück?“, kennt es zu dem Zeitstempel keine
   laufende Prüfung, die Sicherung ist älter als einen Tag, oder es gibt eine neuere. Prüf die
   Zahlen. Mit `j` fehlt danach alles, was du seit dieser Sicherung in Rekordbox gemacht hast.

   - Stimmt der Zeitstempel und willst du die Teständerungen loswerden: `j`. Die Frage kommt
     zum Beispiel auch, wenn der Netzwerk-Wächter nicht lief.
   - Stimmt der Zeitstempel nicht: `n`, dann mit dem richtigen starten.
   - Steht davor „ist halb fertig“: Ein früheres Zurückspielen brach mittendrin ab. Öffne
     Rekordbox nicht. Auch hier zählt nur, ob der Zeitstempel stimmt, den du gerade eingegeben
     hast: Stimmt er, dann `j`. Stimmt er nicht, dann `n` und `restore` mit dem richtigen, dort
     `j`. Das bringt alle Ordner in Ordnung, das abgebrochene Zurückspielen musst du nicht zu Ende
     führen. Hast du seitdem schon wieder normal mit Rekordbox gearbeitet: `n` und die Meldung an
     Claude schicken.
7. **Vergleichen.** Auch das im ersten Fenster.

   ```powershell
   .\.venv\Scripts\python.exe scripts\rb_sandbox.py verify $stempel
   ```

   Erst wenn dort „Gleich“ steht und keine weitere Warnung, darfst du wieder online gehen.
   Vorher könnte Rekordbox die Teständerungen in die Cloud hochladen.

## Der Weg „Tausch“

Er gilt, wenn die Probe nicht bestanden ist. Dann öffnet Rekordbox immer deine echte
Bibliothek, und die Sicherung schützt sie:

1. Schritt 1 bis 3 von oben: alles schließen, offline gehen, sichern. Direkt nach der Probe und
   ihrem Zurückspielen gilt die Sicherung von dort weiter.
2. Starte in einem zweiten Fenster den Netzwerk-Wächter wie in Schritt 5.
3. Öffne die App und Rekordbox ganz normal und prüf. Schließ danach beide.
4. Drück im zweiten Fenster Enter, damit der Wächter aufhört.
5. Zurückspielen (Schritt 6) ist hier Pflicht, danach vergleichen (Schritt 7). Erst bei
   „Gleich“ wieder online gehen.

## Was die Meldungen bedeuten

| Meldung | Bedeutung | Was du tust |
|---|---|---|
| `ABGEBROCHEN: ...` | Das Skript hat vorher angehalten. | Tu, was im Satz dahinter steht, und starte den Befehl erneut. |
| `Der PC ist online (...)` | Der genannte Adapter ist an. | Adapter ausschalten. |
| `Es laufen noch Programme (...)` | Rekordbox, ein Helfer davon oder die App ist noch offen. | Normal schließen. Bleibt etwas übrig: „Ein Programm im Task-Manager beenden“ oben. |
| `Wirklich auf diesen alten Stand zurück?` | Der Zeitstempel gehört nicht zu einer laufenden Prüfung, die Sicherung ist älter als einen Tag, oder es gibt eine neuere. | Zeitstempel prüfen. Stimmt er und willst du die Teständerungen loswerden: `j`. Stimmt er nicht: `n`. |
| `... ist halb fertig` | Ein früheres `restore` brach zwischen zwei Ordnern ab. Ein Teil ist schon der alte Stand. | Rekordbox nicht öffnen, `restore` mit dem richtigen Stempel, `j`. Das muss nicht der abgebrochene sein. Hast du seitdem schon wieder normal mit Rekordbox gearbeitet: `n`, Meldung an Claude schicken. |
| `NICHT gleich` | Die echten Ordner weichen von der Sicherung ab. | Offline bleiben, `restore`. |
| `Die Sitzung zählt nicht` | Netzwerk war an, oder außerhalb der gesicherten Ordner hat sich etwas geändert. | Offline bleiben und die Ausgabe an Claude schicken. |
| Rekordbox will sich offline nicht öffnen | Ohne Internet geht die Prüfung auf diesem PC nicht. | Nicht online gehen. Rekordbox schließen, `restore`, dann `verify`. |
| `wird noch von einem Programm benutzt` | Ein Ordner ließ sich nicht tauschen, es ist alles wie vor diesem Befehl. | Programm oder Explorer-Fenster schließen, `restore` erneut. |
| `Ein Zurückspielen wurde unterbrochen` | Ein früheres `restore` lief nicht zu Ende. | `restore` mit dem genannten Stempel starten. War der falsch: mit dem richtigen. Hast du seitdem schon wieder normal mit Rekordbox gearbeitet: nicht starten, Meldung an Claude schicken. |
| `Die Sicherung ... ist beschädigt` | Mindestens eine Datei der Sicherung hat sich geändert. Deine Rekordbox-Ordner wurden nicht angefasst. | Nichts löschen, Meldung an Claude schicken. |
| `Rekordbox benutzt eine Datenbank an einem anderen Ort` | Deine Bibliothek liegt nicht im üblichen Ordner. | Keine Prüfung starten, Meldung an Claude schicken. |
| `Verknüpfungen, die NICHT gesichert sind` | In den Ordnern liegen Verweise auf andere Orte. | Keine Prüfung starten, Meldung an Claude schicken. |

Stürzt der PC während `restore` ab oder schließt du das Fenster: Starte Rekordbox nicht. Führe
nach dem Neustart denselben Befehl noch einmal aus, er macht dort weiter. War der Zeitstempel
falsch, nimm gleich den richtigen. Fragt das Skript dabei nach dem alten Stand, gilt dasselbe wie
in Schritt 6.

## Wo alles liegt und was du löschen darfst

- Gesichert werden `rekordbox`, `rekordbox6` und `rekordboxAgent` aus `%APPDATA%\Pioneer`.
  Deine Musikdateien gehören nicht dazu. Ändere in der Sitzung deshalb keine Tags: Auch
  Rekordbox auf der Kopie arbeitet mit deinen echten Musikdateien.
- Sicherungen und Kopie liegen in `%LOCALAPPDATA%\MusicLibraryManager\rb-sandbox`.
- `restore` löscht den ersetzten Ordner nicht, sondern benennt ihn um, zum Beispiel in
  `rekordbox.lms-replaced-20261231-235959`. Das ist der Stand von vor dem Zurückspielen.
- Das Skript löscht keine Sicherung. Alte Sicherungen (`real-...`), abgebrochene
  (`....partial`) und die umbenannten Ordner kannst du selbst löschen. Öffne aber vorher
  Rekordbox und schau, ob deine neuesten Playlists und Titel da sind. Fehlt etwas, lösch
  nichts und lies den nächsten Abschnitt.

## Zurück zum Stand vor dem Zurückspielen

Hast du mit dem falschen Zeitstempel zurückgespielt und dir fehlt jetzt Arbeit? Sie liegt noch in
den umbenannten Ordnern:

1. Schließ Rekordbox und die App, auch die Helfer.
2. Tipp in die Adressleiste des Explorers `%APPDATA%\Pioneer` und drück Enter.
3. Such die Ordner mit `.lms-replaced-` und dem Zeitpunkt, zu dem du zurückgespielt hast. Es
   können ein, zwei oder drei sein. Endet einer davon auf `-2`, oder nannte das Skript auch
   Ordner „vom abgebrochenen Zurückspielen davor“, ändere nichts und schick Claude ein Foto des
   Ordners.
4. Für jeden davon, zum Beispiel `rekordbox.lms-replaced-20261231-235959`:
   - Benenne den Ordner ohne Zusatz um, hier `rekordbox` in `rekordbox.alt`
     (falls es ihn gibt).
   - Entfern beim anderen den Zusatz, hier bleibt `rekordbox` übrig.
5. Öffne Rekordbox und schau nach. Lösch die Ordner mit `.alt` erst, wenn alles da ist.

Bist du unsicher, ändere nichts und schick Claude ein Foto des Ordners.
