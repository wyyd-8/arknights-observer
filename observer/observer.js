const el = id => document.getElementById(id);
const node = (tag, text, cls) => {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (cls) item.className = cls;
  return item;
};
const dateFormat = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const clockFormat = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const date = t => dateFormat.format(t*1000);
const clock = t => clockFormat.format(t*1000);
const phases = {2:'轮选',3:'休整',4:'战斗',5:'联防',6:'领袖战',7:'终局'};
const moves = new Set(['移动','换位','转向','阵容更新']);
const isDamageNotice = text => /^(?:对领袖伤害超过 \d+%|干员伤害达到 [\d,]+)$/.test(text);
const pair = (label,value,cls='') => {
  const row=node('div',null,'pair '+cls);
  row.append(node('span',label),node('span',value));
  return row;
};
const empty = msg => node('p',msg,'empty');
const notice = msg => { el('notice').hidden=!msg; el('notice').textContent=msg; };
const mobile = window.MobileObserver;
const pendingMobile = new Map();
let requestNumber = 0;
if (mobile) {
  el('app-version').textContent = 'v'+JSON.parse(mobile.deviceState()).version;
  el('exit').hidden = true;
  window.mobileReply = (id,status,mime,encoded) => {
    const done = pendingMobile.get(id);
    if (!done) return;
    pendingMobile.delete(id);
    const data = Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
    done(new Response(data,{status,headers:{'Content-Type':mime}}));
  };
}
function request(path, options) {
  if (!mobile || options.method !== 'POST') return fetch(path,options);
  return new Promise(resolve => {
    const id = ++requestNumber;
    pendingMobile.set(id,resolve);
    mobile.post(id,path,options.body);
  });
}
async function api(path, data) {
  const options = data===undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)};
  const response = await request(path,options);
  const result = await response.json();
  if(!response.ok) throw Error(result.error || '请求失败');
  return result;
}
const linkedGame=Number(new URLSearchParams(location.search).get('game'));
let groups=new Map(), capture={}, selected=linkedGame||null, follow=!selected, cursor=0, revision='', generation=0;
let busy=false, retry=false, closed=false, selectionKey='', partKey='', busyAction=false;
let lastEvent=null, snapshotSeat='', snapshotKey='', latestReview=null, reviewed=null;
let selectedRound=null;
let enemyListKey='';
let detailRow=null, closeDetailTimer;
const detailCache=new Map();
const detailBox=el('enemy-detail');
function closeEnemyDetail(){
  clearTimeout(closeDetailTimer);
  detailRow?.removeAttribute('aria-describedby');
  detailRow=null;
  detailBox.hidden=true;
}
function positionEnemyDetail(){
  if(!detailRow)return;
  const row=detailRow.getBoundingClientRect(), box=detailBox.getBoundingClientRect();
  const pad=8, gap=6;
  let left=row.left, top=row.bottom+gap;
  if(row.left>=box.width+gap+pad){left=row.left-box.width-gap;top=row.top;}
  else if(top+box.height>innerHeight-pad){top=row.top-box.height-gap;}
  detailBox.style.left=Math.max(pad,Math.min(left,innerWidth-pad-box.width))+'px';
  detailBox.style.top=Math.max(pad,Math.min(top,innerHeight-pad-box.height))+'px';
}
function enemyCard(info){
  const head=node('div',null,'enemy-card-head');
  if(info.icon){
    const img=node('img');img.src=info.icon;img.alt='';head.append(img);
  }
  const title=node('div');
  const rank={NORMAL:'普通',ELITE:'精英',BOSS:'领袖'}[info.rank];
  const attack={MELEE:'近战',RANGED:'远程',ALL:'近战 / 远程',NONE:'不攻击'}[info.applyWay];
  title.append(node('strong',info.name),node('small',[rank,info.flying?'飞行':null,attack].filter(Boolean).join(' · ')));
  head.append(title);
  const stats=node('dl',null,'enemy-card-stats');
  for(const [key,label] of Object.entries({maxHp:'生命',atk:'攻击',def:'防御',res:'法抗'})){
    const cell=node('div');
    cell.append(node('dt',label),node('dd',info.stats[key]?.toLocaleString('zh-CN')??'—'));
    stats.append(cell);
  }
  const parts=[head,node('small','图鉴基础属性'),stats];
  if(info.desc)parts.push(node('p',info.desc));
  const abilities=info.abilities.filter(line=>line!==info.desc);
  if(abilities.length){
    const list=node('ul');
    for(const line of abilities)list.append(node('li',line));
    parts.push(list);
  }
  return parts;
}
async function openEnemyDetail(row){
  clearTimeout(closeDetailTimer);
  if(detailRow===row)return;
  closeEnemyDetail();
  detailRow=row;
  row.setAttribute('aria-describedby','enemy-detail');
  detailBox.replaceChildren(node('strong',row.dataset.name),node('p','正在读取图鉴…'));
  detailBox.hidden=false;
  detailBox.scrollTop=0;
  positionEnemyDetail();
  const version=groups.get(selected)?.find(part=>part.id===selected)?.version;
  const query=new URLSearchParams({id:row.dataset.enemy});
  if(version)query.set('version',version);
  const key=query.toString();
  try{
    if(!row.dataset.enemy)throw Error('请重启观察台后台以载入敌人图鉴。');
    if(!detailCache.has(key)){
      detailCache.set(key,api('/api/enemy?'+key).catch(error=>{
        detailCache.delete(key);throw error;
      }));
    }
    const info=await detailCache.get(key);
    if(detailRow!==row)return;
    detailBox.replaceChildren(...(info?enemyCard(info):[node('strong',row.dataset.name),node('p','图鉴暂无该敌人资料')]));
  }catch(error){
    if(detailRow!==row)return;
    detailBox.replaceChildren(node('strong',row.dataset.name),node('p',error.message));
  }
  positionEnemyDetail();
}
function scheduleDetailClose(){clearTimeout(closeDetailTimer);closeDetailTimer=setTimeout(closeEnemyDetail,150);}
detailBox.onpointerenter=()=>clearTimeout(closeDetailTimer);
detailBox.onpointerleave=scheduleDetailClose;
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeEnemyDetail();});
document.addEventListener('pointerdown',e=>{
  if(detailRow&&!detailRow.contains(e.target)&&!detailBox.contains(e.target))closeEnemyDetail();
});
window.addEventListener('resize',positionEnemyDetail);
document.addEventListener('scroll',e=>{
  if(detailRow&&!detailBox.contains(e.target))positionEnemyDetail();
},true);
const rounds=new Map(), bonds=new Map(), reviews=new Map();
const activeGame=()=>[...groups].find(([,parts])=>parts.some(p=>p.id===capture.segment))?.[0];
const range=p=>p.first_round==null?'等待回合':p.first_round===p.last_round?'R'+p.first_round:'R'+p.first_round+'–R'+p.last_round;
const recordName=parts=>parts.find(p=>p.id===p.game)?.display_name||'';
function matchMode(parts){
  const label=parts.find(p=>p.mode?.includes(' · '))?.mode || parts.find(p=>p.mode)?.mode || '卫戍对局';
  const [family,difficulty='难度未记录']=label.split(' · ');
  return {family,difficulty};
}
function clearView(){
  closeEnemyDetail();enemyListKey='';
  generation++;cursor=0;lastEvent=null;snapshotKey=snapshotSeat='';latestReview=reviewed=null;
  selectedRound=null;
  el('round-picker').replaceChildren();el('round-picker').hidden=true;el('round').hidden=false;
  el('log').classList.remove('browsing-round');
  el('bonds').classList.remove('browsing-round');
  rounds.clear();bonds.clear();reviews.clear();
  el('log').replaceChildren(empty('等待操作记录'));el('enemies').replaceChildren(empty('等待敌人清单'));
  el('bonds').replaceChildren(empty('等待盟约快照'));el('player').replaceChildren();el('boss').hidden=true;
  for(const key of ['round','money','enemy-total'])el(key).textContent='—';
  el('phase').textContent='等待数据';
}
function selectGame(id) {
  const next=(groups.get(id)||[]).map(p=>p.id).join('/');
  const url=new URL(location.href);
  if(!follow&&id)url.searchParams.set('game',id);
  else url.searchParams.delete('game');
  if(url.href!==location.href)history.replaceState(null,'',url);
  if(id!==selected||revision!==next){
    selected=id;revision=next;clearView();partKey='';
  }
}
function showHeader() {
  const active=activeGame(), parts=groups.get(selected)||[], last=parts.at(-1);
  let deviceBusy = false;
  if (mobile) {
    const device = JSON.parse(mobile.deviceState());
    if (device.state !== 'running' || capture.state !== 'running' || !device.directory)
      capture.message = device.message;
    capture.state = device.state;
    deviceBusy = device.pending || (!device.games && device.state === 'idle');
    el('directory-notice').hidden = device.state !== 'running' || device.directory;
    el('device-directory').disabled = device.pending;
    el('device-game').hidden = device.games < 2;
    el('device-game').disabled = device.state !== 'idle' || device.pending;
    el('device-game').textContent = '选择游戏服 · '+device.game;
    el('device-open').hidden = !device.games;
    el('device-overlay').hidden = false;
    el('device-overlay').disabled = device.pending;
    el('device-overlay').textContent = device.overlayEnabled ? '禁用悬浮窗' : '启用悬浮窗';
    el('check-update').textContent = device.updateLabel;
    el('check-update').disabled = !device.updateEnabled;
    el('update-banner').hidden = !device.updateAvailable;
    el('update-label').textContent = device.updateLabel;
    el('view-update').disabled = !device.updateEnabled;
  }
  el('service').textContent=capture.message||'监听未启动';
  document.querySelector('.lamp').classList.toggle('on',capture.state==='running');
  el('capture').textContent=({running:'停止监听',stopping:'正在停止',starting:'等待采集授权'})[capture.state]||'启动监听';
  el('capture').disabled=['starting','stopping'].includes(capture.state)||busyAction||deviceBusy;
  el('follow').hidden=follow||capture.state!=='running';
  el('hint').hidden=!(selected===active&&capture.hint);
  el('exit').disabled=capture.state!=='idle';
  const options=[...groups].reverse().map(([id,ps])=>{
    const end=ps.at(-1);
    const state=end.terminal?'已结算':id===active?'记录中':'记录中断';
    const {family,difficulty}=matchMode(ps);
    return [id,recordName(ps)||date(ps[0].start)+'　'+family+' · '+state+' · '+difficulty];
  });
  const key=JSON.stringify(options);
  if(key!==selectionKey){selectionKey=key;el('games').replaceChildren(...options.map(([id,label])=>new Option(label,id)));}
  if(!options.length&&!el('games').options.length)el('games').add(new Option('暂无对局记录',''));
  if(selected)el('games').value=selected;
  el('games').disabled=!options.length;
  el('poster').disabled=!parts.length||busyAction;
  el('rename-game').disabled=!parts.length||busyAction;
  el('watch').disabled=el('download').disabled=!selected||busyAction;
  el('delete-game').disabled=!parts.length||selected===active||busyAction;
  el('delete-game').title=parts.length&&selected===active?'这场对局正在采集，请先停止监听':'';
  el('match-name').textContent=last ? (selected===active&&!last.terminal?'实时对局':'历史对局')+'　/　'+(recordName(parts)||matchMode(parts).family) : '尚无对局记录';
  showRoundPicker();
  const signature=parts.map(p=>[p.id,p.first_round,p.last_round,p.terminal]).join('|');
  if(signature!==partKey || !parts.length){
    partKey=signature;
    const gaps=[];
    parts.forEach((p,i)=>{
      const previous=parts[i-1];
      if(!i&&p.first_round>1)gaps.push('中途接入');
      if(previous?.last_round&&p.first_round>previous.last_round+1)gaps.push('缺 R'+(previous.last_round+1)+'–R'+(p.first_round-1));
    });
    const prev=[...groups.keys()].indexOf(selected)-1;
    if(prev>=0 && parts[0]?.first_round>1 && parts[0].checked!==2 && ![...groups.values()][prev].at(-1).terminal)gaps.push('归属待确认');
    el('coverage').textContent=parts.length?[parts.map(range).join('、'),...gaps,parts.length+' 个片段'].join(' · '):'尚无记录';
    el('parts').replaceChildren(...parts.map((p,i)=>{
      const row=node('div',null,'part');row.append(node('span',date(p.start)+'　'+range(p)));
      const prior=[...groups.values()].flat().filter(s=>s.id<p.id).sort((a,b)=>b.id-a.id)[0];
      if(i>0 || (prior&&!prior.terminal)){
        const join=i===0, button=node('button',join?'接续上一局':'从此片段另存一局');
        button.onclick=()=>action(async()=>{
          await api('/api/regroup',{segment:p.id,previous:join});
          follow=false;selected=join?prior.game:p.id;revision='';await refresh();
        });
        row.append(button);
      }
      return row;
    }));
  }
}
function appendLog(n,stage,line,stamp) {
  if(!n)return;
  let entry=rounds.get(n);
  if(!entry){
    if(!rounds.size)el('log').replaceChildren();
    const section=node('section'), heading=node('div',null,'round-heading');
    const jump=node('button','回看本回合','quiet');
    jump.setAttribute('aria-label','棋盘回看第 '+n+' 回合');
    jump.onclick=()=>openReplay({game:selected},n);
    heading.append(node('h3','第 '+n+' 回合','round-title'),jump);section.append(heading);
    const later=[...rounds.keys()].filter(k=>k>n).sort((a,b)=>a-b)[0];
    el('log').insertBefore(section,later?rounds.get(later).section:null);
    entry={section,stage:null};rounds.set(n,entry);
  }
  if(stage&&entry.stage!==stage){entry.section.append(node('div',stage,'stage-title'));entry.stage=stage;}
  if(!line)return;
  const [first,...extra]=line.split('\n'), [op,...fields]=first.split('\t');
  const row=node('div',null,'entry');
  row.append(node('time',clock(stamp)),node('strong',op),node('span',fields.filter(Boolean).join('　')));
  for(const shelf of extra)row.append(node('small',shelf.replaceAll('\t','　')));
  entry.section.append(row);
}
function receive(e) {
  const [stamp,n,,,lines,snap,enemies,phase,events,,own,bySeat,review]=e;
  for(const [round,stage,line] of events||[])appendLog(round,stage,line,stamp);
  for(const line of lines||[])if(!moves.has(line.split('\t',1)[0]))appendLog(n,phases[phase],line,stamp);
  if(n){
    if(!rounds.has(n))appendLog(n,phases[phase],null,stamp);
    const round=rounds.get(n);
    round.firstEvent??=e;
    // A selection phase precedes the enemy preview. Relay rows describe a different wave.
    if(enemies?.length&&[3,4,6].includes(phase))round.firstWave??=e;
  }
  if(snap){
    const [rn,stage,local]=snap;
    const states=Object.keys(bySeat||{}).length?bySeat:{[own??0]:local};
    for(const [seat,data] of Object.entries(states)){
      if(!bonds.has(seat))bonds.set(seat,new Map());
      bonds.get(seat).set(rn+'/'+stage,{rn,stage,data,stamp});snapshotKey='';
    }
  }
  if(review){reviews.set(review[0],review);if(latestReview!==review[0])reviewed=review[0];latestReview=review[0];}
  lastEvent=e;
}
function playerName(s,players,own) {return players?.[s-1]||(!Number(s)?'我':s+' 号位'+(Number(s)===own?'（我）':''));}
function showBonds(players,own) {
  const seats=new Set([...bonds.keys(),...Object.keys(players||{}).map(k=>String(Number(k)+1))]);
  if(own)seats.add(String(own));
  const choices=[...seats].sort((a,b)=>(Number(b)===own)-(Number(a)===own)||Number(a)-Number(b));
  if(!choices.includes(snapshotSeat))snapshotSeat=choices[0]||'';
  const records=bonds.get(snapshotSeat),key=JSON.stringify([snapshotSeat,choices,players,records?.size,selectedRound]);
  if(key===snapshotKey)return;snapshotKey=key;
  el('player').replaceChildren(...choices.map(s=>new Option(playerName(s,players,own),s)));el('player').value=snapshotSeat;
  const box=el('bonds'),stick=box.scrollTop+box.clientHeight>=box.scrollHeight-5,sections=new Map();
  for(const {rn,stage,data,stamp} of [...(records?.values()||[])].sort((a,b)=>a.rn-b.rn||(b.stage==='战前')-(a.stage==='战前'))){
    if(!sections.has(rn))sections.set(rn,node('section'));
    const section=sections.get(rn);
    section.append(node('h3','R'+rn+' · '+stage+'　'+clock(stamp),'subhead'));
    const visible=Object.entries(data||{}).filter(([, [on,stack,count]])=>on||stack>=20||count>0&&stack>0)
      .sort((a,b)=>b[1][0]-a[1][0]||b[1][1]-a[1][1]);
    for(const [name,[on,stack,count]] of visible)section.append(pair(name,(on?'已激活':'未激活')+'　'+stack+' 层　'+count+' 人'));
    if(!visible.length)section.append(empty(data?'暂无符合条件的盟约':'未采集'));
  }
  if(selectedRound!==null&&!sections.has(selectedRound)){
    const missing=node('section');
    missing.append(node('h3','R'+selectedRound,'subhead'),empty('该玩家本回合未采集到盟约快照'));
    sections.set(selectedRound,missing);
  }
  const ordered=[...sections].sort(([a],[b])=>a-b).map(([,section])=>section);
  box.classList.toggle('browsing-round',selectedRound!==null);
  box.replaceChildren(...(ordered.length?ordered:[empty('等待该玩家的盟约快照')]));
  if(selectedRound!==null)scrollToSection(box,sections.get(selectedRound));
  else if(stick)box.scrollTop=box.scrollHeight;
}
function scrollToSection(box,section){
  box.scrollTop+=section.getBoundingClientRect().top-box.getBoundingClientRect().top-box.clientTop;
}
function showReview(n) {
  const fastBoss=n===9&&groups.get(selected)?.some(part=>part.mode?.includes('极速模拟'));
  el('boss').hidden=!([14,15].includes(n)||reviews.has(n)||fastBoss);if(el('boss').hidden)return;
  const choices=[...new Set([...reviews.keys(),n])].sort((a,b)=>a-b);
  if(!choices.includes(reviewed))reviewed=n;
  el('review-round').replaceChildren(...choices.map(r=>new Option('R'+r,r)));el('review-round').value=reviewed;
  const [,broadcasts=[],ranking=[]]=reviews.get(reviewed)||[];
  const notices=broadcasts.filter(([, ,text])=>isDamageNotice(text));
  const total=ranking.reduce((sum,[,a])=>sum+a,0);
  el('damage-title').textContent='本机伤害来源';
  el('notices').replaceChildren(...(notices.length
    ? notices.map(([t,p,what])=>node('div',clock(t)+'　'+p+'　'+what))
    : [empty('暂无播报')]));
  el('damage').replaceChildren(...(ranking.length
    ? ranking.map(([name,v])=>pair(name,v.toLocaleString()+'　'+(total?(v/total*100).toFixed(2)+'%':'—')))
    : [empty('暂无本机伤害记录')]));
}
function showRoundPicker(){
  const picker=el('round-picker');
  const settled=groups.get(selected)?.at(-1)?.terminal;
  picker.hidden=!(settled && lastEvent?.[1] && rounds.get(lastEvent[1])?.firstEvent);
  el('round').hidden=!picker.hidden;
  if(picker.hidden)return;
  const available=[...rounds].filter(([,r])=>r.firstEvent).map(([n])=>n).sort((a,b)=>a-b);
  if(picker.options.length!==available.length+1){
    const latest=new Option('','');latest.hidden=true;
    picker.replaceChildren(latest,...available.map(n=>new Option(n,n)));
  }
  // The final round's start can be selected even when the summary shows settlement.
  const latest=String(lastEvent[1]),value=String(selectedRound??'');
  if(picker.options[0].text!==latest)picker.options[0].text=latest;
  if(picker.value!==value)picker.value=value;
}
function showEvent() {
  if(!lastEvent)return;
  const round=rounds.get(selectedRound);
  const event=round?.firstEvent??lastEvent;
  const [,n,money,,,,,phase,,players,own]=event;
  const wave=round&&!event[6]?.length&&[2,3].includes(phase)?round.firstWave??event:event;
  const [,,,counts,,,enemies]=wave;
  el('round').textContent=n??'—';el('money').textContent=money??'—';el('phase').textContent=phases[phase]||'等待阶段';
  showRoundPicker();
  el('enemy-total').textContent=Object.keys(counts||{}).length?Object.values(counts).reduce((a,b)=>a+b,0):'—';
  el('enemy-title').textContent=phase===5?'联防敌人 · 按漏怪玩家':'本轮敌人明细';
  if(wave!==event)el('enemy-title').textContent+=' · '+phases[wave[7]];
  const listKey=JSON.stringify([n,wave[7],enemies,players,own,Boolean(round)]);
  if(listKey!==enemyListKey){
    enemyListKey=listKey;
    closeEnemyDetail();
    renderEnemyRows(enemies,players,own,round);
  }
  showReview(n);showBonds(players,own);
}
function renderEnemyRows(enemies,players,own,round){
  const rows=[];let source=null;
  for(const [seat,name,count,kind,key] of enemies||[]){
    if(seat!=null && seat!==source){rows.push(node('h3',playerName(seat,players,own),'subhead'));source=seat;}
    const row=node('button',null,'pair enemy-row'+(kind===1||kind===true?' reward':''));
    row.type='button';row.dataset.name=name;row.dataset.enemy=key||'';
    row.append(node('span',name+(kind===1||kind===true?' · 奖励怪':kind===2?' · 衍生物':'')),node('span','× '+count));
    row.onpointerenter=row.onfocus=row.onclick=()=>openEnemyDetail(row);
    row.onpointerleave=row.onblur=scheduleDetailClose;
    rows.push(row);
  }
  el('enemies').replaceChildren(...(rows.length?rows:[empty(round?'该阶段未记录敌人清单':'等待本轮敌人清单')]));
}
async function refresh(){
  if(closed)return;
  if(busy){retry=true;return;}busy=true;
  try{
    const state=await api('/api/state');capture=state.capture;groups=new Map();
    for(const part of state.segments){if(!groups.has(part.game))groups.set(part.game,[]);groups.get(part.game).push(part);}
    const selectedId=follow?(activeGame()??[...groups.keys()].at(-1)):(groups.has(selected)?selected:[...groups.keys()].at(-1));
    selectGame(selectedId??null);showHeader();
    const gen=generation,id=selected, log=el('log'), atBottom=log.scrollTop+log.clientHeight>=log.scrollHeight-8;
    if(id){
      let changed=false,batch;
      do{
        batch=await api('/api/events?game='+id+'&after='+cursor);
        if(gen!==generation)return;
        for(const [i,e] of batch){receive(e);cursor=i;changed=true;}
      }while(batch.length===96);
      if(changed){showEvent();if(atBottom&&selectedRound===null)log.scrollTop=log.scrollHeight;}
    }
  }catch(err){el('service').textContent='后台连接失败 · 正在重试';el('capture').disabled=true;}
  finally{busy=false;if(retry){retry=false;queueMicrotask(refresh);}}
}
async function action(fn){
  if(busyAction)return;busyAction=true;notice('');showHeader();
  try{await fn();}catch(err){notice(err.message||'操作失败');}
  finally{busyAction=false;if(!closed){showHeader();refresh();}}
}
el('games').onchange=e=>{
  const id=Number(e.target.value);follow=id===activeGame();selectGame(id);
  refresh();
};
el('follow').onclick=()=>{follow=true;selectGame(activeGame()??selected);refresh();};
el('round-picker').onchange=e=>{
  const n=Number(e.target.value),entry=rounds.get(n);
  if(!entry?.firstEvent)return;
  selectedRound=n;reviewed=n;showEvent();
  const log=el('log');
  log.classList.add('browsing-round');
  scrollToSection(log,entry.section);
};
el('bottom').onclick=()=>{
  selectedRound=null;reviewed=latestReview;showEvent();
  const log=el('log');log.classList.remove('browsing-round');log.scrollTop=log.scrollHeight;
  el('bonds').scrollTop=el('bonds').scrollHeight;
};
el('player').onchange=e=>{
  snapshotSeat=e.target.value;showEvent();
  if(selectedRound===null)el('bonds').scrollTop=el('bonds').scrollHeight;
};
el('review-round').onchange=e=>{reviewed=Number(e.target.value);showEvent();};
el('capture').onclick=()=>action(async()=>{capture=await api(capture.state==='running'?'/api/stop':'/api/start',{});});
const posterDialog=el('poster-dialog');
function updatePosterOption(){
  const parts=groups.get(Number(posterDialog.dataset.game))||[];
  const type=el('poster-type').value;
  if(type==='boss'){
    el('save-poster').disabled=!parts.length;
    el('poster-hint').hidden=false;
    el('poster-hint').textContent='按已录到的领袖战导出本机伤害明细和玩家伤害播报。';
    return;
  }
  const available=parts.at(-1)?.terminal;
  el('save-poster').disabled=!available;
  el('poster-hint').hidden=Boolean(available);
  el('poster-hint').textContent=type==='route'?'全局运营路线需要已结算对局的战前检查点。':'全局统计需要已结算的对局。';
}
el('poster-type').onchange=updatePosterOption;
el('poster').onclick=()=>{
  el('poster-match').textContent=el('games').selectedOptions[0].text;
  posterDialog.dataset.game=selected;
  updatePosterOption();
  posterDialog.returnValue='';
  posterDialog.showModal();
};
posterDialog.onclose=()=>{
  if(posterDialog.returnValue!=='download')return;
  const game=Number(posterDialog.dataset.game), type=el('poster-type').value;
  const title=el('poster-type').selectedOptions[0].text;
  action(async()=>{
    notice('正在生成海报…');
    const res=await request('/api/poster?game='+game,{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({type})
    });
    if(!res.ok){
      const {error}=await res.json();
      if(res.status===404&&error==='接口不存在')throw Error('请重启观察台后台以启用海报导出。');
      if(error==='请选择支持的海报类型')throw Error('请重启观察台后台以启用「'+title+'」海报。');
      throw Error(error||'海报生成失败');
    }
    downloadBlob(await res.blob(),'卫戍协议-'+title+'-'+game+'.png');
    notice('海报已生成，已开始下载。');
  });
};
const exportDialog=el('export-dialog');
el('download').onclick=()=>{
  exportDialog.dataset.game=selected;
  exportDialog.returnValue='';
  exportDialog.showModal();
};
exportDialog.onclose=()=>{
  if(!['normal','anonymous'].includes(exportDialog.returnValue))return;
  const id=Number(exportDialog.dataset.game),anonymous=exportDialog.returnValue==='anonymous';
  action(()=>downloadReplay(id,anonymous));
};
async function downloadReplay(id,anonymous){
  const game=await api('/api/export?game='+id+(anonymous?'&anonymous=1':''));
  if(anonymous&&game.timeBasis!=='relative')throw Error('当前后台尚未支持匿名导出，请重启观察台后台。');
  for(const frame of game.frames){
    const review=frame.report?.bossReview;
    if(review?.notices)review.notices=review.notices.filter(n=>isDamageNotice(n.text));
  }
  downloadBlob(new Blob([JSON.stringify(game)],{type:'application/json'}),anonymous?'卫戍协议-匿名回放.json':'卫戍协议-'+id+'.json');
}
function downloadBlob(blob,filename){
  if (mobile) {
    const reader = new FileReader();
    reader.onload = () => mobile.save(filename,String(reader.result).split(',')[1]);
    reader.onerror = () => notice('无法读取待导出文件');
    reader.readAsDataURL(blob);
    return;
  }
  const url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),10000);
}
function openReplay(source,round=null){
  if(busyAction)return;
  // Reserve the tab during the click, before building the archive snapshot.
  const tab=mobile ? null : window.open('about:blank','_blank');
  if(tab){
    tab.opener=null;
    tab.document.title='卫戍协议 · 运营回放';
    tab.document.body.textContent='正在载入对局记录…';
  }
  action(async()=>{
    try{
      let result;
      if(source.file){
        const raw=await source.file.text();
        let game;
        try{game=JSON.parse(raw);}catch{throw Error('无法读取回放文件，请选择导出的 JSON。');}
        result=await api('/api/open',game);
      }else{
        result=await api('/api/replay?game='+source.game,{});
      }
      const url=new URL(result.url);
      if(round!==null)url.searchParams.set('round',round);
      if(mobile){
        location.assign(url.href);
      }else if(tab){
        if(!tab.closed)tab.location.replace(url.href);
      }else{
        const link=node('a','打开运营回放');
        link.href=url.href;link.target='_blank';link.rel='noopener';
        notice('对局已载入。');el('notice').append(link);
      }
    }catch(err){
      if(tab&&!tab.closed)tab.close();
      throw err;
    }
  });
}
el('watch').onclick=()=>openReplay({game:selected});
const renameDialog=el('rename-dialog'), nameInput=el('record-name');
el('rename-game').onclick=()=>{
  const parts=groups.get(selected);
  if(!parts?.length||busyAction)return;
  document.querySelector('.menu').open=false;
  renameDialog.dataset.game=selected;
  nameInput.value=recordName(parts);
  nameInput.placeholder=nameInput.value?'':el('games').selectedOptions[0].text;
  renameDialog.returnValue='';
  renameDialog.showModal();
  nameInput.select();
};
el('cancel-rename').onclick=()=>renameDialog.close('cancel');
renameDialog.onclose=()=>{
  if(renameDialog.returnValue!=='save')return;
  const game=Number(renameDialog.dataset.game), name=nameInput.value.trim();
  action(async()=>{
    await api('/api/rename?game='+game,{name});
    notice(name?'对局名称已保存。':'已恢复默认名称。');
  });
};
el('delete-game').onclick=()=>{
  const id=selected,parts=groups.get(id);
  if(!parts?.length||id===activeGame()||busyAction)return;
  document.querySelector('.menu').open=false;
  const label=el('games').selectedOptions[0].text;
  if(!window.confirm('删除「'+label+'」？\n将永久删除观察台中的 '+parts.length+' 个片段及其采集记录。'))return;
  action(async()=>{
    await api('/api/delete?game='+id,{segments:parts.map(p=>[p.id,p.start,p.last])});
    if(selected===id)selectGame(null);
    notice('对局记录已删除。');
    await refresh();
  });
};
el('import').onclick=()=>el('file').click();
el('file').onchange=e=>{const file=e.target.files[0];e.target.value='';if(file)openReplay({file});};
el('exit').onclick=()=>action(async()=>{await api('/api/shutdown',{});closed=true;el('service').textContent='后台已退出';el('capture').disabled=true;notice('后台已退出，可关闭页面。再次运行「启动观察窗」即可恢复。');});
// A narrower column wraps existing rows and changes scrollHeight even with no new event.
for (const box of [el('log'), el('bonds')]) {
  let pinned = true, width = box.clientWidth, height = box.clientHeight;
  box.addEventListener('scroll', () => {
    if (width === box.clientWidth && height === box.clientHeight)
      pinned = box.scrollHeight - box.clientHeight - box.scrollTop <= 5;
  }, {passive:true});
  new ResizeObserver(() => {
    width = box.clientWidth;
    height = box.clientHeight;
    if (pinned && selectedRound===null) box.scrollTop = box.scrollHeight;
  }).observe(box);
}
clearView();refresh();setInterval(refresh,1000);

