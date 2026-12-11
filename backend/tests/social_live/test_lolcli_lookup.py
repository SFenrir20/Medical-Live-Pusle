from test_dm_send import CRM, auth, graph, hear, meta  # noqa: F401, F811

from livepulse.modules.crm import lolcli


async def test_lookup_reports_rows_empty_unavailable_and_invalid_dni(env, meta, graph, monkeypatch):  # noqa: F811
    client, _ = env
    conversation = await hear(client)
    url = f'{CRM}/conversations/{conversation}/citas'
    rows = [{'site': 'Ate', 'date': '2026-12-11T10:00:00', 'status': 'Atendido'}]
    calls = []

    def lookup(dni):
        calls.append(dni)
        return rows

    monkeypatch.setattr(lolcli, 'appointments', lookup)
    response = await client.post(url, headers=auth('sup'), json={'dni': '01234567'})
    assert response.json() == {'appointments': rows}
    assert calls == ['01234567']
    assert (await client.post(url, headers=auth('sup'), json={'dni': '123'})).status_code == 422
    rows.clear()
    assert (await client.post(url, headers=auth('sup'), json={'dni': '01234567'})).json() == {'appointments': []}

    def unavailable(dni):
        raise lolcli.LookupUnavailable()

    monkeypatch.setattr(lolcli, 'appointments', unavailable)
    assert (await client.post(url, headers=auth('sup'), json={'dni': '01234567'})).status_code == 503
