"""Base de faceDetector (SQLite, un seul fichier) : rangs corrigés des visages d'Immich, suggestions des visiteurs.

Immich n'a pas de rang : ceux que l'on corrige dans l'outil, sur une photo d'Immich, sont gardés ici, par identifiant de
visage d'Immich, avec la position du cadre (0 à 1, coin haut gauche, image redressée) pour retrouver le visage si Immich
le recrée sous un autre identifiant (même critère que l'outil : le centre de chaque cadre tombe dans l'autre).

La base est dans DATA_DIR (facedetector.sqlite) ; après chaque changement, une copie cohérente est réécrite dans
DATA_DIR/copie/ (API de sauvegarde de SQLite, puis remplacement atomique) : c'est elle que la sauvegarde hors du NAS
reprend, jamais un fichier en cours d'écriture. Sans DATA_DIR, rien n'est gardé (rangs calculés seulement).
"""

import os
import sqlite3
import time
from contextlib import closing

FILE = 'facedetector.sqlite'
COPY_DIR = 'copie'

SCHEMA = """
CREATE TABLE IF NOT EXISTS rangs (
    visage TEXT PRIMARY KEY,
    photo TEXT NOT NULL,
    rang INTEGER NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    largeur REAL NOT NULL,
    hauteur REAL NOT NULL,
    modifie TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rangs_photo ON rangs (photo);
CREATE TABLE IF NOT EXISTS suggestions (
    id TEXT PRIMARY KEY,
    cree TEXT NOT NULL,
    sorte TEXT NOT NULL,          -- nommer, autre-nom, signaler
    photo TEXT NOT NULL,
    visage TEXT,                  -- visage d'Immich ; vide pour un visage signalé tant qu'il n'est pas créé
    x REAL NOT NULL,
    y REAL NOT NULL,
    largeur REAL NOT NULL,
    hauteur REAL NOT NULL,
    nom TEXT NOT NULL,            -- nom proposé (peut être vide pour un visage signalé)
    commentaire TEXT NOT NULL,
    auteur TEXT NOT NULL,         -- nom déclaré par le visiteur, non vérifié
    partage TEXT NOT NULL,        -- empreinte du partage (jamais sa clé)
    visiteur TEXT NOT NULL,       -- empreinte de l'identifiant du visiteur (jamais l'identifiant)
    etat TEXT NOT NULL,           -- attente, acceptee, traitee, refusee
    traite TEXT,
    personne TEXT,                -- personne d'Immich retenue
    personne_nom TEXT,            -- son nom au moment du traitement (l'historique reste lisible)
    personne_creee TEXT,          -- personne créée dans Immich par un « Accepter » qui a échoué ensuite : reprise au nouvel essai
    personne_creee_nom TEXT,      -- son nom (reprise seulement pour le même nom)
    vignette BLOB                 -- vignette du visage (JPEG), au cas où la photo disparaîtrait d'Immich
);
CREATE INDEX IF NOT EXISTS suggestions_etat ON suggestions (etat, photo);
CREATE INDEX IF NOT EXISTS suggestions_visiteur ON suggestions (partage, visiteur, etat);
"""


def path(data_dir):
    return os.path.join(data_dir, FILE)


def connect(data_dir):
    connection = sqlite3.connect(path(data_dir), timeout=10)
    connection.execute('PRAGMA busy_timeout = 10000')
    connection.executescript(SCHEMA)
    return connection


def same_face(a, b):
    """Le centre de chaque cadre tombe dans l'autre (cadres : x, y, largeur, hauteur, coin haut gauche)"""
    def inside(p, box):
        cx, cy = p['x'] + p['largeur'] / 2, p['y'] + p['hauteur'] / 2
        return box['x'] < cx < box['x'] + box['largeur'] and box['y'] < cy < box['y'] + box['hauteur']
    return inside(a, b) and inside(b, a)


def rows_of(data_dir, photo, faces):
    """{identifiant de visage: rang} pour les visages d'Immich d'une photo ; un rang gardé sous un identifiant disparu est
    rattaché au visage actuel qui occupe la même place. Lecture seule."""
    if not data_dir:
        return {}
    with closing(connect(data_dir)) as connection:
        stored = connection.execute(
            'SELECT visage, rang, x, y, largeur, hauteur FROM rangs WHERE photo = ?', (photo,)).fetchall()
    rows, _ = match(stored, faces)
    return rows


def match(stored, faces):
    """(rangs par visage actuel, identifiants gardés retrouvés sous un autre identifiant : {ancien: nouveau})"""
    current = {face['id'] for face in faces}
    rows = {visage: rang for visage, rang, *_ in stored if visage in current}
    moved = {}
    for visage, rang, x, y, largeur, hauteur in stored:
        if visage in current:
            continue
        box = {'x': x, 'y': y, 'largeur': largeur, 'hauteur': hauteur}
        for face in faces:
            if face['id'] not in rows and same_face(box, face):
                rows[face['id']] = rang
                moved[visage] = face['id']
                break
    return rows, moved


