# Deployment (lokaler Dienst)

## Wo der Dienst läuft

Der systemd-Dienst `doggs.service` läuft **nicht** aus diesem Projektordner, sondern aus einer eigenen Kopie:

- `WorkingDirectory=/opt/doggs`, `ExecStart=/opt/doggs/.venv/bin/python /opt/doggs/app.py`
- Stand am 2026-12-13: `/opt/doggs` ist auf Commit `45bf1e3` ("Add rule test preview"), mit 32 nicht committeten Änderungen (u. a. `app.py`, `static/js/app.js`, `templates/index.html`, `static/css/app.css`, `README.md`, `run.sh`). Diese Änderungen sind nicht in diesem Repo.
- Der Projektordner `/mnt/data/projects/doggs` liegt auf `main` bei `fd1de9f` (und enthält `45bf1e3` als Vorfahren). `/opt/doggs` ist also hinter dem Projekt zurück.

**Folge:** Ein `git commit` und `git push` in diesem Ordner ändern den laufenden Dienst nicht. Ein Neustart von `doggs.service` lädt nur den Code aus `/opt/doggs`.

## Stand: erledigt

- Die 32 lokalen Änderungen in `/opt/doggs` wurden gesichert nach `/home/nicky/doggs-opt-backup-20261213/` (Patch, Dateiliste, Kopie ohne `.venv`). Danach wurde `/opt/doggs` mit `git reset --hard origin/main` auf den Projektstand gebracht.
- `plan.md` (alte Konzeptdatei, im Repo bereits gelöscht) wurde aus `/opt/doggs` entfernt. Sie liegt im Backup.
- `static/vendor/tabler` liegt weiterhin in `/opt/doggs`. Es ist nicht im Repo, nicht eingebunden, und hat keinen Git-Eintrag. Ob die App es braucht, ist offen.
- Der Dienst wurde am 2026-12-13 um 11:40 UTC neu gestartet und läuft.

## Regel für künftige Änderungen

`/opt/doggs` darf keine lokalen Änderungen haben. Änderungen werden nur im Projektordner gemacht:

1. Im Projektordner ändern, Tests laufen lassen (`.venv/bin/python -m unittest discover -s tests`).
2. `git commit` und `git push origin main`.
3. In `/opt/doggs` `git pull --ff-only` (nur wenn `git status` sauber ist).
4. `sudo systemctl restart doggs`.

## Ablauf nach einer Änderung (Ziel-Zustand)

1. Im Projektordner ändern, Tests laufen lassen (`.venv/bin/python -m unittest discover -s tests`).
2. `git commit` und `git push origin main`.
3. In `/opt/doggs` den Stand von `origin/main` übernehmen (`git pull --ff-only`, nur wenn dort keine lokalen Änderungen liegen).
4. `sudo systemctl restart doggs`.
5. Prüfen, dass die Änderung im Browser sichtbar ist.

Hinweis: Schritt 3 ist noch nicht eingerichtet. Solange `/opt/doggs` lokale Änderungen hat, darf dort nicht blind gepullt werden.

## Verlauf

- 2026-12-13: Commit `fd1de9f` (Stale-Filter, Klassifizierungsversion, vereinfachte Liste/Classify-Flow) ist auf `origin/main`. Der Dienst zeigte danach noch die alte Version, weil `/opt/doggs` nicht aktualisiert war.
