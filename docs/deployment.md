# Deployment (lokaler Dienst)

## Wo der Dienst läuft

Der systemd-Dienst `doggs.service` läuft aus `/opt/doggs`, nicht aus diesem Projektordner:

- `WorkingDirectory=/opt/doggs`, `ExecStart=/opt/doggs/.venv/bin/python /opt/doggs/app.py`
- `/opt/doggs` ist ein Checkout von `origin/main` ohne lokale Änderungen.

Ein Commit und Push in `/mnt/data/projects/doggs` ändert den laufenden Dienst nicht. Erst der Pull in `/opt/doggs` und ein Neustart bringen den Stand zum Laufen.

## Ablauf nach einer Änderung

Der Assistent macht die Schritte 1 bis 3. Der Nutzer startet nur den Dienst neu.

1. Im Projektordner ändern, Tests laufen lassen (`.venv/bin/python -m unittest discover -s tests`).
2. `git commit` und `git push origin main` im Projektordner.
3. In `/opt/doggs`: `git status` muss sauber sein, dann `git pull --ff-only origin main`. Ohne `origin main` schlägt der Pull fehl, weil für `main` kein Upstream gesetzt ist.
4. Nutzer: `sudo systemctl restart doggs`.

## Regeln

- `/opt/doggs` bekommt keine lokalen Änderungen. Wer dort etwas ändert, muss es vorher sichern und dann per Reset auf `origin/main` zurücksetzen.
- Die untracked Datei `.env.bak-model` in `/opt/doggs` ist bekannt und bleibt liegen.
- `static/vendor/tabler` in `/opt/doggs` ist nicht im Repo. Ob die App es braucht, ist offen.

## Verlauf

- 2026-12-13: Lokale Änderungen in `/opt/doggs` (32 Dateien) gesichert nach `/home/nicky/doggs-opt-backup-20261213/`. Dann `git reset --hard origin/main`. `plan.md` aus `/opt/doggs` entfernt (liegt im Backup).
- 2026-12-13, 11:40 UTC: Dienst neu gestartet, Stale-Filter sichtbar (vom Nutzer bestätigt).
- 2026-12-13: Commit `1a15e58` (Tag-Review) auf `origin/main` und per Pull in `/opt/doggs` übernommen.
