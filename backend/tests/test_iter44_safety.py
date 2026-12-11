# Iter44: MOCKED broker/Telethon transport, real Mongo shared-feed pipeline, genuine AI image separately.
import asyncio
import copy
import io
import json
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0,'/app/backend')
import db as store
import ownscan, ownsig, engine, focus, hub, trade_reconcile as tr, recovery, tg_media
from tg_client import TelegramManager

@pytest.fixture(scope='module')
def loop():
    lp=asyncio.new_event_loop()
    yield lp
    lp.close()

@pytest.fixture
def isolated(loop, monkeypatch):
    uid='TEST_unit44_'+uuid.uuid4().hex[:12]
    # No broker login/constructor is ever called. Writes are restricted to this unique fixture uid.
    from motor.motor_asyncio import AsyncIOMotorClient
    client=AsyncIOMotorClient(store.os.environ['MONGO_URL'],io_loop=loop)
    db=client[store.os.environ['DB_NAME']]
    for mod in (store,ownscan,ownsig,engine,focus,tr,recovery): monkeypatch.setattr(mod,'db',db)
    po=NS(connected=True,account='demo',is_demo=True,identity='TEST_identity',client=NS(opened_deals=AsyncMock(return_value=[]),closed_deals=AsyncMock(return_value=[])),balance=AsyncMock(return_value=100),place=AsyncMock(side_effect=AssertionError('NO ORDERS')))
    monkeypatch.setattr(hub,'po_for',lambda u:po)
    monkeypatch.setattr(engine,'po_for',lambda u:po)
    monkeypatch.setattr(tr,'manager_for',lambda u,t:po)
    monkeypatch.setattr(engine,'execute',AsyncMock())
    monkeypatch.setattr(engine,'remember_open_price',AsyncMock())
    import watch
    monkeypatch.setattr(watch,'send_photo',AsyncMock())
    monkeypatch.setattr(ownsig,'candle_png',lambda *a:b'TEST_no_upload')
    monkeypatch.setattr(focus,'_apply_yt',AsyncMock())
    loop.run_until_complete(store.update_settings(uid,{'auto_trade':False,'tg_channels':[{'id':-4400,'title':'TEST_GOODTRADE','real':False,'parse_mode':'session'}]}))
    yield uid,db,po
    async def cleanup():
        for name in ('own_signals','signals','trades','session_log','channel_sessions','own_fires','tg_deliveries','projects','recovery_jobs'):
            await db[name].delete_many({'user_id':uid})
        for name in ('settings','own_scan_locks','recovery_locks'):
            await db[name].delete_one({'_id':uid})
        await db.tg_deliveries.delete_many({'_id':{'$in':[f'{uid}:-4400:{n}' for n in range(1,8)]}})
    loop.run_until_complete(cleanup())
    client.close()

def rule(): return {'direction':'call','expiry_candles':1,'conditions':[{'t':'body','op':'>','v':0.1}]}

def candles(tf=60,shift=0):
    end=int(store.now().timestamp())//tf*tf-tf+shift
    return [{'time':end-(39-i)*tf,'open':1.,'close':1.7,'high':2.,'low':0.5} for i in range(40)]

async def strategy(uid,db,**kw):
    d={'id':str(uuid.uuid4()),'user_id':uid,'name':'TEST_scan','rules':rule(),'active':True,'real':False,'timeframes':[60,300,900], 'check_interval_sec':60,'wr_filter':False,'created_at':store.iso(),**kw}
    await db.own_signals.insert_one(dict(d))
    await ownsig._sync_channel(uid,d)
    return d

def test_01_history_boundaries():
    for wr,allowed in ((54.9,False),(55,False),(55.1,True)):
        assert ownscan.history_allowed({'history':{'combos':{'EURUSD|60':{'n':5,'wr':wr}}}},'EURUSD|60') is allowed
    for h in (None,{}, {'combos':None},{'combos':{'EURUSD|60':{'n':4,'wr':100}}},{'combos':{'EURUSD|60':{'n':5,'wr':None}}}):
        assert ownscan.history_allowed({'history':h},'EURUSD|60') is False
    assert ownscan.history_allowed({'wr_filter':False},'EURUSD|60') is True
    assert ownscan.history_allowed({'min_wr':60,'history':{'combos':{'x':{'n':5,'wr':60}}}},'x') is False
    assert ownscan.history_allowed({'min_wr':60,'history':{'combos':{'x':{'n':5,'wr':60.1}}}},'x') is True

