# Deployment (lokaler Dienst)

## Wo der Dienst läuft

Der systemd-Dienst `doggs.service` läuft **nicht** aus diesem Projektordner, sondern aus einer eigenen Kopie:

- `WorkingDirectory=/opt/doggs`, `ExecStart=/opt/doggs/.venv/bin/python /opt/doggs/app.py`
- Stand am 2026-12-13: `/opt/doggs` ist auf Commit `45bf1e3` ("Add rule test preview"), mit 32 nicht committeten Änderungen (u. a. `app.py`, `static/js/app.js`, `templates/index.html`, `static/css/app.css`, `README.md`, `run.sh`). Diese Änderungen sind nicht in diesem Repo.
- Der Projektordner `/mnt/data/projects/doggs` liegt auf `main` bei `fd1de9f` (und enthält `45bf1e3` als Vorfahren). `/opt/doggs` ist also hinter dem Projekt zurück.

**Folge:** Ein `git commit` und `git push` in diesem Ordner ändern den laufenden Dienst nicht. Ein Neustart von `doggs.service` lädt nur den Code aus `/opt/doggs`.

## Was vor dem nächsten Deploy geklärt werden muss

1. Die lokalen Änderungen in `/opt/doggs` prüfen (`git -C /opt/doggs status`, `git -C /opt/doggs diff`). Ob sie gewollt sind oder verworfen werden dürfen, entscheidet der Nutzer.
2. Danach `/opt/doggs` auf den Projektstand bringen, also auf `origin/main`. Erst dann ist ein Neustart ausreichend.
3. Ziel: `/opt/doggs` ist ein reiner Checkout von `origin/main` ohne lokale Änderungen. Änderungen werden nur im Projektordner gemacht, committet und gepusht.

## Ablauf nach einer Änderung (Ziel-Zustand)

1. Im Projektordner ändern, Tests laufen lassen (`.venv/bin/python -m unittest discover -s tests`).
2. `git commit` und `git push origin main`.
3. In `/opt/doggs` den Stand von `origin/main` übernehmen (`git pull --ff-only`, nur wenn dort keine lokalen Änderungen liegen).
4. `sudo systemctl restart doggs`.
5. Prüfen, dass die Änderung im Browser sichtbar ist.

Hinweis: Schritt 3 ist noch nicht eingerichtet. Solange `/opt/doggs` lokale Änderungen hat, darf dort nicht blind gepullt werden.

## Verlauf

- 2026-12-13: Commit `fd1de9f` (Stale-Filter, Klassifizierungsversion, vereinfachte Liste/Classify-Flow) ist auf `origin/main`. Der Dienst zeigte danach noch die alte Version, weil `/opt/doggs` nicht aktualisiert war.
