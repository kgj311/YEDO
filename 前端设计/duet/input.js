/* Shared by the single-baton stage and its pose monitor. The receiver owns the
   direction reference; an HTTP acknowledgement only starts acquisition. */
class HandheldCalibration extends HTMLElement {
  connectedCallback() {
    if (this.button) return;
    this.button = document.createElement("button");
    this.button.type = "button";
    this.button.textContent = "手持校准";
    this.button.title = "+X 棒尖指向屏幕中央，+Z 朝上";
    this.button.disabled = true;
    this.message = document.createElement("span");
    this.message.setAttribute("role","status");
    this.append(this.button, this.message);
    this.button.onclick = () => this.start();
  }

  available(info) {
    return !!(info?.connected && info.q && info.age != null && info.age < .8 && !info.centerButton);
  }

  show(text, done=false) {
    clearTimeout(this.noticeTimer);
    this.message.textContent = text;
    this.dispatchEvent(new CustomEvent("calibration-feedback",{detail:text}));
    if (done) this.noticeTimer = setTimeout(() => { this.message.textContent = ""; }, 5000);
  }

  async start() {
    const info = this.info;
    if (!this.available(info) || this.request) return;
    const request = this.request = {reference:info.reference, device:info.device, accepted:Infinity};
    this.button.disabled = true;
    this.show("+X 指向屏幕中央，+Z 朝上，正在取平均方向…");
    try {
      const response = await fetch("/pose/center", {method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({device:info.device,reference:info.reference,axis:"+X"}), signal:AbortSignal.timeout(2500)});
      if (!response.ok) throw Error();
      if (this.request !== request) return;
      request.accepted = performance.now();
      this.dispatchEvent(new Event("handheld-axis"));
    } catch {
      if (this.request !== request) return;
      this.request = null;
      this.show("校准未送达，请确认连接后重试");
      this.button.disabled = !this.available(this.info);
    }
  }

  update(info, pollStarted) {
    if (!this.button) return;
    if (this.info && info && this.info.device !== info.device) {
      this.request = null;
      clearTimeout(this.noticeTimer);
      this.message.textContent = "";
    }
    this.info = info;
    const request = this.request;
    if (request && (!info?.connected || info.age == null || info.age >= .8 || info.reference !== request.reference)) {
      this.request = null;
      this.show("姿态连接已变化，请重新校准");
    } else if (request && pollStarted >= request.accepted) {
      const g = info.gesture;
      if (g.axis !== "+X") {
        this.request = null;
        this.show("棒尖轴已切换，请重新校准");
      } else if (g.centered && !g.pending && this.available(info) && ["READY","STROKE"].includes(g.state)) {
        this.request = null;
        this.show("校准完成 · 可以连续挥拍", true);
      } else if (!request.reminded && performance.now()-request.accepted > 5000) {
        request.reminded = true;
        this.show("棒尖朝向屏幕片刻，接收器会继续取样");
      }
    }
    this.button.disabled = !this.available(info) || !!this.request;
  }
}
customElements.define("handheld-calibration",HandheldCalibration);

// One assignment serves the relay, the recital and the two-part score on this receiver.
class DuetInstruments extends HTMLElement {
  static key = "arcbeat.duet.pianoSeat";
  static get pianoSeat(){return this.current || "A";}
  static forSeat(seat){return seat===this.pianoSeat?"piano":"guitar";}
  static label(seat){return this.forSeat(seat)==="piano"?"钢琴":"原声吉他";}

  connectedCallback(){
    if(!this.select){
      const label=document.createElement("label");
      label.append("演奏乐器 ");
      this.select=document.createElement("select");
      this.select.add(new Option("A 钢琴 · B 原声吉他","A"));
      this.select.add(new Option("A 原声吉他 · B 钢琴","B"));
      label.append(this.select);this.append(label);
      this.select.onchange=()=>{
        DuetInstruments.current=this.select.value;
        try{localStorage.setItem(DuetInstruments.key,this.select.value);}catch{}
        dispatchEvent(new Event("duet-instruments-change"));
      };
      this.onStorage=e=>{
        if(e.key!==DuetInstruments.key && e.key!==null)return;
        this.restore();dispatchEvent(new Event("duet-instruments-change"));
      };
    }
    this.restore();addEventListener("storage",this.onStorage);
  }
  restore(){
    try{DuetInstruments.current=localStorage.getItem(DuetInstruments.key)==="B"?"B":"A";}catch{}
    this.select.value=DuetInstruments.pianoSeat;
  }
  disconnectedCallback(){removeEventListener("storage",this.onStorage);}
}
customElements.define("duet-instruments",DuetInstruments);

