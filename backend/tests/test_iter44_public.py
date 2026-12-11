# Iter44 public API: own text strategies, validation, tenant isolation, safe no-SSID recovery.
import json
import time
import concurrent.futures
from pathlib import Path
import pytest
import requests
from dotenv import dotenv_values
from pymongo import MongoClient

BASE = dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL'].rstrip('/')
ACCOUNTS = json.loads(Path('/app/test_reports/iter44_accounts.json').read_text())

@pytest.fixture(scope='module')
def ctx():
    sessions = []
    for a in ACCOUNTS:
        s = requests.Session()
        r = s.post(BASE+'/api/auth/login', json={k:a[k] for k in ('email','password')}, timeout=60)
        if r.status_code != 200:
            pytest.skip('Isolated account login failed')
        sessions.append(s)
    env = dotenv_values('/app/backend/.env')
    client = MongoClient(env['MONGO_URL'])
    db = client[env['DB_NAME']]
    prior_path=Path('/app/test_reports/iter44_created.json')
    prior=json.loads(prior_path.read_text()) if prior_path.exists() else {'ids':[],'projects':[]}
    db.settings.update_one({'_id':ACCOUNTS[0]['user_id']},{'$set':{'auto_trade':False,'tg_channels':[],'yt_channels':[],'focus':None}})
    c = {'a': sessions[0], 'b': sessions[1], 'uid': ACCOUNTS[0]['user_id'], 'db': db, 'ids': prior['ids'], 'projects': prior['projects']}
    yield c
    # Keep trained strategy solely for subsequent UI tests; all IDs are recorded for exact cleanup.
    Path('/app/test_reports/iter44_created.json').write_text(json.dumps({'ids':c['ids'],'projects':c['projects']}))
    client.close()

def create(c, description='', name='TEST_iter44_strategy'):
    r = c['a'].post(BASE+'/api/own/signals',json={'name':name,'description':description},timeout=60)
    assert r.status_code == 200, r.text
    c['ids'].append(r.json()['id'])
    return r.json()

def test_01_auth_and_cookies(ctx):
    me = ctx['a'].get(BASE+'/api/auth/me',timeout=60).json()
    assert me['user_id'] == ctx['uid'] and me['active_trial'] is True
    doc = ctx['db'].users.find_one({'user_id':ctx['uid']})
    assert doc['password_hash'].startswith('$2b$')
    assert all(c.secure and c.has_nonstandard_attr('HttpOnly') for c in ctx['a'].cookies)

def test_02_unauthenticated_new_endpoints():
    for path, method, body in [('/bot/recovery','get',None),('/bot/recover','post',{'confirmation':'ENABLE_ALL_CHANNELS'}),('/own/signals','get',None)]:
        r = requests.request(method,BASE+'/api'+path,json=body,timeout=60)
        assert r.status_code == 401 and r.json()['detail']

def test_03_text_train_live(ctx):
    d=create(ctx,'Только M5. CALL вверх на одну свечу, если RSI(14) < 30 и нижняя тень последней закрытой свечи > 0.5 её полного размаха. Других условий нет.','TEST_UI44_text_RSI')
    r=ctx['a'].post(BASE+f"/api/own/signals/{d['id']}/train",timeout=100)
    assert r.status_code == 200,r.text
    trained=r.json()
    Path('/app/test_reports/iter44_trained.json').write_text(json.dumps(trained,ensure_ascii=False))
    assert trained['training_source']=='text' and trained['active'] is False
    rule=trained['rules']
    assert rule['direction']=='call' and rule['expiry_candles']==1 and rule['timeframe']==300 and rule['summary']
    assert any(c['t']=='rsi' and c.get('period')==14 and c.get('v')==30 and c.get('op')=='<' for c in rule['conditions'])
    assert any(c['t']=='wick' and c.get('side')=='lower' and c.get('v')==0.5 for c in rule['conditions'])
    saved=next(x for x in ctx['a'].get(BASE+'/api/own/signals',timeout=60).json() if x['id']==d['id'])
    assert saved['rules']==rule and saved['active'] is False

def test_04_blank_and_unsupported(ctx):
    d=create(ctx)
    r=ctx['a'].post(BASE+f"/api/own/signals/{d['id']}/train",timeout=60)
    assert r.status_code==400 and r.json()['detail']
    r=ctx['a'].put(BASE+f"/api/own/signals/{d['id']}",json={'rules':{'direction':'call','conditions':[{'t':'news_sentiment'}]}},timeout=60)
    assert r.status_code==422 and r.json()['detail']
    r=ctx['a'].put(BASE+f"/api/own/signals/{d['id']}",json={'description':'x'*20000},timeout=60)
    assert r.status_code==200 and len(r.json()['description'])==20000
    r=ctx['a'].put(BASE+f"/api/own/signals/{d['id']}",json={'description':'x'*20001},timeout=60)
    assert r.status_code==422

