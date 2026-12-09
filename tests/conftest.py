import pytest
from fastapi.testclient import TestClient
from server.main import create_app
from server.security import Settings

@pytest.fixture
def secured(tmp_path):
    app = create_app(Settings(tmp_path / 'state', command_seconds=.08))
    app.state.store.initialize()
    for role in ('viewer', 'operator', 'admin'):
        app.state.store.manage_user(role, role=role, password='test passphrase only')
    with TestClient(app, base_url='http://127.0.0.1:8000', client=('127.0.0.1', 1234)) as client:
        yield app, client

@pytest.fixture
def operator_client(secured):
    app, client = secured
    auth = client.get('/api/auth').json()
    client.headers.update({'Origin': 'http://127.0.0.1:8000', 'X-CSRF-Token': auth['csrf']})
    result = client.post('/api/login', json={'name': 'operator', 'password': 'test passphrase only'})
    assert result.status_code == 200
    client.headers['X-CSRF-Token'] = result.json()['csrf']
    return app, client