class BatonPicker extends HTMLElement {
  connectedCallback(){
    if(this.shadowRoot)return;
    const root=this.attachShadow({mode:"open"});
    root.innerHTML=`<style>
      :host([hidden]){display:none}button{font:inherit;cursor:pointer;color:#282921}
      button:disabled{cursor:default;opacity:.55}button:focus-visible{outline:2px solid #9b582c;outline-offset:2px}
      .opener,.action{border:1px solid #bab6a9;background:#f7f4ed;border-radius:20px;padding:6px 12px;font-size:12px}
      :host([data-stage]) .opener{min-height:34px;padding:0 11px;border:0;background:#ecd2a1;color:#2c271d;font:650 12px/1 system-ui;white-space:nowrap}
      @media(max-width:550px){:host([data-stage]) .opener{padding:0 7px}}
      dialog{box-sizing:border-box;width:min(490px,calc(100vw - 28px));max-height:82vh;padding:22px;border:1px solid #c7bfae;border-radius:14px;background:#faf8f2;color:#25261e;font:14px/1.5 system-ui,sans-serif;text-align:left}
      dialog::backdrop{background:#15181482}header,footer,.device{display:flex;align-items:center;justify-content:space-between;gap:12px}h2{margin:0;font:650 20px/1.3 system-ui}
      .close{background:transparent;border:0;padding:6px}.status{min-height:1.5em;margin:10px 0;color:#56574d}
      .device{border-top:1px solid #d6d3c7;padding:12px 0;flex-wrap:wrap}.id{display:block;font:11px/1.5 ui-monospace,monospace;color:#686a61;overflow-wrap:anywhere}
      .actions{display:flex;gap:5px}.bind{border:1px solid #b5b3a5;border-radius:8px;background:#fffdf6;padding:6px 9px;font-size:12px}.bind[aria-pressed=true]{background:#e2e8d6}
      footer{border-top:1px solid #d6d3c7;padding-top:14px}.seats{font-size:12px;color:#515448}
    </style><button type="button" class="opener" aria-haspopup="dialog">检索陌生设备</button>
    <dialog aria-labelledby="heading"><header><h2 id="heading">指挥棒与席位</h2><button type="button" class="close">关闭</button></header>
    <p class="status" role="status"></p><div class="list"></div><footer><span class="seats"></span><button type="button" class="action">重新检索</button></footer></dialog>`;
    const find=q=>root.querySelector(q), dialog=find("dialog"),list=find(".list"),status=find(".status"),refresh=find(".action");
    let busy=false;
    const request=async(path,data)=>{
      const res=await fetch("/ensemble/"+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data),signal:AbortSignal.timeout(28000)});
      if(res.status===404)throw Error("请从新版启动器重新打开接收器。");
      const payload=await res.json();
      if(!res.ok)throw Error(payload.error||"接收器未能完成请求。");
      return payload;
    };
    const draw=data=>{
      list.replaceChildren();
      for(const d of data.devices){
        const row=document.createElement("div");row.className="device";
        const label=document.createElement("div"),title=document.createElement("strong"),id=document.createElement("span"),actions=document.createElement("div");
        title.textContent=d.label||d.name||"陌生指挥棒";id.className="id";
        id.textContent=(d.address||d.id)+" · "+(d.online?"本接收器在线":d.seen?"本次检索可见":"上次绑定");
        label.append(title,id);actions.className="actions";
        for(const seat of ["A","B"]){
          const other=seat==="A"?"B":"A",same=data.seats[seat]===d.id,move=data.seats[other]===d.id;
          const button=document.createElement("button");button.type="button";button.className="bind";
          button.textContent=same?(data.fixed[seat]?"已绑定 "+seat:"固定为 "+seat):move?(data.seats[seat]?"与 "+seat+" 对调":"移到 "+seat):"绑定 "+seat;
          button.setAttribute("aria-pressed",String(same));button.disabled=same&&data.fixed[seat];
          button.onclick=()=>run("bind",{seat,id:d.id,revision:data.revision});
          actions.append(button);
        }
        row.append(label,actions);list.append(row);
      }
      find(".seats").textContent=["A","B"].map(seat=>{
        const d=data.devices.find(item=>item.id===data.seats[seat]);
        return seat+" · "+(d?(d.label||d.id.slice(-6)):"未指定");
      }).join("　");
    };
    async function run(path,args){
      if(busy)return;
      busy=true;refresh.disabled=true;list.inert=true;
      status.textContent=path==="discover"?"正在检索附近的指挥棒…":"正在保存席位…";
      try{
        const data=await request(path,args);draw(data);
        const found=data.devices.filter(d=>d.seen||d.online).length;
        status.textContent=path==="bind"?"席位已保存。连接状态以舞台的采样率为准。":
          found?"找到 "+found+" 支。选择要用于 A 或 B 的指挥棒。":"没有发现正在广播的指挥棒，请上电后重新检索。";
      }catch(e){status.textContent=e.message||"请检查蓝牙后重试。";}
      finally{busy=false;list.inert=false;refresh.disabled=false;}
    }
    this.openPicker=()=>{
      if(dialog.open)return;
      dialog.showModal();run("discover",{});
    };
    const opener=find(".opener");
    if(this.hasAttribute("data-stage"))opener.textContent="设备绑定";
    opener.onclick=this.openPicker;
    refresh.onclick=()=>run("discover",{});find(".close").onclick=()=>dialog.close();
    dialog.addEventListener("keydown",e=>e.stopPropagation());
    dialog.addEventListener("keyup",e=>e.stopPropagation());
  }
}
customElements.define("baton-picker",BatonPicker);