def test_02_scan_shared_feed_dedup_due(loop,isolated,monkeypatch):
    uid,db,po=isolated
    po.client.active_assets=AsyncMock(return_value=[{'symbol':'EURUSD_otc','asset_type':'currency','payout':90}])
    po.client.candles_many=AsyncMock(side_effect=lambda assets,tf,**kw:{'EURUSD_otc':candles(tf)+[{**candles(tf)[-1],'time':int(store.now().timestamp())}]})
    # Parse transport MOCKED, but ownsig.fire -> engine.process_signal -> Mongo signals are genuine.
    monkeypatch.setattr(engine,'parse_signal',AsyncMock(return_value={'is_signal':True,'asset':'EURUSD','otc':True,'direction':'call','expiry_seconds':60,'entry_time':None}))
    async def run():
        d=await strategy(uid,db,next_check_at=store.iso(store.now()+timedelta(hours=1)))
        await ownscan.scan_user(uid,[d]);assert po.client.active_assets.await_count==0
        d['next_check_at']='';await db.own_signals.update_one({'id':d['id']},{'$set':{'next_check_at':''}})
        await asyncio.gather(ownscan.scan_user(uid,[d]),ownscan.scan_user(uid,[d]))
        rows=await db.signals.find({'user_id':uid},{'_id':0}).to_list(20)
        assert len(rows)==3,rows
        assert {x['own_combo'] for x in rows}=={'EURUSD_otc|60','EURUSD_otc|300','EURUSD_otc|900'}
        assert all(x['parsed']['is_signal'] and x['own_virtual_only'] for x in rows)
        assert po.client.candles_many.await_count==3
        # A restart loses no dedup: ledger, not an in-memory variable, blocks replay.
        await ownscan.scan_user(uid,[d]);assert await db.signals.count_documents({'user_id':uid})==3
        newer=candles(60,shift=60)
        assert await ownscan.publish_once(uid,d,'EURUSD_otc',60,newer,'explore') is True
        assert await db.signals.count_documents({'user_id':uid})==4
        ledger=await db.own_fires.find({'user_id':uid}).to_list(20)
        assert all(x['status']=='sent' for x in ledger)
        for tf in (60,300,900):
            assert any(x['_id'].endswith(f':{tf}:{candles(tf)[-1]["time"]}') for x in ledger)
    loop.run_until_complete(run())

def test_03_disable_focus_disconnect_timeout(loop,isolated,monkeypatch):
    uid,db,po=isolated
    monkeypatch.setattr(ownsig,'_assets',AsyncMock(return_value=['EURUSD']))
    async def run():
        d=await strategy(uid,db)
        async def fetch(*args):
            await db.own_signals.update_one({'id':d['id']},{'$set':{'active':False}})
            return {'EURUSD':candles()}
        monkeypatch.setattr(ownsig,'_candles',fetch)
        await ownscan.scan_user(uid,[d]);assert await db.signals.count_documents({'user_id':uid})==0
        d['active']=True;await db.own_signals.update_one({'id':d['id']},{'$set':{'active':True,'next_check_at':''}})
        po.connected=False
        await ownscan.scan_user(uid,[d])
        assert (await db.own_signals.find_one({'id':d['id']}))['scan']['state']=='waiting_connection'
        po.connected=True
        monkeypatch.setattr(ownsig,'_candles',AsyncMock(side_effect=TimeoutError()))
        await ownscan.scan_user(uid,[d]);assert (await db.own_signals.find_one({'id':d['id']}))['scan']['state']=='error'
        await store.update_settings(uid,{'focus':{'id':'another'}});focus._cache.pop(uid,None)
        count=ownsig._candles.await_count
        await ownscan.scan_user(uid,[d]);assert ownsig._candles.await_count==count
    loop.run_until_complete(run())

