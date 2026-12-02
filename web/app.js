const main = document.querySelector('#main');
const nav = document.querySelector('#nav');
const dialog = document.querySelector('#dialog');
const notice = document.querySelector('#notice');
const cat = {GENERAL:'一般座位',VIP:'VIP 座位',ROOM2:'雙人研究室',ROOM4:'四人研究室'};
const floorZones = ['A','C','B','D'];
const labels = {RESERVED:'有效預約',CANCELLED:'已取消',NO_SHOW:'未報到',NOT_ATTENDED:'未報到',
  WAITING:'待報到',CHECKED_IN:'已報到',CHECKED_OUT:'已離場',PAID:'已付款',FREE:'免費',
  REFUNDED:'已退點',PENDING:'待付款',TOPUP:'儲值',REFUND:'退點',BOOKING:'預約扣點'};
const weekdays = ['一','二','三','四','五','六','日'];
const endpoints = {spaces:'/api/spaces', admin:'/api/admin/spaces'};
const dateFmt = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Taipei',year:'numeric',month:'2-digit',day:'2-digit'});
const timeFmt = new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Taipei',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const present = x => x ? `${dateFmt.format(new Date(x))} ${timeFmt.format(new Date(x))}` : '—';
const localTime = x => timeFmt.format(new Date(x));
const safe = x => String(x ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const h = (label,content) => `<label>${label}${content}</label>`;
const input = (name,value='',type='text',attrs='') => `<input name="${name}" type="${type}" value="${safe(value)}" ${attrs}>`;
const select = (name,opts,current='') => `<select name="${name}">${Object.entries(opts).map(([v,l])=>`<option value="${safe(v)}" ${v===String(current)?'selected':''}>${safe(l)}</option>`).join('')}</select>`;
const action = (text,cmd,id='',style='') => `<button type="button" class="${style}" data-cmd="${cmd}" data-id="${id}">${text}</button>`;
const active = val => `<label class="check"><input name="is_active" type="checkbox" ${val?'checked':''}>啟用</label>`;
const formValues = f => Object.fromEntries(new FormData(f));
const opt = {'':'全部類型',...cat};
const nextDay = () => dateFmt.format(new Date(Date.now()+86400000));
let auth = JSON.parse(sessionStorage.getItem('campus.auth') || 'null');
let current = auth?.role==='ADMIN'?'admin':'spaces';
let search = {date:nextDay(),start_time:'09:00',end_time:'10:00',category:''};
let history = {date:'',status:''};
let model;
let revision = 0;
let timer;

function flash(message) {
  notice.textContent = message;
  clearTimeout(timer);
  timer = setTimeout(()=>{notice.textContent='';},4700);
}

function logout() {
  auth = null;
  current = 'spaces';
  sessionStorage.removeItem('campus.auth');
  if(dialog.open) dialog.close();
  render();
}

async function api(path,method='GET',body) {
  const headers = auth ? {Authorization:`Bearer ${auth.access_token}`} : {};
  if(body!==undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(path,{method,headers,body:body===undefined?undefined:JSON.stringify(body)});
  const data = await res.json();
  if(res.status===401 && auth) logout();
  if(!res.ok) {
    const detail = data.detail;
    const err = new Error(typeof detail==='string'?detail:detail?.message || (Array.isArray(detail)? '請檢查欄位格式與必填資料' : '操作失敗'));
    err.detail=detail;
    throw err;
  }
  return data;
}

function hero(title,description) {
  return `<section class="hero"><h1>${title}</h1><p>${description}</p></section>`;
}

function table(columns,rows) {
  return rows.length ? `<div class="table-scroll"><table><thead><tr>${columns.map(x=>`<th scope="col">${x}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(r=>`<tr>${r.map(c=>`<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` : '<p class="muted">目前沒有資料</p>';
}

function qs(values) {
  return new URLSearchParams(Object.entries(values).filter(([,x])=>x)).toString();
}

async function render() {
  const request = ++revision;
  const tabs = auth?.role==='ADMIN' ? {admin:'空間管理',users:'學生帳號',audit:'預約與付款'} :
    {spaces:'空間查詢',reservations:'我的預約',wallet:'點數錢包'};
  nav.innerHTML = auth ? Object.entries(tabs).map(([key,name])=>`<button type="button" class="ghost" data-cmd="tab" data-id="${key}" ${key===current?'aria-current="page"':''}>${name}</button>`).join('')+
    action('登出','logout','','ghost') : '';
  if(!auth) {
    main.innerHTML = hero('校園自習空間預約','查詢可用座位與研究室，選擇適合你的學習時段。')+
      `<section class="card login"><h2>帳號登入</h2><p class="muted">請使用管理者提供的校園帳號。</p>
      <form data-form="login">${h('Email',input('email','','email','required autocomplete="username"'))}
      ${h('密碼',input('password','','password','required autocomplete="current-password" maxlength="72"'))}
      <button class="primary">登入</button></form></section>`;
    return;
  }
  main.innerHTML = '<p class="card stack" role="status">載入中…</p>';
  try {
    let page;
    if(current==='spaces') {
      const {date,start_time,end_time}=search;
      const data=await api(`${endpoints.spaces}?${qs({date,start_time,end_time})}`);
      if(request!==revision)return;
      model=data;
      page=spacePage(data);
    } else if(current==='reservations') {
      const data=await api(`/api/me/reservations?${qs(history)}`);
      page=reservationPage(data);
    } else if(current==='wallet') {
      const data=await api('/api/me/wallet');
      if(request!==revision)return;
      model=data;
      page=walletPage(data);
    } else if(current==='admin') {
      const data=await api(endpoints.admin);
      if(request!==revision)return;
      model=data;
      page=adminPage(data);
    } else if(current==='users') {
      const data=await api('/api/admin/users');
      page=usersPage(data);
    } else {
      const [r,orders]=await Promise.all([api('/api/admin/reservations'),api('/api/admin/payments')]);
      page=auditPage(r,orders);
    }
    if(request===revision) main.innerHTML=page;
  } catch(e) {
    if(request===revision)main.innerHTML=`<p class="error stack">${safe(e.message)}</p>${action('重新載入','retry')}`;
  }
}

function spacePage(data) {
  const visible = data.spaces.filter(s=>!search.category || s.category===search.category);
  return hero('找一個適合你的自習空間','校園學習中心與既有空間的即時劃位資訊。')+
    `<form class="card form" data-form="search">
      ${h('預約日期',input('date',search.date,'date','required'))}
      ${h('開始時間',input('start_time',search.start_time,'time','required'))}
      ${h('結束時間',input('end_time',search.end_time,'time','required'))}
      ${h('空間類型',select('category',opt,search.category))}
      <button class="primary">查詢空位</button></form>
    <section class="stack">
      <div class="stats">
        <div class="card stat">總容量<strong>${data.total_capacity} 人</strong></div>
        <div class="card stat">可用容量<strong>${data.available_capacity} 人</strong></div>
        <div class="card stat">可用／啟用單位<strong>${data.available_units}／${data.total_units}</strong></div>
      </div>
      ${overviewMap(data.spaces)}
      ${visible.map(displaySpace).join('') || '<p class="card muted">沒有符合條件的空間。</p>'}
    </section>`;
}

function gridCells(s, drawCell) {
  const positions = new Map(s.seats.map(t=>[`${t.row_no},${t.col_no}`,t]));
  return Array.from({length:s.grid_rows*s.grid_cols},(_,i)=>{
    const col = i%s.grid_cols+1;
    const row = Math.floor(i/s.grid_cols)+1;
    return drawCell(positions.get(`${row},${col}`),col===s.aisle_col);
  });
}

function overviewTile(s) {
  const cells = gridCells(s,(seat,aisle)=>{
    const state = seat ? (seat.is_available?'available':'occupied') : (aisle?'aisle':'empty');
    return `<span class="overview-cell ${state}"></span>`;
  });
  return `<button type="button" class="overview-tile" data-cmd="jump" data-id="${s.space_id}" aria-label="${safe(s.name)}，${s.available_units}／${s.total_units} 單位可用，容量 ${s.total_capacity} 人">
    <strong>${safe(s.name)}</strong>
    <small>${s.available_units}／${s.total_units} 單位可用 · ${s.total_capacity} 人</small>
    <span class="overview-seats" style="--cols:${s.grid_cols}" aria-hidden="true">${cells.join('')}</span>
  </button>`;
}

function overviewMap(spaces) {
  if(!spaces.length) return '';
  const centre = spaces.some(s=>floorZones.includes(s.plan_zone));
  const campus = spaces.filter(s=>!floorZones.includes(s.plan_zone));
  return `<section class="card campus-overview" aria-labelledby="overview-title">
    <div class="head">
      <h2 id="overview-title">全區自習空間地圖</h2>
      <div class="legend"><span>可預約</span><span>不可預約</span></div>
    </div>
    ${centre?`<section aria-labelledby="floor-title">
      <h3 id="floor-title">學習中心 1F 配置示意</h3>
      <div class="overview-floor">
        ${floorZones.map(zone=>`<div class="overview-zone"><h4>${zone} 區</h4>
          ${spaces.filter(s=>s.plan_zone===zone).map(overviewTile).join('') || '<p class="muted">無啟用空間</p>'}
        </div>`).join('')}
        <span class="overview-entrance">入口</span>
      </div>
    </section>`:''}
    ${campus.length?`<section aria-labelledby="campus-title">
      <h3 id="campus-title">E 區 · 其他校園自習空間</h3>
      <div class="overview-campus">${campus.map(overviewTile).join('')}</div>
    </section>`:''}
  </section>`;
}

function displaySpace(s) {
  const cells = gridCells(s,(seat,aisle)=>{
    if(seat) return `<button type="button" class="cell ${seat.is_available?'open':''}" data-cmd="seat" data-id="${seat.seat_id}" ${seat.is_available?'':'disabled'}>${safe(seat.seat_code)}</button>`;
    return `<span class="cell ${aisle?'aisle':''}"></span>`;
  });
  for(let c=1;c<=s.grid_cols;c++) cells.push(`<span class="cell entrance">${c===s.entrance_col?'入口':''}</span>`);
  return `<article id="space-${s.space_id}" class="card space" tabindex="-1">
    <div class="head"><div class="space-info"><h2>${safe(s.name)}</h2><p class="muted">${safe(s.location)} · ${cat[s.category]} · 每單位最多 ${s.capacity} 人</p></div>
    <div class="actions"><span class="price">${s.hourly_rate?s.hourly_rate+' 點／小時':'免費'}</span>
    ${action('當日時段','schedule',s.space_id)}</div></div>
    <div class="tags stack">${s.equipment.map(e=>`<span class="tag">${safe(e)}</span>`).join('')}</div>
    <div class="legend"><span>可預約</span><span>不可預約</span></div>
    <div class="map-scroll"><div class="map" style="--cols:${s.grid_cols}">${cells.join('')}</div></div></article>`;
}

function reservationPage(rows) {
  return hero('我的預約','查看預約、付款與出席狀態。')+
   `<form class="card form" data-form="history">${h('預約日期',input('date',history.date,'date'))}
     ${h('預約狀態',select('status',{'':'全部',RESERVED:labels.RESERVED,CANCELLED:labels.CANCELLED,NO_SHOW:labels.NO_SHOW},history.status))}
     <button class="primary">套用篩選</button></form>
   <div class="stack">${rows.length?rows.map(r=>`<article class="card stack">
     <div class="head"><h2>${safe(r.space_name)} · ${safe(r.seat_code)}</h2><span class="tag">${labels[r.attendance_status]}</span></div>
     <p>${present(r.start_at)}–${localTime(r.end_at)} · ${r.party_size} 人 · ${r.amount} 點 · ${labels[r.payment_status]}</p>
     <div class="actions">${action('查看明細','detail',r.reservation_id)}
     ${r.can_cancel?action('取消預約','cancel',r.reservation_id,'danger'):''}
     ${r.can_check_in?action('報到','check-in',r.reservation_id,'primary'):''}
     ${r.can_check_out?action('離場','check-out',r.reservation_id):''}</div></article>`).join(''):'<p class="card muted">目前沒有符合條件的預約。</p>'}</div>`;
}

function walletPage(data) {
  return hero('點數錢包','1 點等值 NT$1，僅用於系統展示。')+
    `<div class="stack"><section class="card stat">可用點數<strong>${data.balance} 點</strong></section>
    <section class="card stack"><h2>模擬儲值</h2><p class="muted">不扣取真實款項。${data.demo_enabled?'':'目前未開放。'}</p>
    ${data.demo_enabled?`<form class="form" data-form="topup">${h('儲值點數',input('amount',500,'number','required min="50" max="10000"'))}<button class="primary">建立儲值訂單</button></form>`:''}</section>
    <section class="card stack"><h2>儲值訂單</h2>${table(['建立時間','點數','狀態','操作'],data.orders.map(o=>[
      present(o.created_at),o.amount,labels[o.status],o.status==='PENDING'?`<div class="actions">
      ${data.demo_enabled?action('確認模擬付款','pay',o.order_id,'primary'):''}${action('取消訂單','cancel-order',o.order_id)}</div>`:'—']))}</section>
    <section class="card stack"><h2>點數異動</h2>${table(['時間','交易類型','點數'],data.transactions.map(t=>[present(t.created_at),labels[t.kind],(t.amount>0?'+':'')+t.amount]))}</section></div>`;
}

function spaceForm(s={}) {
  return `<form class="form" data-form="space" data-id="${s.space_id||''}">
  ${h('名稱',input('name',s.name,'text','required maxlength="100"'))}
  ${h('位置',input('location',s.location,'text','required maxlength="255"'))}
  ${h('類型',select('category',cat,s.category||'GENERAL'))}
  ${h('每單位人數（可填自訂）',input('capacity',s.capacity,'number','min="1" placeholder="分類預設"'))}
  ${h('每小時點數',input('hourly_rate',s.hourly_rate,'number','min="0" placeholder="分類預設"'))}
  ${h('列數',input('grid_rows',s.grid_rows??4,'number','required min="1" max="20"'))}
  ${h('欄數',input('grid_cols',s.grid_cols??7,'number','required min="1" max="15"'))}
  ${h('走道欄（0 為無）',input('aisle_col',s.aisle_col??4,'number','required min="0" max="15"'))}
  ${h('入口欄',input('entrance_col',s.entrance_col??4,'number','required min="1" max="15"'))}
  ${h('設備（以逗號分隔）',input('equipment',s.equipment?.join('，')))}
  ${active(s.is_active??true)}
  <button class="primary">${s.space_id?'儲存空間':'建立空間'}</button></form>`;
}

function seatFields(t={}) {
  return `${h('座位／房間代碼',input('seat_code',t.seat_code,'text','required maxlength="30"'))}
    ${h('列（0 為自動）',input('row_no',t.row_no??0,'number','required min="0" max="20"'))}
    ${h('欄（0 為自動）',input('col_no',t.col_no??0,'number','required min="0" max="15"'))}
    ${active(t.is_active??true)}`;
}

function adminPage(data) {
  return hero('空間管理','配置可預約單位、設備和每週開放時間。')+
    `<div class="stack"><div class="card"><strong>啟用容量 ${data.total_capacity} 人 · ${data.total_units} 個可預約單位</strong></div>
    <section class="card"><details><summary>新增空間</summary>${spaceForm()}</details></section>
    ${data.spaces.map(s=>`<article class="card stack" id="space-${s.space_id}">
      <div class="head"><h2>${safe(s.name)}</h2><span class="tag">${s.is_active?'已啟用':'已停用'}</span></div>
      <p class="muted">${safe(s.location)} · ${cat[s.category]} · ${s.total_capacity} 人</p>
      <details><summary>修改空間與配置</summary>${spaceForm(s)}</details>
      <details><summary>管理座位／研究室（${s.seats.length}）</summary>
      <form class="form" data-form="seat" data-space="${s.space_id}">${seatFields()}<button class="primary">新增單位</button></form>
      ${table(['代碼','列','欄','狀態','操作'],s.seats.map(t=>[safe(t.seat_code),t.row_no,t.col_no,t.is_active?'啟用':'停用',action('編輯','edit-seat',t.seat_id)]))}</details>
      <details><summary>每週開放時間</summary>${weekdays.map((w,i)=>{
        const a=s.opening_hours.find(x=>x.weekday===i+1);
        return `<form class="form" data-form="hours" data-space="${s.space_id}" data-day="${i+1}">
        <strong>週${w} ${a?'':'· 休息'}</strong>${h('開放',input('open_time',a?.open_time.slice(0,5)??'08:00','time','required'))}
        ${h('關閉',input('close_time',a?.close_time.slice(0,5)??'22:00','time','required'))}
        <button>儲存週${w}</button>${a?action('設為休息','close-day',s.space_id+'/'+(i+1)):''}</form>`;
      }).join('')}</details></article>`).join('')}</div>`;
}

function usersPage(rows) {
  return hero('學生帳號','建立學生帳號並查閱點數餘額。')+
    `<section class="card stack"><h2>新增學生</h2><form class="form" data-form="user">
    ${h('Email',input('email','','email','required'))}
    ${h('初始密碼',input('password','','password','required minlength="8" maxlength="72" autocomplete="new-password"'))}
    <button class="primary">建立帳號</button></form></section>
    <section class="card stack"><h2>學生名單</h2>${table(['Email','建立時間','餘額'],rows.map(u=>[safe(u.email),present(u.created_at),u.balance]))}</section>`;
}

function auditPage(rows,orders) {
  return hero('預約與付款','查閱預約、報到、離場及模擬儲值紀錄。')+
    `<section class="card stack"><h2>預約總覽</h2>
    ${table(['學生','空間／座位','起訖','出席','報到','離場','付款'],rows.map(r=>[safe(r.email),safe(r.space_name+'／'+r.seat_code),present(r.start_at)+'–'+localTime(r.end_at),labels[r.attendance_status],present(r.checked_in_at),present(r.checked_out_at),labels[r.payment_status]+' · '+r.amount+' 點']))}</section>
    <section class="card stack"><h2>付款訂單</h2>${table(['學生','建立時間','付款時間','點數','狀態'],orders.map(o=>[safe(o.email),present(o.created_at),present(o.paid_at),o.amount,labels[o.status]]))}</section>`;
}

function showDialog(title,html) {
  dialog.innerHTML=`<div class="head"><h2 id="modal-title">${title}</h2>${action('關閉','close','','ghost')}</div><div class="stack">${html}</div>`;
  dialog.setAttribute('aria-labelledby','modal-title');
  if(!dialog.open) dialog.showModal();
}

function bookingDialog(id,newPrice) {
  const s=model.spaces.find(s=>s.seats.some(t=>t.seat_id===id));
  const seat=s.seats.find(t=>t.seat_id===id);
  const start=`${search.date}T${search.start_time}:00+08:00`;
  const end=`${search.date}T${search.end_time}:00+08:00`;
  const amount=newPrice??Math.ceil(s.hourly_rate*Math.ceil((new Date(end)-new Date(start))/60000)/60);
  showDialog('確認預約',`<p>${safe(s.name)} · ${safe(seat.seat_code)}<br>${present(start)}–${localTime(end)}<br>應付 <strong>${amount} 點</strong></p>
    <form class="form" data-form="booking" data-id="${id}">
    ${input('start_at',start,'hidden')}${input('end_at',end,'hidden')}${input('expected_amount',amount,'hidden')}
    ${h('使用人數',input('party_size',1,'number',`required min="1" max="${s.capacity}"`))}
    <button class="primary">確認預約</button></form>`);
}

function confirmDialog(title,text,path,method='POST') {
  showDialog(title,`<p>${text}</p><form data-form="confirm" data-path="${path}" data-method="${method}">
    <button class="primary">確認</button></form>`);
}

async function operate(cmd,id) {
  if(cmd==='tab'){current=id;window.scrollTo(0,0);return render();}
  if(cmd==='retry')return render();
  if(cmd==='logout')return logout();
  if(cmd==='close')return dialog.close();
  if(cmd==='jump'){
    if(search.category && !document.getElementById('space-'+id)){
      search = {...search,category:''};
      main.innerHTML = spacePage(model);
    }
    const target = document.getElementById('space-'+id);
    target?.focus({preventScroll:true});
    target?.scrollIntoView({block:'start'});
    return;
  }
  if(cmd==='seat')return bookingDialog(id);
  if(cmd==='schedule'){
    const s=model.spaces.find(s=>s.space_id===id);
    const d=await api(`/api/spaces/${id}/schedule?date=${search.date}`);
    showDialog('當日時段',`<p>${safe(s.name)} · ${d.date}<br>${d.opening_hours?d.opening_hours.open_time.slice(0,5)+'–'+d.opening_hours.close_time.slice(0,5):'休息'}</p>`+
      table(['占用單位','開始','結束'],d.occupied.map(o=>[safe(o.seat_code),localTime(o.start_at),localTime(o.end_at)])));
  }
  if(cmd==='detail'){
    const r=await api('/api/me/reservations/'+id);
    showDialog('預約明細',`<p>${safe(r.space_name+' · '+r.seat_code)}<br>${safe(r.location)}<br>${present(r.start_at)}–${localTime(r.end_at)}<br>
      ${r.party_size} 人 · ${r.amount} 點 · ${labels[r.payment_status]}<br>${labels[r.attendance_status]}<br>報到 ${present(r.checked_in_at)}<br>離場 ${present(r.checked_out_at)}</p>`);
  }
  if(cmd==='cancel')return confirmDialog('取消預約','符合時限的付費預約將全額退回原扣點。','/api/reservations/'+id,'DELETE');
  if(cmd==='check-in')return confirmDialog('預約報到','報到後無法取消預約。',`/api/reservations/${id}/check-in`);
  if(cmd==='check-out')return confirmDialog('預約離場','提前離場不退點，座位保留至原結束時間。',`/api/reservations/${id}/check-out`);
  if(cmd==='pay')return confirmDialog('確認模擬付款','此為模擬支付，不扣取真實款項。',`/api/payments/topups/${id}/confirm`);
  if(cmd==='cancel-order')return confirmDialog('取消儲值訂單','確認取消這筆待付款訂單？',`/api/payments/topups/${id}`,'DELETE');
  if(cmd==='close-day') {
    const [sid,day]=id.split('/');
    return confirmDialog('設定休息','這一天將停止接受新的預約。',`/api/admin/spaces/${sid}/opening-hours/${day}`,'DELETE');
  }
  if(cmd==='edit-seat'){
    const s=model.spaces.find(s=>s.seats.some(t=>t.seat_id===id));
    const seat=s.seats.find(t=>t.seat_id===id);
    showDialog('修改座位／研究室',`<form class="form" data-form="seat" data-id="${id}" data-space="${s.space_id}">${seatFields(seat)}<button class="primary">儲存</button></form>`);
  }
}

function restoreOpen(id,sections) {
  if(!id)return;
  const card=document.getElementById('space-'+id);
  card?.querySelectorAll('details').forEach((d,i)=>{d.open=sections[i];});
  card?.scrollIntoView({block:'start'});
}

async function submit(f) {
  const d=formValues(f), {form,id,space,day,path,method}=f.dataset;
  if(form==='login'){
    auth=await api('/api/auth/login','POST',d);
    sessionStorage.setItem('campus.auth',JSON.stringify(auth));
    current=auth.role==='ADMIN'?'admin':'spaces';
    return render();
  }
  if(form==='search'){
    if(d.start_time>=d.end_time)throw new Error('結束時間必須晚於開始時間');
    search=d;return render();
  }
  if(form==='history'){history=d;return render();}
  if(form==='booking') {
    try {
      await api('/api/reservations','POST',{...d,seat_id:id,party_size:+d.party_size,expected_amount:+d.expected_amount});
    } catch(e) {
      if(e.detail?.amount!==undefined) bookingDialog(id,e.detail.amount);
      throw e;
    }
    current='reservations';
    history={date:'',status:''};
  }
  if(form==='topup') {
    f.dataset.key ||= globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;
    await api('/api/payments/topups','POST',{amount:+d.amount,request_key:f.dataset.key});
  }
  if(form==='confirm')await api(path,method);
  if(form==='user')await api('/api/admin/users','POST',d);
  if(form==='space')await api('/api/admin/spaces'+(id?'/'+id:''),id?'PUT':'POST',{
    ...d,equipment:d.equipment.split(/[,，、]+/),capacity:d.capacity?+d.capacity:null,
    hourly_rate:d.hourly_rate?+d.hourly_rate:null,grid_rows:+d.grid_rows,grid_cols:+d.grid_cols,
    aisle_col:+d.aisle_col,entrance_col:+d.entrance_col,is_active:!!d.is_active});
  if(form==='seat')await api(`/api/admin/spaces/${space}/seats`+(id?'/'+id:''),id?'PUT':'POST',
    {...d,row_no:+d.row_no,col_no:+d.col_no,is_active:!!d.is_active});
  if(form==='hours')await api(`/api/admin/spaces/${space}/opening-hours/${day}`,'PUT',d);
  const preserve=space || (form==='space'?id:null) || (form==='confirm'?path.match(/^\/api\/admin\/spaces\/([^/]+)/)?.[1]:null);
  const sections=[...(document.getElementById('space-'+preserve)?.querySelectorAll('details')||[])].map(d=>d.open);
  if(dialog.open)dialog.close();
  flash(form==='booking'?'預約成功':'操作成功');
  await render();
  restoreOpen(preserve,sections);
}

document.addEventListener('click',async e=>{
  const b=e.target.closest('button[data-cmd]');
  if(!b)return;
  try{await operate(b.dataset.cmd,b.dataset.id);}catch(err){flash(err.message);}
});
document.addEventListener('submit',async e=>{
  const f=e.target.closest('form[data-form]');
  if(!f)return;
  e.preventDefault();
  const b=e.submitter;
  if(b?.disabled)return;
  if(b)b.disabled=true;
  f.querySelector('.error')?.remove();
  try{await submit(f);}catch(err){
    if(f.isConnected) {
      const p=document.createElement('p');p.className='error';p.setAttribute('role','alert');p.textContent=err.message;f.append(p);
    } else {flash(err.message);}
  }finally{if(b)b.disabled=false;}
});
render();