/* Dual-baton gallery adapter. Timestamps arrive on the receiver's monotonic clock. */
(() => {
  "use strict";
  if (!["/single-gallery","/duet-gallery"].includes(location.pathname)) return;
  let single = soloGallery;
  let bothSeats = single || relayGallery;
  let handheldSingle = single && location.pathname === "/single-gallery";
  const title = () => relayGallery ? "双人合奏" : handheldSingle ? "单棒连续挥拍" : single ? "单人画廊" : "双棒联调";
  const panel = document.createElement("section");
  panel.id = "duetPanel";
  panel.setAttribute("aria-label", title());
  panel.innerHTML = '<div class="duet-heading"><div><b>双棒联调</b><small id="duetMode">正在连接</small></div><a href="/duet" target="_blank" rel="noopener">校准窗口 ↗</a></div><div class="duet-cards"></div><p id="duetHelp"></p>';
  const ensembleLink = document.createElement("a");
  ensembleLink.href = "/ensemble";
  ensembleLink.textContent = "双棒合奏 ↗";
  panel.querySelector(".duet-heading a").before(ensembleLink);
  panel.querySelector(".duet-heading b").textContent = title();

  const modeSelect = $("sessionMode");
  const recitalOption = new Option("接力展演","showcase");
  modeSelect.add(recitalOption);
  const pathPicker = setupPathStylePicker();
  galleryShowcase = setupGalleryShowcase(pathPicker);
  const playMode = new URLSearchParams(location.search).get("playMode");
  if([...modeSelect.options].some(o=>o.value===playMode) && (relayGallery || playMode!=="showcase"))modeSelect.value=playMode;
  function syncOptions(){
    recitalOption.hidden=recitalOption.disabled=!relayGallery;
    for(const el of document.querySelectorAll(".duet-path-style"))el.hidden=!relayGallery;
    $("folioControls").setAttribute("aria-label",relayGallery?
      "欢乐颂双谱表。每小节首拍依次领奏、接奏、分向、同向合奏。可按 J、K 或一起挥动。":
      "欢乐颂，C 大调，四四拍。听示范或每小节首拍挥动一次。");
  }
  syncOptions();syncStageControls();
  const connection = document.createElement("div");
  connection.className = "baton-connection";
  connection.setAttribute("role","group");
  connection.setAttribute("aria-label","指挥棒连接");
  connection.innerHTML = '<button type="button" class="baton-connect">一键连接</button><span class="baton-link">A · 检查中</span><span class="baton-link">B · 检查中</span>';
  const connectButton = connection.querySelector("button");
  const discoverButton=document.createElement("button");
  discoverButton.type="button";discoverButton.className="baton-connect";
  discoverButton.textContent="检索陌生设备";discoverButton.setAttribute("aria-haspopup","dialog");
  connectButton.after(discoverButton);
  const seatLinks = [...connection.querySelectorAll(".baton-link")];
  const connectNote = document.createElement("p");
  connectNote.className = "baton-connect-note";
  connectNote.setAttribute("role","status");
  panel.prepend(connectNote);
  $("full").before(connection);
  panel.classList.toggle("single",single);
  document.querySelector(".transport").after(panel);
  const last = document.createElement("span");
  last.id = "duetLast";
  document.querySelector(".hud").prepend(last);
  $("btnArm").closest(".blk").hidden = true;
  $("mapX").closest(".blk").hidden = true;
  for (const key of ["Trigger","Rearm","Travel","Margin","Cross"]) $("p"+key).closest(".row").hidden = true;

  function createStrokeReadout() {
    const names = {R:"右", UR:"右上", U:"上", UL:"左上", L:"左", DL:"左下", D:"下", DR:"右下"};
    const readout = document.createElement("div");
    readout.className = "stroke-readout";
    readout.innerHTML = '<span class="stroke-arrow" aria-hidden="true">·</span><div><small>实际挥向 <span class="stroke-count"></span></small><strong>等待挥拍</strong></div>';
    document.querySelector(".stage-bottom").prepend(readout);
    const arrow = readout.querySelector(".stroke-arrow"), name = readout.querySelector("strong");
    const serial = readout.querySelector(".stroke-count");
    let count = 0;
    return (dir,player="") => {
      if (!dir && !count) return;
      count = dir ? count+1 : 0;
      arrow.textContent = dir ? GLYPH[dir] : "·";
      name.textContent = dir ? player+names[dir] : "等待挥拍";
      serial.textContent = dir ? "#"+count : "";
    };
  }
  const strokeReadout = createStrokeReadout();
  document.querySelector(".stroke-readout").hidden=!bothSeats;
  const boards = new Map();
  const seatPreference = KEY+"soloSeat";
  let preferredSeat = Number(localStorage.getItem(seatPreference));
  let activeBoard = null, choseOnline = false;
  let seatPicker;
  const cards = panel.querySelector(".duet-cards");
  const diagnostics = panel.querySelector('a[href="/duet"]');
  const stageCalibration=diagnostics.cloneNode(true);
  stageCalibration.className="stage-calibration-link";
  stageCalibration.setAttribute("aria-label","校准窗口");
  stageCalibration.innerHTML='校准<span class="cal-wide">窗口 ↗</span>';
  const stagePicker=document.createElement("baton-picker");
  stagePicker.setAttribute("data-stage","");
  $("stagePlayers").append(stageCalibration,stagePicker);
  discoverButton.onclick=()=>stagePicker.openPicker();
  let openDeviceList=new URLSearchParams(location.search).get("devices")==="1";
  function syncCalibrationLink(){
    const hash=single?(activeBoard?.n===2 || (!activeBoard && preferredSeat===2)?"baton-b":"baton-a"):"both";
    if(single)stage.dataset.batonSeat=hash==="baton-b"?"B":"A";
    else delete stage.dataset.batonSeat;
    stageCalibration.hash=diagnostics.hash=hash;
  }
  syncCalibrationLink();
  {
    seatPicker = document.createElement("div");
    seatPicker.className = "baton-picker";
    seatPicker.setAttribute("role","group");
    seatPicker.setAttribute("aria-label","演奏用棒");
    const label = document.createElement("span");
    label.textContent = "演奏用棒";
    seatPicker.append(label);
    cards.before(seatPicker);seatPicker.hidden=!single;
  }
  let singleStrokeCount = 0;
  let handCal;
  if (location.pathname==="/single-gallery") {
    handCal = document.createElement("handheld-calibration");
    $("sceneId").after(handCal);handCal.hidden=!handheldSingle;
    handCal.addEventListener("handheld-axis", () => strokeReadout(null));
    handCal.addEventListener("calibration-feedback", e => {
      if (activeBoard) {
        activeBoard.detail = e.detail; activeBoard.lamp = ""; render(activeBoard);
      }
    });
  }
  {
    const option = document.createElement("label");
    option.className = "duet-direction";
    const requireDirection = document.createElement("input");
    requireDirection.type = "checkbox";
    const preference = KEY+"singleRhythmDirection";
    requireDirection.checked = singleMatchDirection = localStorage.getItem(preference)!=="0";
    requireDirection.onchange = () => {
      singleMatchDirection = requireDirection.checked;
      localStorage.setItem(preference,singleMatchDirection?"1":"0");
    };
    option.append(requireDirection,"节拍模式也判挥向");
    ensembleLink.before(option);option.hidden=!bothSeats;
  }
  const run = crypto.randomUUID();
  let offset = null, events = null, generation = 0, simulation = false, online = false;
  let visibleSince = performance.now(), statusTimer, clockTimer, statusSequence = 0;

  if (strokeReadout) duetResetReadout = mode => {
    strokeReadout(null);
    singleStrokeCount = 0; last.textContent = mode==="rhythm" ? "等待第一挥" : "";
    for (const b of boards.values()) {
      b.detail = "等待挥棒"; b.lamp = ""; b.holdStroke = null; render(b);
    }
  };

  async function json(path, data) {
    const options = {cache:"no-store", signal:AbortSignal.timeout(path === "/feedback/hit" ? 5500 : 2500)};
    if (data) Object.assign(options, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)});
    const response = await fetch(path, options);
    if (!response.ok) throw Error(String(response.status));
    return response.status === 204 ? null : response.json();
  }

  function makeBoard(info, index) {
    const n = index + 1, key = single || !index ? "J" : "K";
    const label = index ? "B 棒" : "A 棒";
    const row = document.createElement("div");
    row.className = "duet-row";
    row.style.setProperty("--baton", index ? "#35748b" : "#ae552f");
    row.innerHTML = '<strong></strong><span class="duet-status"></span><div class="duet-controls"><button class="duet-center">归中</button></div><span class="duet-result"></span>';
    row.querySelector("strong").textContent = bothSeats ? label : n+" 号棒";
    const b = {device:info.device, owner:"duet:"+n, n, label, row, info, reference:null, seq:null,
      light:null, lampSeq:0, busy:false, pending:null, detail:"等待挥棒", lamp:"", key,
      pressed:null, command:Promise.resolve()};
    {
      const button = b.pick = document.createElement("button");
      button.type = "button";
      button.onclick = () => {
        preferredSeat = n;
        localStorage.setItem(seatPreference,String(n));
        selectBoard(b);
      };
      seatPicker.append(button);
    }
    if (simulation) {
      const select = document.createElement("select");
      select.setAttribute("aria-label", n+" 号棒模拟挥动方向");
      for (const dir of DIRS) select.add(new Option(GLYPH[dir],dir));
      select.value = index ? "U" : "R";
      const btn = document.createElement("button");
      btn.className = "duet-stroke";
      btn.textContent = "挥棒 "+key;
      row.querySelector(".duet-controls").append(select,btn);
      b.select = select;
      btn.onpointerdown = e => {
        if (e.button !== 0) return;
        e.preventDefault(); btn.setPointerCapture(e.pointerId); simulate(b,true);
      };
      btn.onpointerup = btn.onpointercancel = btn.onlostpointercapture = () => simulate(b,false);
      btn.onclick = e => { if (e.detail === 0) { simulate(b,true); simulate(b,false); } };
    }
    const centerButton = row.querySelector(".duet-center");
    if (handheldSingle) centerButton.textContent = "手持校准";
    centerButton.onclick = async () => {
      if (handheldSingle) { handCal.start(); return; }
      try {
        await json("/pose/center",{device:b.device, reference:b.info.reference, axis:b.info.gesture.axis});
        b.detail = "指向屏幕中央，保持静止"; render(b);
      } catch { b.detail = "归中失败，请检查连接后重试"; render(b); }
    };
    if(!simulation){
      b.calibration=document.createElement("handheld-calibration");
      centerButton.after(b.calibration);
      b.calibration.addEventListener("calibration-feedback", e=>{
        b.detail=e.detail;b.lamp="";render(b);
      });
    }
    if (!single) cards.append(row);
    boards.set(b.device,b);configureBoard(b);
    return b;
  }

  function configureBoard(b){
    b.key=single || b.n===1?"J":"K";
    const center=b.row.querySelector(".duet-center");
    center.hidden=!!b.calibration && relayGallery;
    center.textContent=handheldSingle?"手持校准":"归中";
    if(b.calibration)b.calibration.hidden=!relayGallery;
    b.row.querySelector("strong").textContent=bothSeats?b.label:b.n+" 号棒";
    const stroke=b.row.querySelector(".duet-stroke");
    if(stroke)stroke.textContent="挥棒 "+b.key;
  }
  function render(b) {
    b.row.querySelector(".duet-result").textContent = [b.detail,b.lamp].filter(Boolean).join(" · ");
  }

  function livePose(info) {
    return info?.connected && info.age != null && info.age < .8;
  }

  function selectBoard(b) {
    if (activeBoard !== b) {
      if (activeBoard) {
        if (activeHolds.has(activeBoard.owner))releaseHold(activeHolds.get(activeBoard.owner));
        simulate(activeBoard,false,activeBoard.pressed);
        reset(activeBoard);
      }
      activeBoard = b;
      visibleSince = performance.now();
      singleStrokeCount = 0; strokeReadout(null); last.textContent = "";
      b.detail = "等待挥棒"; b.lamp = ""; b.holdStroke = null; render(b);
      cards.replaceChildren(b.row);
      syncCalibrationLink();
    }
    for (const item of boards.values()) item.pick.setAttribute("aria-pressed",String(item === b));
    if (handheldSingle) {
      handCal.update(b.info,b.pollStarted);
      b.row.querySelector(".duet-center").disabled = handCal.button.disabled;
    }
    const label = b.row.querySelector(".duet-status").textContent;
    setDevice(b.label+" · "+(online ? label : "数据流连接中"),online && livePose(b.info));
  }

  let askedToConnect = false;
  let connectError = "";

  function showLinks(infos) {
    const sampling = [];
    seatLinks.forEach((link, index) => {
      const label = index ? "B" : "A";
      const info = infos?.[index];
      const fresh = livePose(info);
      if (fresh) sampling.push(label);
      let state = "接收器离线";
      if (info) {
        if (fresh) state = info.hz > 0 ? Math.round(info.hz)+" Hz" : "采样中";
        else if (info.connected) state = info.age == null ? "等首帧" : "采样暂停";
        else state = info.message==="等待选择指挥棒" ? "待绑定" : info.message?.includes("正在连接") ? "连接中" : "待连接";
      }
      link.dataset.state = fresh ? "live" : info?.connected ? "waiting" : "idle";
      link.textContent = label+" · "+state;
    });
    if (!askedToConnect) return;
    let note = connectError;
    if (!note) {
      if (!infos) note = "接收器离线。请打开画廊启动器，再点一键连接。";
      else if (sampling.length === 2) note = "A、B 棒都在采样，可以手持校准。";
      else if (infos.some(info => info.connected && !livePose(info))) note = "蓝牙已接通，正在等待六轴数据。";
      else if (sampling.length === 1) {
        const other = sampling[0] === "A" ? "B" : "A";
        const waiting = infos[other==="A"?0:1]?.message==="等待选择指挥棒";
        note = sampling[0]+" 棒正在采样。"+(waiting?"点「检索陌生设备」可绑定 "+other+" 棒。":"正在查找 "+other+" 棒的蓝牙广播。");
      }
      else note = "正在查找指挥棒。请打开棒的电源，放在电脑附近。";
    }
    if (connectNote.textContent !== note) connectNote.textContent = note;
  }

  connectButton.onclick = async () => {
    if (connectButton.disabled) return;
    askedToConnect = true;
    connectError = "";
    connectButton.disabled = true;
    connectButton.textContent = "连接中…";
    connectNote.textContent = "正在联系蓝牙接收器…";
    try {
      // The receiver scans for missing seats. Leave the active player's stream and hold intact.
      await json("/ensemble/reconnect",{});
    } catch {
      connectError = "连接请求未送达。请确认画廊接收器已启动，再点一键连接。";
    } finally {
      if (!document.hidden) await status();
      connectButton.textContent = "一键连接";
      connectButton.disabled = false;
    }
  };

  async function status() {
    clearTimeout(statusTimer);
    const sequence = ++statusSequence, pollStarted = performance.now();
    try {
      const data = await json(bothSeats ? "/ensemble/poses" : "/poses");
      if (sequence !== statusSequence) return;
      simulation = data.transport === "SIM";
      connection.hidden = connectNote.hidden = stagePicker.hidden = simulation;
      if(openDeviceList && !simulation){
        openDeviceList=false;stagePicker.openPicker();
      }
      if (!simulation) showLinks(data.boards);
      $("duetMode").textContent = (simulation ? "模拟接收器" : "蓝牙接收器")+" · v"+data.galleryVersion;
      $("duetHelp").textContent = modeSelect.value==="showcase"
        ? "+X 棒尖朝屏幕，+Z 朝上。A、B 分别手持校准，方块碰环时按提示挥棒。键盘排练用 J 和 K。"
        : relayGallery && scene===folioIndex
        ? "看谱下的金绿拍点。四小节依次领奏、接奏、分向、同向合奏。键盘用 J 和 K。"
        : relayGallery
        ? "+X 棒尖朝屏幕、+Z 朝上，两人分别校准。金色领奏、绿色接奏，两条光路分向，双色同路合奏。键盘用 J、K。长音保持到尾端。"
        : simulation && single ? "J 挥出选定方向。方向键和 Q E Z C 控制模拟棒，长音保持到收尾。"
        : simulation
        ? "J / K 挥出各自选定的方向。跟谱时，方向键和 Q E Z C 控制一号棒，加 Shift 控制二号棒。长音保持到收尾。"
        : handheldSingle ? `+X 棒尖指向屏幕中央，+Z 朝上，点「手持校准」并自然握住约半秒。音符到点前后 ${hitWindowMs} 毫秒内可以命中，前后 ${perfectWindowMs} 毫秒内为 Perfect。勾选「节拍模式也判挥向」后，↗ 可打 ↑ 或 →，↑ 或 → 也可打 ↗。`
        : "开机平放约两秒，再分别指向屏幕中央，按下并松开棒上的 P29 或点击「归中」。每次挥出后回到中央。";
      let ready = 0;
      for (const [i,info] of data.boards.entries()) {
        const b = boards.get(info.device) || makeBoard(info,i);
        b.info = info; b.pollStarted = pollStarted;
        const live = livePose(info);
        if (b.pick) b.pick.textContent = b.label+" · "+(live ? "在线" : info.connected ? "等待采样" : "待连接");
        const usable = live && info.gesture.centered && (!handheldSingle || ["READY","STROKE"].includes(info.gesture.state));
        if (usable) ready++;
        const state = !live ? (info.connected ? "等待六轴数据" : info.message?.includes("中断") ? info.message : "等待连接") : !info.q ? (single ? "读取手持姿态" : "静置校准中") : info.gesture.pending ? "归中中" : usable ? (single && info.gesture.state === "STROKE" ? "可折返接拍" : "就绪") : "待归中";
        b.row.querySelector(".duet-status").textContent = state + (live ? " · "+Math.round(info.hz)+" Hz" : "");
        if(b.calibration)b.calibration.update(info,pollStarted);
        b.row.querySelector(".duet-center").disabled = !live || !info.q;
        if (!live) reset(b);
        render(b);
      }
      if (single) {
        const list = [...boards.values()];
        const firstLive = list.find(b=>livePose(b.info));
        const b = list.find(item=>item.n === preferredSeat) ||
          (choseOnline ? activeBoard : firstLive) || list[0];
        if (firstLive) choseOnline = true;
        if(b)selectBoard(b);
      } else {
        setDevice((simulation?"模拟双棒":"蓝牙双棒")+" · "+(online ? ready+"/"+data.boards.length+" 就绪" : "连接数据流中"), online && ready > 0);
      }
    } catch {
      if (sequence !== statusSequence) return;
      showLinks(null);
      if (handCal) handCal.update(null,pollStarted);
      setDevice("指挥棒接收器离线");
      for (const b of boards.values()) {
        b.info = null;
        if (b.pick) b.pick.textContent = b.label+" · 接收器离线";
        reset(b); b.row.querySelector(".duet-status").textContent = "接收器离线";
        if(b.calibration)b.calibration.update(null,pollStarted);
        b.row.querySelector(".duet-center").disabled = true;
      }
    } finally { if (!document.hidden && sequence === statusSequence) statusTimer = setTimeout(status,700); }
  }

  function reset(b) {
    inputUp(b.owner,performance.now(),true);
    b.seq = b.reference = b.light = b.lightJob = b.pending = null;
  }

  function simulate(b, down, source="button", dir=b.select?.value) {
    if (!simulation || !b.select) return;
    if (down ? b.pressed !== null : !b.pressed || b.pressed !== source) return;
    b.pressed = down ? source : null;
    b.command = b.command.then(() => json("/duet/simulate",{device:b.device,dir,down}))
      .catch(() => { b.detail = "模拟输入失败"; render(b); });
  }

  function simKey(e,down) {
    if (relayGallery && (e.code==="KeyJ" || e.code==="KeyK")) return;
    if (!simulation || e.metaKey || e.ctrlKey || e.altKey || e.repeat) return;
    if (down && ($("settings").open || ["INPUT","SELECT","TEXTAREA"].includes(e.target.tagName))) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    const dir = KB[key];
    const list = single ? (activeBoard ? [activeBoard] : []) : [...boards.values()];
    const b = down
      ? (dir ? list[!single && e.shiftKey ? 1 : 0] : list.find(item=>e.code === "Key"+item.key))
      : list.find(item=>item.pressed === e.code);
    if (!b || !b.select) return;
    e.preventDefault(); e.stopImmediatePropagation();
    simulate(b,down,e.code,dir || b.select.value);
  }
  // Capture handled strokes before the gallery's single-key handler.
  addEventListener("keydown",e=>simKey(e,true),true);
  addEventListener("keyup",e=>simKey(e,false),true);
  addEventListener("blur",()=>{for (const b of boards.values()) simulate(b,false,b.pressed);});

  // Keep at most one recent successor per lamp. A slow LED never holds up adjudication.
  async function sendLight(b, job) {
    b.busy = true; b.lightJob = job;
    try {
      const ack = await json("/feedback/hit", {device:b.device,lightLink:job.epoch,session:run,seq:job.seq});
      if (b.lightJob === job && b.light === job.epoch && ack.seq === job.seq)
        b.lamp = simulation ? "模拟灯已回执" : "棒灯已回执";
    } catch { if (b.lightJob === job && b.light === job.epoch) b.lamp = "棒灯未回执"; }
    finally {
      render(b); b.busy = false;
      const next = b.pending; b.pending = null;
      if (next && next.epoch === b.light && performance.now()-next.at < 220) sendLight(b,next);
    }
  }

  function showStroke(b,dir,result,count=singleStrokeCount) {
    b.detail = (single ? "第 "+count+" 挥 · " : relayGallery ? (b.n===1?"A ":"B ") : b.n+" 号 ")+GLYPH[dir]+" "+result;
    b.lamp = ""; last.textContent = b.detail; render(b);
  }

  duetContact = (owner,dir,kind) => {
    const b = [...boards.values()].find(board=>board.owner === owner);
    if (!b || (single && b !== activeBoard)) return;
    const label = {tap:"试拍",perfect:"Perfect",good:"Good",catch:"接住",release:"长音完成",broken:"长音中断"}[kind] || kind;
    if (kind === "catch") b.holdStroke = singleStrokeCount;
    const ended = kind === "release" || kind === "broken";
    showStroke(b,dir,label,ended ? b.holdStroke ?? singleStrokeCount : singleStrokeCount);
    if (ended) b.holdStroke = null;
    if (kind === "catch" || kind === "broken") return;
    if (!b.light) { b.lamp = "灯未连接"; render(b); return; }
    const job = {seq:++b.lampSeq, epoch:b.light, at:performance.now()};
    if (b.busy) b.pending = job; else sendLight(b,job);
  };

  function frame(f) {
    const b = boards.get(f.device);
    if (!b || (single && b !== activeBoard) || offset === null || document.hidden) return;
    if (b.reference !== f.reference) { reset(b); b.reference = f.reference; }
    if (b.seq !== null) {
      const step = (f.seq-b.seq) >>> 0;
      if (!step || step >= 0x80000000) return;
      if (step !== 1) inputUp(b.owner,performance.now(),true);
    }
    b.seq = f.seq; b.light = f.light;
    const now = performance.now(), t = f.t + offset;
    // Show the receiver's direction before the tighter scoring window and scene rules.
    const swingTime = f.swing ? t-f.swing.lag : -Infinity;
    if (strokeReadout && f.continuous && f.angles && swingTime>=visibleSince && now-t<800) {
      strokeReadout(f.swing.dir,relayGallery?(b.n===1?"A · ":"B · "):"");
    }
    if (!f.continuous || !f.angles || now-t > duetFrameMaxAge || t < visibleSince || $("settings").open) {
      inputUp(b.owner,now,true); return;
    }
    const swing = f.swing && swingTime >= Math.max(duetSessionStart,visibleSince) &&
      !(scene===folioIndex && (auditionPending || auditionStart!==null)) ? f.swing : null;
    if (single && swing) singleStrokeCount++;
    const holding = activeHolds.has(b.owner);
    if (!holding && !swing) return;
    const [x,y] = swing?.origin || [0,0];
    const dx=f.angles[0]-x,dy=f.angles[1]-y;
    const motion=swing && Math.hypot(dx,dy)>.001 ? {az:Math.atan2(dy,dx)*180/Math.PI} : null;
    if (holding) {
      if(swing)moveWithStroke(swing.dir,swing.speed,motion);
      if (single && swing) showStroke(b,swing.dir,"长音保持中");
      sampleHold({x:f.angles[0],y:f.angles[1]},t+P.offset,now,b.owner);
    } else {
      if (single) showStroke(b,swing.dir,"已识别");
      else { b.detail=GLYPH[swing.dir]+" 挥出"; b.lamp=""; render(b); }
      const result = strike(swing.dir,t-swing.lag+P.offset,swing.speed,null,b.owner,{x,y},null,motion);
      if (typeof result === "string") showStroke(b,swing.dir,result);
    }
  }

  async function sync(id) {
    const samples = [];
    for (let i=0;i<3;i++) {
      const start = performance.now(), data = await json("/duet/clock"), end = performance.now();
      samples.push({rtt:end-start, shift:(start+end)/2-data.t});
    }
    if (generation === id) offset = samples.sort((a,b)=>a.rtt-b.rtt)[0].shift;
  }

  function stop() {
    generation++; clearTimeout(clockTimer); events?.close(); events = null; online = false; offset = null;
    for (const b of boards.values()) { simulate(b,false,b.pressed); reset(b); }
  }

  async function connect() {
    stop();
    const id = generation;
    try {
      if(bothSeats)await json("/ensemble/connect",{});
      await sync(id);
      if (id !== generation) return;
      const stream = events = new EventSource(bothSeats ? "/ensemble/frames" : "/duet/frames");
      stream.onopen = () => { online = true; };
      stream.onmessage = ({data}) => { for (const f of JSON.parse(data)) frame(f); };
      stream.onerror = () => {
        stop(); setDevice("指挥棒数据流重连中");
        if (!document.hidden) clockTimer = setTimeout(connect,600);
      };
      async function refreshClock() {
        try { await sync(id); } catch { /* The SSE connection owns reconnects. */ }
        if (generation === id) clockTimer = setTimeout(refreshClock,10000);
      }
      clockTimer = setTimeout(refreshClock,10000);
    } catch {
      if (generation === id && !document.hidden) clockTimer = setTimeout(connect,700);
    }
  }

  document.addEventListener("visibilitychange",()=>{
    if (document.hidden) { statusSequence++; stop(); clearTimeout(statusTimer); }
    else { visibleSince = performance.now(); clearTimeout(statusTimer); status(); connect(); }
  });
  addEventListener("gallery-players-change",()=>{
    const sameStream=bothSeats===(soloGallery || relayGallery);
    single=soloGallery;bothSeats=single || relayGallery;
    handheldSingle=single && location.pathname==="/single-gallery";
    panel.setAttribute("aria-label",title());panel.querySelector(".duet-heading b").textContent=title();
    panel.classList.toggle("single",single);
    seatPicker.hidden=!single;if(handCal)handCal.hidden=!handheldSingle;
    panel.querySelector(".duet-direction").hidden=!bothSeats;
    document.querySelector(".stroke-readout").hidden=!bothSeats;syncOptions();
    visibleSince=performance.now();choseOnline=false;activeBoard=null;syncCalibrationLink();
    for(const b of boards.values()){simulate(b,false,b.pressed);configureBoard(b);}
    if(!sameStream){
      stop();boards.clear();cards.replaceChildren();
      for(const el of seatPicker.querySelectorAll("button"))el.remove();
    }else if(single){
      const list=[...boards.values()];
      const b=list.find(v=>v.n===preferredSeat) || list.find(v=>livePose(v.info)) || list[0];
      if(b)selectBoard(b);
    }else cards.replaceChildren(...[...boards.values()].map(b=>b.row));
    duetResetReadout?.(session?.mode);
    statusSequence++;clearTimeout(statusTimer);
    if(!document.hidden){status();if(!sameStream)connect();}
  });
  if (!document.hidden) { status(); connect(); }
})();