def tidy(data_dir, photo, faces):
    """À l'ouverture d'une photo dans l'outil : rangs rattachés aux identifiants actuels, rangs des visages disparus
    d'Immich effacés ; rend les rangs par visage"""
    if not data_dir:
        return {}
    with closing(connect(data_dir)) as connection:
        stored = connection.execute(
            'SELECT visage, rang, x, y, largeur, hauteur FROM rangs WHERE photo = ?', (photo,)).fetchall()
        rows, moved = match(stored, faces)
        gone = [visage for visage, *_ in stored if visage not in rows and visage not in moved]
        if not moved and not gone:
            return rows
        boxes = {face['id']: face for face in faces}
        with connection:
            for old, new in moved.items():
                face = boxes[new]
                connection.execute(
                    'UPDATE rangs SET visage = ?, x = ?, y = ?, largeur = ?, hauteur = ? WHERE visage = ?',
                    (new, face['x'], face['y'], face['largeur'], face['hauteur'], old))
            connection.executemany('DELETE FROM rangs WHERE visage = ?', [(v,) for v in gone])
        backup(connection, data_dir)
    return rows


def save_rows(data_dir, photo, rows):
    """Rangs d'une photo enregistrés : [{visage, rang, x, y, largeur, hauteur}] (visages d'Immich de cette photo)"""
    if not data_dir or not rows:
        return
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    with closing(connect(data_dir)) as connection:
        with connection:
            connection.executemany(
                'INSERT INTO rangs (visage, photo, rang, x, y, largeur, hauteur, modifie) VALUES (?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT (visage) DO UPDATE SET photo = excluded.photo, rang = excluded.rang, x = excluded.x, '
                'y = excluded.y, largeur = excluded.largeur, hauteur = excluded.hauteur, modifie = excluded.modifie',
                [(r['visage'], photo, r['rang'], r['x'], r['y'], r['largeur'], r['hauteur'], now) for r in rows])
        backup(connection, data_dir)


def backup(connection, data_dir):
    """Copie cohérente de la base, remplacée d'un coup : la sauvegarde hors du NAS ne lit jamais un fichier à moitié écrit"""
    folder = os.path.join(data_dir, COPY_DIR)
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, FILE)
    partial = f'{target}.{os.getpid()}.partiel'
    with closing(sqlite3.connect(partial)) as copy:
        connection.backup(copy)
    os.replace(partial, target)


# --- Suggestions des visiteurs ---

SUGGESTION_FIELDS = ('id', 'cree', 'sorte', 'photo', 'visage', 'x', 'y', 'largeur', 'hauteur', 'nom', 'commentaire',
                     'auteur', 'partage', 'visiteur', 'etat', 'traite', 'personne', 'personne_nom', 'personne_creee',
                     'personne_creee_nom')
PENDING = 'attente'


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def as_dict(row):
    return dict(zip(SUGGESTION_FIELDS, row))


def pending_count(data_dir):
    with closing(connect(data_dir)) as connection:
        return connection.execute('SELECT COUNT(*) FROM suggestions WHERE etat = ?', (PENDING,)).fetchone()[0]


def add_suggestions(data_dir, items):
    """Suggestions d'un envoi, toutes ou aucune : [{champs de SUGGESTION_FIELDS sans état, vignette}]"""
    with closing(connect(data_dir)) as connection:
        with connection:
            connection.executemany(
                f"INSERT INTO suggestions ({', '.join(SUGGESTION_FIELDS)}, vignette) "
                f"VALUES ({', '.join('?' * (len(SUGGESTION_FIELDS) + 1))})",
                [tuple(item.get(f) for f in SUGGESTION_FIELDS) + (item.get('vignette'),) for item in items])
        backup(connection, data_dir)


def suggestions(data_dir, where='1 = 1', params=()):
    with closing(connect(data_dir)) as connection:
        rows = connection.execute(
            f"SELECT {', '.join(SUGGESTION_FIELDS)} FROM suggestions WHERE {where} ORDER BY cree, rowid", params).fetchall()
    return [as_dict(row) for row in rows]


def suggestion(data_dir, sid):
    found = suggestions(data_dir, 'id = ?', (sid,))
    return found[0] if found else None


def update_suggestion(data_dir, sid, changes, where='1 = 1', params=()):
    """Change une suggestion (si elle vérifie encore la condition) ; rend vrai si elle a été changée"""
    columns = ', '.join(f'{k} = ?' for k in changes)
    with closing(connect(data_dir)) as connection:
        with connection:
            done = connection.execute(f'UPDATE suggestions SET {columns} WHERE id = ? AND ({where})',
                                      (*changes.values(), sid, *params)).rowcount
        if done:
            backup(connection, data_dir)
    return bool(done)


def delete_suggestion(data_dir, sid, where='1 = 1', params=()):
    with closing(connect(data_dir)) as connection:
        with connection:
            done = connection.execute(f'DELETE FROM suggestions WHERE id = ? AND ({where})', (sid, *params)).rowcount
        if done:
            backup(connection, data_dir)
    return bool(done)


def thumbnail_of(data_dir, sid):
    with closing(connect(data_dir)) as connection:
        row = connection.execute('SELECT vignette FROM suggestions WHERE id = ?', (sid,)).fetchone()
    return row[0] if row else None
