"""Tests du relais de consultation (consultation.py), face à un faux Immich lancé dans le test, lancés dans l'image :

    docker run --rm -v ./tests:/app/tests:ro facedetector-essai python -m unittest discover -s tests -v

Le faux Immich reproduit ce que l'essai du 14/12/2026 a montré sur Immich 3.4.2 : description du partage protégée par le
mot de passe (cookie immich_shared_link_token), mais albums et fichiers ouverts par la clé seule ; liste des photos d'un
album par la frise (périodes puis colonnes) ; original refusé (404) sans téléchargement permis, vignette servie.
"""

import io
import json
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import consultation
from app import app

ALBUM_ID = '26f665d1-05ed-42d5-8524-3d654c173791'
JPEG_ID = 'ea050299-4884-4ead-8ce9-5cc6ba69e1c0'
PNG_ID = '0a0a0a0a-1111-4222-8333-444444444444'
VIDEO_ID = '0b0b0b0b-1111-4222-8333-444444444444'
TRASHED_ID = '0c0c0c0c-1111-4222-8333-444444444444'
UNKNOWN_ID = '0d0d0d0d-1111-4222-8333-444444444444'
TOKEN = 'aGFzaC1kdS1qZXRvbg%3D%3D'
XMP = '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF/></x:xmpmeta>'.encode()


def jpeg_with_xmp():
    buffer = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new('RGB', (40, 30), 'white').save(buffer, format='JPEG', exif=exif)
    data = buffer.getvalue()
    main = consultation.XMP_HEADER + XMP
    extended = consultation.EXTENDED_XMP_HEADER + b'0' * 32 + (3).to_bytes(4, 'big') + (0).to_bytes(4, 'big') + b'abc'
    segments = b''.join(b'\xff\xe1' + (len(s) + 2).to_bytes(2, 'big') + s for s in (main, extended))
    return data[:2] + segments + data[2:]


def png_with_xmp():
    buffer = io.BytesIO()
    Image.new('RGB', (40, 30), 'white').save(buffer, format='PNG')
    data = buffer.getvalue()
    payload = consultation.PNG_XMP_KEYWORD + b'\0\0\0\0' + XMP
    import zlib
    chunk = len(payload).to_bytes(4, 'big') + b'iTXt' + payload + zlib.crc32(b'iTXt' + payload).to_bytes(4, 'big')
    at = 8 + 25  # après la signature et l'en-tête IHDR
    return data[:at] + chunk + data[at:]


FILES = {JPEG_ID: ('image/jpeg', jpeg_with_xmp()), PNG_ID: ('image/png', png_with_xmp())}

SHARES = {
    'cle-album': {'type': 'ALBUM', 'album': {'id': ALBUM_ID, 'albumName': 'Mariage de Jeanne et Louis'},
                  'allowDownload': True, 'password': '', 'expiresAt': '2027-01-31T00:00:00.000Z'},
    'cle-protegee': {'type': 'ALBUM', 'album': {'id': ALBUM_ID, 'albumName': 'Protégé'}, 'allowDownload': True,
                     'password': 'x', 'motDePasse': 'essai'},
    'cle-sans-telechargement': {'type': 'ALBUM', 'album': {'id': ALBUM_ID, 'albumName': 'Vue'}, 'allowDownload': False,
                                'password': ''},
    'cle-photos': {'type': 'INDIVIDUAL', 'assets': [{'id': JPEG_ID, 'type': 'IMAGE'}, {'id': VIDEO_ID, 'type': 'VIDEO'}],
                   'allowDownload': True, 'password': ''},
}
SLUGS = {'mariage-1958': 'cle-album'}
API_KEY = 'cleApiLectureSeule'
FACE_ID = '1f1f1f1f-1111-4222-8333-444444444444'
# Visages d'Immich (GET /api/faces, clé d'API) : cadres en pixels de l'image redressée, comme Immich 3.4.2
FACES = {JPEG_ID: [
    {'id': FACE_ID, 'imageWidth': 1000, 'imageHeight': 724, 'boundingBoxX1': 47, 'boundingBoxY1': 345,
     'boundingBoxX2': 74, 'boundingBoxY2': 380, 'person': {'name': ' Marie Curie '}},
    {'id': '2f2f2f2f-1111-4222-8333-444444444444', 'imageWidth': 1000, 'imageHeight': 724, 'boundingBoxX1': 100,
     'boundingBoxY1': 300, 'boundingBoxX2': 130, 'boundingBoxY2': 340, 'person': None},
    {'id': 'pas-un-identifiant', 'imageWidth': 1000, 'imageHeight': 724, 'boundingBoxX1': 1, 'boundingBoxY1': 1,
     'boundingBoxX2': 2, 'boundingBoxY2': 2},
    {'id': '3f3f3f3f-1111-4222-8333-444444444444', 'imageWidth': 0, 'imageHeight': 724, 'boundingBoxX1': 1,
     'boundingBoxY1': 1, 'boundingBoxX2': 2, 'boundingBoxY2': 2},
]}


