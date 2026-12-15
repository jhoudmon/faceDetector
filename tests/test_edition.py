"""Tests de l'édition des photos d'Immich (edition.py) et de la base des rangs (store.py), face à un faux Immich lancé
dans le test, lancés dans l'image :

    docker run --rm -v ./tests:/app/tests:ro facedetector-essai python -m unittest discover -s tests -v

Le faux Immich reproduit ce que les essais du 15/12/2026 ont montré sur Immich 3.4.2 avec la clé « édition » : album, frise,
photo, original, visages et recherche de personnes lus ; personne créée sans nom (non masquée) ; visage créé à la main
(201, sans identifiant en retour, origine « manual ») ; renommer une personne refusé (403).
"""

import io
import json
import os
import sqlite3
import tempfile
import threading
import unicodedata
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
PHOTO_ID = 'bc2fabd4-6eae-4d96-9b6f-d58d58fe8b02'
OTHER_ID = '0e0e0e0e-1111-4222-8333-444444444444'
FOREIGN_ID = '0f0f0f0f-1111-4222-8333-444444444444'
MARIE = '7a7a7a7a-1111-4222-8333-444444444444'
JEANNE = '7b7b7b7b-1111-4222-8333-444444444444'
GROUP = '7c7c7c7c-1111-4222-8333-444444444444'
FACE_A = '1a1a1a1a-1111-4222-8333-444444444444'
FACE_B = '1b1b1b1b-1111-4222-8333-444444444444'
MEMBER = {'X-Forwarded-Groups': 'maphoto,maphoto-partage'}


def jpeg():
    buffer = io.BytesIO()
    Image.new('RGB', (40, 30), 'white').save(buffer, format='JPEG')
    data = buffer.getvalue()
    xmp = consultation.XMP_HEADER + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"/>'
    return data[:2] + b'\xff\xe1' + (len(xmp) + 2).to_bytes(2, 'big') + xmp + data[2:]


def plain(text):
    return unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()


def face(fid, x1, y1, x2, y2, person=None, name='', source='machine-learning'):
    return {'id': fid, 'imageWidth': 1000, 'imageHeight': 800, 'boundingBoxX1': x1, 'boundingBoxY1': y1,
            'boundingBoxX2': x2, 'boundingBoxY2': y2, 'sourceType': source,
            'person': {'id': person, 'name': name} if person else None}


class FakeImmich(BaseHTTPRequestHandler):
    requests = []
    faces = {}
    people = {}
    counter = 0

    @classmethod
    def reset(cls):
        cls.requests = []
        cls.faces = {PHOTO_ID: [face(FACE_A, 100, 100, 150, 160, MARIE, 'Marie Joséphine Fourmond'),
                                face(FACE_B, 300, 100, 350, 160, GROUP)]}
        cls.people = {MARIE: 'Marie Joséphine Fourmond', JEANNE: 'Jeanne Bodin', GROUP: ''}
        cls.counter = 0

    def log_message(self, *args):
        pass

    def reply(self, status, body=None, content_type='application/json'):
        data = json.dumps(body).encode() if content_type == 'application/json' else body
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorised(self):
        return self.headers.get('x-api-key') in (EDIT_KEY, READ_KEY)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        FakeImmich.requests.append(('GET', url.path, query))
        if not self.authorised():
            return self.reply(401, {'message': 'Invalid API key'})
        parts = url.path.split('/')
        if url.path == f'/api/albums/{ALBUM_ID}':
            return self.reply(200, {'id': ALBUM_ID, 'albumName': 'Mariage de 1958'})
        if url.path == '/api/timeline/buckets':
            return self.reply(200, [{'timeBucket': '1958-06-01', 'count': 2}])
        if url.path == '/api/timeline/bucket':
            return self.reply(200, {'id': [PHOTO_ID, OTHER_ID], 'isImage': [True, False], 'isTrashed': [False, False]})
        if url.path == f'/api/assets/{PHOTO_ID}':
            return self.reply(200, {'id': PHOTO_ID, 'type': 'IMAGE', 'width': 1000, 'height': 800,
                                    'exifInfo': {'description': 'Mariage  de Jeanne\net Louis https://exemple.test/x'}})
        if url.path == f'/api/assets/{PHOTO_ID}/original':
            return self.reply(200, jpeg(), 'image/jpeg')
        if url.path == f'/api/assets/{PHOTO_ID}/thumbnail':
            return self.reply(200, b'RIFF....WEBP', 'image/webp')
        if url.path == f'/api/people/{MARIE}/thumbnail':
            return self.reply(200, b'\xff\xd8\xff vignette', 'image/jpeg')
        if url.path == '/api/faces':
            photo = query.get('id', [''])[0]
            if photo not in FakeImmich.faces:
                return self.reply(400, {'message': 'Not found or no asset.read access'})
            return self.reply(200, [f | ({'person': {'id': f['person']['id'], 'name': FakeImmich.people[f['person']['id']]}}
                                         if f['person'] else {}) for f in FakeImmich.faces[photo]])
        if url.path == '/api/people':
            # Comme Immich : nom sans accents ni majuscules (f_unaccent)
            word = plain(query.get('name', [''])[0])
            found = [{'id': pid, 'name': name} for pid, name in FakeImmich.people.items()
                     if name and word in plain(name)]
            return self.reply(200, {'people': found, 'total': len(found)})
        if len(parts) > 3 and parts[2] == 'assets':
            return self.reply(400, {'message': 'Not found or no asset.read access'})
        return self.reply(404, {'message': 'Not found'})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])) or b'{}')
        FakeImmich.requests.append(('POST', url.path, body))
        if self.headers.get('x-api-key') != EDIT_KEY:
            return self.reply(403, {'message': 'Missing required permission'})
        if url.path == '/api/people':
            FakeImmich.counter += 1
            pid = f'9{FakeImmich.counter:07d}-1111-4222-8333-444444444444'
            FakeImmich.people[pid] = body.get('name', '')
            return self.reply(201, {'id': pid, 'name': body.get('name', ''), 'isHidden': False})
        if url.path == '/api/faces':
            if body['assetId'] not in FakeImmich.faces or body['personId'] not in FakeImmich.people:
                return self.reply(400, {'message': 'Not found or no asset.update access'})
            if body['x'] < 0:
                return self.reply(500, {'message': 'erreur'})
            FakeImmich.counter += 1
            fid = f'5{FakeImmich.counter:07d}-1111-4222-8333-444444444444'
            FakeImmich.faces[body['assetId']].append(
                face(fid, body['x'], body['y'], body['x'] + body['width'], body['y'] + body['height'],
                     body['personId'], source='manual'))
            return self.reply(201, None)
        return self.reply(404, {'message': 'Not found'})


