# Iter45 public preview API tests: no broker connect/order endpoints are called.
import io
import json
import re
import subprocess
import zipfile
from pathlib import Path
import pytest
import requests
from dotenv import dotenv_values
from pymongo import MongoClient

BASE=dotenv_values('/app/frontend/.env')['REACT_APP_BACKEND_URL'].rstrip('/')
ACCOUNTS=json.loads(Path('/app/test_reports/iter44_accounts.json').read_text())
FAKE='TEST_NOT_REAL_SESSION_45'
def frame(mode=1):return '42'+json.dumps(['auth',{'session':FAKE,'uid':454545,'isDemo':mode}])

@pytest.fixture(scope='module')
def ctx():
    sessions=[]
    for a in ACCOUNTS:
        s=requests.Session();r=s.post(BASE+'/api/auth/login',json={k:a[k] for k in ('email','password')},timeout=30)
        if r.status_code!=200:pytest.skip('Retained isolated login unavailable')
        sessions.append(s)
    env=dotenv_values('/app/backend/.env');client=MongoClient(env['MONGO_URL']);db=client[env['DB_NAME']]
    uid=ACCOUNTS[0]['user_id'];before=db.settings.find_one({'_id':uid})
    assert not before.get('po_ssid_demo') and not before.get('po_ssid_real')
    c={'a':sessions[0],'b':sessions[1],'uid':uid,'db':db,'ids':[],'strategies':[]}
    yield c
    for rid in c['ids']:db.wallet_requests.delete_one({'user_id':uid,'id':rid})
    for sid in c['strategies']:
        sessions[0].delete(BASE+'/api/own/signals/'+sid,timeout=30).raise_for_status()
    keys=('yt_ext_token_hash','yt_ext_issued')
    db.settings.update_one({'_id':uid},{'$set':{k:before[k] for k in keys if k in before},'$unset':{k:'' for k in keys if k not in before}})
    client.close()

def begin(c):
    r=c['a'].post(BASE+'/api/pocket/open-wallet/requests',timeout=30);assert r.status_code==200,r.text
    c['ids'].append(r.json()['request_id']);return r.json()['request_id']

def test_01_auth_and_public_cors(ctx):
    r=ctx['a'].get(BASE+'/api/auth/me',timeout=30)
    assert r.json()['user_id']==ctx['uid']
    assert ctx['db'].users.find_one({'user_id':ctx['uid']})['password_hash'].startswith('$2b$')
    assert all(c.secure and c.has_nonstandard_attr('HttpOnly') for c in ctx['a'].cookies)
    for origin in (BASE,'https://TEST-disallowed.invalid'):
        r=ctx['a'].get(BASE+'/api/',headers={'Origin':origin},timeout=30)
        assert r.status_code==200 and r.json()['message']=='ok'
        if origin!=BASE:assert 'Access-Control-Allow-Origin' not in r.headers
    r=requests.post(BASE+'/api/pocket/open-wallet/requests',timeout=30)
    assert r.status_code==401 and r.json()['detail']

def test_02_staging_tenant_validation_no_leaks(ctx):
    rid=begin(ctx);url=BASE+'/api/pocket/open-wallet/'+rid
    for payload in ({'ssid':{'session':FAKE}},{'ssid':FAKE*300}):
        r=ctx['a'].post(url+'/manual',json=payload,timeout=30)
        assert r.status_code==422 and FAKE not in r.text and all('input' not in e for e in r.json()['detail'])
    r=ctx['a'].post(url+'/manual',json={'ssid':frame(0)},timeout=30)
    assert r.status_code==200 and r.json()['account']=='real' and FAKE not in r.text
    d=ctx['db'].wallet_requests.find_one({'id':rid,'user_id':ctx['uid']})
    assert d.get('sealed') and FAKE not in json.dumps(d,default=str)
    assert ctx['b'].get(url,timeout=30).status_code==404
    r=ctx['b'].post(url+'/manual',json={'ssid':frame()},timeout=30)
    assert r.status_code==409 and FAKE not in r.text
    # Unconfirmed REAL is rejected before any background connect is scheduled.
    r=ctx['a'].post(url+'/connect',json={'confirm_real':False},timeout=30)
    assert r.status_code==400 and r.json()['detail']
    assert ctx['a'].get(url,timeout=30).json()['state']=='ready'