if (mobile) {
  for (const name of ['open','game','overlay']) {
    el('device-'+name).onclick=()=>{document.querySelector('.menu').open=false;mobile.deviceMenu(name);};
  }
  el('device-directory').onclick=()=>mobile.deviceMenu('directory');
  el('check-update').onclick=el('view-update').onclick=()=>{document.querySelector('.menu').open=false;mobile.deviceMenu('update');};
} else {
  const dialog = el('update-dialog'), button = el('update-action');
  let timer, pending = false;
  function showUpdate(info) {
    const {state, version, current, error, notes, portable, page, size} = info;
    el('app-version').textContent = 'v'+current;
    const message = {
      idle:'尚未检查', checking:'正在检查 GitHub…', current:'当前没有可用更新',
      available:'发现新版本 '+version, downloading:'正在下载并校验安装包…',
      ready:'下载完成，可在停止监听后重启安装', applying:'正在重启观察台…', error:'检查更新失败'
    }[state];
    el('update-state').textContent = '当前版本 '+current+' · '+(error || message);
    el('update-notes').textContent = [version && ('v'+version+' · '+(size/1048576).toFixed(1)+' MiB'), notes].filter(Boolean).join('\n\n');
    el('update-banner').hidden = !version;
    el('update-label').textContent = message;
    button.hidden = !['available','ready','error'].includes(state);
    button.textContent = state==='ready'?'重启并安装':state==='error'?'重新检查':portable?'下载更新':'查看正式发行版';
    button.onclick = () => {
      if (state==='available' && !portable) window.open(page,'_blank','noopener');
      else runUpdate(state==='ready'?'install':state==='available'?'download':'check');
    };
    clearTimeout(timer);
    if (['checking','downloading'].includes(state)) timer=setTimeout(()=>runUpdate(),900);
    if (state==='applying') {
      button.hidden = true;
      const reconnect = async () => {
        try {
          const fresh=await api('/api/update');
          if (fresh.current===version) {location.reload();return;}
        } catch {}
        setTimeout(reconnect,1000);
      };
      setTimeout(reconnect,1000);
    }
  }
  async function runUpdate(action) {
    if (pending) return;
    pending=true;
    try {showUpdate(await api('/api/update',action?{action}:undefined));}
    catch (error) {el('update-state').textContent=error.message;}
    finally {pending=false;}
  }
  el('check-update').onclick=()=>{dialog.showModal();runUpdate('check');};
  el('view-update').onclick=()=>{dialog.showModal();runUpdate();};
  runUpdate('auto');
}
