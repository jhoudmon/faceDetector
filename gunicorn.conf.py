"""Réglages de gunicorn : processus recyclés, délais, et purge des photos de plus de 30 jours (dans le processus maître,
un fil qui tourne toutes les heures, quel que soit le nombre de processus de travail)."""

import os
import shutil
import threading
import time
from datetime import date, timedelta

bind = '0.0.0.0:8000'
workers = 2
threads = 1
# Une numérotation peut prendre plusieurs secondes sur un grand scan
timeout = 120
graceful_timeout = 30
# Chaque processus est remplacé après ce nombre de requêtes : remède aux fuites, sans redémarrage nocturne
max_requests = 200
max_requests_jitter = 20
# Système de fichiers en lecture seule : battements de cœur des processus en mémoire
worker_tmp_dir = '/dev/shm'
# Pas d'interface de contrôle (socket dans le dossier personnel, inexistant sur un système en lecture seule)
control_socket_disable = True
accesslog = '-'
errorlog = '-'
# Adresse du visiteur transmise par oauth2-proxy et nginx (réseau interne seulement)
forwarded_allow_ips = '*'

STORAGE = os.environ.get('STORAGE_DIR', '/var/storage')
RETENTION_DAYS = 30
PURGE_EVERY_SECONDS = 3600


def purge(log):
    """Supprime les dossiers de jours (AAAA/MM/JJ) au-delà de la durée de conservation, puis les dossiers vides."""
    limit = date.today() - timedelta(days=RETENTION_DAYS)
    for year in sorted(os.listdir(STORAGE)) if os.path.isdir(STORAGE) else []:
        for month in sorted(os.listdir(os.path.join(STORAGE, year))):
            for day in sorted(os.listdir(os.path.join(STORAGE, year, month))):
                try:
                    sent = date(int(year), int(month), int(day))
                except ValueError:
                    continue
                if sent < limit:
                    shutil.rmtree(os.path.join(STORAGE, year, month, day))
                    log.info('Photos du %s supprimées (plus de %d jours)', sent.isoformat(), RETENTION_DAYS)
            if not os.listdir(os.path.join(STORAGE, year, month)):
                os.rmdir(os.path.join(STORAGE, year, month))
        if not os.listdir(os.path.join(STORAGE, year)):
            os.rmdir(os.path.join(STORAGE, year))


def when_ready(server):
    def loop():
        while True:
            try:
                purge(server.log)
            except Exception:
                server.log.exception('Purge des photos en échec')
            time.sleep(PURGE_EVERY_SECONDS)

    threading.Thread(target=loop, name='purge', daemon=True).start()
