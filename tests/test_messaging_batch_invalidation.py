"""Bounded messaging contract, only synthetic Core state; no provider or Discord."""
import pytest
from pydantic import ValidationError

from amora.app import AmoraCore
from amora.messaging.models import TransportInvalidationBatch
from amora.time import SimulatedClock


def payload():
    return dict(platform='discord',account_scope='primary',conversation_id='synthetic-channel',
                reason='DISCORD_MESSAGE_UPDATED',items=[{'native_message_id':'source-a','transport_revision':2},
                {'native_message_id':'source-b','transport_revision':4}])


@pytest.mark.parametrize('change',[
    {'items':[]},
    {'items':[{'native_message_id':str(i)} for i in range(101)]},
    {'items':[{'native_message_id':'same'},{'native_message_id':'same','transport_revision':2}]},
    {'items':[{'native_message_id':'a','account_scope':'other'}]},
    {'items':[{'native_message_id':'a','transport_revision':0}]},
])
def test_contract_rejects_unbounded_duplicate_or_per_item_scope(change):
    raw=payload();raw.update(change)
    with pytest.raises(ValidationError):TransportInvalidationBatch.model_validate(raw)


@pytest.fixture
def core(tmp_path,monkeypatch):
    monkeypatch.setenv('AMORA_HOME',str(tmp_path))
    core=AmoraCore.bootstrap(clock=SimulatedClock())
    try:yield core
    finally:core.close()


def test_batch_preserves_individual_revision_scope_and_replay(core):
    batch=TransportInvalidationBatch.model_validate(payload())
    def fenced(id,revision,account='primary',channel='synthetic-channel'):
        session='MSG_DISCORD_'+core.messaging._hash(account+'|'+channel)
        return core.messaging.reflections.source_invalidated(session,core.messaging._hash(id),revision)
    result=core.messaging.invalidate_transport_batch(batch)
    assert len(result['results'])==2
    assert fenced('source-a',1) and not fenced('source-a',2)
    assert fenced('source-b',3) and not fenced('source-b',4)
    assert not fenced('source-a',1,account='other')
    assert not fenced('source-a',1,channel='other')
    replay=core.messaging.invalidate_transport_batch(batch)
    assert all(r['cancelled_reflections']==r['cancelled_outbound']==0 for r in replay['results'])
    assert [r['transport_revision'] for r in replay['results']]==[2,4]
    raw=payload();raw['reason']='DISCORD_MESSAGE_BULK_DELETED'
    core.messaging.invalidate_transport_batch(TransportInvalidationBatch.model_validate(raw))
    assert fenced('source-a',1_000_000) and fenced('source-b',1_000_000)


def test_partial_failure_is_not_acknowledged_and_replay_completes(core,monkeypatch):
    batch=TransportInvalidationBatch.model_validate(payload())
    original=core.messaging.invalidate_transport
    calls=[]
    def fail_after_commit(item):
        calls.append(item.native_message_id)
        result=original(item)
        if len(calls)==1:raise OSError('synthetic lost operation acknowledgement')
        return result
    monkeypatch.setattr(core.messaging,'invalidate_transport',fail_after_commit)
    with pytest.raises(OSError):core.messaging.invalidate_transport_batch(batch)
    assert calls==['source-a']
    monkeypatch.setattr(core.messaging,'invalidate_transport',original)
    result=core.messaging.invalidate_transport_batch(batch)
    assert result['status']=='ok' and len(result['results'])==2
    session='MSG_DISCORD_'+core.messaging._hash('primary|synthetic-channel')
    assert core.messaging.reflections.source_invalidated(session,core.messaging._hash('source-b'),3)


def test_http_contract_requires_messaging_auth_and_bounds(core,monkeypatch):
    from fastapi.testclient import TestClient
    from amora.api import create_api
    from amora.security import issue_browser_token
    admin='synthetic-admin-'+'a'*40
    worker='synthetic-messaging-'+'b'*40
    monkeypatch.setenv('AMORA_SECRET_LOCAL_API_TOKEN',admin)
    monkeypatch.setenv('AMORA_MESSAGING_SERVICE_TOKEN',worker)
    path='/v1/messaging/worker/invalidate-batch'
    with TestClient(create_api(core),base_url='https://synthetic.example') as client:
        for token in ('wrong',issue_browser_token(admin,core.clock,'web')):
            assert client.post(path,json=payload(),headers={'Authorization':'Bearer '+token}).status_code in (401,403)
        headers={'Authorization':'Bearer '+worker}
        raw=payload();raw['items']*=51
        assert client.post(path,json=raw,headers=headers).status_code==422
        raw=payload();raw['items'][0]['account_scope']='other'
        assert client.post(path,json=raw,headers=headers).status_code==422
        result=client.post(path,json=payload(),headers=headers)
        assert result.status_code==200
        assert [row['transport_revision'] for row in result.json()['results']]==[2,4]