function setupPathStylePicker(){
  const key=KEY+"duetPathStyle";
  const query=new URLSearchParams(location.search).get("pathStyle");
  const initial=["split","fused"].includes(query)?query:localStorage.getItem(key);
  duetPathStyle=initial==="fused"?"fused":"split";
  const buttons=[];
  let windowPicker;
  function choose(value){
    duetPathStyle=value;localStorage.setItem(key,value);
    const url=new URL(location.href);url.searchParams.set("pathStyle",value);
    history.replaceState(history.state,"",url);
    for(const button of buttons)button.setAttribute("aria-pressed",String(button.value===value));
    stage.focus({preventScroll:true});
  }
  for(const host of [document.querySelector(".transport"),document.querySelector(".stage-actions")]){
    const group=document.createElement("div");group.className="duet-path-style";
    group.setAttribute("role","group");group.setAttribute("aria-label","共用路径配色");
    const label=document.createElement("span");label.textContent="路径";group.append(label);
    for(const [value,text] of [["split","双色对半"],["fused","融合色"]]){
      const button=document.createElement("button");
      button.type="button";button.value=value;button.textContent=text;
      button.setAttribute("aria-pressed",String(value===duetPathStyle));
      button.onclick=()=>choose(value);buttons.push(button);group.append(button);
    }
    if(host.classList.contains("transport")){
      host.insertBefore(group,$("metro"));
      windowPicker=group;
    }
    else host.append(group);
  }
  return windowPicker;
}

