"""Impostazioni per Google: testi, domande frequenti, descrizioni delle foto."""
import asyncio


def test_defaults_are_public(client, auth):
    seo = client.get('/api/villa/info').json()['seo']
    assert seo['title'] == '' and len(seo['faq']) >= 5 and set(seo['faq'][0]) == {'q', 'a'}


def test_save_and_validate(client, auth):
    put = lambda body: client.put('/api/admin/settings', headers=auth, json=body)   # noqa: E731
    r = put({'seo_title': '  Casa   vista lago ', 'seo_description': 'a\nb', 'seo_faq': [{'q': ' Animali? ', 'a': ' Sì '}],
             'seo_google_code': '<meta name="google-site-verification" content="abc_DEF-1234567" />'})
    assert r.status_code == 200
    seo = client.get('/api/villa/info').json()['seo']
    assert seo == {'title': 'Casa vista lago', 'description': 'a b', 'google_code': 'abc_DEF-1234567',
                   'faq': [{'q': 'Animali?', 'a': 'Sì'}]}
    for bad in ({'seo_title': 'x' * 91}, {'seo_faq': [{'q': 'Vuota?', 'a': ' '}]}, {'seo_google_code': '"><script>'}):
        assert put(bad).status_code == 422
    assert put({'seo_faq': []}).status_code == 200
    assert client.get('/api/villa/info').json()['seo']['faq'] == []
    assert client.put('/api/admin/settings', json={'seo_title': 'x'}).status_code in (401, 403)


def test_brand_images_visible_to_google(client):
    assert 'x-robots-tag' not in client.get('/api/brand/logo-192.png').headers
    assert 'noindex' in client.get('/api/villa/info').headers['x-robots-tag']


def test_photo_alt(client, auth, mongo):
    base = {'url': 'https://x.test/a.jpg', 'public_id': 'p', 'category': 'rooms'}
    mongo.gallery.insert_many([{**base, 'id': 'a'}, {**base, 'id': 'b', 'alt': ''}])
    r = client.patch('/api/admin/gallery/a', headers=auth, json={'alt': 'Camera'})
    assert r.status_code == 200 and r.json()['alt'] == 'Camera'
    assert {g['id']: g['alt'] for g in client.get('/api/gallery').json()} == {'a': 'Camera', 'b': ''}
