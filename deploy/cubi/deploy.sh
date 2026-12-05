#!/usr/bin/env bash
# Saldobok deploy till cubi. Kör från a7: bash deploy.sh cubi
set -euo pipefail
TARGET="${1:-karl@cubi}"
DEST="/home/karl/saldobok"

# 1. Testa produktionskoden lokal först (a7 redan grönt, dubbelkolla)
#    Kör mot projektets venv (uv sync / python3 -m venv .venv) — system-pythonen
#    har sällan beroenden installerade.
(cd "$(dirname "$0")/../.." && \
  if [ -x .venv/bin/python ]; then .venv/bin/python -m pytest -q; \
  elif command -v uv >/dev/null 2>&1; then uv run pytest -q; \
  else python3 -m pytest -q; fi) >/dev/null
# (scriptet bor i deploy/cubi/, därför två nivåer upp till repo-roten)
echo "[ok] lokal testsvit grön"

# 2. Synka källkod (exkludera utvecklingsmiljö, test-artefakter, live-DB).
#    OBS: -wal/-shm MÅSTE exkluderas — SQLite i WAL-mode har osparade
#    transaktioner där; --delete utan exclude raderar WAL:n och kastar
#    bort allt som inte checkpoints (borttappade konton, 2026-09-17).
#    OBS 2: data/ MÅSTE exkluderas — där ligger verifikationsunderlagen
#    (kvitton). --delete utan exclude ersätter serverns kvitton med
#    utvecklingsmaskinens och raderar räkenskapsinformation som enligt
#    bokföringslagen ska sparas i sju år.
rsync -a --delete \
  --exclude '.venv' --exclude '__pycache__' --exclude '*.pyc' \
  --exclude 'bokfor.db' --exclude 'bokfor.db-wal' --exclude 'bokfor.db-shm' \
  --exclude 'data' \
  --exclude 'dev.db' --exclude 'dev.db-wal' --exclude 'dev.db-shm' \
  --exclude '.pytest_cache' --exclude '.git' \
  --exclude '.env' --exclude 'smoke.log' \
  "$(dirname "$0")/../../" "$TARGET:$DEST/"

# 3. Bygg venv på cubi och migrera kontoplan
ssh "$TARGET" "cd $DEST && test -d .venv || python3 -m venv .venv && .venv/bin/pip -q install --upgrade -r requirements.txt && .venv/bin/python -c 'from app.db import sync_kontoplan, make_engine; sync_kontoplan(make_engine())'"

# 3b. Kräv att produktionsmiljön är konfigurerad INNAN vi startar om.
#     Utan .env startar tjänsten i dev-läge: dev-nyckeln "dev-secret-change-me"
#     (publik, MIT-licensen), sessionskakor utan Secure och ingen HSTS.
ssh "$TARGET" "test -s $DEST/.env" || {
  echo "AVBRYTER: $DEST/.env saknas på $TARGET." >&2
  echo "Skapa den med BOKFOR_ENV=prod och en slumpad BOKFOR_SECRET_KEY:" >&2
  echo "  printf 'BOKFOR_ENV=prod\\nBOKFOR_SECRET_KEY=%s\\n' \"\$(openssl rand -hex 32)\" > $DEST/.env" >&2
  exit 1
}
ssh "$TARGET" "grep -q '^BOKFOR_ENV=prod' $DEST/.env" || {
  echo "AVBRYTER: BOKFOR_ENV=prod saknas i $DEST/.env." >&2; exit 1
}
ssh "$TARGET" "grep -q '^BOKFOR_SECRET_KEY=.\{32,\}' $DEST/.env && ! grep -q 'dev-secret-change-me' $DEST/.env" || {
  echo "AVBRYTER: BOKFOR_SECRET_KEY saknas eller är dev-nyckeln." >&2; exit 1
}
echo "[ok] .env finns med BOKFOR_ENV=prod och egen nyckel"

# 3c. Säkerhetskopiera databasen och underlagen före omstart.
ssh "$TARGET" "mkdir -p $DEST/backup && \
  .venv/bin/python -c \"import sqlite3,sys;c=sqlite3.connect('$DEST/bokfor.db');b=sqlite3.connect(sys.argv[1]);c.backup(b);b.close();c.close()\" \
  $DEST/backup/bokfor-\$(date +%Y%m%d-%H%M%S).db 2>/dev/null || cp $DEST/bokfor.db $DEST/backup/bokfor-\$(date +%Y%m%d-%H%M%S).db; \
  tar czf $DEST/backup/underlag-\$(date +%Y%m%d-%H%M%S).tgz -C $DEST data 2>/dev/null || true; \
  ls -t $DEST/backup/bokfor-*.db | tail -n +15 | xargs -r rm; \
  ls -t $DEST/backup/underlag-*.tgz | tail -n +8 | xargs -r rm"
echo "[ok] databas och underlag säkerhetskopierade till $DEST/backup"

# 4. Installera + starta systemd-unit (kräver sudo på cubi; lösenords-sudo
#    får inte hela deployen att falla — koden är redan synkad och tjänsten
#    måste kunna startas om).
if ssh "$TARGET" "sudo -n cp $DEST/deploy/cubi/saldobok.service /etc/systemd/system/ 2>/dev/null && sudo -n systemctl daemon-reload && sudo -n systemctl restart saldobok"; then
  echo "[ok] saldobok omstartad"
else
  echo "[varning] kunde inte installera/starta om via sudo -n — kör detta själv:" >&2
  echo "  ssh $TARGET 'sudo cp $DEST/deploy/cubi/saldobok*.service $DEST/deploy/cubi/saldobok*.timer /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart saldobok && sudo systemctl enable --now saldobok-nyckeltal.timer'" >&2
  ssh "$TARGET" "sudo -n systemctl restart saldobok 2>/dev/null" || true
fi

# 4b. Nyckeltal-worker: oneshot + timer (var 10:e minut, gratisprovet /nyckeltal)
ssh "$TARGET" "sudo -n cp $DEST/deploy/cubi/saldobok-nyckeltal.service $DEST/deploy/cubi/saldobok-nyckeltal.timer /etc/systemd/system/ 2>/dev/null && sudo -n systemctl daemon-reload && sudo -n systemctl enable --now saldobok-nyckeltal.timer" \
  || echo "[varning] nyckeltal-timern ej installerad (se raden ovan för manuellt kommando)" >&2

# 5. Verifiera (app binder 127.0.0.1, så hälsakontroll måste köras på target)
sleep 2
CODE=$(ssh "$TARGET" "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8801/healthz" 2>/dev/null || echo "ingen-svar")
echo "[verifiera] healthz via cubi: $CODE (via tunnel: kontrollera offentlig URL)"
