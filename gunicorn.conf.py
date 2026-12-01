"""Réglages de gunicorn : processus recyclés et délais."""

bind = '0.0.0.0:8000'
workers = 2
threads = 1
# Une détection prend moins d'une seconde ; le décodage d'un grand scan, quelques secondes
timeout = 60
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
