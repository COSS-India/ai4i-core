/* Shared by adopter-admin-guide.html and institution-admin-guide.html: checklist, screenshot lightbox, navigation, search and Print guide. */
(function(){
  // Readiness progress lives under the key earlier versions used, keyed by checkbox id.
  // Both onboarding guides share this key, so writes merge rather than replace.
  var boxes=Array.prototype.slice.call(document.querySelectorAll('input[type=checkbox][data-group]'));
  var prog=document.getElementById('ck-progress'), KEY='ai-switch-guide-checklist';
  function load(){try{var v=JSON.parse(localStorage.getItem(KEY)||'{}');return v&&typeof v==='object'&&!Array.isArray(v)?v:{}}catch(e){
    // Unreadable or corrupt saved progress, or storage blocked: start with an empty checklist.
    console.warn('Onboarding guide: could not read saved checklist progress.',e);
    return {};
  }}
  var saved=load();
  function render(){var n=boxes.filter(function(b){return b.checked}).length;if(prog)prog.textContent=n+' of '+boxes.length+' items ready'}
  function persist(){var merged=load();boxes.forEach(function(b){merged[b.id]=b.checked});saved=merged;try{localStorage.setItem(KEY,JSON.stringify(saved))}catch(e){
    // Storage full or blocked (e.g. private mode): ticks still work, they just aren't kept for next visit.
    console.warn('Onboarding guide: could not save checklist progress.',e);
  }}
  boxes.forEach(function(b){b.checked=Boolean(saved[b.id]);b.addEventListener('change',function(){persist();render()})});render();
  var reset=document.getElementById('ck-reset');
  if(reset)reset.addEventListener('click',function(){boxes.forEach(function(b){b.checked=false});persist();render()});
  var lb=document.createElement('div');lb.className='lightbox';lb.tabIndex=-1;lb.setAttribute('role','dialog');lb.setAttribute('aria-modal','true');lb.setAttribute('aria-label','Enlarged screenshot. Press Escape to close.');
  var li=document.createElement('img');lb.appendChild(li);document.body.appendChild(lb);
  var shots=Array.prototype.slice.call(document.querySelectorAll('figure.screen img')),opener=null;
  // Screenshots are keyboard-reachable: Tab to one, then Enter or Space enlarges it.
  shots.forEach(function(img){img.tabIndex=0;img.setAttribute('role','button');img.setAttribute('aria-label','Enlarge screenshot: '+img.alt)});
  function openLb(img){opener=img;li.src=img.currentSrc||img.src;li.alt=img.alt;lb.classList.add('open');lb.focus()}
  function closeLb(){lb.classList.remove('open');li.removeAttribute('src');if(opener){opener.focus({preventScroll:true});opener=null}}
  document.addEventListener('click',function(e){if(e.target.matches('figure.screen img'))openLb(e.target);else if(lb.contains(e.target))closeLb()});
  var links=Array.prototype.slice.call(document.querySelectorAll('.toc a.sec'));
  var here=document.getElementById('here'),side=document.querySelector('.side'),menu=document.querySelector('.menu');
  var marks=Array.prototype.slice.call(document.querySelectorAll('section.part,main h2[id]')),cur=null;
  // A Part banner belongs to the first section heading after it.
  function secFor(el){
    while(el&&el.tagName!=='H2'){
      el=marks[marks.indexOf(el)+1];
    }
    return el;
  }
  function revealLink(a){
    var r=a.getBoundingClientRect(),s=side.getBoundingClientRect();
    if(r.top<s.top+40||r.bottom>s.bottom-40){
      side.scrollTop+=r.top-s.top-s.height/3;
    }
  }
  function track(){
    var line=Number.parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop)+60,m=marks[0];
    for(var i=0;i<marks.length&&marks[i].getBoundingClientRect().top<=line;i++){
      m=marks[i];
    }
    if(innerHeight+scrollY>=document.documentElement.scrollHeight-2){
      m=marks[marks.length-1];
    }
    var h=secFor(m);
    if(h===cur){
      return;
    }
    cur=h;
    links.forEach(function(a){
      var on=a.getAttribute('href')==='#'+h.id;
      a.classList.toggle('active',on);
      if(on){
        a.setAttribute('aria-current','true');
        here.textContent=a.textContent;
        revealLink(a);
      }else{
        a.removeAttribute('aria-current');
      }
    });
  }
  var tick=false;
  function onScroll(){
    if(tick){
      return;
    }
    tick=true;
    requestAnimationFrame(function(){tick=false;track()});
  }
  addEventListener('scroll',onScroll,{passive:true});
  addEventListener('resize',onScroll);
  addEventListener('load',track);
  track();
  function navOpen(){return document.body.classList.contains('nav-open')}
  // The drawer is hidden until its slide-in starts, so focus is retried once it has finished.
  function focusNav(){
    if(!navOpen()||side.contains(document.activeElement)){
      return;
    }
    var a=side.querySelector('.toc:not([hidden]) a.sec.active')||document.getElementById('q');
    if(a){
      a.focus({preventScroll:true});
    }
  }
  function nav(open,refocus){
    document.body.classList.toggle('nav-open',open);
    menu.setAttribute('aria-expanded',String(open));
    if(open){
      focusNav();
      setTimeout(focusNav,250);
    }else if(refocus){
      menu.focus();
    }
  }
  menu.addEventListener('click',function(e){e.stopPropagation();nav(!navOpen())});
  document.addEventListener('click',function(e){
    if(navOpen()&&(!side.contains(e.target)||e.target.closest('a'))){
      nav(false);
    }
  });
  window.matchMedia('(min-width:961px)').addEventListener('change',function(m){
    if(m.matches&&navOpen()){
      nav(false);
    }
  });
  document.addEventListener('keydown',function(e){
    if(lb.classList.contains('open')){
      // The enlarged screenshot is modal: Tab stays put and Escape closes it.
      if(e.key==='Escape'||e.key==='Tab'){
        e.preventDefault();
      }
      if(e.key==='Escape'){
        closeLb();
      }
      return;
    }
    if((e.key==='Enter'||e.key===' ')&&e.target.matches&&e.target.matches('figure.screen img')){
      e.preventDefault();
      openLb(e.target);
      return;
    }
    if(e.key==='Escape'&&navOpen()){
      nav(false,true);
    }
  });
  var q=document.getElementById('q'),toc=document.querySelector('.toc'),res=document.querySelector('.results'),index=null;
  var MAX_HITS=40;
  function entryText(el){
    var t=el.tagName==='TR'?Array.prototype.map.call(el.children,function(c){return c.textContent}).join(': '):el.textContent;
    t=t.replace(/\s+/g,' ').trim();
    if(el.tagName==='FIGCAPTION'){
      t=t.replace(/^SCREEN/,'');
    }
    return t;
  }
  // Built on first search, after the PLATFORM_NAME swap, so results show the deployment's name.
  function buildIndex(){
    var entries=[],sec='';
    Array.prototype.forEach.call(document.querySelectorAll('main h2[id],main h3,main h4,main p,main li,main tr,main figcaption'),function(el){
      var isSection=el.matches('h2');
      if(isSection){
        sec=el.lastChild.textContent.trim();
      }
      if(!sec||el.closest('section.part')||(el.tagName==='P'&&el.closest('tr'))){
        return;
      }
      var t=isSection?sec:entryText(el);
      entries.push({el:el,sec:sec,t:t,l:t.toLowerCase(),head:/^H/.test(el.tagName)});
    });
    return entries;
  }
  function countText(n){
    if(n===0){
      return 'No matches. Try another word.';
    }
    if(n>MAX_HITS){
      return 'First '+MAX_HITS+' of '+n+' matches';
    }
    return n===1?'1 match':n+' matches';
  }
  // Replays the highlight on the element a result jumps to.
  function flash(el){
    el.classList.remove('hit');
    requestAnimationFrame(function(){
      requestAnimationFrame(function(){el.classList.add('hit')});
    });
  }
  function resultLink(x,s){
    var a=document.createElement('a'),b=document.createElement('b'),m=document.createElement('mark');
    var i=x.l.indexOf(s),end=i+s.length,from=Math.max(0,i-40);
    if(from){
      from=x.t.indexOf(' ',from)+1||from;
    }
    if(from>i){
      from=i;
    }
    var before=(from?'… ':'')+x.t.slice(from,i);
    var after=x.t.slice(end);
    if(x.t.length>end+60){
      after=x.t.slice(end,end+60).replace(/\s\S*$/,'')+' …';
    }
    a.href='#';
    b.textContent=x.sec;
    m.textContent=x.t.slice(i,end);
    a.appendChild(b);
    a.appendChild(document.createTextNode(before));
    a.appendChild(m);
    a.appendChild(document.createTextNode(after));
    a.addEventListener('click',function(e){
      e.preventDefault();
      x.el.scrollIntoView();
      flash(x.el);
    });
    return a;
  }
  function search(){
    var s=q.value.trim().toLowerCase().replace(/\s+/g,' ');
    var on=s.length>1;
    res.textContent='';
    toc.hidden=on;
    res.hidden=!on;
    if(!on){
      return;
    }
    if(!index){
      index=buildIndex();
    }
    var hits=index.filter(function(x){return x.l.includes(s)});
    hits=hits.filter(function(x){return x.head}).concat(hits.filter(function(x){return !x.head}));
    var c=document.createElement('p');
    c.className='count';
    c.textContent=countText(hits.length);
    res.appendChild(c);
    hits.slice(0,MAX_HITS).forEach(function(x){res.appendChild(resultLink(x,s))});
  }
  q.addEventListener('input',search);
  q.addEventListener('keydown',function(e){
    if(e.key==='Escape'){
      q.value='';
      search();
    }
  });
  // Print guide: screenshots load lazily, so fetch them all before opening the print dialog.
  var printBtn=document.getElementById('print-guide'),printLeft=0,printTimer=null;
  function printNow(){
    clearTimeout(printTimer);
    printLeft=0;
    printBtn.disabled=false;
    printBtn.textContent='Print guide';
    window.print();
  }
  function onShotSettled(){
    if(printLeft>0){
      printLeft-=1;
      if(printLeft===0){printNow()}
    }
  }
  printBtn.addEventListener('click',function(){
    var imgs=Array.prototype.slice.call(document.querySelectorAll('main img'));
    imgs.forEach(function(i){i.loading='eager'});
    var pending=imgs.filter(function(i){return !i.complete});
    if(pending.length===0){
      printNow();
      return;
    }
    printLeft=pending.length;
    printBtn.disabled=true;
    printBtn.textContent='Preparing…';
    pending.forEach(function(i){
      i.addEventListener('load',onShotSettled,{once:true});
      i.addEventListener('error',onShotSettled,{once:true});
    });
    // Don't wait forever if an image never settles.
    printTimer=setTimeout(printNow,20000);
  });
  window.addEventListener('beforeprint',function(){Array.prototype.forEach.call(document.querySelectorAll('img[loading="lazy"]'),function(i){i.loading='eager'})});
})();
