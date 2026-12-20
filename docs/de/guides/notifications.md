# Push-Benachrichtigungen

openring kann Hinweise per **Web Push**, **ntfy** oder **Gotify** aufs Handy schicken. Aktiviere Web Push unter **Settings → Notifications** oder trage dort die URL für ntfy oder Gotify ein.

Mit [**Known faces → Recognize visitors**](/de/configuration/settings#known-faces) kann bei Bewegung „Looks like Max is at the door“ und beim Klingeln „Looks like Max rang the doorbell“ erscheinen. Bei einem späteren Treffer ergänzt Web Push die Meldung ohne erneuten Ton. Ohne eindeutigen Treffer bleibt der übliche Text stehen.

Für **ntfy und Gotify** wartet openring bei Bewegung bis zu 20 Sekunden auf Bild und Namen. Beim Klingeln geht die Meldung sofort raus. Erkennt openring die Person erst danach, folgt eine Nachricht mit niedriger Priorität. Aktualisierungen enden eine Minute nach Beginn des Besuchs. Namen können auf dem Sperrbildschirm erscheinen und sind für alle sichtbar, die Zugriff auf das Topic oder die App haben.

## ntfy {#ntfy}

[ntfy.sh](https://ntfy.sh) ist kostenlos und braucht für öffentliche Topics kein Konto.

1. Installiere die ntfy-App und abonniere ein Topic mit einem langen, schwer zu erratenden Namen.
2. Füge die Topic-URL in den Einstellungen ein:

```
https://ntfy.sh/dein-geheimes-topic
```

::: warning Topic-Namen sind Passwörter
Wer den Namen eines öffentlichen ntfy-Topics kennt, kann dessen Nachrichten mitlesen. Nimm einen zufälligen Namen oder betreibe einen eigenen ntfy-Server.
:::

## Gotify {#gotify}

[Gotify](https://gotify.net) betreibst du selbst. Lege in Gotify eine Application an, kopiere deren Token und füge die Message-URL ein:

```
https://gotify.deinhost.de/message?token=DEIN_APP_TOKEN
```

## Welche Ereignisse benachrichtigen {#which-events-notify}

| Einstellung | Standard | Wann |
|---|---|---|
| Notify on Doorbell | an | jemand klingelt |
| Notify on Motion | an | Bewegung wird erkannt |
| Notify on Low Battery | an | ein Akku fällt unter **Low Battery Threshold** (standardmäßig 20 %) |
| Notify on Connection Lost | an | ein Gerät geht offline |

## Testen {#test-it}

Im Schritt **Alerts** des Einrichtungsassistenten gibt es den Knopf **Send a test notification**, der den genauen HTTP-Status meldet. Du erreichst ihn über **Settings → Run setup again**.

Die Nachricht wird vom **Server** verschickt, nicht von deinem Browser – der Benachrichtigungsdienst muss also von dem Rechner aus erreichbar sein, auf dem openring läuft.

Es kommt nichts an? Siehe [Push-Benachrichtigungen kommen nicht an](/de/troubleshooting#push-notifications-are-not-delivered).