class EditionTest(unittest.TestCase):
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

    def post(self, path, body, headers=MEMBER):
        return self.client.post(f'/edition/{path}', json=body, headers=headers)

    def rows_in_base(self):
        with sqlite3.connect(os.path.join(self.data.name, store.FILE)) as connection:
            return dict(connection.execute('SELECT visage, rang FROM rangs').fetchall())

    # --- Accès ---

    def test_reserved_to_the_group(self):
        for headers in ({}, {'X-Forwarded-Groups': 'maphoto'}, {'X-Forwarded-Groups': 'maphoto-partage-bis'}):
            response = self.post('ouvrir', {'lien': f'https://photos.exemple.test/albums/{ALBUM_ID}'}, headers)
            self.assertEqual(403, response.status_code)
        self.assertEqual([], FakeImmich.requests)
        self.assertEqual(200, self.post('ouvrir', {'lien': f'https://photos.exemple.test/albums/{ALBUM_ID}'},
                                        {'X-Forwarded-Groups': '/maphoto-partage'}).status_code)

    def test_off_without_the_edit_key(self):
        app.config['IMMICH_EDIT_KEY'] = ''
        self.assertEqual(404, self.post('ouvrir', {'lien': 'x'}).status_code)

    def test_tool_declares_edition_for_the_group_only(self):
        def declaration(headers):
            page = self.client.get('/', headers=headers).get_data(as_text=True)
            start = page.index('id="photos-de-groupe-en-ligne">') + len('id="photos-de-groupe-en-ligne">')
            return json.loads(page[start:page.index('</script>', start)])
        self.assertNotIn('edition', declaration({}))
        self.assertNotIn('consultation', declaration({}))
        self.assertEqual('/edition', declaration(MEMBER)['edition'])
        self.assertEqual('https://photos.exemple.test', declaration(MEMBER)['immich'])
        self.assertEqual('/consultation', declaration(MEMBER)['consultation'])
        app.config['IMMICH_EDIT_KEY'] = ''
        self.assertNotIn('edition', declaration(MEMBER))
        self.assertIn('consultation', declaration(MEMBER))

    # --- Ouvrir ---

    def test_open_an_album(self):
        response = self.post('ouvrir', {'lien': f'https://photos.exemple.test/albums/{ALBUM_ID}'})
        self.assertEqual({'type': 'album', 'titre': 'Mariage de 1958', 'photos': [PHOTO_ID]}, response.get_json())
        self.assertTrue(all(r[0] == 'GET' for r in FakeImmich.requests))

    def test_open_a_photo(self):
        for link in (f'https://photos.exemple.test/photos/{PHOTO_ID}',
                     f'https://photos.exemple.test/albums/{ALBUM_ID}/photos/{PHOTO_ID}'):
            response = self.post('ouvrir', {'lien': link})
            self.assertEqual({'type': 'photo', 'titre': None, 'photos': [PHOTO_ID]}, response.get_json())

    def test_refuses_other_links(self):
        for link in ('https://ailleurs.test/albums/' + ALBUM_ID, 'http://photos.exemple.test/albums/' + ALBUM_ID,
                     'https://photos.exemple.test/people/' + MARIE, 'https://photos.exemple.test/photos/../admin', 42):
            response = self.post('ouvrir', {'lien': link})
            self.assertEqual(400, response.status_code, link)
            self.assertEqual('pas-un-lien', response.get_json()['code'])
        self.assertEqual([], FakeImmich.requests)

    def test_photo_not_owned(self):
        response = self.post('ouvrir', {'lien': f'https://photos.exemple.test/photos/{FOREIGN_ID}'})
        self.assertEqual(404, response.status_code)
        self.assertEqual('introuvable', response.get_json()['code'])

    # --- Visages ---

    def test_faces_of_a_photo(self):
        photo = self.post('visages', {'photos': [PHOTO_ID]}).get_json()['photos'][0]
        self.assertTrue(photo['lisible'])
        self.assertEqual('jpeg', photo['format'])
        self.assertEqual(1, len(photo['blocs']))
        self.assertEqual('Mariage de Jeanne et Louis', photo['titre'])
        self.assertEqual((1000, 800), (photo['largeur'], photo['hauteur']))
        marie, group = photo['visages']
        self.assertEqual({'id': FACE_A, 'nom': 'Marie Joséphine Fourmond', 'personne': MARIE, 'manuel': False,
                          'rang': None}, {k: marie[k] for k in ('id', 'nom', 'personne', 'manuel', 'rang')})
        self.assertAlmostEqual(0.1, marie['x'])
        self.assertEqual(('', GROUP), (group['nom'], group['personne']))

    def test_unreadable_photo_does_not_stop_the_others(self):
        photos = self.post('visages', {'photos': [FOREIGN_ID, PHOTO_ID]}).get_json()['photos']
        self.assertEqual([False, True], [p['lisible'] for p in photos])

    def test_original_and_person_thumbnail(self):
        response = self.post('photo', {'photo': PHOTO_ID})
        self.assertEqual('image/jpeg', response.mimetype)
        self.assertTrue(response.get_data().startswith(b'\xff\xd8'))
        self.assertEqual(200, self.post('vignette', {'personne': MARIE}).status_code)
        self.assertEqual('image/webp', self.post('vignette', {'photo': PHOTO_ID}).mimetype)
        self.assertEqual(400, self.post('vignette', {'personne': '../admin'}).status_code)

    # --- Personnes ---

    def test_search_people_by_common_words(self):
        found = self.post('personnes', {'nom': 'Marie Bodin'}).get_json()['personnes']
        self.assertEqual([('Jeanne Bodin', 1), ('Marie Joséphine Fourmond', 1)],
                         [(p['nom'], p['motsCommuns']) for p in found])
        found = self.post('personnes', {'nom': 'marie FOURMOND'}).get_json()['personnes']
        self.assertEqual(('Marie Joséphine Fourmond', 2), (found[0]['nom'], found[0]['motsCommuns']))
        self.assertEqual(['Marie Joséphine Fourmond'],
                         [p['nom'] for p in self.post('personnes', {'nom': 'Jose'}).get_json()['personnes']])

    # --- Enregistrer ---

    def frame(self, x, y, **extra):
        return {'x': x, 'y': y, 'largeur': 0.05, 'hauteur': 0.075} | extra

    def test_save_faces_and_rows(self):
        response = self.post('enregistrer', {'photo': PHOTO_ID, 'visages': [
            self.frame(0.5, 0.1, personne=MARIE, rang=2),
            self.frame(0.6, 0.1, nouvelle='  Paul Martin ', rang=2),
            self.frame(0.7, 0.1),
        ], 'rangs': [{'visage': FACE_A, 'rang': 1}, {'visage': FACE_B, 'rang': 1}]})
        self.assertEqual(200, response.status_code)
        result = response.get_json()
        self.assertEqual([True, True, True], [v['ok'] for v in result['visages']])
        self.assertEqual(4, result['rangs'])
        created = [r[2] for r in FakeImmich.requests if r[:2] == ('POST', '/api/faces')]
        self.assertEqual({'assetId': PHOTO_ID, 'personId': MARIE, 'imageWidth': 1000, 'imageHeight': 800,
                          'x': 500, 'y': 80, 'width': 50, 'height': 60}, created[0])
        people = [r[2] for r in FakeImmich.requests if r[:2] == ('POST', '/api/people')]
        self.assertEqual([{'name': 'Paul Martin'}, {}], people)
        rows = self.rows_in_base()
        self.assertEqual({FACE_A: 1, FACE_B: 1}, {k: v for k, v in rows.items() if k in (FACE_A, FACE_B)})
        self.assertEqual([2, 2], sorted(v for k, v in rows.items() if k not in (FACE_A, FACE_B)))
        # Copie cohérente pour la sauvegarde
        with sqlite3.connect(os.path.join(self.data.name, store.COPY_DIR, store.FILE)) as copy:
            self.assertEqual(4, copy.execute('SELECT count(*) FROM rangs').fetchone()[0])
        # Relecture : les rangs gardés reviennent avec les visages
        faces = self.post('visages', {'photos': [PHOTO_ID]}).get_json()['photos'][0]['visages']
        self.assertEqual([1, 1, 2, 2, None], [f['rang'] for f in faces])
        self.assertEqual([False, False, True, True, True], [f['manuel'] for f in faces])

    def test_one_failure_does_not_stop_the_others(self):
        result = self.post('enregistrer', {'photo': PHOTO_ID, 'visages': [
            self.frame(0.5, 0.1, personne=JEANNE), self.frame(0.6, 0.1, personne='9f9f9f9f-1111-4222-8333-444444444444'),
            self.frame(0.7, 0.1, personne=JEANNE)]}).get_json()
        self.assertEqual([True, False, True], [v['ok'] for v in result['visages']])
        self.assertIn('introuvable', result['visages'][1]['message'])

    def test_refuses_bad_requests(self):
        for wrong in ({'photo': PHOTO_ID, 'visages': [self.frame(0.98, 0.1)]},
                      {'photo': PHOTO_ID, 'visages': [self.frame(0.5, 0.1, personne='x')]},
                      {'photo': PHOTO_ID, 'visages': [self.frame(0.5, 0.1, nouvelle='x' * 201)]},
                      {'photo': PHOTO_ID, 'visages': [self.frame(0.5, 0.1, rang=0)]},
                      {'photo': PHOTO_ID, 'visages': [{'x': 0.5}]},
                      {'photo': PHOTO_ID, 'visages': [self.frame(0.1, 0.1)] * 501},
                      {'photo': PHOTO_ID, 'rangs': [{'visage': 'inconnu', 'rang': 1}]},
                      {'photo': 'pas-une-photo'}):
            self.assertEqual(400, self.post('enregistrer', wrong).status_code)
        self.assertFalse([r for r in FakeImmich.requests if r[0] == 'POST'])

    # --- Rangs gardés ---

    def test_row_follows_a_recreated_face(self):
        self.post('enregistrer', {'photo': PHOTO_ID, 'rangs': [{'visage': FACE_A, 'rang': 3}]})
        # Immich recrée le visage (détection relancée) : nouvel identifiant, même place
        renewed = '1c1c1c1c-1111-4222-8333-444444444444'
        FakeImmich.faces[PHOTO_ID][0] = face(renewed, 98, 102, 152, 158, MARIE)
        # Le visiteur le voit déjà avec son rang ; l'ouverture dans l'outil rattache le rang au nouvel identifiant
        self.assertEqual(3, self.visitor_rows()[renewed])
        self.assertEqual(3, self.post('visages', {'photos': [PHOTO_ID]}).get_json()['photos'][0]['visages'][0]['rang'])
        self.assertEqual({renewed: 3}, self.rows_in_base())

    def test_row_of_a_deleted_face_is_removed(self):
        self.post('enregistrer', {'photo': PHOTO_ID, 'rangs': [{'visage': FACE_B, 'rang': 2}]})
        del FakeImmich.faces[PHOTO_ID][1]
        self.post('visages', {'photos': [PHOTO_ID]})
        self.assertEqual({}, self.rows_in_base())

    def visitor_rows(self):
        faces = consultation.immich_faces
        with app.test_request_context():
            return store.rows_of(self.data.name, PHOTO_ID, faces(PHOTO_ID))

    def test_title_without_links(self):
        self.assertEqual('Mariage de Jeanne et Louis', consultation.title_of('Mariage  de Jeanne\n\tet Louis'))
        self.assertEqual('Noces d\'or', consultation.title_of('Noces d\'or — https://exemple.test/a?b=c www.x.fr'))
        self.assertEqual('', consultation.title_of('https://exemple.test'))


if __name__ == '__main__':
    unittest.main()