def test_03_zip_and_capture_token_ownership(ctx,tmp_path):
    r=ctx['a'].get(BASE+'/api/youtube/ext/extension.zip',params={'app':BASE},timeout=30)
    assert r.status_code==200
    z=zipfile.ZipFile(io.BytesIO(r.content));prefix='signal-hub-yt/'
    manifest=json.loads(z.read(prefix+'manifest.json'))
    assert manifest['version']=='2.2' and {'storage','tabs'}<=set(manifest['permissions'])
    bridge=next(c for c in manifest['content_scripts'] if c['js']==['app_bridge.js'])
    assert bridge['matches']==[BASE+'/*']
    config=z.read(prefix+'config.js').decode();token=json.loads(re.search(r'const TOKEN = (.+);',config)[1])
    rid=begin(ctx)
    r=requests.post(BASE+'/api/pocket/open-wallet/capture',headers={'X-Ext-Token':token},json={'request_id':rid,'ssid':frame()},timeout=30)
    assert r.status_code==200 and r.json()['state']=='ready' and FAKE not in r.text
    r=requests.post(BASE+'/api/pocket/open-wallet/capture',headers={'X-Ext-Token':'TEST_INVALID'},json={'request_id':rid,'ssid':frame()},timeout=30)
    assert r.status_code==401 and r.json()['detail']
    worker=tmp_path/'background.js';worker.write_bytes(z.read(prefix+'background.js'))
    # Node executes the actual generated worker with MOCKED chrome/storage/fetch; token is synthetic.
    result=subprocess.run(['node','/app/backend/tests/iter45_extension.cjs',str(worker),BASE],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    print(result.stdout)

def test_04_zip_origin_rejects_arbitrary_url(ctx):
    for app in ('http://example.invalid','https://example.invalid/path','https://example.invalid?url=foo','https://example.invalid@evil.invalid','https://*.invalid'):
        r=ctx['a'].get(BASE+'/api/youtube/ext/extension.zip',params={'app':app},timeout=30)
        assert r.status_code==422 and r.json()['detail']

def test_05_text_creation_config_persistence(ctx):
    d={'name':'TEST_iter45_text_only','description':'CALL на M5 при RSI(14) < 30. Экспирация одна свеча.'}
    r=ctx['a'].post(BASE+'/api/own/signals',json=d,timeout=30);assert r.status_code==200
    sid=r.json()['id'];ctx['strategies'].append(sid)
    patch={'check_interval_sec':120,'min_wr':60,'wr_filter':True}
    r=ctx['a'].put(BASE+'/api/own/signals/'+sid,json=patch,timeout=30)
    assert r.status_code==200
    saved=next(x for x in ctx['a'].get(BASE+'/api/own/signals',timeout=30).json() if x['id']==sid)
    assert saved['description']==d['description'] and saved['images']==[] and saved['active'] is False
    assert all(saved[k]==v for k,v in patch.items())
    for patch in ({'check_interval_sec':3601},{'min_wr':101}):
        r=ctx['a'].put(BASE+'/api/own/signals/'+sid,json=patch,timeout=30)
        assert r.status_code==422 and r.json()['detail']

def test_06_zip_rejects_unconfigured_https_origin(ctx):
    # Syntactically valid but unconfigured app origin must not receive the helper's cookies/SSID/token.
    r=ctx['a'].get(BASE+'/api/youtube/ext/extension.zip',params={'app':'https://TEST-unconfigured.invalid'},timeout=30)
    if r.status_code==200:
        z=zipfile.ZipFile(io.BytesIO(r.content))
        config=z.read('signal-hub-yt/config.js').decode()
        destination=json.loads(re.search(r'const APP = (.+);',config)[1])
        assert destination=='https://TEST-unconfigured.invalid'
        assert 'APP + "/api/youtube/ext/push"' in z.read('signal-hub-yt/background.js').decode()
    assert r.status_code in (400,422), 'Helper ZIP accepts arbitrary HTTPS upload destination'

def test_07_disallowed_preflight(ctx):
    r=requests.options(BASE+'/api/pocket/open-wallet/requests',headers={'Origin':'https://TEST-unconfigured.invalid','Access-Control-Request-Method':'POST','Access-Control-Request-Headers':'content-type'},timeout=30)
    assert r.status_code==400 and 'Access-Control-Allow-Origin' not in r.headers and 'Disallowed' in r.text

def test_08_text_training_live(ctx):
    r=ctx['a'].post(BASE+'/api/own/signals',json={'name':'TEST_iter45_text_train','description':'Только M5. CALL вверх на одну свечу, если RSI(14) < 30. Единственное условие.'},timeout=30)
    assert r.status_code==200
    sid=r.json()['id'];ctx['strategies'].append(sid)
    r=ctx['a'].post(BASE+'/api/own/signals/'+sid+'/train',timeout=100)
    assert r.status_code==200,r.text
    trained=r.json()
    assert trained['training_source']=='text' and trained['active'] is False and trained['images']==[]
    assert trained['rules']['direction']=='call' and trained['rules']['timeframe']==300
    assert any(c['t']=='rsi' and c.get('period')==14 and c.get('op')=='<' and c.get('v')==30 for c in trained['rules']['conditions'])
    saved=next(x for x in ctx['a'].get(BASE+'/api/own/signals',timeout=30).json() if x['id']==sid)
    assert saved['rules']==trained['rules']