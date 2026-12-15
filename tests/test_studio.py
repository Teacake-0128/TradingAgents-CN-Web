# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
import sqlite3
import pytest


@pytest.fixture
def studio(tmp_path, monkeypatch):
    import web.app as web
    monkeypatch.setitem(web.app.config,'RUNS_DATA_DIR',str(tmp_path))
    return web.get_run_manager(), web.app.test_client()


def remove(client, key):
    return client.delete('/api/runs/'+key, headers={'X-Discard-Run':key})


@pytest.mark.parametrize('status',['completed','running','pausing'])
def test_protect_stored_run(studio,status):
    m,c=studio
    key=m.store.create({'ticker':'600963'},status=status)['run_id']
    assert remove(c,key).status_code==409
    assert m.store.load(key)['status']==status


@pytest.mark.parametrize('legacy',[True,False])
def test_delete_one_thread_only(studio,legacy):
    m,c=studio
    folder=m.data_dir/'checkpoints'
    folder.mkdir(exist_ok=True)
    tid='a'*16
    extra={'legacy':True,'source_thread_id':tid,'source_ticker':'600963','run_id':'legacy_'+tid} if legacy else {'checkpoint_thread_id':tid}
    key=m.store.create({'ticker':'600963'},status='paused',**extra)['run_id']
    with sqlite3.connect(folder/'600963.db') as conn:
        for t in ('checkpoints','writes'):
            conn.execute(f'CREATE TABLE {t}(thread_id TEXT)')
            conn.executemany(f'INSERT INTO {t} VALUES (?)',[(tid,),('keep',)])
        conn.commit()
        assert c.delete('/api/runs/'+key).status_code==400
        with m.store.lease(key):
            assert remove(c,key).status_code==409
        assert remove(c,key).status_code==204
        for t in ('checkpoints','writes'):
            assert conn.execute(f'SELECT thread_id FROM {t}').fetchall()==[('keep',)]
    assert c.get('/api/runs/'+key).status_code==404
    assert remove(c,key).status_code==404
    with pytest.raises(RuntimeError):
        m.start(key,lambda _:None)


def test_shared_and_archived_data(studio):
    m,c=studio
    a,b=[m.store.create({'ticker':'ABC'},checkpoint_thread_id='abc')['run_id'] for _ in range(2)]
    assert remove(c,a).status_code==409
    assert c.get('/api/runs/'+a+'/sections').status_code==404
    m.store.update(b,status='completed',report_sections={'market_report':'正文'},execution_config={'private':'secret'})
    assert c.get('/api/runs/'+b+'/sections').json=={'sections':{'market_report':'正文'}}
    assert remove(c,a).status_code==204
    assert m.store.load(b)['report_sections']['market_report']=='正文'
