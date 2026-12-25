"""Tests des suggestions des visiteurs (suggestions.py), face à un faux Immich lancé dans le test, lancés dans l'image :

    docker run --rm -v ./tests:/app/tests:ro facedetector-essai python -m unittest discover -s tests -v

Le faux Immich reproduit Immich 3.4.2 : partage lu par sa clé (mot de passe : jeton exigé pour sa description), visages
lus avec une clé d'API, aperçu d'une photo, personne créée, visage créé (201, sans identifiant), visage rattaché à une
personne (PUT /faces/:personne, visage dans le corps, face.update).
"""

import io
import json
import os
import tempfile
from contextlib import closing
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import consultation
import store
from app import app

EDIT_KEY = 'cleEdition'
READ_KEY = 'cleLecture'
ALBUM_ID = '5be3f4f2-bc15-44cb-9c5a-f656e03f3789'
PHOTO = 'bc2fabd4-6eae-4d96-9b6f-d58d58fe8b02'
OUTSIDE = '0e0e0e0e-1111-4222-8333-444444444444'
MARIE = '7a7a7a7a-1111-4222-8333-444444444444'
GROUP = '7c7c7c7c-1111-4222-8333-444444444444'
NAMED = '1a1a1a1a-1111-4222-8333-444444444444'
IN_GROUP = '1b1b1b1b-1111-4222-8333-444444444444'
ISOLATED = '1c1c1c1c-1111-4222-8333-444444444444'
TOKEN = 'jeton-du-partage'
MEMBER = {'X-Forwarded-Groups': 'maphoto,maphoto-partage'}
VISITOR = 'a' * 32
OTHER_VISITOR = 'b' * 32
SHARES = {'cle-album': {'type': 'ALBUM', 'album': {'id': ALBUM_ID, 'albumName': 'Mariage'}, 'allowDownload': True,
                        'password': ''},
          'cle-protegee': {'type': 'ALBUM', 'album': {'id': ALBUM_ID, 'albumName': 'Mariage'}, 'allowDownload': True,
                           'password': 'x'}}


def preview():
    buffer = io.BytesIO()
    Image.new('RGB', (1000, 800), 'gray').save(buffer, format='JPEG')
    return buffer.getvalue()


PREVIEW = preview()


def face(fid, x1, y1, x2, y2, person=None, source='machine-learning'):
    return {'id': fid, 'imageWidth': 1000, 'imageHeight': 800, 'boundingBoxX1': x1, 'boundingBoxY1': y1,
            'boundingBoxX2': x2, 'boundingBoxY2': y2, 'sourceType': source, 'person': {'id': person} if person else None}