def test_04_reconcile_matrix_idempotency(loop,isolated):
    uid,db,po=isolated
    async def run():
        base={'user_id':uid,'kind':'pocket','channel_id':-4400,'status':'error','po_trade_id':'orig','account':'demo','po_identity':'TEST_identity','asset':'EURUSD','amount':10,'expiry':60,'opened_at':store.iso(store.now()-timedelta(hours=1))}
        valid={'id':'orig','asset':'EURUSD','amount':10,'profit':8,'result':'win'}
        cases=[([],[],'pending'),([{'id':'orig'}],[],'broker_open'),([],[valid],'settled'),([{'id':'orig'}],[valid],'pending'),([],[{**valid,'profit':float('nan')}],'pending'),([],[{**valid,'asset':'GBPUSD'}],'pending'),([],[{**valid,'amount':11}],'pending'),([],[{'id':'orig'}],'pending')]
        for opened,closed,expected in cases:
            t={**base,'id':str(uuid.uuid4())};await db.trades.insert_one(dict(t))
            po.client.opened_deals=AsyncMock(return_value=opened);po.client.closed_deals=AsyncMock(return_value=closed)
            assert await tr.reconcile(uid,t)==expected
            saved=await db.trades.find_one({'id':t['id']})
            if expected=='settled':
                assert saved['profit']==8 and saved['result']=='win'
                before=saved.copy();assert await tr.reconcile(uid,saved)=='already_closed'
                assert await db.trades.find_one({'id':t['id']})==before
            elif expected=='pending': assert saved['status']=='reconciling' and saved.get('result') is None
        for mismatch in ('account','identity','timeout'):
            t={**base,'id':str(uuid.uuid4())};await db.trades.insert_one(dict(t))
            if mismatch=='account':po.account='real'
            elif mismatch=='identity':po.identity='DIFFERENT'
            else:po.client.opened_deals=AsyncMock(side_effect=TimeoutError())
            assert await tr.reconcile(uid,t)=='pending'
            po.account='demo';po.identity='TEST_identity'
        active={**base,'id':str(uuid.uuid4()),'status':'open','opened_at':store.iso()};await db.trades.insert_one(dict(active))
        assert await tr.reconcile(uid,active)=='active'
        assert await tr.pending_channel(uid,-4400) is True
        msg=await engine.run_real({'uid':uid,'channel_id':-4400},{},await store.get_settings(uid))
        assert 'неподтверждённая' in msg
        po.place.assert_not_awaited()
    loop.run_until_complete(run())

def test_05_recovery_concurrent_lock(loop,isolated):
    from fastapi import BackgroundTasks
    uid,db,po=isolated
    async def run():
        u={'user_id':uid,'trial_until':store.iso(store.now()+timedelta(days=3))}
        task1,task2=BackgroundTasks(),BackgroundTasks()
        results=await asyncio.gather(recovery.start(recovery.Confirm(confirmation='ENABLE_ALL_CHANNELS'),task1,u),recovery.start(recovery.Confirm(confirmation='ENABLE_ALL_CHANNELS'),task2,u),return_exceptions=True)
        ids=[r['id'] for r in results if isinstance(r,dict)]
        assert ids and len(set(ids))==1
        assert await db.recovery_jobs.count_documents({'user_id':uid})==1
        assert len(task1.tasks)+len(task2.tasks)==1
        assert len([r for r in results if not isinstance(r,dict) and getattr(r,'status_code',None)!=409])==0
    loop.run_until_complete(run())

def chart_png():
    im=Image.new('RGB',(850,440),'#101820');draw=ImageDraw.Draw(im);font=ImageFont.load_default(size=28)
    draw.text((24,15),'EUR/USD OTC     M5',font=font,fill='white')
    for i in range(24):
        x=35+i*26;y=210+(i%5)*13
        draw.line((x,y-30,x,y+60),fill='#00ef80',width=2);draw.rectangle((x-6,y,x+6,y+35),fill='#00ef80')
    draw.text((30,365),'BUY / SELL buttons - chart context only',font=ImageFont.load_default(size=20),fill='white')
    buf=io.BytesIO();im.save(buf,format='PNG');return buf.getvalue()

def test_06_real_ai_chart_context(loop):
    out=loop.run_until_complete(tg_media.read_images([chart_png()],''))
    Path('/app/test_reports/iter44_image_ai.json').write_text(json.dumps(out,ensure_ascii=False))
    assert str(out.get('asset','')).replace('/','').replace(' OTC','')=='EURUSD',out
    assert out.get('otc') is True and not out.get('ambiguous') and not out.get('signal_text'),out