def test_05_settings_validation_persistence(ctx):
    sid=ctx['ids'][0]
    for patch in ({'min_wr':0,'check_interval_sec':0},{'min_wr':100,'check_interval_sec':3600},{'min_wr':60,'check_interval_sec':5}):
        r=ctx['a'].put(BASE+f'/api/own/signals/{sid}',json=patch,timeout=60)
        assert r.status_code==200,r.text
        saved=next(x for x in ctx['a'].get(BASE+'/api/own/signals',timeout=60).json() if x['id']==sid)
        assert all(saved[k]==v for k,v in patch.items())
    for patch in ({'min_wr':-1},{'min_wr':101},{'check_interval_sec':-1},{'check_interval_sec':3601}):
        r=ctx['a'].put(BASE+f'/api/own/signals/{sid}',json=patch,timeout=60)
        assert r.status_code==422 and r.json()['detail']
    ctx['a'].put(BASE+f'/api/own/signals/{sid}',json={'min_wr':55,'check_interval_sec':60},timeout=60).raise_for_status()

def test_06_cross_user(ctx):
    sid=ctx['ids'][0]
    assert all(x['id']!=sid for x in ctx['b'].get(BASE+'/api/own/signals',timeout=60).json())
    for method,suffix,body in [('put','',{'active':True}),('post','/train',{}),('delete','',None),('post','/history',{})]:
        r=ctx['b'].request(method,BASE+f'/api/own/signals/{sid}'+suffix,json=body,timeout=60)
        assert r.status_code==404 and r.json()['detail']

def test_07_recovery_confirmation_subscription(ctx):
    before=ctx['db'].recovery_jobs.count_documents({'user_id':ctx['uid']})
    for body in ({},{'confirmation':'yes'},{'confirmation':'enable_all_channels'}):
        r=ctx['a'].post(BASE+'/api/bot/recover',json=body,timeout=60)
        assert r.status_code==422
    assert ctx['db'].recovery_jobs.count_documents({'user_id':ctx['uid']})==before
    uid=ACCOUNTS[1]['user_id']
    old=ctx['db'].users.find_one({'user_id':uid})['trial_until']
    try:
        ctx['db'].users.update_one({'user_id':uid},{'$set':{'trial_until':None}})
        r=ctx['b'].post(BASE+'/api/bot/recover',json={'confirmation':'ENABLE_ALL_CHANNELS'},timeout=60)
        assert r.status_code==403 and r.json()['detail']
    finally:
        ctx['db'].users.update_one({'user_id':uid},{'$set':{'trial_until':old}})

def test_08_recovery_no_ssid_preserves_state(ctx):
    uid,db=ctx['uid'],ctx['db']
    s=db.settings.find_one({'_id':uid})
    assert not s.get('po_ssid_demo') and not s.get('po_ssid_real') and not s.get('tg_session')
    projects=[]
    for n in range(2):
        r=ctx['a'].post(BASE+'/api/special/projects',json={'name':f'TEST_iter44_{n}','enabled':False},timeout=60)
        assert r.status_code==200,r.text
        pid=r.json()['id'];projects.append(pid);ctx['projects'].append(pid)
        if n: db.projects.update_one({'id':pid,'user_id':uid},{'$set':{'series_state':None,'account':'real'}})
    db.settings.update_one({'_id':uid},{'$set':{'tg_channels':[{'id':-990044,'title':'TEST_TG','real':False}], 'yt_channels':[{'id':'yt:TEST_44','url':'https://www.youtube.com/@TEST_iter44_nonexistent','title':'TEST_YT','real':False}], 'focus':{'id':'own:'+ctx['ids'][0]},'loss_block':{'until':'2099-01-01'},'vol_filter':True,'fixed_amount':3,'max_daily_loss':17}})
    preview=ctx['a'].get(BASE+'/api/bot/recovery',timeout=60)
    assert preview.status_code==200 and {x['account'] for x in preview.json()['accounts']}=={'demo','real'}
    r=ctx['a'].post(BASE+'/api/bot/recover',json={'confirmation':'ENABLE_ALL_CHANNELS'},timeout=60)
    assert r.status_code==202,r.text
    jobid=r.json()['id']
    for _ in range(30):
        job=ctx['a'].get(BASE+'/api/bot/recovery/'+jobid,timeout=60).json()
        if job['state']!='running': break
        time.sleep(.3)
    assert job['state']=='partial' and any('нет сохранённого' in w for w in job['warnings']),job
    assert ctx['b'].get(BASE+'/api/bot/recovery/'+jobid,timeout=60).status_code==404
    saved=db.settings.find_one({'_id':uid})
    assert all(c['real'] for k in ('tg_channels','yt_channels','own_channels') for c in saved[k])
    assert saved['focus'] is None and saved['loss_block'] is None and saved['limits_reset_at'] and saved['force_enable_at']
    assert (saved['po_account'],saved['vol_filter'],saved['fixed_amount'],saved['max_daily_loss'])==('demo',True,3,17)
    assert all(p['enabled'] and isinstance(p['series_state'],dict) for p in db.projects.find({'user_id':uid,'id':{'$in':projects}}))
    # Disable only our test channels immediately after validating recovery; no credentials exist.
    db.settings.update_one({'_id':uid},{'$set':{'auto_trade':False,'tg_channels':[],'yt_channels':[]}})