// The recital is a short authored score on the gallery's existing transport.
function setupGalleryShowcase(pathPicker) {
  const phrases = [
    {scene:"santalarch", seats:"A",  dirs:["U","R","D","L"], melody:["R","U","L","U"]},
    {scene:"santalarch", seats:"B",  dirs:["L","R","D","L"], melody:["U","L","DL","L"]},
    {scene:"osply",      seats:"AB", split:true,  dirs:["L","U","R","D"], melody:["L","DL","L","U"]},
    {scene:"osply",      seats:"AB", dirs:["U","R","D","L"], melody:["R","U","L","R"]},
    {scene:"kyoshin",    seats:"B",  dirs:["R","D","L","U"], melody:["L","U","UR","R"]},
    {scene:"kyoshin",    seats:"A",  dirs:["U","D","L","U"], melody:["U","UR","L","U"]},
    {scene:"kyoshin",    seats:"AB", dirs:["U","L","D","R"], melody:["L","U","UR","R"]}
  ];
  const sceneIds = phrases.map(p=>scenes.findIndex(s=>s.slug===p.scene));
  const partAt = beat=>Math.max(0,Math.min(phrases.length-1,Math.floor((beat-countIn)/4)));
  const sceneAt = beat=>sceneIds[partAt(beat)];
  const cue = document.createElement("div");
  cue.className = "recital-cue";
  cue.hidden = true;
  cue.innerHTML = '<span class="recital-seats" aria-hidden="true"><i>A</i><i>B</i></span><div><strong></strong><small></small></div><span class="recital-meter" aria-hidden="true"><i></i><i></i><i></i><i></i></span>';
  $("sceneId").after(cue);
  const [cueTitle,cueNext] = cue.querySelectorAll("strong,small");
  cueTitle.setAttribute("role","status");
  const dots = [...cue.querySelectorAll(".recital-meter i")];
  const strip = document.createElement("section");
  strip.className = "recital-program";
  strip.hidden = true;
  strip.setAttribute("aria-label","双人展演");
  strip.innerHTML = '<div class="recital-copy"><h2>门廊 · 折光 · 光廊</h2><p></p></div><div class="recital-actions"><button type="button" class="recital-watch">看示范</button><button type="button" class="recital-play">双人上场</button></div>';
  stage.after(strip);
  const actions=strip.querySelector(".recital-actions");
  const verdict=$("big"),verdictHome=verdict.nextElementSibling,hud=$("scoreBig").parentElement;
  const copy = strip.querySelector("p"), watch = strip.querySelector(".recital-watch"), play = strip.querySelector(".recital-play");
  const welcome = "金色领奏，绿色接奏。两路分开时各接自己的颜色，双色同路时一起挥。键盘用 J / K。";
  let result = "", displayedPart = "", displayedBeat = -1;
  function label(seats,split=false){return split?"分向合奏":seats==="AB"?"双人合拍":seats+" · "+(seatInstrument(seats)==="piano"?"钢琴":"原声吉他");}
  function showCue(seats,title,next,beat=-1){
    if(cue.dataset.seats!==seats)cue.dataset.seats=seats;
    if(cueTitle.textContent!==title)cueTitle.textContent=title;
    if(cueNext.textContent!==next)cueNext.textContent=next;
    if(beat!==displayedBeat){
      displayedBeat=beat;
      dots.forEach((dot,i)=>dot.classList.toggle("on",i===beat));
    }
  }
  function controls(){
    const enabled=$("sessionMode").value==="showcase";
    stage.classList.toggle("recital",enabled);
    strip.hidden=cue.hidden=!enabled;
    strip.inert=immersive;
    const pickerAnchor=enabled?actions:$("metro");
    if(pathPicker.nextElementSibling!==pickerAnchor)pickerAnchor.before(pathPicker);
    if(enabled && verdict.parentElement!==hud)hud.append(verdict);
    else if(!enabled && verdict.parentElement===hud)verdictHome.before(verdict);
    if(!enabled)return;
    const g=session?.mode==="showcase"?session:null;
    if(!g){
      showCue("AB",result?"展演结束":"双人展演",result || "A 先开场 · B 接下一句");
      if(!result)hint("看示范，或点「双人上场」开始");
      if(!result && !location.hash && !displayedPart && scene!==sceneIds[0]){
        chooseScene(sceneIds[0],false);
        hint("看示范，或点「双人上场」开始");
      }
    }
    copy.textContent = result || welcome;
    watch.textContent = g?.preview?"停止示范":"看示范";
    watch.setAttribute("aria-pressed",String(!!g?.preview));
    play.textContent = g && !g.preview?"结束展演":result?"再演一次":"双人上场";
    $("stagePlay").textContent = g?"结束展演":result?"再演一次":"双人上场";
  }
  function start(preview){
    if(session?.mode==="showcase" && session.preview===preview){finish();return;}
    setMode("showcase",preview);
    stage.focus({preventScroll:true});
  }
  watch.onclick=()=>start(true);
  play.onclick=()=>start(false);
  document.addEventListener("visibilitychange",()=>{if(document.hidden && session?.mode==="showcase")finish();});
  function prepare(g,preview){
    result=displayedPart="";displayedBeat=-2;
    g.preview=preview;g.spacing=1;g.joined=0;g.seatHits={A:0,B:0};
    g.notes=phrases.flatMap((p,bar)=>p.dirs.map((dir,i)=>({
      index:bar*4+i,beat:countIn+bar*4+i,family:sceneIds[bar],dir,toneDir:p.melody[i],
      seats:p.seats,hits:{},spacing:1,hold:0,done:false
    })));
    for(const n of g.notes){
      const phrase=phrases[Math.floor(n.index/4)];
      assignParts(n,phrase.split?"split":phrase.seats);
      n.hits={};
    }
    g.jointTotal=g.notes.filter(n=>n.seats==="AB" && !n.split).length;
    prepareAcademy();
  }
  function playSeat(n,seat,when,quality,out){
    const bass=seat==="B",interval=bass?(n.seats==="AB"?-5:-12):0;
    const midi=69+12*Math.log2(PITCH[n.toneDir]/440)+interval;
    Music.instrument(seatInstrument(seat),midi,when,Math.min(.48,48/transport.bpm),.44+.32*quality,out);
  }
  function soundBeat(beat,when){
    const n=session.notes[beat-countIn];
    if(!n)return;
    for(const seat of n.seats){
      playSeat(n,seat,when,1,Music.backing);
    }
  }
  function hit(g,n,seat,dir,owner,delta,now){
    if(n.done || n.hits[seat]!==undefined || !n.seats.includes(seat))return;
    n.hits[seat]=delta;g.seatHits[seat]++;
    const quality=Math.pow(clamp01(1-Math.abs(delta)/hitWindowMs),.7);
    const together=n.seats==="AB" && !n.split;
    const completed=n.seats.length===Object.keys(n.hits).length;
    const part=n.parts[seat];part.done=true;
    if(g.preview || n.family>=academyIndex)strikeOrnament(n.family,part.dir,now);
    if(n.family===academyIndex)academyStrike(part.dir,now,quality,seat);
    if(!g.preview){
      const when=Music.accentTime(n.beat);
      if(when!==null)playSeat(n,seat,when,quality,Music.accents);
    }
    const kind=Math.abs(delta)<=perfectWindowMs?"perfect":"good";
    contact(part.dir,n.family,quality,kind,now,owner,part,dir,seat);
    if(together)g.joinFlash={n,time:now,complete:completed};
    if(completed){
      n.done=true;
      const worst=Math.max(...Object.values(n.hits).map(Math.abs));
      const grade=award(Math.pow(clamp01(1-worst/hitWindowMs),.7),worst);
      if(together)g.joined++;
      feedback(together?"合拍":grade,together?g.joined+" / "+g.jointTotal:n.split?"分向合奏":seat,now,n);
    }else feedback(seat+" 已到","等 "+(seat==="A"?"B":"A"),now,n);
  }
  function strike(dir,hostMs,owner){
    const g=session,seat=inputPlayer(owner);
    if(g.preview || !seat)return;
    const beat=transport.at(hostMs);
    const n=g.notes[Math.round(beat-countIn)];
    const delta=n?hostMs-transport.time(n.beat):Infinity;
    const baton=owner.startsWith("duet:"),expected=n?.parts[seat]?.dir;
    const guidance=!n || Math.abs(delta)>hitWindowMs?"等待拍点":
      !n.seats.includes(seat)?"伴奏":
      n.done || n.hits[seat]!==undefined?"本拍已挥":
      baton && singleMatchDirection && !matchesNoteDirection(dir,expected,true)?"跟随自己的光路":"";
    if(guidance)return guidance;
    const actual=baton?dir:expected;
    counts[actual]++;$("c"+actual).textContent=counts[actual];
    hit(g,n,seat,actual,owner,delta,performance.now());
  }
  function frame(now,beat){
    const g=session,part=partAt(beat),p=phrases[part];
    if(scene!==sceneIds[part])chooseScene(sceneIds[part],false);
    const early=beat<countIn;
    const next=part+1<phrases.length?"下一句 · "+label(phrases[part+1].seats,phrases[part+1].split):"最后一句";
    const status=(g.preview?"示范 · ":"")+(early?"预备四拍":next);
    if(displayedPart!==status){
      displayedPart=status;
      hint(early?"看方块从中心飞出，在碰环时挥拍":g.preview?"示范演奏中":p.split?"两条光路，各接自己的颜色":p.seats==="AB"?"双色同路，一起挥":"方块碰环时，朝它的方向挥");
    }
    const missAfter=hitWindowMs+duetFrameMaxAge+60+Math.max(0,-P.offset);
    for(const n of g.notes){
      if(n.done)continue;
      const lag=now-transport.time(n.beat);
      if(g.preview && lag>=0 && lag<=missAfter){
        for(const seat of n.seats){
          hit(g,n,seat,n.parts[seat].dir,null,0,now);
        }
      }else if(lag>missAfter){
        n.done=true;score.miss++;score.combo=0;updateScore();
        const missing=[...n.seats].filter(seat=>n.hits[seat]===undefined).join("、");
        feedback(n.seats==="AB"?"未合拍":"错过",missing+" · "+GLYPH[n.dir],now,n);
      }
    }
    // Announce the next playable note as soon as the previous seat has landed.
    const upcoming=g.notes.find(n=>!n.done && now-transport.time(n.beat)<=hitWindowMs);
    if(early){
      showCue("A","准备 · "+Math.min(4,Math.ceil(countIn-beat)),"金色领奏",mod(Math.max(0,Math.floor(beat)),4));
    }else if(upcoming){
      const bar=Math.floor(upcoming.index/4),first=Object.keys(upcoming.hits)[0];
      const title=first?"等 "+(first==="A"?"B":"A")+" 合拍":label(upcoming.seats,upcoming.split);
      const after=bar+1<phrases.length?"下一句 · "+label(phrases[bar+1].seats,phrases[bar+1].split):"最后一句";
      showCue(upcoming.seats,title,first?first+" 已挥":after,upcoming.index%4);
    }else showCue("B","收拍","展演结束",3);
    if(beat>=countIn+g.notes.length && g.notes.every(n=>n.done))finish(true);
  }
  function end(g,finished){
    if(!finished){result="";return;}
    result=(g.preview?"示范结束":"本次演奏")+" · 合拍 "+g.joined+" / "+g.jointTotal+" · A 命中 "+g.seatHits.A+" · B 命中 "+g.seatHits.B;
  }
  function drawJoin(c,now){
    const flash=session.joinFlash;
    if(!flash)return;
    const age=(now-flash.time)/470;
    if(age<0 || age>=1)return;
    const active=flash.n,joined=flash.complete,angle=-BASE[active.dir]*Math.PI/180,edge=boundary(angle);
    c.save();c.rotate(angle);
    for(const [seat,side,color] of [["A",-1,objectInks.A.edge],["B",1,objectInks.B.edge]]){
      const lit=active.hits[seat]!==undefined;
      if(!lit)continue;
      c.globalAlpha=1-age;
      c.strokeStyle=color;c.lineWidth=lit?3:1.6;c.lineCap="round";
      const end=edge,spread=side*edge*.08;
      c.beginPath();c.moveTo(edge*.11,side*edge*.08);
      c.bezierCurveTo(end*.48,spread*2,end*.77,spread,end,side*edge*.018);c.stroke();
    }
    if(joined){
      c.globalAlpha=1-age;c.strokeStyle="#fff4cb";c.lineWidth=2.3;
      c.beginPath();c.ellipse(edge,0,4+age*edge*.19,6+age*edge*.30,0,0,TAU);c.stroke();
    }
    c.restore();
  }
  return {sceneAt,prepare,frame,strike,end,controls,drawJoin,soundBeat,clearResult(){result="";}};
}
