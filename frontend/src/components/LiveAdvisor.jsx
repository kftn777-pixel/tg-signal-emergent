import { useState, useEffect } from "react";
import { Bot, X } from "lucide-react";

function market(rows,key,now){
  const values=[];
  for(let i=rows.length-1;i>=0 && values.length<31;i--){
    const r=rows[i], age=now-Date.parse(r?.time);
    if(r?.vol_source==="background" && age>=-60000 && age<3600000 && Number.isFinite(r[key])){
      if(!values.length && age>180000) return "нет свежих данных";
      values.push(r[key]);
    }
  }
  if(!values.length) return "нет свежих данных";
  const [last,...prev]=values;
  const avg=prev.reduce((a,b)=>a+b,0)/prev.length;
  return last.toFixed(3)+"%"+(prev.length>=10 && avg>0 ? " · "+(last>=avg?"+":"")+Math.round(100*(last/avg-1))+"% к среднему за "+prev.length+" замеров":"");
}

export default function LiveAdvisor({status,stats,trades,updated}){
  const [open,show]=useState(false);
  const [bubble,hint]=useState(false);
  const [index,select]=useState(0);
  const [now,tick]=useState(Date.now);
  const [mute,silence]=useState(()=>{try{return localStorage.getItem("advisorMuted")==="1"}catch{return false}});
  useEffect(()=>{
    const timer=setInterval(()=>tick(Date.now()),5000);
    const close=e=>{if(e.key==="Escape"){show(false);hint(false)}};
    window.addEventListener("keydown",close);
    return ()=>{clearInterval(timer);window.removeEventListener("keydown",close)};
  },[]);
  useEffect(()=>{
    if(open||mute)return;
    let timeout;
    const remind=()=>{
      if(document.hidden)return;
      select(i=>i+1);hint(true);
      timeout=setTimeout(()=>hint(false),20000);
    };
    const timer=setInterval(remind,900000);
    return ()=>{clearInterval(timer);clearTimeout(timeout)};
  },[open,mute]);
  const fresh=status && stats && now-updated<20000;
  const rows=Array.isArray(stats?.equity)?stats.equity:[];
  const otc=market(rows,"vol_otc",now), regular=market(rows,"vol_market",now);
  const p=status?.pocket;
  const tips=[];
  if(!fresh) tips.push("Жду обновления панели. Если данные не появятся, проверьте соединение и обновите страницу.");
  else {
    if(!status.telegram?.authorized) tips.push("Проверьте авторизацию Telegram для получения сигналов.");
    if(!p?.connected) tips.push("Проверьте подключение Pocket Option. Виртуальная сделка сама по себе не подтверждает исполнение ордера.");
    if(!status.auto_trade) tips.push("Автоторговля выключена. При проверке сигналов учитывайте это отдельно от результатов симуляции.");
    if([otc,regular].some(v=>v.startsWith("нет"))) tips.push("Есть пропуски котировок. Проверьте время последнего замера в разделе волатильности.");
    for(const account of ["demo","real"]){
      const orders=(Array.isArray(trades)?trades:[]).filter(t=>t?.kind==="pocket" && t.account===account && t.status==="closed" && Number.isFinite(t.profit));
      if(!orders.length)continue;
      const sum=a=>a.reduce((s,t)=>s+t.profit,0);
      const extra=orders.filter(t=>t.overlap);
      tips.push(account.toUpperCase()+" · Закрыто в ленте: "+orders.length+". Результат: "+sum(orders).toFixed(2)+". Перекрытия: "+extra.length+" на "+sum(extra).toFixed(2)+". "+(extra.length && sum(extra)<0?"Сравните на Demo те же сигналы без перекрытий.":"Сравните результат по каналам при одинаковой ставке на Demo.")+(orders.length<30?" Выборка мала.":""));
    }
    if(!tips.length || !tips.some(t=>t.includes("Закрыто"))) tips.push("В текущей ленте мало данных об исполнении. Сверьте закрытые ордера Demo и Real с сигналами по паре и времени.");
    tips.push("Сравните на Demo результаты при BBW выше и ниже среднего для одной пары и канала. Учитывайте сумму каждой сделки и перекрытия.");
  }
  const i=index%tips.length;
  return <aside className="fixed bottom-4 right-4 z-50 flex flex-col items-end gap-2 text-sm text-zinc-200">
    {(open||bubble)&&<section className="rounded-2xl border border-zinc-700 bg-zinc-950 p-4 shadow-2xl space-y-3 overflow-y-auto" style={{width:"min(360px,calc(100vw - 32px))",maxHeight:"calc(100dvh - 110px)"}}>
      <div className="flex items-center justify-between"><strong className="text-emerald-300">Советник</strong><button aria-label="Закрыть советника" onClick={()=>{show(false);hint(false)}}><X size={18}/></button></div>
      {open&&fresh&&<div className="text-xs space-y-2">
        <p>Панель · {new Date(updated).toLocaleTimeString()} · Telegram {status.telegram?.authorized?"✓":"—"} · Pocket {p?.connected?"✓":"—"}</p>
        <p>Автоторговля {status.auto_trade?"включена":"выключена"}</p>
        <p>BBW OTC · {otc}</p><p>BBW вне OTC · {regular}</p>
      </div>}
      <p className="rounded-xl bg-zinc-900 p-3">{tips[i]}</p>
      {open?<><div className="flex justify-between text-xs gap-2">
        <button className="text-emerald-300" onClick={()=>select(index+1)}>Далее · {i+1}/{tips.length}</button>
        <button onClick={()=>{silence(!mute);try{localStorage.setItem("advisorMuted",mute?"0":"1")}catch{}}}>{mute?"Включить подсказки":"Подсказки каждые 15 мин ✓"}</button></div>
        <details className="text-xs text-zinc-400"><summary className="cursor-pointer">Как работает система</summary><p className="mt-2">Бот распознаёт сообщения Telegram и проверяет условия входа. Для исполнения нужны подключение и разрешение торговли. Советник анализирует текущую ленту по типу счёта, включая разные каналы. Фоновая ширина полос Боллинджера (BBW) измеряется по опорному инструменту, который может отличаться от пары сделки. BBW не показывает вероятность выигрыша. Подсказки работают в открытой вкладке, не меняют настройки и не гарантируют прибыль.</p></details></>:<button onClick={()=>{show(true);hint(false)}}>Подробнее →</button>}
    </section>}
    <button id="live-advisor-toggle" title="Советник" aria-label="Советник" aria-expanded={open} onClick={()=>{show(!open);hint(false);select(0)}} className="relative rounded-full bg-emerald-300 text-zinc-950 p-3 shadow-lg"><Bot size={26}/><span className={"absolute top-0 right-0 rounded-full border-2 border-zinc-950 w-3 h-3 "+(fresh?"bg-green-400 motion-safe:animate-pulse":"bg-amber-400")}/></button>
  </aside>
}