class FakeImmich(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def share(self, query):
        key = query.get('key', [None])[0] or SLUGS.get(query.get('slug', [None])[0])
        return key, SHARES.get(key)

    def reply(self, status, body=None, content_type='application/json', headers=()):
        data = json.dumps(body).encode() if content_type == 'application/json' else body
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        FakeImmich.requests.append((self.command, url.path, query, self.headers.get('Cookie')))
        if url.path == '/api/faces':
            if self.headers.get('x-api-key') != API_KEY:
                return self.reply(401, {'message': 'Invalid API key'})
            if query.get('id', [None])[0] not in FACES:
                return self.reply(400, {'message': 'Not found or no asset.read access'})
            return self.reply(200, FACES[query['id'][0]])
        key, share = self.share(query)
        if share is None:
            return self.reply(401, {'message': 'Invalid share key'})
        if url.path == '/api/shared-links/me':
            if share.get('motDePasse') and self.headers.get('Cookie') != f'immich_shared_link_token={TOKEN}':
                return self.reply(401, {'message': 'Password required'})
            return self.reply(200, {k: v for k, v in share.items() if k != 'motDePasse'} | {'key': key})
        # La clé seule suffit ici, mot de passe ou non (comme Immich 3.4.2)
        if url.path == '/api/timeline/buckets':
            return self.reply(200, [{'timeBucket': '2026-12-01', 'count': 2}, {'timeBucket': '1958-06-01', 'count': 3}])
        if url.path == '/api/timeline/bucket':
            if query['timeBucket'] == ['2026-12-01']:
                return self.reply(200, {'id': [JPEG_ID, VIDEO_ID], 'isImage': [True, False], 'isTrashed': [False, False]})
            return self.reply(200, {'id': [PNG_ID, TRASHED_ID, UNKNOWN_ID], 'isImage': [True, True, True],
                                    'isTrashed': [False, True, False]})
        photo = url.path.split('/')[3] if url.path.startswith('/api/assets/') else None
        if url.path.endswith('/thumbnail') and photo in FILES:
            return self.reply(200, b'RIFF....WEBP', 'image/webp')
        if url.path.endswith('/original'):
            if not share['allowDownload'] or photo not in FILES:
                return self.reply(404, {'message': 'Not found'})
            return self.reply(200, *reversed(FILES[photo]))
        return self.reply(404, {'message': 'Not found'})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        FakeImmich.requests.append((self.command, url.path, query, body))
        key, share = self.share(query)
        if url.path == '/api/shared-links/login':
            if share is None:
                return self.reply(401, {'message': 'Invalid share key'})
            if body.get('password') != share.get('motDePasse'):
                return self.reply(401, {'message': 'Invalid password'})
            return self.reply(201, {'type': share['type']},
                              headers=[('Set-Cookie', f'immich_shared_link_token={TOKEN}; Path=/; HttpOnly; Secure')])
        return self.reply(404, {'message': 'Not found'})


class ConsultationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeImmich)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        app.config['IMMICH_URL'] = f'http://127.0.0.1:{self.server.server_address[1]}'
        app.config['IMMICH_PUBLIC_URL'] = 'https://photos.exemple.test'
        app.config['IMMICH_API_KEY'] = API_KEY
        FakeImmich.requests = []
        self.client = app.test_client()

    def tearDown(self):
        app.config['IMMICH_URL'] = ''
        app.config['IMMICH_PUBLIC_URL'] = ''
        app.config['IMMICH_API_KEY'] = ''

    def post(self, path, body):
        return self.client.post(f'/consultation/{path}', json=body)

    def share(self, partage, jeton=None):
        body = {'partage': partage}
        if jeton:
            body['jeton'] = jeton
        return self.post('partage', body)

    # --- Le partage ---

    def test_album_from_a_pasted_link(self):
        response = self.share({'lien': 'https://photos.exemple.test/share/cle-album'})
        self.assertEqual(200, response.status_code)
        self.assertEqual('no-store', response.headers['Cache-Control'])
        self.assertEqual({'partage': {'cle': 'cle-album'}, 'type': 'album', 'titre': 'Mariage de Jeanne et Louis',
                          'expiration': '2027-01-31T00:00:00.000Z', 'protege': False, 'telechargement': True,
                          'photos': [JPEG_ID, PNG_ID, UNKNOWN_ID]}, response.get_json())

    def test_short_name_link(self):
        response = self.share({'lien': 'https://photos.exemple.test/s/mariage-1958'})
        self.assertEqual({'slug': 'mariage-1958'}, response.get_json()['partage'])
        me = FakeImmich.requests[0]
        self.assertEqual({'slug': ['mariage-1958']}, me[2])

    def test_individual_photos(self):
        body = self.share({'cle': 'cle-photos'}).get_json()
        self.assertEqual(('photos', None, [JPEG_ID]), (body['type'], body['titre'], body['photos']))

    def test_only_links_of_the_declared_immich(self):
        for link in ('https://ailleurs.test/share/cle-album', 'http://photos.exemple.test/share/cle-album',
                     'https://photos.exemple.test/albums/cle-album', 'https://photos.exemple.test:8443/share/cle-album',
                     'https://photos.exemple.test/share/../../api', 'pas un lien'):
            response = self.share({'lien': link})
            self.assertEqual((400, 'pas-un-lien'), (response.status_code, response.get_json()['code']), link)
        self.assertEqual([], FakeImmich.requests)

    def test_unknown_or_expired_link(self):
        response = self.share({'cle': 'cle-inconnue'})
        self.assertEqual((410, 'lien-expire'), (response.status_code, response.get_json()['code']))
        self.assertIn('Demandez un nouveau lien', response.get_json()['message'])

    def test_malformed_request(self):
        self.assertEqual(400, self.post('partage', {}).status_code)
        self.assertEqual(400, self.client.post('/consultation/partage', data='x').status_code)
        self.assertEqual(405, self.client.get('/consultation/partage').status_code)

    def test_too_many_photos(self):
        limit = consultation.MAX_PHOTOS
        consultation.MAX_PHOTOS = 4
        try:
            response = self.share({'cle': 'cle-album'})
        finally:
            consultation.MAX_PHOTOS = limit
        self.assertEqual((422, 'trop-de-photos'), (response.status_code, response.get_json()['code']))

    def test_immich_unreachable(self):
        app.config['IMMICH_URL'] = 'http://127.0.0.1:9'
        response = self.share({'cle': 'cle-album'})
        self.assertEqual((503, 'indisponible'), (response.status_code, response.get_json()['code']))

    def test_disabled_without_immich(self):
        app.config['IMMICH_URL'] = ''
        self.assertEqual(404, self.share({'cle': 'cle-album'}).status_code)

    def test_tool_declares_the_relay_only_when_enabled(self):
        # Fabrication des liens : groupe maphoto-partage seulement (groupes transmis par oauth2-proxy)
        member = {'X-Forwarded-Groups': 'maphoto,maphoto-partage'}
        self.assertIn('"consultation": "/consultation"', self.client.get('/', headers=member).get_data(as_text=True))
        self.assertNotIn('"consultation": "/consultation"', self.client.get('/').get_data(as_text=True))
        app.config['IMMICH_URL'] = ''
        self.assertNotIn('"consultation": "/consultation"', self.client.get('/', headers=member).get_data(as_text=True))

    def test_consultation_page(self):
        response = self.client.get('/voir')
        self.assertEqual(200, response.status_code)
        page = response.get_data(as_text=True)
        self.assertIn('<script type="application/json" id="photos-de-groupe-consultation">'
                      '{"relais": "/consultation"}</script></head>', page)
        self.assertNotIn('id="photos-de-groupe-en-ligne">', page)
        self.assertEqual('noindex, nofollow', response.headers['X-Robots-Tag'])
        self.assertEqual('no-referrer', response.headers['Referrer-Policy'])
        app.config['IMMICH_URL'] = ''
        self.assertEqual(404, self.client.get('/voir').status_code)

    # --- Mot de passe ---

    def test_protected_share_needs_the_password(self):
        response = self.share({'cle': 'cle-protegee'})
        self.assertEqual((401, 'mot-de-passe'), (response.status_code, response.get_json()['code']))

    def test_wrong_password(self):
        response = self.post('connexion', {'partage': {'cle': 'cle-protegee'}, 'motDePasse': 'faux'})
        self.assertEqual((401, 'mot-de-passe-faux'), (response.status_code, response.get_json()['code']))
        response = self.post('connexion', {'partage': {'cle': 'cle-protegee'}})
        self.assertEqual((401, 'mot-de-passe-faux'), (response.status_code, response.get_json()['code']))

    def test_password_gives_a_token_that_opens_the_share(self):
        response = self.post('connexion', {'partage': {'cle': 'cle-protegee'}, 'motDePasse': 'essai'})
        self.assertEqual({'jeton': TOKEN}, response.get_json())
        self.assertEqual(('POST', '/api/shared-links/login', {'password': 'essai'}),
                         (FakeImmich.requests[0][0], FakeImmich.requests[0][1], FakeImmich.requests[0][3]))
        body = self.share({'cle': 'cle-protegee'}, TOKEN).get_json()
        self.assertTrue(body['protege'])
        self.assertEqual(3, len(body['photos']))

    def test_password_on_an_unknown_share(self):
        response = self.post('connexion', {'partage': {'cle': 'cle-inconnue'}, 'motDePasse': 'essai'})
        self.assertEqual((410, 'lien-expire'), (response.status_code, response.get_json()['code']))

    def test_key_alone_does_not_open_a_protected_share(self):
        """Immich ouvrirait les fichiers avec la clé seule : le relais exige le jeton pour toute demande."""
        for path, body in (('xmp', {'photos': [JPEG_ID]}), ('vignette', {'photos': [JPEG_ID]}),
                           ('photo', {'photos': [JPEG_ID]})):
            response = self.post(path, {'partage': {'cle': 'cle-protegee'}} | body)
            self.assertEqual(401, response.status_code, path)
            self.assertNotIn('/original', [r[1][-9:] for r in FakeImmich.requests])
        self.assertEqual(200, self.post('photo', {'partage': {'cle': 'cle-protegee'}, 'jeton': TOKEN,
                                                  'photos': [JPEG_ID]}).status_code)

    # --- Photos ---

    def test_xmp_blocks(self):
        response = self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': [JPEG_ID, PNG_ID, UNKNOWN_ID]})
        self.assertEqual(200, response.status_code)
        jpeg, png, unknown = response.get_json()['photos']
        self.assertEqual(('jpeg', 2, 6), (jpeg['format'], len(jpeg['blocs']), jpeg['orientation']))
        import base64
        self.assertEqual(consultation.XMP_HEADER + XMP, base64.b64decode(jpeg['blocs'][0]))
        self.assertTrue(base64.b64decode(jpeg['blocs'][1]).startswith(consultation.EXTENDED_XMP_HEADER))
        self.assertEqual(('png', 1, None), (png['format'], len(png['blocs']), png['orientation']))
        self.assertTrue(base64.b64decode(png['blocs'][0]).endswith(XMP))
        self.assertEqual({'id': UNKNOWN_ID, 'lisible': False, 'visages': [], 'titre': ''}, unknown)

    # --- Visages d'Immich ---

    def test_immich_faces_come_with_the_metadata(self):
        jpeg, png = self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': [JPEG_ID, PNG_ID]}).get_json()['photos']
        named, unnamed = jpeg['visages']
        self.assertEqual({'id': FACE_ID, 'nom': 'Marie Curie'}, {k: named[k] for k in ('id', 'nom')})
        for got, expected in zip((named['x'], named['y'], named['largeur'], named['hauteur']),
                                 (0.047, 345 / 724, 0.027, 35 / 724)):
            self.assertAlmostEqual(expected, got)
        self.assertEqual('', unnamed['nom'])
        self.assertEqual([], png['visages'])  # Immich refuse cette photo à la clé : aucun visage, sans erreur
        faces = [r for r in FakeImmich.requests if r[1] == '/api/faces']
        self.assertEqual(2, len(faces))
        self.assertNotIn('key', faces[0][2])  # la clé du partage ne va pas avec la clé d'API

    def test_immich_faces_only_for_photos_of_the_share(self):
        """Photo hors du partage (original refusé par le partage) : ses visages ne sont pas demandés."""
        photo = self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': [UNKNOWN_ID]}).get_json()['photos'][0]
        self.assertEqual([], photo['visages'])
        self.assertNotIn('/api/faces', [r[1] for r in FakeImmich.requests])

    def test_without_api_key_no_immich_faces(self):
        app.config['IMMICH_API_KEY'] = ''
        jpeg = self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': [JPEG_ID]}).get_json()['photos'][0]
        self.assertEqual(([], 2), (jpeg['visages'], len(jpeg['blocs'])))
        self.assertNotIn('/api/faces', [r[1] for r in FakeImmich.requests])

    def test_refused_api_key_gives_no_faces(self):
        app.config['IMMICH_API_KEY'] = 'cleRevoquee'
        jpeg = self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': [JPEG_ID]}).get_json()['photos'][0]
        self.assertEqual([], jpeg['visages'])

    def test_api_key_file(self):
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.key') as file:
            file.write(API_KEY + '\n')
            file.flush()
            self.assertEqual(API_KEY, consultation.read_api_key(file.name))
        self.assertEqual('', consultation.read_api_key('/inexistant/immich.key'))
        self.assertEqual('', consultation.read_api_key(''))

    def test_xmp_batch_is_bounded(self):
        ids = [JPEG_ID] * (consultation.MAX_XMP_BATCH + 1)
        self.assertEqual(400, self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': ids}).status_code)
        self.assertEqual(400, self.post('xmp', {'partage': {'cle': 'cle-album'}, 'photos': ['../me']}).status_code)

    def test_metadata_are_read_up_to_the_image_only(self):
        """Le fichier coupé juste après le début de l'image se lit en entier : rien n'est lu au-delà."""
        data = jpeg_with_xmp()
        sos = data.index(b'\xff\xda')
        self.assertEqual(2, len(consultation.read_xmp(io.BytesIO(data[:sos + 2]))[1]))
        png = png_with_xmp()
        idat = png.index(b'IDAT')
        self.assertEqual(1, len(consultation.read_xmp(io.BytesIO(png[:idat + 4]))[1]))
        self.assertIsNone(consultation.read_xmp(io.BytesIO(b'GIF89a')))
        self.assertIsNone(consultation.read_xmp(io.BytesIO(data[:20])))

    def test_exif_orientation(self):
        big_endian = b'MM\0\x2a\0\0\0\x08\0\x01' + b'\x01\x12\0\x03\0\0\0\x01\0\x08\0\0' + b'\0\0\0\0'
        self.assertEqual(8, consultation.exif_orientation(big_endian))
        self.assertIsNone(consultation.exif_orientation(b'XX'))
        self.assertIsNone(consultation.exif_orientation(b'II\x2a\0\xff\0\0\0'))

    def test_original_is_relayed_unchanged(self):
        response = self.post('photo', {'partage': {'cle': 'cle-album'}, 'photos': [JPEG_ID]})
        self.assertEqual((200, 'image/jpeg', 'no-store'),
                         (response.status_code, response.mimetype, response.headers['Cache-Control']))
        self.assertEqual(FILES[JPEG_ID][1], response.get_data())

    def test_thumbnail(self):
        response = self.post('vignette', {'partage': {'cle': 'cle-album'}, 'photos': [JPEG_ID]})
        self.assertEqual((200, 'image/webp'), (response.status_code, response.mimetype))
        self.assertEqual({'key': ['cle-album'], 'size': ['thumbnail']}, FakeImmich.requests[-1][2])

    def test_download_not_allowed(self):
        share = {'partage': {'cle': 'cle-sans-telechargement'}, 'photos': [JPEG_ID]}
        self.assertFalse(self.share(share['partage']).get_json()['telechargement'])
        for path in ('xmp', 'photo'):
            response = self.post(path, share)
            self.assertEqual((403, 'telechargement'), (response.status_code, response.get_json()['code']), path)
        self.assertEqual(200, self.post('vignette', share).status_code)

    def test_photo_not_in_the_share(self):
        response = self.post('photo', {'partage': {'cle': 'cle-album'}, 'photos': [UNKNOWN_ID]})
        self.assertEqual((404, 'photo-introuvable'), (response.status_code, response.get_json()['code']))


if __name__ == '__main__':
    unittest.main()