class FakeImmich(BaseHTTPRequestHandler):
    requests = []

    @classmethod
    def reset(cls):
        cls.requests = []
        cls.faces = {PHOTO: [face(NAMED, 100, 100, 150, 160, MARIE), face(IN_GROUP, 300, 100, 350, 160, GROUP),
                             face(ISOLATED, 500, 100, 550, 160)]}
        cls.people = {MARIE: 'Marie Joséphine Fourmond', GROUP: ''}
        cls.counter = 0
        cls.failures = 0  # écritures de visage refusées (PUT ou POST /faces) avant de réussir

    def log_message(self, *args):
        pass

    def reply(self, status, body=None, content_type='application/json'):
        data = (json.dumps(body).encode() if body is not None else b'') if content_type == 'application/json' else body
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def listed_faces(self, photo):
        return [f | {'person': {'id': f['person']['id'], 'name': FakeImmich.people[f['person']['id']]}}
                if f['person'] else f for f in FakeImmich.faces[photo]]

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        FakeImmich.requests.append(('GET', url.path, query))
        key = self.headers.get('x-api-key')
        if key:
            if key not in (EDIT_KEY, READ_KEY):
                return self.reply(401, {'message': 'Invalid API key'})
            if url.path == '/api/faces':
                photo = query.get('id', [''])[0]
                if photo not in FakeImmich.faces:
                    return self.reply(400, {'message': 'Not found or no asset.read access'})
                return self.reply(200, self.listed_faces(photo))
            if key != EDIT_KEY:
                return self.reply(403, {'message': 'Missing required permission'})
            if url.path == f'/api/assets/{PHOTO}/thumbnail':
                return self.reply(200, PREVIEW, 'image/jpeg')
            if url.path == f'/api/assets/{PHOTO}':
                return self.reply(200, {'id': PHOTO, 'width': 1000, 'height': 800, 'exifInfo': {'description': 'Noces'}})
            if url.path.startswith('/api/people/'):
                pid = url.path.split('/')[3]
                if pid in FakeImmich.people:
                    return self.reply(200, {'id': pid, 'name': FakeImmich.people[pid]})
            return self.reply(400, {'message': 'Not found'})
        share = SHARES.get(query.get('key', [None])[0])
        if share is None:
            return self.reply(401, {'message': 'Invalid share key'})
        if url.path == '/api/shared-links/me':
            if share['password'] and self.headers.get('Cookie') != f'immich_shared_link_token={TOKEN}':
                return self.reply(401, {'message': 'Password required'})
            return self.reply(200, share)
        if url.path == '/api/timeline/buckets':
            return self.reply(200, [{'timeBucket': '1958-06-01', 'count': 1}])
        if url.path == '/api/timeline/bucket':
            return self.reply(200, {'id': [PHOTO], 'isImage': [True], 'isTrashed': [False]})
        if url.path == f'/api/assets/{PHOTO}/thumbnail':
            return self.reply(200, PREVIEW, 'image/jpeg')
        return self.reply(404, {'message': 'Not found'})

    def do_POST(self):
        return self.write('POST')

    def do_PUT(self):
        return self.write('PUT')

    def write(self, method):
        url = urllib.parse.urlsplit(self.path)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])) or b'{}')
        FakeImmich.requests.append((method, url.path, body))
        if self.headers.get('x-api-key') != EDIT_KEY:
            return self.reply(403, {'message': 'Missing required permission'})
        if url.path.startswith('/api/faces') and FakeImmich.failures:
            FakeImmich.failures -= 1
            return self.reply(500, {'message': 'Internal server error'})
        if method == 'POST' and url.path == '/api/people':
            FakeImmich.counter += 1
            pid = f'9{FakeImmich.counter:07d}-1111-4222-8333-444444444444'
            FakeImmich.people[pid] = body.get('name', '')
            return self.reply(201, {'id': pid, 'name': FakeImmich.people[pid]})
        if method == 'POST' and url.path == '/api/faces':
            FakeImmich.counter += 1
            fid = f'5{FakeImmich.counter:07d}-1111-4222-8333-444444444444'
            FakeImmich.faces[body['assetId']].append(face(fid, body['x'], body['y'], body['x'] + body['width'],
                                                          body['y'] + body['height'], body['personId'], 'manual'))
            return self.reply(201, None)
        if method == 'PUT' and url.path.startswith('/api/faces/'):
            pid = url.path.split('/')[3]
            if pid not in FakeImmich.people:
                return self.reply(400, {'message': 'Not found or no person.update access'})
            for f in FakeImmich.faces[PHOTO]:
                if f['id'] == body['id']:
                    f['person'] = {'id': pid}
                    return self.reply(200, {'id': pid, 'name': FakeImmich.people[pid]})
            return self.reply(400, {'message': 'Not found or no person.create access'})
        return self.reply(404, {'message': 'Not found'})


class SuggestionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeImmich)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.data = tempfile.TemporaryDirectory()
        app.config.update(IMMICH_URL=f'http://127.0.0.1:{self.server.server_address[1]}',
                          IMMICH_PUBLIC_URL='https://photos.exemple.test', IMMICH_API_KEY=READ_KEY,
                          IMMICH_EDIT_KEY=EDIT_KEY, DATA_DIR=self.data.name)
        FakeImmich.reset()
        self.client = app.test_client()

    def tearDown(self):
        app.config.update(IMMICH_URL='', IMMICH_PUBLIC_URL='', IMMICH_API_KEY='', IMMICH_EDIT_KEY='', DATA_DIR='')
        self.data.cleanup()

    # --- Aides ---

    def visit(self, path, body, key='cle-album', visitor=VISITOR):
        return self.client.post(f'/consultation/suggestions/{path}',
                                json={'partage': {'cle': key}, 'visiteur': visitor} | body)

    def review(self, path, body=None, headers=MEMBER):
        return self.client.post(f'/edition/suggestions/{path}', json=body or {}, headers=headers)

    def send(self, *proposals, author='Paul Martin', **options):
        return self.visit('envoyer', {'auteur': author, 'propositions': list(proposals)}, **options)

    def stored(self):
        with closing(store.connect(self.data.name)) as connection:
            return connection.execute('SELECT sorte, visage, nom, auteur, partage, visiteur, etat FROM suggestions '
                                      'ORDER BY cree, rowid').fetchall()

    def pending(self):
        return [s for p in self.review('liste', {'vue': 'attente'}).get_json()['photos'] for s in p['suggestions']]

    # --- Le visiteur ---

    def test_send(self):
        response = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': ' Marie  Bodin ', 'commentaire': 'née Fourmond'},
                             {'photo': PHOTO, 'visage': NAMED, 'nom': 'Odette Fourmond'},
                             {'photo': PHOTO, 'cadre': {'x': 0.7, 'y': 0.1, 'largeur': 0.05, 'hauteur': 0.07}})
        self.assertEqual(200, response.status_code, response.get_json())
        sent = response.get_json()['suggestions']
        self.assertEqual(['nommer', 'autre-nom', 'signaler'], [s['sorte'] for s in sent])
        rows = self.stored()
        self.assertEqual(('nommer', ISOLATED, 'Marie Bodin', 'Paul Martin'), rows[0][:4])
        self.assertEqual(('signaler', None, ''), rows[2][:3])
        # Empreintes seulement : ni la clé du partage, ni l'identifiant du visiteur
        self.assertNotIn('cle-album', rows[0][4])
        self.assertNotEqual(VISITOR, rows[0][5])
        self.assertTrue(all(r[6] == 'attente' for r in rows))
        # Vignette découpée dans l'aperçu
        thumbnail = self.review('vignette', {'id': sent[0]['id']})
        self.assertEqual('image/jpeg', thumbnail.mimetype)
        self.assertLessEqual(max(Image.open(io.BytesIO(thumbnail.get_data())).size), 160)
        # Copie de sauvegarde à jour
        self.assertTrue(os.path.exists(os.path.join(self.data.name, store.COPY_DIR, store.FILE)))

    def test_all_or_nothing(self):
        cases = [
            ({'photo': OUTSIDE, 'visage': ISOLATED, 'nom': 'X'}, 'photo-absente'),
            ({'photo': PHOTO, 'visage': '1d1d1d1d-1111-4222-8333-444444444444', 'nom': 'X'}, 'visage-absent'),
            ({'photo': PHOTO, 'visage': ISOLATED, 'nom': '  '}, 'nom-manquant'),
            ({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'x' * 201}, 'trop-long'),
            ({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X', 'commentaire': 'x' * 2001}, 'trop-long'),
        ]
        for wrong, code in cases:
            response = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Bon'}, wrong)
            self.assertEqual(code, response.get_json().get('code'), wrong)
        self.assertEqual(400, self.send({'photo': PHOTO, 'cadre': {'x': 0.98, 'y': 0, 'largeur': 0.1,
                                                                    'hauteur': 0.1}}).status_code)
        self.assertEqual('nom-manquant', self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'},
                                                   author=' ').get_json()['code'])
        self.assertEqual(400, self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'},
                                        visitor='court').status_code)
        self.assertEqual(400, self.send(*[{'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}] * 201).status_code)
        self.assertEqual([], self.stored())

    def test_share_is_checked(self):
        self.assertEqual(410, self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}, key='inconnue').status_code)
        response = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}, key='cle-protegee')
        self.assertEqual('mot-de-passe', response.get_json()['code'])
        self.assertEqual([], self.stored())

    def test_pending_limit(self):
        self.send(*[{'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}] * 200)
        with unittest.mock.patch('suggestions.MAX_PENDING', 250):
            response = self.send(*[{'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}] * 51)
        self.assertEqual('trop-de-suggestions', response.get_json()['code'])

    def test_own_suggestions_only(self):
        first = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie'}).get_json()['suggestions'][0]
        self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Jeanne'}, visitor=OTHER_VISITOR)
        mine = self.visit('miennes', {}).get_json()['suggestions']
        self.assertEqual(['Marie'], [s['nom'] for s in mine])
        # Un autre visiteur ne peut ni la changer ni la retirer
        self.assertEqual(404, self.visit('modifier', {'id': first['id'], 'nom': 'Z'}, visitor=OTHER_VISITOR).status_code)
        self.assertEqual(404, self.visit('retirer', {'id': first['id']}, visitor=OTHER_VISITOR).status_code)
        changed = self.visit('modifier', {'id': first['id'], 'nom': 'Marie Bodin', 'commentaire': 'sa tante'})
        self.assertEqual(('Marie Bodin', 'sa tante'), (changed.get_json()['suggestion']['nom'],
                                                       changed.get_json()['suggestion']['commentaire']))
        self.assertEqual(200, self.visit('retirer', {'id': first['id']}).status_code)
        self.assertEqual([], self.visit('miennes', {}).get_json()['suggestions'])
        self.assertEqual(1, len(self.stored()))

    def test_frame_of_a_signalled_face_is_corrected(self):
        frame = {'x': 0.7, 'y': 0.1, 'largeur': 0.05, 'hauteur': 0.07}
        sent = self.send({'photo': PHOTO, 'cadre': frame, 'nom': 'Marie'}).get_json()['suggestions'][0]
        moved = frame | {'x': 0.6, 'largeur': 0.08}
        changed = self.visit('modifier', {'id': sent['id'], 'nom': 'Marie', 'cadre': moved}).get_json()['suggestion']
        self.assertEqual(moved, changed['cadre'])
        self.assertEqual(moved, self.visit('miennes', {}).get_json()['suggestions'][0]['cadre'])

    def test_reviewed_suggestion_is_frozen_for_the_visitor(self):
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie'}).get_json()['suggestions'][0]
        self.review('classer', {'id': sent['id'], 'etat': 'refusee'})
        self.assertEqual([], self.visit('miennes', {}).get_json()['suggestions'])
        self.assertEqual('suggestion-traitee', self.visit('modifier', {'id': sent['id'], 'nom': 'Z'}).get_json()['code'])
        self.assertEqual(404, self.visit('retirer', {'id': sent['id']}).status_code)

    # --- La relecture ---

    def test_review_is_reserved_to_the_group(self):
        for headers in ({}, {'X-Forwarded-Groups': 'maphoto'}):
            self.assertEqual(403, self.review('compte', headers=headers).status_code)
        self.assertEqual({'attente': 0}, self.review('compte').get_json())

    def test_pending_list_reads_immich(self):
        self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie Bodin'},
                  {'photo': PHOTO, 'visage': IN_GROUP, 'nom': 'Jeanne'},
                  {'photo': PHOTO, 'visage': NAMED, 'nom': 'Odette'},
                  {'photo': PHOTO, 'cadre': {'x': 0.7, 'y': 0.1, 'largeur': 0.05, 'hauteur': 0.07}})
        self.assertEqual({'attente': 4}, self.review('compte').get_json())
        photos = self.review('liste', {'vue': 'attente'}).get_json()['photos']
        self.assertEqual(1, len(photos))
        self.assertEqual('Noces', photos[0]['titre'])
        states = [s['immich'] for s in photos[0]['suggestions']]
        self.assertEqual(['isole', 'personne', 'personne', 'a-creer'], [s['etat'] for s in states])
        self.assertEqual('Marie Joséphine Fourmond', states[2]['personneNom'])
        self.assertEqual(GROUP, states[1]['personne'])

    def test_accept_an_isolated_face(self):
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie Bodin'}).get_json()['suggestions'][0]
        response = self.review('accepter', {'id': sent['id'], 'personne': MARIE})
        self.assertEqual(200, response.status_code, response.get_json())
        self.assertEqual(('PUT', f'/api/faces/{MARIE}', {'id': ISOLATED}), FakeImmich.requests[-1])
        accepted = response.get_json()['suggestion']
        self.assertEqual(('acceptee', MARIE, 'Marie Joséphine Fourmond'),
                         (accepted['etat'], accepted['personne'], accepted['personneNom']))
        self.assertEqual({'attente': 0}, self.review('compte').get_json())

    def test_accept_with_a_new_person(self):
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie Bodin'}).get_json()['suggestions'][0]
        accepted = self.review('accepter', {'id': sent['id'], 'nouvelle': 'Marie Bodin'}).get_json()['suggestion']
        self.assertEqual('Marie Bodin', FakeImmich.people[accepted['personne']])
        self.assertEqual('Marie Bodin', accepted['personneNom'])

    def test_retry_reuses_the_person_created(self):
        # Immich refuse le rattachement après la création de la personne : le nouvel essai la reprend, sans doublon
        for item in ({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie Bodin'},
                     {'photo': PHOTO, 'cadre': {'x': 0.8, 'y': 0.1, 'largeur': 0.05, 'hauteur': 0.08}}):
            FakeImmich.reset()
            sent = self.send(item).get_json()['suggestions'][0]
            FakeImmich.failures = 1
            self.assertNotEqual(200, self.review('accepter', {'id': sent['id'], 'nouvelle': 'Marie Bodin'}).status_code)
            self.assertEqual(['Marie Bodin'], [n for n in FakeImmich.people.values() if n == 'Marie Bodin'])
            accepted = self.review('accepter', {'id': sent['id'], 'nouvelle': 'Marie Bodin'}).get_json()['suggestion']
            self.assertEqual(['Marie Bodin'], [n for n in FakeImmich.people.values() if n == 'Marie Bodin'])
            self.assertEqual(('acceptee', 'Marie Bodin'), (accepted['etat'], FakeImmich.people[accepted['personne']]))
        # Un autre nom au nouvel essai : une autre personne
        FakeImmich.reset()
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie Bodin'}).get_json()['suggestions'][0]
        FakeImmich.failures = 1
        self.review('accepter', {'id': sent['id'], 'nouvelle': 'Marie Bodin'})
        accepted = self.review('accepter', {'id': sent['id'], 'nouvelle': 'Marie Fourmond'}).get_json()['suggestion']
        self.assertEqual('Marie Fourmond', FakeImmich.people[accepted['personne']])

    def test_never_moves_a_face_that_has_a_person(self):
        for target in (NAMED, IN_GROUP):
            sent = self.send({'photo': PHOTO, 'visage': target, 'nom': 'X'}).get_json()['suggestions'][0]
            response = self.review('accepter', {'id': sent['id'], 'personne': MARIE})
            self.assertEqual(409, response.status_code)
            self.assertEqual('rattache', response.get_json()['code'])
        # Rattaché entre-temps dans Immich
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}).get_json()['suggestions'][0]
        FakeImmich.faces[PHOTO][2]['person'] = {'id': GROUP}
        self.assertEqual('rattache', self.review('accepter', {'id': sent['id'], 'personne': MARIE}).get_json()['code'])
        self.assertFalse(any(r[0] == 'PUT' for r in FakeImmich.requests))
        self.assertFalse(any(r[:2] == ('POST', '/api/people') for r in FakeImmich.requests))

    def test_accept_a_reported_face(self):
        sent = self.send({'photo': PHOTO, 'cadre': {'x': 0.7, 'y': 0.1, 'largeur': 0.05, 'hauteur': 0.07},
                          'nom': 'Louis'}).get_json()['suggestions'][0]
        self.assertEqual('personne-manquante', self.review('accepter', {'id': sent['id']}).get_json()['code'])
        adjusted = {'x': 0.71, 'y': 0.11, 'largeur': 0.04, 'hauteur': 0.06}
        accepted = self.review('accepter', {'id': sent['id'], 'personne': MARIE, 'cadre': adjusted}).get_json()['suggestion']
        created = FakeImmich.faces[PHOTO][-1]
        self.assertEqual(('manual', MARIE, 710, 88), (created['sourceType'], created['person']['id'],
                                                       created['boundingBoxX1'], created['boundingBoxY1']))
        self.assertEqual(created['id'], accepted['visage'])
        self.assertAlmostEqual(0.71, accepted['cadre']['x'])

    def test_reported_face_found_by_immich_meanwhile(self):
        sent = self.send({'photo': PHOTO, 'cadre': {'x': 0.495, 'y': 0.12, 'largeur': 0.06, 'hauteur': 0.08}}).get_json()
        sid = sent['suggestions'][0]['id']
        response = self.review('accepter', {'id': sid, 'personne': MARIE})
        self.assertEqual('visage-trouve', response.get_json()['code'])
        state = self.pending()[0]
        self.assertEqual(('nommer', ISOLATED, 'isole'), (state['sorte'], state['visage'], state['immich']['etat']))
        self.assertFalse(any(r[:2] == ('POST', '/api/faces') for r in FakeImmich.requests))

    def test_face_recreated_by_immich_is_found_again(self):
        self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Marie'})
        FakeImmich.faces[PHOTO][2]['id'] = '1e1e1e1e-1111-4222-8333-444444444444'
        state = self.pending()[0]
        self.assertEqual(('1e1e1e1e-1111-4222-8333-444444444444', 'isole'), (state['visage'], state['immich']['etat']))
        FakeImmich.faces[PHOTO].pop()
        self.assertEqual('visage-absent', self.pending()[0]['immich']['etat'])
        del FakeImmich.faces[PHOTO]
        photos = self.review('liste', {'vue': 'attente'}).get_json()['photos']
        self.assertTrue(photos[0]['absente'])
        self.assertEqual('photo-absente', photos[0]['suggestions'][0]['immich']['etat'])

    def test_classify_and_history(self):
        a, b, c = self.send({'photo': PHOTO, 'visage': IN_GROUP, 'nom': 'Jeanne Bodin', 'commentaire': 'cousine'},
                            {'photo': PHOTO, 'visage': NAMED, 'nom': 'Odette'},
                            {'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Louis'}).get_json()['suggestions']
        FakeImmich.people[GROUP] = 'Jeanne Marie Bodin'  # nommé dans Immich, après vérification du groupe
        treated = self.review('classer', {'id': a['id'], 'etat': 'traitee'}).get_json()['suggestion']
        self.assertEqual(('traitee', GROUP, 'Jeanne Marie Bodin'),
                         (treated['etat'], treated['personne'], treated['personneNom']))
        self.review('classer', {'id': b['id'], 'etat': 'refusee'})
        self.assertEqual(409, self.review('classer', {'id': b['id'], 'etat': 'traitee'}).status_code)
        self.assertEqual(400, self.review('classer', {'id': c['id'], 'etat': 'acceptee'}).status_code)
        history = self.review('liste', {'vue': 'historique'}).get_json()['photos']
        self.assertEqual({a['id'], b['id']}, {s['id'] for s in history[0]['suggestions']})
        for query, expected in (('cousine', {a['id']}), ('jeanne marie', {a['id']}), ('paul', {a['id'], b['id']}),
                                ('odette', {b['id']}), ('inconnu', set())):
            found = self.review('liste', {'vue': 'historique', 'recherche': query}).get_json()['photos']
            self.assertEqual(expected, {s['id'] for p in found for s in p['suggestions']}, query)
        # Effacer : seulement dans l'historique
        self.assertEqual(404, self.review('effacer', {'id': c['id']}).status_code)
        self.assertEqual(200, self.review('effacer', {'id': b['id']}).status_code)
        self.assertEqual(2, len(self.stored()))

    # --- « À éclaircir » ---

    def note(self, sid, faces=(ISOLATED, IN_GROUP), content='Paul ou Pierre, jumeaux', **more):
        return self.review('noter', {'id': sid, 'texte': content, 'visages': list(faces)} | more)

    def shown(self):
        """Notes vues par les visiteurs"""
        with app.app_context():
            return {f['id']: f['note'] for f in consultation.visitor_faces(PHOTO) if 'note' in f}

    def notes(self):
        body = self.review('liste', {'vue': 'a-eclaircir'}).get_json()
        found = [n for p in body['photos'] for n in p['notes']]
        self.assertEqual(len(found), body['aEclaircir'])
        return found

    def name(self, index, person, name):
        FakeImmich.people[person] = name
        FakeImmich.faces[PHOTO][index]['person'] = {'id': person}

    def test_note_is_published_then_clarified(self):
        writes = len(FakeImmich.requests)
        a, b = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Paul et Pierre', 'commentaire': 'jumeaux'},
                         {'photo': PHOTO, 'visage': IN_GROUP, 'nom': 'Pierre ou Paul'}).get_json()['suggestions']
        self.assertEqual(200, self.note(a['id']).status_code)
        self.assertEqual({ISOLATED: 'Paul ou Pierre, jumeaux', IN_GROUP: 'Paul ou Pierre, jumeaux'}, self.shown())
        self.assertFalse(any(r[0] != 'GET' for r in FakeImmich.requests[writes:]))
        self.assertEqual({'attente': 1}, self.review('compte').get_json())
        # Le visiteur ne peut plus la changer, et l'historique ne l'a pas encore
        self.assertEqual(404, self.visit('retirer', {'id': a['id']}).status_code)
        self.assertEqual([], self.review('liste', {'vue': 'historique'}).get_json()['photos'])
        self.assertEqual(404, self.review('effacer', {'id': a['id']}).status_code)
        # Une autre suggestion sur l'un des visages : la même note, complétée
        self.assertEqual('Paul ou Pierre, jumeaux', self.pending()[0]['immich']['note']['texte'])
        self.note(b['id'], content='Paul ou Pierre, nés en 1931')
        note, = self.notes()
        self.assertEqual('Paul ou Pierre, nés en 1931', note['texte'])
        self.assertEqual({a['id'], b['id']}, {s['id'] for s in note['suggestions']})
        self.assertTrue(all(f['vignette'] for f in note['visages']))
        # Un des deux nommé dans Immich : la note ne se montre plus sur lui, aussitôt ; elle reste sur l'autre
        twin = '7d7d7d7d-1111-4222-8333-444444444444'
        self.name(2, twin, 'Paul Martin')
        self.assertEqual([IN_GROUP], list(self.shown()))
        self.assertEqual({'Paul Martin', None}, {f['nom'] for f in self.notes()[0]['visages']})
        # Les deux : note close, suggestions dans l'historique avec le nom de leur visage et la note
        FakeImmich.people[GROUP] = 'Pierre Martin'
        self.assertEqual({}, self.shown())
        self.assertEqual([], self.notes())
        history = self.review('liste', {'vue': 'historique'}).get_json()['photos'][0]['suggestions']
        self.assertEqual({(a['id'], 'eclaircie', 'Paul Martin'), (b['id'], 'eclaircie', 'Pierre Martin')},
                         {(s['id'], s['etat'], s['personneNom']) for s in history})
        self.assertEqual('Paul ou Pierre, nés en 1931', history[0]['note'])
        # Effacée avec sa dernière suggestion
        self.review('effacer', {'id': a['id']})
        self.assertEqual(1, len(store.notes(self.data.name)))
        self.review('effacer', {'id': b['id']})
        self.assertEqual([], store.notes(self.data.name))

    def test_note_is_changed_and_withdrawn(self):
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Paul'}).get_json()['suggestions'][0]
        nid = self.note(sent['id']).get_json()['note']['id']
        change = {'note': nid, 'texte': 'Paul, sans doute', 'visages': [ISOLATED]}
        self.assertEqual(403, self.review('note-modifier', change, headers={}).status_code)
        self.assertEqual(200, self.review('note-modifier', change).status_code)
        self.assertEqual({ISOLATED: 'Paul, sans doute'}, self.shown())
        self.assertEqual('visages-manquants', self.review('note-modifier', change | {'visages': []}).get_json()['code'])
        self.assertEqual(200, self.review('note-retirer', {'note': nid}).status_code)
        self.assertEqual({}, self.shown())
        self.assertEqual([sent['id']], [s['id'] for s in self.pending()])
        self.assertEqual(404, self.review('note-retirer', {'note': nid}).status_code)
        self.assertEqual(200, self.review('accepter', {'id': sent['id'], 'personne': MARIE}).status_code)

    def test_note_refusals(self):
        a, b, named = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'A'}, {'photo': PHOTO, 'visage': IN_GROUP, 'nom': 'B'},
                                {'photo': PHOTO, 'visage': NAMED, 'nom': 'C'}).get_json()['suggestions']
        for sid, faces, content, code in ((a['id'], [ISOLATED, NAMED], 'x', 'visage-nomme'), (named['id'], [NAMED], 'x', 'visage-nomme'),
                                          (a['id'], [IN_GROUP], 'x', 'visages-manquants'), (a['id'], [ISOLATED], ' ', 'nom-manquant'),
                                          (a['id'], [ISOLATED], 'x' * 2001, 'trop-long'),
                                          (a['id'], [ISOLATED, '1d1d1d1d-1111-4222-8333-444444444444'], 'x', 'visage-absent')):
            self.assertEqual(code, self.note(sid, faces, content).get_json().get('code'), code)
        self.assertEqual([], self.notes())
        self.note(a['id'], [ISOLATED])
        self.assertEqual('note-existante', self.note(b['id'], [IN_GROUP, ISOLATED]).get_json()['code'])
        self.assertEqual('deja-relue', self.note(a['id'], [ISOLATED]).get_json()['code'])

    def test_noted_face_recreated_by_immich(self):
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Paul'}).get_json()['suggestions'][0]
        self.note(sent['id'], [ISOLATED])
        new = '1e1e1e1e-1111-4222-8333-444444444444'
        FakeImmich.faces[PHOTO][2]['id'] = new
        self.assertEqual([new], list(self.shown()))
        self.assertEqual([new], [f['visage'] for f in self.notes()[0]['visages']])
        # Photo retirée d'Immich : la note attend
        del FakeImmich.faces[PHOTO]
        self.assertEqual(1, len(self.notes()))

    def test_database_of_the_previous_version(self):
        sent = self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'Paul'}).get_json()['suggestions'][0]
        with closing(store.connect(self.data.name)) as connection:
            connection.executescript('ALTER TABLE suggestions DROP COLUMN note; DROP TABLE notes; DROP TABLE notes_visages;')
        self.assertEqual([sent['id']], [s['id'] for s in self.pending()])
        self.assertEqual(200, self.note(sent['id'], [ISOLATED]).status_code)

    def test_off_without_data_dir(self):
        app.config['DATA_DIR'] = ''
        self.assertEqual(503, self.send({'photo': PHOTO, 'visage': ISOLATED, 'nom': 'X'}).status_code)
        self.assertEqual({'attente': 0}, self.review('compte').get_json())


import unittest.mock  # noqa: E402

if __name__ == '__main__':
    unittest.main()