def test_07_telegram_media_transport_session(loop,isolated,monkeypatch):
    uid,db,po=isolated
    # Telethon event/download and OCR response MOCKED; actual delivery/session/shared feed are not mocked.
    calls=[]
    async def read(images,caption,focus=False):
        calls.append((images,caption,focus));return {'asset':'EURUSD','otc':True,'direction':'call','signal_text':'','visible_text':'EUR/USD OTC','ambiguous':False}
    monkeypatch.setattr(tg_media,'read_images',read)
    manager=TelegramManager();manager.uid=uid;manager.channels={-4400}
    manager.client=NS(download_media=AsyncMock(side_effect=lambda m,**k:f'img{m.id}'.encode()))
    manager.on_message=lambda text,cid,**kw:engine.process_signal(uid,text,cid,**kw)
    def event(n,text='',photo=True,group=None,doc=False):
        m=NS(id=n,raw_text=text,photo=photo,document=NS(mime_type='image/png') if doc else None,grouped_id=group,date=store.now(),file=NS(size=100))
        return NS(chat_id=-4400,raw_text=text,message=m)
    async def run():
        await asyncio.gather(manager._handler(event(2,group=99)),manager._handler(event(1,group=99)))
        assert calls[0][0]==[b'img1',b'img2']
        sess=await db.channel_sessions.find_one({'user_id':uid,'channel_key':'-4400'})
        assert sess['asset']=='EURUSD' and sess['otc'] is True
        rows=await db.signals.find({'user_id':uid}).to_list(20)
        assert len(rows)==1 and rows[0]['image_context_only'] and rows[0]['status']=='ignored'
        await manager._handler(event(1,group=99));assert await db.signals.count_documents({'user_id':uid})==1
        await manager._handler(event(3,'Открыл покупку 1 мин',False))
        row=await db.signals.find_one({'user_id':uid,'tg_message_ids':[3]})
        assert row['parsed']['asset']=='EURUSD' and row['parsed']['direction']=='call',row
        await manager._handler(event(4,photo=False,doc=True))
        await manager._handler(event(5,'EUR/USD OTC',True))
        # Main read + mandatory focused re-read because a caption is present.
        assert len(calls)==4 and calls[-1][2] is True and calls[-1][0]==[b'img5']
        for n,side in ((6,'download'),(7,'parse')):
            if side=='download':manager.client.download_media=AsyncMock(side_effect=ValueError('TEST_bad_download'))
            else:
                manager.client.download_media=AsyncMock(return_value=chart_png())
                monkeypatch.setattr(tg_media,'read_images',AsyncMock(side_effect=ValueError('TEST_bad_parse')))
            await manager._handler(event(n,'CALL NOW'))
            row=await db.signals.find_one({'user_id':uid,'tg_message_ids':[n]})
            # Image failed but caption "CALL NOW" exists → signal is NOT error,
            # it proceeds with text parsing. Image error is recorded in image_note.
            assert row['image_status']=='error'
            assert row['status']!='error','caption should fall through to text parsing'
        po.place.assert_not_awaited()
    loop.run_until_complete(run())

def test_08_nonfinite_settlement_amount_rejected():
    t={'po_trade_id':'orig','asset':'EURUSD','amount':10}
    assert tr.settlement({'id':'orig','asset':'EURUSD','amount':float('nan'),'profit':8,'result':'win'},t) is None

def test_09_special_expiry_preserves_live():
    t={'opened_at':store.iso(store.now()-timedelta(seconds=200)),'expiry_seconds':900}
    assert tr.overdue(t) is False

def test_10_recovery_gate_rechecked_before_order(loop,isolated,monkeypatch):
    uid,db,po=isolated
    # A scheduled entry passes the first gate, then recovery starts while it awaits fire_wait.
    async def run():
        await store.update_settings(uid,{'auto_trade':True,'notify_pocket':False,'red_skip':False})
        await db.users.insert_one({'user_id':uid,'trial_until':store.iso(store.now()+timedelta(days=1))})
        async def start_recovery_during_wait(p):await store.update_settings(uid,{'recovery_running_until':store.iso(store.now()+timedelta(minutes=1))})
        monkeypatch.setattr(engine,'fire_wait',start_recovery_during_wait)
        monkeypatch.setattr(engine,'check_streak',AsyncMock())
        monkeypatch.setattr(engine,'daily_guard',AsyncMock(return_value=None))
        monkeypatch.setattr(engine,'channel_guard',AsyncMock(return_value=None))
        monkeypatch.setattr(engine,'place_any',AsyncMock(side_effect=RuntimeError('TEST_no_actual_order')))
        ctx={'uid':uid,'channel_id':-4400,'ch':None,'channel':'TEST','sig_id':'TEST_'+uuid.uuid4().hex,'real_enabled':True,'mult':1}
        p={'asset':'EURUSD','po_asset':'EURUSD','direction':'call','expiry_seconds':60}
        try:
            await engine.run_real(ctx,p,await store.get_settings(uid))
            engine.place_any.assert_not_awaited()
        finally:await db.users.delete_one({'user_id':uid})
    loop.run_until_complete(run())

