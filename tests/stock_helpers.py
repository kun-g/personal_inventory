"""Physical inventory fixtures shared by movement, merge and audit tests."""
from test_app import H, payload


def make_item(client, location, **extra):
    body = payload(client, location)
    body.update(model='DEV-1', condition='usable', identity='confirmed', unit='块')
    body.update(extra)
    created = client.post('/api/items', json=body, headers=H)
    assert created.status_code == 201, created.json
    return created.json


def current_item(client, item):
    return next(row for row in client.get('/api/items').json if row['id'] == item['id'])


