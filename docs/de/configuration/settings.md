# Einstellungen in der Weboberfläche

Öffne **Settings** über das Zahnrad im Dashboard. Die Einstellungen werden in `data/webapp/settings.json` gespeichert und gelten sofort – ein Neustart ist nicht nötig.

::: info Oberfläche auf Englisch
openring selbst ist auf Englisch. Die Namen der Einstellungen stehen hier deshalb so, wie du sie in der App siehst.
:::

## Ring Account {#ring-account}

Zeigt, ob ring-mqtt bei Ring angemeldet ist. **Run setup again** startet den [Einrichtungsassistenten](/de/guide/installation#the-setup-wizard) neu – praktisch, um die Dienste erneut zu prüfen oder dich mit einem anderen Ring-Konto anzumelden.

## Cameras {#cameras}

Kameras umbenennen oder im Dashboard ausblenden. Standardmäßig sind alle sichtbar.

## Video Recording {#recording}

| Einstellung | Standard | Bedeutung |
|---|---|---|
| Record on Motion | an | Clip speichern, wenn Bewegung erkannt wird |
| Record on Doorbell | an | Clip speichern, wenn jemand klingelt |
| Clip Duration (seconds) | 60 | Länge jedes Clips (10–300) |
| Clip Retention (days) | 30 | Ältere Aufnahmen automatisch löschen (0 = für immer behalten) |

Siehe [Aufnahmen & NAS](/de/guides/recording).

## Push Notifications {#notifications}

| Einstellung | Standard | Bedeutung |
|---|---|---|
| Notification URL | – | ntfy.sh-Topic-URL oder Gotify-URL `/message?token=TOKEN` |
| Notify on Motion | an | Push bei Bewegung |
| Notify on Doorbell | an | Push, wenn jemand klingelt |
| Notify on Low Battery | an | Hinweis, wenn ein Akku unter den Schwellwert fällt |
| Low Battery Threshold (%) | 20 | Akkustand, ab dem der Hinweis kommt |
| Notify on Connection Lost | an | Hinweis, wenn ein Gerät offline geht |

Siehe [Push-Benachrichtigungen](/de/guides/notifications).

## Bekannte Gesichter {#known-faces}

Die Gesichtserkennung ist zunächst ausgeschaltet. Aktiviere **Settings → Known faces → Recognize visitors**. Füge mit Zustimmung der Person ihren Namen und ein Foto mit genau einem gut erkennbaren Gesicht hinzu. Pro Person sind bis zu fünf Bilder möglich. Die Auswertung erfolgt lokal mit YuNet und SFace. Nach der Auswertung speichert der Server nur die Merkmale des Gesichts, den Namen und die Regel in `data/webapp/faces.json`.

Öffne unter **Activity** eine Aufnahme oder ein Ereignisbild. Unter **Saved** findest du Aufnahmen mit Lesezeichen. Wähle **Add face**, um das Video anzuhalten. Verschiebe den Rahmen auf ein Gesicht und prüfe den Ausschnitt mit **Crop size**. Gib einen Namen ein und wähle **Save face** oder füge mit **Add to → Add photo** ein weiteres Foto zu einer bekannten Person hinzu. Mit **Add another face** kannst du dasselbe Standbild erneut verwenden.

Das Gesichtssymbol neben dem Kameranamen funktioniert auch mit einem Schnappschuss oder dem laufenden Livebild. Erst beim Speichern wird der gewählte Ausschnitt an deinen Server gesendet. Die Aufnahme, ihre Zuordnungen und die Einstellungen für die Gesichtserkennung bleiben unverändert.

Bei Bewegung oder Klingeln wertet openring das Ereignisbild und, falls verfügbar, etwa drei Sekunden später ein weiteres Bild aus. Über **All visitors** kannst du neue Aufnahmen nach Namen filtern. **Forget** entfernt die Person, ihre Zuordnungen und die Regel. Aufnahmen und Vorschaubilder bleiben erhalten.

Auch [Benachrichtigungen](/de/guides/notifications) bei Bewegung oder Klingeln können den Namen der erkannten Person enthalten. Der Name kann auf dem Sperrbildschirm erscheinen und wird auch an den eingerichteten ntfy- oder Gotify-Server gesendet. Bereits versandte Nachrichten bleiben nach **Forget** erhalten.

Unter **Saved replies** kannst du eine Antwort aufnehmen. Öffne danach den Eintrag der Person, wähle unter **Automatic reply** die Antwort, den Auslöser und bei Bedarf eine einzelne Kamera. Bestätige mit **Save changes**. Die Wiedergabe funktioniert bei geschlossenem Dashboard. Dafür müssen die Live-Ansicht eingerichtet und das Verzeichnis `./data/webapp/replies` wie in der aktuellen Compose-Datei unter `/replies` für go2rtc lesbar sein.

Eine stärkere Übereinstimmung ist für die Wiedergabe erforderlich. Pro Besuch gibt es höchstens einen Versuch, pro Kamera höchstens einen pro Minute. Verwechslungen sind möglich. Verwende keine vertraulichen Informationen oder Türcodes in der Antwort.

## App Access {#access}

| Einstellung | Standard | Bedeutung |
|---|---|---|
| Password Protection | aus | Schaltet einen Login vor das Dashboard. Das Passwort wird als bcrypt-Hash gespeichert. |

Um es später zu ändern, brauchst du das **Current Password**.