def test_11_recovery_history_and_active_preserved(loop,isolated):
    uid,db,po=isolated
    po.connected=False
    async def run():
        d=await strategy(uid,db,active=False)
        active={'id':str(uuid.uuid4()),'user_id':uid,'kind':'pocket','status':'open','channel_id':-4400,'account':'demo','asset':'EURUSD','amount':10,'opened_at':store.iso(),'expiry':900,'po_trade_id':'TEST_active'}
        unknown={**active,'id':str(uuid.uuid4()),'status':'error','opened_at':store.iso(store.now()-timedelta(hours=2)),'po_trade_id':'TEST_unknown'}
        closed={**active,'id':str(uuid.uuid4()),'status':'closed','profit':8,'result':'win'}
        local={**active,'id':str(uuid.uuid4()),'kind':'virtual','opened_at':store.iso(store.now()-timedelta(hours=3))}
        for t in (active,unknown,closed,local):await db.trades.insert_one(dict(t))
        job={'id':str(uuid.uuid4()),'user_id':uid,'state':'running','started_at':store.iso()};await db.recovery_jobs.insert_one(dict(job))
        await recovery.run(uid,job['id'])
        actual=await db.recovery_jobs.find_one({'id':job['id']})
        assert actual['state']=='partial' and actual['counts']['pending']==1 and actual['counts']['active']==1
        assert await db.trades.count_documents({'user_id':uid})==4
        assert (await db.trades.find_one({'id':closed['id']}))['profit']==8
        assert (await db.trades.find_one({'id':active['id']}))['status']=='open'
        assert (await db.trades.find_one({'id':unknown['id']}))['status']=='reconciling'
        reset=await db.trades.find_one({'id':local['id']});assert reset['status']=='error' and reset['reset_at'] and reset.get('result') is None
        po.place.assert_not_awaited()
    loop.run_until_complete(run())

def test_12_history_policy_through_shared_pipeline(loop,isolated,monkeypatch):
    uid,db,po=isolated
    monkeypatch.setattr(ownsig,'_assets',AsyncMock(return_value=['EURUSD']))
    monkeypatch.setattr(ownsig,'_candles',AsyncMock(return_value={'EURUSD':candles()}))
    monkeypatch.setattr(engine,'parse_signal',AsyncMock(return_value={'is_signal':True,'asset':'EURUSD','otc':False,'direction':'call','expiry_seconds':60,'entry_time':None}))
    async def run():
        d=await strategy(uid,db,wr_filter=True,timeframes=[60])
        for hist,threshold,expected in ((None,55,0),({'n':4,'wr':100},55,0),({'n':5,'wr':None},55,0),({'n':5,'wr':54.9},55,0),({'n':5,'wr':55},55,0),({'n':5,'wr':55.1},55,1),({'n':5,'wr':60},60,0),({'n':5,'wr':60.1},60,1)):
            history={'combos':{'EURUSD|60':hist}} if hist else None
            # New fixture strategy per case prevents the prior candle dedup from masking admission results.
            candidate=await strategy(uid,db,wr_filter=True,timeframes=[60],min_wr=threshold,history=history)
            before=await db.signals.count_documents({'user_id':uid})
            await ownscan.scan_user(uid,[candidate])
            assert await db.signals.count_documents({'user_id':uid})==before+expected
            if hist is None:
                assert (await db.own_signals.find_one({'id':candidate['id']}))['scan']['state']=='waiting_history'
        candidate=await strategy(uid,db,wr_filter=False,timeframes=[60],history=None)
        before=await db.signals.count_documents({'user_id':uid})
        await ownscan.scan_user(uid,[candidate])
        assert await db.signals.count_documents({'user_id':uid})==before+1
        po.place.assert_not_awaited()
    loop.run_until_complete(run())